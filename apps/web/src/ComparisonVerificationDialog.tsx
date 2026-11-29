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
}
type ChangeSummary = {rows: number; counts: {added: number; removed: number; modified: number}}

export default function ComparisonVerificationDialog({lang, onClose}: {lang: Lang; onClose: () => void}) {
  const title = useId()
  const dialog = useRef<HTMLDialogElement>(null)
  const active = useRef<AbortController | null>(null)
  const [file, setFile] = useState<File>()
  const [receipt, setReceipt] = useState<File>()
  const [result, setResult] = useState<Verification>()
  const [summary, setSummary] = useState<ChangeSummary>()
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
    if (!file || !receipt || busy) return
    const controller = new AbortController()
    active.current = controller
    setBusy(true); setResult(undefined); setSummary(undefined); setError('')
    try {
      if (file.size > 512 * 1024 * 1024) throw new Error(t('Choose a comparison export of 512 MiB or less.', '请选择不超过 512 MiB 的对比导出文件。'))
      if (receipt.size > 1024 * 1024) throw new Error(t('Choose a receipt up to 1 MiB.', '请选择不超过 1 MiB 的回执。'))
      const receiptText = await receipt.text()
      if (controller.signal.aborted) return
      const data = new FormData()
      data.append('file', file)
      data.append('receipt_json', receiptText)
      const current = await request<Verification>('/comparison-exports/verify', data, 'POST', controller.signal)
      if (!controller.signal.aborted) setResult(current)
    } catch (reason) {
      if (!controller.signal.aborted) setError(localizeError((reason as Error).message, lang))
    } finally {
      if (!controller.signal.aborted) setBusy(false)
    }
  }

  async function summarize() {
    if (!file || busy) return
    const controller = new AbortController()
    active.current = controller
    setBusy(true); setResult(undefined); setSummary(undefined); setError('')
    try {
      if (file.size > 512 * 1024 * 1024) throw new Error(t('Choose a comparison export of 512 MiB or less.', '请选择不超过 512 MiB 的对比导出文件。'))
      const data = new FormData()
      data.append('file', file)
      const current = await request<ChangeSummary>('/comparison-exports/summarize', data, 'POST', controller.signal)
      if (!controller.signal.aborted) setSummary(current)
    } catch (reason) {
      if (!controller.signal.aborted) setError(localizeError((reason as Error).message, lang))
    } finally {
      if (!controller.signal.aborted) setBusy(false)
    }
  }

  return <dialog ref={dialog} className="dialog delivery-verification-dialog" aria-labelledby={title}
    onKeyDown={wrapDialogTab} onCancel={event => {event.preventDefault(); close()}}>
    <header><div className="dialog-icon"><ShieldCheck size={19}/></div><div>
      <h2 id={title}>{t('Verify or count comparison export', '核验或统计对比导出')}</h2>
      <p>{t('Choose a JSONL file to count changes. Add its export receipt to verify the file. Processing runs on this device.', '选择 JSONL 文件统计变化；选择导出回执可核验文件。处理在本机完成。')}</p>
    </div></header>
    <form onSubmit={event => void verify(event)}>
      <div className="dialog-body delivery-verification-body">
        <label>{t('Comparison JSONL', '对比 JSONL 文件')}<input type="file" accept=".jsonl,.ndjson,application/x-ndjson" disabled={busy}
          onChange={event => {setFile(event.currentTarget.files?.[0]); setResult(undefined); setSummary(undefined); setError('')}}/></label>
        <label>{t('Export receipt JSON', '导出回执 JSON')}<input type="file" accept=".json,application/json" disabled={busy}
          onChange={event => {setReceipt(event.currentTarget.files?.[0]); setResult(undefined); setSummary(undefined); setError('')}}/></label>
        <p>{t('A match checks file bytes, size and row count against the receipt. It does not authenticate the sender or prove the data is correct.', '一致表示文件哈希、大小和行数与回执相符；这不验证发送方身份，也不证明数据本身正确。')}</p>
        {busy && <p role="status">{t('Processing file…', '正在处理文件…')}</p>}
        {error && <p className="error-banner" role="alert">{error}</p>}
        {result && <section role="status" aria-live="polite"><strong>{result.matched ? t('File matches receipt', '文件与回执一致') : t('File differs from receipt', '文件与回执不一致')}</strong>
          <p>{t('Receipt file name', '回执文件名')}：{result.filename}</p>
          <p>{t('Actual', '实际')}：{result.actual.rows.toLocaleString()} {t('rows', '行')} · {result.actual.bytes.toLocaleString()} {t('bytes', '字节')} · <code>{result.actual.sha256}</code></p>
          <p>{t('Receipt', '回执')}：{result.expected.rows.toLocaleString()} {t('rows', '行')} · {result.expected.bytes.toLocaleString()} {t('bytes', '字节')} · <code>{result.expected.sha256}</code></p>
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
