# File format compatibility

This guide applies to the DataKit checkout that contains it. For an installed release, use the guide from its matching tag. The package requires Python 3.11 or later. When output could change a value or representation, the converter previews the selected format and lists warnings. Use Parquet when preserving inferred column types is the priority.

| Format | Import | Export | Behavior and limits |
| --- | --- | --- | --- |
| CSV | Yes | Yes | The first row is the header. Encoding and delimiter detection are heuristics and can be overridden. Type inference can be disabled or individual CSV fields can be locked. In string columns, an unquoted empty field is read as null while a quoted empty field (`""`) is read as empty text. CSV has no universal convention for null tokens such as `NULL` or `NA`; these remain text unless the field is explicitly converted. |
| TSV | Yes | Yes | Same behavior as CSV with a tab delimiter by default. A one-character ASCII delimiter can be selected for export. |
| XLSX | Yes | Yes | Import selects one or more worksheets. Formula cells are read from cached values; DataKit does not recalculate formulas. Each worksheet reports formula cells and blank or missing cached values, and requires explicit acceptance before importing. Caches can be stale. Export writes a Data worksheet with strings stored as text. Excel supports at most 1,048,575 data rows, 16,384 columns and 32,767 characters per cell; split oversized row sets. Warnings identify values or names that may be shortened, removed, blanked or stored as text. |
| JSON | Yes | Yes | DataKit reads and writes row-oriented JSON arrays. Nested values are retained where supported by Polars. Decimal and binary exports use text representations; non-finite numbers become null. An empty dataset cannot carry its field schema in an empty JSON array. |
| JSON Lines | Yes | Yes | One object per line. Nested values are retained where supported. Decimal and binary exports use text representations; non-finite numbers become null. |
| Parquet | Yes | Yes | Preferred for preserving column types and nested values between DataKit operations. |
| SQLite | Yes, read-only | No | Import selects one ordinary table. DataKit opens the source read-only and does not execute user-supplied SQL against it. WAL-mode databases require a standalone snapshot first, because uploading only the main file can omit committed rows. |

XLSX error cells such as `#DIV/0!` and `#N/A` are reported separately from literal text with the same spelling. They are imported as text, or can become null under a type lock. Review and explicitly accept them for each affected worksheet; formula-cache acceptance is a separate decision.

## Import type locks

For CSV, TSV, JSON and JSONL conversion previews, non-UTF-8 output encodings are checked against all selected output text. The reported row number is relative to each output table after merging and before splitting.

Nanosecond datetimes and time values, including values nested in lists, arrays and objects, export as ISO text with nine fractional digits. Nanosecond durations use text with an `ns` suffix. JSON and JSONL retain nested structures; CSV, TSV and XLSX encode nested fields as JSON text. For XLSX, a top-level field containing sub-microsecond time values is exported as text instead of spreadsheet date/time cells. These representation changes are reported before export and require acceptance; Parquet retains native types.

CSV, TSV and XLSX fields can be locked to text, integer, number, exact decimal, boolean, date or datetime. Conversion failures become null and are reported with source row numbers and examples before import. Text locks preserve identifiers such as 00123. XLSX date and number display formatting is not retained as a spreadsheet style.

In the workbench, explicitly accept conversion failures before importing them as null. The acknowledgement applies to the current file or worksheet and parsing settings; changing those settings requires a fresh review. The local upload API requires `accept_invalid: true` when a locked value cannot be converted. This is separate from accepting Excel formula caches or error cells.

CSV and TSV locks are applied before automatic type inference. If inference prevents the first preview, turn off **Detect field types**, choose the affected field locks, and turn detection back on to infer the remaining fields. A value too large for a numeric lock is reported as an invalid conversion; use a text lock if its exact spelling must be retained.

Decimal locks use a shared scale and at most 38 digits. DataKit chooses the smallest scale that exactly represents the most values; values that cannot fit are reported and become null. Datetime locks accept ISO-style timestamps at microsecond precision. Offset-aware timestamps are converted to UTC; if a field mixes aware and timezone-free timestamps, the timezone-free values are reported and become null rather than being assigned a timezone. Fractions longer than six digits are reported instead of silently truncated.

Date locks accept ISO dates and timezone-free ISO timestamps; extracting a date from an offset-aware timestamp requires an explicit preprocessing choice. Number locks accept finite floating-point values; NaN, infinity and overflow are reported and become null.

