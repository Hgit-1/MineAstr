'use strict'

// Reproductions for two defects found in the v0 development benchmark round
// (forest, seed -2360454841290595300, round 107).
//
// 1. `explore({seek:'wood'})` crashed with
//    `Cannot read properties of undefined (reading 'x')` after 29 s of walking.
//    Cause: the "dig through toward a visible tree" branch passed
//    `excavateStep()`'s result straight to `rememberVisit()`. That helper has
//    three outcomes and only one carries `step`: a cut (`{step, heading}`), a
//    refusal (`{refused}`), and a re-anchor after the Bot left the planned
//    tread (`{reanchor}`). The re-anchor path has no `step`, so `rememberVisit`
//    hashed `undefined.x` and the whole survey failed.
//
// 2. A roof seen but never looked inside was forgotten. The offline audit found
//    8 of 11 real mouths were never noticed at all; the survey re-scanned the
//    same cells and reported `no_mouth` for the area. The recall below records
//    the bearing and walks toward it once, still bounded and still subject to
//    the unchanged `safeCell` rules.

const test = require('node:test')
const assert = require('node:assert/strict')
const { Vec3 } = require('vec3')
const { executeSurvivalAction } = require('../survival-actions')

// A flat world with a stone floor, plus whatever cells a test opens. `overlay`
// lets one test add trees or a roof without rewriting the whole block model.
function flatWorld({ open = [], overlay = () => null, surfaceY = 64 } = {}) {
  const cells = new Set(open.map(([x, y, z]) => `${x},${y},${z}`))
  return p => {
    const custom = overlay(p)
    if (custom) return custom
    if (cells.has(`${p.x},${p.y},${p.z}`)) {
      return { position: p, name: 'air', boundingBox: 'empty', getProperties: () => ({}) }
    }
    if (p.y > surfaceY) return { position: p, name: 'air', boundingBox: 'empty', getProperties: () => ({}) }
    if (p.y === surfaceY) {
      return { position: p, name: 'grass_block', boundingBox: 'block', getProperties: () => ({}) }
    }
    return { position: p, name: 'stone', boundingBox: 'block', getProperties: () => ({}) }
  }
}

function botAt(position, blockAt) {
  return {
    entity: { position: new Vec3(position[0] + .5, position[1], position[2] + .5), height: 1.62, onGround: true },
    entities: {},
    health: 20,
    food: 20,
    inventory: { items: () => [] },
    blockAt,
    world: { raycast: () => null },
    pathfinder: {},
    findBlocks: () => [],
    registry: { blocksByName: {} },
    lookAt: async () => {},
    setControlState: () => {},
    clearControlStates: () => {},
  }
}

function optionsFor({ walked = [], cut = null, navigate = null } = {}) {
  const events = []
  return {
    events,
    options: {
      assertActive() {},
      assertAllowed() {},
      isForbidden: () => false,
      protectedAt: () => false,
      dimension: () => 'minecraft:overworld',
      inventoryDegraded: true,
      serverAuthority: async () => ({}),
      delay: async () => {},
      canBreak: () => true,
      digSoil: async cell => { if (cut) cut.push(cell) },
      emit: event => events.push(event),
      routeScope: { world: 'w', run: 'r' },
      routeStore: { load: () => null, save: () => true },
      navigate: navigate || (async target => { walked.push(target) }),
    },
  }
}

