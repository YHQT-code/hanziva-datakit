# Python SDK contract

DataKit supports Python 3.11 and later. Read `datakit.__version__` for the installed distribution version. The current package is 0.x, so callers should pin their dependency and review release notes before upgrading; this page lists the intended public imports but does not promise 1.0 compatibility yet.

## Public modules

- `datakit.files`: `read_file`, `inspect_file`, `conversion_info`, and `export_file`.
- `datakit.cleaning`: `transform`.
- `datakit.analytics`: `profile`, `validate`, `analyze`, `diff`, `iter_diff_changes`, `quality_issue_rows`, and `iter_quality_issue_rows`. `analyze(frame, options)` accepts a Polars DataFrame or LazyFrame and returns `total`, `offset`, `limit`, and `truncated` with its result page; set a nonnegative `offset` to retrieve the next page while the calculation still covers the full matching frame. Correlation output is capped at the first 100 numeric fields and reports when fields were omitted. `diff(old, new, keys, offset=0, limit=200, tolerance=0)` uses exact comparison by default; a finite non-negative absolute tolerance can treat near-equal numeric row values as unchanged. Pass a decimal string for an exact tolerance; the result reports string inputs as text and numeric inputs as numbers. Summary means use floating-point arithmetic and may round.

Both comparison functions accept a shared `filters` list of `{"column", "op", "value"}` objects. All conditions must match, and each filter field must have the same name and type in both inputs. `diff` returns the effective conditions and each side's original and matching row counts under `scope`. Pass the same filters and tolerance to `iter_diff_changes` to generate complete row-level evidence.

Both comparison functions also accept `column_tolerances={'amount': '0.01'}` and an optional `column_tolerance_units={'amount': 'USD'}`. Each override applies only to its named shared numeric non-key field; the global `tolerance` is the fallback for other numeric fields and can be labeled with `numeric_tolerance_unit`. Units are user-supplied report metadata, not conversion or currency checks. Decimal strings preserve the exact threshold. Pass the same settings to both functions. Choose thresholds in the field's own units and filter currencies separately when necessary.

Comparison changes containing NaN or infinity include `non_finite.before` and `non_finite.after` path markers. Python callers receive native numeric values; JSON serialization uses null placeholders alongside the markers. See the monthly reconciliation guide for the JSONL contract and legacy receipt behavior.

`diff` also returns `input_schemas` for both input frames, with ordered field names and Polars type descriptions. The workbench export receipt records a canonical digest of these schemas; a separate schema document remains downloadable when the schema does not fit in the receipt. Use `verify-comparison-schema` to check that document against its receipt.

Comparison summary means use floating-point arithmetic and may round or overflow, even when the underlying field is an integer or exact decimal. Each changed numeric summary identifies the mean method; a non-finite computed statistic is marked in `nonfinite_statistics` and its JSON value is null. Minimum and maximum differences involving mixed numeric types are calculated without converting exact integers or decimals to floats; a float is interpreted as its stored binary value. Such differences, and differences too large for a finite float, are returned as exact decimals and serialized as text.
- `datakit.pipeline`: `run_pipeline`. Secondary-input steps use `binding` as a portable logical name; the SDK supplies `resolve_dataset(step)` to map it to a local frame. The CLI maps the same name with `--bind NAME=PATH`, while the workbench maps it to a workspace dataset alias.
- `datakit.query`: `query` for a bounded, read-only SELECT over an explicit mapping of local aliases to Polars frames.

`query` and `export_query_csv` reject referenced frames containing nanosecond durations or timezone-aware nanosecond timestamps by default, including nested fields: DuckDB can reduce these values to microseconds before comparison or calculation. The check covers a referenced frame even when the risky field is not selected. Pass `allow_submicrosecond_loss=True` only after accepting that risk; it does not restore lost precision. SQL-created values follow DuckDB's own precision rules. Direct SQL interval results currently require an explicit cast to text for DataKit to represent them.

To query other fields without accepting that risk, pass `exclude_submicrosecond_fields=True`. The entire top-level field containing a risky value is removed from the SQL input schema, including from `SELECT *`; it cannot be used in SQL filters or expressions. This option and `allow_submicrosecond_loss=True` are mutually exclusive.

Functions accept and return Polars `DataFrame` objects where a table is involved. Transformations return a new frame and report; they do not mutate the caller's frame. `export_file` creates a new output path and raises `FileExistsError` instead of replacing an existing file. For a portable secondary-input step, put its logical name in `binding`; the SDK resolver maps the step to a supplied local frame.

