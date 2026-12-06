'use strict'

const assert = require('node:assert/strict')
const { EventEmitter } = require('node:events')
const test = require('node:test')
const { Vec3 } = require('vec3')
const {
  activateNearbyOpenable, applyPathfinderCollisionCompatibility, effectiveTimeoutMilliseconds,
  extendedExploreTarget, findCanopyExit, findCanopyExitPath, findEscapeCheckpoint, localAvoidanceCost,
  navigateTo, obstaclePoint, performPhysicalUnstuck, planGlobalRoute, recoveryStrategy,
  runPathfinderSegment
} = require('../navigation')

class GoalNear {
  constructor(x, y, z, range) {
    this.x = Math.floor(x)
    this.y = Math.floor(y)
    this.z = Math.floor(z)
    this.rangeSq = range * range
  }

  isEnd(node) {
    return (node.x - this.x) ** 2 + (node.y - this.y) ** 2 + (node.z - this.z) ** 2 <= this.rangeSq
  }
}

class GoalNearXZ {
  constructor(x, z, range) {
    this.x = Math.floor(x)
    this.z = Math.floor(z)
    this.rangeSq = range * range
  }

  isEnd(node) {
    return (node.x - this.x) ** 2 + (node.z - this.z) ** 2 <= this.rangeSq
  }
}

const fakeGoals = { GoalNear, GoalNearXZ }

test('applies the upstream collision epsilon only to Minecraft 1.21 physics', () => {
  const current = { version: '1.21.1', physics: { playerHalfWidth: 0.3, playerHeight: 1.8 } }
  const result = applyPathfinderCollisionCompatibility(current)
  assert.equal(result.applied, true)
  assert.equal(current.physics.playerHalfWidth, 0.30001)
  assert.equal(current.physics.playerHeight, 1.80001)

  const older = { version: '1.20.1', physics: { playerHalfWidth: 0.3, playerHeight: 1.8 } }
  assert.equal(applyPathfinderCollisionCompatibility(older).applicable, false)
  assert.equal(older.physics.playerHalfWidth, 0.3)
})

test('navigation interrupts low-air swimming, surfaces with jump and replans the same goal', async () => {
  const events = [], jumps = []
  const bot = fakeBot({ x: 0, y: 64, z: 0 }, async goal => {
    if (bot.pathfinder.calls === 1) {
      bot.oxygenLevel = 8
      bot.entity.position.y = 62
    } else {
      bot.entity.position = { x: goal.x, y: goal.y, z: goal.z }
    }
  })
  bot.blockAt = point => point.y < 66 ? { name: 'water', boundingBox: 'empty' } : { name: 'air', boundingBox: 'empty' }
  bot.setControlState = (name, value) => {
    jumps.push([name, value])
    if (value) bot.entity.position.y += 1
  }
  const result = await navigateTo(bot, fakeGoals, { x: 12, y: 65, z: 0 }, {
    timeoutMilliseconds: 3000, watchdogIntervalMilliseconds: 25,
    emit: event => events.push(event.type)
  })
  assert.equal(result.remaining_distance, 0)
  assert.equal(bot.pathfinder.calls, 2)
  assert.ok(events.includes('navigation_swim_recovery_completed'))
  assert.deepEqual(jumps.at(-1), ['jump', false])
})

test('a 32-chunk survey target uses local segments and stops at an observed cave', async () => {
  const goals = []
  const bot = fakeBot({ x: 0, y: 64, z: 0 }, async goal => {
    goals.push(goal.x)
    assert.ok(goal.x - bot.entity.position.x <= 24)
    bot.entity.position.x = goal.x
    if (bot.entity.position.x >= 48) return new Promise(() => {})
  })
  const keepAlive = setTimeout(() => {}, 2000)
  try {
    const result = await navigateTo(bot, fakeGoals, { x: 32 * 16, y: 64, z: 0 }, {
      exploreLeg: true, exploreBudgetDistance: 64, timeoutMilliseconds: 7000, watchdogIntervalMilliseconds: 25,
      observeProgress: () => bot.entity.position.x >= 48
    })
    assert.deepEqual(goals, [24, 48])
    assert.equal(result.observation_stop, true)
    assert.equal(result.actual.x, 48)
    assert.equal(result.remaining_distance, 464)
  } finally {
    clearTimeout(keepAlive)
  }
})

test('an exploration observation stops pathfinder without claiming the waypoint was reached', async () => {
  const bot = fakeBot({ x: 0, y: 64, z: 0 }, () => {
    bot.entity.position.x = 2
    return new Promise(() => {})
  })
  const keepAlive = setTimeout(() => {}, 1000)
  let controlsCleared = false
  bot.clearControlStates = () => { controlsCleared = true }
  try {
    const result = await navigateTo(bot, fakeGoals, { x: 12, y: 64, z: 0 }, {
      timeoutMilliseconds: 1500, watchdogIntervalMilliseconds: 25,
      observeProgress: () => bot.entity.position.x === 2
    })
    assert.equal(result.observation_stop, true)
    assert.equal(result.actual.x, 2)
    assert.equal(result.remaining_distance, 10)
    assert.equal(bot.pathfinder.calls, 1)
    assert.equal(controlsCleared, true)
  } finally { clearTimeout(keepAlive) }
})

test('navigation releases jump and refuses a blocked water column', async () => {
  const jumps = []
  const bot = fakeBot({ x: 0, y: 64, z: 0 }, async () => {})
  bot.oxygenLevel = 10
  bot.blockAt = point => point.y < 66 ? { name: 'water', boundingBox: 'empty' } : { name: 'stone', boundingBox: 'block' }
  bot.setControlState = (name, value) => jumps.push([name, value])
  await assert.rejects(navigateTo(bot, fakeGoals, { x: 12, y: 65, z: 0 }), { code: 'NAVIGATION_SWIM_BLOCKED' })
  assert.deepEqual(jumps, [['jump', false]])
  assert.equal(bot.pathfinder.calls, 0)
})

