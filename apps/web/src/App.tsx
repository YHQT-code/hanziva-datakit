import { useCallback, useEffect, useId, useMemo, useRef, useState, type DragEvent } from 'react'
import {
  ArrowDownToLine, ArrowLeftRight, BarChart3, ChartNoAxesCombined, ChevronDown, ChevronRight, Download,
  CircleCheck, CloudUpload, CodeXml, Columns3, Database, Ellipsis, FileSpreadsheet, GitCompareArrows,
  History as HistoryIcon, Layers3, LoaderCircle, Menu, Moon, PanelRight, Plus, Redo2, ShieldCheck,
  Sparkles, Sun, Table2, Trash2, Undo2, Upload, Workflow, X,
} from 'lucide-react'
import Browser, { typeMark, type CellReview } from './Browser'
import CellReviewPanel from './CellReviewPanel'
import BackupVerificationDialog from './BackupVerificationDialog'
import DeliveryVerificationDialog from './DeliveryVerificationDialog'
import ComparisonVerificationDialog from './ComparisonVerificationDialog'
import ConversionVerificationDialog from './ConversionVerificationDialog'
import HistoryCleanupDialog from './HistoryCleanupDialog'
import ImportDialog, { readImportDraft } from './ImportDialog'
import { browserStore, listImportSnapshots, releaseImportSession } from './importDraft'
import InspectorFields from './InspectorFields'
import TaskHistoryDialog from './TaskHistoryDialog'
import Tools, { downloadPrepared, saveJSON, startPreparedDownload } from './Tools'
import { display, request, type Dataset, type Field, type History, type Lang } from './client'
import { wrapDialogTab } from './dialogKeyboard'
import { localizeError } from './errors'

const tools = [
  ['browser', 'Data browser', '数据浏览', Table2],
  ['clean', 'Clean data', '数据清洗', Sparkles],
  ['quality', 'Data quality', '质量检测', ShieldCheck],
  ['analysis', 'Analysis', '数据分析', ChartNoAxesCombined],
  ['charts', 'Visualization', '数据可视化', BarChart3],
  ['convert', 'Format converter', '格式转换', ArrowLeftRight],
  ['compare', 'Compare files', '文件对比', GitCompareArrows],
  ['sql', 'SQL workbench', 'SQL 工作台', CodeXml],
  ['pipeline', 'Pipelines', '处理流水线', Workflow],
] as const
type View = typeof tools[number][0]
const NARROW_WORKSPACE = '(max-width: 740px)'
type WorkspaceRecovery = {moved: number; failed: number; quarantined: number; partials_failed: number; directory: string | null; error: string | null;
  workspace_id: string; migration_occurred: boolean; pre_migration_backup: {path: string; sha256: string; bytes: number; from_schema: number; to_schema: number; available: boolean} | null}
type StorageStatus = {
  snapshot_count: number; current_bytes: number; history_bytes: number; missing_snapshots: number
  free_bytes: number; pending_history_files: number; pending_history_bytes: number
}
type BackupReceipt = {filename: string; bytes: number; sha256: string; datasets: number; versions: number}

function readLocal(key: string) {
  try { return localStorage.getItem(key) } catch { return null }
}
function writeLocal(key: string, value: string) {
  try { localStorage.setItem(key, value) } catch { /* optional preferences */ }
}

function initialLocale(): Lang {
  const saved = readLocal('datakit.locale')
  if (saved === 'zh' || saved === 'en') return saved
  const preferred = (navigator.languages.length ? navigator.languages : [navigator.language])
    .find(locale => /^(zh|en)(-|$)/i.test(locale))
  return /^zh(-|$)/i.test(preferred ?? '') ? 'zh' : 'en'
}

