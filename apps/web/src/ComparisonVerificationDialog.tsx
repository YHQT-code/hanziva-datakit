import { useEffect, useId, useRef, useState, type FormEvent } from 'react'
import { ShieldCheck } from 'lucide-react'
import { request, type Lang } from './client'
import { wrapDialogTab } from './dialogKeyboard'
import { localizeError } from './errors'

type Verification = {
  matched: boolean
  filename: string
  expected: {sha256: string; bytes: number; rows: number}
  actual: {sha256: string; bytes: number; rows: number}
  counts?: ChangeSummary['counts']
  receipt_engine_version?: string | null
  current_engine_version?: string
  engine_identity?: {source_match: boolean | null; environment_match: boolean | null; recorded: {source_sha256?: string} | null; current: {source_sha256?: string | null}}
  schema_matched?: boolean | null
  file_matched?: boolean
  import_diagnostics?: {source?: string; column?: string; invalid_count?: number; message?: string; kind?: string}[]
}
type ChangeSummary = {rows: number; counts: {added: number; removed: number; modified: number}}
type SourceHint = {name?: string; sha256?: string}

function sourceNames(document: {
  replay?: {nodes?: {kind: string; source?: SourceHint}[]};
  input_versions?: {snapshot_position: number; import_source?: SourceHint}[];
} | null) {
  const nodes = document?.replay?.nodes
  const inputs = document?.input_versions
  const origins = Array.isArray(nodes) ? nodes.filter(node => node?.kind === 'source').map(node => node.source)
    : Array.isArray(inputs) && inputs.every(input => input?.snapshot_position === 0) ? inputs.map(input => input.import_source) : []
  const names = new Map<string, string>()
  for (const origin of origins) {
    if (typeof origin?.sha256 === 'string' && typeof origin.name === 'string') names.set(origin.sha256, origin.name)
  }
  return [...names.values()]
}