// --- 1. A wood survey whose dig-through re-anchors must not crash ----------
//
// The tree must be *visible* (so `hints` has a target and the dig-through
// branch runs) while the Bot cannot simply walk to it. Every ordinary
// navigation throws, and a physics slide moves the Bot off the tread the
// survey planned from - so `excavateStep` returns `{reanchor}` (no `step`).
// Before the fix that shape went straight into `rememberVisit`, which hashed
// `undefined.x` and failed the whole 29 s survey (round 107).
test('a wood survey re-anchors instead of crashing when its dig-through cut moves the Bot', async () => {
  const trunk = []
  for (let y = 64; y <= 70; y++) trunk.push([6, y, 0])
  const open = [[0, 64, 0], [0, 65, 0]]
  const blockAt = flatWorld({
    open,
    overlay: p => {
      if (trunk.some(([x, y, z]) => x === p.x && y === p.y && z === p.z)) {
        return { position: p, name: 'oak_log', boundingBox: 'block', getProperties: () => ({}) }
      }
      if (p.x === 6 && p.z === 0 && p.y === 71) {
        return { position: p, name: 'oak_leaves', boundingBox: 'block', getProperties: () => ({}) }
      }
      return null
    },
  })
  const bot = botAt([0, 64, 0], blockAt)
  // The tree is visible to the survey's ray pass but not reachable: report it
  // as a hint, and fail every ordinary navigation so the walk falls through to
  // the dig-through branch.
  bot.world.raycast = (eye, direction, maxDistance) => {
    const target = new Vec3(6.5, 66.5, 0.5)
    const toTarget = target.minus(eye)
    const length = toTarget.norm()
    const aligned = toTarget.scaled(1 / length)
    const dot = aligned.x * direction.x + aligned.y * direction.y + aligned.z * direction.z
    if (dot < 0.999) return null
    if (length > maxDistance) return null
    return { position: new Vec3(6, 66, 0), name: 'oak_log' }
  }
  const walked = []
  const cut = []
  const { options, events } = optionsFor({
    walked, cut,
    // The first navigation is the survey's own candidate walk. Move the Bot one
    // cell over - a physics slide while the pathfinder is deciding - then fail.
    // That is what makes the later `excavateStep` see a Bot that is no longer
    // standing on the cell `explore()` planned from.
    navigate: async () => {
      bot.entity.position = new Vec3(1.5, 64, 0.5)
      bot.entity.onGround = true
      throw new Error('未找到可见的安全探索路径')
    },
  })
  const result = await executeSurvivalAction(bot, 'survey_terrain', { seek: 'wood' }, options)
    .then(value => ({ value }), error => ({ error }))
  assert.ok(!result.error || !/reading 'x'/.test(String(result.error.message)),
    `the survey must not fail on an undefined cell, got ${result.error?.message}`)
  // Whatever path it takes, the reported position has to be a real coordinate.
  if (result.value) {
    for (const axis of ['x', 'y', 'z']) {
      assert.equal(typeof result.value.position[axis], 'number',
        `receipt position.${axis} must be a number, got ${result.value.position[axis]}`)
    }
  }
  // No event may name a phantom cell either.
  for (const event of events) {
    if (event.type !== 'survival_wood_dig_through') continue
    for (const axis of ['x', 'y', 'z']) {
      assert.equal(typeof event.position?.[axis], 'number',
        `dig-through event must carry a real cell, got ${JSON.stringify(event.position)}`)
    }
  }
})

// --- 2. A roof seen but not entered is remembered as a bearing -------------
//
// A raised cell under a visible eave with no entry beyond it buys a bounded
// second look, even when the first walk took an unrelated route.
test('a roof that was seen but not entered buys one bounded look from closer', async () => {
  const blockAt = flatWorld({
    surfaceY: 63,
    overlay: p => {
      // A shallow eave with just one clear cell; it is visible without being a cave.
      if (p.x === 8 && p.z === 0 && (p.y === 64 || p.y === 67)) {
        return { position: p, name: 'stone', boundingBox: 'block', getProperties: () => ({}) }
      }
      if (p.x === 9 && p.z === 0 && p.y >= 64 && p.y <= 68) {
        return { position: p, name: 'stone', boundingBox: 'block', getProperties: () => ({}) }
      }
      return null
    },
  })
  const bot = botAt([0, 64, 0], blockAt)
  const walked = []
  const events = []
  // The real navigator calls `observeProgress()` from its watchdog loop; the
  // stub has to do the same or the survey never observes anything at all. It
  // moves the Bot and then asks the observer, exactly like the watchdog.
  const navigate = async (target, tolerance, seconds, observeProgress) => {
    bot.entity.position = new Vec3(target.x + .5, target.y, target.z + .5)
    bot.entity.onGround = true
    walked.push(target)
    observeProgress?.()
  }
  const options = {
    assertActive() {}, assertAllowed() {}, isForbidden: () => false, protectedAt: () => false,
    dimension: () => 'minecraft:overworld', inventoryDegraded: true,
    serverAuthority: async () => ({}), delay: async () => {}, canBreak: () => true,
    digSoil: async () => {},
    emit: event => events.push(event),
    routeScope: { world: 'w', run: 'r' },
    routeStore: { load: () => null, save: () => true },
    navigate,
  }
  // Stand the Bot beside the shelf so the first survey's own scan sees the
  // rejected roof; the recall is recorded from that observation.
  bot.entity.position = new Vec3(6.5, 64, 0.5)
  await executeSurvivalAction(bot, 'survey_terrain', { seek: 'iron_ore' }, options).catch(() => null)
  bot.entity.position = new Vec3(6.5, 64, 0.5)
  const before = walked.length
  await executeSurvivalAction(bot, 'survey_terrain', { seek: 'iron_ore' }, options).catch(() => null)
  const recall = events.filter(event => event.type === 'survival_cave_recall')
  assert.ok(recall.length >= 1,
    'a roof that was seen but not entered must buy one look from closer; events: '
    + JSON.stringify(events.map(event => event.type)))
  // The detour must be a real eastward step toward the roof, and it must be the
  // first cell the second survey walks to.
  assert.ok(recall[0].target.x > 6,
    `the recall must walk toward the roof (east), got x=${recall[0].target.x}`)
  assert.ok(walked.length > before, 'the recall must actually be walked, not just logged')
  assert.ok(recall[0].looks <= recall[0].max_looks,
    'the recall count can never exceed its own budget')
})

