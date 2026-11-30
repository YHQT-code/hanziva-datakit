import { test } from 'node:test'
import assert from 'node:assert/strict'
import { findPipelineTask, forgetCompletedExercise, saveCompletedExercise, trackPipelineTask } from '../src/exerciseResume.ts'

class Store {
  values = new Map()
  get length() { return this.values.size }
  key(index) { return [...this.values.keys()][index] ?? null }
  getItem(key) { return this.values.get(key) ?? null }
  setItem(key, value) { this.values.set(key, value) }
  removeItem(key) { this.values.delete(key) }
}

test('exercise task survives closing a tab before and after completion', () => {
  const firstTab = new Store(), nextTab = new Store(), shared = new Store()
  trackPipelineTask(firstTab, shared, 'orders', true, '', 'task-a')
  assert.equal(findPipelineTask(nextTab, shared, 'orders', true), 'task-a')
  assert.equal(saveCompletedExercise(shared, 'orders', {id: 'task-a', revision: 1, created_at: 1}), true)
  trackPipelineTask(firstTab, shared, 'orders', true, 'task-a', '')
  assert.equal(findPipelineTask(nextTab, shared, 'orders', true), 'task-a')
  assert.equal(findPipelineTask(nextTab, shared, 'other', true), '')
  assert.equal(findPipelineTask(nextTab, shared, 'orders', false), '')
})

test('clearing an older task cannot erase a newer pending or completed pointer', () => {
  const firstTab = new Store(), nextTab = new Store(), shared = new Store()
  trackPipelineTask(firstTab, shared, 'orders', true, '', 'task-a')
  trackPipelineTask(nextTab, shared, 'orders', true, '', 'task-b')
  trackPipelineTask(firstTab, shared, 'orders', true, 'task-a', '')
  assert.equal(findPipelineTask(new Store(), shared, 'orders', true), 'task-b')
  saveCompletedExercise(shared, 'orders', {id: 'task-b', revision: 2, created_at: 2})
  forgetCompletedExercise(shared, 'orders', 'task-a')
  trackPipelineTask(nextTab, shared, 'orders', true, 'task-b', '')
  assert.equal(findPipelineTask(new Store(), shared, 'orders', true), 'task-b')
  forgetCompletedExercise(shared, 'orders', 'task-b')
  assert.equal(findPipelineTask(new Store(), shared, 'orders', true), '')
})

test('failed later task preserves last completed task; blocked storage is tolerated', () => {
  const tab = new Store(), shared = new Store()
  saveCompletedExercise(shared, 'orders', {id: 'task-a', revision: 1, created_at: 1})
  trackPipelineTask(tab, shared, 'orders', true, '', 'task-b')
  trackPipelineTask(tab, shared, 'orders', true, 'task-b', '')
  assert.equal(findPipelineTask(new Store(), shared, 'orders', true), 'task-a')
  const blocked = { getItem() { throw Error() }, setItem() { throw Error() }, removeItem() { throw Error() } }
  assert.equal(saveCompletedExercise(blocked, 'orders', {id: 'task-a', revision: 1, created_at: 1}), false)
  assert.equal(findPipelineTask(blocked, blocked, 'orders', true), '')
  assert.doesNotThrow(() => trackPipelineTask(blocked, blocked, 'orders', true, 'task-a', ''))
})

test('late recovery of an older revision cannot replace a newer completed delivery', () => {
  const shared = new Store(), oldTab = new Store(), newTab = new Store()
  trackPipelineTask(oldTab, shared, 'orders', true, '', 'task-a')
  trackPipelineTask(newTab, shared, 'orders', true, '', 'task-b')
  assert.equal(saveCompletedExercise(shared, 'orders', {id: 'task-b', revision: 2, created_at: 2}), true)
  trackPipelineTask(newTab, shared, 'orders', true, 'task-b', '')
  assert.equal(saveCompletedExercise(shared, 'orders', {id: 'task-a', revision: 1, created_at: 1}), true)
  trackPipelineTask(oldTab, shared, 'orders', true, 'task-a', '')
  assert.equal(findPipelineTask(new Store(), shared, 'orders', true), 'task-b')
})

test('equal revisions keep the more recently started completion and legacy references remain readable', () => {
  const shared = new Store()
  shared.setItem('datakit.order-exercise-completed.orders', 'old-id')
  assert.equal(findPipelineTask(new Store(), shared, 'orders', true), 'old-id')
  assert.equal(saveCompletedExercise(shared, 'orders', {id: 'task-b', revision: 2, created_at: 20}), true)
  assert.equal(saveCompletedExercise(shared, 'orders', {id: 'task-a', revision: 2, created_at: 10}), true)
  assert.equal(findPipelineTask(new Store(), shared, 'orders', true), 'task-b')
})

test('browser pointers are bounded without changing other datasets', () => {
  const shared = new Store()
  saveCompletedExercise(shared, 'other', {id: 'other', revision: 1, created_at: 1})
  for (let index = 0; index < 40; index++) {
    saveCompletedExercise(shared, 'orders', {id: `task-${index}`, revision: index, created_at: index})
  }
  assert.equal(shared.length, 33)
  assert.equal(findPipelineTask(new Store(), shared, 'orders', true), 'task-39')
  assert.equal(findPipelineTask(new Store(), shared, 'other', true), 'other')
})
