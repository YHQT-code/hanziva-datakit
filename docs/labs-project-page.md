# HANZIVA Labs project page

The page demonstrates the same synthetic seven-order workflow as the [workbench and CLI tutorial](edge-case-walkthrough.md). The static build runs DataKit against the committed CSV and template, then embeds three views of each row. The downloadable files come from the same checkout.

## Preview locally

From the repository root with DataKit installed in the environment:

```sh
python apps/labs/build.py dist/labs
python -m http.server 18767 --bind 127.0.0.1 --directory dist/labs
```

Open http://127.0.0.1:18767. Use the range control or its labelled buttons to change stages. In the example workbench, select another order to update the record on the sample card as well. The page has no backend or account requirement. The builder checks installed package metadata and the loaded Python source against this checkout; matching version numbers alone are insufficient.

The installed DataKit version must match the checkout's `pyproject.toml`. If the builder reports a mismatch, install the matching checkout in the environment before building. This keeps the page and its generated example receipt labelled with the engine version in use.

Open **用散点图核对订单处理范围** to change the order-status filter and inspect the matching rows, finite pairs, and sampled points. The build creates `scatter_orders.csv` and uses DataKit's scatter analysis on those exact bytes. Import the download in DataKit, filter the same status, and verify the counts in the chart caption, PNG or SVG export, and chart data JSON.

Open **核对格式转换预览和交付文件** to compare the five sampled files with all eight outputs. The page uses the workbench's preview reader and conversion writer and supplies the input CSVs and expected per-file digests. Reproduce the mapping in DataKit, compare the conversion receipt, and follow the recovery steps after a failed preview or interrupted export.

Start a file diagnosis brief from the seven-order case or a workflow brief from the monthly case. The selected service and case follow the visitor into the form. The plain-text download includes the case anchor, the DataKit version shown on the page, the task, and the acceptance conditions. Visitors can add their own installed version and environment. The form generates the file in the browser without sending the contents.

## Build for public source or a release

Use the same source snapshot as the project links. To publish a release, check out the tested tag and install its build. Supply a JSON identity file:

| Field | Value |
| --- | --- |
| `repository` | Verified public GitHub repository URL |
| `release_tag` | Git tag matching the installed DataKit version when a verified release is available |
| `source_revision` | Full public source commit SHA while the release tag is unavailable |
| `maintainer` | Maintainer's public display name or handle |
| `maintainer_url` | HTTPS public profile |
| `contact_email` | Verified independent Labs technical-service address, when available |

Run `python apps/labs/build.py dist/labs --identity PATH` from a Git checkout with the referenced tag or commit available. The build compares the product sources and examples against that ref. It generates the release and tutorial links together and copies the matching example files. Publish the generated page and assets together. From the published page, verify the example downloads, open the linked tutorial, and save a brief to confirm its case version matches the page. For a release, also verify the public wheel and checksum.

Once the independent technical inbox is configured, the brief form offers **打开邮件草稿**. A short brief opens in the visitor's mail client with its case and version in the body. A long brief is saved as a complete text file, and the draft asks the visitor to attach it. Visitors review and send their own email. Verify the address can receive an external synthetic inquiry before publishing it. Agree on a private channel before requesting sample data.

The build copies the project license, synthetic example, and reference benchmark alongside the page. Operational files, private drafts, workspace data, and the HANZIVA trade website are stored elsewhere.
