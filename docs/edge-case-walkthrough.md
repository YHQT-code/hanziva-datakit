# Import boundary example

Use [`examples/import_edge_cases.csv`](../examples/import_edge_cases.csv) to inspect import behavior without customer data.

In **Import data**, lock `order_id` and `description` to text, `amount` to exact decimal, `is_active` to boolean, and `event_date` to date. Select **Compare source and parsed values** and review the type-conversion warnings before importing. The comparison shows physical lines or worksheet rows when available, and falls back to record numbers when source lines cannot be matched.

Expected result:

- Seven records are previewed. `order_id` remains text, including `00123` through `00129`.
- In `description`, the unquoted empty field on file row 3 is null; the quoted empty field `""` on row 5 is an empty string. The literal `NULL` on row 6 stays text.
- The large decimal `99999999999999999999.99` is retained as an exact decimal.
- One value each fails conversion in `amount` and `event_date`, both on file row 4. One value fails in `is_active` on file row 5. The preview shows the original values and row numbers; importing converts those invalid values to null.
- Commas and doubled quotes inside quoted text remain part of their cell values.

### Run the same pipeline in the workbench and CLI

With the imported dataset selected, open **Pipelines** and use **Load JSON** to load [`examples/import_edge_cases.pipeline.json`](../examples/import_edge_cases.pipeline.json). Choose **Parquet** under **Output format**, preview the pipeline, apply it, and select **Export data**. The pipeline supplies two synthetic corrections for order `00125`. Undo shows the imported version again.

From the repository root, the CLI reads the same CSV and field settings. The fixture's template accepts its known conversion failures and reports them. Choose a new output file for the second command.

```sh
datakit run examples/import_edge_cases.pipeline.json --preview
datakit run examples/import_edge_cases.pipeline.json --output ./import-edge-cases.cleaned.parquet
```

Both previews show seven rows and a score of 98.37 against the minimum of 90. Order `00125` has amount `0.25` and date `2026-11-03`. In the resulting Parquet file, order `00126` still has the exact amount `99999999999999999999.99` and an empty description. Order `00124` still has a null description. The original CSV remains available for another import.

For delivery with a verification manifest, use `datakit run examples/import_edge_cases.pipeline.json --delivery orders-delivery.zip`, or choose **Download delivery ZIP** after applying the pipeline. The ZIP contains the data file and `manifest.json` with row counts, input identity, template and quality-rule digests, and the SHA-256 of the data file.

## 简体中文

可用 [`examples/import_edge_cases.csv`](../examples/import_edge_cases.csv) 查看导入边界行为；文件不含客户数据。

在**导入数据**中，将 `order_id` 和 `description` 锁定为文本，`amount` 锁定为精确小数，`is_active` 锁定为布尔值，`event_date` 锁定为日期。勾选**并列核对源值与解析值**，导入前检查类型转换警告。能对齐源文件时表格显示文件行或工作表行，其他情况显示记录序号。

预期结果：

- 预览 7 条记录；`order_id` 保留为文本，`00123` 至 `00129` 的前导零不变。
- `description` 的第 3 行（文件行号）未加引号的空字段为空值；第 5 行的带引号空字段 `""` 是空字符串；第 6 行字面值 `NULL` 保留为文本。
- 大数值 `99999999999999999999.99` 按精确小数保留。
- `amount` 和 `event_date` 各有 1 个转换失败值，位于文件第 4 行；`is_active` 有 1 个失败值，位于文件第 5 行。预览会显示原值和行号；导入时这些无效值转为空值。
- 带引号文本中的逗号和双写引号会保留在单元格中。

### 在工作台和命令行运行同一模板

选中已导入的数据集，打开**处理流水线**，用**载入 JSON**载入 [`examples/import_edge_cases.pipeline.json`](../examples/import_edge_cases.pipeline.json)。将**输出格式**选为 **Parquet**，预览、应用流水线，再选择**导出数据**。模板给合成订单 `00125` 补上两个示例值。可用撤销回到导入后的版本。

在项目根目录运行下面的命令。CLI 会读取同一份 CSV 和字段设置，并报告模板已接受的转换失败。第二条命令需指定一个新文件。

```sh
datakit run examples/import_edge_cases.pipeline.json --preview
datakit run examples/import_edge_cases.pipeline.json --output ./import-edge-cases.cleaned.parquet
```

两边预览均为 7 行，质量分 98.37，通过 90 分门槛。订单 `00125` 的金额变为 `0.25`，日期为 `2026-11-03`。导出的 Parquet 中，订单 `00126` 仍保留精确金额 `99999999999999999999.99` 和空字符串描述，`00124` 的描述仍为空值。原始 CSV 可用于再次导入。

需要交付清单时，可运行 `datakit run examples/import_edge_cases.pipeline.json --delivery orders-delivery.zip`，也可应用流水线后选择**下载交付 ZIP**。ZIP 同时包含输出文件和 `manifest.json`，列明行数、输入标识、模板与质量规则摘要及输出文件 SHA-256。
