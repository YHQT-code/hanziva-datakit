"""Run read-only DuckDB queries over explicitly registered local datasets."""

from collections.abc import Iterable, Mapping
from contextlib import contextmanager
import base64
import csv
import json
import math
from datetime import date, datetime, time as time_value
from io import StringIO
from pathlib import Path
from threading import Event, Thread, Timer

import duckdb
import polars as pl
import pyarrow as pa
import pyarrow.dataset as arrow_dataset

from .temporal_values import present_temporals

MAX_QUERY_ROWS = 10_000
MAX_SQL_EXPORT_ROWS = 1_000_000
MAX_SQL_EXPORT_BYTES = 512 * 1024 * 1024
QUERY_TIMEOUT_SECONDS = 30

_CONNECTION_CONFIG = {
    "enable_external_access": "false",
    "allow_unsigned_extensions": "false",
    "autoinstall_known_extensions": "false",
    "autoload_known_extensions": "false",
    "allow_persistent_secrets": "false",
    "python_enable_replacements": "false",
    "max_temp_directory_size": "0B",
    "lock_configuration": "true",
    "threads": "2",
    "memory_limit": "1GB",
}
QueryTable = pl.DataFrame | pa.NativeFile


class _SnapshotDataset(arrow_dataset.FileSystemDataset):
    """Bound Arrow read-ahead while preserving DuckDB's projection and filter pushdown."""

    def scanner(self, **options):
        options.update(batch_size=8192, batch_readahead=1, fragment_readahead=1, use_threads=False)
        return super().scanner(**options)


def _snapshot_dataset(handle):
    file_format = arrow_dataset.ParquetFileFormat(
        default_fragment_scan_options=arrow_dataset.ParquetFragmentScanOptions(
            use_buffered_stream=True, pre_buffer=False,
        ),
    )
    fragment = file_format.make_fragment(handle)
    return _SnapshotDataset([fragment], fragment.physical_schema, file_format)


def _parse_statement(connection, sql: str):
    if not isinstance(sql, str) or not sql.strip():
        raise ValueError("Enter a SQL query.")
    try:
        statements = connection.extract_statements(sql)
    except duckdb.Error as exc:
        raise ValueError(f"SQL query failed: {exc}") from exc
    if len(statements) != 1 or statements[0].type != duckdb.StatementType.SELECT:
        raise ValueError("Run one read-only SELECT query at a time.")
    statement = statements[0].query
    try:
        required = {name.casefold() for name in duckdb.get_table_names(statement, connection=connection)}
    except duckdb.Error as exc:
        raise ValueError(f"SQL query failed: {exc}") from exc
    return statement, required


def _statement(connection, tables: Mapping[str, QueryTable], sql: str):
    statement, required = _parse_statement(connection, sql)
    aliases = set()
    for alias, frame in tables.items():
        if not isinstance(alias, str) or not alias.strip() or "\0" in alias:
            raise ValueError("Each dataset needs a nonempty SQL table name.")
        if alias.lower() in aliases:
            raise ValueError(f"SQL table names must be unique: {alias!r}.")
        aliases.add(alias.lower())
        if alias.casefold() in required:
            data = frame.to_arrow() if isinstance(frame, pl.DataFrame) else _snapshot_dataset(frame)
            connection.register(alias, data)
    return statement


def query_sources(tables: Iterable[str], sql: str) -> list[str]:
    """Return only registered local table aliases referenced by a SELECT statement."""
    with duckdb.connect(":memory:", config=_CONNECTION_CONFIG) as connection:
        _, required = _parse_statement(connection, sql)
    return [alias for alias in tables if alias.casefold() in required]


def _timer(connection, timeout_seconds: float):
    if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float)) or timeout_seconds <= 0:
        raise ValueError("Query timeout must be a positive number of seconds.")
    expired = Event()

    def interrupt():
        expired.set()
        connection.interrupt()

    timer = Timer(timeout_seconds, interrupt)
    timer.daemon = True
    timer.start()
    return timer, expired


def _query_error(error, expired, timeout_seconds, cancel_event=None):
    if expired.is_set():
        raise TimeoutError(f"SQL query exceeded the {timeout_seconds:g}-second execution limit.") from error
    if cancel_event is not None and cancel_event.is_set():
        raise InterruptedError("SQL query was cancelled by the client.") from error
    if isinstance(error, duckdb.PermissionException):
        raise ValueError("SQL can read only imported datasets. External access is disabled.") from error
    if isinstance(error, (duckdb.Error, pl.exceptions.PolarsError, pa.ArrowException)):
        raise ValueError(f"SQL query failed: {error}") from error
    raise error


