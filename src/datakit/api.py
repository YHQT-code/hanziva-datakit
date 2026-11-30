"""Same-origin local API for the DataKit workbench."""

import asyncio
import base64
import hashlib
import hmac
import json
import math
import os
import re
import shutil
import sqlite3
import tempfile
import zipfile
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, asynccontextmanager, contextmanager, suppress
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from threading import BoundedSemaphore, Event, RLock
from time import monotonic, time
from urllib.parse import urlsplit
from uuid import uuid4

import polars as pl
import polars.selectors as cs
from fastapi import Body, FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from platformdirs import user_data_path
from starlette.background import BackgroundTask
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import __version__, version_info
from .analytics import ComparisonKeyError, analyze, comparison_input_schemas, diff, iter_diff_changes, iter_quality_issue_rows, profile, quality_issue_rows, validate
from .cleaning import transform
from .comparison_receipt import (
    can_reproduce_comparison, read_comparison_input_reviews, read_comparison_receipt, read_comparison_schema, reproduce_comparison_export,
    summarize_comparison_changes, verify_comparison_export, verify_comparison_input_reviews, verify_comparison_schema,
)
from .conversion_receipt import read_conversion_receipt, verify_conversion_export
from .delivery import json_digest, pipeline_identity, verify_delivery, write_delivery
from .downloads import DownloadCapacityError, DownloadSpool
from .duplicate_review import iter_reviewed_records, review_duplicate_group
from .engine_identity import ENGINE_IDENTITY
from .errors import error_code, error_message
from .files import BoundedOutput, ExportSizeLimit, _format, _text_options, check_import_size, check_text_encoding, conversion_info, export_file, formula_safe_warnings, import_source_sample, inspect_file, original_source_cell, quality_source_locations, read_file, split_rows
from .limits import MAX_COMPARISON_RECEIPT_BYTES, MAX_PROCESSING_BYTES, MAX_REPORT_BYTES, MAX_REPORT_ROWS, ProcessingLimit
from .import_review import import_finding_summary, original_import_handoff
from .locks import WorkspaceServerLock
from .pipeline import run_pipeline
from .query import MAX_SQL_EXPORT_BYTES, MAX_SQL_EXPORT_ROWS, QUERY_TIMEOUT_SECONDS, _csv_value, export_query_csv, query_preview, query_sources
from .replay import comparison_plan, history_branch, recorded_replay_options
from .row_filters import filter_expression
from .serialization import browser_json_data, json_data, jsonl_record
from .store import MAX_WORKSPACE_BACKUP_BYTES, MissingDataset, SnapshotUnavailable, StaleRevision, Workspace, columns, page
from .temporal_values import present_temporals

WEB_ROOT = Path(__file__).with_name("web")
EXPORT_FORMATS = {"csv", "tsv", "json", "jsonl", "xlsx", "parquet"}
MAX_UPLOAD = 256 * 1024 * 1024
MAX_PENDING = 30
MAX_PENDING_UPLOAD_BYTES = 1024 * 1024 * 1024
MAX_IMPORT_CACHE_BYTES = 512 * 1024 * 1024
MAX_IMPORT_CACHE_ENTRIES = 128
MAX_IMPORT_PREVIEW_BYTES = 2 * 1024 * 1024
IMPORT_PREVIEW_FIELDS = 24
IMPORT_PREVIEW_ROWS = 8
IMPORT_PREVIEW_CELL_BYTES = 2 * 1024
IMPORT_TTL = 60 * 60
MAX_BACKUP_UPLOAD = MAX_WORKSPACE_BACKUP_BYTES
MAX_ACTIVE_SQL = 2
MAX_ACTIVE_ANALYSES = 2
MAX_PROFILE_PAGE_FIELDS = 32
PROFILE_READ_BATCH_FIELDS = 8
MAX_CONVERSION_OUTPUT_BYTES = 512 * 1024 * 1024
MAX_CONVERSION_RECEIPT_SCHEMA_BYTES = 192 * 1024
MAX_CONVERSION_SAMPLE_BYTES = 2 * 1024 * 1024
MAX_CONVERSION_DOWNLOADS = 3
DOWNLOAD_TTL = 5 * 60
MAX_SQL_DOWNLOADS = 3
MAX_REPORT_DOWNLOADS = 3
REPORT_TIMEOUT_SECONDS = 120
SQL_PREVIEW_TTL = 15 * 60
SQL_PREVIEW_CACHE_BYTES = 128 * 1024 * 1024
SQL_PREVIEW_SINGLE_BYTES = 64 * 1024 * 1024
SQL_PREVIEW_RESPONSE_BYTES = 8 * 1024 * 1024


@dataclass
class StagedImport:
    created: float
    directory: Path
    path: Path
    size: int
    digest: str
    details: dict
    verify_digest: bool = False


@dataclass
class ParsedImport:
    settings_key: str
    path: Path
    size: int
    rows: int
    diagnostics: list[dict]
    warnings: list[dict]


