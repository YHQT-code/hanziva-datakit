# HANZIVA Labs project page

The page demonstrates the same synthetic seven-order workflow as the [workbench and CLI tutorial](edge-case-walkthrough.md). The static build runs DataKit against the committed CSV and template, then embeds three views of each row. The downloadable files come from the same checkout.

## Preview locally

From the repository root with DataKit installed in the environment:

```sh
python apps/labs/build.py dist/labs
python -m http.server 18767 --bind 127.0.0.1 --directory dist/labs
```

Open http://127.0.0.1:18767. Use the range control or its labelled buttons to change stages. In the example workbench, select another order to update the record on the sample card as well. The support form can download a plain-text brief locally. The page has no backend or account requirement.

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

Run `python apps/labs/build.py dist/labs --identity PATH` and publish the generated files. Confirm that logged-out visitors can download the example CSV and template. For a release, also verify public wheel and checksum downloads. Check the private vulnerability report button on GitHub. When the independent technical address is configured, visitors can email a brief. Agree on a private channel before requesting sample data.

The build copies the project license, synthetic example, and reference benchmark alongside the page. Operational files, private drafts, workspace data, and the HANZIVA trade website are stored elsewhere.
