# Security

DataKit is a single-user local application. The CLI binds to `127.0.0.1`. The Docker Compose configuration publishes the port on that same interface. Keep the workbench behind that boundary.

Imported datasets and revision snapshots are stored on disk. Keep the workspace under an account you control, and delete its datasets or workspace directory when you no longer need them. Protect exported files as you would their source data. CSV and TSV preserve literal cell content, so review untrusted data before opening it in a spreadsheet application with formula evaluation enabled. The converter offers an opt-in spreadsheet-safe export that prefixes formula-like text with an apostrophe; preview and confirm its value changes before exporting.

Workspace ZIP backups contain the catalog and every retained dataset revision. During a restore, the workbench keeps a safety archive or preserves the previous workspace directory when a snapshot is unavailable. Protect those copies as you would the active workspace.

DuckDB workbench queries are limited to one SELECT statement over the local in-memory connection. External access, extension auto-installation and auto-loading are disabled.

Report vulnerabilities using [GitHub private vulnerability reporting](https://github.com/YHQT-code/hanziva-datakit/security/advisories/new). Include the DataKit version, affected workflow, and a minimal synthetic example if possible. Avoid including original datasets, private paths, or credentials.
