"""Local dataset catalog and immutable Parquet revisions."""

import errno
import hashlib
import json
import os
import re
import sqlite3
import stat
import shutil
import tempfile
import zipfile
from contextlib import ExitStack, closing, contextmanager, suppress
from datetime import datetime, timezone
from pathlib import Path
from posixpath import normpath
from threading import RLock
from uuid import uuid4

import polars as pl
import polars.selectors as cs
import pyarrow as pa
import pyarrow.parquet as pq

from .limits import ProcessingLimit, parquet_uncompressed_bytes
from .row_filters import filter_expression, text_column
from .temporal_values import present_temporals

WORKSPACE_SCHEMA_VERSION = 4
_SNAPSHOT_FILENAME = re.compile(r"[0-9a-f]{32}-[0-9a-f]{32}\.parquet")
_PARTIAL_SNAPSHOT_FILENAME = re.compile(r"\.[0-9a-f]{32}-[0-9a-f]{32}\.parquet\.partial")
_CELL_COMPARABLE_OPERATIONS = frozenset({
    "edit", "edit_by_key", "fill_missing", "cast", "date", "trim", "upper", "lower", "strip_special", "replace", "mask",
})


class MissingDataset(ValueError):
    pass


class StaleRevision(ValueError):
    pass


class SnapshotUnavailable(ValueError):
    def __init__(self, message="This workspace snapshot is missing or unreadable. Try Undo or Redo, or restore a workspace backup."):
        super().__init__(message)


def _verify_snapshot_metadata(path, rows, fields=None):
    try:
        with closing(pq.ParquetFile(path)) as parquet:
            count = parquet.metadata.num_rows
        schema = pl.read_parquet_schema(path) if fields is not None else None
    except (OSError, pa.ArrowException, pl.exceptions.PolarsError) as error:
        raise SnapshotUnavailable(f'Workspace snapshot is missing or unreadable: {path.name}') from error
    if count != rows:
        raise SnapshotUnavailable(f'Snapshot row count does not match the catalog: {path.name}')
    if schema is not None:
        stored = {field['name']: field['dtype'] for field in json.loads(fields)}
        if {field: str(dtype) for field, dtype in schema.items()} != stored:
            raise SnapshotUnavailable(f'Snapshot schema does not match the catalog: {path.name}')


def _sync_directory(path):
    if os.name != 'nt':
        descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(descriptor)
        except OSError as error:
            if error.errno not in {errno.EINVAL, errno.ENOTSUP}:
                raise
        finally:
            os.close(descriptor)


class _SnapshotOutput:
    """Keep the original I/O failure if the Parquet writer wraps it."""

    def __init__(self, file):
        self.file = file
        self.error = None

    def _perform(self, operation, *args):
        try:
            return operation(*args)
        except OSError as error:
            self.error = error
            raise

    def write(self, data):
        return self._perform(self.file.write, data)

    def flush(self):
        return self._perform(self.file.flush)

    def __getattr__(self, name):
        return getattr(self.file, name)


def columns(schema):
    return [{"name": name, "dtype": str(dtype)} for name, dtype in schema.items()]


