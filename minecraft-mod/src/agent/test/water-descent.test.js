'use strict'

const assert = require('node:assert/strict')
const { EventEmitter } = require('node:events')
const test = require('node:test')
const { Vec3 } = require('vec3')
const { Physics, PlayerState } = require('prismarine-physics')
const minecraftData = require('minecraft-data')('1.21.1')
const Block = require('prismarine-block')(minecraftData)
const World = require('prismarine-world')('1.21.1')
const { tryShallowCrossing, tryWaterDescent } = require('../water-descent')
const { executeSurvivalAction } = require('../survival-actions')

const EAST = { x: 1, z: 0 }
const allowed = { enabled: true, isForbidden: () => false }

function waterfall({ direction = EAST, height = 2, origin = new Vec3(0, 64, 0), feedSide = 1 } = {}) {
  const { x, z } = direction
  const at = (ahead, y, side = 0) => origin.offset(ahead * x - side * z, y, ahead * z + side * x)
  const columnBottom = -height - 1
  const blocks = new Map()
  const set = (p, name, waterLevel) => {
    const definition = minecraftData.blocksByName[name]
    const id = waterLevel == null ? definition.defaultState : definition.minStateId + waterLevel
    const block = Block.fromStateId(id, 0)
    block.position = p.clone()
    blocks.set(p.toString(), block)
  }
  const unload = p => blocks.set(p.toString(), null)
  const stone = p => set(p, 'stone')
  for (let y = columnBottom - 1; y <= -1; y++) stone(at(0, y))
  stone(at(1, columnBottom - 1))
  for (let y = columnBottom; y < -1; y++) {
    set(at(1, y), 'water', 8)
    stone(at(1, y, -1))
    stone(at(1, y, 1))
  }
  set(at(1, -1), 'water', 1)
  set(at(1, -1, feedSide), 'water', 0)
  stone(at(1, -1, -feedSide))
  // A walled lateral source feeds the low lip horizontally; the bottom of
  // the fall is enclosed at floor level so the shelf stays dry in vanilla.
  for (const [ahead, side] of [[0, feedSide], [2, feedSide], [1, 2 * feedSide]]) stone(at(ahead, -1, side))
  for (let ahead = 2; ahead <= 4; ahead++) {
    for (const side of [-1, 0, 1]) stone(at(ahead, columnBottom, side))
  }
  const blockAt = p => {
    const q = p.floored()
    if (blocks.has(q.toString())) return blocks.get(q.toString())
    const air = Block.fromStateId(minecraftData.blocksByName.air.defaultState, 0)
    air.position = q
    return air
  }
  const world = new World().sync
  world.getBlock = blockAt
  const controls = { forward: false, back: false, left: false, right: false, sneak: false, sprint: false, jump: false }
  const commands = []
  const bot = Object.assign(new EventEmitter(), {
    version: '1.21.1', registry: minecraftData, game: { dimension: 'overworld' }, world, blockAt,
    health: 20, oxygenLevel: 20, isAlive: true, entities: {}, inventory: { slots: [] },
    entity: { position: origin.offset(.5, 0, .5), velocity: new Vec3(0, 0, 0),
      onGround: true, isInWater: false, eyeHeight: 1.62, effects: {} },
    jumpTicks: 0, jumpQueued: false, fireworkRocketDuration: 0,
    look: async (yaw, pitch) => Object.assign(bot.entity, { yaw, pitch }),
    getControlState: control => Boolean(controls[control]),
    setControlState(control, value) {
      controls[control] = value
      commands.push([control, value])
    }
  })
  const physics = Physics(minecraftData, world)
  const frames = []
  const tick = () => {
    physics.simulatePlayer(new PlayerState(bot, controls), world).apply(bot)
    frames.push({ p: bot.entity.position.clone(), v: bot.entity.velocity.clone(), water: bot.entity.isInWater })
    bot.emit('physicsTick')
  }
  return { bot, at, set, unload, frames, commands, controls, direction, tick }
}

