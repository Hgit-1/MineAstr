'use strict'

const test = require('node:test'), assert = require('node:assert/strict')
const { EventEmitter } = require('node:events')
const { Vec3 } = require('vec3')
const data = require('minecraft-data')('1.21.1'), Block = require('prismarine-block')(data)
const { pathfinder, Movements, goals } = require('mineflayer-pathfinder')
const { Physics, PlayerState } = require('prismarine-physics')
const { createAutoJump, planStep, avoidMissedAscent } = require('../vanilla-auto-jump')
const { runPathfinderSegment, applyPathfinderCollisionCompatibility } = require('../navigation')
const { applyNavigationPolicy, installDryTerrainLandings } = require('../navigation-policy')
const { installExplorationParkour } = require('../exploration-movement')

// The save's (-2,67,-6) -> (-1,68,-6) edge: one red sand surface block,
// bearing orange terracotta immediately below it, air through at least y=70.
const node = new Vec3(-.5, 68, -5.5), start = new Vec3(-1.78, 67, -5.5463)
const openControls = () => ({ forward: false, back: false, left: false, right: false, jump: false, sneak: false, sprint: false })
function fixture(position = start) {
  const changed = new Map(), control = openControls(), presses = []
  const blockAt = pos => {
    const q = pos.floored(), top = q.x < -1 ? 66 : 67
    const id = changed.get(q.toString()) ?? data.blocksByName[q.y === top ? 'red_sand' : q.y < top ? 'orange_terracotta' : 'air'].defaultState
    if (id === -1) return null
    const b = Block.fromStateId(id, 0); b.position = q; return b
  }
  const world = { getBlock: blockAt }
  const bot = Object.assign(new EventEmitter(), { version: '1.21.1', registry: data, game: { minY: -64, dimension: 'overworld' },
    world, blockAt, entities: {}, inventory: { items: () => [], slots: [] }, health: 20, food: 20,
    entity: { position: position.clone(), velocity: new Vec3(.10, -.0784, 0), onGround: true,
      effects: {}, attributes: {}, height: 1.8, width: .6, yaw: -Math.PI/2, pitch: 0 },
    physics: Physics(data, world), jumpTicks: 0, jumpQueued: false, controlState: control,
    getControlState: k => control[k], setControlState(k, v) {
      if (control[k] === v) return
      control[k] = v
      if (k === 'jump' && v) { this.jumpQueued = true; presses.push(this.entity.position.clone()) }
    }, clearControlStates() { for (const k of Object.keys(control)) this.setControlState(k, false) },
    async look(yaw, pitch) { this.entity.yaw = yaw; this.entity.pitch = pitch }
  })
  applyPathfinderCollisionCompatibility(bot)
  const set = (p, name, properties) => changed.set(p.toString(), name === null ? -1 :
    properties ? Block.fromProperties(name, properties, 0).stateId : data.blocksByName[name].defaultState)
  const tick = () => { bot.physics.simulatePlayer(new PlayerState(bot, control), world).apply(bot); bot.emit('physicsTick') }
  return { bot, control, set, tick, presses }
}
const select = (f, opts = {}, n = node, motion = new Vec3(.16,0,0)) => planStep(f.bot, n, motion, opts)
const ready = () => { const f = fixture(); f.control.forward = true; return f }

test('vanilla sweep chooses the adjacent backed red sand rise, never a flat, gap, tall or sideways target', () => {
  const f = ready()
  assert.ok(select(f))
  assert.ok(select(f, {}, node, new Vec3(0,0,0)), 'movement input when actual displacement was zero')
  assert.equal(select(f, {}, node, new Vec3(-.12,0,0)), null, 'walking away from the ledge')
  for (const n of [start, node.offset(0,1,0), node.offset(1,0,0), node.offset(0,-.5,0),
    Object.assign(node.clone(), { parkour: true }), Object.assign(node.clone(), { climbTo: {} }),
    ...['toUse','toPlace','toBreak'].map(k => Object.assign(node.clone(), { [k]: [{}] }))]) assert.equal(select(f, {}, n), null)
})

