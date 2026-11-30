# Monthly order reconciliation

This case uses [previous orders](../examples/reconciliation_previous.csv), [current orders](../examples/reconciliation_current.csv), and a [duplicate-key input](../examples/reconciliation_duplicate.csv). All records are synthetic. Use the examples from the same DataKit tag as the installed release.

Start with the duplicate-key input to see why the comparison stops. Source lines 4 and 6 both use order ID `00124` and disagree on status. The CLI reports the duplicate at data row 5, counting from the first record after the header. In this example, the designated current file is the business-approved copy. In a real reconciliation, establish which record is correct before dropping or editing either row.

Run this command from the repository root. Use a destination that does not exist yet.

```sh
datakit diff examples/reconciliation_previous.csv examples/reconciliation_current.csv --key order_id --column-type order_id=text --column-type amount=decimal --field-tolerance amount=0.01 --field-tolerance-unit amount=USD --changes-output reconciliation.jsonl
```

The key is `order_id`. The absolute tolerance for `amount` is one cent for these USD amounts and includes changes of exactly that size. Other numeric fields remain exact because the default tolerance is zero. Repeat `--field-tolerance FIELD=VALUE` and, optionally, `--field-tolerance-unit FIELD=UNIT` for other fields, or use `--tolerance` and optional `--tolerance-unit` to set and label the fallback for all other numeric fields. A default tolerance applies to every numeric field without an override, so make sure its unit is appropriate for each field. A unit is a user-supplied label in the JSON summary and does not affect calculation. Filter different currencies separately; DataKit does not infer a currency, verify the label, or convert units.

| Order | Expected result |
| --- | --- |
| `00121` | Unchanged |
| `00122` | Unchanged within the one-cent threshold |
| `00123` | Removed |
| `00124` | Modified because status changed to `paid` |
| `00125` | Added |

The JSONL has three records. Run `datakit summarize-comparison-export reconciliation.jsonl` to count one addition, one removal, and one modification directly from the file. Alternatively, open **Verify or count comparison export** in the workbench workspace menu, select the JSONL, and choose **Count changes**; counting does not require a receipt. Both accept up to one million records and 512 MiB and report malformed lines instead of silently skipping them. They count the file's contents; they do not prove the file is complete or its sender authentic. `old_row` and `new_row` identify zero-based data-row positions in the complete input before filtering; a missing side is `null`. The workbench shows these as one-based row numbers and can open the relevant current row or inspect a historical row. Omit both `--field-tolerance` and its unit to include the change to `00122` as well.

JSON cannot represent NaN or infinity. In comparison JSON and JSONL, those numeric values use a `null` placeholder and the record's `non_finite.before` or `non_finite.after` list identifies their paths and exact kinds (`NaN`, `Infinity`, or `-Infinity`). Each path starts with the field name and uses zero-based indices for lists; paths also cover nested fields. A literal string such as `"NaN"` is not marked. Consumers must use these markers to distinguish non-finite values from actual nulls. New export receipts record change encoding version 2; receipts without that field reproduce the older encoding, where this distinction was not retained.

In the workbench, the first comparison creates a task-history receipt with both input revisions and snapshot positions, status, and a downloadable summary. To get the complete details, export the comparison JSONL. The export records the input versions, row and byte counts, and exact file SHA-256. Save the export receipt from **Workspace task history**. If the temporary download expires, use **Recover comparison file** there while the exact input snapshots remain retained. Recovery checks the regenerated file against the original receipt before download. Older receipts without snapshot identities can only use unchanged current revisions. If snapshots are removed, a history branch is replaced, or the output differs, run a new comparison. Verify a saved JSONL and receipt using **Verify or count comparison export** in the workspace menu or `datakit verify-comparison-export reconciliation.jsonl --receipt comparison-export-receipt.json`. Files up to 512 MiB are processed locally.

