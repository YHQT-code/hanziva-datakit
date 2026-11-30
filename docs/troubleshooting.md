# Installation and troubleshooting

## Run from a source checkout

Use Python 3.11 or later and Node.js 22.12 or later:

    uv sync
    npm --prefix apps/web ci
    npm --prefix apps/web run build
    uv run datakit serve

Open http://127.0.0.1:18765. Node.js is needed to build the web assets from source; a wheel with bundled assets only needs Python at runtime.

## Common problems

| Symptom | Action |
| --- | --- |
| The workbench does not open | Confirm datakit serve is still running. Open the printed loopback address. If port 18765 is occupied, run datakit serve --port 18766. |
| “Open DataKit in its local browser tab” | Use the local 127.0.0.1 or localhost address served by DataKit. The app intentionally rejects cross-origin browser requests. |
| “Another DataKit server is using this workspace” | Close the other process that opened the same workspace, then retry. Do not remove the lock file while that process is running. |
| Source version and installed metadata do not match | The workbench reports the executing checkout's version and warns about the older or missing installed metadata. Export metadata distinguishes a source checkout from an installed distribution; a checkout version alone does not prove its code matches a release. Refresh the editable installation in that environment before a release build; no workspace data needs to be removed. |
| Import reports a decoding error | Select the file's actual encoding in the import preview. Automatic text detection is heuristic. |
| An import preview expired | Staged uploads expire after 60 minutes. Select the source file again. |
| Continue an unfinished import in another tab | With browser storage and Web Locks available, choose **Save for later**, then open **Workspace → Unfinished imports in this browser** using the same workspace and browser origin. Closing the dialog instead discards its staged files. Another tab cannot continue the same draft while its original tab holds the lock. Staged bytes and commit receipts still expire; reselect files and check the workspace if prompted. The browser retains file names and parsing settings, not file contents, until the draft is closed or storage is cleared. The workspace identifier is derived from its resolved path; moving the workspace changes the identifier. |
| A recovered import says its dataset was removed | A retained receipt identifies the earlier import, but the dataset it created was removed later. Recovery will not import that item again automatically. Check the workspace, then choose the original file again if a new import is needed. The warning is available only while the receipt is retained. |
| A worksheet import was completed by an earlier version | Reload the page and review the recovered import's completed worksheets before continuing. Older receipts did not record every parsing setting, so DataKit cannot safely confirm a direct retry with those receipts. |
| An operation says the dataset changed | Refresh the displayed dataset, rerun its preview, and apply against the new revision. This prevents applying a stale preview. |
| A cleaning or pipeline request lost its connection | Open **Workspace task history** from the workspace menu. Check whether it finished and which revisions it used before applying again. A completed pipeline's delivery can be downloaded again while its output snapshot is still retained. |
| A converted file was not saved or its download expired | Open **Workspace task history** and recover it from the completed conversion. DataKit regenerates it from the recorded input revisions and compares each file's checksum and metadata with the original receipt before allowing download. All recorded snapshots must still be available. Older receipts without snapshot identities can be recovered only while their input revisions remain current. New XLSX receipts retain the workbook timestamp for recovery; older receipts or changed software versions can still fail the exact check. The ZIP container can differ even when every member matches. If recovery fails, preview and export again as a new result. |
| Import preview or export stops for lack of disk space | Check free space in the system temporary directory and workspace volume. Staged source files have a 1 GiB total cap; parsed import caches are best-effort and capped at 512 MiB. A failed optional cache write does not block import. |
| A workspace write fails because the disk is full or a directory is unwritable | Free space or restore write access and retry the operation. A failed snapshot write leaves the previous revision and redo history available. The next startup attempts to remove incomplete snapshot files. |
| An interrupted cleaning or pipeline task is not found | The original start request may still be preparing the task. Check again using the retained task ID and inspect workspace task history. The history shows the most recent 100 tasks by default; enter the complete ID and choose **Find task ID** to look for an older retained task. Forgetting the reference does not cancel an original request that may still start; check its outcome before repeating the operation. |
| A workspace snapshot is unavailable | Open History to see which snapshots are missing or have damaged file headers. Undo and Redo skip snapshots with unreadable metadata and report how many were skipped. If no usable history remains, restore a verified backup. When a missing or unreadable snapshot prevents a safety archive, DataKit preserves the previous workspace directory beside the active workspace. |
| Planning history cleanup | The preview lists completed pipeline, conversion and comparison-export tasks whose recorded recovery snapshots would be removed. Save needed files or keep more undo snapshots. Receipts remain, but affected files may no longer be recoverable from task history. If dependencies change, preview again. |
| A backup cannot be restored | Keep the original archive unchanged. Restore only into a new or empty directory. DataKit verifies catalog and snapshot checksums before replacing a workspace. |
| Restore was interrupted and the workspace cannot open | Stop all DataKit processes. If the message lists exactly one previous workspace directory, rename it to the missing workspace path, then restart and inspect the data. Keep the safety backup. If multiple previous directories are listed, preserve them and identify the intended copy before moving anything. |
| Unreferenced snapshots are reported | At server startup, DataKit moves unreferenced files matching its snapshot naming pattern that are at least 24 hours old to a sibling quarantine directory. The workspace menu shows its path and count. These files still use disk space and are not included in workspace backups. Stop all processes, inspect them and retain any needed copy before removing them manually. |
| A workspace was created by a newer DataKit version | Use the newer app to open it. An older version refuses a higher catalog schema version to protect the workspace. |

