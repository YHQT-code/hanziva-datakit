import { cloneElement, isValidElement, useEffect, useId, useMemo, useRef, useState, type ReactNode } from 'react'
import { ArrowDown, ArrowUp, ChartNoAxesCombined, Download, FileJson, GitCompare, History, Play, Plus, RotateCcw, RotateCw, ShieldCheck, Table2, Upload, X } from 'lucide-react'
import type { EditorView as SqlEditor } from '@codemirror/view'
import type { EChartsType, EChartsCoreOption } from 'echarts/core'
import type { Dataset as ToolDataset, Lang as Language } from './client'
import { chartImage } from './chartExport'
import DuplicateReview, {type DuplicateDecision} from './DuplicateReview'
import { localizeError } from './errors'
import { findPipelineTask, forgetCompletedExercise, saveCompletedExercise, trackPipelineTask } from './exerciseResume'
import './tools.css'

function browserTaskStore(name: 'sessionStorage' | 'localStorage'): Storage | undefined {
  try { return window[name] } catch { return undefined }
}

type Msg = (en: string, zh: string) => string
type Props = {
  view: string
  dataset?: ToolDataset | null
  datasets: ToolDataset[]
  lang: Language
  orderExercise?: boolean
  onDataset: (dataset: ToolDataset) => void
  onNotice?: (message: string) => void
  onOpenRow?: (row: number, column: string | null, revision: number, datasetId?: string) => void
  onVerifyDelivery?: (trigger: HTMLButtonElement) => void
}
type Context = Omit<Props, 'view' | 'dataset'> & { dataset: ToolDataset; t: Msg }
type Row = Record<string, unknown>
type Column = string | { name: string; dtype?: string }
type Results = { columns: Column[]; rows: (Row | unknown[])[]; total?: number; offset?: number; limit?: number; truncated?: boolean; field_total?: number; field_limit?: number; fields_truncated?: boolean; sample_counts?: Row[]; category_total?: number; category_limit?: number; categories_truncated?: boolean; category_selected_rows?: number; category_omitted_rows?: number; scope?: {revision: number; source_rows: number; matched_rows: number; returned_rows: number; result_limit: number; calculation: 'first_matching_rows' | 'all_matching_rows'; sample_rows?: number; eligible_rows?: number; sample_policy?: string} }
type Step = { op: string; [key: string]: unknown }
type Rule = { column: string; dtype?: string; type: string; min?: number | string; max?: number | string; pattern?: string }
type SavedRuleSet = { id: string; name: string; version: number }
type SavedRuleSetVersion = SavedRuleSet & { current_version: number; rules: Rule[]; weights: Record<string, number>; created_at: number }
type ProfileField = { name: string; dtype: string; nulls: number; unique: number; finite_count?: number; min?: unknown; max?: unknown; mean?: number; median?: number; std?: number; p25?: number; p75?: number }
type ProfileData = { rows: number; columns: number; fields: ProfileField[] }
type ProfileScope = { revision: number; total_columns: number }
type ProfilePageData = ProfileData & ProfileScope
type KeyEdit = {match: Row; column: string; record: number; before: unknown; after: unknown}
type CleanReport = { changed_examples?: { source_row: number; before: Row; after: Row }[]; removed_examples?: { source_row: number; values: Row }[]; conversion_failures?: { field: string; source_row: number; original_value: unknown }[]; stats?: {retained_examples?: {record: number; key: Row; reason: string}[]}; steps?: {stats?: {edit_by_key?: KeyEdit}}[]; [key: string]: unknown }
type OutputPolicy = { format?: string; path: string; encoding?: string; delimiter?: string; allow_lossy?: boolean; formula_safe?: boolean }
type ChangeResult = { dataset?: ToolDataset; report?: CleanReport; preview?: Results; preview_token?: string; output_policy?: OutputPolicy | string; quality?: QualityResult; quality_gate?: { minimum_score: number; score: number | null; passed: boolean }; profile?: ProfileData; input_versions?: { id: string; revision: number }[]; delivery_task?: string }
type PipelineJob = { id: string; state: 'queued' | 'running' | 'committing' | 'succeeded' | 'failed' | 'cancelled'; progress: number; phase: string; created_at: number; error?: string; result?: ChangeResult }
export function pipelinePhase(phase: string, t: Msg) {
  const labels: Record<string, string> = {
    queued: '排队中', starting: '开始处理', 'saving result': '正在保存结果', complete: '完成',
    'loading inputs': '正在读取输入', 'applying cleaning step': '正在执行清洗',
    'cancelling at the next safe boundary': '将在下一个安全边界取消',
    'complete; recovered after restart': '已完成，重启后找回回执',
    'complete; task status could not be saved': '已完成，任务状态未能写入磁盘',
    interrupted: '已中断', cancelled: '已取消', failed: '失败', 'scheduling failed': '未能排入队列',
    'merging inputs': '正在合并输入', 'writing conversion files': '正在写入转换文件', 'comparing': '正在对比数据', 'exporting comparison': '正在导出对比明细',
    'packing conversion files': '正在打包转换文件', 'saving conversion receipt': '正在保存转换回执',
    'conversion files prepared': '转换文件已备好',
  }
  const step = phase.match(/^step (\d+)\/(\d+)( complete)?$/)
  if (step) return t(phase, `第 ${step[1]}/${step[2]} 步${step[3] ? '已完成' : '处理中'}`)
  return t(phase, labels[phase] || phase)
}
type QualityIssue = { id: number; column: string | null; type: string; count: number; message: string; severity: string; evidence_token?: string; rule_index?: number }
type QualitySource = { dataset: {id: string; name: string; revision: number; rows: number}; import_source: ({name: string; sha256: string} & Record<string, unknown>) | null; is_import_snapshot: boolean }
type QualityResult = { status?: 'scored' | 'no_data' | 'no_checks' | 'unscored'; score: number | null; dimensions: Record<string, number | null> | Row[]; checks?: Record<string, {failures: number; samples: number; passed: number}>; coverage?: {rows: number; fields: {name: string; dtype: string}[]; rules: Rule[]; weights: Record<string, number>; scored_dimensions: string[]}; issues: QualityIssue[]; fields: unknown; source?: QualitySource; rule_set?: SavedRuleSet | null; engine_version?: string }
type QualityEvidence = { columns: string[]; rows: unknown[][]; offset: number; limit: number; total: number }
type ImportOptions = { selection?: string; encoding?: string; delimiter?: string; infer_types?: boolean; text_columns?: string[]; json_text_columns?: string[]; column_types?: Record<string, string>; allow_invalid?: boolean }
type PipelineConfig = { version: 1; steps: Step[]; rules?: Rule[]; output?: OutputPolicy; profile?: boolean; input?: string; input_options?: ImportOptions; weights?: Record<string, number>; selection?: string; minimum_score?: number }
type Action = <T>(work: (signal: AbortSignal) => Promise<T>, mutation?: boolean) => Promise<T | undefined>

function useAction(fallback = '') {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const active = useRef<{ controller: AbortController; mutation: boolean } | null>(null)
  const mounted = useRef(false)
  function cancel() {
    if (!active.current?.mutation) active.current?.controller.abort()
  }
  useEffect(() => {
    mounted.current = true
    return () => {
      mounted.current = false
      cancel()
    }
  }, [])

  const run: Action = async (work, mutation = false) => {
    if (!mounted.current || active.current?.mutation) return
    cancel()
    const controller = new AbortController()
    active.current = { controller, mutation }
    setBusy(true)
    setError('')
    try {
      const data = await work(controller.signal)
      if (!controller.signal.aborted) return data
    } catch (reason) {
      if (mounted.current && !controller.signal.aborted) setError(localizeError(reason instanceof Error ? reason.message : fallback))
    } finally {
      if (active.current?.controller === controller) {
        active.current = null
        if (mounted.current) setBusy(false)
      }
    }
  }
  return { busy, error, run, cancel, clearError: () => setError('') }
}

type ComparisonKeyIssue = {
  kind: 'missing_key' | 'duplicate_key' | 'missing_field' | 'type_mismatch'; column: string;
  side?: 'old' | 'new'; row?: number; first_row?: number; old_type?: string; new_type?: string; key_path?: (string | number)[];
}

class ComparisonInputError extends Error {
  constructor(message: string, readonly issue: ComparisonKeyIssue) { super(message) }
}

async function api<T>(path: string, signal?: AbortSignal, body?: object, method = 'POST'): Promise<T> {
  const response = await fetch('/api' + path, {
    signal,
    ...(body === undefined ? {} : { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }),
  })
  if (!response.ok) {
    const diagnostic = path === '/compare' ? (await response.clone().json().catch(() => ({}))).comparison_key : undefined
    const message = await responseError(response)
    if (diagnostic) throw new ComparisonInputError(message, diagnostic)
    throw new Error(message)
  }
  return response.json()
}

async function responseError(response: Response) {
  const payload = await response.json().catch(() => ({}))
  if (typeof payload.detail === 'string') return localizeError(payload.detail)
  if (Array.isArray(payload.detail)) return localizeError(payload.detail.map((item: Row) => item.msg || '').filter(Boolean).join(' · '))
  return localizeError(payload.error?.message || payload.message || response.statusText || `HTTP ${response.status}`)
}

export function saveFile(blob: Blob, name: string) {
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = name
  link.click()
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

export function saveJSON(value: unknown, name: string) {
  saveFile(new Blob([JSON.stringify(value, null, 2)], { type: 'application/json' }), name)
}

async function download(path: string, body: object, signal: AbortSignal, name: string) {
  const response = await fetch('/api' + path, { method: 'POST', signal, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) })
  if (!response.ok) throw new Error(await responseError(response))
  const header = response.headers.get('Content-Disposition') || ''
  const encoded = header.match(/filename\*=utf-8''([^;]+)/i)?.[1]
  const plain = header.match(/filename="?([^";]+)"?/i)?.[1]
  const blob = await response.blob()
  if (!signal.aborted) saveFile(blob, encoded ? decodeURIComponent(encoded) : plain || name)
}

export async function downloadPrepared(path: string, receiptPath: string, body: object, signal: AbortSignal) {
  const file = await api<{download_token: string; filename: string}>(path, signal, {...body, delivery: 'download'})
  return startPreparedDownload(file, receiptPath, signal)
}

export function startPreparedDownload(file: {download_token: string; filename: string}, receiptPath: string, signal: AbortSignal) {
  const url = `/api${receiptPath}/${encodeURIComponent(file.download_token)}`
  if (signal.aborted) {
    void fetch(url, {method: 'DELETE'}).catch(() => {})
    return false
  }
  const link = document.createElement('a')
  link.href = url
  link.download = file.filename
  link.rel = 'noreferrer'
  document.body.appendChild(link)
  link.click()
  link.remove()
  return true
}

type ReportProgress = {rows: number; bytes: number; confirmed?: boolean; cancelling?: boolean}

function useReportExport(action: ReturnType<typeof useAction>, t: Msg, onNotice?: Context['onNotice']) {
  const [progress, setProgress] = useState<ReportProgress>()
  const currentId = useRef<string | undefined>(undefined)
  async function run(path: string, options: object, onReceipt?: (context: unknown) => void) {
    await action.run(async signal => {
      const operationId = crypto.randomUUID().replaceAll('-', '')
      let polling = true
      let pending = false
      currentId.current = operationId
      setProgress({rows: 0, bytes: 0})
      const timer = window.setInterval(() => {
        if (pending) return
        pending = true
        void fetch(`/api/report-downloads/${operationId}/progress`, {signal})
          .then(response => response.ok ? response.json() as Promise<ReportProgress> : undefined)
          .then(current => {
            if (polling && current) setProgress(previous => ({
              ...current, confirmed: true, cancelling: current.cancelling || previous?.cancelling,
            }))
          })
          .catch(() => {})
          .finally(() => { pending = false })
      }, 500)
      try {
        const file = await api<{download_token: string; filename: string; context?: unknown}>(path, signal, {...options, operation_id: operationId, delivery: 'download'})
        if (startPreparedDownload(file, '/report-downloads', signal)) {
          if (file.context !== undefined) onReceipt?.(file.context)
          onNotice?.(t('The report was sent to your browser downloads.', '报告已交给浏览器下载。'))
        }
      } catch (error) {
        if (error instanceof Error && error.message === localizeError('Report export cancelled.')) {
          onNotice?.(t('Report export cancelled.', '报告导出已取消。'))
        } else throw error
      } finally {
        polling = false
        window.clearInterval(timer)
        currentId.current = undefined
        setProgress(undefined)
      }
    })
  }
  async function cancel() {
    const id = currentId.current
    if (!id) { action.cancel(); return }
    if (!progress?.confirmed || progress.cancelling) return
    setProgress({...progress, cancelling: true})
    try {
      const response = await fetch(`/api/report-downloads/${id}/cancel`, {method: 'POST'})
      if (!response.ok) throw new Error(await responseError(response))
    } catch (error) {
      if (id === currentId.current) {
        setProgress(current => current && {...current, cancelling: false})
        onNotice?.(error instanceof Error ? error.message : t('Cancellation request failed.', '取消请求失败。'))
      }
    }
  }
  return {run, progress, cancel, cancellable: !progress || Boolean(progress.confirmed && !progress.cancelling)}
}

function ReportPreparation({progress, t}: {progress?: ReportProgress; t: Msg}) {
  if (!progress) return null
  if (progress.cancelling) return <p className="tool-caption" role="status">{t('Stopping at the next safe point…', '将在下一个安全边界停止…')}</p>
  return <p className="tool-caption" role="status">{progress.rows > 0
    ? t(`Report rows written ${progress.rows.toLocaleString()}`, `报告已写入 ${progress.rows.toLocaleString()} 行`)
    : t('Preparing report data…', '正在准备报告数据…')}</p>
}

function show(value: unknown): string {
  if (value === null || value === undefined) return '—'
  if (typeof value === 'number') return Number.isInteger(value) ? value.toString() : Number(value.toPrecision(7)).toString()
  if (typeof value === 'object') return JSON.stringify(value, null, 0)
  return String(value)
}

function rowsFrom(value: unknown): Row[] {
  if (Array.isArray(value)) return value.map(item => item && typeof item === 'object' && !Array.isArray(item) ? item : { value: item })
  if (value && typeof value === 'object') return Object.entries(value).map(([metric, item]) => item && typeof item === 'object' && !Array.isArray(item) ? { metric, ...item } : { metric, value: item })
  return []
}

function scopeCaption(scope: NonNullable<Results['scope']>, t: Msg) {
  const filter = scope.matched_rows === scope.source_rows
    ? t(scope.source_rows.toLocaleString() + ' source rows', scope.source_rows.toLocaleString() + ' 条源记录')
    : t(scope.matched_rows.toLocaleString() + ' of ' + scope.source_rows.toLocaleString() + ' source rows matched', scope.source_rows.toLocaleString() + ' 条源记录中 ' + scope.matched_rows.toLocaleString() + ' 条符合筛选')
  if (scope.sample_policy === 'evenly_spaced_finite_pairs') {
    const sampled = (scope.sample_rows ?? 0).toLocaleString()
    const eligible = (scope.eligible_rows ?? 0).toLocaleString()
    return filter + '. ' + t(`Sampled ${sampled} of ${eligible} finite pairs at revision ${scope.revision}.`, `从版本 ${scope.revision} 的 ${eligible} 对有限数值中选取 ${sampled} 对。`)
  }
  const result = scope.calculation === 'first_matching_rows'
    ? t('Shows the first ' + scope.returned_rows.toLocaleString() + ' matching rows from revision ' + scope.revision + '.', '显示版本 ' + scope.revision + ' 中前 ' + scope.returned_rows.toLocaleString() + ' 条匹配记录。')
    : t('Calculated across ' + scope.matched_rows.toLocaleString() + ' matching rows at revision ' + scope.revision + '; up to ' + scope.returned_rows.toLocaleString() + ' result rows are shown.', '基于版本 ' + scope.revision + ' 的 ' + scope.matched_rows.toLocaleString() + ' 条匹配记录计算；最多显示 ' + scope.returned_rows.toLocaleString() + ' 条结果。')
  const sample = scope.sample_policy === 'finite_values_all_matching_rows'
    ? t(`Used ${scope.sample_rows ?? 0} finite numeric values across all matching rows; null and non-finite values were excluded.`, `使用全部匹配记录中的 ${scope.sample_rows ?? 0} 个有限数值；空值和非有限数值已排除。`)
    : ''
  return [filter + '.', result, sample].filter(Boolean).join(' ')
}

function DataTable({ result, t, onRow }: { result: Results; t: Msg; onRow?: (row: Row | unknown[]) => void }) {
  if (!result.columns?.length || !result.rows?.length) return <p className="tool-empty-result">{t('No rows to display.', '没有可显示的记录。')}</p>
  const columns = result.columns.map(column => typeof column === 'string' ? column : column.name)
  return <>
    <div className="tool-table-scroll">
      <table className="tool-table">
        <thead><tr>{columns.map((name, index) => <th key={index}>{name}</th>)}{onRow && <th>{t('Action', '操作')}</th>}</tr></thead>
        <tbody>{result.rows.map((row, index) => <tr key={index}>
          {columns.map((name, column) => { const raw = Array.isArray(row) ? row[column] : row[name]; const value = raw == null ? t('NULL', '空值') : raw === '' ? t('Empty string', '空字符串') : show(raw); return <td key={column} title={value} className={raw == null ? 'null' : raw === '' ? 'empty-string' : undefined}>{value}</td> })}
          {onRow && <td><button onClick={() => onRow(row)}>{t('Open row', '定位行')}</button></td>}
        </tr>)}</tbody>
      </table>
    </div>
    {(result.truncated || (result.total ?? 0) > result.rows.length) && <p className="tool-caption">{(result.total ?? 0) > result.rows.length
      ? t(`Showing ${((result.offset ?? 0) + 1).toLocaleString()}–${Math.min((result.offset ?? 0) + result.rows.length, result.total ?? 0).toLocaleString()} of ${result.total?.toLocaleString()} rows.`, `显示 ${result.total?.toLocaleString()} 行中的第 ${(result.offset ?? 0) + 1}–${Math.min((result.offset ?? 0) + result.rows.length, result.total ?? 0)} 行。`)
      : t(`Preview limited to ${result.rows.length.toLocaleString()} rows.`, `预览上限为 ${result.rows.length.toLocaleString()} 行。`)}</p>}
    {result.scope && <p className="tool-caption">{scopeCaption(result.scope, t)}</p>}
  </>
}

function ObjectTable({ value, t }: { value: unknown; t: Msg }) {
  const rows = rowsFrom(value)
  return <DataTable result={{ columns: [...new Set(rows.flatMap(row => Object.keys(row)))], rows }} t={t} />
}

function Field({ label, children, wide = false }: { label: string; children: ReactNode; wide?: boolean }) {
  const labelId = useId()
  const control = isValidElement<{ 'aria-labelledby'?: string }>(children) ? cloneElement(children, { 'aria-labelledby': labelId }) : children
  return <label className={wide ? 'tool-field tool-field-wide' : 'tool-field'}><span id={labelId}>{label}</span>{control}</label>
}