Excel integer and fractional numeric cells can share a numeric field if every source value is exactly representable. A type lock reads these cells from their original parsed values. Other mixed source types in XLSX or SQLite and values that do not fit the inferred type are represented as text, with a warning in the workbench. SDK callers must supply a `warnings` list to accept and inspect this conversion. CLI callers must use `--allow-invalid` or the pipeline input option `allow_invalid`.

CSV and TSV imports also flag numeric fields when leading zeros are lost or high-precision/scientific notation changes the numeric value during float inference. The warning includes a count and sample records; lock identifiers to text or use exact decimal where appropriate. Inferred numeric or datetime fields require an additional text read for these checks.

Before importing inferred numeric or JSON values that change, the workbench requires explicit acceptance for the current file and parsing settings. It shows the total affected fields and values even if their details are on another field page. Changing settings requires a new confirmation. The local upload API uses `accept_representation_change: true`; the workspace records the acceptance in import provenance. CLI callers use `--allow-invalid` for these warnings.

For new workbench imports, the import history records the accepted finding categories, affected field names and counts, without retaining sample cell values. The summary is limited to 100 entries and 16 KiB of entry metadata; omitted entries are counted. Earlier imports may record acceptance without field details. To inspect original values, return to the original file and recorded import settings.

When automatic datetime inference encounters fractions longer than six digits, DataKit keeps that whole field as text and reports the choice instead of truncating precision. Inferred timestamps with nonzero UTC offsets are normalized to UTC and reported; lock the field to text to preserve the original offset spelling.

CSV/TSV diagnostic `row` values are record ordinals including the header. Where a second parser confirms the record alignment, examples also include `line_start` and `line_end` physical line numbers, including multiline quoted records. If alignment cannot be confirmed, the interface labels the ordinal as a record rather than a physical line. XLSX diagnostics use worksheet row numbers.

Empty or duplicate CSV/TSV/XLSX field names are made usable and unique. The import preview reports source-to-output name changes. SDK and CLI callers must explicitly accept these warnings; field type locks refer to the resulting output names.

JSON input is an array of objects; JSONL is one object per nonempty line. Records up to 16 million characters are checked individually against inferred output, including nested values, using exact decimal parsing. Changes are reported; duplicate object keys are rejected. The comparison reads the source incrementally, although the import engine still loads the resulting table into memory. Select affected fields as JSON text to preserve numeric precision and nested values: values become JSON literals, so strings include quotes, JSON null becomes `null` text, and a missing field remains null. Whitespace and numeric spelling may change. Selected fields are converted before type inference, using a temporary file; other fields must still be readable by Polars and sufficient temporary disk space is required. If preview fails, enter an exact field name to preserve it and retry.

XLSX import allows at most 10,000 archive entries, 1 GiB total expanded size, 512 MiB per entry and 5 million cells per sheet, counting the rectangular area read from sparse sheets. Encrypted workbooks and XML with DTD or entity declarations are rejected. Split oversized workbooks before importing; these limits do not guarantee that every file within them fits available memory.

## Output fields and merging

Search and page through source field mappings, export field choices, and wide read-back previews in the format converter. With merged output, you can select any mapped field. Rows from a source without that field keep a null value in the output. Separate outputs with an explicit field selection use fields common to all mapped sources. An empty selection exports all fields.

Preview and export read the selected fields from the pinned dataset revisions before merging. The workbench checks the cumulative decoded input and the merged frame against the 512 MiB processing limit. Type-coercion warnings cover the fields used in the output.

Comparison keys require matching types, except that decimal precision and scale may differ. Decimal key values match exactly; numeric tolerance does not apply to keys. Nulls, blank strings, and non-finite numbers cannot identify rows, including within nested list or struct keys. The workbench reports the nested path, with zero-based array indexes. For a duplicate key, it links to both the first record and the duplicate. Comparison previews and report exports check both source snapshots against a combined 512 MiB processing limit. Preview calculation checks cancellation and its 120-second time limit at safe boundaries.

An older comparison receipt can still verify a previously saved file by its checksum. If its nested keys contained values now rejected, reproduction needs the recorded older engine; review those identifiers before making a new comparison.

## Spreadsheet formula safety

The optional CSV/TSV spreadsheet-safe mode checks output headers and text cells after binary, duration and nested values have been converted to their output representation. Formula-like text is prefixed with an apostrophe and reported before export. If protected header names would collide, rename the fields before exporting.

CSV/TSV exports preserve literal text by default. Optional spreadsheet-safe export prefixes formula-like text cells with an apostrophe. This changes the exported value, so preview the affected fields and count before accepting it. XLSX exports write strings as text cells.

