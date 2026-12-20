'use strict'

const steeringTasks = new Set(['goto', 'goto_waypoint', 'follow_player', 'wait'])

function routeTask (active, request, atomicMovement = false) {
  if (active.survival || request.survival_task || !request.requester_id) throw new Error('已有任务正在执行或等待生存条件恢复')
  const owner = active.requester_id && request.requester_id === active.requester_id &&
    request.requester_platform && active.requester_platform === request.requester_platform
  const controller = owner || request.authorized_controller === 'true' || request.approved_by_admin === true
  if (request.explicit_steer === 'true' && !controller) throw new Error('没有转向权限，当前任务不变')
  if (!controller) return 'queue'
  // A navigation path can itself be digging or placing. Its caller must
  // also check live movements before interrupting it.
  return steeringTasks.has(active.task_type) && !atomicMovement ? 'steer' : 'defer'
}

function nextTaskIndex (queue, active, atomicMovement) {
  if (['waiting_for_connection', 'running', 'suspended'].includes(active?.state)) {
    // A deferred request may interrupt only the run it was submitted against.
    // Recheck safety at the actual boundary, not only when we sent the receipt.
    return queue.findIndex(entry => entry.deferred_run_id === active.run_id &&
      routeTask(active, entry.request, atomicMovement) === 'steer')
  }
  const deferred = queue.findIndex(entry => entry.deferred_run_id != null)
  return deferred >= 0 ? deferred : queue.length ? 0 : -1
}

module.exports = { routeTask, nextTaskIndex }
