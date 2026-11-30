"""Local table import and non-overwriting export."""

from __future__ import annotations

import base64
import codecs
import csv
import json
import math
import os
import re
import reprlib
import shutil
import sqlite3
import tempfile
import zipfile
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation
from itertools import zip_longest
from pathlib import Path
from typing import Any

import polars as pl
import pyarrow as pa
from openpyxl import Workbook, load_workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.utils import get_column_letter
from openpyxl.worksheet._reader import FORMULA_TAG, WorkSheetParser
from openpyxl.worksheet._writer import WorksheetWriter
from openpyxl.writer.excel import ExcelWriter

from .decimal_values import decimal_value_and_bounds
from .limits import MAX_PROCESSING_BYTES, ProcessingLimit, parquet_uncompressed_bytes
from .temporal_values import present_temporals

_FORMATS = {
    "csv": "csv", "tsv": "tsv", "tab": "tsv", "xlsx": "xlsx",
    "json": "json", "jsonl": "jsonl", "ndjson": "jsonl",
    "parquet": "parquet", "pq": "parquet",
    "sqlite": "sqlite", "sqlite3": "sqlite", "db": "sqlite",
}
_TEXT_SAMPLE_BYTES = 128 * 1024
_EXCEL_ROWS = 1_048_576
_EXCEL_COLUMNS = 16_384
_EXCEL_TEXT = 32_767
_EXCEL_INTEGER = 999_999_999_999_999
_XLSX_MAX_ENTRIES = 10_000
_XLSX_MAX_EXPANDED_BYTES = 1024 * 1024 * 1024
_XLSX_MAX_ENTRY_BYTES = 512 * 1024 * 1024
_XLSX_MAX_CELLS = 5_000_000
_JSON_RECORD_CHARS = 16 * 1024 * 1024
_IMPORT_SIZE_ERROR = "Imported data exceeds the processing size limit. Split the source file or table and retry."


def _check_xlsx(path: Path) -> None:
    """Bound workbook expansion and reject DTDs before openpyxl parses XML."""
    try:
        with zipfile.ZipFile(path) as archive:
            entries = archive.infolist()
            if len(entries) > _XLSX_MAX_ENTRIES or len({item.filename for item in entries}) != len(entries):
                raise ValueError('XLSX contains duplicate or too many archive entries.')
            if sum(item.file_size for item in entries) > _XLSX_MAX_EXPANDED_BYTES:
                raise ValueError('XLSX expanded size exceeds 1 GiB. Split the workbook and retry.')
            if any(item.file_size > _XLSX_MAX_ENTRY_BYTES for item in entries):
                raise ValueError('An XLSX component exceeds 512 MiB. Split the workbook and retry.')
            for item in entries:
                if item.flag_bits & 1:
                    raise ValueError('Encrypted XLSX files are not supported.')
                if item.filename.lower().endswith(('.xml', '.rels')):
                    with archive.open(item) as source:
                        tail = b''
                        while chunk := source.read(1024 * 1024):
                            # NUL removal also detects UTF-16 and UTF-32 declarations.
                            text = (tail + chunk).replace(b'\0', b'').upper()
                            if b'<!DOCTYPE' in text or b'<!ENTITY' in text:
                                raise ValueError('XLSX XML declarations with DTDs or entities are not supported.')
                            tail = (tail + chunk)[-64:]
    except zipfile.BadZipFile as exc:
        raise ValueError('The XLSX file is not a valid workbook archive.') from exc


def _format(path: Path, explicit: str | None = None) -> str:
    suffix = (explicit if explicit is not None else path.suffix).lower().lstrip(".")
    if suffix not in _FORMATS:
        raise ValueError(f"Unsupported file format: {suffix or '(no extension)'}")
    return _FORMATS[suffix]


def _encoding(sample: bytes, complete: bool) -> str:
    for signature, encoding in (
        (codecs.BOM_UTF8, "utf-8-sig"),
        (codecs.BOM_UTF32_BE, "utf-32"), (codecs.BOM_UTF32_LE, "utf-32"),
        (codecs.BOM_UTF16_BE, "utf-16"), (codecs.BOM_UTF16_LE, "utf-16"),
    ):
        if sample.startswith(signature):
            return encoding
    try:
        codecs.getincrementaldecoder("utf-8")().decode(sample, final=complete)
        return "utf-8"
    except UnicodeDecodeError:
        try:
            from charset_normalizer import from_bytes
        except ImportError:
            return "cp1252"
        matches = from_bytes(sample)
        best = matches.best()
        if best is None:
            return "cp1252"
        if best.coherence == 0 and re.search(rb"[A-Za-z][\x80-\xff]|[\x80-\xff][A-Za-z]", sample):
            if not re.search(rb"[\x80-\xff]{2}", sample):
                try:
                    sample.decode("cp1252")
                    return "cp1252"
                except UnicodeDecodeError:
                    pass
        if best.coherence == 0 and best.encoding == "cp949":
            simplified = next((match for match in matches if match.encoding == "gb18030"), None)
            if simplified is not None and simplified.chaos == best.chaos:
                return "gb18030"
        return best.encoding


def _separator(delimiter: str) -> str:
    if not isinstance(delimiter, str) or len(delimiter) != 1 or not delimiter.isascii() or delimiter in '"\r\n\0':
        raise ValueError("The delimiter must be a single ASCII character other than a quote, newline, or null")
    return delimiter


def _text_options(path: Path, file_format: str, encoding: str | None, delimiter: str | None) -> tuple[str, str]:
    with path.open("rb") as source:
        sample = source.read(_TEXT_SAMPLE_BYTES + 1)
    complete = len(sample) <= _TEXT_SAMPLE_BYTES
    sample = sample[:_TEXT_SAMPLE_BYTES]
    encoding = encoding or _encoding(sample, complete)
    try:
        "a".encode(encoding)
        decoded = codecs.getincrementaldecoder(encoding)().decode(sample, final=complete)
    except LookupError as exc:
        raise ValueError(f"Unknown text encoding: {encoding}") from exc
    except UnicodeDecodeError as exc:
        raise ValueError(f"Cannot decode {path.name} as {encoding}. Choose a different encoding.") from exc
    if delimiter is not None:
        return encoding, _separator(delimiter)
    fallback = "\t" if file_format == "tsv" else ","
    if not complete:
        last_newline = decoded.rfind("\n")
        if last_newline >= 0:
            decoded = decoded[:last_newline + 1]
    try:
        return encoding, csv.Sniffer().sniff(decoded, delimiters=",\t;|").delimiter
    except csv.Error:
        return encoding, fallback


def _sqlite(path: Path) -> sqlite3.Connection:
    # A browser upload contains only the selected file. WAL-mode databases can
    # have committed rows in a separate -wal file, invisible in that upload.
    with path.open('rb') as source:
        header = source.read(20)
    if header[:16] == b'SQLite format 3\x00' and len(header) >= 20 and 2 in header[18:20]:
        raise ValueError('SQLite WAL-mode files may omit committed data. Create a standalone snapshot with datakit snapshot-sqlite, then import the snapshot.')
    connection = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    try:
        connection.execute("PRAGMA query_only = ON")
        connection.execute("PRAGMA trusted_schema = OFF")
    except sqlite3.Error:
        connection.close()
        raise
    return connection


def snapshot_sqlite(source: Path, output: Path) -> None:
    """Back up a local SQLite database, including committed WAL content, to a standalone file."""
    created = False
    try:
        with output.open('xb'):
            created = True
        with closing(sqlite3.connect(f'{source.resolve().as_uri()}?mode=ro', uri=True)) as original:
            with closing(sqlite3.connect(output)) as target:
                original.backup(target)
                if target.execute('PRAGMA journal_mode=DELETE').fetchone()[0].lower() != 'delete':
                    raise ValueError('Could not make the SQLite snapshot standalone.')
    except BaseException:
        if created:
            output.unlink(missing_ok=True)
        raise


def _tables(connection: sqlite3.Connection) -> list[str]:
    rows = connection.execute("PRAGMA main.table_list")
    return sorted(row[1] for row in rows if row[2] == "table" and not row[1].lower().startswith("sqlite_"))


def _check_parquet_input(path: Path):
    try:
        size = parquet_uncompressed_bytes(path)
    except pa.ArrowException as exc:
        raise ValueError(f"Cannot read {path.name}: {exc}") from exc
    if size > MAX_PROCESSING_BYTES:
        raise ProcessingLimit(_IMPORT_SIZE_ERROR)