## Backup before upgrading

Use the workbench's workspace menu to download a ZIP backup, or run:

    datakit backup workspace-backup.zip

The workbench prepares the archive locally and hands the finished file to the browser's downloads; check the browser to confirm the transfer completed. Preparation can be cancelled before the handoff. A prepared download expires after five minutes if it is not started. Backups are limited to 50 GiB and 100,000 snapshot files so they remain within the supported restore limits. During an in-place restore, if the current workspace exceeds those limits, DataKit retains the previous workspace directory instead of creating a safety ZIP.

Before upgrading, use **Workspace → Verify workspace backup** to check a downloaded ZIP without replacing the active workspace. The latest prepared backup's checksum and a downloadable receipt are available in the workspace menu until the page is reloaded. Alternatively run `datakit verify-backup workspace-backup.zip --expected-sha256 CHECKSUM`; omit the checksum to check internal consistency only, or use `--scratch PATH` to choose an existing directory for temporary extraction. Verification needs temporary disk space; the workbench also stages the uploaded ZIP. The standard check covers archive members, catalog integrity and snapshot metadata. For a slower full read of every snapshot, select **Read all snapshot data** or add `--deep`. This also checks Parquet page checksums when present, but cannot detect every pre-existing alteration or prove business correctness. Checksums do not authenticate the sender.

Stop the running DataKit server before changing application versions. Install the newer wheel or update the source checkout and rebuild the web assets. The dataset workspace is stored separately from the installed application, so uninstalling the package does not remove workspace data. Keep the backup if you roll back; a newer app may have advanced the workspace schema.

DataKit 0.5.0 upgrades the catalog from schema 4 to schema 5. Before changing an existing catalog, DataKit writes a backup and SHA-256 file beside the workspace and reads the archive back to check its members. If this fails, migration stops and the original catalog remains unchanged. Allow disk space for the backup and temporary catalog; retain the backup and checksum. Its location and checksum remain in the workspace menu after restarting. An availability indicator only checks whether a file is present; verify it before use. To place it on another disk, start with `datakit serve --migration-backup-dir "/path/to/existing/folder"`; the folder must be outside the workspace. When `datakit backup` itself opens an older workspace, its automatic pre-upgrade backup goes beside the requested output and is identified in the command's JSON result. New snapshots record their creation SHA-256, while older snapshots remain explicitly unrecorded. DataKit 0.4.0 cannot open a schema 5 workspace. To roll back, restore the pre-upgrade backup with 0.4.0 into a new or empty workspace; changes made after that backup are not included. Preserve the newer workspace separately.

## Remove the application or workspace

For a wheel installation, run python -m pip uninstall hanziva-datakit. For a source checkout, remove its virtual environment and checkout when no longer needed. Neither action deletes the user data directory.

The default workspace uses the operating-system data directory for HANZIVA DataKit (macOS: ~/Library/Application Support/HANZIVA DataKit; Windows: %LOCALAPPDATA%\HANZIVA DataKit; Linux: ~/.local/share/HANZIVA DataKit). Confirm a verified backup before manually deleting that directory; deleting it removes all workspace datasets, revisions, saved rules and pipeline task records.

## Report a security issue

