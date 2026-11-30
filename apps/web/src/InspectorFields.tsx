import { useEffect, useMemo, useRef, useState, type Ref } from 'react'
import { ChevronLeft, ChevronRight, Pin, Search } from 'lucide-react'
import { typeMark } from './Browser'
import type { Column, Lang } from './client'

const FIELDS_PER_PAGE = 32

type Props = {
  columns: Column[]; hidden: ReadonlySet<string>; pinned: string[]; selected: string;
  lang: Lang; searchRef: Ref<HTMLInputElement>;
  onSelect: (name: string) => void; onToggle: (name: string) => void; onPin: (name: string) => void;
}

export default function InspectorFields({columns, hidden, pinned, selected, lang, searchRef, onSelect, onToggle, onPin}: Props) {
  const t = (en: string, zh: string) => lang === 'zh' ? zh : en
  const [search, setSearch] = useState('')
  const [page, setPage] = useState(0)
  const list = useRef<HTMLDivElement>(null)
  const query = search.trim().toLowerCase()
  const matches = useMemo(() => query ? columns.filter(column => column.name.toLowerCase().includes(query)) : columns, [columns, query])
  const pinnedNames = useMemo(() => new Set(pinned), [pinned])
  const pageCount = Math.max(1, Math.ceil(matches.length / FIELDS_PER_PAGE))
  const index = Math.min(page, pageCount - 1)
  const first = index * FIELDS_PER_PAGE
  const visibleCount = useMemo(() => columns.reduce((count, column) => count + Number(!hidden.has(column.name)), 0), [columns, hidden])
  const shown = matches.slice(first, first + FIELDS_PER_PAGE)

  useEffect(() => { if (list.current) list.current.scrollTop = 0 }, [index, query])

  return <>
    <div className="field-list-caption">{t('Visible fields', '可见字段')} <span>{visibleCount} / {columns.length}</span></div>
    <div className="search-box field-search"><Search size={14} aria-hidden="true"/>
      <input ref={searchRef} type="search" value={search} aria-label={t('Find fields', '查找字段')}
        placeholder={t('Find fields…', '查找字段…')} onChange={event => {setSearch(event.target.value); setPage(0)}}/>
    </div>
    {pageCount > 1 && <div className="field-list-pages">
      <button className="icon-button" aria-label={t('Previous field page', '上一页字段')} aria-disabled={index === 0}
        onClick={() => {if (index > 0) setPage(index - 1)}}><ChevronLeft size={14}/></button>
      <span role="status">{first + 1}–{first + shown.length} {t('of', '/')} {matches.length}</span>
      <button className="icon-button" aria-label={t('Next field page', '下一页字段')} aria-disabled={index + 1 === pageCount}
        onClick={() => {if (index + 1 < pageCount) setPage(index + 1)}}><ChevronRight size={14}/></button>
    </div>}
    <div className="field-list" ref={list}>
      {shown.map(field => <div className={'field-item' + (selected === field.name ? ' active' : '')} key={field.name}>
        <label className="field-toggle"><input type="checkbox" checked={!hidden.has(field.name)} aria-label={t('Show ', '显示 ') + field.name} onChange={() => onToggle(field.name)}/></label>
        <button className="bare field-name" onClick={() => onSelect(field.name)} title={field.name} aria-pressed={selected === field.name}>
          <span className="type-mark" aria-hidden="true">{typeMark(field.dtype)}</span><span>{field.name}</span>
        </button>
        <button className={'bare pin-button' + (pinnedNames.has(field.name) ? ' pinned' : '')} aria-label={t('Pin ', '固定 ') + field.name}
          aria-pressed={pinnedNames.has(field.name)} onClick={() => onPin(field.name)}><Pin size={13}/></button>
      </div>)}
      {!shown.length && <p className="field-list-empty" role="status">{t('No matching fields', '没有匹配的字段')}</p>}
    </div>
  </>
}
