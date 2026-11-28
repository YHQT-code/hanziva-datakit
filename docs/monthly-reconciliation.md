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

## 简体中文

先将上月订单与重复键文件对比。新文件第 4、6 行均为 `00124`，且两条记录的状态不同。确认业务认可的记录后，改用已校正的本月文件，或在工作台里修正明确有误的行并保留版本记录。

两份 CSV 都将 `order_id` 锁为文本、`amount` 锁为精确小数。对比时选择 `order_id` 作键，容差设为 `0.01` 美元，刚好差一美分也在容差内。应得到新增 `00125`、删除 `00123`、修改 `00124` 各一条。把完整 JSONL 按 `type` 分组计数，应能独立得出同样结果。工作台结果会显示两份输入采用的版本。
