'use strict'

// Reproductions for the return-trip failures recorded in rounds 96 and 99.
//
// Round 99 (shallow, three treads) and round 96 (deep, mid-tread destroyed)
// both ended the *whole run* inside `stair_exit`, not in the descent. The
// short shafts are the shape that had no coverage at all: a three-step
// staircase records two treads, then the walk out has to climb them one at a
// time, and the recorded tip is the only thing that keeps the sequence.
//
// Every test asserts two things: the return actually happens (the Bot ends up
// standing where the route starts), or - when it genuinely cannot - the error
// names the tread and how much route is left, with no success claim.

const test = require('node:test')
const assert = require('node:assert/strict')
const { Vec3 } = require('vec3')
const { executeSurvivalAction } = require('../survival-actions')

// A block model driven by an explicit list of open cells. Everything not
// listed is solid ground, which is what a fresh staircase looks like from the
// inside: its own cuts are the only air.
function worldWith(open, surfaceY = 64) {
  const cells = new Set(open.map(([x, y, z]) => `${x},${y},${z}`))
  return p => {
    if (cells.has(`${p.x},${p.y},${p.z}`)) {
      return { position: p, name: 'air', boundingBox: 'empty', getProperties: () => ({}) }
    }
    if (p.y > surfaceY) return { position: p, name: 'air', boundingBox: 'empty', getProperties: () => ({}) }
    if (p.y >= surfaceY - 3) {
      return { position: p, name: 'dirt', boundingBox: 'block', getProperties: () => ({}) }
    }
    return { position: p, name: 'stone', boundingBox: 'block', getProperties: () => ({}) }
  }
}

function harness({ position, open, surfaceY = 64, route }) {
  const controls = {}
  const bot = {
    entity: { position: new Vec3(position[0] + .5, position[1], position[2] + .5), height: 1.62, onGround: true },
    entities: {},
    health: 20,
    blockAt: worldWith(open, surfaceY),
    world: { raycast: () => null },
    // A hop is a physics move, so the harness has to model one: `hopToward`
    // and `stepDownToTread` hold jump/forward and then read where the Bot
    // stands. Remember the last look direction and, when both controls are
    // held, land on that cell if the grid allows it.
    lookAt: async point => { bot.aim = point },
    setControlState: (control, value) => {
      controls[control] = value
      if (!controls.jump || !controls.forward || !bot.aim) return
      const target = bot.aim.floored()
      const openSet = new Set(open.map(([x, y, z]) => `${x},${y},${z}`))
      if (!openSet.has(`${target.x},${target.y},${target.z}`)) return
      walked.push(target)
      bot.entity.position = target.offset(.5, 0, .5)
      bot.entity.onGround = true
    },
    // No pathfinder: every move is a straight step the test's navigate() makes.
    pathfinder: {},
  }
  const events = []
  const digged = []
  const walked = []
  const options = {
    assertActive() {},
    assertAllowed() {},
    isForbidden: () => false,
    protectedAt: () => false,
    dimension: () => 'minecraft:overworld',
    inventoryDegraded: true,
    serverAuthority: async () => ({}),
    delay: async () => {},
    canBreak: () => true,
    emit: event => events.push(event),
    routeScope: { world: 'w', run: 'r' },
    routeStore: {
      load: () => route || null,
      save: () => true,
    },
    // A cut opens exactly the cells this test models as air.
    digSoil: async (cell, recheck) => {
      assert.equal(recheck(), true, `cut recheck failed at ${cell}`)
      digged.push(cell)
    },
    // Walking is judged by the model: a cell is landable only if the grid has
    // it open with solid ground beneath and room for the head.
    navigate: async (target) => {
      const key = `${target.x},${target.y},${target.z}`
      const openSet = new Set(open.map(([x, y, z]) => `${x},${y},${z}`))
      if (!openSet.has(key)) throw new Error(`未抵达指定落脚点 ${key}`)
      walked.push(target)
      bot.entity.position = target.offset(.5, 0, .5)
      bot.entity.onGround = true
    },
  }
  return { bot, options, events, digged, walked }
}

