import { useEffect, useId, useRef, useState } from 'react'
import { History, LoaderCircle } from 'lucide-react'
import { request, type Dataset, type Lang } from './client'
import { wrapDialogTab } from './dialogKeyboard'
import { localizeError } from './errors'

type Plan = {
  datasets: {id: string; name: string; snapshot_count: number; bytes: number}[]
  snapshot_count: number
  bytes: number
  preview_token: string
}
type Outcome = {removed_files: number; removed_bytes: number; pending_files: number; pending_bytes: number}
type Props = {
  datasets: Dataset[]
  selected?: string
  pendingFiles: number
  lang: Lang
  onClose: () => void
  onCleaned: (datasets: Dataset[]) => void
}

export default function HistoryCleanupDialog({datasets, selected, pendingFiles, lang, onClose, onCleaned}: Props) {
  const t = (en: string, zh: string) => lang === 'zh' ? zh : en
  const [datasetId, setDatasetId] = useState(selected ?? '')
  const [keep, setKeep] = useState('10')
  const [plan, setPlan] = useState<Plan>()
  const [outcome, setOutcome] = useState<Outcome>()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const modal = useRef<HTMLDialogElement>(null)
  const title = useId()
  const keepCount = Number(keep)
  const valid = keep.trim() !== '' && Number.isInteger(keepCount) && keepCount >= 0 && keepCount <= 1000
  const options = {dataset_id: datasetId || null, keep_undo: keepCount}
  const path = '/workspace/history/cleanup'
  const pending = outcome?.pending_files ?? pendingFiles

  useEffect(() => { modal.current?.showModal() }, [])

  function bytesLabel(bytes: number) {
    const unit = bytes >= 1024 ** 3 ? 'GiB' : bytes >= 1024 ** 2 ? 'MiB' : bytes >= 1024 ? 'KiB' : 'B'
    const factor = {GiB: 1024 ** 3, MiB: 1024 ** 2, KiB: 1024, B: 1}[unit]
    return `${(bytes / factor).toLocaleString(undefined, {maximumFractionDigits: 2})} ${unit}`
  }

  function resetPlan() {
    setPlan(undefined)
    setError('')
  }

  async function preview() {
    setBusy(true)
    resetPlan()
    try {
      setPlan(await request<Plan>(path + '/preview', options))
    } catch (reason) {
      setError(localizeError((reason as Error).message, lang))
    } finally {
      setBusy(false)
    }
  }

  async function apply() {
    if (!plan?.snapshot_count) return
    setBusy(true)
    setError('')
    try {
      const result = await request<Outcome & {updated_datasets: Dataset[]}>(path, {...options, preview_token: plan.preview_token})
      setOutcome(result)
      onCleaned(result.updated_datasets)
    } catch (reason) {
      setError(localizeError((reason as Error).message, lang))
    } finally {
      setPlan(undefined)
      setBusy(false)
    }
  }

  async function retry() {
    setBusy(true)
    setError('')
    try {
      setOutcome(await request<Outcome>(path + '/retry', {}))
    } catch (reason) {
      setError(localizeError((reason as Error).message, lang))
    } finally {
      setBusy(false)
    }
  }

  function closeDialog() {
    modal.current?.close()
    onClose()
  }

  return <dialog ref={modal} className="dialog history-cleanup-dialog" aria-labelledby={title} onKeyDown={wrapDialogTab}
    onCancel={event => {event.preventDefault(); if (!busy) closeDialog()}}>
    <header><div className="dialog-icon"><History size={19}/></div><div>
      <h2 id={title}>{t('Clean up undo snapshots', '清理撤销快照')}</h2>
      <p>{t('Preview older undo snapshots before removing them.', '先预览可清理的旧撤销快照，再确认删除。')}</p>
    </div></header>
    <div className="dialog-body">
      <div className="form-row">
        <label>{t('Dataset', '数据集')}<select value={datasetId} disabled={busy} onChange={event => {setDatasetId(event.target.value); resetPlan()}}>
          <option value="">{t('Whole workspace', '整个工作区')}</option>
          {datasets.map(dataset => <option key={dataset.id} value={dataset.id}>{dataset.name}</option>)}
        </select></label>
        <label>{t('Undo snapshots to keep per dataset', '每个数据集保留的撤销快照数')}
          <input type="number" min={0} max={1000} step={1} value={keep} disabled={busy} onChange={event => {setKeep(event.target.value); resetPlan()}} />
        </label>
      </div>
      <p>{t('Current and redo snapshots, import sources and operation records are kept. Removed snapshots require a backup to restore.',
        '保留当前快照、重做快照、导入来源和操作记录。已删除的快照只能从备份恢复。')}</p>
      {error && <p className="error-banner" role="alert">{error}</p>}
      {busy && <p className="inline-status" role="status"><LoaderCircle className="spin" size={15}/>{t('Working…', '处理中…')}</p>}
      {plan && <div>
        <p role="status">{plan.snapshot_count
          ? t(`${plan.snapshot_count} snapshots can be removed, freeing ${bytesLabel(plan.bytes)}.`, `可删除 ${plan.snapshot_count} 个快照，预计释放 ${bytesLabel(plan.bytes)}。`)
          : t('No older undo snapshots match these settings.', '没有符合条件的旧撤销快照。')}</p>
        {plan.datasets.length > 0 && <div className="preview-table"><table>
          <thead><tr><th>{t('Dataset', '数据集')}</th><th>{t('Snapshots to remove', '将删除的快照')}</th><th>{t('Size', '大小')}</th></tr></thead>
          <tbody>{plan.datasets.map(dataset => <tr key={dataset.id}>
            <td title={dataset.name}>{dataset.name}</td><td>{dataset.snapshot_count}</td><td>{bytesLabel(dataset.bytes)}</td>
          </tr>)}</tbody>
        </table></div>}
      </div>}
      {outcome && <p role="status">{t(`Removed ${outcome.removed_files} files and freed ${bytesLabel(outcome.removed_bytes)}.`,
        `已删除 ${outcome.removed_files} 个文件，释放 ${bytesLabel(outcome.removed_bytes)}。`)}</p>}
      {pending > 0 && <div className="inline-status" role="status">
        {t(`${pending} confirmed files are still pending.`, `有 ${pending} 个已确认的文件尚未清理。`)}
        <button disabled={busy} onClick={() => void retry()}>{t('Retry pending files', '重试待清理文件')}</button>
      </div>}
    </div>
    <footer>
      <button disabled={busy} onClick={closeDialog}>{t('Close', '关闭')}</button>
      <button disabled={busy || !valid} className={plan?.snapshot_count ? undefined : 'primary'} onClick={() => void preview()}>{t('Preview cleanup', '预览清理')}</button>
      {plan?.snapshot_count ? <button className="danger" disabled={busy} onClick={() => void apply()}>
        {t(`Remove ${plan.snapshot_count} snapshots`, `删除 ${plan.snapshot_count} 个快照`)}
      </button> : null}
    </footer>
  </dialog>
}
