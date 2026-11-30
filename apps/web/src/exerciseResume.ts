/** Persist task pointers only; task data remains in the workspace. */
export type TaskStore = Pick<Storage, 'getItem' | 'setItem' | 'removeItem' | 'key' | 'length'>

const sessionKey = (dataset: string) => `datakit.pipeline-task.${dataset}`
const pendingKey = (dataset: string) => `datakit.order-exercise-pending.${dataset}`
const completedKey = (dataset: string) => `datakit.order-exercise-completed.${dataset}`
const completedPrefix = (dataset: string) => `${completedKey(dataset)}.task.`
const completedTaskKey = (dataset: string, task: string) => `${completedPrefix(dataset)}${task}`

function get(store: TaskStore | undefined, key: string): string {
  try { return store?.getItem(key) || '' } catch { return '' }
}

function set(store: TaskStore | undefined, key: string, value: string): boolean {
  try { if (!store) return false; store.setItem(key, value); return true } catch { return false }
}

function removeIf(store: TaskStore | undefined, key: string, expected: string) {
  try { if (expected && store?.getItem(key) === expected) store.removeItem(key) } catch { /* Optional browser storage. */ }
}

type CompletedTask = {id: string; revision: number; created_at: number}

function completed(value: string): CompletedTask | {id: string} | undefined {
  if (!value) return undefined
  try {
    const record: unknown = JSON.parse(value)
    if (record && typeof record === 'object' && 'id' in record && typeof record.id === 'string'
      && 'revision' in record && typeof record.revision === 'number' && Number.isSafeInteger(record.revision)
      && 'created_at' in record && typeof record.created_at === 'number' && Number.isFinite(record.created_at)) return record as CompletedTask
  } catch { /* Older versions stored just the ID. */ }
  return {id: value}
}

function newer(left: CompletedTask, right: CompletedTask): boolean {
  return left.created_at > right.created_at || (left.created_at === right.created_at && (left.revision > right.revision
    || (left.revision === right.revision && left.id > right.id)))
}

function completedRecords(store: TaskStore, dataset: string): CompletedTask[] {
  const prefix = completedPrefix(dataset)
  const records: CompletedTask[] = []
  for (let index = 0; index < store.length; index++) {
    const key = store.key(index)
    if (!key?.startsWith(prefix)) continue
    const record = completed(store.getItem(key) || '')
    if (record && 'revision' in record && key === completedTaskKey(dataset, record.id)) records.push(record)
  }
  return records.sort((left, right) => newer(left, right) ? -1 : newer(right, left) ? 1 : 0)
}

function mostRecentCompleted(store: TaskStore | undefined, dataset: string): string {
  try {
    if (!store) return ''
    return completedRecords(store, dataset)[0]?.id || completed(store.getItem(completedKey(dataset)) || '')?.id || ''
  } catch { return '' }
}

export function findPipelineTask(session: TaskStore | undefined, persistent: TaskStore | undefined, dataset: string, exercise: boolean): string {
  return get(session, sessionKey(dataset)) || (exercise ? get(persistent, pendingKey(dataset)) || mostRecentCompleted(persistent, dataset) : '')
}

export function trackPipelineTask(session: TaskStore | undefined, persistent: TaskStore | undefined, dataset: string,
                                  exercise: boolean, previous: string, next: string): void {
  if (next) {
    set(session, sessionKey(dataset), next)
    if (exercise) set(persistent, pendingKey(dataset), next)
  } else {
    removeIf(session, sessionKey(dataset), previous)
    if (exercise) removeIf(persistent, pendingKey(dataset), previous)
  }
}

export function saveCompletedExercise(persistent: TaskStore | undefined, dataset: string, task: CompletedTask): boolean {
  if (!persistent || !Number.isSafeInteger(task.revision) || !Number.isFinite(task.created_at)) return false
  try {
    persistent.setItem(completedTaskKey(dataset, task.id), JSON.stringify(task))
    // Only browser pointers are pruned; workspace task receipts are unaffected.
    try {
      for (const previous of completedRecords(persistent, dataset).slice(32)) {
        persistent.removeItem(completedTaskKey(dataset, previous.id))
      }
    } catch { /* A saved pointer remains useful if cleanup fails. */ }
    return true
  } catch { return false }
}

export function forgetCompletedExercise(persistent: TaskStore | undefined, dataset: string, task: string): void {
  try {
    persistent?.removeItem(completedTaskKey(dataset, task))
    if (completed(persistent?.getItem(completedKey(dataset)) || '')?.id === task) persistent?.removeItem(completedKey(dataset))
  } catch { /* Optional browser storage. */ }
}
