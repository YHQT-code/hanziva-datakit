import { useEffect, useId, useRef, useState } from 'react'
import { Check, CloudUpload, FileSpreadsheet, LoaderCircle, X } from 'lucide-react'
import { display, request, type Dataset, type Lang, type Page } from './client'
import { wrapDialogTab } from './dialogKeyboard'
import { localizeError } from './errors'
import { browserStore, readImportSnapshot, releaseImportSession, saveImportSnapshot, type ImportDraft } from './importDraft'

type Upload = {token: string; name: string; size: number; format: string; choices: string[]; encoding?: string; delimiter?: string}
type Entry = {upload: Upload; selection: string; sheets: string[]; encoding: string; delimiter: string; infer_types: boolean; column_types: Record<string, Record<string, string>>; json_text_columns: string[]; formula_acceptance?: Record<string, boolean>; error_acceptance?: Record<string, boolean>; invalid_acceptance?: Record<string, string>; representation_acceptance?: Record<string, string>; sheetReviewRequired?: boolean; priorImportUncertain?: boolean; orderExercise?: boolean}
type ImportPreview = Page & {
  field_total: number; field_matches: number; field_offset: number; field_limit: number; next_field_offset: number | null
  flagged_fields: number; omitted_fields: number; row_preview_limited: boolean
  diagnostics_shortened: boolean
  formula_count: number; formula_missing_cache_count: number; xlsx_error_cell_count: number; invalid_lock_fields: number; invalid_lock_values: number
  representation_changed_fields: number; representation_changed_values: number
  truncated_cells: Record<string, 'shortened' | 'omitted'>[]
  source_rows?: Page['rows']
  source_truncated_cells?: ImportPreview['truncated_cells']
  source_line_spans?: ([number, number] | null)[]
}
type FieldView = {key: string; offset: number; search: string; flagged: boolean}
const TYPE_OPTIONS = [['text', 'Text'], ['integer', 'Integer'], ['number', 'Number'], ['decimal', 'Exact decimal'], ['boolean', 'Boolean'], ['date', 'Date'], ['datetime', 'Date and time']]
type SheetCommit = {datasets: Dataset[]; failures: {selection: string; error: string}[]}
type ImportProgress = {current: string; completed: number; total: number; imported: number}
type Unstaged = {name: string; reviewSheets?: boolean; wasExpired?: boolean}
type Draft = Omit<ImportDraft, 'entries' | 'unstaged'> & {entries: Entry[]; unstaged?: (string | Unstaged)[]}
type StageFailure = Unstaged & {file?: File; error: string; orderExercise?: boolean}
type UploadStatus = {staged: boolean; file_committed: boolean; sheets_committed: string[]; file_removed?: boolean; sheets_removed?: string[]; datasets: Dataset[]}
type Props = {files: File[]; lang: Lang; orderExercise?: boolean; draftId?: string; workspaceId?: string; onDone: (items: Dataset[], exerciseDataset?: string) => void; onClose: () => void}
const SQLITE_WAL_ERROR = 'SQLite WAL-mode files may omit committed data. Create a standalone snapshot with datakit snapshot-sqlite, then import the snapshot.'
const IMPORT_EXPIRED = 'The import preview expired. Select the file again.'

function importExpired(message: string) {
  return message.includes(IMPORT_EXPIRED) || message.includes(localizeError(IMPORT_EXPIRED, 'zh'))
}

export function readImportDraft(id?: string): Draft | undefined {
  return readImportSnapshot(browserStore('sessionStorage'), browserStore('localStorage'), id) as Draft | undefined
}

function saveDraft(id: string, workspaceId: string | undefined, entries: Entry[], reviewed: Record<string, string>, unstaged: (string | Unstaged)[] = []) {
  return saveImportSnapshot(browserStore('sessionStorage'), navigator.locks && workspaceId ? browserStore('localStorage') : undefined,
    {version: 1, id, workspace_id: workspaceId, updated_at: Date.now(), entries, reviewed, unstaged})
}

function importEntry(upload: Upload, failure?: StageFailure, orderExercise = false): Entry {
  const columnTypes: Entry['column_types'] = orderExercise ? {__default__: {order_id: 'text', description: 'text', amount: 'decimal', is_active: 'boolean', event_date: 'date'}} : {}
  return {
    upload, orderExercise, selection: upload.choices[0] ?? '',
    sheets: upload.format === 'xlsx' && !failure?.reviewSheets ? upload.choices : [],
    encoding: upload.encoding ?? '', delimiter: upload.delimiter ?? '', infer_types: true,
    column_types: columnTypes, json_text_columns: [],
    sheetReviewRequired: failure?.reviewSheets, priorImportUncertain: failure?.wasExpired,
  }
}