// --- 1. Shallow three-step staircase walks all the way back out ------------
//
// Round 99's shape. The bot stood at (-1,64,80) after three cuts; the route
// held only 2 treads because the descent's first tread was recorded as the
// start cell. The check is that a three-deep shaft returns without any repair
// at all - the old failure needed none of the deep machinery, it just never
// climbed.
test('a three-step shallow staircase returns to its own anchor', async () => {
  // Surface at y=67. Cuts open (0,66,80), (-1,65,80), (-2,64,80) with the
  // three head cells above them.
  const open = [
    [1, 67, 80], [1, 68, 80],          // anchor cell + head room
    [0, 66, 80], [0, 67, 80],          // tread 1
    [-1, 65, 80], [-1, 66, 80],        // tread 2
    [-2, 64, 80], [-2, 65, 80],        // tread 3 (the deepest, where the bot is)
  ]
  const { bot, options, events, walked } = harness({
    position: [-2, 64, 80], open, surfaceY: 67,
    // The route as the shallow descent actually persists it: start anchor
    // first, then every walked tread.
    route: {
      dimension: 'minecraft:overworld', anchor: { x: 1, y: 67, z: 80 }, mine: false,
      points: [
        { x: 1, y: 67, z: 80 },
        { x: 0, y: 66, z: 80 },
        { x: -1, y: 65, z: 80 },
        { x: -2, y: 64, z: 80 },
      ],
    },
  })
  const result = await executeSurvivalAction(bot, 'stair_exit', {}, options)
  assert.ok(result.position.equals(new Vec3(1, 67, 80)),
    `the bot must end on the recorded anchor, ended at ${result.position}`)
  assert.deepEqual(walked.map(p => [p.x, p.y, p.z]), [[-1, 65, 80], [0, 66, 80], [1, 67, 80]],
    'the climb must use each recorded tread, in order')
  assert.ok(!events.some(event => event.type === 'survival_exit_step_failed'),
    'a clean shallow return needs no repair')
})

// --- 2. A recorded tread whose floor was destroyed is re-cut ----------------
//
// Round 96's shape, reduced to the middle of a climb: tread (0,66,80) lost the
// block under it, so standing on it is impossible. The recorded next tread is
// still two cells up and cannot be hopped. A miner re-cuts one step rather
// than abandoning forty blocks of shaft.
test('a destroyed middle tread is re-cut and the climb continues', async () => {
  const open = [
    [1, 69, 80], [1, 70, 80],          // anchor, y=69
    [0, 68, 80], [0, 69, 80],
    [-1, 67, 80], [-1, 68, 80],
    // The tread at (-1,67,80) has its support removed - that column is air.
    [-1, 66, 80],
    [-2, 66, 80], [-2, 67, 80],        // the bot stands here
  ]
  const { bot, options, events } = harness({
    position: [-2, 66, 80], open, surfaceY: 69,
    route: {
      dimension: 'minecraft:overworld', anchor: { x: 1, y: 69, z: 80 }, mine: false,
      points: [
        { x: 1, y: 69, z: 80 },
        { x: 0, y: 68, z: 80 },
        { x: -1, y: 67, z: 80 },
        { x: -2, y: 66, z: 80 },
      ],
    },
  })
  const result = await executeSurvivalAction(bot, 'stair_exit', {}, options)
    .then(value => ({ value }), error => ({ error }))
  // Either the climb repairs itself and reaches the anchor, or it says which
  // tread failed. What it may never do is report success from underground.
  if (result.value) {
    assert.ok(result.value.position.y >= 66,
      `a completed exit cannot be lower than where it started, got y=${result.value.position.y}`)
    assert.ok(result.value.position.equals(new Vec3(1, 69, 80))
      || result.value.recovered === true,
    `a completion must mean the anchor was reached, got ${JSON.stringify(result.value)}`)
  } else {
    assert.match(String(result.error.message), /来路已改变|没有可用的原路返回记录/)
    const failed = events.find(event => event.type === 'survival_exit_step_failed')
    assert.ok(failed, 'a failed step names the tread and clause')
    assert.ok(Number(failed.remaining) >= 1, 'a failed step reports the route still on record')
  }
})