async function advance(fixture, promise, beforeTick = () => {}) {
  let settled = false
  promise.then(() => { settled = true }, () => { settled = true })
  for (let i = 0; i < 50 && !settled; i++) {
    await new Promise(resolve => setImmediate(resolve))
    if (settled) break
    beforeTick(i)
    if (fixture.bot.listenerCount('physicsTick')) fixture.tick()
  }
  return promise
}

function assertReleased(fixture) {
  for (const event of ['physicsTick', 'death', 'end', 'respawn', 'forcedMove', 'mount']) {
    assert.equal(fixture.bot.listenerCount(event), 0, event)
  }
  assert.equal(fixture.controls.forward, false)
  assert.equal(fixture.controls.jump, false)
}

for (const config of [{}, { direction: { x: 0, z: -1 }, height: 3, origin: new Vec3(-1, 32, -16), feedSide: -1 }]) {
  test(`descends a levelled waterfall onto dry rock in 1.21.1 physics (${config.height ?? 2}-block shelf drop)`, async () => {
    const f = waterfall(config)
    const result = await advance(f, tryWaterDescent(f.bot, f.direction, allowed))
    assert.equal(result.status, 'completed', JSON.stringify({ result, frames: f.frames }))
    assert.equal(result.reason, 'landed')
    assert.equal(result.enteredWater, true)
    assert.deepEqual(result.landing, { ...f.at(2, -(config.height ?? 2)) })
    assert.deepEqual(result.egress, { ...f.at(3, -(config.height ?? 2)) })
    assert.equal(f.bot.entity.onGround, true)
    assert.equal(f.bot.entity.isInWater, false)
    assert.ok(f.frames.some(frame => frame.water))
    assert.ok(f.commands.every(([control]) => control === 'forward'), 'must not jump or sprint')
    assertReleased(f)
  })
}

function shallowChannel(width) {
  const f = waterfall()
  for (let i = 0; i <= width + 2; i++) {
    for (const side of [-1, 0, 1]) {
      f.set(f.at(i, -1, side), 'stone')
      f.set(f.at(i, 0, side), i > 0 && i <= width ? 'water' : 'air', i > 0 && i <= width ? 0 : undefined)
    }
  }
  return f
}

for (const width of [1, 3]) test(`wades through ${width} shallow water cells to verified dry footing`, async () => {
  const f = shallowChannel(width)
  const result = await advance(f, tryShallowCrossing(f.bot, EAST, allowed))
  assert.equal(result.status, 'completed', JSON.stringify({ result, p: f.bot.entity.position }))
  assert.equal(result.mode, 'wade')
  assert.equal(result.enteredWater, true)
  assert.deepEqual(result.landing, { ...f.at(width + 1, 0) })
  assertReleased(f)
})

test('refuses shallow crossings with deep bottoms, overhead water, currents or no known dry exit', async () => {
  const cases = [f => f.set(f.at(1, -1), 'water', 0), f => f.set(f.at(1, 1), 'water', 0),
    f => f.set(f.at(1, 0), 'water', 1), f => f.unload(f.at(2, 0)), f => f.set(f.at(2, 0), 'lava')]
  for (const change of cases) {
    const f = shallowChannel(1)
    change(f)
    assert.equal((await tryShallowCrossing(f.bot, EAST, allowed)).status, 'refused')
    assert.deepEqual(f.commands, [])
    assertReleased(f)
  }
  const wide = shallowChannel(4)
  assert.equal((await tryShallowCrossing(wide.bot, EAST, allowed)).status, 'refused')
  assert.deepEqual(wide.commands, [])
})

for (const dryOutcome of ['blocked', 'no progress']) test(`survey tries dry navigation before crossing when dry routes report ${dryOutcome}`, async () => {
  const f = shallowChannel(2)
  for (let x = 4; x <= 9; x++) f.set(f.at(x, -1), 'stone')
  const timeline = []
  const result = await advance(f, executeSurvivalAction(f.bot, 'survey_terrain', { seek: 'stone' }, {
    assertActive() {}, isForbidden: () => false, protectedAt: () => false,
    dimension: () => 'minecraft:overworld',
    navigate: async () => {
      timeline.push('dry')
      if (dryOutcome === 'blocked') throw new Error('dry path blocked')
    },
    emit: e => timeline.push(e.type)
  }))
  assert.ok(result.position.equals(f.at(3, 0)))
  assert.equal(timeline[0], 'dry')
  assert.equal(timeline.at(-1), 'survival_water_crossing')
  assertReleased(f)
})