test('auto-jump refuses an unsafe swept volume, low roof, unstable sand and unknown/modded hazards', () => {
  for (const [q, name] of [[[-1,68,-6], 'water'], [[-2,69,-6], 'stone'], [[-1,69,-6], 'stone'],
    [[-1,68,-6], 'cactus'], [[-1,67,-6], null], [[-1,66,-6], 'air'], [[-2,66,-6], 'honey_block'],
    [[-1,68,-6], 'ladder']]) {
    const f = ready(); f.set(new Vec3(...q), name); assert.equal(select(f), null, `${q} ${name}`)
  }
  const f = ready()
  assert.equal(select(f, { awarenessAt: q => q.x === -1 && q.y === 68 ? { hazard: true } : null }), null)
  assert.equal(select(f, { isForbidden: q => q.x === -1 && q.y === 68 }), null)
  assert.equal(select(f, { isForbidden: q => q.y === 70 }), null, 'includes the arc above the landing')
  f.bot.entity.position.z = -5.95
  f.set(new Vec3(-2,66,-7), 'water'); assert.equal(select(f), null, 'wet edge under the swept shoulder')
})

test('the step action never interrupts another input or work action', () => {
  for (const stage of ['air', 'water', 'lava', 'web', 'sneak', 'left', 'back', 'using', 'passenger', 'mine', 'build', 'use', 'no_forward', 'jump_queued']) {
    const f = ready(), b = f.bot
    if (stage === 'air') b.entity.onGround = false
    if (['water','lava','web'].includes(stage)) b.entity[{ water:'isInWater', lava:'isInLava', web:'isInWeb' }[stage]] = true
    if (['sneak','left','back'].includes(stage)) f.control[stage] = true
    if (stage === 'using') b.isUsingHeldItem = true
    if (stage === 'passenger') b.vehicle = {}
    if (stage === 'no_forward') f.control.forward = false
    if (stage === 'jump_queued') b.jumpQueued = true
    if (['mine','build','use'].includes(stage)) b.pathfinder = { [{ mine:'isMining', build:'isBuilding', use:'isInteracting' }[stage]]: () => true }
    assert.equal(select(f), null, stage)
  }
})

test('the true control pulse climbs the recorded edge; even in flight success requires on-ground feet', () => {
  const f = ready(), events = [], goal = {}, action = createAutoJump(f.bot, goal, { emit: e => events.push(e) })
  assert.equal(action.start(node, goal), true)
  const before = f.bot.entity.position.clone()
  let ticks = 0
  while (action.active && ticks++ < 18) {
    f.tick(); action.advance(node, goal)
    if (!f.bot.entity.onGround) assert.equal(events.some(e => e.phase === 'landed'), false)
  }
  assert.deepEqual(events.map(e => e.phase), ['queued', 'landed'])
  assert.deepEqual(f.presses, [before]); assert.ok(ticks < 16)
  assert.equal(f.bot.entity.onGround, true); assert.equal(f.bot.entity.position.y, 68)
  assert.equal(f.bot.entity.position.floored().x, -1); assert.equal(f.control.jump, false)
})

test('a grounded player touching the recorded face still has a real landing, but never re-jumps from y=67.42', t => {
  for (const x of [-1.9, -1.6, -1.30001]) {
    const f = fixture(new Vec3(x, 67, -5.5463)), events = [], goal = {}
    f.control.forward = true; f.bot.entity.velocity.x = x === -1.30001 ? 0 : .12
    const action = createAutoJump(f.bot, goal, { emit: e => events.push(e) })
    let queued = action.start(node, goal)
    if (!queued && x === -1.9) { f.tick(); queued = action.start(node, goal) } // enter the walk-speed probe window
    assert.ok(queued, `start ${x}`)
    for (let i = 0; i < 16 && action.active; i++) { f.tick(); action.advance(node, goal) }
    assert.equal(events.at(-1).phase, 'landed', `start ${x}`)
    t.diagnostic(`launch x=${x}, grounded at y=${f.bot.entity.position.y} after ${events.at(-1).ticks} ticks`)
  }
  const f = ready(); f.bot.entity.position = new Vec3(-1.30001,67.42,-5.5463); f.bot.entity.onGround = false
  assert.equal(select(f), null)
})