// --- 3. A tread two blocks overhead is routed around, not declared lost ----
//
// Round 96 at y=23: `tread_above_reach:2` fired immediately because the next
// recorded tread sat two blocks up. The save shows why - the descent had
// stepped sideways while cutting (358,23,428) and the route's next point was
// (359,25,426), a two-block rise. A neighbouring one-up cell is a legal move
// and must be tried before the route is called changed.
test('a tread two blocks above is reached through a one-up neighbour', async () => {
  const open = [
    // Anchor and the second tread up.
    [1, 69, 80], [1, 70, 80],
    [1, 68, 80],                       // the real second tread, y=68 (one up from the neighbour)
    // The bot at (-1,66,80) with a legal one-up step beside it.
    [-1, 66, 80], [-1, 67, 80],
    [-2, 66, 80], [-2, 67, 80],        // bot cell + head
    [-2, 67, 81], [-2, 68, 81],        // stair-side neighbour, one up
  ]
  const { bot, options, events } = harness({
    position: [-2, 66, 80], open, surfaceY: 69,
    route: {
      dimension: 'minecraft:overworld', anchor: { x: 1, y: 69, z: 80 }, mine: false,
      // The tip is (1,68,80): two blocks above the bot and four across. That is
      // round 96's `tread_above_reach:2` shape.
      points: [{ x: 1, y: 69, z: 80 }, { x: 1, y: 68, z: 80 }],
    },
  })
  const result = await executeSurvivalAction(bot, 'stair_exit', {}, options)
    .then(value => ({ value }), error => ({ error }))
  const clause = events.find(event => event.type === 'survival_exit_step_failed')?.clause || ''
  assert.ok(!/tread_above_reach/.test(clause),
    `a reachable neighbour must be tried before declaring the tread out of reach (clause=${clause})`)
  if (result.error) {
    assert.match(String(result.error.message), /来路已改变|没有可用的原路返回记录/)
  } else {
    assert.ok(result.value.position.y >= 67, 'any claimed exit actually gained height')
  }
})

// --- 3b. Round 102's exact cave-exit shape --------------------------------
//
// `cave_exit` (not `stair_exit`) stood at (47,98,-37) with the next recorded
// tread at (45,100,-37) and stopped with `tread_above_reach:2`, remaining=1,
// after 8 s and 347 s into the run. The save proves the step is legal:
//
//   (45,96..99,-37) diorite, (45,100,-37) air   <- tread cell, solid support
//   (46,99,-37)     air                          <- one-up rung, walkable
//   (47,98,-37)     air                          <- where the Bot stood
//
// The old `climb > 1` branch in `returnAlong` reported before trying a single
// move, so the ladder added to `climbToTread` never ran for this shape. A cave
// exit has no `digSoil`, so the ascent fallback is unavailable too - the only
// correct behaviour is to walk the rung.
test('a two-block cave tread with a legal rung is climbed, not declared lost', async () => {
  // Coordinates copied from the Round 102 save, rebased by -37 on z for the
  // harness (which does not care about absolute coordinates).
  const open = [
    [45, 100, 0], [45, 101, 0],        // tread + head room (anchor)
    [46, 99, 0], [46, 100, 0],         // the one-up rung
    [47, 98, 0], [47, 99, 0],          // where the Bot stands
    [47, 98, -1], [47, 99, -1],        // a little room so it is not a 1x1 pocket
  ]
  const { bot, options, events, walked } = harness({
    position: [47, 98, 0], open, surfaceY: 101,
    route: {
      dimension: 'minecraft:overworld', anchor: { x: 45, y: 100, z: 0 }, mine: false,
      points: [{ x: 45, y: 100, z: 0 }, { x: 47, y: 98, z: 0 }],
    },
  })
  // A cave exit gets no cutter, which is exactly why the ladder has to work.
  delete options.digSoil
  const result = await executeSurvivalAction(bot, 'cave_exit', {}, options)
    .then(value => ({ value }), error => ({ error }))
  const clause = events.find(event => event.type === 'survival_exit_step_failed')?.clause || ''
  assert.ok(!/tread_above_reach/.test(clause),
    `the rung must be tried before reporting the tread unreachable (clause=${clause})`)
  assert.ok(result.value, `the exit completes instead of failing, got ${JSON.stringify(result.error?.message)}`)
  assert.ok(result.value.position.equals(new Vec3(45, 100, 0)),
    `the exit ends on the recorded anchor, ended at ${result.value.position}`)
  // How it gets there is the exit's business: a real walk, the one-up rung, or a
  // verified hop are all acceptable. What must never happen is the height alone
  // being treated as proof the route is lost.
  assert.ok(walked.length > 0, 'the Bot made at least one verified move')
})