for (const [dryMilliseconds, first] of [[3500, 'dry'], [4000, 'swim']]) {
  test(`survey chooses ${first} first with a ${dryMilliseconds} ms verified dry detour`, async () => {
    const f = shallowChannel(2)
    for (let x = 4; x <= 9; x++) f.set(f.at(x, -1), 'stone')
    const timeline = []
    const result = await advance(f, executeSurvivalAction(f.bot, 'survey_terrain', { seek: 'stone' }, {
      assertActive() {}, isForbidden: () => false, protectedAt: () => false,
      dimension: () => 'minecraft:overworld',
      estimateDryDetour: async landing => {
        assert.ok(landing.equals(f.at(3, 0)))
        assert.equal(f.commands.length, 0)
        return dryMilliseconds
      },
      navigate: async () => { timeline.push('dry') },
      emit: e => { if (e.type === 'survival_water_crossing') timeline.push('swim') }
    }))
    assert.ok(result.position.equals(f.at(3, 0)))
    assert.deepEqual(timeline, first === 'dry' ? ['dry', 'swim'] : ['swim'])
    assertReleased(f)
  })
}

test('stops a shallow crossing if the dry exit changes during travel', async () => {
  const f = shallowChannel(2)
  const result = await advance(f, tryShallowCrossing(f.bot, EAST, allowed), tick => {
    if (tick === 8) f.set(f.at(3, 0), 'water', 0)
  })
  assert.equal(result.status, 'stopped')
  assert.equal(result.reason, 'unsafe_route')
  assertReleased(f)
})

test('refuses opt-out, policy veto, low health/air and an already-owned movement', async () => {
  const f = waterfall()
  const { bot, at, commands } = f
  assert.equal((await tryWaterDescent(bot, EAST, {})).reason, 'disabled')
  assert.equal((await tryWaterDescent(bot, EAST, { enabled: true })).reason, 'invalid_options')
  assert.equal((await tryWaterDescent(bot, EAST, { ...allowed, isForbidden: p => p.equals(at(3, -2)) })).reason, 'forbidden')
  bot.health = 15
  assert.equal((await tryWaterDescent(bot, EAST, allowed)).reason, 'low_health')
  bot.health = 18
  assert.equal((await tryWaterDescent(bot, EAST, { ...allowed, minimumHealth: 19 })).reason, 'low_health')
  bot.health = 20
  bot.oxygenLevel = 15
  assert.equal((await tryWaterDescent(bot, EAST, allowed)).reason, 'low_oxygen')
  bot.oxygenLevel = 20
  bot.pathfinder = { goal: {} }
  assert.equal((await tryWaterDescent(bot, EAST, allowed)).reason, 'movement_busy')
  assert.deepEqual(commands, [])
})

test('refuses unloaded air, hazardous blocks and an occluded target before moving', async () => {
  const variants = [
    ['unloaded', f => f.unload(f.at(2, -1))],
    ['unsafe_route', f => f.set(f.at(1, -2), 'bubble_column')],
    ['unsafe_route', f => f.set(f.at(2, -3), 'magma_block')],
    ['unsafe_route', f => f.set(f.at(3, -2), 'lava')],
    ['unsafe_route', f => f.set(f.at(2, 0, -1), 'pointed_dripstone')],
    ['not_visible', f => { f.bot.world.raycast = () => ({ position: f.at(1, 0) }) }],
    ['hostile_near', f => { f.bot.entities[5] = { name: 'drowned', position: f.at(3, -2) } }]
  ]
  for (const [reason, change] of variants) {
    const f = waterfall()
    change(f)
    const result = await tryWaterDescent(f.bot, EAST, allowed)
    assert.equal(result.status, 'refused')
    assert.equal(result.reason, reason)
    assert.deepEqual(f.commands, [])
  }
})

