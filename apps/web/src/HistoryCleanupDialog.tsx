import { useEffect, useId, useRef, useState } from 'react'
import { History, LoaderCircle } from 'lucide-react'
import { request, type Dataset, type Lang } from './client'
import { wrapDialogTab } from './dialogKeyboard'
import { localizeError } from './errors'

type Plan = {
  datasets: {id: string; name: string; snapshot_count: number; bytes: number}[]
  snapshot_count: number
  bytes: number
  affected_task_count: number
  affected_tasks: {id: string; kind: 'pipeline' | 'conversion' | 'comparison_export'}[]
  affected_review_count: number
  affected_reviews: {dataset_id: string; dataset_name: string; history_position: number; pipeline_step: number | null; affected_inputs: string[]}[]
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
      <p>{t('Removing an input snapshot can also prevent rebuilding duplicate decision reports in dataset history, including reports for pipelines using that input. Download needed reports or keep a backup first.',
        '清理输入快照也可能导致数据集历史中的重复记录决定明细无法重建，包括使用该输入的流水线明细。请先下载需要的明细或保留备份。')}</p>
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
        {plan.affected_task_count > 0 && <div className="error-banner" role="status">
          <p>{t(`${plan.affected_task_count} completed tasks depend on snapshots in this plan. Their files may no longer be recoverable from task history; their receipts remain. Save needed files or keep more snapshots before continuing.`, `此方案中的快照被 ${plan.affected_task_count} 个已完成任务引用。清理后可能无法从任务历史恢复这些文件；回执仍会保留。继续前请保存所需文件或增加保留的快照数。`)}</p>
          <details><summary>{t('Affected tasks', '受影响任务')} ({Math.min(plan.affected_task_count, plan.affected_tasks.length)} / {plan.affected_task_count})</summary>
            <ul>{plan.affected_tasks.map(task => <li key={task.id}>{task.kind === 'pipeline' ? t('Pipeline', '流水线') : task.kind === 'conversion' ? t('Conversion', '格式转换') : t('Comparison export', '对比导出')} · <code>{task.id}</code></li>)}</ul>
          </details>
        </div>}
        {plan.affected_review_count > 0 && <div className="error-banner" role="status">
          <p>{t(`${plan.affected_review_count} duplicate decision reports may no longer be recoverable after this cleanup. Download them or keep the inputs in a backup.`, `清理后可能无法重建 ${plan.affected_review_count} 份重复记录决定明细。请先下载明细或备份相关输入。`)}</p>
          <details><summary>{t('Affected decision reports', '受影响的决定明细')} ({Math.min(plan.affected_review_count, plan.affected_reviews.length)} / {plan.affected_review_count})</summary>
            <ul>{plan.affected_reviews.map(review => <li key={`${review.dataset_id}:${review.history_position}:${review.pipeline_step ?? 0}`}>
              {review.dataset_name} · {t('History step', '历史步骤')} {review.history_position}
              {review.pipeline_step !== null && ` · ${t('Pipeline step', '流水线步骤')} ${review.pipeline_step}`}
              {' · '}{t('Inputs to remove', '将清理的输入')}：{review.affected_inputs.join('、')}
            </li>)}</ul>
          </details>
        </div>}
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