test('a cancelled or superseded input cannot jump on the next physics tick', () => {
  for (const reason of ['cancel', 'new_goal', 'new_node']) {
    const f = ready(), goal = {}, events = [], action = createAutoJump(f.bot, goal, { emit: e => events.push(e) })
    assert.ok(action.start(node, goal)); assert.ok(f.bot.jumpQueued)
    if (reason === 'cancel') action.reset('cancel')
    else action.advance(reason === 'new_node' ? node.clone() : node, reason === 'new_goal' ? {} : goal)
    assert.deepEqual(events.map(e => e.phase), ['queued','aborted'])
    assert.equal(f.bot.jumpQueued, false); assert.equal(f.control.forward, false); f.tick(); assert.equal(f.bot.entity.position.y, 67)
  }
})

test('a changed landing or a frozen first jump tick aborts early, without a second impulse', () => {
  for (const mode of ['changed','removed','stalled']) {
    const f = ready(), goal = {}, events = []; let misses = 0
    const action = createAutoJump(f.bot, goal, { emit: e => events.push(e), onMiss: () => misses++ })
    assert.ok(action.start(node, goal)); f.tick()
    if (mode === 'changed') f.set(new Vec3(-1,68,-6), 'lava')
    if (mode === 'removed') f.set(new Vec3(-1,67,-6), 'air')
    for (let i=0;i<18 && action.active;i++) action.advance(node, goal)
    assert.equal(events.at(-1).reason, mode === 'stalled' ? 'flight_timeout' : 'geometry_changed')
    assert.equal(misses, 1); assert.equal(f.presses.length, 1); assert.equal(f.control.jump, false)
    assert.deepEqual(events.map(e => e.phase), ['queued','missed'])
  }
})

test('a turn queues along the new heading even when the previous tick moved sideways', () => {
  const f = fixture(new Vec3(-1.62,67,-5.76)), goal = {}, events = []
  const a = createAutoJump(f.bot, goal, { emit: e => events.push(e) })
  f.control.forward = true
  f.bot.entity.yaw = Math.PI // walk towards positive Z before turning east
  assert.equal(a.start(new Vec3(-1.5,67,-4.5), goal), false)
  f.bot.entity.position.z += .10
  f.bot.entity.velocity = new Vec3(0,-.0784,.055)
  f.bot.entity.yaw = -Math.PI / 2
  assert.ok(a.start(node, goal))
  for (let i = 0; i < 16 && a.active; i++) { f.tick(); a.advance(node, goal) }
  assert.deepEqual(events.map(e => e.phase), ['queued','landed'])
  assert.ok(f.bot.entity.onGround && f.bot.entity.position.floored().equals(node.floored()))
})

test('separates no route from a selected ascent with no queued input', () => {
  const f = ready(), events = [], g = new goals.GoalBlock(-1,68,-6)
  const a = createAutoJump(f.bot, g, { emit: e => events.push(e) })
  a.noteUnselected()
  assert.equal(events.at(-1).phase, 'not_selected')
  f.set(new Vec3(-2,69,-6), 'stone')
  assert.equal(a.start(node, g), false)
  assert.ok(a.holdStockJump(node))
  a.reset()
  assert.equal(events.at(-1).phase, 'not_queued')
  assert.equal(events.at(-1).reason, 'no_predicted_landing')
  assert.equal(f.presses.length, 0)
})

test('a missed climb cools down only its own directed A* edge', () => {
  const f = ready(), events = [], g = {}, a = createAutoJump(f.bot,g,{ emit: e => events.push(e) })
  assert.ok(a.start(node, g))
  f.set(node.floored(), 'lava')
  a.advance(node, g)
  assert.equal(events.at(-1).phase, 'missed')
  const from = start.floored(), up = node.floored(), alternative = from.offset(-1,0,0)
  const moves = { getNeighbors: () => [up, alternative] }, restore = avoidMissedAscent(f.bot, moves)
  try {
    assert.deepEqual(moves.getNeighbors(from), [alternative])
    f.bot.game.dimension = 'the_nether'
    assert.deepEqual(moves.getNeighbors(from), [up, alternative])
  } finally { restore() }
})

