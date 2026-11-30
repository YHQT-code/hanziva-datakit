# Changelog

## Unreleased

## 0.5.0 (public preview)

- Allow SQL queries to exclude complete top-level fields containing precision-risk values; show exclusions in preview, apply them to full CSV export, and retain input revisions and precision choices in saved result history.
- Guard SQL queries and complete CSV exports that reference datasets with nanosecond durations or timezone-aware nanosecond timestamps; require explicit acceptance of possible sub-microsecond precision loss.
- Preserve SQL preview float text, including negative zero, in the result table and preview CSV; write boolean values consistently in full CSV exports.
- Make the documented pytest command resolve the repository's release scripts when collecting contributor checks.
- List directly reviewed cleaning and pipeline decision reports affected by a planned history cleanup, including dependencies on another dataset; invalidate a preview if those dependencies change.
- Recover reviewed duplicate decisions from newly run pipeline steps using their retained input snapshots and a recorded decision-report digest; warn before history cleanup can remove needed inputs.
- Rebuild a direct reviewed duplicate-cleaning decision report from its retained input snapshot in dataset history.
- Identify previously committed imports whose datasets were later removed when recovering a draft, and avoid silently importing them again.
- Enlarge common navigation, dataset, pagination and field-review targets for coarse pointers, and reflow the narrow touch layout.
- Carry available direct-input root-import reviews into comparison export receipts when space permits; retain a separately downloadable review and support digest verification without displacing replay data.
- Keep unfinished import settings in separate browser drafts and allow continuing them in another tab or after restarting the browser, with an exclusive browser lock and explicit save-for-later action; staged files still expire after one hour.
- Include available root-import identity and accepted import findings in workbench pipeline delivery manifests, with explicit scope for derived inputs; CLI deliveries record supported findings observed while reading their direct input files.
- Record a bounded, value-free summary of accepted import findings, including affected fields and counts, and show it with import history.
- Require explicit acceptance when numeric or JSON type inference changes source values or their representation; show totals across all fields and record acceptance with import provenance.
- Filter recent workspace tasks and find an older retained task by its exact ID, including when it falls outside the latest 100 entries.
- Recover pending or completed seven-order exercise tasks across tabs in the same browser when local storage is available. Save separate completion references so an older task returning later does not overwrite the newer task; keep at most 32 browser completion references per exercise dataset without deleting workspace receipts. If an interrupted cleaning or pipeline task is not found, retain its reference for another check; forgetting the reference does not cancel the original request.
- Record creation checksums for new workspace snapshots and check them before reading or backing up; unchanged files reuse an in-process verification cache. Older snapshots remain explicitly unrecorded. Before upgrading an existing catalog to schema 5, create and read back a backup and SHA-256 file; 0.4.0 rollback requires that pre-upgrade backup.
- Allow the automatic pre-upgrade backup to be placed in an existing directory on another disk; the backup CLI uses its output directory for this purpose.
- Prepare backups for native browser downloads; verify them without restoring and optionally read every snapshot, checking Parquet page checksums where present.
- Verify converted files against their receipts, including row counts, recorded field names and Parquet types. New XLSX conversion receipts retain timestamps needed for exact recovery.
- Preserve numeric types in nested SQL preview CSV cells rather than exporting browser-safe large-integer strings.
- Show the SQL and source revisions behind each preview; require rerunning when the editor or inputs change before saving or exporting.
- Identify the executing source checkout's version separately from installed package metadata and expose a mismatch warning without changing the environment.
- Add a reusable synthetic workspace upgrade and backup-rollback check using existing wheels or a source checkout.
- Reject missing, blank or non-finite components inside nested comparison keys and report their location.
- Keep the trial feedback form's example and tutorial links aligned with the release; record optional installation and exercise times and exact large-amount verification.
- Export every reviewed duplicate candidate with its input revision, key, content fingerprint, keep/remove decision and reason.
- Preserve the selected occurrence when reviewing identical duplicate records; use a distinct method so older engines reject decisions they cannot honor.
- Generate both README release links and wheel commands from the project version, and check them alongside the lockfile in CI.
- Show completed tasks whose recoverable files depend on snapshots in a history-cleanup plan, and require a new preview if those dependencies change.
- Recover comparison exports from the exact retained input snapshots and verify their bytes, row count and SHA-256 against the original receipt before download.
- Require explicit acceptance before importing values that failed field-type conversion as null, and bind workbench acceptance to the reviewed parsing settings.
- Apply CSV and TSV field locks before type inference, so oversized identifiers can be preserved as text and unsupported decimals are reported rather than failing the entire import.
- Mark an existing chart as out of date when its settings or dataset revision changes, and require rebuilding before exporting it.
- Save analysis export context with input revision, filter, result scope, pivot omissions and a SHA-256 for the JSONL; current-page JSON also records its settings.
- Recover converted files from retained input revisions in task history, verifying each file against the original conversion receipt before download.
- Check all worksheet import settings on retry, while allowing the remaining sheets in a batch to change. Older worksheet receipts require a completed-sheet review instead of assuming their unrecorded settings match.