The summary also contains both inputs' complete field names and types, including unchanged types. These types distinguish exact decimals and large integers serialized as text from ordinary text fields. The export receipt records a SHA-256 for a canonical JSON document containing both input schemas. When the receipt has room, the lists are included; otherwise, download **Input field types** separately from the export task history and retain that file with the receipt. Verify it under **Verify input field types** in the workbench or with `datakit verify-comparison-schema comparison-input-schema.json --receipt comparison-export-receipt.json`. The digest covers the parsed schema document serialized as UTF-8 JSON with sorted object keys, no extra spaces, and Unicode characters unescaped; it is not a checksum of the downloaded file's raw bytes. Reproduction compares the rebuilt field types with the receipt digest as well as checking the JSONL. Older receipts without a schema digest cannot establish the original field types this way. A matching digest does not authenticate the sender.

New workbench exports also retain an input import-review document with each direct comparison input's available root-import identity and accepted import findings. Download it from task history and use **Verify input import review**, or `datakit verify-comparison-input-review comparison-input-reviews.json --receipt comparison-export-receipt.json`. The receipt embeds the review and its canonical JSON SHA-256 when space permits. If only the digest fits, keep the separately downloaded review; if even the digest does not fit, task history states that it cannot be checked against the receipt. A derived input's `root_import_only` entry does not list every previous transformation or joined source. Older exports may lack this information. A matching digest does not verify the source file, the business decision or the sender; file and field names may be sensitive.

In the workbench, import both files with the same type locks. In **Compare files**, choose previous and current in that order, select the key, and add `amount` with tolerance `0.01` and unit `USD` under **Field-specific tolerances**. Leave the default at zero. The override, its unit label, and the default are saved in the summary and export receipt; reproduction uses the recorded numerical settings. The report identifies the input revisions. Export the full JSONL from the comparison result and inspect the `00124` entry. If resolving a duplicate in the workbench, the history lets you check which data was used and undo an edit. Original files and older snapshots can still retain the previous values.

To reconcile a subset, open **Filter source rows** in **Compare files**. Add `currency` equal to `USD` and `amount` at least `10.00`. With the same one-cent tolerance, four of the four previous rows and three of the four current rows match. The result contains one removal (`00123`), one modification (`00124`), and no additions. Matching happens separately on each revision before comparing by key. A record can enter or leave the selected scope as its values change. Shared decimal fields may have different precision or scale: the filter is evaluated against each input without converting exact amounts to floating point. Supply precise numeric thresholds as strings. Other incompatible types remain blocked. Decimal keys may also differ in precision or scale, but their numeric values must match exactly; tolerance never changes key matching.

Download **Summary JSON** for the input revisions, keys, tolerance, filters and row counts. In the workbench, **Load summary settings** restores the keys, tolerance and filters for reuse. It does not select the original datasets or snapshots or run a comparison: review the selected inputs and revisions first. The workbench shows recorded input names, revisions and snapshot positions when available and warns when they differ from the selection. Matching references do not verify file content hashes. Missing shared keys and incompatible filters block comparison until resolved. Reuse its filters from the repository root by adding `--filters dataset-comparison-summary.json` to the CLI command above, with a fresh changes output path. `--filters` also accepts a standalone JSON array such as `[{"column":"currency","op":"eq","value":"USD"},{"column":"amount","op":"gte","value":"10.00"}]`. Use a string for an exact decimal threshold. The separate JSONL still contains one line per reported change.

### Compare a saved snapshot with the current dataset

After editing an imported order, open **Compare files** and choose **Dataset snapshots** as the comparison source. Select an original snapshot, either the current dataset or another retained snapshot as the new input, and the unique order key, then compare or download the JSONL details. Neither choice moves the current history position. The summary names both snapshot steps and the current dataset revision. Step numbers identify retained history positions, not immutable revision numbers. A change from another window requires a fresh selection and comparison. Pruned, removed, or unreadable snapshots cannot be selected; editing after Undo can remove the redo branch. For a missing or duplicate key in a historical snapshot, choose **Inspect historical row** to see the affected record without moving the current dataset. Fields are paged; long values can be shortened or omitted. Historical rows are not opened in the current data browser because their positions may differ.

## Enrich and deliver the monthly report

