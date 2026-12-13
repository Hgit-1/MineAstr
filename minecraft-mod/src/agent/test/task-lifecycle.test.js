'use strict'

const assert = require('node:assert/strict')
const test = require('node:test')
const { canPauseNavigation, navigationThreatName, resumeNavigationRecord, suspendNavigationRecord } = require('../task-lifecycle')
const { RESUMABLE_TYPES } = require('../task-store')

test('survival explore can pause for danger without permitting replay after reconnect', () => {
  const explore = { task_id: 'surv-explore', task_type: 'explore', survival: true, state: 'running' }
  assert.equal(canPauseNavigation(explore, 'dangerous_target'), true)
  assert.equal(canPauseNavigation(explore, 'low_health'), true)
  assert.equal(canPauseNavigation(explore, 'connection_interrupted'), false)
  assert.equal(RESUMABLE_TYPES.has('explore'), false)
  assert.equal(canPauseNavigation({ ...explore, task_type: 'dig_block' }, 'dangerous_target'), false)
  assert.equal(navigationThreatName(null), null)
  const suspended = suspendNavigationRecord(explore, {
    now: 25, runId: 5, reason: 'dangerous_target', threat: navigationThreatName({ mobType: 'creeper' })
  })
  const resumed = resumeNavigationRecord(suspended, { now: 50, runId: 6 })
  assert.equal(resumed.task_id, 'surv-explore')
  assert.equal(resumed.navigation_interruption.threat, 'creeper')
  assert.equal(resumed.navigation_interruption.resumed_at_ms, 50)
})

test('survival suspension preserves navigation identity and checkpoint', () => {
  const running = {
    task_id: 'survival-goto', task_type: 'goto_waypoint', run_id: 4, state: 'running',
    accepted_at_ms: 100, navigation_checkpoint: { position: { x: 12, y: 70, z: -3 }, corridor_index: 2 }
  }
  const suspended = suspendNavigationRecord(running, {
    runId: 5, now: 200, reason: 'low_health', message: '生命值过低'
  })
  assert.equal(suspended.task_id, running.task_id)
  assert.equal(suspended.task_type, running.task_type)
  assert.equal(suspended.state, 'suspended')
  assert.equal(suspended.run_id, 5)
  assert.deepEqual(suspended.navigation_checkpoint, running.navigation_checkpoint)
  assert.equal(suspended.suspension_reason, '生命值过低')
})

test('survival resume allocates a fresh run and keeps the suspended record', () => {
  const suspended = suspendNavigationRecord({
    task_id: 'survival-goto', task_type: 'goto', run_id: 9, state: 'running'
  }, {
    runId: 10, now: 300, checkpoint: { position: { x: 20, y: 64, z: 20 } }
  })
  const resumed = resumeNavigationRecord(suspended, { runId: 11, now: 400 })
  assert.equal(resumed.state, 'waiting_for_connection')
  assert.equal(resumed.run_id, 11)
  assert.equal(resumed.resumed, true)
  assert.equal(resumed.resumed_at_ms, 400)
  assert.deepEqual(resumed.navigation_checkpoint, suspended.navigation_checkpoint)
})

test('danger interruption reports the threat and records local navigation resumption', () => {
  const first = suspendNavigationRecord({ task_id: 'surv-goto', state: 'running' }, {
    now: 10, runId: 1, reason: 'dangerous_target', threat: 'creeper'
  })
  assert.deepEqual(first.navigation_interruption, {
    reason: 'dangerous_target', threat: 'creeper', suspended_at_ms: 10, resumed_at_ms: null
  })
  const resumed = resumeNavigationRecord(first, { now: 20, runId: 2 })
  assert.equal(resumed.task_id, first.task_id)
  assert.equal(resumed.navigation_interruption.resumed_at_ms, 20)
  assert.equal(first.navigation_interruption.resumed_at_ms, null)
  const disconnected = suspendNavigationRecord({ ...resumed, state: 'running' }, {
    now: 30, runId: 3, reason: 'connection_interrupted'
  })
  assert.equal(resumeNavigationRecord(disconnected, { now: 40, runId: 4 }).navigation_interruption.resumed_at_ms, 20)
})

test('invalid lifecycle transitions are rejected', () => {
  assert.throws(() => suspendNavigationRecord({ state: 'failed' }), /正在执行/)
  assert.throws(() => resumeNavigationRecord({ state: 'running' }), /已挂起/)
})