type Option = [value: string, label: string]
function Select({ value, onChange, options, placeholder, 'aria-labelledby': labelId }: { value: string; onChange: (value: string) => void; options: Option[]; placeholder?: string; 'aria-labelledby'?: string }) {
  return <select aria-labelledby={labelId} value={value} onChange={event => onChange(event.target.value)}>
    {placeholder !== undefined && <option value="">{placeholder}</option>}
    {options.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
  </select>
}

const FIELD_PAGE_SIZE = 32

function FieldPages({columns, t, label, children}: {
  columns: ToolDataset['columns']; t: Msg; label: string; children: (shown: ToolDataset['columns']) => ReactNode;
}) {
  const [search, setSearch] = useState('')
  const [page, setPage] = useState(0)
  const query = search.trim().toLowerCase()
  const matches = useMemo(() => query ? columns.filter(column => column.name.toLowerCase().includes(query)) : columns, [columns, query])
  const pageCount = Math.max(1, Math.ceil(matches.length / FIELD_PAGE_SIZE))
  const index = Math.min(page, pageCount - 1)
  const start = index * FIELD_PAGE_SIZE
  if (columns.length <= FIELD_PAGE_SIZE && !search) return children(columns)
  return <>
    <label className="tool-field tool-field-search"><span>{label}</span>
      <input type="search" value={search} onChange={event => {setSearch(event.target.value); setPage(0)}}/>
    </label>
    {matches.length ? <>
      {pageCount > 1 && <div className="tool-field-pages">
        <button type="button" aria-disabled={index === 0} onClick={() => {if (index > 0) setPage(index - 1)}}>{t('Previous fields', '上一页字段')}</button>
        <span role="status">{start + 1}–{Math.min(matches.length, start + FIELD_PAGE_SIZE)} {t('of', '/')} {matches.length}</span>
        <button type="button" aria-disabled={index + 1 === pageCount} onClick={() => {if (index + 1 < pageCount) setPage(index + 1)}}>{t('Next fields', '下一页字段')}</button>
      </div>}
      {children(matches.slice(start, start + FIELD_PAGE_SIZE))}
    </> : <p className="tool-caption" role="status">{t('No matching fields', '没有匹配的字段')}</p>}
  </>
}

function ColumnPicker({ columns, value, onChange, t }: { columns: ToolDataset['columns']; value: string[]; onChange: (names: string[]) => void; t: Msg }) {
  const chosen = useMemo(() => new Set(value), [value])
  return <>
    <div className="tool-pick-head">
      <button type="button" className="tool-text-button" onClick={() => onChange(columns.map(column => column.name))}>{t('Select all', '全选')}</button>
      <button type="button" className="tool-text-button" onClick={() => onChange([])}>{t('Clear', '清空')}</button>
      <small>{t(`${value.length} selected`, `已选 ${value.length} 项`)}</small>
    </div>
    <FieldPages columns={columns} t={t} label={t('Find fields', '查找字段')}>{shown => <div className="tool-pick">
      {shown.map(column => <label key={column.name}><input type="checkbox" checked={chosen.has(column.name)} onChange={event => onChange(event.target.checked ? [...value, column.name] : value.filter(name => name !== column.name))} /><span>{column.name}</span><small>{column.dtype}</small></label>)}
    </div>}</FieldPages>
  </>
}

function Section({ title, children, actions }: { title: string; children: ReactNode; actions?: ReactNode }) {
  return <section className="tool-section"><header><h3>{title}</h3>{actions && <div className="tool-actions">{actions}</div>}</header><div className="tool-section-content">{children}</div></section>
}

function Status({ action, t, cancellable = true, onCancel }: { action: ReturnType<typeof useAction>; t: Msg; cancellable?: boolean; onCancel?: () => void }) {
  return <>
    {action.busy && <p className="tool-status" role="status">{t('Processing data…', '正在处理数据…')} {cancellable && <button onClick={onCancel || action.cancel}>{t('Cancel operation', '取消操作')}</button>}</p>}
    {action.error && <p className="tool-error" role="alert">{action.error}</p>}
  </>
}

function Empty({ t, message }: { t: Msg; message?: string }) {
  return <div className="tool-empty"><Table2 size={32} /><h3>{message || t('Import a dataset to get started', '导入数据集即可开始')}</h3><p>{t('Imported datasets are available from the workspace sidebar.', '可在工作区侧栏选择已导入的数据集。')}</p></div>
}

const cleanOptions = (t: Msg): Option[] => [
  ['deduplicate', t('Duplicate rows', '重复记录')],
  ['drop_missing', t('Drop missing values', '删除缺失值')],
  ['fill_missing', t('Fill missing values', '填充缺失值')],
  ['text', t('Clean text', '清洗文本')],
  ['cast', t('Change field type', '转换字段类型')],
  ['date', t('Normalize dates', '统一日期格式')],
  ['rename', t('Rename field', '重命名字段')],
  ['drop', t('Remove fields', '删除字段')],
  ['merge_fields', t('Merge fields', '合并字段')],
  ['split', t('Split field', '拆分字段')],
  ['outliers', t('Detect outliers', '检测异常值')],
  ['replace', t('Replace values', '替换数据')],
  ['append', t('Append rows', '纵向拼接')],
  ['join', t('Join datasets', '按键关联')],
  ['mask', t('Mask sensitive values', '遮盖敏感值')],
]

const fieldOptions = (dataset: ToolDataset): Option[] => dataset.columns.map(({ name }) => [name, name])
const strings = (value: unknown) => Array.isArray(value) ? value.map(String) : []
const numberInput = (value: string) => value === '' ? undefined : Number(value)

function defaultStep(op: string, dataset: ToolDataset): Step {
  const column = dataset.columns[0]?.name || ''
  const base = { op }
  switch (op) {
    case 'deduplicate': return { ...base, columns: [], method: 'first' }
    case 'drop_missing': return { ...base, columns: [column], method: 'any' }
    case 'fill_missing': return { ...base, columns: [column], method: 'value', value: '' }
    case 'text': return { ...base, columns: [column], method: 'trim' }
    case 'cast': return { ...base, columns: [column], target: 'string' }
    case 'date': return { ...base, column, target: 'date' }
    case 'rename': return { ...base, column, target: '' }
    case 'drop': return { ...base, columns: [column] }
    case 'merge_fields': return { ...base, columns: [column], target: '', delimiter: ' ' }
    case 'split': return { ...base, column, targets: [], delimiter: ',' }
    case 'outliers': return { ...base, column, method: 'iqr' }
    case 'replace': return { ...base, column, method: 'literal', pattern: '', replacement: '' }
    case 'join': return { ...base, keys: [column], how: 'left' }
    case 'mask': return { ...base, columns: [column], method: 'email' }
    default: return base
  }
}

function parseImportOptions(text: string): ImportOptions {
  let value: unknown
  try { value = JSON.parse(text) } catch { throw new Error('Enter valid JSON for import options.') }
  if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error('Import options must be a JSON object.')
  const options = value as Record<string, unknown>
  const allowed = new Set(['selection', 'encoding', 'delimiter', 'infer_types', 'text_columns', 'json_text_columns', 'column_types', 'allow_invalid'])
  const unknown = Object.keys(options).filter(key => !allowed.has(key))
  if (unknown.length) throw new Error(`Unknown import option(s): ${unknown.join(', ')}.`)
  for (const key of ['selection', 'encoding', 'delimiter']) {
    if (options[key] !== undefined && (typeof options[key] !== 'string' || (key === 'delimiter' && options[key].length !== 1))) throw new Error(`${key} must be ${key === 'delimiter' ? 'one character' : 'text'}.`)
  }
  if (typeof options.selection === 'string' && !options.selection.trim()) throw new Error('selection cannot be empty.')
  if (typeof options.delimiter === 'string' && (!options.delimiter.charCodeAt(0) || options.delimiter.charCodeAt(0) > 127 || '"\r\n'.includes(options.delimiter))) throw new Error('delimiter must be one ASCII character other than a quote or line break.')
  if (options.infer_types !== undefined && typeof options.infer_types !== 'boolean') throw new Error('infer_types must be true or false.')
  if (options.allow_invalid !== undefined && typeof options.allow_invalid !== 'boolean') throw new Error('allow_invalid must be true or false.')
  if (options.text_columns !== undefined && (!Array.isArray(options.text_columns) || !options.text_columns.every(item => typeof item === 'string'))) throw new Error('text_columns must be an array of field names.')
  if (options.json_text_columns !== undefined && (!Array.isArray(options.json_text_columns) || !options.json_text_columns.every(item => typeof item === 'string') || new Set(options.json_text_columns).size !== options.json_text_columns.length)) throw new Error('json_text_columns must be an array of distinct field names.')
  if (options.column_types !== undefined && (!options.column_types || typeof options.column_types !== 'object' || Array.isArray(options.column_types) || !Object.entries(options.column_types).every(([name, kind]) => !!name.trim() && ['text', 'integer', 'number', 'decimal', 'boolean', 'date', 'datetime'].includes(String(kind))))) throw new Error('column_types must map field names to supported types.')
  return options as ImportOptions
}

function StepForm({ step, onChange, dataset, datasets, t, reviewDuplicates }: { step: Step; onChange: (step: Step) => void; dataset: ToolDataset; datasets: ToolDataset[]; t: Msg; reviewDuplicates?: boolean }) {
  const { op } = step
  function set(field: string, value: unknown) {
    const discardDecisions = op === 'deduplicate' && ['method', 'columns', 'keys'].includes(field)
    onChange({ ...step, [field]: value, ...(discardDecisions ? {decisions: undefined} : {}) })
  }
  const [inputOptionsText, setInputOptionsText] = useState(JSON.stringify(step.input_options ?? {}, null, 2))
  const [inputOptionsError, setInputOptionsError] = useState('')
  const inputOptionsDirty = inputOptionsText !== JSON.stringify(step.input_options ?? {}, null, 2)
  useEffect(() => setInputOptionsText(JSON.stringify(step.input_options ?? {}, null, 2)), [step.input_options])
  function applyInputOptions() {
    try {
      const options = parseImportOptions(inputOptionsText)
      onChange({ ...step, input_options: Object.keys(options).length ? options : undefined, input_options_pending: false })
      setInputOptionsError('')
    } catch (error) { setInputOptionsError(localizeError(error instanceof Error ? error.message : String(error))) }
  }
  const select = (key: string, label: string, options: Option[], placeholder?: string) => <Field label={label}><Select value={String(step[key] ?? '')} onChange={value => set(key, value)} options={options} placeholder={placeholder} /></Field>
  const input = (key: string, label: string, placeholder = '', numeric = false) => <Field label={label}><input value={String(step[key] ?? '')} type={numeric ? 'number' : 'text'} step={numeric ? 'any' : undefined} placeholder={placeholder} onChange={event => set(key, numeric ? numberInput(event.target.value) : event.target.value)} /></Field>
  const columns = (key = 'columns', label = t('Fields', '字段'), source = dataset) => <div className="tool-field tool-field-wide"><span>{label}</span><ColumnPicker columns={source.columns} value={strings(step[key])} onChange={value => set(key, value)} t={t} /></div>
  const otherDatasets: Option[] = datasets.filter(other => other.id !== dataset.id).map(other => [other.id, other.name])
  const other = datasets.find(item => item.id === step.other_id)
  return <div className="tool-form">
    {select('op', t('Operation', '操作'), cleanOptions(t))}
    {['date', 'rename', 'split', 'outliers', 'replace'].includes(op) && select('column', t('Field', '字段'), fieldOptions(dataset))}
    {op === 'deduplicate' && <>
      {select('method', t('Keep', '保留'), [['first', t('First row', '首条记录')], ['last', t('Last row', '末条记录')], ['none', t('Only unique rows', '仅保留唯一记录')], ['detect', t('Detection only', '仅检测')],
        ...(reviewDuplicates || ['reviewed', 'reviewed_occurrence'].includes(String(step.method)) ? [[step.method === 'reviewed' ? 'reviewed' : 'reviewed_occurrence', t('Confirm each duplicate group', '逐组确认重复记录')] as Option] : [])])}
      {columns(step.keys ? 'keys' : 'columns', ['reviewed', 'reviewed_occurrence'].includes(String(step.method)) ? t('Duplicate key fields', '重复键字段') : t('Matching fields · blank uses all fields', '匹配字段（留空使用全部字段）'))}
      {['reviewed', 'reviewed_occurrence'].includes(String(step.method)) && !reviewDuplicates && <p className="tool-caption">{t('Review the input in Clean data to create a step with confirmed decisions.', '在数据清洗中复核输入，即可保存带有确认决定的步骤。')}</p>}
    </>}
    {op === 'drop_missing' && <>{select('method', t('Remove rows when', '删除条件'), [['any', t('Any selected field is missing', '任一所选字段缺失')], ['all', t('All selected fields are missing', '所有所选字段缺失')]])}{columns()}</>}
    {op === 'fill_missing' && <>{select('method', t('Fill method', '填充方式'), [['value', t('Fixed value', '固定值')], ['mean', t('Mean', '平均值')], ['median', t('Median', '中位数')], ['min', t('Minimum', '最小值')], ['max', t('Maximum', '最大值')], ['mode', t('Most frequent', '众数')]])}{step.method === 'value' && input('value', t('Replacement value', '填充值'))}{columns()}</>}
    {op === 'text' && <>{select('method', t('Text transformation', '文本转换'), [['trim', t('Trim whitespace', '去除首尾空格')], ['lower', t('Lowercase', '转为小写')], ['upper', t('Uppercase', '转为大写')], ['strip_special', t('Remove special characters', '删除特殊字符')]])}{columns()}</>}
    {op === 'cast' && <>{select('target', t('Target type', '目标类型'), [['string', t('Text', '文本')], ['integer', t('Integer', '整数')], ['float', t('Decimal', '小数')], ['date', t('Date', '日期')], ['datetime', t('Date and time', '日期与时间')], ['boolean', t('Boolean', '布尔值')]])}{columns()}</>}
    {op === 'date' && <>{select('target', t('Target type', '目标类型'), [['date', t('Date', '日期')], ['datetime', t('Date and time', '日期与时间')]])}{input('pattern', t('Input format (optional)', '输入格式（可选）'), '%d/%m/%Y')}{input('output_format', t('Output format (optional)', '输出格式（可选）'), '%Y-%m-%d')}</>}
    {op === 'rename' && input('target', t('New field name', '新字段名'))}
    {op === 'drop' && columns()}
    {op === 'merge_fields' && <>{input('target', t('Combined field name', '合并后的字段名'))}{input('delimiter', t('Delimiter', '分隔符'))}{columns()}</>}
    {op === 'split' && <>{input('delimiter', t('Delimiter', '分隔符'))}<Field label={t('New field names (comma-separated)', '新字段名（逗号分隔）')}><input defaultValue={strings(step.targets).join(', ')} onBlur={event => set('targets', event.target.value.split(',').map(name => name.trim()).filter(Boolean))} placeholder="first_name, last_name" /></Field></>}
    {op === 'outliers' && <>{select('method', t('Detection method', '检测方式'), [['iqr', t('Interquartile range', '四分位距')], ['zscore', 'Z-score'], ['manual', t('Manual bounds', '手动阈值')]])}{step.method === 'manual' ? <>{input('min', t('Minimum', '最小值'), '', true)}{input('max', t('Maximum', '最大值'), '', true)}</> : input('threshold', t('Threshold (optional)', '阈值（可选）'), step.method === 'iqr' ? '1.5' : '3', true)}</>}
    {op === 'replace' && <>{select('method', t('Match mode', '匹配方式'), [['literal', t('Plain text', '普通文本')], ['regex', t('Regular expression', '正则表达式')]])}{input('pattern', t('Find', '查找'))}{input('replacement', t('Replace with', '替换为'))}</>}
    {(op === 'append' || op === 'join') && select('other_id', t('Other dataset', '另一个数据集'), otherDatasets, t('Select dataset', '选择数据集'))}
    {op === 'join' && <>{select('how', t('Join type', '连接类型'), [['left', 'LEFT'], ['inner', 'INNER'], ['right', 'RIGHT'], ['full', 'FULL'], ['semi', 'SEMI'], ['anti', 'ANTI'], ['cross', 'CROSS']])}{step.how !== 'cross' && columns('keys', t('Left key fields', '左表键字段'))}{step.how !== 'cross' && other && columns('right_keys', t('Right key fields · blank uses left field names', '右表键字段（留空沿用左表键名）'), other)}</>}
    {(op === 'join' || op === 'append') && <details className="tool-details tool-import-options"><summary>{t('Secondary input settings · optional', '副输入解析设置（可选）')}</summary><p className="tool-caption">{t('Used when the CLI reads this step’s source file. The workbench uses the selected dataset as already imported.', 'CLI 读取此步骤源文件时使用；工作台使用已导入的数据集。')} <code>{'{"column_types":{"order_id":"text"}}'}</code></p><Field label={t('Input options JSON', '输入解析选项 JSON')}><textarea rows={5} value={inputOptionsText} spellCheck={false} onChange={event => { setInputOptionsText(event.target.value); set('input_options_pending', true) }} /></Field><div className="tool-actions">{inputOptionsDirty && <small>{t('Settings changed; apply them to include them in the template.', '设置有变更；请先应用后再保存到模板。')}</small>}<button onClick={applyInputOptions}>{t('Apply input settings', '应用解析设置')}</button></div>{inputOptionsError && <p className="tool-error" role="alert">{inputOptionsError}</p>}</details>}
    {op === 'mask' && <>{select('method', t('Masking method', '脱敏方式'), [['email', t('Email', '邮箱')], ['phone', t('Phone', '手机号')], ['full', t('Hide all characters', '遮盖全部字符')]])}{columns()}<p className="tool-caption">{t('Masking affects only the new processed revision. The original file and earlier workspace revisions may still contain unmasked values.', '脱敏只作用于本次生成的新版本；源文件和旧工作区版本仍可能保留未遮盖的值。')}</p></>}
  </div>
}

function cleanStep(step: Step): Step {
  const operation = step.op === 'text' ? { ...step, op: String(step.method), method: undefined } : step
  return Object.fromEntries(Object.entries(operation).filter(([key, value]) => key !== 'input_options_pending' && value !== undefined && !(value === '' && ['pattern', 'output_format'].includes(key) && step.op === 'date'))) as Step
}

function toolPath(dataset: ToolDataset, path: string) {
  return `/datasets/${encodeURIComponent(dataset.id)}/${path}`
}

function appliedSteps(steps: Step[], position: number): Step[] {
  return steps.flatMap(({ position: stepPosition, task_id: _task, result_revision: _revision, snapshot_available: _available, snapshot_state: _state, ...step }) => {
    if (typeof stepPosition !== 'number' || stepPosition < 1 || stepPosition > position) return []
    return step.op === 'pipeline' && Array.isArray(step.steps) ? step.steps as Step[] : [step]
  })
}

function Clean({ dataset, datasets, onDataset, onNotice, t }: Context) {
  const draftKey = `datakit.duplicate-review.${dataset.id}`
  const [step, setStep] = useState<Step>(() => {
    try {
      const draft = JSON.parse(sessionStorage.getItem(draftKey) || 'null')
      if (draft?.revision === dataset.revision && draft.step?.op === 'deduplicate' && ['reviewed', 'reviewed_occurrence'].includes(draft.step?.method)) return draft.step
    } catch { /* Session storage is optional. */ }
    return defaultStep('deduplicate', dataset)
  })
  const [draftRevision, setDraftRevision] = useState(dataset.revision)
  const [groupCount, setGroupCount] = useState<{scope: string; total: number}>()
  const [result, setResult] = useState<ChangeResult>()
  const [reviewed, setReviewed] = useState('')
  const [history, setHistory] = useState<{ steps: Step[]; position: number }>()
  const [showHistory, setShowHistory] = useState(false)
  const [cancellable, setCancellable] = useState(true)
  const [previewVersions, setPreviewVersions] = useState<ChangeResult['input_versions']>()
  const [previewToken, setPreviewToken] = useState<string>()
  const taskKey = `datakit.cleaning-task.${dataset.id}`
  const [taskId, setTaskId] = useState(() => {
    try { return sessionStorage.getItem(taskKey) || '' } catch { return '' }
  })
  const [task, setTask] = useState<PipelineJob>()
  const [taskMissing, setTaskMissing] = useState(false)
  const [cancelPending, setCancelPending] = useState(false)
  const action = useAction()
  const reportExport = useReportExport(action, t, onNotice)
  const locked = action.busy || Boolean(taskId)
  const selectedOther = (step.op === 'append' || step.op === 'join') ? datasets.find(item => item.id === step.other_id) : undefined
  const signature = JSON.stringify([dataset.revision, selectedOther && [selectedOther.id, selectedOther.revision], step])
  const reviewingDuplicates = step.op === 'deduplicate' && ['reviewed', 'reviewed_occurrence'].includes(String(step.method))
  const duplicateKeys = strings(step.keys || step.columns)
  const duplicateScope = JSON.stringify([dataset.revision, duplicateKeys])
  const decisions = Array.isArray(step.decisions) ? step.decisions as DuplicateDecision[] : []
  const canReview = Boolean(duplicateKeys.length && draftRevision === dataset.revision)
  const incompleteReview = reviewingDuplicates && (!canReview || groupCount?.scope !== duplicateScope || decisions.length !== groupCount.total)

  useEffect(() => {
    if (draftRevision !== dataset.revision) {
      setDraftRevision(dataset.revision)
      setStep(current => ['reviewed', 'reviewed_occurrence'].includes(String(current.method)) ? {...current, decisions: []} : current)
      return
    }
    try {
      if (reviewingDuplicates) sessionStorage.setItem(draftKey, JSON.stringify({revision: dataset.revision, step}))
      else sessionStorage.removeItem(draftKey)
    } catch { /* Session storage is optional. */ }
  }, [step, dataset.revision, draftRevision, reviewingDuplicates])

  function rememberTask(id: string) {
    setTaskId(id)
    try {
      if (id) sessionStorage.setItem(taskKey, id)
      else sessionStorage.removeItem(taskKey)
    } catch { /* Session storage is optional. */ }
  }

  async function trackTask(id: string, signal: AbortSignal) {
    while (!signal.aborted) {
      const response = await fetch(`/api/jobs/${id}`, {signal})
      if (!response.ok) {
        if (response.status === 404) {
          setTaskMissing(true)
          throw new Error(t('Task not found yet. The original request may still be starting; check again and review workspace task history before forgetting it.', '暂未找到任务。原请求可能仍在启动；请再次检查，并在清除记录前查看工作区任务历史。'))
        }
        throw new Error(await responseError(response))
      }
      setTaskMissing(false)
      const job = await response.json() as PipelineJob
      setTask(job)
      if (['succeeded', 'failed', 'cancelled'].includes(job.state)) {
        rememberTask('')
        if (job.state === 'failed') throw new Error(job.error || t('Cleaning failed.', '清洗失败。'))
        if (job.state === 'cancelled') {
          onNotice?.(t('Cleaning cancelled. No changes were saved.', '清洗已取消，未保存更改。'))
          return undefined
        }
        return job.result
      }
      await new Promise(resolve => setTimeout(resolve, 300))
    }
  }

  async function acceptResult(response: ChangeResult | undefined) {
    if (!response) return
    setResult(response)
    setReviewed('')
    if (response.dataset) {
      if (response.dataset.revision >= dataset.revision) onDataset(response.dataset)
      const previous = response.input_versions?.find(input => input.id === dataset.id)?.revision
      onNotice?.(response.dataset.revision === previous ? t('No changes to apply.', '没有可应用的更改。') : t('Cleaning step applied.', '已应用清洗操作。'))
      if (showHistory) await readHistory()
    }
  }

  async function resumeTask(id: string) {
    setCancellable(false)
    await acceptResult(await action.run(signal => trackTask(id, signal)))
  }

  useEffect(() => {
    if (taskId) void resumeTask(taskId)
  }, [dataset.id])

  async function run(preview: boolean) {
    const path = toolPath(dataset, 'clean')
    const current = reviewingDuplicates ? {...step, decisions} : step
    const input = {step: cleanStep(current), preview, revision: dataset.revision}
    if (preview) {
      setCancellable(true)
      setPreviewVersions(undefined)
      const response = await action.run(signal => api<ChangeResult>(path, signal, input))
      if (!response) return
      setPreviewVersions(response.input_versions)
      setPreviewToken(response.preview_token)
      setResult(response)
      setReviewed(signature)
      return
    }
    setCancellable(false)
    setTask(undefined)
    const id = crypto.randomUUID().replaceAll('-', '')
    rememberTask(id) // Save before sending so a lost start response can be recovered.
    await acceptResult(await action.run(async signal => {
      const response = await fetch('/api' + path, {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({...input, task_id: id, input_versions: previewVersions, preview_token: previewToken}),
      })
      if (signal.aborted) return undefined
      if (!response.ok) {
        if (response.status >= 400 && response.status < 500) rememberTask('')
        throw new Error(await responseError(response))
      }
      return trackTask(id, signal)
    }))
  }

  async function cancelTask() {
    setCancelPending(true)
    try {
      const response = await fetch(`/api/jobs/${taskId}`, {method: 'DELETE'})
      if (!response.ok) throw new Error(await responseError(response))
      setTask(await response.json() as PipelineJob)
    } catch (error) {
      onNotice?.(localizeError(error instanceof Error ? error.message : String(error)))
    } finally {
      setCancelPending(false)
    }
  }

  async function changeRevision(direction: string) {
    setCancellable(false)
    const response = await action.run(signal => api<ToolDataset | { dataset: ToolDataset }>(toolPath(dataset, `history/${direction}`), signal, { revision: dataset.revision }), true)
    if (response) {
      onDataset('dataset' in response ? response.dataset : response)
      setReviewed('')
      setResult(undefined)
      if (showHistory) await readHistory()
    }
  }

  async function readHistory() {
    setCancellable(true)
    const response = await action.run(signal => api<{ steps: Step[]; position: number }>(toolPath(dataset, 'history'), signal))
    if (response) setHistory(response)
    return response
  }

  return <>
    <Section title={t('Cleaning operation', '清洗操作')} actions={<>
      <button disabled={locked || !dataset.can_undo} onClick={() => changeRevision('undo')}><RotateCcw size={14} />{t('Undo', '撤销')}</button>
      <button disabled={locked || !dataset.can_redo} onClick={() => changeRevision('redo')}><RotateCw size={14} />{t('Redo', '重做')}</button>
      <button disabled={locked} onClick={async () => { if (showHistory) setShowHistory(false); else setShowHistory(Boolean(await readHistory())) }}><History size={14} />{t('History', '历史')}</button>
    </>}>
      <fieldset className="tool-fieldset" disabled={locked}><StepForm dataset={dataset} datasets={datasets} step={step} t={t} reviewDuplicates onChange={next => { setStep(step.op === next.op ? next : defaultStep(next.op, dataset)); setResult(undefined) }} /></fieldset>
      {reviewingDuplicates && (canReview ? <DuplicateReview key={duplicateScope} dataset={dataset} keys={duplicateKeys} decisions={decisions} locked={locked} t={t}
        onCount={total => setGroupCount({scope: duplicateScope, total})}
        onDecision={decision => {
          setStep(current => ({...current, method: 'reviewed_occurrence', decisions: [...decisions.filter(item => item.group_sha256 !== decision.group_sha256).map(item => ({...item, keep_occurrence: item.keep_occurrence ?? 1})), decision]}))
          setResult(undefined)
        }} /> : <p className="tool-caption">{t('Choose key fields to review duplicate groups.', '选择键字段以复核重复组。')}</p>)}
      <div className="tool-actions tool-footer">
        <button disabled={locked || incompleteReview} onClick={() => saveJSON({ version: 1, steps: [cleanStep(reviewingDuplicates ? {...step, decisions} : step)] }, 'cleaning-template.json')}><Download size={15} />{t('Save step', '保存步骤')}</button>
        {reviewingDuplicates && <button disabled={locked || incompleteReview || !groupCount?.total} onClick={() => void reportExport.run(toolPath(dataset, 'duplicate-review/export'), {revision: dataset.revision, keys: duplicateKeys, method: step.method, decisions})}><Download size={15}/>{t('Export decisions JSONL', '导出决定明细 JSONL')}</button>}
        <button disabled={locked || incompleteReview} onClick={() => run(true)}>{t('Preview impact', '预览影响')}</button>
        <button className="primary" disabled={locked || incompleteReview || reviewed !== signature || !previewVersions || step.op === 'outliers' || step.method === 'detect'} onClick={() => run(false)}><Play size={14} />{t('Apply step', '应用操作')}</button>
      </div>
      {reviewingDuplicates && <p className="tool-caption">{t('The decision report includes input record numbers, duplicate keys, fingerprints and reasons; it may contain sensitive data. Export it before applying the step.', '决定明细包含输入记录序号、重复键、指纹和保留依据，可能含敏感数据。请在应用操作前导出。')}</p>}
      <Status action={action} t={t} cancellable={!taskId && (reportExport.progress ? reportExport.cancellable : cancellable)} onCancel={reportExport.progress ? reportExport.cancel : undefined} />
      <ReportPreparation progress={reportExport.progress} t={t} />
      {taskId && <div className="tool-actions">
        <p role="status">{taskMissing ? <>{t('Unconfirmed task', '待确认任务')} · <code>{taskId}</code></> : task ? `${task.progress}% · ${pipelinePhase(task.phase, t)}` : t('Checking cleaning task…', '正在检查清洗任务…')}</p>
        {!action.busy && <button onClick={() => resumeTask(taskId)}>{t('Check task again', '重新检查任务')}</button>}
        {taskMissing && !action.busy && <button onClick={() => {
          if (!window.confirm(t('Forgetting this reference does not cancel the original request, which might still start. Check workspace task history before running another operation. Forget this reference?', '清除记录不会取消原请求，原任务仍可能启动。请在再次操作前检查工作区任务历史。是否清除这条记录？'))) return
          rememberTask(''); setTaskMissing(false); setTask(undefined); action.clearError()
        }}>{t('Forget task reference', '清除任务记录')}</button>}
        {!taskMissing && task && (task.state === 'queued' || task.state === 'running') && <button
          disabled={cancelPending || task.phase === 'cancelling at the next safe boundary'} onClick={cancelTask}
        >{t('Cancel cleaning', '取消清洗')}</button>}
      </div>}
    </Section>
    {showHistory && history && <Section title={t('Operation history', '操作历史')} actions={<button disabled={locked || !dataset.can_undo} onClick={async () => { const response = await readHistory(); if (response) saveJSON({ version: 1, steps: appliedSteps(response.steps, response.position) }, 'cleaning-template.json') }}><Download size={14} />{t('Save applied steps', '保存已应用步骤')}</button>}><ObjectTable value={history.steps} t={t} /></Section>}
    {result && <Section title={t('Impact and result', '影响统计与结果')}>
      <ObjectTable value={result.report} t={t} />
      <p>{t('Sample row numbers refer to the current input revision, starting at 1.', '样例行号从 1 开始，指当前输入版本中的行。')}</p>
      {!!result.report?.stats?.retained_examples?.length && <><h4>{t('Confirmed records kept · sample', '确认保留记录样例')}</h4><DataTable result={{
        columns: [t('Input record', '输入记录序号'), t('Duplicate key', '重复键'), t('Reason', '保留依据')],
        rows: result.report.stats.retained_examples.map(item => [item.record, item.key, item.reason]),
      }} t={t} /></>}
      {!!result.report?.changed_examples?.length && <><h4>{t('Changed row samples', '发生变化的行样例')}</h4><ObjectTable value={result.report.changed_examples.map(example => ({ input_row: example.source_row, before: JSON.stringify(example.before), after: JSON.stringify(example.after) }))} t={t} /></>}
      {!!result.report?.removed_examples?.length && <><h4>{t('Removed row samples', '删除行样例')}</h4><ObjectTable value={result.report.removed_examples.map(example => ({ input_row: example.source_row, values: JSON.stringify(example.values) }))} t={t} /></>}
      {!!result.report?.conversion_failures?.length && <><h4>{t('Conversion failures', '转换失败样例')}</h4><ObjectTable value={result.report.conversion_failures} t={t} /></>}
      {result.preview && <DataTable result={result.preview} t={t} />}
    </Section>}
  </>
}

const qualityDimensions = (t: Msg): Option[] => [
  ['completeness', t('Completeness', '完整性')],
  ['uniqueness', t('Uniqueness', '唯一性')],
  ['type_validity', t('Type validity', '类型有效性')],
  ['format_consistency', t('Format consistency', '格式一致性')],
  ['business_rules', t('Business rules', '业务规则符合度')],
]

function RuleEditor({ rules, setRules, dataset, t }: { rules: Rule[]; setRules: (rules: Rule[]) => void; dataset: ToolDataset; t: Msg }) {
  const update = (index: number, rule: Rule) => setRules(rules.map((current, position) => position === index ? rule : current))
  return <>
    {rules.length === 0 && <p className="tool-caption">{t('Business rules are excluded from the score until you add a rule.', '添加业务规则后，该维度才计入评分。')}</p>}
    <div className="tool-rule-list">
      {rules.map((rule, index) => <div className="tool-rule" key={index}>
        <div className="tool-form">
          <Field label={t('Field', '字段')}><Select options={fieldOptions(dataset)} value={rule.column} onChange={column => update(index, { ...rule, column })} /></Field>
          <Field label={t('Constraint', '约束')}><Select options={[['required', t('Required value', '必填')], ['unique', t('Unique value', '唯一值')], ['range', t('Numeric range', '数值范围')], ['regex', t('Regular expression', '正则表达式')], ['dtype', t('Data type', '数据类型')]]} value={rule.type} onChange={type => update(index, { column: rule.column, type })} /></Field>
          {rule.type === 'dtype' && <Field label={t('Data type', '数据类型')}><input placeholder="Int64" value={rule.dtype ?? ''} onChange={e => update(index, { ...rule, dtype: e.target.value })} /></Field>}
          {rule.type === 'range' && <>
            <Field label={t('Minimum', '最小值')}><input inputMode="decimal" value={rule.min ?? ''} onChange={e => update(index, { ...rule, min: e.target.value || undefined })} /></Field>
            <Field label={t('Maximum', '最大值')}><input inputMode="decimal" value={rule.max ?? ''} onChange={e => update(index, { ...rule, max: e.target.value || undefined })} /></Field>
          </>}
          {rule.type === 'regex' && <Field label={t('Pattern', '表达式')} wide><input placeholder="^[A-Z]{2}$" value={rule.pattern ?? ''} onChange={e => update(index, { ...rule, pattern: e.target.value })} /></Field>}
        </div>
        <button aria-label={t('Remove rule', '删除规则')} title={t('Remove rule', '删除规则')} onClick={() => setRules(rules.filter((_, position) => index !== position))}><X size={15} /></button>
      </div>)}
    </div>
    <button disabled={!dataset.columns.length} onClick={() => setRules([...rules, { type: 'required', column: dataset.columns[0].name }])}><Plus size={15} />{t('Add rule', '添加规则')}</button>
  </>
}

function QualitySummary({ result, t }: { result: QualityResult; t: Msg }) {
  const labels = Object.fromEntries(qualityDimensions(t))
  const dimensions = Array.isArray(result.dimensions)
    ? result.dimensions.map(entry => [String(entry.name ?? entry.dimension ?? entry.key), entry.score ?? entry.value] as const)
    : Object.entries(result.dimensions || {})
  return <div className="tool-quality-summary">
    <div className="tool-score"><span>{t('Overall score', '综合评分')}</span><div><strong>{show(result.score)}</strong>{result.score != null && <small> / 100</small>}</div></div>
    {result.status && result.status !== 'scored' && <p className="tool-caption" role="status">{{
      no_data: t('No rows were available to score. This is not a passing result.', '没有可评分的数据行；这不代表质量通过。'),
      no_checks: t('No quality checks produced a score. This is not a passing result.', '没有可计分的质量检查；这不代表质量通过。'),
      unscored: t('Checks ran, but all score weights are zero. No score is available.', '检查已运行，但所有评分权重均为零，因此没有总分。'),
    }[result.status]}</p>}
    <div className="tool-dimensions">{dimensions.map(([name, score]) => <div key={name}>
      <span>{labels[name] || name}</span><span>{typeof score === 'number' ? `${show(score)}%` : t('Excluded', '未计入')}</span>
      {typeof score === 'number' && <progress value={score} max={100} />}
      {result.checks?.[name] && <small>{t(`${result.checks[name].failures} failed / ${result.checks[name].samples} checks`, `${result.checks[name].failures} 项失败 / ${result.checks[name].samples} 项检查`)}</small>}
      {result.coverage && <small>{t('Weight', '权重')} {result.coverage.weights[name] ?? 1}
        {!result.coverage.scored_dimensions.includes(name) && ` · ${t('Excluded from overall score', '未计入总分')}`}</small>}
    </div>)}</div>
    {result.coverage && <details className="tool-details">
      <summary>{t('Score coverage', '评分覆盖范围')}</summary>
      <p>{t(`${result.coverage.rows.toLocaleString()} rows and ${result.coverage.fields.length.toLocaleString()} fields were scanned.`, `已扫描 ${result.coverage.rows.toLocaleString()} 行、${result.coverage.fields.length.toLocaleString()} 个字段。`)}</p>
      <p>{t('Completeness checks every field. Whole-row duplicates contribute to uniqueness. Type validity checks non-finite numbers and configured type rules; format consistency checks whitespace in text fields and configured patterns. Statistical outliers are advisory and do not reduce the score.', '完整性检查覆盖全部字段，整行重复计入唯一性。类型有效性检查非有限数值和已配置的类型规则，格式一致性检查文本首尾空格和已配置的格式规则。统计异常仅供参考，不扣分。')}</p>
      <details><summary>{t('Scanned fields', '已扫描字段')} ({result.coverage.fields.length.toLocaleString()})</summary>
        <FieldPages columns={result.coverage.fields} t={t} label={t('Find fields', '查找字段')}>{shown =>
          <DataTable t={t} result={{columns: [t('Field', '字段'), t('Type', '类型')], rows: shown.map(field => [field.name, field.dtype])}} />}
        </FieldPages>
      </details>
      <details><summary>{t('Configured rules', '已配置规则')} ({result.coverage.rules.length.toLocaleString()})</summary>
        {result.coverage.rules.length ? <DataTable t={t} result={{columns: [t('Field', '字段'), t('Rule', '规则'), t('Settings', '设置')], rows: result.coverage.rules.map(({column, type, ...settings}) => [column, qualityIssueType(type, t), settings])}} />
          : <p>{t('No business rules were configured for this scan.', '本次扫描未配置业务规则。')}</p>}
      </details>
    </details>}
  </div>
}

function qualityIssueType(type: string, t: Msg) {
  const labels: Record<string, string> = {
    missing: t('Missing values', '缺失值'),
    whitespace: t('Whitespace', '首尾空格'),
    nonfinite: t('Non-finite numbers', '非有限数值'),
    outlier: t('Statistical outliers', '统计异常值'),
    duplicate: t('Duplicate rows', '重复行'),
    required: t('Required value', '必填值'),
    unique: t('Unique value', '唯一值'),
    regex: t('Pattern mismatch', '格式不匹配'),
    dtype: t('Type mismatch', '类型不匹配'),
    range: t('Out of range', '超出范围'),
  }
  return labels[type] || type
}

function qualityIssueMessage(issue: QualityIssue, t: Msg) {
  const messages: Record<string, string> = {
    'Null or blank values': t('Null or blank values', '空值或空白值'),
    'Leading or trailing whitespace': t('Leading or trailing whitespace', '字段值含首尾空格'),
    'NaN or infinite values': t('NaN or infinite values', 'NaN 或无穷大数值'),
    'Outside 1.5 times the interquartile range': t('Outside 1.5 times the interquartile range', '超出四分位距 1.5 倍范围'),
    'Duplicate rows beyond the first occurrence': t('Duplicate rows beyond the first occurrence', '除首次出现外的重复行'),
  }
  if (messages[issue.message]) return messages[issue.message]
  const kind = qualityIssueType(issue.type, t)
  return t(issue.message, `未满足${kind}规则`)
}

function Quality({ dataset, t, onOpenRow, onNotice }: Context) {
  const [rules, setRules] = useState<Rule[]>([])
  const [weights, setWeights] = useState<Record<string, number | undefined>>({})
  const [savedRuleSets, setSavedRuleSets] = useState<SavedRuleSet[]>([])
  const [selectedRuleSet, setSelectedRuleSet] = useState('')
  const [ruleSetName, setRuleSetName] = useState('')
  const [ruleVersions, setRuleVersions] = useState<{loaded: number; latest: number; settings: string}>()
  const [versionInput, setVersionInput] = useState('')
  const [result, setResult] = useState<QualityResult>()
  const [issueId, setIssueId] = useState('')
  const issueIdRef = useRef(issueId)
  issueIdRef.current = issueId
  const [issueOffset, setIssueOffset] = useState(0)
  const [evidence, setEvidence] = useState<QualityEvidence>()
  const [scannedSignature, setScannedSignature] = useState('')
  const [reportReference, setReportReference] = useState<{report: Record<string, unknown>; source: unknown; issue: unknown; evidence: unknown; settings: string}>()
  const rulesFile = useRef<HTMLInputElement>(null)
  const sourceFile = useRef<HTMLInputElement>(null)
  const [sourceVerification, setSourceVerification] = useState<{expected: string; matched: boolean; sha256: string; bytes: number}>()
  const [verifiedSource, setVerifiedSource] = useState<{file: File; expected: string}>()
  const [sourceLocations, setSourceLocations] = useState<{signature: string; issueId: string; offset: number; source_sha256: string; locations: {row_number: number; line_start?: number; line_end?: number; worksheet?: string; worksheet_row?: number}[]}>()
  const action = useAction()
  const sourceAction = useAction()
  const locationAction = useAction()
  const verifyEvidenceAction = useAction()
  const [evidenceVerification, setEvidenceVerification] = useState<{signature: string; matched: boolean}>()
  const reportExport = useReportExport(action, t, onNotice)
  const draft = JSON.stringify([rules, weights])
  const savedVersion = selectedRuleSet && ruleVersions?.settings === draft ? {id: selectedRuleSet, version: ruleVersions.loaded} : undefined
  const qualitySignature = JSON.stringify([dataset.id, dataset.revision, draft, savedVersion])
  const scanOptions = {revision: dataset.revision, rules, rule_set: savedVersion, ...(Object.values(weights).some(value => value !== undefined) ? {weights} : {})}
  const qualitySignatureRef = useRef(qualitySignature)
  qualitySignatureRef.current = qualitySignature

  useEffect(() => {
    const controller = new AbortController()
    void api<SavedRuleSet[]>('/quality-rule-sets', controller.signal).then(setSavedRuleSets).catch(() => {})
    return () => controller.abort()
  }, [])

  function showRuleVersion(response: SavedRuleSetVersion) {
    setRuleVersions({loaded: response.version, latest: response.current_version, settings: JSON.stringify([response.rules, response.weights])})
    setVersionInput(String(response.version))
    setSavedRuleSets(current => current.map(item => item.id === response.id ? {id: response.id, name: response.name, version: response.current_version} : item))
  }

  async function loadRuleSet(id: string, version?: number) {
    if (!id) {setSelectedRuleSet(''); setRuleVersions(undefined); setVersionInput(''); return}
    const path = `/quality-rule-sets/${id}` + (version === undefined ? '' : `/versions/${version}`)
    const response = await action.run(signal => api<SavedRuleSetVersion>(path, signal))
    if (!response) return
    setSelectedRuleSet(id)
    showRuleVersion(response)
    setRules(response.rules)
    setWeights(response.weights)
    setRuleSetName(response.name)
    setResult(undefined)
    setEvidence(undefined)
  }

  async function saveRuleSet() {
    const body = {
      name: ruleSetName.trim(), dataset_id: dataset.id, revision: dataset.revision, rules,
      weights: Object.fromEntries(Object.entries(weights).filter((entry): entry is [string, number] => entry[1] !== undefined)),
      ...(selectedRuleSet && ruleVersions ? {expected_version: ruleVersions.latest} : {}),
    }
    const path = selectedRuleSet ? `/quality-rule-sets/${selectedRuleSet}` : '/quality-rule-sets'
    const response = await action.run(signal => api<SavedRuleSetVersion>(path, signal, body, selectedRuleSet ? 'PUT' : 'POST'))
    if (!response) return
    setSelectedRuleSet(response.id)
    setRules(response.rules)
    setWeights(response.weights)
    showRuleVersion(response)
    setRuleSetName(response.name)
    const saved = await api<SavedRuleSet[]>('/quality-rule-sets').catch(() => savedRuleSets)
    setSavedRuleSets(saved)
  }

  async function scan() {
    const requestedSignature = qualitySignature
    setResult(undefined)
    setScannedSignature('')
    setEvidence(undefined)
    const response = await action.run(signal => api<QualityResult>(toolPath(dataset, 'quality'), signal, scanOptions))
    if (response && qualitySignatureRef.current === requestedSignature) { setResult(response); setScannedSignature(requestedSignature); setIssueId(response.issues[0] ? String(response.issues[0].id) : '') }
  }

  async function inspectIssue(offset = 0) {
    const issue = result?.issues.find(candidate => String(candidate.id) === issueId)
    if (!issue || scannedSignature !== qualitySignature) return
    const requestedSignature = qualitySignature
    const requestedIssue = issueId
    const response = await action.run(signal => api<QualityEvidence>(toolPath(dataset, 'quality/issues'), signal, {
      ...scanOptions, scan_issue: issue, issue_id: issue.id, offset, limit: 100,
    }))
    if (response && qualitySignatureRef.current === requestedSignature && issueIdRef.current === requestedIssue) { setIssueOffset(offset); setEvidence(response) }
  }

  async function exportIssue() {
    const issue = result?.issues.find(candidate => String(candidate.id) === issueId)
    if (!issue || scannedSignature !== qualitySignature) return
    await reportExport.run(toolPath(dataset, 'quality/issues/export'), {
      ...scanOptions, scan_issue: issue, issue_id: issue.id,
    })
  }

  function exportQualityReport() {
    if (!result) return
    const {source, rule_set, engine_version, issues, ...report} = result
    saveJSON({schema_version: 1, dataset: source?.dataset, source, rule_set, engine_version, rules, weights,
      report: {...report, issues: issues.map(({evidence_token: _token, ...issue}) => issue)}}, `${dataset.alias}-quality.json`)
  }

  async function loadPortableRules(file: File) {
    await action.run(async () => {
      if (file.size > 16 * 1024 * 1024) throw new Error(t('Choose a rule file up to 16 MiB.', '请选择不超过 16 MiB 的规则文件。'))
      const content = JSON.parse(await file.text())
      const entries = Array.isArray(content) ? content : content?.rules
      const loadedWeights = content?.weights ?? {}
      if (!Array.isArray(entries) || entries.length > 500 || entries.some(rule => !rule || typeof rule.column !== 'string' ||
        !['required', 'unique', 'range', 'regex', 'dtype'].includes(rule.type)) || typeof loadedWeights !== 'object' ||
        Array.isArray(loadedWeights) || Object.values(loadedWeights).some(weight => typeof weight !== 'number' || !Number.isFinite(weight))) {
        throw new Error(t('Choose a JSON rule list, template, or DataKit quality report.', '请选择 JSON 规则列表、模板或 DataKit 质量报告。'))
      }
      const reference = content && typeof content === 'object' && !Array.isArray(content) && content.schema_version === 1 &&
        content.report && typeof content.report === 'object' && !Array.isArray(content.report) &&
        ['status', 'score', 'dimensions', 'checks', 'issues'].every(key => Object.hasOwn(content.report, key)) && Array.isArray(content.report.issues)
        ? {report: content.report as Record<string, unknown>, source: content.source as unknown, issue: content.issue as unknown, evidence: content.evidence as unknown, settings: JSON.stringify([entries, loadedWeights])} : undefined
      sourceAction.cancel(); locationAction.cancel(); verifyEvidenceAction.cancel(); setEvidenceVerification(undefined); setSourceVerification(undefined); setVerifiedSource(undefined); setSourceLocations(undefined); setReportReference(reference)
      setSelectedRuleSet('')
      setRuleVersions(undefined)
      setRuleSetName('')
      setVersionInput('')
      setRules(entries)
      setWeights(loadedWeights)
      setResult(undefined)
      setEvidence(undefined)
    })
  }

  const requestedVersion = Number(versionInput)
  const validVersion = ruleVersions && Number.isInteger(requestedVersion) && requestedVersion >= 1 && requestedVersion <= ruleVersions.latest
  const canonical = (value: unknown) => JSON.stringify(value, (_key, item: unknown) => item && typeof item === 'object' && !Array.isArray(item)
    ? Object.fromEntries(Object.entries(item).sort(([left], [right]) => left.localeCompare(right))) : item)
  const referenceResult = reportReference && result && scannedSignature === qualitySignature && reportReference.settings === draft
    ? ['status', 'score', 'dimensions', 'checks', 'issues', ...(Object.hasOwn(reportReference.report, 'coverage') ? ['coverage'] : [])].every(key => {
      const actual = key === 'issues' ? result.issues.map(({evidence_token: _token, ...issue}) => issue) : result[key as keyof QualityResult]
      return canonical(actual) === canonical(reportReference.report[key])
    }) : undefined
  const recordedSource = reportReference?.source && typeof reportReference.source === 'object' && !Array.isArray(reportReference.source)
    ? reportReference.source as Record<string, unknown> : undefined
  const referenceOrigin = recordedSource?.is_import_snapshot === true && recordedSource.import_source && typeof recordedSource.import_source === 'object' && !Array.isArray(recordedSource.import_source)
    ? recordedSource.import_source as Record<string, unknown> : undefined
  const actualOrigin = result?.source?.is_import_snapshot ? result.source.import_source : undefined
  const originKeys = ['sha256', 'format', 'encoding', 'delimiter', 'infer_types', 'text_columns', 'column_types', 'json_text_columns', 'selection']
  const originIdentity = (origin: Record<string, unknown>) => Object.fromEntries(originKeys.filter(key => key in origin).map(key => [key, origin[key]]))
  const validOrigin = (origin: Record<string, unknown> | null | undefined) => !!origin && typeof origin.format === 'string' &&
    typeof origin.sha256 === 'string' && /^[a-f0-9]{64}$/i.test(origin.sha256)
  const originsMatch = validOrigin(referenceOrigin) && validOrigin(actualOrigin) &&
    canonical(originIdentity(referenceOrigin!)) === canonical(originIdentity(actualOrigin!))
  const expectedSourceHash = validOrigin(referenceOrigin) ? String(referenceOrigin!.sha256).toLowerCase() : ''
  const expectedSourceHashRef = useRef(expectedSourceHash)
  expectedSourceHashRef.current = expectedSourceHash
  async function verifySelectedSource(file: File) {
    const expected = expectedSourceHash
    if (!expected) return
    locationAction.cancel(); verifyEvidenceAction.cancel(); setEvidenceVerification(undefined); setSourceLocations(undefined); setVerifiedSource(undefined); setSourceVerification(undefined)
    const response = await sourceAction.run(async signal => {
      if (file.size > 256 * 1024 * 1024) throw new Error(t('Choose a source file up to 256 MiB.', '请选择不超过 256 MiB 的原文件。'))
      const form = new FormData(); form.append('file', file)
      const response = await fetch('/api/quality/verify-source?expected_sha256=' + encodeURIComponent(expected), {method: 'POST', body: form, signal})
      if (!response.ok) throw new Error(await responseError(response))
      return response.json() as Promise<{matched: boolean; sha256: string; bytes: number}>
    })
    if (response && expectedSourceHashRef.current === expected) {
      setSourceVerification({...response, expected})
      if (response.matched) setVerifiedSource({file, expected})
    }
  }
  async function locateOriginalRows() {
    const issue = result?.issues.find(candidate => String(candidate.id) === issueId)
    if (!issue || !verifiedSource || verifiedSource.expected !== expectedSourceHash || !originsMatch || scannedSignature !== qualitySignature) return
    const signature = qualitySignature, selectedIssue = issueId, offset = issueOffset
    setSourceLocations(undefined)
    const response = await locationAction.run(async signal => {
      const form = new FormData(); form.append('file', verifiedSource.file)
      form.append('options_json', JSON.stringify({...scanOptions, scan_issue: issue, issue_id: issue.id, offset, limit: 100}))
      const response = await fetch('/api/datasets/' + encodeURIComponent(dataset.id) + '/quality/issues/source', {method: 'POST', body: form, signal})
      if (!response.ok) throw new Error(await responseError(response))
      return response.json() as Promise<{offset: number; source_sha256: string; locations: {row_number: number; line_start?: number; line_end?: number; worksheet?: string; worksheet_row?: number}[]}>
    })
    if (response && qualitySignatureRef.current === signature && issueIdRef.current === selectedIssue && response.offset === offset)
      setSourceLocations({signature, issueId: selectedIssue, offset, source_sha256: response.source_sha256, locations: response.locations})
  }

  async function verifyLoadedEvidence() {
    const saved = reportReference?.evidence, savedIssue = reportReference?.issue
    if (!result || !verifiedSource || verifiedSource.expected !== expectedSourceHash || !originsMatch || referenceResult !== true ||
        !saved || typeof saved !== 'object' || Array.isArray(saved) || !savedIssue || typeof savedIssue !== 'object' || Array.isArray(savedIssue)) return
    const page = saved as Record<string, unknown>, descriptor = savedIssue as Record<string, unknown>
    const offset = page.offset, id = descriptor.id
    if (page.scope !== 'current_page' || !Number.isSafeInteger(offset) || (offset as number) < 0 || !Number.isSafeInteger(id) || (id as number) < 0 ||
        !Array.isArray(page.rows) || page.rows.length > 100 || !Array.isArray(page.columns) || !Array.isArray(page.source_locations) ||
        !Array.isArray(page.unlocated_row_numbers) || !Number.isSafeInteger(page.total) || (page.total as number) < 0 ||
        ((page.total as number) > 0 && (offset as number) >= (page.total as number))) {
      setEvidenceVerification({signature: qualitySignature, matched: false}); return
    }
    const issue = result.issues.find(candidate => candidate.id === id)
    if (!issue) { setEvidenceVerification({signature: qualitySignature, matched: false}); return }
    const {evidence_token: _token, ...portableIssue} = issue
    if (canonical(portableIssue) !== canonical(descriptor)) { setEvidenceVerification({signature: qualitySignature, matched: false}); return }
    const signature = qualitySignature, selectedIssue = issueIdRef.current, expected = expectedSourceHash
    setEvidenceVerification(undefined)
    const verified = await verifyEvidenceAction.run(async signal => {
      const options = {...scanOptions, scan_issue: issue, issue_id: issue.id, offset: offset as number, limit: 100}
      const evidence = await api<QualityEvidence>(toolPath(dataset, 'quality/issues'), signal, options)
      const form = new FormData(); form.append('file', verifiedSource.file); form.append('options_json', JSON.stringify(options))
      const response = await fetch('/api/datasets/' + encodeURIComponent(dataset.id) + '/quality/issues/source', {method: 'POST', body: form, signal})
      if (!response.ok) throw new Error(await responseError(response))
      const source = await response.json() as {offset: number; source_sha256: string; locations: {row_number: number; line_start?: number; line_end?: number; worksheet?: string; worksheet_row?: number}[]}
      const located = new Set(source.locations.map(location => location.row_number))
      const unlocated = evidence.rows.map(row => row[0]).filter(row => typeof row === 'number' && !located.has(row))
      const matched = ['offset', 'total', 'columns', 'rows'].every(key => canonical(evidence[key as keyof QualityEvidence]) === canonical(page[key])) &&
        canonical(source.locations) === canonical(page.source_locations) && canonical(unlocated) === canonical(page.unlocated_row_numbers) &&
        source.source_sha256 === page.source_sha256 && source.source_sha256 === expected && source.offset === offset
      return {matched, evidence, source}
    })
    if (!verified || qualitySignatureRef.current !== signature || issueIdRef.current !== selectedIssue || expectedSourceHashRef.current !== expected) return
    setEvidenceVerification({signature, matched: verified.matched})
    if (verified.matched) {
      setIssueId(String(issue.id)); setIssueOffset(offset as number); setEvidence(verified.evidence)
      setSourceLocations({signature, issueId: String(issue.id), offset: offset as number, source_sha256: verified.source.source_sha256, locations: verified.source.locations})
    }
  }

  function exportLocatedEvidence() {
    const issue = result?.issues.find(candidate => String(candidate.id) === issueId)
    if (!result || !issue || !evidence || !sourceLocations || sourceLocations.signature !== qualitySignature ||
        sourceLocations.issueId !== issueId || sourceLocations.offset !== issueOffset || scannedSignature !== qualitySignature) return
    const locatedRows = new Set(sourceLocations.locations.map(location => location.row_number))
    const {evidence_token: _token, ...portableIssue} = issue
    saveJSON({
      schema_version: 1, engine_version: result.engine_version, source: result.source,
      rule_set: result.rule_set, rules, weights, scan: {status: result.status, score: result.score, dimensions: result.dimensions, checks: result.checks},
      report: {status: result.status, score: result.score, dimensions: result.dimensions, checks: result.checks, issues: result.issues.map(({evidence_token: _token, ...item}) => item)},
      issue: portableIssue, evidence: {scope: 'current_page', offset: issueOffset, total: evidence.total, columns: evidence.columns,
        rows: evidence.rows, source_sha256: sourceLocations.source_sha256, source_locations: sourceLocations.locations,
        unlocated_row_numbers: evidence.rows.map(row => row[0]).filter(row => typeof row === 'number' && !locatedRows.has(row))},
    }, `quality-issue-${issue.id}-page-${issueOffset + 1}.json`)
  }

  return <>
    <Section title={t('Validation rules', '检测规则')} actions={<>
      <input ref={rulesFile} type="file" accept=".json,application/json" hidden onChange={event => {
        const file = event.currentTarget.files?.[0]
        event.currentTarget.value = ''
        if (file) void loadPortableRules(file)
      }} />
      <button disabled={action.busy} onClick={() => rulesFile.current?.click()}><Upload size={14}/>{t('Load rules JSON', '载入规则 JSON')}</button>
      <button className="primary" disabled={action.busy} onClick={scan}><Play size={14} />{t('Scan dataset', '扫描数据集')}</button>
    </>}>
      <div className="tool-form">
        <Field label={t('Saved rule set', '已保存的规则组')}><Select value={selectedRuleSet} onChange={value => void loadRuleSet(value)} placeholder={t('Choose a rule set', '选择规则组')} options={savedRuleSets.map(item => [item.id, `${item.name} · v${item.version}`])} /></Field>
        <Field label={t('Rule set name', '规则组名称')}><input maxLength={120} value={ruleSetName} onChange={event => setRuleSetName(event.target.value)} placeholder={t('Name these rules', '为规则命名')} /></Field>
        <button disabled={action.busy || !ruleSetName.trim()} onClick={() => void saveRuleSet()}>{selectedRuleSet ? t('Save new version', '保存新版本') : t('Save rule set', '保存规则组')}</button>
      </div>
      {selectedRuleSet && ruleVersions && <div className="tool-details">
        <div className="tool-form">
          <Field label={t('Rule set version', '规则组版本')}><input type="number" min={1} max={ruleVersions.latest} step={1} value={versionInput}
            onChange={event => setVersionInput(event.target.value)}/></Field>
        </div>
        <div className="tool-actions">
          <button disabled={action.busy || !validVersion} onClick={() => void loadRuleSet(selectedRuleSet, requestedVersion)}>{t('Load version', '载入指定版本')}</button>
          <button disabled={action.busy} onClick={() => void loadRuleSet(selectedRuleSet)}>{t('Load latest', '载入最新版')}</button>
        </div>
        <p className="tool-caption" role="status">{t(`Loaded v${ruleVersions.loaded}. Latest saved version is v${ruleVersions.latest}. Saving creates a new version when the draft changes.`,
          `已载入 v${ruleVersions.loaded}。最新已保存版本为 v${ruleVersions.latest}。草稿有变更时，保存会创建新版本。`)}</p>
      </div>}
      <RuleEditor rules={rules} setRules={setRules} dataset={dataset} t={t} />
      <details className="tool-details">
        <summary>{t('Score weights', '评分权重')}</summary>
        <p className="tool-caption">{t('The score is the weighted average of applicable dimensions. Empty weights use the defaults. Zero excludes a dimension.', '总分是适用维度的加权平均值。留空使用默认权重，设为 0 则不计入该维度。')}</p>
        <div className="tool-form">{qualityDimensions(t).map(([key, label]) => <Field key={key} label={label}><input min={0} step="any" type="number" value={weights[key] ?? ''} onChange={e => setWeights({ ...weights, [key]: numberInput(e.target.value) })} /></Field>)}</div>
      </details>
      <Status action={action} t={t} cancellable={reportExport.cancellable} onCancel={reportExport.cancel} />
      <ReportPreparation progress={reportExport.progress} t={t} />
    </Section>
    {result && scannedSignature !== qualitySignature && <p className="tool-caption" role="status">{t('Rules, weights or the dataset changed. Scan again to see the current report and evidence.', '规则、权重或数据集已变化，请重新扫描以查看当前报告和异常行。')}</p>}
    {result && scannedSignature === qualitySignature && <>
      <Section title={t('Quality report', '数据质量报告')} actions={<button onClick={exportQualityReport}><Download size={14} />JSON</button>}>
        {reportReference && <div className="inline-status" role="status"><div>
          <p>{referenceResult === undefined ? t('The loaded report cannot be compared after its rules or weights change.', '规则或权重已变化，无法与载入的报告直接核对。') : referenceResult ? t('Recalculated checks match the loaded report.', '重新计算的质量检查与载入的报告一致。') : t('Recalculated checks differ from the loaded report.', '重新计算的质量检查与载入的报告不同。')}</p>
          <p>{!validOrigin(referenceOrigin) || !validOrigin(actualOrigin) ? t('Import source records are incomplete or a scan is not from an original import snapshot.', '导入来源记录不完整，或扫描使用的不是原始导入快照。') : originsMatch ? t('Recorded source hash and import settings match.', '记录的来源哈希及导入设置一致。') : t('Recorded source hash or import settings differ.', '记录的来源哈希或导入设置不同。')}</p>
          {expectedSourceHash && <><p>{t('Select the original file to hash it locally and compare it with the report. This does not change the workspace.', '选择原文件，在本机计算哈希并与报告比较；不会更改工作区。')}</p>
            <input ref={sourceFile} type="file" hidden onChange={event => { const file = event.currentTarget.files?.[0]; event.currentTarget.value = ''; if (file) void verifySelectedSource(file) }}/><button disabled={sourceAction.busy} onClick={() => sourceFile.current?.click()}>{t('Verify original file', '核验原文件')}</button>
            <Status action={sourceAction} t={t} cancellable={false}/>{sourceVerification?.expected === expectedSourceHash && <p role="status">{sourceVerification.matched ? t('Selected file SHA-256 matches the report.', '所选文件的 SHA-256 与报告一致。') : t('Selected file SHA-256 differs from the report.', '所选文件的 SHA-256 与报告不同。')} <code>{sourceVerification.sha256}</code> · {sourceVerification.bytes.toLocaleString()} {t('bytes', '字节')}</p>}
            {verifiedSource && <button onClick={() => {locationAction.cancel(); verifyEvidenceAction.cancel(); setEvidenceVerification(undefined); setVerifiedSource(undefined); setSourceVerification(undefined); setSourceLocations(undefined)}}>{t('Clear selected source', '清除已选原文件')}</button>}
          </>}
          {reportReference.evidence !== undefined && <><p>{t('Verify the saved evidence page after matching the scan and selecting the original file.', '扫描结果一致并选择原文件后，可复核保存的证据页。')}</p><button disabled={verifyEvidenceAction.busy || !verifiedSource || !originsMatch || referenceResult !== true} onClick={() => void verifyLoadedEvidence()}>{t('Verify evidence page', '复核证据页')}</button><Status action={verifyEvidenceAction} t={t} cancellable={false}/>{evidenceVerification?.signature === qualitySignature && <p role="status">{evidenceVerification.matched ? t('Evidence page rows and source locations match.', '证据页记录与来源位置核对一致。') : t('Evidence page differs or is invalid.', '证据页不一致或格式无效。')}</p>}</>}
        </div></div>}
        <p className="tool-caption">{t(`Dataset revision ${dataset.revision}.`, `数据集版本 ${dataset.revision}。`)}
          {result.rule_set && <> {result.rule_set.name} · v{result.rule_set.version}</>}
          {result.source?.is_import_snapshot && result.source.import_source && <> · {result.source.import_source.name}</>}
        </p><QualitySummary result={result} t={t} />
      </Section>
      <Section title={t('Detected issues', '检测到的问题')} actions={<>
        <button disabled={action.busy || !issueId} onClick={() => void inspectIssue()}>{t('Show offending rows', '查看问题行')}</button>
        <button disabled={action.busy || !issueId} onClick={() => void exportIssue()}><Download size={14} />JSONL</button>
      </>}>
        {result.issues.length > 0 ? <div className="tool-form">
          <Field label={t('Issue type · field · count', '问题类型 · 字段 · 数量')}><Select value={issueId} onChange={value => { setIssueId(value); setEvidence(undefined); setIssueOffset(0) }} options={result.issues.map(issue => [String(issue.id), `${qualityIssueType(issue.type, t)} · ${issue.column ?? t('whole row', '整行')} · ${issue.count}`])} /></Field>
          {result.issues.find(issue => String(issue.id) === issueId) && <p className="tool-caption">{qualityIssueMessage(result.issues.find(issue => String(issue.id) === issueId)!, t)}</p>}
        </div> : <p className="tool-caption">{t('No data issues were detected.', '未发现数据问题。')}</p>}
        {evidence && <>
          {verifiedSource && originsMatch && <div><p className="tool-caption">{t('Locate these evidence rows in the verified original CSV, TSV or Excel file. The file is checked again and parsed using the recorded settings.', '可在已核验的原始 CSV、TSV 或 Excel 中定位本页异常记录；系统会再次核验文件并按记录的设置解析。')}</p>
            <button disabled={locationAction.busy} onClick={() => void locateOriginalRows()}>{t('Locate original rows', '定位原文件行')}</button><Status action={locationAction} t={t} cancellable={false}/>
            {sourceLocations?.signature === qualitySignature && sourceLocations.issueId === issueId && sourceLocations.offset === issueOffset && <><p className="tool-caption">{t(`Verified locations for ${sourceLocations.locations.length} of ${evidence.rows.length} rows on this page.`, `本页 ${evidence.rows.length} 条记录中，已核验 ${sourceLocations.locations.length} 条来源位置。`)}</p><button onClick={exportLocatedEvidence}><Download size={14}/>{t('Download this page with locations', '下载本页及来源位置')}</button></>}
            {sourceLocations?.signature === qualitySignature && sourceLocations.issueId === issueId && sourceLocations.offset === issueOffset && (sourceLocations.locations.length ? <DataTable t={t} result={{columns: [t('Data row', '数据行'), t('Original location', '原文件位置')], rows: sourceLocations.locations.map(location => [location.row_number, location.worksheet_row !== undefined ? t(`${location.worksheet ?? 'Sheet'} · worksheet row ${location.worksheet_row}`, `${location.worksheet ?? '工作表'} · 工作表第 ${location.worksheet_row} 行`) : location.line_start === location.line_end ? t(`File line ${location.line_start}`, `文件第 ${location.line_start} 行`) : t(`File lines ${location.line_start}–${location.line_end}`, `文件第 ${location.line_start}–${location.line_end} 行`)])}}/> : <p role="status">{t('No source locations could be verified for this page.', '无法可靠定位本页记录的源文件位置。')}</p>)}
          </div>}
          <div className="tool-pick-head"><small>{t(`Rows ${evidence.total === 0 ? 0 : issueOffset + 1}–${Math.min(issueOffset + evidence.rows.length, evidence.total)} of ${evidence.total}`, `第 ${evidence.total === 0 ? 0 : issueOffset + 1}–${Math.min(issueOffset + evidence.rows.length, evidence.total)} 行，共 ${evidence.total} 行`)}</small>
            <div><button disabled={action.busy || issueOffset === 0} onClick={() => void inspectIssue(Math.max(0, issueOffset - 100))}>{t('Previous', '上一页')}</button><button disabled={action.busy || issueOffset + evidence.rows.length >= evidence.total} onClick={() => void inspectIssue(issueOffset + 100)}>{t('Next', '下一页')}</button></div>
          </div>
          <DataTable t={t} result={{ columns: evidence.columns, rows: evidence.rows }} onRow={onOpenRow ? row => { if (Array.isArray(row) && typeof row[0] === 'number') onOpenRow(row[0] - 1, result.issues.find(issue => String(issue.id) === issueId)?.column ?? null, dataset.revision) } : undefined} />
        </>}
      </Section>
      <Section title={t('Field quality', '字段质量')}><ObjectTable value={result.fields} t={t} /></Section>
    </>}
  </>
}

function ProfileTable({ profile, t }: { profile: ProfileData & Partial<ProfileScope>; t: Msg }) {
  const labels: Record<string, string> = {
    name: t('Field', '字段'), dtype: t('Type', '类型'), nulls: t('Nulls', '空值'), unique: t('Unique', '唯一值'), finite_count: t('Finite samples', '有限样本数'),
    min: t('Minimum', '最小值'), max: t('Maximum', '最大值'), mean: t('Mean', '平均值'), median: t('Median', '中位数'),
    std: t('Std. deviation', '标准差'), p25: 'P25', p75: 'P75',
  }
  const fields = profile.fields || []
  const columns = Object.keys(labels)
  const rows = profile.rows?.toLocaleString() ?? '0'
  const shown = fields.length.toLocaleString()
  const total = profile.total_columns?.toLocaleString()
  return <>
    <p className="tool-caption">{profile.revision !== undefined && total !== undefined
      ? t(`Revision ${profile.revision} · ${rows} records · ${shown} of ${total} fields`, `版本 ${profile.revision} · ${rows} 条记录 · ${total} 个字段中显示 ${shown} 个`)
      : t(`${rows} records · ${shown} fields`, `${rows} 条记录 · ${shown} 个字段`)}</p>
    <p className="tool-caption">{t('Numeric statistics exclude null, NaN and infinite values. P25 and P75 use linear interpolation. Sample standard deviation needs at least two finite values. Unique counts exclude null and count NaN as one distinct value.', '数值统计排除空值、NaN 和无穷大。P25 和 P75 采用线性插值。样本标准差至少需要两个有限值。唯一值计数排除空值，并将 NaN 计为一个不同值。')}</p>
    <DataTable t={t} result={{ columns: columns.map(name => labels[name]), rows: fields.map(field => columns.map(name => field[name as keyof ProfileField])) }} />
  </>
}

function ProfilePage({ dataset, fields, t }: { dataset: ToolDataset; fields: string[]; t: Msg }) {
  const [profile, setProfile] = useState<ProfilePageData>()
  const [started, setStarted] = useState(false)
  const action = useAction()
  async function load() {
    setStarted(true)
    const response = await action.run(signal => api<ProfilePageData>(toolPath(dataset, 'profile'), signal, {revision: dataset.revision, fields}))
    if (response) setProfile(response)
  }
  useEffect(() => {
    // Wait briefly for field-search input to settle before reading a new projection.
    const pending = window.setTimeout(() => void load(), 160)
    return () => window.clearTimeout(pending)
  }, [])
  return <>
    <Status action={action} t={t} />
    {started && !profile && !action.busy && <button onClick={() => void load()}>{action.error ? t('Retry', '重试') : t('Load statistics', '加载统计')}</button>}
    {profile && <>
      <div className="tool-pick-head"><button onClick={() => saveJSON(profile, `${dataset.alias}-profile${fields.length === profile.total_columns ? '' : '-fields'}.json`)}><Download size={14} />
        {fields.length === profile.total_columns ? t('Download JSON', '下载 JSON') : t('Current fields JSON', '当前字段 JSON')}
      </button></div>
      <ProfileTable profile={profile} t={t} />
    </>}
  </>
}

function ProfileAnalysis({ dataset, t }: { dataset: ToolDataset; t: Msg }) {
  const full = useAction()
  async function exportFull() {
    const response = await full.run(signal => api<ProfileData>(`${toolPath(dataset, 'profile')}?revision=${dataset.revision}`, signal))
    if (response) saveJSON({...response, revision: dataset.revision}, `${dataset.alias}-profile.json`)
  }
  return <Section title={t('Descriptive statistics', '描述性统计')} actions={dataset.columns.length > FIELD_PAGE_SIZE &&
    <button disabled={full.busy} onClick={() => void exportFull()}><Download size={14} />{t('All fields JSON', '全部字段 JSON')}</button>}>
    <Status action={full} t={t} />
    {dataset.columns.length ? <FieldPages columns={dataset.columns} t={t} label={t('Find fields to profile', '查找统计字段')}>{shown => {
      const fields = shown.map(column => column.name)
      return <ProfilePage key={JSON.stringify([dataset.revision, fields])} dataset={dataset} fields={fields} t={t} />
    }}</FieldPages> : <p className="tool-caption">{t('This dataset has no fields to profile.', '此数据集没有可统计的字段。')}</p>}
  </Section>
}

const aggregates = (t: Msg): Option[] => [
  ['count', t('Count', '计数')], ['sum', t('Sum', '求和')], ['mean', t('Mean', '平均值')],
  ['median', t('Median', '中位数')], ['min', t('Minimum', '最小值')], ['max', t('Maximum', '最大值')],
]

function correlationCaption(t: Msg) {
  return t('Pearson correlation uses rows where both fields have finite values. A coefficient is unavailable with fewer than two paired values, constant values within a pair, or a non-finite result.', '皮尔逊相关系数使用两个字段均为有限数值的记录。配对样本不足两条、配对内任一字段为常量或计算结果非有限时，系数显示为空值。')
}

type AnalysisFilter = { field: string; operator: string; value: string }
const emptyAnalysisFilter: AnalysisFilter = { field: '', operator: 'equals', value: '' }

function AnalysisFilterFields({ filter, options, t, onChange }: { filter: AnalysisFilter; options: Option[]; t: Msg; onChange: (value: AnalysisFilter) => void }) {
  return <details className="tool-details"><summary>{t('Filter source rows', '筛选源记录')}</summary>
    <div className="tool-form">
      <Field label={t('Field', '字段')}><Select value={filter.field} onChange={field => onChange({ ...filter, field })} options={options} placeholder={t('All rows', '全部记录')} /></Field>
      {filter.field && <>
        <Field label={t('Condition', '条件')}><Select value={filter.operator} onChange={operator => onChange({ ...filter, operator })} options={[[ 'equals', t('Equals', '等于')], ['contains', t('Contains', '包含')], ['gt', t('Greater than', '大于')], ['lt', t('Less than', '小于')], ['not_null', t('Is present', '有值')]]} /></Field>
        {filter.operator !== 'not_null' && <Field label={t('Value', '值')}><input maxLength={256} value={filter.value} onChange={e => onChange({ ...filter, value: e.target.value })} /></Field>}
      </>}
    </div>
  </details>
}

function Analysis({ dataset, t, onNotice }: Context) {
  const [mode, setMode] = useState('profile')
  const [x, setX] = useState(dataset.columns[0]?.name || '')
  const [y, setY] = useState(dataset.columns[1]?.name || '')
  const [value, setValue] = useState('')
  const [aggregate, setAggregate] = useState('count')
  const [limit, setLimit] = useState('100')
  const [correlationX, setCorrelationX] = useState('')
  const [correlationY, setCorrelationY] = useState('')
  const [filter, setFilter] = useState(emptyAnalysisFilter)
  const [offset, setOffset] = useState(0)
  const [result, setResult] = useState<Results>()
  const [exportContext, setExportContext] = useState<{signature: string; value: unknown}>()
  const action = useAction()
  const reportExport = useReportExport(action, t, onNotice)
  const modes: Option[] = [
    ['profile', t('Descriptive statistics', '描述性统计')], ['frequency', t('Frequency', '频率分布')], ['group', t('Grouped aggregation', '分组聚合')],
    ['cross', t('Cross-tabulation', '交叉统计')], ['correlation', t('Correlation', '相关性')], ['pivot', t('Pivot table', '数据透视表')],
  ]
  const options = fieldOptions(dataset)
  const numericOptions: Option[] = dataset.columns.filter(column => numericType(column.dtype)).map(({ name }) => [name, name])

  function analysisOptions(nextOffset = 0) {
    const fields = mode === 'correlation'
      ? (correlationX && correlationY ? { x: correlationX, y: correlationY } : {})
      : { x, ...(['group', 'cross', 'pivot'].includes(mode) && y ? { y } : {}) }
    return { revision: dataset.revision, mode, ...fields, aggregate, limit: Number(limit) || 100, offset: nextOffset, ...(value && mode === 'pivot' ? { value } : {}), ...(filter.field ? { filter } : {}) }
  }
  const analysisSignature = JSON.stringify([dataset.id, analysisOptions()])
  const analysisSignatureRef = useRef(analysisSignature)
  analysisSignatureRef.current = analysisSignature

  async function analyze(nextOffset = 0) {
    const requestedSignature = analysisSignature
    setResult(undefined)
    const response = await action.run(signal => api<Results>(toolPath(dataset, 'analysis'), signal, {
      ...analysisOptions(nextOffset),
    }))
    if (response && analysisSignatureRef.current === requestedSignature) { setResult(response); setOffset(nextOffset) }
  }

  useEffect(() => {
    setResult(undefined)
    setOffset(0)
  }, [dataset.id, dataset.revision])

  return <>
    <Section title={t('Analysis settings', '分析设置')} actions={mode !== 'profile' && <button className="primary" disabled={action.busy || (mode === 'correlation' && (!numericOptions.length || Boolean(correlationX && !correlationY)))} onClick={() => void analyze(0)}><Play size={14} />{t('Run analysis', '运行分析')}</button>}>
      <div className="tool-form">
        <Field label={t('Analysis', '分析方式')}><Select options={modes} value={mode} onChange={next => { setMode(next); setResult(undefined); setOffset(0) }} /></Field>
        {mode !== 'profile' && mode !== 'correlation' && <Field label={t('Field', '字段')}><Select options={options} value={x} onChange={next => { setX(next); setResult(undefined); setOffset(0) }} /></Field>}
        {mode === 'correlation' && numericOptions.length >= 2 && <>
          <Field label={t('First numeric field', '第一个数值字段')}><Select options={numericOptions} value={correlationX} placeholder={t('All numeric fields', '全部数值字段')} onChange={next => { setCorrelationX(next); if (!next || next === correlationY) setCorrelationY(''); setResult(undefined); setOffset(0) }} /></Field>
          {correlationX && <Field label={t('Second numeric field', '第二个数值字段')}><Select options={numericOptions.filter(([name]) => name !== correlationX)} value={correlationY} placeholder={t('Choose a field', '选择字段')} onChange={next => { setCorrelationY(next); setResult(undefined); setOffset(0) }} /></Field>}
        </>}
        {['group', 'cross', 'pivot'].includes(mode) && <Field label={mode === 'group' ? t('Value field', '值字段') : t('Column field', '列字段')}><Select options={options} value={y} onChange={next => { setY(next); setResult(undefined); setOffset(0) }} /></Field>}
        {mode === 'pivot' && <Field label={t('Value field', '值字段')}><Select options={options} value={value} onChange={next => { setValue(next); setResult(undefined); setOffset(0) }} placeholder={t('Count rows', '统计行数')} /></Field>}
        {['group', 'pivot'].includes(mode) && <Field label={t('Aggregation', '聚合方式')}><Select options={aggregates(t)} value={aggregate} onChange={next => { setAggregate(next); setResult(undefined); setOffset(0) }} /></Field>}
        {mode !== 'profile' && <Field label={t('Result limit', '结果上限')}><input type="number" min={1} max={9999} value={limit} onChange={e => { setLimit(e.target.value); setResult(undefined); setOffset(0) }} /></Field>}
      </div>
      {mode === 'correlation' && !numericOptions.length && <p className="tool-caption">{t('Correlation requires at least one numeric field.', '相关性分析至少需要一个数值字段。')}</p>}
      {mode !== 'profile' && <AnalysisFilterFields filter={filter} options={options} t={t} onChange={next => { setFilter(next); setResult(undefined); setOffset(0) }} />}
      <Status action={action} t={t} cancellable={reportExport.cancellable} onCancel={reportExport.cancel} />
      <ReportPreparation progress={reportExport.progress} t={t} />
    </Section>
    {mode === 'profile' && <ProfileAnalysis dataset={dataset} t={t} />}
    {mode !== 'profile' && result && <Section title={modes.find(([id]) => id === mode)?.[1] || t('Analysis results', '分析结果')} actions={<>
      <button onClick={() => saveJSON({...result, analysis_context: {dataset: {id: dataset.id, name: dataset.name, revision: dataset.revision}, settings: analysisOptions(offset), extent: 'current_page'}}, `${dataset.alias}-${mode}.json`)}><Download size={14} />{t('Current page JSON', '当前页 JSON')}</button>
      {['frequency', 'group', 'cross', 'pivot'].includes(mode) && <button disabled={action.busy} onClick={() => { const signature = analysisSignature; setExportContext(undefined); void reportExport.run(toolPath(dataset, 'analysis/export'), {...analysisOptions(), include_context: true}, value => setExportContext({signature, value})) }}><Download size={14} />{t('Full result JSONL', '完整结果 JSONL')}</button>}
      {exportContext?.signature === analysisSignature && <button onClick={() => saveJSON(exportContext.value, `${dataset.alias}-${mode}-export-context.json`)}>{t('Save export context', '保存导出说明')}</button>}
    </>}>
      <DataTable result={result} t={t} />
      {mode === 'correlation' && <>
        <p className="tool-caption">{correlationCaption(t)}</p>
        {result.sample_counts && <details className="tool-details"><summary>{t('Pairwise sample counts', '各字段对的样本数')}</summary><DataTable result={{columns: result.columns, rows: result.sample_counts}} t={t}/></details>}
      </>}
      {result.fields_truncated && <p className="tool-caption">{t(`Correlation is limited to the first ${result.field_limit} of ${result.field_total} numeric fields.`, `相关性矩阵仅计算前 ${result.field_limit} 个数值字段，共检测到 ${result.field_total} 个。`)}</p>}
      {mode === 'pivot' && result.category_total !== undefined && <p className="tool-caption">{t(`Pivot columns use the ${Math.min(result.category_total, result.category_limit || 100)} most frequent of ${result.category_total} categories; ties follow source order. ${result.category_omitted_rows ?? 0} matching source rows in other categories are omitted, as are row groups with no selected category.`, `透视列使用 ${result.category_total} 个类别中出现次数最多的 ${Math.min(result.category_total, result.category_limit || 100)} 个；次数相同时按源数据顺序排列。其他类别中的 ${result.category_omitted_rows ?? 0} 条匹配源记录及不含选中类别的行组被省略。`)}</p>}
      {exportContext?.signature === analysisSignature && <p className="tool-caption">{t('Save the export context beside the JSONL to retain its filter, scope and SHA-256. It may contain filter values.', '可将导出说明与 JSONL 一起保存，以保留筛选条件、范围和 SHA-256。说明中可能包含筛选值。')}</p>}
      {result.total !== undefined && result.total > (result.limit ?? 100) && <div className="tool-pick-head"><small>{t(`Page ${Math.floor(offset / (Number(limit) || 100)) + 1}`, `第 ${Math.floor(offset / (Number(limit) || 100)) + 1} 页`)}</small><div>
        <button disabled={action.busy || offset === 0} onClick={() => void analyze(Math.max(0, offset - (Number(limit) || 100)))}>{t('Previous', '上一页')}</button>
        <button disabled={action.busy || !result.truncated} onClick={() => void analyze(offset + (Number(limit) || 100))}>{t('Next', '下一页')}</button>
      </div></div>}
    </Section>}
  </>
}

const outputFormats: Option[] = [['csv', 'CSV'], ['xlsx', 'Excel (.xlsx)'], ['json', 'JSON'], ['jsonl', 'JSON Lines'], ['parquet', 'Parquet'], ['tsv', 'TSV']]
type ConversionPreview = { warnings?: string[]; preview?: Results; output_previews?: {name: string; preview: Results}[]; oversized_samples?: string[]; preview_scope?: string; input_versions?: {id: string; revision: number}[]; preview_token?: string; rows?: number; columns?: number; files?: {name: string; rows: number; columns: number}[]; archive?: boolean }
type ConversionManifest = {
  schema_version: 1; engine_version: string; settings: Record<string, unknown>
  input_versions: {id: string; name: string; revision: number}[]
  files: {name: string; rows: number; columns: number; bytes: number; sha256: string}[]
}
export type ConversionReceipt = {filename: string; bytes: number; manifest: ConversionManifest}

function ConversionReadback({result, t}: {result: Results; t: Msg}) {
  const columns = useMemo(() => result.columns.map(column => typeof column === 'string'
    ? {name: column, dtype: ''} : {name: column.name, dtype: column.dtype || ''}), [result.columns])
  const positions = useMemo(() => new Map(columns.map((column, index) => [column.name, index])), [columns])
  return <FieldPages columns={columns} t={t} label={t('Find preview fields', '查找预览字段')}>{shown => {
    const indices = shown.map(column => positions.get(column.name)!)
    const rows = result.rows.map(row => Array.isArray(row) ? indices.map(index => row[index]) : row)
    return <DataTable t={t} result={{...result, columns: shown, rows}}/>
  }}</FieldPages>
}

function Convert({ dataset, datasets, t }: Context) {
  const [ids, setIds] = useState([dataset.id])
  const [format, setFormat] = useState('csv')
  const [encoding, setEncoding] = useState('utf-8')
  const [delimiter, setDelimiter] = useState('')
  const [splitRows, setSplitRows] = useState('')
  const [fields, setFields] = useState<string[]>([])
  const [fieldMappings, setFieldMappings] = useState<Record<string, Record<string, string>>>({})
  const [merge, setMerge] = useState(false)
  const [allowLossy, setAllowLossy] = useState(false)
  const [formulaSafe, setFormulaSafe] = useState(false)
  const [warnings, setWarnings] = useState<string[]>([])
  const [outputPreviews, setOutputPreviews] = useState<NonNullable<ConversionPreview['output_previews']>>([])
  const [oversizedSamples, setOversizedSamples] = useState<string[]>([])
  const [previewInputVersions, setPreviewInputVersions] = useState<NonNullable<ConversionPreview['input_versions']>>([])
  const [conversionToken, setConversionToken] = useState<string>()
  const [previewSignature, setPreviewSignature] = useState('')
  const [manifest, setManifest] = useState<NonNullable<ConversionPreview['files']>>([])
  const [archive, setArchive] = useState(false)
  const [checked, setChecked] = useState(false)
  const [exported, setExported] = useState<ConversionReceipt>()
  const [conversionProgress, setConversionProgress] = useState<{phase: string; completed: number; total: number; confirmed?: boolean}>()
  const [cancelling, setCancelling] = useState(false)
  const [cancelNotice, setCancelNotice] = useState('')
  const conversionId = useRef<string | undefined>(undefined)
  const cancelRequested = useRef(false)
  const action = useAction()
  const single = ids.length === 1 ? datasets.find(item => item.id === ids[0]) : undefined
  const textOutput = format === 'csv' || format === 'tsv'
  const selectedDatasets = useMemo(() => {
    const byId = new Map(datasets.map(item => [item.id, item]))
    return ids.flatMap(id => { const item = byId.get(id); return item ? [item] : [] })
  }, [datasets, ids])
  const mappings = useMemo(() => Object.fromEntries(selectedDatasets.flatMap(item => {
    const sourceNames = new Set(item.columns.map(column => column.name))
    const pairs = Object.entries(fieldMappings[item.id] || {}).filter(([source, target]) => sourceNames.has(source) && target.trim() && target !== source)
    return pairs.length ? [[item.id, Object.fromEntries(pairs)] as const] : []
  })), [fieldMappings, selectedDatasets])
  const conversionSignature = JSON.stringify([
    ids, ids.map(id => datasets.find(item => item.id === id)?.revision), format, encoding, delimiter,
    splitRows, fields, merge, formulaSafe, mappings,
  ])
  const conversionSignatureRef = useRef(conversionSignature)
  conversionSignatureRef.current = conversionSignature
  const outputColumns = useMemo(() => {
    const schemas = selectedDatasets.map(item => {
      const mapping = mappings[item.id] || {}
      return new Map(item.columns.map(column => {
        const name = Object.hasOwn(mapping, column.name) ? mapping[column.name] : column.name
        return [name, { ...column, name }]
      }))
    })
    if (!merge) return [...(schemas[0]?.values() ?? [])].filter(column => schemas.every(schema => schema.has(column.name)))
    const union = new Map<string, ToolDataset['columns'][number]>()
    for (const schema of schemas) {
      for (const [name, column] of schema) {
        if (!union.has(name)) union.set(name, column)
      }
    }
    return [...union.values()]
  }, [mappings, merge, selectedDatasets])
  const outputNames = useMemo(() => new Set(outputColumns.map(column => column.name)), [outputColumns])
  const unavailableFields = fields.filter(field => !outputNames.has(field))

  function resetPreview() {
    setExported(undefined)
    setChecked(false)
    setWarnings([])
    setOutputPreviews([])
    setOversizedSamples([])
    setPreviewInputVersions([])
    setConversionToken(undefined)
    setPreviewSignature('')
    setManifest([])
    setArchive(false)
    setAllowLossy(false)
  }

  useEffect(() => {
    if (previewSignature && previewSignature !== conversionSignature) resetPreview()
  }, [conversionSignature])

  async function inspect(signal: AbortSignal) {
    const requestedSignature = conversionSignature
    const response = await api<ConversionPreview>('/convert/preview', signal, {
      ids, input_versions: ids.map(id => { const item = datasets.find(candidate => candidate.id === id); return { id, revision: item?.revision ?? -1 } }),
      format, merge, ...(fields.length ? { fields } : {}),
      ...(Object.keys(mappings).length ? { field_mappings: mappings } : {}),
      ...(textOutput ? { encoding, ...(delimiter ? { delimiter } : {}) } : {}),
      ...(textOutput && formulaSafe ? { formula_safe: true } : {}),
      ...(splitRows ? { split_rows: Number(splitRows) } : {}),
    })
    if (conversionSignatureRef.current !== requestedSignature) {
      throw new Error(t('Conversion settings changed while the preview was running. Preview again.', '预览期间转换设置发生变化，请重新预览。'))
    }
    const discovered = response.warnings || []
    setWarnings(discovered)
    setOutputPreviews(response.output_previews || [])
    setOversizedSamples(response.oversized_samples || [])
    setPreviewInputVersions(response.input_versions || [])
    setConversionToken(response.preview_token)
    setPreviewSignature(requestedSignature)
    setManifest(response.files || [])
    setArchive(response.archive === true)
    setChecked(true)
    return { warnings: discovered, input_versions: response.input_versions || [], preview_token: response.preview_token, archive: response.archive === true }
  }

  async function exportData() {
    setExported(undefined)
    setCancelNotice('')
    await action.run(async signal => {
      const inspection = checked && previewSignature === conversionSignature
        ? { warnings, input_versions: previewInputVersions, preview_token: conversionToken, archive }
        : await inspect(signal)
      if (!inspection || (inspection.warnings.length > 0 && !allowLossy)) return
      const operationId = crypto.randomUUID().replaceAll('-', '')
      const options = {
        ids, merge, format, operation_id: operationId, allow_lossy: allowLossy, input_versions: inspection.input_versions, preview_token: inspection.preview_token,
        ...(Object.keys(mappings).length ? { field_mappings: mappings } : {}),
        ...(single ? { revision: inspection.input_versions.find(item => item.id === single.id)?.revision } : {}),
        ...(fields.length ? { fields } : {}),
        ...(textOutput ? { encoding, ...(delimiter ? { delimiter } : {}) } : {}),
        ...(textOutput && formulaSafe ? { formula_safe: true } : {}),
        ...(splitRows ? { split_rows: Number(splitRows) } : {}),
      }
      let polling = true
      let pollBusy = false
      conversionId.current = operationId
      cancelRequested.current = false
      setConversionProgress({phase: 'loading', completed: 0, total: 0})
      const timer = window.setInterval(() => {
        if (pollBusy) return
        pollBusy = true
        void fetch(`/api/convert/${operationId}/progress`, {signal}).then(response => response.ok ? response.json() : null)
          .then(progress => { if (polling && progress) setConversionProgress({...progress, confirmed: true}) }).catch(() => {}).finally(() => { pollBusy = false })
      }, 500)
      try {
        const receipt = await api<ConversionReceipt & {download_token: string}>(
          '/convert', signal, {...options, delivery: 'download'},
        )
        if (startPreparedDownload(receipt, '/convert/downloads', signal)) {
          setExported({filename: receipt.filename, bytes: receipt.bytes, manifest: receipt.manifest})
        }
      } catch (error) {
        if (cancelRequested.current && error instanceof Error && error.message === localizeError('Conversion cancelled.')) {
          setCancelNotice(t('Conversion stopped.', '转换已停止。'))
        } else throw error
      } finally {
        polling = false
        window.clearInterval(timer)
        conversionId.current = undefined
        cancelRequested.current = false
        setCancelling(false)
        setConversionProgress(undefined)
      }
    })
  }

  async function cancelConversion() {
    const id = conversionId.current
    if (!id) { action.cancel(); return }
    if (cancelRequested.current) return
    cancelRequested.current = true
    setCancelling(true)
    try {
      const response = await fetch(`/api/convert/${id}/cancel`, {method: 'POST'})
      if (!response.ok && conversionId.current === id) {
        cancelRequested.current = false
        setCancelling(false)
        setCancelNotice(t('Cancellation could not be confirmed; the export may have finished. Check its result.', '无法确认取消，导出可能已结束，请检查结果。'))
      }
    } catch {
      if (conversionId.current === id) {
        cancelRequested.current = false
        setCancelling(false)
        setCancelNotice(t('Cancellation request failed; the export may still be running.', '取消请求失败，导出可能仍在运行。'))
      }
    }
  }

  const previewUnavailable = action.busy || !ids.length || unavailableFields.length > 0
  const exportUnavailable = previewUnavailable || (warnings.length > 0 && !allowLossy)
  return <>
    <Section title={t('Conversion settings', '转换设置')} actions={<>
      <button aria-disabled={previewUnavailable} onClick={() => {if (!previewUnavailable) action.run(inspect)}}>{t('Preview conversion', '预览转换')}</button>
      <button className="primary" aria-disabled={exportUnavailable} onClick={() => {if (!exportUnavailable) exportData()}}><Download size={15} />{t('Export files', '导出文件')}</button>
    </>}>
      <div className="tool-field"><span>{t('Source datasets', '源数据集')}</span>
        <div className="tool-pick">{datasets.map(item => <label key={item.id}><input type="checkbox" checked={ids.includes(item.id)} onChange={e => { setIds(e.target.checked ? [...ids, item.id] : ids.filter(id => id !== item.id)); resetPreview() }} /><span>{item.name}</span></label>)}</div>
      </div>
      <div className="tool-form">
        <Field label={t('Output format', '输出格式')}><Select options={outputFormats} value={format} onChange={next => { setFormat(next); resetPreview() }} /></Field>
        {textOutput && <>
          <Field label={t('Encoding', '编码')}><Select options={[['utf-8', 'UTF-8'], ['utf-8-sig', 'UTF-8 BOM'], ['gb18030', 'GB18030'], ['utf-16', 'UTF-16'], ['latin-1', 'ISO-8859-1']]} value={encoding} onChange={next => { setEncoding(next); resetPreview() }} /></Field>
          <Field label={t('Delimiter (optional)', '分隔符（可选）')}><input maxLength={1} value={delimiter} onChange={e => { setDelimiter(e.target.value); resetPreview() }} placeholder={format === 'tsv' ? t('Tab', '制表符') : ','} /></Field>
          <label className="tool-checkbox"><input type="checkbox" checked={formulaSafe} onChange={e => { setFormulaSafe(e.target.checked); resetPreview() }} />{t('Protect text cells that spreadsheet apps may treat as formulas', '保护可能被表格软件当作公式执行的文本')}</label>
        </>}
        <Field label={t('Rows per file (optional)', '每个文件的行数（可选）')}><input type="number" min={1} value={splitRows} onChange={e => { setSplitRows(e.target.value); resetPreview() }} placeholder={t('Single file', '单个文件')} /></Field>
      </div>
      {ids.length > 1 && <label className="tool-checkbox"><input type="checkbox" checked={merge} onChange={e => { setMerge(e.target.checked); resetPreview() }} />{t('Merge selected datasets by field name', '按字段名称合并所选数据集')}</label>}
      <details className="tool-details"><summary>{t('Map output field names', '映射输出字段名')}</summary>
        <p className="tool-caption">{t('Leave blank to keep the original name. To align fields for merging, give them the same output name.', '留空表示保留原字段名。合并时可将不同来源的字段映射为相同的输出名称。')}</p>
        {selectedDatasets.map(item => {
          const draft = fieldMappings[item.id] || {}
          return <section key={item.id} className="tool-field-mapping" aria-label={item.name}><h4>{item.name}</h4>
            <FieldPages columns={item.columns} t={t} label={t('Find source fields', '查找源字段')}>{shown => <div className="tool-form">
              {shown.map(column => <Field key={column.name} label={column.name}><input value={Object.hasOwn(draft, column.name) ? draft[column.name] : ''}
                onChange={event => { const target = event.target.value; setFieldMappings(previous => ({ ...previous, [item.id]: { ...previous[item.id], [column.name]: target } })); resetPreview() }} placeholder={column.name} /></Field>)}
            </div>}</FieldPages>
          </section>
        })}
      </details>
      {unavailableFields.length > 0 && <p className="tool-error" role="status">{t(
        'Review Export fields. Some of the selected fields are unavailable with these settings.',
        `当前设置下有 ${unavailableFields.length} 个已选字段不可用，请先调整导出字段。`,
      )}</p>}
      <details className="tool-details"><summary>{t('Export fields · blank uses all fields', '导出字段（留空使用全部字段）')}</summary>
        <ColumnPicker columns={outputColumns} value={fields} onChange={value => { setFields(value); resetPreview() }} t={t} />
        {unavailableFields.length > 0 && unavailableFields.length < fields.length && <button type="button" onClick={() => {
          setFields(current => current.filter(field => outputNames.has(field))); resetPreview()
        }}>{t('Keep available selections', '保留可用的选择')}</button>}
      </details>
      <Status action={action} t={t} cancellable={!conversionProgress || (conversionProgress.confirmed && !cancelling)} onCancel={() => void cancelConversion()} />
      {conversionProgress && <p className="tool-caption" role="status">{cancelling || conversionProgress.phase === 'cancelling' ? t('Cancelling after the current operation finishes…', '正在取消，将在当前操作结束后停止…') : conversionProgress.phase === 'loading' ? t('Reading source datasets…', '正在读取源数据集…') : conversionProgress.phase === 'merging' ? t('Merging datasets…', '正在合并数据集…') : conversionProgress.phase === 'packing' ? t(`Packaging files: ${conversionProgress.completed} / ${conversionProgress.total}`, `正在打包文件：${conversionProgress.completed} / ${conversionProgress.total}`) : t(`Writing files: ${conversionProgress.completed} / ${conversionProgress.total}`, `正在写入文件：${conversionProgress.completed} / ${conversionProgress.total}`)}</p>}
      {action.busy && <p className="tool-caption">{t('During preparation, cancellation stops at a safe boundary. Use browser controls once the download begins.', '生成文件期间会在安全边界停止。开始下载后可在浏览器中取消。')}</p>}
      {cancelNotice && <p className="tool-caption" role="status">{cancelNotice}</p>}
      {exported && <p className="tool-caption" role="status">{t('The files were sent to your browser downloads.', '转换结果已交给浏览器下载。')}</p>}
    </Section>
    {checked && <Section title={t('Conversion preview', '转换预览')}>
      <div className="tool-pick-head">
        <small>{t(`${selectedDatasets.length} datasets · ${manifest.reduce((sum, file) => sum + file.rows, 0).toLocaleString()} output rows · ${manifest.length} files · ${format.toUpperCase()}${archive ? ' · ZIP' : ''}`, `${selectedDatasets.length} 个数据集 · ${manifest.reduce((sum, file) => sum + file.rows, 0).toLocaleString()} 条输出记录 · ${manifest.length} 个文件 · ${format.toUpperCase()}${archive ? ' · ZIP' : ''}`)}</small>
      </div>
      <p className="tool-caption">{t(`Read back ${outputPreviews.length} of ${manifest.length} planned files · ${outputPreviews.reduce((sum, item) => sum + item.preview.rows.length, 0)} sample rows.`,
        `计划 ${manifest.length} 个文件，已回读 ${outputPreviews.length} 个，共 ${outputPreviews.reduce((sum, item) => sum + item.preview.rows.length, 0)} 条样本。`)}</p>
      {manifest.length > 0 && <DataTable t={t} result={{columns: [t('Output file', '输出文件'), t('Rows', '行数'), t('Fields', '字段数')], rows: manifest.map(file => [file.name, file.rows, file.columns])}} />}
      {warnings.length ? <>
        <ul className="tool-warnings">{warnings.map((warning, index) => <li key={index}>{localizeError(warning)}</li>)}</ul>
        <label className="tool-checkbox"><input type="checkbox" checked={allowLossy} onChange={e => setAllowLossy(e.target.checked)} />{t('Accept possible information loss', '接受可能的信息丢失')}</label>
      </> : <p className="tool-caption">{t('No structural conversion warnings.', '未检测到结构转换警告。')}</p>}
      {oversizedSamples.length > 0 && <p className="tool-caption" role="status">
        {t('These read-back samples exceed the preview size limit. You can still export the files within the export limit.', '这些文件的回读样例超过预览上限，仍可在导出限额内生成文件。')}{' '}{oversizedSamples.join(' · ')}
      </p>}
      {outputPreviews.length > 0 && <>
        <p className="tool-caption">{t('Read-back preview: the first five rows of each of the first five planned files, using the selected output format and settings.', '回读预览：按所选格式和设置生成临时文件，再展示计划文件中前五个文件各自的前五行。')}</p>
        {textOutput && <p className="tool-caption">{t('CSV and TSV values are shown as text to preserve their output spelling.', 'CSV 和 TSV 预览按文本显示，以保留实际输出的字面值。')}</p>}
        {outputPreviews.map(item => <div key={item.name} className="tool-conversion-output-preview">
          <h4>{item.name}</h4>
          <ConversionReadback result={item.preview} t={t} />
        </div>)}
      </>}
    </Section>}
    {exported && <Section title={t('Conversion receipt', '转换回执')} actions={
      <button onClick={() => saveJSON(exported, `${exported.filename}.receipt.json`)}><Download size={14}/>{t('Download receipt JSON', '下载回执 JSON')}</button>
    }>
      <p className="tool-caption">{exported.filename} · {exported.bytes.toLocaleString()} B · {exported.manifest.input_versions.map(input => `${input.name} r${input.revision}`).join(' · ')}</p>
      <DataTable t={t} result={{columns: [t('Written file', '实际写出文件'), t('Rows', '行数'), t('Fields', '字段数'), t('Bytes', '字节数'), 'SHA-256'],
        rows: exported.manifest.files.map(file => [file.name, file.rows, file.columns, file.bytes, file.sha256])}}/>
    </Section>}
  </>
}

type NonFiniteMark = {path: (string | number)[]; value: 'NaN' | 'Infinity' | '-Infinity'}
function displayComparisonValue(value: unknown, marks: NonFiniteMark[] | undefined, path: (string | number)[] = []): unknown {
  if (!marks?.length) return value
  const direct = marks.find(mark => mark.path.length === path.length && mark.path.every((part, index) => part === path[index]))
  if (direct) return direct.value
  if (Array.isArray(value)) return value.map((item, index) => displayComparisonValue(item, marks, [...path, index]))
  if (value && typeof value === 'object') return Object.fromEntries(Object.entries(value).map(([key, item]) => [key, displayComparisonValue(item, marks, [...path, key])]))
  return value
}

type Comparison = {
  added: number; removed: number; modified: number
  numeric_tolerance: string
  changes_offset: number; changes_limit: number; changes_total: number
  schema: { added: string[]; removed: string[]; changed: { column: string; before: string; after: string }[] }
  input_schemas: Record<'old' | 'new', {name: string; dtype: string}[]>
  changes: { type: string; key: unknown; before?: unknown; after?: unknown; old_row: number | null; new_row: number | null; fields?: { column: string; old: unknown; new: unknown }[]; non_finite?: {before: NonFiniteMark[]; after: NonFiniteMark[]} }[]
  changes_truncated: boolean
  statistics: unknown
  scope: {filters: ComparisonFilter[]; old: ComparisonCounts; new: ComparisonCounts}
  input_versions: Record<'old' | 'new', {name: string; id: string; revision: number; snapshot_position?: number}>
}
type ComparisonFilter = {column: string; op: string; value?: string}
type FieldTolerance = {column: string; value: string; unit: string}
const validComparisonTolerance = (value: string) => value.length <= 256 && /^(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$/.test(value) && Number.isFinite(Number(value))
type ComparisonCounts = {source_rows: number; matched_rows: number}
const comparisonValuelessOperators = new Set(['null', 'not_null', 'empty', 'not_empty', 'whitespace'])

function comparisonOperators(t: Msg, dtype: string | undefined): Option[] {
  const common: Option[] = [['contains', t('Contains', '包含')], ['null', t('Is null', '是空值')], ['not_null', t('Is not null', '不是空值')]]
  if (dtype && /^(Struct|List|Array|Binary)/.test(dtype)) return common
  const comparisons: Option[] = [
    ['eq', t('Equals', '等于')], ['ne', t('Does not equal', '不等于')], ['gt', t('Greater than', '大于')],
    ['gte', t('At least', '大于或等于')], ['lt', t('Less than', '小于')], ['lte', t('At most', '小于或等于')],
  ]
  const text: Option[] = dtype === 'String' ? [
    ['empty', t('Is an empty string', '是空字符串')], ['not_empty', t('Is a nonempty string', '是非空字符串')],
    ['whitespace', t('Whitespace only', '仅含空白')],
  ] : []
  return [...comparisons, ...common, ...text]
}

function Compare({ dataset, datasets, t, onNotice, onOpenRow }: Context) {
  const [mode, setMode] = useState<'datasets' | 'history'>(datasets.length < 2 ? 'history' : 'datasets')
  const [history, setHistory] = useState<{revision: number; position: number; steps: {position: number; op: string; snapshot_available: boolean}[]}>()
  const [historyError, setHistoryError] = useState('')
  const [historyPosition, setHistoryPosition] = useState('')
  const [newHistoryPosition, setNewHistoryPosition] = useState('current')
  const [newHistorySchema, setNewHistorySchema] = useState<{revision: number; position: number; columns: ToolDataset['columns']}>()
  const [historySchema, setHistorySchema] = useState<{revision: number; position: number; columns: ToolDataset['columns']}>()
  const [oldId, setOldId] = useState(dataset.id)
  const [newId, setNewId] = useState(datasets.find(item => item.id !== dataset.id)?.id || '')
  const commonId = dataset.columns.find(column => /(^id$|_id$|^sku$)/i.test(column.name) && datasets.find(item => item.id !== dataset.id)?.columns.some(next => column.name === next.name))?.name
  const [keys, setKeys] = useState<string[]>(commonId ? [commonId] : [])
  const [numericTolerance, setNumericTolerance] = useState('0')
  const [numericToleranceUnit, setNumericToleranceUnit] = useState('')
  const [fieldTolerances, setFieldTolerances] = useState<FieldTolerance[]>([])
  const [changeType, setChangeType] = useState('')
  const [filters, setFilters] = useState<ComparisonFilter[]>([])
  const [result, setResult] = useState<Comparison>()
  const [keyIssue, setKeyIssue] = useState<{signature: string; issue: ComparisonKeyIssue}>()
  const [loadedSettings, setLoadedSettings] = useState(false)
  const [loadedSources, setLoadedSources] = useState<Comparison['input_versions'] | null>(null)
  const summaryFile = useRef<HTMLInputElement>(null)
  const comparisonFilterDetails = useRef<HTMLDetailsElement>(null)
  const [historyRow, setHistoryRow] = useState<{signature: string; position: number; row: number; offset: number}>()
  const [selectedChange, setSelectedChange] = useState<{signature: string; oldRow: number | null; newRow: number | null; column: string | null}>()
  const [historyRowData, setHistoryRowData] = useState<{field_total: number; field_offset: number; next_field_offset: number | null; fields: {name: string; value: unknown; clipping: string | null}[]}>()
  const [historyRowError, setHistoryRowError] = useState('')
  const [offset, setOffset] = useState(0)
  const [schemaOffset, setSchemaOffset] = useState(0)
  const action = useAction()
  const reportExport = useReportExport(action, t, onNotice)
  useEffect(() => {
    if (mode !== 'history') return
    const controller = new AbortController()
    setHistory(undefined); setHistoryError(''); setHistoryPosition(''); setNewHistoryPosition('current')
    void api<typeof history>('/datasets/' + encodeURIComponent(dataset.id) + '/history', controller.signal).then(value => {
      if (!controller.signal.aborted && value) {
        setHistory(value)
        const available = value.steps.filter(step => step.snapshot_available && step.position !== value.position)
        const nearest = available.filter(step => step.position < value.position).at(-1) ?? available[0]
        setHistoryPosition(nearest ? String(nearest.position) : '')
      }
    }).catch(error => { if (!controller.signal.aborted) setHistoryError(localizeError(error instanceof Error ? error.message : String(error))) })
    return () => controller.abort()
  }, [mode, dataset.id, dataset.revision])
  const historyStep = history?.revision === dataset.revision ? history.steps.find(step => String(step.position) === historyPosition && step.snapshot_available) : undefined
  useEffect(() => {
    setHistorySchema(undefined)
    if (mode !== 'history' || !historyStep) return
    const controller = new AbortController()
    setHistoryError('')
    void api<{revision: number; position: number; columns: ToolDataset['columns']}>('/datasets/' + encodeURIComponent(dataset.id) + '/history/' + historyStep.position + '/schema?revision=' + dataset.revision, controller.signal).then(value => {
      if (!controller.signal.aborted) setHistorySchema(value)
    }).catch(error => { if (!controller.signal.aborted) setHistoryError(localizeError(error instanceof Error ? error.message : String(error))) })
    return () => controller.abort()
  }, [mode, dataset.id, dataset.revision, historyStep?.position])
  const newHistoryStep = history?.revision === dataset.revision && newHistoryPosition !== 'current' ? history.steps.find(step => String(step.position) === newHistoryPosition && step.snapshot_available) : undefined
  useEffect(() => {
    setNewHistorySchema(undefined)
    if (mode !== 'history' || !newHistoryStep) return
    const controller = new AbortController()
    void api<{revision: number; position: number; columns: ToolDataset['columns']}>('/datasets/' + encodeURIComponent(dataset.id) + '/history/' + newHistoryStep.position + '/schema?revision=' + dataset.revision, controller.signal).then(value => {
      if (!controller.signal.aborted) setNewHistorySchema(value)
    }).catch(error => { if (!controller.signal.aborted) setHistoryError(localizeError(error instanceof Error ? error.message : String(error))) })
    return () => controller.abort()
  }, [mode, dataset.id, dataset.revision, newHistoryStep?.position])
  const choices: Option[] = datasets.map(item => [item.id, item.name])
  const savedColumns = historySchema?.revision === dataset.revision && historySchema.position === historyStep?.position ? historySchema.columns : undefined
  const oldData = mode === 'history' ? (savedColumns ? {...dataset, columns: savedColumns} : undefined) : datasets.find(item => item.id === oldId)
  const newSavedColumns = newHistorySchema?.revision === dataset.revision && newHistorySchema.position === newHistoryStep?.position ? newHistorySchema.columns : undefined
  const newData = mode === 'history' ? (newHistoryPosition === 'current' ? dataset : newSavedColumns ? {...dataset, columns: newSavedColumns} : undefined) : datasets.find(item => item.id === newId)
  const columns = useMemo(() => {
    const names = new Set(newData?.columns.map(column => column.name))
    return oldData?.columns.filter(column => names.has(column.name)) || []
  }, [newData?.columns, oldData?.columns])
  const columnNames = useMemo(() => new Set(columns.map(column => column.name)), [columns])
  const used = keys.filter(key => columnNames.has(key))
  const missingKeys = keys.filter(key => !columnNames.has(key))
  const filterColumns = useMemo(() => {
    const types = new Map(newData?.columns.map(column => [column.name, column.dtype]))
    return columns.filter(column => {
      const other = types.get(column.name)
      return other === column.dtype || (/^Decimal(?:\(|$)/i.test(column.dtype) && !!other && /^Decimal(?:\(|$)/i.test(other))
    })
  }, [columns, newData?.columns])
  const filterTypes = useMemo(() => new Map(filterColumns.map(column => [column.name, column.dtype])), [filterColumns])
  const filterChoices: Option[] = filterColumns.map(column => [column.name, column.name])
  const invalidFilters = filters.flatMap((filter, index) => {
    const reason = !filterTypes.has(filter.column) ? t('The field is missing or has incompatible types in the inputs.', '字段在输入中缺失或两边类型不兼容。')
      : !comparisonOperators(t, filterTypes.get(filter.column)).some(([op]) => op === filter.op) ? t('The condition is not supported for this field.', '该字段不支持此条件。')
      : !comparisonValuelessOperators.has(filter.op) && (filter.value === undefined || filter.value === '') ? t('Enter a value.', '请输入条件值。') : ''
    return reason ? [{index, column: filter.column, reason}] : []
  })
  const filtersReady = invalidFilters.length === 0
  const numericType = (dtype: string | undefined) => !!dtype && /^(?:U?Int|Float|Decimal)/i.test(dtype)
  const numericColumns = columns.filter(column => !used.includes(column.name) && numericType(column.dtype) && numericType(newData?.columns.find(item => item.name === column.name)?.dtype))
  const numericNames = new Set(numericColumns.map(column => column.name))
  const tolerancesReady = validComparisonTolerance(numericTolerance || '0') && numericToleranceUnit.length <= 64 && !/[\x00-\x1f\x7f]/.test(numericToleranceUnit) && fieldTolerances.length <= 100 &&
    fieldTolerances.every(item => numericNames.has(item.column) && validComparisonTolerance(item.value) && item.unit.length <= 64 && !/[\x00-\x1f\x7f]/.test(item.unit)) &&
    new Set(fieldTolerances.map(item => item.column)).size === fieldTolerances.length

  const comparisonInput = () => ({
    old_id: mode === 'history' ? dataset.id : oldId, new_id: mode === 'history' ? dataset.id : newId, old_revision: oldData?.revision, new_revision: newData?.revision,
    ...(mode === 'history' && historyStep ? {old_position: historyStep.position} : {}),
    ...(mode === 'history' && newHistoryStep ? {new_position: newHistoryStep.position} : {}),
    keys: used, numeric_tolerance: numericTolerance || '0', ...(changeType ? { change_type: changeType } : {}),
    ...(numericToleranceUnit.trim() ? {numeric_tolerance_unit: numericToleranceUnit} : {}),
    ...(fieldTolerances.length ? {column_tolerances: Object.fromEntries(fieldTolerances.map(item => [item.column, item.value]))} : {}),
    ...(fieldTolerances.some(item => item.unit.trim()) ? {column_tolerance_units: Object.fromEntries(fieldTolerances.filter(item => item.unit.trim()).map(item => [item.column, item.unit]))} : {}),
    ...(filters.length ? { filters: filters.map(({column, op, value}) =>
      comparisonValuelessOperators.has(op) ? { column, op } : { column, op, value }) } : {}),
  })
  const selectedSources = oldData && newData ? {
    old: {id: oldData.id, revision: oldData.revision, snapshot_position: mode === 'history' ? historyStep?.position : undefined},
    new: {id: newData.id, revision: newData.revision, snapshot_position: mode === 'history' ? (newHistoryStep?.position ?? history?.position) : undefined},
  } : undefined
  const sourcesMatch = loadedSources && selectedSources && (['old', 'new'] as const).every(side =>
    loadedSources[side].id === selectedSources[side].id && loadedSources[side].revision === selectedSources[side].revision &&
    loadedSources[side].snapshot_position === selectedSources[side].snapshot_position)
  const comparisonSignature = JSON.stringify(comparisonInput())
  const comparisonSignatureRef = useRef(comparisonSignature)
  comparisonSignatureRef.current = comparisonSignature
  const [comparedSignature, setComparedSignature] = useState('')

  useEffect(() => {
    setHistoryRowData(undefined); setHistoryRowError('')
    if (!historyRow || historyRow.signature !== comparisonSignature) return
    const controller = new AbortController()
    const query = new URLSearchParams({revision: String(dataset.revision), row: String(historyRow.row), field_offset: String(historyRow.offset)})
    void api<typeof historyRowData>('/datasets/' + encodeURIComponent(dataset.id) + '/history/' + historyRow.position + '/row?' + query, controller.signal).then(value => {
      if (!controller.signal.aborted) setHistoryRowData(value)
    }).catch(error => { if (!controller.signal.aborted) setHistoryRowError(localizeError(error instanceof Error ? error.message : String(error))) })
    return () => controller.abort()
  }, [historyRow, comparisonSignature, dataset.id, dataset.revision])

  async function loadComparisonSettings(file: File) {
    await action.run(async signal => {
      const invalid = () => new Error(t('Choose a valid DataKit comparison summary JSON.', '请选择有效的 DataKit 对比摘要 JSON。'))
      if (file.size > 1024 * 1024) throw new Error(t('Choose a summary file up to 1 MiB.', '请选择不超过 1 MiB 的摘要文件。'))
      let content: unknown
      try { content = JSON.parse(await file.text()) } catch { throw invalid() }
      if (signal.aborted) return
      if (!content || typeof content !== 'object' || Array.isArray(content)) throw invalid()
      const document = content as Record<string, unknown>
      const inputs = document.inputs
      if (!inputs || typeof inputs !== 'object' || Array.isArray(inputs)) throw invalid()
      const values = inputs as Record<string, unknown>
      const incomingKeys = values.keys
      const incomingFilters = values.filters ?? []
      const incomingType = values.change_type ?? ''
      const tolerance = values.numeric_tolerance ?? '0'
      const globalUnit = values.numeric_tolerance_unit ?? ''
      const textTolerance = typeof tolerance === 'string' || typeof tolerance === 'number' ? String(tolerance) : ''
      const incomingTolerances = values.column_tolerances ?? {}
      const incomingUnits = values.column_tolerance_units ?? {}
      const operators = new Set(['eq', 'ne', 'gt', 'gte', 'lt', 'lte', 'contains', ...comparisonValuelessOperators])
      if (!Array.isArray(incomingKeys) || !incomingKeys.length || incomingKeys.some(key => typeof key !== 'string' || !key) ||
          new Set(incomingKeys).size !== incomingKeys.length || !Array.isArray(incomingFilters) || incomingFilters.length > 20 ||
          typeof incomingType !== 'string' || !['', 'added', 'removed', 'modified'].includes(incomingType) ||
          !validComparisonTolerance(textTolerance) || typeof globalUnit !== 'string' || globalUnit.length > 64 || (globalUnit !== '' && !globalUnit.trim()) || /[\x00-\x1f\x7f]/.test(globalUnit) || !incomingTolerances || typeof incomingTolerances !== 'object' || Array.isArray(incomingTolerances) || Object.keys(incomingTolerances).length > 100 ||
          !incomingUnits || typeof incomingUnits !== 'object' || Array.isArray(incomingUnits)) throw invalid()
      const units = incomingUnits as Record<string, unknown>
      if (Object.entries(units).some(([column, unit]) => !Object.prototype.hasOwnProperty.call(incomingTolerances, column) || typeof unit !== 'string' || !unit.trim() || unit.length > 64 || /[\x00-\x1f\x7f]/.test(unit))) throw invalid()
      const parsedTolerances: FieldTolerance[] = Object.entries(incomingTolerances).map(([column, value]) => {
        const text = typeof value === 'string' || typeof value === 'number' ? String(value) : ''
        if (!column || !validComparisonTolerance(text)) throw invalid()
        return {column, value: text, unit: typeof units[column] === 'string' && Object.prototype.hasOwnProperty.call(units, column) ? units[column] as string : ''}
      })
      const parsedFilters: ComparisonFilter[] = incomingFilters.map(item => {
        if (!item || typeof item !== 'object' || Array.isArray(item)) throw invalid()
        const filter = item as Record<string, unknown>
        if (typeof filter.column !== 'string' || !filter.column || typeof filter.op !== 'string' || !operators.has(filter.op) ||
            (!comparisonValuelessOperators.has(filter.op) && (typeof filter.value !== 'string' || !filter.value))) throw invalid()
        return {column: filter.column, op: filter.op, ...(comparisonValuelessOperators.has(filter.op) ? {} : {value: filter.value as string})}
      })
      const provenance = document.input_versions
      const parseSource = (value: unknown): Comparison['input_versions']['old'] | undefined => {
        if (!value || typeof value !== 'object' || Array.isArray(value)) return undefined
        const source = value as Record<string, unknown>
        if (typeof source.id !== 'string' || !source.id || typeof source.name !== 'string' ||
            typeof source.revision !== 'number' || !Number.isSafeInteger(source.revision) || source.revision < 0 ||
            (source.snapshot_position !== undefined && (typeof source.snapshot_position !== 'number' || !Number.isSafeInteger(source.snapshot_position) || source.snapshot_position < 0))) return undefined
        return {id: source.id, name: source.name, revision: source.revision, ...(source.snapshot_position === undefined ? {} : {snapshot_position: source.snapshot_position as number})}
      }
      const sources = provenance && typeof provenance === 'object' && !Array.isArray(provenance) ? provenance as Record<string, unknown> : {}
      const original = parseSource(sources.old), updated = parseSource(sources.new)
      setLoadedSources(original && updated ? {old: original, new: updated} : null)
      setKeys(incomingKeys as string[]); setFilters(parsedFilters); setNumericTolerance(textTolerance); setNumericToleranceUnit(globalUnit); setFieldTolerances(parsedTolerances); setChangeType(String(incomingType))
      setOffset(0); setResult(undefined); setKeyIssue(undefined); setSelectedChange(undefined); setHistoryRow(undefined); setLoadedSettings(true)
    })
  }

  async function compare(pageOffset = 0, recordTask = true) {
    const requestedSignature = comparisonSignature
    setKeyIssue(undefined)
    const response = await action.run(async signal => {
      try {
        return await api<Comparison>('/compare', signal, {...comparisonInput(), offset: pageOffset, limit: 100, ...(recordTask ? {operation_id: crypto.randomUUID().replaceAll('-', '')} : {})})
      } catch (error) {
        if (!(error instanceof ComparisonInputError)) throw error
        if (!signal.aborted && comparisonSignatureRef.current === requestedSignature) {
          setKeyIssue({signature: requestedSignature, issue: error.issue})
          setResult(undefined)
        }
      }
    })
    if (response && comparisonSignatureRef.current === requestedSignature) { setOffset(pageOffset); setResult(response); setComparedSignature(requestedSignature); setSelectedChange(undefined); setHistoryRow(undefined) }
  }

  const issue = keyIssue?.signature === comparisonSignature ? keyIssue.issue : undefined
  const source = issue?.side === 'old' ? oldData : issue?.side === 'new' ? newData : undefined
  const issuePosition = mode === 'history' ? (issue?.side === 'old' ? historyStep?.position : issue?.side === 'new' ? (newHistoryStep?.position ?? history?.position) : undefined) : undefined
  const historicalIssue = issuePosition !== undefined && issuePosition !== history?.position

  function openChangedRow(side: 'old' | 'new', row: number, column: string | null) {
    if (!result || comparedSignature !== comparisonSignature) return
    const input = result.input_versions[side]
    if (mode === 'history' && input.snapshot_position !== undefined && input.snapshot_position !== history?.position) {
      setHistoryRow({signature: comparisonSignature, position: input.snapshot_position, row, offset: 0})
    } else onOpenRow?.(row, column, input.revision, input.id)
  }

  const historyPreview = historyRow?.signature === comparisonSignature ? <div>
        <p className="tool-caption">{t(`Read-only snapshot step ${historyRow.position} · row ${historyRow.row + 1}. Historical values may differ from current data.`, `只读快照步骤 ${historyRow.position} · 第 ${historyRow.row + 1} 行。历史值可能与当前数据不同。`)}</p>
        {historyRowError && <p className="tool-error" role="alert">{historyRowError}</p>}
        {!historyRowData && !historyRowError && <p role="status">{t('Loading historical row…', '正在读取历史记录…')}</p>}
        {historyRowData && <><DataTable t={t} result={{columns: [t('Field', '字段'), t('Value', '值')], rows: historyRowData.fields.map(field => [field.name, field.clipping === 'omitted' ? t('Value omitted from preview', '值过长，预览中省略') : field.value])}}/>
          <p className="tool-caption">{t(`Showing ${historyRowData.field_offset + 1}–${historyRowData.field_offset + historyRowData.fields.length} of ${historyRowData.field_total} fields. Long values may be shortened.`, `显示 ${historyRowData.field_total} 个字段中的第 ${historyRowData.field_offset + 1}–${historyRowData.field_offset + historyRowData.fields.length} 个。较长的值可能被截短。`)}</p>
          <div className="tool-actions"><button disabled={historyRow.offset === 0} onClick={() => setHistoryRow({...historyRow, offset: Math.max(0, historyRow.offset - 24)})}>{t('Previous fields', '上一组字段')}</button><button disabled={historyRowData.next_field_offset === null} onClick={() => setHistoryRow({...historyRow, offset: historyRowData.next_field_offset ?? historyRow.offset})}>{t('Next fields', '下一组字段')}</button><button onClick={() => setHistoryRow(undefined)}>{t('Close preview', '关闭预览')}</button></div></>}
      </div> : null

  return <>
    <Section title={t('Compare versions', '对比版本')} actions={<><input ref={summaryFile} type="file" accept=".json,application/json" hidden onChange={event => { const file = event.currentTarget.files?.[0]; event.currentTarget.value = ''; if (file) void loadComparisonSettings(file) }}/><button disabled={action.busy} onClick={() => summaryFile.current?.click()}><Upload size={14}/>{t('Load summary settings', '载入摘要设置')}</button><button className="primary" disabled={action.busy || (mode === 'history' ? !historyStep || !oldData || !newData || historyStep.position === (newHistoryStep?.position ?? history?.position) : !oldId || !newId || oldId === newId) || !used.length || !!missingKeys.length || !filtersReady || !tolerancesReady} onClick={() => void compare()}><GitCompare size={15} />{t('Compare datasets', '对比数据集')}</button></>}>
      {loadedSettings && <div className="inline-status" role="status"><div><p>{t('Settings loaded. Review the selected inputs and revisions; the summary does not switch datasets or snapshots and no comparison has run.', '设置已载入。请核对当前选择的输入和版本；载入不会切换数据集或快照，也不会自动运行对比。')}</p>
        {loadedSources ? <>
          {(['old', 'new'] as const).map(side => <p key={side}>{side === 'old' ? t('Summary original', '摘要原始输入') : t('Summary new', '摘要新版输入')}：{loadedSources[side].name} · {t('Revision', '版本')} {loadedSources[side].revision}{loadedSources[side].snapshot_position !== undefined && ` · ${t('Snapshot step', '快照步骤')} ${loadedSources[side].snapshot_position}`}</p>)}
          <p>{!selectedSources ? t('Waiting for the selected inputs.', '正在等待当前输入信息。') : sourcesMatch ? t('Input references match. Data bytes have not been verified by hash.', '输入引用一致；数据内容未通过哈希核验。') : t('The selected input references differ from the summary. Review them before running.', '当前输入引用与摘要不同，请在运行前核对。')}</p>
        </> : <p>{t('This file has no complete input references to compare.', '该文件没有完整的输入引用可供核对。')}</p>}</div> <button className="bare" onClick={() => setLoadedSettings(false)}>{t('Dismiss', '关闭提示')}</button></div>}
      <div className="tool-form"><Field label={t('Comparison source', '对比来源')}><Select value={mode} onChange={value => { setMode(value as 'datasets' | 'history'); setOffset(0); setResult(undefined) }} options={[["history", t('Dataset snapshots', '同一数据集的快照')], ["datasets", t('Two datasets', '两个数据集')]]}/></Field></div>
      {mode === 'history' ? <>
        <p className="tool-caption">{t('Compare any two retained snapshots or the current dataset. Position identifies a saved step; revision protects against concurrent changes.', '对比同一数据集的两个保留快照或当前数据。步骤编号标识快照，数据集版本用于防止并发更改。')}</p>
        {historyError && <p className="error-banner" role="alert">{historyError}</p>}
        {history && !historyStep && <p className="tool-caption">{t('No other available snapshots. Edit or import another dataset to compare.', '没有其他可用快照。可先编辑数据，或导入另一份数据集进行对比。')}</p>}
        <div className="tool-form"><Field label={t('Original snapshot', '原始快照')}><Select value={historyPosition} onChange={value => { setHistoryPosition(value); setResult(undefined); setOffset(0) }} options={(history?.steps ?? []).filter(step => step.snapshot_available).map(step => [String(step.position), t(`Step ${step.position} · ${step.op}`, `步骤 ${step.position} · ${step.op}`)])} placeholder={t('Choose a snapshot', '选择快照')}/></Field>
        <Field label={t('New snapshot', '新版快照')}><Select value={newHistoryPosition} onChange={value => { setNewHistoryPosition(value); setResult(undefined); setOffset(0) }} options={[["current", t('Current dataset', '当前数据集')], ...(history?.steps ?? []).filter(step => step.snapshot_available && step.position !== history?.position).map((step): Option => [String(step.position), t(`Step ${step.position} · ${step.op}`, `步骤 ${step.position} · ${step.op}`)])]}/></Field></div>
      </> : <div className="tool-form">
        <Field label={t('Original dataset', '原始数据集')}><Select options={choices} value={oldId} onChange={value => { setOldId(value); setOffset(0); setResult(undefined) }} /></Field>
        <Field label={t('New dataset', '新版数据集')}><Select options={choices} value={newId} onChange={value => { setNewId(value); setOffset(0); setResult(undefined) }} /></Field>
      </div>}
      <p className="tool-caption">{t('Select one or more shared fields that uniquely identify each row.', '选择一个或多个能够唯一标识记录的共同字段。')}</p>
      {oldData && newData && <p className="tool-caption">{t('Current input revisions', '当前输入版本')}：{oldData.name} · {oldData.revision} / {newData.name} · {newData.revision}</p>}
      {missingKeys.length > 0 && <p className="tool-error" role="alert">{t(`Selected keys are not shared by the current inputs: ${missingKeys.join(', ')}. Select matching inputs or choose keys again.`, `当前输入缺少共同键字段：${missingKeys.join('、')}。请选择匹配的输入或重新选择键字段。`)}</p>}
      <ColumnPicker columns={columns} value={keys} onChange={value => { setKeys(value); setOffset(0); setResult(undefined) }} t={t} />
      <div className="tool-form"><Field label={t('Absolute numeric tolerance', '绝对数值容差')}><input type="number" min="0" step="any" value={numericTolerance} onChange={event => { setNumericTolerance(event.target.value); setOffset(0); setResult(undefined) }} /></Field><Field label={t('Default tolerance unit (optional)', '默认容差单位（可选）')}><input maxLength={64} value={numericToleranceUnit} placeholder={t('For example, USD', '例如 USD')} onChange={event => setNumericToleranceUnit(event.target.value)}/></Field></div>
      <details className="tool-details">
        <summary>{t('Field-specific tolerances', '按字段设置容差')}{fieldTolerances.length ? ` (${fieldTolerances.length})` : ''}</summary>
        <p className="tool-caption">{t('The default applies to each numeric field unless overridden here. Record the unit for each override; it is a label, not a conversion or currency check. Filter currencies separately when needed.', '默认容差适用于每个数值字段；此处可单独覆盖并记录单位。单位只是标注，不会自动换算或检查币种；必要时请分别筛选币种。')}</p>
        {fieldTolerances.map((item, index) => <div className="tool-form" key={index}>
          <Field label={t(`Tolerance field ${index + 1}`, `容差字段 ${index + 1}`)}><Select value={numericNames.has(item.column) ? item.column : ''} options={numericColumns.map(column => [column.name, column.name])} placeholder={t('Choose a shared numeric field', '选择共同数值字段')} onChange={column => setFieldTolerances(current => current.map((entry, position) => position === index ? {...entry, column, unit: ''} : entry))}/></Field>
          <Field label={t(`Tolerance for field ${index + 1}`, `字段 ${index + 1} 的容差`)}><input type="text" inputMode="decimal" value={item.value} onChange={event => { const value = event.target.value; setFieldTolerances(current => current.map((entry, position) => position === index ? {...entry, value} : entry)) }}/></Field>
          <Field label={t(`Unit for field ${index + 1} (optional)`, `字段 ${index + 1} 的单位（可选）`)}><input type="text" maxLength={64} value={item.unit} placeholder={t('For example, USD', '例如 USD')} onChange={event => { const unit = event.target.value; setFieldTolerances(current => current.map((entry, position) => position === index ? {...entry, unit} : entry)) }}/></Field>
          <button type="button" onClick={() => setFieldTolerances(current => current.filter((_, position) => position !== index))}><X size={14}/>{t(`Remove tolerance ${index + 1}`, `移除容差 ${index + 1}`)}</button>
        </div>)}
        <button type="button" disabled={fieldTolerances.length >= 100 || !numericColumns.some(column => !fieldTolerances.some(item => item.column === column.name))} onClick={() => {
          const column = numericColumns.find(candidate => !fieldTolerances.some(item => item.column === candidate.name))
          if (column) setFieldTolerances(current => [...current, {column: column.name, value: '0', unit: ''}])
        }}><Plus size={14}/>{t('Add field tolerance', '添加字段容差')}</button>
      </details>
      {!tolerancesReady && <p className="tool-error" role="alert">{t('Check tolerances: each field must be a different shared numeric non-key field, with a finite non-negative value.', '请检查容差：每个字段必须是不同的共同数值非键字段，且容差为有限的非负数。')}</p>}
      {oldData && newData && invalidFilters.length > 0 && <div className="tool-error" role="alert">
        <p>{t('Fix the source filters before comparing:', '请先修正源记录筛选条件：')}</p>
        <ul>{invalidFilters.map(({index, column, reason}) => <li key={index}>{t(`Filter ${index + 1}`, `条件 ${index + 1}`)} · {column}：{reason}</li>)}</ul>
        <button type="button" onClick={() => { if (comparisonFilterDetails.current) { comparisonFilterDetails.current.open = true; comparisonFilterDetails.current.querySelector<HTMLElement>('summary')?.focus() } }}>{t('Review source filters', '检查筛选条件')}</button>
      </div>}
      <details ref={comparisonFilterDetails} className="tool-details">
        <summary>{t('Filter source rows', '筛选源记录')}{filters.length ? ` (${filters.length})` : ''}</summary>
        <p className="tool-caption">{t('Both inputs use every condition before comparing keys. A record that enters or leaves this scope appears as added or removed.', '两份输入先按全部条件筛选，再按键对比。记录进入或离开此范围时，会显示为新增或删除。')}</p>
        {filters.map((filter, index) => {
          const operators = comparisonOperators(t, filterTypes.get(filter.column))
          function update(next: ComparisonFilter) {
            setFilters(current => current.map((item, position) => position === index ? next : item))
          }
          return <div className="tool-form comparison-filter" key={index}>
            <Field label={t('Field', '字段')}><Select value={filterTypes.has(filter.column) ? filter.column : ''} options={filterChoices}
              placeholder={t('Choose a shared field', '选择共同字段')} onChange={column => {
                const available = comparisonOperators(t, filterTypes.get(column))
                update({column, op: available.some(([op]) => op === filter.op) ? filter.op : available[0][0], value: filter.value})
              }}/></Field>
            <Field label={t('Condition', '条件')}><Select value={operators.some(([op]) => op === filter.op) ? filter.op : ''} options={operators}
              placeholder={t('Choose a condition', '选择条件')} onChange={op => update({...filter, op})}/></Field>
            {!comparisonValuelessOperators.has(filter.op) && <Field label={t('Value', '值')}><input value={filter.value ?? ''} onChange={event => update({...filter, value: event.target.value})}/></Field>}
            <button type="button" onClick={() => setFilters(current => current.filter((_, position) => position !== index))}><X size={14}/>{t('Remove filter', '移除筛选')}</button>
          </div>
        })}
        <button type="button" disabled={!filterChoices.length || filters.length >= 20} onClick={() => {
          const column = filterChoices[0][0]
          const [op] = comparisonOperators(t, filterTypes.get(column))[0]
          setFilters(current => [...current, {column, op, value: ''}])
        }}><Plus size={14}/>{t('Add source filter', '添加源记录筛选')}</button>
        {!filterChoices.length && <p className="tool-caption">{t('Source filters require a shared field with matching types, or decimal fields with different precision or scale.', '源记录筛选要求共同字段的类型一致；精确小数字段的小数位数或精度可以不同。')}</p>}
      </details>
      <Field label={t('Filter row changes', '筛选记录差异')}><Select value={changeType} onChange={value => { setChangeType(value); setOffset(0); setResult(undefined) }} placeholder={t('All changes', '全部差异')} options={[[ 'added', t('Added', '新增')], ['removed', t('Removed', '删除')], ['modified', t('Modified', '修改')]]} /></Field>
      <p className="tool-caption">{t('Numeric differences no larger than the applicable field tolerance are treated as equal. Zero means exact row comparison. Statistics cover all matching rows; means use floating-point arithmetic and can round or overflow.', '数值差异小于或等于该字段适用容差时按相同处理。0 表示逐行精确比较。统计覆盖全部匹配记录；均值使用浮点运算，可能舍入或溢出。')}</p>
      <Status action={action} t={t} cancellable={reportExport.cancellable} onCancel={reportExport.cancel} />
      <ReportPreparation progress={reportExport.progress} t={t} />
    </Section>
    {issue && <Section title={t('Comparison key issue', '对比键问题')}>
      <p role="alert">{issue.kind === 'missing_key' && source ? t(
        `In ${source.name}, row ${(issue.row ?? 0) + 1} has a blank, missing or non-finite key in ${issue.column}. Fill the key or choose another field.`,
        `${source.name} 第 ${(issue.row ?? 0) + 1} 行的 ${issue.column} 键为空、缺失或不是有限数值。请补齐该值或选择其他字段。`,
      ) : issue.kind === 'duplicate_key' && source ? t(
        `In ${source.name}, rows ${(issue.first_row ?? 0) + 1} and ${(issue.row ?? 0) + 1} share the same key. Fix the duplicate or choose more fields to identify each row.`,
        `${source.name} 的第 ${(issue.first_row ?? 0) + 1} 和第 ${(issue.row ?? 0) + 1} 行使用了相同的键。请修正重复值，或增加键字段以唯一标识每行。`,
      ) : issue.kind === 'type_mismatch' ? t(
        `${issue.column} uses ${issue.old_type} in the original dataset and ${issue.new_type} in the new one. Cast the field to the same type in both datasets or choose another key.`,
        `${issue.column} 在原始数据集为 ${issue.old_type}，在新版数据集为 ${issue.new_type}。请将两边转换为相同类型，或选择其他键。`,
      ) : t(`${issue.column} must be present in both datasets. Choose another key.`, `两个数据集都要包含 ${issue.column}。请选择其他键。`)}</p>
      {!!issue.key_path?.length && <p className="tool-caption">{t('Invalid nested key path (array indexes start at 0):', '无效的嵌套键路径（数组序号从 0 开始）：')} <code>{JSON.stringify(issue.key_path)}</code></p>}
      {source && (onOpenRow || historicalIssue) && <div className="tool-actions">
        {[issue.first_row, issue.row].filter((row): row is number => row !== undefined).map(row => <button key={row}
          onClick={() => { if (historicalIssue && issuePosition !== undefined) setHistoryRow({signature: comparisonSignature, position: issuePosition, row, offset: 0}); else onOpenRow?.(row, issue.column, source.revision, source.id) }}>{historicalIssue ? t(`Inspect historical row ${row + 1}`, `查看历史第 ${row + 1} 行`) : t(`Open row ${row + 1}`, `定位第 ${row + 1} 行`)}</button>)}
      </div>}
      {historicalIssue && historyRow?.position === issuePosition && historyPreview}
    </Section>}
    {result && comparedSignature !== comparisonSignature && <p className="tool-caption" role="status">{t('Inputs changed. Compare again before reviewing or exporting.', '输入已变化，请重新对比后再查看或导出。')}</p>}
    {result && comparedSignature === comparisonSignature && <>
      <Section title={t('Comparison summary · all change types', '对比摘要 · 全部差异类型')} actions={<button onClick={() => saveJSON({ inputs: comparisonInput(), input_versions: result.input_versions, input_schemas: result.input_schemas, scope: result.scope, added: result.added, removed: result.removed, modified: result.modified, filtered_changes_total: result.changes_total, schema: result.schema, statistics: result.statistics }, 'dataset-comparison-summary.json')}><Download size={14} />{t('Summary JSON', '摘要 JSON')}</button>}>
        {(['old', 'new'] as const).map(side => {
          const source = result.input_versions[side]
          const matched = result.scope[side].matched_rows.toLocaleString()
          const total = result.scope[side].source_rows.toLocaleString()
          const label = side === 'old' ? t('Original', '原始') : t('New', '新版')
          return <p key={side} className="tool-caption">{label} · {source.name} · {t('Revision', '版本')} {source.revision}{source.snapshot_position !== undefined && ` · ${t('Snapshot step', '快照步骤')} ${source.snapshot_position}`} · {t(`${matched} of ${total} rows compared`, `对比 ${matched} / ${total} 行`)}</p>
        })}
        <p className="tool-caption">{t('Default numeric tolerance', '默认数值容差')}：{numericTolerance || '0'} · {numericToleranceUnit.trim() || t('unit not recorded', '未记录单位')}</p>
        {fieldTolerances.map(item => <p key={item.column} className="tool-caption">{item.column}：{item.value} · {item.unit.trim() || t('unit not recorded', '未记录单位')}</p>)}
        <div className="tool-metrics">{[['added', t('Added', '新增')], ['removed', t('Removed', '删除')], ['modified', t('Modified', '修改')]].map(([key, label]) => <div key={key}><span>{label}</span><strong>{show(result[key as keyof Comparison])}</strong></div>)}</div>
      </Section>
      <Section title={t('Row changes', '记录差异')} actions={<>
        <button disabled={action.busy || offset === 0} onClick={() => void compare(Math.max(0, offset - 100), false)}>{t('Previous', '上一页')}</button>
        <button disabled={action.busy || offset + result.changes.length >= result.changes_total} onClick={() => void compare(offset + 100, false)}>{t('Next', '下一页')}</button>
        <button disabled={action.busy || !result.changes_total} onClick={() => void reportExport.run('/compare/export', comparisonInput())}><Download size={14} />JSONL</button>
      </>}>
        <p className="tool-caption">{t(`Showing ${result.changes_total === 0 ? 0 : offset + 1}–${Math.min(offset + result.changes.length, result.changes_total)} of ${result.changes_total} row changes.`, `显示第 ${result.changes_total === 0 ? 0 : offset + 1}–${Math.min(offset + result.changes.length, result.changes_total)} 条，共 ${result.changes_total} 条差异。`)}</p>
        <p className="tool-caption">{t('Row numbers refer to each complete input before source filters.', '行号对应筛选前各自完整输入的数据行。')}</p>
        {result.changes.some(change => change.non_finite) && <p className="tool-caption">{t('NaN and infinity are displayed distinctly from null. The JSONL marks their paths in non_finite.', 'NaN 和无穷大会与空值区分显示；JSONL 使用 non_finite 标记它们的位置。')}</p>}
        <DataTable t={t} result={{ columns: [t('Change', '变更'), t('Key', '键'), t('Field', '字段'), t('Before', '原值'), t('After', '新值'), t('Original row', '原始行'), t('New row', '新版行')], rows: result.changes.flatMap(change => {
          const label = { added: t('Added', '新增'), removed: t('Removed', '删除'), modified: t('Modified', '修改') }[change.type] ?? change.type
          const rows = [change.old_row === null ? null : change.old_row + 1, change.new_row === null ? null : change.new_row + 1]
          const key = displayComparisonValue(change.key, change.after ? change.non_finite?.after : change.non_finite?.before)
          return change.fields?.length ? change.fields.map(field => [label, key, field.column,
            displayComparisonValue(field.old, change.non_finite?.before, [field.column]),
            displayComparisonValue(field.new, change.non_finite?.after, [field.column]), ...rows]) : [[label, key, null,
            displayComparisonValue(change.before, change.non_finite?.before), displayComparisonValue(change.after, change.non_finite?.after), ...rows]]
        }) }} onRow={row => { if (Array.isArray(row)) { setHistoryRow(undefined); setSelectedChange({signature: comparisonSignature, oldRow: typeof row[5] === 'number' ? row[5] - 1 : null, newRow: typeof row[6] === 'number' ? row[6] - 1 : null, column: typeof row[2] === 'string' ? row[2] : null}) } }} />
        {historyPreview}
        {selectedChange?.signature === comparisonSignature && <div className="tool-actions">
          {selectedChange.oldRow !== null && <button onClick={() => openChangedRow('old', selectedChange.oldRow!, selectedChange.column)}>{t(`Open original row ${selectedChange.oldRow + 1}`, `查看原始第 ${selectedChange.oldRow + 1} 行`)}</button>}
          {selectedChange.newRow !== null && <button onClick={() => openChangedRow('new', selectedChange.newRow!, selectedChange.column)}>{t(`Open new row ${selectedChange.newRow + 1}`, `查看新版第 ${selectedChange.newRow + 1} 行`)}</button>}
        </div>}
      </Section>
      <Section title={t('Schema changes', '字段与类型变更')}>
        <DataTable t={t} result={{ columns: [t('Change', '变更'), t('Field', '字段'), t('Before', '原类型'), t('After', '新类型')], rows: [
          ...result.schema.added.map(name => [t('Added', '新增'), name]),
          ...result.schema.removed.map(name => [t('Removed', '删除'), name]),
          ...result.schema.changed.map(field => [t('Type changed', '类型变更'), field.column, field.before, field.after]),
        ] }} />
        {(() => {
          const oldTypes = new Map(result.input_schemas.old.map(field => [field.name, field.dtype]))
          const newTypes = new Map(result.input_schemas.new.map(field => [field.name, field.dtype]))
          const names = [...new Set([...oldTypes.keys(), ...newTypes.keys()])]
          const start = Math.min(schemaOffset, Math.max(0, Math.floor((names.length - 1) / 50) * 50))
          return <details className="tool-details"><summary>{t('All input field types', '两侧完整字段类型')} ({names.length})</summary>
            <p className="tool-caption">{t('These types explain values serialized as text, including exact decimals and large integers. The full lists are in Summary JSON.', '字段类型可帮助解释以文本保存的精确小数和大整数。完整列表包含在摘要 JSON 中。')}</p>
            <DataTable t={t} result={{columns: [t('Field', '字段'), t('Original type', '原始类型'), t('New type', '新版类型')], rows: names.slice(start, start + 50).map(name => [name, oldTypes.get(name) ?? null, newTypes.get(name) ?? null])}}/>
            <div className="tool-actions"><button type="button" disabled={start === 0} onClick={() => setSchemaOffset(Math.max(0, start - 50))}>{t('Previous fields', '上一组字段')}</button><button type="button" disabled={start + 50 >= names.length} onClick={() => setSchemaOffset(start + 50)}>{t('Next fields', '下一组字段')}</button></div>
          </details>
        })()}
      </Section>
      <Section title={t('Statistic changes', '统计指标变更')}><p className="tool-caption">{t('Mean values use floating-point arithmetic and may round or overflow. Non-finite computed statistics are identified in the report.', '均值使用浮点运算，可能舍入或溢出；报告会标出计算结果为非有限值的统计项。')}</p><ObjectTable value={result.statistics} t={t} /></Section>
    </>}
  </>
}

const chartKinds = (t: Msg): Option[] => [
  ['bar', t('Bar chart', '柱状图')], ['line', t('Line chart', '折线图')], ['area', t('Area chart', '面积图')], ['pie', t('Pie chart', '饼图')],
  ['scatter', t('Scatter plot', '散点图')], ['histogram', t('Histogram', '直方图')], ['boxplot', t('Box plot', '箱线图')], ['heatmap', t('Correlation heatmap', '相关性热力图')],
]
const numericType = (dtype: string) => /^(?:u?int(?:8|16|32|64|128)|float(?:16|32|64)|decimal(?:\(.*\))?|double|numeric|number)$/i.test(dtype)

function ChartView({ dataset, t }: Context) {
  const numeric = dataset.columns.filter(column => numericType(column.dtype))
  const [kind, setKind] = useState('bar')
  const [x, setX] = useState(dataset.columns.find(column => /^(region|country|category|status)$/i.test(column.name))?.name || dataset.columns[0]?.name || '')
  const [y, setY] = useState(numeric[0]?.name || '')
  const [aggregate, setAggregate] = useState('count')
  const [title, setTitle] = useState('')
  const [color, setColor] = useState('#bc4e35')
  const [bins, setBins] = useState('12')
  const [filter, setFilter] = useState(emptyAnalysisFilter)
  const [chart, setChart] = useState<{
    label: string; scope: string; result: Results; option: EChartsCoreOption
    source: {id: string; name: string; revision: number}; settings: Record<string, unknown>
    foreground: string; background: string; signature: string
  }>()
  const [chartReady, setChartReady] = useState(false)
  const target = useRef<HTMLDivElement>(null)
  const chartDescription = useId()
  const instance = useRef<EChartsType | null>(null)
  const action = useAction()
  const exporting = useAction()
  const grouped = ['bar', 'line', 'area', 'pie'].includes(kind)
  const options = fieldOptions(dataset)
  const numericOptions: Option[] = numeric.map(({ name }) => [name, name])
  const needsValue = ['histogram', 'boxplot', 'scatter'].includes(kind) || (grouped && aggregate !== 'count')
  const valid = kind === 'heatmap' ? numeric.length > 0
    : needsValue ? Boolean(y && (kind === 'scatter' ? numericOptions.some(([field]) => field === x) : !grouped || x))
      : Boolean(x)
  const [chartError, setChartError] = useState('')
  const chartSignature = JSON.stringify([dataset.id, dataset.revision, kind, x, y, aggregate, title, color, bins, filter, t('en', 'zh')])
  const chartIsStale = Boolean(chart && chart.signature !== chartSignature)

  async function renderChart() {
    setChart(undefined)
    setChartReady(false)
    setChartError('')
    const response = await action.run(async signal => {
      const mode = grouped ? aggregate === 'count' ? 'frequency' : 'group'
        : kind === 'heatmap' ? 'correlation' : kind
      const settings = {
        revision: dataset.revision, mode,
        ...(kind === 'scatter' || grouped ? { x } : {}),
        ...(needsValue ? { y } : {}),
        aggregate,
        limit: grouped || kind === 'heatmap' ? 30 : 1000,
        ...(kind === 'heatmap' ? { field_limit: 30 } : {}),
        ...(kind === 'histogram' ? { bins: Math.min(100, Math.max(2, Math.floor(Number(bins) || 12))) } : {}),
        ...(kind === 'line' || kind === 'area' ? { sort: 'key' } : {}),
        ...(filter.field ? { filter } : {}),
      }
      const result = await api<Results>(toolPath(dataset, 'analysis'), signal, settings)
      const columns = result.columns.map(column => typeof column === 'string' ? column : column.name)
      const rows = result.rows.map(row => Array.isArray(row) ? Object.fromEntries(columns.map((column, index) => [column, row[index]])) : row)
      const label = title.trim() || (chartKinds(t).find(([id]) => id === kind)?.[1] ?? kind)
      const base = { animation: false, color: [color], aria: { enabled: true }, grid: { containLabel: true, left: 22, right: 20, top: 32, bottom: 36 }, tooltip: { confine: true, renderMode: 'richText' } }
      const theme = getComputedStyle(document.documentElement)
      const labelColor = theme.getPropertyValue('--muted').trim()
      const axis = { axisLabel: { color: labelColor, hideOverlap: true }, nameTextStyle: { color: labelColor }, splitLine: { lineStyle: { color: theme.getPropertyValue('--line').trim() } } }
      let option: EChartsCoreOption = base
      if (grouped) {
        const yColumn = columns.find(name => name !== x)
        const data = rows.map(row => ({ name: row[x] == null ? t('NULL', '空值') : row[x] === '' ? t('Empty string', '空字符串') : typeof row[x] === 'number' ? String(row[x]) : show(row[x]), value: yColumn && row[yColumn] != null && Number.isFinite(Number(row[yColumn])) ? Number(row[yColumn]) : null }))
        if (kind === 'pie') {
          if (data.some(item => item.value !== null && item.value < 0)) throw new Error(t('Pie charts cannot represent negative values. Choose another chart or aggregation.', '饼图无法表示负值，请选择其他图表或聚合方式。'))
          const shades = [color, '#6884e2', '#72b790', '#e3b573', '#c78bc2', '#749fc4', '#e58779', '#9ab4a9']
          option = { ...base, color: shades, series: [{ type: 'pie', radius: ['30%', '69%'], data: data.filter(item => item.value !== null), label: { color: labelColor } }] }
        } else {
          option = { ...base, xAxis: { ...axis, type: 'category', data: data.map(item => item.name), axisLabel: { ...axis.axisLabel, rotate: data.length > 8 ? 30 : 0 } }, yAxis: { ...axis, type: 'value', minInterval: aggregate === 'count' ? 1 : undefined }, series: [{ type: kind === 'bar' ? 'bar' : 'line', barMaxWidth: 116, areaStyle: kind === 'area' ? { opacity: 0.22 } : undefined, data: data.map(item => item.value), showSymbol: data.length < 25 }] }
        }
      } else if (kind === 'scatter') {
        const data = rows.filter(row => row[x] != null && row[y] != null).map(row => [Number(row[x]), Number(row[y])]).filter(pair => pair.every(Number.isFinite))
        option = { ...base, xAxis: { ...axis, type: 'value', name: x }, yAxis: { ...axis, type: 'value', name: y }, series: [{ type: 'scatter', symbolSize: 6, data }] }
      } else if (kind === 'heatmap') {
        const labels = columns.slice(1)
        const labelField = columns[0]
        const data = rows.flatMap((row, pos) => {
          const i = labels.indexOf(String(row[labelField] ?? labels[pos]))
          return labels.flatMap((field, j) => row[field] == null ? [] : [[i, j, Number(row[field])]])
        }).filter(item => item[0] >= 0 && Number.isFinite(item[2]))
        option = { ...base, grid: { ...base.grid, bottom: 65 }, xAxis: { ...axis, type: 'category', data: labels }, yAxis: { ...axis, type: 'category', data: labels }, visualMap: { min: -1, max: 1, orient: 'horizontal', left: 'center', bottom: 8, textStyle: { color: labelColor }, inRange: { color: ['#62417e', '#bdc5cc', color] } }, series: [{ type: 'heatmap', data, label: { show: labels.length <= 10, formatter: ({ value }: { value: number[] }) => value[2].toFixed(2) } }] }
      } else if (kind === 'boxplot') {
        const data = rows.filter(row => row.min != null).map(row => ['min', 'p25', 'median', 'p75', 'max'].map(key => Number(row[key])))
        option = { ...base, xAxis: { ...axis, type: 'category', data: [y] }, yAxis: { ...axis, type: 'value', scale: true }, series: [{ type: 'boxplot', data, itemStyle: { color, borderColor: color, opacity: 0.8 } }] }
      } else {
        const labels = rows.map(row => `${show(row.lower)} – ${show(row.upper)}`)
        option = { ...base, xAxis: { ...axis, type: 'category', data: labels, axisLabel: { ...axis.axisLabel, rotate: 30 } }, yAxis: { ...axis, type: 'value' }, series: [{ type: 'bar', barCategoryGap: '0%', data: rows.map(row => Number(row.count)) }] }
      }
      const xType = dataset.columns.find(column => column.name === x)?.dtype || ''
      const temporalX = /^(date|datetime)/i.test(xType)
      const range = {
        bar: t('Shows up to 30 categories, ranked by the selected aggregation.', '显示按聚合值排名的前 30 个类别。'),
        pie: t('Shows up to 30 categories, ranked by the selected aggregation.', '显示按聚合值排名的前 30 个类别。'),
        line: temporalX ? t('Shows up to 30 categories in ascending date/time order.', '按日期时间升序显示最多 30 个类别。') : t('Shows up to 30 categories in ascending field order.', '按字段升序显示最多 30 个类别。'),
        area: temporalX ? t('Shows up to 30 categories in ascending date/time order.', '按日期时间升序显示最多 30 个类别。') : t('Shows up to 30 categories in ascending field order.', '按字段升序显示最多 30 个类别。'),
        heatmap: correlationCaption(t),
        scatter: t('Takes up to 1,000 evenly spaced pairs in source order after excluding null and non-finite values.', '排除空值和非有限值后，按源记录顺序等距选取最多 1,000 对数值。'),
        histogram: t('Uses equal-width intervals; a constant field is shown as one bin.', '使用等宽区间；字段值恒定时显示为一个分箱。'),
        boxplot: t('Quartiles use linear interpolation.', '四分位数使用线性插值计算。'),
      }[kind] || ''
      const aggregationLabel = aggregates(t).find(([id]) => id === aggregate)?.[1] || aggregate
      const filterLabel = ({equals: t('equals', '等于'), contains: t('contains', '包含'), gt: t('greater than', '大于'), lt: t('less than', '小于'), not_null: t('is present', '有值')} as Record<string, string>)[filter.operator] || filter.operator
      const fields = kind === 'heatmap' ? t(`Shows ${columns.length - 1} of ${result.field_total ?? columns.length - 1} numeric fields in source order.`, `按源表字段顺序显示 ${columns.length - 1} 个数值字段，共 ${result.field_total ?? columns.length - 1} 个。`)
        : grouped ? t(`Field: ${x}; aggregation: ${aggregationLabel}${aggregate === 'count' ? '' : ` of ${y}`}.`, `字段：${x}；聚合：${aggregationLabel}${aggregate === 'count' ? '' : `（${y}）`}。`)
          : kind === 'scatter' ? t(`Fields: ${x} and ${y}.`, `字段为 ${x} 和 ${y}。`)
            : t(`Field: ${y}.`, `字段：${y}。`)
      const filterScope = filter.field ? t(`Filter: ${filter.field} ${filterLabel}${filter.operator === 'not_null' ? '' : ` ${filter.value}`}.`, `筛选：${filter.field} ${filterLabel}${filter.operator === 'not_null' ? '' : ` ${filter.value}`}。`) : t('Filter: all rows.', '筛选：全部记录。')
      const scope = [fields, filterScope, range, t('Chart values use floating point and may round large integers or decimals.', '图表数值使用浮点数，较大整数或精确小数可能被舍入。')].join(' ')
      return {result, label, scope, option, settings: {kind, ...settings}, signature: chartSignature,
        source: {id: dataset.id, name: dataset.name, revision: result.scope?.revision ?? dataset.revision},
        foreground: theme.getPropertyValue('--text').trim(), background: theme.getPropertyValue('--panel').trim()}
    })
    if (response) setChart(response)
  }

  useEffect(() => {
    if (!chart || !target.current || !chart.result.rows.length) return
    const element = target.current
    let live = true
    let configured: EChartsType | undefined
    let observer: ResizeObserver | undefined

    Promise.all([import('echarts/core'), import('echarts/charts'), import('echarts/components'), import('echarts/renderers')])
      .then(([{ init, use }, charts, components, { SVGRenderer }]) => {
        if (!live) return
        use([
          charts.BarChart, charts.BoxplotChart, charts.HeatmapChart, charts.LineChart, charts.PieChart, charts.ScatterChart,
          components.GridComponent, components.TooltipComponent, components.VisualMapComponent, components.AriaComponent, SVGRenderer,
        ])
        configured = init(element, undefined, { renderer: 'svg' })
        configured.setOption(chart.option)
        instance.current = configured
        setChartReady(true)
        observer = new ResizeObserver(() => configured?.resize())
        observer.observe(element)
      }).catch(error => { if (live) setChartError(String(error)) })

    return () => {
      live = false
      observer?.disconnect()
      instance.current = null
      configured?.dispose()
    }
  }, [chart])

  function outputNotes() {
    if (!chart) return []
    return [chart.source.name, chart.scope, chart.result.scope ? scopeCaption(chart.result.scope, t) : ''].filter(Boolean)
  }

  const chartName = (chart?.label.replace(/[^\p{L}\p{N}]+/gu, '-').replace(/^-|-$/g, '') || 'chart').toLowerCase()

  function exportChartData() {
    if (!chart || chartIsStale) return
    saveJSON({schema_version: 1, title: chart.label, dataset: chart.source, settings: chart.settings,
      notes: outputNotes(), result: chart.result}, `${chartName}.json`)
  }

  async function exportChart(format: 'png' | 'svg') {
    const configured = instance.current
    if (!configured || !chart || chartIsStale) return
    await exporting.run(async () => {
      const width = configured.getWidth()
      const {blob: documentImage, height} = chartImage(configured.renderToSVGString(), width, configured.getHeight(),
        chart.label, outputNotes(), chart.foreground, chart.background)
      if (format === 'svg') {
        saveFile(documentImage, `${chartName}.svg`)
        return
      }
      const url = URL.createObjectURL(documentImage)
      try {
        const image = new Image()
        image.src = url
        await image.decode()
        const canvas = document.createElement('canvas')
        canvas.width = width * 2
        canvas.height = height * 2
        const rendering = canvas.getContext('2d')
        if (!rendering) throw new Error(t('Image rendering is unavailable.', '图像渲染不可用。'))
        rendering.drawImage(image, 0, 0, canvas.width, canvas.height)
        const blob = await new Promise<Blob | null>(resolve => canvas.toBlob(resolve))
        if (!blob) throw new Error(t('Could not create PNG.', '无法生成 PNG。'))
        saveFile(blob, `${chartName}.png`)
      } finally {
        URL.revokeObjectURL(url)
      }
    })
  }

  return <>
    <Section title={t('Chart settings', '图表设置')} actions={<button className="primary" disabled={action.busy || !valid} onClick={renderChart}><ChartNoAxesCombined size={15} />{t('Build chart', '生成图表')}</button>}>
      <div className="tool-form">
        <Field label={t('Chart type', '图表类型')}><Select options={chartKinds(t)} value={kind} onChange={next => { setKind(next); if (next === 'scatter' && !numericOptions.some(([field]) => field === x)) setX(numeric[0]?.name || '') }} /></Field>
        <Field label={t('Title (optional)', '标题（可选）')}><input maxLength={200} value={title} placeholder={t('Chart title', '图表标题')} onChange={e => setTitle(e.target.value)} /></Field>
        <Field label={t('Series color', '系列颜色')}><input type="color" value={color} onChange={e => setColor(e.target.value)} /></Field>
        {(kind === 'scatter' || grouped) && <Field label={t('Horizontal field', '横轴字段')}><Select options={kind === 'scatter' ? numericOptions : options} onChange={setX} value={x} /></Field>}
        {grouped && <Field label={t('Aggregation', '聚合方式')}><Select options={aggregates(t)} onChange={setAggregate} value={aggregate} /></Field>}
        {needsValue && <Field label={t('Numeric field', '数值字段')}><Select options={numericOptions} onChange={setY} value={y} /></Field>}
        {kind === 'histogram' && <Field label={t('Bins', '分箱数量')}><input type="number" value={bins} min={2} max={100} onChange={e => setBins(e.target.value)} /></Field>}
      </div>
      {!valid && <p className="tool-caption">{t('This chart requires a numeric field.', '这种图表需要数值字段。')}</p>}
      <AnalysisFilterFields filter={filter} options={options} t={t} onChange={setFilter} />
      <Status action={action} t={t} />
    </Section>
    {chart && <Section title={chart.label} actions={<>
      {chart.result.rows.length > 0 && <>
        <button disabled={exporting.busy || !chartReady || chartIsStale} onClick={() => exportChart('png')}><Download size={14} />PNG</button>
        <button disabled={exporting.busy || !chartReady || chartIsStale} onClick={() => exportChart('svg')}><Download size={14} />SVG</button>
      </>}
      <button disabled={chartIsStale} onClick={exportChartData}><Download size={14}/>{t('Chart data JSON', '图表数据 JSON')}</button>
    </>}>
      {chartIsStale && <p className="error-banner" role="status">{t('Settings or the dataset changed. This is the previous chart; build it again before downloading.', '设置或数据集已变化。当前显示的是上一次图表，请重新生成后再下载。')}</p>}
      {chart.result.rows.length > 0 ? <div className="tool-chart" ref={target} role="img" aria-label={chart.label} aria-describedby={chartDescription} /> : <p className="tool-empty-result">{t('There are no values to plot with these settings.', '当前设置下没有可绘制的数值。')}</p>}
      <div id={chartDescription}>
        {chart.scope && <p className="tool-caption">{chart.scope}</p>}
        {chart.result.scope && <p className="tool-caption">{scopeCaption(chart.result.scope, t)}</p>}
      </div>
      {chartError && <p className="tool-error" role="alert">{chartError}</p>}
      <Status action={exporting} t={t} cancellable={false} />
      <details className="tool-details"><summary>{t('Chart source data', '图表源数据')}</summary><DataTable result={{ ...chart.result, scope: undefined }} t={t} /></details>
      {chart.result.sample_counts && <details className="tool-details"><summary>{t('Pairwise sample counts', '各字段对的样本数')}</summary><DataTable result={{columns: chart.result.columns, rows: chart.result.sample_counts}} t={t}/></details>}
    </Section>}
  </>
}

const sqlTheme = {
  '&': { background: 'var(--bg)', color: 'var(--text)', fontSize: '13px', minHeight: '180px' },
  '.cm-content, .cm-gutter': { fontFamily: 'IBM Plex Mono, ui-monospace, monospace' },
  '.cm-content': { padding: '10px 0' },
  '.cm-gutters': { color: 'var(--muted)', background: 'var(--surface)', borderColor: 'var(--line)' },
  '.cm-activeLine, .cm-activeLineGutter': { background: 'color-mix(in srgb, var(--accent) 7%, transparent)' },
  '.cm-cursor': { borderLeftColor: 'var(--text)' },
  '.cm-selectionBackground, ::selection': { background: 'color-mix(in srgb, var(--accent) 23%, transparent)' },
  '.cm-tooltip': { color: 'var(--text)', background: 'var(--panel)', borderColor: 'var(--line)' },
  '.cm-tooltip-autocomplete ul li[aria-selected]': { color: 'var(--text)', background: 'color-mix(in srgb, var(--accent) 16%, var(--panel))' },
  '.tok-keyword': { color: 'var(--accent)' },
}

function sqlIdentifier(name: string) {
  return '"' + name.replace(/"/g, '""') + '"'
}

type QueryHistoryItem = { sql: string; run_at?: number; sources: { id: string; revision: number }[] }

function queryHistory(): QueryHistoryItem[] {
  try {
    const value = JSON.parse(localStorage.getItem('datakit.sql.history') || '[]')
    if (!Array.isArray(value)) return []
    return value.flatMap(item => {
      if (typeof item === 'string') return [{ sql: item, sources: [] }]
      if (!item || typeof item.sql !== 'string') return []
      const sources = Array.isArray(item.sources)
        ? item.sources.filter((source: Row) => source && typeof source.id === 'string' && Number.isInteger(source.revision))
        : []
      return [{ sql: item.sql, run_at: Number.isFinite(item.run_at) ? item.run_at : undefined, sources }]
    }).slice(0, 15)
  } catch {
    return []
  }
}

type SQLResult = Results & {
  save_token?: string
  csv_overrides?: Record<string, string>[]
  excluded_fields?: {alias: string; fields: string[]; omitted: number; names_truncated: boolean}[]
  truncation_reason?: 'row_limit' | 'size_limit' | null
  preview_byte_limit?: number
}

function SQL({ dataset, datasets, onDataset, onNotice, t }: Context) {
  const [formulaSafe, setFormulaSafe] = useState(false)
  const [allowSubmicrosecondLoss, setAllowSubmicrosecondLoss] = useState(false)
  const [usedSubmicrosecondLoss, setUsedSubmicrosecondLoss] = useState(false)
  const [excludeSubmicrosecondFields, setExcludeSubmicrosecondFields] = useState(false)
  const [usedExcludeSubmicrosecondFields, setUsedExcludeSubmicrosecondFields] = useState(false)
  const host = useRef<HTMLDivElement>(null)
  const editor = useRef<SqlEditor | null>(null)
  const [editorReady, setEditorReady] = useState(false)
  const [editorError, setEditorError] = useState('')
  const [history, setHistory] = useState(queryHistory)
  const [result, setResult] = useState<SQLResult>()
  const [previewPage, setPreviewPage] = useState(0)
  const [usedSql, setUsedSql] = useState('')
  const [sources, setSources] = useState<{id: string; revision: number}[]>([])
  const [saving, setSaving] = useState(false)
  const [limit, setLimit] = useState('200')
  const action = useAction()
  const schema = Object.fromEntries(datasets.map(item => [item.alias, item.columns.map(column => column.name)]))
  const schemaSignature = JSON.stringify(schema)
  const initial = `SELECT *\nFROM ${sqlIdentifier(dataset.alias)}\nLIMIT 100;`
  const draft = useRef(initial)
  const [draftSql, setDraftSql] = useState(initial)
  const sourceChanged = sources.some(source => !datasets.some(item => item.id === source.id && item.revision === source.revision))
  const resultStale = Boolean(result && (draftSql.trim() !== usedSql || sourceChanged || allowSubmicrosecondLoss !== usedSubmicrosecondLoss || excludeSubmicrosecondFields !== usedExcludeSubmicrosecondFields))
  const pageSize = Math.max(1, Math.min(100, Math.floor(3000 / (result?.columns.length || 1))))
  const pageStart = previewPage * pageSize
  const previewRows = result?.rows.slice(pageStart, pageStart + pageSize).map((row, index) => {
    const overrides = result.csv_overrides?.[pageStart + index]
    if (!overrides) return row
    const shown = Array.isArray(row) ? [...row] : {...row}
    result.columns.forEach((column, columnIndex) => {
      if (typeof column === 'string' || !/^Float(32|64)$/.test(column.dtype ?? '') ||
          !Object.prototype.hasOwnProperty.call(overrides, column.name)) return
      if (Array.isArray(shown)) shown[columnIndex] = overrides[column.name]
      else shown[column.name] = overrides[column.name]
    })
    return shown
  })

  useEffect(() => { if (sourceChanged) setAllowSubmicrosecondLoss(false) }, [sourceChanged])

  useEffect(() => {
    if (!host.current) return
    const parent = host.current
    let live = true
    let current: SqlEditor | undefined
    setEditorReady(false)

    Promise.all([import('codemirror'), import('@codemirror/lang-sql')])
      .then(([{ basicSetup, EditorView }, { sql, PostgreSQL }]) => {
        if (!live) return
        current = new EditorView({
          doc: draft.current,
          extensions: [basicSetup, EditorView.theme(sqlTheme), sql({ dialect: PostgreSQL, schema: JSON.parse(schemaSignature) }), EditorView.lineWrapping, EditorView.contentAttributes.of({ 'aria-label': 'SQL' }),
            EditorView.updateListener.of(update => { if (update.docChanged) { draft.current = update.state.doc.toString(); setDraftSql(draft.current); setAllowSubmicrosecondLoss(false) } })],
          parent,
        })
        editor.current = current
        setEditorReady(true)
      }).catch(error => { if (live) setEditorError(String(error)) })

    return () => {
      live = false
      if (current) {
        draft.current = current.state.doc.toString()
        current.destroy()
      }
      editor.current = null
    }
  }, [schemaSignature])

  function useQuery(value: string) {
    const current = editor.current
    if (!current) return
    current.dispatch({ changes: { from: 0, to: current.state.doc.length, insert: value } })
    current.focus()
  }

  async function execute(save = false) {
    if (save && resultStale) return
    const query = save ? usedSql : editor.current?.state.doc.toString().trim()
    if (!query) return
    setSaving(save)
    const response = await action.run(signal => api<SQLResult & { dataset?: ToolDataset; sources?: {id: string; revision: number}[] }>('/sql', signal, { sql: query, limit: Number(limit) || 200, allow_submicrosecond_loss: allowSubmicrosecondLoss, exclude_submicrosecond_fields: excludeSubmicrosecondFields, ...(save ? { save: true, save_token: result?.save_token } : {}) }), save)
    if (response) {
      if (!save) {
        setResult(response)
        setPreviewPage(0)
        setUsedSubmicrosecondLoss(allowSubmicrosecondLoss)
        setUsedExcludeSubmicrosecondFields(excludeSubmicrosecondFields)
      }
      setUsedSql(query)
      setSources(response.sources || [])
      const updatedHistory = [{ sql: query, run_at: Date.now(), sources: response.sources || [] }, ...history.filter(item => item.sql !== query)].slice(0, 15)
      setHistory(updatedHistory)
      try { localStorage.setItem('datakit.sql.history', JSON.stringify(updatedHistory)) } catch { /* History remains available for the current view. */ }
      if (response.dataset) {
        onDataset(response.dataset)
        onNotice?.(t('Query result saved as a dataset.', '查询结果已保存为数据集。'))
      }
    }
  }

  function exportQuery() {
    if (!result || resultStale) return
    const quoteCsv = (value: unknown) => value == null ? '' : '"' + (typeof value === 'object' ? JSON.stringify(value) : String(value)).replace(/"/g, '""') + '"'
    const columns = result.columns.map(column => typeof column === 'string' ? column : column.name)
    const csv = [columns.map(quoteCsv).join(','), ...result.rows.map((row, rowIndex) => columns.map((name, i) => {
      const overrides = result.csv_overrides?.[rowIndex]
      const value = overrides && Object.prototype.hasOwnProperty.call(overrides, name)
        ? overrides[name] : (Array.isArray(row) ? row[i] : row[name])
      return quoteCsv(value)
    }).join(','))].join('\r\n')
    saveFile(new Blob([csv], { type: 'text/csv;charset=utf-8' }), 'query-preview.csv')
  }

  async function exportFullQuery() {
    if (!usedSql || !result || resultStale) return
    setSaving(false)
    await action.run(async signal => {
      if (await downloadPrepared('/sql/export', '/sql/downloads', {sql: usedSql, sources, formula_safe: formulaSafe, allow_submicrosecond_loss: usedSubmicrosecondLoss, exclude_submicrosecond_fields: usedExcludeSubmicrosecondFields}, signal)) {
        onNotice?.(t('The CSV was sent to your browser downloads.', 'CSV 已交给浏览器下载。'))
      }
    })
  }

  function clearHistory() {
    try { localStorage.removeItem('datakit.sql.history') } catch { /* Clear the in-memory history even when storage is unavailable. */ }
    setHistory([])
  }

  return <>
    <Section title={t('SQL editor', 'SQL 编辑器')} actions={<button className="primary" disabled={action.busy || !editorReady} onClick={() => execute()}><Play size={14} />{t('Run query', '运行查询')}</button>}>
      <div className="tool-sql-editor" ref={host} />
      {editorError && <p className="tool-error" role="alert">{editorError}</p>}
      <div className="tool-sql-meta">
        <p className="tool-caption">{t('Read-only SQL. Use Ctrl+Space to complete tables and fields.', '只读 SQL。按 Ctrl+Space 补全表名和字段名。')}</p>
        <Field label={t('Preview limit', '预览上限')}><input type="number" min={1} max={9999} value={limit} onChange={e => setLimit(e.target.value)} /></Field>
      </div>
      <details className="tool-details"><summary>{t('SQL precision options', 'SQL 精度选项')}</summary>
        <p className="tool-caption">{t('SQL can reduce nanosecond durations and timezone-aware nanosecond timestamps to microseconds before calculating or comparing. This check covers each referenced dataset, even if the query does not use those fields.', 'SQL 在计算或比较前可能将纳秒时长和带时区纳秒时间降为微秒精度。此检查覆盖查询引用的整个数据集，即使查询未使用这些字段。')}</p>
        <label className="tool-checkbox"><input type="checkbox" checked={excludeSubmicrosecondFields} onChange={event => {setExcludeSubmicrosecondFields(event.target.checked); if (event.target.checked) setAllowSubmicrosecondLoss(false)}}/>{t('Exclude precision-risk fields from SQL inputs', '从 SQL 输入中排除有精度风险的字段')}</label>
        <p className="tool-caption">{t('Excluded fields are unavailable to the query, including SELECT *. A nested risk excludes its entire top-level field.', '被排除的字段无法参与查询，SELECT * 也不会包含这些字段；嵌套字段有风险时会排除整个顶层字段。')}</p>
        <label className="tool-checkbox"><input type="checkbox" checked={allowSubmicrosecondLoss} onChange={event => {setAllowSubmicrosecondLoss(event.target.checked); if (event.target.checked) setExcludeSubmicrosecondFields(false)}}/>{t('Allow this possible precision loss for this query', '允许本次查询可能发生的精度损失')}</label>
      </details>
      <Status action={action} t={t} cancellable={!saving} />
      <details className="tool-details"><summary>{t('Available tables', '可用数据表')}</summary><div className="tool-sql-list">
        {datasets.map(item => <button key={item.id} onClick={() => useQuery(`SELECT *\nFROM ${sqlIdentifier(item.alias)}\nLIMIT 100;`)}><Table2 size={14} /><code>{item.alias}</code><small>{item.columns.length} {t('fields', '个字段')}</small></button>)}
      </div></details>
      {history.length > 0 && <details className="tool-details"><summary>{t('Query history', '查询历史')}</summary><div className="tool-sql-list">
        <p className="tool-caption">{t('History is stored in this browser and may contain sensitive values from your SQL text.', '查询历史保存在此浏览器中，SQL 文本可能包含敏感值。')}</p>
        <button onClick={clearHistory}><X size={14} />{t('Clear query history', '清除查询历史')}</button>
        {history.map((item, index) => {
          const timestamp = item.run_at ? new Date(item.run_at).toLocaleString() : t('Earlier query', '较早的查询')
          const revisions = item.sources.map(source => `${datasets.find(dataset => dataset.id === source.id)?.alias || t('dataset', '数据集')} r${source.revision}`).join(', ')
          return <button key={`${item.sql}-${index}`} onClick={() => useQuery(item.sql)}><History size={14} /><code>{item.sql.replace(/\s+/g, ' ')}</code><small>{timestamp}{revisions ? ` · ${revisions}` : ''}</small></button>
        })}
      </div></details>}
    </Section>
    {result && <Section title={t('Query results', '查询结果')} actions={<>
      <button disabled={action.busy || resultStale || !result.save_token} onClick={() => execute(true)}>{t('Save as dataset', '保存为数据集')}</button>
      <button disabled={action.busy || resultStale || !result.columns.length} onClick={exportQuery}><Download size={14} />{t('Export preview CSV', '导出预览 CSV')}</button>
      <button disabled={action.busy || resultStale || !usedSql} onClick={() => void exportFullQuery()}><Download size={14} />{t('Export full result CSV', '导出完整结果 CSV')}</button>
    </>}>
      {resultStale && <p className="error-banner" role="status">{t('The SQL text, precision option or an input dataset changed. This is the previous preview; run the query again before saving or exporting.', 'SQL 内容、精度选项或输入数据集已变化。当前是上一次预览，请重新运行后再保存或导出。')}</p>}
      {usedSubmicrosecondLoss && <p className="error-banner" role="status">{t('This query was allowed to use inputs that may lose sub-microsecond precision in SQL. Review the affected fields and calculations before using this result.', '本次查询已允许输入在 SQL 中发生微秒以下的精度损失。使用结果前请核对受影响字段和计算。')}</p>}
      {Boolean(result.excluded_fields?.length) && <div className="error-banner" role="status"><p>{t('These input fields were excluded from SQL and from SELECT *. CSV files do not include this notice; tell the recipient.', '以下输入字段已从 SQL 和 SELECT * 中排除。CSV 文件不含此说明，交接时请告知接收方。')}</p><ul>
        {result.excluded_fields?.map(entry => <li key={entry.alias}>{entry.alias} · {entry.fields.join('、')}{entry.omitted > 0 && ` · ${t(`${entry.omitted} more fields`, `另有 ${entry.omitted} 个字段`)}`}{entry.names_truncated && ` · ${t('Some names are shortened', '部分名称已截短')}`}</li>)}
      </ul></div>}
      <details className="tool-details"><summary>{t('SQL used for this preview', '本次预览使用的 SQL')}</summary><pre className="tool-sql-preview-query" tabIndex={0} role="region" aria-label={t('Executed SQL', '已执行的 SQL')}>{usedSql}</pre></details>
      {sources.length > 0 && <p className="tool-caption">{t('Input revisions', '输入版本')}：{sources.map(source => `${datasets.find(item => item.id === source.id)?.alias ?? source.id} · ${t('revision', '版本')} ${source.revision}`).join('；')}</p>}
      <label className="tool-checkbox"><input type="checkbox" checked={formulaSafe} onChange={event => setFormulaSafe(event.target.checked)} />{t('Protect spreadsheet formula-like text in full CSV export (adds apostrophes)', '完整 CSV 导出时保护类似公式的文本（会添加单引号）')}</label>
      {result.truncated && <p className="tool-caption" role="status">
        {result.truncation_reason === 'size_limit'
          ? t('The preview reached its size limit and shows only the rows that fit.', '结果达到预览大小上限，仅显示能容纳的行。')
          : t('The preview reached its row limit.', '结果达到预览行数上限。')}{' '}
        {t('Export the full CSV to download the complete result within the export limits.', '可用「导出完整结果 CSV」下载导出限额内的全部结果。')}
      </p>}
      {!result.truncated && !result.save_token && <p className="tool-caption" role="status">{t('This preview is too large to save in memory. Narrow the query or export the full result.', '此预览过大，无法在内存中保存为数据集；请缩小查询范围或导出完整结果。')}</p>}
      <p className="tool-caption">{t('Full export runs the query again against the same source revisions. Functions such as random() can produce different values. Use ORDER BY with a unique tie-breaker when the output order or a LIMIT must be repeatable.', '完整导出会基于相同来源版本重新执行查询。random() 等函数可能产生不同的值。需要重现输出顺序或 LIMIT 结果时，请用 ORDER BY 和唯一字段确定排序。')}</p>
      <p className="tool-caption">{t('CSV represents non-finite numbers and binary values as text. Preview CSV leaves formula-like text unchanged; full CSV uses the selected protection setting.', 'CSV 将非有限数值和二进制值表示为文本。预览 CSV 不修改类似公式的文本；完整 CSV 使用上方选择的保护设置。')}</p>
      <DataTable t={t} result={{...result, rows: previewRows ?? [], truncated: false, total: undefined}} />
      {result.rows.length > pageSize && <div className="tool-actions">
        <button disabled={previewPage === 0} onClick={() => setPreviewPage(page => page - 1)}>{t('Previous page', '上一页')}</button>
        <span role="status">{t(
          `Rows ${pageStart + 1}–${Math.min(pageStart + pageSize, result.rows.length)} of ${result.rows.length} in preview`,
          `显示预览的第 ${pageStart + 1}–${Math.min(pageStart + pageSize, result.rows.length)} 行，共 ${result.rows.length} 行`,
        )}</span>
        <button disabled={pageStart + pageSize >= result.rows.length} onClick={() => setPreviewPage(page => page + 1)}>{t('Next page', '下一页')}</button>
      </div>}
    </Section>}
  </>
}

function projectedPipelineInputs(dataset: ToolDataset, steps: Step[], datasets: ToolDataset[]): ToolDataset[] {
  let columns = [...dataset.columns]
  const inputs = [dataset]
  const byId = new Map(datasets.map(item => [item.id, item]))
  for (const step of steps) {
    if (step.op === 'rename' && step.target) {
      columns = columns.map(column => column.name === step.column ? { ...column, name: String(step.target) } : column)
    }
    if (step.op === 'drop') {
      const removed = strings(step.columns)
      columns = columns.filter(column => !removed.includes(column.name))
    }
    if (step.op === 'merge_fields' || step.op === 'split') {
      const outputs = step.op === 'merge_fields' ? [String(step.target || '')] : strings(step.targets ?? step.columns)
      columns = [...columns, ...outputs.filter(name => name && !columns.some(column => column.name === name)).map(name => ({ name, dtype: 'String' }))]
    }
    const secondaryId = step.other_id ?? step.other
    const secondary = typeof secondaryId === 'string' ? byId.get(secondaryId) : undefined
    if (secondary && step.op === 'append') {
      const names = new Set(columns.map(column => column.name))
      columns = [...columns, ...secondary.columns.filter(column => !names.has(column.name))]
    }
    if (secondary && step.op === 'join' && step.how !== 'semi' && step.how !== 'anti') {
      const leftKeys = step.how === 'cross' ? [] : strings(step.keys)
      const explicitRightKeys = strings(step.right_keys)
      const rightKeys = new Set(leftKeys.length && explicitRightKeys.length ? explicitRightKeys : leftKeys)
      // Coalescing keeps right keys for a right join, and left keys for the other keyed joins.
      const left = step.how === 'right' ? columns.filter(column => !leftKeys.includes(column.name)) : columns
      const leftNames = new Set(left.map(column => column.name))
      const right = secondary.columns.filter(column => step.how === 'right' || !rightKeys.has(column.name))
        .map(column => leftNames.has(column.name) ? {...column, name: column.name + '_right'} : column)
      columns = [...left, ...right.filter(column => !leftNames.has(column.name))]
    }
    inputs.push({...dataset, columns})
  }
  return inputs
}

function KeyEditReview({report, t}: {report?: CleanReport; t: Msg}) {
  const edits = report?.steps?.flatMap((step, index) => step.stats?.edit_by_key ? [[index + 1, step.stats.edit_by_key] as const] : [])
  if (!edits?.length) return null
  const value = (cell: unknown) => cell === null ? t('Null', '空值') : cell === '' ? t('Empty string', '空字符串') : String(cell)
  return <div className="tool-key-edits">
    <h3>{t('Edits by key', '按键修订')}</h3>
    <DataTable t={t} result={{
      columns: [t('Step', '步骤'), t('Record key', '记录键'), t('Record at this step', '本步记录序号'), t('Field', '字段'), t('Before', '旧值'), t('After', '新值')],
      rows: edits.map(([index, edit]) => [index, Object.entries(edit.match).map(([field, key]) => `${field} = ${value(key)}`).join(' · '),
        edit.record, edit.column, value(edit.before), value(edit.after)]),
    }} />
  </div>
}

function Pipeline({ dataset, datasets, lang, onDataset, onNotice, orderExercise, onVerifyDelivery, t }: Context) {
  const [steps, setSteps] = useState<Step[]>([])
  const [rules, setRules] = useState<Rule[]>([])
  const [profile, setProfile] = useState(true)
  const [minimumScore, setMinimumScore] = useState<number>()
  const [format, setFormat] = useState('')
  const [template, setTemplate] = useState<Pick<PipelineConfig, 'input' | 'input_options' | 'weights' | 'selection' | 'output'>>({})
  const [inputOptionsText, setInputOptionsText] = useState('{}')
  const [inputOptionsError, setInputOptionsError] = useState('')
  const inputOptionsDirty = inputOptionsText !== JSON.stringify(template.input_options ?? {}, null, 2)
  const [cancellable, setCancellable] = useState(true)
  const [reviewed, setReviewed] = useState('')
  const [result, setResult] = useState<ChangeResult>()
  const [textEditor, setTextEditor] = useState<string>()
  const [orderTemplate, setOrderTemplate] = useState(false)
  const [notice, setNotice] = useState('')
  const [jobProgress, setJobProgress] = useState<PipelineJob>()
  const [previewVersions, setPreviewVersions] = useState<ChangeResult['input_versions']>()
  const [pipelinePreviewToken, setPipelinePreviewToken] = useState<string>()
  const taskId = useRef('')
  const [taskMissing, setTaskMissing] = useState(false)
  const awaitingTask = useRef(false)
  const previewOperation = useRef('')
  const cancelRequested = useRef(false)
  const file = useRef<HTMLInputElement>(null)
  const deliveryButton = useRef<HTMLButtonElement>(null)
  const action = useAction()
  const operationNames = Object.fromEntries(cleanOptions(t))
  const projectedInputs = useMemo(() => projectedPipelineInputs(dataset, steps, datasets), [dataset, datasets, steps])
  const projectedOutput = projectedInputs[steps.length]
  const config: PipelineConfig = {
    ...template, version: 1, steps: steps.map(step => {
      const cleaned = cleanStep(step)
      const other = datasets.find(item => item.id === step.other_id)
      return other ? { ...cleaned, binding: other.alias } : cleaned
    }), rules, profile, minimum_score: minimumScore,
    output: format ? { ...template.output, format, path: template.output?.format === format ? template.output.path : `processed.${format}` } : undefined,
  }
  const secondaryRevisions = config.steps.flatMap(step => {
    if (step.op !== 'append' && step.op !== 'join') return []
    const other = datasets.find(item => item.id === step.other_id)
    return other ? [[other.id, other.revision]] : [[step.other_id, null]]
  })
  const signature = JSON.stringify([dataset.revision, secondaryRevisions, config])
  const hasUnappliedStepInputOptions = config.steps.some(step => step.input_options_pending === true)
  const invalidOutputPath = Boolean(format && !config.output?.path.trim())
  async function followPipelineJob(id: string, signal: AbortSignal) {
    while (!signal.aborted) {
      const response = await fetch(`/api/pipeline-jobs/${id}`, {signal})
      if (!response.ok) {
        if (response.status === 404) {
          setTaskMissing(true)
          throw new Error(t('Task not found yet. The original request may still be starting; check again and review workspace task history before forgetting it.', '暂未找到任务。原请求可能仍在启动；请再次检查，并在清除记录前查看工作区任务历史。'))
        }
        throw new Error(await responseError(response))
      }
      setTaskMissing(false)
      const job = await response.json() as PipelineJob
      setJobProgress(job)
      if (job.state === 'succeeded' && job.phase === 'complete; task status could not be saved') {
        setNotice(t('The data was saved, but task status could not be saved. Check workspace storage; the task can be recovered after restarting.', '数据已保存，但任务状态未能保存。请检查工作区存储；重启后可根据历史恢复任务。'))
      }
      if (['succeeded', 'failed', 'cancelled'].includes(job.state)) return job
      await new Promise(resolve => setTimeout(resolve, 300))
    }
    return undefined
  }

  function rememberTask(id: string) {
    const previous = taskId.current
    taskId.current = id
    trackPipelineTask(browserTaskStore('sessionStorage'), browserTaskStore('localStorage'), dataset.id, Boolean(orderExercise), previous, id)
  }

  async function finishTask(id: string, signal: AbortSignal) {
    const job = await followPipelineJob(id, signal)
    if (!job) return undefined
    if (job.state === 'succeeded' && job.result?.dataset?.id !== dataset.id) {
      rememberTask('')
      if (orderExercise) forgetCompletedExercise(browserTaskStore('localStorage'), dataset.id, id)
      throw new Error(t('The saved task belongs to a different dataset or its result is unavailable.', '保存的任务属于其他数据集或其结果不可用。'))
    }
    if (orderExercise && job.state === 'succeeded' && job.result?.dataset && job.result.delivery_task === id) {
      const saved = saveCompletedExercise(browserTaskStore('localStorage'), dataset.id,
        {id, revision: job.result.dataset.revision, created_at: job.created_at})
      if (!saved) taskId.current = '' // Preserve the session pointer when persistent storage is unavailable.
      else rememberTask('')
    } else {
      rememberTask('')
    }
    if (job.state === 'failed') throw new Error(job.error || t('Pipeline failed.', '流水线失败。'))
    if (job.state === 'cancelled') {
      setNotice(job.error || t('Pipeline cancelled.', '流水线已取消。'))
      return undefined
    }
    return job.result
  }

  function load(details: string, defaultParquet = false) {
    try {
      const config: unknown = JSON.parse(details)
      if (!config || typeof config !== 'object' || !('version' in config && config.version === 1) || !('steps' in config && Array.isArray(config.steps)) || !config.steps.every(step => step && typeof step === 'object' && typeof step.op === 'string')) {
        throw new Error(t('A pipeline needs version 1 and a steps array.', '流水线需要版本号 1 和步骤数组。'))
      }
      const imported = config as PipelineConfig
      if (imported.input_options !== undefined) parseImportOptions(JSON.stringify(imported.input_options))
      for (const step of imported.steps) {
        if (step.input_options !== undefined) parseImportOptions(JSON.stringify(step.input_options))
      }
      const rawOutput = imported.output as PipelineConfig['output'] | string
      const output = typeof rawOutput === 'string' ? { path: rawOutput, format: rawOutput.split('.').pop()?.toLowerCase() || '' } : rawOutput
      const importedFormat = output?.format || output?.path?.split('.').pop()?.toLowerCase() || (defaultParquet ? 'parquet' : '')
      if (importedFormat && !outputFormats.some(([id]) => id === importedFormat)) throw new Error(t('The template specifies an unsupported output format.', '模板指定的输出格式不受支持。'))
      if (imported.rules && (!Array.isArray(imported.rules) || !imported.rules.every(rule => typeof rule?.type === 'string' && typeof rule?.column === 'string'))) throw new Error(t('Each quality rule needs a type and column.', '每条质量规则都需要类型和字段。'))
      setSteps(imported.steps.map(step => {
        if (['trim', 'lower', 'upper', 'strip_special'].includes(step.op)) {
          return { ...step, op: 'text', method: step.op, columns: step.columns ?? (step.column ? [step.column] : []) }
        }
        if (step.op === 'append' || step.op === 'join') {
          const bound = datasets.find(item => item.id === step.other_id)
            || datasets.find(item => item.alias === step.binding || item.name === step.binding || item.name === step.source || item.alias === step.source)
          const normalized = step.op === 'join' && step.how === 'outer' ? {...step, how: 'full'} : step
          return bound ? { ...normalized, other_id: bound.id, binding: bound.alias } : normalized
        }
        return step
      }))
      const { input, input_options, weights, selection } = imported
      setTemplate({ input, input_options, weights, selection, output: output?.path ? { ...output, format: importedFormat } : undefined })
      setInputOptionsText(JSON.stringify(input_options ?? {}, null, 2))
      setInputOptionsError('')
      setRules(imported.rules || [])
      setProfile(imported.profile === true)
      setMinimumScore(imported.minimum_score)
      setFormat(importedFormat)
      setReviewed('')
      setPreviewVersions(undefined)
      setResult(undefined)
      setTextEditor(undefined)
      setOrderTemplate(false)
      setNotice('')
    } catch (error) {
      setNotice(localizeError(error instanceof Error ? error.message : String(error), lang))
    }
  }

  function changeStep(index: number, next: Step) {
    const projected = projectedInputs[index]
    setSteps(steps.map((current, i) => i !== index ? current : current.op === next.op ? next : defaultStep(next.op, projected)))
  }

  function reorder(index: number, delta: number) {
    const next = [...steps]
    const other = index + delta
    ;[next[other], next[index]] = [next[index], next[other]]
    setSteps(next)
  }

  async function run(preview: boolean) {
    if (taskId.current) return
    setCancellable(true)
    setNotice('')
    const { steps, version, rules, weights, profile, minimum_score, output } = config
    setJobProgress(undefined)
    cancelRequested.current = false
    if (preview) {
      setReviewed('')
      setPreviewVersions(undefined)
    }
    const response = await action.run(async signal => {
      // Keep the short task-creation request alive so an abort always has a task ID to cancel.
      awaitingTask.current = !preview
      const operationId = preview ? crypto.randomUUID().replaceAll('-', '') : undefined
      const id = preview ? '' : crypto.randomUUID().replaceAll('-', '')
      previewOperation.current = operationId ?? ''
      const path = toolPath(dataset, 'pipeline')
      const input = {
        steps, preview, operation_id: operationId, task_id: id || undefined, revision: dataset.revision, input_versions: preview ? undefined : previewVersions, preview_token: preview ? undefined : pipelinePreviewToken,
        options: { version, rules, weights, profile, minimum_score, output },
      }
      if (preview) {
        const completed = await api<ChangeResult>(path, signal, input).finally(() => {
          if (previewOperation.current === operationId) previewOperation.current = ''
        })
        setPreviewVersions(completed.input_versions)
        setPipelinePreviewToken(completed.preview_token)
        return completed
      }
      rememberTask(id)
      const response = await fetch('/api' + path, {
        method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(input),
      }).finally(() => {
        awaitingTask.current = false
      })
      if (!response.ok) {
        if (response.status >= 400 && response.status < 500) rememberTask('')
        throw new Error(await responseError(response))
      }
      if (signal.aborted) return undefined
      if (cancelRequested.current) {
        const cancelResponse = await fetch(`/api/pipeline-jobs/${id}`, { method: 'DELETE' })
        if (!cancelResponse.ok) setNotice(await responseError(cancelResponse))
      }
      try {
        return await finishTask(id, signal)
      } finally {
        if (signal.aborted) setJobProgress(undefined)
      }
    })
    if (!response) return
    setResult(response)
    setReviewed(preview ? signature : '')
    if (response.dataset) {
      if (response.dataset.revision >= dataset.revision) onDataset(response.dataset)
      onNotice?.(t('Pipeline applied.', '已应用流水线。'))
    }
  }

  function portableConfig() {
    return {
      ...config,
      steps: config.steps.map(step => {
        const { other_id: _workspaceId, input_options_pending: _pendingOptions, ...portable } = step
        const other = datasets.find(item => item.id === step.other_id)
        return other ? { ...portable, binding: other.alias } : portable
      }),
    }
  }

  async function cancelPipeline() {
    const previewId = previewOperation.current
    if (previewId) {
      try {
        const response = await fetch(`/api/pipeline-previews/${previewId}`, {method: 'DELETE'})
        if (previewOperation.current !== previewId) return
        if (!response.ok) { setNotice(await responseError(response)); return }
        action.cancel()
      } catch {
        if (previewOperation.current === previewId) setNotice(t('Cancellation could not be sent. Try again.', '未能发送取消请求，请重试。'))
      }
      return
    }
    if (!taskId.current && !awaitingTask.current) {
      action.cancel()
      return
    }
    cancelRequested.current = true
    const id = taskId.current
    if (awaitingTask.current || !id) return
    try {
      const response = await fetch(`/api/pipeline-jobs/${id}`, { method: 'DELETE' })
      if (taskId.current !== id) return
      setNotice(response.ok
        ? t('Cancellation requested. The task will stop at the next safe step boundary.', '已请求取消，任务会在下一个安全步骤边界停止。')
        : await responseError(response))
    } catch {
      if (taskId.current === id) setNotice(t('Cancellation could not be sent. Try again.', '未能发送取消请求，请重试。'))
    }
  }

  async function resumeTask(id: string) {
    const response = await action.run(signal => finishTask(id, signal))
    if (!response) return
    setResult(response)
    setReviewed('')
    if (response.dataset && response.dataset.revision >= dataset.revision) onDataset(response.dataset)
  }

  async function fetchOrderTemplate(signal: AbortSignal) {
    const response = await fetch('/api/examples/seven-orders/import_edge_cases.pipeline.json', {signal})
    if (!response.ok) throw new Error(await responseError(response))
    return response.text()
  }

  async function loadOrderExercise() {
    const text = await action.run(fetchOrderTemplate)
    if (text !== undefined) load(text, true)
  }

  useEffect(() => {
    const storedId = findPipelineTask(browserTaskStore('sessionStorage'), browserTaskStore('localStorage'), dataset.id, Boolean(orderExercise))
    if (storedId) {
      taskId.current = storedId
      void resumeTask(storedId)
    } else if (orderExercise) {
      void loadOrderExercise()
    }
    return () => action.cancel()
  }, [dataset.id])

  async function exportResult() {
    const output = result?.dataset
    const policy = result?.output_policy
    if (!output || !policy) return
    const settings = typeof policy === 'string' ? { format: policy.split('.').pop()?.toLowerCase() } : policy
    if (!settings.format) return
    setCancellable(true)
    await action.run(signal => download(toolPath(output, 'export'), {
      format: settings.format, revision: output.revision,
      ...('encoding' in settings && settings.encoding ? { encoding: settings.encoding } : {}),
      ...('delimiter' in settings && settings.delimiter ? { delimiter: settings.delimiter } : {}),
      ...('allow_lossy' in settings && settings.allow_lossy ? { allow_lossy: true } : {}),
      ...('formula_safe' in settings && settings.formula_safe ? { formula_safe: true } : {}),
    }, signal, `${output.alias}.${settings.format}`))
  }

  async function exportDelivery(task: string) {
    setCancellable(true)
    await action.run(signal => downloadPrepared(`/pipeline-jobs/${task}/delivery`, '/convert/downloads', {}, signal))
  }

  function updateOutput(changes: Partial<OutputPolicy>) {
    setTemplate(current => ({ ...current, output: { ...current.output, path: config.output?.path ?? `processed.${format}`, format, ...changes } }))
  }

  const currentResult = result?.dataset || reviewed === signature ? result : undefined
  const deliveryTask = currentResult?.delivery_task
  const historicalResult = Boolean(currentResult?.dataset && currentResult.dataset.revision !== dataset.revision)
  useEffect(() => {
    if (orderExercise && deliveryTask) deliveryButton.current?.focus()
  }, [orderExercise, deliveryTask])
  return <>
    <Section title={t('Pipeline template', '流水线模板')} actions={<>
      <input ref={file} type="file" accept=".json,application/json" hidden onChange={async event => { const selected = event.target.files?.[0]; event.target.value = ''; if (selected) { try { load(await selected.text()) } catch (error) { setNotice(String(error)) } } }} />
      <button disabled={action.busy} onClick={() => file.current?.click()}><Upload size={14} />{t('Load JSON', '载入 JSON')}</button>
      <button disabled={action.busy || inputOptionsDirty || hasUnappliedStepInputOptions} onClick={() => { setNotice(''); setOrderTemplate(false); setTextEditor(JSON.stringify(portableConfig(), null, 2)) }}><FileJson size={14} />{t('Edit JSON', '编辑 JSON')}</button>
      <button disabled={action.busy || textEditor !== undefined || inputOptionsDirty || hasUnappliedStepInputOptions} onClick={async () => {
        const text = await action.run(fetchOrderTemplate)
        if (text !== undefined) { setNotice(''); setOrderTemplate(true); setTextEditor(text) }
      }}>{t('Review order exercise template', '查看订单演练模板')}</button>
      <button disabled={inputOptionsDirty || hasUnappliedStepInputOptions} onClick={() => saveJSON(portableConfig(), 'pipeline.json')}><Download size={14} />{t('Save JSON', '保存 JSON')}</button>
      <button disabled={action.busy} onClick={async () => { const schema = await action.run(signal => api<Record<string, unknown>>('/pipeline/schema', signal)); if (schema) saveJSON(schema, 'pipeline-v1.schema.json') }}><Download size={14} />{t('Download schema', '下载规范')}</button>
    </>}>
      <details className="tool-details tool-import-options">
        <summary>{t('Primary input settings · optional', '主输入解析设置（可选）')}</summary>
        <p className="tool-caption">{t('Saved for CLI reruns. The active workbench dataset has already been imported, so import it with the same settings before running the pipeline here.', '这些设置会保存给 CLI 重跑使用。当前工作区数据集已导入；如要在工作台运行，请先使用相同设置重新导入。')} <code>{'{"column_types":{"order_id":"text"}}'}</code></p>
        <Field label={t('Input options JSON', '输入解析选项 JSON')}><textarea rows={5} value={inputOptionsText} spellCheck={false} onChange={event => setInputOptionsText(event.target.value)} /></Field>
        <div className="tool-actions">{inputOptionsDirty && <small>{t('Settings changed; apply them to include them in the template.', '设置有变更；请先应用后再保存到模板。')}</small>}<button onClick={() => {
          try {
            const options = parseImportOptions(inputOptionsText)
            setTemplate(current => ({ ...current, input_options: Object.keys(options).length ? options : undefined }))
            setInputOptionsError('')
          } catch (error) { setInputOptionsError(localizeError(error instanceof Error ? error.message : String(error), lang)) }
        }}>{t('Apply input settings', '应用解析设置')}</button></div>
        {inputOptionsError && <p className="tool-error" role="alert">{inputOptionsError}</p>}
      </details>
      {textEditor !== undefined && <div className="tool-json-editor">
        {orderTemplate && <p role="status">{t('The exercise finds order 00125 by its key and checks that its amount and date are null before editing. Using the template replaces the current pipeline settings.', '演练按订单号定位 00125，并核对金额和日期均为空值后才修订。使用此模板会替换当前流水线设置。')}</p>}
        <Field label={t('Pipeline JSON', '流水线 JSON')}><textarea rows={12} value={textEditor} onChange={e => setTextEditor(e.target.value)} spellCheck={false} /></Field>
        <div className="tool-actions">
          <button onClick={() => { setTextEditor(undefined); setOrderTemplate(false); setNotice('') }}>{t('Close editor', '关闭编辑器')}</button>
          <button className="primary" onClick={() => load(textEditor)}>{t('Use this template', '使用此模板')}</button>
        </div>
      </div>}
      {notice && <p className="tool-error" role="alert">{notice}</p>}
      <div className="tool-steps">
        {steps.map((step, index) => <details className="tool-step" key={index}>
          <summary>
            <span><span className="tool-step-index">{index + 1}</span>{step.op === 'edit_by_key' ? t('Edit by key', '按键编辑') : operationNames[step.op] || step.op}</span>
          </summary>
          <div className="tool-actions tool-step-actions">
            <button aria-label={t('Move up', '上移')} title={t('Move up', '上移')} disabled={index === 0} onClick={() => reorder(index, -1)}><ArrowUp size={14} /></button>
            <button aria-label={t('Move down', '下移')} title={t('Move down', '下移')} disabled={index === steps.length - 1} onClick={() => reorder(index, 1)}><ArrowDown size={14} /></button>
            <button aria-label={t('Remove step', '删除步骤')} title={t('Remove step', '删除步骤')} onClick={() => setSteps(steps.filter((_, i) => i !== index))}><X size={14} /></button>
          </div>
          {operationNames[step.op] ? <StepForm step={step} dataset={projectedInputs[index]} datasets={datasets} t={t} onChange={next => changeStep(index, next)} /> : <pre className="tool-step-json">{JSON.stringify(step, null, 2)}</pre>}
        </details>)}
      </div>
      {!steps.length && !currentResult?.dataset && (orderExercise
        ? <button disabled={action.busy} onClick={() => void loadOrderExercise()}>{t('Load exercise template', '载入演练模板')}</button>
        : <p className="tool-caption">{t('Add ordered processing steps or load an existing template.', '添加顺序执行的处理步骤，或载入已有模板。')}</p>)}
      <button onClick={() => setSteps([...steps, defaultStep('deduplicate', projectedOutput)])}><Plus size={15} />{t('Add step', '添加步骤')}</button>
    </Section>
    <Section title={t('Validation and output', '验证与输出')}>
      <RuleEditor rules={rules} setRules={setRules} dataset={projectedOutput} t={t} />
      <div className="tool-form tool-pipeline-output">
        <Field label={t('Output format', '输出格式')}><Select value={format} onChange={next => { setFormat(next); if (!['csv', 'tsv'].includes(next)) setTemplate(current => current.output ? { ...current, output: { ...current.output, formula_safe: undefined, delimiter: undefined } } : current) }} options={outputFormats} placeholder={t('Keep in workspace', '保留在工作区')} /></Field>
        <label className="tool-checkbox"><input type="checkbox" checked={profile} onChange={e => setProfile(e.target.checked)} />{t('Generate statistics report', '生成统计报告')}</label>
        <Field label={t('Minimum quality score · optional', '最低质量分 · 可选')}><input type="number" min={0} max={100} step={1} value={minimumScore ?? ''} onChange={event => setMinimumScore(numberInput(event.target.value))} /></Field>
      </div>
      {format && <details className="tool-details"><summary>{t('Output settings', '输出设置')}</summary>
        <p className="tool-caption">{t('The path is used by the CLI. The workbench downloads through your browser.', '路径用于 CLI；工作台通过浏览器下载。')}</p>
        <div className="tool-form">
          <Field label={t('CLI output path', 'CLI 输出路径')}><input value={config.output?.path || ''} onChange={event => updateOutput({path: event.target.value})} /></Field>
          {['csv', 'tsv', 'json', 'jsonl'].includes(format) && <Field label={t('Encoding', '编码')}><input value={config.output?.encoding || ''} placeholder="UTF-8" onChange={event => updateOutput({encoding: event.target.value || undefined})} /></Field>}
          {['csv', 'tsv'].includes(format) && <Field label={t('Delimiter', '分隔符')}><input maxLength={1} value={config.output?.delimiter || ''} onChange={event => updateOutput({delimiter: event.target.value || undefined})} /></Field>}
          {['csv', 'tsv'].includes(format) && <label className="tool-checkbox"><input type="checkbox" checked={config.output?.formula_safe === true} onChange={event => updateOutput({formula_safe: event.target.checked})} />{t('Protect spreadsheet formula-like text', '保护可能被表格软件当作公式执行的文本')}</label>}
          <label className="tool-checkbox"><input type="checkbox" checked={config.output?.allow_lossy === true} onChange={event => updateOutput({allow_lossy: event.target.checked})} />{t('Accept conversion warnings', '接受转换警告')}</label>
        </div>
      </details>}
      {currentResult && !currentResult.dataset && <>
        <p className="tool-caption" role="status">{t(`Preview of ${dataset.name}, revision ${dataset.revision}.`, `正在预览 ${dataset.name} 的版本 ${dataset.revision}。`)}</p>
        <KeyEditReview report={currentResult.report} t={t} />
      </>}
      <div className="tool-actions tool-footer">
        <button disabled={action.busy || Boolean(taskId.current) || invalidOutputPath || Boolean(orderExercise && !steps.length)} onClick={() => run(true)}>{t('Preview pipeline', '预览流水线')}</button>
        <button className="primary" disabled={action.busy || Boolean(taskId.current) || invalidOutputPath || reviewed !== signature || !previewVersions || !steps.length || currentResult?.quality_gate?.passed === false} onClick={() => run(false)}><Play size={15} />{t('Apply pipeline', '应用流水线')}</button>
        {taskId.current && !action.busy && <button onClick={() => void resumeTask(taskId.current)}>{t('Check previous task', '查询上一次任务')}</button>}
        {taskMissing && taskId.current && !action.busy && <button onClick={() => {
          if (!window.confirm(t('Forgetting this reference does not cancel the original request, which might still start. Check workspace task history before running another operation. Forget this reference?', '清除记录不会取消原请求，原任务仍可能启动。请在再次操作前检查工作区任务历史。是否清除这条记录？'))) return
          const id = taskId.current
          rememberTask('')
          if (orderExercise) forgetCompletedExercise(browserTaskStore('localStorage'), dataset.id, id)
          setTaskMissing(false); setJobProgress(undefined); action.clearError()
        }}>{t('Forget task reference', '清除任务记录')}</button>}
      </div>
      {taskMissing && taskId.current && <p className="tool-caption">{t('Unconfirmed task', '待确认任务')} · <code>{taskId.current}</code></p>}
      {invalidOutputPath && <p className="tool-error" role="alert">{t('Enter a CLI output path.', '请输入 CLI 输出路径。')}</p>}
      <Status action={action} t={t} cancellable={cancellable && jobProgress?.state !== 'committing'} onCancel={cancelPipeline} />
      {action.busy && jobProgress && <p className="tool-caption" role="status">{t('Task progress', '任务进度')} · {jobProgress.progress}% · {pipelinePhase(jobProgress.phase, t)}</p>}
    </Section>
    {currentResult && <Section title={t('Pipeline result', '流水线结果')} actions={<>
      <button onClick={() => saveJSON({ report: currentResult.report, quality: currentResult.quality, profile: currentResult.profile, output_policy: currentResult.output_policy }, 'pipeline-report.json')}><Download size={14} />{t('Export report', '导出报告')}</button>
      {currentResult.dataset && currentResult.output_policy && <button disabled={action.busy || historicalResult} onClick={exportResult}><Download size={14} />{t('Export data', '导出数据')}</button>}
      {deliveryTask && <button ref={deliveryButton} disabled={action.busy} onClick={() => void exportDelivery(deliveryTask)}><Download size={14} />{t('Download delivery ZIP', '下载交付 ZIP')}</button>}
      {deliveryTask && onVerifyDelivery && <button onClick={event => onVerifyDelivery(event.currentTarget)}><ShieldCheck size={14} />{t('Verify delivery ZIP', '核验交付 ZIP')}</button>}
    </>}>
      {currentResult.dataset && <>
        {historicalResult && <p role="status">{t('This result is from an earlier dataset revision. The delivery ZIP can be recovered if its original snapshot is still retained.', '此结果来自数据集的较早版本。如果原始快照仍被保留，可找回交付 ZIP。')}</p>}
        <p className="tool-caption" role="status">{t(
          `Saved ${currentResult.dataset.name}, revision ${currentResult.dataset.revision} · ${currentResult.dataset.rows.toLocaleString()} rows.`,
          `已保存 ${currentResult.dataset.name} 的版本 ${currentResult.dataset.revision} · ${currentResult.dataset.rows.toLocaleString()} 行。`,
        )}</p>
        <KeyEditReview report={currentResult.report} t={t} />
      </>}
      <ObjectTable value={currentResult.report} t={t} />
      {currentResult.output_policy && <><p className="tool-caption">{t('Output settings saved with this run; the browser chooses the download location.', '以下输出设置随本次运行保存；下载位置由浏览器选择。')}</p><ObjectTable value={currentResult.output_policy} t={t} /></>}
      {currentResult.preview && <DataTable result={currentResult.preview} t={t} />}
      {currentResult.quality && <QualitySummary result={currentResult.quality} t={t} />}
      {currentResult.quality_gate && <ObjectTable value={currentResult.quality_gate} t={t} />}
      {currentResult.profile && <ProfileTable profile={currentResult.profile} t={t} />}
    </Section>}
  </>
}

const toolViews = {
  clean: Clean, cleaning: Clean, quality: Quality, analysis: Analysis, analyze: Analysis, analytics: Analysis,
  charts: ChartView, visualise: ChartView, visualize: ChartView, visualization: ChartView, chart: ChartView,
  convert: Convert, conversion: Convert, compare: Compare, diff: Compare, sql: SQL, pipeline: Pipeline,
}

export default function Tools({ view, dataset, lang, ...props }: Props) {
  const t: Msg = (en, zh) => lang === 'zh' ? zh : en
  const View = toolViews[view as keyof typeof toolViews]
  return <div className="tool">
    {dataset && View ? <View key={View === SQL ? 'sql' : dataset.id} dataset={dataset} lang={lang} t={t} {...props} /> : <Empty t={t} />}
  </div>
}