test('cancellation clears owned controls immediately and never sends a late movement command', async () => {
  const f = waterfall()
  const controller = new AbortController()
  const attempt = tryWaterDescent(f.bot, EAST, { ...allowed, signal: controller.signal })
  const result = await advance(f, attempt, i => {
    if (i === 2) controller.abort()
  })
  assert.equal(result.status, 'stopped')
  assert.equal(result.reason, 'cancelled')
  assert.ok(f.commands.some(([control, value]) => control === 'forward' && value))
  assertReleased(f)
  const count = f.commands.length
  f.bot.emit('physicsTick')
  assert.equal(f.commands.length, count)
})

test('cancellation during look refuses without ever acquiring controls', async () => {
  const f = waterfall()
  const controller = new AbortController()
  let lookFinished
  f.bot.look = () => new Promise(resolve => { lookFinished = resolve })
  const attempt = tryWaterDescent(f.bot, EAST, { ...allowed, signal: controller.signal })
  assert.equal((await tryWaterDescent(f.bot, EAST, allowed)).reason, 'movement_busy')
  controller.abort()
  const result = await attempt
  assert.equal(result.status, 'refused')
  assert.equal(result.reason, 'cancelled')
  lookFinished()
  await new Promise(resolve => setImmediate(resolve))
  assert.deepEqual(f.commands, [])
  assert.equal(f.bot.listenerCount('physicsTick'), 0)
})

test('route mutation, damage and forced movement stop a running descent', async () => {
  for (const [reason, change] of [
    ['unsafe_route', f => f.set(f.at(1, -2), 'lava')],
    ['damage_taken', f => { f.bot.health -= 1 }],
    ['context_changed', f => { f.bot.emit('forcedMove') }],
    ['context_changed', f => { f.bot.world = {} }],
    ['low_oxygen', f => { f.bot.oxygenLevel = 10 }]
  ]) {
    const f = waterfall()
    const result = await advance(f, tryWaterDescent(f.bot, EAST, allowed), i => {
      if (i === 2) change(f)
    })
    assert.equal(result.status, 'stopped')
    assert.equal(result.reason, reason)
    assertReleased(f)
  }
})

test('a grounded dry arrival without witnessed water contact cannot count as a descent', async () => {
  const f = waterfall()
  const attempt = tryWaterDescent(f.bot, EAST, allowed)
  await new Promise(resolve => setImmediate(resolve))
  f.bot.entity.position = f.at(2, -2).offset(.5, 0, .5)
  f.bot.emit('physicsTick')
  const result = await attempt
  assert.equal(result.reason, 'water_not_observed')
  assert.equal(result.enteredWater, false)
  assertReleased(f)
})

test('limits time with eyes underwater even if the bot cannot move', async () => {
  const f = waterfall({ height: 3 })
  const attempt = tryWaterDescent(f.bot, EAST, allowed)
  await new Promise(resolve => setImmediate(resolve))
  f.bot.entity.position = f.at(1, -3).offset(.5, .1, .5)
  f.bot.entity.isInWater = true
  f.bot.entity.onGround = false
  for (let i = 0; i < 23; i++) f.bot.emit('physicsTick')
  const result = await attempt
  assert.equal(result.reason, 'submerged_limit')
  assert.equal(result.enteredWater, true)
  assertReleased(f)
})

test('releases forward input on the wall-clock deadline with no physics ticks', async ({ mock }) => {
  mock.timers.enable({ apis: ['setTimeout'] })
  const f = waterfall()
  const attempt = tryWaterDescent(f.bot, EAST, allowed)
  await new Promise(resolve => setImmediate(resolve))
  assert.equal(f.controls.forward, true)
  mock.timers.tick(2600)
  assert.equal((await attempt).reason, 'timeout')
  assertReleased(f)
})

test('an unresponsive body cannot hold the controls past the tick limit', async () => {
  const f = waterfall()
  const attempt = tryWaterDescent(f.bot, EAST, allowed)
  await new Promise(resolve => setImmediate(resolve))
  for (let i = 0; i < 46; i++) f.bot.emit('physicsTick')
  assert.equal((await attempt).reason, 'tick_limit')
  assertReleased(f)
})
