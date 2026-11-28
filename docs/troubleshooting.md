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
| Import reports a decoding error | Select the file's actual encoding in the import preview. Automatic text detection is heuristic. |
| An import preview expired | Staged uploads expire after 60 minutes. Select the source file again. |
| An operation says the dataset changed | Refresh the displayed dataset, rerun its preview, and apply against the new revision. This prevents applying a stale preview. |
| A cleaning or pipeline request lost its connection | Open **Workspace task history** from the workspace menu. Check whether it finished and which revisions it used before applying again. A completed pipeline's delivery can be downloaded again while its output snapshot is still retained. |
| Import preview or export stops for lack of disk space | Check free space in the system temporary directory and workspace volume. Staged source files have a 1 GiB total cap; parsed import caches are best-effort and capped at 512 MiB. A failed optional cache write does not block import. |
| A workspace write fails because the disk is full or a directory is unwritable | Free space or restore write access and retry the operation. A failed snapshot write leaves the previous revision and redo history available. The next startup attempts to remove incomplete snapshot files. |
| A workspace snapshot is unavailable | Open History to see which snapshots are missing or have damaged file headers. Undo and Redo skip snapshots with unreadable metadata and report how many were skipped. If no usable history remains, restore a verified backup. When a missing or unreadable snapshot prevents a safety archive, DataKit preserves the previous workspace directory beside the active workspace. |
| A backup cannot be restored | Keep the original archive unchanged. Restore only into a new or empty directory. DataKit verifies catalog and snapshot checksums before replacing a workspace. |
| Restore was interrupted and the workspace cannot open | Stop all DataKit processes. If the message lists exactly one previous workspace directory, rename it to the missing workspace path, then restart and inspect the data. Keep the safety backup. If multiple previous directories are listed, preserve them and identify the intended copy before moving anything. |
| Unreferenced snapshots are reported | At server startup, DataKit moves unreferenced files matching its snapshot naming pattern that are at least 24 hours old to a sibling quarantine directory. The workspace menu shows its path and count. These files still use disk space and are not included in workspace backups. Stop all processes, inspect them and retain any needed copy before removing them manually. |
| A workspace was created by a newer DataKit version | Use the newer app to open it. An older version refuses a higher catalog schema version to protect the workspace. |

## Backup before upgrading

Use the workbench's workspace menu to download a ZIP backup, or run:

    datakit backup workspace-backup.zip

Stop the running DataKit server before changing application versions. Install the newer wheel or update the source checkout and rebuild the web assets. The dataset workspace is stored separately from the installed application, so uninstalling the package does not remove workspace data. Keep the backup if you roll back; a newer app may have advanced the workspace schema.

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
- 编码错误：在导入预览中选择文件的实际编码。自动检测属于启发式判断。
- 导入预览过期：暂存上传 60 分钟后过期，请重新选择源文件。
- 提示数据集已变化：刷新数据集，重新预览并基于新版本应用，避免使用旧预览。
- 清洗或流水线中途断开：从工作区菜单打开**工作区任务历史**，重新应用前确认任务是否已完成以及所用版本。只要输出快照仍保留，就能重新下载已完成流水线的交付 ZIP。
- 磁盘空间不足：检查系统临时目录和工作区所在磁盘的可用空间。暂存来源文件合计上限为 1 GiB；解析缓存尽力写入且总量上限 512 MiB。缓存写入失败不会阻止导入。
- 工作区快照不可用：打开历史，查看缺失或文件头损坏的快照。撤销和重做会跳过元数据不可读的快照并显示数量。没有可用历史时，可恢复已验证的备份。若缺失或不可读的快照导致无法创建安全 ZIP，DataKit 会保留原工作区目录并显示其名称。
- 备份无法恢复：保留原 ZIP 不变，并恢复到新建或空目录。DataKit 会在替换工作区前验证 catalog 和快照校验值。
- 恢复中断后无法打开工作区：先停止所有 DataKit 进程。若提示只列出一个旧工作区目录，将它重命名为缺失的工作区路径，再重启检查数据，并保留安全备份。若列出多个旧目录，请先保留全部目录，确认应使用的副本后再移动。
- 提示存在未引用快照：服务启动时，会把符合 DataKit 快照命名规则、超过 24 小时且目录未引用的文件移到工作区旁的隔离目录；工作区菜单显示位置和数量。这些文件仍占磁盘空间，且不包含在工作区备份中。请停止所有进程并检查、保留所需副本后，再手动删除。
- 工作区由更新版本创建：请用新版本打开。旧版会拒绝打开更高 schema 版本，以保护工作区。

### 升级前备份

可在工作台工作区菜单下载 ZIP 备份，或运行 datakit backup workspace-backup.zip。更改应用版本前先停止 DataKit。新版 Wheel 安装后重启服务；源码升级后需重建 Web 资源。工作区数据与安装目录分开，卸载包不会删除数据。若要回退，请保留验证过的备份，因为新版可能升级工作区 schema。

### 卸载

Wheel 安装可运行 python -m pip uninstall hanziva-datakit。源码用户可在确认不再使用后删除虚拟环境和源码目录；这两种操作都不会删除用户数据。

默认工作区位于操作系统的数据目录 HANZIVA DataKit：macOS 为 ~/Library/Application Support/HANZIVA DataKit，Windows 为 %LOCALAPPDATA%\HANZIVA DataKit，Linux 为 ~/.local/share/HANZIVA DataKit。手动删除此目录前请确认已有可验证的备份；目录内包含全部数据集、版本、已保存规则和流水线任务记录。

### 安全问题报告

请通过 [GitHub 私密漏洞报告](https://github.com/YHQT-code/hanziva-datakit/security/advisories/new)提交。报告中请避免附带原始数据、凭据、私有路径或导出文件。
