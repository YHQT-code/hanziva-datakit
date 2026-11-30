# Release procedure

The public repository is [YHQT-code/hanziva-datakit](https://github.com/YHQT-code/hanziva-datakit). Use this checklist for each release:

1. Update `CHANGELOG.md` and set both `project.version` and `tool.datakit.public-preview-version` in `pyproject.toml` to the intended candidate version. Run `uv lock` after changing the project version, then `python scripts/sync_release_references.py --write` to update the marked installation blocks and trial-guide references. Run `uv lock --check` and `python scripts/check_release_versions.py` before committing. CI checks the editable package version and the separately configured public references, and rejects a non-development candidate if the two versions differ; `uv lock --check` also checks the dependency lock. The candidate references become available only when that release is published. During ordinary development, keep `project.version` at a development version and leave `public-preview-version` pointing to the latest published preview.
2. Push the candidate and wait for `release-ready` on the exact commit. Require that check on the release branch when the repository plan supports branch protection. The workflow can also be started through **Actions → Build and verify → Run workflow**.
3. Download the `datakit-wheel` artifact from the successful run. The build uses the checked-out commit time for the wheel timestamps and adds a sibling `.sha256` file. Verify the downloaded directory with `python scripts/wheel_checksum.py verify dist`.
4. Tag the verified commit. Attach the wheel and checksum from that run to the GitHub release. Include the tested Python and OS matrix and link the changelog, format compatibility, and upgrade notes.
5. Confirm the maintainer profile, issue reporting, and GitHub private vulnerability reporting. Build the [HANZIVA Labs project page](labs-project-page.md) from the release tag. Publish the technical-service contact when the independent inbox is ready to receive requests.

For a stable release, have an independent user install the candidate and follow the [seven-order walkthrough](edge-case-walkthrough.md) through export. Record their platform, result and any blocker. This check can run while the candidate completes CI. Confirm the representative keyboard and screen reader workflows on supported platforms before describing their accessibility support.

To exercise a synthetic workspace upgrade and rollback without touching a real workspace, use an existing previous wheel and its `.sha256` file:

    python scripts/check_workspace_upgrade.py --previous-wheel /path/to/previous.whl --candidate /path/to/candidate.whl

Both wheels need their matching `.sha256` files. The script imports each wheel directly with the dependencies already available to that Python, creates a synthetic workspace, backs it up, edits it with the candidate, restores the backup and opens it with the previous version. It removes the temporary workspace afterward. A source directory such as `src` can be used instead of the candidate wheel, but the report separately identifies its installed package metadata, which may not match the checkout. This is a workspace API check on one environment; it does not establish installation, browser, screen-reader or cross-platform support.

For results that can be shared publicly, use the **Trial feedback / 独立试用反馈** form in the repository's issue chooser. Record independent completion, completion with help, or the step where the trial stopped.

The wheel check matrix verifies the checksum before installation and checks bundled JavaScript, CSS and third-party notices. It then runs the seven-order pipeline through the installed workbench and CLI, compares the resulting Parquet schema and values, and verifies that a failed CLI quality gate exits with status 3 and creates no output. The Docker check imports and reads a small sample, restarts the container, then replaces it with a new container using the same named volume. Each container must be able to read the same rows. A separate smoke run uses Docker's `--network none` to check the installed workbench and CLI with only loopback networking.

Local verification used the same Wheel with Python 3.12.16 in an isolated macOS arm64 environment and in Docker Desktop 29.9.3 on Linux arm64. The Linux smoke run also completed with networking disabled. Restarting and replacing the container preserved the imported table on its named volume.

A local Chrome run of the [import and pipeline walkthrough](edge-case-walkthrough.md) recorded 26 application HTTP requests, all to the local workbench. Python socket auditing recorded zero non-loopback DNS lookups or connection attempts in the server process during that run. The browser download and CLI export contained the same seven rows with the same Parquet schema.

A separate local pipeline check saved a workbench template with a portable join binding and a rename of a field created by that join. The workbench and CLI previews matched, including nanoseconds, and the downloaded Parquet, CLI Parquet, and SDK result had identical rows and schema. A controlled slow preview also confirmed that the workbench Cancel button reaches the server and stops the worker at a safe boundary.

Local browser checks used a synthetic 1,200-field table. Chrome 158 at 390 px in Chinese and light mode verified inspector search, pagination, pinning, keyboard focus return, and filtering nulls from a field profile. Playwright WebKit 27.2 at 1,280 px in English and dark mode verified inspector search, keyboard navigation to the last cell, and focus in the cell editor. Desktop Safari 27.2 also verified field search, reverse and forward Tab wrapping in the edit dialog, and Escape restoring focus to the original cell.

Chrome 158 at 390 px verified the mobile navigation dialog, entry through the file picker, CSV import, editing, Undo, and the exported CSV contents. Playwright WebKit 27.2 verified mobile navigation, Escape, focus on the selected tool heading, and focus transfer when widening to the desktop layout. Firefox could not start with the cached browser build.

With macOS VoiceOver temporarily enabled, desktop Safari exposed the sample cell's field, row and value. Enter opened the named editor and focused its Value field. Escape returned focus to the original cell. VoiceOver was restored to off after the check. Spoken output still needs direct confirmation because the automation could not access the system caption panel or audio. NVDA verification remains pending.

The local records above apply to their original builds. Use the release's own Actions run and attachment checksums when evaluating its support.

## Browser verification after 0.1.0

Firefox 159.0 on macOS 27.2.1 arm64 ran the seven-order walkthrough from the workbench during development of `3c48510`. The run covered explicit import types, source line 4, pipeline preview and apply, a page reload, opening the task receipt by keyboard, and returning focus to the workspace menu with Escape. The ZIP downloaded from the receipt contained revision 1 with seven rows. Its Parquet SHA-256 matched the manifest, and the two corrected fields, large exact decimal, null and empty string matched the walkthrough.

Firefox ran headless with its application-data path redirected to an empty temporary directory for that process. The existing cached browser was reused. The default direct launch failed with “Could not find profile folder” on this host. [Mozilla's startup issue](https://bugzilla.mozilla.org/show_bug.cgi?id=2062988) describes this symptom on macOS.
