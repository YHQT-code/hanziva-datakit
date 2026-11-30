#!/usr/bin/env python3
"""Run one DataKit benchmark scenario in an isolated, temporary workspace."""

from __future__ import annotations

import argparse
import json
import math
import os
import platform
import statistics
import subprocess
import sys
import tempfile
import time
from datetime import date
from pathlib import Path
from threading import Event, Lock, Thread
from uuid import uuid4

import polars as pl
from fastapi.responses import JSONResponse
from openpyxl import Workbook

from datakit.analytics import analyze
from datakit import __version__, version_info
from datakit.api import browser_json_data
from datakit.cleaning import transform
from datakit.engine_identity import ENGINE_IDENTITY
from datakit.files import export_file, read_file
from datakit.query import query
from datakit.store import Workspace

try:
    import resource
except ImportError:  # Windows
    resource = None


REPOSITORY = Path(__file__).resolve().parents[1]
PAGE_ROWS = 150
VIEW_FIELDS = 16
DISK_INTERVAL = 0.05
DEFAULT_ROWS = {"narrow": 1_000_000, "wide": 2_000, "xlsx": 1_000, "history": 300_000}


def write_orders(path: Path, rows: int) -> None:
    with path.open("w", encoding="utf-8", newline="\n") as output:
        output.write("order_id,customer_id,amount,region,created_at\n")
        for index in range(rows):
            output.write(
                f"ORD-{index:010d},{index % 100000},{(index % 1000000) / 100:.2f},"
                f"Region-{index % 12:02d},2026-{index % 12 + 1:02d}-{index % 28 + 1:02d}\n"
            )


def summarize(durations: list[float]) -> dict:
    if not durations:
        return {"runs": 0, "samples_seconds": [], "median_seconds": None, "p95_seconds": None}
    order = sorted(durations)
    return {
        "runs": len(durations),
        "samples_seconds": [round(duration, 6) for duration in durations],
        "median_seconds": round(statistics.median(durations), 6),
        "p95_seconds": round(order[math.ceil(len(order) * 0.95) - 1], 6),
    }


