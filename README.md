# HANZIVA DataKit

[简体中文](README.zh-CN.md)

**[Try the English seven-order exercise](https://yhqt-code.github.io/hanziva-labs/datakit/)** · [中文演示](https://yhqt-code.github.io/hanziva-datakit/#workbench)

HANZIVA DataKit is an open-source, local-first data workbench for browsing, cleaning, validating, comparing, and visualizing tabular files. It runs on your computer with no account, API key, or telemetry.

For a SQLite database in WAL mode, first run `datakit snapshot-sqlite /path/to/source.db --output snapshot.sqlite` on the computer holding the original database and its WAL files, then import `snapshot.sqlite`. Copying only the main database file can omit committed rows. The source application must provide an accessible, consistent database and any required WAL files; a snapshot cannot recover files that are already missing. Use a new output path.

![Data browser with a retail dataset and its field inspector](output/playwright/datakit-workbench.png)

![Six-second workbench tour: browse the sample, inspect analysis, page through frequency results, and reach JSON export](output/playwright/datakit-workbench-tour.gif)

## Start the workbench

### Install the public preview

<!-- datakit:release-install:start -->
Download the wheel and its SHA-256 file from the [v0.5.0 release](https://github.com/YHQT-code/hanziva-datakit/releases/tag/v0.5.0). With Python 3.11 or 3.12, check the wheel against the downloaded checksum, then run these commands in the download directory:

```sh
python -m pip install ./hanziva_datakit-0.5.0-py3-none-any.whl
datakit serve
```

Use `shasum -a 256 hanziva_datakit-0.5.0-py3-none-any.whl` on macOS, `sha256sum hanziva_datakit-0.5.0-py3-none-any.whl` on Linux, or `Get-FileHash -Algorithm SHA256 .\hanziva_datakit-0.5.0-py3-none-any.whl` in Windows PowerShell. Installing dependencies may require an internet connection. On Windows, `py` may be used in place of `python`.
<!-- datakit:release-install:end -->

Open the [local workbench](http://127.0.0.1:18765) and follow the seven-order walkthrough linked on the release page. Use the CSV and template from the installed release; the exercise identifies records by key and checks their expected values before editing.

### Build from source

Install Python 3.11+ and Node.js 22.12+. From this directory:

```sh
npm --prefix apps/web ci
npm --prefix apps/web run build
python -m pip install -e .
datakit serve
```

Open [the local workbench](http://127.0.0.1:18765). In an empty workspace, import your own files or choose **Start seven-order exercise** and follow [this checkout’s walkthrough](docs/edge-case-walkthrough.md). Use `--port 18766` if the default port is in use, or `--workspace PATH` to select the storage directory. When an existing workspace needs an upgrade, `--migration-backup-dir PATH` places its automatic pre-upgrade backup in an existing directory outside the workspace.

For an isolated Python environment, substitute `uv sync` and `uv run datakit serve`. To build an installable wheel with bundled frontend assets, build the web app first and run `uv build --wheel`. Docker users can run `docker compose up --build` and open the same loopback address. See the public preview linked above for its Python and operating-system verification and trial status.

## Workflows

In the data browser, row numbers identify positions in the current dataset revision. Filtering and sorting preserve those numbers, so they match the edit dialog and field review. They are distinct from physical line numbers in the original file.

| Tool | What you can do |
| --- | --- |
| Import & browser | Stage several files, inspect detected text settings, select multiple Excel worksheets or one SQLite table, lock CSV/TSV/XLSX fields to text, integer, number, exact decimal, boolean, date or datetime, inspect conversion failures by source row, preview rows, and import. When cache space is available, confirming the same preview reuses its parsed frame from a temporary local cache. Batch import shows progress and can stop after the current file or workbook sheet finishes. Successful items remain available, and you can continue with the remaining items in the same dialog. Search, filter, sort, hide or pin fields, expand nested cell values, and edit scalar cells by double click or keyboard. Field layout preferences persist per dataset in this browser. |
| Clean | Preview changed rows before and after processing, samples of rows removed by missing-value or duplicate handling, and input-row examples of failed type conversions. Sample row numbers refer to the current input revision. Applying requires the same settings and input revisions as the preview; preview again after a service restart. Apply the operation in the background and follow its progress. Cancellation takes effect before saving. Reopen Clean data for the same dataset in the same tab to check the result after a disconnect or reload. Completed changes can be undone or redone. Joins report key-type mismatches, duplicate right-side keys, and output row growth before application. Masking changes a new revision only; source files and earlier revisions can retain original values. View the revision history in the inspector. |
| Quality & analysis | Check missing values, duplicates and business rules, save reusable versioned rule sets, inspect statistics, and produce frequencies, grouped aggregates, cross-tabs, pivots and correlations. Analysis previews report their pinned dataset revision, matched source count, calculation scope and returned result count; large result tables can be paged. Frequency, grouped, cross-tab and pivot results can be downloaded in full as JSONL for the previewed revision. Pivots select at most 100 categories and reject more than 2 million cells; exports use the same limits. Filter the data or use cross analysis for larger results. The browser downloads completed JSONL files directly. Correlation matrices are capped at 100 numeric fields. |
| Charts | Build bars, lines, areas, pies, scatter plots, histograms, box plots or correlation heatmaps. Chart notes show the matched data range, aggregation and sampling rule. Histograms and box plots use all finite numeric values after filtering and report the sample count; null and non-finite values are excluded. Box plot quartiles use linear interpolation. Histograms use equal-width bins and show a constant-valued field as one bin. Export PNG or SVG. |
| Converter & comparison | Select fields and encoding, optionally neutralize spreadsheet formula-like text in CSV/TSV exports, split or combine outputs, split large XLSX exports within the worksheet row limit, and review values read back from temporary files written with the selected settings. Export requires the previewed settings and input revisions; preview again after restarting the service. Compare tables by a unique key with exact matching or an exact decimal absolute tolerance for row values. Summary means use floating-point arithmetic and can round. |
| SQL | Query imported aliases using one SELECT statement with highlighting, completion and local history. Results show the executed SQL and input revisions; changing the editor or inputs requires rerunning before saving or exporting. History records run time and source revisions in this browser; it may contain sensitive SQL text and can be cleared from the workbench. Export the preview, or download the complete result as CSV within the documented time, row and file-size limits. |
| Pipelines | Compose steps, preview results, apply a single revision, export data and reports, and save or load versioned JSON templates. Preview pins every input revision; apply is rejected if an input changes. An optional minimum quality score blocks commits and CLI output when the score is missing or below the threshold. Apply tasks show step progress and can be cancelled between steps before commit. |

CSV, TSV, XLSX, JSON, JSONL and Parquet support importing and exporting. SQLite is read-only. Imports create local working copies. Exporting from the CLI or SDK refuses to overwrite an existing file.

Cleaning and pipeline steps check up to 512 MiB of input and output frame data. Joins count matching rows before building the result, including rows multiplied by duplicate keys. Joins and appends allow up to 2 million rows and 50 million cells, subject to the estimated output size. Native processing can use additional memory.

Frequency, grouped, cross-tab, and pivot analysis check up to 512 MiB of selected input fields and up to 1 million groups or pivot column candidates before aggregating. Pivots also check their 2 million cell budget against the selected categories. Narrow the filter or choose grouping fields with fewer distinct values to bring previews and full exports within these limits.

After downloading a full analysis JSONL, save its optional export context alongside it. The context records the input revision, settings, filter, result scope and the file's SHA-256; it may contain filter values. Pivot context also counts source rows omitted by the category limit. Current-page JSON includes its page scope and analysis settings.

Web imports accept up to 512 MiB of decoded table data. Parquet imports also check the uncompressed size declared in the footer before decoding. CSV and TSV fidelity checks reread only fields that need type locks or numeric and timestamp verification.

The import dialog shows up to 24 fields and eight sample rows per page. Search field names or show fields with warnings to find their type settings and diagnostics. The 2 MiB preview limit can shorten sample text and omit oversized cells or metadata. Import applies the chosen settings to the complete dataset.

Use Tab to enter the data grid, arrow keys to move through cells and headers, and Enter or F2 to open a cell. Home and End move across the current row. Ctrl or Command with Home or End jumps to the first or last cell. Page Up and Page Down switch pages. Tab leaves the grid. Escape closes a cell dialog and returns keyboard focus to the cell.

Use **Columns** to jump to field search. Search by field name or move through the pages, then show, hide, or pin the field. Escape closes the inspector and returns focus to the control that opened it.

In a narrow window, **Open navigation** moves focus to the current tool. Choose a tool to move focus to its workspace. Escape closes navigation and returns to the opening button.

## CLI

```sh
datakit --version
datakit profile examples/retail_orders.csv
datakit profile orders.csv --column-type order_id=text --column-type amount=decimal
datakit validate examples/retail_orders.csv --minimum-score 90
datakit clean examples/retail_orders.csv --deduplicate --key order_id
datakit convert examples/retail_orders.csv --to parquet --output orders.parquet
datakit convert comments.csv --to csv --formula-safe --allow-lossy --output comments-safe.csv
datakit diff old.csv new.csv --key order_id
datakit diff old.csv new.csv --key order_id --offset 100 --limit 100 --changes-output all-changes.jsonl
datakit diff old.csv new.csv --key order_id --tolerance 0.01
datakit backup workspace-backup.zip
datakit verify-backup workspace-backup.zip --expected-sha256 CHECKSUM
datakit restore workspace-backup.zip --workspace ./restored-workspace
datakit run examples/orders.pipeline.json --preview
datakit run examples/orders.pipeline.json --output ./orders.cleaned.parquet
datakit run examples/orders.pipeline.json --minimum-score 90
datakit run examples/orders.pipeline.json --bind customers=customers.xlsx
datakit verify-delivery orders-delivery.zip
datakit verify-conversion-export datakit-export.zip --receipt datakit-export.zip.receipt.json
datakit schema
```

`datakit run --output PATH` selects the destination while retaining the template's export settings. A relative override uses the current directory. The [import and pipeline walkthrough](docs/edge-case-walkthrough.md) shows expected results for both the workbench and CLI.

Commands emit JSON with schema_version: 1; runtime errors exit 2 and write a versioned error object to stderr. Use repeatable `--column-type FIELD=TYPE` options on file-based commands to lock fields to text, integer, number, decimal, boolean, date or datetime; `--all-text` keeps unassigned columns as text. With `--minimum-score`, a score below the threshold or a report without a usable score (for example, an empty input) exits 3, so an empty result cannot pass a quality gate. Quality reports include each dimension's failure and sample counts. Use `--verbose` before a command for status logging where available. Use `--input PATH` when running a workbench-exported template that has no input path. Pipeline input, secondary sources, and output paths in JSON resolve next to the template.

The version 1 pipeline schema is available from `datakit schema`, the workbench's **Download schema** action, and `GET /api/pipeline/schema`. Templates save stable secondary-input bindings instead of workspace IDs; the workbench resolves a binding to a dataset alias, and CLI users map it to a local path with repeatable `--bind NAME=PATH` options. Primary `input_options` and secondary step `input_options` preserve worksheet, encoding, delimiter and per-field type settings for CLI reruns. See `examples/orders.pipeline.json` for a primary-input type-lock example. When using a template in the workbench, import the active datasets with the same settings first. Existing templates that use relative `source` paths continue to work. Specify the primary input in the template's `input` field or with `--input PATH`.

## Python SDK

```python
from pathlib import Path

from datakit.analytics import profile
from datakit.files import read_file
from datakit.pipeline import run_pipeline

frame = read_file(Path("examples/retail_orders.csv"))
print(profile(frame))
result, report = run_pipeline(frame, {
    "version": 1,
    "steps": [{"op": "deduplicate", "keys": ["order_id"]}],
    "rules": [{"column": "order_id", "type": "unique"}],
})
```

See the [Python SDK contract](docs/python-sdk.md) for supported modules, error types and compatibility policy.

## Quality scoring and operational limits

In the workbench, load a saved quality rule set by version. Saving a change creates a new version. Refresh to the latest version before saving if the rule set changed in another window. Issue previews and JSONL downloads use the dataset revision, rules and weights from the scan. Run a new scan after changing any of these.

Each dimension is the percentage of its configured checks that passed; reports include failure, sample, and passed counts for each dimension. Select a detected issue in the workbench to page through source rows and export all matching evidence as JSONL. The default score is the equal-weight mean of applicable dimensions. You can set different weights or zero out a dimension. An empty dimension such as business rules without any rules is omitted. Reports distinguish scored data from empty or unscored input. With an explicit CLI minimum, anything without a usable score fails the gate. IQR outliers are advisory.

Descriptive statistics read the current page of up to 32 fields. Search by name to reach a field directly, or download the full profile as JSON. Both views use one dataset revision. Numeric statistics show how many finite values each field contributed and use linear interpolation for quartiles. Correlation reports Pearson coefficients and pairwise sample counts. A coefficient is empty when the pair has too few finite values, has a constant field, or produces a non-finite result. Choose two fields or filter the source rows if the matrix exceeds the 512 MiB input budget. Scatter plots sample up to 1,000 evenly spaced finite pairs from the filtered rows in source order. The chart, source table and image exports use the same sample.

The [chart and conversion walkthrough](docs/export-review.md) shows how to verify the plotted sample, read back a split CSV conversion, and compare the actual output files with their receipt.

The data browser paginates rows and renders only the rows and fields around the viewport, along with pinned fields that fit and the focused cell. The browser requests the nearby fields in batches. Horizontal scrolling reads newly needed fields by source row and dataset revision, while search, filters, and sort still use the full table. Import and mutation currently use in-memory frames. Analysis scans the selected Parquet revision, reads fields needed for the filter and calculation, and runs reductions with Polars' streaming engine. Exact quantiles, correlation and high-cardinality grouping can still retain relevant data in memory. SQL opens only referenced Parquet snapshots and reads selected fields in Arrow batches. Eligible filters are pushed down into the scan. Browser uploads are limited to 256 MiB per file and 1 GiB total across staged imports; parsed preview caches are best-effort and capped at 512 MiB total. Uploaded sources expire after one hour. The service cleans expired sources from its private staging directory at startup or during import requests. Reloading the same browser tab after a service restart restores the pending import settings and skips items already committed. File names for failed or not-yet-staged inputs are kept in session storage so they can be reselected; the browser cannot restore the local file handles. Same-tab recovery requires session storage. When browser storage and Web Locks are available, choose “Save for later” and use the workspace menu to continue a separate draft in another tab or after restarting the browser on the same origin. An open draft can only be edited in one tab. File names and parsing settings remain in browser storage until the draft is closed or storage is cleared; file bytes remain in the expiring server staging area. When staging expires, use “Check import status and recover” in the dialog or reload the same tab, then reselect the source and review the import settings. Commit receipts are retained for a limited time; if they have expired, check the workspace for earlier imports before retrying. For an expired Excel workbook, open the workspace in another tab to check existing imports, then select and preview only the worksheets still needed; none are selected automatically. Closing the import dialog discards the staged sources. Workspace backups exclude pending source files. Temporary preview, export, and backup files are cleaned up when the server next starts. SQL queries have a 30-second execution timeout and a 1 GiB DuckDB memory limit. SQL previews return up to 9,999 rows and 8 MiB of JSON, retaining whole rows and reporting the truncation reason. Full CSV exports have separate limits of 1,000,000 rows and 512 MiB. The browser downloads the finished file directly. You can cancel preparation in DataKit or cancel the transfer in the browser. The service allows up to three prepared, pending, or transferring SQL exports at once. Unclaimed downloads expire after five minutes. SQL preview and export requests cancel DuckDB work when the client disconnects. Pipeline task state and progress are stored in the workspace catalog. On restart, commit history distinguishes completed tasks from tasks interrupted before commit; cancellation takes effect at a step boundary and is disabled once commit starts. The SQLite workspace catalog records its schema version and refuses to open when it was created by a newer DataKit version. Workspace backups contain the catalog and every referenced revision, with checksums. Restore verifies the catalog and Parquet files before replacing a workspace. The workbench keeps a safety archive or preserves the previous directory when a snapshot is unavailable. CLI restore targets a new or empty directory. XLSX reads cached formula values, and text format detection is heuristic. CSV/TSV/XLSX imports can lock individual fields to text, integer, number, exact decimal, boolean, date or datetime. The preview lists unconvertible values and their source row numbers; these values import as null and are counted. CSV/TSV exports can optionally prefix formula-like text with an apostrophe to reduce spreadsheet formula execution risk; the preview lists changed fields and counts because this mode changes exported values. The converter preview reads back up to five rows from each of the first five planned files using the selected format, encoding, delimiter and safety settings. Samples beyond the 2 MiB preview limit are listed without row data. Web conversion runs allow up to 500 files and 512 MiB of finished files per export. A ZIP also has a separate 512 MiB cap. The browser downloads the result directly, and incomplete exports are cleaned up if cancelled or over budget. It also reports the full output file list and row counts, and carries the source revisions through export so changed inputs require a fresh preview. Comparison details are paged. Report exports for analysis, comparison and quality evidence are limited to 1,000,000 records and 512 MiB. They show progress while preparing and discard unfinished files on cancellation, limit errors or timeout. The two-minute timeout is checked at safe points between operations. Use Parquet where preserving column types matters. Scatter plots, grouped charts and interactive SQL previews have displayed result limits.

[Format compatibility](docs/format-compatibility.md) · [Installation and troubleshooting](docs/troubleshooting.md) · [Release procedure](docs/releasing.md) · [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md) · [Changelog](CHANGELOG.md) · [MIT License](LICENSE)

For a concrete import walkthrough with expected values and source-row diagnostics, see [the edge-case example](docs/edge-case-walkthrough.md).
The [monthly reconciliation example](docs/monthly-reconciliation.md) covers duplicate keys, exact decimals, and full difference exports.

To free space, open the workspace menu and select **Clean up undo snapshots**. Choose one dataset or the whole workspace and how many undo snapshots to keep, then preview and confirm. The current snapshot, redo snapshots, import provenance and operation records remain. Make a backup first if you may need the removed snapshots. The service resumes confirmed file cleanup after a restart.

New workspace snapshots carry a creation SHA-256. The workbench checks it before reading and caches a successful check while the file's operating-system identity and timestamps remain unchanged; a first read after restarting may take longer for large snapshots. Older snapshots without a recorded creation checksum cannot receive this check. These checks do not protect against changes made while a file is actively being read or replace a verified backup.

## Reproducible performance benchmark

Run these commands individually from the repository root.

```sh
uv run --locked python benchmarks/datakit_benchmark.py --scenario narrow
uv run --locked python benchmarks/datakit_benchmark.py --scenario wide
uv run --locked python benchmarks/datakit_benchmark.py --scenario xlsx
uv run --locked python benchmarks/datakit_benchmark.py --scenario history
```

The [macOS arm64 reference results](output/benchmark/2026-11-28-macos-arm64-v4.json) record the exact commits, hardware and software versions, individual samples, peak process RSS, and sampled disk usage. With 1 million rows, importing the 49.8 MB CSV and preparing its first page took a median 4.17 s. The first page of the stored Parquet snapshot took 8.3 ms, and the filtered and sorted page took 147.8 ms at P95. In the 1,200-column scenario, projecting 16 fields reduced the 150-row response from 3.14 MB to 40.7 KB. The XLSX scenario covers 1,000 rows. The history scenario covers 1% and 20% dirty rows, nine revision writes, Undo, Redo, and three cancellations recorded with no revision committed.

The [development-version narrow-table run](output/benchmark/2026-11-29-macos-arm64-v5-dev-narrow.json) separately measures the first page after reopening a workspace, when its in-process snapshot-checksum cache is empty. On the recorded M1 Max, the 1 million-row synthetic data compressed to a 3.09 MB Parquet snapshot; median first-page time was 8.24 ms in the existing workspace and 9.89 ms after reopening. These three samples use warm operating-system caches and exclude browser rendering; they are not cold-disk or cross-platform results. The record distinguishes the running checkout version from stale installed metadata.

Each default scenario uses three repeats. P95 is the largest observed sample at that count. The timing from import to first page includes file decoding, snapshot commit, and JSON serialization. Upload and browser paint are outside that measurement. Results use synthetic data and existing operating-system caches. Disk usage samples cover the temporary scenario directory. Platform-specific and cold-cache behavior require separate measurements.