def check_import_size(frame: pl.DataFrame) -> None:
    if frame.estimated_size() > MAX_PROCESSING_BYTES:
        raise ProcessingLimit(_IMPORT_SIZE_ERROR)


def inspect_file(path: Path) -> dict[str, Any]:
    """Return format hints and available XLSX sheets or SQLite tables."""
    path = Path(path)
    file_format = _format(path)
    info: dict[str, Any] = {"format": file_format, "choices": []}
    if file_format in {"csv", "tsv", "json", "jsonl"}:
        delimited = file_format in {"csv", "tsv"}
        encoding, delimiter = _text_options(path, file_format, None, None if delimited else ",")
        info["encoding"] = encoding
        if delimited:
            info["delimiter"] = delimiter
    elif file_format == "xlsx":
        _check_xlsx(path)
        workbook = load_workbook(path, read_only=True, data_only=True, keep_links=False)
        try:
            info["choices"] = [sheet.title for sheet in workbook.worksheets]
        finally:
            workbook.close()
    elif file_format == "sqlite":
        with closing(_sqlite(path)) as connection:
            info["choices"] = _tables(connection)
    elif file_format == "parquet":
        _check_parquet_input(path)
    return info


def _choice(selection: str | None, choices: list[str], label: str) -> str:
    if not choices:
        raise ValueError(f"The file has no readable {label}s")
    if selection is None:
        return choices[0]
    if selection not in choices:
        raise ValueError(f"Unknown {label}: {selection}")
    return selection


def _column_names(values: tuple[Any, ...]) -> list[str]:
    names: list[str] = []
    seen: set[str] = set()
    reserved = {str(value) for value in values if value is not None and str(value).strip()}
    for index, value in enumerate(values, 1):
        blank = value is None or not str(value).strip()
        name = f"column_{index}" if blank else str(value)
        if name in seen or (blank and name in reserved):
            number = 2
            while f"{name}_{number}" in seen or f"{name}_{number}" in reserved:
                number += 1
            name = f"{name}_{number}"
        seen.add(name)
        names.append(name)
    return names


def _header_warnings(original, names, warnings):
    changes = [(index, '' if value is None else str(value), name)
               for index, (value, name) in enumerate(zip(original, names, strict=True), 1)
               if ('' if value is None else str(value)) != name]
    if changes and warnings is None:
        raise ValueError('Import changed field names. Supply a warnings list to inspect and accept the changes.')
    if warnings is not None:
        warnings.extend({'kind': 'header_changed', 'column': name, 'types': [], 'position': index,
                         'original_name': value, 'output_name': name,
                         'message': 'The source field name was changed to make it usable and unique.'}
                        for index, value, name in changes)


def _normalize_csv_names(names: list[str]) -> list[str]:
    used = {name for name in names if name.strip()}
    normalized = []
    for index, name in enumerate(names, 1):
        if name.strip():
            normalized.append(name)
            continue
        base = f'column_{index}'
        candidate = base
        suffix = 2
        while candidate in used:
            candidate = f'{base}_{suffix}'
            suffix += 1
        normalized.append(candidate)
        used.add(candidate)
    return normalized


def _from_rows(rows: Iterator[tuple[Any, ...]], columns: list[str], warnings: list[dict[str, Any]] | None = None,
               *, xlsx_locks: dict[str, str] | None = None) -> pl.DataFrame:
    values: list[list[Any]] = [[] for _ in columns]
    for row in rows:
        for column, value in zip(values, row, strict=True):
            column.append(value)
    series = []
    for name, entries in zip(columns, values, strict=True):
        types = {type(value).__name__ for value in entries if value is not None}
        def as_text(value):
            if value is None:
                return None
            if isinstance(value, float) and not math.isfinite(value):
                return str(value)
            return str(_json_value(value))

        def text_fallback(kind):
            if warnings is None:
                raise ValueError(f"Field {name!r} requires text conversion. Supply a warnings list to inspect and accept it.")
            warnings.append({'kind': kind, 'column': name, 'types': sorted(types), 'message': 'Source values are represented as text before any type lock; original cell types are not preserved.'})
            return pl.Series(name, [as_text(value) for value in entries], dtype=pl.String)

        # Excel has one numeric cell type. The XML spelling can make its reader return int or float.
        excel_numbers = xlsx_locks is not None and types == {'int', 'float'}
        if excel_numbers and xlsx_locks and name in xlsx_locks:
            series.append(pl.Series(name, [as_text(value) for value in entries], dtype=pl.String))
            continue
        if len(types) > 1 and not excel_numbers:
            series.append(text_fallback('mixed_types'))
            continue
        try:
            column = pl.Series(name, entries, dtype=pl.Float64 if excel_numbers else None, strict=False)
        except (TypeError, OverflowError, pl.exceptions.PolarsError):
            column = None
        mixed_binary = column is not None and column.dtype == pl.Binary and any(
            entry is not None and not isinstance(entry, bytes) for entry in entries
        )
        changed = column is not None and any(
            original is not None and not (
                isinstance(original, float) and math.isnan(original) and isinstance(converted, float) and math.isnan(converted)
                or original == converted
            ) for original, converted in zip(entries, column, strict=True)
        )
        if column is None or column.dtype == pl.Object or mixed_binary or changed:
            column = text_fallback('unrepresentable')
        series.append(column)
    return pl.DataFrame(series)


class _WorksheetWithFormulaFlags(WorkSheetParser):
    """Read cached values and record formula markers during the same XML pass."""

    def parse_cell(self, element):
        formula = element.find(FORMULA_TAG) is not None
        return super().parse_cell(element) | {'formula': formula}


def _xlsx_rows(sheet):
    """Yield physical rows, including gaps, with values and flagged cells."""
    with sheet._get_source() as source:
        parser = _WorksheetWithFormulaFlags(source, sheet._shared_strings, data_only=True,
                                           epoch=sheet.parent.epoch, date_formats=sheet.parent._date_formats,
                                           timedelta_formats=sheet.parent._timedelta_formats)
        next_row = 1
        for row_number, cells in parser.parse():
            if not 1 <= row_number <= _EXCEL_ROWS or row_number < next_row:
                raise ValueError('XLSX contains invalid or out-of-order worksheet rows.')
            while next_row < row_number:
                yield next_row, (), []
                next_row += 1
            width = max((cell['column'] for cell in cells), default=0)
            if width > _EXCEL_COLUMNS:
                raise ValueError('XLSX sheet exceeds the supported column count.')
            row = [None] * width
            flagged = []
            seen = set()
            for cell in cells:
                column = cell['column']
                if cell['row'] != row_number or column < 1 or column in seen:
                    raise ValueError('XLSX contains invalid or duplicate cell coordinates.')
                seen.add(column)
                row[column - 1] = cell['value']
                if cell['formula'] or cell['data_type'] == 'e':
                    flagged.append(cell)
            yield row_number, tuple(row), flagged
            next_row = row_number + 1


def _read_xlsx(path: Path, selection: str | None, warnings: list[dict[str, Any]] | None = None,
               column_types: dict[str, str] | None = None) -> pl.DataFrame:
    _check_xlsx(path)
    workbook = load_workbook(path, read_only=True, data_only=True, keep_links=False)
    try:
        names = [sheet.title for sheet in workbook.worksheets]
        sheet = workbook[_choice(selection, names, "worksheet")]
        sheet.reset_dimensions()
        rows = _xlsx_rows(sheet)
        first = next(rows, None)
        if first is None:
            return pl.DataFrame()
        _, header, header_flags = first
        formula_counts = {}
        error_counts = {}
        def count_flags(cells, row_number):
            for cell in cells:
                index = cell['column'] - 1
                coordinate = f"{get_column_letter(cell['column'])}{row_number}"
                if cell['formula']:
                    detail = formula_counts.setdefault(index, {'count': 0, 'missing_cache_count': 0, 'examples': []})
                    detail['count'] += 1
                    missing = cell['value'] is None
                    detail['missing_cache_count'] += int(missing)
                    if len(detail['examples']) < 5:
                        detail['examples'].append({'row': row_number, 'value': coordinate, 'missing_cache': missing})
                if cell['data_type'] == 'e':
                    detail = error_counts.setdefault(index, {'count': 0, 'examples': []})
                    detail['count'] += 1
                    if len(detail['examples']) < 5:
                        value = str(cell['value'])
                        detail['examples'].append({'row': row_number, 'value': coordinate,
                                                   'error': value if len(value) <= 256 else value[:256] + '…'})
        count_flags(header_flags, 1)
        width = len(header)
        if width > _EXCEL_COLUMNS:
            raise ValueError('XLSX sheet exceeds the supported column count.')
        values = []
        for row_number, row, flags in rows:
            width = max(width, len(row))
            if width > _EXCEL_COLUMNS or len(values) >= _EXCEL_ROWS - 1 or width * (len(values) + 1) > _XLSX_MAX_CELLS:
                raise ValueError('XLSX sheet exceeds the 5 million cell import budget. Split the sheet and retry.')
            values.append(row)
            count_flags(flags, row_number)
        columns = _column_names(header + (None,) * (width - len(header)))
        _header_warnings(header + (None,) * (width - len(header)), columns, warnings)
        if formula_counts and warnings is None:
            raise ValueError('Excel formulas use cached values. Supply a warnings list to inspect and accept them.')
        for index, detail in formula_counts.items():
            if index >= len(columns):
                raise ValueError('Excel formula cells could not be aligned with the imported worksheet.')
            warnings.append({'kind': 'xlsx_formula_cache', 'column': columns[index], 'types': [], **detail,
                             'message': 'Formula cells use cached values; a missing or blank cache becomes null. DataKit does not recalculate formulas.'})
        if error_counts and warnings is None:
            raise ValueError('Excel error cells require review. Supply a warnings list to inspect and accept them.')
        for index, detail in error_counts.items():
            if index >= len(columns):
                raise ValueError('Excel error cells could not be aligned with the imported worksheet.')
            warnings.append({'kind': 'xlsx_error_cell', 'column': columns[index], 'types': [], **detail,
                             'message': 'Excel error values are imported as text or may become null under a type lock.'})
        return _from_rows((row + (None,) * (width - len(row)) for row in values), columns, warnings,
                          xlsx_locks=column_types if isinstance(column_types, dict) else {})
    finally:
        workbook.close()