Use the [previous orders](../examples/monthly_orders_previous.csv), [current orders](../examples/monthly_orders_current.csv), [customer workbook](../examples/monthly_customers.xlsx), and the matching [previous](../examples/monthly_reconciliation_previous.pipeline.json) and [current](../examples/monthly_reconciliation.pipeline.json) pipelines. The current-month pipeline keeps the approved paid record for order `00124` and joins the `Customers` sheet by customer ID. The decision allows row reordering and stops on any change to its duplicate group. The previous-month pipeline expects no duplicate groups.

Run from the directory containing the four files, with unused destinations.

```sh
datakit run monthly_reconciliation_previous.pipeline.json --output previous.parquet
datakit run monthly_reconciliation.pipeline.json --delivery current.zip
datakit verify-delivery current.zip
python -m zipfile -e current.zip current-delivery
datakit diff previous.parquet current-delivery/data/result.parquet --key order_id --tolerance 0.01 --changes-output reconciliation.jsonl
```

The current delivery contains four rows and a verification manifest. The two order sets produce one addition, one removal, and one modification. Order and customer IDs retain their leading zeros. For the failure case, copy the pipeline beside the same inputs and change its join `selection` to `Duplicate keys`. Run the copy with a fresh delivery path. The duplicate customer key increases the joined order count, lowers the quality score to 88.89, and blocks delivery with exit code 3.

For your own files, choose **Duplicate rows** and **Confirm each duplicate group** in **Clean data**. Select the order key on orders or the customer key on the customer table. Compare the candidates, choose the record to retain, and record the reason for every group. Review the impact before applying. **Save step** exports the decisions with the group and record fingerprints for use in a pipeline. Review any changed group against the current input before reusing a decision.

Before applying the step, **Export decisions JSONL** records every reviewed candidate, its one-based input record number, key and field types, content fingerprint, keep/remove decision and reason. It records the input dataset revision and requires all groups to match the decisions. The file may contain sensitive keys and reasons; share it only with the intended reviewer. A changed input requires a fresh review.

For a direct cleaning operation, the dataset's **History → Download duplicate decisions** can rebuild the report after applying it, provided the preceding input snapshot is still retained. It records the input and decision history positions, the current revision at export, and the input snapshot's SHA-256 when recorded; history positions and the current revision are not the original input revision. For newly run pipelines, the same history view offers a report for each reviewed duplicate step. DataKit replays the preceding steps from the recorded, retained input snapshots and checks the decision records against the digest captured during the run before making a download available. The report lists recorded inputs and their revisions; the digest does not authenticate the sender or approve the business decision. Older pipelines without this record, reports exceeding the export limits, or missing input snapshots cannot be recovered this way. Use a previously exported report or a backup. Processing and reconstruction of a reviewed pipeline step require additional work and time.

The history-cleanup preview lists up to 20 affected decision reports and their affected input datasets, including another dataset used by a pipeline; it also reports the total count. A changed dependency invalidates the cleanup preview. Download reports or retain a backup before removing their inputs.

When two candidates are identical across all fields, the new `reviewed_occurrence` method records which occurrence in the current input to retain. Identical copies have no distinct content identity: after reordering, that occurrence need not refer to the same physical source row. Older `reviewed` decisions continue to retain the first matching occurrence. Older engines reject the new method instead of silently ignoring its occurrence selection.

### Reproduce the reconciled changes

1. Import both order files and the customer worksheet in the workbench with the type locks in the sample pipelines. To include customer review in the exercise, select **Duplicate keys**, then confirm the customer record for `0007` in **Clean data**.
2. Load each period's pipeline with the matching order dataset active. Bind its join to the customer dataset, then preview and apply. Compare the resulting datasets by `order_id` with a tolerance of `0.01` USD. Export the complete changes and download the export receipt from task history.
3. In another workspace, open **Verify or count comparison export**, choose the receipt, expand **Reproduce from original files**, and select both order CSVs and the customer XLSX. The result reports added, removed and modified counts and checks the complete regenerated JSONL against the receipt's SHA-256, byte count and row count.

```sh
datakit reproduce-comparison-export --receipt comparison-export-receipt.json \
  --source monthly_orders_previous.csv --source monthly_orders_current.csv \
  --source monthly_customers.xlsx
```