test('rejects pathfinder false-positive completion when the bot never moves', async () => {
  const bot = fakeBot({ x: 0, y: 64, z: 0 }, async () => {})
  const startedAt = Date.now()
  await assert.rejects(
    navigateTo(bot, fakeGoals, { x: 100, y: 64, z: 0 }, {
      timeoutMilliseconds: 10_000,
      stallTimeoutMilliseconds: 100,
      segmentTimeoutMilliseconds: 1_000,
      watchdogIntervalMilliseconds: 25
    }),
    error => error.code === 'NAVIGATION_FAILED' && /局部寻路长时间没有产生实际位移/.test(error.message) && /剩余=100/.test(error.message)
  )
  assert.equal(bot.pathfinder.calls, 20)
  assert.ok(Date.now() - startedAt >= 300)
})

test('keeps an early-resolved segment alive until delayed chunks allow the goal to be reached', async () => {
  const events = []
  const bot = fakeBot({ x: 0, y: 64, z: 0 }, async goal => {
    setTimeout(() => {
      bot.entity.position.x = goal.x
      bot.entity.position.z = goal.z
      bot.emit('goal_reached', goal)
    }, 80)
  })
  const result = await navigateTo(bot, fakeGoals, { x: 20, y: 64, z: 0 }, {
    timeoutMilliseconds: 10_000,
    stallTimeoutMilliseconds: 500,
    segmentTimeoutMilliseconds: 1_000,
    watchdogIntervalMilliseconds: 25,
    emit: event => events.push(event)
  })
  assert.equal(result.remaining_distance, 0)
  assert.equal(bot.pathfinder.calls, 1)
  assert.equal(events.filter(event => event.type === 'navigation_pathfinder_early_resolve').length, 1)
  assert.equal(events.filter(event => event.type === 'navigation_segment_incomplete').length, 0)
})

test('keeps the best partial path alive after goto reports NoPath at a chunk boundary', async () => {
  const events = []
  const bot = fakeBot({ x: 0, y: 64, z: 0 }, goal => {
    setTimeout(() => {
      bot.entity.position.x = goal.x
      bot.entity.position.z = goal.z
      bot.emit('goal_reached', goal)
    }, 80)
    const error = new Error('No path to the goal!')
    error.name = 'NoPath'
    return Promise.reject(error)
  })
  const result = await navigateTo(bot, fakeGoals, { x: 20, y: 64, z: 0 }, {
    timeoutMilliseconds: 10_000,
    stallTimeoutMilliseconds: 500,
    segmentTimeoutMilliseconds: 1_000,
    watchdogIntervalMilliseconds: 25,
    emit: event => events.push(event)
  })
  assert.equal(result.remaining_distance, 0)
  assert.equal(bot.pathfinder.calls, 1)
  const incomplete = events.find(event => event.type === 'navigation_pathfinder_incomplete_plan')
  assert.equal(incomplete.reason, 'NoPath')
  assert.equal(events.filter(event => event.type === 'navigation_segment_incomplete').length, 0)
})

test('still fails a permanent NoPath after watchdog-bounded recovery attempts', async () => {
  const events = []
  const bot = fakeBot({ x: 0, y: 64, z: 0 }, () => {
    const error = new Error('No path to the goal!')
    error.name = 'NoPath'
    return Promise.reject(error)
  })
  await assert.rejects(
    navigateTo(bot, fakeGoals, { x: 20, y: 64, z: 0 }, {
      timeoutMilliseconds: 10_000,
      stallTimeoutMilliseconds: 100,
      segmentTimeoutMilliseconds: 1_000,
      watchdogIntervalMilliseconds: 25,
      emit: event => events.push(event)
    }),
    error => error.code === 'NAVIGATION_FAILED' && /局部寻路长时间没有产生实际位移/.test(error.message)
  )
  assert.equal(bot.pathfinder.calls, 20)
  assert.equal(events.filter(event => event.type === 'navigation_global_replanned').length, 3)
  assert.equal(events.filter(event => event.type === 'navigation_pathfinder_incomplete_plan').length, 20)
  assert.equal(events.filter(event => event.type === 'navigation_watchdog_triggered').length, 20)
})

test('segments a long route and verifies the final three-dimensional goal', async () => {
  const bot = fakeBot({ x: 0, y: 70, z: 0 }, async goal => {
    if (goal instanceof GoalNearXZ) {
      bot.entity.position.x = goal.x
      bot.entity.position.z = goal.z
    } else {
      bot.entity.position.x = goal.x
      bot.entity.position.y = goal.y
      bot.entity.position.z = goal.z
    }
  })
  const result = await navigateTo(bot, fakeGoals, { x: 100, y: 80, z: 0 }, { timeoutMilliseconds: 10_000 })
  assert.equal(result.actual.x, 100)
  assert.equal(result.actual.y, 80)
  assert.equal(result.remaining_distance, 0)
  assert.ok(result.path_segments >= 5)
})

test('replans after a partial pathfinder resolve while measurable progress continues', async () => {
  const bot = fakeBot({ x: 0, y: 64, z: 0 }, async goal => {
    const targetX = goal.x
    bot.entity.position.x += Math.sign(targetX - bot.entity.position.x) * Math.min(8, Math.abs(targetX - bot.entity.position.x))
  })
  const result = await navigateTo(bot, fakeGoals, { x: 40, y: 64, z: 0 }, { timeoutMilliseconds: 10_000 })
  assert.ok(result.remaining_distance <= 2)
  assert.ok(bot.pathfinder.calls > 2)
})