## 0.4.0 (public preview)

- Identify exercise edits by unique business keys and expected old values; review duplicate records and keep an explicit, reproducible decision.
- Guide first use through the seven-order task, and inspect supported original source cells and quality-score coverage.
- Compare fields using individual tolerances and units, preserve non-finite values and input schemas in evidence, and reproduce eligible exports from recorded original files and processing steps.
- Identify the processing source and selected runtime dependencies in comparison receipts; verify separately downloaded input schemas when needed.
- Require explicit review of Excel formula caches and error cells; keep missing cached values and conversion failures visible.
- Preserve precision in mixed-type comparison extrema and explain the rounding and overflow limits of floating-point means.

## 0.3.4 (public preview)

- Keep the bundled order examples byte-identical across operating systems.
- Bundle the synthetic seven-order sample and pipeline in the workbench for offline use.
- Review and load the seven-order pipeline directly in the workbench, with a warning about its fixed row positions.

## 0.3.3 (public preview)

- Retain unstaged file names across a page reload so interrupted or failed batch inputs can be reselected.
- Show expired staged files for reselection; require an explicit worksheet choice for an expired workbook to reduce accidental duplicate imports.
- Recover expired imports directly from the current dialog after checking committed items, without discarding other staged work.
- Keep a staged workbook available after a reload even when no worksheets are selected yet.

## 0.3.2 (public preview)

- Explain how to recover from SQLite WAL import rejection directly in the workbench, with bilingual snapshot instructions.
- Replace a failed import file, including a rejected SQLite WAL file, without discarding other staged imports and settings.
- Show partial batch import results and allow individual failed files to be skipped.
- Align the locked package version with the release and check it in CI to keep locked workflows usable.

## 0.3.1 (public preview)

- Reject SQLite WAL-mode files during import rather than silently omitting committed rows. Create an independent local snapshot with `datakit snapshot-sqlite` before importing.

## 0.3.0 (public preview candidate)

This candidate has not yet completed independent user or actual screen-reader trials. Comparison export reproduction requires original imported files with recorded provenance and the same DataKit version; derived snapshots and older receipts may not be reproducible.

- Count added, removed and modified records directly from a comparison JSONL in the workbench or with `datakit summarize-comparison-export`.

- Filter comparison inputs with differing decimal scales without rounding or floating-point conversion. Match decimal keys exactly across precision and scale differences.

- Record workbench comparison status, input versions and a recoverable summary in task history. Record JSONL export preparation, input versions and output SHA-256 separately from the browser download. Verify a saved JSONL against its export receipt in the workbench or CLI. Record original input provenance and reproduce eligible comparison exports from the original files.

- Compare a loaded quality report against a new workbench scan and recorded import provenance; optionally verify an original file by its SHA-256 without importing it. Locate evidence in original CSV, TSV, or Excel files after verifying the file and parsed snapshot. Export page-scoped evidence with verified locations and scan metadata. Verify the exported page and original file with `datakit validate --verify-evidence`. The workbench can also reopen and verify the evidence page against the selected original file.

- Reuse comparison settings from summary JSON while requiring review of selected inputs and shared keys. Preserve missing composite keys until explicitly changed, and explain invalid source filters. Show the recorded input references and flag differences from the current selection.

- Trace comparison changes back to their original input rows, even when source filters are applied.

- Compare two retained dataset snapshots or a snapshot with its current state, including guarded JSONL export. Snapshot fields are loaded only for the selected step, keeping ordinary history and cleaning templates compact. Inspect historical rows when comparison keys are missing or duplicated.

- Keep data browser row numbers aligned with the current dataset revision after filtering and sorting.
- Expand the row-number column for larger datasets so high row numbers remain readable.
- Explain when a saved row moves outside the current page or filtered results, and clear the notice when the row returns or the dataset revision changes.

## 0.2.1

- Clarify the expected result-file checksum and explain how to obtain converted files from task history.
- Reject Labs page builds when the installed DataKit version differs from the checkout, so generated examples carry the correct version.
- Open separate technical-service briefs for file diagnosis and workflow customization from the DataKit project page, and include the originating case and version in the local download.
- Use a configured Labs inbox to open a mail draft from the brief, and save a complete text file when the visitor needs to attach a long request.
- Explore the same synthetic order scatter plot on the Labs page and in DataKit, with filtering, finite pair counts, and reproducible samples.
- Compare conversion readback samples with the complete file receipt and practice recovering from a failed preview in the Labs order handoff example.

