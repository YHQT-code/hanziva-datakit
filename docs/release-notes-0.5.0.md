# HANZIVA DataKit 0.5.0 public preview

This preview improves import review and recovery, verifiable handoffs, workspace protection, and SQL precision safeguards. Use the examples and documentation from this release with the matching DataKit version.

- Review and explicitly accept inferred value changes and failed type conversions. Resume unfinished imports across tabs when browser storage and Web Locks are available; staged files and commit receipts still expire.
- Keep bounded summaries of accepted import findings in dataset history and eligible pipeline and comparison handoffs. Recover reviewed duplicate-decision reports from retained inputs, and inspect cleanup impacts before deleting history snapshots.
- Verify backups and conversion outputs, recover eligible conversions and comparisons from retained snapshots, and search task history by ID. New snapshots carry creation checksums.
- Guard SQL against possible sub-microsecond loss in nanosecond durations and timezone-aware nanosecond timestamps. Exclude affected top-level fields or explicitly accept the risk; excluded fields are absent from SQL, including `SELECT *`. SQL-created expressions still follow DuckDB's precision rules.

**Before upgrading:** DataKit 0.5.0 upgrades the workspace catalog from schema 4 to schema 5. It creates and verifies a pre-upgrade backup when opening an older workspace. Keep the backup and its SHA-256 file. DataKit 0.4.0 cannot open the upgraded workspace; rollback requires restoring that backup to a new or empty workspace, and changes made after the backup will not be included. See the [upgrade and recovery guide](https://github.com/YHQT-code/hanziva-datakit/blob/v0.5.0/docs/troubleshooting.md).

This is a **public preview**, not a stable production release. Independent user trials, actual VoiceOver speech, Windows NVDA and sustained production use remain unverified. Checksums establish file consistency, not sender identity or business correctness. Review the [changelog](https://github.com/YHQT-code/hanziva-datakit/blob/v0.5.0/CHANGELOG.md), [format compatibility](https://github.com/YHQT-code/hanziva-datakit/blob/v0.5.0/docs/format-compatibility.md), [seven-order walkthrough](https://github.com/YHQT-code/hanziva-datakit/blob/v0.5.0/docs/edge-case-walkthrough.md), and [monthly reconciliation guide](https://github.com/YHQT-code/hanziva-datakit/blob/v0.5.0/docs/monthly-reconciliation.md). Verify the Wheel against its accompanying SHA-256 before installation.

## 简体中文

0.5.0 公开预览改进了导入异常确认与续办、交付核验、工作区备份恢复及 SQL 精度保护。导入来源和已接受异常可随适用的交付记录传递；保留所需快照时，可找回部分转换、对比和重复记录决定明细。

SQL 对纳秒时长和带时区纳秒时间可能丢失微秒以下精度。可选择排除有风险的顶层字段，再查询其余字段；也可明确接受损失风险。排除的字段不会出现在 `SELECT *` 中，CSV 不含排除说明，交接时需告知接收方。

**升级前请备份：**0.5.0 会把工作区目录从 schema 4 升级到 schema 5，并在升级前创建和核验备份。请保留备份及 SHA-256；0.4.0 无法直接打开升级后的工作区，回退需用升级前备份恢复到新建或空工作区，备份之后的更改不会包含在内。

这仍是**公开预览**。独立用户试用、VoiceOver 实际朗读、Windows NVDA 和持续生产使用尚未验证；文件校验不证明发送方身份或业务结果正确。安装前请核验 Wheel 与 SHA-256，并查阅[升级与恢复指南](https://github.com/YHQT-code/hanziva-datakit/blob/v0.5.0/docs/troubleshooting.md)。