Use [GitHub private vulnerability reporting](https://github.com/YHQT-code/hanziva-datakit/security/advisories/new). Avoid including original datasets, credentials, private paths or exports.

## 简体中文

### 从源码启动

使用 Python 3.11+ 和 Node.js 22.12+：

    uv sync
    npm --prefix apps/web ci
    npm --prefix apps/web run build
    uv run datakit serve

打开 http://127.0.0.1:18765。从源码构建 Web 资源需要 Node.js；包含前端资源的 Wheel 在运行时只需要 Python。

### 常见问题

- 工作台打不开：确认 datakit serve 仍在运行，并访问终端显示的本机地址。18765 端口被占用时可使用 datakit serve --port 18766。
- 提示“Open DataKit in its local browser tab”：请使用 DataKit 提供的本机 127.0.0.1 或 localhost 地址；跨来源请求会被拒绝。
- 提示另一个服务正在使用工作区：关闭另一个使用同一目录的 DataKit 进程后重试。进程运行期间不要删除锁文件。
- 源码版本与已安装元数据不一致：工作台会显示当前执行的源码版本并提示旧元数据或元数据缺失。导出元数据会区分源码和已安装发行包；源码版本号本身不能证明代码与发行版一致。发行构建前请在该环境更新可编辑安装，无需删除工作区数据。
- 编码错误：在导入预览中选择文件的实际编码。自动检测属于启发式判断。
- 导入预览过期：暂存上传 60 分钟后过期，请重新选择源文件。
- 跨标签页继续未完成导入：浏览器存储和 Web Locks 可用时，选择**保存并稍后继续**，再使用相同工作区和浏览器地址，打开**工作区 → 此浏览器中的未完成导入**。直接关闭导入窗口会丢弃暂存文件。原标签仍持有锁时，另一标签不能同时操作同一草稿。暂存文件和提交回执仍会过期；出现提示时请重新选择文件并先检查工作区。草稿会在浏览器保留文件名和解析设置，不包含文件内容；关闭草稿或清除浏览器存储后移除。工作区标识由解析后的路径生成，移动工作区会改变标识。
- 恢复导入时提示数据集已移除：保留的回执显示该项目曾导入，但生成的数据集后来被移除。恢复时不会自动重导；请先检查工作区，如需重新导入再选择原文件。回执过期后无法给出此提示。
- 工作表由旧版本导入：刷新页面，核对恢复后的导入中已完成的工作表后继续。旧回执没有记录全部解析设置，因此不能安全确认直接重试的设置是否一致。
- 提示数据集已变化：刷新数据集，重新预览并基于新版本应用，避免使用旧预览。
- 清洗或流水线中途断开：从工作区菜单打开**工作区任务历史**，重新应用前确认任务是否已完成以及所用版本。只要输出快照仍保留，就能重新下载已完成流水线的交付 ZIP。
- 查询中断的清洗或流水线任务时暂未找到：原启动请求可能仍在准备任务。请用保留的任务 ID 再次检查，并查看工作区任务历史。历史默认显示最近 100 项；输入完整 ID 并选择**按任务 ID 查找**，可查找仍保留的较早任务。清除记录不会取消可能仍会启动的原请求；重复操作前请确认原任务的结果。
- 转换文件未保存或下载已过期：从**工作区任务历史**恢复已完成的转换。系统会使用记录的输入版本重新生成，逐个核对文件校验值和元数据后才允许下载；所有记录的快照必须仍然可用。不含快照身份的旧回执只能在输入版本仍是当前版本时恢复。新 XLSX 回执会保留生成时间供恢复使用；旧回执或软件版本变化仍可能无法通过精确核验。各成员一致时 ZIP 包本身仍可能不同；恢复失败时请重新预览并作为新结果导出。
- 磁盘空间不足：检查系统临时目录和工作区所在磁盘的可用空间。暂存来源文件合计上限为 1 GiB；解析缓存尽力写入且总量上限 512 MiB。缓存写入失败不会阻止导入。
- 工作区快照不可用：打开历史，查看缺失或文件头损坏的快照。撤销和重做会跳过元数据不可读的快照并显示数量。没有可用历史时，可恢复已验证的备份。若缺失或不可读的快照导致无法创建安全 ZIP，DataKit 会保留原工作区目录并显示其名称。
- 计划清理历史：预览会列出其恢复快照将被删除的已完成流水线、格式转换和对比导出任务。请先保存所需文件或增加保留的撤销快照；回执会保留，但可能无法再从任务历史恢复文件。依赖变化后需重新预览。
- 备份无法恢复：保留原 ZIP 不变，并恢复到新建或空目录。DataKit 会在替换工作区前验证 catalog 和快照校验值。
- 恢复中断后无法打开工作区：先停止所有 DataKit 进程。若提示只列出一个旧工作区目录，将它重命名为缺失的工作区路径，再重启检查数据，并保留安全备份。若列出多个旧目录，请先保留全部目录，确认应使用的副本后再移动。
- 提示存在未引用快照：服务启动时，会把符合 DataKit 快照命名规则、超过 24 小时且目录未引用的文件移到工作区旁的隔离目录；工作区菜单显示位置和数量。这些文件仍占磁盘空间，且不包含在工作区备份中。请停止所有进程并检查、保留所需副本后，再手动删除。
- 工作区由更新版本创建：请用新版本打开。旧版会拒绝打开更高 schema 版本，以保护工作区。

### 升级前备份

可在工作台工作区菜单下载 ZIP 备份，或运行 datakit backup workspace-backup.zip。更改应用版本前先停止 DataKit。新版 Wheel 安装后重启服务；源码升级后需重建 Web 资源。工作区数据与安装目录分开，卸载包不会删除数据。若要回退，请保留验证过的备份，因为新版可能升级工作区 schema。

DataKit 0.5.0 会将目录从 schema 4 升级为 schema 5。更改已有目录前，DataKit 会在工作区旁创建备份和 SHA-256 文件，并回读核对压缩包成员；若失败则停止迁移，原目录保持不变。请预留备份和临时目录所需空间，并保留备份及校验值；重启后仍可在工作区菜单查看位置和校验值。可用状态只表示该位置存在文件，使用前仍需核验。如需放到其他磁盘，可用 `datakit serve --migration-backup-dir "已有目录路径"` 启动；该目录必须位于工作区之外。当 `datakit backup` 打开旧工作区时，自动升级前备份会放在指定输出文件旁，位置会包含在命令的 JSON 结果中。新快照记录创建时的 SHA-256，旧快照则明确标记为未记录。DataKit 0.4.0 无法打开 schema 5 工作区。回退时请用 0.4.0 将升级前备份恢复到新建或空工作区；该备份不包含备份之后的更改。请另外保留新版工作区。

工作台在本机准备备份，再交给浏览器下载；请在浏览器中确认传输完成。交给浏览器前可以取消，准备好的下载如五分钟内未开始会过期。备份上限为 50 GiB、10 万个快照文件，与支持的恢复上限保持一致。原位恢复时，若当前工作区超过该上限，DataKit 会保留原工作区目录作为安全副本。

升级前可用**工作区 → 核验工作区备份**检查已下载的 ZIP，不会替换当前工作区。最近一次准备的备份校验值及可下载回执保存在工作区菜单中，刷新页面后需使用已保存的回执。也可运行 `datakit verify-backup workspace-backup.zip --expected-sha256 校验值`；不提供校验值时只检查内部一致性，使用 `--scratch 路径` 可选择已有目录存放临时解包文件。核验需要临时磁盘空间，工作台还会暂存上传的 ZIP。标准核验检查压缩包成员、目录完整性和快照元数据；选择**完整读取全部快照数据**或添加 `--deep`，可进一步读取每个快照，并检查存在的 Parquet 数据页校验值。完整读取更耗时，仍不能发现所有原有篡改或证明业务数据正确；校验值也不能证明发送方身份。

### 卸载

Wheel 安装可运行 python -m pip uninstall hanziva-datakit。源码用户可在确认不再使用后删除虚拟环境和源码目录；这两种操作都不会删除用户数据。

默认工作区位于操作系统的数据目录 HANZIVA DataKit：macOS 为 ~/Library/Application Support/HANZIVA DataKit，Windows 为 %LOCALAPPDATA%\HANZIVA DataKit，Linux 为 ~/.local/share/HANZIVA DataKit。手动删除此目录前请确认已有可验证的备份；目录内包含全部数据集、版本、已保存规则和流水线任务记录。

### 安全问题报告

请通过 [GitHub 私密漏洞报告](https://github.com/YHQT-code/hanziva-datakit/security/advisories/new)提交。报告中请避免附带原始数据、凭据、私有路径或导出文件。
