# Changelog

## Unreleased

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
