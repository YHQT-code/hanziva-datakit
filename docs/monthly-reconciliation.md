# Monthly order reconciliation

This case uses [previous orders](../examples/reconciliation_previous.csv), [current orders](../examples/reconciliation_current.csv), and a [duplicate-key input](../examples/reconciliation_duplicate.csv). All records are synthetic. Use the examples from the same DataKit tag as the installed release.

Start with the duplicate-key input to see why the comparison stops. Source lines 4 and 6 both use order ID `00124` and disagree on status. The CLI reports the duplicate at data row 5, counting from the first record after the header. In this example, the designated current file is the business-approved copy. In a real reconciliation, establish which record is correct before dropping or editing either row.

Run this command from the repository root. Use a destination that does not exist yet.

```sh
datakit diff examples/reconciliation_previous.csv examples/reconciliation_current.csv --key order_id --column-type order_id=text --column-type amount=decimal --tolerance 0.01 --changes-output reconciliation.jsonl
```

The key is `order_id`. The absolute numeric tolerance is one cent for these USD amounts and includes changes of exactly that size. Compare mixed currencies or numeric fields with different units in separate runs. The other fields still require an exact match.

| Order | Expected result |
| --- | --- |
| `00121` | Unchanged |
| `00122` | Unchanged within the one-cent threshold |
| `00123` | Removed |
| `00124` | Modified because status changed to `paid` |
| `00125` | Added |

The JSONL has three records. Run `datakit summarize-comparison-export reconciliation.jsonl` to count one addition, one removal, and one modification directly from the file. Alternatively, open **Verify or count comparison export** in the workbench workspace menu, select the JSONL, and choose **Count changes**; counting does not require a receipt. Both accept up to one million records and 512 MiB and report malformed lines instead of silently skipping them. They count the file's contents; they do not prove the file is complete or its sender authentic. `old_row` and `new_row` identify zero-based data-row positions in the complete input before filtering; a missing side is `null`. The workbench shows these as one-based row numbers and can open the relevant current row or inspect a historical row. Use `--tolerance 0` to include the change to `00122` as well.

In the workbench, the first comparison creates a task-history receipt with both input revisions and snapshot positions, status, and a downloadable summary. It does not retain row details: compare again before viewing or exporting them. Cancelled or interrupted comparisons leave their input data unchanged. Paging an existing result does not create another receipt. Exporting comparison JSONL records a separate export receipt with input versions, row and byte counts, and the exact file SHA-256. “Prepared” means the download was made available, not that the browser saved it. The file is temporary; download its receipt from task history and export again if the file has expired or was not saved. To verify a saved JSONL and receipt, open **Verify or count comparison export** in the workspace menu, or run `datakit verify-comparison-export reconciliation.jsonl --receipt comparison-export-receipt.json`. The check compares SHA-256, bytes and row count; it does not authenticate the sender or establish business correctness. Files up to 512 MiB are processed locally. If both compared inputs were original imported snapshots and their provenance was recorded, the receipt can also reproduce the output with the same DataKit version: `datakit reproduce-comparison-export reconciliation_previous.csv reconciliation_current.csv --receipt comparison-export-receipt.json`. The command checks both source hashes, restores their recorded import settings and reruns the recorded keys, filters and tolerance; it compares the resulting JSONL digest and counts without writing an output file. The receipt records the engine version, and the command reports both the recorded and current versions. Receipts from derived snapshots, older receipts without source metadata, or a different engine version may not be reproducible this way.

In the workbench, import both files with the same type locks. In **Compare files**, choose previous and current in that order, select the key, and enter the tolerance. The report identifies the input revisions. Export the full JSONL from the comparison result and inspect the `00124` entry. If resolving a duplicate in the workbench, the history lets you check which data was used and undo an edit. Original files and older snapshots can still retain the previous values.