The receipt records source hashes, import settings, both processing histories, and comparison settings. It also records a fingerprint of the package's Python source files at process startup, the Python version, and selected processing dependency versions. Reproduction reports whether these match the current installation, separately from whether the output hash matches. This metadata is not a signature and does not prove the sender or execution environment; changes to other dependencies or code modified in memory are not covered. Older receipts without identity metadata report it as unavailable. Reproduction accepts sources in any order and uses the bytes recorded by the original run. A comparison of two original imports continues to accept their two paths as positional arguments. Older receipts and derived snapshots with incomplete processing history still support verification of the saved JSONL. The workbench shows when reproduction is available. Reproduction supports a receipt up to 1 MiB and a combined source size of up to 1 GiB, within the workbench's processing limits. Use the recorded DataKit version for replay.

## 简体中文

先将上月订单与重复键文件对比。新文件第 4、6 行均为 `00124`，且两条记录的状态不同。在**数据清洗**中选择**重复记录**和**逐组确认重复记录**，选择订单键，逐组查看候选、选定保留记录并填写依据，再预览影响并应用。客户表可按客户键执行同样的复核。**保存步骤**会将决定和指纹导出供流水线复用。

应用操作前，可用**导出决定明细 JSONL**保存每条已复核候选记录的输入序号（从 1 开始）、键及其字段类型、内容指纹、保留或删除决定及依据。明细记录输入数据集版本，并要求所有重复组与决定一致。文件可能包含敏感键值和依据，请只交给指定复核人；输入变化后需重新复核。

直接在清洗界面应用的操作，如仍保留操作前快照，也可在数据集**历史 → 下载重复记录决定**中重新生成明细。文件记录输入及决定对应的历史位置、导出时当前版本，以及已记录的输入快照 SHA-256；历史位置和当前版本不等同于原输入版本。新运行的流水线也可从同一历史入口分别恢复各个已复核的去重步骤：系统使用记录并保留的输入快照重跑前置步骤，核对原运行时记录的决定明细摘要后才允许下载。明细列出所用输入及其版本；摘要不证明发送方身份或业务决定正确。未记录所需信息的旧流水线、超出导出上限的明细或输入快照已清理的情况，无法用此方式恢复，请查找此前导出的明细或备份。记录和重建流水线决定需要额外处理时间。

清理历史预览会显示受影响的决定明细总数，并列出最多 20 项及受影响的输入数据集，包括流水线使用的其他数据集。依赖关系变化后必须重新预览。清理输入前请先下载所需明细或保留备份。

若候选记录的全部字段完全相同，新方法 `reviewed_occurrence` 会记录保留当前输入中的第几次出现。同内容副本没有可区分的内容身份，换序后该序号不一定对应同一条原始物理记录。旧的 `reviewed` 决定仍保留第一条匹配记录；旧引擎会拒绝新方法，不会忽略序号后悄悄执行。

两份 CSV 都将 `order_id` 锁为文本、`amount` 锁为精确小数。对比时选择 `order_id` 作键，容差设为 `0.01` 美元，刚好差一美分也在容差内。应得到新增 `00125`、删除 `00123`、修改 `00124` 各一条。运行 `datakit summarize-comparison-export reconciliation.jsonl`，可直接从明细文件独立统计这三类记录。也可在工作区菜单打开**核验或统计对比导出**，选择 JSONL 后点击**统计变化**，无需回执。两种方式最多处理 100 万行、512 MiB；遇到格式或类型错误会报告行号，不会悄悄跳过。统计只能反映文件内容，不能证明文件完整或发送方身份。`old_row` 和 `new_row` 是筛选前完整输入中从 0 开始的数据行索引，缺失的一侧为 `null`。工作台显示从 1 开始的行号，可定位当前记录或只读查看历史记录，并显示两份输入采用的版本。

工作台将对比摘要和导出回执记录在任务历史。导出回执包含输入版本、行数、字节数和文件 SHA-256。请同时保存 JSONL 和回执。临时下载过期后，只要原始输入快照仍保留，就可在任务历史选择**恢复对比文件**；系统会在下载前将重新生成的文件与原回执核对。不含快照身份的旧回执要求记录的输入版本仍为当前版本。若快照被清理、历史分支被替换或输出不一致，请重新对比。可在工作区菜单选择**核验或统计对比导出**，或运行 `datakit verify-comparison-export reconciliation.jsonl --receipt comparison-export-receipt.json`，核对已保存的文件。