SQL CSV downloads distinguish null (unquoted empty field) from an empty string (quoted empty field). Non-finite numbers and binary values are represented as text, with binary encoded as Base64. Optional spreadsheet formula protection prefixes formula-like text and field names with an apostrophe, changing the exported text.

SQL preview tables and preview CSV retain the server's floating-point text, including a negative zero and an integral value's decimal point. Both SQL CSV paths write booleans as `true` or `false`. Full export executes the query again, so non-deterministic queries or an unspecified order can still produce different results.

DuckDB can reduce nanosecond durations and timezone-aware nanosecond timestamps to microsecond precision before SQL calculations and comparisons. For example, a duration of 1 ns may compare equal to zero. DataKit therefore blocks SQL preview and full export by default when a referenced dataset contains either type, including nested fields. This conservative check covers the whole referenced dataset, even fields not selected by the query. The workbench's **SQL precision options** allows explicitly accepting the risk for the current query; changing the SQL or a source revision requires a fresh confirmation. The local API and SDK use `allow_submicrosecond_loss: true` or `allow_submicrosecond_loss=True`. Approval does not restore lost precision. SQL-created literals and computations also follow DuckDB's own precision rules; the input-schema guard cannot identify every such expression. Direct SQL interval results are not currently representable as DataKit datasets; casting to text can make them displayable but cannot recover precision already lost.

Alternatively, choose **Exclude precision-risk fields from SQL inputs**. DataKit removes each affected top-level field from the SQL input schema before the query executes; an unsafe nested field removes its entire top-level container. Those fields cannot be selected or used in filters, and `SELECT *` omits them. The preview identifies excluded fields, and the same exclusion is used when saving the preview or rerunning the query for full CSV export. A saved SQL result's history records input identities and revisions, exclusions, the precision option and a query-text SHA-256; it does not store the SQL text or make the result reproducible by itself. The CSV has no exclusion notice, so include that context when handing it over. If no fields remain, use another input or explicitly accept the risk. API callers use `exclude_submicrosecond_fields: true`; Python callers use `exclude_submicrosecond_fields=True`. Exclusion and accepting loss are mutually exclusive.

## 简体中文

本页适用于包含此文档的 DataKit 源码版本。若已安装发行版，请查阅对应标签下的指南。软件要求 Python 3.11 或更高版本。若导出可能改变值或表示方式，转换器会按目标格式预览并列出警告。需要尽量保留推断字段类型时，优先选择 Parquet。

| 格式 | 导入 | 导出 | 行为与限制 |
| --- | --- | --- | --- |
| CSV | 支持 | 支持 | 第一行作为表头。编码与分隔符自动识别属于启发式检测，可手动覆盖。可关闭类型识别或逐字段锁定类型。在文本字段中，未加引号的空字段读取为空值，带引号的空字段（`""`）读取为空字符串。CSV 没有统一的空值标记约定；`NULL`、`NA` 等默认仍作为文本。 |
| TSV | 支持 | 支持 | 与 CSV 相同，默认使用制表符。导出时可选择一个 ASCII 字符作为分隔符。 |
| XLSX | 支持 | 支持 | 导入时可选择多个工作表。公式读取缓存值，DataKit 不会重算公式。每个工作表都会提示公式及缓存为空或缺失的数量，导入前须明确接受；已有缓存也可能过期。导出会创建名为 Data 的工作表，字符串以文本单元格写入。Excel 每张表最多 1,048,575 条数据行、16,384 列、每格 32,767 字符；超大行数可拆分。预览会提示可能被截短、删除、置空或改存为文本的内容。 |
| JSON | 支持 | 支持 | 读取和写入以记录数组表示的数据。Polars 支持的嵌套值会保留。Decimal 和二进制导出为文本表示；非有限数字写为 null。空数组无法保留字段 schema。 |
| JSON Lines | 支持 | 支持 | 每行一个 JSON 对象。Polars 支持的嵌套值会保留。Decimal 和二进制导出为文本表示；非有限数字写为 null。 |
| Parquet | 支持 | 支持 | 推荐用于保留字段类型和嵌套值。 |
| SQLite | 支持，只读 | 不支持 | 选择普通数据表导入。DataKit 以只读方式打开来源，不执行用户提供的 SQL。WAL 模式需先生成独立快照，因为单独上传主文件可能遗漏已提交的记录。 |

XLSX 错误单元格（如 `#DIV/0!` 和 `#N/A`）与同样拼写的普通文本分开提示。错误值作为文本导入，或在类型锁定后变为空值。每个受影响工作表都须核对并单独接受错误单元格；这与接受公式缓存是两个独立决定。

### 导入字段类型锁定