test('the control pulse also climbs consecutive backed steps in the survey executor', async () => {
  const f = fixture(new Vec3(-3.3,67,-5.5463)), b = f.bot, events = []
  for (let z = -7; z <= -5; z++) for (let x = 1; x <= 3; x++) {
    f.set(new Vec3(x,67,z), 'orange_terracotta'); f.set(new Vec3(x,68,z), 'red_sand')
  }
  pathfinder(b)
  const m = applyNavigationPolicy(new Movements(b), b, { allowDigging:false, allowPlacing:false, liquidCost:100 })
  const restoreDry = installDryTerrainLandings(m), restoreParkour = installExplorationParkour(b, m)
  try {
    b.pathfinder.setMovements(m)
    const walking = runPathfinderSegment(b, new goals.GoalBlock(1,69,-6), { assertActive() {}, emit: e => events.push(e),
      attempt: 1, explorationMovement:true, watchdogIntervalMilliseconds:100, deadlineMilliseconds:3000, stallTimeoutMilliseconds:1900 })
    let finished = false; walking.then(() => { finished = true }, () => { finished = true })
    for (let i=0; i<90 && !finished; i++) { f.tick(); await new Promise(resolve => setImmediate(resolve)) }
    if (!finished) b.pathfinder.setGoal(null)
    await walking
    const phases = events.filter(e => e.type === 'navigation_auto_jump').map(e => [e.phase, e.target.y])
    assert.deepEqual(phases, [['queued',68],['landed',68],['queued',69],['landed',69]])
    assert.equal(b.entity.onGround, true); assert.equal(b.entity.position.y, 69)
  } finally { restoreParkour(); restoreDry() }
  assert.equal(m.allowParkour, false)
})

test('the stock executor can report the uphill waypoint reached before grounded contact', t => {
  const f = fixture(new Vec3(-3.3,67,-5.5463)), b = f.bot
  pathfinder(b)
  const m = new Movements(b); m.canDig = false; m.allowParkour = false; m.allowSprinting = false
  b.pathfinder.setMovements(m)
  let reported = null
  b.once('goal_reached', () => { reported = { y: b.entity.position.y, grounded: b.entity.onGround } })
  b.pathfinder.setGoal(new goals.GoalBlock(-1,68,-6)) // no MineAstr step controller installed
  for (let i=0;i<60 && !reported;i++) f.tick()
  assert.ok(reported); assert.equal(reported.grounded, false); assert.ok(reported.y > 68)
  t.diagnostic(`stock waypoint arrived: y=${reported.y.toFixed(3)}, grounded=${reported.grounded}`)
})

test('real pathfinder execution invokes the step action on an ordinary walk with Parkour off', async () => {
  const f = fixture(new Vec3(-3.3,67,-5.5463)), b = f.bot, events = []
  pathfinder(b)
  const m = new Movements(b); m.canDig = false; m.allow1by1towers = false; m.allowParkour = false; m.allowSprinting = false
  b.pathfinder.setMovements(m)
  const goal = new goals.GoalBlock(-1,68,-6)
  const walking = runPathfinderSegment(b, goal, { assertActive() {}, emit: e => events.push(e), attempt: 1,
    watchdogIntervalMilliseconds: 100, deadlineMilliseconds: 3000, stallTimeoutMilliseconds: 1900 })
  let finished = false; walking.then(() => { finished = true }, () => { finished = true })
  for (let i = 0; i < 60 && !finished; i++) { f.tick(); await new Promise(resolve => setImmediate(resolve)) }
  if (!finished) b.pathfinder.setGoal(null)
  await walking
  assert.deepEqual(events.filter(e => e.type === 'navigation_auto_jump').map(e => e.phase), ['queued','landed'])
  assert.equal(f.presses.length, 1); assert.equal(b.entity.onGround, true); assert.ok(b.entity.position.floored().equals(node.floored()))
  assert.equal(m.allowParkour, false); assert.equal(b.pathfinder.mineastrAutoJump, undefined)
  assert.equal(b.listenerCount('forcedMove'), 0)
})