test('watchdog cancels a local pathfinder call that never settles', async () => {
  const events = []
  const bot = fakeBot({ x: 0, y: 64, z: 0 }, () => {
    bot.emit('path_update', {
      status: 'success', visitedNodes: 9, generatedNodes: 14,
      path: [{ x: 1, y: 64, z: 0, toBreak: [{ x: 1, y: 64, z: 0 }], toPlace: [] }]
    })
    bot.emit('path_reset', 'stuck')
    return new Promise(() => {})
  })
  bot.entity.onGround = false
  bot.entity.velocity = { x: 0, y: 0, z: 0 }
  bot.blockAt = () => ({ name: 'oak_log' })
  const startedAt = Date.now()
  await assert.rejects(
    navigateTo(bot, fakeGoals, { x: 20, y: 64, z: 0 }, {
      timeoutMilliseconds: 10_000,
      stallTimeoutMilliseconds: 100,
      actionStallTimeoutMilliseconds: 300,
      segmentTimeoutMilliseconds: 1_000,
      watchdogIntervalMilliseconds: 25,
      emit: event => events.push(event)
    }),
    error => error.code === 'NAVIGATION_FAILED' && /局部寻路长时间没有产生实际位移/.test(error.message)
  )
  assert.ok(Date.now() - startedAt < 3_000)
  assert.equal(bot.pathfinder.calls, 20)
  assert.equal(bot.pathfinder.cancellations, 20)
  assert.deepEqual(
    events.filter(event => event.type === 'navigation_segment_started').slice(0, 5).map(event => event.recovery_offset),
    [0, 3, -3, 5, -5]
  )
  assert.equal(events.filter(event => event.type === 'navigation_global_replanned').length, 3)
  assert.equal(events.filter(event => event.type === 'navigation_watchdog_triggered').length, 20)
  const diagnostics = events.find(event => event.type === 'navigation_watchdog_triggered').diagnostics
  assert.equal(diagnostics.on_ground, false)
  assert.equal(diagnostics.last_path_reset, 'stuck')
  assert.equal(diagnostics.last_path_update.first_action.to_break[0].name, 'oak_log')
  assert.deepEqual(
    events.find(event => event.type === 'navigation_segment_incomplete').avoidance_point,
    { x: 1, y: 64, z: 0 }
  )
  assert.equal(bot.pathfinder.movements.exclusionAreasStep.length, 0)
})

test('cycles distinct bounded physical recovery strategies', () => {
  assert.deepEqual([0, 1, 2, 3, 4].map(index => recoveryStrategy(index).name), [
    'forward_jump_sprint', 'backward_jump', 'strafe_left_jump', 'strafe_right_jump', 'forward_jump_sprint'
  ])
})

test('a stalled terrain walk replans without a blind jump off the ledge', async () => {
  const events = []
  let calls = 0
  const bot = fakeBot({ x: -470.5, y: 63, z: 50.4 }, goal => {
    if (++calls === 1) return new Promise(() => {})
    Object.assign(bot.entity.position, { x: goal.x, y: goal.y, z: goal.z })
  })
  bot.look = async () => assert.fail('unverified escape heading must not be used')
  bot.setControlState = (control, enabled) => {
    if (enabled) assert.fail(`unverified escape must not press ${control}`)
  }
  await navigateTo(bot, fakeGoals, { x: -469, y: 63, z: 48 }, {
    allowPhysicalUnstuck: false, timeoutMilliseconds: 3000,
    stallTimeoutMilliseconds: 100, watchdogIntervalMilliseconds: 25,
    sprintPolicy: { enabled: false }, emit: event => events.push(event)
  })
  assert.ok(events.some(event => event.code === 'NAVIGATION_STALLED'))
  assert.ok(calls > 1)
  assert.ok(!events.some(event => event.type === 'navigation_physical_unstuck'))
})

test('requests restricted server unembedding after three true zero-movement recoveries and resumes', async () => {
  const events = []
  const enabledControls = []
  let released = false
  const bot = fakeBot({ x: 0, y: 64, z: 0 }, goal => {
    if (!released) return new Promise(() => {})
    bot.entity.position.x = goal.x
    bot.entity.position.z = goal.z
    if (goal instanceof GoalNear) bot.entity.position.y = goal.y
  })
  bot.look = async () => {}
  bot.blockAt = position => position.y <= 63
    ? { name: 'grass_block', boundingBox: 'block' }
    : { name: 'air', boundingBox: 'empty' }
  bot.setControlState = (control, enabled) => {
    if (enabled) enabledControls.push(control)
  }

  const result = await navigateTo(bot, fakeGoals, { x: 20, y: 64, z: 0 }, {
    timeoutMilliseconds: 10_000,
    stallTimeoutMilliseconds: 100,
    segmentTimeoutMilliseconds: 1_000,
    watchdogIntervalMilliseconds: 25,
    unstuckMovementMilliseconds: 100,
    emit(event) {
      events.push(event)
      if (event.type === 'navigation_server_unembed_requested') {
        // Simulate the authoritative server accepting a validated neighboring
        // rescue point and sending the corrected position back to Mineflayer.
        released = true
        bot.entity.position.x = 1
      }
    }
  })

  assert.equal(result.remaining_distance, 0)
  assert.equal(events.filter(event => event.type === 'navigation_server_unembed_requested').length, 1)
  assert.deepEqual(events.filter(event => event.type === 'navigation_physical_unstuck').map(event => event.strategy), [
    'forward_jump_sprint', 'backward_jump', 'strafe_left_jump'
  ])
  assert.ok(enabledControls.includes('forward'))
  assert.ok(enabledControls.includes('back'))
  assert.ok(enabledControls.includes('left'))
  assert.equal(events.filter(event => event.type === 'navigation_global_replanned').length, 0)
})

test('authoritative collision requests a vertical server lift before applying indoor movement controls', async () => {
  const events = []
  const startedAt = Date.now()
  let released = false
  let collisionFree = false
  const bot = fakeBot({ x: 0, y: 64, z: 0 }, goal => {
    if (!released) return new Promise(() => {})
    bot.entity.position.x = goal.x
    bot.entity.position.y = goal.y
    bot.entity.position.z = goal.z
  })
  bot.setControlState = () => assert.fail('embedded player must not receive blind movement controls')

  const result = await navigateTo(bot, fakeGoals, { x: 20, y: 65, z: 0 }, {
    timeoutMilliseconds: 10_000,
    stallTimeoutMilliseconds: 5_000,
    segmentTimeoutMilliseconds: 3_000,
    watchdogIntervalMilliseconds: 25,
    getServerAwareness: () => ({ server_physics: { collision_free: collisionFree } }),
    emit(event) {
      events.push(event)
      if (event.type === 'navigation_server_unembed_requested') {
        released = true
        collisionFree = true
        bot.entity.position.y = 65
      }
    }
  })

  assert.equal(result.remaining_distance, 0)
  assert.ok(Date.now() - startedAt < 2_500)
  assert.equal(events.find(event => event.type === 'navigation_watchdog_triggered')?.code,
    'NAVIGATION_SERVER_COLLISION')
  const request = events.find(event => event.type === 'navigation_server_unembed_requested')
  assert.equal(request.attempt, 1)
  assert.equal(request.strategy, 'authoritative_collision_lift')
  assert.deepEqual(request.position, { x: 0, y: 64, z: 0 })
  assert.deepEqual(request.target, { x: 20, y: 65, z: 0 })
  assert.equal(events.filter(event => event.type === 'navigation_physical_unstuck').length, 0)
  const segments = events.filter(event => event.type === 'navigation_segment_started')
  assert.equal(segments.length, 2)
  assert.equal(segments[1].recovery_offset, 0)
  assert.deepEqual(segments[1].checkpoint, { x: 20, y: 65, z: 0 })
  assert.equal(events.find(event => event.type === 'navigation_global_replanned')?.reason, 'server_unembed')
})