To reconcile a subset, open **Filter source rows** in **Compare files**. Add `currency` equal to `USD` and `amount` at least `10.00`. With the same one-cent tolerance, four of the four previous rows and three of the four current rows match. The result contains one removal (`00123`), one modification (`00124`), and no additions. Matching happens separately on each revision before comparing by key. A record can enter or leave the selected scope as its values change. Shared decimal fields may have different precision or scale: the filter is evaluated against each input without converting exact amounts to floating point. Supply precise numeric thresholds as strings. Other incompatible types remain blocked. Decimal keys may also differ in precision or scale, but their numeric values must match exactly; tolerance never changes key matching.

Download **Summary JSON** for the input revisions, keys, tolerance, filters and row counts. In the workbench, **Load summary settings** restores the keys, tolerance and filters for reuse. It does not select the original datasets or snapshots or run a comparison: review the selected inputs and revisions first. The workbench shows recorded input names, revisions and snapshot positions when available and warns when they differ from the selection. Matching references do not verify file content hashes. Missing shared keys and incompatible filters block comparison until resolved. Reuse its filters from the repository root by adding `--filters dataset-comparison-summary.json` to the CLI command above, with a fresh changes output path. `--filters` also accepts a standalone JSON array such as `[{"column":"currency","op":"eq","value":"USD"},{"column":"amount","op":"gte","value":"10.00"}]`. Use a string for an exact decimal threshold. The separate JSONL still contains one line per reported change.

### Compare a saved snapshot with the current dataset

After editing an imported order, open **Compare files** and choose **Dataset snapshots** as the comparison source. Select an original snapshot, either the current dataset or another retained snapshot as the new input, and the unique order key, then compare or download the JSONL details. Neither choice moves the current history position. The summary names both snapshot steps and the current dataset revision. Step numbers identify retained history positions, not immutable revision numbers. A change from another window requires a fresh selection and comparison. Pruned, removed, or unreadable snapshots cannot be selected; editing after Undo can remove the redo branch. For a missing or duplicate key in a historical snapshot, choose **Inspect historical row** to see the affected record without moving the current dataset. Fields are paged; long values can be shortened or omitted. Historical rows are not opened in the current data browser because their positions may differ.

## Enrich and deliver the monthly report

Download the [previous orders](../examples/monthly_orders_previous.csv), [current orders](../examples/monthly_orders_current.csv), [customer workbook](../examples/monthly_customers.xlsx), and [pipeline](../examples/monthly_reconciliation.pipeline.json) together. The pipeline keeps the last approved record for each order and joins the `Customers` sheet by customer ID. In this fixture the approved duplicate appears last. Confirm the ordering or choose each approved record before using this policy with your own data.

Run from the directory containing the four files, with unused destinations.

```sh
datakit run monthly_reconciliation.pipeline.json --input monthly_orders_previous.csv --output previous.parquet
datakit run monthly_reconciliation.pipeline.json --delivery current.zip
datakit verify-delivery current.zip
python -m zipfile -e current.zip current-delivery
datakit diff previous.parquet current-delivery/data/result.parquet --key order_id --tolerance 0.01 --changes-output reconciliation.jsonl
```

The current delivery contains four rows and a verification manifest. The two order sets produce one addition, one removal, and one modification. Order and customer IDs retain their leading zeros. For the failure case, copy the pipeline beside the same inputs and change its join `selection` to `Duplicate keys`. Run the copy with a fresh delivery path. The duplicate customer key increases the joined order count, lowers the quality score to 88.89, and blocks delivery with exit code 3.

## 简体中文

先将上月订单与重复键文件对比。新文件第 4、6 行均为 `00124`，且两条记录的状态不同。确认业务认可的记录后，改用已校正的本月文件，或在工作台里修正明确有误的行并保留版本记录。

两份 CSV 都将 `order_id` 锁为文本、`amount` 锁为精确小数。对比时选择 `order_id` 作键，容差设为 `0.01` 美元，刚好差一美分也在容差内。应得到新增 `00125`、删除 `00123`、修改 `00124` 各一条。运行 `datakit summarize-comparison-export reconciliation.jsonl`，可直接从明细文件独立统计这三类记录。也可在工作区菜单打开**核验或统计对比导出**，选择 JSONL 后点击**统计变化**，无需回执。两种方式最多处理 100 万行、512 MiB；遇到格式或类型错误会报告行号，不会悄悄跳过。统计只能反映文件内容，不能证明文件完整或发送方身份。`old_row` 和 `new_row` 是筛选前完整输入中从 0 开始的数据行索引，缺失的一侧为 `null`。工作台显示从 1 开始的行号，可定位当前记录或只读查看历史记录，并显示两份输入采用的版本。

