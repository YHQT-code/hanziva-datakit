# DataKit 0.3.0 public preview — release notes draft

This is a candidate for a public preview. The release and its tested platforms must be confirmed against the candidate's own successful `release-ready` run before publication. Independent user trials and actual screen-reader output remain outstanding.

## What's new

- Compare retained snapshots, inspect historical rows with missing or duplicate keys, and trace changes to the input rows.
- Keep comparison task and export receipts, verify downloaded JSONL against a receipt, and count added, removed and modified records in the workbench or CLI.
- For eligible original imports, check the recorded input hashes and reproduce the comparison export with the same DataKit version. Derived snapshots and older receipts without provenance are not supported by that reproduction path.
- Compare quality reports, check an original file's hash, and locate and export page-scoped evidence against verified source files.
- Match decimal keys and filter decimals across precision and scale without converting them to floating point.
- Keep displayed row numbers aligned with the dataset after filtering and sorting, and explain when an edited row leaves the visible page.

Receipts and hashes help detect differences in content; they do not authenticate the sender or prove that business data is correct. Counting a JSONL file alone does not establish that it is complete. The workbench and CLI process files locally.

Follow the [monthly reconciliation walkthrough](monthly-reconciliation.md) and [seven-order walkthrough](edge-case-walkthrough.md) with examples from the same release. Installation and supported formats are described in the [README](../README.md), [compatibility guide](format-compatibility.md), and [troubleshooting guide](troubleshooting.md). Use the release's wheel and SHA-256 file after verifying them; back up the workspace before upgrading.

## 简体中文

这是公开预览候选。正式发布前，须根据该候选提交自己的 `release-ready` 运行结果确认发行物和已测平台。独立用户试用及读屏实际朗读仍待验收。

本次加入历史快照对比和来源行追踪、对账任务及导出回执、JSONL 明细的核验与分类统计、质量报告及原始文件证据核验，并改进精确小数比较和筛选。工作台和 CLI 均可统计明细中的新增、删除和修改。

符合条件的原始导入可使用相同 DataKit 版本和记录的来源文件重现对账导出；派生快照和缺少来源信息的旧回执不支持这条复现路径。哈希与回执不能验证发送方身份或业务数据是否正确；单独统计明细也不能证明文件完整。

可从相同发行版本取得示例，按[月度对账案例](monthly-reconciliation.md)和[七行订单教程](edge-case-walkthrough.md)试用。安装与升级参见[中文说明](../README.zh-CN.md)和[排障指南](troubleshooting.md)；升级前请先备份工作区。
