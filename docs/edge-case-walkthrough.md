# Import boundary example

Use [`examples/import_edge_cases.csv`](../examples/import_edge_cases.csv) to inspect import behavior without customer data.

For the commands below, use the [CSV](../examples/import_edge_cases.csv) and [pipeline JSON](../examples/import_edge_cases.pipeline.json) from the same checkout or release tag as this guide. Put both files in one folder and open a terminal there. Save `quality.json` in that folder too, or use its full path with `--rules`. The new template requires an engine that supports `edit_by_key`. With v0.3.4, use [the tagged walkthrough](https://github.com/YHQT-code/hanziva-datakit/blob/v0.3.4/docs/edge-case-walkthrough.md) and keep the sample rows in their original order.

In **Import data**, lock `order_id` and `description` to text, `amount` to exact decimal, `is_active` to boolean, and `event_date` to date. Select **Compare source and parsed values** and review the type-conversion warnings before importing. The comparison shows physical lines or worksheet rows when available, and falls back to record numbers when source lines cannot be matched.

Expected result:

- Seven records are previewed. `order_id` remains text, including `00123` through `00129`.
- In `description`, the unquoted empty field on file row 3 is null; the quoted empty field `""` on row 5 is an empty string. The literal `NULL` on row 6 stays text.
- The large decimal `99999999999999999999.99` is retained as an exact decimal.
- One value each fails conversion in `amount` and `event_date`, both on file row 4. One value fails in `is_active` on file row 5. The preview shows the original values and row numbers; importing converts those invalid values to null.
- Commas and doubled quotes inside quoted text remain part of their cell values.

### Reproduce the quality findings before repair

Open **Data quality**, load `import_edge_cases.pipeline.json` with **Load rules JSON**, and save the rules as a named set if you want a version recorded with the scan. Scan the imported dataset before applying the pipeline. The score is **96.19**. The `event_date` required rule fails for one of the 21 business-rule observations. In **Detected issues**, select the required-rule issue for `event_date` and open the offending row. The record has `order_id` `00125`.

Download the quality report as `quality.json`. With the original CSV and that report, another person can reproduce the checks and locate the record on physical line 4:

```sh
datakit validate import_edge_cases.csv --rules quality.json --reproduce-report --issue 5
```

The command checks the original file's SHA-256, applies the recorded import options and verifies that the score, dimensions, check counts and issues agree. Alternatively, in the workbench load the report with **Load rules JSON** and scan an imported dataset. The report view compares the score, dimensions, check counts and issues, and separately compares the recorded source hash and import settings. The scan comparison does not re-read the original file. To verify its bytes in the workbench, choose **Verify original file** and select the original; the local service computes SHA-256 and compares it with the report without importing the file. The file is limited to 256 MiB. After verification, select an issue and **Show offending rows**, then choose **Locate original rows** to find CSV/TSV file lines or Excel worksheet rows. DataKit rechecks the file hash, parses it using the recorded settings and requires the complete result to match the current import snapshot before reporting locations. If locations cannot be aligned reliably, none are claimed. **Download this page with locations** saves the displayed evidence page, source SHA-256, locations, unlocated row numbers, rules and scan details as JSON. It is page-scoped; use the separate JSONL export for all issue rows. The recipient can run `datakit validate import_edge_cases.csv --rules evidence.json --verify-evidence` with the original file and the downloaded evidence page. The command rechecks the source hash, import settings, report checks, page rows and source locations. To verify in the workbench, load the evidence JSON with **Load rules JSON**, scan the matching imported dataset, verify the original file, then choose **Verify evidence page**. A match opens the corresponding evidence rows and locations. Both methods check internal consistency, not the author's identity. A temporary local copy is removed after processing. The CLI command also verifies the file and can locate source lines. The receiver sees record 3 with `event_date` null and the physical line span for `not-a-date`. The workbench can also load the report's rules and weights with **Load rules JSON** for another scan. For derived revisions, use the corresponding exported data and the report's rules. Exact reproduction from an original file checks reports made on the imported snapshot, including a snapshot reached via Undo.

### Run the same pipeline in the workbench and CLI

On an empty workbench, select **Start seven-order exercise**. Review the import preview and import the file. Select **Continue exercise**, then **Preview pipeline**. The preview lists the two fields to change for `00125`, with the current and proposed values. Apply the pipeline and select **Download delivery ZIP**. In the same browser, continuing the exercise can recover the pending or last completed task across tabs when browser storage is available; the task itself remains in the workspace. A historical delivery requires its original snapshot to remain available. To use a separate dataset, open **Pipelines**, load this checkout's template with **Load JSON**, and select **Parquet** for a standalone export. Undo shows the imported version again.

From the folder containing both example files, the CLI reads the same CSV and field settings. The fixture's template accepts its known conversion failures and reports them. Choose a new output file for the second command.

```sh
datakit run import_edge_cases.pipeline.json --preview
datakit run import_edge_cases.pipeline.json --output ./import-edge-cases.cleaned.parquet
```

Both previews show seven rows and a score of 98.37 against the minimum of 90. Order `00125` has amount `0.25` and date `2026-11-03`. In the resulting Parquet file, order `00126` still has the exact amount `99999999999999999999.99` and an empty description. Order `00124` still has a null description. The original CSV remains available for another import.

Swapping the records for `00125` and `00126` keeps the same corrections. A missing or duplicate target, or a change to either expected parsed value, stops the pipeline before it saves a result. Use Undo or re-import the sample before applying the template again.

In **Data browser**, select the corrected amount or date of order `00125`. In **Field review**, choose **View previous snapshot value** to see the parsed null alongside the corrected value without undoing the work. Expand **Compare original file** and select the original CSV to see the original value, imported value, and file line. DataKit checks its SHA-256 and confirms row alignment before displaying the result. Excel source values use cached worksheet values. Source and snapshot review support operations that preserve row and field identity. Operations such as deduplication and joins require a comparison by key.

For delivery with a verification manifest, use `datakit run import_edge_cases.pipeline.json --delivery orders-delivery.zip`, or choose **Download delivery ZIP** after applying the pipeline. The ZIP contains the data file and `manifest.json` with row counts, input identity, template and quality-rule digests, and the SHA-256 of the data file.

New workbench deliveries also include available root-import identity and accepted import-finding summaries for each direct input. A `root_import_only` scope means the input has been modified since import: the root does not describe every prior transformation or joined source. `unavailable` means no root metadata was recorded. New CLI deliveries include the supported accepted import findings observed while reading each input. Summaries contain field names and counts, not example values; older deliveries and imports may not have them. Review the manifest before sharing, since file and field names can be sensitive.

The recipient can open **Verify delivery ZIP** from the result or workspace menu, or run `datakit verify-delivery orders-delivery.zip`. Verify that the Parquet result reports seven rows and that its saved field types and SHA-256 match the manifest. If the sender provided an output SHA-256 separately, enter it in the dialog or use `--expected-output-sha256`. The source identifiers, accepted findings and rule digests in the manifest describe the run; delivery verification does not independently verify the original inputs, acceptance decisions or sender identity.

## 简体中文

可用 [`examples/import_edge_cases.csv`](../examples/import_edge_cases.csv) 查看导入边界行为；文件不含客户数据。

运行下面的命令前，请使用本指南所在源码版本或发行标签对应的[订单 CSV](../examples/import_edge_cases.csv) 和[流水线 JSON](../examples/import_edge_cases.pipeline.json)。将两个文件放在同一文件夹，并在其中打开终端。质量报告 `quality.json` 也放在该文件夹，或在 `--rules` 后填写报告的完整路径。新模板需要支持 `edit_by_key` 的引擎。使用 v0.3.4 时，请按[该版本的教程](https://github.com/YHQT-code/hanziva-datakit/blob/v0.3.4/docs/edge-case-walkthrough.md)操作，保持示例的原始行顺序。

在**导入数据**中，将 `order_id` 和 `description` 锁定为文本，`amount` 锁定为精确小数，`is_active` 锁定为布尔值，`event_date` 锁定为日期。勾选**并列核对源值与解析值**，导入前检查类型转换警告。能对齐源文件时表格显示文件行或工作表行，其他情况显示记录序号。

预期结果：

- 预览 7 条记录；`order_id` 保留为文本，`00123` 至 `00129` 的前导零不变。
- `description` 的第 3 行（文件行号）未加引号的空字段为空值；第 5 行的带引号空字段 `""` 是空字符串；第 6 行字面值 `NULL` 保留为文本。
- 大数值 `99999999999999999999.99` 按精确小数保留。
- `amount` 和 `event_date` 各有 1 个转换失败值，位于文件第 4 行；`is_active` 有 1 个失败值，位于文件第 5 行。预览会显示原值和行号；导入时这些无效值转为空值。
- 带引号文本中的逗号和双写引号会保留在单元格中。

### 在修复前复核质量异常

打开**质量检测**，用**载入规则 JSON**载入 `import_edge_cases.pipeline.json`。如需记录规则组版本，先将规则命名并保存。对刚导入的数据集扫描，得分应为 **96.19**。`event_date` 必填规则对应 1 次失败，业务规则合计检查 21 次。选择 `event_date` 的必填异常并查看问题行，订单号为 `00125`。

将质量报告下载为 `quality.json`。接收方可以用原始 CSV 与该报告核算，并定位到文件第 4 行：

```sh
datakit validate import_edge_cases.csv --rules quality.json --reproduce-report --issue 5
```

命令会核对原始文件的 SHA-256，使用记录的导入设置重算分数、各维度、检查次数和异常。也可以在工作台用**载入规则 JSON**载入报告，对导入的数据集重新扫描：报告会对照分数、各维度、检查次数和异常，并单独对比记录的来源哈希与导入设置。扫描结果对照不会重新读取原始文件。如需在工作台核验文件内容，可点**核验原文件**并选择原文件，本地服务会计算 SHA-256 与报告比较，不会将文件导入工作区，文件上限为 256 MiB。核验后选择异常并**查看问题行**，再点**定位原文件行**，可查看 CSV/TSV 文件行或 Excel 工作表行。DataKit 会再次核验哈希、按记录设置解析，并要求完整解析结果与当前导入快照一致后才给出位置；无法可靠对齐时不会猜测。**下载本页及来源位置**会将当前页异常数据、来源 SHA-256、已定位位置、未定位行号、规则与扫描信息保存为 JSON；它只覆盖当前页，全部异常记录请单独下载 JSONL。接收方可使用原文件及下载的证据页运行 `datakit validate import_edge_cases.csv --rules evidence.json --verify-evidence`，重新核对来源哈希、导入设置、报告检查、本页记录和来源位置。也可在工作台用**载入规则 JSON**载入证据页，对匹配的导入数据扫描、核验原文件，再点**复核证据页**；一致时会打开对应异常记录和来源位置。两种方式均验证内容一致性，不验证作者身份。处理后会删除临时本地副本。上述 CLI 命令也能核验文件并定位来源行。证据给出第 3 条数据记录、空值 `event_date` 以及源文件中 `not-a-date` 所在的第 4 行。工作台也可以直接载入报告中的规则和权重再扫描。派生版本请使用对应的导出数据与报告规则核对。原文件的精确复算适用于导入快照，也包括撤销回到的导入快照。

### 在工作台和命令行运行同一模板

在空工作区选择**开始七行订单演练**，核对导入预览并导入。点击**继续演练**，再点**预览流水线**。预览列出订单 `00125` 的两个字段及改动前后的值。应用后点击**下载交付 ZIP**。在同一浏览器中，浏览器存储可用时，跨标签页继续演练可找回正在运行或最近完成的任务；任务本身仍保存在工作区。找回历史交付需要其原始快照仍被保留。若要对已导入的数据单独运行，在**处理流水线**里用**载入 JSON**选择同版本模板，将**输出格式**选为 **Parquet** 即可单独导出。可用撤销回到导入后的版本。

在存放两个示例文件的文件夹中运行下面的命令。CLI 会读取同一份 CSV 和字段设置，并报告模板已接受的转换失败。第二条命令需指定一个新文件。

```sh
datakit run import_edge_cases.pipeline.json --preview
datakit run import_edge_cases.pipeline.json --output ./import-edge-cases.cleaned.parquet
```

两边预览均为 7 行，质量分 98.37，通过 90 分门槛。订单 `00125` 的金额变为 `0.25`，日期为 `2026-11-03`。导出的 Parquet 中，订单 `00126` 仍保留精确金额 `99999999999999999999.99` 和空字符串描述，`00124` 的描述仍为空值。原始 CSV 可用于再次导入。

交换 `00125` 和 `00126` 的位置，修正结果保持一致。目标不存在、重复或任一预期解析值已改变时，流水线会在保存前停止。要再次应用，请先撤销上一轮修订，或重新导入示例。

在**数据浏览**中选中订单 `00125` 修正后的金额或日期，再在**字段核对**中点**查看上个快照的值**，可并列查看解析后的空值和修正值，无需撤销。展开**核对原文件**并选择原始 CSV，可查看原值、导入后的值和文件行号。DataKit 会先核对 SHA-256 和行位置。Excel 显示工作表缓存值。原文件和快照核对适用于保留行和字段对应关系的编辑和部分清洗操作。去重和关联前后的记录请按键比较。

需要交付清单时，可运行 `datakit run import_edge_cases.pipeline.json --delivery orders-delivery.zip`，也可应用流水线后选择**下载交付 ZIP**。ZIP 同时包含输出文件和 `manifest.json`，列明行数、输入标识、模板与质量规则摘要及输出文件 SHA-256。

新的工作台交付还会为每个直接输入记录可取得的根导入标识及已接受的导入异常摘要。`root_import_only` 表示该输入在导入后经过修改；根导入信息不包含此前全部转换或关联来源。`unavailable` 表示没有记录根导入信息。新的 CLI 交付会记录读取每个输入时观察到并接受的受支持导入异常。摘要包含字段名和数量，不含样例值；旧交付或旧导入可能没有这些信息。分享前请检查清单，因为文件名和字段名也可能敏感。

接收方可在流水线结果或工作区菜单打开**核验交付 ZIP**，或者运行 `datakit verify-delivery orders-delivery.zip`。确认 Parquet 结果有 7 行、文件内的字段类型和 SHA-256 均与清单一致。如果发送方另外提供了输出 SHA-256，可以在工作台输入该值，或使用 `--expected-output-sha256`。清单中的输入标识、已接受异常和规则摘要描述运行记录；交付核验不会独立核实原始输入、接受决定或发送者身份。
