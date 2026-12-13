'use strict'

const { RESUMABLE_TYPES } = require('./task-store')

function canPauseNavigation(task, reason) {
  if (RESUMABLE_TYPES.has(task?.task_type)) return true
  return task?.survival === true && task.task_type === 'explore'
    && ['dangerous_target', 'low_health'].includes(reason)
}

function navigationThreatName(entity) {
  return entity ? String(entity.name || entity.mobType || 'unknown').slice(0, 40) : null
}

function suspendNavigationRecord(task, options = {}) {
  if (!task || task.state !== 'running') throw new Error('只能挂起正在执行的导航任务')
  const now = finiteTimestamp(options.now)
  const danger = options.reason === 'dangerous_target' || options.reason === 'low_health'
  const interruption = danger ? {
    reason: options.reason,
    threat: typeof options.threat === 'string' ? options.threat.slice(0, 40) : null,
    suspended_at_ms: now,
    resumed_at_ms: null
  } : task.navigation_interruption
  return {
    ...task,
    ...(interruption ? { navigation_interruption: interruption } : {}),
    run_id: options.runId,
    state: 'suspended',
    suspended_at_ms: now,
    updated_at_ms: now,
    suspension_reason: String(options.message || options.reason || 'survival').slice(0, 300),
    navigation_checkpoint: options.checkpoint || task.navigation_checkpoint || null
  }
}

function resumeNavigationRecord(task, options = {}) {
  if (!task || task.state !== 'suspended') throw new Error('只能恢复已挂起的导航任务')
  const now = finiteTimestamp(options.now)
  return {
    ...task,
    ...(task.navigation_interruption?.resumed_at_ms === null ? {
      navigation_interruption: { ...task.navigation_interruption, resumed_at_ms: now }
    } : {}),
    run_id: options.runId,
    state: 'waiting_for_connection',
    resumed: true,
    resumed_at_ms: now,
    updated_at_ms: now
  }
}

function finiteTimestamp(value) {
  const parsed = Number(value)
  return Number.isFinite(parsed) && parsed >= 0 ? parsed : Date.now()
}

module.exports = { canPauseNavigation, navigationThreatName, resumeNavigationRecord, suspendNavigationRecord }
