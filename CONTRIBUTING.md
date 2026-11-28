# Contributing

Use Python 3.11+ and Node.js 22.12+. Install the Python environment with `uv sync` and the browser dependencies with `npm --prefix apps/web ci`.

Start the API with `uv run datakit serve` and Vite with `npm --prefix apps/web run dev`. Open the loopback address printed by Vite. For an end-to-end check using the production assets, run `npm --prefix apps/web run build` and restart the API.

Run `uv run pytest -q` and `npm --prefix apps/web run build` before submitting a change. Keep Polars transformations usable through the Python SDK. Add regression coverage when a change affects file integrity, import/export, or workbench state. Use synthetic or anonymized fixtures.

Keep new UI labels available in English and Simplified Chinese and check both themes. Describe the normal entry point and exact local verification performed in the pull request.

For reproducible reports, use the [bug report template](.github/ISSUE_TEMPLATE/bug_report.md) and attach a synthetic fixture if needed. The web build bundles license texts and notices for the production dependencies in the npm lockfile. The workbench footer opens the generated notice file.
