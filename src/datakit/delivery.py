"""Write and verify a pipeline result with its provenance manifest."""

import csv
import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import tempfile
import zipfile
import zlib
from contextlib import closing
from pathlib import Path

import polars as pl
from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException
from pyarrow import ArrowException
from pyarrow.parquet import ParquetFile

from . import __version__, version_info
from .files import (
    BoundedOutput, _check_xlsx, _format, _formula_safe_names, _json_invalid_constant,
    _json_pairs, _json_records, _separator, _sqlite, _utf8_input, _xlsx_text, export_file,
)
from .limits import ProcessingLimit

_DELIVERY_FORMATS = {'csv', 'tsv', 'xlsx', 'json', 'jsonl', 'parquet'}
_METADATA_LIMIT = 16 * 1024 * 1024
_SHA256 = re.compile(r'[0-9a-f]{64}')


class DeliveryVerificationError(ValueError):
    """The archive does not match the DataKit delivery contract."""


def json_digest(value):
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(payload.encode()).hexdigest()


def capture_input(path: Path, folder: Path):
    """Copy the bytes used for the run, including committed SQLite changes."""
    folder.mkdir()
    copy = folder / path.name
    if _format(path) == 'sqlite':
        with closing(_sqlite(path)) as source, closing(sqlite3.connect(copy)) as target:
            source.backup(target)
        kind = 'sqlite-backup'
    else:
        shutil.copyfile(path, copy)
        kind = 'file'
    with copy.open('rb') as stream:
        digest = hashlib.file_digest(stream, 'sha256').hexdigest()
    return copy, {'name': path.name, 'kind': kind, 'bytes': copy.stat().st_size, 'sha256': digest}


def pipeline_identity(config, *, original_sha256=None):
    template = {'schema_version': config.get('version', 1), 'configuration_sha256': json_digest(config)}
    if original_sha256 is not None:
        template['file_sha256'] = original_sha256
    rules = {'rules': config.get('rules'), 'weights': config.get('weights')}
    return {'template': template, 'quality_rules': {'configuration_sha256': json_digest(rules)}}


def write_delivery(destination, frame, settings, *, inputs, identity, result=None, max_bytes=None, check_cancel=None):
    """Publish one archive atomically without replacing any existing file."""
    destination = Path(destination)
    if destination.suffix.lower() != '.zip':
        raise ValueError('Delivery archive must use the .zip extension.')
    if os.path.lexists(destination):
        raise FileExistsError(f'Delivery already exists: {destination}')
    if check_cancel is None:
        def check_cancel():
            pass
    export_format = settings['format']
    fields = settings.get('fields') or frame.columns
    with tempfile.TemporaryDirectory(dir=destination.parent, prefix='.datakit-delivery-') as directory:
        root = Path(directory)
        output = root / f'result.{export_format}'
        export_file(frame, output, **settings, max_bytes=max_bytes)
        check_cancel()
        manifest = {
            'schema_version': 1, 'engine_version': __version__, 'engine_origin': version_info()['origin'], 'inputs': inputs, **identity,
            'quality_gate': (result or {}).get('quality_gate'),
            'output': {
                'path': f'data/{output.name}', 'bytes': output.stat().st_size, 'rows': frame.height,
                'fields': [{'name': name, 'type': str(frame.schema[name])} for name in fields],
                'settings': settings,
            },
        }
        archive = root / 'delivery.zip'
        digest = hashlib.sha256()
        with archive.open('w+b') as target:
            bounded = target if max_bytes is None else BoundedOutput(target, max_bytes, 'Delivery ZIP exceeds the export size limit.')
            with zipfile.ZipFile(bounded, 'w', compression=zipfile.ZIP_DEFLATED) as package:
                with output.open('rb') as source, package.open(manifest['output']['path'], 'w', force_zip64=True) as member:
                    while chunk := source.read(1024 * 1024):
                        check_cancel()
                        digest.update(chunk)
                        member.write(chunk)
                manifest['output']['sha256'] = digest.hexdigest()
                package.writestr('manifest.json', json.dumps(manifest, ensure_ascii=False, indent=2, allow_nan=False) + '\n')
        check_cancel()
        if os.name == 'nt':
            os.rename(archive, destination)
        else:
            os.link(archive, destination)
    return manifest