`diff` and `iter_diff_changes` accept the optional keyword `change_type` (`added`, `removed` or `modified`). The report's per-type summary counts cover all changes; `changes_total` covers the selected type. The CLI exposes the same filter as `--change-type`, including for JSONL export.

Pivot analysis selects at most 100 categories and rejects results exceeding 2 million cells (distinct row keys multiplied by selected categories). Filter the input or use cross analysis when the limit is exceeded; the same limit applies to workbench exports.

Analysis result pages render top-level nanosecond datetimes and time values as ISO strings with nine fractional digits. Browser rows and quality evidence also preserve these values inside nested structures, and represent nanosecond durations as text with an `ns` suffix. This preserves distinctions that Python datetime objects cannot represent. Full workbench JSONL exports use the same representation.

Field profiles report nanosecond datetime and time minima and maxima as ISO strings with nine fractional digits, and nanosecond duration bounds as text with an `ns` suffix.

String field profiles report `nulls`, `empty_strings`, and `whitespace_only` separately. Quality completeness rules treat all three as missing.

```python
from pathlib import Path

from datakit.analytics import validate
from datakit.cleaning import transform
from datakit.files import export_file, read_file

source = Path("orders.csv")
frame = read_file(source, infer_types=True, column_types={"order_id": "text", "amount": "decimal"})
cleaned, report = transform(frame, {"op": "trim", "column": "customer"})
quality = validate(cleaned, [{"type": "required", "column": "order_id"}])
export_file(cleaned, Path("orders-clean.parquet"))
print(report, quality["status"])
```

`read_file` supports CSV, TSV, XLSX, JSON, JSONL, Parquet and read-only SQLite. Field type locks are available for CSV, TSV and XLSX. `export_file` supports CSV, TSV, XLSX, JSON, JSONL and Parquet. Conversion warnings require `allow_lossy=True`; CSV/TSV spreadsheet-safe text rewriting is opt-in with `formula_safe=True` and is reported as a warning.

For JSON and JSONL, `read_file(path, json_text_columns=['amount'])` stores the selected fields as JSON literal text to preserve precision and nested values. The CLI accepts repeatable `--json-text-column amount`; pipeline `input_options` accepts `json_text_columns`. JSON strings include their quotes, JSON null is the text `null`, and missing fields remain null. Source whitespace and numeric spelling are not preserved. Selected fields are converted before inference using a temporary file; other fields must still be readable by Polars.

When locked import types cannot represent some values, `read_file` raises `ValueError` by default. To accept nulls and inspect failures, pass an empty list as `diagnostics`; it is filled with per-field counts and examples. CLI commands likewise stop before writing output unless `--allow-invalid` is supplied. A pipeline can set `allow_invalid: true` in the relevant `input_options`; accepted failures appear in `import_diagnostics` in the JSON result. Diagnostics contain source values and should be handled as data.

For XLSX and SQLite mixed-type columns, `read_file` raises unless a `warnings` list is supplied. When accepted, mixed values are represented as text and the list describes the affected fields and source types. CLI `--allow-invalid` also accepts this representation and includes it in `import_diagnostics`.

XLSX formula cells are imported from their cached values, which may be stale; a blank or missing cached value becomes null. `read_file` raises on formulas unless a `warnings` list is provided. Warnings report formula counts, blank or missing caches, and sample coordinates. The CLI requires `--allow-invalid` (or `allow_invalid: true` for that pipeline input), and the workbench requires the user to accept cached values per worksheet. DataKit does not calculate formulas. Recalculate and save the workbook in compatible spreadsheet software before importing when current results are required.

Actual XLSX error cells are reported independently of strings with identical spelling. `read_file` requires a `warnings` list and reports counts and sample locations; the CLI uses the same explicit acceptance as other import warnings. The workbench requires a separate per-worksheet acceptance for error cells. Their imported representation is text, unless a requested type lock converts them to null and reports a conversion failure.

The same `warnings` list reports CSV/TSV numeric inference that removes leading zeros or changes a high-precision value. Without the list, `read_file` rejects those cases. Lock identifiers to text or supply a decimal lock when numerical precision must be retained.

## Pipeline execution

`run_pipeline(frame, config, resolve_dataset=None)` returns `(result_frame, details)`. Use a version 1 JSON object for `config`; the published contract is `datakit schema` or `GET /api/pipeline/schema`. For `append` and `join` steps, provide `resolve_dataset(step)` to return the related Polars frame. The CLI also accepts `input_options` on the primary input and secondary-input steps, applying the same `read_file` options (selection, encoding, delimiter, inference, and field type locks) before running the shared transformation engine. `progress_callback` receives completed-step counts and phase text. `cancel_event` is checked at safe step boundaries. A failed step raises `ValueError` with its step number; cancellation raises `InterruptedError`.

