# HANZIVA DataKit 0.4.0 public preview

This preview improves safe local data preparation and reproducible reconciliation. Back up the workspace before upgrading, and use the examples from this release with the matching DataKit version.

- The seven-order exercise locates records by business key and checks the expected value before editing, including when input rows are reordered.
- Review duplicate groups and record which matching record to keep and why. Eligible comparisons can be rebuilt from their recorded source files and processing steps.
- Set numerical tolerances per field, annotate units, and retain input field types and non-finite-value markers in comparison evidence. Comparison receipts can verify the export and, when enough provenance exists, reproduce it. Hashes do not authenticate the sender or establish business correctness.
- Excel imports identify formulas and spreadsheet error cells and require the user to accept cached results and error cells separately. DataKit does not calculate formulas; a cache can be missing or stale.
- Mixed exact and floating-point extrema retain their differences. Summary means use floating-point arithmetic and can round or overflow.

See the [changelog](https://github.com/YHQT-code/hanziva-datakit/blob/v0.4.0/CHANGELOG.md), [seven-order walkthrough](https://github.com/YHQT-code/hanziva-datakit/blob/v0.4.0/docs/edge-case-walkthrough.md), [monthly reconciliation guide](https://github.com/YHQT-code/hanziva-datakit/blob/v0.4.0/docs/monthly-reconciliation.md), [format compatibility](https://github.com/YHQT-code/hanziva-datakit/blob/v0.4.0/docs/format-compatibility.md), and [upgrade and recovery guidance](https://github.com/YHQT-code/hanziva-datakit/blob/v0.4.0/docs/troubleshooting.md). Verify the wheel against its accompanying SHA-256 file before installation.

This remains a public preview. Independent user trial, actual VoiceOver speech, Windows NVDA and sustained production use have not been established by these changes. The OS and Python combinations tested for this release should be stated only after its own release checks finish.

## 简体中文

这是本地数据准备与可复算对账的公开预览。升级前请备份工作区，并使用此版本配套的示例。七行演练按业务键和预期旧值安全编辑；重复记录可逐组确认。对账支持按字段设置容差和单位，并在证据中保留非有限值标记及两侧字段类型；符合条件的回执可从记录的原始文件与处理步骤复算。Excel 公式使用缓存，不会自动重算；公式缓存和错误单元格需要分别确认。均值采用浮点运算，可能舍入或溢出。

这仍是公开预览；独立用户试用、VoiceOver 实际朗读、Windows NVDA 和持续生产使用尚未由本轮变更证明。安装前请核验 Wheel 与 SHA-256，升级及回退请参考[排障指南](https://github.com/YHQT-code/hanziva-datakit/blob/v0.4.0/docs/troubleshooting.md)。