转换预览会检查 CSV、TSV、JSON 和 JSONL 输出中所选的全部文本能否使用指定的非 UTF-8 编码。提示的行号对应合并后、拆分前的各输出表。

纳秒日期时间和时间值（包括列表、数组和对象中的值）导出时使用保留九位小数秒的 ISO 文本，纳秒时长使用带 `ns` 后缀的文本。JSON、JSONL 保留嵌套结构；CSV、TSV 和 XLSX 将嵌套字段保存为 JSON 文本。XLSX 中含微秒以下精度的顶层时间字段改为文本单元格。这些表示变化会在导出前提示并要求确认；Parquet 保留原生类型。

CSV、TSV 和 XLSX 字段可锁定为文本、整数、数值、精确小数、布尔、日期或日期时间。转换失败值按空值导入，并在导入前显示原文件行号和示例。文本锁定可保留 00123 这样的编号。XLSX 的日期和数字显示样式不会保留。

工作台要求在导入前明确接受转换失败值变为空值。确认仅适用于当前文件或工作表及解析设置；更改设置后需要重新核对。本地上传接口遇到锁定字段转换失败时需要 `accept_invalid: true`。这与接受 Excel 公式缓存或错误单元格是独立决定。

CSV 和 TSV 会在自动推断类型前应用字段锁定。如果自动推断导致首次预览失败，可关闭**识别字段类型**，为受影响的字段选择类型，再重新开启识别以推断其余字段。超出数值类型范围的值会作为转换失败提示；需要保留原始写法时可锁定为文本。

精确小数使用统一小数位数，最多 38 位。系统选择能精确保留最多数值的最小小数位数，无法容纳的值会报告并转为空值。日期时间锁定接受微秒精度的 ISO 格式时间：带时区值转换为 UTC；若同一字段混有带时区和无时区时间，无时区值会报告并转为空值，不会擅自指定时区。超过六位小数秒的值会报告，不会静默截断。

日期锁定接受 ISO 日期和无时区 ISO 时间；带时区时间需要先明确处理，再提取日期。数值锁定只接受有限浮点数，NaN、无穷大和溢出值会报告并转为空值。

Excel 的整数和带小数的数字单元格可以共用一个数值字段，前提是推断类型能精确表示全部源值。字段锁定使用原始解析值。XLSX 或 SQLite 中其他混合类型及推断类型无法精确表示的值会先转为文本，工作台在导入前提示。SDK 调用者需要提供 `warnings` 列表才能接受并检查此转换。CLI 需使用 `--allow-invalid` 或流水线输入选项 `allow_invalid`。

CSV 和 TSV 的数值推断若去掉前导零，或将高精度数值、科学记数法转为浮点数时改变数值，也会显示数量和样例；编号可锁定为文本，适用时数值可锁定为精确小数。为执行这些检查，推断出数值或日期时间字段时会额外按文本读取一次。

推断数值或 JSON 导致来源值发生变化时，工作台要求针对当前文件及解析设置明确接受，才允许导入。即使详情位于其他字段页，也会显示受影响的字段和值的总数。更改设置后需要重新确认。本地上传 API 使用 `accept_representation_change: true`，工作区在导入来源中记录该确认。CLI 使用 `--allow-invalid` 接受此类警告。

新的工作台导入会在导入历史中记录已接受的异常类别、字段名称和数量，不保留样例单元格值。摘要最多记录 100 项、16 KiB 条目元数据，并标明省略数量。较早导入可能只记录确认状态而没有字段明细；需要检查原值时，请返回原文件并使用记录的解析设置。

自动识别日期时间时，若小数秒超过六位，整个字段会保留为文本并提示，避免精度被截断。自动识别到非零时区偏移时，会转换为 UTC 并提示；如需保留原偏移写法，可将字段锁定为文本。

CSV/TSV 诊断中的 `row` 是包含表头的记录序号。第二解析器确认记录对齐后，样例还会给出 `line_start` 和 `line_end` 物理行号，包括跨行引号字段；无法确认时，界面会标为记录序号。XLSX 诊断使用工作表行号。

CSV/TSV/XLSX 中的空表头或重复表头会转换为可用且唯一的字段名，导入预览会列出原名称与输出名称的对应关系。SDK 和 CLI 调用者需要明确接受这些提示；类型锁定使用转换后的字段名。

