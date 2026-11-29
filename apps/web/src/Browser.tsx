import { useCallback, useEffect, useId, useLayoutEffect, useMemo, useRef, useState, type FormEvent, type KeyboardEvent as ReactKeyboardEvent } from 'react'
import { defaultRangeExtractor, useVirtualizer, type Range } from '@tanstack/react-virtual'
import {
  ArrowDown, ArrowUp, ArrowUpDown, ChevronLeft, ChevronRight, Columns3, FileSearch, Filter,
  LoaderCircle, Pin, Plus, Search, X,
} from 'lucide-react'
import { display, request, type Column, type Dataset, type Lang, type Page } from './client'
import { wrapDialogTab } from './dialogKeyboard'

type FilterItem = {column: string; op: string; value: string}
type GridPosition = {row: number; column: string}
type RowQuery = {revision: number; offset: number; limit: number; search: string; filters: FilterItem[]; sort?: string; descending?: boolean}
export type CellReview = {dataset: string; revision: number; row: number; column: string; value: unknown}
type Props = {
  dataset: Dataset; lang: Lang; hidden: string[]; pinned: string[]; selected: string;
  onDataset: (item: Dataset) => void; onColumns: (trigger: HTMLButtonElement) => void; onSelect: (name: string) => void;
  onReview: (cell: CellReview | undefined) => void;
  inspectorId?: string;
  onNotice: (text: string) => void;
  target?: {row: number; column: string | null; revision: number};
  filterTarget?: {dataset: string; revision: number; column: string; op: string};
}
const PAGE_SIZE = 150
const ROW_NUMBER_WIDTH = 50
const COLUMN_OVERSCAN = 216
const COLUMN_BATCH = 16

function firstColumnEndingAfter(ends: number[], offset: number) {
  let first = 0
  let last = ends.length
  while (first < last) {
    const middle = Math.floor((first + last) / 2)
    if (ends[middle] <= offset) first = middle + 1
    else last = middle
  }
  return first
}

export function typeMark(dtype: string) {
  if (/^(U?Int|Float|Decimal)/.test(dtype)) return '#'
  if (/^Date|Time/.test(dtype)) return '◷'
  if (dtype === 'Boolean') return '✓'
  if (/^(Struct|List|Array)/.test(dtype)) return '{}'
  return 'Aa'
}