test('includes authoritative server physics in watchdog diagnostics', async () => {
  const events = []
  const bot = fakeBot({ x: 0, y: 64, z: 0 }, () => new Promise(() => {}))
  await assert.rejects(navigateTo(bot, fakeGoals, { x: 20, y: 64, z: 0 }, {
    timeoutMilliseconds: 10_000,
    stallTimeoutMilliseconds: 25,
    segmentTimeoutMilliseconds: 100,
    watchdogIntervalMilliseconds: 25,
    getServerAwareness: () => ({ server_physics: { pose: 'standing', collision_free: false } }),
    emit: event => events.push(event)
  }))
  const watchdog = events.find(event => event.type === 'navigation_watchdog_triggered')
  assert.deepEqual(watchdog.diagnostics.server_authority, { pose: 'standing', collision_free: false })
})

test('marks the block ahead of a stall as a temporary path cost', () => {
  const point = obstaclePoint({ x: 10, y: 64, z: 10 }, { x: 20, y: 64, z: 10 })
  assert.deepEqual(point, { x: 11, y: 64, z: 10 })
  assert.equal(localAvoidanceCost({ position: { x: 11, y: 64, z: 10 } }, [point]), 32)
  assert.equal(localAvoidanceCost({ position: { x: 14, y: 64, z: 10 } }, [point]), 0)
})

test('uses a lateral recovery checkpoint after a stuck segment', async () => {
  const events = []
  let call = 0
  const bot = fakeBot({ x: 0, y: 64, z: 0 }, goal => {
    call += 1
    if (call === 1) return new Promise(() => {})
    bot.entity.position.x = goal.x
    bot.entity.position.z = goal.z
    if (goal instanceof GoalNear) bot.entity.position.y = goal.y
  })
  const result = await navigateTo(bot, fakeGoals, { x: 20, y: 64, z: 0 }, {
    timeoutMilliseconds: 10_000,
    stallTimeoutMilliseconds: 100,
    actionStallTimeoutMilliseconds: 300,
    segmentTimeoutMilliseconds: 1_000,
    watchdogIntervalMilliseconds: 25,
    emit: event => events.push(event)
  })
  assert.equal(result.remaining_distance, 0)
  assert.ok(bot.pathfinder.cancellations >= 1)
  const recovery = events.find(event => event.type === 'navigation_segment_started' && event.recovery_offset === 3)
  assert.deepEqual(recovery.checkpoint, { x: 4, y: 64, z: 3 })
})

test('uses bounded player controls to escape a collision before replanning', async () => {
  const events = []
  let call = 0
  const bot = fakeBot({ x: 0, y: 64, z: 0 }, goal => {
    call += 1
    if (call === 1) return new Promise(() => {})
    bot.entity.position.x = goal.x
    bot.entity.position.z = goal.z
    if (goal instanceof GoalNear) bot.entity.position.y = goal.y
  })
  bot.look = async () => {}
  bot.blockAt = position => position.y <= 63
    ? { name: 'grass_block', boundingBox: 'block' }
    : { name: 'air', boundingBox: 'empty' }
  bot.setControlState = (control, enabled) => {
    if (control === 'forward' && enabled) bot.entity.position.x += 2
  }

  const result = await navigateTo(bot, fakeGoals, { x: 20, y: 64, z: 0 }, {
    timeoutMilliseconds: 10_000,
    stallTimeoutMilliseconds: 100,
    segmentTimeoutMilliseconds: 1_000,
    watchdogIntervalMilliseconds: 25,
    unstuckMovementMilliseconds: 100,
    emit: event => events.push(event)
  })

  assert.equal(result.remaining_distance, 0)
  const recovery = events.find(event => event.type === 'navigation_physical_unstuck')
  assert.equal(recovery.attempted, true)
  assert.ok(recovery.moved_distance >= 2)
  assert.equal(bot.pathfinder.cancellations, 1)
})

test('physical unstuck never crosses an Agent forbidden region', async () => {
  const bot = fakeBot({ x: 0, y: 64, z: 0 }, async () => {})
  bot.blockAt = position => position.y <= 63
    ? { name: 'grass_block', boundingBox: 'block' }
    : { name: 'air', boundingBox: 'empty' }
  bot.setControlState = () => assert.fail('forbidden recovery must not apply controls')
  const result = await performPhysicalUnstuck(bot, { x: 20, y: 64, z: 0 }, {
    isForbidden: () => true
  })
  assert.deepEqual(result, { attempted: false, reason: 'forbidden_direction' })
})

test('three-dimensional recovery prefers safe ground over repeating a tree collision', () => {
  const bot = {
    blockAt(position) {
      const key = `${position.x},${position.y},${position.z}`
      if (key === '3,63,0') return { name: 'grass_block', boundingBox: 'block' }
      if (key === '3,64,0' || key === '3,65,0') return { name: 'air', boundingBox: 'empty' }
      return { name: 'oak_log', boundingBox: 'block' }
    }
  }
  const escape = findEscapeCheckpoint(bot, { x: 0, y: 64, z: 0 }, { x: 20, y: 64, z: 0 }, 3)
  assert.deepEqual(escape, { x: 3, y: 64, z: 0 })
})