工作台每次开始对比会在工作区任务历史中记录两侧输入版本、快照步骤、状态和可下载摘要，不保存记录明细；需要明细时请重新对比。取消或中断对比不会更改输入数据，对现有结果翻页不会重复创建回执。导出对比 JSONL 会另建导出回执，记录输入版本、行数、字节数和文件 SHA-256。“已准备”表示文件可供下载，不代表浏览器已经保存。文件为临时下载；可从任务历史下载回执，文件过期或未保存时请重新导出。要核验保存的 JSONL 和回执，可在工作区菜单选择**核验或统计对比导出**，或运行 `datakit verify-comparison-export reconciliation.jsonl --receipt comparison-export-receipt.json`。核验比较 SHA-256、字节数和行数，不验证发送方身份或业务数据正确性。文件上限 512 MiB，在本机处理。如果两侧都是有来源记录的原始导入快照，还可使用同一 DataKit 版本运行 `datakit reproduce-comparison-export reconciliation_previous.csv reconciliation_current.csv --receipt comparison-export-receipt.json`。命令核对两份源文件哈希，恢复记录的导入设置，再按回执中的键、筛选和容差重跑，比较生成的 JSONL 哈希及计数，不会写出结果文件。回执记录引擎版本，命令会同时显示记录版本和当前版本。派生快照、缺少来源信息的旧回执或不同引擎版本可能无法这样复算。

在**筛选源记录**中设 `currency` 等于 `USD`、`amount` 大于或等于 `10.00`，上月 4 行、本月 3 行符合条件。保持一美分容差，应得到删除 `00123`、修改 `00124` 各一条，新增为 0。两份输入分别先筛选再按键比较，记录也可能因字段值变化而进入或离开筛选范围。两边的精确小数字段即使精度或小数位数不同，也可按各自类型筛选，不会转为浮点数；精确阈值请使用字符串。其他不兼容类型仍会阻止筛选。精确小数作为对比键时，精度和小数位数可以不同，但数值必须完全相等；容差不会放宽键匹配。下载**摘要 JSON**，可用 `datakit diff` 的 `--filters` 读取其中的条件复算。工作台的**载入摘要设置**可复用键、容差和筛选条件，不会自动选择摘要原有的数据集或快照，也不会自动对比；请先核对当前输入和版本。工作台会显示摘要中可用的输入名称、版本和快照步骤；与当前选择不同时会提示。引用一致不代表文件内容已通过哈希核验。缺少共同键或筛选条件不兼容时，需要先解决才能运行。

完整流程使用上面的两份含客户编号的订单、客户工作簿和流水线。将四个文件放在同一目录，再执行上面的五条命令。流水线保留源文件末尾业务确认的订单记录，再按客户编号关联 `Customers` 工作表。交付包应含 4 行数据和核验清单，`0007` 等编号保留前导零。用副本把流水线的 `selection` 改为 `Duplicate keys` 并指定新的交付路径，可以复现客户键重复导致的展开。质量分 88.89 低于门槛 100，命令退出码为 3，交付包不会生成。

### 对比历史快照与当前数据

修改订单后，在**文件对比**中将**对比来源**选为**同一数据集的快照**，选择原始快照、新版快照或当前数据集，以及唯一订单键，即可查看变化并下载 JSONL 明细。对比不会改变当前历史位置。摘要同时显示快照步骤和当前数据集版本。步骤编号是保留的历史位置，不是永久版本号；其他窗口修改数据后需要重新选择和对比。已清理、删除或无法读取的快照不可选择；撤销后继续编辑可能移除重做分支。历史快照存在空键或重复键时，可用**查看历史行**只读检查受影响记录，不会切换当前数据。字段按组显示，过长的值可能被截短或省略。历史记录的行位置可能发生变化，不能直接跳到当前数据浏览器。