JSON 输入为对象数组，JSONL 每个非空行是一个对象。每条不超过 1600 万字符的记录会使用精确小数解析，逐条对照推断前后的值和嵌套结构；变化会提示，重复对象键会被拒绝。比对过程增量读取来源，但导入引擎仍会将结果表加载到内存。可将受影响字段选为 JSON 文本以保留数值精度和嵌套值：字符串包含 JSON 引号，JSON null 转为文本 `null`，缺失字段仍为空值。空格和数字写法可能改变。所选字段会在类型推断前转换，并使用临时文件；其他字段仍须能由 Polars 读取，且需要足够的临时磁盘空间。预览失败时，可输入准确字段名进行保留并重试。

XLSX 导入最多允许 10,000 个压缩包条目、解压后合计 1 GiB、单个条目 512 MiB，以及每张表 500 万个单元格；稀疏表按实际读取的矩形区域计数。加密工作簿及含 DTD 或实体声明的 XML 会被拒绝。超限时请先拆分工作簿；在限额内也不保证一定适合所有设备的可用内存。

### 输出字段与合并

格式转换器的源字段映射、导出字段和宽表回读预览支持搜索及翻页。合并导出可选择任意映射后的字段，来源缺少该字段的记录会保留，对应的值为空。分开导出时，显式选择的字段须存在于各份映射后的来源中。未选择字段时导出全部字段。

预览与导出会在合并前从绑定的数据集版本读取所选字段。工作台按 512 MiB 上限检查已解码输入的累计大小和合并结果的估算大小。类型转换提示覆盖实际输出字段。

两个数据集的对比键字段须采用相同类型。空值、空字符串、纯空白文本和非有限数值无法用于标识行，嵌套列表或结构键中的这些值也不允许。工作台会显示嵌套路径，数组序号从 0 开始。出现重复键时，工作台提供首条记录和重复记录的定位入口。对比预览及报告导出合计按 512 MiB 检查两个源快照。预览会在安全边界检查取消请求和 120 秒超时。

旧对比回执仍可通过校验值核验已保存的文件。若其嵌套键包含现在不再接受的值，需要使用回执记录的旧引擎复算；重新对比前请先核对这些标识。

### 表格公式安全

CSV/TSV 默认保留文本字面值。可选的表格软件安全导出会检查表头，以及二进制、时长和嵌套值转换后的实际输出文本；类似公式的文本会加前置单引号，这会改变输出值。确认前请查看预览中的字段和数量；若处理后字段名冲突，需先重命名。XLSX 会将字符串写为文本单元格。

SQL CSV 下载区分空值（未加引号的空字段）和空字符串（带引号的空字段）。非有限数值和二进制值以文本表示，二进制使用 Base64。可选表格公式保护会在类似公式的文本及字段名前添加单引号，并因此改变输出文本。

SQL 预览表和预览 CSV 保留服务端生成的浮点文本，包括负零和整数值的小数点；两种 SQL CSV 导出均将布尔值写为 `true` 或 `false`。完整导出会重新执行查询，因此非确定性查询或未指定顺序的结果仍可能不同。

DuckDB 在 SQL 计算和比较前可能把纳秒时长、带时区的纳秒时间降到微秒精度。例如 1 纳秒时长可能被判断为零。因此，引用的数据集包含上述类型（包括嵌套字段）时，DataKit 默认阻止 SQL 预览和完整导出。此检查保守地覆盖整个引用数据集，即使 SQL 未使用这些字段也会提示。在工作台的 **SQL 精度选项**中可针对当前查询明确接受风险；SQL 或来源版本变化后需重新确认。本地 API 使用 `allow_submicrosecond_loss: true`，Python SDK 使用 `allow_submicrosecond_loss=True`。确认不会恢复已丢失的精度。SQL 自行创建的字面值和计算也遵循 DuckDB 自身的精度规则，输入结构检查无法识别所有此类表达式。SQL 时长结果目前无法直接表示为 DataKit 数据集；转为文本后可显示，但无法找回之前丢失的精度。

也可选择**从 SQL 输入中排除有精度风险的字段**。DataKit 在查询前从 SQL 输入结构中移除受影响的顶层字段；嵌套字段有风险时排除整个顶层字段。这些字段不能被选择或用于筛选，`SELECT *` 也不会包含它们。预览列出被排除的字段；保存预览或重新执行完整 CSV 导出时沿用相同排除设置。保存的 SQL 结果历史会记录输入身份和版本、排除项、精度选项及查询文本的 SHA-256；它不保存 SQL 文本，也不能单独用于复现结果。CSV 本身没有排除提示，交接时请一并说明。若排除后没有字段，请换用其他输入或明确接受风险。API 使用 `exclude_submicrosecond_fields: true`，Python 使用 `exclude_submicrosecond_fields=True`。排除字段与接受精度损失不能同时选择。