@contextmanager
def _utf8_input(path: Path, encoding: str, *, accept_bom: bool = False):
    codec = codecs.lookup(encoding).name
    if codec == 'utf-8' or (accept_bom and codec == 'utf-8-sig'):
        yield path
        return
    with tempfile.TemporaryDirectory(prefix='datakit-utf8-') as directory:
        target = Path(directory) / 'source'
        with path.open('r', encoding=encoding, newline='') as source, target.open('wb') as converted:
            while chunk := source.read(_TEXT_SAMPLE_BYTES):
                converted.write(chunk.encode('utf-8'))
        yield target


def _delimited_header(path: Path, delimiter: str) -> dict[str, str]:
    header = pl.read_csv(path, separator=delimiter, n_rows=0, infer_schema=False, raise_if_empty=False).columns
    return dict(zip(_normalize_csv_names(header), header, strict=True))


def _has_nonspace(path: Path) -> bool:
    with path.open('r', encoding='utf-8') as source:
        return any(chunk.strip() for chunk in iter(lambda: source.read(_TEXT_SAMPLE_BYTES), ''))


def _read_delimited(
    path: Path, delimiter: str, infer_types: bool, text_columns: list[str] | None = None,
    *, header: dict[str, str] | None = None, fields: list[str] | None = None, n_rows: int | None = None,
) -> pl.DataFrame:
    options = {
        "separator": delimiter, "infer_schema": infer_types, "infer_schema_length": None,
        "try_parse_dates": infer_types, "raise_if_empty": False, "n_rows": n_rows,
    }
    if text_columns and any(not isinstance(name, str) for name in text_columns):
        raise ValueError("Text field names must be strings")
    if text_columns:
        options['schema_overrides'] = {header.get(name, name): pl.String for name in text_columns}
    if fields is not None:
        options['columns'] = [header[name] for name in fields]
    frame = pl.read_csv(path, **options)
    if header is None:
        names = _normalize_csv_names(frame.columns)
        return frame.rename(dict(zip(frame.columns, names, strict=True)))
    names = {name: normalized for normalized, name in header.items() if name != normalized}
    return frame.rename({name: names[name] for name in frame.columns if name in names})


def import_source_sample(path, selection, encoding, delimiter, fields, columns, count):
    """Read the source values for a small, projected import preview."""
    indices = [columns.index(name) for name in fields]
    kind = _format(path)
    if kind == 'xlsx':
        workbook = load_workbook(path, read_only=True, data_only=True, keep_links=False)
        try:
            sheet = workbook[_choice(selection, [item.title for item in workbook.worksheets], 'worksheet')]
            sheet.reset_dimensions()
            records = sheet.iter_rows(min_row=2, max_row=count + 1, max_col=max(indices) + 1, values_only=True)
            return [dict(zip(fields, (row[index] for index in indices), strict=True)) for row in records], [
                (index, index) for index in range(2, count + 2)
            ]
        finally:
            workbook.close()
    encoding, delimiter = _text_options(path, kind, encoding, delimiter)
    with _utf8_input(path, encoding, accept_bom=True) as utf8:
        header = _delimited_header(utf8, delimiter)
        raw = _read_delimited(utf8, delimiter, False, header=header, fields=fields, n_rows=count).to_dicts()
    spans = []
    try:
        with path.open('r', encoding=encoding, newline='') as source:
            reader = csv.reader(source, delimiter=delimiter, strict=True)
            next(reader, None)
            for values in raw:
                start = reader.line_num + 1
                row = next(reader)
                observed = [row[index] if index < len(row) else '' for index in indices]
                if observed != [values[field] or '' for field in fields]:
                    return raw, []
                spans.append((start, reader.line_num))
    except (OSError, UnicodeError, csv.Error, StopIteration):
        return raw, []
    return raw, spans


def _numeric_source_warnings(raw: pl.DataFrame, result: pl.DataFrame) -> list[dict[str, Any]]:
    """Find numeric inference that changes a source spelling or numeric value."""
    warnings = []
    for name, dtype in result.schema.items():
        if not dtype.is_numeric() or name not in raw.columns:
            continue
        source = raw[name].cast(pl.String)
        leading = source.str.strip_chars().str.contains(r'^[+-]?0\d').fill_null(False)
        candidates = leading
        if dtype.is_float():
            text = source.str.strip_chars()
            digits = text.str.replace_all(r'[^0-9]', '').str.len_chars()
            candidates = candidates | (digits > 15).fill_null(False) | text.str.contains(r'[eE]').fill_null(False)
        examples = []
        changed = 0
        converted_values = result[name]
        for index in candidates.arg_true():
            original, converted = source[index], converted_values[index]
            if original is None or converted is None:
                continue  # Explicit type-lock failures have separate diagnostics.
            is_leading = bool(leading[index])
            differs = False
            if dtype.is_float():
                try:
                    before, after = Decimal(original.strip()), Decimal(str(converted))
                    differs = before.is_finite() and after.is_finite() and before != after
                    differs = differs or before.is_finite() and not after.is_finite()
                except InvalidOperation:
                    pass
            if is_leading or differs:
                changed += 1
                if len(examples) < 5:
                    examples.append({'row': index + 2, 'original_value': original, 'converted_value': converted})
        if changed:
            warnings.append({'kind': 'numeric_representation', 'column': name, 'types': ['text', str(dtype)],
                             'count': changed, 'examples': examples,
                             'message': 'Numeric import changes source spelling or value; lock this field to text to preserve it.'})
    return warnings


def _temporal_source_warnings(raw: pl.DataFrame, result: pl.DataFrame, locked: set[str]) -> tuple[pl.DataFrame, list[dict[str, Any]]]:
    """Keep sub-microsecond timestamps as text and disclose UTC normalization."""
    warnings = []
    for name, dtype in result.schema.items():
        if name in locked or dtype.base_type() != pl.Datetime or name not in raw.columns:
            continue
        source = raw[name].cast(pl.String)
        too_precise = source.str.contains(r'[.,]\d{7,}(?:[Zz]|[+-]\d{2}(?::?\d{2})?|$)').fill_null(False)
        indices = too_precise.arg_true()
        if len(indices):
            examples = [{'row': index + 2, 'original_value': source[index], 'converted_value': source[index]}
                        for index in indices.head(5).to_list()]
            warnings.append({'kind': 'temporal_text', 'column': name, 'types': ['text', str(dtype)],
                             'count': len(indices), 'examples': examples,
                             'message': 'Sub-microsecond timestamps are retained as text to prevent truncation.'})
            result = result.with_columns(source.alias(name))
            continue
        if dtype.time_zone:
            nonzero = source.str.contains(r'[+-](?:0[1-9]|1\d|2[0-3])(?::?[0-5]\d)?$|[+-]00:?(?:0[1-9]|[1-5]\d)$').fill_null(False)
            indices = nonzero.arg_true()
            if len(indices):
                examples = [{'row': index + 2, 'original_value': source[index], 'converted_value': result[name][index]}
                            for index in indices.head(5).to_list()]
                warnings.append({'kind': 'timezone_normalized', 'column': name, 'types': ['text', str(dtype)],
                                 'count': len(indices), 'examples': examples,
                                 'message': 'Offset-aware timestamps are normalized to UTC; the original offset spelling is not retained.'})
    return result, warnings