export default function App() {
  const [lang, setLang] = useState<Lang>(initialLocale)
  const [theme, setTheme] = useState(() => readLocal('datakit.theme') === 'dark' ? 'dark' : 'light')
  const t = (en: string, zh: string) => lang === 'zh' ? zh : en
  const [datasets, setDatasets] = useState<Dataset[]>([])
  const [workspaceEpoch, setWorkspaceEpoch] = useState(0)
  const [active, setActive] = useState(() => readLocal('datakit.active') ?? '')
  const [view, setView] = useState<View>('browser')
  const [rowTarget, setRowTarget] = useState<{dataset: string; row: number; column: string | null; revision: number}>()
  const [fieldFilterTarget, setFieldFilterTarget] = useState<{dataset: string; revision: number; column: string; op: string}>()
  const [busy, setBusy] = useState(true)
  const [problem, setProblem] = useState('')
  const [notice, setNotice] = useState('')
  const [narrow, setNarrow] = useState(() => window.matchMedia(NARROW_WORKSPACE).matches)
  const [sidebar, setSidebar] = useState(false)
  const [inspector, setInspector] = useState(() => !narrow)
  const [inspectorTab, setInspectorTab] = useState<'fields' | 'history'>('fields')
  const [expanded, setExpanded] = useState(true)
  const [selected, setSelected] = useState('')
  const [cellReview, setCellReview] = useState<CellReview>()
  const [hidden, setHidden] = useState<string[]>([])
  const [pinned, setPinned] = useState<string[]>([])
  const [preferencesDataset, setPreferencesDataset] = useState('')
  const [fields, setFields] = useState<Field[]>([])
  const [foundNulls, setFoundNulls] = useState<number>()
  const [summaryError, setSummaryError] = useState('')
  const [summaryRetry, setSummaryRetry] = useState(0)
  const [inspectorRetry, setInspectorRetry] = useState(0)
  const [history, setHistory] = useState<History>()
  const [reviewExportPosition, setReviewExportPosition] = useState<string>()
  const [inspectorError, setInspectorError] = useState('')
  const [pendingImport, setPendingImport] = useState<{files: File[]; orderExercise: boolean; draftId?: string} | undefined>(
    () => readImportDraft() ? {files: [], orderExercise: false} : undefined,
  )
  const [recoverableImports, setRecoverableImports] = useState<ReturnType<typeof listImportSnapshots>>([])
  const [workspaceContextReady, setWorkspaceContextReady] = useState(false)
  const [exerciseDataset, setExerciseDataset] = useState(() => readLocal('datakit.order-exercise'))
  const [dragging, setDragging] = useState(false)
  const [catalogMenu, setCatalogMenu] = useState(false)
  const [workspaceMenu, setWorkspaceMenu] = useState(false)
  const [historyCleanup, setHistoryCleanup] = useState(false)
  const [taskHistory, setTaskHistory] = useState(false)
  const [deliveryVerification, setDeliveryVerification] = useState(false)
  const [backupVerification, setBackupVerification] = useState(false)
  const [comparisonVerification, setComparisonVerification] = useState(false)
  const [conversionVerification, setConversionVerification] = useState(false)
  const [storage, setStorage] = useState<StorageStatus>()
  const [storageError, setStorageError] = useState('')
  const [recovery, setRecovery] = useState<WorkspaceRecovery>()
  const [versionInfo, setVersionInfo] = useState<{version: string; origin: string; distribution_version: string | null; metadata_mismatch: boolean}>()
  const [versionWarningDismissed, setVersionWarningDismissed] = useState(false)
  const [migrationNoticeDismissed, setMigrationNoticeDismissed] = useState(false)
  const [confirmDelete, setConfirmDelete] = useState(false)
  const [working, setWorking] = useState(false)
  const [backupWorking, setBackupWorking] = useState(false)
  const [backupReceipt, setBackupReceipt] = useState<BackupReceipt>()
  const backupController = useRef<AbortController | null>(null)
  const reviewExportController = useRef<AbortController | null>(null)
  const picker = useRef<HTMLInputElement>(null)
  const restorePicker = useRef<HTMLInputElement>(null)
  const mobileMenuButton = useRef<HTMLButtonElement>(null)
  const mobileNavigation = useRef<HTMLDialogElement>(null)
  const desktopNavigation = useRef<HTMLElement>(null)
  const restoreDesktopNavigation = useRef(false)
  const workspaceMain = useRef<HTMLElement>(null)
  const workspaceMenuButton = useRef<HTMLButtonElement>(null)
  const deliveryTrigger = useRef<HTMLButtonElement | null>(null)
  const datasetMenuButton = useRef<HTMLButtonElement>(null)
  const inspectorToggle = useRef<HTMLButtonElement>(null)
  const inspectorTrigger = useRef<HTMLButtonElement | null>(null)
  const inspectorSearch = useRef<HTMLInputElement>(null)
  const inspectorClose = useRef<HTMLButtonElement>(null)
  const dragDepth = useRef(0)
  const deleteDialog = useRef<HTMLDialogElement>(null)
  const deleteTitle = useId()
  const inspectorId = useId()
  const inspectorTitle = useId()
  const navigationId = useId()
  const navigationTitle = useId()

  const dataset = datasets.find(item => item.id === active) ?? datasets[0]
  const inOrderExercise = Boolean(dataset && dataset.id === exerciseDataset)
  const viewLabel = tools.find(item => item[0] === view)!
  const label = t(viewLabel[1], viewLabel[2])
  const ToolIcon = viewLabel[3]
  const profileField = dataset?.columns.find(item => item.name === selected)?.name ?? dataset?.columns[0]?.name
  const activeField = fields.find(item => item.name === profileField)
  const hiddenNames = useMemo(() => new Set(hidden), [hidden])
  const inspectorOpen = view === 'browser' && Boolean(dataset) && inspector
  const reviewedCell = inspectorOpen && inspectorTab === 'fields' && cellReview &&
    cellReview.dataset === dataset?.id && cellReview.revision === dataset.revision ? cellReview : undefined

  const refresh = useCallback(async () => {
    setBusy(true)
    setProblem('')
    try { setDatasets(await request<Dataset[]>('/datasets')) }
    catch (failure) { setProblem((failure as Error).message) }
    finally { setBusy(false) }
  }, [])
  useEffect(() => { void refresh() }, [refresh])
  useEffect(() => () => { backupController.current?.abort(); reviewExportController.current?.abort() }, [])
  useEffect(() => {
    const controller = new AbortController()
    void request<WorkspaceRecovery>('/workspace/recovery', undefined, 'GET', controller.signal).then(info => {
      setRecovery(info)
      const draft = readImportDraft()
      if (draft?.workspace_id && draft.workspace_id !== info.workspace_id) {
        if (draft.id) releaseImportSession(browserStore('sessionStorage'), draft.id)
        setPendingImport(current => current?.files.length ? current : undefined)
        setNotice(t('An unfinished import belongs to another workspace. Reopen that workspace to continue.', '未完成导入属于另一个工作区，请重新打开原工作区后继续。'))
      }
    }).catch(() => {
      if (readImportDraft()?.workspace_id) setPendingImport(current => current?.files.length ? current : undefined)
    }).finally(() => { if (!controller.signal.aborted) setWorkspaceContextReady(true) })
    void request<{version: string; origin: string; distribution_version: string | null; metadata_mismatch: boolean}>('/version-details', undefined, 'GET', controller.signal).then(setVersionInfo).catch(() => {})
    return () => controller.abort()
  }, [])
  useEffect(() => {document.documentElement.lang = lang === 'zh' ? 'zh-CN' : 'en'; writeLocal('datakit.locale', lang)}, [lang])
  useEffect(() => {
    const refresh = () => setRecoverableImports(navigator.locks && recovery?.workspace_id ? listImportSnapshots(browserStore('localStorage'), recovery.workspace_id) : [])
    refresh()
    window.addEventListener('storage', refresh)
    return () => window.removeEventListener('storage', refresh)
  }, [recovery?.workspace_id])
  useEffect(() => {document.documentElement.dataset.theme = theme; writeLocal('datakit.theme', theme)}, [theme])
  useEffect(() => { if (active) writeLocal('datakit.active', active) }, [active])
  useEffect(() => {
    if (!dataset) return
    let stored: Record<string, {hidden?: string[]; pinned?: string[]; selected?: string}> = {}
    try {
      const value = JSON.parse(readLocal('datakit.column-preferences') || '{}')
      if (value && typeof value === 'object' && !Array.isArray(value)) stored = value
    } catch { /* Invalid or unavailable optional preferences are ignored. */ }
    const saved = stored[dataset.id] || {}
    const names = new Set(dataset.columns.map(column => column.name))
    const targetField = rowTarget?.dataset === dataset.id && rowTarget.revision === dataset.revision ? rowTarget.column : null
    const hiddenFields = Array.isArray(saved.hidden) ? saved.hidden.filter(name => names.has(name) && name !== targetField) : []
    setHidden(hiddenFields.length >= names.size && names.size ? hiddenFields.slice(0, -1) : hiddenFields)
    setPinned(Array.isArray(saved.pinned) ? saved.pinned.filter(name => names.has(name)) : [])
    setSelected(targetField && names.has(targetField) ? targetField : typeof saved.selected === 'string' && names.has(saved.selected) ? saved.selected : '')
    setPreferencesDataset(dataset.id)
    setCatalogMenu(false)
  }, [dataset?.id])
  useEffect(() => {
    if (!dataset || preferencesDataset !== dataset.id) return
    let stored: Record<string, unknown> = {}
    try {
      const value = JSON.parse(readLocal('datakit.column-preferences') || '{}')
      if (value && typeof value === 'object' && !Array.isArray(value)) stored = value
    } catch { /* Invalid or unavailable optional preferences are ignored. */ }
    stored[dataset.id] = {hidden, pinned, selected}
    writeLocal('datakit.column-preferences', JSON.stringify(stored))
  }, [dataset?.id, preferencesDataset, hidden, pinned, selected])
  useEffect(() => {
    setFields([])
    setInspectorError('')
    if (!dataset || view !== 'browser' || !inspector || inspectorTab !== 'fields' || !profileField) return
    const controller = new AbortController()
    const query = new URLSearchParams({revision: String(dataset.revision), field: profileField})
    request<{fields: Field[]}>('/datasets/' + dataset.id + '/profile?' + query, undefined, 'GET', controller.signal)
      .then(profile => setFields(profile.fields)).catch(error => { if (!controller.signal.aborted) setInspectorError(error.message) })
    return () => controller.abort()
  }, [dataset?.id, dataset?.revision, inspectorTab, inspector, profileField, view, inspectorRetry])
  useEffect(() => {
    setHistory(undefined)
    if (!dataset || view !== 'browser' || !inspector || inspectorTab !== 'history') return
    const controller = new AbortController()
    request<History>('/datasets/' + dataset.id + '/history', undefined, 'GET', controller.signal)
      .then(setHistory).catch(error => { if (!controller.signal.aborted) setInspectorError(error.message) })
    return () => controller.abort()
  }, [dataset?.id, dataset?.revision, inspectorTab, inspector, view, inspectorRetry])
  useEffect(() => {
    setFoundNulls(undefined)
    setSummaryError('')
    if (!dataset || view !== 'browser') return
    const controller = new AbortController()
    request<{nulls: number}>('/datasets/' + dataset.id + '/null-summary?revision=' + dataset.revision, undefined, 'GET', controller.signal)
      .then(summary => setFoundNulls(summary.nulls)).catch(error => { if (!controller.signal.aborted) setSummaryError(error.message) })
    return () => controller.abort()
  }, [dataset?.id, dataset?.revision, view, summaryRetry])
  useEffect(() => {
    if (!notice) return
    const timer = setTimeout(() => setNotice(''), 4500)
    return () => clearTimeout(timer)
  }, [notice])
  useEffect(() => { if (confirmDelete) deleteDialog.current?.showModal() }, [confirmDelete])
  useEffect(() => {
    const media = window.matchMedia(NARROW_WORKSPACE)
    function resized(event: MediaQueryListEvent) {
      if (!event.matches) {
        restoreDesktopNavigation.current = document.activeElement === mobileMenuButton.current
        mobileNavigation.current?.close()
      }
      setNarrow(event.matches)
    }
    media.addEventListener('change', resized)
    return () => media.removeEventListener('change', resized)
  }, [])
  useEffect(() => {
    if (narrow || (!sidebar && !restoreDesktopNavigation.current)) return
    restoreDesktopNavigation.current = false
    requestAnimationFrame(() => {
      const current = desktopNavigation.current?.querySelector<HTMLElement>('[aria-current="page"]')
      if (current?.getClientRects().length) current.focus()
    })
    if (sidebar) setSidebar(false)
  }, [narrow, sidebar])
  useEffect(() => {
    const menu = mobileNavigation.current
    if (!narrow || !sidebar || !menu || menu.open) return
    menu.showModal()
    menu.querySelector<HTMLElement>('[aria-current="page"]')?.focus()
  }, [narrow, sidebar])
  useEffect(() => {
    function keys(event: KeyboardEvent) {
      if (!event.defaultPrevented && !event.altKey && !document.querySelector('dialog[open]') && (event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'o') {
        event.preventDefault()
        picker.current?.click()
      }
    }
    window.addEventListener('keydown', keys)
    return () => window.removeEventListener('keydown', keys)
  }, [])

  function update(item: Dataset) {
    setDatasets(current => current.some(row => row.id === item.id) ? current.map(row => row.id === item.id ? item : row) : [...current, item])
    if (!datasets.some(row => row.id === item.id)) setActive(item.id)
  }
  function imported(items: Dataset[], exerciseId?: string) {
    for (const item of items) update(item)
    if (exerciseId) {
      setActive(exerciseId)
      setExerciseDataset(exerciseId)
      writeLocal('datakit.order-exercise', exerciseId)
    }
    if (items.length) {setView('browser'); setNotice(t('Files imported', '文件已导入'))}
  }
  function closeNavigation() {
    mobileNavigation.current?.close()
    setSidebar(false)
    mobileMenuButton.current?.focus({preventScroll: true})
  }
  function navigate(next: View, focusWorkspace = false) {
    setRowTarget(undefined); setFieldFilterTarget(undefined); setView(next); setSidebar(false)
    if (sidebar) {
      mobileNavigation.current?.close()
      setInspector(false)
    }
    if (focusWorkspace || sidebar) requestAnimationFrame(() => {
      const heading = workspaceMain.current?.querySelector<HTMLElement>('h1[tabindex]')
      const destination = heading ?? workspaceMain.current
      destination?.focus({preventScroll: true})
    })
  }
  function filterFromProfile(op: string) {
    if (!dataset || !activeField) return
    setHidden(current => current.filter(name => name !== activeField.name))
    setRowTarget(undefined)
    setFieldFilterTarget({dataset: dataset.id, revision: dataset.revision, column: activeField.name, op})
    if (narrow) {
      setInspector(false)
      requestAnimationFrame(() => workspaceMain.current?.focus({preventScroll: true}))
    }
  }
  async function exportReviewedHistory(position: number, pipelineStep?: number) {
    if (!dataset || reviewExportController.current) return
    const controller = new AbortController()
    reviewExportController.current = controller
    setReviewExportPosition(`${position}:${pipelineStep ?? 0}`)
    try {
      const path = `/datasets/${encodeURIComponent(dataset.id)}/history/${position}/duplicate-review/export`
      if (await downloadPrepared(path, '/report-downloads', {revision: dataset.revision, ...(pipelineStep ? {pipeline_step: pipelineStep} : {})}, controller.signal)) {
        setNotice(t('The duplicate decisions were sent to browser downloads.', '重复记录决定明细已交给浏览器下载。'))
      }
    } catch (error) {
      if (!controller.signal.aborted) setNotice(localizeError(error instanceof Error ? error.message : String(error), lang))
    } finally {
      if (reviewExportController.current === controller) { reviewExportController.current = null; setReviewExportPosition(undefined) }
    }
  }
  function openDataRow(row: number, column: string | null, revision: number, id = dataset?.id) {
    if (!id || !datasets.some(item => item.id === id)) return
    if (id !== dataset?.id) setActive(id)
    else if (column) {
      setHidden(current => current.filter(name => name !== column))
      setSelected(column)
    }
    if (narrow) setInspector(false)
    setFieldFilterTarget(undefined)
    setRowTarget({dataset: id, row, column, revision})
    setView('browser')
  }
  function openInspector(trigger: HTMLButtonElement, tab = inspectorTab) {
    inspectorTrigger.current = trigger
    setInspectorTab(tab)
    setInspector(true)
    requestAnimationFrame(() => {
      const first = tab === 'fields' ? inspectorSearch.current : inspectorClose.current
      first?.focus()
    })
  }
  function closeInspector() {
    setInspector(false)
    requestAnimationFrame(() => {
      const trigger = inspectorTrigger.current
      const destination = trigger?.isConnected ? trigger : inspectorToggle.current
      destination?.focus({preventScroll: true})
    })
  }
  function toggleWorkspaceMenu() {
    if (!workspaceMenu) {
      setStorageError('')
      setStorage(undefined)
      void request<StorageStatus>('/workspace/storage')
        .then(setStorage).catch(error => setStorageError(localizeError(error.message, lang)))
      void request<WorkspaceRecovery>('/workspace/recovery').then(setRecovery).catch(() => {})
    }
    setWorkspaceMenu(!workspaceMenu)
  }
  function openDeliveryVerification(trigger: HTMLButtonElement) {
    deliveryTrigger.current = trigger
    setWorkspaceMenu(false)
    setDeliveryVerification(true)
  }
  function closeDeliveryVerification() {
    setDeliveryVerification(false)
    const trigger = deliveryTrigger.current
    deliveryTrigger.current = null
    requestAnimationFrame(() => (trigger?.isConnected ? trigger : workspaceMenuButton.current)?.focus())
  }
  function historyCleaned(changed: Dataset[]) {
    const byId = new Map(changed.map(item => [item.id, item]))
    setDatasets(current => current.map(item => byId.get(item.id) ?? item))
    setInspectorRetry(value => value + 1)
    if (view === 'clean') setWorkspaceEpoch(epoch => epoch + 1)
  }
  function closeHistoryCleanup() {
    setHistoryCleanup(false)
    requestAnimationFrame(() => workspaceMenuButton.current?.focus())
  }
  const sizeLabel = (bytes: number) => bytes >= 1024 ** 3 ? `${(bytes / 1024 ** 3).toFixed(2)} GiB` : `${(bytes / 1024 ** 2).toFixed(2)} MiB`
  function chooseFiles(files: File[], exercise = false) {
    if (files.length) setPendingImport(current => current ?? {files: files.slice(0, 30), orderExercise: exercise})
  }
  async function backupWorkspace() {
    setWorkspaceMenu(false)
    setWorking(true)
    setBackupWorking(true)
    const controller = new AbortController()
    backupController.current = controller
    try {
      const prepared = await request<BackupReceipt & {download_token: string}>('/workspace/backups', {}, 'POST', controller.signal)
      if (startPreparedDownload(prepared, '/workspace/backups', controller.signal)) {
        setBackupReceipt({filename: prepared.filename, bytes: prepared.bytes, sha256: prepared.sha256,
          datasets: prepared.datasets, versions: prepared.versions})
        setNotice(t('The backup was sent to your browser downloads.', '备份已交给浏览器下载。'))
      }
    } catch (error) {
      setNotice(controller.signal.aborted
        ? t('Cancellation requested. Backup preparation will stop at a safe point.', '已请求取消，备份将在安全位置停止。')
        : localizeError((error as Error).message, lang))
    } finally {
      if (backupController.current === controller) backupController.current = null
      setBackupWorking(false)
      setWorking(false)
    }
  }
  async function restoreWorkspace(file?: File) {
    if (!file) return
    setWorkspaceMenu(false)
    setWorking(true)
    try {
      const form = new FormData()
      form.set('file', file)
      const result = await request<{datasets: Dataset[]; safety_backup: string; safety_backup_kind: 'archive' | 'workspace_directory'}>('/workspace/restore', form)
      setDatasets(result.datasets)
      setActive(result.datasets[0]?.id ?? '')
      setWorkspaceEpoch(epoch => epoch + 1)
      setView('browser')
      void request<WorkspaceRecovery>('/workspace/recovery').then(setRecovery).catch(() => {})
      setNotice(result.safety_backup_kind === 'workspace_directory'
        ? t(`Workspace restored. Previous workspace kept in ${result.safety_backup}.`, `工作区已恢复。原工作区目录已保留为 ${result.safety_backup}。`)
        : t(`Workspace restored. Safety backup: ${result.safety_backup}`, `工作区已恢复。恢复前备份：${result.safety_backup}`))
    } catch (error) { setNotice((error as Error).message) }
    finally { setWorking(false) }
  }
  function chooseWorkspaceRestore() {
    setWorkspaceMenu(false)
    if (window.confirm(t('Restore replaces the current workspace. DataKit keeps a safety backup or preserves the previous workspace directory. Continue?', '恢复会替换当前工作区。DataKit 会保留安全备份或原工作区目录。是否继续？'))) {
      restorePicker.current?.click()
    }
  }
  function fileDrag(event: DragEvent) {
    return event.dataTransfer.types.includes('Files')
  }
  function toggleField(name: string) {
    if (!hiddenNames.has(name) && dataset?.columns.every(column => column.name === name || hiddenNames.has(column.name))) {
      setNotice(t('Keep at least one field visible.', '请至少保留一个可见字段。'))
      return
    }
    setHidden(current => current.includes(name) ? current.filter(field => field !== name) : [...current, name])
  }

  async function move(direction: 'undo' | 'redo') {
    if (!dataset || working || !(direction === 'undo' ? dataset.can_undo : dataset.can_redo)) return
    setWorking(true)
    try {
      const result = await request<Dataset & {skipped_unavailable?: number}>('/datasets/' + dataset.id + '/history/' + direction, {revision: dataset.revision})
      update(result)
      const skipped = result.skipped_unavailable
      if (skipped) setNotice(t(
        `Opened a readable version. Unavailable snapshots skipped ${skipped}.`,
        `已打开可读取的版本，跳过 ${skipped} 个不可用快照。`,
      ))
      else setNotice(direction === 'undo' ? t('Change undone', '已撤销改动') : t('Change restored', '已重做改动'))
    } catch (failure) {setNotice((failure as Error).message)}
    finally {setWorking(false)}
  }
  async function remove() {
    if (!dataset) return
    setWorking(true)
    try {
      await request('/datasets/' + dataset.id, undefined, 'DELETE')
      setDatasets(current => current.filter(item => item.id !== dataset.id))
      setActive('')
      closeDelete()
      setNotice(t('Dataset removed', '已移除数据集'))
    } catch (failure) {setNotice((failure as Error).message)}
    finally {setWorking(false)}
  }
  function closeDelete() {
    deleteDialog.current?.close()
    setConfirmDelete(false)
    requestAnimationFrame(() => (datasetMenuButton.current ?? workspaceMain.current)?.focus())
  }
  async function loadDemo() {
    setWorking(true)
    try {const item = await request<Dataset>('/demo', {}); update(item); setActive(item.id); navigate('browser')}
    catch (failure) {setNotice((failure as Error).message)}
    finally {setWorking(false)}
  }

  async function importOrderExample() {
    setWorking(true)
    try {
      const response = await fetch('/api/examples/seven-orders/import_edge_cases.csv')
      if (!response.ok) throw new Error(t('Could not load the bundled order example.', '无法读取内置订单示例。'))
      const file = new File([await response.blob()], 'import_edge_cases.csv', {type: 'text/csv'})
      if (sidebar) closeNavigation()
      chooseFiles([file], true)
    } catch (failure) {setNotice((failure as Error).message)}
    finally {setWorking(false)}
  }

  const navigation = <div className="sidebar-inner">
    {narrow ? <div className="sidebar-mobile-heading">
      <h2 id={navigationTitle}>{t('Workspace navigation', '工作区导航')}</h2>
      <button className="icon-button" onClick={closeNavigation} aria-label={t('Close navigation', '关闭导航')}><X size={16}/></button>
    </div> : <div className="sidebar-caption">{t('Workspace', '工作区')}</div>}
    <nav aria-label={t('Data tools', '数据工具')}>
      {tools.map(([value, en, zh, Icon]) => <button key={value} className={'nav-item' + (view === value ? ' active' : '')} aria-current={view === value ? 'page' : undefined} onClick={() => navigate(value)}><Icon size={17}/><span>{t(en, zh)}</span></button>)}
    </nav>
    <div className="sidebar-rule"/>
    {dataset && <details className="order-example">
      <summary>{t('Seven-order exercise', '七行订单演练')}</summary>
      <p>{t('Inspect import warnings and repair one synthetic order.', '查看导入警告并修正一笔合成订单。')}</p>
      <button type="button" disabled={working || busy} onClick={() => void importOrderExample()}>{t('Import sample orders', '导入示例订单')}</button>
      <a href="/api/examples/seven-orders/import_edge_cases.pipeline.json" download>{t('Download pipeline JSON', '下载流水线 JSON')}</a>
    </details>}
    <div className="sidebar-rule"/>
    <div className="catalog-title"><button className="bare" onClick={() => setExpanded(!expanded)} aria-expanded={expanded}>{expanded ? <ChevronDown size={15}/> : <ChevronRight size={15}/>} {t('Datasets', '数据集')} <small>{datasets.length}</small></button>
      <button className="icon-button" aria-label={t('Add dataset', '添加数据集')} onClick={() => {
        if (sidebar) closeNavigation()
        picker.current?.click()
      }}><Plus size={16}/></button></div>
    {expanded && <div className="catalog">
      {datasets.map(item => <button className={'catalog-item' + (item.id === dataset?.id ? ' active' : '')} key={item.id} onClick={() => {setActive(item.id); navigate('browser')}} title={item.name}>
        <FileSpreadsheet size={15}/><span>{item.name}</span></button>)}
      {!datasets.length && <p className="muted">{t('No datasets yet', '暂无数据集')}</p>}
    </div>}
  </div>

  return <div className="app"
    onDragEnter={event => {if (fileDrag(event)) {event.preventDefault(); dragDepth.current += 1; setDragging(true)}}}
    onDragOver={event => {if (fileDrag(event)) {event.preventDefault(); event.dataTransfer.dropEffect = 'copy'}}}
    onDragLeave={event => {if (fileDrag(event)) {dragDepth.current = Math.max(0, dragDepth.current - 1); if (!dragDepth.current) setDragging(false)}}}
    onDrop={event => {if (fileDrag(event)) {event.preventDefault(); dragDepth.current = 0; setDragging(false); chooseFiles(Array.from(event.dataTransfer.files))}}}>
    <a className="skip-workspace" href="#main-workspace" onClick={event => {
      if (inspectorOpen && narrow) {
        event.preventDefault()
        const destination = inspectorSearch.current ?? inspectorClose.current
        destination?.focus()
      }
    }}>{t('Skip to workspace', '跳到工作区')}</a>
    <input ref={picker} type="file" hidden multiple accept=".csv,.tsv,.xlsx,.json,.jsonl,.ndjson,.parquet,.sqlite,.sqlite3,.db" onChange={event => {chooseFiles(Array.from(event.target.files ?? [])); event.currentTarget.value = ''}}/>
    <input ref={restorePicker} type="file" hidden accept=".zip,application/zip" onChange={event => {void restoreWorkspace(event.target.files?.[0]); event.currentTarget.value = ''}}/>
    <header className="topbar">
      <button ref={mobileMenuButton} className="icon-button mobile-menu" onClick={() => setSidebar(true)}
        aria-expanded={sidebar} aria-controls={sidebar ? navigationId : undefined} aria-haspopup="dialog"
        aria-label={t('Open navigation', '打开导航')}><Menu size={20}/></button>
      <button className="brand bare" onClick={() => navigate('browser')} aria-label="HANZIVA DataKit">
        <span className="brand-mark"><Layers3 size={20} strokeWidth={2.1}/></span>
        <span><small>HANZIVA</small><strong>DataKit</strong></span>
      </button>
      <div className="crumbs"><span>{t('Workspace', '工作区')}</span><ChevronRight size={14}/><strong>{label}</strong></div>
      <div className="top-actions">
        <button className="locale" onClick={() => setLang(lang === 'zh' ? 'en' : 'zh')} title={t('Switch to Chinese', '切换到英文')}>{lang === 'zh' ? 'EN' : '中文'}</button>
        <button className="icon-button" aria-label={t('Switch color theme', '切换主题')} onClick={() => setTheme(theme === 'dark' ? 'light' : 'dark')}>{theme === 'dark' ? <Sun size={17}/> : <Moon size={17}/>}</button>
        <div className="menu-anchor"><button ref={workspaceMenuButton} className="icon-button" aria-label={t('Workspace backup and restore', '工作区备份与恢复')} aria-expanded={workspaceMenu} disabled={working} onClick={toggleWorkspaceMenu}><Database size={16}/></button>
          {workspaceMenu && <div className="mini-menu workspace-menu"><button disabled={working} onClick={() => void backupWorkspace()}><Download size={14}/>{t('Download workspace backup', '下载工作区备份')}</button><button disabled={working} onClick={chooseWorkspaceRestore}><Upload size={14}/>{t('Restore from backup', '从备份恢复')}</button>
            {recoverableImports.length > 0 && <div className="workspace-recovery-note"><strong>{t('Unfinished imports in this browser', '此浏览器中的未完成导入')}</strong>
              <p>{t('Only continue in one tab. File names and parsing settings are kept in browser storage.', '请只在一个标签页中继续。文件名及解析设置保存在浏览器存储中。')}</p>
              {recoverableImports.map(item => <button key={item.id} disabled={working || !!pendingImport} onClick={() => {setWorkspaceMenu(false); setPendingImport({files: [], orderExercise: false, draftId: item.id})}}>{t('Continue', '继续')} · {item.names.slice(0, 2).join('、') || t('Import', '导入')}{item.names.length > 2 && ` +${item.names.length - 2}`}</button>)}
            </div>}
            <button onClick={() => {setWorkspaceMenu(false); setTaskHistory(true)}}><HistoryIcon size={14}/>{t('Workspace task history', '工作区任务历史')}</button>
            <button onClick={() => {setWorkspaceMenu(false); setBackupVerification(true)}}><ShieldCheck size={14}/>{t('Verify workspace backup', '核验工作区备份')}</button>
            {backupReceipt && <div className="workspace-recovery-note"><strong>{t('Last prepared backup', '最近一次准备的备份')}</strong>
              <p>{backupReceipt.filename} · {backupReceipt.bytes.toLocaleString()} B</p><code>{backupReceipt.sha256}</code>
              <p>{t('Confirm the download in your browser.', '请在浏览器中确认下载完成。')}</p>
              <button onClick={() => saveJSON(backupReceipt, `${backupReceipt.filename}.receipt.json`)}>{t('Save backup receipt', '保存备份回执')}</button></div>}
            <button onClick={event => openDeliveryVerification(event.currentTarget)}><ShieldCheck size={14}/>{t('Verify delivery ZIP', '核验交付 ZIP')}</button>
            <button onClick={() => {setWorkspaceMenu(false); setComparisonVerification(true)}}><ShieldCheck size={14}/>{t('Verify or count comparison export', '核验或统计对比导出')}</button>
            <button onClick={() => {setWorkspaceMenu(false); setConversionVerification(true)}}><ShieldCheck size={14}/>{t('Verify converted files', '核验转换文件')}</button>
            <button disabled={working || (!datasets.length && !storage?.pending_history_files)} onClick={() => {setWorkspaceMenu(false); setHistoryCleanup(true)}}><HistoryIcon size={14}/>{t('Clean up undo snapshots', '清理撤销快照')}</button>
            {storage && <div className="workspace-recovery-note"><strong>{t('Storage', '存储')}</strong><p>{t('Current snapshots', '当前快照')}：{sizeLabel(storage.current_bytes)}<br />{t('Other history snapshots', '其他历史快照')}：{sizeLabel(storage.history_bytes)}<br />{t('Free disk space', '磁盘可用空间')}：{sizeLabel(storage.free_bytes)}<br />{t('Snapshot count', '快照数量')}：{storage.snapshot_count}</p>{storage.missing_snapshots > 0 && <p role="alert">{t(`${storage.missing_snapshots} referenced snapshots are missing or inaccessible.`, `${storage.missing_snapshots} 个已引用快照缺失或无法访问。`)}</p>}<p>{t('Editing after undo removes the redo branch. Removing a dataset removes its snapshots.', '撤销后再编辑会删除重做分支；移除数据集会删除其快照。')}</p></div>}
            {storage && storage.pending_history_files > 0 && <p className="workspace-recovery-note" role="status">
              {t(`${storage.pending_history_files} confirmed snapshots are pending cleanup (${sizeLabel(storage.pending_history_bytes)}).`,
                 `有 ${storage.pending_history_files} 个已确认的快照待清理，占用 ${sizeLabel(storage.pending_history_bytes)}。`)}
            </p>}
            {storageError && <p className="workspace-recovery-note" role="alert">{storageError}</p>}
            {recovery?.pre_migration_backup && <div className="workspace-recovery-note"><strong>{t('Pre-upgrade backup', '升级前备份')}</strong>
              <code>{recovery.pre_migration_backup.path}</code><p>SHA-256</p><code>{recovery.pre_migration_backup.sha256}</code>
              {!recovery.pre_migration_backup.available && <p role="status">{t('The recorded file is unavailable at this location. Reconnect its disk or locate your copy.', '记录位置当前没有可用文件，请重新连接磁盘或找到备份副本。')}</p>}
              {recovery.pre_migration_backup.available && <p>{t('The file exists at this location; verify it before use.', '该位置存在文件，使用前请核验。')}</p>}
              <p>{t('Keep this backup for rollback; later changes are not included.', '请保留备份用于回退，其中不包含升级后的更改。')}</p></div>}
            {recovery && (recovery.quarantined > 0 || recovery.failed > 0 || recovery.partials_failed > 0 || recovery.error) &&
              <div className="workspace-recovery-note" role="status">
                <strong>{t('Workspace recovery', '工作区恢复')}</strong>
                {recovery.quarantined > 0 && <p>{t(`${recovery.quarantined} unreferenced snapshots kept for review. They still use disk space.`, `已保留 ${recovery.quarantined} 个未引用快照供检查，仍占用磁盘空间。`)}</p>}
                {recovery.directory && <code>{recovery.directory}</code>}
                {recovery.failed > 0 && <p>{t(`${recovery.failed} snapshots could not be moved to quarantine.`, `${recovery.failed} 个快照未能移入隔离目录。`)}</p>}
                {recovery.partials_failed > 0 && <p>{t(`Incomplete writes still on disk ${recovery.partials_failed}. Check workspace permissions and restart.`, `仍有 ${recovery.partials_failed} 个未写完的文件，请检查工作区权限后重启。`)}</p>}
                {recovery.error && <><p>{t('Some workspace maintenance could not finish.', '部分工作区维护未能完成。')}</p>
                  {recovery.error.split('\n').map(error => <p key={error}>{localizeError(error, lang)}</p>)}
                </>}
              </div>}
          </div>}
        </div>
        <span className="top-divider"/>
        <button className="primary import-button" onClick={() => picker.current?.click()}><Plus size={16}/>{t('Import data', '导入数据')}</button>
      </div>
    </header>

    <div className={'app-body' + (inspectorOpen ? ' with-inspector' : '')}>
      {!narrow && <aside className="sidebar" ref={desktopNavigation}>{navigation}</aside>}
      {narrow && sidebar && <dialog ref={mobileNavigation} id={navigationId} className="dialog sidebar mobile-sidebar" aria-labelledby={navigationTitle}
        onKeyDown={wrapDialogTab} onCancel={event => {event.preventDefault(); closeNavigation()}}
        onClick={event => {
          if (event.target === event.currentTarget && event.clientX >= event.currentTarget.getBoundingClientRect().right) closeNavigation()
        }}>
        {navigation}
      </dialog>}

      <main ref={workspaceMain} id="main-workspace" tabIndex={-1} className={'workspace' + (view === 'browser' && dataset ? ' is-browser' : '')}>
        {recovery?.migration_occurred && recovery.pre_migration_backup && !migrationNoticeDismissed && <div className="error-banner version-warning" role="status">
          <span>{t('The workspace was upgraded after creating a verified backup. Its location is shown in the workspace menu.', '工作区升级前已创建并核对备份，可在工作区菜单查看位置。')}</span>
          <button className="bare" onClick={() => setMigrationNoticeDismissed(true)}>{t('Dismiss', '关闭提示')}</button>
        </div>}
        {versionInfo?.metadata_mismatch && !versionWarningDismissed && <div className="error-banner version-warning" role="status">
          <span>{t(`Running source version ${versionInfo.version}; installed package metadata is ${versionInfo.distribution_version ?? 'missing'}. Refresh the editable installation before a release build.`, `当前运行源码版本 ${versionInfo.version}；已安装的包元数据为 ${versionInfo.distribution_version ?? '缺失'}。发行构建前请更新可编辑安装。`)}</span>
          <button className="bare" onClick={() => setVersionWarningDismissed(true)}>{t('Dismiss', '关闭提示')}</button>
        </div>}
        {busy ? <div className="workspace-empty"><LoaderCircle className="spin" size={28}/><p>{t('Opening workspace…', '正在打开工作区…')}</p></div>
        : problem ? <div className="workspace-empty"><h1>{t('Workspace unavailable', '工作区暂不可用')}</h1><p>{problem}</p><button onClick={() => void refresh()}>{t('Try again', '重试')}</button></div>
        : !dataset ? <div className="workspace-empty"><div className="empty-icon"><CloudUpload size={27}/></div>
          <h1 tabIndex={-1}>{t('Open a dataset', '打开数据集')}</h1>
          <p>{t('Drop a file here, or use seven synthetic orders to practice importing, repairing and delivering data.', '拖入自己的文件，或用七行合成订单练习导入、修正与交付。')}</p>
          <div className="empty-actions">
            <button className="primary" onClick={() => picker.current?.click()}><Plus size={16}/>{t('Import your files', '导入我的文件')}</button>
            <button disabled={working || !!pendingImport} onClick={() => void importOrderExample()}>{t('Start seven-order exercise', '开始七行订单演练')}</button>
          </div>
          <button className="bare retail-sample" disabled={working} onClick={() => void loadDemo()}>{t('Open retail sample', '打开零售示例')}</button>
        </div>
        : view === 'browser' ? <>
          <div className="workspace-head">
            <div className="dataset-heading"><div className="dataset-icon"><FileSpreadsheet size={24} strokeWidth={1.7}/></div>
              <div className="dataset-title"><h1 tabIndex={-1}>{dataset.name}</h1><p><span className="file-kind">{dataset.name.split('.').at(-1)?.toUpperCase()}</span><span className="dot-separator">·</span>{inOrderExercise || dataset.alias === 'data_retail_orders' ? t('Sample dataset', '示例数据集') : t('Local dataset', '本地数据集')}</p></div></div>
            <div className="workspace-actions">
              <div className="history-controls">
                <button className="icon-button" title={t('Undo', '撤销')} aria-label={t('Undo', '撤销')} aria-disabled={!dataset.can_undo || working} onClick={() => void move('undo')}><Undo2 size={16}/></button>
                <button className="icon-button" title={t('Redo', '重做')} aria-label={t('Redo', '重做')} aria-disabled={!dataset.can_redo || working} onClick={() => void move('redo')}><Redo2 size={16}/></button>
              </div>
              <button className="export-button" aria-label={t('Export', '导出')} onClick={() => navigate('convert', true)}><ArrowDownToLine size={15}/><span>{t('Export', '导出')}</span></button>
              <div className="menu-anchor"><button ref={datasetMenuButton} className="icon-button" onClick={() => setCatalogMenu(!catalogMenu)} aria-expanded={catalogMenu} aria-label={t('Dataset actions', '数据集操作')}><Ellipsis size={19}/></button>
                {catalogMenu && <div className="mini-menu"><button onClick={() => {setCatalogMenu(false); setConfirmDelete(true)}}><Trash2 size={14}/>{t('Remove dataset', '移除数据集')}</button></div>}</div>
              <button ref={inspectorToggle} className={'icon-button inspector-toggle' + (inspectorOpen ? ' pressed' : '')}
                onClick={event => {
                  if (inspectorOpen) { inspectorTrigger.current = event.currentTarget; closeInspector() }
                  else openInspector(event.currentTarget)
                }}
                aria-controls={inspectorOpen ? inspectorId : undefined} aria-expanded={inspectorOpen}
                title={t('Toggle inspector', '切换字段面板')} aria-label={t('Toggle inspector', '切换字段面板')}><PanelRight size={17}/></button>
            </div>
          </div>
          <div className="dataset-metrics">
            <div><small><Table2 size={13}/>{t('Rows', '行数')}</small><strong>{dataset.rows.toLocaleString()}</strong></div>
            <div><small><Columns3 size={13}/>{t('Columns', '字段数')}</small><strong>{dataset.columns.length.toLocaleString()}</strong></div>
            <div><small><CircleCheck size={13}/>{t('Null cells', '空值单元格')}</small><strong>{foundNulls === undefined ? '—' : foundNulls.toLocaleString()}</strong>{summaryError && <span role="alert">{localizeError(summaryError, lang)} <button onClick={() => setSummaryRetry(value => value + 1)}>{t('Retry', '重试')}</button></span>}</div>
          </div>
          {inOrderExercise && <section className="order-exercise-strip" aria-label={t('Seven-order exercise', '七行订单演练')}>
            <p>{t('Seven-order exercise · Preview the repair for order 00125 and prepare a verifiable delivery.', '七行订单演练 · 预览订单 00125 的修正，并生成可核验的交付文件。')}</p>
            <button onClick={() => navigate('pipeline', true)}><Workflow size={15}/>{t('Continue exercise', '继续演练')}</button>
          </section>}
          <section className="browser-panel" aria-label={t('Data table', '数据表格')}>
            <Browser key={dataset.id + ':' + workspaceEpoch} dataset={dataset} lang={lang} hidden={hidden} pinned={pinned} selected={selected || dataset.columns[0]?.name}
              target={rowTarget?.dataset === dataset.id ? rowTarget : undefined} filterTarget={fieldFilterTarget}
              inspectorId={inspectorOpen ? inspectorId : undefined}
              onDataset={update} onNotice={setNotice} onSelect={setSelected} onReview={setCellReview}
              onColumns={trigger => openInspector(trigger, 'fields')}/>
          </section>
        </> : <div className="tool-workspace"><div className="tool-heading"><div className="dataset-icon"><ToolIcon size={24}/></div>
          <div><h1 tabIndex={-1}>{label}</h1><p><FileSpreadsheet size={13}/>{dataset.name}</p></div></div>
          <Tools key={view + dataset.id + ':' + workspaceEpoch} view={view} dataset={dataset} datasets={datasets} lang={lang} orderExercise={inOrderExercise}
            onDataset={update} onNotice={setNotice} onOpenRow={openDataRow} onVerifyDelivery={openDeliveryVerification}/>
        </div>}
      </main>

      {dataset && inspectorOpen && <aside id={inspectorId} className="inspector" aria-labelledby={inspectorTitle}
        onKeyDown={event => {if (event.key === 'Escape' && !event.defaultPrevented) {event.preventDefault(); closeInspector()}}}>
        <div className="inspector-head"><div id={inspectorTitle}><PanelRight size={16} aria-hidden="true"/>{t('Field review', '字段核对')}</div>
          <button ref={inspectorClose} className="icon-button" onClick={closeInspector} aria-label={t('Close inspector', '关闭检查器')}><X size={16}/></button></div>
        <div className="inspector-tabs">
          <button className={inspectorTab === 'fields' ? 'active' : ''} aria-pressed={inspectorTab === 'fields'} onClick={() => setInspectorTab('fields')}>{t('Fields', '字段')}</button>
          <button className={inspectorTab === 'history' ? 'active' : ''} aria-pressed={inspectorTab === 'history'} onClick={() => setInspectorTab('history')}><HistoryIcon size={14}/>{t('History', '历史')}</button>
        </div>
        {inspectorError && <p className="inspector-error" role="alert">{localizeError(inspectorError, lang)} <button onClick={() => setInspectorRetry(value => value + 1)}>{t('Retry', '重试')}</button></p>}
        {inspectorTab === 'fields' ? <>
          {reviewedCell && <CellReviewPanel
            key={JSON.stringify([workspaceEpoch, reviewedCell.dataset, reviewedCell.revision, reviewedCell.row, reviewedCell.column])}
            cell={reviewedCell} lang={lang}/>}
          <InspectorFields key={dataset.id + ':' + workspaceEpoch} columns={dataset.columns} lang={lang} hidden={hiddenNames}
            pinned={pinned} selected={profileField ?? ''} searchRef={inspectorSearch} onSelect={setSelected} onToggle={toggleField}
            onPin={name => setPinned(current => current.includes(name) ? current.filter(col => col !== name) : [...current, name])}/>
          {activeField && <div className="field-profile">
            <div className="profile-head"><span className="type-mark">{typeMark(activeField.dtype)}</span><strong title={activeField.name}>{activeField.name}</strong></div>
            <dl>
              <div><dt>{t('Type', '类型')}</dt><dd>{activeField.dtype}</dd></div>
              <div><dt>{t('Unique values', '唯一值')}</dt><dd>{activeField.unique.toLocaleString()}</dd></div>
              <div><dt>{t('Null values', '空值')}</dt><dd><button className="bare profile-filter" disabled={!activeField.nulls} onClick={() => filterFromProfile('null')} aria-label={t('Filter null values', '筛选空值')}>{activeField.nulls.toLocaleString()}</button></dd></div>
              {activeField.empty_strings !== undefined && <div><dt>{t('Empty strings', '空字符串')}</dt><dd><button className="bare profile-filter" disabled={!activeField.empty_strings} onClick={() => filterFromProfile('empty')} aria-label={t('Filter empty strings', '筛选空字符串')}>{activeField.empty_strings.toLocaleString()}</button></dd></div>}
              {activeField.whitespace_only !== undefined && <div><dt>{t('Whitespace only', '仅含空白')}</dt><dd><button className="bare profile-filter" disabled={!activeField.whitespace_only} onClick={() => filterFromProfile('whitespace')} aria-label={t('Filter whitespace-only values', '筛选仅含空白的值')}>{activeField.whitespace_only.toLocaleString()}</button></dd></div>}
              {activeField.min != null && <div><dt>{t('Minimum', '最小值')}</dt><dd title={display(activeField.min)}>{display(activeField.min)}</dd></div>}
              {activeField.max != null && <div><dt>{t('Maximum', '最大值')}</dt><dd title={display(activeField.max)}>{display(activeField.max)}</dd></div>}
            </dl>
            <p className="tool-caption">{t('Null counts exclude empty or whitespace-only strings; quality checks count those as missing.', '空值计数不包含空字符串或仅含空格的文本；质量检查会将它们计为缺失。')}</p>
            <button onClick={() => navigate('quality', true)}><ShieldCheck size={14}/>{t('Check data quality', '检测数据质量')}<ChevronRight size={14}/></button>
          </div>}
        </> : <div className="inspector-history">{history?.steps.map(step => <div className="history-item" key={step.position}>
          <span className={'history-dot' + (step.position === history.position ? ' active' : '')}/>
          <div><strong>{step.sql_query ? t('Saved SQL result', '已保存的 SQL 结果') : step.op === 'import' ? t('Imported dataset', '已导入数据集') : step.op.replaceAll('_', ' ')}</strong>{step.column && <small>{step.column}</small>}
            {step.op === 'deduplicate' && ['reviewed', 'reviewed_occurrence'].includes(step.method ?? '') && <>
              <p className="tool-caption">{t('Rebuild the decision report from the retained input snapshot. It may contain sensitive data.', '从保留的操作前快照重新生成决定明细；明细可能包含敏感数据。')}</p>
              <button disabled={reviewExportPosition !== undefined} onClick={() => void exportReviewedHistory(step.position)}>{reviewExportPosition === `${step.position}:0` ? t('Preparing…', '正在准备…') : t('Download duplicate decisions', '下载重复记录决定')}</button>
            </>}
            {step.op === 'pipeline' && step.steps?.map((item, index) => {
              if (!item || typeof item !== 'object' || !('op' in item) || item.op !== 'deduplicate' || !('method' in item) || !['reviewed', 'reviewed_occurrence'].includes(String(item.method))) return null
              const number = index + 1
              return <div key={number}><p className="tool-caption">{t(`Pipeline step ${number}: rebuild decisions from retained inputs. The report may contain sensitive data.`, `流水线第 ${number} 步：从保留的输入重建决定明细，明细可能包含敏感数据。`)}</p>
                <button disabled={reviewExportPosition !== undefined} onClick={() => void exportReviewedHistory(step.position, number)}>{reviewExportPosition === `${step.position}:${number}` ? t('Preparing…', '正在准备…') : t('Download duplicate decisions', '下载重复记录决定')}</button></div>
            })}
            {step.sql_query && <details><summary>{t('SQL inputs and precision', 'SQL 输入与精度')}</summary>
              <p>{t('The query text is not stored here; its SHA-256 cannot reproduce the query or authenticate its author.', '此处不保存 SQL 文本；其 SHA-256 不能用于复现查询或证明作者身份。')}</p>
              <code style={{overflowWrap: 'anywhere'}}>{step.sql_query.query_sha256}</code>
              <ul>{step.sql_query.inputs.map(input => <li key={input.id}>{input.name} · {input.alias} · {t('Revision', '版本')} {input.revision}</li>)}</ul>
              {step.sql_query.allow_submicrosecond_loss && <p>{t('Potential SQL sub-microsecond precision loss was accepted.', '已接受 SQL 可能发生的微秒以下精度损失。')}</p>}
              {step.sql_query.excluded_fields.map(entry => <p key={entry.alias}>{t('Excluded SQL fields', 'SQL 排除字段')} · {entry.alias} · {entry.fields.join('、')}{entry.omitted > 0 && ` · ${t(`${entry.omitted} more`, `另有 ${entry.omitted} 项`)}`}{entry.names_truncated && ` · ${t('Some names shortened', '部分名称已截短')}`}</p>)}
            </details>}
            {step.source && <details><summary>{t('Import source and settings', '导入来源与设置')}</summary><dl>
              <div><dt>{t('Source file', '来源文件')}</dt><dd>{step.source.name}</dd></div>
              <div><dt>{t('Format', '格式')}</dt><dd>{step.source.format}</dd></div>
              {step.source.selection && <div><dt>{t('Sheet or table', '工作表或数据表')}</dt><dd>{step.source.selection}</dd></div>}
              {step.source.encoding && <div><dt>{t('Encoding', '编码')}</dt><dd>{step.source.encoding}</dd></div>}
              {step.source.delimiter && <div><dt>{t('Delimiter', '分隔符')}</dt><dd>{step.source.delimiter === '\t' ? t('Tab', '制表符') : step.source.delimiter}</dd></div>}
              {step.source.infer_types !== undefined && <div><dt>{t('Type inference', '类型识别')}</dt><dd>{step.source.infer_types ? t('On', '开启') : t('Off', '关闭')}</dd></div>}
              {step.source.column_types && Object.keys(step.source.column_types).length > 0 && <div><dt>{t('Field type locks', '字段类型锁定')}</dt><dd>{JSON.stringify(step.source.column_types)}</dd></div>}
              {step.source.text_columns && step.source.text_columns.length > 0 && <div><dt>{t('Text fields', '文本字段')}</dt><dd>{step.source.text_columns.join(', ')}</dd></div>}
              {step.source.json_text_columns && step.source.json_text_columns.length > 0 && <div><dt>{t('JSON literal text fields', 'JSON 字面量文本字段')}</dt><dd>{step.source.json_text_columns.join(', ')}</dd></div>}
              {(step.source.formula_cache_accepted || step.source.xlsx_errors_accepted || step.source.invalid_values_accepted || step.source.representation_changes_accepted) && <div><dt>{t('Accepted at import', '导入时已接受')}</dt><dd>{[
                step.source.formula_cache_accepted && t('Formula caches', '公式缓存'),
                step.source.xlsx_errors_accepted && t('Excel error cells', 'Excel 错误单元格'),
                step.source.invalid_values_accepted && t('Conversion failures as null', '转换失败值变为空值'),
                step.source.representation_changes_accepted && t('Value or representation changes', '值或表示形式的变化'),
              ].filter(Boolean).join(' · ')}</dd></div>}
              {step.source.accepted_import_findings && <div><dt>{t('Affected fields', '受影响字段')}</dt><dd>
                <ul>{step.source.accepted_import_findings.items.map((finding, index) => <li key={index}>{finding.column} · {({
                  invalid_conversion: t('Conversion failures', '转换失败'), numeric_representation: t('Numeric value or spelling changed', '数值或写法发生变化'),
                  json_representation: t('JSON value or structure changed', 'JSON 值或结构发生变化'), xlsx_formula_cache: t('Formula caches', '公式缓存'),
                  xlsx_error_cell: t('Excel error cells', 'Excel 错误单元格'),
                } as Record<string, string>)[finding.kind] || finding.kind} · {finding.count.toLocaleString()}{finding.missing_cache_count ? ` · ${t('Missing caches', '缺失缓存')} ${finding.missing_cache_count.toLocaleString()}` : ''}</li>)}</ul>
                {step.source.accepted_import_findings.omitted > 0 && <p>{t(`${step.source.accepted_import_findings.omitted} field findings omitted from this summary.`, `此摘要省略了 ${step.source.accepted_import_findings.omitted} 条字段记录。`)}</p>}
              </dd></div>}
              {!step.source.accepted_import_findings && (step.source.formula_cache_accepted || step.source.xlsx_errors_accepted || step.source.invalid_values_accepted || step.source.representation_changes_accepted) && <div><dt>{t('Affected fields', '受影响字段')}</dt><dd>{t('Details were not recorded for this import.', '此次导入未记录字段明细。')}</dd></div>}
              <div><dt>{t('Imported at', '导入时间')}</dt><dd>{step.source.imported_at}</dd></div>
              <div><dt>SHA-256</dt><dd style={{overflowWrap: 'anywhere'}}>{step.source.sha256}</dd></div>
            </dl></details>}
          </div>
          {step.position === history.position && <span className="history-current">{t('Current', '当前')}</span>}
          {step.snapshot_available === false && <small>{step.snapshot_state === 'unavailable'
            ? t('Snapshot unavailable', '快照不可用') : t('Snapshot removed', '快照已删除')}</small>}</div>)}</div>}
      </aside>}
    </div>
    <footer className="statusbar">
      <span className="local-status"><span/>{t('Local workspace', '本地工作区')}</span>
      <span className="footer-summary"><Database size={13}/>{datasets.length} {t(datasets.length === 1 ? 'dataset' : 'datasets', '个数据集')}{dataset && ' / ' + dataset.rows.toLocaleString() + t(' rows', ' 行')}</span>
      <div className="footer-details">
        <a href="/third-party-notices.txt" target="_blank" rel="noreferrer">{t('Third-party licenses', '第三方许可')}</a>
        {versionInfo && <span className="version">v{versionInfo.version}{versionInfo.origin === 'checkout' && ` · ${t('source', '源码')}`}</span>}
      </div>
    </footer>
    {dragging && <div className="drop-overlay"><CloudUpload size={38}/><strong>{t('Drop files to import', '松开以导入文件')}</strong></div>}
    {pendingImport && workspaceContextReady && <ImportDialog {...pendingImport} workspaceId={recovery?.workspace_id} lang={lang} onDone={imported} onClose={() => {setPendingImport(undefined); setRecoverableImports(navigator.locks && recovery?.workspace_id ? listImportSnapshots(browserStore('localStorage'), recovery.workspace_id) : [])}}/>}
    {historyCleanup && <HistoryCleanupDialog datasets={datasets} selected={dataset?.id} pendingFiles={storage?.pending_history_files ?? 0}
      lang={lang} onClose={closeHistoryCleanup} onCleaned={historyCleaned} />}
    {taskHistory && <TaskHistoryDialog lang={lang} onClose={() => {
      setTaskHistory(false)
      requestAnimationFrame(() => workspaceMenuButton.current?.focus())
    }} />}
    {deliveryVerification && <DeliveryVerificationDialog lang={lang} onClose={closeDeliveryVerification} />}
    {backupVerification && <BackupVerificationDialog lang={lang} onClose={() => {
      setBackupVerification(false)
      requestAnimationFrame(() => workspaceMenuButton.current?.focus())
    }} />}
    {conversionVerification && <ConversionVerificationDialog lang={lang} onClose={() => {
      setConversionVerification(false)
      requestAnimationFrame(() => workspaceMenuButton.current?.focus())
    }} />}
    {comparisonVerification && <ComparisonVerificationDialog lang={lang} onClose={() => {
      setComparisonVerification(false)
      requestAnimationFrame(() => workspaceMenuButton.current?.focus())
    }} />}
    {backupWorking && <div className="toast backup-progress" role="status"><span>{t('Preparing workspace backup…', '正在准备工作区备份…')}</span>
      <button type="button" onClick={() => backupController.current?.abort()}>{t('Cancel', '取消')}</button></div>}
    <div className="visually-hidden" role="status" aria-atomic="true">{notice}</div>
    {notice && <div className="toast">{notice}<button className="bare" onClick={() => setNotice('')} aria-label={t('Dismiss', '关闭提示')}><X size={15}/></button></div>}
    {confirmDelete && <dialog ref={deleteDialog} className="dialog edit-dialog" aria-labelledby={deleteTitle} onKeyDown={wrapDialogTab} onCancel={event => {event.preventDefault(); if (!working) closeDelete()}}>
      <header><div><h2 id={deleteTitle}>{t('Remove dataset?', '移除数据集？')}</h2><p>{dataset?.name}</p></div></header>
      <div className="dialog-body">{t('This removes the working copy and its revisions from DataKit. Your original file stays on disk.', '将从 DataKit 移除工作副本及其版本。原始文件会保留。')}</div>
      <footer><button autoFocus disabled={working} onClick={closeDelete}>{t('Cancel', '取消')}</button><button className="danger" disabled={working} onClick={() => void remove()}>{t('Remove dataset', '移除数据集')}</button></footer>
    </dialog>}
  </div>
}
