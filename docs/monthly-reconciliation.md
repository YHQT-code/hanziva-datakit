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

The JSONL has three records. Group by each record's `type` field and count to recover one addition, one removal, and one modification. Use `--tolerance 0` to include the change to `00122` as well.

In the workbench, import both files with the same type locks. In **Compare files**, choose previous and current in that order, select the key, and enter the tolerance. The report identifies the input revisions. Export the full JSONL from the comparison result and inspect the `00124` entry. If resolving a duplicate in the workbench, the history lets you check which data was used and undo an edit. Original files and older snapshots can still retain the previous values.

To reconcile a subset, open **Filter source rows** in **Compare files**. Add `currency` equal to `USD` and `amount` at least `10.00`. With the same one-cent tolerance, four of the four previous rows and three of the four current rows match. The result contains one removal (`00123`), one modification (`00124`), and no additions. Matching happens separately on each revision before comparing by key. A record can enter or leave the selected scope as its values change.

Download **Summary JSON** for the input revisions, filters and row counts. Reuse its filters from the repository root by adding `--filters dataset-comparison-summary.json` to the CLI command above, with a fresh changes output path. `--filters` also accepts a standalone JSON array such as `[{"column":"currency","op":"eq","value":"USD"},{"column":"amount","op":"gte","value":"10.00"}]`. Use a string for an exact decimal threshold. The separate JSONL still contains one line per reported change.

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

两份 CSV 都将 `order_id` 锁为文本、`amount` 锁为精确小数。对比时选择 `order_id` 作键，容差设为 `0.01` 美元，刚好差一美分也在容差内。应得到新增 `00125`、删除 `00123`、修改 `00124` 各一条。把完整 JSONL 按 `type` 分组计数，应能独立得出同样结果。工作台结果会显示两份输入采用的版本。

在**筛选源记录**中设 `currency` 等于 `USD`、`amount` 大于或等于 `10.00`，上月 4 行、本月 3 行符合条件。保持一美分容差，应得到删除 `00123`、修改 `00124` 各一条，新增为 0。两份输入分别先筛选再按键比较，记录也可能因字段值变化而进入或离开筛选范围。下载**摘要 JSON**，可用 `datakit diff` 的 `--filters` 读取其中的条件复算。

完整流程使用上面的两份含客户编号的订单、客户工作簿和流水线。将四个文件放在同一目录，再执行上面的五条命令。流水线保留源文件末尾业务确认的订单记录，再按客户编号关联 `Customers` 工作表。交付包应含 4 行数据和核验清单，`0007` 等编号保留前导零。用副本把流水线的 `selection` 改为 `Duplicate keys` 并指定新的交付路径，可以复现客户键重复导致的展开。质量分 88.89 低于门槛 100，命令退出码为 3，交付包不会生成。
