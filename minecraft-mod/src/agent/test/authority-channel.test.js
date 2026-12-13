'use strict'

const assert = require('node:assert/strict')
const test = require('node:test')
const { CommandBudget } = require('../command-budget')
const { createAuthorityChannel, heldItemMatches } = require('../authority-channel')

function fakeClock(start = 1_000_000) {
  const state = { now: start, slept: 0 }
  return {
    now: () => state.now,
    sleep: async ms => { state.slept += ms; state.now += ms },
    advance: ms => { state.now += ms },
    slept: () => state.slept
  }
}

test('the authority budget keeps every command under the vanilla spam threshold', async () => {
  const clock = fakeClock()
  const budget = new CommandBudget({ now: clock.now, sleep: clock.sleep })
  // 12 back-to-back server-authority calls is what used to disconnect the Bot:
  // 12 × 20 = 240 debt, above the 200 vanilla limit.
  for (let i = 0; i < 12; i++) await budget.acquire()
  assert.ok(budget.debt <= budget.limit - budget.reserve)
  assert.ok(clock.slept() > 0)
})

test('the same tool selection is answered from cache while the held item matches', async () => {
  const clock = fakeClock()
  const channel = createAuthorityChannel({ now: clock.now, budget: new CommandBudget({ now: clock.now, sleep: async () => {} }) })
  channel.setSession('session-a')
  let calls = 0
  const load = async () => { calls += 1; return { selected_item: { id: 'minecraft:stone_pickaxe' } } }
  const bot = { heldItem: { name: 'stone_pickaxe' } }
  for (let i = 0; i < 8; i++) {
    await channel.selectCached('inventory_select_tool:stone', load, { validate: result => heldItemMatches(bot, result) })
  }
  assert.equal(calls, 1)
  assert.equal(channel.status().commands_sent, 0, 'cache hits must not touch the wire')
})

test('a broken or swapped tool invalidates the cached selection', async () => {
  const clock = fakeClock()
  const channel = createAuthorityChannel({ now: clock.now, budget: new CommandBudget({ now: clock.now, sleep: async () => {} }) })
  channel.setSession('session-a')
  let calls = 0
  const load = async () => { calls += 1; return { selected_item: { id: 'minecraft:stone_pickaxe' } } }
  const bot = { heldItem: { name: 'stone_pickaxe' } }
  await channel.selectCached('tool', load, { validate: result => heldItemMatches(bot, result) })
  bot.heldItem = { name: 'wooden_pickaxe' }
  await channel.selectCached('tool', load, { validate: result => heldItemMatches(bot, result) })
  assert.equal(calls, 2)
})

test('concurrent identical selections share one wire request', async () => {
  const clock = fakeClock()
  const channel = createAuthorityChannel({ now: clock.now, budget: new CommandBudget({ now: clock.now, sleep: async () => {} }) })
  channel.setSession('session-a')
  let calls = 0
  const load = async () => { calls += 1; return { selected_item: { id: 'minecraft:iron_sword' } } }
  await Promise.all([1, 2, 3, 4].map(() => channel.selectCached('weapon', load)))
  assert.equal(calls, 1)
})

test('cached selections expire so a changed server inventory is re-read', async () => {
  const clock = fakeClock()
  const channel = createAuthorityChannel({ now: clock.now, toolTtlMs: 5_000,
    budget: new CommandBudget({ now: clock.now, sleep: async () => {} }) })
  channel.setSession('session-a')
  let calls = 0
  const load = async () => { calls += 1; return { selected_item: { id: 'minecraft:stone_pickaxe' } } }
  await channel.selectCached('tool', load)
  clock.advance(6_000)
  await channel.selectCached('tool', load)
  assert.equal(calls, 2)
})

