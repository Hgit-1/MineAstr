'use strict'
const test = require('node:test')
const assert = require('node:assert/strict')
const { Vec3 } = require('vec3')
const { follow } = require('../follow')
const { routeTask, nextTaskIndex } = require('../task-routing')

test('only same-platform owner or controllers steer, atomic tasks defer, survival stays isolated', () => {
  const active = { task_type: 'goto', requester_id: 'a', requester_platform: 'minecraft' }
  const guest = { requester_id: 'b', requester_platform: 'minecraft' }
  assert.equal(routeTask(active, active), 'steer')
  assert.equal(routeTask(active, { ...active, requester_platform: 'qq' }), 'queue')
  assert.equal(routeTask(active, guest), 'queue')
  const explicit = { ...guest, explicit_steer: 'true' }
  assert.throws(() => routeTask(active, explicit), /权限/)
  assert.equal(routeTask(active, { ...explicit, authorized_controller: 'true' }), 'steer')
  assert.equal(routeTask({ ...active, task_type: 'dig_block' }, active), 'defer')
  assert.throws(() => routeTask({ ...active, survival: true }, active))
})

function fixture (advance) {
  let time = 0
  const goals = []
  const messages = []
  const previous = {}
  const player = { entity: { position: new Vec3(6, 0, 0) } }
  const bot = { players: { Alex: player }, game: { dimension: 'overworld' },
    entity: { position: new Vec3(0, 0, 0) },
    pathfinder: { movements: previous, setGoal (g) { goals.push(g) }, setMovements (m) { this.movements = m } } }
  const run = seconds => follow(bot, 'Alex', 2, seconds, {
    movements: {}, goal: e => e, forbidden: () => false, now: () => time,
    report: message => messages.push(message),
    wait: async ms => { time += ms; advance?.(time, bot, player) }
  })
  return { run, goals, messages, bot, previous }
}

test('brief visibility loss reacquires once and arrival hysteresis avoids replanning', async () => {
  const f = fixture((ms, bot, player) => {
    if (ms === 500) delete bot.players.Alex
    if (ms === 1500) bot.players.Alex = player
    if (ms === 2000) bot.entity.position.x = 4
    if (ms === 2250) bot.entity.position.x = 3
  })
  assert.deepEqual(await f.run(4), { losses: 1, recoveries: 1, replans: 0, recovery_ms: 1000 })
  assert.equal(f.goals.filter(Boolean).length, 2)
  assert.equal(f.bot.pathfinder.movements, f.previous)
})

test('immobility has a retry ceiling and offline or dimension change is terminal', async () => {
  const f = fixture()
  await assert.rejects(f.run(20), /不可达/)
  assert.equal(f.goals.filter(Boolean).length, 4)
  assert.equal(f.goals.at(-1), null)
  await assert.rejects(fixture((ms, bot) => { delete bot.players.Alex }).run(7), /离线/)
  await assert.rejects(fixture((ms, bot) => { bot.game.dimension = 'nether' }).run(3), /维度/)
})


test('safe-boundary queue preserves order and cannot interrupt an unrelated run', () => {
  const owner = { task_type: 'goto', requester_id: 'a', requester_platform: 'minecraft' }
  const active = { ...owner, run_id: 1, state: 'running' }
  const queue = [
    { request: { requester_id: 'guest', requester_platform: 'minecraft' }, deferred_run_id: null },
    { request: owner, deferred_run_id: 1 },
    { request: owner, deferred_run_id: 1 }
  ]
  assert.equal(routeTask(active, owner, true), 'defer')
  assert.equal(nextTaskIndex(queue, active, true), -1)
  assert.equal(nextTaskIndex(queue, active, false), 1)
  assert.equal(nextTaskIndex(queue, { ...active, run_id: 2 }, false), -1)
  assert.equal(nextTaskIndex(queue, { ...active, task_type: 'container_transfer' }, false), -1)
  assert.equal(nextTaskIndex(queue, { ...active, state: 'completed' }, false), 1)
})

test('last sample verifies real distance and normalizes dimension names', async () => {
  const closeAtDeadline = fixture((ms, bot, player) => {
    player.entity.dimension = 'minecraft:overworld'
    if (ms === 1000) bot.entity.position.x = 4
  })
  assert.equal((await closeAtDeadline.run(1)).replans, 0)

  const leaveAtDeadline = fixture((ms, bot, player) => {
    if (ms === 250) bot.entity.position.x = 4
    if (ms === 1000) player.entity.position.x = 12
  })
  await assert.rejects(leaveAtDeadline.run(1), error => /尚未追上/.test(error.message) && error.followMetrics.losses === 0)
})

test('reacquisition inside the hysteresis band still finishes the interrupted approach', async () => {
  const f = fixture((ms, bot, player) => {
    if (ms === 250) {
      bot.entity.position.x = 3
      delete bot.players.Alex
    }
    if (ms === 750) bot.players.Alex = player
    if (ms === 1250) bot.entity.position.x = 4
  })
  assert.equal((await f.run(2)).recoveries, 1)
  assert.equal(f.goals.filter(Boolean).length, 2)
})