def _manifest_output(manifest):
    if not isinstance(manifest, dict) or type(manifest.get('schema_version')) is not int or manifest['schema_version'] != 1:
        raise DeliveryVerificationError('Unsupported DataKit delivery manifest version.')
    output = manifest.get('output')
    if not isinstance(output, dict) or not isinstance(output.get('settings'), dict):
        raise DeliveryVerificationError('The delivery manifest has no valid output settings.')
    kind = output['settings'].get('format')
    if not isinstance(kind, str) or kind not in _DELIVERY_FORMATS or output.get('path') != f'data/result.{kind}':
        raise DeliveryVerificationError('The delivery manifest names an invalid data member or format.')
    if any(type(output.get(key)) is not int or output[key] < 0 for key in ('bytes', 'rows')):
        raise DeliveryVerificationError('The delivery manifest has an invalid byte or row count.')
    if not isinstance(output.get('sha256'), str) or not _SHA256.fullmatch(output['sha256']):
        raise DeliveryVerificationError('The delivery manifest has an invalid output SHA-256.')
    fields = output.get('fields')
    if not isinstance(fields, list) or any(not isinstance(field, dict) or not isinstance(field.get('name'), str)
                                           or not isinstance(field.get('type'), str) or not field['type'] for field in fields):
        raise DeliveryVerificationError('The delivery manifest has an invalid field schema.')
    if len({field['name'] for field in fields}) != len(fields):
        raise DeliveryVerificationError('The delivery manifest contains duplicate field names.')
    if not isinstance(manifest.get('inputs'), list) or any(not isinstance(item, dict) for item in manifest['inputs']):
        raise DeliveryVerificationError('The delivery manifest has an invalid input list.')
    return output, kind


def _parquet_structure(path):
    with path.open('rb') as source:
        if path.stat().st_size < 12 or source.read(4) != b'PAR1':
            raise DeliveryVerificationError('The delivered file is not valid Parquet.')
        source.seek(-8, os.SEEK_END)
        footer = source.read(8)
        footer_size = int.from_bytes(footer[:4], 'little')
        if footer[4:] != b'PAR1' or not 0 < footer_size <= source.tell() - 12:
            raise DeliveryVerificationError('The delivered Parquet footer is invalid.')
        if footer_size > _METADATA_LIMIT:
            raise ProcessingLimit('Delivered Parquet metadata exceeds 16 MiB.')
        with ParquetFile(source, thrift_string_size_limit=_METADATA_LIMIT, thrift_container_size_limit=200_000) as parquet:
            rows = parquet.metadata.num_rows
    return rows, list(pl.read_parquet_schema(path).items())


def _delivery_structure(path, kind, output, check_cancel):
    fields = output.get('fields')
    expected_names = [field['name'] for field in fields] if fields is not None else None
    expected_rows = output['rows']
    settings = output['settings']
    if kind == 'parquet':
        rows, schema = _parquet_structure(path)
        names = [name for name, _ in schema]
        if fields is not None and [str(dtype) for _, dtype in schema] != [field['type'] for field in fields]:
            raise DeliveryVerificationError('The Parquet field types do not match the delivery manifest.')
    elif kind in {'csv', 'tsv'}:
        delimiter = _separator(settings.get('delimiter') or ('\t' if kind == 'tsv' else ','))
        if settings.get('formula_safe') is True and expected_names is not None:
            mapped = _formula_safe_names(expected_names)
            expected_names = [mapped.get(name, name) for name in expected_names]
        with _utf8_input(path, settings.get('encoding') or 'utf-8') as source:
            scan = pl.scan_csv(source, separator=delimiter, infer_schema=False, raise_if_empty=False)
            names = scan.collect_schema().names()
            if expected_names is not None and names != expected_names and expected_names and expected_names[0].startswith('\ufeff'):
                # The output encoding was decoded above. A remaining leading BOM belongs to the field name.
                with source.open('r', encoding='utf-8', newline='') as header:
                    names = next(csv.reader(header, delimiter=delimiter, strict=True), [])
            rows = scan.select(pl.len()).collect(engine='streaming').item()
    elif kind == 'xlsx':
        _check_xlsx(path)
        with closing(load_workbook(path, read_only=True, data_only=True, keep_links=False)) as workbook:
            if workbook.sheetnames != ['Data']:
                raise DeliveryVerificationError('The delivered workbook must contain one Data worksheet.')
            sheet = workbook['Data']
            sheet.reset_dimensions()
            records = sheet.iter_rows(values_only=True)
            names = list(next(records, ()))
            if expected_names is not None:
                expected_names = [_xlsx_text(name) or None for name in expected_names]
            rows = 0
            for rows, record in enumerate(records, 1):
                if len(record) > len(names):
                    raise DeliveryVerificationError('A worksheet row contains more fields than the delivery manifest.')
                if rows > expected_rows:
                    break
                if rows % 1024 == 0:
                    check_cancel()
    else:
        names = expected_names or []
        expected_keys = set(expected_names) if expected_names is not None else None
        rows = 0
        with path.open('r', encoding=settings.get('encoding') or 'utf-8', newline='') as source:
            for rows, _, row in _json_records(source, kind):
                if expected_keys is None:
                    names = list(row)
                    expected_keys = set(names)
                if row.keys() != expected_keys:
                    raise DeliveryVerificationError('The JSON record fields do not match the delivery manifest.')
                if rows > expected_rows:
                    break
                if rows % 1024 == 0:
                    check_cancel()
    check_cancel()
    if rows > expected_rows and kind in {'xlsx', 'json', 'jsonl'}:
        raise DeliveryVerificationError(f'The data has more than the {expected_rows} rows declared in the delivery manifest.')
    if rows != expected_rows:
        raise DeliveryVerificationError(f'The delivered row count is {rows}; the manifest declares {expected_rows}.')
    if expected_names is not None and names != expected_names:
        raise DeliveryVerificationError('The delivered field names do not match the delivery manifest.')
    if expected_names is None and not (kind in {'json', 'jsonl'} and rows == 0) and len(names) != output['columns']:
        raise DeliveryVerificationError('The delivered field count does not match the conversion receipt.')
    return {
        'rows': rows,
        'field_names': 'not_serialized' if kind in {'json', 'jsonl'} and rows == 0 else ('matched' if fields is not None else 'count_matched'),
        'field_types': 'matched' if kind == 'parquet' and fields is not None else ('declared_only' if fields is not None else 'not_recorded'),
    }