def _attach_csv_lines(path: Path, encoding: str, delimiter: str, raw: pl.DataFrame, columns: list[str],
                      *groups: list[dict[str, Any]]) -> None:
    """Attach physical line spans only when a second parser agrees with sampled records."""
    selected = {}
    for group in groups:
        for finding in group:
            name = finding.get('column')
            if name not in raw.columns:
                continue
            column = columns.index(name)
            for example in finding.get('examples', []):
                index = example['row'] - 2
                selected.setdefault(index, []).append((column, example))
    if not selected:
        return
    indices = {columns[column]: column for examples in selected.values() for column, _ in examples}
    locations = _csv_line_spans(path, encoding, delimiter, raw, indices, selected)
    for index, examples in selected.items():
        if index in locations:
            for _, example in examples:
                example['line_start'], example['line_end'] = locations[index]


def _csv_line_spans(path, encoding, delimiter, raw, field_indices, selected):
    locations = {}
    try:
        with path.open('r', encoding=encoding, newline='') as source:
            reader = csv.reader(source, delimiter=delimiter, strict=True)
            next(reader, None)
            previous_line = reader.line_num
            count = 0
            for index, record in enumerate(reader):
                start, end = previous_line + 1, reader.line_num
                previous_line = end
                count += 1
                if index in selected:
                    for field, column in field_indices.items():
                        expected = raw[field][index]
                        observed = record[column] if column < len(record) else ''
                        if observed != ('' if expected is None else expected):
                            return {}
                    locations[index] = (start, end)
            if count != raw.height or len(locations) != len(selected):
                return {}
    except (OSError, UnicodeError, csv.Error, IndexError):
        return {}
    return locations


def quality_source_locations(path, source, frame, row_numbers, field=None):
    """Match evidence rows to the verified original file when a physical location is available."""
    if source['format'] == 'xlsx':
        return [{'row_number': row, 'worksheet': source.get('selection'), 'worksheet_row': row + 1} for row in row_numbers]
    if source['format'] not in {'csv', 'tsv'} or not row_numbers or not frame.columns:
        return []
    encoding, delimiter = _text_options(path, source['format'], source.get('encoding'), source.get('delimiter'))
    names = list(dict.fromkeys([frame.columns[0], field])) if field in frame.columns else [frame.columns[0]]
    try:
        with _utf8_input(path, encoding, accept_bom=True) as utf8:
            raw = _read_delimited(utf8, delimiter, False, header=_delimited_header(utf8, delimiter), fields=names)
    except (OSError, pl.exceptions.PolarsError, KeyError):
        return []
    if raw.height != frame.height:
        return []
    indices = {name: frame.columns.index(name) for name in names}
    spans = _csv_line_spans(path, encoding, delimiter, raw, indices, {row - 1 for row in row_numbers})
    return [{'row_number': index + 1, 'line_start': start, 'line_end': end} for index, (start, end) in spans.items()]


def original_source_cell(path, source, frame, index, field):
    """Read one parsed source cell and its verified physical location."""
    if source['format'] == 'xlsx':
        workbook = load_workbook(path, read_only=True, data_only=True, keep_links=False)
        try:
            sheet = workbook[_choice(source.get('selection'), [item.title for item in workbook.worksheets], 'worksheet')]
            sheet.reset_dimensions()
            column = frame.columns.index(field) + 1
            row = next(sheet.iter_rows(min_row=index + 2, max_row=index + 2, min_col=column, max_col=column, values_only=True), ())
            if not row:
                raise ValueError('The original worksheet row could not be located.')
            return row[0], {'worksheet': sheet.title, 'worksheet_row': index + 2}
        finally:
            workbook.close()
    encoding, delimiter = _text_options(path, source['format'], source.get('encoding'), source.get('delimiter'))
    with _utf8_input(path, encoding, accept_bom=True) as utf8:
        raw = _read_delimited(utf8, delimiter, False, header=_delimited_header(utf8, delimiter), fields=[field])
    if frame.estimated_size() + raw.estimated_size() > MAX_PROCESSING_BYTES:
        raise ProcessingLimit('Source cell verification exceeds the processing size limit.')
    if raw.height != frame.height:
        raise ValueError('The original file records could not be aligned with the import.')
    spans = _csv_line_spans(path, encoding, delimiter, raw, {field: frame.columns.index(field)}, {index})
    location = spans.get(index)
    if location is None:
        raise ValueError('The original file records could not be aligned with the import.')
    return raw[field][index], {'line_start': location[0], 'line_end': location[1]}


def _csv_header_warnings(path: Path, encoding: str, delimiter: str, columns: list[str], warnings) -> None:
    try:
        with path.open('r', encoding=encoding, newline='') as source:
            header = next(csv.reader(source, delimiter=delimiter, strict=True), [])
        if len(header) == len(columns):
            _header_warnings(header, columns, warnings)
            return
    except (OSError, UnicodeError, csv.Error):
        pass
    if columns:
        if warnings is None:
            raise ValueError('Source headers could not be verified. Supply a warnings list to inspect and accept the import.')
        warnings.append({'kind': 'header_unverified', 'column': '', 'types': [],
                         'message': 'Source header mapping could not be verified; inspect the output field names.'})


def _json_array_records(source, options):
    """Decode an array one object at a time with a bounded per-record buffer."""
    decoder = json.JSONDecoder(**options)
    buffer = ''
    position = 0
    eof = False

    def fill():
        nonlocal buffer, position, eof
        buffer = buffer[position:]
        position = 0
        chunk = source.read(1024 * 1024)
        if chunk:
            buffer += chunk
        else:
            eof = True

    def skip_space():
        nonlocal position
        while True:
            while position < len(buffer) and buffer[position] in ' \t\r\n':
                position += 1
            if position < len(buffer) or eof:
                return
            fill()

    skip_space()
    if position >= len(buffer) or buffer[position] != '[':
        raise ValueError('JSON input must be an array of objects.')
    position += 1
    index = 0
    after_comma = False
    while True:
        skip_space()
        if position >= len(buffer):
            raise ValueError('JSON array is incomplete.')
        if buffer[position] == ']':
            if after_comma:
                raise ValueError('JSON array cannot end with a comma.')
            position += 1
            skip_space()
            if position < len(buffer):
                raise ValueError('JSON contains content after the array.')
            return
        while True:
            try:
                value, end = decoder.raw_decode(buffer, position)
                break
            except json.JSONDecodeError:
                if eof:
                    raise
                if len(buffer) - position > _JSON_RECORD_CHARS:
                    raise ValueError('A JSON record exceeds the 16 million character inspection limit. Split the record and retry.')
                fill()
        if end - position > _JSON_RECORD_CHARS:
            raise ValueError('A JSON record exceeds the 16 million character inspection limit. Split the record and retry.')
        if not isinstance(value, dict):
            raise ValueError('JSON input must be an array of objects.')
        position = end
        index += 1
        yield index, None, value
        skip_space()
        if position >= len(buffer):
            raise ValueError('JSON array is incomplete.')
        if buffer[position] == ',':
            position += 1
            after_comma = True
        elif buffer[position] == ']':
            after_comma = False
        else:
            raise ValueError('JSON array records must be separated by commas.')


def _json_literal(value):
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, dict):
        return '{' + ','.join(json.dumps(key, ensure_ascii=False) + ':' + _json_literal(item) for key, item in value.items()) + '}'
    if isinstance(value, list):
        return '[' + ','.join(_json_literal(item) for item in value) + ']'
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False)

def _json_pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError(f'JSON contains a duplicate object key: {key!r}. Resolve duplicate keys before import.')
        result[key] = value
    return result

def _json_invalid_constant(value):
    raise ValueError(f'JSON contains a nonstandard numeric value: {value}.')

_JSON_OPTIONS = {'parse_float': Decimal, 'parse_int': int, 'object_pairs_hook': _json_pairs, 'parse_constant': _json_invalid_constant}