test('plans an explicit three-dimensional exit when standing on a tree canopy', () => {
  const bot = {
    entity: { position: { x: 0, y: 72, z: 0 } },
    blockAt(position) {
      const supports = new Map([[0, 71], [1, 71], [2, 69], [3, 66], [4, 63]])
      const supportY = position.z === 0 ? supports.get(position.x) : null
      if (position.y === supportY) {
        return { name: position.x === 4 ? 'grass_block' : 'oak_leaves', boundingBox: 'block' }
      }
      if (supportY != null && (position.y === supportY + 1 || position.y === supportY + 2)) {
        return { name: 'air', boundingBox: 'empty' }
      }
      return { name: 'oak_log', boundingBox: 'block' }
    }
  }
  const exit = findCanopyExit(bot, bot.entity.position, { x: 100, y: 64, z: 0 })
  assert.deepEqual(exit, { x: 4, y: 64, z: 0, require_y: true, purpose: 'canopy_exit' })
  const path = findCanopyExitPath(bot, bot.entity.position, { x: 100, y: 64, z: 0 })
  assert.ok(path.length >= 3)
  for (let index = 1; index < path.length; index++) assert.ok(path[index - 1].y - path[index].y <= 3)
})

test('uses hierarchical A-star for routes longer than 512 blocks', () => {
  const route = planGlobalRoute({ x: 0, y: 64, z: 0 }, { x: 800, y: 64, z: 0 }, {
    cache: { planLongDistanceCorridor: () => [{ x: 400, y: 64, z: 0 }, { x: 800, y: 64, z: 0 }] }
  })
  assert.equal(route.backend, 'hierarchical-chunk-a-star')
  assert.equal(route.points.length, 2)
})

test('activates a nearby wooden or server-described Mod door', async () => {
  const activated = []
  let open = false
  const bot = {
    entity: { position: { x: 0, y: 64, z: 0 } },
    blockAt(position) {
      return position.x === 1 && position.y === 64 && position.z === 0
        ? { name: 'mod_door', position, getProperties: () => ({ open }) } : { name: 'air', position }
    },
    async activateBlock(block) { activated.push(block.position); open = true }
  }
  const result = await activateNearbyOpenable(bot, position =>
    position.x === 1 && position.y === 64 && position.z === 0 ? { openable: true, id: 'mod:door' } : null)
  assert.equal(result.activated, true)
  assert.equal(activated.length, 1)
  assert.ok(activated[0] instanceof Vec3)
  assert.deepEqual({ x: activated[0].x, y: activated[0].y, z: activated[0].z }, { x: 1, y: 64, z: 0 })
})

test('opens a server-described Mod door in the direct corridor before pathfinding can dig around it', async () => {
  const events = []
  let open = false
  let activations = 0
  const bot = fakeBot({ x: 0, y: 64, z: 0 }, goal => {
    assert.equal(open, true)
    bot.entity.position.x = goal.x
    bot.entity.position.y = goal.y
    bot.entity.position.z = goal.z
  })
  bot.blockAt = position => ({
    name: position.x === 1 && position.y === 64 && position.z === 0 ? '' : 'air',
    position: { ...position }, boundingBox: open ? 'empty' : 'block',
    getProperties: () => ({ open })
  })
  bot.activateBlock = async block => {
    assert.deepEqual(block.position, { x: 1, y: 64, z: 0 })
    activations += 1
    open = true
  }

  const result = await navigateTo(bot, fakeGoals, { x: 4, y: 64, z: 0 }, {
    timeoutMilliseconds: 10_000,
    blockAwareness: position => position.x === 1 && position.y === 64 && position.z === 0
      ? { id: 'biomesoplenty:redwood_door', openable: true, hand_openable: true, open }
      : null,
    emit: event => events.push(event)
  })

  assert.equal(result.remaining_distance, 0)
  assert.equal(activations, 1)
  assert.equal(bot.pathfinder.calls, 1)
  assert.ok(events.some(event => event.type === 'navigation_openable_activated'))
  assert.equal(events.some(event => event.type === 'navigation_physical_unstuck'), false)
})

test('uses the authoritative nearby-block list for a Mod door outside the local two-block scan', async () => {
  let open = false
  let activations = 0
  const door = { id: 'biomesoplenty:redwood_door', x: 3, y: 64, z: 2,
    openable: true, hand_openable: true, open: false }
  const bot = fakeBot({ x: 0, y: 64, z: 0 }, goal => {
    assert.equal(open, true)
    bot.entity.position.x = goal.x
    bot.entity.position.y = goal.y
    bot.entity.position.z = goal.z
  })
  bot.blockAt = position => {
    assert.ok(position instanceof Vec3)
    return { name: '', position: { ...position }, boundingBox: open ? 'empty' : 'block',
      getProperties: () => ({ open }) }
  }
  bot.activateBlock = async block => {
    assert.deepEqual(block.position, { x: 3, y: 64, z: 2 })
    activations += 1
    open = true
  }
  const result = await navigateTo(bot, fakeGoals, { x: 6, y: 64, z: 3 }, {
    timeoutMilliseconds: 10_000,
    blockAwareness: position => position.x === 3 && position.y === 64 && position.z === 2
      ? { ...door, open } : null,
    getServerAwareness: () => ({ nearby_blocks: [{ ...door, open }] })
  })
  assert.equal(result.remaining_distance, 0)
  assert.equal(activations, 1)
  assert.equal(bot.pathfinder.calls, 1)
})

test('fails safely instead of digging through a building when a Mod door cannot be confirmed open', async () => {
  const events = []
  let activations = 0
  const bot = fakeBot({ x: 0, y: 64, z: 0 }, () => assert.fail('pathfinding must not start past an unconfirmed door'))
  bot.blockAt = position => ({
    name: position.x === 1 && position.y === 64 && position.z === 0 ? '' : 'air',
    position: { ...position }, boundingBox: 'block', getProperties: () => ({ open: false })
  })
  bot.activateBlock = async () => { activations += 1 }
  bot.setControlState = () => assert.fail('physical recovery must not run at an unconfirmed door')

  await assert.rejects(navigateTo(bot, fakeGoals, { x: 4, y: 64, z: 0 }, {
    timeoutMilliseconds: 10_000,
    blockAwareness: position => position.x === 1 && position.y === 64 && position.z === 0
      ? { id: 'biomesoplenty:redwood_door', openable: true, hand_openable: true, open: false }
      : null,
    emit: event => events.push(event)
  }), error => error.code === 'NAVIGATION_OPENABLE_FAILED')

  assert.equal(activations, 2)
  assert.equal(bot.pathfinder.calls, 0)
  assert.equal(events.some(event => event.type === 'navigation_physical_unstuck'), false)
})

