import { useEffect, useId, useRef, useState, type FormEvent } from 'react'
import { ShieldCheck } from 'lucide-react'
import { request, type Lang } from './client'
import { wrapDialogTab } from './dialogKeyboard'
import { localizeError } from './errors'

type Verification = {verified: boolean; bytes: number; sha256: string; datasets: number; versions: number;
  created_at: string | null; expected_sha256_matched: boolean; snapshot_data: 'readable' | 'not_checked'; snapshots_read: number;
  recorded_snapshot_checksums: number; unrecorded_snapshot_checksums: number}

export default function BackupVerificationDialog({lang, onClose}: {lang: Lang; onClose: () => void}) {
  const title = useId()
  const dialog = useRef<HTMLDialogElement>(null)
  const active = useRef<AbortController | null>(null)
  const [file, setFile] = useState<File>()
  const [expected, setExpected] = useState('')
  const [deep, setDeep] = useState(false)
  const [result, setResult] = useState<Verification>()
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const t = (en: string, zh: string) => lang === 'zh' ? zh : en

  useEffect(() => { dialog.current?.showModal(); return () => active.current?.abort() }, [])
  function close() { active.current?.abort(); dialog.current?.close(); onClose() }

  async function verify(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!file || busy) return
    const controller = new AbortController()
    active.current = controller
    setBusy(true); setError(''); setResult(undefined)
    try {
      if (file.size > 50 * 1024 ** 3) throw new Error(t('Choose a backup of 50 GiB or less.', '请选择不超过 50 GiB 的备份。'))
      const data = new FormData()
      data.append('file', file)
      if (expected.trim()) data.append('expected_sha256', expected.trim())
      if (deep) data.append('deep', 'true')
      const current = await request<Verification>('/workspace/backups/verify', data, 'POST', controller.signal)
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
      <h2 id={title}>{t('Verify workspace backup', '核验工作区备份')}</h2>
      <p>{t('Check the archive without replacing the current workspace.', '核验备份，不替换当前工作区。')}</p>
    </div></header>
    <form onSubmit={event => void verify(event)}><div className="dialog-body delivery-verification-body">
      <label>{t('Workspace backup ZIP', '工作区备份 ZIP')}<input type="file" accept=".zip,application/zip" disabled={busy}
        onChange={event => {setFile(event.currentTarget.files?.[0]); setResult(undefined); setError('')}}/></label>
      <label>{t('Expected backup SHA-256 (optional)', '预期备份 SHA-256（选填）')}<input value={expected} disabled={busy} spellCheck={false}
        onChange={event => {setExpected(event.target.value); setResult(undefined); setError('')}}/></label>
      <label className="tool-checkbox"><input type="checkbox" checked={deep} disabled={busy} onChange={event => {setDeep(event.target.checked); setResult(undefined)}}/>
        {t('Read all snapshot data (slower)', '完整读取全部快照数据（耗时更长）')}</label>
      <p>{t('Verification runs locally and needs temporary disk space for the uploaded file and extracted workspace. Full reading checks page checksums when present. Neither mode authenticates the sender or confirms business correctness.', '核验在本机进行，需要临时空间保存上传文件和解包后的工作区。完整读取时会检查存在的数据页校验值；两种方式均不能证明发送方身份或业务内容正确。')}</p>
      {busy && <p role="status">{t('Verifying backup. This may take time for a large workspace…', '正在核验备份，大型工作区可能需要较长时间…')}</p>}
      {error && <p role="alert" className="error-banner">{error}</p>}
      {result && <section role="status" className="task-receipt-body">
        <strong>{t('Backup verified', '备份核验通过')}</strong>
        <p>{result.datasets.toLocaleString()} {t('datasets', '个数据集')} · {result.versions.toLocaleString()} {t('snapshots', '个快照')} · {result.bytes.toLocaleString()} B</p>
        <p>{t(`Creation checksums matched for ${result.recorded_snapshot_checksums.toLocaleString()} snapshots.`, `${result.recorded_snapshot_checksums.toLocaleString()} 个快照与创建时的校验值一致。`)}
          {result.unrecorded_snapshot_checksums > 0 && t(` ${result.unrecorded_snapshot_checksums.toLocaleString()} older snapshots have no recorded creation checksum.`, ` 另有 ${result.unrecorded_snapshot_checksums.toLocaleString()} 个旧快照没有创建时的校验值。`)}</p>
        <p>{result.snapshot_data === 'readable'
          ? t(`All data was read for ${result.snapshots_read.toLocaleString()} snapshots.`, `已完整读取 ${result.snapshots_read.toLocaleString()} 个快照的数据。`)
          : t('Snapshot metadata was checked; data pages were not fully read.', '已检查快照元数据；未完整读取数据页。')}</p>
        {result.created_at && <p>{t('Created', '创建时间')}：{result.created_at}</p>}
        <p>{result.expected_sha256_matched ? t('Matches the supplied checksum.', '与提供的校验值一致。') : t('Backup SHA-256:', '备份 SHA-256：')} <code>{result.sha256}</code></p>
      </section>}
    </div><footer><button type="button" onClick={close}>{busy ? t('Cancel', '取消') : t('Close', '关闭')}</button>
      <button className="primary" type="submit" disabled={!file || busy}>{t('Verify', '核验')}</button></footer></form>
  </dialog>
}