export default function ComparisonVerificationDialog({lang, onClose}: {lang: Lang; onClose: () => void}) {
  const title = useId()
  const dialog = useRef<HTMLDialogElement>(null)
  const active = useRef<AbortController | null>(null)
  const [file, setFile] = useState<File>()
  const [receipt, setReceipt] = useState<File>()
  const [sources, setSources] = useState<File[]>([])
  const [schemaFile, setSchemaFile] = useState<File>()
  const [schemaResult, setSchemaResult] = useState<{matched: boolean; expected: string; actual: string}>()
  const [reviewFile, setReviewFile] = useState<File>()
  const [reviewResult, setReviewResult] = useState<{matched: boolean; expected: string; actual: string; input_reviews: {side: string; snapshot_position: number; root_import: {scope: string; name?: string; accepted_import_findings?: {items?: {kind: string; column: string; count: number}[]; omitted?: number}}}[]}>()
  const [expectedSources, setExpectedSources] = useState<string[]>([])
  const [result, setResult] = useState<Verification>()
  const [summary, setSummary] = useState<ChangeSummary>()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const t = (en: string, zh: string) => lang === 'zh' ? zh : en
  const findingNames: Record<string, string> = {
    invalid_conversion: t('Conversion failures', '转换失败'), numeric_representation: t('Numeric value or spelling changed', '数值或写法发生变化'),
    json_representation: t('JSON value or structure changed', 'JSON 值或结构发生变化'), xlsx_formula_cache: t('Formula caches', '公式缓存'),
    xlsx_error_cell: t('Excel error cells', 'Excel 错误单元格'),
  }

  useEffect(() => {
    dialog.current?.showModal()
    return () => active.current?.abort()
  }, [])

  useEffect(() => {
    let current = true
    if (receipt && receipt.size <= 1024 * 1024) {
      void receipt.text().then(text => { if (current) setExpectedSources(sourceNames(JSON.parse(text))) }).catch(() => {})
    }
    return () => { current = false }
  }, [receipt])

  function close() {
    active.current?.abort()
    dialog.current?.close()
    onClose()
  }

  async function perform(work: (signal: AbortSignal) => Promise<void>) {
    if (busy) return
    const controller = new AbortController()
    active.current = controller
    setBusy(true); setResult(undefined); setSummary(undefined); setSchemaResult(undefined); setReviewResult(undefined); setError('')
    try {
      await work(controller.signal)
    } catch (reason) {
      if (!controller.signal.aborted) setError(localizeError((reason as Error).message, lang))
    } finally {
      if (!controller.signal.aborted) setBusy(false)
    }
  }

  async function verify(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!file || !receipt) return
    await perform(async signal => {
      if (file.size > 512 * 1024 * 1024) throw new Error(t('Choose a comparison export of 512 MiB or less.', '请选择不超过 512 MiB 的对比导出文件。'))
      if (receipt.size > 1024 * 1024) throw new Error(t('Choose a receipt up to 1 MiB.', '请选择不超过 1 MiB 的回执。'))
      const data = new FormData()
      data.append('file', file)
      data.append('receipt_json', await receipt.text())
      if (signal.aborted) return
      const current = await request<Verification>('/comparison-exports/verify', data, 'POST', signal)
      if (!signal.aborted) setResult(current)
    })
  }

  async function summarize() {
    if (!file) return
    await perform(async signal => {
      if (file.size > 512 * 1024 * 1024) throw new Error(t('Choose a comparison export of 512 MiB or less.', '请选择不超过 512 MiB 的对比导出文件。'))
      const data = new FormData()
      data.append('file', file)
      const current = await request<ChangeSummary>('/comparison-exports/summarize', data, 'POST', signal)
      if (!signal.aborted) setSummary(current)
    })
  }

  async function reproduce() {
    if (!receipt || !sources.length) return
    await perform(async signal => {
      if (receipt.size > 1024 * 1024) throw new Error(t('Choose a receipt up to 1 MiB.', '请选择不超过 1 MiB 的回执。'))
      if (sources.reduce((total, source) => total + source.size, 0) > 1024 ** 3) {
        throw new Error(t('Choose original files totalling at most 1 GiB.', '原始文件合计不得超过 1 GiB。'))
      }
      const data = new FormData()
      data.append('receipt_json', await receipt.text())
      if (signal.aborted) return
      for (const source of sources) data.append('files', source)
      const current = await request<Verification>('/comparison-exports/reproduce', data, 'POST', signal)
      if (!signal.aborted) setResult(current)
    })
  }

  async function verifySchema() {
    if (!receipt || !schemaFile) return
    await perform(async signal => {
      if (receipt.size > 1024 * 1024) throw new Error(t('Choose a receipt up to 1 MiB.', '请选择不超过 1 MiB 的回执。'))
      if (schemaFile.size > 512 * 1024 * 1024) throw new Error(t('Choose a comparison input schema of 512 MiB or less.', '请选择不超过 512 MiB 的输入字段类型文件。'))
      const data = new FormData()
      data.append('file', schemaFile); data.append('receipt_json', await receipt.text())
      if (signal.aborted) return
      const current = await request<{matched: boolean; expected: string; actual: string}>('/comparison-exports/verify-schema', data, 'POST', signal)
      if (!signal.aborted) setSchemaResult(current)
    })
  }

  async function verifyReview() {
    if (!receipt || !reviewFile) return
    await perform(async signal => {
      if (receipt.size > 1024 * 1024 || reviewFile.size > 1024 * 1024) throw new Error(t('Choose files up to 1 MiB each.', '请选择各不超过 1 MiB 的文件。'))
      const data = new FormData()
      data.append('file', reviewFile); data.append('receipt_json', await receipt.text())
      if (signal.aborted) return
      const current = await request<NonNullable<typeof reviewResult>>('/comparison-exports/verify-input-review', data, 'POST', signal)
      if (!signal.aborted) setReviewResult(current)
    })
  }

  return <dialog ref={dialog} className="dialog delivery-verification-dialog" aria-labelledby={title}
    onKeyDown={wrapDialogTab} onCancel={event => {event.preventDefault(); close()}}>
    <header><div className="dialog-icon"><ShieldCheck size={19}/></div><div>
      <h2 id={title}>{t('Verify or count comparison export', '核验或统计对比导出')}</h2>
      <p>{t('Use a JSONL file to count or verify changes. Use its receipt and the original files to reproduce them on this device.', '可统计或核验 JSONL 中的变化，也可用回执和原始文件在本机复算。')}</p>
    </div></header>
    <form onSubmit={event => void verify(event)}>
      <div className="dialog-body delivery-verification-body">
        <label>{t('Comparison JSONL', '对比 JSONL 文件')}<input type="file" accept=".jsonl,.ndjson,application/x-ndjson" disabled={busy}
          onChange={event => {setFile(event.currentTarget.files?.[0]); setResult(undefined); setSummary(undefined); setError('')}}/></label>
        <label>{t('Export receipt JSON', '导出回执 JSON')}<input type="file" accept=".json,application/json" disabled={busy}
          onChange={event => {setReceipt(event.currentTarget.files?.[0]); setExpectedSources([]); setResult(undefined); setSummary(undefined); setSchemaResult(undefined); setReviewResult(undefined); setError('')}}/></label>
        <details>
          <summary>{t('Verify input field types', '核验输入字段类型')}</summary>
          <p>{t('Select the field types file downloaded from task history and the export receipt.', '选择从任务历史下载的输入字段类型文件与导出回执。')}</p>
          <label>{t('Input field types JSON', '输入字段类型 JSON')}<input type="file" accept=".json,application/json" disabled={busy} onChange={event => {setSchemaFile(event.currentTarget.files?.[0]); setSchemaResult(undefined)}}/></label>
          <button type="button" disabled={busy || !receipt || !schemaFile} onClick={() => void verifySchema()}>{t('Verify field types', '核验字段类型')}</button>
        </details>
        <details>
          <summary>{t('Verify input import review', '核验输入导入复核记录')}</summary>
          <p>{t('Select the review downloaded from task history and its export receipt.', '选择从任务历史下载的导入复核记录及对应导出回执。')}</p>
          <label>{t('Input import review JSON', '输入导入复核记录 JSON')}<input type="file" accept=".json,application/json" disabled={busy} onChange={event => {setReviewFile(event.currentTarget.files?.[0]); setReviewResult(undefined)}}/></label>
          <button type="button" disabled={busy || !receipt || !reviewFile} onClick={() => void verifyReview()}>{t('Verify import review', '核验导入复核记录')}</button>
        </details>
        <details>
          <summary>{t('Reproduce from original files', '从原始文件复算')}</summary>
          {expectedSources.length > 0 && <ul>{expectedSources.map((name, index) => <li key={index}>{name}</li>)}</ul>}
          <label>{t('Original input files', '原始输入文件')}<input type="file" multiple disabled={busy}
            onChange={event => {setSources(Array.from(event.currentTarget.files || [])); setResult(undefined); setSummary(undefined); setError('')}} /></label>
          <div className="tool-actions"><button type="button" disabled={busy || !receipt || !sources.length} onClick={() => void reproduce()}>{t('Reproduce comparison', '复算对比')}</button></div>
        </details>
        {busy && <p role="status">{t('Processing file…', '正在处理文件…')}</p>}
        {error && <p className="error-banner" role="alert">{error}</p>}
        {result && <section role="status" aria-live="polite"><strong>{result.counts
          ? result.matched ? t('Reproduced changes match the receipt', '复算明细与回执一致') : t('Reproduced changes differ from the receipt', '复算明细与回执不一致')
          : result.matched ? t('File matches receipt', '文件与回执一致') : t('File differs from receipt', '文件与回执不一致')}</strong>
          <p>{t('Receipt file name', '回执文件名')}：{result.filename}</p>
          <p>{t('Actual', '实际')}：{result.actual.rows.toLocaleString()} {t('rows', '行')} · {result.actual.bytes.toLocaleString()} {t('bytes', '字节')} · <code>{result.actual.sha256}</code></p>
          <p>{t('Receipt', '回执')}：{result.expected.rows.toLocaleString()} {t('rows', '行')} · {result.expected.bytes.toLocaleString()} {t('bytes', '字节')} · <code>{result.expected.sha256}</code></p>
          {result.counts && <p>{t('Added', '新增')} {result.counts.added} · {t('Removed', '删除')} {result.counts.removed} · {t('Modified', '修改')} {result.counts.modified}</p>}
          {result.counts && <p>{t('Recorded DataKit version', '回执记录的 DataKit 版本')}：{result.receipt_engine_version || t('Unknown', '未知')} · {t('Current version', '当前版本')}：{result.current_engine_version || t('Unknown', '未知')}</p>}
          {result.counts && <p>{t('Reproduced change file', '复算明细文件')}：{result.file_matched ? t('matches the receipt', '与回执一致') : t('differs from the receipt', '与回执不一致')}</p>}
          {result.counts && <p>{t('Reproduced input field types', '复算输入字段类型')}：{result.schema_matched === true ? t('match', '一致') : result.schema_matched === false ? t('differ', '不同') : t('not recorded in this receipt', '此回执未记录')}</p>}
          {result.counts && result.receipt_engine_version !== result.current_engine_version && <p>{t('The recorded and current versions differ or are unknown. Review the reproduced result and, when available, repeat with the recorded version.', '回执版本与当前版本不同或未知。请复核复算结果，并在可用时使用回执记录的版本重试。')}</p>}
          {result.counts && <p>{t('Engine source fingerprint', '引擎源码指纹')}：{result.engine_identity?.source_match === true ? t('matches', '一致') : result.engine_identity?.source_match === false ? t('differs', '不同') : t('unavailable', '不可用')} · {t('Python and selected dependencies', 'Python 与所列依赖')}：{result.engine_identity?.environment_match === true ? t('match', '一致') : result.engine_identity?.environment_match === false ? t('differ', '不同') : t('unavailable', '不可用')}。{t('This compares recorded metadata; it does not authenticate the sender or prove the execution environment.', '这只比较记录的元数据，不能证明发送方身份或实际运行环境。')}</p>}
          {!!result.import_diagnostics?.length && <details>
            <summary>{t('Import findings', '导入诊断')} ({result.import_diagnostics.length})</summary>
            <p>{t('The original import settings accepted these findings. Review them with the source files.', '原始导入设置接受了以下诊断，请结合源文件复核。')}</p>
            <ul>{result.import_diagnostics.map((finding, index) => <li key={index}>
              {[finding.source, finding.column, finding.message || finding.kind, finding.invalid_count === undefined ? undefined : t(`${finding.invalid_count} invalid values`, `${finding.invalid_count} 个无效值`)].filter(Boolean).join(' · ')}
            </li>)}</ul>
          </details>}
        </section>}
        {schemaResult && <section role="status"><strong>{schemaResult.matched ? t('Field types match the receipt', '字段类型与回执一致') : t('Field types do not match the receipt', '字段类型与回执不一致')}</strong><p>{t('Calculated digest', '计算的摘要')}：<code>{schemaResult.actual}</code></p><p>{t('Receipt digest', '回执摘要')}：<code>{schemaResult.expected}</code></p><p>{t('This does not authenticate the sender.', '这不能验证发送方身份。')}</p></section>}
        {reviewResult && <section role="status"><strong>{reviewResult.matched ? t('Import review matches the receipt', '导入复核记录与回执一致') : t('Import review differs from the receipt', '导入复核记录与回执不一致')}</strong>
          <p>{t('Calculated digest', '计算的摘要')}：<code>{reviewResult.actual}</code></p><p>{t('Receipt digest', '回执摘要')}：<code>{reviewResult.expected}</code></p>
          <p>{t('This checks recorded metadata, not original files, business decisions or sender identity.', '此处仅核对记录的元数据，不验证原文件、业务决定或发送方身份。')}</p>
          {reviewResult.input_reviews.map((review, index) => <div key={index}><p>{review.side === 'old' ? t('Original input', '原始输入') : t('New input', '新版输入')} · {t('Snapshot step', '快照步骤')} {review.snapshot_position} · {review.root_import.name || t('Source unavailable', '来源不可用')}</p>
            {review.root_import.scope === 'root_import_only' && <p>{t('Root import only; earlier joined sources are not fully listed.', '仅包含根导入，未完整列出之前的关联来源。')}</p>}
            {review.root_import.scope === 'unavailable' && <p>{t('Root import information was unavailable.', '根导入信息不可用。')}</p>}
            {Array.isArray(review.root_import.accepted_import_findings?.items) && <ul>{review.root_import.accepted_import_findings.items.slice(0, 100).map((item, itemIndex) => <li key={itemIndex}>{item.column} · {findingNames[item.kind] || t('Other finding', '其他异常')} · {item.count.toLocaleString()}</li>)}</ul>}
            {typeof review.root_import.accepted_import_findings?.omitted === 'number' && review.root_import.accepted_import_findings.omitted > 0 && <p>{t(`${review.root_import.accepted_import_findings.omitted} findings omitted.`, `省略 ${review.root_import.accepted_import_findings.omitted} 条异常。`)}</p>}
          </div>)}
        </section>}
        {summary && <section role="status" aria-live="polite"><strong>{t('Counts from this file', '文件中的变化统计')}</strong>
          <p>{t('Added', '新增')}：{summary.counts.added.toLocaleString()} · {t('Removed', '删除')}：{summary.counts.removed.toLocaleString()} · {t('Modified', '修改')}：{summary.counts.modified.toLocaleString()} · {t('Total', '合计')}：{summary.rows.toLocaleString()}</p>
          <p>{t('Counts do not verify file completeness or sender identity.', '统计不验证文件是否完整或发送方身份。')}</p>
        </section>}
      </div>
      <footer><button type="button" onClick={close}>{t('Close', '关闭')}</button>
        <button type="button" disabled={!file || busy} onClick={() => void summarize()}>{t('Count changes', '统计变化')}</button>
        <button className="primary" type="submit" disabled={!file || !receipt || busy}>{t('Verify', '核验')}</button></footer>
    </form>
  </dialog>
}
