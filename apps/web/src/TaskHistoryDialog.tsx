import { useEffect, useId, useRef, useState } from 'react'
import { History } from 'lucide-react'
import { request, type Lang } from './client'
import { wrapDialogTab } from './dialogKeyboard'
import { localizeError } from './errors'
import { downloadPrepared, pipelinePhase, saveJSON, type ConversionReceipt } from './Tools'

type TaskReceipt = {
  id: string
  kind: 'pipeline' | 'cleaning' | 'conversion'
  state: 'queued' | 'running' | 'committing' | 'succeeded' | 'failed' | 'cancelled'
  phase: string
  progress: number
  created_at: number
  finished_at: number | null
  error: string | null
  dataset_id: string
  input_revision: number
  input_versions: {id: string; name: string; revision: number}[]
  output_revision: number | null
  output_rows: number | null
  can_download_delivery: boolean
  conversion_filename: string | null
}

export default function TaskHistoryDialog({lang, onClose}: {lang: Lang; onClose: () => void}) {
  const title = useId()
  const modal = useRef<HTMLDialogElement>(null)
  const requestController = useRef<AbortController | null>(null)
  const [receipts, setReceipts] = useState<TaskReceipt[]>()
  const [working, setWorking] = useState(false)
  const [error, setError] = useState('')
  const t = (en: string, zh: string) => lang === 'zh' ? zh : en
  const labels = {
    queued: t('Queued', '排队中'), running: t('Running', '处理中'), committing: t('Saving', '正在保存'),
    succeeded: t('Succeeded', '已完成'), failed: t('Failed', '失败'), cancelled: t('Cancelled', '已取消'),
  }
  const kindLabels = {pipeline: t('Pipeline', '流水线'), cleaning: t('Cleaning', '清洗'), conversion: t('Conversion', '格式转换')}
  const date = new Intl.DateTimeFormat(lang === 'zh' ? 'zh-CN' : 'en', {dateStyle: 'medium', timeStyle: 'short'})

  async function perform(work: (signal: AbortSignal) => Promise<void>) {
    const controller = new AbortController()
    requestController.current?.abort()
    requestController.current = controller
    setWorking(true)
    setError('')
    try {
      await work(controller.signal)
    } catch (reason) {
      if (!controller.signal.aborted) setError(reason instanceof Error ? reason.message : String(reason))
    } finally {
      if (!controller.signal.aborted) setWorking(false)
    }
  }

  async function load(signal: AbortSignal) {
    const items = await request<TaskReceipt[]>('/jobs', undefined, 'GET', signal)
    if (!signal.aborted) setReceipts(items)
  }

  useEffect(() => {
    modal.current?.showModal()
    void perform(load)
    return () => requestController.current?.abort()
  }, [])

  function close() {
    requestController.current?.abort()
    modal.current?.close()
    onClose()
  }

  function cancelTask(id: string) {
    void perform(async signal => {
      await request(`/jobs/${encodeURIComponent(id)}`, undefined, 'DELETE', signal)
      await load(signal)
    })
  }

  function downloadDelivery(id: string) {
    void perform(async signal => {
      await downloadPrepared(`/pipeline-jobs/${encodeURIComponent(id)}/delivery`, '/convert/downloads', {}, signal)
    })
  }

  function downloadConversionReceipt(id: string) {
    void perform(async signal => {
      const task = await request<{result: {conversion_receipt: ConversionReceipt}}>('/jobs/' + encodeURIComponent(id), undefined, 'GET', signal)
      const receipt = task.result.conversion_receipt
      if (!signal.aborted) saveJSON(receipt, receipt.filename + '.receipt.json')
    })
  }

  return <dialog ref={modal} className="dialog task-history-dialog" aria-labelledby={title}
    onKeyDown={wrapDialogTab} onCancel={event => {event.preventDefault(); close()}}>
    <header><div className="dialog-icon"><History size={19}/></div><div>
      <h2 id={title}>{t('Workspace task history', '工作区任务历史')}</h2>
      <p>{t('Up to 100 recent cleaning, conversion and pipeline tasks, including interrupted runs.', '最近最多 100 项清洗、格式转换和流水线任务，包含中断的运行。')}</p>
    </div></header>
    <div className="dialog-body task-history-body">
      {working && <p role="status">{t('Working…', '处理中…')}</p>}
      {error && <p className="error-banner" role="alert">{localizeError(error, lang)}</p>}
      {receipts?.length === 0 && <p>{t('No workspace tasks yet.', '暂无工作区任务。')}</p>}
      {receipts?.map(receipt => {
        const source = receipt.input_versions.find(input => input.id === receipt.dataset_id)
        const name = source?.name ?? receipt.dataset_id
        const kind = kindLabels[receipt.kind]
        const created = new Date(receipt.created_at * 1000)
        const cancellable = (receipt.state === 'running' || receipt.state === 'queued')
          && receipt.phase !== 'cancelling at the next safe boundary'
        return <details className="task-receipt" key={receipt.id}>
          <summary><span>{name} · {kind} · {labels[receipt.state]}</span><time dateTime={created.toISOString()}>{date.format(created)}</time></summary>
          <div className="task-receipt-body">
            <p>{pipelinePhase(receipt.phase, t)}{receipt.state === 'running' ? ` · ${receipt.progress}%` : ''}</p>
            {receipt.error && <p className="error-banner">{localizeError(receipt.error, lang)}</p>}
            <dl>
              <div><dt>{t('Task ID', '任务 ID')}</dt><dd><code>{receipt.id}</code></dd></div>
              <div><dt>{t('Primary input', '主输入')}</dt><dd>{name} · {t('Revision', '版本')} {receipt.input_revision}</dd></div>
              {receipt.input_versions.filter(input => input.id !== receipt.dataset_id).map(input =>
                <div key={input.id}><dt>{t('Secondary input', '副输入')}</dt><dd>{input.name} · {t('Revision', '版本')} {input.revision}</dd></div>)}
              {receipt.output_revision !== null && <div><dt>{t('Result', '结果')}</dt><dd>{t('Revision', '版本')} {receipt.output_revision}
                {receipt.output_rows !== null && ` · ${receipt.output_rows.toLocaleString()} ${t('rows', '行')}`}
                {receipt.output_revision === receipt.input_revision && ` · ${t('No changes', '无更改')}`}</dd></div>}
              {receipt.conversion_filename && <div><dt>{t('Exported file name', '导出文件名')}</dt><dd>{receipt.conversion_filename}</dd></div>}
              {receipt.finished_at !== null && <div><dt>{t('Finished', '结束时间')}</dt><dd>{date.format(receipt.finished_at * 1000)}</dd></div>}
            </dl>
            {cancellable && <button disabled={working} onClick={() => cancelTask(receipt.id)}>{t('Cancel task', '取消任务')}</button>}
            {receipt.can_download_delivery && <button disabled={working} onClick={() => downloadDelivery(receipt.id)}>{t('Download delivery ZIP', '下载交付 ZIP')}</button>}
            {receipt.conversion_filename && <><p>{t('The receipt remains available here. To obtain the converted file again, preview and export it again.', '这里可下载转换回执。如需再次获取转换文件，请重新预览并导出。')}</p><button disabled={working} onClick={() => downloadConversionReceipt(receipt.id)}>{t('Download receipt JSON', '下载回执 JSON')}</button></>}
          </div>
        </details>
      })}
    </div>
    <footer>
      <button disabled={working} onClick={() => void perform(load)}>{t('Refresh', '刷新')}</button>
      <button autoFocus onClick={close}>{t('Close', '关闭')}</button>
    </footer>
  </dialog>
}
