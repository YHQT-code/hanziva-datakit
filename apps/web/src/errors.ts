import type { Lang } from './client'

const known: Record<string, string> = {
  'A workspace backup is already being prepared or downloaded. Try again shortly.': '已有工作区备份正在准备或下载，请稍后再试。',
  'A workspace backup is already being verified. Try again shortly.': '已有工作区备份正在核验，请稍后再试。',
  'An expected backup SHA-256 must contain 64 hexadecimal characters.': '预期备份 SHA-256 须为 64 位十六进制字符。',
  'The backup SHA-256 does not match the expected checksum.': '备份 SHA-256 与预期校验值不一致。',
  'The restored workspace catalog is corrupt or incomplete.': '备份中的工作区目录已损坏或不完整。',
  'Workspace backup exceeds the restore size or file-count limit.': '工作区备份超过恢复允许的大小或文件数量上限。',
  'This workspace backup download has expired or was already used. Prepare it again.': '此备份下载已过期或已使用，请重新准备备份。',
  'Choose a valid conversion receipt JSON.': '请选择有效的转换回执 JSON。',
  'The conversion receipt is incomplete or invalid.': '转换回执不完整或无效。',
  'Conversion files exceed the verification size limit.': '转换文件超过核验大小上限。',
  'Choose a conversion file of 512 MiB or less.': '请选择不超过 512 MiB 的转换文件。',
  'The conversion ZIP must contain at most 500 unique regular, unencrypted files.': '转换 ZIP 须包含不超过 500 个不重名的普通、未加密文件。',
  'The conversion ZIP is damaged or invalid.': '转换 ZIP 已损坏或无效。',
  'The current row cannot be aligned with the original import.': '当前记录无法与原始导入行可靠对齐，请通过键值对比核对。',
  'Source cell review requires a recorded CSV, TSV, or Excel import.': '核对原值需要有来源记录的 CSV、TSV 或 Excel 导入。',
  'The original file records could not be aligned with the import.': '原文件记录无法与导入数据可靠对齐。',
  'The original worksheet row could not be located.': '无法定位原工作表中的记录。',
  'The comparison replay plan is incomplete or invalid.': '对比回执的复算步骤不完整或无效。',
  'The comparison replay plan exceeds the receipt size limit.': '对比复算步骤超出回执大小上限。',
  'A recorded pipeline no longer passes its quality gate.': '按回执重跑的流水线未达到质量门槛。',
  'A supplied source file SHA-256 does not match the receipt.': '所选原始文件的 SHA-256 与回执不一致。',
  'Reproduction requires two original import snapshots with recorded provenance.': '这份回执需要两侧原始导入快照及其来源记录才能复算。',
  'Original files exceed the comparison replay size limit.': '原始文件合计超出对比复算上限。',
  'Comparison replay inputs exceed the processing size limit.': '对比复算输入超出处理大小上限。',
  'Choose duplicate review key fields explicitly.': '请明确选择重复记录的复核键字段。',
  'Choose whether to allow SQL sub-microsecond precision loss.': '请选择是否允许 SQL 丢失微秒以下精度。',
  'Choose either excluding SQL precision-risk fields or accepting precision loss, not both.': '请选择排除 SQL 精度风险字段或接受精度损失，不能同时选择。',
  'SQL interval results cannot be represented as a DataKit dataset. Cast them to text explicitly; SQL may already have lost sub-microsecond precision.': 'SQL 时长结果无法直接表示为 DataKit 数据集。可明确转换为文本；SQL 处理时可能已经丢失微秒以下精度。',
  'Choose distinct duplicate review key fields.': '请选择不同的重复记录复核键字段。',
  'Choose a valid duplicate review page.': '请选择有效的复核页。',
  'The selected duplicate group is out of range.': '所选重复组已超出范围。',
  'Provide a list of duplicate review decisions.': '请提供重复记录复核决定。',
  'Every duplicate decision needs valid group and retained record fingerprints.': '每项决定均需指定有效的重复组及保留记录指纹。',
  'Every duplicate decision needs a reason of 1 to 1000 characters.': '每项决定均需记录 1 至 1000 个字符的保留依据。',
  'Choose a reviewed duplicate decision method.': '请选择已复核的重复记录决定方法。',
  'Choose a valid reviewed cleaning history step.': '请选择有效的已复核清洗历史步骤。',
  'The selected cleaning history step is no longer available.': '所选清洗历史步骤已不可用。',
  'Choose a reviewed duplicate cleaning history step.': '请选择逐组确认的重复记录清洗步骤。',
  'The input snapshot for this reviewed cleaning step is no longer retained.': '此清洗步骤的操作前快照已不再保留，无法重新生成明细。请查找之前导出的明细或工作区备份。',
  'Choose a valid reviewed pipeline history step.': '请选择有效的流水线复核步骤。',
  'This pipeline did not record the information needed to recover duplicate decisions.': '此流水线没有记录恢复重复决定所需的信息，请查找此前导出的明细。',
  'A recorded pipeline input snapshot is no longer retained.': '流水线记录的输入快照已不再保留，请查找此前导出的明细或备份。',
  'The recovered duplicate decisions differ from the recorded pipeline run. No report was downloaded.': '重建的重复决定与原流水线运行记录不一致，未下载明细。',
  'Every duplicate decision needs a positive identical-record occurrence.': '每项决定均需指定同内容记录的正整数出现序号。',
  'Use reviewed_occurrence for decisions that select an identical-record occurrence.': '选择同内容记录的出现序号时必须使用 reviewed_occurrence 方法。',
  'Provide only one decision per duplicate group.': '每个重复组只能有一项决定。',
  'Some approved duplicate groups are no longer present. Review the current input.': '部分已确认的重复组已变化，请复核当前输入。',
  'Edit by key requires a nonempty match of fields to non-null values and no row index.': '按键编辑需要至少一个非空值的键字段，且不能指定行位置。',
  'Edit by key requires the expected old value, including null when the cell is null.': '按键编辑需要指定预期旧值。预期为空值时请填写 null。',
  'Edit by key requires a scalar new value.': '按键编辑的新值须为文本、数值、布尔值或空值。',
  'Quote exact decimals in edits by key to preserve all digits.': '按键编辑时，请把精确小数写为带引号的文本以保留所有数字。',
  'Quote large integers in edits by key to preserve all digits.': '按键编辑时，请把大整数写为带引号的文本以保留所有数字。',
  'Provide up to 20 comparison filters.': '最多可使用 20 个对比筛选条件。',
  'Each comparison filter needs a field and an operator.': '每个对比筛选都需要字段和运算符。',
  'Comparison filter fields must have the same name and compatible types in both datasets.': '对比筛选字段在两个数据集中的名称必须相同，类型必须兼容。',
  'Provide a scalar value for the comparison filter.': '请为对比筛选输入文本、数值或布尔值。',
  'A comparison filter value is incompatible with its field type.': '对比筛选的值与字段类型不兼容。',
  'Cleaning settings changed after preview. Preview the operation again before applying it.': '清洗设置在预览后发生变化，请重新预览后再应用。',
  'Pipeline settings changed after preview. Preview the pipeline again before applying it.': '流水线设置在预览后发生变化，请重新预览后再应用。',
  'Conversion settings or inputs changed after preview. Preview again before exporting.': '转换设置或输入在预览后发生变化，请重新预览后再导出。',
  'The task could not be scheduled. Retry the pipeline.': '无法安排流水线任务，请重试。',
  'A snapshot operation record is unreadable; history cleanup was not performed.': '快照操作记录无法读取，未执行历史清理。',
  'A task recovery record is unreadable; history cleanup was not performed.': '任务恢复记录无法读取，未执行历史清理。',
  'A completed comparison export receipt is required to recover the file.': '需要已完成的对比导出回执才能恢复文件。',
  'This comparison receipt does not contain enough information to recover the file.': '此对比回执缺少恢复文件所需的信息。',
  'A recorded comparison input snapshot is no longer retained.': '记录的对比输入快照已不再保留。',
  'The regenerated comparison differs from the original receipt. Run the comparison again; do not treat it as the original file.': '重新生成的对比明细与原回执不同。请重新对比；不要将其视为原文件。',
  'A completed conversion receipt is required to recover the file.': '需要已完成的格式转换回执才能恢复文件。',
  'This conversion receipt does not contain enough information to recover the file.': '此转换回执缺少恢复文件所需的信息。',
  'The recorded conversion input snapshot is no longer retained.': '记录的转换输入快照已不再保留。',
  'The recorded conversion did not accept the current merge warnings. Preview and export again.': '原转换记录未接受当前合并警告，请重新预览并导出。',
  'The regenerated conversion differs from the original receipt. Preview and export again; do not treat it as the original file.': '重新生成的转换结果与原回执不同。请重新预览并导出；不要将其视为原文件。',
  'This worksheet was imported by an earlier version. Reload the page to review completed worksheets before continuing.': '此工作表由旧版本导入。请刷新页面，核对已完成的工作表后继续。',
  'This import was already committed with different settings.': '该导入已按不同设置完成，请刷新工作区并检查结果。',
  'This import was committed, but its dataset was removed.': '该导入已完成，但对应数据集已被移除。',
  'The staged source changed. Select the original file again.': '暂存文件已变化，请重新选择原始文件。',
  'Field mappings must reference selected datasets.': '字段映射必须指向已选数据集。',
  'Each field mapping needs a source and a nonempty output name.': '每个字段映射都需要源字段和非空的输出名称。',
  'Enter a SQL query.': '请输入 SQL 查询。',
  'Run one read-only SELECT query at a time.': '每次只能运行一条只读 SELECT 查询。',
  'SQL can read only imported datasets. External access is disabled.': 'SQL 只能读取已导入的数据集；外部访问已关闭。',
  'SQL query was cancelled by the client.': 'SQL 查询已取消。',
  'SQL preview expired or changed. Run the query again before saving.': 'SQL 预览已过期或发生变化，请重新运行查询后再保存。',
  'A dataset changed after this query. Run it again before saving.': '查询后数据集发生变化，请重新运行查询后再保存。',
  'The saved query dataset has changed. Run the query again before saving another copy.': '已保存的查询数据集发生变化，请重新运行查询后再保存副本。',
  'Two SQL tasks are already running. Retry when one finishes.': '当前已有两个 SQL 任务在运行，请稍后重试。',
  'Too many SQL exports are being prepared or downloaded. Try again shortly.': '正在准备或下载的 SQL 导出已达上限，请稍后再试。',
  'This SQL download has expired or was already used. Export again.': '此 SQL 下载已过期或已用过，请重新导出。',
  'Too many conversion exports are being prepared or downloaded. Try again shortly.': '正在生成或下载的转换结果已达上限，请稍后再试。',
  'This conversion download has expired or was already used. Export again.': '此转换下载已过期或已用过，请重新导出。',
  'Too many report exports are being prepared or downloaded. Try again shortly.': '正在生成或下载的报告已达上限，请稍后再试。',
  'Two report exports are already running. Retry when one finishes.': '已有两个报告导出任务正在运行，请稍后再试。',
  'This report download has expired or was already used. Export again.': '此报告下载已过期或已用过，请重新导出。',
  'Report export exceeds the file size limit. Narrow the results and retry.': '报告超过文件大小上限，请缩小结果范围后重试。',
  'Report export exceeds the row limit. Narrow the results and retry.': '报告超过行数上限，请缩小结果范围后重试。',
  'Report export exceeded the 120-second limit. Narrow the results and retry.': '报告导出超过 120 秒，请缩小结果范围后重试。',
  'Report export cancelled.': '报告导出已取消。',
  'Report export already finished or is unavailable.': '报告导出已结束或不可用。',
  'Conversion output exceeds the byte limit. Select fewer rows, fields or datasets.': '转换输出超过大小上限，请减少行数、字段或数据集。',
  'Conversion ZIP exceeds the byte limit. Select fewer rows, fields or datasets.': '转换压缩包超过大小上限，请减少行数、字段或数据集。',
  'Conversion inputs exceed the processing size limit. Select fewer fields or datasets.': '转换输入超过处理上限，请减少字段或数据集。',
  'Merged conversion exceeds the processing size limit. Select fewer fields or datasets.': '合并结果超过处理上限，请减少字段或数据集。',
  'XLSX working data exceeds 512 MiB. Split the workbook and retry.': '生成 XLSX 的工作数据超过 512 MiB，请分片后重试。',
  'Two pipeline tasks are already running. Retry when one finishes.': '当前已有两个流水线任务在运行，请稍后重试。',
  'Two workspace tasks are already running. Retry when one finishes.': '当前已有两个工作区任务在运行，请稍后重试。',
  'The task has reached its commit boundary and can no longer be cancelled.': '任务已开始保存，无法再取消。',
  'The service stopped before the task committed; the previous dataset revision is intact.': '任务提交前服务已停止，数据集保留此前版本。',
  'A cleaning input was removed. Preview the operation again before applying it.': '清洗输入已被移除，请重新预览后再应用。',
  'Workspace task not found or expired.': '工作区任务不存在或已过期。',
  'Provide a valid SHA-256 value.': '请提供有效的 SHA-256 校验值。',
  'Choose a version 1 comparison export receipt.': '请选择版本 1 的对比导出回执。',
  'The comparison export receipt is incomplete or invalid.': '对比导出回执不完整或格式无效。',
  'Choose a valid comparison export receipt JSON.': '请选择有效的对比导出回执 JSON。',
  'Choose a comparison export of 512 MiB or less.': '请选择不超过 512 MiB 的对比导出文件。',
  'Choose a comparison export of one million rows or less.': '请选择不超过 100 万行的对比导出文件。',
  'Invalid comparison operation ID.': '对比任务 ID 无效。',
  'Choose comparison inputs and their current revisions.': '请选择对比输入及其当前版本。',
  'This comparison task ID was already used. Check workspace task history.': '此对比任务 ID 已使用，请查看工作区任务历史。',
  'The service stopped before the comparison finished. Run it again; the input data was not changed.': '服务在对比完成前停止。请重新对比；输入数据未更改。',
  'The service stopped before the comparison export was prepared. Export it again; the input data was not changed.': '服务在对比明细准备完成前停止。请重新导出；输入数据未更改。',
  'Provide valid quality evidence settings.': '请提供有效的质量异常设置。',
  'Source locations require an original CSV, TSV, or Excel import snapshot.': '定位源文件行需要原始 CSV、TSV 或 Excel 导入快照。',
  'The import source has no valid recorded SHA-256.': '导入来源没有有效的 SHA-256 记录。',
  'The selected file SHA-256 does not match the imported source.': '所选文件的 SHA-256 与导入来源不一致。',
  'The imported snapshot differs from the original file with its recorded settings.': '按记录的设置重新解析原文件后，结果与导入快照不同。',
  'Source location verification exceeds the processing size limit.': '来源行核验超过处理大小限制。',
  'Choose a valid history snapshot.': '请选择有效的历史快照。',
  'Choose a valid history snapshot and row.': '请选择有效的历史快照和记录。',
  'The selected history snapshot is no longer available.': '所选历史快照已不可用，请刷新后重新选择。',
  'Choose one dataset and its current revision for history comparison.': '历史对比需要选择同一数据集及其当前版本。',
  'This pipeline task ID was already used for a different request.': '此流水线任务 ID 已用于其他请求。',
  'The pipeline output revision does not match this receipt.': '流水线输出版本与该任务回执不一致。',
  'An expected output SHA-256 must contain 64 hexadecimal characters.': '预期结果 SHA-256 应为 64 个十六进制字符。',
  'The data SHA-256 does not match the delivery manifest.': '实际数据的 SHA-256 与交付清单不一致。',
  'The data SHA-256 does not match the expected output SHA-256.': '实际数据的 SHA-256 与输入的预期值不一致。',
  'The delivered data member is missing or has the wrong byte count.': '交付包内的数据文件缺失，或其大小与清单不一致。',
  'The delivered field names do not match the delivery manifest.': '实际数据的字段名与交付清单不一致。',
  'The Parquet field types do not match the delivery manifest.': 'Parquet 的字段类型与交付清单不一致。',
  'Choose a delivery ZIP of 512 MiB or less.': '请选择不超过 512 MiB 的交付 ZIP。',
  'The delivered data file exceeds the verification size limit.': '交付包内的数据文件超过核验大小上限。',
  'Wait for active workspace tasks to finish before restoring the workspace.': '请等待正在进行的工作区任务完成，再恢复工作区。',
  'Wait for active SQL tasks to finish before restoring the workspace.': '请等待正在进行的 SQL 任务完成，再恢复工作区。',
  'Wait for active analyses to finish before restoring the workspace.': '请等待正在进行的分析完成，再恢复工作区。',
  'Keep between 0 and 1,000 undo snapshots per dataset.': '每个数据集可保留 0 至 1,000 个撤销快照。',
  'A planned history snapshot is missing. Check workspace storage before cleaning history.': '预览涉及的历史快照缺失。请先检查工作区存储。',
  'A snapshot is still in use. Wait for active tasks and preview again.': '快照仍在使用。请等待任务结束后重新预览。',
  'The history cleanup plan changed. Preview it again before removing snapshots.': '清理计划已变化，请重新预览后再删除快照。',
  'Wait for active workspace tasks to finish before cleaning history.': '请等待正在进行的工作区任务完成，再清理历史快照。',
  'Two analyses are already running. Retry when one finishes.': '已有两个分析任务正在运行，请稍后再试。',
  'A pipeline requires an array of up to 100 steps.': '流水线步骤必须是数组，且最多包含 100 步。',
  'Pipeline cancelled at a safe step boundary.': '流水线已在安全步骤边界取消。',
  'Two analysis or preview tasks are already running. Retry when one finishes.': '已有两个分析或预览任务在运行，请等待其中一项完成后重试。',
  'This pipeline preview is no longer running.': '此流水线预览已结束。',
  'Pipeline cancelled before commit.': '流水线已在提交前取消。',
  'The minimum quality score must be between 0 and 100.': '最低质量分必须介于 0 到 100。',
  'Choose a cleaning operation.': '请选择清洗操作。',
  'Choose at least one field for this step.': '请至少选择一个字段。',
  'Choose a field for this cleaning step.': '请为此清洗步骤选择字段。',
  'Choose a second dataset for this cleaning step.': '请为此清洗步骤选择第二个数据集。',
  'Choose a second dataset for every append or join step.': '每个追加或关联步骤都需要选择第二个数据集。',
  'Choose at least one unique key.': '请至少选择一个唯一键。',
  'Choose a valid filter column.': '请选择有效的筛选字段。',
  'Select a valid filter column.': '请选择有效的筛选字段。',
  'Empty-string filters require a text field.': '空字符串筛选需要选择文本字段。',
  'Select an existing field for profiling.': '请选择存在的字段以查看画像。',
  'Select a valid sort column.': '请选择有效的排序字段。',
  'Request up to 512 distinct row fields.': '每次最多读取 512 个互不重复的字段。',
  'Use a valid dataset revision.': '请输入有效的数据集版本。',
  'Request 1–500 distinct source row indices.': '每次可读取 1–500 个互不重复的源行号。',
  'Provide the dataset revision and fields when requesting source rows.': '按源行号读取时，请提供数据集版本与字段。',
  'Select existing fields for the row page.': '请选择数据集中存在的字段。',
  'Use Contains or a null filter for nested and binary fields.': '嵌套或二进制字段请使用“包含”或空值筛选。',
  'Enter a finite number for the numeric filter.': '数值筛选请输入有限数字。',
  'The value cannot be represented exactly in this decimal field.': '该值无法按当前字段的小数精度准确保存。',
  'The time value exceeds the precision of this field.': '输入的时间精度超过该字段支持的精度。',
  'Use a time without a timezone for this field.': '该时间字段不支持时区，请输入不带时区的时间。',
  'Match the timezone of the datetime field.': '请输入与日期时间字段时区设置一致的值。',
  'Use a timezone offset in whole minutes.': '时区偏移请精确到整分钟。',
  'The time value is outside the supported range.': '输入的时间超出支持范围。',
  'Enter an integer nanosecond duration with an ns suffix.': '请输入整数纳秒时长，并以 ns 结尾。',
  'The duration is outside the supported range.': '输入的时长超出支持范围。',
  'Enter an integer duration with an ns, us or ms suffix.': '请输入整数时长，并以 ns、us 或 ms 结尾。',
  'The duration exceeds the precision of this field.': '输入的时长精度超过该字段支持的精度。',
  'Use true, false, 1 or 0 for Boolean fields.': '布尔字段请输入 true、false、1 或 0。',
  'Choose CSV, TSV, JSON, JSONL, XLSX or Parquet.': '请选择 CSV、TSV、JSON、JSONL、XLSX 或 Parquet 格式。',
  'Two conversion tasks are already running. Retry when one finishes.': '已有两个转换任务正在运行，请等待其中一个完成后重试。',
  'Apply a pipeline to prepare a delivery archive.': '请先应用流水线，再生成交付压缩包。',
  'Source records could not be matched to the preview.': '源记录无法与解析预览对齐。',
  'Delivery ZIP exceeds the export size limit.': '交付 ZIP 超过导出大小上限。',
  'Conversion cancelled.': '转换已取消。',
  'This conversion operation ID was already used. Check workspace task history.': '此转换任务 ID 已使用，请查看工作区任务历史。',
  'The browser disconnected before the conversion completed.': '转换完成前浏览器已断开。',
  'The service stopped before the conversion completed. Preview and export it again.': '转换完成前服务已停止，请重新预览并导出。',
  'Rows per file must be a positive integer.': '每个文件的行数必须是正整数。',
  'Choose a larger split size to create at most 500 files.': '请增大分片行数，使输出文件不超过 500 个。',
  'The file has no readable rows': '文件中没有可读取的记录。',
  'The file has no readable columns': '文件中没有可读取的字段。',
  'Provide a valid file name.': '请提供有效的文件名。',
  'The file name is too long.': '文件名过长。',
  'Choose undo or redo.': '请选择撤销或重做。',
  'Choose one or more distinct worksheet names.': '请选择一个或多个不同的工作表名称。',
  'Choose worksheets that exist in the uploaded workbook.': '请选择已上传工作簿中存在的工作表。',
  'XLSX contains duplicate or too many archive entries.': 'XLSX 包含重复条目或条目数量过多。',
  'XLSX expanded size exceeds 1 GiB. Split the workbook and retry.': 'XLSX 解压后超过 1 GiB，请拆分工作簿后重试。',
  'An XLSX component exceeds 512 MiB. Split the workbook and retry.': 'XLSX 内部文件超过 512 MiB，请拆分工作簿后重试。',
  'Encrypted XLSX files are not supported.': '暂不支持加密的 XLSX 文件。',
  'file is not a database': '文件不是有效的 SQLite 数据库。',
  'Select this file again after reloading.': '刷新后请重新选择此文件。',
  'The staged file expired. Check your workspace in another tab for an earlier import, then select the file again and review its settings.': '暂存文件已失效，请先在另一标签页检查工作区是否已导入，再重新选择文件并核对设置。',
  'The staged workbook expired. Select it again and choose the worksheets still needed after checking your workspace.': '暂存工作簿已失效，请重新选择文件，检查工作区后再选择仍需导入的工作表。',
  'Choose an Excel workbook for this expired import.': '此失效项需要重新选择 Excel 工作簿。',
  'SQLite WAL-mode files may omit committed data. Create a standalone snapshot with datakit snapshot-sqlite, then import the snapshot.': 'SQLite WAL 模式文件可能遗漏已提交的数据。请先用 datakit snapshot-sqlite 创建独立快照，再导入快照。',
  'XLSX XML declarations with DTDs or entities are not supported.': '暂不支持包含 DTD 或实体声明的 XLSX 文件。',
  'The XLSX file is not a valid workbook archive.': 'XLSX 文件不是有效的工作簿压缩包。',
  'A JSON record exceeds the 16 million character inspection limit. Split the record and retry.': '单条 JSON 记录超过 1600 万字符的检查上限，请拆分后重试。',
  'A JSONL record exceeds the 16 million character inspection limit. Split the record and retry.': '单条 JSONL 记录超过 1600 万字符的检查上限，请拆分后重试。',
  'A pipeline input was removed. Preview the pipeline again before applying it.': '流水线输入已被删除，请重新预览后再应用。',
  'JSON text fields must be a list of distinct field names.': 'JSON 文本字段必须是互不重复的字段名称列表。',
  'JSON text fields are available only for JSON and JSONL imports.': 'JSON 文本字段仅适用于 JSON 和 JSONL 导入。',
  'A selected JSON text field does not exist in the input.': '所选 JSON 文本字段在输入中不存在。',
  'XLSX sheet exceeds the supported column count.': 'XLSX 工作表超过支持的列数。',
  'XLSX sheet exceeds the 5 million cell import budget. Split the sheet and retry.': 'XLSX 工作表超过 500 万单元格导入上限，请拆分后重试。',
  'Per-field type locks are available for CSV, TSV and XLSX imports.': '逐字段类型锁定适用于 CSV、TSV 和 XLSX 导入。',
  'The import preview expired. Select the file again.': '导入预览已过期，请重新选择文件。',
  'Finish or cancel pending imports before adding more files.': '请先完成或取消待处理的导入，再添加文件。',
  'A saved quality rule set already uses that name.': '已存在同名质量规则组。',
  'Choose a dataset to validate these rules against.': '请选择要应用这些规则的数据集。',
  'Quality rule versions start at 1.': '质量规则版本号从 1 开始。',
  'The saved rule set changed. Reload its latest version before saving.': '已保存的规则组发生变化，请载入最新版后再保存。',
  'The quality evidence changed or expired. Scan the dataset again.': '质量证据已变化或过期，请重新扫描数据集。',
  'Select an issue from the current quality scan.': '请选择当前质量扫描中的问题。',
  'Select a quality issue': '请选择一个质量问题。',
  'This quality issue is no longer available; scan the dataset again': '此质量问题已不可用，请重新扫描数据集。',
  'The quality report changed; scan the dataset again': '质量报告已变化，请重新扫描数据集。',
  'A range rule requires a minimum or maximum': '范围规则需要设置最小值或最大值。',
  'The range minimum cannot exceed the maximum': '范围规则的最小值不能大于最大值。',
  'A regex rule requires a pattern': '正则表达式规则需要填写模式。',
  'Each validation rule must be an object': '每条校验规则都必须是对象。',
  'Choose a valid chart filter.': '请选择有效的图表筛选条件。',
  'Select at least one output field.': '请至少选择一个输出字段。',
  'Select 1–30 datasets.': '请选择 1–30 个数据集。',
  'Select each dataset only once.': '每个数据集只能选择一次。',
  'Select one or more comparison keys': '请至少选择一个对比键。',
  'Comparison keys must be unique': '对比键不能重复。',
  'Comparison inputs exceed the processing size limit. Use smaller datasets.': '对比输入超过处理大小上限，请使用更小的数据集。',
  'Comparison exceeded the 120-second limit. Use smaller datasets.': '对比超过 120 秒上限，请使用更小的数据集。',
  'Two analysis or comparison tasks are already running. Retry when one finishes.': '已有两个分析或对比任务在运行，请等待其中一项完成后重试。',
  'Comparison cancelled.': '对比已取消。',
  'Numeric comparison tolerance must be a finite, non-negative number': '数字比较容差必须是有限的非负数。',
  'Provide up to 100 field-specific comparison tolerances.': '最多可设置 100 个字段容差。',
  'Excel formulas use cached values. Review the formula warnings and explicitly accept the cached values before import.': 'Excel 公式使用缓存值。导入前请检查公式警告并明确接受缓存值。',
  'Formula cache acceptance must be a boolean.': '公式缓存接受状态必须是布尔值。',
  'Import warning acceptance must be a boolean.': '导入警告接受状态必须是布尔值。',
  'Some values cannot be converted and will become null. Review the conversion warnings and explicitly accept them before import.': '部分值无法转换，将变为空值。请检查转换警告并在导入前明确接受。',
  'Some source values change during type inference. Review the affected fields and explicitly accept the changes before import.': '部分来源值在类型推断时发生变化。请检查受影响字段，并在导入前明确接受这些变化。',
  'This import belongs to a different workspace. Reopen that workspace to continue.': '此导入属于另一个工作区，请重新打开原工作区后继续。',
  'Excel error cells need review. Explicitly accept them before import.': '请检查 Excel 错误单元格并在导入前明确接受。',
  'This comparison change encoding version is not supported.': '不支持此对比明细编码版本。',
  'Choose a valid comparison input schema JSON.': '请选择有效的对比输入字段类型 JSON。',
  'The comparison input schema digest is invalid.': '对比输入字段类型摘要无效。',
  'The input schemas do not match the receipt digest.': '输入字段类型与回执中的摘要不一致。',
  'This receipt does not record an input schema digest.': '此回执没有记录输入字段类型摘要。',
  'Choose a valid comparison input review JSON.': '请选择有效的对比输入导入复核记录 JSON。',
  'The comparison input review digest is invalid.': '对比输入导入复核记录摘要无效。',
  'The input reviews do not match the receipt digest.': '输入导入复核记录与回执中的摘要不一致。',
  'This receipt does not record an input review digest.': '此回执没有记录导入复核记录摘要。',
  'Choose a comparison input review of 1 MiB or less.': '请选择不超过 1 MiB 的对比输入导入复核记录。',
  'Comparison export receipt exceeds the size limit. Use shorter field names or filters.': '对比导出回执超过大小限制，请使用较短的字段名或筛选条件。',
  'Provide units only for field-specific tolerances, with 1–64 printable characters each.': '只能为已设置容差的字段填写单位，每个单位须为 1–64 个可显示字符。',
  'Each tolerance unit must contain 1–64 printable characters.': '每个容差单位须为 1–64 个可显示字符。',
  'Select the new cell value.': '请输入新的单元格值。',
  'The row index is outside the dataset.': '行索引超出数据集范围。',
  'Refresh the dataset before applying a change.': '请先刷新数据集再应用更改。',
  'Export fields must be unique': '导出字段不能重复。',
  'Select at least one field to export': '请至少选择一个导出字段。',
  'Spreadsheet-safe text export is available for CSV and TSV.': '适用于电子表格的安全文本导出仅支持 CSV 和 TSV。',
  'Spreadsheet-safe field names would collide. Rename the fields before exporting.': '安全导出会产生重复字段名，请先重命名字段。',
  'The backup archive is not a valid ZIP archive.': '备份文件不是有效的 ZIP 压缩包。',
  'This is not a HANZIVA DataKit workspace backup.': '这不是 HANZIVA DataKit 工作区备份。',
  'The workspace catalog is missing.': '工作区目录文件缺失。',
  'The restored workspace catalog is corrupt.': '恢复后的工作区目录文件已损坏。',
  'The restored catalog has broken references.': '恢复后的目录包含无效引用。',
  'Import options must be a JSON object.': '导入解析选项必须是 JSON 对象。',
  'Enter valid JSON for import options.': '请输入有效的导入解析 JSON。',
  'selection cannot be empty.': 'selection 不能为空。',
  'infer_types must be true or false.': 'infer_types 必须为 true 或 false。',
  'text_columns must be an array of field names.': 'text_columns 必须是字段名称数组。',
  'json_text_columns must be an array of distinct field names.': 'json_text_columns 必须是互不重复的字段名称数组。',
  'column_types must map field names to supported types.': 'column_types 必须将字段名映射到支持的类型。',
  'delimiter must be one ASCII character other than a quote or line break.': 'delimiter 必须是单个 ASCII 字符，且不能是引号或换行符。',
  'A dtype rule requires a data type': '数据类型规则需要指定目标类型。',
  'Validation rules must be a list': '校验规则必须是列表。',
  'Request up to 500 evidence rows and a nonnegative offset': '每次最多请求 500 行证据，偏移量不能为负数。',
  'The aggregation must be named': '请为聚合结果命名。',
  'The comparison offset must be a non-negative integer': '对比偏移量必须是非负整数。',
  'The result offset must be a non-negative integer': '分析结果偏移量必须是非负整数。',
  'Correlation field limit must be between 1 and 100': '相关性分析字段上限必须介于 1 到 100。',
  'Correlation exceeds the input size limit. Choose two numeric fields or filter rows.': '相关性分析超过输入大小上限，请选择两个数值字段或筛选记录。',
  'Scatter plots require numeric fields.': '散点图需要数值字段。',
  'Select between 1 and 32 distinct fields for profiling.': '请选择 1 到 32 个不同的字段进行统计。',
  'Grouped analysis exceeds the input size limit. Filter rows or select smaller fields.': '分组分析超过输入大小上限，请先筛选数据或选择数据量较小的字段。',
  'Pivot exceeds the 2 million cell limit. Filter rows or use cross analysis instead.': '透视结果超过 200 万单元格上限，请筛选数据或改用交叉分析。',
  'The comparison page size must be between 1 and 1,000': '对比页大小必须介于 1 到 1,000。',
  'Select a numeric field.': '请选择数值字段。',
  'Choose between 2 and 100 histogram bins.': '直方图分箱数须介于 2 到 100。',
  'Correlation requires numeric fields': '相关性分析需要数值字段。',
  'Correlation requires at least one numeric field': '相关性分析至少需要一个数值字段。',
  'Select different fields for x and y': 'X 轴与 Y 轴需选择不同字段。',
  'Workspace restore is in progress. Retry after it completes.': '工作区正在恢复，请完成后重试。',
  'A cleaning input changed after preview. Preview the operation again before applying it.': '预览后清洗输入发生变化；应用前请重新预览。',
  'Workspace restore started while this operation was running. Preview it again.': '此操作运行期间开始了工作区恢复，请重新预览。',
  'A pipeline input changed after preview. Preview the pipeline again before applying it.': '预览后流水线输入发生变化；应用前请重新预览。',
  'The query source list contains duplicates.': '查询来源列表中有重复数据集。',
  'Pipeline task not found or expired.': '流水线任务不存在或已过期。',
  'The pipeline has reached its commit boundary and can no longer be cancelled.': '流水线已进入提交阶段，无法取消。',
  'This pipeline task was interrupted by a service restart and cannot resume.': '此流水线任务因服务重启而中断，无法继续。',
  'Provide the revision of every selected dataset.': '请提供每个所选数据集的版本号。',
  'Each input version needs one unique dataset ID and integer revision.': '每个输入版本都需要唯一的数据集 ID 和整数版本号。',
  'Input versions must match the selected datasets.': '输入版本必须与所选数据集匹配。',
  'Merging fields with different types may change values. Preview the merge and explicitly accept the warning to continue.': '合并类型不同的字段可能改变值。请预览合并结果并明确确认警告后继续。',
  'Wait for active pipeline tasks to finish before restoring the workspace.': '请等待正在运行的流水线任务完成后再恢复工作区。',
  'A dataset used for this query was removed. Run the query again.': '此查询使用的数据集已删除，请重新运行查询。',
  'A dataset changed after this query. Run it again before exporting.': '查询后数据集发生变化；导出前请重新运行。',
  'Workspace backup files must not exceed 50 GiB.': '工作区备份文件不能超过 50 GiB。',
  'Import files up to 256 MiB per file.': '每个导入文件不能超过 256 MiB。',
  'Imported data exceeds the processing size limit. Split the source file or table and retry.': '导入数据超过处理大小上限，请拆分源文件或表后重试。',
  'There is not enough disk space to finish. Free space and retry.': '磁盘可用空间不足，请释放空间后重试。',
  'DataKit could not access the file or write to its directory. Check permissions and retry.': 'DataKit 无法访问文件或写入目录，请检查权限后重试。',
  'This backup uses a newer workspace catalog. Upgrade DataKit before restoring it.': '此备份使用较新的工作区目录版本，请升级 DataKit 后再恢复。',
  'This workspace snapshot is missing or unreadable. Try Undo or Redo, or restore a workspace backup.': '工作区快照缺失或无法读取。可用撤销或重做打开其他版本，或从工作区备份恢复。',
  'No readable snapshot is available in that direction. Try the other history direction or restore a workspace backup.': '这个方向没有可读取的快照。请尝试相反的操作，或从工作区备份恢复。',
  'Provide a value to fill missing cells.': '请输入用于填充缺失单元格的值。',
  'Choose a target type: string, integer, float, date, datetime, or boolean.': '请选择目标类型：文本、整数、浮点数、日期、日期时间或布尔值。',
  'Choose date or datetime for date formatting.': '日期格式化请选择 date 或 datetime。',
  'Choose a nonempty delimiter for splitting.': '请为拆分操作设置非空分隔符。',
  'Choose at least two names for the split fields.': '请至少为拆分字段设置两个名称。',
  'Choose a join type: inner, left, right, full, semi, anti, or cross.': '请选择关联类型：inner、left、right、full、semi、anti 或 cross。',
  'Cleaning inputs exceed the processing size limit. Use smaller datasets.': '清洗输入超过处理大小上限，请减小数据集。',
  'Cleaning output exceeds the processing size limit. Use smaller inputs or fewer fields.': '清洗输出超过处理大小上限，请减小输入或减少字段。',
  'Keep at least one field in the dataset.': '数据集中至少要保留一个字段。',
  'Set at least one manual bound.': '请至少设置一个手动边界。',
  'Minimum must be less than or equal to maximum.': '最小值不能大于最大值。',
  'Threshold must be greater than zero.': '阈值必须大于零。',
  'Choose the same number of keys for both datasets.': '两个数据集需要选择相同数量的键。',
  'Expected a version 1 pipeline object.': '流水线必须是版本 1 对象。',
  'Query timeout must be a positive number of seconds.': '查询超时必须为正秒数。',
  'SQL export limits must be positive integers.': 'SQL 导出限制必须为正整数。',
  'Each dataset needs a nonempty SQL table name.': '每个数据集都需要非空 SQL 表名。',
  'Store workspace backups outside the workspace directory.': '请将工作区备份存放在工作区目录之外。',
  'The backup archive cannot be inside the restore directory.': '备份压缩包不能位于恢复目标目录内。',
  'Restore destination must be a new or empty directory.': '恢复目标必须是新建或空目录。',
  'Saved quality rule version not found.': '找不到已保存的质量规则版本。',
  'Saved quality rule set not found.': '找不到已保存的质量规则组。',
  'Dataset not found.': '找不到数据集。',
  'The dataset changed. Refresh and preview the operation again.': '数据集已变化，请刷新并重新预览操作。',
  'The pipeline output version is no longer in workspace history.': '工作区历史中已没有该流水线的输出快照。',
  'The pipeline output revision is not recorded in workspace history.': '工作区历史记录中没有流水线输出版本。',
  'The workspace catalog failed its integrity check': '工作区目录完整性检查失败。',
  'The backup manifest counts do not match its catalog.': '备份清单计数与目录不匹配。',
  'The catalog and backup snapshots do not match.': '工作区目录与备份快照不匹配。',
  'The workspace backup is not a valid ZIP archive.': '工作区备份不是有效的 ZIP 压缩包。',
  'The workspace contains an unsafe snapshot path.': '工作区包含不安全的快照路径。',
  'The backup contains duplicate or excessive archive entries.': '备份包含重复或过多的压缩包条目。',
  'The backup exceeds the 50 GiB restore limit.': '备份超过 50 GiB 恢复上限。',
  'The backup manifest is too large.': '备份清单过大。',
  'The backup manifest is incomplete.': '备份清单不完整。',
  'The backup archive entries do not match its manifest.': '备份压缩包条目与清单不匹配。',
  'The restored workspace catalog has broken references.': '恢复后的工作区目录包含无效引用。',
  'A restored dataset is missing its current version.': '恢复的数据集缺少当前版本。',
  'The restored catalog references an invalid snapshot.': '恢复后的目录引用了无效快照。',
  'The backup contains an unsafe archive path.': '备份包含不安全的压缩包路径。',
  'The backup contains a symbolic link.': '备份包含符号链接。',
  'The backup manifest contains an unsafe snapshot path.': '备份清单包含不安全的快照路径。',
  'The delimiter must be a single ASCII character other than a quote, newline, or null': '分隔符必须是单个 ASCII 字符，且不能是引号、换行符或空字符。',
  'Choose valid field type overrides.': '请设置有效的字段类型覆盖选项。',
  'SQLite is available for import only': 'SQLite 仅支持导入。',
  'Choose whether spreadsheet-safe text export is enabled.': '请确认是否启用电子表格安全文本导出。',
  'Rows per part must be a positive integer': '每个分片的行数必须是正整数。',
  'Text field names must be strings': '文本字段名称必须是字符串。',
  'Use --bind NAME=PATH for each secondary pipeline input.': '每个流水线副输入请使用 --bind 名称=路径。',
}

