/** Browser pointers and parsing settings only; staged file bytes stay on the local server. */
export type ImportDraft = {
  version: 1
  id?: string
  workspace_id?: string
  updated_at?: number
  entries: unknown[]
  reviewed: Record<string, string>
  unstaged?: unknown[]
}
export type DraftStorage = Pick<Storage, 'getItem' | 'setItem' | 'removeItem' | 'length' | 'key'>
export type RecoverableImport = {id: string; updated_at: number; names: string[]}

const sessionKey = 'datakit.import-draft'
const prefix = 'datakit.import-draft.saved.'
const validId = (id: string) => /^[a-f0-9]{32}$/.test(id)

function parse(raw: string | null): ImportDraft | undefined {
  try {
    const value = JSON.parse(raw || 'null') as ImportDraft | null
    if (value?.version === 1 && Array.isArray(value.entries) && value.reviewed && typeof value.reviewed === 'object'
      && (value.entries.length || Array.isArray(value.unstaged) && value.unstaged.length)) return value
  } catch { /* Invalid or inaccessible browser storage. */ }
}

export function browserStore(name: 'sessionStorage' | 'localStorage'): Storage | undefined {
  try { return window[name] } catch { return undefined }
}

export function readImportSnapshot(session: DraftStorage | undefined, persistent: DraftStorage | undefined, id?: string): ImportDraft | undefined {
  try {
    if (id) {
      const snapshot = validId(id) ? parse(persistent?.getItem(prefix + id) ?? null) : undefined
      return snapshot?.id === id ? snapshot : undefined
    }
    return parse(session?.getItem(sessionKey) ?? null)
  } catch { return undefined }
}

export function saveImportSnapshot(session: DraftStorage | undefined, persistent: DraftStorage | undefined, snapshot: ImportDraft): boolean {
  if (!snapshot.id || !validId(snapshot.id)) return false
  const key = prefix + snapshot.id
  const nonempty = snapshot.entries.length || snapshot.unstaged?.length
  try {
    if (nonempty) session?.setItem(sessionKey, JSON.stringify(snapshot))
    else {
      const current = parse(session?.getItem(sessionKey) ?? null)
      if (!current?.id || current.id === snapshot.id) session?.removeItem(sessionKey)
    }
  } catch { /* Session recovery is optional. */ }
  try {
    if (!persistent) return false
    if (nonempty) persistent.setItem(key, JSON.stringify(snapshot))
    else persistent.removeItem(key)
    return true
  } catch { return false }
}

export function releaseImportSession(session: DraftStorage | undefined, id: string): void {
  try { if (parse(session?.getItem(sessionKey) ?? null)?.id === id) session?.removeItem(sessionKey) } catch { /* Optional browser storage. */ }
}

export function listImportSnapshots(persistent: DraftStorage | undefined, workspaceId: string): RecoverableImport[] {
  try {
    if (!persistent) return []
    const result: RecoverableImport[] = []
    for (let index = 0; index < persistent.length; index++) {
      const key = persistent.key(index)
      if (!key?.startsWith(prefix)) continue
      const id = key.slice(prefix.length)
      const snapshot = validId(id) ? parse(persistent.getItem(key)) : undefined
      if (!snapshot || snapshot.id !== id || snapshot.workspace_id !== workspaceId) continue
      const names = [...snapshot.entries.map(entry => {
        if (!entry || typeof entry !== 'object' || !('upload' in entry)) return ''
        const upload = entry.upload
        return upload && typeof upload === 'object' && 'name' in upload && typeof upload.name === 'string' ? upload.name : ''
      }), ...(snapshot.unstaged ?? []).map(entry => typeof entry === 'string' ? entry : entry && typeof entry === 'object' && 'name' in entry && typeof entry.name === 'string' ? entry.name : '')].filter(Boolean)
      result.push({id, updated_at: typeof snapshot.updated_at === 'number' ? snapshot.updated_at : 0, names})
    }
    return result.sort((left, right) => right.updated_at - left.updated_at)
  } catch { return [] }
}