export default function Browser({dataset, lang, hidden, pinned, selected, onColumns, inspectorId, onDataset, onSelect, onReview, onNotice, target, filterTarget}: Props) {
  const t = (en: string, zh: string) => lang === 'zh' ? zh : en
  const [search, setSearch] = useState('')
  const [term, setTerm] = useState('')
  const [offset, setOffset] = useState(() => target && target.revision === dataset.revision ? Math.floor(target.row / PAGE_SIZE) * PAGE_SIZE : 0)
  const [sort, setSort] = useState<{name: string; descending: boolean}>()
  const [filters, setFilters] = useState<FilterItem[]>([])
  const [draft, setDraft] = useState<FilterItem[]>([])
  const [filterOpen, setFilterOpen] = useState(false)
  const [loaded, setLoaded] = useState<{page: Page; query: RowQuery}>()
  const [additional, setAdditional] = useState<{base: Page; fields: Set<string>; rows: Page['rows']}>()
  const [error, setError] = useState('')
  const [fieldError, setFieldError] = useState<{base: Page; fields: string[]; message: string}>()
  const [fieldRetry, setFieldRetry] = useState(0)
  const [editError, setEditError] = useState('')
  const [offscreenSave, setOffscreenSave] = useState<{row: number; revision: number}>()
  const [editing, setEditing] = useState<{row: number; column: Column; value: string; isNull: boolean}>()
  const [expanded, setExpanded] = useState<{row: number; column: Column; value: unknown}>()
  const [activeCell, setActiveCell] = useState<GridPosition>({row: 0, column: dataset.columns[0]?.name ?? ''})
  const [saving, setSaving] = useState(false)
  const [loading, setLoading] = useState(true)
  const [viewport, setViewport] = useState({left: 0, width: 960})
  const searchRef = useRef<HTMLInputElement>(null)
  const filterButton = useRef<HTMLButtonElement>(null)
  const filterForm = useRef<HTMLFormElement>(null)
  const container = useRef<HTMLDivElement>(null)
  const dialog = useRef<HTMLDialogElement>(null)
  const editValue = useRef<HTMLInputElement>(null)
  const editNull = useRef<HTMLInputElement>(null)
  const valueDialog = useRef<HTMLDialogElement>(null)
  const focusRequested = useRef(false)
  const focusAfterLoad = useRef<(GridPosition & {offset: number; sourceRow?: number}) | null>(null)
  const requestedFieldsRef = useRef<string[]>([])
  const instructions = useId()
  const filterId = useId()
  const dialogTitle = useId()
  const dialogDescription = useId()
  const searchInitialized = useRef(false)
  const targetHandled = useRef<typeof target>(undefined)
  const appliedFilterTarget = useRef<typeof filterTarget>(undefined)
  const {id, revision} = dataset
  const rowNumberWidth = Math.max(ROW_NUMBER_WIDTH, dataset.rows.toLocaleString().length * 7 + 14)
  const fieldNames = useMemo(() => new Set(dataset.columns.map(column => column.name)), [dataset.columns])
  const validSort = sort && fieldNames.has(sort.name) ? sort : undefined
  const query = useMemo<RowQuery>(() => ({
    revision, offset, limit: PAGE_SIZE, search: term, filters: filters.filter(item => fieldNames.has(item.column)),
    sort: validSort?.name, descending: validSort?.descending,
  }), [fieldNames, filters, offset, revision, term, validSort])
  const {columns, pinnedCount, starts, ends, gridWidth} = useMemo(() => {
    const hiddenNames = new Set(hidden)
    const pinnedNames = new Set(pinned)
    const fixed: Column[] = []
    const scrolling: Column[] = []
    for (const column of dataset.columns) {
      if (!hiddenNames.has(column.name)) (pinnedNames.has(column.name) ? fixed : scrolling).push(column)
    }
    const columns = [...fixed, ...scrolling]
    const starts: number[] = []
    const ends: number[] = []
    let gridWidth = rowNumberWidth
    for (const column of columns) {
      starts.push(gridWidth)
      gridWidth += Math.max(typeMark(column.dtype) === '#' ? 95 : 109, Math.min(216, column.name.length * 8 + 60))
      ends.push(gridWidth)
    }
    return {columns, pinnedCount: fixed.length, starts, ends, gridWidth}
  }, [dataset.columns, hidden, pinned, rowNumberWidth])
  const result = loaded?.page
  const shownOffset = loaded?.query.offset ?? offset
  const rows = result?.rows ?? []
  const total = result?.total ?? 0
  const activeRow = Math.min(activeCell.row, rows.length - 1)
  const activeColumnIndex = Math.max(0, columns.findIndex(column => column.name === activeCell.column))
  // Leave space to read a scrolling cell even if the saved pins exceed this viewport.
  const fixedCount = gridWidth <= viewport.width ? pinnedCount :
    Math.min(pinnedCount, firstColumnEndingAfter(ends, viewport.width - 95))
  const fixedWidth = ends[fixedCount - 1] ?? rowNumberWidth
  const firstVisible = firstColumnEndingAfter(ends, viewport.left + fixedWidth - COLUMN_OVERSCAN)
  const afterVisible = firstColumnEndingAfter(starts, viewport.left + viewport.width + COLUMN_OVERSCAN)
  const {renderedColumns, grid} = useMemo(() => {
    const indices = new Set<number>()
    for (let index = 0; index < fixedCount; index++) indices.add(index)
    if (columns.length) indices.add(activeColumnIndex)
    for (let index = firstVisible; index < afterVisible; index++) indices.add(index)

    // A single track stands in for each contiguous group outside the rendered window.
    const tracks = [`${rowNumberWidth}px`]
    let previousEnd = rowNumberWidth
    const renderedColumns = [...indices].sort((a, b) => a - b).map(index => {
      if (starts[index] > previousEnd) tracks.push(`${starts[index] - previousEnd}px`)
      const width = ends[index] - starts[index]
      const last = index === columns.length - 1
      const fixed = index < fixedCount
      tracks.push(last ? `minmax(${width}px, 1fr)` : `${width}px`)
      previousEnd = ends[index]
      return {column: columns[index], index, className: (fixed ? ' sticky-col' : '') + (last ? ' last-column' : ''),
        style: {gridColumn: tracks.length, left: fixed ? starts[index] : undefined}}
    })
    if (previousEnd < gridWidth) tracks.push(`${gridWidth - previousEnd}px`)
    return {renderedColumns, grid: tracks.join(' ')}
  }, [activeColumnIndex, afterVisible, columns, ends, firstVisible, fixedCount, gridWidth, rowNumberWidth, starts])
  const firstBatch = Math.floor(firstVisible / COLUMN_BATCH)
  const lastBatch = Math.floor((afterVisible - 1) / COLUMN_BATCH)
  const fixedBatch = Math.floor((fixedCount - 1) / COLUMN_BATCH)
  const activeBatch = Math.floor(activeColumnIndex / COLUMN_BATCH)
  const requestedFields = useMemo(() => {
    const batches = new Set([activeBatch])
    for (let batch = 0; batch <= fixedBatch; batch++) batches.add(batch)
    for (let batch = firstBatch; batch <= lastBatch; batch++) batches.add(batch)
    return [...batches].flatMap(batch => columns.slice(batch * COLUMN_BATCH, (batch + 1) * COLUMN_BATCH).map(column => column.name))
  }, [activeBatch, columns, firstBatch, fixedBatch, lastBatch])
  const initialFields = useMemo(() => new Set(result?.columns.map(column => column.name)), [result])
  const extra = additional?.base === result ? additional : undefined
  const missingFields = useMemo(() => requestedFields.filter(field => !initialFields.has(field)), [initialFields, requestedFields])
  const reviewColumn = columns[activeColumnIndex]?.name
  const reviewRow = result?.indices[activeRow]
  const reviewAvailable = reviewColumn !== undefined &&
    (initialFields.has(reviewColumn) || extra?.fields.has(reviewColumn))
  const reviewValue = reviewColumn === undefined ? undefined : initialFields.has(reviewColumn)
    ? rows[activeRow]?.[reviewColumn] : extra?.rows[activeRow]?.[reviewColumn]
  const currentRow = loaded?.query === query && !loading && activeRow >= 0 ? activeRow : -1
  useEffect(() => {
    onReview(currentRow >= 0 && reviewRow !== undefined && reviewColumn !== undefined && reviewAvailable
      ? {dataset: id, revision, row: reviewRow + 1, column: reviewColumn, value: reviewValue}
      : undefined)
    return () => onReview(undefined)
  }, [currentRow, id, onReview, revision, reviewAvailable, reviewColumn, reviewRow, reviewValue])
  const rangeExtractor = useCallback((range: Range) => {
    const indices = defaultRangeExtractor(range)
    if (activeRow < 0 || activeRow >= range.count || indices.includes(activeRow)) return indices
    return [...indices, activeRow].sort((left, right) => left - right)
  }, [activeRow])
  const virtualizer = useVirtualizer({
    count: rows.length, getScrollElement: () => container.current, estimateSize: () => 36, overscan: 12,
    scrollMargin: 37, scrollPaddingStart: 37, rangeExtractor,
    initialRect: {width: 960, height: 440},
  })

  useLayoutEffect(() => {
    requestedFieldsRef.current = requestedFields
  }, [requestedFields])

  useLayoutEffect(() => {
    const scroll = container.current
    if (!scroll) return
    const update = () => {
      const {scrollLeft: left, clientWidth: width} = scroll
      setViewport(current => left === current.left && width === current.width ? current : {left, width})
    }
    const observer = new ResizeObserver(update)
    observer.observe(scroll)
    scroll.addEventListener('scroll', update, {passive: true})
    update()
    return () => {
      observer.disconnect()
      scroll.removeEventListener('scroll', update)
    }
  }, [])

  useEffect(() => {
    if (!filterTarget || appliedFilterTarget.current === filterTarget) return
    appliedFilterTarget.current = filterTarget
    if (filterTarget.dataset !== id || filterTarget.revision !== revision) {
      onNotice(t('The dataset changed. Refresh the field profile before filtering.', '数据集已变化，请刷新字段画像后再筛选。'))
      return
    }
    const condition = {column: filterTarget.column, op: filterTarget.op, value: ''}
    setSearch(''); setTerm(''); setSort(undefined); setOffset(0)
    setFilters([condition]); setDraft([condition]); onSelect(filterTarget.column)
  }, [filterTarget, id, revision])

  useEffect(() => {
    if (!searchInitialized.current) { searchInitialized.current = true; return }
    const timer = setTimeout(() => {focusAfterLoad.current = null; setTerm(search); setOffset(0)}, 220)
    return () => clearTimeout(timer)
  }, [search])

  useEffect(() => {
    const controller = new AbortController()
    setLoading(true)
    setError('')
    const fields = new Set(requestedFieldsRef.current)
    const destination = focusAfterLoad.current
    if (destination?.offset === query.offset && fieldNames.has(destination.column)) fields.add(destination.column)
    if (target?.revision === query.revision && target.column !== null && fieldNames.has(target.column)) fields.add(target.column)
    request<Page>('/datasets/' + id + '/rows', {
      ...query, fields: [...fields],
    }, 'POST', controller.signal).then(page => {
      if (controller.signal.aborted) return
      const destination = focusAfterLoad.current
      if (offset && offset >= page.total) {
        if (destination?.offset === offset) destination.offset = 0
        setOffset(0)
        return
      }
      setLoaded({page, query})
      setAdditional(undefined)
      setFieldError(undefined)
      if (destination?.offset === offset) {
        focusAfterLoad.current = null
        const sourceIndex = destination.sourceRow === undefined ? -1 : page.indices.indexOf(destination.sourceRow)
        setOffscreenSave(destination.sourceRow !== undefined && sourceIndex < 0 ? {row: destination.sourceRow + 1, revision: query.revision} : undefined)
        focusRequested.current = container.current?.contains(document.activeElement) ?? false
        setActiveCell({row: sourceIndex < 0 ? destination.row : sourceIndex, column: destination.column})
      } else if (!container.current?.contains(document.activeElement)) {
        if (container.current) container.current.scrollTop = 0
        setActiveCell(current => current.row === -1 ? current : {...current, row: 0})
      } else {
        const focused = (document.activeElement as HTMLElement | null)?.dataset.cellIndex
        if (focused !== undefined && Number(focused) >= page.rows.length) focusRequested.current = true
      }
    }).catch((failure: Error) => {
      if (!controller.signal.aborted) {
        setError(failure.message)
        if (container.current?.contains(document.activeElement)) focusRequested.current = true
        focusAfterLoad.current = null
        setLoaded(undefined)
      }
    }).finally(() => {if (!controller.signal.aborted) setLoading(false)})
    return () => controller.abort()
  }, [fieldNames, id, offset, query, target])

  useEffect(() => {
    if (!offscreenSave) return
    if (revision !== offscreenSave.revision || (loaded?.query === query && loaded.page.indices.includes(offscreenSave.row - 1))) {
      setOffscreenSave(undefined)
    }
  }, [loaded, offscreenSave, query, revision])

  useEffect(() => {
    if (!result?.indices.length || loaded?.query !== query || missingFields.every(field => extra?.fields.has(field))) return
    const controller = new AbortController()
    setFieldError(undefined)
    request<Page>('/datasets/' + id + '/rows', {
      fields: missingFields, indices: result.indices, revision: query.revision,
    }, 'POST', controller.signal).then(page => {
      if (controller.signal.aborted) return
      setAdditional({base: result, fields: new Set(page.columns.map(column => column.name)), rows: page.rows})
    }).catch((failure: Error) => {
      if (!controller.signal.aborted) setFieldError({base: result, fields: missingFields, message: failure.message})
    })
    return () => controller.abort()
  }, [extra, fieldRetry, id, loaded, missingFields, query, result])

  useLayoutEffect(() => {
    const scroll = container.current
    if (!focusRequested.current || !scroll) return
    const element = !columns.length ? scroll.querySelector<HTMLElement>('[role="grid"]') : scroll.querySelector<HTMLElement>(
      `[data-cell-index="${activeRow}"][data-cell-column-index="${activeColumnIndex}"]`,
    )
    if (!element) return
    focusRequested.current = false
    if (activeRow >= 0) virtualizer.scrollToIndex(activeRow, {align: 'auto'})
    if (columns.length && activeColumnIndex >= fixedCount) {
      const left = starts[activeColumnIndex]
      const right = ends[activeColumnIndex]
      if (left < scroll.scrollLeft + fixedWidth || right - left > scroll.clientWidth - fixedWidth) {
        scroll.scrollLeft = left - fixedWidth
      } else if (right > scroll.scrollLeft + scroll.clientWidth) {
        scroll.scrollLeft = right - scroll.clientWidth
      }
    }
    element.focus({preventScroll: true})
  }, [activeCell, activeRow, activeColumnIndex, columns, ends, fixedCount, fixedWidth, loaded, starts, virtualizer])

  useEffect(() => {
    if (!target || targetHandled.current === target || !result) return
    targetHandled.current = target
    if (target.revision !== revision || result.revision !== target.revision) {
      onNotice(t('The dataset changed. Run the quality scan again before locating this row.', '数据集已变化，请重新扫描质量后再定位该行。'))
      return
    }
    const row = result.indices.indexOf(target.row)
    const columnIndex = Math.max(0, columns.findIndex(column => column.name === target.column))
    if (row < 0 || !columns[columnIndex]) return
    focusRequested.current = true
    setActiveCell({row, column: columns[columnIndex].name})
  }, [result, target, revision, columns])

  useEffect(() => {
    function shortcut(event: KeyboardEvent) {
      if (!event.defaultPrevented && !event.altKey && !document.querySelector('dialog[open]') && (event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k') {
        event.preventDefault()
        searchRef.current?.focus()
      }
    }
    window.addEventListener('keydown', shortcut)
    return () => window.removeEventListener('keydown', shortcut)
  }, [])
  useEffect(() => {
    if (editing && dialog.current && !dialog.current.open) {
      dialog.current.showModal()
      const input = editing.isNull ? editNull.current : editValue.current
      input?.focus()
    }
  }, [editing])
  useEffect(() => {
    if (expanded && !valueDialog.current?.open) valueDialog.current?.showModal()
  }, [expanded])
  useEffect(() => {
    if (filterOpen) filterForm.current?.querySelector<HTMLElement>('select, button')?.focus()
  }, [filterOpen])

  function toggleSort(name: string) {
    focusAfterLoad.current = null
    onSelect(name)
    setSort(prev => prev?.name === name && !prev.descending ? {name, descending: true} :
      prev?.name === name ? undefined : {name, descending: false})
    setOffset(0)
  }
  function openEdit(index: number, column: Column, value: unknown) {
    if (loading || loaded?.query !== query || result?.revision !== revision ||
        !(initialFields.has(column.name) || extra?.fields.has(column.name))) return
    if (/^(Struct|List|Array|Binary|Object)/.test(column.dtype)) {
      setExpanded({row: result.indices[index], column, value})
      return
    }
    onSelect(column.name)
    setEditError('')
    setEditing({row: result.indices[index], column, value: display(value), isNull: value == null})
  }
  function rememberCell(row: number, column: string) {
    setActiveCell(current => current.row === row && current.column === column ? current : {row, column})
    onSelect(column)
  }
  function moveCell(event: ReactKeyboardEvent<HTMLElement>, rowIndex: number, columnIndex: number, value?: unknown) {
    const wholeGrid = event.ctrlKey || event.metaKey
    if (event.altKey || event.shiftKey || (wholeGrid && event.key !== 'Home' && event.key !== 'End')) return
    if (rowIndex >= 0 && (event.key === 'Enter' || event.key === 'F2')) {
      event.preventDefault()
      openEdit(rowIndex, columns[columnIndex], value)
      return
    }
    if (!['ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight', 'Home', 'End', 'PageUp', 'PageDown'].includes(event.key)) return
    event.preventDefault()
    if (shownOffset !== offset || loading) return
    let nextRow = rowIndex
    let nextColumn = columnIndex
    let nextOffset = offset
    const lastOffset = Math.max(0, Math.floor((total - 1) / PAGE_SIZE) * PAGE_SIZE)
    switch (event.key) {
      case 'ArrowUp': nextRow = Math.max(-1, rowIndex - 1); break
      case 'ArrowDown':
        if (rowIndex === rows.length - 1 && offset < lastOffset) { nextOffset += PAGE_SIZE; nextRow = 0 }
        else nextRow = Math.min(rows.length - 1, rowIndex + 1)
        break
      case 'ArrowLeft': nextColumn = Math.max(0, columnIndex - 1); break
      case 'ArrowRight': nextColumn = Math.min(columns.length - 1, columnIndex + 1); break
      case 'Home':
        nextColumn = 0
        if (wholeGrid) { nextOffset = 0; nextRow = 0 }
        break
      case 'End':
        nextColumn = columns.length - 1
        if (wholeGrid) { nextOffset = lastOffset; nextRow = total - lastOffset - 1 }
        break
      case 'PageUp': nextOffset = Math.max(0, offset - PAGE_SIZE); break
      case 'PageDown': nextOffset = Math.min(lastOffset, offset + PAGE_SIZE); break
    }
    const next = {row: nextRow, column: columns[nextColumn].name}
    if (nextOffset !== offset) {
      focusAfterLoad.current = {...next, offset: nextOffset}
      setOffset(nextOffset)
    } else {
      focusRequested.current = true
      setActiveCell(next)
    }
  }
  function closeEdit() {
    dialog.current?.close()
    setEditing(undefined)
  }
  function closeValue() {
    valueDialog.current?.close()
    setExpanded(undefined)
  }
  function closeFilters() {
    focusAfterLoad.current = null
    setFilterOpen(false)
    filterButton.current?.focus()
  }
  function changePage(nextOffset: number) {
    if (!loading && nextOffset >= 0 && nextOffset < total) setOffset(nextOffset)
  }
  async function save(event: FormEvent) {
    event.preventDefault()
    if (!editing || saving) return
    setSaving(true)
    setEditError('')
    try {
      const step = {op: 'edit', row: editing.row, column: editing.column.name, value: editing.isNull ? null : editing.value}
      const preview = await request<{input_versions: {id: string; revision: number}[]; preview_token: string}>(
        '/datasets/' + id + '/clean', {step, revision},
      )
      const body = await request<{dataset: Dataset}>('/datasets/' + id + '/clean', {
        step, preview: false, revision, input_versions: preview.input_versions, preview_token: preview.preview_token,
      })
      focusAfterLoad.current = {row: activeRow, column: editing.column.name, sourceRow: editing.row, offset}
      closeEdit()
      onDataset(body.dataset)
      onNotice(t('Cell saved', '已保存单元格'))
    } catch (failure) { setEditError((failure as Error).message) }
    finally { setSaving(false) }
  }

  return <>
    <div className="table-tools">
      <div className="search-box"><Search size={15}/><input ref={searchRef} value={search} onChange={event => setSearch(event.target.value)}
        placeholder={t('Search rows…', '搜索记录…')} aria-label={t('Search rows', '搜索记录')}/>
        {search ? <button className="bare" onClick={() => setSearch('')} aria-label={t('Clear search', '清空搜索')}><X size={13}/></button> : <kbd>{t('Ctrl K', 'Ctrl K')}</kbd>}</div>
      <div className="toolbar-buttons">
        <button ref={filterButton} aria-expanded={filterOpen} aria-controls={filterOpen ? filterId : undefined}
          className={filters.length ? 'pressed' : ''} onClick={() => {setDraft(filters.length ? filters : [{column: columns[0]?.name ?? '', op: 'contains', value: ''}]); setFilterOpen(!filterOpen)}}>
          <Filter size={14}/>{t('Filter', '筛选')}{filters.length > 0 && <span className="tiny-count">{filters.length}</span>}
        </button>
        <button aria-controls={inspectorId} aria-expanded={Boolean(inspectorId)} onClick={event => onColumns(event.currentTarget)}><Columns3 size={14}/>{t('Columns', '字段')}</button>
      </div>
    </div>
    {filterOpen && <form ref={filterForm} id={filterId} className="filter-panel" aria-label={t('Row filters', '行筛选')}
      onKeyDown={event => { if (event.key === 'Escape') { event.preventDefault(); closeFilters() } }}
      onSubmit={event => {event.preventDefault(); setFilters(draft.filter(item => item.column && (['null', 'not_null', 'empty', 'not_empty', 'whitespace'].includes(item.op) || item.value !== ''))); setOffset(0); closeFilters()}}>
      {draft.map((item, index) => {
        const update = (next: Partial<FilterItem>) => setDraft(current => current.map((row, i) => i === index ? {...row, ...next} : row))
        return <div className="filter-row" key={index}>
          <select value={item.column} onChange={e => update({column: e.target.value, ...(['empty', 'not_empty', 'whitespace'].includes(item.op) && dataset.columns.find(column => column.name === e.target.value)?.dtype !== 'String' ? {op: 'contains'} : {})})} aria-label={t('Field', '字段')}>
            {dataset.columns.map(column => <option key={column.name}>{column.name}</option>)}</select>
          <select value={item.op} onChange={e => update({op: e.target.value})} aria-label={t('Operator', '运算符')}>
            <option value="contains">{t('Contains', '包含')}</option><option value="eq">{t('Equals', '等于')}</option>
            <option value="ne">{t('Is not', '不等于')}</option><option value="gt"> &gt; </option><option value="gte"> ≥ </option>
            <option value="lt"> &lt; </option><option value="lte"> ≤ </option><option value="null">{t('Is null', '是空值')}</option><option value="not_null">{t('Is not null', '不是空值')}</option>
            {dataset.columns.find(column => column.name === item.column)?.dtype === 'String' && <><option value="empty">{t('Is empty string', '是空字符串')}</option><option value="not_empty">{t('Is nonempty string', '是非空字符串')}</option><option value="whitespace">{t('Whitespace only', '仅含空白')}</option></>}</select>
          <input value={item.value} placeholder={t('Value', '值')} aria-label={t('Value', '值')} disabled={['null', 'not_null', 'empty', 'not_empty', 'whitespace'].includes(item.op)} onChange={event => update({value: event.target.value})}/>
          <button type="button" className="icon-button" aria-label={t('Remove filter', '移除筛选')} onClick={() => setDraft(draft.filter((_, i) => i !== index))}><X size={14}/></button>
        </div>
      })}
      <div className="filter-actions"><button type="button" disabled={draft.length >= 20} onClick={() => setDraft([...draft, {column: columns[0]?.name ?? '', op: 'contains', value: ''}])}><Plus size={14}/>{t('Add condition', '添加条件')}</button>
        <button type="button" onClick={() => {setFilters([]); setDraft([]); setOffset(0); closeFilters()}}>{t('Clear', '清除')}</button>
        <button type="submit" className="primary">{t('Apply', '应用')}</button></div>
    </form>}
    {offscreenSave !== undefined && <div className="inline-status" role="status">
      {t(`Saved dataset row ${offscreenSave.row.toLocaleString()} is outside the current page or filter. Adjust the search, filters, or sort to find it.`, `已保存的数据集第 ${offscreenSave.row.toLocaleString()} 行不在当前页或筛选结果中。可调整搜索、筛选或排序后查找。`)}
      {' '}<button type="button" className="bare" onClick={() => setOffscreenSave(undefined)}>{t('Dismiss', '关闭提示')}</button>
    </div>}
    {error && <div className="error-banner" role="alert">{error}</div>}
    {fieldError && fieldError.base === result && fieldError.fields === missingFields && <div className="error-banner" role="alert">
      {fieldError.message} <button onClick={() => setFieldRetry(current => current + 1)}>{t('Retry loading fields', '重新加载字段')}</button>
    </div>}
    <p id={instructions} className="visually-hidden">{t(
      'Use arrow keys to move through cells and headings. Enter or F2 opens a cell. Use Page Up and Page Down to change pages.',
      '方向键可在单元格和表头之间移动。按 Enter 或 F2 打开单元格，按 Page Up 或 Page Down 翻页。',
    )}</p>
    <div className="grid-scroll" ref={container}>
      <div className={'data-grid' + (rows.length ? '' : ' is-empty')} role="grid" aria-label={dataset.name} aria-describedby={instructions}
        aria-rowcount={total + 1} aria-colcount={columns.length + 1} aria-busy={loading}
        tabIndex={columns.length ? undefined : 0} style={{minWidth: gridWidth}}>
        <div className="grid-head grid-line" role="row" aria-rowindex={1} style={{gridTemplateColumns: grid}}>
          <div className="row-number sticky-col" role="columnheader" aria-label={t('Dataset row number', '数据集行号')} title={t('Dataset row number', '数据集行号')} aria-colindex={1}>#</div>
          {renderedColumns.map(({column, index, className, style}) => <div key={column.name} role="columnheader" aria-colindex={index + 2}
            aria-sort={validSort?.name === column.name ? validSort.descending ? 'descending' : 'ascending' : undefined}
            className={className + (column.name === selected ? ' selected-column' : '')}
            style={style}>
            <button className="grid-sort" onClick={() => toggleSort(column.name)} title={column.name + ' · ' + column.dtype}
              aria-label={`${column.name}, ${column.dtype}`} tabIndex={activeRow === -1 && activeColumnIndex === index ? 0 : -1}
              data-cell-index={-1} data-cell-column-index={index} onFocus={() => rememberCell(-1, column.name)}
              onKeyDown={event => moveCell(event, -1, index)}>
              <span className="type-mark" aria-hidden="true">{typeMark(column.dtype)}</span><span>{column.name}</span>
              {index < pinnedCount && <Pin size={11}/>}
              {validSort?.name === column.name ? validSort.descending ? <ArrowDown size={13}/> : <ArrowUp size={13}/> : <ArrowUpDown className="sort-idle" size={12}/>}
            </button>
          </div>)}
        </div>
        {rows.length ? <div className="virtual-rows" role="rowgroup" style={{height: virtualizer.getTotalSize()}}>
          {virtualizer.getVirtualItems().map(item => {
            const row = rows[item.index]
            const sourceRow = result!.indices[item.index] + 1
            const current = item.index === currentRow
            return <div className={'grid-line data-row' + (current ? ' current' : '')} role="row"
              aria-current={current || undefined} aria-rowindex={shownOffset + item.index + 2} key={item.key}
              style={{transform: 'translateY(' + (item.start - 37) + 'px)', height: item.size, gridTemplateColumns: grid}}>
              <div role="rowheader" aria-colindex={1} className="row-number sticky-col">{sourceRow.toLocaleString()}</div>
              {renderedColumns.map(({column, index, className, style}) => {
                const initial = initialFields.has(column.name)
                const available = initial || extra?.fields.has(column.name) === true
                const value = initial ? row[column.name] : extra?.rows[item.index]?.[column.name]
                const rendered = display(value)
                const emptyString = value === ''
                const cellText = !available ? t('Loading field', '正在加载字段') :
                  value == null ? t('NULL', '空值') : emptyString ? t('Empty string', '空字符串') : rendered
                const status = column.name.toLowerCase() === 'status' && typeof value === 'string'
                const spokenValue = cellText.length > 320 ? cellText.slice(0, 320) + '…' : cellText
                return <div role="gridcell" aria-colindex={index + 2} key={column.name} title={cellText}
                  data-cell-index={item.index} data-cell-column-index={index} aria-busy={!available || undefined}
                  aria-label={t(`${column.name}, dataset row ${sourceRow}, value ${spokenValue}`, `${column.name}，数据集第 ${sourceRow} 行，值 ${spokenValue}`)}
                  className={'data-cell' + className + (!available || value == null ? ' null' : emptyString ? ' empty-string' : '') +
                    (/^(U?Int|Float|Decimal)/.test(column.dtype) ? ' numeric' : '') + (/(^|_)id$/i.test(column.name) ? ' key-field' : '')}
                  style={style}
                  onFocus={() => rememberCell(item.index, column.name)} onClick={event => event.currentTarget.focus()}
                  onDoubleClick={() => openEdit(item.index, column, value)}
                  onKeyDown={event => moveCell(event, item.index, index, value)}
                  tabIndex={index === activeColumnIndex && item.index === activeRow ? 0 : -1}>
                  {!available ? '…' : status ? <span className={'status-chip s-' + value.toLowerCase().replace(/[^a-z]/g, '')}>{rendered}</span> : cellText}
                </div>
              })}
            </div>
          })}
        </div> : null}
      </div>
      {!rows.length && <div className="empty-grid" role="status">{loading ? <LoaderCircle className="spin" size={22}/> : <FileSearch size={22}/>}
        <span>{loading ? t('Reading rows…', '正在读取数据…') : t('No matching rows', '没有匹配的记录')}</span></div>}
    </div>
    <div className="table-footer">
      <span role="status">{total ? (shownOffset + 1).toLocaleString() + '–' + Math.min(total, shownOffset + PAGE_SIZE).toLocaleString() : '0'} {t('of', '/')} {total.toLocaleString()} {t('rows', '行')}</span>
      <div className="page-controls">
        <button className="icon-button" aria-disabled={offset === 0 || loading} aria-label={t('Previous page', '上一页')} onClick={() => changePage(offset - PAGE_SIZE)}><ChevronLeft size={16}/></button>
        <span>{Math.floor(offset / PAGE_SIZE) + 1} / {Math.max(1, Math.ceil(total / PAGE_SIZE))}</span>
        <button className="icon-button" aria-disabled={offset + PAGE_SIZE >= total || loading} aria-label={t('Next page', '下一页')} onClick={() => changePage(offset + PAGE_SIZE)}><ChevronRight size={16}/></button>
      </div>
    </div>
    {editing && <dialog ref={dialog} className="dialog edit-dialog" aria-labelledby={dialogTitle} aria-describedby={dialogDescription} onKeyDown={wrapDialogTab}
      onCancel={event => {event.preventDefault(); if (!saving) closeEdit()}}>
      <form onSubmit={save}><header><div><h2 id={dialogTitle}>{t('Edit cell', '编辑单元格')}</h2><p id={dialogDescription}>{editing.column.name} · {t('Row', '行')} {editing.row + 1}</p></div>
        <button type="button" className="icon-button" onClick={closeEdit} aria-label={t('Close', '关闭')} disabled={saving}><X size={18}/></button></header>
        <div className="dialog-body"><label>{t('Value', '值')}<input ref={editValue} value={editing.value} readOnly={saving} disabled={editing.isNull} onChange={event => setEditing({...editing, value: event.target.value})}/></label>
          <label className="checkbox-label"><input ref={editNull} type="checkbox" disabled={saving} checked={editing.isNull} onChange={event => setEditing({...editing, isNull: event.target.checked})}/> {t('Set to null', '设为空值')}</label>
          {saving && <p role="status">{t('Saving cell…', '正在保存单元格…')}</p>}
          {editError && <p role="alert" className="error-banner">{editError}</p>}
        </div>
        <footer><button type="button" disabled={saving} onClick={closeEdit}>{t('Cancel', '取消')}</button><button className="primary" aria-disabled={saving}>{t('Save cell', '保存单元格')}</button></footer>
      </form>
    </dialog>}
    {expanded && <dialog ref={valueDialog} className="dialog value-dialog" aria-labelledby={dialogTitle} aria-describedby={dialogDescription} onKeyDown={wrapDialogTab}
      onCancel={event => {event.preventDefault(); closeValue()}}>
      <header><div><h2 id={dialogTitle}>{t('Cell value', '单元格值')}</h2><p id={dialogDescription}>{expanded.column.name} · {t('Row', '行')} {expanded.row + 1} · {expanded.column.dtype}</p></div>
        <button type="button" className="icon-button" onClick={closeValue} aria-label={t('Close', '关闭')}><X size={18}/></button></header>
      <div className="dialog-body"><pre tabIndex={0} role="region" aria-label={t('Full cell value', '完整单元格值')}>{JSON.stringify(expanded.value, null, 2) ?? String(expanded.value)}</pre></div>
      <footer><button type="button" className="primary" onClick={closeValue}>{t('Close', '关闭')}</button></footer>
    </dialog>}
  </>
}