export function localizeError(message: string, lang?: Lang): string {
  const language = lang ?? (() => { try { return localStorage.getItem('datakit.locale') === 'zh' ? 'zh' : 'en' } catch { return 'en' } })()
  if (language !== 'zh') return message
  if (known[message]) return known[message]

  let match = message.match(/^SQL query exceeded the ([\d.]+)-second execution limit\.$/)
  if (match) return `SQL 查询超过 ${match[1]} 秒执行时限。`
  match = message.match(/^SQL inputs contain nanosecond durations or timezone-aware nanosecond timestamps \(([\s\S]*)\)\. SQL may lose sub-microsecond precision, including in comparisons\. Explicitly allow this risk before querying\.$/)
  if (match) return `SQL 输入包含纳秒时长或带时区纳秒时间（${match[1]}），比较和计算可能丢失微秒以下精度。请打开“SQL 精度选项”，选择排除风险字段或明确接受风险。`
  match = message.match(/^SQL input (.+) has no fields left after excluding precision-risk fields\.$/)
  if (match) return `SQL 输入 ${match[1]} 排除精度风险字段后没有剩余字段。`
  match = message.match(/^Analysis exceeds the ([\d,]+)-group limit\. Filter rows or choose grouping fields with fewer distinct values\.$/)
  if (match) return `分析超过 ${match[1]} 组上限，请先筛选数据或选择不同值较少的分组字段。`
  match = message.match(/^(Join|Append) would produce ([\d,]+) rows across ([\d,]+) fields and exceed the processing (limit|size estimate)\. Reduce the inputs or deduplicate the join keys\.$/)
  if (match) return `${match[1] === 'Join' ? '关联' : '追加'}预计生成 ${match[2]} 行、${match[3]} 个字段，超过处理上限。请减小输入；关联时也可先对键去重。`
  match = message.match(/^Step (\d+): (.+)$/)
  if (match) return `第 ${match[1]} 步：${localizeError(match[2], language)}`
  match = message.match(/^Choose all original files recorded in the receipt: (.+)$/)
  if (match) return `请选择回执中的全部原始文件，尚缺 ${match[1]}。`
  match = message.match(/^Duplicate candidates at input record (\d+) need review\.$/)
  if (match) return `请复核从输入记录 ${match[1]} 开始的重复候选记录。`
  match = message.match(/^The approved duplicate at input record (\d+) is no longer present\.$/)
  if (!match) match = message.match(/^The approved duplicate occurrence at input record (\d+) is no longer present\.$/)
  if (match) return `输入记录 ${match[1]} 所在的重复组中，已找不到确认保留的记录。`
  match = message.match(/^Edit by key needs exactly one record for (.*)\. Found (\d+)\.$/)
  if (match) return `按键编辑要求 ${match[1]} 恰好匹配 1 条记录，实际匹配 ${match[2]} 条。`
  match = message.match(/^Edit by key found an unexpected old value in (.*) for (.*)\.$/)
  if (match) return `记录 ${match[2]} 的字段 ${match[1]} 与预期旧值不符。`
  match = message.match(/^Edit by key requires a value matching the type of (.*) \((.*)\)\.$/)
  if (match) return `按键编辑要求所给值与字段 ${match[1]} 的类型（${match[2]}）一致。`
  match = message.match(/^Query limit must be between 1 and ([\d,]+) rows\.$/)
  if (match) return `查询行数限制必须介于 1 到 ${match[1]} 行。`
  match = message.match(/^SQL export exceeds the ([\d,]+)-row limit\. Narrow the query and retry\.$/)
  if (match) return `SQL 导出超过 ${match[1]} 行限制，请缩小查询范围后重试。`
  match = message.match(/^SQL export exceeds the (\d+) MiB file limit\.$/)
  if (match) return `SQL 导出超过 ${match[1]} MiB 文件大小限制。`
  match = message.match(/^Unsupported file format: (.*)$/)
  if (match) return `不支持此文件格式：${match[1]}`
  match = message.match(/^The file has no readable (.*)s$/)
  if (match) return `文件中没有可读取的${match[1] === 'worksheet' ? '工作表' : '数据表'}`
  match = message.match(/^Unknown (worksheet|table): (.*)$/)
  if (match) return `未知${match[1] === 'worksheet' ? '工作表' : '数据表'}：${match[2]}`
  match = message.match(/^Unknown field type override\(s\): (.*)\.$/)
  if (match) return `未知字段类型覆盖项：${match[1]}。`
  match = message.match(/^Unsupported field type (.*) for (.*)\.$/)
  if (match) return `字段 ${match[2]} 不支持类型 ${match[1]}。`
  match = message.match(/^Unknown rule column: (.*)$/)
  if (match) return `规则引用了未知字段：${match[1]}`
  match = message.match(/^A validation rule for (.*) requires a type$/)
  if (match) return `字段 ${match[1]} 的校验规则需要指定类型。`
  match = message.match(/^Unsupported validation rule: (.*)$/)
  if (match) return `不支持此校验规则：${match[1]}`
  match = message.match(/^Unsupported validation data type: (.*)$/)
  if (match) return `不支持此校验数据类型：${match[1]}`
  match = message.match(/^Select an existing (.*) field$/)
  if (match) return `请选择现有的${match[1]}字段。`
  match = message.match(/^Unsupported aggregate: (.*)$/)
  if (match) return `不支持此聚合方式：${match[1]}`
  match = message.match(/^Select a value field for (.*)$/)
  if (match) return `请为 ${match[1]} 聚合选择数值字段。`
  match = message.match(/^Unsupported analysis: (.*)$/)
  if (match) return `不支持此分析方式：${match[1]}`
  match = message.match(/^Weights must be keyed by (.*)$/)
  if (match) return `权重字段必须是：${match[1]}`
  match = message.match(/^Unknown field\(s\): (.*)\.$/)
  if (match) return `未知字段：${match[1]}。`
  match = message.match(/^Choose a method from (.*)\.$/)
  if (match) return `请从以下方式中选择：${match[1]}。`
  match = message.match(/^Output field\(s\) already exist: (.*)\.$/)
  if (match) return `输出字段已存在：${match[1]}。`
  match = message.match(/^Unsupported cleaning operation: (.*)\.$/)
  if (match) return `不支持此清洗操作：${match[1]}。`
  match = message.match(/^Cannot apply (.*): (.*)$/)
  if (match) return `无法应用 ${match[1]}：${match[2]}`
  match = message.match(/^Choose a numeric field for outlier detection: (.*)\.$/)
  if (match) return `请选择数值字段用于异常值检测：${match[1]}。`
  match = message.match(/^The (.*) aggregation requires a numeric value field$/)
  if (match) return `${match[1]} 聚合需要数值字段。`
  match = message.match(/^Invalid regex rule for (.*): (.*)$/)
  if (match) return `${match[1]} 的正则规则无效：${match[2]}`
  match = message.match(/^(.*) dataset contains a missing or non-finite key at row (\d+)$/)
  if (match) return `${match[1]} 数据集第 ${match[2]} 行的键缺失或不是有限数值。`
  match = message.match(/^(.*) dataset contains a duplicate key at row (\d+)$/)
  if (match) return `${match[1]} 数据集第 ${match[2]} 行存在重复键。`
  match = message.match(/^Comparison key (.*) must exist in both datasets$/)
  if (match) return `对比键 ${match[1]} 必须同时存在于两个数据集中。`
  match = message.match(/^Comparison key (.*) has different types: (.*) vs (.*)\. Convert both key fields to the same type before comparing\.$/)
  if (match) return `对比键 ${match[1]} 的类型不一致：${match[2]} 与 ${match[3]}。请先将两边键字段转换为相同类型。`
  match = message.match(/^Step (\d+) must be an object\.$/)
  if (match) return `第 ${match[1]} 步必须是对象。`
  match = message.match(/^Step (\d+) needs a second input\.$/)
  if (match) return `第 ${match[1]} 步需要第二个输入。`
  match = message.match(/^Step (\d+): (.*)$/)
  if (match) return `第 ${match[1]} 步：${match[2]}`
  match = message.match(/^Another DataKit server is using workspace (.*)\.$/)
  if (match) return `另一个 DataKit 服务正在使用工作区 ${match[1]}。`
  match = message.match(/^The workspace catalog failed its integrity check: (.*)$/)
  if (match) return `工作区目录完整性检查失败：${match[1]}`
  match = message.match(/^Workspace snapshot is missing(?: or unreadable)?: (.*)$/)
  if (match) return `工作区快照 ${match[1]} 缺失或无法读取。`
  match = message.match(/^Snapshot row count does not match the catalog: (.*)$/)
  if (match) return `快照行数与目录不匹配：${match[1]}`
  match = message.match(/^Snapshot data cannot be read: (.*)$/)
  if (match) return `快照数据无法完整读取：${match[1]}`
  match = message.match(/^Snapshot checksum differs from its recorded version: (.*)$/)
  if (match) return `快照与创建时的校验值不一致：${match[1]}`
  match = message.match(/^Snapshot changed during verification: (.*)$/)
  if (match) return `核验期间快照发生变化：${match[1]}。请重试或恢复备份。`
  match = message.match(/^Snapshot column could not be read: (.*)$/)
  if (match) return `快照字段无法读取：${match[1]}`
  match = message.match(/^Snapshot schema does not match the catalog: (.*)$/)
  if (match) return `快照结构与目录不匹配：${match[1]}`
  match = message.match(/^Backup size metadata does not match (.*)\.$/)
  if (match) return `备份大小元数据与 ${match[1]} 不匹配。`
  match = message.match(/^Backup checksum does not match (.*)\.$/)
  if (match) return `备份校验和与 ${match[1]} 不匹配。`
  match = message.match(/^Unknown text encoding: (.*)$/)
  if (match) return `未知文本编码：${match[1]}`
  match = message.match(/^(.*): output field names must be unique within each dataset\.$/)
  if (match) return `${match[1]}：同一数据集中的输出字段名不能重复。`
  match = message.match(/^(.*): a mapped source field no longer exists\.$/)
  if (match) return `${match[1]}：映射的源字段已不存在。`
  match = message.match(/^Field (.*), output row (\d+) cannot be written in (.*)\. Choose another encoding\.$/)
  if (match) return `字段 ${match[1]} 的输出第 ${match[2]} 行无法使用 ${match[3]} 编码，请选择其他编码。`
  match = message.match(/^Field name (.*) cannot be written in (.*)\. Choose another encoding\.$/)
  if (match) return `字段名 ${match[1]} 无法使用 ${match[2]} 编码，请选择其他编码。`
  match = message.match(/^Cannot decode (.*) as (.*)\. Choose a different encoding\.$/)
  if (match) return `无法使用 ${match[2]} 编码读取 ${match[1]}，请选择其他编码。`
  match = message.match(/^Cannot read (.*): (.*)$/)
  if (match) return `无法读取 ${match[1]}：${match[2]}`
  match = message.match(/^Unknown export fields: (.*)$/)
  if (match) return `未知导出字段：${match[1]}`
  match = message.match(/^Some values cannot be written in (.*)\. Choose an encoding such as UTF-8\.$/)
  if (match) return `部分值无法使用 ${match[1]} 编码写入，请选择 UTF-8 等编码。`
  match = message.match(/^Cannot export (.*): (.*)$/)
  if (match) return `无法导出 ${match[1]}：${match[2]}`
  match = message.match(/^Export already exists: (.*)$/)
  if (match) return `导出目标已存在：${match[1]}`
  match = message.match(/^An XLSX worksheet supports at most (.*) data rows and (.*) columns$/)
  if (match) return `XLSX 工作表最多支持 ${match[1]} 行数据和 ${match[2]} 列。`
  match = message.match(/^SQL table names must be unique: (.*)\.$/)
  if (match) return `SQL 表名必须唯一：${match[1]}。`
  match = message.match(/^Unknown pipeline input option\(s\): (.*)\.$/)
  if (match) return `未知流水线输入选项：${match[1]}。`
  match = message.match(/^Field (.*) has more than one --column-type override\.$/)
  if (match) return `字段 ${match[1]} 设置了多个 --column-type 覆盖项。`
  match = message.match(/^Secondary pipeline binding (.*) was provided more than once\.$/)
  if (match) return `流水线副输入绑定 ${match[1]} 被重复指定。`
  match = message.match(/^Secondary input (.*) needs a source path or --bind (.*)=PATH\.$/)
  if (match) return `副输入 ${match[1]} 需要来源路径或 --bind ${match[2]}=路径。`
  match = message.match(/^The file name is too long\.$/)
  if (match) return `文件名过长。`
  match = message.match(/^(.*) must be a finite number\.?$/)
  if (match) return `${match[1]} 必须是有限数值。`
  match = message.match(/^(.*): temporal values will be written as ISO text to preserve sub-microsecond precision$/)
  if (match) return `${match[1]}：时间值将写为 ISO 文本，以保留微秒以下的精度。`
  match = message.match(/^(.*): nested temporal values will be written as text to preserve precision$/)
  if (match) return `${match[1]}：嵌套时间值将写为文本，以保留精度。`
  match = message.match(/^(.*): nanosecond durations will be written as text with an ns suffix$/)
  if (match) return `${match[1]}：纳秒时长将写为带 ns 后缀的文本。`
  match = message.match(/^(.*): the field name will be prefixed with an apostrophe to prevent spreadsheet formula execution$/)
  if (match) return `${match[1]}：字段名前会添加单引号，防止电子表格将其当作公式执行。`
  match = message.match(/^(.*): (\d+) text cell\(s\) will be prefixed with an apostrophe to prevent spreadsheet formula execution$/)
  if (match) return `${match[1]}：${match[2]} 个文本单元格前会添加单引号，防止电子表格将其当作公式执行。`
  match = message.match(/^Provide a text value for (.*)\.$/)
  if (match) return `请为 ${match[1]} 提供文本值。`
  match = message.match(/^Choose at least one field for (.*)\.$/)
  if (match) return `请为 ${match[1]} 至少选择一个字段。`
  match = message.match(/^Fields for (.*) must be distinct\.$/)
  if (match) return `${match[1]} 的字段不能重复。`
  match = message.match(/^(.*) cannot be stored in an integer field\.$/)
  if (match) return `${match[1]} 无法存入整数类型字段。`
  match = message.match(/^(.*) is not a recognized boolean value\.$/)
  if (match) return `${match[1]} 不是可识别的布尔值。`
  match = message.match(/^(.*) requires a numeric field: (.*)\.$/)
  if (match) return `${match[1]} 需要数值字段：${match[2]}。`
  match = message.match(/^Weight for (.*) cannot be negative$/)
  if (match) return `${match[1]} 的权重不能为负数。`
  match = message.match(/^Select a valid (.*) field$/)
  if (match) return `请选择有效的${match[1]}字段。`
  match = message.match(/^The workspace uses catalog schema (.*), newer than this DataKit version supports \((.*)\)\. Upgrade DataKit before opening it\.$/)
  if (match) return `工作区目录版本 ${match[1]} 比此 DataKit 支持的版本（${match[2]}）更新；请升级 DataKit 后再打开。`
  match = message.match(/^The ([\w -]+) aggregation requires a numeric value field$/)
  if (match) return `${match[1]}聚合需要数值字段。`
  match = message.match(/^Unknown field type override\(s\): (.*)\.$/)
  if (match) return `未知字段类型设置：${match[1]}。`
  match = message.match(/^Export requires accepting conversion warnings: (.*)$/)
  if (match) return `导出前请确认转换警告：${match[1]}`
  match = message.match(/^Pipeline quality gate failed: ([^;]+); minimum is (.*)\.$/)
  if (match) return `流水线未达到质量门槛：当前分数 ${match[1]}，最低要求 ${match[2]}。`
  match = message.match(/^Unknown import option\(s\): (.*)\.$/)
  if (match) return `未知导入选项：${match[1]}。`
  match = message.match(/^(selection|encoding|delimiter) must be (text|one character)\.$/)
  if (match) return `${match[1]} 必须为${match[2] === 'text' ? '文本' : '单个字符'}。`
  match = message.match(/^Comparison tolerance field (.*) must be a shared numeric non-key field\.$/)
  if (match) return `容差字段 ${match[1]} 必须是两份输入共有的数值非键字段。`
  match = message.match(/^Invalid comparison JSON on line (\d+)\.$/)
  if (match) return `第 ${match[1]} 行不是有效的对比 JSON。`
  match = message.match(/^Invalid comparison change type on line (\d+)\.$/)
  if (match) return `第 ${match[1]} 行的对比变化类型无效。`
  if (message.startsWith('SQL query failed: ')) return `SQL 查询失败：${message.slice('SQL query failed: '.length)}`
  return message
}
