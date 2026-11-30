import { useEffect, useId, useRef, useState } from 'react'
import { History } from 'lucide-react'
import { request, type Lang } from './client'
import { wrapDialogTab } from './dialogKeyboard'
import { localizeError } from './errors'
import { downloadPrepared, pipelinePhase, saveFile, saveJSON, type ConversionReceipt } from './Tools'

type TaskReceipt = {
  id: string
  kind: 'pipeline' | 'cleaning' | 'conversion' | 'comparison' | 'comparison_export'
  state: 'queued' | 'running' | 'committing' | 'succeeded' | 'failed' | 'cancelled'
  phase: string
  progress: number
  created_at: number
  finished_at: number | null
  error: string | null
  dataset_id: string
  input_revision: number
  input_versions: {id: string; name: string; revision: number; side?: 'old' | 'new'; snapshot_position?: number}[]
  output_revision: number | null
  output_rows: number | null
  can_download_delivery: boolean
  conversion_filename: string | null
  has_comparison_receipt: boolean
  has_comparison_export_receipt: boolean
  has_comparison_input_schema: boolean
  has_comparison_input_reviews: boolean
  comparison_input_reviews_bound: boolean
  comparison_export_file: {filename: string; rows: number; bytes: number; sha256: string; can_reproduce: boolean} | null
}