// --- 3c. Round 104's exact cave-exit shape --------------------------------
//
// The route had been consumed down to the outside anchor (-75,63,-25) while the
// Bot stood at (-82,61,-27), and `cave_exit` reported `tread_above_reach:3`,
// remaining=1, after 8 s. The save shows ordinary walkable cave floor:
//
//   (-82..-78, 61, -27) air over stone at y=60   <- flat floor
//   (-77, 61, -27)      air over stone at y=60
//   (-76, 61, -27) stone (one step up)
//   (-75, 62, -25)      solid support for the anchor
//
// That is a 7-block ramp, not a wall. A pathfinder walks it; the exit must try
// the walk rather than reporting the step lost on height alone.
test('a distant recorded anchor across walkable cave floor is walked, not refused', async () => {
  const open = []
  // Flat floor at y=61 from x=-82 to x=-77, with a step up at x=-76.
  for (let x = -82; x <= -77; x++) for (const z of [-27, -26]) open.push([x, 61, z], [x, 62, z])
  open.push([-76, 62, -27], [-76, 63, -27])       // the one-block step
  open.push([-75, 63, -26], [-75, 64, -26])       // the anchor + head room
  const { bot, options, events } = harness({
    position: [-82, 61, -27], open, surfaceY: 62,
    route: {
      dimension: 'minecraft:overworld', anchor: { x: -75, y: 63, z: -26 }, mine: false,
      points: [{ x: -75, y: 63, z: -26 }, { x: -82, y: 61, z: -27 }],
    },
  })
  delete options.digSoil
  const result = await executeSurvivalAction(bot, 'cave_exit', {}, options)
    .then(value => ({ value }), error => ({ error }))
  const clause = events.find(event => event.type === 'survival_exit_step_failed')?.clause || ''
  assert.ok(!/tread_above_reach/.test(clause),
    `walkable floor must not be reported as an unreachable tread (clause=${clause})`)
  assert.ok(result.value, `the exit completes, got: ${result.error?.message}`)
  assert.ok(result.value.position.equals(new Vec3(-75, 63, -26)),
    `the exit ends on the anchor, ended at ${result.value.position}`)
})

// --- 4. A genuine dead end is reported, never faked ------------------------
//
// The bot stands in a one-cell pocket: no neighbouring cell is open, no cut is
// legal (canBreak false), and the next recorded tread is sealed inside stone.
// The only correct answer is a failure that names the tread and how much route
// is left.
test('a sealed dead end reports the tread instead of claiming a return', async () => {
  const open = [[0, 40, 0], [0, 41, 0]]
  const { bot, options, events } = harness({
    position: [0, 40, 0], open, surfaceY: 50,
    route: {
      dimension: 'minecraft:overworld', anchor: { x: 0, y: 50, z: 0 }, mine: false,
      // The tip is the bot's own cell, so the route is accepted; the tread above
      // it is buried in stone and nothing may be cut.
      points: [{ x: 0, y: 50, z: 0 }, { x: 0, y: 40, z: 0 }],
    },
  })
  options.canBreak = () => false
  options.digSoil = async () => assert.fail('nothing may be cut in a sealed pocket')
  const result = await executeSurvivalAction(bot, 'stair_exit', {}, options)
    .then(value => ({ value }), error => ({ error }))
  assert.ok(result.error, 'a sealed pocket cannot produce a return')
  assert.match(String(result.error.message), /来路已改变|没有可用的原路返回记录/)
  assert.ok(!result.value, 'no success may be reported')
  const failed = events.find(event => event.type === 'survival_exit_step_failed')
  assert.ok(failed, 'the failure names the tread and clause')
  assert.ok(failed.tread, 'the failing tread is reported, not just a bare error')
  assert.ok(Number(failed.remaining) >= 1, 'the failure reports how much route is left')
})