def _watch_cancel(connection, cancel_event):
    stopped = Event()
    if cancel_event is None:
        return stopped, None

    def watch():
        while not stopped.wait(0.05):
            if cancel_event.is_set():
                connection.interrupt()
                return

    worker = Thread(target=watch, name="datakit-sql-cancel", daemon=True)
    worker.start()
    return stopped, worker


@contextmanager
def _running_query(tables, sql, timeout_seconds, cancel_event):
    with duckdb.connect(":memory:", config=_CONNECTION_CONFIG) as connection:
        timer, expired = _timer(connection, timeout_seconds)
        cancel_stopped, cancel_worker = _watch_cancel(connection, cancel_event)

        def check_limits():
            if expired.is_set():
                raise TimeoutError(f"SQL query exceeded the {timeout_seconds:g}-second execution limit.")
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("SQL query was cancelled by the client.")

        try:
            check_limits()
            statement = _statement(connection, tables, sql)
            check_limits()
            yield connection, statement, check_limits
            check_limits()
        except (duckdb.Error, pl.exceptions.PolarsError, pa.ArrowException) as exc:
            _query_error(exc, expired, timeout_seconds, cancel_event)
        finally:
            cancel_stopped.set()
            timer.cancel()
            timer.join()
            if cancel_worker is not None:
                cancel_worker.join()


def query(
    tables: Mapping[str, QueryTable], sql: str, limit: int = 500,
    timeout_seconds: float = QUERY_TIMEOUT_SECONDS,
    cancel_event: Event | None = None,
) -> pl.DataFrame:
    """Return at most ``limit`` rows from one time-bounded read-only query."""
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_QUERY_ROWS:
        raise ValueError(f"Query limit must be between 1 and {MAX_QUERY_ROWS:,} rows.")
    with _running_query(tables, sql, timeout_seconds, cancel_event) as (connection, statement, _):
        return connection.sql(statement).limit(limit).pl()


def query_preview(
    tables: Mapping[str, QueryTable], sql: str, limit: int, max_bytes: int,
    timeout_seconds: float = QUERY_TIMEOUT_SECONDS, cancel_event: Event | None = None,
) -> tuple[pl.DataFrame, str | None]:
    """Collect only the prefix that fits the row and Arrow data budgets."""
    if type(limit) is not int or not 1 <= limit < MAX_QUERY_ROWS:
        raise ValueError(f"Preview limit must be between 1 and {MAX_QUERY_ROWS - 1:,} rows.")
    if type(max_bytes) is not int or max_bytes < 1:
        raise ValueError("Preview size limit must be a positive number of bytes.")
    batches = []
    remaining = limit
    reason = None
    with (
        _running_query(tables, sql, timeout_seconds, cancel_event) as (connection, statement, check_limits),
        connection.sql(statement).project("*").limit(limit + 1).to_arrow_reader(batch_size=64) as reader,
    ):
        for batch in reader:
            check_limits()
            accepted = min(remaining, batch.num_rows)
            if accepted < batch.num_rows:
                reason = "row_limit"
            if batch.slice(0, accepted).nbytes > max_bytes:
                # Find the longest whole-row prefix that fits the remaining budget.
                lower, upper = 0, accepted
                while lower < upper:
                    middle = (lower + upper + 1) // 2
                    if batch.slice(0, middle).nbytes <= max_bytes:
                        lower = middle
                    else:
                        upper = middle - 1
                accepted = lower
                reason = "size_limit"
            if accepted:
                # A slice shares buffers with discarded rows. Copy only a partial batch.
                kept = batch if accepted == batch.num_rows else batch.take(pa.array(range(accepted)))
                batches.append(kept)
                remaining -= accepted
                max_bytes -= kept.nbytes
            if reason is not None:
                break
        return pl.from_arrow(pa.Table.from_batches(batches, schema=reader.schema)), reason


def _csv_value(value):
    if isinstance(value, bytes):
        return base64.b64encode(value).decode("ascii")
    if isinstance(value, (dict, list, tuple)):
        return json.dumps(_json_safe(value), ensure_ascii=False, separators=(",", ":"), default=str, allow_nan=False)
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if isinstance(value, (date, datetime, time_value)):
        return value.isoformat()
    return value