新的工作台对比导出还会保存两份直接输入可取得的根导入标识和已接受异常。可从任务历史下载**输入导入复核记录**，在工作台选择**核验输入导入复核记录**，或运行 `datakit verify-comparison-input-review comparison-input-reviews.json --receipt comparison-export-receipt.json`。空间足够时回执包含记录及其规范 JSON SHA-256；仅能容纳摘要时请保留单独下载的记录。如果摘要也放不下，任务历史会提示该记录无法与回执核对。派生输入的 `root_import_only` 不涵盖此前全部转换和关联来源；旧导出可能没有此信息。摘要一致不验证原文件、业务决定或发送方身份，文件名和字段名也可能敏感。

在**筛选源记录**中设 `currency` 等于 `USD`、`amount` 大于或等于 `10.00`，上月 4 行、本月 3 行符合条件。保持一美分容差，应得到删除 `00123`、修改 `00124` 各一条，新增为 0。两份输入分别先筛选再按键比较，记录也可能因字段值变化而进入或离开筛选范围。两边的精确小数字段即使精度或小数位数不同，也可按各自类型筛选，不会转为浮点数；精确阈值请使用字符串。其他不兼容类型仍会阻止筛选。精确小数作为对比键时，精度和小数位数可以不同，但数值必须完全相等；容差不会放宽键匹配。下载**摘要 JSON**，可用 `datakit diff` 的 `--filters` 读取其中的条件复算。工作台的**载入摘要设置**可复用键、容差和筛选条件，不会自动选择摘要原有的数据集或快照，也不会自动对比；请先核对当前输入和版本。工作台会显示摘要中可用的输入名称、版本和快照步骤；与当前选择不同时会提示。引用一致不代表文件内容已通过哈希核验。缺少共同键或筛选条件不兼容时，需要先解决才能运行。

完整流程使用上面的两份含客户编号的订单、客户工作簿及各期流水线。将它们放在同一目录，再执行上面的命令。本月流水线根据候选内容保留业务确认的付款记录，换序后仍保留同一条。重复组内容变化时，需重新复核。交付包应含 4 行数据和核验清单，`0007` 等编号保留前导零。用副本把流水线的 `selection` 改为 `Duplicate keys` 并指定新的交付路径，可以复现客户键重复导致的展开。质量分 88.89 低于门槛 100，命令退出码为 3，交付包不会生成。

在工作台复算时，导入两期订单和客户工作表。若要练习客户复核，可先导入 `Duplicate keys` 页，在**数据清洗**中确认 `0007` 对应的客户记录。将两期流水线的关联输入选为该客户数据集，预览并应用。按 `order_id` 和 `0.01` 美元容差比较两期结果，下载完整差异及导出回执。

接收人在工作区打开**核验或统计对比导出**，选择回执，展开**从原始文件复算**，选择两期订单 CSV 和客户 XLSX，再点**复算对比**。也可执行上面的 `datakit reproduce-comparison-export` 命令。系统按 SHA-256 识别每份原件，重跑导入、已经确认的去重、关联和对比条件，并核对完整 JSONL 的 SHA-256、字节数和行数。下载回执后，复算可在空工作区完成。缺少完整处理记录的历史回执仍可用于核验已保存的 JSONL。

### 对比历史快照与当前数据

修改订单后，在**文件对比**中将**对比来源**选为**同一数据集的快照**，选择原始快照、新版快照或当前数据集，以及唯一订单键，即可查看变化并下载 JSONL 明细。对比不会改变当前历史位置。摘要同时显示快照步骤和当前数据集版本。步骤编号是保留的历史位置，不是永久版本号；其他窗口修改数据后需要重新选择和对比。已清理、删除或无法读取的快照不可选择；撤销后继续编辑可能移除重做分支。历史快照存在空键或重复键时，可用**查看历史行**只读检查受影响记录，不会切换当前数据。字段按组显示，过长的值可能被截短或省略。历史记录的行位置可能发生变化，不能直接跳到当前数据浏览器。