Set `profile: true` to include a statistics report. Portable templates that omit it skip profiling in the workbench, CLI and SDK. Secondary input failures include the step number and keep the underlying exception as the cause. CLI previews use the same cell formatting as the workbench, including exact nanosecond values.

Use `edit_by_key` for corrections that must survive row reordering.

```json
{"op":"edit_by_key","match":{"order_id":"00125"},"column":"amount","expected":null,"value":"0.25"}
```

The fields in `match` must together identify exactly one row at that step. Supply the expected parsed value of the target cell. Use JSON `null` for a missing value and `""` for an empty string. Use strings for text identifiers, exact decimals, and integers beyond the safe JSON number range. The step stops if the key is missing or ambiguous, the field types disagree, or the expected value differs. Its report includes the key, one-based record position at that step, and before and after values. Existing `edit` steps continue to use a zero-based position in the current frame.

Use `datakit.duplicate_review.review_duplicate_group(frame, keys, group=0, offset=0)` to page through duplicate groups and their candidate records. A `deduplicate` step with `method: "reviewed"` needs one decision per duplicate group. Set `group_sha256` to the group fingerprint, `keep_sha256` to the fingerprint of the chosen candidate, and `reason` to the basis for keeping it. An empty decision list asserts that the input contains no duplicate groups. Fingerprints cover typed record contents and occurrence counts. They stay stable when rows move, and the step stops if the current groups differ from the decisions.

When configured, `details.output_policy` records the template's output settings. The SDK returns data without writing it; the CLI writes the configured path, while the workbench applies the recorded format, encoding, delimiter and safety options to a separate browser download.

The CLI's optional `--delivery FILE.zip` bundles a data file with `manifest.json` (schema version 1). The manifest records input bytes and SHA-256, effective import settings digests, template and rule configuration digests, output row count, logical schema before serialization, and the exact output SHA-256. SQLite inputs use a transaction-consistent database backup, whose digest identifies the bytes actually read. The workbench's delivery ZIP identifies each source by its workspace dataset ID and revision and pins the result revision. Parquet is the default when the template omits an output format. The workbench can regenerate the delivery from the task history while the original output snapshot is retained.

`datakit.delivery.verify_delivery(archive, *, expected_sha256=None, max_output_bytes=None)` accepts a path or a seekable ZIP stream. It checks the data member's length and SHA-256, counts rows, checks serialized field names when available, and checks Parquet field types. Other formats report the logical field types recorded before export. The return value includes the manifest and which checks succeeded. Compare the output SHA-256 with a separate trusted value when needed. Input and engine metadata are read from the manifest.

`datakit.comparison_receipt.reproduce_comparison_export(receipt, sources)` accepts a comparison export receipt and original file paths or binary streams positioned at the start. It rebuilds both inputs using the recorded import settings and processing steps, then verifies the full comparison JSONL by SHA-256, byte count and row count. Sources are matched by their original content hashes. The workbench provides the same calculation from **Verify or count comparison export**. [Monthly reconciliation walkthrough](monthly-reconciliation.md)

## Errors and limits

- Invalid options, unsupported formats, bad rules, and type-conversion requests raise `ValueError`.
- Missing inputs raise `FileNotFoundError`; output collisions raise `FileExistsError`; filesystem failures may raise `OSError`.
- `Workspace` operations use `MissingDataset` for absent IDs and `StaleRevision` when an expected revision no longer matches. They are available from `datakit.store` for local-workspace integrations.
- DuckDB query validation and execution-limit failures are surfaced as `ValueError`. `query` is read-only and returns at most the requested row limit.

The CLI emits JSON objects with `schema_version: 1`. File-processing commands use the shared processing and serialization modules without importing the workbench API; `datakit serve` loads the API when the server is requested. Runtime failures write `error`, `type`, and a stable `code` to stderr and exit 2. The workbench API retains its `detail` field and adds `error.code` and `error.message`. Shared codes include `invalid_input`, `dataset_not_found`, `snapshot_unavailable`, `revision_conflict`, `disk_full`, `storage_permission_denied`, `io_error`, `processing_error`, `cancelled`, and `operation_failed`. HTTP resource saturation uses `resource_limit`. Use the code for automation because messages may be localized or refined. A quality threshold failure exits 3. Pipeline templates have their own `version: 1` contract.
