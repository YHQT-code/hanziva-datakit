import { test } from 'node:test'
import assert from 'node:assert/strict'
import { listImportSnapshots, readImportSnapshot, releaseImportSession, saveImportSnapshot } from '../src/importDraft.ts'

class Store {
  values = new Map()
  get length() { return this.values.size }
  key(index) { return [...this.values.keys()][index] ?? null }
  getItem(key) { return this.values.get(key) ?? null }
  setItem(key, value) { this.values.set(key, value) }
  removeItem(key) { this.values.delete(key) }
}

test('separate import drafts survive a new tab without overwriting each other', () => {
  const shared = new Store(), first = new Store(), second = new Store()
  const idA = 'a'.repeat(32), idB = 'b'.repeat(32)
  const one = {version: 1, id: idA, workspace_id: 'workspace-a', updated_at: 1, entries: [{upload: {token: 't1', name: 'one.csv'}, column_types: {id: 'text'}}], reviewed: {a: 'settings'}}
  const two = {version: 1, id: idB, workspace_id: 'workspace-b', updated_at: 2, entries: [], reviewed: {}, unstaged: [{name: 'two.xlsx'}]}
  saveImportSnapshot(first, shared, one)
  saveImportSnapshot(second, shared, two)
  assert.deepEqual(readImportSnapshot(new Store(), shared, idA), one)
  assert.deepEqual(listImportSnapshots(shared, 'workspace-a').map(item => [item.id, item.names]), [[idA, ['one.csv']]])
  assert.deepEqual(listImportSnapshots(shared, 'workspace-b').map(item => [item.id, item.names]), [[idB, ['two.xlsx']]])
  releaseImportSession(first, idA)
  assert.equal(readImportSnapshot(first, shared), undefined)
  assert.deepEqual(readImportSnapshot(first, shared, idA), one)
  saveImportSnapshot(first, shared, {version: 1, id: idA, entries: [], reviewed: {}})
  assert.equal(readImportSnapshot(first, shared), undefined)
  assert.deepEqual(readImportSnapshot(second, shared, idB), two)
})

test('stale or malformed pointers cannot erase another session and inaccessible storage is tolerated', () => {
  const session = new Store(), shared = new Store()
  const idA = 'a'.repeat(32), idB = 'b'.repeat(32)
  const snapshot = {version: 1, id: idB, entries: [{upload: {name: 'safe.csv'}}], reviewed: {}}
  saveImportSnapshot(session, shared, snapshot)
  saveImportSnapshot(session, shared, {version: 1, id: idA, entries: [], reviewed: {}})
  assert.deepEqual(readImportSnapshot(session, shared), snapshot)
  releaseImportSession(session, idA)
  assert.deepEqual(readImportSnapshot(session, shared), snapshot)
  releaseImportSession(session, idB)
  assert.equal(readImportSnapshot(session, shared), undefined)
  assert.deepEqual(readImportSnapshot(session, shared, idB), snapshot)
  assert.equal(readImportSnapshot(session, shared, '../bad'), undefined)
  const blocked = {getItem() { throw Error() }, setItem() { throw Error() }, removeItem() { throw Error() }, key() { throw Error() }, get length() { throw Error() }}
  assert.doesNotThrow(() => saveImportSnapshot(blocked, blocked, snapshot))
  assert.deepEqual(listImportSnapshots(blocked, 'workspace-a'), [])
  assert.equal(saveImportSnapshot(session, blocked, snapshot), false)
  assert.deepEqual(readImportSnapshot(session, undefined), snapshot)
})
