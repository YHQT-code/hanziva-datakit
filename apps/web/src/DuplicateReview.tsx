import { useEffect, useState } from 'react'
import { request, type Dataset } from './client'
import { localizeError } from './errors'

export type DuplicateDecision = {group_sha256: string; keep_sha256: string; keep_occurrence?: number; reason: string}
type Cell = [unknown, 'shortened' | 'omitted' | null]
type Candidate = {record: number; row_sha256: string; occurrence: number; identical_count: number; cells: Cell[]}
type Review = {
  total_groups: number; fields: string[]; field_count: number; field_limit: number; candidate_limit: number;
  group: {group_sha256: string; candidate_count: number; key_fields: string[]; key_cells: Cell[]; candidates: Candidate[]} | null
}
type Msg = (en: string, zh: string) => string

export default function DuplicateReview({dataset, keys, decisions, locked, t, onCount, onDecision}: {
  dataset: Dataset; keys: string[]; decisions: DuplicateDecision[]; locked: boolean; t: Msg;
  onCount: (count: number) => void; onDecision: (decision: DuplicateDecision) => void;
}) {
  const [page, setPage] = useState({group: 0, offset: 0, field_offset: 0})
  const [review, setReview] = useState<Review>()
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [retry, setRetry] = useState(0)
  const [draft, setDraft] = useState<{group: string; candidate?: Candidate; reason: string}>()
  useEffect(() => {
    const controller = new AbortController()
    setLoading(true)
    setError('')
    request<Review>(`/datasets/${encodeURIComponent(dataset.id)}/duplicate-review`,
      {revision: dataset.revision, keys, ...page}, 'POST', controller.signal)
      .then(data => { if (!controller.signal.aborted) { setReview(data); onCount(data.total_groups) } })
      .catch(error => { if (!controller.signal.aborted) setError(localizeError(error.message)) })
      .finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => controller.abort()
  }, [page, retry])

  const group = review?.group
  const confirmed = group && decisions.find(decision => decision.group_sha256 === group.group_sha256)
  const current = group && draft?.group === group.group_sha256 ? draft : undefined
  const reason = current?.reason ?? confirmed?.reason ?? ''
  const candidate = current?.candidate
  const selectedRecord = candidate?.record ?? group?.candidates.find(row => row.row_sha256 === confirmed?.keep_sha256 && row.occurrence === (confirmed?.keep_occurrence ?? 1))?.record
  const disabled = locked || loading
  function cellText([value, flag]: Cell): string {
    if (flag === 'omitted') return t('Value too large to display', '值过长，未显示')
    if (value === null) return t('Null', '空值')
    if (value === '') return t('Empty string', '空字符串')
    return typeof value === 'object' ? JSON.stringify(value) : String(value)
  }

  return <div className="tool-review">
    {loading && <p role="status">{t('Reading duplicate candidates…', '正在读取重复候选记录…')}</p>}
    {error && <p role="alert" className="tool-error">{error} <button disabled={disabled} onClick={() => setRetry(value => value + 1)}>{t('Retry', '重试')}</button></p>}
    {!loading && !error && review && <p role="status">{review.total_groups
      ? t(`${decisions.length} of ${review.total_groups} duplicate groups confirmed.`, `已确认 ${decisions.length} / ${review.total_groups} 组重复记录。`)
      : t('No duplicate groups match these fields.', '这些字段没有重复组。')}</p>}
    {!loading && !error && group && review && <>
      <div className="tool-actions">
        <button disabled={disabled || page.group === 0} onClick={() => setPage({...page, group: page.group - 1, offset: 0})}>{t('Previous group', '上一组')}</button>
        <strong>{t(`Group ${page.group + 1} of ${review.total_groups}`, `第 ${page.group + 1} / ${review.total_groups} 组`)}</strong>
        <button disabled={disabled || page.group + 1 >= review.total_groups} onClick={() => setPage({...page, group: page.group + 1, offset: 0})}>{t('Next group', '下一组')}</button>
      </div>
      <p>{group.key_fields.map((name, index) => `${name} = ${cellText(group.key_cells[index])}`).join(' · ')}</p>
      {group.candidates.some(row => row.identical_count > 1) && <p className="tool-caption">{t('Identical records are distinguished by their occurrence in this input. Reordering identical copies cannot preserve a separate source identity.', '完全相同的记录按本次输入中的出现顺序区分；换序后无法区分同内容副本原有的来源身份。')}</p>}
      <div className="tool-table-scroll" tabIndex={0} role="region" aria-label={t('Duplicate candidates', '重复候选记录')}>
        <table className="tool-table">
          <thead><tr><th scope="col">{t('Input record', '输入记录序号')}</th>{review.fields.map(field => <th key={field} scope="col">{field}</th>)}<th scope="col">{t('Keep', '保留')}</th></tr></thead>
          <tbody>{group.candidates.map(row => <tr key={row.record}>
            <th scope="row">{row.record}</th>
            {row.cells.map((cell, index) => <td key={index} title={cellText(cell)}>{cellText(cell)}</td>)}
            <td><button disabled={locked} aria-pressed={selectedRecord === row.record}
              aria-label={t(`Keep input record ${row.record}`, `保留输入记录 ${row.record}`)}
              onClick={() => setDraft({group: group.group_sha256, candidate: row, reason})}>{t('Choose', '选择')}</button></td>
          </tr>)}</tbody>
        </table>
      </div>
      {(group.candidate_count > review.candidate_limit || review.field_count > review.field_limit) && <div className="tool-actions">
        {group.candidate_count > review.candidate_limit && <>
          <button disabled={disabled || page.offset === 0} onClick={() => setPage({...page, offset: Math.max(0, page.offset - review.candidate_limit)})}>{t('Previous records', '上一批记录')}</button>
          <button disabled={disabled || page.offset + review.candidate_limit >= group.candidate_count}
            onClick={() => setPage({...page, offset: page.offset + review.candidate_limit})}>{t('More records', '更多记录')}</button>
        </>}
        {review.field_count > review.field_limit && <>
          <button disabled={disabled || page.field_offset === 0} onClick={() => setPage({...page, field_offset: Math.max(0, page.field_offset - review.field_limit)})}>{t('Previous fields', '上一批字段')}</button>
          <button disabled={disabled || page.field_offset + review.field_limit >= review.field_count}
            onClick={() => setPage({...page, field_offset: page.field_offset + review.field_limit})}>{t('More fields', '更多字段')}</button>
        </>}
      </div>}
      <label className="tool-field"><span>{t('Reason for keeping this record', '保留依据')}</span>
        <textarea disabled={locked} maxLength={1000} value={reason} rows={2}
          onChange={event => setDraft({group: group.group_sha256, candidate, reason: event.target.value})} />
      </label>
      <div className="tool-actions">
        <button disabled={locked || !reason.trim() || !(candidate || confirmed)} onClick={() => {
          const keep = candidate?.row_sha256 ?? confirmed?.keep_sha256
          if (keep) onDecision({group_sha256: group.group_sha256, keep_sha256: keep, keep_occurrence: candidate?.occurrence ?? confirmed?.keep_occurrence ?? 1, reason: reason.trim()})
          setDraft(undefined)
        }}>{t('Confirm group decision', '确认本组')}</button>
        {candidate ? <span role="status">{t(`Selected record ${candidate.record}`, `已选记录 ${candidate.record}`)}</span>
          : confirmed && <span role="status">{t('Decision recorded', '已记录本组决定')}</span>}
      </div>
    </>}
  </div>
}