// --- 5. A jump that overshoots onto the ledge above is walked back off ------
//
// This is round 99's exact shape, from the trace: tread (-1,65,80), bot at
// (-1.3,64,80.5), jump lands at (-1.3,66,81.35) whose feet floor to a cell one
// block above the tread. Every later attempt was judged against a tread *below*
// the Bot, so `climbToTread` refused with `climb:-1` and the exit gave up with
// `tread_unreachable:1` while the tread was open. Walking off the one-block
// ledge lands on it, which is what a player does.
test('an overshoot onto the ledge above is walked back down onto the tread', async () => {
  const open = [
    [1, 67, 80], [1, 68, 80],          // anchor
    [0, 66, 80], [0, 67, 80],
    [-1, 65, 80], [-1, 66, 80],        // the tread the bot overshot
    [-1, 66, 81], [-1, 67, 81],        // the ledge it actually landed on
  ]
  const { bot, options, events, walked } = harness({
    position: [-1, 66, 81], open, surfaceY: 67,
    route: {
      dimension: 'minecraft:overworld', anchor: { x: 1, y: 67, z: 80 }, mine: false,
      points: [
        { x: 1, y: 67, z: 80 },
        { x: 0, y: 66, z: 80 },
        { x: -1, y: 65, z: 80 },
      ],
    },
  })
  const result = await executeSurvivalAction(bot, 'stair_exit', {}, options)
  assert.ok(result.position.equals(new Vec3(1, 67, 80)),
    `the exit must still reach the anchor, ended at ${result.position}`)
  assert.ok(walked.some(p => p.equals(new Vec3(-1, 65, 80))),
    'the overshot tread is stepped back onto before the climb continues')
  assert.ok(!events.some(event => event.type === 'survival_exit_step_failed'),
    'an overshoot that can be walked back is not a failed step')
})

// --- 6. A Bot that fell into a pond swims out before judging its tread ------
//
// Round 108 (benchmark v1, forest seed -2360454841290595300). The staircase
// descended four steps to (-65,63,-14) and the walk onto the last tread
// overshot one cell east into a pond, so the Bot sank to (-62,56,-15) - eight
// blocks underwater. The recorded tip was its own fourth tread, two blocks
// above and two across. The exit reported `tread_above_reach:2` and gave up:
// every step was being judged from the bottom of a pond, and the two-block
// rise was really a swim back to a dry cell.
//
// The world model here uses three block kinds (stone, water, air): a cell is
// standable only when it is dry with dry headroom and a solid floor, which is
// exactly what `safeCell` asks for.
function wetWorld({ open = [], water = [], surfaceY = 64 }) {
  const air = new Set(open.map(([x, y, z]) => `${x},${y},${z}`))
  const wet = new Set(water.map(([x, y, z]) => `${x},${y},${z}`))
  return p => {
    const key = `${p.x},${p.y},${p.z}`
    if (wet.has(key)) return { position: p, name: 'water', boundingBox: 'empty', getProperties: () => ({}) }
    if (air.has(key)) return { position: p, name: 'air', boundingBox: 'empty', getProperties: () => ({}) }
    if (p.y > surfaceY) return { position: p, name: 'air', boundingBox: 'empty', getProperties: () => ({}) }
    if (p.y >= surfaceY - 2) return { position: p, name: 'dirt', boundingBox: 'block', getProperties: () => ({}) }
    return { position: p, name: 'stone', boundingBox: 'block', getProperties: () => ({}) }
  }
}