test('does not treat steady slow movement as a stall', async () => {
  const bot = fakeBot({ x: 0, y: 64, z: 0 }, goal => new Promise(resolve => {
    const timer = setInterval(() => {
      bot.entity.position.x = Math.min(goal.x, bot.entity.position.x + 0.5)
      if (bot.entity.position.x >= goal.x) {
        clearInterval(timer)
        resolve()
      }
    }, 30)
  }))
  const result = await navigateTo(bot, fakeGoals, { x: 6, y: 64, z: 0 }, {
    timeoutMilliseconds: 10_000,
    stallTimeoutMilliseconds: 100,
    segmentTimeoutMilliseconds: 1_000,
    watchdogIntervalMilliseconds: 25,
    tolerance: 1
  })
  assert.equal(result.remaining_distance, 0)
  assert.equal(bot.pathfinder.cancellations, 0)
})

test('grants a longer no-movement budget while pathfinder is mining', async () => {
  let mining = true
  const bot = fakeBot({ x: 0, y: 64, z: 0 }, goal => new Promise(resolve => {
    setTimeout(() => {
      bot.entity.position.x = goal.x
      bot.entity.position.y = goal.y
      bot.entity.position.z = goal.z
      mining = false
      resolve()
    }, 180)
  }))
  bot.pathfinder.isMining = () => mining
  const result = await navigateTo(bot, fakeGoals, { x: 6, y: 64, z: 0 }, {
    timeoutMilliseconds: 10_000,
    stallTimeoutMilliseconds: 100,
    actionStallTimeoutMilliseconds: 300,
    segmentTimeoutMilliseconds: 1_000,
    watchdogIntervalMilliseconds: 25,
    tolerance: 1
  })
  assert.equal(result.remaining_distance, 0)
  assert.equal(bot.pathfinder.cancellations, 0)
})

test('uses the short interaction watchdog instead of the building timeout', async () => {
  const bot = fakeBot({ x: 0, y: 64, z: 0 }, () => new Promise(() => {}))
  bot.pathfinder.isInteracting = () => true
  const startedAt = Date.now()
  await assert.rejects(runPathfinderSegment(bot, new GoalNear(4, 64, 0, 1), {
    deadlineMilliseconds: 1_000,
    stallTimeoutMilliseconds: 500,
    actionStallTimeoutMilliseconds: 800,
    interactionStallTimeoutMilliseconds: 100,
    watchdogIntervalMilliseconds: 25,
    assertActive() {}, emit() {}, attempt: 1
  }), error => error.code === 'NAVIGATION_STALLED' && error.diagnostics.interacting === true)
  assert.ok(Date.now() - startedAt < 400)
})

test('fails and replans immediately when an openable reports no state change', async () => {
  const bot = fakeBot({ x: 0, y: 64, z: 0 }, () => new Promise(() => {}))
  setTimeout(() => bot.emit('path_interaction_failed', new Error('openable state unchanged')), 30)
  await assert.rejects(runPathfinderSegment(bot, new GoalNear(4, 64, 0, 1), {
    deadlineMilliseconds: 1_000,
    stallTimeoutMilliseconds: 500,
    actionStallTimeoutMilliseconds: 800,
    interactionStallTimeoutMilliseconds: 100,
    watchdogIntervalMilliseconds: 25,
    assertActive() {}, emit() {}, attempt: 1
  }), error => error.code === 'NAVIGATION_INTERACTION_FAILED')
})

test('aborts immediately when the executor rejects digging a protected structure', async () => {
  const bot = fakeBot({ x: 0, y: 64, z: 0 }, () => new Promise(() => {}))
  setTimeout(() => bot.emit('path_dig_protected', {
    name: 'glass', position: { x: 1, y: 64, z: 0 }, mineastrBreakProtected: true
  }), 30)
  await assert.rejects(runPathfinderSegment(bot, new GoalNear(4, 64, 0, 1), {
    deadlineMilliseconds: 1_000,
    stallTimeoutMilliseconds: 500,
    actionStallTimeoutMilliseconds: 800,
    interactionStallTimeoutMilliseconds: 100,
    watchdogIntervalMilliseconds: 25,
    assertActive() {}, emit() {}, attempt: 1
  }), error => error.code === 'NAVIGATION_PROTECTED_BLOCK'
    && error.protected_block?.structure_protected === true)
})

test('cancels an in-flight local path as soon as the task is canceled', async () => {
  let active = true
  const bot = fakeBot({ x: 0, y: 64, z: 0 }, () => new Promise(() => {}))
  setTimeout(() => { active = false }, 60)
  await assert.rejects(
    navigateTo(bot, fakeGoals, { x: 20, y: 64, z: 0 }, {
      timeoutMilliseconds: 10_000,
      stallTimeoutMilliseconds: 1_000,
      segmentTimeoutMilliseconds: 2_000,
      watchdogIntervalMilliseconds: 25,
      assertActive() {
        if (!active) {
          const error = new Error('任务已取消')
          error.code = 'TASK_CANCELED'
          throw error
        }
      }
    }),
    error => error.code === 'TASK_CANCELED'
  )
  assert.equal(bot.pathfinder.cancellations, 1)
})

function fakeBot(position, goto) {
  return Object.assign(new EventEmitter(), {
    entity: { position: { ...position } },
    pathfinder: {
      calls: 0,
      cancellations: 0,
      movements: { exclusionAreasStep: [] },
      async goto(goal) {
        this.calls += 1
        return goto(goal)
      },
      setGoal(goal) {
        if (goal === null) this.cancellations += 1
      },
      isMining() {
        return false
      },
      isBuilding() {
        return false
      }
    },
    clearControlStates() {}
  })
}