test('a failing selection is not cached as a success', async () => {
  const clock = fakeClock()
  const channel = createAuthorityChannel({ now: clock.now, budget: new CommandBudget({ now: clock.now, sleep: async () => {} }) })
  channel.setSession('session-a')
  await assert.rejects(channel.selectCached('tool', async () => { throw new Error('没有可用镐') }), /没有可用镐/)
  let calls = 0
  await channel.selectCached('tool', async () => { calls += 1; return { selected_item: { id: 'minecraft:stone_pickaxe' } } })
  assert.equal(calls, 1)
})

test('a new session discards cached selections from the previous session', async () => {
  const clock = fakeClock()
  const channel = createAuthorityChannel({ now: clock.now, budget: new CommandBudget({ now: clock.now, sleep: async () => {} }) })
  channel.setSession('session-a')
  let calls = 0
  const load = async () => { calls += 1; return { selected_item: { id: 'minecraft:stone_pickaxe' } } }
  await channel.selectCached('tool', load)
  channel.setSession('session-b')
  await channel.selectCached('tool', load)
  assert.equal(calls, 2)
})

test('held item comparison tolerates an undecoded NeoForge inventory', () => {
  assert.equal(heldItemMatches({}, { selected_item: { id: 'minecraft:stone_pickaxe' } }), true)
  assert.equal(heldItemMatches({ heldItem: { name: 'stone_pickaxe' } }, { selected_item: { id: 'minecraft:stone_pickaxe' } }), true)
  assert.equal(heldItemMatches({ heldItem: { name: 'wooden_pickaxe' } }, { selected_item: { id: 'minecraft:stone_pickaxe' } }), false)
  assert.equal(heldItemMatches({ heldItem: { name: 'stone_pickaxe' } }, {}), true)
})

test('debt decays only by real server ticks, never by the wall clock', async () => {
  let tick = 1_000
  let wall = 0
  const budget = new CommandBudget({ now: () => wall, sleep: async ms => { wall += ms },
    serverTick: () => tick })
  await budget.acquire()
  await budget.acquire()
  assert.equal(budget.debt, 40)
  // Ten seconds of wall clock with no server tick must not clear the debt:
  // this is exactly the lagging-server case that produced disconnect.spam.
  wall += 10_000
  assert.equal(budget.decay(), 40)
  // Twenty real ticks clear it.
  tick += 20
  assert.equal(budget.decay(), 20)
  assert.equal(budget.status().decay_source, 'server')
})

test('a stalled tick counter does not invent free decay', () => {
  let tick = 500
  let wall = 0
  const budget = new CommandBudget({ now: () => wall, serverTick: () => tick })
  budget.debt = 120
  budget.updatedAt = wall
  assert.equal(budget.decay(), 120)
  wall += 60_000
  // The counter never moved, so the debt cannot disappear.
  assert.equal(budget.decay(), 120)
})

test('without a server tick the budget assumes a lagging server, not 20 TPS', async () => {
  let wall = 0
  const budget = new CommandBudget({ now: () => wall, sleep: async ms => { wall += ms } })
  // Every command beyond the headroom must wait for the conservative decay.
  for (let i = 0; i < 8; i++) await budget.acquire()
  const start = wall
  await budget.acquire()
  assert.ok(wall - start > 0)
  assert.ok(budget.debt <= budget.limit - budget.reserve)
})

test('a real spam kick backs the next session off instead of reconnecting into debt', () => {
  const clock = fakeClock()
  const channel = createAuthorityChannel({ now: clock.now,
    budget: new CommandBudget({ now: clock.now, sleep: async () => {} }) })
  assert.equal(channel.penalty('some other error'), 0)
  assert.ok(channel.penalty('Kicked for spamming') > 0)
  assert.equal(channel.status().spam_kicks, 1)
  // A second kick doubles the wait, so a persistent offender cannot hot-loop.
  const first = channel.status().next_penalty_ms
  channel.penalty('{"translate":"disconnect.spam"}')
  assert.equal(channel.status().spam_kicks, 2)
  assert.ok(channel.status().next_penalty_ms >= first)
})