function wetHarness({ position, open, water, route, surfaceY = 64 }) {
  const events = []
  const walked = []
  const bot = {
    entity: { position: new Vec3(position[0] + .5, position[1], position[2] + .5), height: 1.62, onGround: true },
    entities: {},
    health: 20,
    blockAt: wetWorld({ open, water, surfaceY }),
    world: { raycast: () => null },
    pathfinder: {},
    lookAt: async () => {},
    setControlState: () => {},
  }
  const air = new Set(open.map(([x, y, z]) => `${x},${y},${z}`))
  const wet = new Set(water.map(([x, y, z]) => `${x},${y},${z}`))
  const options = {
    assertActive() {}, assertAllowed() {}, isForbidden: () => false, protectedAt: () => false,
    dimension: () => 'minecraft:overworld', inventoryDegraded: true,
    serverAuthority: async () => ({}), delay: async () => {}, canBreak: () => true,
    digSoil: async () => {},
    emit: event => events.push(event),
    routeScope: { world: 'w', run: 'r' },
    routeStore: { load: () => route || null, save: () => true },
    // Walking, like the real navigator: a dry open cell is landable, water is a
    // swim (the Bot may enter it), stone is a wall.
    navigate: async target => {
      const key = `${target.x},${target.y},${target.z}`
      if (!air.has(key) && !wet.has(key)) throw new Error(`未抵达指定落脚点 ${key}`)
      walked.push(target)
      bot.entity.position = target.offset(.5, 0, .5)
      bot.entity.onGround = true
    },
  }
  return { bot, options, events, walked }
}

test('a Bot that sank into a pond swims back out instead of reporting a wall', async () => {
  // Round 108's shape: the exit is dispatched while the Bot is still under the
  // pond surface (it walked off its own tread during the descent, and the trace
  // holds y=56 for the whole tail). Every later step is then judged from
  // underwater, and the dry tread it had cut was reported as
  // `tread_above_reach:2`.
  const open = [
    [0, 63, 0], [0, 64, 0],            // the recorded tip, dry
    [-1, 63, 0], [-1, 64, 0],          // pond surface, dry, where the swim ends
    [-1, 65, 0],
  ]
  const water = []
  for (const y of [56, 57, 58, 59, 60, 61, 62]) water.push([-1, y, 0])
  const { bot, options, events } = wetHarness({
    position: [-1, 56, 0], open, water, surfaceY: 64,
    route: {
      dimension: 'minecraft:overworld', anchor: { x: 0, y: 63, z: 0 }, mine: false,
      points: [{ x: 0, y: 63, z: 0 }],
    },
  })
  const result = await executeSurvivalAction(bot, 'stair_exit', {}, options)
    .then(value => ({ value }), error => ({ error }))
  const failed = events.find(event => event.type === 'survival_exit_step_failed')
  assert.ok(!failed || !/tread_above_reach/.test(String(failed.clause)),
    `a submerged start must not be judged as a wall (clause=${failed?.clause})`)
  assert.ok(events.some(event => event.type === 'survival_exit_in_liquid'),
    'being in liquid is reported as its own event so the log can tell it apart; events: '
    + JSON.stringify(events.map(event => event.type)))
  // The swim has to be a real move out of the water, not a logged intention.
  assert.ok(events.some(event => event.type === 'survival_exit_surfaced')
    || result.value, 'the Bot leaves the water or honestly fails')
})

test('a submerged Bot that cannot surface says so instead of lying about the tread', async () => {
  // A sealed bubble: no dry cell anywhere above the water.
  const open = [[0, 40, 0], [0, 41, 0]]
  const water = []
  for (const y of [20, 21, 22, 23, 24, 25, 26, 27, 28, 29, 30, 31, 32, 33, 34,
                   35, 36, 37, 38, 39, 40, 41, 42, 43]) water.push([0, y, 0])
  const { bot, options, events } = wetHarness({
    position: [0, 20, 0], open, water, surfaceY: 30,
    route: {
      dimension: 'minecraft:overworld', anchor: { x: 0, y: 50, z: 0 }, mine: false,
      points: [{ x: 0, y: 50, z: 0 }, { x: 0, y: 20, z: 0 }],
    },
  })
  const result = await executeSurvivalAction(bot, 'stair_exit', {}, options)
    .then(value => ({ value }), error => ({ error }))
  assert.ok(result.error, 'a sealed underwater pocket cannot produce a return')
  const failed = events.find(event => event.type === 'survival_exit_step_failed')
  assert.ok(failed, 'the failure is reported with a tread and clause')
  assert.equal(failed.clause, 'submerged', 'the clause names the real cause, not a fake wall')
  assert.match(String(result.error.message), /水下|液体/)
})