// ---------------------------------------------------------------------------
// Sprint governor, wired into a real navigateTo() run
//
// The policy unit tests pin the rule; these pin the wiring, because the whole
// bug was that nothing owned `bot.setControlState('sprint', ...)`.
// ---------------------------------------------------------------------------

function openBot(position, goto, options = {}) {
  const bot = fakeBot(position, goto)
  const controls = { forward: false, jump: false, sprint: false }
  const height = options.floorY ?? 64
  bot.controlState = controls
  bot.food = options.food ?? 20
  bot.entities = options.entities || {}
  bot.entity.onGround = true
  bot.entity.isInWater = false
  bot.entity.isInLava = false
  bot.entity.isInWeb = false
  bot.entity.isCollidedHorizontally = false
  bot.blockAt = options.blockAt || ((point) => ({
    name: point.y < height ? 'stone' : 'air',
    boundingBox: point.y < height ? 'block' : 'empty'
  }))
  bot.setControlState = (name, value) => { controls[name] = value }
  bot.controlStatesSeen = []
  const originalSet = bot.setControlState
  bot.setControlState = (name, value) => {
    if (name === 'sprint') bot.controlStatesSeen.push(value)
    originalSet(name, value)
  }
  return bot
}

// A path that takes measurable time, so the watchdog tick (and therefore the
// sprint governor) actually runs. A synchronous goto would leave no sample.
function steppingGoto(bot, millisecondsPerBlock = 25) {
  return async (goal) => {
    for (let guard = 0; guard < 400; guard++) {
      const targetX = Number(goal.x)
      if (Math.abs(targetX - bot.entity.position.x) < 0.6) return
      bot.entity.position.x += Math.sign(targetX - bot.entity.position.x)
      await new Promise(resolve => setTimeout(resolve, millisecondsPerBlock))
    }
  }
}

test('a long flat walk turns sprint on and releases it before the goal', async () => {
  const bot = openBot({ x: 0, y: 64, z: 0 }, null)
  bot.pathfinder.goto = steppingGoto(bot)
  const events = []
  await navigateTo(bot, fakeGoals, { x: 30, y: 64, z: 0 }, {
    timeoutMilliseconds: 20_000,
    watchdogIntervalMilliseconds: 20,
    segmentTimeoutMilliseconds: 3_000,
    segmentLength: 48,
    emit: (event) => events.push(event)
  })
  const changes = events.filter(event => event.type === 'navigation_sprint_changed')
  assert.ok(changes.length > 0, 'the governor must emit at least one decision')
  assert.ok(changes.some(event => event.sprint === true), 'flat open ground must be sprinted')
  // Sprint must not still be on when the call returns, whatever the path did.
  assert.equal(bot.controlState.sprint, false)
  assert.equal(bot.controlStatesSeen.at(-1), false, 'the last sprint write must be a release')
})

test('sprint is never granted beside water, so a shoreline is walked', async () => {
  const bot = openBot({ x: 0, y: 64, z: 0 }, async (goal) => {
    bot.entity.position.x += Math.sign(goal.x - bot.entity.position.x)
  }, {
    // The whole northern side of the path is an ocean.
    blockAt: (point) => point.z >= 1 && point.y <= 64
      ? { name: 'water', boundingBox: 'empty' }
      : { name: point.y < 64 ? 'stone' : 'air', boundingBox: point.y < 64 ? 'block' : 'empty' }
  })
  const events = []
  await navigateTo(bot, fakeGoals, { x: 20, y: 64, z: 0 }, {
    timeoutMilliseconds: 20_000,
    watchdogIntervalMilliseconds: 20,
    segmentTimeoutMilliseconds: 2_000,
    emit: (event) => events.push(event)
  })
  const grants = events.filter(event => event.type === 'navigation_sprint_changed' && event.sprint === true)
  assert.equal(grants.length, 0, `a shoreline must not sprint (granted for ${grants[0]?.reason})`)
})

test('sprint is not granted when hunger is at the vanilla threshold', async () => {
  const bot = openBot({ x: 0, y: 64, z: 0 }, async (goal) => {
    bot.entity.position.x += Math.sign(goal.x - bot.entity.position.x) * 2
  }, { food: 6 })
  const events = []
  await navigateTo(bot, fakeGoals, { x: 24, y: 64, z: 0 }, {
    timeoutMilliseconds: 20_000,
    watchdogIntervalMilliseconds: 20,
    segmentTimeoutMilliseconds: 2_000,
    emit: (event) => events.push(event)
  })
  const grants = events.filter(event => event.type === 'navigation_sprint_changed' && event.sprint === true)
  assert.equal(grants.length, 0)
  assert.equal(bot.controlState.sprint, false)
})

test('the navigation result reports the sprint ratio it actually used', async () => {
  const bot = openBot({ x: 0, y: 64, z: 0 }, null)
  bot.pathfinder.goto = steppingGoto(bot)
  const result = await navigateTo(bot, fakeGoals, { x: 20, y: 64, z: 0 }, {
    timeoutMilliseconds: 20_000,
    watchdogIntervalMilliseconds: 20,
    segmentTimeoutMilliseconds: 3_000
  })
  assert.ok(result.sprint, 'a navigation receipt must carry sprint telemetry')
  assert.ok(result.sprint.samples > 0)
  assert.ok(result.sprint.sprint_ratio >= 0 && result.sprint.sprint_ratio <= 1)
})

// ---------------------------------------------------------------------------
// Exploration leg extension
// ---------------------------------------------------------------------------

test('an exploration leg is extended past a 5-block candidate', () => {
  const bot = openBot({ x: 0, y: 64, z: 0 }, async () => {})
  const request = { x: 5, y: 64, z: 0 }
  const plain = extendedExploreTarget(bot, request, {})
  assert.equal(plain, null, 'a precise walk must never be extended')

  const extension = extendedExploreTarget(bot, request, { observeProgress: () => false })
  assert.ok(extension, 'a survey must be extended on open ground')
  assert.equal(extension.requested_distance, 5)
  assert.ok(extension.extended_distance >= 20 && extension.extended_distance <= 30,
    `extended to ${extension.extended_distance}, expected the 20-30 band`)
})

