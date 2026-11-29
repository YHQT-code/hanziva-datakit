import { localizeError } from './errors'

export type Lang = 'en' | 'zh'
export type Column = {name: string; dtype: string}
export type Dataset = {
  id: string; name: string; alias: string; rows: number; columns: Column[];
  revision: number; can_undo: boolean; can_redo: boolean
}
export type Page = {columns: Column[]; rows: Record<string, unknown>[]; indices: number[]; total: number; revision?: number; type_locks?: {column: string; type: string; invalid_count: number; examples: {row: number; value: string; line_start?: number; line_end?: number}[]}[]; import_warnings?: {kind: string; column: string; types: string[]; message: string; position?: number; original_name?: string; output_name?: string; count?: number; missing_cache_count?: number; examples?: {row: number; value?: string; error?: string; original_value: string; converted_value: unknown; line_start?: number; line_end?: number}[]}[]}
export type Field = {name: string; dtype: string; nulls: number; unique: number; empty_strings?: number; whitespace_only?: number; min?: unknown; max?: unknown}
export type ImportSource = {name: string; format: string; sha256: string; imported_at: string; selection?: string; encoding?: string; delimiter?: string; infer_types?: boolean; text_columns?: string[]; json_text_columns?: string[]; column_types?: Record<string, string>}
export type History = {position: number; steps: {op: string; position: number; column?: string; steps?: unknown[]; source?: ImportSource; snapshot_available?: boolean; snapshot_state?: 'available' | 'removed' | 'unavailable'}[]}
export async function request<T>(path: string, data?: unknown, method?: string, signal?: AbortSignal): Promise<T> {
  const form = data instanceof FormData
  const response = await fetch('/api' + path, {
    method: method ?? (data === undefined ? 'GET' : 'POST'),
    body: data === undefined ? undefined : form ? data : JSON.stringify(data),
    headers: data === undefined || form ? undefined : {'Content-Type': 'application/json'},
    signal,
  })
  const content = await response.json()
  if (!response.ok) throw new Error(localizeError(typeof content.detail === 'string' ? content.detail : response.statusText))
  return content as T
}

export function display(value: unknown) {
  if (value == null) return ''
  if (typeof value === 'object') return JSON.stringify(value)
  return String(value)
}