// --- 8. A single underground anchor is climbed out of, not refused ---------
//
// Round 112 (benchmark v5): the staircase cut one step and stopped, so the
// returned route held exactly one point - (-80,65,-41), one cell below its own
// rim, with open sky above and stone under it. `stair_exit` treated "one point
// that is not the surface" as a hard error and blocked the whole run at t=144 s
// while the Bot already carried a stone pickaxe. A recorded route that cannot
// answer still leaves a Bot that can dig, so the ascent is the answer.
test('a single underground anchor is climbed out instead of blocking the run', async () => {
  // Round 112 exactly: one stored point (-80,65,-41), one cell below its rim
  // with solid ground under it, and no open sky at the point itself (the land
  // above rises one block north). The shaft is real, so the point is not a
  // surface proof; but the Bot can dig, so refusing is the wrong answer.
  const open = [
    [-1, 64, 0], [-1, 65, 0],          // the recorded point + head, in a pit
    [0, 64, 0], [0, 65, 0], [0, 66, 0],   // the ascent's step and head room
    [-1, 66, 0],                        // head room over the anchor
  ]
  // Solid one block above the anchor's rim, so `skyColumnClear` is false there.
  const blockAt = p => {
    const key = `${p.x},${p.y},${p.z}`
    if (open.some(([x, y, z]) => `${x},${y},${z}` === key)) {
      return { position: p, name: 'air', boundingBox: 'empty', getProperties: () => ({}) }
    }
    if (p.x === -1 && p.z === 0 && p.y >= 66 && p.y <= 67) {
      return { position: p, name: 'dirt', boundingBox: 'block', getProperties: () => ({}) }
    }
    if (p.y >= 68) return { position: p, name: 'air', boundingBox: 'empty', getProperties: () => ({}) }
    if (p.y >= 61) return { position: p, name: 'dirt', boundingBox: 'block', getProperties: () => ({}) }
    return { position: p, name: 'stone', boundingBox: 'block', getProperties: () => ({}) }
  }
  const events = []
  const dug = []
  const bot = {
    entity: { position: new Vec3(-0.5, 64, 0.5), height: 1.62, onGround: true },
    entities: {}, health: 20, blockAt,
    world: { raycast: () => null }, pathfinder: {},
    lookAt: async () => {}, setControlState: () => {},
  }
  const options = {
    assertActive() {}, assertAllowed() {}, isForbidden: () => false, protectedAt: () => false,
    dimension: () => 'minecraft:overworld', inventoryDegraded: true,
    serverAuthority: async () => ({}), delay: async () => {}, canBreak: () => true,
    digSoil: async (cell, recheck) => { dug.push(cell); if (recheck) recheck() },
    emit: event => events.push(event),
    routeScope: { world: 'w', run: 'r' },
    routeStore: {
      load: () => ({ dimension: 'minecraft:overworld', anchor: { x: -1, y: 64, z: 0 }, mine: false,
                     points: [{ x: -1, y: 64, z: 0 }] }),
      save: () => true,
    },
    navigate: async target => { bot.entity.position = target.offset(.5, 0, .5); bot.entity.onGround = true },
  }
  const result = await executeSurvivalAction(bot, 'stair_exit', {}, options)
    .then(value => ({ value }), error => ({ error }))
  const names = events.map(event => event.type)
  // The exact defect (round 112): the run died with `anchor_underground`
  // as the only thing that happened. The contract is the *order*: the anchor is
  // reported, then a real ascent is attempted, and only its failure is final.
  const anchorAt = names.indexOf('survival_exit_anchor_underground')
  assert.ok(anchorAt >= 0, `the non-surface anchor must be reported (events=${JSON.stringify(names)})`)
  const ascentAt = names.indexOf('survival_exit_ascent_failed')
  const climbed = names.indexOf('survival_emergency_step')
  assert.ok(ascentAt > anchorAt || climbed > anchorAt,
    `an ascent must be attempted after the anchor refusal (events=${JSON.stringify(names)})`)
  // And the final error must not be the bare anchor refusal unless the ascent
  // genuinely failed first.
  if (result.error) {
    if (/锚点仍在地下/.test(String(result.error.message))) {
      assert.ok(ascentAt > anchorAt, 'the anchor refusal may only be final after a failed ascent')
    }
  }
})