class Workspace:
    def __init__(self, root: Path):
        self.root = root
        if not root.exists() and root.parent.exists():
            prefix = f".{root.name}.previous-"
            interrupted = [path for path in root.parent.iterdir() if path.name.startswith(prefix) and path.is_dir()]
            if interrupted:
                raise RuntimeError(
                    f"Workspace restore was interrupted. The workspace was not recreated. "
                    f"Stop all DataKit processes and recover the previous directory: "
                    f"{', '.join(str(path) for path in interrupted)}"
                )
        root.mkdir(parents=True, exist_ok=True)
        self.lock = RLock()
        self._parquet_readers: dict[str, int] = {}
        self.ensure_schema()

    def ensure_schema(self):
        self.root.mkdir(parents=True, exist_ok=True)
        with self.db() as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version > WORKSPACE_SCHEMA_VERSION:
                raise RuntimeError(
                    f"This workspace uses catalog schema {version}, newer than this DataKit version supports "
                    f"({WORKSPACE_SCHEMA_VERSION}). Upgrade DataKit before opening it."
                )
            if version == WORKSPACE_SCHEMA_VERSION:
                return
            db.executescript("""
                BEGIN IMMEDIATE;
                CREATE TABLE IF NOT EXISTS datasets (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL, alias TEXT UNIQUE NOT NULL,
                    cursor INTEGER NOT NULL DEFAULT 0, revision INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS versions (
                    dataset TEXT REFERENCES datasets(id) ON DELETE CASCADE,
                    position INTEGER NOT NULL, path TEXT NOT NULL, rows INTEGER NOT NULL,
                    fields TEXT NOT NULL, step TEXT NOT NULL,
                    PRIMARY KEY(dataset, position)
                );
                CREATE TABLE IF NOT EXISTS retired_version_steps (
                    dataset TEXT NOT NULL REFERENCES datasets(id) ON DELETE CASCADE,
                    position INTEGER NOT NULL, step TEXT NOT NULL,
                    PRIMARY KEY(dataset, position)
                );
                CREATE TABLE IF NOT EXISTS pending_history_cleanup (
                    path TEXT PRIMARY KEY, bytes INTEGER NOT NULL, modified_ns INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS versions_by_path ON versions(path);
                CREATE TABLE IF NOT EXISTS pipeline_tasks (
                    id TEXT PRIMARY KEY, dataset TEXT NOT NULL, revision INTEGER NOT NULL,
                    state TEXT NOT NULL, progress INTEGER NOT NULL, phase TEXT NOT NULL,
                    created_at REAL NOT NULL, finished_at REAL, error TEXT,
                    result TEXT, input_versions TEXT NOT NULL,
                    kind TEXT NOT NULL DEFAULT 'pipeline', request_key TEXT
                );
                CREATE TABLE IF NOT EXISTS quality_rule_sets (
                    id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE COLLATE NOCASE,
                    current_version INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS quality_rule_versions (
                    set_id TEXT NOT NULL REFERENCES quality_rule_sets(id) ON DELETE CASCADE,
                    version INTEGER NOT NULL, rules TEXT NOT NULL, weights TEXT NOT NULL,
                    created_at REAL NOT NULL, PRIMARY KEY(set_id, version)
                );
                CREATE TABLE IF NOT EXISTS import_receipts (
                    token TEXT NOT NULL, item TEXT NOT NULL, fingerprint TEXT NOT NULL,
                    created_at REAL NOT NULL, dataset TEXT NOT NULL,
                    PRIMARY KEY(token, item)
                );
            """)
            task_columns = {column["name"] for column in db.execute("PRAGMA table_info(pipeline_tasks)")}
            if "kind" not in task_columns:
                db.execute("ALTER TABLE pipeline_tasks ADD COLUMN kind TEXT NOT NULL DEFAULT 'pipeline'")
            if "request_key" not in task_columns:
                db.execute("ALTER TABLE pipeline_tasks ADD COLUMN request_key TEXT")
            db.execute(f"PRAGMA user_version={WORKSPACE_SCHEMA_VERSION}")

    def list_quality_rule_sets(self):
        with self.db() as db:
            rows = db.execute("SELECT id,name,current_version FROM quality_rule_sets ORDER BY name COLLATE NOCASE").fetchall()
        return [{"id": row["id"], "name": row["name"], "version": row["current_version"]} for row in rows]

    def quality_rule_set(self, identifier, version=None):
        with self.db() as db:
            rule_set = db.execute("SELECT id,name,current_version FROM quality_rule_sets WHERE id=?", (identifier,)).fetchone()
            if rule_set is None:
                raise MissingDataset("Saved quality rule set not found.")
            selected = version if version is not None else rule_set["current_version"]
            row = db.execute("""
                SELECT version,rules,weights,created_at FROM quality_rule_versions
                WHERE set_id=? AND version=?
            """, (identifier, selected)).fetchone()
        if row is None:
            raise MissingDataset("Saved quality rule version not found.")
        return {
            "id": rule_set["id"], "name": rule_set["name"], "version": row["version"],
            "current_version": rule_set["current_version"],
            "rules": json.loads(row["rules"]), "weights": json.loads(row["weights"]),
            "created_at": row["created_at"],
        }

    def save_quality_rule_set(self, name, rules, weights, identifier=None, *, expected_version=None):
        name = name.strip() if isinstance(name, str) else ""
        if not name or len(name) > 120:
            raise ValueError("A saved rule set name must contain 1–120 characters.")
        rules_json = json.dumps(rules, ensure_ascii=False, sort_keys=True)
        weights_json = json.dumps(weights, ensure_ascii=False, sort_keys=True)
        with self.db() as db:
            if identifier is None:
                identifier = uuid4().hex
                db.execute("INSERT INTO quality_rule_sets VALUES (?, ?, 1)", (identifier, name))
                version = 1
            else:
                current = db.execute("SELECT current_version FROM quality_rule_sets WHERE id=?", (identifier,)).fetchone()
                if current is None:
                    raise MissingDataset("Saved quality rule set not found.")
                version = current["current_version"]
                if expected_version is not None and version != expected_version:
                    raise StaleRevision('The saved rule set changed. Reload its latest version before saving.')
                latest = db.execute("SELECT rules,weights FROM quality_rule_versions WHERE set_id=? AND version=?",
                                    (identifier, version)).fetchone()
                if latest["rules"] == rules_json and latest["weights"] == weights_json and db.execute(
                    "SELECT name FROM quality_rule_sets WHERE id=?", (identifier,)
                ).fetchone()["name"] == name:
                    return self.quality_rule_set(identifier)
                version += 1
                db.execute("UPDATE quality_rule_sets SET name=?,current_version=? WHERE id=?", (name, version, identifier))
            db.execute("INSERT INTO quality_rule_versions VALUES (?, ?, ?, ?, ?)", (
                identifier, version, rules_json, weights_json, datetime.now(timezone.utc).timestamp(),
            ))
        return self.quality_rule_set(identifier)

    def save_pipeline_task(self, task):
        result = json.dumps(task["result"], ensure_ascii=False) if task.get("result") is not None else None
        with self.db() as db:
            db.execute("""
                INSERT INTO pipeline_tasks (
                    id, dataset, revision, state, progress, phase, created_at,
                    finished_at, error, result, input_versions, kind, request_key
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    state=excluded.state, progress=excluded.progress, phase=excluded.phase,
                    finished_at=excluded.finished_at, error=excluded.error, result=excluded.result
            """, (
                task["id"], task["dataset"], task["revision"], task["state"], task["progress"],
                task["phase"], task["created_at"], task.get("finished_at"), task.get("error"),
                result, json.dumps(task["input_versions"], ensure_ascii=False),
                task.get("kind", "pipeline"), task.get("request_key"),
            ))
            if task.get("kind") in {"conversion", "comparison", "comparison_export"} and task["state"] in {"succeeded", "failed", "cancelled"}:
                db.execute("""
                    DELETE FROM pipeline_tasks WHERE id IN (
                        SELECT id FROM pipeline_tasks
                        WHERE kind=? AND state IN ('succeeded','failed','cancelled')
                        ORDER BY created_at DESC, id DESC LIMIT -1 OFFSET 100
                    )
                """, (task['kind'],))

    def pipeline_task(self, identifier):
        with self.db() as db:
            row = db.execute("SELECT * FROM pipeline_tasks WHERE id=?", (identifier,)).fetchone()
        return self._task_record(row) if row is not None else None

    def recent_pipeline_tasks(self):
        with self.db() as db:
            rows = db.execute("SELECT * FROM pipeline_tasks ORDER BY created_at DESC, id DESC LIMIT 100").fetchall()
        return [self._task_record(row) for row in rows]

    @staticmethod
    def _task_record(row):
        return {
            "id": row["id"], "dataset": row["dataset"], "revision": row["revision"],
            "state": row["state"], "progress": row["progress"], "phase": row["phase"],
            "created_at": row["created_at"], "finished_at": row["finished_at"],
            "error": row["error"], "result": json.loads(row["result"]) if row["result"] else None,
            "input_versions": json.loads(row["input_versions"]),
            "kind": row["kind"], "request_key": row["request_key"],
        }

    def recover_pipeline_tasks(self):
        """Resolve tasks interrupted by a process exit using the atomic dataset history."""
        with self.db() as db:
            rows = db.execute("SELECT * FROM pipeline_tasks WHERE state IN ('queued','running','committing')").fetchall()
        for row in rows:
            task_id = row["id"]
            committed = False
            if row["state"] == "committing":
                with self.db() as db:
                    versions = db.execute("SELECT step FROM versions WHERE dataset=?", (row["dataset"],)).fetchall()
                committed = any(json.loads(version["step"]).get("task_id") == task_id for version in versions)
            task = self.pipeline_task(task_id)
            task["finished_at"] = datetime.now(timezone.utc).timestamp()
            if committed:
                try:
                    task["result"] = (task["result"] or {}) | {
                        "dataset": self.pipeline_output(row["dataset"], task_id),
                    }
                    task["state"] = "succeeded"
                    task["progress"] = 100
                    task["phase"] = "complete; recovered after restart"
                except MissingDataset:
                    task["state"] = "failed"
                    task["error"] = "The output dataset was removed after the task committed."
            else:
                task["state"] = "failed"
                task["phase"] = "interrupted"
                task["error"] = (
                    "The service stopped before the conversion completed. Preview and export it again."
                    if task["kind"] == "conversion" else
                    "The service stopped before the comparison finished. Run it again; the input data was not changed."
                    if task["kind"] == "comparison" else
                    "The service stopped before the comparison export was prepared. Export it again; the input data was not changed."
                    if task["kind"] == "comparison_export" else
                    "The service stopped before the task committed; the previous dataset revision is intact."
                )
            self.save_pipeline_task(task)
        return len(rows)

    def delete_pipeline_tasks(self, identifiers):
        if not identifiers:
            return
        with self.db() as db:
            db.executemany("DELETE FROM pipeline_tasks WHERE id=?", [(identifier,) for identifier in identifiers])

    @contextmanager
    def db(self):
        with self.lock:
            with closing(sqlite3.connect(self.root / "catalog.sqlite3")) as db:
                db.row_factory = sqlite3.Row
                db.execute("PRAGMA foreign_keys=ON")
                db.execute("PRAGMA synchronous=EXTRA")
                with db:
                    yield db

    def _record(self, db, identifier):
        row = db.execute("""
            SELECT d.*, v.path, v.rows, v.fields, EXISTS(
                SELECT 1 FROM versions WHERE dataset=d.id AND position<d.cursor
            ) AS undo, EXISTS(
                SELECT 1 FROM versions WHERE dataset=d.id AND position>d.cursor
            ) AS redo
            FROM datasets d JOIN versions v ON v.dataset=d.id AND v.position=d.cursor
            WHERE d.id=?
        """, (identifier,)).fetchone()
        if row is None:
            raise MissingDataset("Dataset not found.")
        return row

    def _public(self, row):
        return {
            "id": row["id"], "name": row["name"], "alias": row["alias"],
            "rows": row["rows"], "columns": json.loads(row["fields"]),
            "revision": row["revision"], "can_undo": bool(row["undo"]),
            "can_redo": bool(row["redo"]),
        }

    def _require_revision(self, row, revision):
        if revision != row["revision"]:
            raise StaleRevision("The dataset changed. Refresh and preview the operation again.")

    def _version(self, db, identifier, position, frame, step):
        name = f"{identifier}-{uuid4().hex}.parquet"
        path = self.root / name
        partial = self.root / f'.{name}.partial'
        created = published = False
        try:
            with partial.open('xb') as output:
                created = True
                writer = _SnapshotOutput(output)
                try:
                    frame.write_parquet(writer)
                except pl.exceptions.PolarsError as error:
                    if writer.error is not None:
                        raise writer.error from error
                    raise
                output.flush()
                os.fsync(output.fileno())
            os.replace(partial, path)
            published = True
            _sync_directory(self.root)
            db.execute("INSERT INTO versions VALUES (?, ?, ?, ?, ?, ?)", (
                identifier, position, name, frame.height, json.dumps(columns(frame.schema)),
                json.dumps(step, ensure_ascii=False),
            ))
            return name
        except BaseException:
            if created:
                with suppress(OSError):
                    (path if published else partial).unlink(missing_ok=True)
            raise

    def import_results(self, token, since):
        """Look up recent import receipts, including records for deleted datasets."""
        with self.db() as db:
            receipts = db.execute("""
                SELECT item,fingerprint,dataset FROM import_receipts WHERE token=? AND created_at>=?
            """, (token, since)).fetchall()
            results = {}
            for receipt in receipts:
                try:
                    dataset = self._public(self._record(db, receipt["dataset"]))
                except MissingDataset:
                    dataset = None
                results[receipt["item"]] = (receipt["fingerprint"], dataset)
            return results

    def prune_import_receipts(self, before):
        with self.db() as db:
            db.execute("DELETE FROM import_receipts WHERE created_at<?", (before,))

    def add(self, name, frame, *, provenance=None, import_receipt=None):
        base = re.sub(r"[^a-z0-9]+", "_", Path(name).stem.lower()).strip("_") or "dataset"
        identifier = uuid4().hex
        created = None
        try:
            with self.db() as db:
                alias = f"data_{base[:42]}"
                suffix = 2
                while db.execute("SELECT 1 FROM datasets WHERE alias=?", (alias,)).fetchone():
                    alias = f"data_{base[:42]}_{suffix}"
                    suffix += 1
                db.execute("INSERT INTO datasets(id,name,alias) VALUES (?,?,?)", (identifier, name, alias))
                created = self._version(db, identifier, 0, frame, {"op": "import", **({"source": provenance} if provenance else {})})
                if import_receipt is not None:
                    db.execute("""
                        INSERT INTO import_receipts(token,item,fingerprint,created_at,dataset) VALUES (?,?,?,?,?)
                    """, (*import_receipt, identifier))
                return self._public(self._record(db, identifier))
        except BaseException:
            self._discard_unreferenced(created)
            raise

    def list(self):
        with self.db() as db:
            ids = db.execute("SELECT id FROM datasets ORDER BY rowid").fetchall()
            return [self._public(self._record(db, row["id"])) for row in ids]

    def get(self, identifier):
        with self.db() as db:
            return self._public(self._record(db, identifier))

    def current_snapshot_position(self, identifier, revision):
        """Return the cursor for a revision while the caller holds the workspace lock."""
        with self.db() as db:
            row = self._record(db, identifier)
            self._require_revision(row, revision)
            return row['cursor']

    def import_source_for_snapshot(self, identifier, revision, position):
        """Return recorded provenance only for the original retained import snapshot."""
        if position != 0:
            return None
        with self.db() as db:
            current = self._record(db, identifier)
            self._require_revision(current, revision)
            version = db.execute('SELECT step FROM versions WHERE dataset=? AND position=0', (identifier,)).fetchone()
            source = json.loads(version['step']).get('source') if version is not None else None
            return source if isinstance(source, dict) else None

    def replay_history(self, identifier, revision, position=None):
        """Read the steps for a pinned snapshot, including retired snapshot metadata."""
        with self.db() as db:
            current = self._record(db, identifier)
            self._require_revision(current, revision)
            position = current['cursor'] if position is None else position
            rows = db.execute("""
                SELECT position, step FROM versions WHERE dataset=? AND position<=?
                UNION ALL
                SELECT position, step FROM retired_version_steps WHERE dataset=? AND position<=?
                ORDER BY position
            """, (identifier, position, identifier, position)).fetchall()
        return rows if len(rows) == position + 1 else []

    def pipeline_output(self, identifier, task_id):
        """Return the immutable dataset version produced by one pipeline task."""
        with self.db() as db:
            dataset = db.execute("SELECT * FROM datasets WHERE id=?", (identifier,)).fetchone()
            if dataset is None:
                raise MissingDataset("Dataset not found.")
            version, result_revision = self._pipeline_version(db, identifier, task_id)
            bounds = db.execute("SELECT MIN(position), MAX(position) FROM versions WHERE dataset=?", (identifier,)).fetchone()
            return {
                "id": dataset["id"], "name": dataset["name"], "alias": dataset["alias"],
                "rows": version["rows"], "columns": json.loads(version["fields"]),
                "revision": result_revision, "can_undo": version["position"] > bounds[0],
                "can_redo": version["position"] < bounds[1],
            }

    @staticmethod
    def _pipeline_version(db, identifier, task_id):
        for version in db.execute("SELECT position,path,rows,fields,step FROM versions WHERE dataset=?", (identifier,)):
            step = json.loads(version["step"])
            if step.get("task_id") == task_id:
                result_revision = step.get("result_revision")
                if type(result_revision) is int:
                    return version, result_revision
                raise MissingDataset("The pipeline output revision is not recorded in workspace history.")
        raise MissingDataset("The pipeline output version is no longer in workspace history.")

    def pipeline_output_frame(self, identifier, task_id, revision):
        with self.db() as db:
            version, result_revision = self._pipeline_version(db, identifier, task_id)
            if result_revision != revision:
                raise StaleRevision("The pipeline output revision does not match this receipt.")
            return self._read_snapshot(self._existing_snapshot_path(version["path"]))

    def frame(self, identifier, revision=None):
        with self.db() as db:
            row = self._record(db, identifier)
            if revision is not None:
                self._require_revision(row, revision)
            return self._read_snapshot(self._existing_snapshot_path(row["path"]))

    def quality_input(self, identifier, revision=None):
        """Read the scanned snapshot and its import reference under the same catalog lock."""
        with self.db() as db:
            row = self._record(db, identifier)
            if revision is not None:
                self._require_revision(row, revision)
            initial = db.execute("""
                SELECT step FROM versions WHERE dataset=? AND position=0
                UNION ALL SELECT step FROM retired_version_steps WHERE dataset=? AND position=0
            """, (identifier, identifier)).fetchone()
            origin = json.loads(initial['step']).get('source') if initial is not None else None
            reference = {
                'dataset': {key: row[key] for key in ('id', 'name', 'revision', 'rows')},
                'import_source': origin, 'is_import_snapshot': origin is not None and row['cursor'] == 0,
            }
            return self._read_snapshot(self._existing_snapshot_path(row['path'])), reference

    def _snapshot_path(self, name):
        path = self.root / name
        if Path(name).name != name or path.is_symlink():
            raise ValueError("The workspace contains an unsafe snapshot path.")
        return path

    def _existing_snapshot_path(self, name):
        path = self._snapshot_path(name)
        try:
            details = path.stat()
            if not stat.S_ISREG(details.st_mode) or details.st_size < 12:
                raise SnapshotUnavailable()
        except OSError as error:
            raise SnapshotUnavailable() from error
        return path

    @staticmethod
    def _read_snapshot(path, **options):
        try:
            return pl.read_parquet(path, glob=False, **options)
        except (OSError, pl.exceptions.PolarsError) as error:
            raise SnapshotUnavailable() from error

    @staticmethod
    def _snapshot_scan(path):
        try:
            source = pl.scan_parquet(path, glob=False)
            return source, source.collect_schema()
        except (OSError, pl.exceptions.PolarsError) as error:
            raise SnapshotUnavailable() from error

    def _pin_snapshot(self, name):
        self._parquet_readers[name] = self._parquet_readers.get(name, 0) + 1

    def _release_snapshot(self, name):
        with self.lock:
            self._parquet_readers[name] -= 1
            if not self._parquet_readers[name]:
                del self._parquet_readers[name]
                self._discard_unreferenced(name)

    @contextmanager
    def open_analysis_input(self, identifier, revision=None):
        """Pin a catalog snapshot until all lazy reads and reductions finish."""
        with self.db() as db:
            row = self._record(db, identifier)
            if revision is not None:
                self._require_revision(row, revision)
            name = row["path"]
            path = self._existing_snapshot_path(name)
            self._pin_snapshot(name)
        try:
            source, _ = self._snapshot_scan(path)
            yield source, {"revision": row["revision"], "rows": row["rows"]}
        finally:
            self._release_snapshot(name)

    @contextmanager
    def open_query_inputs(self, sources, cancel_event):
        """Pin current revisions by opening their immutable Parquet snapshots."""
        opened = []
        try:
            with ExitStack() as files:
                with self.db() as db:
                    tables = {}
                    for source in sources:
                        if cancel_event.is_set():
                            raise InterruptedError("SQL query was cancelled by the client.")
                        row = self._record(db, source["id"])
                        self._require_revision(row, source["revision"])
                        name = row["path"]
                        path = self._existing_snapshot_path(name)
                        try:
                            tables[row["alias"]] = files.enter_context(pa.OSFile(str(path), "r"))
                        except (OSError, pa.ArrowException) as error:
                            raise SnapshotUnavailable() from error
                        self._pin_snapshot(name)
                        opened.append(name)
                yield tables
        finally:
            for name in opened:
                self._release_snapshot(name)

    def null_summary(self, identifier, revision):
        with self.db() as db:
            row = self._record(db, identifier)
            self._require_revision(row, revision)
            path = self._existing_snapshot_path(row['path'])
            try:
                with closing(pq.ParquetFile(path)) as parquet:
                    metadata = parquet.metadata
                    fields = list(parquet.schema_arrow)
            except (OSError, pa.ArrowException) as error:
                raise SnapshotUnavailable() from error
            physical = {}
            if metadata.num_row_groups:
                group = metadata.row_group(0)
                for index in range(group.num_columns):
                    name = group.column(index).path_in_schema
                    physical.setdefault(name, []).append(index)
            total, scan = 0, []
            for field in fields:
                indices = physical.get(field.name, [])
                if pa.types.is_nested(field.type) or len(indices) != 1:
                    scan.append(field.name)
                    continue
                counts = []
                for group_index in range(metadata.num_row_groups):
                    stats = metadata.row_group(group_index).column(indices[0]).statistics
                    if stats is None or not stats.has_null_count:
                        break
                    counts.append(stats.null_count)
                if len(counts) != metadata.num_row_groups:
                    scan.append(field.name)
                else:
                    total += sum(counts)
            if scan:
                counts = pl.scan_parquet(path).select(pl.col(name).null_count() for name in scan).collect(engine='streaming')
                total += sum(value or 0 for value in counts.row(0))
            return total

    def snapshot_inputs(self, identifier, revision, additional=(), *, load_frames=True,
                        max_input_bytes=None, check_cancel=None, additional_revisions=None,
                        limit_message="Cleaning inputs exceed the processing size limit. Use smaller datasets."):
        """Read a primary dataset and related inputs from one catalog snapshot."""
        identifiers = list(dict.fromkeys([identifier, *additional]))
        with self.db() as db:
            rows = {item: self._record(db, item) for item in identifiers}
            self._require_revision(rows[identifier], revision)
            for item, expected in (additional_revisions or {}).items():
                if expected is not None:
                    self._require_revision(rows[item], expected)
            frames = {}
            if load_frames:
                paths = {item: self._existing_snapshot_path(row["path"]) for item, row in rows.items()}
                if max_input_bytes is not None:
                    estimated = 0
                    for path in paths.values():
                        if check_cancel is not None:
                            check_cancel()
                        try:
                            estimated += parquet_uncompressed_bytes(path)
                        except (OSError, pa.ArrowException) as error:
                            raise SnapshotUnavailable() from error
                        if estimated > max_input_bytes:
                            raise ProcessingLimit(limit_message)
                decoded = 0
                for item, path in paths.items():
                    if check_cancel is not None:
                        check_cancel()
                    frame = self._read_snapshot(path)
                    if max_input_bytes is not None:
                        decoded += frame.estimated_size()
                        if decoded > max_input_bytes:
                            raise ProcessingLimit(limit_message)
                    frames[item] = frame
            versions = {
                item: {"id": row["id"], "name": row["name"], "alias": row["alias"], "revision": row["revision"]}
                for item, row in rows.items()
            }
            return frames, versions

    def comparison_history_inputs(self, identifier, revision, position, *, new_position=None, max_input_bytes, check_cancel):
        """Read two saved snapshots under one current-revision guard."""
        if type(position) is not int or position < 0 or (new_position is not None and (type(new_position) is not int or new_position < 0)):
            raise ValueError("Choose a valid history snapshot.")
        with self.db() as db:
            current = self._record(db, identifier)
            self._require_revision(current, revision)
            old = db.execute(
                "SELECT position, path, rows, fields FROM versions WHERE dataset=? AND position=?",
                (identifier, position),
            ).fetchone()
            new = current if new_position is None else db.execute(
                "SELECT position, path, rows, fields FROM versions WHERE dataset=? AND position=?",
                (identifier, new_position),
            ).fetchone()
            if old is None or new is None:
                raise SnapshotUnavailable("The selected history snapshot is no longer available.")
            paths = [self._existing_snapshot_path(row['path']) for row in (old, new)]
            estimated = 0
            frames = []
            for row, path in zip((old, new), paths, strict=True):
                check_cancel()
                _verify_snapshot_metadata(path, row['rows'], row['fields'])
                try:
                    estimated += parquet_uncompressed_bytes(path)
                except (OSError, pa.ArrowException) as error:
                    raise SnapshotUnavailable() from error
                if estimated > max_input_bytes:
                    raise ProcessingLimit('Comparison inputs exceed the processing size limit. Use smaller datasets.')
                frames.append(self._read_snapshot(path))
                if sum(frame.estimated_size() for frame in frames) > max_input_bytes:
                    raise ProcessingLimit('Comparison inputs exceed the processing size limit. Use smaller datasets.')
            identity = {'id': current['id'], 'name': current['name'], 'alias': current['alias'], 'revision': current['revision']}
            return frames[0], frames[1], {
                'old': identity | {'snapshot_position': position},
                'new': identity | {'snapshot_position': current['cursor'] if new_position is None else new_position},
            }

    def rows(self, identifier, offset, limit, search, filters, sort, descending, *, fields=None, revision=None):
        with self.open_analysis_input(identifier, revision) as (source, metadata):
            return page(source, offset, limit, search, filters, sort, descending, metadata["rows"],
                        fields=fields) | {"revision": metadata["revision"]}

    def row_fields(self, identifier, revision, indices, fields):
        with self.open_analysis_input(identifier, revision) as (source, metadata):
            low, high = min(indices), max(indices)
            if low < 0 or high >= metadata["rows"]:
                raise ValueError("The row index is outside the dataset.")
            schema = source.collect_schema()
            selected = _page_fields(schema, fields)
            index = _page_index(schema)
            query = source.select(cs.by_name(*selected)).with_row_index(index) if selected else source.with_row_index(index)
            query = query.slice(low, high - low + 1)
            if high - low + 1 != len(indices):
                query = query.filter(pl.col(index).is_in(indices))
            result = query.select(cs.by_name(index, *selected)).collect(engine="streaming")
            rows = dict(zip(result.get_column(index), _page_values(result, index), strict=True))
            return {"columns": columns(selected), "rows": [rows[row] for row in indices], "indices": indices,
                    "total": metadata["rows"], "revision": metadata["revision"]}

    def previous_cell(self, identifier, revision, index, field):
        """Read one aligned cell from the preceding saved snapshot."""
        with self.db() as db:
            current = self._record(db, identifier)
            self._require_revision(current, revision)
            if not 0 <= index < current["rows"]:
                raise ValueError("The row index is outside the dataset.")
            if not any(column["name"] == field for column in json.loads(current["fields"])):
                raise ValueError("Select existing fields for the row page.")
            if current["cursor"] == 0:
                return "initial", None
            step = json.loads(db.execute("SELECT step FROM versions WHERE dataset=? AND position=?",
                                         (identifier, current["cursor"])).fetchone()["step"])
            steps = step["steps"] if step["op"] == "pipeline" else [step]
            if any(item["op"] not in _CELL_COMPARABLE_OPERATIONS for item in steps):
                return "unaligned", None
            previous = db.execute("SELECT path, rows FROM versions WHERE dataset=? AND position=?",
                                  (identifier, current["cursor"] - 1)).fetchone()
            if previous is None:
                return "unavailable", None
            if previous["rows"] != current["rows"]:
                return "unaligned", None
            try:
                source, schema = self._snapshot_scan(self._existing_snapshot_path(previous["path"]))
                if field not in schema:
                    return "unaligned", None
                value = source.select(cs.by_name(field)).slice(index, 1).collect(engine="streaming").get_column(field)
            except (SnapshotUnavailable, OSError, pl.exceptions.PolarsError):
                return "unavailable", None
            return ("available", value) if len(value) == 1 else ("unavailable", None)

    def source_cell_reference(self, identifier, revision, index, field):
        """Find the original import when all intervening steps preserve row identity."""
        with self.db() as db:
            current = self._record(db, identifier)
            self._require_revision(current, revision)
            if not 0 <= index < current['rows']:
                raise ValueError("The row index is outside the dataset.")
            if not any(column['name'] == field for column in json.loads(current['fields'])):
                raise ValueError("Select existing fields for the row page.")
            versions = db.execute("""
                SELECT position,step FROM versions WHERE dataset=? AND position<=?
                UNION ALL
                SELECT position,step FROM retired_version_steps WHERE dataset=? AND position<=?
                ORDER BY position
            """, (identifier, current['cursor'], identifier, current['cursor'])).fetchall()
            if len(versions) != current['cursor'] + 1 or any(row['position'] != position for position, row in enumerate(versions)):
                return None
            origin = json.loads(versions[0]['step']).get('source')
            for version in versions[1:]:
                step = json.loads(version['step'])
                steps = step.get('steps') if step.get('op') == 'pipeline' else [step]
                if not isinstance(steps, list) or any(item.get('op') not in _CELL_COMPARABLE_OPERATIONS for item in steps):
                    return None
            return {'source': origin, 'rows': current['rows']} if isinstance(origin, dict) else None

    def commit(self, identifier, revision, frame, step):
        obsolete = []
        created = None
        with self.lock:
            try:
                with self.db() as db:
                    row = self._record(db, identifier)
                    self._require_revision(row, revision)
                    position = row["cursor"] + 1
                    obsolete = db.execute("SELECT path FROM versions WHERE dataset=? AND position>=?",
                                          (identifier, position)).fetchall()
                    db.execute("DELETE FROM versions WHERE dataset=? AND position>=?", (identifier, position))
                    created = self._version(db, identifier, position, frame, step)
                    db.execute("UPDATE datasets SET cursor=?, revision=revision+1 WHERE id=?", (position, identifier))
                    result = self._public(self._record(db, identifier))
            except BaseException:
                self._discard_unreferenced(created)
                raise
            self._remove_files(obsolete)
        return result

    def _discard_unreferenced(self, name):
        if not name:
            return
        try:
            with self.db() as db:
                if not db.execute('SELECT 1 FROM versions WHERE path=?', (name,)).fetchone():
                    (self.root / name).unlink(missing_ok=True)
        except (OSError, sqlite3.Error):
            pass  # Keep the file if the catalog cannot prove that it is unreferenced.

    def discard_partial_snapshots(self):
        """Remove incomplete writes while excluding concurrent snapshot writers."""
        removed = failed = 0
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            with os.scandir(self.root) as entries:
                for entry in entries:
                    if not _PARTIAL_SNAPSHOT_FILENAME.fullmatch(entry.name):
                        continue
                    try:
                        if entry.is_file(follow_symlinks=False):
                            Path(entry.path).unlink()
                            removed += 1
                    except OSError:
                        failed += 1
        return {'partials_removed': removed, 'partials_failed': failed}

    def quarantine_orphaned_snapshots(self, *, older_than_seconds=86400):
        """Move old, unreferenced DataKit snapshots aside without deleting them."""
        now = datetime.now(timezone.utc).timestamp()
        with self.db() as db:
            if db.execute('PRAGMA quick_check').fetchone()[0] != 'ok' or db.execute('PRAGMA foreign_key_check').fetchone():
                raise ValueError('The workspace catalog is not healthy; orphan cleanup was skipped.')
            referenced = {row['path'] for row in db.execute('SELECT path FROM versions')}
            retiring = {row['path'] for row in db.execute('SELECT path FROM pending_history_cleanup')}
            candidates = []
            for entry in os.scandir(self.root):
                if (_SNAPSHOT_FILENAME.fullmatch(entry.name) and entry.name not in referenced
                        and entry.name not in retiring and entry.name not in self._parquet_readers
                        and entry.is_file(follow_symlinks=False)):
                    if now - entry.stat(follow_symlinks=False).st_mtime >= older_than_seconds:
                        candidates.append(Path(entry.path))
            if not candidates:
                return {'moved': 0, 'failed': 0}
            folder = self.root.parent / f'.{self.root.name}.orphaned-snapshots'
            if folder.is_symlink():
                raise ValueError('The orphan snapshot directory cannot be a symbolic link.')
            folder.mkdir(mode=0o700, exist_ok=True)
            moved = failed = 0
            for source in candidates:
                try:
                    destination = folder / source.name
                    if os.name == 'nt':
                        os.rename(source, destination)
                    else:
                        os.link(source, destination, follow_symlinks=False)
                        source.unlink()
                    moved += 1
                except OSError:
                    failed += 1
            return {'moved': moved, 'failed': failed}

    def move(self, identifier, revision, direction):
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row = self._record(db, identifier)
            self._require_revision(row, revision)
            operator, order = ('<', 'DESC') if direction < 0 else ('>', 'ASC')
            versions = db.execute(f"""
                SELECT position, path, rows, fields FROM versions WHERE dataset=? AND position{operator}?
                ORDER BY position {order}
            """, (identifier, row['cursor']))
            skipped = 0
            for version in versions:
                try:
                    path = self._existing_snapshot_path(version['path'])
                    _verify_snapshot_metadata(path, version['rows'], version['fields'])
                except ValueError:
                    skipped += 1
                    continue
                db.execute("UPDATE datasets SET cursor=?, revision=revision+1 WHERE id=?", (version['position'], identifier))
                result = self._public(self._record(db, identifier))
                if skipped:
                    result['skipped_unavailable'] = skipped
                return result
            if skipped:
                raise SnapshotUnavailable("No readable snapshot is available in that direction. Try the other history direction or restore a workspace backup.")
            return self._public(row)

    def _history_snapshot_available(self, name):
        # Inspect only the file envelope here. Undo and Redo validate the footer metadata before opening a revision.
        try:
            path = self._existing_snapshot_path(name)
            with path.open('rb') as source:
                if source.read(4) != b'PAR1':
                    return False
                footer_position = source.seek(-8, os.SEEK_END)
                footer = source.read(8)
                return footer[4:] == b'PAR1' and 0 < int.from_bytes(footer[:4], 'little') <= footer_position - 4
        except (ValueError, OSError):
            return False

    def history(self, identifier):
        with self.db() as db:
            row = self._record(db, identifier)
            versions = db.execute("""
                SELECT position, step, path FROM versions WHERE dataset=?
                UNION ALL
                SELECT position, step, NULL AS path FROM retired_version_steps WHERE dataset=?
                ORDER BY position
            """, (identifier, identifier)).fetchall()
            steps = []
            for version in versions:
                path = version['path']
                available = path is not None and self._history_snapshot_available(path)
                state = 'available' if available else 'removed' if path is None else 'unavailable'
                step = json.loads(version['step'])
                step.pop('_replay', None)
                steps.append(step | {
                    'position': version['position'], 'snapshot_available': available, 'snapshot_state': state,
                })
            return {'position': row['cursor'], 'revision': row['revision'], 'steps': steps}

    def history_snapshot_schema(self, identifier, revision, position):
        """Return one retained snapshot's fields, guarded by the current revision."""
        if type(position) is not int or position < 0:
            raise ValueError("Choose a valid history snapshot.")
        with self.lock, self.db() as db:
            current = self._record(db, identifier)
            self._require_revision(current, revision)
            snapshot = db.execute(
                "SELECT path, fields FROM versions WHERE dataset=? AND position=?", (identifier, position),
            ).fetchone()
            if snapshot is None or not self._history_snapshot_available(snapshot['path']):
                raise SnapshotUnavailable("The selected history snapshot is no longer available.")
            return {'revision': current['revision'], 'position': position, 'columns': json.loads(snapshot['fields'])}

    def history_snapshot_row(self, identifier, revision, position, row, field_offset, field_limit):
        """Read one bounded page of fields from a retained snapshot without changing the cursor."""
        if type(position) is not int or position < 0 or type(row) is not int or row < 0 or type(field_offset) is not int or field_offset < 0:
            raise ValueError("Choose a valid history snapshot and row.")
        with self.lock, self.db() as db:
            current = self._record(db, identifier)
            self._require_revision(current, revision)
            snapshot = db.execute(
                "SELECT path, rows, fields FROM versions WHERE dataset=? AND position=?", (identifier, position),
            ).fetchone()
            if snapshot is None:
                raise SnapshotUnavailable("The selected history snapshot is no longer available.")
            if row >= snapshot['rows']:
                raise ValueError("The row index is outside the dataset.")
            path = self._existing_snapshot_path(snapshot['path'])
            _verify_snapshot_metadata(path, snapshot['rows'], snapshot['fields'])
            fields = json.loads(snapshot['fields'])
            selected = fields[field_offset:field_offset + field_limit]
            source, _ = self._snapshot_scan(path)
            try:
                frame = source.select(cs.by_name(*(field['name'] for field in selected))).slice(row, 1).collect(engine='streaming')
            except (OSError, pl.exceptions.PolarsError) as error:
                raise SnapshotUnavailable() from error
            return frame, len(fields)

    def _history_cleanup_plan(self, db, keep_undo, identifier):
        if type(keep_undo) is not int or not 0 <= keep_undo <= 1000:
            raise ValueError("Keep between 0 and 1,000 undo snapshots per dataset.")
        if identifier is not None and (not isinstance(identifier, str) or not identifier):
            raise ValueError("Select a dataset or the whole workspace.")
        if identifier is None:
            datasets = db.execute("SELECT id,name,cursor,revision FROM datasets ORDER BY rowid").fetchall()
        else:
            datasets = [self._record(db, identifier)]
        summary = {"datasets": [], "snapshot_count": 0, "bytes": 0}
        candidates = []
        versions = []
        for dataset in datasets:
            selected = db.execute("""
                SELECT position,path FROM versions WHERE dataset=? AND position<?
                ORDER BY position DESC LIMIT -1 OFFSET ?
            """, (dataset["id"], dataset["cursor"], keep_undo)).fetchall()
            if not selected:
                continue
            dataset_bytes = 0
            fingerprint = []
            for row in selected:
                name = row["path"]
                path = self._snapshot_path(name)
                if not _SNAPSHOT_FILENAME.fullmatch(name):
                    raise ValueError("The workspace contains an unsafe snapshot path.")
                if not path.is_file():
                    raise ValueError("A planned history snapshot is missing. Check workspace storage before cleaning history.")
                details = path.stat()
                dataset_bytes += details.st_size
                candidates.append((dataset["id"], row["position"], name, details.st_size, details.st_mtime_ns))
                fingerprint.append((row["position"], name, details.st_size, details.st_mtime_ns))
            summary["datasets"].append({
                "id": dataset["id"], "name": dataset["name"], "snapshot_count": len(selected), "bytes": dataset_bytes,
            })
            summary["snapshot_count"] += len(selected)
            summary["bytes"] += dataset_bytes
            versions.append((dataset["id"], dataset["revision"], dataset["cursor"], fingerprint))
        return summary, candidates, versions

    def history_cleanup_preview(self, keep_undo, identifier=None):
        with self.db() as db:
            summary, _, versions = self._history_cleanup_plan(db, keep_undo, identifier)
        return summary, versions

    def prune_history(self, keep_undo, identifier, verify):
        """Retire confirmed undo snapshots, preserving provenance and steps."""
        with self.lock:
            with self.db() as db:
                db.execute("BEGIN IMMEDIATE")
                summary, candidates, versions = self._history_cleanup_plan(db, keep_undo, identifier)
                verify(versions)
                if any(path in self._parquet_readers for _, _, path, _, _ in candidates):
                    raise StaleRevision("A snapshot is still in use. Wait for active tasks and preview again.")
                positions = [(dataset, position) for dataset, position, _, _, _ in candidates]
                db.executemany("""
                    INSERT INTO retired_version_steps(dataset,position,step)
                    SELECT dataset,position,step FROM versions WHERE dataset=? AND position=?
                """, positions)
                db.executemany("INSERT INTO pending_history_cleanup VALUES (?,?,?)",
                               [(name, size, modified) for _, _, name, size, modified in candidates])
                db.executemany("DELETE FROM versions WHERE dataset=? AND position=?", positions)
            cleanup = self.finish_history_cleanup({name for _, _, name, _, _ in candidates})
            with self.db() as db:
                pending = db.execute("SELECT COUNT(*),COALESCE(SUM(bytes),0) FROM pending_history_cleanup").fetchone()
            cleanup.update(pending_files=pending[0], pending_bytes=pending[1])
            return summary | cleanup | {"updated_datasets": [self.get(item["id"]) for item in summary["datasets"]]}

    def finish_history_cleanup(self, selected=None):
        """Resume deletion of files already retired by a confirmed cleanup."""
        result = {"removed_files": 0, "removed_bytes": 0, "pending_files": 0, "pending_bytes": 0}
        with self.db() as db:
            rows = db.execute("SELECT path,bytes,modified_ns FROM pending_history_cleanup").fetchall()
            for row in rows:
                name = row["path"]
                if selected is not None and name not in selected:
                    continue
                try:
                    path = self._snapshot_path(name)
                    if (name in self._parquet_readers or not _SNAPSHOT_FILENAME.fullmatch(name)
                            or db.execute("SELECT 1 FROM versions WHERE path=?", (name,)).fetchone()):
                        raise ValueError("The queued file is not safe to remove.")
                    try:
                        details = path.stat()
                        size = details.st_size
                        if size != row["bytes"] or details.st_mtime_ns != row["modified_ns"]:
                            raise ValueError("The queued snapshot was changed.")
                        path.unlink()
                    except FileNotFoundError:
                        size = None
                except (OSError, ValueError):
                    result["pending_files"] += 1
                    result["pending_bytes"] += row["bytes"]
                else:
                    db.execute("DELETE FROM pending_history_cleanup WHERE path=?", (name,))
                    if size is not None:
                        result["removed_files"] += 1
                        result["removed_bytes"] += size
        return result

    def storage_status(self):
        """Report referenced snapshot sizes and free space without altering history."""
        with self.db() as db:
            rows = db.execute('''SELECT v.path, v.position, d.cursor FROM versions v
                                 JOIN datasets d ON d.id=v.dataset''').fetchall()
            current = historical = missing = 0
            for row in rows:
                name = row['path']
                if not isinstance(name, str) or Path(name).name != name:
                    raise ValueError('The workspace contains an unsafe snapshot path.')
                path = self.root / name
                try:
                    if path.is_symlink() or not path.is_file():
                        missing += 1
                        continue
                    size = path.stat().st_size
                except OSError:
                    missing += 1
                    continue
                if row['position'] == row['cursor']:
                    current += size
                else:
                    historical += size
            disk = shutil.disk_usage(self.root)
            pending = db.execute("SELECT COUNT(*),COALESCE(SUM(bytes),0) FROM pending_history_cleanup").fetchone()
            return {'snapshot_count': len(rows), 'current_bytes': current, 'history_bytes': historical,
                    'missing_snapshots': missing, 'free_bytes': disk.free, 'disk_total_bytes': disk.total,
                    'pending_history_files': pending[0], 'pending_history_bytes': pending[1]}

    def delete(self, identifier):
        with self.lock:
            with self.db() as db:
                self._record(db, identifier)
                obsolete = db.execute("SELECT path FROM versions WHERE dataset=?", (identifier,)).fetchall()
                db.execute("DELETE FROM datasets WHERE id=?", (identifier,))
            self._remove_files(obsolete)

    def _remove_files(self, entries):
        for row in entries:
            if row["path"] in self._parquet_readers:
                continue
            try:
                (self.root / row["path"]).unlink(missing_ok=True)
            except OSError:
                # Catalog changes have committed. A locked snapshot can be reclaimed later.
                pass

    @staticmethod
    def _sha256(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as source:
            while chunk := source.read(1024 * 1024):
                digest.update(chunk)
        return digest.hexdigest()

    def backup(self, destination: Path) -> dict:
        """Create a verified, non-overwriting workspace archive."""
        destination = Path(destination).expanduser().resolve()
        if destination.is_relative_to(self.root.expanduser().resolve()):
            raise ValueError("Store workspace backups outside the workspace directory.")
        if destination.exists():
            raise FileExistsError(f"Backup destination already exists: {destination}")
        destination.parent.mkdir(parents=True, exist_ok=True)
        with self.lock:
            catalog = self.root / "catalog.sqlite3"
            if not catalog.is_file():
                raise ValueError("The workspace catalog is missing.")
            with self.db() as db:
                check = db.execute("PRAGMA integrity_check").fetchone()[0]
                if check != "ok":
                    raise ValueError(f"The workspace catalog failed its integrity check: {check}")
                records = db.execute("SELECT dataset,position,path,rows,fields FROM versions ORDER BY dataset,position").fetchall()
                datasets = db.execute("SELECT COUNT(*) FROM datasets").fetchone()[0]
            catalog_info = {"path": "catalog.sqlite3", "size": catalog.stat().st_size, "sha256": self._sha256(catalog)}
            snapshots = []
            for row in records:
                name = row["path"]
                if not isinstance(name, str) or Path(name).name != name or not name.endswith(".parquet"):
                    raise ValueError("The workspace contains an unsafe snapshot path.")
                try:
                    path = self._existing_snapshot_path(name)
                    _verify_snapshot_metadata(path, row['rows'], row['fields'])
                    snapshots.append({"path": name, "size": path.stat().st_size, "sha256": self._sha256(path)})
                except (OSError, SnapshotUnavailable) as error:
                    raise SnapshotUnavailable(f'Workspace snapshot is missing or unreadable: {name}') from error
            manifest = {
                "format": "hanziva-datakit-workspace",
                "version": 1,
                "created_at": datetime.now(timezone.utc).isoformat(),
                "datasets": datasets,
                "versions": len(records),
                "catalog": catalog_info,
                "snapshots": snapshots,
            }
            temp = destination.with_name(f".{destination.name}.{uuid4().hex}.partial")
            try:
                with zipfile.ZipFile(temp, "w", compression=zipfile.ZIP_STORED, allowZip64=True) as archive:
                    archive.write(catalog, "catalog.sqlite3")
                    for record in records:
                        archive.write(self.root / record["path"], record["path"])
                    archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
                with temp.open('rb+') as output:
                    os.fsync(output.fileno())
                if os.name == 'nt':
                    os.rename(temp, destination)
                else:
                    os.link(temp, destination)
                    temp.unlink()
                _sync_directory(destination.parent)
            except BaseException:
                with suppress(OSError):
                    temp.unlink(missing_ok=True)
                raise
        return {"path": str(destination), "datasets": datasets, "versions": len(records),
                "bytes": destination.stat().st_size, "sha256": self._sha256(destination)}

    @classmethod
    def restore(cls, backup: Path, destination: Path) -> dict:
        """Verify an archive fully, then atomically restore it to an empty directory."""
        backup = Path(backup).expanduser().resolve()
        destination = Path(destination).expanduser().resolve()
        if not backup.is_file():
            raise FileNotFoundError(backup)
        if backup == destination or backup.is_relative_to(destination):
            raise ValueError("The backup archive cannot be inside the restore directory.")
        destination.parent.mkdir(parents=True, exist_ok=True)
        if destination.exists() and (not destination.is_dir() or any(destination.iterdir())):
            raise ValueError("Restore destination must be a new or empty directory.")
        staging = Path(tempfile.mkdtemp(prefix=f".{destination.name}.restore-", dir=destination.parent))
        try:
            with zipfile.ZipFile(backup, "r") as archive:
                infos = archive.infolist()
                names = [info.filename for info in infos]
                if len(names) != len(set(names)) or len(names) > 100_002:
                    raise ValueError("The backup contains duplicate or excessive archive entries.")
                if sum(info.file_size for info in infos) > 50 * 1024 * 1024 * 1024:
                    raise ValueError("The backup exceeds the 50 GiB restore limit.")
                for info in infos:
                    if info.is_dir() or normpath(info.filename) != info.filename or info.filename.startswith(("/", "\\")) or "\\" in info.filename:
                        raise ValueError("The backup contains an unsafe archive path.")
                    if (info.external_attr >> 16) & 0o170000 == 0o120000:
                        raise ValueError("The backup contains a symbolic link.")
                if "manifest.json" not in names or "catalog.sqlite3" not in names:
                    raise ValueError("This is not a HANZIVA DataKit workspace backup.")
                manifest_info = archive.getinfo("manifest.json")
                if manifest_info.file_size > 16 * 1024 * 1024:
                    raise ValueError("The backup manifest is too large.")
                manifest = json.loads(archive.read("manifest.json"))
                if manifest.get("format") != "hanziva-datakit-workspace" or manifest.get("version") != 1:
                    raise ValueError("This workspace backup version is not supported.")
                catalog_info = manifest.get("catalog")
                snapshot_list = manifest.get("snapshots")
                if not isinstance(catalog_info, dict) or not isinstance(snapshot_list, list):
                    raise ValueError("The backup manifest is incomplete.")
                expected = {"manifest.json", "catalog.sqlite3"}
                for snapshot in snapshot_list:
                    name = snapshot.get("path") if isinstance(snapshot, dict) else None
                    if not isinstance(name, str) or Path(name).name != name or not name.endswith(".parquet") or name in expected:
                        raise ValueError("The backup manifest contains an unsafe snapshot path.")
                    expected.add(name)
                if set(names) != expected:
                    raise ValueError("The backup archive entries do not match its manifest.")

                extracted = []
                for entry in [catalog_info, *snapshot_list]:
                    name = entry.get("path")
                    info = archive.getinfo(name)
                    if info.file_size != entry.get("size") or not isinstance(entry.get("sha256"), str):
                        raise ValueError(f"Backup size metadata does not match {name}.")
                    target = staging / name
                    with archive.open(info) as source, target.open("xb") as output:
                        shutil.copyfileobj(source, output, 1024 * 1024)
                    if cls._sha256(target) != entry["sha256"]:
                        raise ValueError(f"Backup checksum does not match {name}.")
                    extracted.append(name)

            catalog = staging / "catalog.sqlite3"
            with closing(sqlite3.connect(catalog)) as db:
                db.execute("PRAGMA foreign_keys=ON")
                if db.execute("PRAGMA user_version").fetchone()[0] > WORKSPACE_SCHEMA_VERSION:
                    raise ValueError("This backup uses a newer workspace catalog. Upgrade DataKit before restoring it.")
                if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise ValueError("The restored workspace catalog is corrupt.")
                if db.execute("PRAGMA foreign_key_check").fetchone() is not None:
                    raise ValueError("The restored workspace catalog has broken references.")
                datasets = db.execute("SELECT id,name,alias,cursor FROM datasets").fetchall()
                versions = db.execute("SELECT dataset,position,path,rows,fields FROM versions").fetchall()
            if len(datasets) != manifest.get("datasets") or len(versions) != manifest.get("versions"):
                raise ValueError("The backup manifest counts do not match its catalog.")
            refs = {row[2]: row for row in versions}
            if set(refs) != set(extracted) - {"catalog.sqlite3"}:
                raise ValueError("The catalog and backup snapshots do not match.")
            dataset_ids = {row[0] for row in datasets}
            for identifier, name, alias, cursor in datasets:
                if not identifier or not name or not alias or not any(row[0] == identifier and row[1] == cursor for row in versions):
                    raise ValueError("A restored dataset is missing its current version.")
            for identifier, position, name, rows, fields in versions:
                if identifier not in dataset_ids or Path(name).name != name:
                    raise ValueError("The restored catalog references an invalid snapshot.")
                _verify_snapshot_metadata(staging / name, rows, fields)

            if destination.exists():
                destination.rmdir()
            os.replace(staging, destination)
            return {"path": str(destination), "datasets": len(datasets), "versions": len(versions)}
        except zipfile.BadZipFile as exc:
            raise ValueError("The workspace backup is not a valid ZIP archive.") from exc
        finally:
            if staging.exists():
                shutil.rmtree(staging, ignore_errors=True)

    def restore_in_place(self, backup: Path) -> dict:
        """Replace the workspace while retaining a safety archive or the previous directory."""
        root = self.root.expanduser().resolve()
        root.parent.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(prefix=f".{root.name}.incoming-", dir=root.parent))
        staging.rmdir()
        try:
            restored = self.restore(backup, staging)
            Workspace(staging)
            timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            safety_path = root.parent / f"{root.name}-before-restore-{timestamp}-{uuid4().hex[:8]}.zip"
            safety_kind = 'archive'
            displaced = root.parent / f".{root.name}.previous-{uuid4().hex}"
            with self.lock:
                if self._parquet_readers:
                    raise StaleRevision("Wait for active analyses to finish before restoring the workspace.")
                try:
                    self.backup(safety_path)
                except SnapshotUnavailable:
                    safety_kind = 'workspace_directory'
                # Invalidate revisions held by browser tabs from either workspace.
                # Restored IDs and revision numbers can otherwise coincide with a
                # different current snapshot after a rollback.
                with self.db() as current_db, closing(sqlite3.connect(staging / 'catalog.sqlite3')) as restored_db, restored_db:
                    current_max = current_db.execute('SELECT COALESCE(MAX(revision), 0) FROM datasets').fetchone()[0]
                    restored_max = restored_db.execute('SELECT COALESCE(MAX(revision), 0) FROM datasets').fetchone()[0]
                    next_revision = max(current_max, restored_max) + 1
                    if next_revision > 2**53 - 1:
                        raise ValueError('Workspace revision space is exhausted; contact support before restoring.')
                    restored_db.execute('UPDATE datasets SET revision = ?', (next_revision,))
                os.replace(root, displaced)
                try:
                    os.replace(staging, root)
                except BaseException:
                    try:
                        os.replace(displaced, root)
                    except OSError as rollback_error:
                        safety_detail = f" The safety backup is at {safety_path}." if safety_kind == 'archive' else ''
                        raise OSError(
                            f"Workspace restore was interrupted. The previous workspace is at {displaced}.{safety_detail}"
                        ) from rollback_error
                    raise
            if safety_kind == 'archive':
                shutil.rmtree(displaced, ignore_errors=True)
            else:
                try:
                    preserved = safety_path.with_suffix('')
                    os.replace(displaced, preserved)
                    safety_path = preserved
                except OSError:
                    safety_path = displaced
            return restored | {'safety_backup': str(safety_path), 'safety_backup_kind': safety_kind}
        finally:
            if staging.exists():
                shutil.rmtree(staging, ignore_errors=True)