class DiskPeak:
    """Sample apparent file sizes in the benchmark's temporary directory."""

    def __init__(self, root: Path):
        self.root = root
        self.peak = 0
        self.finished = Event()
        self.lock = Lock()
        self.thread = Thread(target=self.sample_until_finished, daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.finished.set()
        self.thread.join()
        self.sample()

    def sample_until_finished(self):
        while not self.finished.wait(DISK_INTERVAL):
            self.sample()

    def sample(self):
        size = 0
        for folder, _, names in os.walk(self.root):
            for name in names:
                try:
                    size += os.stat(Path(folder) / name, follow_symlinks=False).st_size
                except FileNotFoundError:
                    continue  # A partial file was committed or removed between listing and stat.
        with self.lock:
            self.peak = max(size, self.peak)

    def measure(self, operation, repeats: int, *, cleanup=None) -> dict:
        durations = []
        for _ in range(repeats):
            start = time.perf_counter()
            value = operation()
            durations.append(time.perf_counter() - start)
            self.sample()
            if cleanup is not None:
                cleanup(value)
        return summarize(durations)


def command_output(*command):
    try:
        result = subprocess.run(command, cwd=REPOSITORY, text=True, capture_output=True, timeout=3, check=True)
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout.strip() or None


def environment() -> dict:
    hardware = {"architecture": platform.machine(), "logical_cpus": os.cpu_count()}
    if sys.platform == "darwin":
        hardware["model"] = command_output("sysctl", "-n", "hw.model")
        hardware["cpu"] = command_output("sysctl", "-n", "machdep.cpu.brand_string")
        memory = command_output("sysctl", "-n", "hw.memsize")
        hardware["memory_bytes"] = int(memory) if memory else None
    return {
        "os": platform.platform(),
        "hardware": hardware,
        "python": platform.python_version(),
        "polars": pl.__version__,
        "datakit": __version__,
        "datakit_origin": version_info()['origin'],
        "installed_metadata_version": version_info()['distribution_version'],
        "engine_source_sha256": ENGINE_IDENTITY['source_sha256'],
        "commit": command_output("git", "rev-parse", "HEAD"),
        "tracked_changes": bool(command_output("git", "status", "--porcelain", "--untracked-files=no")),
    }


def peak_rss_mib() -> float | None:
    if resource is None:
        return None
    value = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return round(value / (1024 * 1024 if sys.platform == "darwin" else 1024), 2)


def page(workspace, dataset, *, fields=None, search="", filters=(), sort=None, descending=False):
    return workspace.rows(dataset["id"], 0, PAGE_ROWS, search, filters, sort, descending,
                          fields=fields, revision=dataset["revision"])


def page_body(payload) -> bytes:
    return JSONResponse(browser_json_data(payload)).body


def import_to_first_page(workspace, source, fields=None):
    dataset = workspace.add(source.name, read_file(source))
    page_body(page(workspace, dataset, fields=fields))
    return dataset["id"]


def narrow(root, disk, args):
    source = root / "orders.csv"
    write_orders(source, args.rows)
    workspace = Workspace(root / "workspace")
    first_page = disk.measure(lambda: import_to_first_page(workspace, source), args.repeats, cleanup=workspace.delete)
    frame = read_file(source)
    dataset = workspace.add(source.name, frame)
    parquet_bytes = sum(path.stat().st_size for path in workspace.root.glob("*.parquet"))

    def grouped_analysis():
        with workspace.open_analysis_input(dataset["id"], dataset["revision"]) as (source, _):
            analyze(source, {"mode": "group", "x": "region", "y": "amount", "aggregate": "sum", "limit": 100})

    def sql_aggregate():
        with workspace.open_query_inputs([dataset], Event()) as tables:
            query(tables, "SELECT region, COUNT(*) AS rows, SUM(amount) AS amount FROM data_orders GROUP BY region",
                  limit=100)

    work = {
        "csv_read": lambda: read_file(source),
        "workspace_first_page": lambda: page_body(page(workspace, dataset)),
        "workspace_first_page_after_reopen": lambda: page_body(page(Workspace(workspace.root), dataset)),
        "workspace_filtered_sorted_page": lambda: page_body(page(
            workspace, dataset, search="Region-03", sort="customer_id", descending=True,
        )),
        "grouped_aggregation": grouped_analysis,
        "read_only_sql_aggregate": sql_aggregate,
        "cleaning_transform": lambda: transform(frame, {"op": "upper", "column": "region"}),
    }
    measurements = {"csv_import_to_first_page": first_page}
    measurements.update({name: disk.measure(operation, args.repeats) for name, operation in work.items()})
    exported = root / "export.parquet"
    backup = root / "workspace.zip"
    measurements["parquet_export"] = disk.measure(lambda: export_file(frame, exported), args.repeats,
                                                   cleanup=lambda _: exported.unlink())
    measurements["workspace_backup"] = disk.measure(lambda: workspace.backup(backup), args.repeats,
                                                     cleanup=lambda _: backup.unlink())
    return {
        "dataset": {"rows": frame.height, "columns": frame.width, "csv_bytes": source.stat().st_size,
                    "parquet_bytes": parquet_bytes},
        "measurements": measurements,
    }


def wide(root, disk, args):
    values = pl.int_range(args.rows, eager=True)
    frame = pl.DataFrame({f"field_{index:04d}": values + index for index in range(args.columns - 2)})
    frame = frame.with_columns(
        marker=pl.when(values % 7 == 0).then(pl.lit("selected")).otherwise(pl.lit("plain")),
        rank=args.rows - values,
    )
    source = root / "wide.parquet"
    export_file(frame, source)
    near, far = frame.columns[:VIEW_FIELDS], frame.columns[-VIEW_FIELDS:]
    workspace = Workspace(root / "workspace")
    first_page = disk.measure(lambda: import_to_first_page(workspace, source, near), args.repeats,
                              cleanup=workspace.delete)
    dataset = workspace.add(source.name, frame)

    def new_fields():
        payload = workspace.row_fields(dataset["id"], dataset["revision"], queried["indices"], far)
        return page_body(payload)

    query_options = {"search": "selected", "sort": "rank"}
    queried = page(workspace, dataset, fields=near, **query_options)
    if not queried["indices"]:
        raise RuntimeError("The wide-table scenario produced no matching source rows.")

    measurements = {
        "parquet_import_to_first_page": first_page,
        "first_page_projected": disk.measure(lambda: page_body(page(workspace, dataset, fields=near)), args.repeats),
        "first_page_all_fields": disk.measure(lambda: page_body(page(workspace, dataset)), args.repeats),
        "filtered_sorted_page_projected": disk.measure(
            lambda: page_body(page(workspace, dataset, fields=near, **query_options)), args.repeats,
        ),
        "far_fields_by_source_row": disk.measure(new_fields, args.repeats),
    }
    return {
        "dataset": {"rows": frame.height, "columns": frame.width, "parquet_bytes": source.stat().st_size,
                    "viewport_fields": len(near), "filtered_rows": queried["total"]},
        "measurements": measurements,
        "response_bytes": {
            "first_page_projected": len(page_body(page(workspace, dataset, fields=near))),
            "first_page_all_fields": len(page_body(page(workspace, dataset))),
            "far_fields_by_source_row": len(new_fields()),
        },
    }


def xlsx(root, disk, args):
    source = root / "orders.xlsx"
    workbook = Workbook(write_only=True)
    sheet = workbook.create_sheet("Orders")
    sheet.append(["order_id", "quantity", "amount", "region", "order_date"])
    for row in range(args.rows):
        sheet.append([f"{row:08}", row % 30, row / 100, "North" if row % 2 else "South", date(2026, 1, row % 28 + 1)])
    workbook.save(source)
    workbook.close()

    workspace = Workspace(root / "workspace")
    measurements = {
        "xlsx_read": disk.measure(lambda: read_file(source), args.repeats),
        "xlsx_import_to_first_page": disk.measure(lambda: import_to_first_page(workspace, source), args.repeats,
                                                  cleanup=workspace.delete),
    }
    return {"dataset": {"rows": args.rows, "columns": 5, "xlsx_bytes": source.stat().st_size},
            "measurements": measurements}


def dirty_orders(rows, percent):
    return pl.DataFrame({"id": pl.int_range(rows, eager=True)}).with_columns(
        region=pl.when(pl.col("id") % 100 < percent).then(pl.lit("  North ")).otherwise(pl.lit("North")),
    )


def cancellation(workspace, frame, repeats):
    from fastapi.testclient import TestClient
    from datakit.api import create_app

    timings = []
    attempts = []
    step = {"op": "trim", "column": "region"}
    with TestClient(create_app(workspace.root)) as client:
        for _ in range(repeats):
            dataset = workspace.add("cancel-cleaning", frame)
            identifier = dataset["id"]
            clean = f"/api/datasets/{identifier}/clean"
            preview = client.post(clean, json={"revision": 0, "step": step}).raise_for_status().json()
            task = uuid4().hex
            submitted = client.post(clean, json={
                "revision": 0, "step": step, "task_id": task, "preview": False,
                "input_versions": preview["input_versions"], "preview_token": preview["preview_token"],
            }).raise_for_status().json()
            job = "/api/jobs/" + task
            start = time.perf_counter()
            receipt = client.delete(job)
            if receipt.status_code != 409:
                receipt.raise_for_status()
            while True:
                result = client.get(job).raise_for_status().json()
                if result["state"] in {"cancelled", "succeeded", "failed"}:
                    break
                if time.perf_counter() - start > 30:
                    raise RuntimeError("The cleaning task did not reach a terminal state within 30 seconds.")
                time.sleep(0.005)
            if result["state"] == "failed":
                raise RuntimeError(result["error"])
            revision = workspace.get(identifier)["revision"]
            if result["state"] == "cancelled":
                if revision != 0:
                    raise RuntimeError("Cancellation unexpectedly committed a revision.")
                timings.append(time.perf_counter() - start)
            attempts.append({"submitted_state": submitted["state"], "cancel_http_status": receipt.status_code,
                             "terminal_state": result["state"], "dataset_revision": revision})
            workspace.delete(identifier)
    return summarize(timings) | {"attempts": attempts}


def history(root, disk, args):
    workspace = Workspace(root / "workspace")
    step = {"op": "trim", "column": "region"}
    measurements = {}
    dirty_inputs = {}
    for percent in (1, 20):
        frame = dirty_orders(args.rows, percent)
        _, report = transform(frame, step)
        dirty_inputs[f"{percent}_percent"] = report["affected"]
        measurements[f"cleaning_trim_{percent}_percent_dirty"] = disk.measure(lambda: transform(frame, step), args.repeats)

    dataset = workspace.add("history", frame)

    def write_version():
        nonlocal frame, dataset
        step = {"op": "edit", "column": "region", "row": 0, "value": f"Edited {dataset['revision']}"}
        frame, _ = transform(frame, step)
        dataset = workspace.commit(dataset["id"], dataset["revision"], frame, step)

    def history_move(direction):
        nonlocal dataset
        dataset = workspace.move(dataset["id"], dataset["revision"], direction)
        return page_body(page(workspace, dataset))

    measurements["edit_and_write_revision"] = disk.measure(write_version, args.revisions)
    measurements["undo_to_first_page"] = disk.measure(lambda: history_move(-1), args.repeats)
    measurements["redo_to_first_page"] = disk.measure(lambda: history_move(1), args.repeats)
    position = workspace.history(dataset["id"])["position"]
    if position != args.revisions:
        raise RuntimeError(f"Expected {args.revisions} committed edits, found {position}.")
    measurements["cancel_cleaning_before_commit"] = cancellation(workspace, dirty_orders(args.rows, 20), args.repeats)
    return {"dataset": {"rows": args.rows, "columns": 2, "dirty_rows": dirty_inputs, "history_writes": position},
            "measurements": measurements}


SCENARIOS = {"narrow": narrow, "wide": wide, "xlsx": xlsx, "history": history}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scenario", choices=SCENARIOS, default="narrow")
    parser.add_argument("--rows", type=int, help="Input rows. Defaults vary by scenario.")
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--columns", type=int, default=1200, help="Wide Parquet column count.")
    parser.add_argument("--revisions", type=int, default=9, help="History edits committed before undo and redo.")
    args = parser.parse_args()
    if args.rows is None:
        args.rows = DEFAULT_ROWS[args.scenario]
    if args.rows < 1 or args.repeats < 1:
        parser.error("--rows and --repeats must be positive.")
    if args.scenario == "wide" and args.columns < 3:
        parser.error("--columns must be at least 3 in the wide scenario.")
    if args.scenario == "history" and args.revisions < args.repeats:
        parser.error("--revisions must be at least --repeats so every undo and redo changes the version.")

    with tempfile.TemporaryDirectory(prefix="datakit-benchmark-") as temporary:
        root = Path(temporary)
        with DiskPeak(root) as disk:
            results = SCENARIOS[args.scenario](root, disk, args)
        output = {
            "benchmark": "hanziva-datakit-local-v5",
            "scenario": args.scenario,
            "environment": environment(),
            "run_conditions": {
                "repeats": args.repeats,
                "page_rows": PAGE_ROWS,
                "cache": "Fresh temporary workspace. OS file caches are left as-is; timing samples keep run order.",
                "first_page": "File decode, snapshot commit, row page and JSON serialization. Excludes upload and browser paint.",
                "reopen_first_page": "New Workspace object and empty in-process checksum cache per sample; operating-system file caches are not cleared.",
                "p95": "Nearest rank; with three runs this is the maximum of those observed samples.",
                "disk": f"Apparent bytes in the temporary tree, sampled every {DISK_INTERVAL:g} seconds and at measured operation boundaries.",
                "rss": "Process high-water mark, including setup. Null on Windows when resource usage is unavailable.",
            },
            **results,
            "peak_process_rss_mib": peak_rss_mib(),
            "sampled_peak_disk_bytes": disk.peak,
        }
        print(json.dumps(output, indent=2))


if __name__ == "__main__":
    main()