export default function TaskHistoryDialog({lang, onClose}: {lang: Lang; onClose: () => void}) {
  const title = useId()
  const modal = useRef<HTMLDialogElement>(null)
  const requestController = useRef<AbortController | null>(null)
  const [receipts, setReceipts] = useState<TaskReceipt[]>()
  const [working, setWorking] = useState(false)
  const [error, setError] = useState('')
  const [search, setSearch] = useState('')
  const [searchingId, setSearchingId] = useState(false)
  const [searchedId, setSearchedId] = useState('')
  const t = (en: string, zh: string) => lang === 'zh' ? zh : en
  const labels = {
    queued: t('Queued', '排队中'), running: t('Running', '处理中'), committing: t('Saving', '正在保存'),
    succeeded: t('Succeeded', '已完成'), failed: t('Failed', '失败'), cancelled: t('Cancelled', '已取消'),
  }
  const kindLabels = {pipeline: t('Pipeline', '流水线'), cleaning: t('Cleaning', '清洗'), conversion: t('Conversion', '格式转换'), comparison: t('Comparison', '文件对比'), comparison_export: t('Comparison export', '对比明细导出')}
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
    if (!signal.aborted) { setReceipts(items); setSearchingId(false) }
  }

  async function findTask(signal: AbortSignal, id = search.trim()) {
    if (!id) return
    const items = await request<TaskReceipt[]>(`/jobs?task_id=${encodeURIComponent(id)}`, undefined, 'GET', signal)
    if (!signal.aborted) { setReceipts(items); setSearchingId(true); setSearchedId(id) }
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
      if (searchingId) await findTask(signal, searchedId)
      else await load(signal)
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

  function recoverConversion(id: string) {
    void perform(async signal => {
      await downloadPrepared(`/jobs/${encodeURIComponent(id)}/conversion-download`, '/convert/downloads', {}, signal)
    })
  }

  function downloadComparisonReceipt(id: string) {
    void perform(async signal => {
      const task = await request<{result: {comparison_receipt: unknown}}>('/jobs/' + encodeURIComponent(id), undefined, 'GET', signal)
      if (!signal.aborted) saveJSON(task.result.comparison_receipt, 'comparison-summary.json')
    })
  }

  function downloadComparisonExportReceipt(id: string) {
    void perform(async signal => {
      const response = await fetch(`/api/jobs/${encodeURIComponent(id)}/comparison-export-receipt`, {signal})
      if (!response.ok) throw new Error(t('The comparison export receipt is unavailable.', '对比导出回执不可用。'))
      const data = await response.blob()
      if (!signal.aborted) saveFile(data, 'comparison-export-receipt.json')
    })
  }

  function recoverComparisonExport(id: string) {
    void perform(async signal => {
      await downloadPrepared(`/jobs/${encodeURIComponent(id)}/comparison-download`, '/report-downloads', {}, signal)
    })
  }

  function downloadComparisonInputSchema(id: string) {
    void perform(async signal => {
      const response = await fetch(`/api/jobs/${encodeURIComponent(id)}/comparison-input-schema`, {signal})
      if (!response.ok) throw new Error(t('The comparison input schema is unavailable.', '无法取得对比输入的字段类型。'))
      const data = await response.blob()
      if (!signal.aborted) saveFile(data, 'comparison-input-schema.json')
    })
  }

  function downloadComparisonInputReviews(id: string) {
    void perform(async signal => {
      const response = await fetch(`/api/jobs/${encodeURIComponent(id)}/comparison-input-reviews`, {signal})
      if (!response.ok) throw new Error(t('The comparison input review is unavailable.', '无法取得对比输入的导入复核记录。'))
      const data = await response.blob()
      if (!signal.aborted) saveFile(data, 'comparison-input-reviews.json')
    })
  }

  const query = search.trim().toLocaleLowerCase()
  const visibleReceipts = searchingId ? receipts : receipts?.filter(receipt =>
    [receipt.id, receipt.dataset_id, receipt.kind, kindLabels[receipt.kind], receipt.state, labels[receipt.state],
      ...receipt.input_versions.map(input => input.name)].some(value => typeof value === 'string' && value.toLocaleLowerCase().includes(query)))

  return <dialog ref={modal} className="dialog task-history-dialog" aria-labelledby={title}
    onKeyDown={wrapDialogTab} onCancel={event => {event.preventDefault(); close()}}>
    <header><div className="dialog-icon"><History size={19}/></div><div>
      <h2 id={title}>{t('Workspace task history', '工作区任务历史')}</h2>
      <p>{t('Up to 100 recent cleaning, conversion, comparison and pipeline tasks, including interrupted runs.', '最近最多 100 项清洗、格式转换、文件对比和流水线任务，包含中断的运行。')}</p>
    </div></header>
    <div className="dialog-body task-history-body">
      <label className="task-history-search">{t('Filter recent tasks, or enter a full task ID', '筛选最近任务，或输入完整任务 ID')}
        <input value={search} maxLength={128} onChange={event => setSearch(event.target.value)} />
      </label>
      <div className="task-history-actions">
        <button disabled={working || !search.trim()} onClick={() => void perform(findTask)}>{t('Find task ID', '按任务 ID 查找')}</button>
        {searchingId && <button disabled={working} onClick={() => {setSearch(''); void perform(load)}}>{t('Back to recent tasks', '返回最近任务')}</button>}
      </div>
      {!searchingId && <p>{t('The list shows the 100 most recent tasks. An exact ID can also find older tasks that are still retained.', '列表显示最近 100 项任务。输入完整 ID 还可查找仍保留的较早任务。')}</p>}
      {searchingId && <p>{t('Result for task ID', '查询的任务 ID')} · <code>{searchedId}</code></p>}
      {working && <p role="status">{t('Working…', '处理中…')}</p>}
      {error && <p className="error-banner" role="alert">{localizeError(error, lang)}</p>}
      {receipts && visibleReceipts?.length === 0 && <p role="status">{searchingId
        ? t('No retained task has this ID. It may still be starting, or its record may have expired.', '没有找到此 ID 对应的保留任务。任务可能仍在启动，也可能记录已过期。')
        : query ? t('No recent tasks match this filter.', '最近任务中没有符合筛选条件的记录。') : t('No workspace tasks yet.', '暂无工作区任务。')}</p>}
      {visibleReceipts?.map(receipt => {
        const source = receipt.input_versions.find(input => input.id === receipt.dataset_id)
        const name = source?.name ?? receipt.dataset_id
        const kind = kindLabels[receipt.kind]
        const created = new Date(receipt.created_at * 1000)
        const cancellable = (receipt.state === 'running' || receipt.state === 'queued')
          && receipt.phase !== 'cancelling at the next safe boundary'
        return <details className="task-receipt" key={receipt.id}>
          <summary><span>{name} · {kind} · {receipt.kind === 'comparison_export' && receipt.state === 'succeeded' ? t('Prepared', '已准备') : labels[receipt.state]}</span><time dateTime={created.toISOString()}>{date.format(created)}</time></summary>
          <div className="task-receipt-body">
            <p>{receipt.kind === 'comparison_export' && receipt.state === 'succeeded' ? t('Download prepared', '下载文件已准备') : pipelinePhase(receipt.phase, t)}{receipt.state === 'running' ? ` · ${receipt.progress}%` : ''}</p>
            {receipt.error && <p className="error-banner">{localizeError(receipt.error, lang)}</p>}
            <dl>
              <div><dt>{t('Task ID', '任务 ID')}</dt><dd><code>{receipt.id}</code></dd></div>
              {(receipt.kind === 'comparison' || receipt.kind === 'comparison_export') ? receipt.input_versions.map((input, index) => <div key={index}><dt>{input.side === 'old' ? t('Original input', '原始输入') : t('New input', '新版输入')}</dt><dd>{input.name} · {t('Revision', '版本')} {input.revision}{input.snapshot_position !== undefined && ` · ${t('Snapshot step', '快照步骤')} ${input.snapshot_position}`}</dd></div>) : <>
                <div><dt>{t('Primary input', '主输入')}</dt><dd>{name} · {t('Revision', '版本')} {receipt.input_revision}</dd></div>
                {receipt.input_versions.filter(input => input.id !== receipt.dataset_id).map(input =>
                  <div key={input.id}><dt>{t('Secondary input', '副输入')}</dt><dd>{input.name} · {t('Revision', '版本')} {input.revision}</dd></div>)}
              </>}
              {receipt.output_revision !== null && <div><dt>{t('Result', '结果')}</dt><dd>{t('Revision', '版本')} {receipt.output_revision}
                {receipt.output_rows !== null && ` · ${receipt.output_rows.toLocaleString()} ${t('rows', '行')}`}
                {receipt.output_revision === receipt.input_revision && ` · ${t('No changes', '无更改')}`}</dd></div>}
              {receipt.conversion_filename && <div><dt>{t('Exported file name', '导出文件名')}</dt><dd>{receipt.conversion_filename}</dd></div>}
              {receipt.comparison_export_file && <><div><dt>{t('Prepared file', '已准备文件')}</dt><dd>{receipt.comparison_export_file.filename} · {receipt.comparison_export_file.rows.toLocaleString()} {t('rows', '行')} · {receipt.comparison_export_file.bytes.toLocaleString()} {t('bytes', '字节')}</dd></div><div><dt>SHA-256</dt><dd><code>{receipt.comparison_export_file.sha256}</code></dd></div></>}
              {receipt.finished_at !== null && <div><dt>{t('Finished', '结束时间')}</dt><dd>{date.format(receipt.finished_at * 1000)}</dd></div>}
            </dl>
            {cancellable && <button disabled={working} onClick={() => cancelTask(receipt.id)}>{t('Cancel task', '取消任务')}</button>}
            {receipt.can_download_delivery && <button disabled={working} onClick={() => downloadDelivery(receipt.id)}>{t('Download delivery ZIP', '下载交付 ZIP')}</button>}
            {receipt.has_comparison_export_receipt && <><p>{t('The temporary download may have expired. Recover from retained snapshots; the regenerated file must match the original receipt. Older receipts require their recorded revisions to remain current.', '临时下载可能已经过期。可从保留的快照恢复，重新生成的文件必须与原回执一致；旧回执要求记录的输入版本仍为当前版本。')}</p><p>{receipt.comparison_export_file?.can_reproduce ? t('Use this receipt and the recorded original files to reproduce the comparison in DataKit.', '可用这份回执和记录的原始文件，在 DataKit 中复算对比。') : t('The receipt supports file verification. Reproduction requires a complete record of the original inputs and transformations.', '可用这份回执核验文件。复算需要完整的原始输入和处理步骤记录。')}</p><button disabled={working} onClick={() => recoverComparisonExport(receipt.id)}>{t('Recover comparison file', '恢复对比文件')}</button> <button disabled={working} onClick={() => downloadComparisonExportReceipt(receipt.id)}>{t('Download export receipt', '下载导出回执')}</button></>}
            {receipt.has_comparison_input_schema && <button disabled={working} onClick={() => downloadComparisonInputSchema(receipt.id)}>{t('Download input field types', '下载输入字段类型')}</button>}
            {receipt.has_comparison_input_reviews && <><button disabled={working} onClick={() => downloadComparisonInputReviews(receipt.id)}>{t('Download input import review', '下载输入导入复核记录')}</button>
              {!receipt.comparison_input_reviews_bound && <p>{t('The receipt was too large to include an input-review digest; this separate record cannot be checked against it.', '回执空间不足，未记录导入复核摘要校验值，单独文件无法与该回执核对。')}</p>}</>}
            {receipt.has_comparison_receipt && <><p>{t('The summary is retained. Run the comparison again to view or export row details.', '已保留对比摘要。如需查看或导出记录明细，请重新对比。')}</p><button disabled={working} onClick={() => downloadComparisonReceipt(receipt.id)}>{t('Download comparison summary', '下载对比摘要')}</button></>}
            {receipt.conversion_filename && <><p>{t('Recover from retained input revisions. Each generated file must match the original receipt; the ZIP container itself may differ. If inputs are missing or the files differ, preview and export again.', '可从保留的输入版本恢复。每个生成文件必须与原回执一致；ZIP 包本身可能不同。如果输入已清理或文件不同，请重新预览并导出。')}</p><button disabled={working} onClick={() => recoverConversion(receipt.id)}>{t('Recover converted file', '恢复转换文件')}</button> <button disabled={working} onClick={() => downloadConversionReceipt(receipt.id)}>{t('Download receipt JSON', '下载回执 JSON')}</button></>}
          </div>
        </details>
      })}
    </div>
    <footer>
      <button disabled={working} onClick={() => void perform(signal => searchingId ? findTask(signal, searchedId) : load(signal))}>{t('Refresh', '刷新')}</button>
      <button autoFocus onClick={close}>{t('Close', '关闭')}</button>
    </footer>
  </dialog>
}