def _json_records(source, kind):
    if kind == 'json':
        yield from _json_array_records(source, _JSON_OPTIONS)
    else:
        index = 0
        line_number = 0
        while line := source.readline(_JSON_RECORD_CHARS + 1):
            line_number += 1
            if len(line) > _JSON_RECORD_CHARS:
                raise ValueError('A JSONL record exceeds the 16 million character inspection limit. Split the record and retry.')
            if not line.strip():
                continue
            index += 1
            row = json.loads(line, **_JSON_OPTIONS)
            if not isinstance(row, dict):
                raise ValueError(f'JSONL record at line {line_number} must be an object.')
            yield index, line_number, row


def _json_source_warnings(path: Path, encoding: str, kind: str, frame: pl.DataFrame, text_columns: list[str]) -> tuple[pl.DataFrame, list[dict[str, Any]]]:
    """Compare JSON values and optionally retain selected source values as JSON text."""
    if any(name not in frame.columns for name in text_columns):
        raise ValueError('A selected JSON text field does not exist in the input.')
    preserved = {name: [] for name in text_columns}

    def equal(original, converted):
        if isinstance(original, bool) or isinstance(converted, bool):
            return type(original) is type(converted) and original == converted
        if isinstance(original, (int, Decimal)) and isinstance(converted, (int, float, Decimal)):
            try:
                return Decimal(str(original)) == Decimal(str(converted))
            except InvalidOperation:
                return False
        if isinstance(original, dict) and isinstance(converted, dict):
            return original.keys() == converted.keys() and all(equal(original[key], converted[key]) for key in original)
        if isinstance(original, list) and isinstance(converted, list):
            return len(original) == len(converted) and all(equal(a, b) for a, b in zip(original, converted, strict=True))
        return type(original) is type(converted) and original == converted

    findings = {}
    preview = reprlib.Repr()
    preview.maxstring = 256
    preview.maxother = 256
    preview.maxlist = preview.maxdict = 8
    sentinel = object()
    try:
        with path.open('r', encoding=encoding) as source:
            for item, actual in zip_longest(_json_records(source, kind), frame.iter_rows(named=True), fillvalue=sentinel):
                if item is sentinel or actual is sentinel:
                    raise ValueError('JSON records could not be aligned with imported rows.')
                index, line_number, original = item
                for name, values in preserved.items():
                    values.append(_json_literal(original[name]) if name in original else None)
                for name in sorted(set(original) | set(actual)):
                    if name in preserved:
                        continue
                    if name in original and name in actual and equal(original[name], actual[name]):
                        continue
                    finding = findings.setdefault(name, {'kind': 'json_representation', 'column': name, 'types': [],
                        'count': 0, 'examples': [], 'message': 'JSON source value or structure differs after type inference.'})
                    finding['count'] += 1
                    if len(finding['examples']) < 5:
                        example = {'row': index, 'original_value': preview.repr(original.get(name, '<missing>')),
                                   'converted_value': preview.repr(actual.get(name, '<missing>'))}
                        if line_number is not None:
                            example.update(line_start=line_number, line_end=line_number)
                        finding['examples'].append(example)
    except json.JSONDecodeError as error:
        raise ValueError(f'Cannot parse JSON for fidelity checks: {error.msg}.') from error
    if preserved:
        frame = frame.with_columns(pl.Series(name, values, dtype=pl.String) for name, values in preserved.items())
    return frame, list(findings.values())


def read_file(
    path: Path,
    selection: str | None = None,
    encoding: str | None = None,
    delimiter: str | None = None,
    *,
    infer_types: bool = True,
    text_columns: list[str] | None = None,
    column_types: dict[str, str] | None = None,
    json_text_columns: list[str] | None = None,
    diagnostics: list[dict[str, Any]] | None = None,
    warnings: list[dict[str, Any]] | None = None,
) -> pl.DataFrame:
    """Read a file; supply a diagnostics list to accept and inspect invalid type locks."""
    path = Path(path)
    file_format = _format(path)
    def finish_locked(frame, findings):
        invalid = [item for item in findings if item['invalid_count']]
        if diagnostics is None and invalid:
            raise ValueError('Import type conversion failed. Supply a diagnostics list to inspect and accept invalid values.')
        if diagnostics is not None:
            diagnostics.extend(findings)
        return frame
    def report_warnings(findings):
        if findings and warnings is None:
            raise ValueError('Import inference needs review. Supply a warnings list to inspect and accept the changes.')
        if warnings is not None:
            warnings.extend(findings)
    try:
        if json_text_columns is not None and (not isinstance(json_text_columns, list) or any(not isinstance(name, str) for name in json_text_columns) or len(set(json_text_columns)) != len(json_text_columns)):
            raise ValueError('JSON text fields must be a list of distinct field names.')
        if json_text_columns and file_format not in {'json', 'jsonl'}:
            raise ValueError('JSON text fields are available only for JSON and JSONL imports.')
        if column_types and file_format not in {"csv", "tsv", "xlsx"}:
            raise ValueError("Per-field type locks are available for CSV, TSV and XLSX imports.")
        if file_format in {"csv", "tsv"}:
            encoding, delimiter = _text_options(path, file_format, encoding, delimiter)
            locks = column_types if isinstance(column_types, dict) else {}
            with _utf8_input(path, encoding, accept_bom=True) as source:
                # Read explicitly locked fields as source text before inference.
                # Otherwise an oversized integer can fail parsing before a text
                # or decimal lock has a chance to preserve or diagnose it.
                header = _delimited_header(source, delimiter) if text_columns or locks else None
                if locks:
                    missing = set(locks) - set(header)
                    if missing:
                        raise ValueError(f"Unknown field type override(s): {', '.join(sorted(missing))}.")
                protected = list(dict.fromkeys([*(text_columns or []), *locks]))
                frame = _read_delimited(source, delimiter, infer_types, protected, header=header)
                fields = [name for name, dtype in frame.schema.items()
                          if name in locks or infer_types and (dtype.is_numeric() or dtype.base_type() == pl.Datetime)]
                if fields:
                    header = _delimited_header(source, delimiter) if header is None else header
                    raw = _read_delimited(source, delimiter, False, header=header, fields=fields)
                else:
                    raw = pl.DataFrame()
            findings = []
            if column_types:
                frame, findings = _lock_column_types(frame, raw, column_types)
            _csv_header_warnings(path, encoding, delimiter, frame.columns, warnings)
            if fields:
                frame, temporal_warnings = _temporal_source_warnings(raw, frame, set(locks))
                numeric_warnings = _numeric_source_warnings(raw, frame)
                _attach_csv_lines(path, encoding, delimiter, raw, frame.columns, findings, numeric_warnings, temporal_warnings)
                frame = finish_locked(frame, findings)
                report_warnings(numeric_warnings + temporal_warnings)
            return frame
        if file_format == "xlsx":
            frame = _read_xlsx(path, selection, warnings, column_types)
            if column_types:
                frame, findings = _lock_column_types(frame, frame, column_types)
                return finish_locked(frame, findings)
            return frame
        if file_format == "parquet":
            _check_parquet_input(path)
            frame = pl.read_parquet(path)
            check_import_size(frame)
            return frame
        if file_format in {"json", "jsonl"}:
            encoding, _ = _text_options(path, file_format, encoding, ",")
            if json_text_columns:
                # Convert selected values before inference, allowing fields that Polars
                # cannot parse in their original form to be preserved as JSON text.
                seen = set()
                with tempfile.TemporaryFile(mode='w+', encoding='utf-8') as transformed:
                    try:
                        with path.open('r', encoding=encoding) as original:
                            for _, _, record in _json_records(original, file_format):
                                for name in json_text_columns:
                                    if name in record:
                                        seen.add(name)
                                        record[name] = _json_literal(record[name])
                                transformed.write(_json_literal(record) + '\n')
                    except json.JSONDecodeError as error:
                        raise ValueError(f'Cannot parse JSON for fidelity checks: {error.msg}.') from error
                    if any(name not in seen for name in json_text_columns):
                        raise ValueError('A selected JSON text field does not exist in the input.')
                    transformed.seek(0)
                    frame = pl.read_ndjson(transformed, infer_schema_length=None)
            else:
                with _utf8_input(path, encoding) as source:
                    if file_format == "json":
                        frame = pl.read_json(source, infer_schema_length=None)
                    elif source.stat().st_size == 0 or (source != path and not _has_nonspace(source)):
                        return pl.DataFrame()
                    else:
                        frame = pl.read_ndjson(source, infer_schema_length=None)
            frame, findings = _json_source_warnings(path, encoding, file_format, frame, json_text_columns or [])
            report_warnings(findings)
            return frame
        with closing(_sqlite(path)) as connection:
            name = _choice(selection, _tables(connection), "table").replace('"', '""')
            cursor = connection.execute(f'SELECT * FROM main."{name}"')
            return _from_rows(iter(cursor), [column[0] for column in cursor.description], warnings)
    except UnicodeDecodeError as exc:
        raise ValueError(f"Cannot decode {path.name} as {encoding}. Choose a different encoding.") from exc
    except (pl.exceptions.PolarsError, sqlite3.Error, csv.Error) as exc:
        raise ValueError(f"Cannot read {path.name}: {exc}") from exc


