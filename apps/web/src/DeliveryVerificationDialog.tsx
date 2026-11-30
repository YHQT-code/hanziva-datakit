import { useEffect, useId, useRef, useState, type FormEvent } from 'react'
import { ShieldCheck } from 'lucide-react'
import { request, type Lang } from './client'
import { wrapDialogTab } from './dialogKeyboard'
import { localizeError } from './errors'

type Verification = {
  manifest: {
    engine_version?: string
    run_engine_version?: string
    result_revision?: number
    inputs: Record<string, unknown>[]
    output: {path: string; bytes: number; fields: {name: string; type: string}[]}
  }
  checks: {
    rows: number
    field_names: 'matched' | 'not_serialized'
    field_types: 'matched' | 'declared_only'
    sha256: string
    expected_sha256_matched: boolean
  }
}

function record(value: unknown): Record<string, unknown> | undefined {
  return value && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : undefined
}

export default function DeliveryVerificationDialog({lang, onClose}: {lang: Lang; onClose: () => void}) {
  const title = useId()
  const dialog = useRef<HTMLDialogElement>(null)
  const active = useRef<AbortController | null>(null)
  const [file, setFile] = useState<File>()
  const [expected, setExpected] = useState('')
  const [result, setResult] = useState<Verification>()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const t = (en: string, zh: string) => lang === 'zh' ? zh : en

  useEffect(() => {
    dialog.current?.showModal()
    return () => active.current?.abort()
  }, [])

  function close() {
    active.current?.abort()
    dialog.current?.close()
    onClose()
  }

  async function verify(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!file || busy) return
    const controller = new AbortController()
    active.current = controller
    setBusy(true)
    setResult(undefined)
    setError('')
    const data = new FormData()
    data.append('file', file)
    if (expected.trim()) data.append('expected_sha256', expected.trim())
    try {
      const current = await request<Verification>('/deliveries/verify', data, 'POST', controller.signal)
      if (!controller.signal.aborted) setResult(current)
    } catch (reason) {
      if (!controller.signal.aborted) setError(localizeError((reason as Error).message, lang))
    } finally {
      if (!controller.signal.aborted) setBusy(false)
    }
  }

  const engine = result?.manifest.run_engine_version ?? result?.manifest.engine_version
  return <dialog ref={dialog} className="dialog delivery-verification-dialog" aria-labelledby={title}
    onKeyDown={wrapDialogTab} onCancel={event => {event.preventDefault(); close()}}>
    <header><div className="dialog-icon"><ShieldCheck size={19}/></div><div>
      <h2 id={title}>{t('Verify delivery ZIP', '核验交付 ZIP')}</h2>
      <p>{t('Choose a DataKit delivery ZIP up to 512 MiB. Verification runs on this device.', '选择不超过 512 MiB 的 DataKit 交付 ZIP。核验在本机完成。')}</p>
    </div></header>
    <form onSubmit={event => void verify(event)}>
      <div className="dialog-body delivery-verification-body">
        <label>{t('Delivery file', '交付文件')}<input type="file" accept=".zip,application/zip" disabled={busy} aria-label={t('Delivery file', '交付文件')}
          onChange={event => {setFile(event.currentTarget.files?.[0]); setResult(undefined); setError('')}}/></label>
        <label>{t('Expected result file SHA-256 (optional)', '预期结果文件 SHA-256（选填）')}
          <input type="text" value={expected} disabled={busy} spellCheck={false}
            onChange={event => {setExpected(event.target.value); setResult(undefined); setError('')}}/></label>
        <p>{t('Enter the checksum for the result file inside the ZIP, if supplied separately.', '如收到单独提供的校验值，请填写 ZIP 内结果文件的 SHA-256。')}</p>
        <p role="status" aria-atomic="true" className={busy || result ? undefined : 'visually-hidden'}>
          {busy ? t('Verifying delivery…', '正在核验交付…') : result && <>
            <strong>{t('Delivery verified', '交付核验通过')}</strong> · {result.checks.rows.toLocaleString()} {t('rows', '行')}
          </>}
        </p>
        {error && <p role="alert" className="error-banner">{error}</p>}
        {result && <section className="task-receipt-body" aria-label={t('Verification result', '核验结果')}>
          <p>{result.checks.expected_sha256_matched ? t('The output matches the supplied SHA-256.', '实际结果与提供的 SHA-256 一致。')
            : t('The output SHA-256 matches the manifest.', '实际结果的 SHA-256 与清单一致。')}</p>
          <code>{result.checks.sha256}</code>
          {typeof engine === 'string' && <p>{t('Recorded engine version', '记录的引擎版本')} {engine}</p>}
          {typeof result.manifest.result_revision === 'number' && <p>{t('Result revision', '结果版本')} {result.manifest.result_revision}</p>}
          <p>{result.checks.field_types === 'matched' ? t('Parquet field types match the manifest.', 'Parquet 字段类型与清单一致。')
            : t('Field types below are the logical types recorded before export.', '下列字段类型来自导出前的逻辑结构。')}
            {result.checks.field_names === 'not_serialized' && t(' The empty JSON output carries no field names.', ' 空 JSON 结果未保存字段名。')}</p>
          <div className="preview-table" tabIndex={0} role="region" aria-label={t('Delivery fields', '交付字段')}>
            <table><thead><tr><th>{t('Field', '字段')}</th><th>{t('Type', '类型')}</th></tr></thead><tbody>
              {result.manifest.output.fields.map(field => <tr key={field.name}><td>{field.name}</td><td>{field.type}</td></tr>)}
            </tbody></table>
          </div>
          <details><summary>{t('Recorded inputs', '清单记录的输入')}</summary>
            <p>{t('Input origins and accepted findings are recorded claims; this verification does not check the original inputs or sender.', '输入来源及已接受的异常是清单中的记录；本次核验不会检查原始输入或发送者身份。')}</p><ul>
            {result.manifest.inputs.map((input, index) => {
              const origin = record(input.original_import)
              const summary = record(origin?.accepted_import_findings ?? input.accepted_import_findings)
              const items = Array.isArray(summary?.items) ? summary.items.slice(0, 100).map(record).filter(item =>
                item && typeof item.column === 'string' && typeof item.kind === 'string' && typeof item.count === 'number') : []
              const names: Record<string, string> = {
                invalid_conversion: t('Conversion failures', '转换失败'), numeric_representation: t('Numeric value or spelling changed', '数值或写法发生变化'),
                json_representation: t('JSON value or structure changed', 'JSON 值或结构发生变化'), xlsx_formula_cache: t('Formula caches', '公式缓存'),
                xlsx_error_cell: t('Excel error cells', 'Excel 错误单元格'),
              }
              return <li key={index}>
              {typeof input.name === 'string' ? input.name : t(`Input ${index + 1}`, `输入 ${index + 1}`)}
              {typeof input.revision === 'number' && ` · ${t('Revision', '版本')} ${input.revision}`}
              {typeof input.sha256 === 'string' && <> · <code>{input.sha256}</code></>}
              {origin?.scope === 'root_import_only' && <p>{t('Root import only; earlier transformations and joined sources are not fully listed.', '仅列出根导入；此前的转换和关联来源并未完整列出。')}</p>}
              {origin?.scope === 'unavailable' && <p>{t('Root import information was unavailable.', '根导入信息不可用。')}</p>}
              {typeof origin?.name === 'string' && <p>{t('Original file', '原始文件')} · {origin.name}
                {typeof origin.sha256 === 'string' && <> · <code>{origin.sha256}</code></>}</p>}
              {summary && <><p>{t('Accepted import findings', '已接受的导入异常')}</p><ul>{items.map((item, itemIndex) => item && <li key={itemIndex}>
                {String(item.column)} · {names[String(item.kind)] || String(item.kind)} · {Number(item.count).toLocaleString()}
              </li>)}</ul>
                {typeof summary.omitted === 'number' && summary.omitted > 0 && <p>{t(`${summary.omitted} findings omitted from the recorded summary.`, `记录的摘要中省略了 ${summary.omitted} 条异常。`)}</p>}
                {Array.isArray(summary.items) && summary.items.length > 100 && <p>{t('Additional entries are not displayed.', '其余条目未显示。')}</p>}</>}
              {!summary && <p>{t('No import-finding summary is recorded for this input.', '此输入未记录导入异常摘要。')}</p>}
            </li>})}
          </ul></details>
        </section>}
      </div>
      <footer><button type="button" onClick={close}>{busy ? t('Cancel', '取消') : t('Close', '关闭')}</button>
        <button className="primary" type="submit" disabled={!file} aria-disabled={busy}>{t('Verify', '核验')}</button></footer>
    </form>
  </dialog>
}