export default function ImportDialog({files, lang, orderExercise = false, draftId: requestedDraftId, workspaceId, onDone, onClose}: Props) {
  const t = (en: string, zh: string) => lang === 'zh' ? zh : en
  const [draft] = useState(() => files.length === 0 ? readImportDraft(requestedDraftId) : undefined)
  const [draftId] = useState(() => draft?.id || crypto.randomUUID().replaceAll('-', ''))
  const [lockAcquired, setLockAcquired] = useState(false)
  const [lockIssue, setLockIssue] = useState<'busy' | 'error'>()
  const [crossTabUnavailable, setCrossTabUnavailable] = useState(false)
  const [restored, setRestored] = useState(!draft)
  const [restoreError, setRestoreError] = useState(() => requestedDraftId && !draft ? t('This saved import is no longer available.', '这条保存的导入记录已不可用。') : '')
  const [retryLiveRecovery, setRetryLiveRecovery] = useState(false)
  const [recovery, setRecovery] = useState<{finished: number; unavailable: number; removed: string[]}>()
  const [entries, setEntries] = useState<Entry[]>([])
  const [active, setActive] = useState(0)
  const [errors, setErrors] = useState<string[]>([])
  const [stageFailures, setStageFailures] = useState<StageFailure[]>([])
  const [unprocessed, setUnprocessed] = useState(() => draft ? [] : files.map(file => file.name))
  const [previewError, setPreviewError] = useState('')
  const [jsonField, setJsonField] = useState('')
  const [pending, setPending] = useState(true)
  const [progress, setProgress] = useState<ImportProgress>()
  const [stopping, setStopping] = useState(false)
  const [paused, setPaused] = useState<number>()
  const [lastImport, setLastImport] = useState<{imported: number; failed: number}>()
  const [previewResult, setPreviewResult] = useState<{entry: Entry; view: string; page: ImportPreview}>()
  const [fieldView, setFieldView] = useState<FieldView>()
  const [showSource, setShowSource] = useState(() => orderExercise || Boolean(draft?.entries.some(entry => entry.orderExercise)))
  const [reviewed, setReviewed] = useState<Record<string, string>>(draft?.reviewed ?? {})
  const dialog = useRef<HTMLDialogElement>(null)
  const title = useId()
  const description = useId()
  const tokens = useRef(new Set<string>())
  const mounted = useRef(true)
  const stopRequested = useRef(false)
  const loading = progress !== undefined
  const item = entries[active]
  const viewKey = item ? reviewKey(item, item.selection) : ''
  const view = fieldView?.key === viewKey ? fieldView : {key: viewKey, offset: 0, search: '', flagged: false}
  const {offset, search, flagged} = view
  const sourceSupported = item && ['csv', 'tsv', 'xlsx'].includes(item.upload.format)
  const query = new URLSearchParams({
    field_offset: String(offset), field_search: search.trim(), flagged_only: String(flagged),
    source_values: String(Boolean(sourceSupported && showSource)),
  }).toString()
  const previousEntry = previewResult?.entry
  const sameFields = item && previousEntry && previousEntry.upload.token === item.upload.token &&
    previousEntry.selection === item.selection && previousEntry.encoding.trim() === item.encoding.trim() &&
    previousEntry.delimiter === item.delimiter
  const scope = sameFields ? previewResult?.page : undefined
  const invalidScope = item && previousEntry && sameFields && JSON.stringify(baseSettings(item)) === JSON.stringify(baseSettings(previousEntry)) ? scope : undefined
  const fieldOptions = previewResult?.view === query ? scope?.columns : undefined
  const preview = previousEntry === item && previewResult?.view === query ? scope : undefined

  useEffect(() => { dialog.current?.showModal() }, [])
  useEffect(() => {
    if (restored && lockAcquired) {
      const unstaged = [...stageFailures.map(({name, reviewSheets, wasExpired}) => ({name, reviewSheets, wasExpired})), ...unprocessed]
      const saved = saveDraft(draftId, workspaceId, entries, reviewed, unstaged)
      setCrossTabUnavailable(Boolean(entries.length || unstaged.length) && !saved)
    }
  }, [restored, lockAcquired, workspaceId, entries, reviewed, stageFailures, unprocessed])
  useEffect(() => {
    mounted.current = true
    let cancelled = false
    async function stage() {
      const staged: Entry[] = []
      for (const file of files) {
        if (cancelled) return
        try {
          const form = new FormData()
          form.set('file', file)
          const upload = await request<Upload>('/uploads', form)
          if (cancelled) {
            void request('/uploads/' + upload.token, undefined, 'DELETE').catch(() => {})
            return
          }
          tokens.current.add(upload.token)
          staged.push(importEntry(upload, undefined, orderExercise))
          setEntries([...staged])
        } catch (error) {
          if (cancelled) return
          setStageFailures(current => [...current, {name: file.name, file, orderExercise, error: (error as Error).message}])
        }
        setUnprocessed(current => current.slice(1))
      }
      setEntries(staged)
      setPending(false)
    }
    let release: (() => void) | undefined
    const start = async () => {
      if (cancelled) return
      setLockAcquired(true)
      if (requestedDraftId && !draft) { setPending(false); return }
      if (draft?.workspace_id && draft.workspace_id !== workspaceId) {
        setRestoreError(t('This import belongs to a different workspace. Reopen that workspace to continue.', '此导入属于另一个工作区，请重新打开原工作区后继续。'))
        setPending(false)
        return
      }
      if (draft) await recoverDraft()
      else await stage()
    }
    if (navigator.locks) {
      void navigator.locks.request(`datakit-import-${draftId}`, {ifAvailable: true}, async lock => {
        if (cancelled) return
        if (!lock) { setLockIssue('busy'); setPending(false); return }
        await start()
        if (!cancelled) await new Promise<void>(resolve => { release = resolve })
      }).catch(() => { if (!cancelled) { setLockIssue('error'); setPending(false) } })
    } else void start()
    return () => {
      cancelled = true
      mounted.current = false
      release?.()
    }
  }, [files])

  async function recoverDraft(snapshot = draft, live = false) {
    if (!snapshot) return
    setRetryLiveRecovery(live)
    setPending(true)
    setRestoreError('')
    try {
      const status = snapshot.entries.length ? await request<Record<string, UploadStatus>>('/uploads/status', {
        tokens: snapshot.entries.map(entry => entry.upload.token),
        ...(snapshot.workspace_id ? {workspace_id: snapshot.workspace_id} : {}),
      }) : {}
      if (!mounted.current) return
      let finished = 0
      let unavailable = 0
      const removed: string[] = []
      let exerciseDataset: string | undefined
      const remaining: Entry[] = []
      const expired: StageFailure[] = []
      for (const entry of snapshot.entries) {
        const result = status[entry.upload.token]
        if (entry.upload.format !== 'xlsx') {
          if (result.file_committed) {
            finished++
            if (result.file_removed) removed.push(entry.upload.name)
            if (entry.orderExercise) exerciseDataset = result.datasets[0]?.id
            if (result.staged) void request('/uploads/' + entry.upload.token, undefined, 'DELETE').catch(() => {})
          }
          else if (result.staged) remaining.push(entry)
          else { unavailable++; expired.push({name: entry.upload.name, wasExpired: true, error: 'The staged file expired. Check your workspace in another tab for an earlier import, then select the file again and review its settings.'}) }
          continue
        }
        const committed = new Set(result.sheets_committed)
        removed.push(...(result.sheets_removed ?? []).map(sheet => `${entry.upload.name} · ${sheet}`))
        const sheets = entry.sheets.filter(sheet => !committed.has(sheet))
        const awaitingSelection = entry.sheets.length === 0
        const choices = entry.upload.choices.filter(sheet => !committed.has(sheet))
        finished += entry.sheets.length - sheets.length
        if (result.staged && (sheets.length || awaitingSelection)) {
          remaining.push({
            ...entry, sheets,
            selection: choices.includes(entry.selection) ? entry.selection : choices[0] ?? '',
            upload: {...entry.upload, choices},
          })
        } else if (result.staged) {
          void request('/uploads/' + entry.upload.token, undefined, 'DELETE').catch(() => {})
        } else {
          unavailable += sheets.length || Number(awaitingSelection)
          if (sheets.length || awaitingSelection) expired.push({name: entry.upload.name, reviewSheets: true, error: 'The staged workbook expired. Select it again and choose the worksheets still needed after checking your workspace.'})
        }
      }
      tokens.current = new Set(remaining.map(entry => entry.upload.token))
      setEntries(remaining)
      setActive(0)
      const unstaged = (Array.isArray(snapshot.unstaged) ? snapshot.unstaged : []).flatMap<Unstaged>(item => {
        if (typeof item === 'string') return [{name: item}]
        return item && typeof item.name === 'string' ? [{name: item.name, reviewSheets: item.reviewSheets === true, wasExpired: item.wasExpired === true}] : []
      })
      setStageFailures([...expired, ...(live ? stageFailures : unstaged.map(item => ({...item, error: item.reviewSheets
        ? 'The staged workbook expired. Select it again and choose the worksheets still needed after checking your workspace.'
        : item.wasExpired ? 'The staged file expired. Check your workspace in another tab for an earlier import, then select the file again and review its settings.'
        : 'Select this file again after reloading.'})))])
      setRecovery({finished, unavailable, removed})
      setPreviewError('')
      setErrors([])
      setRestored(true)
      onDone(Object.values(status).flatMap(result => result.datasets), exerciseDataset)
    } catch (error) {
      if (mounted.current) setRestoreError(localizeError((error as Error).message, lang))
    } finally {
      if (mounted.current) setPending(false)
    }
  }

  function closeDialog() {
    if (!lockAcquired || restoreError) { releaseImportSession(browserStore('sessionStorage'), draftId); dialog.current?.close(); onClose(); return }
    saveDraft(draftId, workspaceId, [], {})
    const known = new Set([...tokens.current, ...(draft?.entries.map(entry => entry.upload.token) ?? [])])
    for (const token of known) void request('/uploads/' + token, undefined, 'DELETE').catch(() => {})
    dialog.current?.close()
    onClose()
  }

  function saveForLater() {
    const unstaged = [...stageFailures.map(({name, reviewSheets, wasExpired}) => ({name, reviewSheets, wasExpired})), ...unprocessed]
    if (!saveDraft(draftId, workspaceId, entries, reviewed, unstaged)) { setCrossTabUnavailable(true); return }
    releaseImportSession(browserStore('sessionStorage'), draftId)
    dialog.current?.close()
    onClose()
  }

  async function retryStaging() {
    setPending(true)
    for (const failure of stageFailures) {
      const {file} = failure
      if (!file) continue
      try {
        const form = new FormData()
        form.set('file', file)
        const upload = await request<Upload>('/uploads', form)
        if (!mounted.current) { void request('/uploads/' + upload.token, undefined, 'DELETE').catch(() => {}); return }
        tokens.current.add(upload.token)
        setEntries(current => [...current, importEntry(upload, failure, failure.orderExercise)])
        setStageFailures(current => current.filter(item => item !== failure))
      } catch (error) {
        if (mounted.current) setStageFailures(current => current.map(item => item === failure ? {...item, file, error: (error as Error).message} : item))
      }
    }
    if (!mounted.current) return
    setPending(false)
  }

  async function replaceFailed(index: number, file: File) {
    setPending(true)
    try {
      const failure = stageFailures[index]
      const form = new FormData()
      form.set('file', file)
      const upload = await request<Upload>('/uploads', form)
      if (!mounted.current) { void request('/uploads/' + upload.token, undefined, 'DELETE').catch(() => {}); return }
      if (failure.reviewSheets && upload.format !== 'xlsx') {
        void request('/uploads/' + upload.token, undefined, 'DELETE').catch(() => {})
        throw new Error('Choose an Excel workbook for this expired import.')
      }
      tokens.current.add(upload.token)
      setEntries(current => [...current, importEntry(upload, failure)])
      setStageFailures(current => current.filter((_, position) => position !== index))
    } catch (error) {
      if (mounted.current) setStageFailures(current => current.map((failure, position) => position === index ? {...failure, orderExercise: false, file: failure.reviewSheets ? undefined : file, error: (error as Error).message} : failure))
    } finally {
      if (mounted.current) setPending(false)
    }
  }

  useEffect(() => {
    setPreviewError('')
    if (!item) return
    const controller = new AbortController()
    const timer = window.setTimeout(() => {
      request<ImportPreview>('/uploads/' + item.upload.token + '/preview?' + query, settings(item), 'POST', controller.signal)
        .then(page => { if (!controller.signal.aborted) { setPreviewResult({entry: item, view: query, page}); setReviewed(previous => {
          const next = {...previous}; const key = reviewKey(item, item.selection)
          if ((page.formula_count && !item.formula_acceptance?.[item.selection]) || (page.xlsx_error_cell_count && !item.error_acceptance?.[item.selection]) || (page.invalid_lock_values && !settings(item).accept_invalid) || (page.representation_changed_values && !settings(item).accept_representation_change)) delete next[key]
          else next[key] = JSON.stringify(settings(item))
          return next
        }) } }).catch(error => { if (!controller.signal.aborted) setPreviewError(error.message) })
    }, 180)
    return () => { window.clearTimeout(timer); controller.abort() }
  }, [item, query])

  function baseSettings(entry: Entry) {
    const {selection, encoding, delimiter, infer_types} = entry
    return {selection, encoding: encoding.trim(), delimiter, infer_types, column_types: entry.column_types[selection || '__default__'] ?? {}, ...(entry.formula_acceptance?.[selection] ? {accept_formula_cache: true} : {}), ...(entry.error_acceptance?.[selection] ? {accept_xlsx_errors: true} : {}), ...(['json', 'jsonl'].includes(entry.upload.format) ? {json_text_columns: entry.json_text_columns} : {})}
  }

  function settings(entry: Entry) {
    const base = baseSettings(entry)
    return {...base, ...(entry.invalid_acceptance?.[entry.selection] === JSON.stringify(base) ? {accept_invalid: true} : {}), ...(entry.representation_acceptance?.[entry.selection] === JSON.stringify(base) ? {accept_representation_change: true} : {})}
  }

  function reviewKey(entry: Entry, selection: string) { return entry.upload.token + '\u0000' + selection }
  function location(example: {row: number; line_start?: number; line_end?: number}) {
    if (example.line_start !== undefined) return example.line_end === example.line_start
      ? t(`Line ${example.line_start}`, `第 ${example.line_start} 行`)
      : t(`Lines ${example.line_start}–${example.line_end}`, `第 ${example.line_start}–${example.line_end} 行`)
    return item?.upload.format === 'xlsx' ? t(`Row ${example.row}`, `第 ${example.row} 行`) : ['json', 'jsonl'].includes(item?.upload.format || '') ? t(`Record ${example.row}`, `第 ${example.row} 条记录`) : t(`Record ${example.row} including header`, `第 ${example.row} 条记录（含表头）`)
  }
  function previewValue(value: unknown, flag?: 'shortened' | 'omitted') {
    const label = value == null ? t('NULL', '空值') : value === '' ? t('Empty string', '空字符串') : display(value)
    const status = flag === 'omitted' ? t('Value too large to preview', '值过大，已省略') : flag === 'shortened' ? t('Shortened in preview', '预览已截短') : ''
    const text = flag === 'omitted' ? status : label
    return {
      title: flag === 'shortened' ? `${label} (${status})` : text,
      className: flag || (value == null ? 'null' : value === '' ? 'empty-string' : undefined),
      children: <>{text}{flag === 'shortened' && <span className="muted"> {status}</span>}</>,
    }
  }
  function isReviewed(entry: Entry, selection: string) {
    return reviewed[reviewKey(entry, selection)] === JSON.stringify(settings({...entry, selection}))
  }
  const unreviewed = entries.reduce((count, entry) => count + (entry.upload.format === 'xlsx'
    ? entry.sheets.filter(selection => !isReviewed(entry, selection)).length
    : Number(!isReviewed(entry, entry.selection))), 0)

  function update(key: 'selection' | 'encoding' | 'delimiter', value: string) {
    setEntries(current => current.map((entry, index) => index === active ? {...entry, [key]: value} : entry))
  }

  async function commit() {
    stopRequested.current = false
    setStopping(false)
    setPaused(undefined)
    setLastImport(undefined)
    const added: Dataset[] = []
    const failures: string[] = []
    const retain: Entry[] = []
    let exerciseDataset: string | undefined
    const total = entries.reduce((count, entry) => count + (entry.upload.format === 'xlsx' ? entry.sheets.length : 1), 0)
    let completed = 0
    function report(current: string) {
      setProgress({current, completed, total, imported: added.length})
    }
    report('')
    for (const entry of entries) {
      if (stopRequested.current) {
        retain.push(entry)
        continue
      }
      const uploadPath = '/uploads/' + entry.upload.token
      if (entry.upload.format !== 'xlsx') {
        report(entry.upload.name)
        try {
          const dataset = await request<Dataset>(uploadPath + '/commit', settings(entry))
          added.push(dataset)
          if (entry.orderExercise) exerciseDataset = dataset.id
          tokens.current.delete(entry.upload.token)
        } catch (error) {
          failures.push(entry.upload.name + ' — ' + localizeError((error as Error).message, lang))
          retain.push(entry)
        }
        completed++
        continue
      }

      const remaining: string[] = []
      const imported = new Set<string>()
      for (const selection of entry.sheets) {
        if (stopRequested.current) {
          remaining.push(selection)
          continue
        }
        const label = entry.upload.name + ' · ' + selection
        report(label)
        try {
          const options = settings({...entry, selection})
          const response = await request<SheetCommit>(uploadPath + '/commit-sheets?keep_staged=true', {
            ...options, selections: [selection], column_types_by_selection: {[selection]: options.column_types},
          })
          if (response.failures.length) throw new Error(response.failures[0].error)
          added.push(...response.datasets)
          imported.add(selection)
        } catch (error) {
          failures.push(label + ' — ' + localizeError((error as Error).message, lang))
          remaining.push(selection)
        }
        completed++
      }
      if (remaining.length) {
        retain.push({
          ...entry,
          upload: {...entry.upload, choices: entry.upload.choices.filter(sheet => !imported.has(sheet))},
          sheets: remaining,
          selection: remaining.includes(entry.selection) ? entry.selection : remaining[0],
        })
      } else {
        report('')
        try {
          await request(uploadPath, undefined, 'DELETE')
          tokens.current.delete(entry.upload.token)
        } catch { /* Retry staged file cleanup when the dialog closes. */ }
      }
    }
    onDone(added, exerciseDataset)
    setProgress(undefined)
    setStopping(false)
    if (!retain.length && !stageFailures.length) {
      closeDialog()
    } else {
      setEntries(retain)
      setActive(0)
      setErrors(failures)
      setLastImport({imported: added.length, failed: failures.length})
      if (completed < total) setPaused(added.length)
    }
  }

  return <dialog ref={dialog} className="dialog import-dialog" aria-labelledby={title} aria-describedby={description} onKeyDown={wrapDialogTab}
    onCancel={event => {event.preventDefault(); if (!loading) closeDialog()}}>
    <header><div className="dialog-icon"><CloudUpload size={19}/></div><div><h2 id={title}>{t('Import datasets', '导入数据集')}</h2>
      <p id={description}>{t('Check the data before adding it to your workspace.', '确认数据预览后再加入工作区。')}</p></div>
      <button className="icon-button" aria-label={t('Close', '关闭')} onClick={closeDialog} disabled={loading}><X size={18}/></button>
    </header>
    <div className="dialog-body">
      {lockIssue && <p className="error-banner" role="alert">{lockIssue === 'busy'
        ? t('This import is open in another tab. Continue there, or close that browser tab and try again.', '此导入正在另一个标签页中打开。请在原标签页继续，或关闭原浏览器标签页后重试。')
        : t('The browser could not reserve this import. Close this dialog and try again.', '浏览器无法为此导入取得独占锁，请关闭窗口后重试。')}</p>}
      {crossTabUnavailable && <p className="error-banner" role="status">{t('This browser cannot save a recoverable import for another tab. Keep this tab open; closing the dialog discards the staged files.', '此浏览器无法保存可在其他标签页恢复的导入。请保持当前标签页打开；关闭导入窗口会丢弃暂存文件。')}</p>}
      {progress && <div className="import-progress">
        <p role="status">{stopping
          ? t('Stopping after the current item finishes…', '当前项完成后停止…')
          : progress.current ? t(`Importing ${progress.current}…`, `正在导入 ${progress.current}…`) : t('Finishing import…', '正在收尾…')}</p>
        <progress value={progress.completed} max={progress.total} aria-label={t('Import progress', '导入进度')}/>
        <p>{t(`${progress.completed} of ${progress.total} processed · ${progress.imported} imported`, `已处理 ${progress.completed} / ${progress.total} 项 · 已导入 ${progress.imported} 项`)}</p>
      </div>}
      {paused !== undefined && <p role="status">{t(
        `Import stopped. ${paused} datasets were added. Select Import to continue with the remaining items.`,
        `导入已停止，已入库 ${paused} 个数据集。选择“导入”可继续处理剩余项。`,
      )}</p>}
      {lastImport && paused === undefined && <p role="status">{t(
        `Last import: ${lastImport.imported} dataset(s) added; ${lastImport.failed} item(s) failed during import. Unstaged files and unresolved failures remain below.`,
        `上次导入：已添加 ${lastImport.imported} 个数据集，${lastImport.failed} 项在提交时失败。未暂存文件和未解决的失败项保留在下方。`,
      )}</p>}
      {pending && <p className="inline-status" role="status"><LoaderCircle className="spin" size={16}/>{draft && !restored ? t('Recovering import…', '正在恢复导入…') : t('Reading files…', '正在读取文件…')}</p>}
      {item?.orderExercise && <p role="status">{t('These are synthetic orders. Review the conversion warnings before importing. The order identifiers are set to text to preserve leading zeros.', '这是合成订单。导入前请核对转换警告。订单号已设为文本，以保留前导零。')}</p>}
      {restoreError && <div className="error-banner" role="alert">{restoreError} <button disabled={pending || loading} onClick={() => void (retryLiveRecovery ? recoverDraft({version: 1, workspace_id: workspaceId, entries, reviewed}, true) : recoverDraft())}>{t('Retry recovery', '重试恢复')}</button></div>}
      {recovery && <p role="status">{t(
        `Import recovered. Available commit receipts ${recovery.finished}. Newly detected expired staged items ${recovery.unavailable}. Expired receipts cannot confirm whether an earlier import succeeded.`,
        `导入已恢复。找到 ${recovery.finished} 项可用的提交回执，本次发现 ${recovery.unavailable} 项暂存内容已失效。回执过期后无法据此确认此前是否已导入。`,
      )} {recovery.unavailable > 0 && t('Select the original files again for unavailable items.', '请重新选择无法恢复的原文件。')}</p>}
      {recovery && recovery.removed.length > 0 && <div className="error-banner" role="alert">
        <p>{t('The datasets created by these earlier imports were removed from the workspace. They will not be imported again automatically. Check the workspace and select the original files again if needed.', '以下项目先前导入生成的数据集已从工作区移除，系统不会自动重新导入。如有需要，请检查工作区后重新选择原文件。')}</p>
        <ul>{recovery.removed.slice(0, 10).map((name, index) => <li key={index}>{name}</li>)}</ul>
        {recovery.removed.length > 10 && <p>{t(`${recovery.removed.length - 10} more removed items.`, `另有 ${recovery.removed.length - 10} 项已移除。`)}</p>}
      </div>}
      {(errors.length > 0 || stageFailures.length > 0) && <div role="alert">
        {errors.map(error => <div className="error-banner" key={error}>{error}</div>)}
        {stageFailures.map(({name, error}, index) => <div className="error-banner" key={index}>
          <div>{name} — {localizeError(error, lang)}</div>
          {(error === SQLITE_WAL_ERROR || error === localizeError(SQLITE_WAL_ERROR, 'zh')) && <div>
            <p>{t('On the original computer, keep the database and its required WAL file together. Open a terminal and run the following command, replacing the source path with the original database path:', '在保存原始数据库的电脑上，保留数据库及其所需 WAL 文件。在终端运行以下命令，并将源路径替换成原数据库路径：')}</p>
            <code>datakit snapshot-sqlite "path/to/source.db" --output "snapshot.sqlite"</code>
            <p>{t('Use a new output filename, then choose the generated snapshot below. A WAL file already lost cannot be recovered this way.', '输出文件名必须尚不存在，然后在下方选择生成的快照。已经丢失的 WAL 文件无法用此方法恢复。')}</p>
          </div>}
          <label>{t('Choose a replacement file', '选择替换文件')}{' '}
            <input type="file" accept=".csv,.tsv,.xlsx,.json,.jsonl,.ndjson,.parquet,.sqlite,.sqlite3,.db" disabled={pending || loading} onChange={event => {
              const replacement = event.currentTarget.files?.[0]
              event.currentTarget.value = ''
              if (replacement) void replaceFailed(index, replacement)
            }}/>
          </label>
          <button type="button" disabled={pending || loading} onClick={() => setStageFailures(current => current.filter((_, position) => position !== index))}
            aria-label={t(`Skip ${name}`, `跳过 ${name}`)}>{t('Skip this file', '跳过此文件')}</button>
        </div>)}
      </div>}
      {errors.some(importExpired) && entries.length > 0 && <button disabled={pending || loading} onClick={() => void recoverDraft({version: 1, workspace_id: workspaceId, entries, reviewed}, true)}>{t('Check import status and recover', '核对导入状态并恢复')}</button>}
      {stageFailures.some(item => item.file) && <button disabled={pending || loading} onClick={() => void retryStaging()}>{t('Retry failed files', '重试失败文件')}</button>}
      {entries.length > 0 && !loading && !pending && <>
        <div className="import-tabs">{entries.map(({upload}, index) => <button className={active === index ? 'selected' : ''} key={upload.token} onClick={() => setActive(index)}><FileSpreadsheet size={15}/>{upload.name}</button>)}</div>
        {item?.priorImportUncertain && <p role="status">{t('This file was reselected after staging expired. Check the workspace in another tab for an earlier import before continuing; the original import settings must be reviewed again.', '此文件因暂存失效而重新选择。继续前请在另一标签页检查工作区是否已有先前导入；原导入设置需要重新核对。')}</p>}
        {item && <div className="form-row">
          {item.upload.choices.length > 0 && <label>{t('Preview sheet or table', '预览工作表或表')}<select value={item.selection} onChange={e => update('selection', e.target.value)}>{item.upload.choices.map(choice => <option key={choice}>{choice}</option>)}</select></label>}
          {item.upload.encoding && <label>{t('Encoding', '编码')}<input value={item.encoding} onChange={e => update('encoding', e.target.value)} /></label>}
          {item.upload.delimiter && <label>{t('Delimiter', '分隔符')}<select value={item.delimiter} onChange={e => update('delimiter', e.target.value)}>
            {[...new Set([',', '\t', ';', '|', item.upload.delimiter])].map(value => <option key={value} value={value}>{value === '\t' ? t('Tab', '制表符') : value}</option>)}</select></label>}
          {item.upload.delimiter && <label className="checkbox-label"><input type="checkbox" checked={item.infer_types}
            onChange={event => setEntries(current => current.map((entry, index) => index === active ? {...entry, infer_types: event.target.checked} : entry))}/>
            {t('Detect field types', '识别字段类型')}</label>}
        </div>}
        {item?.upload.format === 'xlsx' && <div className="import-sheet-list"><strong>{t('Worksheets to import', '要导入的工作表')}</strong>{item.sheetReviewRequired && <p role="status">{t('This workbook was reselected after staging expired. No sheets are selected automatically. Open the workspace in another browser tab to check what is already imported, then choose and preview only the sheets still needed.', '此工作簿因暂存失效而重新选择，系统不会自动勾选工作表。可在另一个浏览器标签页打开工作区，核对已导入内容后，只勾选并预览仍需要的工作表。')}</p>}{item.upload.choices.map(sheet => <label key={sheet}><input type="checkbox" checked={item.sheets.includes(sheet)} onChange={event => setEntries(current => current.map((entry, index) => index === active ? {...entry, sheets: event.target.checked ? [...entry.sheets, sheet] : entry.sheets.filter(name => name !== sheet)} : entry))}/><span>{sheet} · {isReviewed(item, sheet) ? t('Previewed', '已预览') : t('Not previewed', '未预览')}</span></label>)}<p className="muted">{t('Select each chosen sheet above to preview it. Successful sheets remain imported if another sheet fails.', '请在上方选择并预览每张勾选的表；部分工作表失败时，成功项会保留。')}</p></div>}
        {previewError && <div className="error-banner" role="alert">{localizeError(previewError, lang)}</div>}
        {previewError && item && ['csv', 'tsv'].includes(item.upload.format) && <p className="muted">{t('If automatic type detection cannot parse a field, turn off Detect field types to preview it as text. Choose field types, then turn detection back on if you want the remaining fields inferred.', '如果自动类型识别无法解析字段，请关闭“识别字段类型”以文本预览，选择字段类型后可重新开启识别，让其余字段自动推断。')}</p>}
        {previewError && importExpired(previewError) && <button disabled={pending || loading} onClick={() => void recoverDraft({version: 1, workspace_id: workspaceId, entries, reviewed}, true)}>{t('Check import status and recover', '核对导入状态并恢复')}</button>}
        {previewError && item && ['json', 'jsonl'].includes(item.upload.format) && <div className="import-text-fields">
          <p>{t('If a field prevents JSON type inference, enter its exact name to preserve it as JSON text and retry the preview.', '如果某个字段导致 JSON 类型推断失败，可输入准确字段名，将其保留为 JSON 文本并重新预览。')}</p>
          <label>{t('Field name', '字段名')} <input value={jsonField} onChange={event => setJsonField(event.target.value)} /></label>
          <button type="button" disabled={!jsonField || item.json_text_columns.includes(jsonField)} onClick={() => { setEntries(current => current.map((entry, index) => index === active ? {...entry, json_text_columns: [...entry.json_text_columns, jsonField]} : entry)); setJsonField('') }}>{t('Preserve and retry', '保留并重试')}</button>
          {item.json_text_columns.map(name => <button type="button" key={name} onClick={() => setEntries(current => current.map((entry, index) => index === active ? {...entry, json_text_columns: entry.json_text_columns.filter(field => field !== name)} : entry))}>{t('Remove', '移除')} {name}</button>)}
        </div>}
        {item && <div className="form-row import-field-controls">
          <label>{t('Find preview fields', '搜索预览字段')}<input type="search" maxLength={256} value={search}
            onChange={event => setFieldView({...view, offset: 0, search: event.target.value})}/></label>
          <label className="checkbox-label"><input type="checkbox" checked={flagged} disabled={preview?.flagged_fields === 0 && !flagged}
            onChange={event => setFieldView({...view, offset: 0, flagged: event.target.checked})}/>
            {t('Only fields with warnings', '只看有警告的字段')}
          </label>
        </div>}
        {item && !preview && !previewError && <p className="inline-status" role="status"><LoaderCircle className="spin" size={16}/>{t('Preparing preview…', '正在准备预览…')}</p>}
        {item && scope && scope.formula_count > 0 && <div className="error-banner" role="alert">
          <p>{t(`This worksheet contains ${scope.formula_count} formula cells; ${scope.formula_missing_cache_count} have a blank or missing cached value and will import as null. DataKit does not recalculate formulas, and cached values may be outdated.`, `该工作表有 ${scope.formula_count} 个公式单元格，其中 ${scope.formula_missing_cache_count} 个缓存为空或缺失，导入后将是空值。DataKit 不会重算公式，已有缓存也可能过期。`)}</p>
          <label className="checkbox-label"><input type="checkbox" checked={Boolean(item.formula_acceptance?.[item.selection])} onChange={event => { const accepted = event.target.checked; setEntries(current => current.map((entry, index) => index === active ? {...entry, formula_acceptance: {...entry.formula_acceptance, [entry.selection]: accepted}} : entry)) }}/>{t('I reviewed this worksheet and accept its cached formula values.', '我已核对该工作表，接受使用公式缓存值。')}</label>
        </div>}
        {item && scope && scope.xlsx_error_cell_count > 0 && <div className="error-banner" role="alert">
          <p>{t(`This worksheet contains ${scope.xlsx_error_cell_count} Excel error cells. Error values are imported as text or may become null under a type lock.`, `该工作表有 ${scope.xlsx_error_cell_count} 个 Excel 错误单元格。错误值会作为文本导入，或在类型锁定后变为空值。`)}</p>
          <label className="checkbox-label"><input type="checkbox" checked={Boolean(item.error_acceptance?.[item.selection])} onChange={event => { const accepted = event.target.checked; setEntries(current => current.map((entry, index) => index === active ? {...entry, error_acceptance: {...entry.error_acceptance, [entry.selection]: accepted}} : entry)) }}/>{t('I reviewed this worksheet and accept its Excel error cells.', '我已核对该工作表，接受其中的 Excel 错误单元格。')}</label>
        </div>}
        {item && invalidScope && invalidScope.invalid_lock_values > 0 && <div className="error-banner" role="alert">
          <p>{t(`${invalidScope.invalid_lock_values.toLocaleString()} values across ${invalidScope.invalid_lock_fields.toLocaleString()} fields cannot be converted and will become null. Review the flagged fields or change their types.`, `${invalidScope.invalid_lock_fields.toLocaleString()} 个字段共有 ${invalidScope.invalid_lock_values.toLocaleString()} 个值无法转换，将变为空值。请检查有警告的字段或更改字段类型。`)}</p>
          <label className="checkbox-label"><input type="checkbox" checked={Boolean(settings(item).accept_invalid)} onChange={event => { const accepted = event.target.checked; setEntries(current => current.map((entry, index) => index === active ? {...entry, invalid_acceptance: {...entry.invalid_acceptance, [entry.selection]: accepted ? JSON.stringify(baseSettings(entry)) : ''}} : entry)) }}/>{t('I reviewed the conversion warnings and accept these null values.', '我已核对转换警告，接受这些值变为空值。')}</label>
        </div>}
        {item && invalidScope && invalidScope.representation_changed_values > 0 && <div className="error-banner" role="alert">
          <p>{t(`${invalidScope.representation_changed_values.toLocaleString()} values in ${invalidScope.representation_changed_fields.toLocaleString()} fields change during type inference. Use the flagged-field filter to review them, or change the field types to preserve the source values.`, `${invalidScope.representation_changed_fields.toLocaleString()} 个字段共有 ${invalidScope.representation_changed_values.toLocaleString()} 个值在类型推断时发生变化。可筛选有警告的字段查看详情，或更改字段类型以保留原值。`)}</p>
          <label className="checkbox-label"><input type="checkbox" checked={Boolean(settings(item).accept_representation_change)} onChange={event => { const accepted = event.target.checked; setEntries(current => current.map((entry, index) => index === active ? {...entry, representation_acceptance: {...entry.representation_acceptance, [entry.selection]: accepted ? JSON.stringify(baseSettings(entry)) : ''}} : entry)) }}/>{t('I accept these changes to the imported values or their representation.', '我接受这些导入值或其表示形式的变化。')}</label>
        </div>}
        {scope && <>
          <div className="import-field-navigation">
            {preview && <p className="muted" role="status">{preview.field_matches > 0
              ? t(`Fields ${preview.field_offset + 1}–${Math.min(preview.field_offset + preview.field_limit, preview.field_matches)} of ${preview.field_matches.toLocaleString()}`,
                  `显示字段 ${preview.field_offset + 1}–${Math.min(preview.field_offset + preview.field_limit, preview.field_matches)}，共 ${preview.field_matches.toLocaleString()} 个匹配字段`)
              : t('No matching fields', '没有匹配的字段')}
              {(search || flagged) && <> · {t(`${preview.field_total.toLocaleString()} fields in the source`, `来源共有 ${preview.field_total.toLocaleString()} 个字段`)}</>}
              {preview.flagged_fields > 0 && <> · {t(preview.flagged_fields === 1 ? '1 field with warnings' : `${preview.flagged_fields.toLocaleString()} fields with warnings`, `${preview.flagged_fields.toLocaleString()} 个字段有警告`)}</>}
            </p>}
            {(scope.field_offset > 0 || scope.next_field_offset !== null) && <div className="form-row">
              <button type="button" aria-disabled={!preview || preview.field_offset === 0} onClick={() => { if (preview && preview.field_offset > 0) setFieldView({...view, offset: Math.max(0, preview.field_offset - preview.field_limit)}) }}>{t('Previous fields', '上一组字段')}</button>
              <button type="button" aria-disabled={preview?.next_field_offset == null} onClick={() => { if (preview?.next_field_offset != null) setFieldView({...view, offset: preview.next_field_offset}) }}>{t('Next fields', '下一组字段')}</button>
            </div>}
          </div>
        </>}
        {item && fieldOptions?.length ? <>
          {(item.upload.delimiter || item.upload.format === 'xlsx') && <details className="import-text-fields"><summary>{t('Lock field types', '锁定字段类型')}</summary>
            <div className="tool-pick">{fieldOptions.map(column => <label key={column.name}><span>{column.name}</span><select aria-label={t(`Type for ${column.name}`, `${column.name} 的类型`)} value={item.column_types[item.selection || '__default__']?.[column.name] ?? ''} onChange={event => setEntries(current => current.map((entry, index) => {
              if (index !== active) return entry
              const key = entry.selection || '__default__'
              const column_types = {...(entry.column_types[key] ?? {})}
              if (event.target.value) column_types[column.name] = event.target.value
              else delete column_types[column.name]
              return {...entry, column_types: {...entry.column_types, [key]: column_types}}
            }))}><option value="">{t('Auto', '自动')}</option>{TYPE_OPTIONS.map(([value, label]) => <option key={value} value={value}>{t(label, ({Text: '文本', Integer: '整数', Number: '数值', 'Exact decimal': '精确小数', Boolean: '布尔值', Date: '日期', 'Date and time': '日期时间'} as Record<string, string>)[label])}</option>)}</select></label>)}</div>
          </details>}
          {['json', 'jsonl'].includes(item.upload.format) && <details className="import-text-fields"><summary>{t('Preserve JSON fields as text', '将 JSON 字段保留为文本')}</summary>
            <p className="muted">{t('Selected fields retain each source value as a JSON literal string, including quotes for strings. Missing fields become null; JSON null becomes the text "null".', '所选字段的每个源值会保存为 JSON 字面量文本，字符串保留引号。缺失字段变为空值；JSON null 则保存为文本“null”。')}</p>
            <div className="tool-pick">{fieldOptions.map(column => <label key={column.name}><input type="checkbox" checked={item.json_text_columns.includes(column.name)} onChange={event => setEntries(current => current.map((entry, index) => index === active ? {...entry, json_text_columns: event.target.checked ? [...entry.json_text_columns, column.name] : entry.json_text_columns.filter(name => name !== column.name)} : entry))} /><span>{column.name}</span></label>)}</div>
          </details>}
        </> : null}
        {sourceSupported && <label className="tool-checkbox">
          <input type="checkbox" checked={showSource} onChange={event => setShowSource(event.target.checked)} />
          {t('Compare source and parsed values', '并列核对源值与解析值')}
        </label>}
        {preview && <>
          {preview.import_warnings?.map((warning, index) => <div className="error-banner" key={`${warning.column}-${index}`}>{warning.kind === 'xlsx_error_cell' ? <>{t(`${warning.column}: ${warning.count} Excel error cells. Examples:`, `${warning.column}：${warning.count} 个 Excel 错误单元格。示例：`)} {warning.examples?.map(example => `${example.value}: ${example.error}`).join(' · ')}</> : warning.kind === 'xlsx_formula_cache' ? <>{t(`${warning.column}: ${warning.count} formula cells; ${warning.missing_cache_count} blank or missing cached values. Examples:`, `${warning.column}：${warning.count} 个公式单元格，${warning.missing_cache_count} 个缓存为空或缺失。示例：`)} {warning.examples?.map(example => example.value).join(' · ')}</> : warning.kind === 'json_representation' ? <>{t(`${warning.column}: ${warning.count} records changed value or structure during JSON inference. Select this field under “Preserve JSON fields as text” to retain the source value.`, `${warning.column}：${warning.count} 条记录在 JSON 类型推断时改变了值或结构；如需保留，请在“将 JSON 字段保留为文本”中选择该字段。`)} {warning.examples?.map(example => `${location(example)}: ${example.original_value} → ${display(example.converted_value)}`).join(' · ')}</> : warning.kind === 'header_changed' ? t(`Field ${warning.position}: ${JSON.stringify(warning.original_name)} → ${warning.output_name}.`, `第 ${warning.position} 个字段：${JSON.stringify(warning.original_name)} → ${warning.output_name}。`) : warning.kind === 'header_unverified' ? t('The source header mapping could not be verified. Inspect the displayed field names.', '无法核对源表头映射，请检查显示的字段名。') : warning.kind === 'temporal_text' ? t(`${warning.column}: ${warning.count} timestamps exceed microsecond precision; the entire field is kept as text to avoid truncation.`, `${warning.column}：${warning.count} 个时间值超过微秒精度；为避免截断，整个字段保留为文本。`) : warning.kind === 'timezone_normalized' ? <>{t(`${warning.column}: ${warning.count} timestamps are normalized to UTC; the original offset spelling is not retained. Lock to text to preserve it.`, `${warning.column}：${warning.count} 个时间值已转换为 UTC，原时区偏移写法不会保留；锁定为文本可保留。`)} {warning.examples?.map(example => `${location(example)}: ${example.original_value} → ${display(example.converted_value)}`).join(' · ')}</> : warning.kind === 'numeric_representation' ? <>{t(`${warning.column}: ${warning.count} values change spelling or numeric value. Lock this field to text to preserve them.`, `${warning.column}：${warning.count} 个值的字面形式或数值发生变化；锁定为文本可保留。`)} {warning.examples?.map(example => `${location(example)}: ${example.original_value} → ${display(example.converted_value)}`).join(' · ')}</> : warning.kind === 'mixed_types' ? t(`${warning.column}: mixed cell types (${warning.types.join(', ')}) are represented as text before applying any type lock; original cell types are not preserved.`, `${warning.column}：混合单元格类型（${warning.types.join('、')}）在应用类型锁定前先表示为文本，原单元格类型不会保留。`) : t(`${warning.column}: source values cannot be represented exactly in the inferred type and are represented as text before applying any type lock.`, `${warning.column}：源值无法用推断类型精确表示，在应用类型锁定前先表示为文本。`)}</div>)}
          {preview.type_locks?.filter(lock => lock.invalid_count > 0).map(lock => <div className="error-banner" key={lock.column}>{t(`${lock.column}: ${lock.invalid_count} values could not be converted to ${lock.type}.`, `${lock.column}：${lock.invalid_count} 个值无法转换为${({text: '文本', integer: '整数', number: '数值', decimal: '精确小数', boolean: '布尔值', date: '日期', datetime: '日期时间'} as Record<string, string>)[lock.type] ?? lock.type}。`)} {lock.examples.map(example => `${location(example)}: ${example.value}`).join(' · ')}</div>)}
          {preview.type_locks?.some(lock => lock.type === 'decimal') && <p className="muted">{t('Exact decimals use a shared scale with at most 38 digits. Values that cannot fit become null and are listed above.', '精确小数使用统一小数位数，最多 38 位；无法容纳的值会变为空值并在上方列出。')}</p>}
          {preview.type_locks?.some(lock => lock.type === 'number') && <p className="muted">{t('Number locks accept finite floating-point values. NaN, infinity and overflow become null and are listed above.', '数值类型锁定只接受有限浮点数；NaN、无穷大和溢出值会变为空值并在上方列出。')}</p>}
          {preview.type_locks?.some(lock => lock.type === 'date') && <p className="muted">{t('Date locks accept ISO dates and timezone-free timestamps. Timezone-aware timestamps cannot be converted implicitly.', '日期锁定接受 ISO 日期及无时区时间；带时区时间不会被隐式转换为日期。')}</p>}
          {preview.type_locks?.some(lock => lock.type === 'datetime') && <p className="muted">{t('Timezone-aware values are converted to UTC. If a field mixes aware and timezone-free values, timezone-free values become null. Fractions beyond six digits also become null.', '带时区的时间会转换为 UTC；同一字段同时存在带时区和无时区的时间时，无时区值会变为空值。超过六位小数秒的值也会变为空值。')}</p>}
          {preview.omitted_fields > 0 && <p role="status">{t(`${preview.omitted_fields} fields on this page have metadata too large to show.`, `本页有 ${preview.omitted_fields} 个字段的元数据过大，无法显示。`)}</p>}
          {preview.diagnostics_shortened && <p className="muted">{t('Long text in the diagnostics is shortened.', '诊断中的长文本已截短。')}</p>}
          {preview.row_preview_limited && <p role="status">{t('The preview reached its size limit. Search for a smaller set of fields to see more sample rows.', '预览已达到大小上限，缩小字段搜索范围可查看更多样本行。')}</p>}
          <p className="muted">{t(`Source rows ${preview.total.toLocaleString()} · Sample rows shown ${preview.rows.length}`, `来源共 ${preview.total.toLocaleString()} 行 · 当前显示 ${preview.rows.length} 行样本`)}</p>
          {preview.columns.length > 0 && <div className="preview-table" tabIndex={0} role="region" aria-label={t('Sample rows', '样本行')}>
            <table className={preview.source_rows ? 'source-comparison' : undefined}>
              <thead>
                <tr>
                  {preview.source_rows && <th scope="col">{t('Source location', '来源位置')}</th>}
                  {preview.columns.map(column => <th key={column.name} scope="col">
                    {column.name}<span className="preview-field-type">{column.dtype}</span>
                    {preview.source_rows && <span className="preview-column-pair">
                      <span>{t('Source', '源值')}</span><span>{t('Parsed', '解析值')}</span>
                    </span>}
                  </th>)}
                </tr>
              </thead>
              <tbody>{preview.rows.map((row, index) => {
                const span = preview.source_line_spans?.[index]
                const source = preview.source_rows?.[index]
                const flags = preview.truncated_cells[index]
                const originalFlags = preview.source_truncated_cells?.[index]
                return <tr key={index}>
                  {source && <th scope="row">{location({row: index + 2, line_start: span?.[0], line_end: span?.[1]})}</th>}
                  {preview.columns.map(({name}) => {
                    const parsed = previewValue(row[name], Object.hasOwn(flags, name) ? flags[name] : undefined)
                    if (!source) return <td key={name} {...parsed} />
                    const original = previewValue(source[name], originalFlags && Object.hasOwn(originalFlags, name) ? originalFlags[name] : undefined)
                    return <td key={name} className="preview-pair">
                      <div className="preview-column-pair"><span {...original} /><span {...parsed} /></div>
                    </td>
                  })}
                </tr>
              })}</tbody>
            </table>
          </div>}
        </>}
      </>}
    </div>
    <footer>{loading ? <button autoFocus disabled={stopping} onClick={() => { stopRequested.current = true; setStopping(true) }}>
      {t('Stop after current item', '完成当前项后停止')}
    </button> : <>
      {unreviewed > 0 && <span className="muted" role="status">{t(`${unreviewed} selections still need preview`, `还有 ${unreviewed} 项需要预览`)}</span>}
      {stageFailures.length > 0 && entries.length > 0 && <span className="muted">{t(
        `${stageFailures.length} failed file(s) will not be imported until replaced or retried.`,
        `${stageFailures.length} 个失败文件需要替换或重试后才能导入。`,
      )}</span>}
      <button onClick={closeDialog}>{t('Close', '关闭')}</button>
      <button disabled={!lockAcquired || pending || crossTabUnavailable || !(entries.length || stageFailures.length || unprocessed.length)} onClick={saveForLater}>{t('Save for later', '保存并稍后继续')}</button>
      <button className="primary" onClick={() => void commit()} disabled={pending || !entries.length || unreviewed > 0 || entries.some(entry => entry.upload.format === 'xlsx' && !entry.sheets.length) || !preview || Boolean(previewError)}>
        <Check size={15}/> {t('Import', '导入')} {entries.length || ''}
      </button>
    </>}</footer>
  </dialog>
}