def _lock_column_types(inferred: pl.DataFrame, raw: pl.DataFrame, column_types: dict[str, str]):
    """Apply explicit CSV/TSV types while retaining row-level conversion diagnostics."""
    converters = {
        "text": lambda values: values.cast(pl.String),
        "integer": lambda values: values.cast(pl.Int64, strict=False),
        "number": lambda values: values.cast(pl.Float64, strict=False),
        "decimal": lambda values: values,
        "date": lambda values: values,
        "datetime": lambda values: values.str.to_datetime(strict=False, exact=False),
        "boolean": lambda values: pl.when(values.str.to_lowercase().str.strip_chars().is_in(["true", "yes", "1"]))
            .then(True)
            .when(values.str.to_lowercase().str.strip_chars().is_in(["false", "no", "0"]))
            .then(False)
            .otherwise(None),
    }
    if not isinstance(column_types, dict) or len(column_types) > 500:
        raise ValueError("Choose valid field type overrides.")
    missing = set(column_types) - set(raw.columns)
    if missing:
        raise ValueError(f"Unknown field type override(s): {', '.join(sorted(missing))}.")
    result = inferred
    diagnostics = []
    for name, kind in column_types.items():
        if kind not in converters:
            raise ValueError(f"Unsupported field type {kind!r} for {name!r}.")
        original = raw[name].cast(pl.String)
        reason = None
        if kind == "decimal":
            values = []
            bounds = []
            for value in original:
                decimal_value, bound = decimal_value_and_bounds(value)
                values.append(decimal_value)
                bounds.append(bound)
            coverage = [0] * 40
            for bound in bounds:
                if bound is not None:
                    low, high = max(0, bound[0]), min(38, bound[1])
                    if low <= high:
                        coverage[low] += 1
                        coverage[high + 1] -= 1
            best = -1
            scale = 0
            current = 0
            for candidate in range(39):
                current += coverage[candidate]
                if current > best:
                    best, scale = current, candidate
            exact_values = [value if bound is not None and bound[0] <= scale <= bound[1] else None for value, bound in zip(values, bounds, strict=True)]
            converted = pl.Series(name, exact_values, dtype=pl.Decimal(38, scale), strict=True)
            reason = 'Values outside the shared 38-digit decimal precision and scale become null.'
        elif kind == 'date':
            parsed_dates = []
            for value in original:
                try:
                    text = value.strip() if value is not None else ''
                    if not text:
                        parsed_dates.append(None)
                        continue
                    try:
                        parsed_dates.append(date.fromisoformat(text))
                    except ValueError:
                        stamp = datetime.fromisoformat(text[:-1] + '+00:00' if text.endswith(('Z', 'z')) else text)
                        parsed_dates.append(stamp.date() if stamp.utcoffset() is None else None)
                except (ValueError, OverflowError):
                    parsed_dates.append(None)
            converted = pl.Series(name, parsed_dates, dtype=pl.Date)
            reason = 'Dates must use ISO format; timezone-aware timestamps cannot be converted to dates implicitly.'
        elif kind == 'datetime':
            parsed = []
            for value in original:
                try:
                    text = value.strip() if value is not None else ''
                    # Python datetime preserves microseconds; reject extra digits instead of truncating.
                    fraction = re.search(r'[.,](\d+)(?=Z|[+-]\d\d(?::?\d\d)?$|$)', text, re.IGNORECASE)
                    if not text or (fraction and len(fraction.group(1)) > 6):
                        parsed.append(None)
                    else:
                        parsed.append(datetime.fromisoformat(text[:-1] + '+00:00' if text.endswith(('Z', 'z')) else text))
                except (ValueError, OverflowError):
                    parsed.append(None)
            aware = any(value is not None and value.utcoffset() is not None for value in parsed)
            if aware:
                parsed = [value.astimezone(timezone.utc) if value is not None and value.utcoffset() is not None else None for value in parsed]
                converted = pl.Series(name, parsed, dtype=pl.Datetime('us', 'UTC'))
            else:
                converted = pl.Series(name, parsed, dtype=pl.Datetime('us'))
            reason = 'Timezone-aware values use UTC; naive values in a mixed field and fractions beyond microseconds become null.'
        else:
            converted = raw.select(converters[kind](pl.col(name).cast(pl.String)).alias(name))[name]
            if kind == 'number':
                converted = converted.to_frame().select(
                    pl.when(pl.col(name).is_finite()).then(pl.col(name)).otherwise(None).alias(name)
                )[name]
                reason = 'Only finite floating-point numbers are accepted; non-finite values become null.'
        invalid = original.is_not_null() & converted.is_null()
        failures = pl.DataFrame({"row": range(2, raw.height + 2), "value": original})
        failures = failures.filter(invalid).head(12).to_dicts()
        diagnostics.append({"column": name, "type": kind, "invalid_count": int(invalid.sum()), "examples": failures, **({'reason': reason} if reason else {})})
        result = result.with_columns(converted.alias(name))
    return result, diagnostics


def _excel_value_changed(value: Any) -> bool:
    if isinstance(value, int) and not isinstance(value, bool):
        return abs(value) > _EXCEL_INTEGER
    if isinstance(value, float):
        return not math.isfinite(value) or float(f"{value:.15g}") != value
    if isinstance(value, str):
        return value == "" or len(value) > _EXCEL_TEXT or ILLEGAL_CHARACTERS_RE.search(value) is not None
    if isinstance(value, datetime):
        return value.tzinfo is not None or value.year < 1900 or value.microsecond % 1000 != 0
    if isinstance(value, date):
        return value.year < 1900
    if isinstance(value, time):
        return value.tzinfo is not None or value.microsecond % 1000 != 0
    return isinstance(value, timedelta)


def _subtypes(dtype: pl.DataType) -> Iterator[pl.DataType]:
    yield dtype
    if dtype.base_type() == pl.Struct:
        for field in dtype.fields:
            yield from _subtypes(field.dtype)
    elif dtype.base_type() in {pl.List, pl.Array}:
        yield from _subtypes(dtype.inner)


def conversion_info(frame: pl.DataFrame, format: str, *, split_rows: int = 0) -> dict[str, list[str]]:
    """Describe value or representation changes for an export target."""
    target = _format(Path(), format)
    if target == "sqlite":
        raise ValueError("SQLite is available for import only")
    warnings: list[str] = []
    if target == "parquet":
        return {"warnings": warnings}
    flat = target in {"csv", "tsv", "xlsx"}
    for name, dtype in frame.schema.items():
        types = list(_subtypes(dtype))
        if flat and dtype.is_nested():
            warnings.append(f'{name}: nested values will be written as JSON text')
        if pl.Binary in types:
            warnings.append(f'{name}: binary values will be written as Base64 text')
        if any(subtype.is_decimal() for subtype in types) and target in {"xlsx", "json", "jsonl"}:
            warnings.append(f'{name}: decimal values will be written as text to preserve precision')
        has_ns_duration = any(subtype.base_type() == pl.Duration and subtype.time_unit == 'ns' for subtype in types)
        if has_ns_duration:
            warnings.append(f'{name}: nanosecond durations will be written as text with an ns suffix')
        if any(
            subtype.base_type() in {pl.Datetime, pl.Duration} and subtype.time_unit == "ns" or subtype == pl.Time
            for subtype in types
        ) and not (dtype.base_type() in {pl.Datetime, pl.Time} and target in {"csv", "tsv"}):
            if dtype.is_nested() or ((frame[name].cast(pl.Int64) % 1000) != 0).any():
                if dtype.is_nested():
                    warnings.append(f'{name}: nested temporal values will be written as text to preserve precision')
                elif dtype.base_type() in {pl.Datetime, pl.Time} and target in {'json', 'jsonl', 'xlsx'}:
                    warnings.append(f'{name}: temporal values will be written as ISO text to preserve sub-microsecond precision')
                elif not has_ns_duration:
                    warnings.append(f'{name}: sub-microsecond temporal precision will be lost if present')
        if target == "xlsx" and (dtype.is_integer() or dtype.is_float() or dtype.is_temporal() or dtype == pl.String):
            if any(_excel_value_changed(value) for value in frame[name]):
                warnings.append(
                    f"{name}: values outside Excel’s precision or text limits will be stored as text where possible. "
                    "Empty strings and non-finite numbers become blank, and unsupported text is shortened or removed"
                )
        if target == "xlsx" and (dtype.is_nested() or dtype == pl.Binary):
            values = present_temporals(frame.select(name), nested=True, duration=True)[name] if dtype.is_nested() else frame[name]
            if any(_excel_value_changed(_json_text(value) if dtype.is_nested() else _json_value(value))
                   for value in values.drop_nulls()):
                warnings.append(f'{name}: text exceeding Excel’s cell limit will be shortened')
        if dtype.is_nested() or target in {"json", "jsonl"} and dtype.is_float():
            if any(_has_nonfinite(value) for value in frame[name]):
                warnings.append(f'{name}: non-finite numbers will be written as null')
    if target == "xlsx":
        row_overflow = frame.height + 1 > _EXCEL_ROWS
        valid_split = type(split_rows) is int and 0 < split_rows < _EXCEL_ROWS
        if row_overflow and not valid_split or frame.width > _EXCEL_COLUMNS:
            raise ValueError(f"An XLSX worksheet supports at most {_EXCEL_ROWS - 1} data rows and {_EXCEL_COLUMNS} columns")
        if any(_excel_value_changed(name) for name in frame.columns):
            warnings.append("Empty, oversized, or unsupported XLSX column names may change")
    if target in {"json", "jsonl"} and frame.is_empty() and frame.width:
        warnings.append("An empty JSON dataset cannot represent field names or types")
    return {"warnings": warnings}