def _page_fields(schema, fields):
    if fields is None:
        return schema
    if any(field not in schema for field in fields):
        raise ValueError("Select existing fields for the row page.")
    return {field: schema[field] for field in fields}


def _page_index(schema):
    index = "__datakit_row"
    while index in schema:
        index += "_"
    return index


def _page_values(result, index):
    if result.width == 1:
        return [{} for _ in range(result.height)]
    # Format temporal values before conversion to Python to preserve nanoseconds.
    return present_temporals(result.drop(index), nested=True, duration=True, all_durations=True).to_dicts()


def page(frame, offset=0, limit=50, search="", filters=(), sort=None, descending=False, total=None, *, schema=None, fields=None):
    if schema is None:
        schema = frame.collect_schema()
    selected = _page_fields(schema, fields)
    index = _page_index(schema)
    query = frame.with_row_index(index)
    if search and schema:
        query = query.filter(pl.any_horizontal(
            text_column(name, dtype).str.to_lowercase()
            .str.contains(search.lower(), literal=True).fill_null(False) for name, dtype in schema.items()
        ))
    for item in filters:
        query = query.filter(filter_expression(schema, item.get("column"), item.get("op", "eq"), item.get("value")))
    if total is None or search or filters:
        total = query.select(pl.len()).collect(engine="streaming").item()
    if sort is not None:
        if sort not in schema:
            raise ValueError("Select a valid sort column.")
        query = query.sort(cs.by_name(sort), descending=descending, nulls_last=True, maintain_order=True)
    result = query.slice(offset, limit).select(cs.by_name(index, *selected)).collect(engine="streaming")
    return {"columns": columns(selected), "rows": _page_values(result, index),
            "indices": result.get_column(index).to_list(), "total": total}
