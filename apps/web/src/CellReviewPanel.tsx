import { useEffect, useRef, useState } from 'react'
import type { CellReview } from './Browser'
import { display, request, type Lang } from './client'
import { localizeError } from './errors'

type PreviousCell = {state: 'available'; value: unknown; clipping: 'shortened' | 'omitted' | null} |
  {state: 'initial' | 'unaligned' | 'unavailable'}
type SourceCell = {
  source: string; raw: unknown; parsed: unknown; raw_clipping: 'shortened' | 'omitted' | null
  parsed_clipping: 'shortened' | 'omitted' | null
  location: {line_start?: number; line_end?: number; worksheet?: string; worksheet_row?: number}
}

export default function CellReviewPanel({cell, lang}: {cell: CellReview; lang: Lang}) {
  const t = (en: string, zh: string) => lang === 'zh' ? zh : en
  const [previous, setPrevious] = useState<PreviousCell>()
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const [original, setOriginal] = useState<SourceCell>()
  const [sourceLoading, setSourceLoading] = useState(false)
  const [sourceError, setSourceError] = useState('')
  const pending = useRef<AbortController | null>(null)
  const sourcePending = useRef<AbortController | null>(null)
  useEffect(() => () => { pending.current?.abort(); sourcePending.current?.abort() }, [])

  function format(value: unknown) {
    if (value == null) return t('NULL', '空值')
    if (value === '') return t('Empty string', '空字符串')
    const text = display(value)
    return text.length > 180 ? text.slice(0, 180) + '…' : text
  }

  async function readPrevious() {
    if (pending.current || previous) return
    const controller = new AbortController()
    pending.current = controller
    setLoading(true)
    setError('')
    const query = new URLSearchParams({revision: String(cell.revision), row: String(cell.row - 1), field: cell.column})
    try {
      setPrevious(await request<PreviousCell>(
        '/datasets/' + cell.dataset + '/previous-cell?' + query, undefined, 'GET', controller.signal,
      ))
    } catch (failure) {
      if (!controller.signal.aborted) setError((failure as Error).message)
    } finally {
      pending.current = null
      if (!controller.signal.aborted) setLoading(false)
    }
  }

  async function readSource(file?: File) {
    if (!file || sourcePending.current) return
    const controller = new AbortController()
    sourcePending.current = controller
    setSourceLoading(true)
    setSourceError('')
    setOriginal(undefined)
    const data = new FormData()
    data.set('file', file)
    data.set('revision', String(cell.revision))
    data.set('row', String(cell.row - 1))
    data.set('field', cell.column)
    try {
      const result = await request<SourceCell>('/datasets/' + encodeURIComponent(cell.dataset) + '/source-cell', data, 'POST', controller.signal)
      if (!controller.signal.aborted) setOriginal(result)
    } catch (failure) {
      if (!controller.signal.aborted) setSourceError((failure as Error).message)
    } finally {
      sourcePending.current = null
      if (!controller.signal.aborted) setSourceLoading(false)
    }
  }

  const notes = {
    initial: t('This is the initial snapshot.', '当前为初始快照。'),
    unaligned: t('This operation cannot be matched by row and field position.', '这次操作前后的记录无法按行和字段位置对应。'),
    unavailable: t('The previous snapshot is unavailable.', '上一个快照无法读取或已清理。'),
  }
  return <section className="cell-review">
    <h3>{t('Current cell', '当前单元格')}</h3>
    <dl>
      <dt>{t('Dataset row', '数据集行号')}</dt><dd>{cell.row.toLocaleString()}</dd>
      <dt>{t('Field', '字段')}</dt><dd>{cell.column}</dd>
      <dt>{t('Value', '值')}</dt><dd className="cell-value">{format(cell.value)}</dd>
    </dl>
    <button className="bare cell-previous-button" aria-disabled={loading || Boolean(previous)} onClick={() => void readPrevious()}>
      {error ? t('Retry previous value', '重试读取上个快照') : t('View previous snapshot value', '查看上个快照的值')}
    </button>
    <div className="cell-previous" role="status">
      {loading ? <p>{t('Reading snapshot…', '正在读取快照…')}</p>
      : previous?.state === 'available' ? <dl>
        <dt>{t('Previous', '上次值')}</dt>
        <dd>{previous.clipping === 'omitted' ? t('Value exceeds the preview limit.', '此值超出预览上限。') : format(previous.value)}</dd>
      </dl>
      : previous ? <p>{notes[previous.state]}</p> : null}
    </div>
    {error && <p className="cell-previous-error" role="alert">{localizeError(error, lang)}</p>}
    <details className="cell-source">
      <summary>{t('Compare original file', '核对原文件')}</summary>
      <p>{t('Select the original CSV, TSV or Excel file. DataKit checks its SHA-256 and aligns this record before showing the source value.', '选择原始 CSV、TSV 或 Excel 文件。DataKit 会先核验 SHA-256 并确认记录对齐，再显示源值。')}</p>
      <label>{t('Original file', '原文件')}<input type="file" accept=".csv,.tsv,.tab,.xlsx" disabled={sourceLoading}
        onChange={event => {void readSource(event.currentTarget.files?.[0]); event.currentTarget.value = ''}} /></label>
      {sourceLoading && <p role="status">{t('Checking original file…', '正在核对原文件…')}</p>}
      {sourceError && <p className="cell-previous-error" role="alert">{localizeError(sourceError, lang)}</p>}
      {original && <div role="status">
        <p>{original.source} · {original.location.worksheet
          ? t(`${original.location.worksheet}, worksheet row ${original.location.worksheet_row}`, `${original.location.worksheet}，工作表第 ${original.location.worksheet_row} 行`)
          : original.location.line_start === original.location.line_end
            ? t(`File line ${original.location.line_start}`, `文件第 ${original.location.line_start} 行`)
            : t(`File lines ${original.location.line_start}–${original.location.line_end}`, `文件第 ${original.location.line_start}–${original.location.line_end} 行`)}</p>
        <dl>
          <dt>{t('Original value', '原值')}</dt><dd>{original.raw_clipping === 'omitted' ? t('Value exceeds the preview limit.', '此值超出预览上限。') : format(original.raw)}</dd>
          <dt>{t('Imported value', '导入后的值')}</dt><dd>{original.parsed_clipping === 'omitted' ? t('Value exceeds the preview limit.', '此值超出预览上限。') : format(original.parsed)}</dd>
        </dl>
      </div>}
    </details>
  </section>
}