def _json_safe(value):
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if isinstance(value, dict):
        return {key: _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    if isinstance(value, bytes):
        return base64.b64encode(value).decode("ascii")
    return value


def _csv_cell(value, formula_safe=False):
    """Keep null unquoted and empty text quoted, while escaping CSV syntax."""
    if value is None:
        return ''
    text = str(_csv_value(value))
    is_text_output = isinstance(value, (str, bytes, dict, list, tuple)) or (isinstance(value, float) and not math.isfinite(value))
    if formula_safe and is_text_output and text.lstrip().startswith(('=', '+', '-', '@')):
        text = "'" + text
    if not text or any(char in text for char in ',"\r\n'):
        return '"' + text.replace('"', '""') + '"'
    return text


def _precise_arrow_temporal(dtype):
    if pa.types.is_timestamp(dtype) or pa.types.is_time64(dtype) or pa.types.is_duration(dtype):
        return dtype.unit == 'ns'
    if pa.types.is_struct(dtype):
        return any(_precise_arrow_temporal(field.type) for field in dtype)
    if pa.types.is_list(dtype) or pa.types.is_large_list(dtype) or pa.types.is_fixed_size_list(dtype):
        return _precise_arrow_temporal(dtype.value_type)
    if pa.types.is_map(dtype):
        return _precise_arrow_temporal(dtype.key_type) or _precise_arrow_temporal(dtype.item_type)
    return False


def _csv_arrow_column(batch, index):
    array = batch.column(index)
    if not _precise_arrow_temporal(array.type):
        return array.to_pylist()
    series = pl.from_arrow(array).rename('value')
    return present_temporals(series.to_frame(), nested=True, duration=True)['value'].to_list()


def export_query_csv(
    tables: Mapping[str, QueryTable], sql: str, output: Path,
    timeout_seconds: float = QUERY_TIMEOUT_SECONDS,
    max_rows: int = MAX_SQL_EXPORT_ROWS,
    max_bytes: int = MAX_SQL_EXPORT_BYTES,
    cancel_event: Event | None = None,
    formula_safe: bool = False,
) -> dict[str, int]:
    """Write a complete bounded SQL result to CSV using Arrow batches."""
    if type(max_rows) is not int or max_rows < 1 or type(max_bytes) is not int or max_bytes < 1:
        raise ValueError("SQL export limits must be positive integers.")
    if type(formula_safe) is not bool:
        raise ValueError('Choose whether spreadsheet-safe text export is enabled.')
    created = False
    try:
        with (
            _running_query(tables, sql, timeout_seconds, cancel_event) as (connection, statement, check_limits),
            connection.sql(statement).project('*').limit(max_rows + 1).to_arrow_reader(batch_size=8192) as reader,
        ):
            rows_written = 0
            names = reader.schema.names
            headers = [("'" + name) if formula_safe and name.lstrip().startswith(('=', '+', '-', '@')) else name for name in names]
            if len(set(headers)) != len(headers):
                raise ValueError('Spreadsheet-safe field names would collide. Rename the fields before exporting.')
            header = StringIO(newline="")
            csv.writer(header, lineterminator="\r\n").writerow(headers)
            with Path(output).open("xb") as target:
                created = True
                bytes_written = 0

                def write_line(line):
                    nonlocal bytes_written
                    encoded = line.encode("utf-8")
                    if bytes_written + len(encoded) > max_bytes:
                        raise ValueError(f"SQL export exceeds the {max_bytes // (1024 * 1024)} MiB file limit.")
                    target.write(encoded)
                    bytes_written += len(encoded)

                write_line(header.getvalue())
                for batch in reader:
                    check_limits()
                    if rows_written + batch.num_rows > max_rows:
                        raise ValueError(f"SQL export exceeds the {max_rows:,}-row limit. Narrow the query and retry.")
                    for row in zip(*(_csv_arrow_column(batch, index) for index in range(batch.num_columns)), strict=True):
                        check_limits()
                        write_line(','.join(_csv_cell(value, formula_safe) for value in row) + '\r\n')
                    rows_written += batch.num_rows
            return {"rows": rows_written, "bytes": bytes_written}
    except BaseException:
        if created:
            Path(output).unlink(missing_ok=True)
        raise