def sql_json_data(value):
    """Preserve non-finite SQL values as text in JSON previews."""
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if isinstance(value, bytes):
        return base64.b64encode(value).decode('ascii')
    if isinstance(value, dict):
        return {str(key): sql_json_data(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [sql_json_data(item) for item in value]
    return json_data(value)


def preview_json_size(value):
    return len(json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode('utf-8'))


def sql_preview_payload(frame, sources, reason, save_token, cancel_event, excluded_fields=None):
    """Bound the JSON response, accounting for UTF-8, escaping and repeated field names."""
    data = {
        "columns": columns(frame.schema), "rows": [], "indices": [], "csv_overrides": [], "total": frame.height,
        "sources": sources, "truncated": False, "truncation_reason": "size_limit",
        "preview_byte_limit": SQL_PREVIEW_RESPONSE_BYTES, "save_token": save_token,
        "excluded_fields": excluded_fields or [],
    }
    # Reserve the longest metadata form, including a save token and the full row count.
    remaining = SQL_PREVIEW_RESPONSE_BYTES - preview_json_size(data)
    if remaining < 0:
        data["columns"] = []
        reason = "size_limit"
    else:
        for chunk in frame.iter_slices(n_rows=64):
            if cancel_event.is_set():
                raise InterruptedError("SQL query was cancelled by the client.")
            display = present_temporals(chunk, nested=True, duration=True, all_durations=True)
            for row in display.iter_rows(named=True):
                value = sql_json_data(row)
                # Browser JSON can change float spelling (including negative zero)
                # and represents large nested integers as strings. Preserve the
                # same CSV cell representation used by the full SQL export.
                overrides = {name: str(_csv_value(cell)) for name, cell in row.items()
                             if isinstance(cell, (dict, list, tuple, float))}
                index = len(data["rows"])
                needed = preview_json_size(value) + preview_json_size(overrides) + len(str(index)) + (3 if index else 0)
                if needed > remaining:
                    reason = "size_limit"
                    break
                data["rows"].append(value)
                data["indices"].append(index)
                data["csv_overrides"].append(overrides)
                remaining -= needed
            else:
                continue
            break
    data["total"] = len(data["rows"])
    data["truncated"] = reason is not None
    data["truncation_reason"] = reason
    if reason is not None:
        data.pop("save_token")
    if preview_json_size({**data, "rows": [], "indices": [], "csv_overrides": []}) > SQL_PREVIEW_RESPONSE_BYTES:
        raise ValueError("The SQL preview metadata exceeds the size limit. Select fewer fields or datasets.")
    return data


def filename(name):
    name = name.replace("\\", "/").rsplit("/", 1)[-1].strip()
    if name in {"", ".", ".."} or any(ord(char) < 32 for char in name):
        raise ValueError("Provide a valid file name.")
    if len(name.encode("utf-8")) > 200:
        raise ValueError("The file name is too long.")
    return name


def sample(frame, limit=12):
    return page(frame.lazy(), limit=limit, total=frame.height)


def compact_import_note(note):
    shortened = False

    def clip(value):
        nonlocal shortened
        if isinstance(value, str) and len(value) > 256:
            shortened = True
            return value[:256] + '…'
        return value

    result = {key: clip(value) if key in {'original_name', 'output_name'} else value for key, value in note.items()}
    if 'examples' in result:
        result['examples'] = [{key: clip(value) for key, value in example.items()} for example in result['examples']]
    if shortened:
        result['shortened'] = True
    return json_data(result)


def bounded_preview_cell(cell):
    if cell.null_count():
        return None, None
    dtype = cell.dtype
    if dtype.base_type() in {pl.Categorical, pl.Enum}:
        cell, dtype = cell.cast(pl.String), pl.String
    if cell.estimated_size() <= IMPORT_PREVIEW_CELL_BYTES:
        if dtype.is_nested() or dtype.base_type() in {pl.Datetime, pl.Time, pl.Duration}:
            value = present_temporals(cell.to_frame('value'), nested=True, duration=True, all_durations=True).to_dicts()[0]['value']
        else:
            value = cell.item()
        value = browser_json_data(value)
        if preview_json_size(value) <= IMPORT_PREVIEW_CELL_BYTES:
            return value, None
    if dtype == pl.String:
        return cell.str.slice(0, 240).item() + '…', 'shortened'
    return None, 'omitted'


def import_preview_payload(source, total, diagnostics, warnings, *, field_offset, field_search, flagged_only,
                           source_sample=None):
    schema = source.collect_schema()
    locks_by_field = {note['column']: note for note in diagnostics}
    warnings_by_field = {}
    for note in warnings:
        warnings_by_field.setdefault(note['column'], []).append(note)
    flagged = {name for name, note in locks_by_field.items() if note['invalid_count']}
    flagged.update(note['column'] for note in warnings if note['kind'] != 'header_unverified')
    search = field_search.casefold()
    matching = [name for name in schema if (not flagged_only or name in flagged) and (not search or search in name.casefold())]
    offset = field_offset if field_offset < len(matching) else max(0, (len(matching) - 1) // IMPORT_PREVIEW_FIELDS * IMPORT_PREVIEW_FIELDS)
    candidates = matching[offset:offset + IMPORT_PREVIEW_FIELDS]
    next_offset = offset + len(candidates)
    data = {
        'columns': [], 'rows': [], 'indices': [], 'total': total, 'type_locks': [],
        'import_warnings': [note for note in warnings if note['kind'] == 'header_unverified'],
        'truncated_cells': [], 'row_preview_limited': False, 'diagnostics_shortened': False,
        'field_total': len(schema), 'field_matches': len(matching), 'field_offset': offset,
        'field_limit': IMPORT_PREVIEW_FIELDS, 'next_field_offset': next_offset if next_offset < len(matching) else None,
        'flagged_fields': len(flagged), 'omitted_fields': 0,
        'invalid_lock_fields': sum(note['invalid_count'] > 0 for note in diagnostics),
        'invalid_lock_values': sum(note['invalid_count'] for note in diagnostics),
        'representation_changed_fields': len({note['column'] for note in warnings if note['kind'] in {'numeric_representation', 'json_representation'}}),
        'representation_changed_values': sum(note.get('count', 0) for note in warnings if note['kind'] in {'numeric_representation', 'json_representation'}),
        'formula_count': sum(note.get('count', 0) for note in warnings if note['kind'] == 'xlsx_formula_cache'),
        'formula_missing_cache_count': sum(note.get('missing_cache_count', 0) for note in warnings if note['kind'] == 'xlsx_formula_cache'),
        'xlsx_error_cell_count': sum(note.get('count', 0) for note in warnings if note['kind'] == 'xlsx_error_cell'),
    }
    remaining_metadata = MAX_IMPORT_PREVIEW_BYTES // 2
    for name in candidates:
        if len(name) > remaining_metadata // 8:
            data['omitted_fields'] += 1
            continue
        column = {'name': name, 'dtype': str(schema[name])}
        field_warning = warnings_by_field.get(name, [])
        lock = locks_by_field.get(name)
        estimated = preview_json_size([column, field_warning, lock])
        if estimated > remaining_metadata:
            data['omitted_fields'] += 1
            continue
        data['columns'].append(column)
        data['import_warnings'].extend(note for note in field_warning if note['kind'] != 'header_unverified')
        if lock is not None:
            data['type_locks'].append(lock)
        remaining_metadata -= estimated
    data['diagnostics_shortened'] = any(note.get('shortened') for note in [*data['type_locks'], *data['import_warnings']])
    names = [column['name'] for column in data['columns']]
    if source_sample is not None:
        data.update(source_rows=[], source_truncated_cells=[], source_line_spans=[])
    if not names or not total:
        return data
    available = MAX_IMPORT_PREVIEW_BYTES - preview_json_size(data)
    page = source.select(cs.by_name(*names)).head(IMPORT_PREVIEW_ROWS).collect(engine='streaming')
    fields = page.get_columns()
    original_rows, spans = source_sample(names, schema.names(), page.height) if source_sample else ([], [])
    if source_sample is not None and len(original_rows) != page.height:
        raise ValueError('Source records could not be matched to the preview.')
    for index in range(page.height):
        row, truncated = {}, {}
        for column in fields:
            value, flag = bounded_preview_cell(column.slice(index, 1))
            row[column.name] = value
            if flag is not None:
                truncated[column.name] = flag
        size = preview_json_size(row) + preview_json_size(truncated) + len(str(index)) + (3 if index else 0)
        original, source_flags = {}, {}
        span = spans[index] if spans else None
        if source_sample is not None:
            for name, value in original_rows[index].items():
                original[name], flag = bounded_preview_cell(pl.Series([value]))
                if flag is not None:
                    source_flags[name] = flag
            size += preview_json_size([original, source_flags, span]) + 3
        if size > available:
            data['row_preview_limited'] = True
            break
        data['rows'].append(row)
        data['indices'].append(index)
        data['truncated_cells'].append(truncated)
        if source_sample is not None:
            data['source_rows'].append(original)
            data['source_truncated_cells'].append(source_flags)
            data['source_line_spans'].append(span)
        available -= size
    return data


def merge_frames(frames):
    """Concatenate tables and report every shared field whose input types differ."""
    types = {}
    for name, frame in frames:
        for field, dtype in frame.schema.items():
            types.setdefault(field, {}).setdefault(str(dtype), []).append(name)
    merged = pl.concat([frame for _, frame in frames], how="diagonal_relaxed")
    warnings = [
        f"{field}: merge coerces input types {', '.join(sorted(by_type))} to {merged.schema[field]}"
        for field, by_type in types.items() if len(by_type) > 1
    ]
    return merged, warnings


def download(directory, path):
    return FileResponse(path, filename=path.name, background=BackgroundTask(shutil.rmtree, directory, True))


async def run_cancelable(request, function, *args, slots=None, slot_error=None, on_discard=None, cancel_event=None, **kwargs):
    """Run a bounded worker off the event loop and signal cancellation on disconnect."""
    if slots is not None and not slots.acquire(blocking=False):
        raise HTTPException(status_code=429, detail=slot_error or "Two SQL tasks are already running. Retry when one finishes.")
    cancel_event = cancel_event or Event()
    try:
        task = asyncio.create_task(asyncio.to_thread(function, *args, cancel_event=cancel_event, **kwargs))
    except BaseException:
        if slots is not None:
            slots.release()
        raise
    def completed(worker):
        # Retrieve failures even if the HTTP handler has already gone away.
        if not worker.cancelled():
            worker.exception()
        if slots is not None:
            slots.release()

    # A cancelled handler must not free capacity while its worker is stopping.
    task.add_done_callback(completed)
    try:
        while not task.done():
            await asyncio.sleep(0.05)
            if await request.is_disconnected():
                cancel_event.set()
                try:
                    result = await asyncio.shield(task)
                    if on_discard is not None:
                        on_discard(result)
                except Exception:
                    pass
                return None
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        cancel_event.set()
        try:
            result = await asyncio.shield(task)
            if on_discard is not None:
                on_discard(result)
        except Exception:
            pass
        raise


def temporary_directory(prefix, parent=None):
    if parent is not None:
        Path(parent).mkdir(parents=True, exist_ok=True, mode=0o700)
    return Path(tempfile.mkdtemp(prefix=f"datakit-{prefix}-", dir=parent))


def conversion_filename(stem, suffix, format_name, used_names):
    candidate = f"{stem}{suffix}.{format_name}"
    version = 2
    while candidate.casefold() in used_names:
        candidate = f"{stem}{suffix}-{version}.{format_name}"
        version += 1
    used_names.add(candidate.casefold())
    return candidate


def write_conversion_files(frames, settings, directory, *, cancel_event=None, progress_callback=None, receipt_files=None, xlsx_timestamp=None, schema_names=None):
    format_name = str(settings.get("format", "csv")).lower()
    if format_name not in EXPORT_FORMATS:
        raise ValueError("Choose CSV, TSV, JSON, JSONL, XLSX or Parquet.")
    split = settings.get("split_rows") or 0
    if type(split) is not int or split < 0:
        raise ValueError("Rows per file must be a positive integer.")
    total = sum(max(1, math.ceil(frame.height / split)) if split else 1 for _, frame in frames)
    if total > 500:
        raise ValueError("Choose a larger split size to create at most 500 files.")

    def check_cancel():
        if cancel_event is not None and cancel_event.is_set():
            raise InterruptedError("Conversion cancelled.")

    if progress_callback:
        progress_callback("writing", 0, total)
    paths = []
    used_names = set()
    remaining = MAX_CONVERSION_OUTPUT_BYTES
    schema_bytes = 0
    for name, frame in frames:
        stem = Path(filename(name)).stem
        parts = split_rows(frame, split) if split else (frame,)
        for index, part in enumerate(parts, start=1):
            check_cancel()
            suffix = f"-{index:03d}" if split else ""
            path = directory / conversion_filename(stem, suffix, format_name, used_names)
            export_file(
                part, path, format=format_name, fields=settings.get("fields"),
                encoding=settings.get("encoding") or "utf-8", delimiter=settings.get("delimiter") or None,
                allow_lossy=settings.get("allow_lossy") is True,
                formula_safe=settings.get("formula_safe") is True, max_bytes=remaining,
                xlsx_timestamp=xlsx_timestamp,
            )
            paths.append(path)
            size = path.stat().st_size
            remaining -= size
            if receipt_files is not None:
                fields = settings.get('fields')
                selected = fields if fields else part.columns
                record = {'name': path.name, 'rows': part.height, 'columns': len(selected), 'bytes': size}
                if schema_names is None or path.name in schema_names:
                    schema = [{'name': field, 'type': str(part.schema[field])} for field in selected]
                    encoded_size = len(json.dumps(schema, ensure_ascii=False, separators=(',', ':')).encode('utf-8')) + 32
                    if schema_names is not None or schema_bytes + encoded_size <= MAX_CONVERSION_RECEIPT_SCHEMA_BYTES:
                        record['field_schema'] = schema
                        schema_bytes += encoded_size
                receipt_files.append(record)
            if progress_callback:
                progress_callback("writing", len(paths), total)
    check_cancel()
    if len(paths) == 1 and not split:
        if receipt_files is not None:
            digest = hashlib.sha256()
            with paths[0].open('rb') as member:
                while block := member.read(1024 * 1024):
                    check_cancel()
                    digest.update(block)
            receipt_files[0]['sha256'] = digest.hexdigest()
            check_cancel()
        return paths[0]

    if progress_callback:
        progress_callback("packing", 0, len(paths))
    archive = directory / "datakit-export.zip"
    with archive.open("w+b") as target:
        bounded = BoundedOutput(target, MAX_CONVERSION_OUTPUT_BYTES,
                                "Conversion ZIP exceeds the byte limit. Select fewer rows, fields or datasets.")
        with zipfile.ZipFile(bounded, "w", compression=zipfile.ZIP_DEFLATED) as package:
            for index, path in enumerate(paths, start=1):
                check_cancel()
                digest = hashlib.sha256() if receipt_files is not None else None
                with path.open("rb") as source, package.open(path.name, "w") as member:
                    while block := source.read(1024 * 1024):
                        check_cancel()
                        member.write(block)
                        if digest is not None:
                            digest.update(block)
                if digest is not None:
                    receipt_files[index - 1]['sha256'] = digest.hexdigest()
                path.unlink()
                if progress_callback:
                    progress_callback("packing", index, len(paths))
    check_cancel()
    return archive


def preview_conversion_files(source_frames, settings, *, cancel_event, scratch_root):
    """Plan conversion files and read back bounded samples through the output format."""
    format_name = str(settings.get("format", "csv")).lower()
    formula_safe = settings.get("formula_safe") is True
    split = settings.get("split_rows") or 0
    if split and sum(max(1, math.ceil(frame.height / split)) for _, frame in source_frames) > 500:
        raise ValueError("Choose a larger split size to create at most 500 files.")
    outputs = []
    output_previews = []
    oversized_samples = []
    warnings = []
    used_names = set()
    output_encoding = str(settings.get("encoding") or "utf-8")
    output_delimiter = settings.get("delimiter") or None
    for name, frame in source_frames:
        if cancel_event.is_set():
            raise InterruptedError('Conversion cancelled.')
        if format_name in {'csv', 'tsv', 'json', 'jsonl'}:
            check_text_encoding(frame, output_encoding)
        details = conversion_info(frame, format_name, split_rows=split)
        warnings.extend(f"{name} · {warning}" if len(source_frames) > 1 else warning for warning in details["warnings"])
        if formula_safe:
            warnings.extend(
                f"{name} · {warning}" if len(source_frames) > 1 else warning
                for warning in formula_safe_warnings(frame)
            )
        stem = Path(filename(name)).stem
        parts = split_rows(frame, split) if split else (frame,)
        for index, part in enumerate(parts, start=1):
            if cancel_event.is_set():
                raise InterruptedError('Conversion cancelled.')
            suffix = f"-{index:03d}" if split else ""
            candidate = conversion_filename(stem, suffix, format_name, used_names)
            outputs.append({"name": candidate, "rows": part.height, "columns": part.width})
            # Show values after the actual target writer and reader have processed
            # a small sample. This catches format-specific changes (for example,
            # spreadsheet-safe prefixes, JSON scalar coercions, and XLSX cell
            # limits) that a source-frame preview cannot reveal.
            if len(outputs) <= 5:
                preview_frame = part.head(5)
                if preview_frame.estimated_size() > MAX_CONVERSION_SAMPLE_BYTES:
                    oversized_samples.append(candidate)
                    continue
                preview_path = temporary_directory("conversion-preview", scratch_root) / candidate
                try:
                    export_file(
                        preview_frame, preview_path, format=format_name, encoding=output_encoding,
                        delimiter=output_delimiter, allow_lossy=True, formula_safe=formula_safe,
                        max_bytes=MAX_CONVERSION_SAMPLE_BYTES,
                    )
                    parsed = read_file(
                        preview_path, selection="Data" if format_name == "xlsx" else None,
                        encoding=output_encoding if format_name in {"csv", "tsv", "json", "jsonl"} else None,
                        delimiter=output_delimiter,
                        infer_types=format_name not in {'csv', 'tsv'},
                    )
                    data = json_data(sample(parsed, limit=5))
                    if len(json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) > MAX_CONVERSION_SAMPLE_BYTES:
                        oversized_samples.append(candidate)
                    else:
                        output_previews.append({"name": candidate, "preview": data})
                except ExportSizeLimit:
                    oversized_samples.append(candidate)
                finally:
                    shutil.rmtree(preview_path.parent, ignore_errors=True)
    return {
        "warnings": warnings,
        "preview": output_previews[0]["preview"] if len(output_previews) == 1 else None,
        "output_previews": output_previews,
        "oversized_samples": oversized_samples,
        "preview_scope": "The first five rows from each of the first five planned files are read back from a temporary export using the selected format and settings.",
        "rows": sum(frame.height for _, frame in source_frames),
        "columns": source_frames[0][1].width if source_frames else 0,
        "files": outputs,
        "archive": len(outputs) > 1 or split > 0,
    }


def create_app(root: Path | None = None, *, migration_backup_dir: Path | None = None):
    preview_secret = os.urandom(32)

    def preview_token(kind, identifier, config, versions):
        payload = json.dumps([kind, identifier, config, versions], sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()
        return hmac.new(preview_secret, payload, hashlib.sha256).hexdigest()

    def matches_preview(value, expected):
        return isinstance(value, str) and value.isascii() and hmac.compare_digest(value, expected)
    workspace = Workspace(root or user_data_path("HANZIVA DataKit"), migration_backup_dir=migration_backup_dir)
    server_lock = WorkspaceServerLock(workspace.root)
    scratch_root = Path(tempfile.gettempdir()) / "hanziva-datakit" / hashlib.sha256(
        str(workspace.root.resolve()).encode("utf-8")
    ).hexdigest()[:20]
    workspace_id = hashlib.sha256(str(workspace.root.resolve()).encode('utf-8')).hexdigest()
    staging_root = workspace.root / ".pending-imports"
    imports_lock = RLock()
    sql_slots = BoundedSemaphore(MAX_ACTIVE_SQL)
    backup_verification_slots = BoundedSemaphore(1)
    sql_downloads = DownloadSpool(scratch_root, capacity=MAX_SQL_DOWNLOADS, ttl_seconds=DOWNLOAD_TTL)
    backup_downloads = DownloadSpool(
        scratch_root, capacity=1, ttl_seconds=DOWNLOAD_TTL, prefix='workspace-backup',
        capacity_message='A workspace backup is already being prepared or downloaded. Try again shortly.',
    )
    conversion_downloads = DownloadSpool(
        scratch_root, capacity=MAX_CONVERSION_DOWNLOADS, ttl_seconds=DOWNLOAD_TTL, prefix="conversion-export",
        capacity_message="Too many conversion exports are being prepared or downloaded. Try again shortly.",
    )
    report_downloads = DownloadSpool(
        scratch_root, capacity=MAX_REPORT_DOWNLOADS, ttl_seconds=DOWNLOAD_TTL, prefix="report-export",
        capacity_message="Too many report exports are being prepared or downloaded. Try again shortly.",
        media_type="application/x-ndjson",
    )
    report_slots = BoundedSemaphore(2)
    analysis_slots = BoundedSemaphore(MAX_ACTIVE_ANALYSES)
    report_progress_lock = RLock()
    report_progress: dict[str, dict] = {}
    conversion_slots = BoundedSemaphore(2)
    conversion_progress_lock = RLock()
    conversion_progress = {}
    sql_preview_lock = RLock()
    sql_previews = {}
    pipeline_jobs_lock = RLock()
    pipeline_previews: dict[str, Event] = {}
    pipeline_jobs = {}
    workspace_restoring = Event()
    pipeline_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="datakit-pipeline")
    pending: dict[str, StagedImport] = {}
    import_cache: OrderedDict[tuple[str, str], ParsedImport] = OrderedDict()
    recovery_status = {'moved': 0, 'failed': 0, 'partials_removed': 0, 'partials_failed': 0, 'error': None}

    def try_maintenance(operation):
        try:
            return operation()
        except (OSError, sqlite3.Error, ValueError) as error:
            message = error_message(error)
            if recovery_status['error']:
                if message not in recovery_status['error']:
                    recovery_status['error'] += '\n' + message
            else:
                recovery_status['error'] = message
            return None

    def reset_scratch():
        scratch_root.mkdir(parents=True, exist_ok=True, mode=0o700)
        for child in scratch_root.iterdir():
            if child.is_dir() and not child.is_symlink():
                shutil.rmtree(child, ignore_errors=True)
            else:
                child.unlink(missing_ok=True)

    async def expire_downloads():
        while True:
            await asyncio.sleep(30)
            sql_downloads.expire()
            backup_downloads.expire()
            conversion_downloads.expire()
            report_downloads.expire()

    @asynccontextmanager
    async def lifespan(_app):
        server_lock.acquire()
        expiry_task = None
        try:
            try_maintenance(reset_scratch)
            try_maintenance(load_staged_imports)
            try_maintenance(lambda: workspace.prune_import_receipts(time() - IMPORT_TTL))
            try_maintenance(workspace.recover_pipeline_tasks)
            try_maintenance(workspace.finish_history_cleanup)
            recovery_status.update(try_maintenance(workspace.discard_partial_snapshots) or {})
            recovery_status.update(try_maintenance(workspace.quarantine_orphaned_snapshots) or {})
            expiry_task = asyncio.create_task(expire_downloads())
            yield
        finally:
            if expiry_task is not None:
                expiry_task.cancel()
                with suppress(asyncio.CancelledError):
                    await expiry_task
            sql_downloads.close()
            backup_downloads.close()
            conversion_downloads.close()
            report_downloads.close()
            import_cache.clear()
            with pipeline_jobs_lock:
                for job in pipeline_jobs.values():
                    if job["state"] in {"queued", "running"}:
                        job["cancel_event"].set()
            pipeline_executor.shutdown(wait=True, cancel_futures=True)
            server_lock.release()

    app = FastAPI(title="HANZIVA DataKit", version=__version__, lifespan=lifespan, docs_url=None,
                  openapi_url="/api/openapi.json", redoc_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1", "[::1]", "testserver"])

    @app.middleware("http")
    async def same_origin(request, call_next):
        origin = request.headers.get("origin")
        fetch_site = request.headers.get("sec-fetch-site")
        if fetch_site == "cross-site" or (origin and (
            urlsplit(origin).scheme not in {"http", "https"} or
            urlsplit(origin).netloc != request.headers.get("host")
        )):
            detail = "Open DataKit in its local browser tab."
            return JSONResponse({"detail": detail, "error": {"code": "origin_rejected", "message": detail}}, status_code=403)
        response = await call_next(request)
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    async def expected_error(_request, error):
        status = 404 if isinstance(error, MissingDataset) else 409 if isinstance(error, StaleRevision) else 400
        message = error_message(error)
        payload = {"detail": message, "error": {"code": error_code(error), "message": message}}
        if isinstance(error, ComparisonKeyError):
            payload['comparison_key'] = error.diagnostic
        return JSONResponse(payload, status_code=status)

    async def request_validation_error(_request, error):
        message = " · ".join(str(item.get("msg", "")) for item in error.errors()).strip()
        return JSONResponse({"detail": message, "error": {"code": "invalid_input", "message": message}}, status_code=422)

    async def http_error(_request, error):
        message = str(error.detail)
        code = "resource_limit" if error.status_code == 429 else "http_error"
        return JSONResponse({"detail": message, "error": {"code": code, "message": message}}, status_code=error.status_code,
                            headers=error.headers)

    for exception in (ValueError, TypeError, KeyError, OSError, sqlite3.Error, pl.exceptions.PolarsError):
        app.add_exception_handler(exception, expected_error)
    app.add_exception_handler(RequestValidationError, request_validation_error)
    app.add_exception_handler(HTTPException, http_error)

    @app.get("/api/health")
    def health():
        return {"status": "ok", "version": app.version}

    @app.get('/api/version')
    def installed_version():
        return {'version': __version__}

    @app.get('/api/version-details')
    def installed_version_details():
        return version_info()

    @app.get('/api/workspace/recovery')
    def workspace_recovery():
        folder = workspace.root.parent / f'.{workspace.root.name}.orphaned-snapshots'
        entries = list(folder.iterdir()) if folder.is_dir() and not folder.is_symlink() else []
        backup = workspace.migration_backup_info()
        if backup:
            try:
                path = Path(backup['path'])
                available = path.is_file() and not path.is_symlink()
            except (OSError, ValueError):
                available = False
            backup = backup | {'available': available}
        return recovery_status | {'quarantined': sum(item.is_file() and not item.is_symlink() for item in entries),
                                  'directory': str(folder) if entries else None,
                                  'pre_migration_backup': backup, 'migration_occurred': workspace.migrated_this_run,
                                  'workspace_id': workspace_id}

    @app.get('/api/workspace/storage')
    def workspace_storage():
        return workspace.storage_status()

    @app.post("/api/workspace/history/cleanup/preview")
    def preview_history_cleanup(options: dict = Body(...)):
        dataset_id = options.get("dataset_id")
        settings = {"keep_undo": options.get("keep_undo"), "dataset_id": dataset_id}
        with pipeline_jobs_lock, workspace.lock:
            if workspace_restoring.is_set():
                raise StaleRevision("Workspace restore is in progress. Retry after it completes.")
            summary, versions = workspace.history_cleanup_preview(settings["keep_undo"], dataset_id)
            return summary | {"preview_token": preview_token("history-cleanup", "workspace", settings, versions)}

    @app.post("/api/workspace/history/cleanup")
    def cleanup_history(options: dict = Body(...)):
        dataset_id = options.get("dataset_id")
        settings = {"keep_undo": options.get("keep_undo"), "dataset_id": dataset_id}

        def verify(versions):
            expected = preview_token("history-cleanup", "workspace", settings, versions)
            if not matches_preview(options.get("preview_token"), expected):
                raise StaleRevision("The history cleanup plan changed. Preview it again before removing snapshots.")

        with pipeline_jobs_lock:
            if workspace_restoring.is_set():
                raise StaleRevision("Workspace restore is in progress. Retry after it completes.")
            if any(job["state"] in {"queued", "running", "committing"} for job in pipeline_jobs.values()):
                raise StaleRevision("Wait for active workspace tasks to finish before cleaning history.")
            return workspace.prune_history(settings["keep_undo"], dataset_id, verify)

    @app.post("/api/workspace/history/cleanup/retry")
    def retry_history_cleanup():
        with workspace.lock:
            if workspace_restoring.is_set():
                raise StaleRevision("Workspace restore is in progress. Retry after it completes.")
            return workspace.finish_history_cleanup()

    @app.get("/api/workspace/backup")
    def backup_workspace():
        directory = temporary_directory("workspace-backup", scratch_root)
        path = directory / "hanziva-datakit-workspace.zip"
        try:
            workspace.backup(path)
            return download(directory, path)
        except BaseException:
            shutil.rmtree(directory, ignore_errors=True)
            raise

    @app.post('/api/workspace/backups')
    async def prepare_workspace_backup(request: Request):
        try:
            token, path = backup_downloads.reserve('hanziva-datakit-workspace.zip')
        except DownloadCapacityError as error:
            raise HTTPException(status_code=429, detail=str(error)) from error
        handed_off = False
        try:
            def prepare(*, cancel_event):
                def check_cancel():
                    if cancel_event.is_set():
                        raise InterruptedError('Workspace backup cancelled.')
                return workspace.backup(path, check_cancel=check_cancel)

            result = await run_cancelable(request, prepare)
            if result is None:
                return Response(status_code=499)
            backup_downloads.publish(token)
            handed_off = True
            return {'download_token': token, 'filename': path.name, 'bytes': result['bytes'],
                    'sha256': result['sha256'], 'datasets': result['datasets'], 'versions': result['versions']}
        finally:
            if not handed_off:
                backup_downloads.discard(token)

    @app.get('/api/workspace/backups/{token}')
    def download_workspace_backup(token: str):
        response = backup_downloads.response(token)
        if response is None:
            raise HTTPException(status_code=404, detail='This workspace backup download has expired or was already used. Prepare it again.')
        return response

    @app.delete('/api/workspace/backups/{token}', status_code=204)
    def discard_workspace_backup(token: str):
        backup_downloads.discard(token, ready_only=True)
        return Response(status_code=204)

    @app.post('/api/workspace/backups/verify')
    async def verify_uploaded_workspace_backup(request: Request, file: UploadFile = File(...),
                                               expected_sha256: str | None = Form(default=None),
                                               deep: bool = Form(default=False)):
        try:
            def verify(*, cancel_event):
                def check_cancel():
                    if cancel_event.is_set():
                        raise InterruptedError('Workspace backup verification cancelled.')
                return Workspace.verify_backup(file.file, scratch_root=scratch_root,
                                               expected_sha256=expected_sha256, deep=deep, check_cancel=check_cancel)

            result = await run_cancelable(request, verify, slots=backup_verification_slots,
                                          slot_error='A workspace backup is already being verified. Try again shortly.')
            return Response(status_code=499) if result is None else result
        finally:
            await file.close()

    @app.post("/api/workspace/restore")
    def restore_workspace(file: UploadFile = File(...)):
        nonlocal preview_secret
        directory = temporary_directory("workspace-restore", scratch_root)
        path = directory / "uploaded-backup.zip"
        try:
            size = 0
            with path.open("xb") as target:
                while chunk := file.file.read(1024 * 1024):
                    size += len(chunk)
                    if size > MAX_BACKUP_UPLOAD:
                        raise ValueError("Workspace backup files must not exceed 50 GiB.")
                    target.write(chunk)
            with ExitStack() as release_reservations:
                with pipeline_jobs_lock:
                    if workspace_restoring.is_set():
                        raise StaleRevision("Workspace restore is in progress. Retry after it completes.")
                    if any(job["state"] in {"queued", "running", "committing"} for job in pipeline_jobs.values()):
                        raise StaleRevision("Wait for active workspace tasks to finish before restoring the workspace.")
                    for _ in range(MAX_ACTIVE_SQL):
                        if not sql_slots.acquire(blocking=False):
                            raise StaleRevision("Wait for active SQL tasks to finish before restoring the workspace.")
                        release_reservations.callback(sql_slots.release)
                    for _ in range(MAX_ACTIVE_ANALYSES):
                        if not analysis_slots.acquire(blocking=False):
                            raise StaleRevision("Wait for active analyses to finish before restoring the workspace.")
                        release_reservations.callback(analysis_slots.release)
                    workspace_restoring.set()
                    release_reservations.callback(workspace_restoring.clear)
                with imports_lock:
                    restored = workspace.restore_in_place(path)
                    with pipeline_jobs_lock:
                        preview_secret = os.urandom(32)
                        pipeline_jobs.clear()
                    for token in list(pending):
                        forget_upload(token)
                    try_maintenance(workspace.recover_pipeline_tasks)
                    with sql_preview_lock:
                        sql_previews.clear()
            datasets = workspace.list()
            shutil.rmtree(directory, ignore_errors=True)
            return {"ok": True, "datasets": datasets, "safety_backup": Path(restored["safety_backup"]).name,
                    "safety_backup_kind": restored["safety_backup_kind"]}
        except BaseException:
            shutil.rmtree(directory, ignore_errors=True)
            raise
        finally:
            file.file.close()

    @app.get("/api/datasets")
    def datasets():
        return workspace.list()

    @app.get("/api/examples/seven-orders/{name}")
    def seven_order_example(name: str):
        files = {
            'import_edge_cases.csv': 'text/csv; charset=utf-8',
            'import_edge_cases.pipeline.json': 'application/json',
        }
        if name not in files:
            raise HTTPException(status_code=404, detail='Example file not found.')
        return FileResponse(Path(__file__).with_name('example_data') / name, media_type=files[name], filename=name)

    @app.post("/api/demo")
    def demo():
        with workspace.lock:
            for item in workspace.list():
                if item["name"] == "retail_orders.csv" and item["alias"] == "data_retail_orders":
                    return item
            source = Path(__file__).with_name("retail_orders.csv")
            return workspace.add(source.name, read_file(source))

    def forget_upload(token):
        record = pending.pop(token, None)
        for slot in list(import_cache):
            if slot[0] == token:
                del import_cache[slot]
        if record:
            shutil.rmtree(record.directory, ignore_errors=True)
            shutil.rmtree(scratch_root / f"import-preview-{token}", ignore_errors=True)

    def purge_imports():
        expired = [key for key, record in pending.items() if time() - record.created > IMPORT_TTL]
        for key in expired:
            forget_upload(key)

    def load_staged_imports():
        if staging_root.is_symlink():
            raise ValueError("The workspace import staging directory cannot be a symbolic link.")
        if not staging_root.exists():
            return
        since = time() - IMPORT_TTL
        for directory in staging_root.iterdir():
            if directory.is_symlink() or not directory.is_dir():
                continue
            if directory.name.startswith(".incoming-"):
                shutil.rmtree(directory, ignore_errors=True)
                continue
            if len(directory.name) != 32 or any(char not in "0123456789abcdef" for char in directory.name):
                continue
            try:
                manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
                name, created, size = manifest["name"], manifest["created"], manifest["size"]
                digest, details = manifest["digest"], manifest["details"]
                if name != filename(name) or not since <= created <= time() or not 0 <= size <= MAX_UPLOAD:
                    raise ValueError("Staged import metadata is invalid or expired.")
                source_dir = directory / "source"
                source = source_dir / name
                if source_dir.is_symlink() or source.is_symlink() or not source.is_file() or source.stat().st_size != size:
                    raise ValueError("Staged import source is missing or incomplete.")
                if details["format"] != _format(source) or not isinstance(details["choices"], list):
                    raise ValueError("Staged import format is invalid.")
                pending[directory.name] = StagedImport(created, directory, source, size, digest, details, verify_digest=True)
            except (OSError, ValueError, TypeError, AttributeError, KeyError):
                shutil.rmtree(directory, ignore_errors=True)

    def settings_fingerprint(settings):
        encoded = json.dumps(settings, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
        return hashlib.sha256(encoded).hexdigest()

    def import_result(previous, fingerprint):
        recorded, dataset = previous
        if recorded != fingerprint:
            raise StaleRevision("This import was already committed with different settings.")
        if dataset is None:
            raise MissingDataset("This import was committed, but its dataset was removed.")
        return dataset

    def read_upload(key, settings, *, preview_options=None):
        accepted = settings.get('accept_formula_cache', False)
        accepted_errors = settings.get('accept_xlsx_errors', False)
        accepted_invalid = settings.get('accept_invalid', False)
        accepted_representation = settings.get('accept_representation_change', False)
        if type(accepted) is not bool or type(accepted_errors) is not bool or type(accepted_invalid) is not bool or type(accepted_representation) is not bool:
            raise ValueError('Import warning acceptance must be a boolean.')
        def require_import_acceptance(notes, findings):
            if preview_options is None and not accepted and any(note['kind'] == 'xlsx_formula_cache' for note in notes):
                raise ValueError('Excel formulas use cached values. Review the formula warnings and explicitly accept the cached values before import.')
            if preview_options is None and not accepted_errors and any(note['kind'] == 'xlsx_error_cell' for note in notes):
                raise ValueError('Excel error cells need review. Explicitly accept them before import.')
            if preview_options is None and not accepted_invalid and any(note['invalid_count'] for note in findings):
                raise ValueError('Some values cannot be converted and will become null. Review the conversion warnings and explicitly accept them before import.')
            if preview_options is None and not accepted_representation and any(note['kind'] in {'numeric_representation', 'json_representation'} for note in notes):
                raise ValueError('Some source values change during type inference. Review the affected fields and explicitly accept the changes before import.')
        record = pending.get(key)
        if record is None:
            raise ValueError("The import preview expired. Select the file again.")
        path = record.path
        if record.verify_digest:
            if workspace._sha256(path) != record.digest:
                forget_upload(key)
                raise ValueError("The staged source changed. Select the original file again.")
            record.verify_digest = False
        read_options = {
            name: settings.get(name) or None
            for name in ("selection", "encoding", "delimiter", "text_columns", "column_types", "json_text_columns")
        }
        read_options["infer_types"] = settings.get("infer_types") is not False
        if preview_options and preview_options.pop('source_values', False) and record.details['format'] in {'csv', 'tsv', 'xlsx'}:
            def source_sample(fields, columns, count):
                return import_source_sample(path, read_options['selection'], read_options['encoding'],
                                            read_options['delimiter'], fields, columns, count)
            preview_options['source_sample'] = source_sample
        settings_key = json.dumps(read_options, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        slot = (key, str(read_options["selection"] or ""))
        cached = import_cache.get(slot)
        if cached and cached.settings_key == settings_key:
            try:
                if preview_options is None:
                    result = pl.read_parquet(cached.path)
                    require_import_acceptance(cached.warnings, cached.diagnostics)
                else:
                    result = import_preview_payload(
                        pl.scan_parquet(cached.path), cached.rows, cached.diagnostics, cached.warnings, **preview_options,
                    )
            except (OSError, pl.exceptions.PolarsError):
                pass
            else:
                import_cache.move_to_end(slot)
                return path, result, cached.diagnostics, cached.warnings
        if read_options["column_types"] and path.suffix.lower() not in {".csv", ".tsv", ".tab", ".xlsx"}:
            raise ValueError("Per-field type locks are available for CSV, TSV and XLSX imports.")
        diagnostics = []
        import_warnings = []
        frame = read_file(path, **read_options, diagnostics=diagnostics, warnings=import_warnings)
        check_import_size(frame)
        if preview_options is None:
            require_import_acceptance(import_warnings, diagnostics)
            return path, frame, diagnostics, import_warnings

        diagnostics = [compact_import_note(note) for note in diagnostics]
        import_warnings = [compact_import_note(note) for note in import_warnings]
        preview = import_preview_payload(frame.lazy(), frame.height, diagnostics, import_warnings, **preview_options)

        cache_directory = scratch_root / f"import-preview-{key}"
        cache_path = cached.path if cached else cache_directory / f"{uuid4().hex}.parquet"
        partial_path = cache_path.with_suffix(".partial.parquet")
        try:
            cache_directory.mkdir(parents=True, exist_ok=True, mode=0o700)
            frame.write_parquet(partial_path)
            size = partial_path.stat().st_size
            if size <= MAX_IMPORT_CACHE_BYTES:
                cached_bytes = sum(item.size for item in import_cache.values()) - (cached.size if cached else 0)
                slots_used = len(import_cache) - (1 if cached else 0)
                for victim_slot, victim in list(import_cache.items()):
                    if cached_bytes + size <= MAX_IMPORT_CACHE_BYTES and slots_used < MAX_IMPORT_CACHE_ENTRIES:
                        break
                    if victim_slot == slot:
                        continue
                    victim.path.unlink(missing_ok=True)
                    del import_cache[victim_slot]
                    cached_bytes -= victim.size
                    slots_used -= 1
                os.replace(partial_path, cache_path)
                import_cache[slot] = ParsedImport(settings_key, cache_path, size, frame.height, diagnostics, import_warnings)
                import_cache.move_to_end(slot)
        except (OSError, pl.exceptions.PolarsError):
            pass
        finally:
            try:
                partial_path.unlink(missing_ok=True)
            except OSError:
                pass
        return path, preview, diagnostics, import_warnings

    def import_provenance(path, settings, digest=None, *, diagnostics=(), warnings=()):
        kind = _format(path)
        source = {'name': path.name, 'format': kind, 'sha256': digest or workspace._sha256(path),
                  'imported_at': datetime.now(timezone.utc).isoformat()}
        if kind in {'csv', 'tsv', 'json', 'jsonl'}:
            encoding, delimiter = _text_options(path, kind, settings.get('encoding') or None,
                                                (settings.get('delimiter') or None) if kind in {'csv', 'tsv'} else ',')
            source['encoding'] = encoding
            if kind in {'csv', 'tsv'}:
                source.update(delimiter=delimiter, infer_types=settings.get('infer_types') is not False,
                              text_columns=settings.get('text_columns') or [])
        if kind in {'xlsx', 'sqlite'}:
            source['selection'] = settings.get('selection') or next(iter(inspect_file(path)['choices']), None)
        if kind == 'xlsx' and settings.get('accept_formula_cache') is True:
            source['formula_cache_accepted'] = True
        if kind == 'xlsx' and settings.get('accept_xlsx_errors') is True:
            source['xlsx_errors_accepted'] = True
        if settings.get('accept_invalid') is True:
            source['invalid_values_accepted'] = True
        if settings.get('accept_representation_change') is True:
            source['representation_changes_accepted'] = True
        summary = import_finding_summary(diagnostics, warnings)
        if summary is not None:
            source['accepted_import_findings'] = summary
        if kind in {'json', 'jsonl'}:
            source['json_text_columns'] = settings.get('json_text_columns') or []
        if kind in {'csv', 'tsv', 'xlsx'}:
            source['column_types'] = settings.get('column_types') or {}
        return source

    @app.post("/api/uploads")
    def stage(file: UploadFile = File(...)):
        name = filename(file.filename or "")
        with imports_lock:
            if workspace_restoring.is_set():
                raise StaleRevision("Workspace restore is in progress. Retry after it completes.")
            purge_imports()
            workspace.prune_import_receipts(time() - IMPORT_TTL)
            if len(pending) >= MAX_PENDING:
                raise ValueError("Finish or cancel pending imports before adding more files.")
            remaining_bytes = MAX_PENDING_UPLOAD_BYTES - sum(record.size for record in pending.values())
            staging_root.mkdir(exist_ok=True, mode=0o700)
            directory = Path(tempfile.mkdtemp(prefix=".incoming-", dir=staging_root))
            try:
                source_dir = directory / "source"
                source_dir.mkdir(mode=0o700)
                path = source_dir / name
                digest = hashlib.sha256()
                with path.open("xb") as target:
                    size = 0
                    while chunk := file.file.read(1024 * 1024):
                        size += len(chunk)
                        if size > MAX_UPLOAD:
                            raise ValueError("Import files up to 256 MiB per file.")
                        if size > remaining_bytes:
                            raise ValueError("Pending source files are limited to 1 GiB total. Finish or cancel an import first.")
                        target.write(chunk)
                        digest.update(chunk)
                details = inspect_file(path)
                token = uuid4().hex
                created = time()
                checksum = digest.hexdigest()
                manifest = {"name": name, "size": size, "created": created, "digest": checksum, "details": details}
                (directory / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
                destination = staging_root / token
                directory.rename(destination)
                pending[token] = StagedImport(created, destination, destination / "source" / name, size, checksum, details)
                return {"token": token, "name": name, "size": size, **details}
            except BaseException:
                shutil.rmtree(directory, ignore_errors=True)
                raise

    @app.post("/api/uploads/status")
    def upload_status(options: dict = Body(...)):
        requested_workspace = options.get('workspace_id')
        if requested_workspace is not None and requested_workspace != workspace_id:
            raise StaleRevision('This import belongs to a different workspace. Reopen that workspace to continue.')
        tokens = options.get("tokens")
        if not isinstance(tokens, list) or not 1 <= len(tokens) <= MAX_PENDING or not all(
            isinstance(token, str) and len(token) == 32 and all(char in "0123456789abcdef" for char in token)
            for token in tokens
        ):
            raise ValueError("Supply valid import tokens.")
        with imports_lock:
            purge_imports()
            since = time() - IMPORT_TTL
            status = {}
            for token in dict.fromkeys(tokens):
                receipts = workspace.import_results(token, since)
                status[token] = {
                    "staged": token in pending,
                    "file_committed": "file" in receipts,
                    "sheets_committed": [key.removeprefix("sheet:") for key in receipts if key.startswith("sheet:")],
                    "file_removed": "file" in receipts and receipts["file"][1] is None,
                    "sheets_removed": [key.removeprefix("sheet:") for key, (_, dataset) in receipts.items()
                                       if key.startswith("sheet:") and dataset is None],
                    "datasets": [dataset for _, dataset in receipts.values() if dataset is not None],
                }
            return status

    @app.post("/api/uploads/{token}/preview")
    def preview_upload(token: str, settings: dict = Body(default={}), field_offset: int = Query(default=0, ge=0),
                       field_search: str = Query(default='', max_length=256), flagged_only: bool = False,
                       source_values: bool = False):
        with imports_lock:
            purge_imports()
            options = {'field_offset': field_offset, 'field_search': field_search, 'flagged_only': flagged_only,
                       'source_values': source_values}
            _, preview, _, _ = read_upload(token, settings, preview_options=options)
            return preview

    @app.post("/api/uploads/{token}/commit")
    def commit_upload(token: str, settings: dict = Body(default={})):
        with imports_lock:
            purge_imports()
            fingerprint = settings_fingerprint(settings)
            receipts = workspace.import_results(token, time() - IMPORT_TTL)
            if "file" in receipts:
                return import_result(receipts["file"], fingerprint)
            if receipts:
                raise StaleRevision("This import was already committed with different settings.")
            path, frame, diagnostics, warnings = read_upload(token, settings)
            selection = settings.get("selection")
            display_name = f"{path.stem} – {selection}{path.suffix}" if selection else path.name
            dataset = workspace.add(
                display_name, frame, provenance=import_provenance(path, settings, pending[token].digest, diagnostics=diagnostics, warnings=warnings),
                import_receipt=(token, "file", fingerprint, time()),
            )
            forget_upload(token)
            return dataset

    @app.post("/api/uploads/{token}/commit-sheets")
    def commit_upload_sheets(token: str, settings: dict = Body(...), keep_staged: bool = False):
        selections = settings.get("selections")
        if not isinstance(selections, list) or not selections or len(selections) > 100 or any(
            not isinstance(selection, str) for selection in selections
        ) or len(set(selections)) != len(selections):
            raise ValueError("Choose one or more distinct worksheet names.")
        if keep_staged and len(selections) != 1:
            raise ValueError("Choose one worksheet when keeping the workbook staged.")
        column_types_by_selection = settings.get("column_types_by_selection") or {}
        if not isinstance(column_types_by_selection, dict):
            raise ValueError("Choose column types by worksheet.")
        with imports_lock:
            purge_imports()
            receipts = workspace.import_results(token, time() - IMPORT_TTL)
            if "file" in receipts:
                raise StaleRevision("This import was already committed with different settings.")
            record = pending.get(token)
            if record is None and any(f"sheet:{selection}" not in receipts for selection in selections):
                raise ValueError("The import preview expired. Select the file again.")
            if record and (record.details["format"] != "xlsx" or set(selections) - set(record.details["choices"])):
                raise ValueError("Choose worksheets that exist in the uploaded workbook.")
            added = []
            failures = []
            for selection in selections:
                # XLSX import uses the selected sheet and its field locks.
                locks = column_types_by_selection.get(selection) or {}
                # Fingerprint the effective settings for this sheet, rather than
                # just its field locks. Other selected sheets are request batching
                # details and must not change this sheet's identity on a retry.
                options = {key: value for key, value in settings.items()
                           if key not in {"selections", "column_types_by_selection"}}
                options |= {"selection": selection, "column_types": locks}
                fingerprint = settings_fingerprint(options)
                key = f"sheet:{selection}"
                try:
                    if key in receipts:
                        if receipts[key][0] == settings_fingerprint(locks):
                            raise StaleRevision("This worksheet was imported by an earlier version. Reload the page to review completed worksheets before continuing.")
                        dataset = import_result(receipts[key], fingerprint)
                    else:
                        path, frame, diagnostics, warnings = read_upload(token, options)
                        dataset = workspace.add(
                            f"{path.stem} – {selection}{path.suffix}", frame,
                            provenance=import_provenance(path, options, record.digest, diagnostics=diagnostics, warnings=warnings),
                            import_receipt=(token, key, fingerprint, time()),
                        )
                    added.append(dataset)
                except Exception as error:
                    failures.append({"selection": selection, "error": error_message(error)})
            if not failures and not keep_staged:
                forget_upload(token)
            return {"datasets": added, "failures": failures, "pending": token in pending}

    @app.delete("/api/uploads/{token}")
    def discard_upload(token: str):
        with imports_lock:
            forget_upload(token)
        return {"ok": True}

    @app.delete("/api/datasets/{identifier}")
    def delete_dataset(identifier: str):
        if workspace_restoring.is_set():
            raise StaleRevision("Workspace restore is in progress. Retry after it completes.")
        workspace.delete(identifier)
        return {"ok": True}

    @app.post("/api/datasets/{identifier}/rows")
    def rows(identifier: str, options: dict = Body(default={})):
        fields = options.get("fields")
        if fields is not None and (not isinstance(fields, list) or len(fields) > 512
                                   or not all(isinstance(field, str) for field in fields) or len(set(fields)) != len(fields)):
            raise ValueError("Request up to 512 distinct row fields.")
        revision = options.get("revision")
        if revision is not None and (type(revision) is not int or revision < 0):
            raise ValueError("Use a valid dataset revision.")
        if "indices" in options:
            indices = options["indices"]
            if (not isinstance(indices, list) or not 1 <= len(indices) <= 500
                    or not all(type(index) is int and index >= 0 for index in indices) or len(set(indices)) != len(indices)):
                raise ValueError("Request 1–500 distinct source row indices.")
            if revision is None or fields is None:
                raise ValueError("Provide the dataset revision and fields when requesting source rows.")
            return browser_json_data(workspace.row_fields(identifier, revision, indices, fields))
        offset, limit = options.get("offset", 0), options.get("limit", 100)
        if type(offset) is not int or type(limit) is not int or offset < 0 or not 1 <= limit <= 500:
            raise ValueError("Request a page of 1–500 rows and a nonnegative offset.")
        filters = options.get("filters") or []
        if not isinstance(filters, list) or len(filters) > 20 or not all(isinstance(item, dict) for item in filters):
            raise ValueError("Use up to 20 filters.")
        return browser_json_data(workspace.rows(identifier, offset, limit, str(options.get("search") or ""),
                                        filters, options.get("sort"), options.get("descending") is True,
                                        fields=fields, revision=revision))

    @app.get("/api/datasets/{identifier}/previous-cell")
    def previous_cell(identifier: str, revision: int = Query(ge=0), row: int = Query(ge=0), field: str = Query()):
        state, cell = workspace.previous_cell(identifier, revision, row, field)
        if state != "available":
            return {"state": state}
        value, clipping = bounded_preview_cell(cell)
        return {"state": state, "value": value, "clipping": clipping}

    @app.post("/api/datasets/{identifier}/source-cell")
    async def source_cell(request: Request, identifier: str, revision: int = Form(...), row: int = Form(...),
                          field: str = Form(...), file: UploadFile = File(...)):
        try:
            def locate(*, cancel_event):
                reference = workspace.source_cell_reference(identifier, revision, row, field)
                if reference is None:
                    raise ValueError('The current row cannot be aligned with the original import.')
                origin = reference['source']
                if origin.get('format') not in {'csv', 'tsv', 'xlsx'} or not isinstance(origin.get('sha256'), str) or not re.fullmatch(r'[a-fA-F0-9]{64}', origin['sha256']):
                    raise ValueError('Source cell review requires a recorded CSV, TSV, or Excel import.')
                with tempfile.TemporaryDirectory(prefix='datakit-source-cell-', dir=scratch_root) as directory:
                    path = Path(directory) / ('source.' + origin['format'])
                    digest = hashlib.sha256()
                    size = 0
                    with path.open('xb') as output:
                        while chunk := file.file.read(1024 * 1024):
                            if cancel_event.is_set():
                                raise InterruptedError('Source cell review cancelled.')
                            size += len(chunk)
                            if size > MAX_UPLOAD:
                                raise ValueError('Import files up to 256 MiB per file.')
                            digest.update(chunk)
                            output.write(chunk)
                    if digest.hexdigest() != origin['sha256'].lower():
                        raise ValueError('The selected file SHA-256 does not match the imported source.')
                    settings = {key: origin[key] for key in ('selection', 'encoding', 'delimiter', 'infer_types', 'text_columns', 'column_types', 'json_text_columns') if key in origin}
                    frame = read_file(path, **settings, diagnostics=[], warnings=[])
                    if frame.height != reference['rows'] or field not in frame.columns:
                        raise ValueError('The original file records could not be aligned with the import.')
                    value, location = original_source_cell(path, origin, frame, row, field)
                    raw, clipped = bounded_preview_cell(pl.Series('value', [value]))
                    parsed, parsed_clipped = bounded_preview_cell(frame.get_column(field).slice(row, 1))
                    workspace.source_cell_reference(identifier, revision, row, field)
                    return {'source': origin['name'], 'sha256': digest.hexdigest(), 'raw': raw, 'raw_clipping': clipped,
                            'parsed': parsed, 'parsed_clipping': parsed_clipped, 'location': location}
            result = await run_cancelable(request, locate, slots=analysis_slots,
                                          slot_error='Two analysis or preview tasks are already running. Retry when one finishes.')
            return Response(status_code=499) if result is None else result
        finally:
            await file.close()

    @app.get("/api/datasets/{identifier}/history")
    def history(identifier: str):
        return workspace.history(identifier)

    @app.get("/api/datasets/{identifier}/history/{position}/schema")
    def history_snapshot_schema(identifier: str, position: int, revision: int):
        return workspace.history_snapshot_schema(identifier, revision, position)

    @app.get("/api/datasets/{identifier}/history/{position}/row")
    def history_snapshot_row(identifier: str, position: int, revision: int = Query(ge=0), row: int = Query(ge=0),
                             field_offset: int = Query(default=0, ge=0)):
        frame, total = workspace.history_snapshot_row(identifier, revision, position, row, field_offset, IMPORT_PREVIEW_FIELDS)
        fields = []
        for name in frame.columns:
            value, clipping = bounded_preview_cell(frame.get_column(name))
            fields.append({'name': name, 'value': value, 'clipping': clipping})
        end = field_offset + len(fields)
        return {'revision': revision, 'position': position, 'row': row, 'field_offset': field_offset,
                'field_total': total, 'next_field_offset': end if end < total else None, 'fields': fields}

    @app.post("/api/datasets/{identifier}/history/{direction}")
    def move_history(identifier: str, direction: str, options: dict = Body(...)):
        if workspace_restoring.is_set():
            raise StaleRevision("Workspace restore is in progress. Retry after it completes.")
        if direction not in {"undo", "redo"}:
            raise ValueError("Choose undo or redo.")
        return workspace.move(identifier, options.get("revision"), -1 if direction == "undo" else 1)

    async def run_profile(request, identifier, expected, selected, *, include_scope=False):
        def compute(*, cancel_event):
            with workspace.open_analysis_input(identifier, expected) as (source, snapshot):
                schema = source.collect_schema()
                fields = schema.names() if selected is None else selected
                if any(name not in schema for name in fields):
                    raise ValueError('Select an existing field for profiling.')
                summaries = []
                for start in range(0, len(fields), PROFILE_READ_BATCH_FIELDS):
                    if cancel_event.is_set():
                        raise InterruptedError("Analysis cancelled.")
                    try:
                        batch = cs.by_name(*fields[start:start + PROFILE_READ_BATCH_FIELDS])
                        frame = source.select(batch).collect(engine="streaming")
                    except (OSError, pl.exceptions.PolarsError) as error:
                        raise SnapshotUnavailable() from error
                    summaries.extend(profile(frame)["fields"])
                    del frame
                if cancel_event.is_set():
                    raise InterruptedError("Analysis cancelled.")
                result = {"rows": snapshot["rows"], "columns": len(fields), "fields": summaries}
                if include_scope:
                    result.update(revision=snapshot["revision"], total_columns=len(schema))
                return json_data(result)

        result = await run_cancelable(request, compute, slots=analysis_slots,
                                      slot_error="Two analyses are already running. Retry when one finishes.")
        return result if result is not None else Response(status_code=499)

    @app.get("/api/datasets/{identifier}/profile")
    async def dataset_profile(request: Request, identifier: str, revision: int | None = Query(default=None),
                              field: str | None = Query(default=None)):
        return await run_profile(request, identifier, revision, [field] if field is not None else None)

    @app.post("/api/datasets/{identifier}/profile")
    async def dataset_profile_page(request: Request, identifier: str, options: dict = Body(...)):
        expected = revision(options)
        fields = options.get("fields")
        if (not isinstance(fields, list) or not 1 <= len(fields) <= MAX_PROFILE_PAGE_FIELDS
                or any(not isinstance(name, str) for name in fields) or len(set(fields)) != len(fields)):
            raise ValueError("Select between 1 and 32 distinct fields for profiling.")
        return await run_profile(request, identifier, expected, fields, include_scope=True)

    @app.get('/api/datasets/{identifier}/null-summary')
    def dataset_null_summary(identifier: str, revision: int):
        return {'nulls': workspace.null_summary(identifier, revision)}

    @app.post("/api/quality/verify-source")
    def verify_quality_source(expected_sha256: str = Query(), file: UploadFile = File(...)):
        """Hash a selected source once without adding it to the workspace."""
        if not re.fullmatch(r'[a-fA-F0-9]{64}', expected_sha256):
            raise ValueError('Provide a valid SHA-256 value.')
        digest = hashlib.sha256()
        size = 0
        try:
            while chunk := file.file.read(1024 * 1024):
                size += len(chunk)
                if size > MAX_UPLOAD:
                    raise ValueError('Import files up to 256 MiB per file.')
                digest.update(chunk)
        finally:
            file.file.close()
        actual = digest.hexdigest()
        return {'matched': actual == expected_sha256.lower(), 'sha256': actual, 'bytes': size}

    @app.post("/api/datasets/{identifier}/quality")
    def dataset_quality(identifier: str, options: dict = Body(default={})):
        rules, weights = options.get('rules'), options.get('weights')
        saved = options.get('rule_set')
        reference = None
        if saved is not None:
            if not isinstance(saved, dict) or not isinstance(saved.get('id'), str) or type(saved.get('version')) is not int or saved['version'] < 1:
                raise ValueError('Select a saved quality rule set and version.')
            version = workspace.quality_rule_set(saved['id'], saved['version'])
            if settings_fingerprint([rules or [], weights or {}]) != settings_fingerprint([version['rules'], version['weights']]):
                raise StaleRevision('The scan settings do not match the selected quality rule version.')
            reference = {key: version[key] for key in ('id', 'name', 'version')}
        frame, source = workspace.quality_input(identifier, options.get('revision'))
        revision = source['dataset']['revision']
        report = validate(frame, rules, weights, include_rule_indices=True)
        settings = settings_fingerprint([rules, weights])
        for issue in report['issues']:
            issue['evidence_token'] = preview_token('quality-evidence', identifier, [settings, issue], revision)
        return json_data(report | {'revision': revision, 'source': source, 'rule_set': reference,
                                   'engine_version': __version__, 'engine_origin': version_info()['origin']})

    def quality_evidence_issue(identifier, options):
        issue = options.get('scan_issue')
        if issue is None:
            return None
        if not isinstance(issue, dict) or issue.get('id') != options.get('issue_id') or type(options.get('revision')) is not int:
            raise ValueError('Select an issue from the current quality scan.')
        descriptor = {key: value for key, value in issue.items() if key != 'evidence_token'}
        settings = settings_fingerprint([options.get('rules'), options.get('weights')])
        expected = preview_token('quality-evidence', identifier, [settings, descriptor], options['revision'])
        if not matches_preview(issue.get('evidence_token'), expected):
            raise StaleRevision('The quality evidence changed or expired. Scan the dataset again.')
        return descriptor

    @app.get("/api/quality-rule-sets")
    def quality_rule_sets():
        return workspace.list_quality_rule_sets()

    def save_quality_rules(options, identifier=None):
        dataset_id = options.get("dataset_id")
        if not isinstance(dataset_id, str):
            raise ValueError("Choose a dataset to validate these rules against.")
        rules = options.get("rules", [])
        weights = options.get("weights", {})
        if not isinstance(rules, list) or len(rules) > 500 or not isinstance(weights, dict):
            raise ValueError("Provide up to 500 quality rules and a weight object.")
        expected_version = options.get('expected_version')
        if expected_version is not None and (type(expected_version) is not int or expected_version < 1):
            raise ValueError('Quality rule versions start at 1.')
        validate(workspace.frame(dataset_id, options.get("revision")), rules, weights, include_field_profiles=False)
        try:
            return workspace.save_quality_rule_set(options.get("name"), rules, weights, identifier, expected_version=expected_version)
        except sqlite3.IntegrityError as error:
            raise ValueError("A saved quality rule set already uses that name.") from error

    @app.post("/api/quality-rule-sets")
    def create_quality_rule_set(options: dict = Body(...)):
        return save_quality_rules(options)

    @app.get("/api/quality-rule-sets/{identifier}")
    def get_quality_rule_set(identifier: str):
        return workspace.quality_rule_set(identifier)

    @app.put("/api/quality-rule-sets/{identifier}")
    def update_quality_rule_set(identifier: str, options: dict = Body(...)):
        return save_quality_rules(options, identifier)

    @app.get("/api/quality-rule-sets/{identifier}/versions/{version}")
    def quality_rule_set_version(identifier: str, version: int):
        if version < 1:
            raise ValueError("Quality rule versions start at 1.")
        return workspace.quality_rule_set(identifier, version)

    @app.post("/api/datasets/{identifier}/quality/issues")
    def quality_issue(identifier: str, options: dict = Body(...)):
        issue = quality_evidence_issue(identifier, options)
        frame = workspace.frame(identifier, options.get("revision"))
        return browser_json_data(quality_issue_rows(
            frame, options.get("rules"), options.get("issue_id"), options.get("offset", 0), options.get("limit", 100),
            resolved_issue=issue,
        ))

    @app.post("/api/datasets/{identifier}/quality/issues/source")
    def quality_issue_source(identifier: str, options_json: str = Form(...), file: UploadFile = File(...)):
        """Resolve evidence to a verified original file without retaining it."""
        try:
            options = json.loads(options_json)
        except (ValueError, TypeError) as error:
            raise ValueError('Provide valid quality evidence settings.') from error
        if not isinstance(options, dict) or not isinstance(options.get('scan_issue'), dict):
            raise ValueError('Select an issue from the current quality scan.')
        issue = quality_evidence_issue(identifier, options)
        frame, reference = workspace.quality_input(identifier, options.get('revision'))
        origin = reference.get('import_source') if reference.get('is_import_snapshot') else None
        if not isinstance(origin, dict) or origin.get('format') not in {'csv', 'tsv', 'xlsx'}:
            raise ValueError('Source locations require an original CSV, TSV, or Excel import snapshot.')
        expected = origin.get('sha256')
        if not isinstance(expected, str) or not re.fullmatch(r'[a-fA-F0-9]{64}', expected):
            raise ValueError('The import source has no valid recorded SHA-256.')
        with tempfile.TemporaryDirectory(prefix='datakit-quality-location-') as directory:
            source_path = Path(directory) / ('source.' + origin['format'])
            digest = hashlib.sha256()
            size = 0
            try:
                with source_path.open('xb') as output:
                    while chunk := file.file.read(1024 * 1024):
                        size += len(chunk)
                        if size > MAX_UPLOAD:
                            raise ValueError('Import files up to 256 MiB per file.')
                        digest.update(chunk)
                        output.write(chunk)
            finally:
                file.file.close()
            if digest.hexdigest() != expected.lower():
                raise ValueError('The selected file SHA-256 does not match the imported source.')
            read_options = {key: origin[key] for key in ('selection', 'encoding', 'delimiter', 'infer_types', 'text_columns', 'column_types', 'json_text_columns') if key in origin}
            reproduced = read_file(source_path, **read_options, diagnostics=[], warnings=[])
            if frame.estimated_size() + reproduced.estimated_size() > MAX_PROCESSING_BYTES:
                raise ProcessingLimit('Source location verification exceeds the processing size limit.')
            if not frame.equals(reproduced):
                raise ValueError('The imported snapshot differs from the original file with its recorded settings.')
            evidence = quality_issue_rows(frame, options.get('rules'), options.get('issue_id'), options.get('offset', 0),
                                          options.get('limit', 100), resolved_issue=issue)
            locations = quality_source_locations(source_path, origin, frame, [row[0] for row in evidence['rows']], issue.get('column'))
        if workspace.get(identifier)['revision'] != options.get('revision'):
            raise StaleRevision('The dataset changed. Refresh and preview the operation again.')
        return {'revision': options['revision'], 'issue_id': options['issue_id'], 'offset': evidence['offset'],
                'total': evidence['total'], 'locations': locations, 'source_sha256': expected.lower()}

    async def export_jsonl(request, options, name, produce_rows, normalize, *, job=None, context=None, expected_file=None):
        delivery = options.get("delivery", "response")
        if delivery not in ("response", "download"):
            raise ValueError("Choose a report export delivery method.")
        operation_id = options.get("operation_id")
        if operation_id is not None and (not isinstance(operation_id, str) or len(operation_id) != 32
                                         or any(char not in "0123456789abcdef" for char in operation_id)):
            raise ValueError("Invalid report operation ID.")
        try:
            token, path = report_downloads.reserve(name)
        except DownloadCapacityError as error:
            raise HTTPException(status_code=429, detail=str(error)) from error

        cancel_event = job['cancel_event'] if job is not None else Event()

        def write_report(*, cancel_event):
            deadline = monotonic() + REPORT_TIMEOUT_SECONDS

            def check_cancel():
                if cancel_event.is_set():
                    raise InterruptedError("Report export cancelled.")
                if monotonic() >= deadline:
                    raise TimeoutError("Report export exceeded the 120-second limit. Narrow the results and retry.")

            check_cancel()
            if job is not None:
                with pipeline_jobs_lock:
                    check_cancel()
                    job.update(state='running', phase='exporting comparison', progress=1)
                    persist_pipeline_job(job)
            rows = 0
            digest = hashlib.sha256() if job is not None or context is not None or expected_file is not None else None
            with path.open("xb") as target:
                output = BoundedOutput(target, MAX_REPORT_BYTES,
                                       "Report export exceeds the file size limit. Narrow the results and retry.")
                for row in produce_rows(check_cancel):
                    check_cancel()
                    if rows >= MAX_REPORT_ROWS:
                        raise ExportSizeLimit("Report export exceeds the row limit. Narrow the results and retry.")
                    encoded = jsonl_record(row, normalize)
                    output.write(encoded)
                    if digest is not None:
                        digest.update(encoded)
                    rows += 1
                    if operation_id and (rows == 1 or rows % 256 == 0):
                        with report_progress_lock:
                            if operation_id in report_progress:
                                report_progress[operation_id].update(rows=rows, bytes=target.tell())
                check_cancel()
                return {"rows": rows, "bytes": target.tell(), **({'sha256': digest.hexdigest()} if digest is not None else {})}

        handed_off = False
        registered = False
        try:
            if operation_id:
                with report_progress_lock:
                    if operation_id in report_progress:
                        raise StaleRevision("This report export is already running.")
                    report_progress[operation_id] = {"rows": 0, "bytes": 0, "cancel_event": cancel_event}
                    registered = True
            result = await run_cancelable(
                request, write_report, slots=report_slots,
                slot_error="Two report exports are already running. Retry when one finishes.", cancel_event=cancel_event,
            )
            if result is None:
                return Response(status_code=499)
            if expected_file is not None and any(result.get(key) != expected_file.get(key) for key in ('rows', 'bytes', 'sha256')):
                raise ValueError('The regenerated comparison differs from the original receipt. Run the comparison again; do not treat it as the original file.')
            with report_progress_lock:
                if cancel_event.is_set():
                    raise InterruptedError("Report export cancelled.")
                if delivery == "download":
                    report_downloads.publish(token)
                    response = {"download_token": token, "filename": path.name, **result}
                    if context is not None:
                        response['context'] = json_data(context | {'file': {'filename': path.name, **result}})
                else:
                    response = report_downloads.response(token, ready_only=False)
                if job is not None:
                    with pipeline_jobs_lock:
                        if cancel_event.is_set():
                            raise InterruptedError('Report export cancelled.')
                        receipt = {'schema_version': 1, 'change_encoding_version': 2, 'receipt_type': 'datakit.comparison_export', 'engine_version': __version__, 'engine_identity': ENGINE_IDENTITY, 'filename': path.name, 'rows': result['rows'], 'bytes': result['bytes'],
                                   'sha256': result['sha256'], 'input_versions': job['input_versions'],
                                   'inputs': {key: value for key, value in options.items() if key not in {'operation_id', 'delivery'}}}
                        schema_document = {'schema_version': 1, 'input_schemas': job['comparison_input_schemas']}
                        receipt['input_schema_sha256'] = json_digest(schema_document)
                        if job.get('comparison_replay') is not None:
                            with_replay = receipt | {'replay': job['comparison_replay']}
                            if preview_json_size(with_replay) <= MAX_COMPARISON_RECEIPT_BYTES:
                                receipt = with_replay
                        with_schema = receipt | {'input_schemas': schema_document['input_schemas']}
                        if preview_json_size(with_schema) <= MAX_COMPARISON_RECEIPT_BYTES:
                            receipt = with_schema
                        review_document = {'schema_version': 1, 'input_reviews': job['comparison_input_reviews']}
                        with_review_hash = receipt | {'input_review_sha256': json_digest(review_document)}
                        if preview_json_size(with_review_hash) <= MAX_COMPARISON_RECEIPT_BYTES:
                            receipt = with_review_hash
                            with_reviews = receipt | {'input_reviews': review_document['input_reviews']}
                            if preview_json_size(with_reviews) <= MAX_COMPARISON_RECEIPT_BYTES:
                                receipt = with_reviews
                        if preview_json_size(receipt) > MAX_COMPARISON_RECEIPT_BYTES:
                            raise ValueError('Comparison export receipt exceeds the size limit. Use shorter field names or filters.')
                        finish_comparison_job(job, 'succeeded', 'complete', result={'comparison_export_receipt': receipt, 'comparison_input_schema': schema_document,
                                                                                    'comparison_input_reviews': review_document,
                                                                                    'comparison_snapshot_keys': job['comparison_snapshot_keys']})
                handed_off = True
                if registered:
                    report_progress.pop(operation_id, None)
                    registered = False
            return response
        finally:
            if not handed_off:
                report_downloads.discard(token)
            if registered:
                with report_progress_lock:
                    report_progress.pop(operation_id, None)

    @app.get("/api/report-downloads/{operation_id}/progress")
    def get_report_progress(operation_id: str):
        with report_progress_lock:
            progress = report_progress.get(operation_id)
            if progress is None:
                raise HTTPException(status_code=404, detail="Report export progress is no longer available.")
            return {"rows": progress["rows"], "bytes": progress["bytes"], "cancelling": progress["cancel_event"].is_set()}

    @app.post("/api/report-downloads/{operation_id}/cancel")
    def cancel_report(operation_id: str):
        with report_progress_lock:
            progress = report_progress.get(operation_id)
            if progress is None:
                raise HTTPException(status_code=404, detail="Report export already finished or is unavailable.")
            progress["cancel_event"].set()
            return {"cancelling": True}

    @app.get("/api/report-downloads/{token}")
    def download_report(token: str):
        response = report_downloads.response(token)
        if response is None:
            raise HTTPException(status_code=404, detail="This report download has expired or was already used. Export again.")
        return response

    @app.delete("/api/report-downloads/{token}", status_code=204)
    def discard_report_download(token: str):
        report_downloads.discard(token, ready_only=True)
        return Response(status_code=204)

    @app.post("/api/datasets/{identifier}/quality/issues/export")
    async def export_quality_issue(request: Request, identifier: str, options: dict = Body(...)):
        issue_id = options.get("issue_id")
        if type(issue_id) is not int or issue_id < 0:
            raise ValueError("Select a quality issue")
        issue = quality_evidence_issue(identifier, options)

        def evidence(check_cancel):
            frame = workspace.frame(identifier, options.get("revision"))
            check_cancel()
            return iter_quality_issue_rows(frame, options.get("rules"), issue_id, check_cancel=check_cancel, resolved_issue=issue)

        return await export_jsonl(request, options, f"quality-issue-{issue_id}.jsonl", evidence, browser_json_data)

    def run_analysis(identifier, expected, options, check_cancel, *, full=False, metadata=None):
        with workspace.open_analysis_input(identifier, expected) as (source, snapshot):
            check_cancel()
            frame = source
            condition = options.get("filter")
            if condition:
                if not isinstance(condition, dict):
                    raise ValueError("Choose a valid chart filter.")
                operator = condition.get("operator")
                frame = frame.filter(filter_expression(
                    source.collect_schema(), condition.get("field"), "eq" if operator == "equals" else operator,
                    condition.get("value"),
                ))
            matched_rows = snapshot["rows"]
            if condition and (not full or metadata is not None):
                matched_rows = frame.select(pl.len()).collect(engine="streaming").item()
            result = analyze(frame, options, _full_frame=full, _matched_rows=matched_rows, _check_cancel=check_cancel,
                             _metadata=metadata)
            if full:
                if metadata is not None:
                    metadata.update({'source_rows': snapshot['rows'], 'matched_rows': matched_rows,
                                     'result_rows': result.height, 'calculation': 'all_matching_rows'})
                return result
        mode = options.get("mode", "raw")
        if mode in {"raw", "scatter"}:
            result["rows"] = browser_json_data(result["rows"])
        result["scope"] = {
            "revision": snapshot["revision"], "source_rows": snapshot["rows"],
            "matched_rows": matched_rows, "returned_rows": len(result.get("rows", [])),
            "result_limit": options.get("limit", 200),
            "calculation": "first_matching_rows" if mode == "raw" else "all_matching_rows",
        }
        if mode in {"histogram", "boxplot"}:
            result["scope"].update({
                "sample_rows": result.pop("sample_rows", 0),
                "sample_policy": "finite_values_all_matching_rows",
            })
        if mode == "scatter":
            result["scope"].update({
                "sample_rows": result.pop("sample_rows"), "eligible_rows": result.pop("eligible_rows"),
                "sample_policy": "evenly_spaced_finite_pairs",
            })
        return json_data(result)

    @app.post("/api/datasets/{identifier}/analysis")
    async def dataset_analysis(request: Request, identifier: str, options: dict = Body(default={})):
        expected = None if options.get("revision") is None else revision(options)

        def compute(*, cancel_event):
            def check_cancel():
                if cancel_event.is_set():
                    raise InterruptedError("Analysis cancelled.")
            return run_analysis(identifier, expected, options, check_cancel)

        result = await run_cancelable(
            request, compute, slots=analysis_slots,
            slot_error="Two analyses are already running. Retry when one finishes.",
        )
        return result if result is not None else Response(status_code=499)

    @app.post("/api/datasets/{identifier}/analysis/export")
    async def export_analysis(request: Request, identifier: str, options: dict = Body(...)):
        if options.get("mode") not in {"frequency", "group", "cross", "pivot"}:
            raise ValueError("Full analysis export supports frequency, group, cross and pivot results.")
        expected = revision(options)
        include_context = options.get('include_context', False)
        if type(include_context) is not bool:
            raise ValueError('Choose whether to include analysis context.')
        if include_context and options.get('delivery', 'response') != 'download':
            raise ValueError('Analysis context requires download delivery.')
        context = ({'schema_version': 1, 'type': 'datakit.analysis_export', 'engine_version': __version__, 'engine_origin': version_info()['origin'],
                    'dataset': {'id': identifier, 'name': workspace.get(identifier)['name'], 'revision': expected},
                    'settings': {key: value for key, value in options.items()
                                 if key not in {'operation_id', 'delivery', 'include_context', 'limit', 'offset'}}}
                   if include_context else None)

        def rows(check_cancel):
            if not analysis_slots.acquire(blocking=False):
                raise HTTPException(status_code=429, detail="Two analyses are already running. Retry when one finishes.")
            try:
                result = run_analysis(identifier, expected, options, check_cancel, full=True, metadata=context)
            finally:
                analysis_slots.release()
            if result.height > MAX_REPORT_ROWS:
                raise ExportSizeLimit("Report export exceeds the row limit. Narrow the results and retry.")
            for batch in result.iter_slices(n_rows=1024):
                check_cancel()
                yield from present_temporals(batch, nested=True, duration=True, all_durations=True).iter_rows(named=True)

        return await export_jsonl(request, options, "analysis-results.jsonl", rows, browser_json_data, context=context)

    def input_id(step):
        return step.get("other_id") or step.get("other")

    def snapshot_for(identifier, expected, steps, *, load_frames=True, check_cancel=None, number_steps=False):
        related = []
        for index, step in enumerate(steps, start=1):
            if not isinstance(step, dict) or step.get('op') not in {'join', 'append'}:
                continue
            secondary = input_id(step)
            if not isinstance(secondary, str) or not secondary:
                if number_steps:
                    raise ValueError(f'Step {index} needs a second input.')
                raise ValueError('Choose a second dataset for every append or join step.')
            related.append(secondary)
        frames, versions = workspace.snapshot_inputs(identifier, expected, related, load_frames=load_frames,
                                                     max_input_bytes=MAX_PROCESSING_BYTES, check_cancel=check_cancel)
        return frames, versions

    def replay_branch(identifier, expected, position=None):
        return history_branch(workspace.replay_history(identifier, expected, position))

    def capture_secondary_recipes(steps, versions):
        """Freeze the secondary recipes while their exact input frames are pinned."""
        keys = dict.fromkeys(input_id(step) for step in steps if isinstance(step, dict) and step.get('op') in {'join', 'append'})
        return {key: replay_branch(key, versions[key]['revision']) for key in keys}

    def recorded_clean_step(step, versions):
        return step | {'_replay': {'secondary': capture_secondary_recipes([step], versions)}}

    def require_current_inputs(versions, kind="pipeline"):
        """Check captured versions while the caller holds the workspace lock."""
        target = "the pipeline" if kind == "pipeline" else "the operation"
        for source in versions:
            try:
                current = workspace.get(source['id'])
            except MissingDataset as error:
                raise StaleRevision(f'A {kind} input was removed. Preview {target} again before applying it.') from error
            if current['revision'] != source['revision']:
                raise StaleRevision(f'A {kind} input changed after preview. Preview {target} again before applying it.')

    def revision(options):
        value = options.get("revision")
        if type(value) is not int or value < 0:
            raise ValueError("Refresh the dataset before applying a change.")
        return value

    @app.post("/api/datasets/{identifier}/duplicate-review")
    async def inspect_duplicates(request: Request, identifier: str, options: dict = Body(...)):
        expected = revision(options)
        group = options.get("group", 0)
        offset = options.get("offset", 0)
        field_offset = options.get("field_offset", 0)
        if type(field_offset) is not int or field_offset < 0:
            raise ValueError("Choose a valid duplicate review page.")
        keys = options.get("keys")

        def inspect(*, cancel_event):
            def check_cancel():
                if cancel_event.is_set():
                    raise InterruptedError("Duplicate review cancelled.")

            frames, _ = workspace.snapshot_inputs(identifier, expected, max_input_bytes=MAX_PROCESSING_BYTES,
                                                  check_cancel=check_cancel)
            frame = frames[identifier]
            result = review_duplicate_group(frame, keys, group=group, offset=offset, limit=IMPORT_PREVIEW_ROWS,
                                            check_cancel=check_cancel)
            fields = frame.columns[field_offset:field_offset + IMPORT_PREVIEW_FIELDS]

            def cells(position, names):
                return [bounded_preview_cell(frame.get_column(name).slice(position - 1, 1)) for name in names]

            if result["group"] is not None:
                page_group = result["group"]
                page_group["key_fields"] = keys[:IMPORT_PREVIEW_FIELDS]
                page_group["key_cells"] = cells(page_group["first_record"], page_group["key_fields"])
                for candidate in page_group["candidates"]:
                    candidate["cells"] = cells(candidate["record"], fields)
            return result | {"fields": fields, "field_count": frame.width, "field_limit": IMPORT_PREVIEW_FIELDS,
                             "candidate_limit": IMPORT_PREVIEW_ROWS, "revision": expected}

        result = await run_cancelable(request, inspect, slots=analysis_slots,
                                      slot_error="Two analysis or preview tasks are already running. Retry when one finishes.")
        return Response(status_code=499) if result is None else result

    @app.post('/api/datasets/{identifier}/duplicate-review/export')
    async def export_duplicate_review(request: Request, identifier: str, options: dict = Body(...)):
        expected = revision(options)
        method = options.get('method')
        if not isinstance(method, str) or method not in {'reviewed', 'reviewed_occurrence'}:
            raise ValueError('Choose a reviewed duplicate decision method.')
        keys, decisions = options.get('keys'), options.get('decisions')

        def records(check_cancel):
            if not analysis_slots.acquire(blocking=False):
                raise HTTPException(status_code=429, detail='Two analysis or preview tasks are already running. Retry when one finishes.')
            try:
                frames, versions = workspace.snapshot_inputs(identifier, expected, max_input_bytes=MAX_PROCESSING_BYTES,
                                                              check_cancel=check_cancel)
                source = versions[identifier]
                key_types = None
                for item in iter_reviewed_records(frames[identifier], keys, decisions, check_cancel,
                                                  require_occurrence=method == 'reviewed_occurrence'):
                    if key_types is None:
                        key_types = {name: str(frames[identifier].schema[name]) for name in keys}
                    yield {'schema_version': 1, 'dataset': {'id': source['id'], 'name': source['name'],
                           'revision': source['revision']}, 'key_fields': keys, 'key_types': key_types,
                           'method': method, **item}
            finally:
                analysis_slots.release()

        return await export_jsonl(request, options, 'duplicate-decisions.jsonl', records, browser_json_data)

    @app.post('/api/datasets/{identifier}/history/{position}/duplicate-review/export')
    async def export_historical_duplicate_review(request: Request, identifier: str, position: int, options: dict = Body(...)):
        expected = revision(options)
        step_index = options.get('pipeline_step')

        def records(check_cancel):
            if not analysis_slots.acquire(blocking=False):
                raise HTTPException(status_code=429, detail='Two analysis or preview tasks are already running. Retry when one finishes.')
            try:
                expected_report = None
                if step_index is None:
                    frame, step, source = workspace.reviewed_history_input(identifier, expected, position,
                        max_input_bytes=MAX_PROCESSING_BYTES, check_cancel=check_cancel)
                else:
                    frames, steps, expected_report, source = workspace.pipeline_review_history_inputs(
                        identifier, expected, position, step_index, max_input_bytes=MAX_PROCESSING_BYTES, check_cancel=check_cancel)
                    frame, _ = run_pipeline(frames[identifier], {'steps': steps[:step_index - 1]},
                                            lambda item: frames[input_id(item)], check_cancel=check_cancel)
                    step = steps[step_index - 1]
                keys = step.get('keys') or step.get('columns')
                method = step['method']
                digest, count = hashlib.sha256(), 0
                for item in iter_reviewed_records(frame, keys, step.get('decisions'), check_cancel,
                                                  require_occurrence=method == 'reviewed_occurrence'):
                    if expected_report is not None:
                        digest.update(jsonl_record(item, browser_json_data))
                        count += 1
                    yield {'schema_version': 1, 'dataset': source, 'key_fields': keys,
                           'key_types': {name: str(frame.schema[name]) for name in keys}, 'method': method, **item}
                if expected_report is not None and (count != expected_report['rows'] or digest.hexdigest() != expected_report['sha256']):
                    raise ValueError('The recovered duplicate decisions differ from the recorded pipeline run. No report was downloaded.')
            finally:
                analysis_slots.release()

        return await export_jsonl(request, options, 'duplicate-decisions.jsonl', records, browser_json_data)

    @app.get("/api/pipeline/schema")
    def pipeline_schema():
        path = Path(__file__).with_name("pipeline-v1.schema.json")
        return json.loads(path.read_text(encoding="utf-8"))

    def transform_clean(identifier, step, frames, *, check_cancel=None):
        other = frames[input_id(step)] if step["op"] in {"join", "append"} else None
        result, report = transform(frames[identifier], step, other, check_cancel=check_cancel)
        no_change = not report["affected"] and step["op"] in {
            "deduplicate", "drop_missing", "fill_missing", "replace", "trim",
            "upper", "lower", "strip_special", "mask", "edit", "edit_by_key",
        }
        preview_only = step["op"] == "outliers" or (step["op"] == "deduplicate" and step.get("method") == "detect")
        return result, report, not (no_change or preview_only)

    @app.post("/api/datasets/{identifier}/clean")
    def clean(identifier: str, options: dict = Body(...)):
        if workspace_restoring.is_set():
            raise StaleRevision("Workspace restore is in progress. Retry after it completes.")
        expected = revision(options)
        step = options.get("step")
        if not isinstance(step, dict) or not isinstance(step.get("op"), str):
            raise ValueError("Choose a cleaning operation.")
        preview = options.get("preview", True)
        job_id = options.get("task_id")
        background = not preview and job_id is not None
        if background:
            if not isinstance(job_id, str) or len(job_id) != 32 or any(char not in "0123456789abcdef" for char in job_id):
                raise ValueError("Invalid cleaning task ID.")
            request_key = settings_fingerprint([identifier, options])
            with pipeline_jobs_lock:
                existing = replay_workspace_task(job_id, request_key, "cleaning")
                if existing is not None:
                    return JSONResponse(pipeline_job_view(existing), status_code=202)

        try:
            with workspace.lock:
                frames, versions = snapshot_for(identifier, expected, [step], load_frames=not background)
                committed_step = recorded_clean_step(step, versions) if not preview and not background else None
        except (StaleRevision, MissingDataset):
            if background:
                with pipeline_jobs_lock:
                    existing = replay_workspace_task(job_id, request_key, "cleaning")
                    if existing is not None:
                        return JSONResponse(pipeline_job_view(existing), status_code=202)
            raise
        input_versions = list(versions.values())
        token = preview_token("clean", identifier, step, input_versions)
        if not preview and options.get("input_versions") != input_versions:
            raise StaleRevision("A cleaning input changed after preview. Preview the operation again before applying it.")

        def verify_preview():
            if not matches_preview(options.get("preview_token"), preview_token("clean", identifier, step, input_versions)):
                raise StaleRevision("Cleaning settings changed after preview. Preview the operation again before applying it.")

        if background:
            def work(job, report_progress):
                def check_cancel():
                    if job["cancel_event"].is_set():
                        raise InterruptedError("Task cancelled before saving changes.")

                report_progress({"completed": 0, "total": 2, "phase": "loading inputs"})
                with workspace.lock:
                    require_current_inputs(input_versions, "cleaning")
                    frozen, frozen_versions = snapshot_for(identifier, expected, [step], check_cancel=check_cancel)
                    recorded = recorded_clean_step(step, frozen_versions)
                report_progress({"completed": 1, "total": 2, "phase": "applying cleaning step"})
                result, report, changed = transform_clean(identifier, step, frozen, check_cancel=check_cancel)
                return result, {"report": report}, recorded if changed else None

            return schedule_workspace_job(identifier, expected, input_versions, verify_preview, work,
                                          job_id=job_id, kind="cleaning", request_key=request_key)
        if not preview:
            verify_preview()
        result, report, changed = transform_clean(identifier, step, frames)
        if preview:
            return json_data({"report": report, "preview": sample(result), "input_versions": input_versions, "preview_token": token})
        if workspace_restoring.is_set():
            raise StaleRevision("Workspace restore started while this operation was running. Preview it again.")
        dataset = workspace.commit(identifier, expected, result, committed_step) if changed else workspace.get(identifier)
        return json_data({"report": report, "dataset": dataset, "input_versions": input_versions})

    def pipeline_job_view(job):
        return {key: job[key] for key in ("id", "state", "progress", "phase", "created_at", "finished_at", "error", "result")}

    def persist_pipeline_job(job):
        workspace.save_pipeline_task(job)

    def execute_workspace_job(job, work):
        def report_progress(progress):
            with pipeline_jobs_lock:
                if job["cancel_event"].is_set():
                    raise InterruptedError("Task cancelled before saving changes.")
                job["progress"] = min(99, round(progress["completed"] / progress["total"] * 100))
                job["phase"] = progress["phase"]
                persist_pipeline_job(job)

        try:
            with pipeline_jobs_lock:
                if job["cancel_event"].is_set():
                    raise InterruptedError("Task cancelled before saving changes.")
                job["state"] = "running"
                persist_pipeline_job(job)
            result, details, step = work(job, report_progress)
            with pipeline_jobs_lock:
                if job["cancel_event"].is_set():
                    raise InterruptedError("Task cancelled before saving changes.")
                details["input_versions"] = job["input_versions"]
                job["result"] = json_data(details)
                job["state"] = "committing"
                job["phase"] = "saving result"
                persist_pipeline_job(job)
            identifier, expected = job["dataset"], job["revision"]
            if step is None:
                dataset = workspace.get(identifier)
                if dataset["revision"] != expected:
                    raise StaleRevision("The dataset changed. Refresh and preview the operation again.")
            else:
                dataset = workspace.commit(identifier, expected, result, step | {
                    "task_id": job["id"], "result_revision": expected + 1,
                })
            with pipeline_jobs_lock:
                job["result"] = json_data(details | {"dataset": dataset})
                job["state"] = "succeeded"
                job["progress"] = 100
                job["phase"] = "complete"
                job["finished_at"] = time()
                try:
                    persist_pipeline_job(job)
                except Exception:
                    # A committed revision can be recovered from its history entry.
                    job["phase"] = "complete; task status could not be saved"
        except Exception as error:
            with pipeline_jobs_lock:
                cancelled = isinstance(error, InterruptedError)
                job["state"] = "cancelled" if cancelled else "failed"
                job["phase"] = job["state"]
                job["error"] = error_message(error)
                job["finished_at"] = time()
                with suppress(OSError, sqlite3.Error):
                    persist_pipeline_job(job)

    def replay_workspace_task(job_id, request_key, kind):
        existing = pipeline_jobs.get(job_id) or workspace.pipeline_task(job_id)
        if existing is not None and (existing["kind"] != kind or existing["request_key"] != request_key):
            raise StaleRevision(f"This {kind} task ID was already used for a different request.")
        return existing

    def schedule_workspace_job(identifier, expected, input_versions, verify_preview, work, *,
                               job_id=None, kind="pipeline", request_key=None):
        job_id = job_id or uuid4().hex
        job = {
            "id": job_id, "kind": kind, "request_key": request_key, "state": "queued",
            "progress": 0, "phase": "queued", "created_at": time(), "finished_at": None,
            "error": None, "result": None, "cancel_event": Event(), "input_versions": input_versions,
            "dataset": identifier, "revision": expected,
        }
        with pipeline_jobs_lock:
            if request_key is not None:
                existing = replay_workspace_task(job_id, request_key, kind)
                if existing is not None:
                    return JSONResponse(pipeline_job_view(existing), status_code=202)
            if workspace_restoring.is_set():
                raise StaleRevision("Workspace restore is in progress. Retry after it completes.")
            verify_preview()
            active = sum(task["kind"] in {"pipeline", "cleaning"} and task["state"] in {"queued", "running", "committing"}
                         for task in pipeline_jobs.values())
            if active >= 2:
                raise HTTPException(status_code=429, detail="Two workspace tasks are already running. Retry when one finishes.")
            finished = [key for key, task in pipeline_jobs.items() if task["state"] in {"succeeded", "failed", "cancelled"}]
            with workspace.lock:
                require_current_inputs(input_versions, kind)
                workspace.delete_pipeline_tasks(old_id for old_id in finished[:-100])
                for old_id in finished[:-100]:
                    pipeline_jobs.pop(old_id, None)
                persist_pipeline_job(job)
                pipeline_jobs[job_id] = job
            try:
                pipeline_executor.submit(execute_workspace_job, job, work)
            except Exception:
                job.update(state="failed", phase="scheduling failed", finished_at=time(),
                           error="The task could not be scheduled. Try again.")
                persist_pipeline_job(job)
                raise
            return JSONResponse(pipeline_job_view(job), status_code=202)

    @app.post("/api/datasets/{identifier}/pipeline")
    async def pipeline(http_request: Request, identifier: str, request: dict = Body(...)):
        if workspace_restoring.is_set():
            raise StaleRevision("Workspace restore is in progress. Retry after it completes.")
        expected = revision(request)
        config = (request.get("options") or {}) | {"steps": request.get("steps", [])}
        steps = config["steps"]
        if not isinstance(steps, list) or len(steps) > 100:
            raise ValueError("A pipeline requires an array of up to 100 steps.")
        if request.get("preview", True):
            operation_id = request.get('operation_id')
            if operation_id is not None and (not isinstance(operation_id, str) or len(operation_id) != 32
                                             or any(char not in '0123456789abcdef' for char in operation_id)):
                raise ValueError('Invalid pipeline preview operation ID.')
            cancelled = Event()

            def preview(*, cancel_event):
                def check_cancel():
                    if cancel_event.is_set():
                        raise InterruptedError('Pipeline cancelled at a safe step boundary.')

                frames, versions = snapshot_for(identifier, expected, steps, check_cancel=check_cancel, number_steps=True)
                result, details = run_pipeline(frames[identifier], config, lambda step: frames[input_id(step)],
                                               cancel_event=cancel_event)
                check_cancel()
                details['input_versions'] = list(versions.values())
                details['preview_token'] = preview_token('pipeline', identifier, config, details['input_versions'])
                return json_data(details | {'preview': sample(result)})

            if operation_id is not None:
                with pipeline_jobs_lock:
                    if operation_id in pipeline_previews:
                        raise StaleRevision('This pipeline preview is already running.')
                    pipeline_previews[operation_id] = cancelled
            try:
                result = await run_cancelable(http_request, preview, slots=analysis_slots, cancel_event=cancelled,
                                              slot_error='Two analysis or preview tasks are already running. Retry when one finishes.')
                return Response(status_code=499) if result is None else result
            finally:
                if operation_id is not None:
                    with pipeline_jobs_lock:
                        pipeline_previews.pop(operation_id, None)

        job_id = request.get('task_id')
        request_key = None
        if job_id is not None:
            if not isinstance(job_id, str) or len(job_id) != 32 or any(char not in '0123456789abcdef' for char in job_id):
                raise ValueError('Invalid pipeline task ID.')
            request_key = settings_fingerprint([identifier, expected, config, request.get('input_versions'), request.get('preview_token')])

        def enqueue():
            if request_key is not None:
                with pipeline_jobs_lock:
                    existing = replay_workspace_task(job_id, request_key, 'pipeline')
                    if existing is not None:
                        return JSONResponse(pipeline_job_view(existing), status_code=202)
            try:
                with workspace.lock:
                    frames, versions = snapshot_for(identifier, expected, steps, number_steps=True)
                    replay_options = {'secondary': capture_secondary_recipes(steps, versions),
                                      'options': recorded_replay_options(config)}
                    if any(isinstance(step, dict) and step.get('op') == 'deduplicate' and step.get('method') in {'reviewed', 'reviewed_occurrence'} for step in steps):
                        positions = {key: workspace.current_snapshot_position(key, version['revision']) for key, version in versions.items()}
                        replay_options['snapshot_bindings'] = {key: workspace.snapshot_key_at_position(key, version['revision'], positions[key])
                                                               for key, version in versions.items()}
                        replay_options['snapshot_inputs'] = {key: version | {'snapshot_position': positions[key]}
                                                             for key, version in versions.items()}
                    input_origins = {key: original_import_handoff(
                        workspace.import_lineage_source(key, version['revision']),
                        workspace.current_snapshot_position(key, version['revision']))
                        for key, version in versions.items()}
            except (StaleRevision, MissingDataset):
                if request_key is not None:
                    with pipeline_jobs_lock:
                        existing = replay_workspace_task(job_id, request_key, 'pipeline')
                        if existing is not None:
                            return JSONResponse(pipeline_job_view(existing), status_code=202)
                raise
            actual_versions = list(versions.values())
            if request.get('input_versions') != actual_versions:
                raise StaleRevision('A pipeline input changed after preview. Preview the pipeline again before applying it.')

            def verify_preview():
                token = preview_token('pipeline', identifier, config, actual_versions)
                if not matches_preview(request.get('preview_token'), token):
                    raise StaleRevision('Pipeline settings changed after preview. Preview the pipeline again before applying it.')

            def work(job, report_progress):
                review_reports = {}
                def capture_review(index, step, frame, check_cancel):
                    method = step.get('method')
                    if step.get('op') != 'deduplicate' or method not in {'reviewed', 'reviewed_occurrence'}:
                        return
                    digest = hashlib.sha256()
                    count = size = 0
                    keys = step.get('keys') or step.get('columns')
                    for record in iter_reviewed_records(frame, keys, step.get('decisions'), check_cancel,
                                                        require_occurrence=method == 'reviewed_occurrence'):
                        line = jsonl_record(record, browser_json_data)
                        count += 1
                        size += len(line)
                        if count > MAX_REPORT_ROWS or size > MAX_REPORT_BYTES:
                            review_reports[str(index)] = None
                            return
                        digest.update(line)
                    review_reports[str(index)] = {'sha256': digest.hexdigest(), 'rows': count}
                result, details = run_pipeline(
                    frames[identifier], config, lambda step: frames[input_id(step)],
                    progress_callback=report_progress, cancel_event=job['cancel_event'], before_step=capture_review,
                )
                gate = details.get('quality_gate')
                if gate and not gate['passed']:
                    score = 'no usable score' if gate['score'] is None else f"{gate['score']:.2f}"
                    raise ValueError(f"Pipeline quality gate failed: {score}; minimum is {gate['minimum_score']}.")
                details['delivery_task'] = job['id']
                details['delivery_context'] = {
                    'identity': pipeline_identity(config),
                    'inputs': [version | {'rows': frames[key].height, 'original_import': input_origins[key]} for key, version in versions.items()],
                    'run_engine_version': __version__, 'run_engine_origin': version_info()['origin'],
                }
                return result, details, {'op': 'pipeline', 'steps': config['steps'], '_replay': replay_options | {'review_reports': review_reports}}

            return schedule_workspace_job(identifier, expected, actual_versions, verify_preview, work,
                                          job_id=job_id, request_key=request_key)

        return await asyncio.to_thread(enqueue)

    @app.delete('/api/pipeline-previews/{operation_id}')
    def cancel_pipeline_preview(operation_id: str):
        with pipeline_jobs_lock:
            pending = pipeline_previews.get(operation_id)
            if pending is None:
                raise MissingDataset('This pipeline preview is no longer running.')
            pending.set()
        return {'phase': 'cancelling'}

    @app.get('/api/jobs')
    def recent_workspace_jobs(task_id: str | None = None):
        if task_id is not None and (not task_id or len(task_id) > 128):
            raise ValueError('Enter a task ID of up to 128 characters.')
        receipts = []
        with pipeline_jobs_lock:
            tasks = workspace.recent_pipeline_tasks() if task_id is None else [workspace.pipeline_task(task_id)]
            for task in tasks:
                if task is None:
                    continue
                task = pipeline_jobs.get(task['id'], task)
                receipt = pipeline_job_view(task)
                result = receipt.pop('result') or {}
                output = result.get('dataset') or {}
                receipts.append(receipt | {
                    'kind': task['kind'], 'dataset_id': task['dataset'], 'input_revision': task['revision'],
                    'input_versions': task['input_versions'], 'output_revision': output.get('revision'),
                    'output_rows': output.get('rows'),
                    'can_download_delivery': task['kind'] == 'pipeline' and task['state'] == 'succeeded'
                    and 'delivery_context' in result,
                    'conversion_filename': (result.get('conversion_receipt') or {}).get('filename'),
                    'has_comparison_receipt': task['kind'] == 'comparison' and task['state'] == 'succeeded' and 'comparison_receipt' in result,
                    'has_comparison_export_receipt': task['kind'] == 'comparison_export' and task['state'] == 'succeeded' and 'comparison_export_receipt' in result,
                    'has_comparison_input_schema': task['kind'] == 'comparison_export' and task['state'] == 'succeeded' and 'comparison_input_schema' in result,
                    'has_comparison_input_reviews': task['kind'] == 'comparison_export' and task['state'] == 'succeeded' and 'comparison_input_reviews' in result,
                    'comparison_input_reviews_bound': 'input_review_sha256' in (result.get('comparison_export_receipt') or {}),
                    'comparison_export_file': (({key: result['comparison_export_receipt'][key] for key in ('filename', 'rows', 'bytes', 'sha256')} |
                        {'can_reproduce': can_reproduce_comparison(result['comparison_export_receipt'])})
                        if task['kind'] == 'comparison_export' and 'comparison_export_receipt' in result else None),
                })
        return receipts

    @app.get("/api/jobs/{job_id}")
    @app.get("/api/pipeline-jobs/{job_id}")
    def get_pipeline_job(job_id: str):
        with pipeline_jobs_lock:
            job = pipeline_jobs.get(job_id) or workspace.pipeline_task(job_id)
            if job is None:
                raise MissingDataset("Workspace task not found or expired.")
            view = pipeline_job_view(job)
        return json_data(view)

    @app.get('/api/jobs/{job_id}/comparison-export-receipt')
    def download_comparison_receipt(job_id: str):
        with pipeline_jobs_lock:
            job = pipeline_jobs.get(job_id) or workspace.pipeline_task(job_id)
            receipt = ((job or {}).get('result') or {}).get('comparison_export_receipt')
            if receipt is None:
                raise MissingDataset('The comparison export receipt is unavailable.')
        # Keep exact JSON numbers and the original replay node digests.
        return JSONResponse(receipt, headers={'Content-Disposition': 'attachment; filename="comparison-export-receipt.json"'})

    @app.get('/api/jobs/{job_id}/comparison-input-schema')
    def download_comparison_input_schema(job_id: str):
        with pipeline_jobs_lock:
            job = pipeline_jobs.get(job_id) or workspace.pipeline_task(job_id)
            document = ((job or {}).get('result') or {}).get('comparison_input_schema')
            if document is None:
                raise MissingDataset('The comparison input schema is unavailable.')
        return JSONResponse(document, headers={'Content-Disposition': 'attachment; filename="comparison-input-schema.json"'})

    @app.get('/api/jobs/{job_id}/comparison-input-reviews')
    def download_comparison_input_reviews(job_id: str):
        with pipeline_jobs_lock:
            job = pipeline_jobs.get(job_id) or workspace.pipeline_task(job_id)
            document = ((job or {}).get('result') or {}).get('comparison_input_reviews')
            if document is None:
                raise MissingDataset('The comparison input review is unavailable.')
        return JSONResponse(document, headers={'Content-Disposition': 'attachment; filename="comparison-input-reviews.json"'})

    @app.post('/api/comparison-exports/summarize')
    async def summarize_uploaded_comparison_export(request: Request, file: UploadFile = File(...)):
        try:
            def compute(*, cancel_event):
                def check_cancel():
                    if cancel_event.is_set():
                        raise InterruptedError('Comparison export summary cancelled.')
                return summarize_comparison_changes(file.file, max_bytes=MAX_REPORT_BYTES, check_cancel=check_cancel)
            result = await run_cancelable(request, compute, slots=conversion_slots,
                                          slot_error='Two conversion or verification tasks are already running. Retry when one finishes.')
            return Response(status_code=499) if result is None else result
        finally:
            await file.close()

    @app.post('/api/conversion-exports/verify')
    async def verify_uploaded_conversion_export(request: Request, receipt_json: str = Form(...), file: UploadFile = File(...)):
        try:
            receipt = read_conversion_receipt(receipt_json)

            def compute(*, cancel_event):
                def check_cancel():
                    if cancel_event.is_set():
                        raise InterruptedError('Conversion verification cancelled.')
                return verify_conversion_export(file.file, receipt, check_cancel=check_cancel)

            result = await run_cancelable(request, compute, slots=conversion_slots,
                                          slot_error='Two conversion or verification tasks are already running. Retry when one finishes.')
            return Response(status_code=499) if result is None else result
        finally:
            await file.close()

    @app.post('/api/comparison-exports/verify')
    async def verify_uploaded_comparison_export(request: Request, receipt_json: str = Form(...), file: UploadFile = File(...)):
        try:
            receipt = read_comparison_receipt(receipt_json)
            def compute(*, cancel_event):
                def check_cancel():
                    if cancel_event.is_set():
                        raise InterruptedError('Comparison export verification cancelled.')
                return verify_comparison_export(file.file, receipt, max_bytes=MAX_REPORT_BYTES, check_cancel=check_cancel)
            result = await run_cancelable(request, compute, slots=conversion_slots,
                                          slot_error='Two conversion or verification tasks are already running. Retry when one finishes.')
            return Response(status_code=499) if result is None else result
        finally:
            await file.close()

    @app.post('/api/comparison-exports/verify-schema')
    async def verify_uploaded_comparison_schema(request: Request, receipt_json: str = Form(...), file: UploadFile = File(...)):
        try:
            receipt = read_comparison_receipt(receipt_json)
            def compute(*, cancel_event):
                chunks = []
                size = 0
                while chunk := file.file.read(1024 * 1024):
                    if cancel_event.is_set():
                        raise InterruptedError('Comparison schema verification cancelled.')
                    size += len(chunk)
                    if size > MAX_REPORT_BYTES:
                        raise ValueError('Choose a comparison input schema of 512 MiB or less.')
                    chunks.append(chunk)
                try:
                    document = read_comparison_schema(b''.join(chunks).decode('utf-8-sig'))
                except (UnicodeError, ValueError) as error:
                    raise ValueError('Choose a valid comparison input schema JSON.') from error
                return verify_comparison_schema(document, receipt)
            result = await run_cancelable(request, compute, slots=conversion_slots,
                                          slot_error='Two conversion or verification tasks are already running. Retry when one finishes.')
            return Response(status_code=499) if result is None else result
        finally:
            await file.close()

    @app.post('/api/comparison-exports/verify-input-review')
    async def verify_uploaded_comparison_input_review(request: Request, receipt_json: str = Form(...), file: UploadFile = File(...)):
        try:
            receipt = read_comparison_receipt(receipt_json)
            def compute(*, cancel_event):
                if cancel_event.is_set():
                    raise InterruptedError('Comparison input review verification cancelled.')
                content = file.file.read(MAX_COMPARISON_RECEIPT_BYTES + 1)
                if len(content) > MAX_COMPARISON_RECEIPT_BYTES:
                    raise ValueError('Choose a comparison input review of 1 MiB or less.')
                try:
                    document = read_comparison_input_reviews(content.decode('utf-8-sig'))
                except (UnicodeError, ValueError) as error:
                    raise ValueError('Choose a valid comparison input review JSON.') from error
                return verify_comparison_input_reviews(document, receipt) | {'input_reviews': document['input_reviews']}
            result = await run_cancelable(request, compute, slots=conversion_slots,
                                          slot_error='Two conversion or verification tasks are already running. Retry when one finishes.')
            return Response(status_code=499) if result is None else result
        finally:
            await file.close()

    @app.post('/api/comparison-exports/reproduce')
    async def reproduce_uploaded_comparison_export(request: Request, receipt_json: str = Form(...), files: list[UploadFile] = File(...)):
        try:
            receipt = read_comparison_receipt(receipt_json)

            def compute(*, cancel_event):
                deadline = monotonic() + REPORT_TIMEOUT_SECONDS

                def check_cancel():
                    if cancel_event.is_set():
                        raise InterruptedError('Comparison export reproduction cancelled.')
                    if monotonic() >= deadline:
                        raise TimeoutError('Comparison reproduction exceeded the 120-second limit.')

                return reproduce_comparison_export(
                    receipt, [file.file for file in files], scratch_root=scratch_root, max_bytes=MAX_REPORT_BYTES,
                    max_rows=MAX_REPORT_ROWS, check_cancel=check_cancel,
                )

            result = await run_cancelable(request, compute, slots=report_slots,
                                          slot_error='Two report exports are already running. Retry when one finishes.')
            return Response(status_code=499) if result is None else result
        finally:
            for file in files:
                await file.close()

    @app.post('/api/deliveries/verify')
    async def verify_uploaded_delivery(request: Request, file: UploadFile = File(...),
                                       expected_sha256: str | None = Form(default=None)):
        def verify(*, cancel_event):
            def check_cancel():
                if cancel_event.is_set():
                    raise InterruptedError('Delivery verification cancelled.')
            if file.file.seek(0, os.SEEK_END) > MAX_CONVERSION_OUTPUT_BYTES:
                raise ProcessingLimit('Choose a delivery ZIP of 512 MiB or less.')
            file.file.seek(0)
            return verify_delivery(file.file, expected_sha256=expected_sha256,
                                   max_output_bytes=MAX_CONVERSION_OUTPUT_BYTES, check_cancel=check_cancel)

        try:
            result = await run_cancelable(request, verify, slots=conversion_slots,
                                          slot_error='Two conversion or verification tasks are already running. Retry when one finishes.')
            return Response(status_code=499) if result is None else result
        finally:
            await file.close()

    @app.post('/api/pipeline-jobs/{job_id}/delivery')
    async def pipeline_delivery(job_id: str, request: Request):
        with pipeline_jobs_lock:
            job = pipeline_jobs.get(job_id) or workspace.pipeline_task(job_id)
            if job is None:
                raise MissingDataset('Workspace task not found or expired.')
            result = job['result'] or {}
            context = result.get('delivery_context')
            if job['kind'] != 'pipeline' or job['state'] != 'succeeded' or context is None:
                raise StaleRevision('Apply a pipeline to prepare a delivery archive.')
        output = result['dataset']
        policy = result.get('output_policy')
        settings = {'path': policy} if isinstance(policy, str) else dict(policy or {})
        configured_name = settings.pop('path', None)
        settings['format'] = _format(Path(configured_name or 'result.parquet'), settings.get('format'))
        if settings['format'] not in EXPORT_FORMATS:
            raise ValueError('Choose CSV, TSV, JSON, JSONL, XLSX or Parquet.')

        def prepare(*, cancel_event):
            def check_cancel():
                if cancel_event.is_set():
                    raise InterruptedError('Delivery export cancelled.')
            frame = workspace.pipeline_output_frame(output['id'], job_id, output['revision'])
            check_cancel()
            write_delivery(archive, frame, settings, inputs=context['inputs'],
                           identity=context['identity'] | {'result_revision': output['revision'],
                                                           'run_engine_version': context.get('run_engine_version'),
                                                           'run_engine_origin': context.get('run_engine_origin')},
                           result=result, max_bytes=MAX_CONVERSION_OUTPUT_BYTES, check_cancel=check_cancel)
            return archive

        token, placeholder = reserve_conversion()
        archive = placeholder.with_name('datakit-delivery.zip')
        handed_off = False
        try:
            ready = await run_cancelable(request, prepare, slots=conversion_slots,
                                         slot_error='Two conversion tasks are already running. Retry when one finishes.')
            if ready is None:
                return Response(status_code=499)
            receipt = {'download_token': token, 'filename': ready.name, 'bytes': ready.stat().st_size}
            conversion_downloads.set_output(token, ready)
            conversion_downloads.publish(token)
            handed_off = True
            return receipt
        finally:
            if not handed_off:
                conversion_downloads.discard(token)

    @app.delete("/api/jobs/{job_id}")
    @app.delete("/api/pipeline-jobs/{job_id}")
    def cancel_pipeline_job(job_id: str):
        with pipeline_jobs_lock:
            job = pipeline_jobs.get(job_id) or workspace.pipeline_task(job_id)
            if job is None:
                raise MissingDataset("Workspace task not found or expired.")
            if job["state"] in {"committing", "succeeded"}:
                raise StaleRevision("The task has reached its commit boundary and can no longer be cancelled.")
            if job["state"] in {"failed", "cancelled"}:
                return json_data(pipeline_job_view(job))
            if "cancel_event" not in job:
                raise StaleRevision("This task was interrupted by a service restart and cannot resume.")
            job["cancel_event"].set()
            job["phase"] = "cancelling at the next safe boundary"
            persist_pipeline_job(job)
            return json_data(pipeline_job_view(job))

    @app.get("/api/datasets/{identifier}/conversion")
    def conversion(identifier: str, format: str, fields: list[str] | None = Query(default=None)):
        frame = workspace.frame(identifier)
        if fields:
            frame = frame.select(fields)
        return json_data(conversion_info(frame, format) | {"preview": sample(frame, limit=5)})

    def conversion_input_revisions(settings, ids):
        requested = settings.get("input_versions")
        if requested is None:
            versions = [{"id": identifier, "revision": workspace.get(identifier)["revision"]} for identifier in ids]
        else:
            if not isinstance(requested, list) or len(requested) != len(ids):
                raise ValueError("Provide the revision of every selected dataset.")
            versions = requested
        by_id = {}
        for item in versions:
            if (not isinstance(item, dict) or not isinstance(item.get("id"), str)
                    or type(item.get("revision")) is not int or item["id"] in by_id):
                raise ValueError("Each input version needs one unique dataset ID and integer revision.")
            by_id[item["id"]] = item["revision"]
        if set(by_id) != set(ids):
            raise ValueError("Input versions must match the selected datasets.")
        return by_id

    def conversion_sources(settings, ids, cancel_event=None, *, recorded_snapshots=None):
        by_id = conversion_input_revisions(settings, ids)
        mappings = settings.get('field_mappings') or {}
        if not isinstance(mappings, dict) or set(mappings) - set(ids):
            raise ValueError('Field mappings must reference selected datasets.')
        fields = settings.get('fields')
        if fields is not None:
            if not isinstance(fields, list) or not fields or any(not isinstance(name, str) for name in fields):
                raise ValueError('Select at least one output field.')
            if len(set(fields)) != len(fields):
                raise ValueError('Export fields must be unique')
        selected = set(fields) if fields is not None else None

        def check_cancel():
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError('Conversion cancelled.')

        with ExitStack() as snapshots:
            plans = []
            labels = {}
            snapshot_keys = {}
            merged_names = set()
            for identifier in ids:
                check_cancel()
                item = workspace.get(identifier)
                snapshot_context = (workspace.open_recorded_analysis_input(identifier, recorded_snapshots[identifier])
                                    if recorded_snapshots is not None else workspace.open_analysis_input(identifier, by_id[identifier]))
                source, snapshot = snapshots.enter_context(snapshot_context)
                snapshot_keys[identifier] = snapshot['snapshot_key']
                labels[identifier] = item['name']
                names = source.collect_schema().names()
                mapping = mappings.get(identifier, {})
                if not isinstance(mapping, dict) or any(not isinstance(key, str) or not isinstance(value, str) or not value.strip() for key, value in mapping.items()):
                    raise ValueError('Each field mapping needs a source and a nonempty output name.')
                if set(mapping) - set(names):
                    raise ValueError(f'{item["name"]}: a mapped source field no longer exists.')
                by_target = {mapping.get(name, name): name for name in names}
                if len(by_target) != len(names):
                    raise ValueError(f'{item["name"]}: output field names must be unique within each dataset.')
                merged_names.update(by_target)
                if selected is not None and not settings.get('merge') and (missing := selected - by_target.keys()):
                    raise ValueError(f'{item["name"]} does not contain selected field(s): {", ".join(sorted(missing))}.')
                plans.append((item['name'], source, snapshot['rows'], by_target))

            if selected is not None and (missing := selected - merged_names):
                raise ValueError(f'merged does not contain selected field(s): {", ".join(sorted(missing))}.')
            row_marker = '__datakit_conversion_row'
            while row_marker in merged_names:
                row_marker += '_'
            frames = []
            decoded = 0
            for name, source, row_count, by_target in plans:
                check_cancel()
                output_names = by_target if fields is None else [field for field in fields if field in by_target]
                if fields is None and not by_target:
                    frame = source.collect(engine='streaming')
                elif output_names:
                    frame = source.select(cs.by_name(by_target[field]).as_expr().alias(field) for field in output_names).collect(engine='streaming')
                else:
                    # Keep the rows from inputs that contribute no selected column to a merged result.
                    frame = pl.DataFrame({row_marker: pl.repeat(None, row_count, eager=True)})
                decoded += frame.estimated_size()
                if decoded > MAX_PROCESSING_BYTES:
                    raise ProcessingLimit('Conversion inputs exceed the processing size limit. Select fewer fields or datasets.')
                frames.append((name, frame))
        return frames, [{"id": identifier, "revision": by_id[identifier]} for identifier in ids], labels, snapshot_keys

    def conversion_output(frames, settings):
        if not settings.get('merge'):
            return frames, []
        merged, warnings = merge_frames(frames)
        if settings.get('fields'):
            merged = merged.select(cs.by_name(*settings['fields']))
        if merged.estimated_size() > MAX_PROCESSING_BYTES:
            raise ProcessingLimit('Merged conversion exceeds the processing size limit. Select fewer fields or datasets.')
        return [('merged', merged)], warnings

    def conversion_settings(settings):
        return {key: settings.get(key) for key in (
            'ids', 'format', 'merge', 'fields', 'encoding', 'delimiter', 'split_rows', 'formula_safe', 'field_mappings'
        )}

    def reserve_conversion():
        try:
            return conversion_downloads.reserve("output")
        except DownloadCapacityError as error:
            raise HTTPException(status_code=429, detail=str(error)) from error

    @app.post('/api/jobs/{job_id}/conversion-download')
    async def recover_conversion_download(job_id: str, request: Request):
        with pipeline_jobs_lock:
            job = pipeline_jobs.get(job_id) or workspace.pipeline_task(job_id)
            receipt = ((job or {}).get('result') or {}).get('conversion_receipt')
            if not job or job['kind'] != 'conversion' or job['state'] != 'succeeded' or not receipt:
                raise MissingDataset('A completed conversion receipt is required to recover the file.')
            manifest = receipt.get('manifest') or {}
            settings = dict(manifest.get('settings') or {})
            versions = manifest.get('input_versions') or []
            recorded_files = manifest.get('files') or []
            ids = settings.get('ids')
            if (not isinstance(ids, list) or not ids or not isinstance(versions, list)
                    or len(versions) != len(ids) or not isinstance(recorded_files, list) or not recorded_files
                    or any(not isinstance(item, dict) or not isinstance(item.get('name'), str)
                           or not isinstance(item.get('sha256'), str) for item in recorded_files)):
                raise ValueError('This conversion receipt does not contain enough information to recover the file.')
            names = {item['id']: item['name'] for item in versions
                     if isinstance(item, dict) and isinstance(item.get('id'), str) and isinstance(item.get('name'), str)}
            if set(names) != set(ids):
                raise ValueError('This conversion receipt does not contain enough information to recover the file.')
            settings['input_versions'] = versions
            timestamp_value = manifest.get('xlsx_timestamp')
            if timestamp_value is not None:
                try:
                    if (not isinstance(timestamp_value, str) or not isinstance(settings.get('format'), str)
                            or settings['format'].lower() != 'xlsx'):
                        raise ValueError()
                    xlsx_timestamp = datetime.fromisoformat(timestamp_value)
                    if xlsx_timestamp.utcoffset() is None or not 1980 <= xlsx_timestamp.astimezone(timezone.utc).year <= 2107:
                        raise ValueError()
                except (ValueError, OverflowError):
                    raise ValueError('This conversion receipt contains an invalid XLSX timestamp.') from None
            else:
                xlsx_timestamp = None
            recorded_snapshots = manifest.get('snapshot_keys')
            if recorded_snapshots is not None and (not isinstance(recorded_snapshots, dict)
                    or set(recorded_snapshots) != set(ids)
                    or not all(isinstance(value, str) for value in recorded_snapshots.values())):
                raise ValueError('This conversion receipt does not contain enough information to recover the file.')

        token, placeholder = reserve_conversion()
        handed_off = False
        try:
            def prepare(*, cancel_event):
                frames, _, _, _ = conversion_sources(settings, ids, cancel_event, recorded_snapshots=recorded_snapshots)
                frames = [(names[identifier], frame) for identifier, (_, frame) in zip(ids, frames)]
                frames, warnings = conversion_output(frames, settings)
                if warnings and settings.get('allow_lossy') is not True:
                    raise ValueError('The recorded conversion did not accept the current merge warnings. Preview and export again.')
                regenerated = []
                path = write_conversion_files(frames, settings | {'fields': None}, placeholder.parent,
                                              cancel_event=cancel_event, receipt_files=regenerated,
                                              xlsx_timestamp=xlsx_timestamp,
                                              schema_names={item['name'] for item in recorded_files if 'field_schema' in item})
                if regenerated != recorded_files or path.name != receipt.get('filename'):
                    raise ValueError('The regenerated conversion differs from the original receipt. Preview and export again; do not treat it as the original file.')
                return path

            ready = await run_cancelable(request, prepare, slots=conversion_slots,
                                         slot_error='Two conversion tasks are already running. Retry when one finishes.')
            if ready is None:
                return Response(status_code=499)
            conversion_downloads.set_output(token, ready)
            conversion_downloads.publish(token)
            handed_off = True
            return {'download_token': token, 'filename': ready.name, 'bytes': ready.stat().st_size}
        finally:
            if not handed_off:
                conversion_downloads.discard(token)

    @app.post("/api/datasets/{identifier}/export")
    def export_dataset(identifier: str, settings: dict = Body(default={})):
        if settings.get("fields") == []:
            raise ValueError("Select at least one output field.")
        token, placeholder = reserve_conversion()
        try:
            frames = [(workspace.get(identifier)["name"], workspace.frame(identifier, settings.get("revision")))]
            path = write_conversion_files(frames, settings, placeholder.parent)
            conversion_downloads.set_output(token, path)
            return conversion_downloads.response(token, ready_only=False)
        except BaseException:
            conversion_downloads.discard(token)
            raise

    @app.post("/api/convert")
    async def convert(request: Request, settings: dict = Body(...)):
        ids = settings.get("ids")
        if not isinstance(ids, list) or not 1 <= len(ids) <= 30 or not all(isinstance(identifier, str) for identifier in ids):
            raise ValueError("Select 1–30 datasets.")
        if len(set(ids)) != len(ids):
            raise ValueError("Select each dataset only once.")
        delivery = settings.get("delivery", "response")
        if delivery not in ("response", "download"):
            raise ValueError("Choose a conversion export delivery method.")
        operation_id = settings.get('operation_id')
        if operation_id is not None and (not isinstance(operation_id, str) or len(operation_id) != 32 or any(char not in '0123456789abcdef' for char in operation_id)):
            raise ValueError('Invalid conversion operation ID.')

        job = None
        cancel_event = Event()
        if operation_id:
            with pipeline_jobs_lock, conversion_progress_lock:
                if operation_id in conversion_progress:
                    raise StaleRevision('This conversion operation is already running.')
                if delivery == "download":
                    if workspace_restoring.is_set():
                        raise StaleRevision("Workspace restore is in progress. Retry after it completes.")
                    if operation_id in pipeline_jobs or workspace.pipeline_task(operation_id) is not None:
                        raise StaleRevision("This conversion operation ID was already used. Check workspace task history.")
                    selected = conversion_input_revisions(settings, ids)
                    primary = ids[0]
                    _, inputs = workspace.snapshot_inputs(primary, selected[primary], ids[1:], load_frames=False,
                                                         additional_revisions=selected)
                    job = {
                        "id": operation_id, "kind": "conversion", "state": "running", "progress": 0,
                        "phase": "loading inputs", "created_at": time(), "result": None, "error": None,
                        "input_versions": list(inputs.values()), "dataset": primary, "revision": selected[primary],
                        "finished_at": None, "cancel_event": cancel_event,
                    }
                    settings = settings | {"input_versions": [{"id": item, "revision": selected[item]} for item in ids]}
                    persist_pipeline_job(job)
                    pipeline_jobs[operation_id] = job
                conversion_progress[operation_id] = {'phase': 'loading', 'completed': 0, 'total': 0, 'cancel_event': cancel_event}

        def finish_conversion(state, phase, *, receipt=None, error=None):
            if job is not None:
                with pipeline_jobs_lock:
                    job.update(state=state, phase=phase, error=error, finished_at=time(),
                               result={"conversion_receipt": receipt} if receipt is not None else None)
                    if state == "succeeded":
                        job["progress"] = 100
                    persist_pipeline_job(job)

        def report(phase, completed=0, total=0):
            if operation_id:
                with conversion_progress_lock:
                    entry = conversion_progress.get(operation_id)
                    if entry is not None and not entry['cancel_event'].is_set():
                        entry.update(phase=phase, completed=completed, total=total)
            if job is not None:
                labels = {'loading': 'loading inputs', 'merging': 'merging inputs',
                          'writing': 'writing conversion files', 'packing': 'packing conversion files'}
                with pipeline_jobs_lock:
                    if not cancel_event.is_set():
                        job["phase"] = labels[phase]
                        if total:
                            base, length = (75, 24) if phase == 'packing' else (10, 65)
                            job["progress"] = base + int(length * completed / total)

        def convert_files(*, cancel_event):
            report('loading')
            frames, versions, labels, snapshot_keys = conversion_sources(settings, ids, cancel_event)
            token = preview_token('conversion', 'batch', conversion_settings(settings), versions)
            if not matches_preview(settings.get('preview_token'), token):
                raise StaleRevision("Conversion settings or inputs changed after preview. Preview again before exporting.")
            if settings.get("merge"):
                report('merging')
            frames, merge_warnings = conversion_output(frames, settings)
            if merge_warnings and settings.get("allow_lossy") is not True:
                raise ValueError("Merging fields with different types may change values. Preview the merge and explicitly accept the warning to continue.")
            files = [] if delivery == 'download' else None
            xlsx_timestamp = datetime.now(timezone.utc).replace(microsecond=0) if str(settings.get('format', '')).lower() == 'xlsx' else None
            path = write_conversion_files(frames, settings | {'fields': None}, placeholder.parent,
                                          cancel_event=cancel_event, progress_callback=report, receipt_files=files,
                                          xlsx_timestamp=xlsx_timestamp)
            return path, {
                'schema_version': 1, 'engine_version': __version__, 'engine_origin': version_info()['origin'],
                'input_versions': [entry | {'name': labels[entry['id']]} for entry in versions],
                'snapshot_keys': snapshot_keys,
                'settings': conversion_settings(settings) | {'allow_lossy': settings.get('allow_lossy') is True},
                'files': files,
                **({'xlsx_timestamp': xlsx_timestamp.isoformat()} if xlsx_timestamp is not None else {}),
            }

        reservation = None
        handed_off = False
        try:
            reservation, placeholder = reserve_conversion()
            try:
                result = await run_cancelable(request, convert_files, slots=conversion_slots,
                    slot_error='Two conversion tasks are already running. Retry when one finishes.', cancel_event=cancel_event)
            except InterruptedError:
                if cancel_event.is_set():
                    finish_conversion("cancelled", "cancelled")
                    return JSONResponse({'detail': 'Conversion cancelled.'}, status_code=409)
                raise
            with pipeline_jobs_lock, conversion_progress_lock:
                if result is not None and cancel_event.is_set():
                    finish_conversion("cancelled", "cancelled")
                    return JSONResponse({'detail': 'Conversion cancelled.'}, status_code=409)
                if operation_id:
                    conversion_progress.pop(operation_id, None)
                if result is not None and job is not None:
                    job.update(state="committing", phase="saving conversion receipt")
            if result is None:
                finish_conversion("cancelled", "cancelled", error="The browser disconnected before the conversion completed.")
                return Response(status_code=499)
            path, manifest = result
            conversion_downloads.set_output(reservation, path)
            if delivery == "download":
                receipt = {"filename": path.name, "bytes": path.stat().st_size, "manifest": manifest}
                conversion_downloads.publish(reservation)
                finish_conversion("succeeded", "conversion files prepared", receipt=receipt)
                handed_off = True
                return receipt | {"download_token": reservation}
            response = conversion_downloads.response(reservation, ready_only=False)
            handed_off = True
            return response
        except asyncio.CancelledError:
            finish_conversion("cancelled", "cancelled", error="The browser disconnected before the conversion completed.")
            raise
        except Exception as error:
            finish_conversion("failed", "failed", error=str(error.detail) if isinstance(error, HTTPException) else error_message(error))
            raise
        finally:
            if reservation is not None and not handed_off:
                conversion_downloads.discard(reservation)
            if operation_id:
                with pipeline_jobs_lock, conversion_progress_lock:
                    conversion_progress.pop(operation_id, None)
                    if job is not None:
                        pipeline_jobs.pop(operation_id, None)

    @app.get("/api/convert/downloads/{token}")
    def download_conversion(token: str):
        response = conversion_downloads.response(token)
        if response is None:
            raise HTTPException(status_code=404, detail="This conversion download has expired or was already used. Export again.")
        return response

    @app.delete("/api/convert/downloads/{token}", status_code=204)
    def discard_conversion_download(token: str):
        conversion_downloads.discard(token, ready_only=True)
        return Response(status_code=204)

    @app.get('/api/convert/{operation_id}/progress')
    def get_conversion_progress(operation_id: str):
        with conversion_progress_lock:
            progress = conversion_progress.get(operation_id)
            if progress is None:
                raise HTTPException(status_code=404, detail='Conversion progress is no longer available.')
            return {'phase': 'cancelling' if progress['cancel_event'].is_set() else progress['phase'],
                    'completed': progress['completed'], 'total': progress['total']}

    @app.post('/api/convert/{operation_id}/cancel')
    def cancel_conversion(operation_id: str):
        with conversion_progress_lock:
            progress = conversion_progress.get(operation_id)
            if progress is None:
                raise HTTPException(status_code=404, detail='Conversion progress is no longer available.')
            progress['cancel_event'].set()
            progress['phase'] = 'cancelling'
            return {'phase': 'cancelling'}

    def preview_conversion(settings, *, cancel_event):
        ids = settings.get("ids")
        if not isinstance(ids, list) or not 1 <= len(ids) <= 30:
            raise ValueError("Select 1–30 datasets.")
        if len(set(ids)) != len(ids):
            raise ValueError("Select each dataset only once.")
        format_name = str(settings.get("format", "csv")).lower()
        if format_name not in EXPORT_FORMATS:
            raise ValueError("Choose CSV, TSV, JSON, JSONL, XLSX or Parquet.")
        formula_safe = settings.get("formula_safe") is True
        if formula_safe and format_name not in {"csv", "tsv"}:
            raise ValueError("Spreadsheet-safe text export is available for CSV and TSV.")
        split = settings.get("split_rows") or 0
        if type(split) is not int or split < 0:
            raise ValueError("Rows per file must be a positive integer.")
        source_frames, input_versions, _, _ = conversion_sources(settings, ids, cancel_event)
        if cancel_event.is_set():
            raise InterruptedError('Conversion cancelled.')
        source_frames, merge_warnings = conversion_output(source_frames, settings)
        preview = preview_conversion_files(source_frames, settings, cancel_event=cancel_event, scratch_root=scratch_root)
        return json_data(preview | {
            "warnings": merge_warnings + preview["warnings"],
            "input_versions": input_versions,
            "preview_token": preview_token('conversion', 'batch', conversion_settings(settings), input_versions),
        })

    @app.post("/api/convert/preview")
    async def prepare_conversion_preview(request: Request, settings: dict = Body(...)):
        result = await run_cancelable(request, preview_conversion, settings, slots=conversion_slots,
                                      slot_error='Two conversion tasks are already running. Retry when one finishes.')
        return Response(status_code=499) if result is None else result

    def comparison_inputs(options, check_cancel):
        old_id, new_id = options.get('old_id'), options.get('new_id')
        old_revision = options.get('old_revision')
        if 'old_position' in options:
            if old_id != new_id or type(old_revision) is not int or options.get('new_revision') != old_revision:
                raise ValueError('Choose one dataset and its current revision for history comparison.')
            if 'new_position' in options and type(options['new_position']) is not int:
                raise ValueError('Choose a valid history snapshot.')
            with workspace.lock:
                return workspace.comparison_history_inputs(
                    old_id, old_revision, options['old_position'], new_position=options.get('new_position'), max_input_bytes=MAX_PROCESSING_BYTES,
                    check_cancel=check_cancel,
                )
        if 'new_position' in options:
            raise ValueError('Choose a valid history snapshot.')
        with workspace.lock:
            if old_revision is None:
                old_revision = workspace.get(old_id)['revision']
            frames, versions = workspace.snapshot_inputs(
                old_id, old_revision, [new_id], additional_revisions={new_id: options.get('new_revision')},
                max_input_bytes=MAX_PROCESSING_BYTES, check_cancel=check_cancel,
                limit_message='Comparison inputs exceed the processing size limit. Use smaller datasets.',
            )
        check_cancel()
        return frames[old_id], frames[new_id], {"old": versions[old_id], "new": versions[new_id]}

    def register_comparison_job(options, kind, *, allow_current_defaults=False):
        operation_id = options.get('operation_id')
        job = None
        if operation_id is not None:
            if not isinstance(operation_id, str) or len(operation_id) != 32 or any(c not in '0123456789abcdef' for c in operation_id):
                raise ValueError('Invalid comparison operation ID.')
            with pipeline_jobs_lock:
                if workspace_restoring.is_set():
                    raise StaleRevision('Workspace restore is in progress. Retry after it completes.')
                if pipeline_jobs.get(operation_id) or workspace.pipeline_task(operation_id):
                    raise StaleRevision('This comparison task ID was already used. Check workspace task history.')
                with workspace.lock:
                    inputs = []
                    snapshot_keys = []
                    input_reviews = []
                    for side in ('old', 'new'):
                        identifier, expected = options.get(side + '_id'), options.get(side + '_revision')
                        if not isinstance(identifier, str):
                            raise ValueError('Choose comparison inputs and their current revisions.')
                        current = workspace.get(identifier)
                        if expected is None and allow_current_defaults:
                            expected = current['revision']
                            options[side + '_revision'] = expected
                        if type(expected) is not int:
                            raise ValueError('Choose comparison inputs and their current revisions.')
                        if current['revision'] != expected:
                            raise StaleRevision('The dataset changed. Refresh and preview the operation again.')
                        item = {'id': identifier, 'name': current['name'], 'revision': expected, 'side': side}
                        position = options.get(side + '_position')
                        if position is not None and (type(position) is not int or position < 0):
                            raise ValueError('Choose a valid history snapshot.')
                        item['snapshot_position'] = position if position is not None else workspace.current_snapshot_position(identifier, expected)
                        if kind == 'comparison_export':
                            item['import_source'] = workspace.import_source_for_snapshot(identifier, expected, item['snapshot_position'])
                            snapshot_keys.append({'id': identifier, 'snapshot_key': workspace.snapshot_key_at_position(identifier, expected, item['snapshot_position'])})
                            input_reviews.append({'side': side, 'snapshot_position': item['snapshot_position'],
                                'root_import': original_import_handoff(workspace.import_lineage_source(identifier, expected), item['snapshot_position'])})
                        inputs.append(item)
                    replay = None
                    if kind == 'comparison_export' and any(item['snapshot_position'] != 0 for item in inputs):
                        replay = comparison_plan({
                            item['side']: replay_branch(item['id'], item['revision'], item['snapshot_position'])
                            for item in inputs
                        })
                    job = {'id': operation_id, 'kind': kind, 'request_key': settings_fingerprint(options),
                           'state': 'queued', 'progress': 0, 'phase': 'queued', 'created_at': time(),
                           'finished_at': None, 'error': None, 'result': None, 'cancel_event': Event(),
                           'input_versions': inputs, 'comparison_replay': replay,
                           'comparison_snapshot_keys': snapshot_keys, 'comparison_input_reviews': input_reviews,
                           'dataset': inputs[0]['id'], 'revision': inputs[0]['revision']}
                    persist_pipeline_job(job)
                    pipeline_jobs[operation_id] = job
                finished = sorted((task for task in pipeline_jobs.values() if task['kind'] == kind and
                                   task['state'] in {'succeeded', 'failed', 'cancelled'}), key=lambda task: task['created_at'])
                for old_task in finished[:-100]:
                    pipeline_jobs.pop(old_task['id'], None)

        return job

    def finish_comparison_job(job, state, phase, *, result=None, error=None):
        if job is None:
            return
        with pipeline_jobs_lock:
            job.update(state=state, phase=phase, finished_at=time(), error=error, result=result,
                       progress=100 if state == 'succeeded' else job['progress'])
            persist_pipeline_job(job)

    @app.post("/api/compare")
    async def compare(request: Request, options: dict = Body(...)):
        keys = options.get("keys")
        if not isinstance(keys, list) or not keys:
            raise ValueError("Choose at least one unique key.")
        job = register_comparison_job(options, 'comparison')

        def compute(*, cancel_event):
            deadline = monotonic() + REPORT_TIMEOUT_SECONDS

            def check_cancel():
                if cancel_event.is_set():
                    raise InterruptedError('Comparison cancelled.')
                if monotonic() >= deadline:
                    raise TimeoutError('Comparison exceeded the 120-second limit. Use smaller datasets.')

            try:
                if job is not None:
                    with pipeline_jobs_lock:
                        check_cancel()
                        job.update(state='running', phase='comparing', progress=1)
                        persist_pipeline_job(job)
                old, new, versions = comparison_inputs(options, check_cancel)
                result = diff(old, new, keys, options.get('offset', 0), options.get('limit', 100),
                              options.get('numeric_tolerance', 0), change_type=options.get('change_type'),
                              filters=options.get('filters'), column_tolerances=options.get('column_tolerances'),
                              column_tolerance_units=options.get('column_tolerance_units'), numeric_tolerance_unit=options.get('numeric_tolerance_unit'), check_cancel=check_cancel)
                check_cancel()
                output = json_data(result | {"input_versions": versions})
                if job is not None:
                    with pipeline_jobs_lock:
                        check_cancel()
                        receipt = {'inputs': {key: value for key, value in options.items() if key not in {'operation_id', 'offset', 'limit'}},
                                   'input_versions': versions, 'scope': output['scope'], 'added': output['added'],
                                   'removed': output['removed'], 'modified': output['modified'], 'schema': output['schema'],
                                   'input_schemas': output['input_schemas']}
                        finish_comparison_job(job, 'succeeded', 'complete', result={'comparison_receipt': receipt})
                return output
            except Exception as error:
                if job is not None:
                    with suppress(OSError, sqlite3.Error):
                        finish_comparison_job(job, 'cancelled' if isinstance(error, InterruptedError) else 'failed',
                                   'cancelled' if isinstance(error, InterruptedError) else 'failed', error=error_message(error))
                raise

        try:
            result = await run_cancelable(request, compute, slots=analysis_slots,
                                          slot_error='Two analysis or comparison tasks are already running. Retry when one finishes.',
                                          cancel_event=job['cancel_event'] if job is not None else None)
        except InterruptedError:
            return Response(status_code=499)
        except Exception as error:
            if job is not None and job['state'] not in {'succeeded', 'failed', 'cancelled'}:
                with suppress(OSError, sqlite3.Error):
                    finish_comparison_job(job, 'failed', 'failed', error=error_message(error))
            raise
        return Response(status_code=499) if result is None else result

    @app.post("/api/compare/export")
    async def export_comparison(request: Request, options: dict = Body(...)):
        keys = options.get("keys")
        if not isinstance(keys, list) or not keys:
            raise ValueError("Choose at least one unique key.")

        job = register_comparison_job(options, 'comparison_export', allow_current_defaults=True)

        def changes(check_cancel):
            old, new, _ = comparison_inputs(options, check_cancel)
            if job is not None:
                job['comparison_input_schemas'] = comparison_input_schemas(old, new)
            return iter_diff_changes(old, new, keys, options.get("numeric_tolerance", 0),
                                     change_type=options.get("change_type"), filters=options.get('filters'),
                                     column_tolerances=options.get('column_tolerances'),
                                     column_tolerance_units=options.get('column_tolerance_units'), numeric_tolerance_unit=options.get('numeric_tolerance_unit'), check_cancel=check_cancel)

        try:
            response = await export_jsonl(request, options, "dataset-differences.jsonl", changes, json_data, job=job)
            if job is not None and isinstance(response, Response) and response.status_code == 499:
                finish_comparison_job(job, 'cancelled', 'cancelled', error='Report export cancelled.')
            return response
        except InterruptedError:
            if job is not None:
                with suppress(OSError, sqlite3.Error):
                    finish_comparison_job(job, 'cancelled', 'cancelled', error='Report export cancelled.')
            raise
        except Exception as error:
            if job is not None and job['state'] not in {'succeeded', 'failed', 'cancelled'}:
                with suppress(OSError, sqlite3.Error):
                    finish_comparison_job(job, 'failed', 'failed', error=error_message(error))
            raise

    @app.post('/api/jobs/{job_id}/comparison-download')
    async def recover_comparison_download(job_id: str, request: Request):
        with pipeline_jobs_lock:
            job = pipeline_jobs.get(job_id) or workspace.pipeline_task(job_id)
            result = (job or {}).get('result') or {}
            receipt = result.get('comparison_export_receipt')
            if not job or job['kind'] != 'comparison_export' or job['state'] != 'succeeded' or not receipt:
                raise MissingDataset('A completed comparison export receipt is required to recover the file.')
            inputs = receipt.get('inputs') or {}
            keys = inputs.get('keys')
            references = result.get('comparison_snapshot_keys')
            if (not isinstance(keys, list) or not keys or receipt.get('filename') != 'dataset-differences.jsonl'
                    or (references is not None and (not isinstance(references, list) or len(references) != 2
                        or any(not isinstance(ref, dict) or not isinstance(ref.get('id'), str)
                               or not isinstance(ref.get('snapshot_key'), str) for ref in references)
                        or [ref['id'] for ref in references] != [inputs.get('old_id'), inputs.get('new_id')]))):
                raise ValueError('This comparison receipt does not contain enough information to recover the file.')

        def changes(check_cancel):
            if references is None:
                # Legacy receipts can only use their still-current revision guard.
                old, new, _ = comparison_inputs(inputs, check_cancel)
            else:
                old, new = workspace.recorded_comparison_inputs(references, max_input_bytes=MAX_PROCESSING_BYTES,
                                                                 check_cancel=check_cancel)
            return iter_diff_changes(old, new, keys, inputs.get('numeric_tolerance', 0),
                                     change_type=inputs.get('change_type'), filters=inputs.get('filters'),
                                     column_tolerances=inputs.get('column_tolerances'),
                                     column_tolerance_units=inputs.get('column_tolerance_units'),
                                     numeric_tolerance_unit=inputs.get('numeric_tolerance_unit'), check_cancel=check_cancel)

        return await export_jsonl(request, {'delivery': 'download'}, 'dataset-differences.jsonl', changes,
                                  json_data, expected_file=receipt)

    @contextmanager
    def sql_input_snapshot(statement, cancel_event, sources=None):
        """Open just the selected catalog revisions and release the lock before execution."""
        with ExitStack() as pinned:
            with workspace.lock:
                catalog = workspace.list()
                if sources is not None:
                    by_id = {item["id"]: item for item in catalog}
                    catalog = []
                    for source in sources:
                        item = by_id.get(source["id"])
                        if item is None:
                            raise ValueError("A dataset used for this query was removed. Run the query again.")
                        if item["revision"] != source["revision"]:
                            raise StaleRevision("A dataset changed after this query. Run it again before exporting.")
                        catalog.append(item)
                used_aliases = set(query_sources((item["alias"] for item in catalog), statement))
                selected = [item for item in catalog if item["alias"] in used_aliases]
                tables = pinned.enter_context(workspace.open_query_inputs(selected, cancel_event))
            yield selected, tables

    @app.post("/api/sql")
    async def sql(request: Request, options: dict = Body(...)):
        limit = options.get("limit", 500)
        if type(limit) is not int or not 1 <= limit <= 9999:
            raise ValueError("Query between 1 and 9,999 rows.")
        statement = options.get("sql")
        if not isinstance(statement, str) or not statement.strip() or len(statement) > 50000:
            raise ValueError("Enter a SELECT query of up to 50,000 characters.")
        allow_submicrosecond_loss = options.get('allow_submicrosecond_loss', False)
        exclude_submicrosecond_fields = options.get('exclude_submicrosecond_fields', False)
        if type(allow_submicrosecond_loss) is not bool or type(exclude_submicrosecond_fields) is not bool:
            raise ValueError('Choose whether to allow SQL sub-microsecond precision loss.')
        if allow_submicrosecond_loss and exclude_submicrosecond_fields:
            raise ValueError('Choose either excluding SQL precision-risk fields or accepting precision loss, not both.')
        if options.get('save') is True:
            token = options.get('save_token')
            with workspace.lock, sql_preview_lock:
                preview = sql_previews.get(token) if isinstance(token, str) else None
                if (not preview or time() - preview['created'] > SQL_PREVIEW_TTL or preview['sql'] != statement
                        or preview['allow_submicrosecond_loss'] != allow_submicrosecond_loss
                        or preview['exclude_submicrosecond_fields'] != exclude_submicrosecond_fields):
                    raise StaleRevision('SQL preview expired or changed. Run the query again before saving.')
                if workspace_restoring.is_set():
                    raise StaleRevision('Workspace restore is in progress. Retry after it completes.')
                for source in preview['sources']:
                    current = workspace.get(source['id'])
                    if current['revision'] != source['revision']:
                        raise StaleRevision('A dataset changed after this query. Run it again before saving.')
                if preview['dataset'] is None:
                    inputs = [workspace.get(source['id']) for source in preview['sources']]
                    provenance = {'query_sha256': hashlib.sha256(statement.encode('utf-8')).hexdigest(),
                                  'inputs': [{key: item[key] for key in ('id', 'name', 'alias', 'revision')} for item in inputs],
                                  'excluded_fields': preview['excluded_fields'],
                                  'allow_submicrosecond_loss': allow_submicrosecond_loss,
                                  'exclude_submicrosecond_fields': exclude_submicrosecond_fields}
                    preview['dataset'] = workspace.add('query_result.parquet', preview['frame'], sql_provenance=provenance)
                dataset = workspace.get(preview['dataset']['id'])
                if dataset['revision'] != preview['dataset']['revision']:
                    raise StaleRevision('The saved query dataset has changed. Run the query again before saving another copy.')
                return sql_json_data(sample(preview['frame'], limit=9999) | {
                    'truncated': False, 'sources': preview['sources'], 'dataset': dataset, 'save_token': token,
                })
        def load_and_query(*, cancel_event):
            excluded_fields = []
            with sql_input_snapshot(statement, cancel_event) as (catalog, tables):
                result, reason = query_preview(tables, statement, limit, SQL_PREVIEW_RESPONSE_BYTES,
                                               QUERY_TIMEOUT_SECONDS, cancel_event=cancel_event,
                                               allow_submicrosecond_loss=allow_submicrosecond_loss,
                                               exclude_submicrosecond_fields=exclude_submicrosecond_fields,
                                               excluded_fields=excluded_fields)
            sources = [{"id": item["id"], "revision": item["revision"]} for item in catalog]
            return result, sql_preview_payload(result, sources, reason, uuid4().hex, cancel_event, excluded_fields)

        response = await run_cancelable(request, load_and_query, slots=sql_slots)
        if response is None:
            return Response(status_code=499)
        result, data = response
        size = result.estimated_size()
        token = data.get("save_token")
        if token and size <= SQL_PREVIEW_SINGLE_BYTES:
            with sql_preview_lock:
                for key in list(sql_previews):
                    if time() - sql_previews[key]['created'] > SQL_PREVIEW_TTL:
                        del sql_previews[key]
                while sql_previews and (len(sql_previews) >= 20 or sum(entry['size'] for entry in sql_previews.values()) + size > SQL_PREVIEW_CACHE_BYTES):
                    del sql_previews[next(iter(sql_previews))]
                sql_previews[token] = {'created': time(), 'sql': statement, 'sources': data['sources'], 'frame': result,
                                       'size': size, 'dataset': None, 'allow_submicrosecond_loss': allow_submicrosecond_loss,
                                       'exclude_submicrosecond_fields': exclude_submicrosecond_fields,
                                       'excluded_fields': data['excluded_fields']}
        else:
            data.pop("save_token", None)
        return JSONResponse(data)

    @app.post("/api/sql/export")
    async def export_sql(request: Request, options: dict = Body(...)):
        statement = options.get("sql")
        delivery = options.get("delivery", "response")
        if delivery not in ("response", "download"):
            raise ValueError("Choose an SQL export delivery method.")
        formula_safe = options.get('formula_safe', False)
        if type(formula_safe) is not bool:
            raise ValueError('Choose whether spreadsheet-safe text export is enabled.')
        allow_submicrosecond_loss = options.get('allow_submicrosecond_loss', False)
        exclude_submicrosecond_fields = options.get('exclude_submicrosecond_fields', False)
        if type(allow_submicrosecond_loss) is not bool or type(exclude_submicrosecond_fields) is not bool:
            raise ValueError('Choose whether to allow SQL sub-microsecond precision loss.')
        if allow_submicrosecond_loss and exclude_submicrosecond_fields:
            raise ValueError('Choose either excluding SQL precision-risk fields or accepting precision loss, not both.')
        if not isinstance(statement, str) or not statement.strip() or len(statement) > 50000:
            raise ValueError("Enter a SELECT query of up to 50,000 characters.")
        sources = options.get("sources")
        if not isinstance(sources, list) or len(sources) > 100 or not all(
            isinstance(item, dict) and isinstance(item.get("id"), str) and type(item.get("revision")) is int
            for item in sources
        ):
            raise ValueError("Run the query again before exporting its complete result.")
        if len({item["id"] for item in sources}) != len(sources):
            raise ValueError("The query source list contains duplicates.")
        try:
            token, path = sql_downloads.reserve("query-results.csv")
        except DownloadCapacityError as error:
            raise HTTPException(status_code=429, detail=str(error)) from error

        def load_and_export(*, cancel_event):
            with sql_input_snapshot(statement, cancel_event, sources) as (_, tables):
                return export_query_csv(tables, statement, path, QUERY_TIMEOUT_SECONDS,
                                        MAX_SQL_EXPORT_ROWS, MAX_SQL_EXPORT_BYTES,
                                        cancel_event=cancel_event, formula_safe=formula_safe,
                                        allow_submicrosecond_loss=allow_submicrosecond_loss,
                                        exclude_submicrosecond_fields=exclude_submicrosecond_fields)

        try:
            result = await run_cancelable(request, load_and_export, slots=sql_slots)
            if result is None:
                sql_downloads.discard(token)
                return Response(status_code=499)
            if delivery == "download":
                sql_downloads.publish(token)
                return {"download_token": token, "filename": path.name, **result}
            return sql_downloads.response(token, ready_only=False)
        except BaseException:
            sql_downloads.discard(token)
            raise

    @app.get("/api/sql/downloads/{token}")
    def download_sql(token: str):
        response = sql_downloads.response(token)
        if response is None:
            raise HTTPException(status_code=404, detail="This SQL download has expired or was already used. Export again.")
        return response

    @app.delete("/api/sql/downloads/{token}", status_code=204)
    def discard_sql_download(token: str):
        sql_downloads.discard(token, ready_only=True)
        return Response(status_code=204)

    if WEB_ROOT.is_dir():
        app.mount("/", StaticFiles(directory=WEB_ROOT, html=True), name="workbench")
    else:
        @app.get("/")
        def missing_build():
            return JSONResponse({"detail": "Build the workbench with npm ci and npm run build in apps/web."},
                                status_code=503)
    return app