def verify_delivery(archive, *, expected_sha256=None, max_output_bytes=None, check_cancel=lambda: None):
    """Verify a DataKit ZIP from a path or seekable stream, without publishing its members."""
    if isinstance(expected_sha256, str):
        expected_sha256 = expected_sha256.strip().lower()
    if expected_sha256 is not None and (not isinstance(expected_sha256, str) or not _SHA256.fullmatch(expected_sha256)):
        raise DeliveryVerificationError('An expected output SHA-256 must contain 64 hexadecimal characters.')
    try:
        with zipfile.ZipFile(archive) as package:
            entries = package.infolist()
            if len(entries) != 2 or len({item.filename for item in entries}) != 2 or any(
                item.is_dir() or item.flag_bits & 1 or stat.S_IFMT(item.external_attr >> 16) not in (0, stat.S_IFREG)
                or item.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED) for item in entries
            ):
                raise DeliveryVerificationError('A delivery ZIP must contain exactly two regular, unencrypted files.')
            members = {entry.filename: entry for entry in entries}
            metadata = members.get('manifest.json')
            if metadata is None or metadata.file_size > _METADATA_LIMIT:
                raise DeliveryVerificationError('The delivery manifest is missing or exceeds 16 MiB.')
            manifest = json.loads(package.read(metadata).decode('utf-8'), object_pairs_hook=_json_pairs,
                                  parse_constant=_json_invalid_constant)
            output, kind = _manifest_output(manifest)
            data = members.get(output['path'])
            if data is None or data.file_size != output['bytes']:
                raise DeliveryVerificationError('The delivered data member is missing or has the wrong byte count.')
            if max_output_bytes is not None and data.file_size > max_output_bytes:
                raise ProcessingLimit('The delivered data file exceeds the verification size limit.')
            with tempfile.TemporaryDirectory(prefix='datakit-verify-delivery-') as directory:
                path = Path(directory) / f'result.{kind}'
                digest = hashlib.sha256()
                with package.open(data) as source, path.open('xb') as copied:
                    while chunk := source.read(1024 * 1024):
                        check_cancel()
                        digest.update(chunk)
                        copied.write(chunk)
                if path.stat().st_size != output['bytes']:
                    raise DeliveryVerificationError('The delivered data member is missing or has the wrong byte count.')
                actual = digest.hexdigest()
                if actual != output['sha256']:
                    raise DeliveryVerificationError('The data SHA-256 does not match the delivery manifest.')
                if expected_sha256 is not None and actual != expected_sha256:
                    raise DeliveryVerificationError('The data SHA-256 does not match the expected output SHA-256.')
                check_cancel()
                structure = _delivery_structure(path, kind, output, check_cancel)
    except (DeliveryVerificationError, ProcessingLimit):
        raise
    except (zipfile.BadZipFile, zlib.error, csv.Error, EOFError, SyntaxError, ValueError, TypeError, LookupError, RecursionError,
            ArrowException, InvalidFileException, pl.exceptions.PolarsError) as error:
        raise DeliveryVerificationError(f'Cannot verify the delivery ZIP: {error}') from error
    return {'verified': True, 'manifest': manifest, 'checks': structure | {
        'sha256': actual, 'expected_sha256_matched': expected_sha256 is not None,
    }}