// --- 3. The recall budget is finite ---------------------------------------
test('cave recall never exceeds its own bound', async () => {
  const blockAt = flatWorld({
    open: [],
    overlay: p => (p.y === 66 && p.x >= 3 && p.x <= 12 && Math.abs(p.z) <= 4
      ? { position: p, name: 'dirt', boundingBox: 'block', getProperties: () => ({}) }
      : null),
  })
  const bot = botAt([0, 64, 0], blockAt)
  const walked = []
  const { options, events } = optionsFor({ walked })
  for (let i = 0; i < 6; i++) {
    await executeSurvivalAction(bot, 'survey_terrain', { seek: 'iron_ore' }, options).catch(() => null)
  }
  const looks = events.filter(event => event.type === 'survival_cave_recall').length
  assert.ok(looks <= 2, `recall looks must stay <= 2 per Bot, counted ${looks}`)
})

// --- 4. A survey walled into a trench digs through instead of spinning ------
//
// Round 109 spent 50 s (25 dispatches, every one under a second) walking one
// cell back and forth inside a one-wide field trench: the near cells were all
// behind a wall, and the only fallback - `emergencyAscent` - climbs up, never
// across. A player in that trench cuts through the wall toward open ground.
test('a survey walled into a trench digs one step through toward open ground', async () => {
  const events = []
  const walked = []
  const dug = []
  // A 1-wide trench floor at y=63, walls 4 high on both sides, open ground
  // 6 blocks north.
  const carved = new Set()
  const bot = {
    entity: { position: new Vec3(0.5, 63, 0.5), height: 1.62, onGround: true },
    entities: {}, health: 20, food: 20,
    inventory: { items: () => [] },
    blockAt: p => {
      if (carved.has(`${p.x},${p.y},${p.z}`)) {
        return { position: p, name: 'air', boundingBox: 'empty', getProperties: () => ({}) }
      }
      if (p.y >= 64 && p.y <= 67 && p.x !== 0 && Math.abs(p.z) < 6) {
        return { position: p, name: 'dirt', boundingBox: 'block', getProperties: () => ({}) }
      }
      if (p.y >= 68) return { position: p, name: 'air', boundingBox: 'empty', getProperties: () => ({}) }
      if (p.y === 63 && p.x === 0) return { position: p, name: 'air', boundingBox: 'empty', getProperties: () => ({}) }
      if (p.y === 63 && p.x !== 0 && Math.abs(p.z) < 6) {
        return { position: p, name: 'dirt', boundingBox: 'block', getProperties: () => ({}) }
      }
      if (p.y <= 62) return { position: p, name: 'stone', boundingBox: 'block', getProperties: () => ({}) }
      return { position: p, name: 'air', boundingBox: 'empty', getProperties: () => ({}) }
    },
    world: { raycast: () => null },
    pathfinder: {},
    findBlocks: () => [],
    registry: { blocksByName: {} },
    lookAt: async () => {}, setControlState: () => {}, clearControlStates: () => {},
  }
  // A working cutter: the cell really becomes air, so the post-cut check and
  // the route bookkeeping behave as they do in game. Without this the branch
  // would be judged on a fixture that cannot be satisfied by any implementation.
  const options = {
    assertActive() {}, assertAllowed() {}, isForbidden: () => false, protectedAt: () => false,
    dimension: () => 'minecraft:overworld', inventoryDegraded: true,
    serverAuthority: async () => ({}), delay: async () => {}, canBreak: () => true,
    emit: event => events.push(event),
    routeScope: { world: 'w', run: 'r' },
    routeStore: { load: () => null, save: () => true },
    navigate: async target => {
      walked.push(target)
      if (carved.has(target.toString().replace(/[() ]/g, ''))
          && bot.blockAt(target.offset(0, 1, 0)).name === 'air') {
        bot.entity.position = target.offset(.5, 0, .5)
        return
      }
      throw new Error('未抵达指定落脚点')
    },
    digSoil: async (cell, recheck) => {
      assert.equal(recheck(), true)
      dug.push(cell)
      carved.add(`${cell.x},${cell.y},${cell.z}`)
    },
  }
  const result = await executeSurvivalAction(bot, 'survey_terrain', { seek: 'iron_ore' }, options)
    .then(value => ({ value }), error => ({ error }))
  const through = events.find(event => event.type === 'survival_explore_dig_through')
  // The defect under test is the *spin*: the Bot issued 25 surveys that each
  // walked one cell and returned. A real cut proves the branch ran at all, and
  // it must run before the survey gives up - so `dug` is the assertion, not a
  // mere "something happened".
  assert.ok(through,
    'every walk is blocked, so a cut must be attempted toward open ground before '
    + 'the survey gives up; got none (events='
    + JSON.stringify(events.map(event => event.type)) + ')')
  assert.ok(dug.length > 0, 'the dig-through actually asks for a cut')
  if (through) {
    assert.ok(through.position, 'the dig-through names the cell the Bot landed on')
    for (const axis of ['x', 'y', 'z']) {
      assert.equal(typeof through.position[axis], 'number',
        `dig-through position.${axis} must be a real coordinate`)
    }
  }
})
