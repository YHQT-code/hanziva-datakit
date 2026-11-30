# Review chart and conversion exports

## Scatter plot with a visible sampling scope

Load the built-in retail orders sample, or import [`retail_orders.csv`](../examples/retail_orders.csv). In **Visualization**, choose **Scatter**, use `quantity` for the horizontal field and `unit_price` for the numeric field. Under **Filter source rows**, set `quantity` to **Greater than** `1` and build the chart.

The source has 1,284 rows. There are 1,149 matching rows, 1,125 finite pairs and 1,000 plotted pairs. Sampling is evenly spaced in source order and includes the first and last eligible pairs. Compare those counts on the page and in the exported PNG or SVG caption. **Chart data JSON** gives the dataset revision, settings, counts and the actual 1,000 plotted rows for checking without the image.

If the chart settings, language or dataset revision change, the old chart is marked as out of date. Build it again before exporting the image or data.

## Convert two order extracts into a split handoff

Import [`reconciliation_previous.csv`](../examples/reconciliation_previous.csv) and [`reconciliation_current.csv`](../examples/reconciliation_current.csv), locking `order_id` to text and `amount` to exact decimal. In **Format converter** select previous first and current second. Choose CSV, enable **Merge selected datasets by field name**, and map `order_id` to `order_number` for both inputs. Select `order_number`, `amount` and `status` for export and set **Rows per file** to `3`.

The preview reads back three files with 3, 3 and 2 rows. Confirm that the first file contains order IDs `00121`, `00122`, and `00123` with their leading zeros. After export, open the **Conversion receipt**. Its member names, row and field counts, byte counts and SHA-256 values describe the files actually written. Use **Download receipt JSON** if you need to share those checks alongside the ZIP.

The recipient can open **Workspace → Verify converted files** and select the ZIP and receipt, or run `datakit verify-conversion-export datakit-export.zip --receipt datakit-export.zip.receipt.json`. A single output file can also be verified and may be renamed. ZIP verification checks for missing, extra or changed members; each matching file is read to verify its rows and fields against the receipt. New receipts include field names and types within a 192 KiB schema budget; if a file has no recorded schema, only its field count is checked. Parquet types can be checked, while the types shown for other formats describe the data before export. Empty JSON and JSONL do not serialize their field names or count. The check does not authenticate the sender or establish business correctness. Obtain the receipt through a trusted channel.

After reopening DataKit, use **Workspace task history** to find the conversion by its input names and versions. A completed task retains its receipt JSON. If its temporary download expired, try **Recover converted file**: retained inputs are used to regenerate each file, which must match the original receipt. New XLSX receipts record the workbook's UTC creation time so that recovery can reuse it. Older receipts may require unchanged current inputs or may fail the exact check because their XLSX timestamps were not recorded. Different software or compression versions may also change the bytes; if recovery fails or the service stopped before the conversion completed, preview and export again.

To practice recovering from a failed preview, map `currency` to `amount` in one input. The preview reports duplicate output names and leaves both source datasets intact. Clear that mapping and preview again. If an input revision changes between preview and export, refresh the preview to use the new revision.

## 简体中文

加载内置零售订单样例，或导入 [`retail_orders.csv`](../examples/retail_orders.csv)。在**数据可视化**中选择散点图，横轴设为 `quantity`，数值字段设为 `unit_price`，筛选 `quantity > 1`。源数据有 1,284 行，筛选后 1,149 行，其中 1,125 对是有限数值。图表按源记录顺序等距取 1,000 对，包含首尾两对。页面、PNG 和 SVG 图注可以核对这些数字，**图表数据 JSON** 可查看数据集版本、筛选条件和实际绘制的 1,000 对数据。

更改图表设置、语言或数据集版本后，旧图会提示已过期；请重新生成，再导出图片或数据。

导入[上月订单](../examples/reconciliation_previous.csv)和[本月订单](../examples/reconciliation_current.csv)，把 `order_id` 锁为文本、`amount` 锁为精确小数。在**格式转换**中先选上月再选本月，选择 CSV，按字段名合并，两份表都把 `order_id` 映射为 `order_number`。导出字段选 `order_number`、`amount` 和 `status`，每个文件设为 3 行。

预览应回读 3 个文件，行数分别为 3、3、2。首份文件保留 `00121`、`00122` 和 `00123` 的前导零。导出后可在**转换回执**核对实际文件名、行数、字段数、字节数和 SHA-256，并将回执 JSON 与 ZIP 一并交给接收方。

接收方可在**工作区 → 核验转换文件**选择 ZIP 和回执，也可运行 `datakit verify-conversion-export datakit-export.zip --receipt datakit-export.zip.receipt.json`。单个输出文件也可核验，重命名不影响核验。ZIP 核验会检查文件是否缺失、多出或变更，并重新读取校验值一致的文件，核对行和字段。新回执在 192 KiB 的结构信息限额内记录字段名称及类型；未记录结构的文件只能核对字段数。Parquet 可核对字段类型，其他格式的类型来自导出前的记录。空 JSON 和 JSONL 不保存字段名称或数量。本核验不能证明发送方身份或业务内容正确。请通过可信渠道取得回执。

重新打开 DataKit 后，可在**工作区任务历史**按输入名称和版本查找这次转换。已完成任务仍可下载回执 JSON。临时下载过期后，可尝试**恢复转换文件**：系统使用保留的输入重新生成，并要求每个文件与原回执一致。新 XLSX 回执记录工作簿生成时的 UTC 时间，恢复时会沿用；旧回执可能要求当前输入未变，也可能因未记录时间而无法精确匹配。软件或压缩版本变化也可能改变文件字节；恢复失败或服务在转换完成前中断时，请重新预览并导出。

可把某一来源的 `currency` 临时映射为 `amount`，复现同一输入中输出字段重名。清除错误映射后重新预览即可。源数据更新后也需要用新版本重新预览。