## 0.2.0

- Apply the HANZIVA Labs workbench design in light and dark themes. Highlight the selected record and show its current field value in the review panel.
- Review the previous snapshot value beside the selected cell after a row-preserving edit or update, without undoing the current work.
- Run the monthly reconciliation example with customer workbook enrichment, a duplicate-key quality gate, a verifiable delivery ZIP, and complete record differences.
- Filter both inputs before comparing records. Keep source revisions and matching row counts in the summary, and reuse its filters in the CLI.
- Recover cleaning and pipeline receipts from the workspace menu after reconnecting or restarting. Re-download a pipeline delivery from its retained output revision, even after subsequent edits.
- Replaying a pipeline apply request with the same task ID and settings returns the original receipt.
- Verify a received delivery ZIP locally in the workbench or with `datakit verify-delivery`, including output bytes, row count, serialized fields and Parquet types.
- Load portable quality rules, record the scanned import and saved rule version in a report, and reproduce checks and source locations from the original file with the CLI.
- Export chart data with its source revision, settings and sample scope. Give PNG and SVG charts readable captions and accessible SVG descriptions.
- Show how many conversion files and rows were sampled, then return a receipt for the files actually written with sizes and checksums.
- Keep conversion receipts and failure or cancellation status in workspace task history after reopening DataKit.

## 0.1.0

- Local workbench and persistent dataset catalog with immutable revision snapshots.
- Previewed imports and exports, paginated browsing, cleaning, quality rules and exploratory analysis.
- Charts, record and schema comparison, read-only SQL, and reusable JSON pipelines.
- Python SDK, CLI, source install, wheel build, and container configuration.
- Pipeline previews pin all input revisions; apply tasks report progress and support cancellation at safe step boundaries.
- Optional quality thresholds fail closed across workbench and CLI pipeline execution.
- Publish the version 1 pipeline schema through CLI, API, and workbench download.
- Persist pipeline task status and recover outcomes after service restart using commit history.
- Lock CSV/TSV fields to explicit types during import and report unconvertible source rows.
- Import multiple workbook sheets independently and retry failed sheets without duplicating successful imports.
- Save reusable quality rule sets in the workspace catalog with immutable numbered versions.
- Pin analysis and chart requests to a dataset revision and show filtered source counts and result scope.
- Add an opt-in CSV/TSV export mode that neutralizes spreadsheet formula-like text with a previewed warning.
- Persist per-dataset browser field layout and support arrow-key cell navigation with Enter-to-edit.
- Add a reproducible benchmark harness and record a 1-million-row macOS reference run.
- CI installs the built wheel and starts the workbench on Windows, macOS, and Linux; Docker build and startup are smoke-checked.
- Read converter previews back from temporary files generated with the selected output settings and reject exports when source revisions changed after preview.
- Report incompatible join key types, duplicate right-side join keys, and actual output row amplification before applying a join.
- Support an explicit absolute numeric tolerance in workbench, CLI, SDK, and complete comparison exports; exact comparison remains the default.
- Expand nested and binary browser cells in a readable dialog while keeping them out of scalar editing.
- Cache one parsed upload preview on disk per staged file and settings when quota and disk space permit, so confirming an import can reuse that exact parse.
- Bound staged source files to 1 GiB total and best-effort import preview caches to 512 MiB total.
- Allow a large XLSX export to pass preview when its selected split size keeps every planned worksheet within Excel's row limit.
- Version the SQLite workspace catalog and fail safely on catalogs created by newer DataKit versions.
- Save stable secondary-input bindings in pipeline templates and map them to workspace aliases or CLI-local files.
- Publish bilingual format behavior, installation, upgrade, uninstall, and troubleshooting guidance.
- Expand the CI matrix to the supported Python floor (3.11) and current line (3.12) on each desktop OS.
- Make nulls and quoted empty strings visibly distinct in the browser.
- Localize common DataKit validation and API errors in the Simplified Chinese workbench.
- Carry primary and secondary import settings in portable pipelines, and expose per-field type locks and all-text reads in file-based CLI commands.
- Page descriptive statistics on wide datasets while keeping each report tied to one revision.
- Build the HANZIVA Labs project page from the same seven-order fixture and pipeline exercised by the release checks.
- Supply IANA time-zone data on Windows for timestamp import and export.
- Document monthly order reconciliation with a duplicate key, one-cent tolerance, and complete JSONL export.
- Export optional pipeline delivery ZIPs with result data and SHA-256 provenance manifests.
- Compare source and parsed cells side by side in CSV, TSV, and XLSX import previews.