test('an exploration leg stops at a wall instead of asking for a jump', () => {
  const bot = openBot({ x: 0, y: 64, z: 0 }, async () => {}, {
    blockAt: (point) => point.x >= 13 && point.y >= 64
      ? { name: 'stone', boundingBox: 'block' }
      : { name: point.y < 64 ? 'stone' : 'air', boundingBox: point.y < 64 ? 'block' : 'empty' }
  })
  const extension = extendedExploreTarget(bot, { x: 5, y: 64, z: 0 }, { observeProgress: () => false })
  assert.ok(extension, 'the reachable prefix is still a longer walk')
  assert.ok(extension.extended_distance <= 13, `stopped at ${extension.extended_distance}, expected <= 13`)
})

test('an exploration leg refuses to walk up to a water edge', () => {
  const bot = openBot({ x: 0, y: 64, z: 0 }, async () => {}, {
    blockAt: (point) => {
      if (point.y === 63 && point.x >= 14) return { name: 'water', boundingBox: 'empty' }
      if (point.x >= 15) return { name: 'air', boundingBox: 'empty' }
      return { name: point.y < 64 ? 'stone' : 'air', boundingBox: point.y < 64 ? 'block' : 'empty' }
    }
  })
  const extension = extendedExploreTarget(bot, { x: 5, y: 64, z: 0 }, { observeProgress: () => false })
  assert.ok(extension)
  // The last sample must stay on the dry side of the shore.
  assert.ok(extension.extended_distance < 14, `walked into the shore at ${extension.extended_distance}`)
})

for (const blocked of [false, true]) {
  test(`a survey arriving at a diagonal block center ${blocked ? 'stops before a forward hazard' : 'continues forward'}`, async () => {
    const target = { x: 101, y: 69, z: -535 }
    const destinations = []
    const bot = openBot({ x: 90.5, y: 69, z: -545.5 }, async goal => {
      destinations.push({ x: goal.x, z: goal.z })
      // Mineflayer lands at block centers and mutates the position between ticks.
      bot.entity.position.x = goal.x + 0.5
      bot.entity.position.z = goal.z + 0.5
    }, {
      floorY: 69,
      ...(blocked ? { blockAt: point => point.x >= 102 && point.y === 68
        ? { name: 'water', boundingBox: 'empty' }
        : { name: point.y < 69 ? 'stone' : 'air', boundingBox: point.y < 69 ? 'block' : 'empty' } } : {})
    })
    const result = await navigateTo(bot, fakeGoals, target, { tolerance: 1, timeoutMilliseconds: 7_000 })
    assert.deepEqual(destinations[0], { x: 101, z: -535 })
    if (blocked) {
      assert.equal(destinations.length, 1, 'a blocked forward leg must never turn around')
      assert.equal(result.explore_extension, undefined)
    } else {
      assert.ok(result.explore_extension, 'the survey must extend from the reached cell')
      assert.ok(destinations.at(-1).x > target.x && destinations.at(-1).z > target.z,
        'extension must keep the outbound bearing on both axes')
    }
  })
}

test('a completed survey survives a failed extension', async () => {
  const bot = openBot({ x: 0, y: 64, z: 0 }, async (goal) => {
    if (goal.x >= 18) throw new Error('no path to the extension')
    bot.entity.position.x = goal.x
  })
  const result = await navigateTo(bot, fakeGoals, { x: 5, y: 64, z: 0 }, {
    timeoutMilliseconds: 5_000,
    watchdogIntervalMilliseconds: 20,
    segmentTimeoutMilliseconds: 1_000,
    observeProgress: () => false
  })
  assert.equal(result.actual.x, 5, 'the requested leg still succeeded')
  assert.equal(result.explore_extension, undefined)
})

test('a precise call is never extended even when a progress observer is present', async () => {
  const bot = openBot({ x: 0, y: 64, z: 0 }, async (goal) => { bot.entity.position.x = goal.x })
  const result = await navigateTo(bot, fakeGoals, { x: 5, y: 64, z: 0 }, {
    timeoutMilliseconds: 5_000,
    watchdogIntervalMilliseconds: 20,
    segmentTimeoutMilliseconds: 1_000,
    exploreLeg: false
  })
  assert.equal(result.actual.x, 5)
  assert.equal(result.explore_extension, undefined)
})

test('a survey timeout is raised to a physically plausible budget', () => {
  // The old explore() call asked for 3-7 s for legs of 8-16 blocks, so the
  // clock - not the terrain - ended most surveys. The floor is derived from the
  // leg length at sprint speed with a detour factor.
  assert.equal(effectiveTimeoutMilliseconds(3_000, 12) > 3_000, true)
  assert.equal(effectiveTimeoutMilliseconds(7_000, 16) > 7_000, true)
  // A budget that is already generous is never shortened.
  assert.equal(effectiveTimeoutMilliseconds(120_000, 12), 120_000)
  // A genuinely short hop keeps a short budget instead of being inflated.
  assert.ok(effectiveTimeoutMilliseconds(2_000, 2) <= 5_000)
})

test('a wood or stone survey is recognised by its loose explore signature', () => {
  // `explore()` dispatches loose candidates as navigate(point, 1, 7, observer)
  // and precise ones as navigate(point, 0, 3). A wood or stone seek installs no
  // observer at all, so the signature is the only signal - and those are the
  // surveys that used to shuffle 5-15 blocks.
  const bot = openBot({ x: 0, y: 64, z: 0 }, async () => {})
  const request = { x: 5, y: 64, z: 0 }
  assert.ok(extendedExploreTarget(bot, request, { tolerance: 1, timeoutMilliseconds: 7_000 }))
  assert.equal(extendedExploreTarget(bot, request, { tolerance: 0, timeoutMilliseconds: 3_000 }), null)
  assert.equal(extendedExploreTarget(bot, request, { tolerance: 2, timeoutMilliseconds: 18_000 }), null)
  assert.equal(extendedExploreTarget(bot, request, { tolerance: 1, timeoutMilliseconds: 7_000, exploreLeg: false }), null)
})
