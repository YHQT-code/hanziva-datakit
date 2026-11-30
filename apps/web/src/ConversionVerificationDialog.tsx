import { useEffect, useId, useRef, useState, type FormEvent } from 'react'
import { ShieldCheck } from 'lucide-react'
import { request, type Lang } from './client'
import { wrapDialogTab } from './dialogKeyboard'
import { localizeError } from './errors'

type Verification = {
  matched: boolean; filename: string; missing: string[]; unexpected: string[]
  files: {name: string; matched: boolean; actual: {bytes: number; sha256: string}; expected: {bytes: number; sha256: string; rows: number; columns: number}; structure: {status: 'matched' | 'different' | 'skipped'; rows?: number; field_names?: 'matched' | 'count_matched' | 'not_serialized'; field_types?: 'matched' | 'declared_only' | 'not_recorded'; detail?: string}}[]
}

export default function ConversionVerificationDialog({lang, onClose}: {lang: Lang; onClose: () => void}) {
  const title = useId()
  const dialog = useRef<HTMLDialogElement>(null)
  const active = useRef<AbortController | null>(null)
  const [file, setFile] = useState<File>()
  const [receipt, setReceipt] = useState<File>()
  const [result, setResult] = useState<Verification>()
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const t = (en: string, zh: string) => lang === 'zh' ? zh : en

  useEffect(() => { dialog.current?.showModal(); return () => active.current?.abort() }, [])

  function close() { active.current?.abort(); dialog.current?.close(); onClose() }
  async function verify(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!file || !receipt || busy) return
    const controller = new AbortController()
    active.current = controller
    setBusy(true); setError(''); setResult(undefined)
    try {
      if (file.size > 512 * 1024 * 1024) throw new Error(t('Choose a conversion file of 512 MiB or less.', '请选择不超过 512 MiB 的转换文件。'))
      if (receipt.size > 1024 * 1024) throw new Error(t('Choose a receipt up to 1 MiB.', '请选择不超过 1 MiB 的回执。'))
      const data = new FormData()
      data.append('file', file); data.append('receipt_json', await receipt.text())
      if (controller.signal.aborted) return
      const current = await request<Verification>('/conversion-exports/verify', data, 'POST', controller.signal)
      if (!controller.signal.aborted) setResult(current)
    } catch (reason) {
      if (!controller.signal.aborted) setError(localizeError((reason as Error).message, lang))
    } finally {
      if (!controller.signal.aborted) setBusy(false)
    }
  }

  return <dialog ref={dialog} className="dialog delivery-verification-dialog" aria-labelledby={title}
    onKeyDown={wrapDialogTab} onCancel={event => {event.preventDefault(); close()}}>
    <header><div className="dialog-icon"><ShieldCheck size={19}/></div><div>
      <h2 id={title}>{t('Verify converted files', '核验转换文件')}</h2>
      <p>{t('Choose the converted file or ZIP and its receipt. Verification runs on this device.', '选择转换文件或 ZIP，以及对应回执。核验在本机完成。')}</p>
    </div></header>
    <form onSubmit={event => void verify(event)}><div className="dialog-body delivery-verification-body">
      <label>{t('Converted file or ZIP', '转换文件或 ZIP')}<input type="file" disabled={busy}
        onChange={event => {setFile(event.currentTarget.files?.[0]); setResult(undefined); setError('')}}/></label>
      <label>{t('Conversion receipt JSON', '转换回执 JSON')}<input type="file" accept=".json,application/json" disabled={busy}
        onChange={event => {setReceipt(event.currentTarget.files?.[0]); setResult(undefined); setError('')}}/></label>
      <p>{t('Checks ZIP member names, byte counts, SHA-256 and readable rows and fields against the receipt. A single file may be renamed. Field names are checked when recorded; types are checked for Parquet only. Verification does not authenticate the sender or confirm business correctness.', '核对 ZIP 内文件名、字节数、SHA-256，以及文件中可读取的行和字段；单个文件可以重命名。回执记录字段名称时会核对名称，只有 Parquet 核对字段类型。核验不能证明发送方身份或业务内容正确。')}</p>
      {busy && <p role="status">{t('Verifying files…', '正在核验文件…')}</p>}
      {error && <p role="alert" className="error-banner">{error}</p>}
      {result && <section role="status" aria-live="polite" className="task-receipt-body">
        <strong>{result.matched ? t('Files match the receipt', '文件与回执一致') : t('Files differ from the receipt', '文件与回执不一致')}</strong>
        {result.missing.length > 0 && <p>{t('Missing', '缺少')}：{result.missing.join('、')}</p>}
        {result.unexpected.length > 0 && <p>{t('Unexpected', '多出')}：{result.unexpected.join('、')}</p>}
        <ul>{result.files.map(item => <li key={item.name}><strong>{item.name}</strong> · {item.matched ? t('Matched', '一致') : t('Different', '不一致')}
          <p>{t('Actual', '实际')}：{item.actual.bytes.toLocaleString()} B · <code>{item.actual.sha256}</code></p>
          {!item.matched && <p>{t('Receipt', '回执')}：{item.expected.bytes.toLocaleString()} B · <code>{item.expected.sha256}</code></p>}
          <p>{t('Recorded counts', '回执记录')}：{item.expected.rows.toLocaleString()} {t('rows', '行')} · {item.expected.columns.toLocaleString()} {t('fields', '个字段')}</p>
          {item.structure.status === 'matched' && <p>{item.structure.field_names === 'not_serialized'
            ? t('Row count matches. An empty JSON file does not record field names or field count.', '行数一致。空 JSON 文件不保存字段名或字段数。')
            : item.structure.field_names === 'matched' ? t('Rows and field names match.', '行数和字段名称一致。')
            : t('Row and field counts match; field names are not recorded.', '行数和字段数一致；回执未记录字段名称。')}
            {' '}{item.structure.field_types === 'matched' && t('Parquet types match.', 'Parquet 类型一致。')}
            {item.structure.field_types === 'declared_only' && t('Field types are recorded before export, not verified from this format.', '字段类型为导出前的记录，本格式未核验类型。')}</p>}
          {item.structure.status === 'different' && <p>{t('The file structure differs from the receipt.', '文件结构与回执不一致。')}</p>}
          {item.structure.status === 'skipped' && <p>{t('Structure was not checked because the file bytes differ.', '文件字节不一致，未检查结构。')}</p>}
        </li>)}</ul>
      </section>}
    </div><footer><button type="button" onClick={close}>{busy ? t('Cancel', '取消') : t('Close', '关闭')}</button>
      <button className="primary" type="submit" disabled={!file || !receipt || busy}>{t('Verify', '核验')}</button></footer></form>
  </dialog>
}