def formula_safe_warnings(frame: pl.DataFrame) -> list[str]:
    """Describe text cells that spreadsheet software could interpret as formulas."""
    warnings = []
    dangerous = ["=", "+", "-", "@"]
    frame = _flatten_csv(frame)
    for name in frame.columns:
        if name.lstrip().startswith(tuple(dangerous)):
            warnings.append(f"{name}: the field name will be prefixed with an apostrophe to prevent spreadsheet formula execution")
    for name, dtype in frame.schema.items():
        if dtype != pl.String:
            continue
        values = frame[name]
        starts_with_formula = values.str.strip_chars_start().str.slice(0, 1).is_in(dangerous)
        count = int(starts_with_formula.sum() or 0)
        if count:
            warnings.append(
                f"{name}: {count} text cell(s) will be prefixed with an apostrophe to prevent spreadsheet formula execution"
            )
    return warnings


def _formula_safe_names(columns):
    names = {name: "'" + name for name in columns if name.lstrip().startswith(('=', '+', '-', '@'))}
    if len({names.get(name, name) for name in columns}) != len(columns):
        raise ValueError('Spreadsheet-safe field names would collide. Rename the fields before exporting.')
    return names


def _formula_safe_frame(frame: pl.DataFrame) -> pl.DataFrame:
    names = _formula_safe_names(frame.columns)
    return frame.with_columns(
        pl.when(pl.col(name).str.strip_chars_start().str.slice(0, 1).is_in(['=', '+', '-', '@']))
        .then(pl.concat_str(pl.lit("'"), pl.col(name)))
        .otherwise(pl.col(name))
        .alias(name)
        for name, dtype in frame.schema.items() if dtype == pl.String
    ).rename(names)


def _has_nonfinite(value: Any) -> bool:
    if isinstance(value, float):
        return not math.isfinite(value)
    if isinstance(value, dict):
        return any(_has_nonfinite(item) for item in value.values())
    if isinstance(value, (list, tuple, pl.Series)):
        return any(_has_nonfinite(item) for item in value)
    return False


def _json_value(value: Any) -> Any:
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, (timedelta, Decimal)):
        return str(value)
    if isinstance(value, bytes):
        return base64.b64encode(value).decode("ascii")
    if isinstance(value, dict):
        return {key: _json_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, pl.Series)):
        return [_json_value(item) for item in value]
    return value


def check_text_encoding(frame: pl.DataFrame, encoding: str) -> None:
    """Locate unencodable text before a full CSV or JSON export is attempted."""
    try:
        codec = codecs.lookup(encoding)
        "a".encode(encoding)
    except LookupError as exc:
        raise ValueError(f"Unknown text encoding: {encoding}") from exc
    if codec.name == 'utf-8':
        return  # Arrow strings are valid UTF-8, including nested strings.

    def strings(value: Any) -> Iterator[str]:
        if isinstance(value, str):
            yield value
        elif isinstance(value, dict):
            for key, item in value.items():
                yield str(key)
                yield from strings(item)
        elif isinstance(value, (list, tuple, pl.Series)):
            for item in value:
                yield from strings(item)

    for name, dtype in frame.schema.items():
        try:
            codec.encode(name)
        except UnicodeEncodeError as exc:
            raise ValueError(f"Field name {name!r} cannot be written in {encoding}. Choose another encoding.") from exc
        if dtype != pl.String and not dtype.is_nested():
            continue
        for row, value in enumerate(frame[name], start=1):
            try:
                for text in strings(value):
                    codec.encode(text)
            except UnicodeEncodeError as exc:
                raise ValueError(f"Field {name!r}, output row {row} cannot be written in {encoding}. Choose another encoding.") from exc


