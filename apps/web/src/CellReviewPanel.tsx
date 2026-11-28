import { useEffect, useRef, useState } from 'react'
import type { CellReview } from './Browser'
import { display, request, type Lang } from './client'
import { localizeError } from './errors'

type PreviousCell = {state: 'available'; value: unknown; clipping: 'shortened' | 'omitted' | null} |
  {state: 'initial' | 'unaligned' | 'unavailable'}

export default function CellReviewPanel({cell, lang}: {cell: CellReview; lang: Lang}) {
  const t = (en: string, zh: string) => lang === 'zh' ? zh : en
  const [previous, setPrevious] = useState<PreviousCell>()
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const pending = useRef<AbortController | null>(null)
  useEffect(() => () => pending.current?.abort(), [])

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
  </section>
}