def _json_text(value: Any) -> str:
    return json.dumps(_json_value(value), ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _xlsx_text(value):
    return ILLEGAL_CHARACTERS_RE.sub('', value)[:_EXCEL_TEXT]


def _xlsx_cells(worksheet: Any, values: tuple[Any, ...]) -> list[Any]:
    cells: list[Any] = []
    for value in values:
        if isinstance(value, (dict, list, tuple)):
            value = _json_text(value)
        elif isinstance(value, (bytes, Decimal)) or _excel_value_changed(value) and not isinstance(value, str):
            value = _json_value(value)
            if value is not None:
                value = str(value)
        if isinstance(value, str):
            cell = WriteOnlyCell(worksheet, value=_xlsx_text(value))
            cell.data_type = "s"
            cells.append(cell)
        else:
            cells.append(value)
    return cells


class ExportSizeLimit(ValueError):
    """An export exceeded a byte limit before its file could be published."""


class BoundedOutput:
    """Cap the written extent of a binary stream, including seekable ZIP writers."""

    def __init__(self, stream, max_bytes: int, message: str):
        self.stream = stream
        self.max_bytes = max_bytes
        self.message = message
        self.exceeded = False

    def write(self, data):
        if self.stream.tell() + len(data) > self.max_bytes:
            self.exceeded = True
            raise ExportSizeLimit(self.message)
        return self.stream.write(data)

    def __getattr__(self, name):
        return getattr(self.stream, name)


class _TranscodedOutput:
    def __init__(self, stream, encoding):
        self.decoder = codecs.getincrementaldecoder("utf-8")()
        self.target = codecs.getwriter(encoding)(stream)
        self.encoding_error = None

    def write(self, data):
        try:
            self.target.write(self.decoder.decode(data))
        except UnicodeError as error:
            self.encoding_error = error
            raise
        return len(data)

    def flush(self):
        self.target.flush()

    def finish(self):
        self.target.write(self.decoder.decode(b"", final=True))


class _CappedWorksheetWriter(WorksheetWriter):
    def cleanup(self):
        # The caller owns the temporary worksheet XML.
        pass


class _TimestampedWorkbookZip(zipfile.ZipFile):
    """Use a recorded UTC timestamp for every workbook archive member."""

    def __init__(self, output, timestamp):
        super().__init__(output, 'w', compression=zipfile.ZIP_DEFLATED)
        self.member_time = timestamp.utctimetuple()[:6]

    def _member(self, name):
        info = zipfile.ZipInfo(name, self.member_time)
        info.compress_type = self.compression
        info.create_system = 3
        info.external_attr = 0o600 << 16
        return info

    def writestr(self, zinfo_or_arcname, data, compress_type=None, compresslevel=None):
        info = self._member(zinfo_or_arcname) if isinstance(zinfo_or_arcname, str) else zinfo_or_arcname
        return super().writestr(info, data, compress_type=compress_type, compresslevel=compresslevel)

    def write(self, filename, arcname=None, compress_type=None, compresslevel=None):
        info = self._member(arcname or str(filename))
        if compress_type is not None:
            info.compress_type = compress_type
        if compresslevel is not None:
            info._compresslevel = compresslevel
        with open(filename, 'rb') as source, self.open(info, 'w') as target:
            shutil.copyfileobj(source, target, length=1024 * 1024)


def _write_xlsx_rows(frame, worksheet):
    worksheet.append(_xlsx_cells(worksheet, tuple(frame.columns)))
    precise = [name for name, dtype in frame.schema.items()
               if dtype.is_nested() or (dtype.base_type() == pl.Duration and dtype.time_unit == "ns")
               or ((dtype == pl.Time or dtype.base_type() == pl.Datetime and dtype.time_unit == "ns")
                   and ((frame[name].cast(pl.Int64) % 1000) != 0).any())]
    for offset in range(0, frame.height, 1024):
        part = frame.slice(offset, 1024)
        if precise:
            part = part.with_columns(present_temporals(part.select(precise), nested=True, duration=True))
        for row in part.iter_rows():
            worksheet.append(_xlsx_cells(worksheet, row))


def _write_xlsx(frame, output, work_directory, timestamp=None):
    workbook = Workbook(write_only=True, iso_dates=True)
    try:
        if timestamp is not None:
            workbook.properties.created = timestamp.astimezone(timezone.utc).replace(tzinfo=None)
            workbook.properties.modified = workbook.properties.created

        def write_archive():
            archive = (_TimestampedWorkbookZip(output, timestamp) if timestamp is not None
                       else zipfile.ZipFile(output, 'w', compression=zipfile.ZIP_DEFLATED))
            with archive:
                ExcelWriter(workbook, archive).write_data()

        worksheet = workbook.create_sheet("Data")
        if not isinstance(output, BoundedOutput):
            _write_xlsx_rows(frame, worksheet)
            if timestamp is None:
                workbook.save(output)
            else:
                write_archive()
            return
        with tempfile.TemporaryDirectory(prefix=".datakit-xlsx-", dir=work_directory) as working:
            xml = Path(working) / "sheet.xml"
            with xml.open("wb") as source:
                bounded_xml = BoundedOutput(source, _XLSX_MAX_ENTRY_BYTES,
                                            "XLSX working data exceeds 512 MiB. Split the workbook and retry.")
                writer = _CappedWorksheetWriter(worksheet, out=bounded_xml)
                worksheet._writer = writer
                try:
                    writer.write_top()
                    _write_xlsx_rows(frame, worksheet)
                    worksheet.close()
                finally:
                    if worksheet._rows is not None:
                        worksheet._rows.close()
                    writer.xf.close()
            writer.out = str(xml)
            if timestamp is None:
                workbook.properties.modified = datetime.now(timezone.utc).replace(tzinfo=None)
            write_archive()
    finally:
        workbook.close()


def _write_file(frame: pl.DataFrame, output, target: str, encoding: str, delimiter: str | None,
                *, formula_safe: bool = False, work_directory: Path, xlsx_timestamp: datetime | None = None) -> None:
    if target == "parquet":
        frame.write_parquet(output)
        return
    if target == "xlsx":
        _write_xlsx(frame, output, work_directory, timestamp=xlsx_timestamp)
        return
    if target in {"json", "jsonl"}:
        text = codecs.getwriter(encoding)(output)
        if target == "json":
            text.write("[")
        index = 0
        for offset in range(0, frame.height, 1024):
            part = present_temporals(frame.slice(offset, 1024), nested=True, duration=True)
            for row in part.iter_rows(named=True):
                if index and target == "json":
                    text.write(",")
                text.write(_json_text(row))
                if target == "jsonl":
                    text.write("\n")
                index += 1
        if target == "json":
            text.write("]\n")
        return
    separator = _separator(delimiter if delimiter is not None else "\t" if target == "tsv" else ",")
    flat_frame = _flatten_csv(frame)
    if formula_safe:
        flat_frame = _formula_safe_frame(flat_frame)
    if codecs.lookup(encoding).name == "utf-8":
        flat_frame.write_csv(output, separator=separator)
    else:
        transcoded = _TranscodedOutput(output, encoding)
        try:
            flat_frame.write_csv(transcoded, separator=separator)
        except pl.exceptions.PolarsError:
            if transcoded.encoding_error is not None:
                raise transcoded.encoding_error
            raise
        transcoded.finish()


def _flatten_csv(frame: pl.DataFrame) -> pl.DataFrame:
    """Represent nested and binary values as they will appear in a CSV cell."""
    encoded = [name for name, dtype in frame.schema.items()
               if dtype.is_nested() or (dtype.base_type() == pl.Duration and dtype.time_unit == 'ns')]
    if encoded:
        frame = frame.with_columns(present_temporals(frame.select(encoded), nested=True, duration=True))
    flat_columns = [
        pl.Series(name, [
            _json_text(value) if dtype.is_nested() and value is not None else _json_value(value)
            for value in frame[name].to_list()
        ], dtype=pl.String)
        for name, dtype in frame.schema.items() if dtype.is_nested() or dtype.base_type() in {pl.Binary, pl.Duration}
    ]
    return frame.with_columns(flat_columns)


def export_file(
    frame: pl.DataFrame,
    path: Path,
    *,
    format: str | None = None,
    fields: list[str] | None = None,
    encoding: str = "utf-8",
    delimiter: str | None = None,
    allow_lossy: bool = False,
    formula_safe: bool = False,
    max_bytes: int | None = None,
    xlsx_timestamp: datetime | None = None,
) -> None:
    """Publish a completed export atomically, without replacing an existing path."""
    path = Path(path)
    target = _format(path, format)
    if xlsx_timestamp is not None and (target != 'xlsx' or not isinstance(xlsx_timestamp, datetime)
            or xlsx_timestamp.utcoffset() is None or not 1980 <= xlsx_timestamp.astimezone(timezone.utc).year <= 2107):
        raise ValueError('XLSX timestamp must be a timezone-aware date between 1980 and 2107.')
    if max_bytes is not None and (type(max_bytes) is not int or max_bytes < 0):
        raise ValueError("Export byte limit must be a nonnegative integer.")
    if type(formula_safe) is not bool:
        raise ValueError("Choose whether spreadsheet-safe text export is enabled.")
    if formula_safe and target not in {"csv", "tsv"}:
        raise ValueError("Spreadsheet-safe text export is available for CSV and TSV.")
    if fields is not None:
        if not fields:
            raise ValueError("Select at least one field to export")
        unknown = sorted(set(fields) - set(frame.columns))
        if unknown:
            raise ValueError(f"Unknown export fields: {', '.join(unknown)}")
        if len(set(fields)) != len(fields):
            raise ValueError("Export fields must be unique")
        frame = frame.select(fields)
    if target in {"csv", "tsv", "json", "jsonl"}:
        try:
            "a".encode(encoding)
        except LookupError as exc:
            raise ValueError(f"Unknown text encoding: {encoding}") from exc
    if delimiter is not None:
        _separator(delimiter)
    warnings = conversion_info(frame, target)["warnings"]
    if formula_safe:
        warnings.extend(formula_safe_warnings(frame))
    if warnings and not allow_lossy:
        raise ValueError("Export requires accepting conversion warnings: " + " | ".join(warnings))
    if os.path.lexists(path):
        raise FileExistsError(f"Export already exists: {path}")
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".datakit-", delete=False) as temporary:
        temporary_path = Path(temporary.name)
    try:
        with temporary_path.open("w+b") as stream:
            output = stream if max_bytes is None else BoundedOutput(
                stream, max_bytes, "Conversion output exceeds the byte limit. Select fewer rows, fields or datasets.",
            )
            try:
                _write_file(frame, output, target, encoding, delimiter,
                            formula_safe=formula_safe, work_directory=path.parent, xlsx_timestamp=xlsx_timestamp)
            except (OSError, pl.exceptions.PolarsError):
                if isinstance(output, BoundedOutput) and output.exceeded:
                    raise ExportSizeLimit(output.message) from None
                raise
        if os.name == "nt":
            os.rename(temporary_path, path)
        else:
            os.link(temporary_path, path)
    except UnicodeEncodeError as exc:
        raise ValueError(f"Some values cannot be written in {encoding}. Choose an encoding such as UTF-8.") from exc
    except pl.exceptions.PolarsError as exc:
        raise ValueError(f"Cannot export {path.name}: {exc}") from exc
    finally:
        temporary_path.unlink(missing_ok=True)


def split_rows(frame: pl.DataFrame, rows_per_part: int) -> Iterator[pl.DataFrame]:
    """Yield consecutive frame slices with no more than the requested row count."""
    if type(rows_per_part) is not int or rows_per_part < 1:
        raise ValueError("Rows per part must be a positive integer")
    if frame.is_empty():
        yield frame
        return
    yield from frame.iter_slices(n_rows=rows_per_part)
