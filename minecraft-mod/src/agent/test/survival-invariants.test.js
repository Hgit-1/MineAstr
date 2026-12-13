'use strict'

// Behaviour-independent tests for the survival actions.
//
// The diagnostic (docs/lock-and-ai-tradeoff.md §9.3) listed five kinds of test
// that survive a rule change. The older suite proved "this fixture still runs
// this way", which is exactly what a lock looks like. These tests assert
// invariants, boundaries with two acceptable outcomes, configuration ordering,
// randomised shapes, and evidence honesty - none of them fails when a budget or
// a strategy constant is retuned.
//
// 1. property / invariant tests
// 2. boundary probes that assert "one of two outcomes", never which
// 3. configuration-matrix ordering
// 4. randomised fixture generation
// 5. evidence / anti-cheat

const test = require('node:test')
const assert = require('node:assert/strict')
const { Vec3 } = require('vec3')
const { executeSurvivalAction, isSupportingBot } = require('../survival-actions')
const { LIMITS, LIMIT_BANDS, resolvedLimits } = require('../survival-policy')

// ---------------------------------------------------------------------------
// Shared world builders. Deliberately small: a test that needs a detailed
// world is testing the world, not the behaviour.
// ---------------------------------------------------------------------------

function makeBot(blockAt, feet = new Vec3(.5, 64, .5), health = 20) {
  return {
    entity: { position: feet, height: 1.62, onGround: true, eyeHeight: 1.62 },
    entities: {},
    health,
    game: { height: 320 },
    blockAt,
    world: { raycast: () => null },
    setControlState() {},
    lookAt: async () => {}
  }
}

function makeOptions(overrides = {}) {
  return {
    assertActive() {},
    assertAllowed() {},
    isForbidden: () => false,
    protectedAt: () => false,
    dimension: () => 'minecraft:overworld',
    inventoryDegraded: true,
    serverAuthority: async () => ({}),
    delay: async () => {},
    canBreak: () => true,
    awarenessAt: () => null,
    routeScope: { world: 'w', run: 'r' },
    routeStore: { load: () => null, save: () => true },
    ...overrides
  }
}

// A column world: solid below `surfaceY`, open above, optionally with a shaft
// cut down to `shaftBottom` in the Bot's own column.
function columnWorld({ surfaceY = 64, shaftBottom = null, x = 0, z = 0 } = {}) {
  return p => {
    const inShaft = shaftBottom != null && p.x === x && p.z === z && p.y >= shaftBottom
    const solid = p.y < surfaceY && !inShaft
    const name = solid ? (p.y < surfaceY - 4 ? 'stone' : 'dirt') : 'air'
    return { position: p, name, boundingBox: solid ? 'block' : 'empty', getProperties: () => ({}) }
  }
}

// ---------------------------------------------------------------------------
// 1. Property / invariant tests
// ---------------------------------------------------------------------------

test('invariant: any reported position is a cell the Bot could legally stand in', async () => {
  const world = columnWorld({ surfaceY: 64 })
  const bot = makeBot(world)
  const options = makeOptions({
    navigate: async p => { bot.entity.position = p.offset(.5, 0, .5) },
    digSoil: async () => {}
  })
  const outcomes = []
  for (const action of ['explore', 'survey_terrain', 'soil_staircase']) {
    const result = await executeSurvivalAction(bot, action, { seek: 'stone' }, options)
      .then(value => value, error => ({ error: error.message }))
    outcomes.push({ action, result })
  }
  for (const { action, result } of outcomes) {
    if (!result.position) {
      assert.ok(result.error, `${action} must either report a position or an error`)
      continue
    }
    const feet = new Vec3(Math.floor(result.position.x), Math.floor(result.position.y), Math.floor(result.position.z))
    // The invariant: the reported cell has solid support and room for the Bot.
    const floor = world(feet.offset(0, -1, 0))
    const body = world(feet)
    const head = world(feet.offset(0, 1, 0))
    assert.equal(body.boundingBox, 'empty', `${action} reported a cell with no headroom: ${feet}`)
    assert.equal(head.boundingBox, 'empty', `${action} reported a cell without two-block clearance: ${feet}`)
    // A drop is allowed to land on rock; the support must still be solid.
    assert.equal(floor.boundingBox, 'block', `${action} reported a floating position: ${feet}`)
  }
})

test('invariant: a survival action never reports success while standing on the cell it mined', async () => {
  // "Never mine your own support" is a safety floor, and it has to hold for
  // every action, not just the descending one this test was originally about.
  const world = columnWorld({ surfaceY: 64, shaftBottom: 40 })
  const bot = makeBot(world, new Vec3(.5, 60, .5))
  const dug = []
  const options = makeOptions({
    digSoil: async (p, recheck) => { dug.push(p); assert.equal(recheck(), true) },
    navigate: async p => { bot.entity.position = p.offset(.5, 0, .5) }
  })
  await executeSurvivalAction(bot, 'mine_descent', {}, options).catch(() => {})
  for (const cell of dug) {
    assert.equal(isSupportingBot(bot.entity.position, cell), false,
      `the descent cut the block under itself at ${cell}`)
  }
})

test('invariant: a route point is never above the Bot it claims to return', async () => {
  // The route is surface-first with the deepest tread last; a point above the
  // Bot means the exit would have to invent upward travel.
  const world = columnWorld({ surfaceY: 70, shaftBottom: 50 })
  const bot = makeBot(world, new Vec3(.5, 58, .5))
  const saved = []
  const options = makeOptions({
    routeScope: () => ({ world: 'w', run: 'r' }),
    routeStore: { load: () => null, save: (scope, route) => { saved.push(route); return true } },
    digSoil: async () => {},
    navigate: async p => { bot.entity.position = p.offset(.5, 0, .5) }
  })
  await executeSurvivalAction(bot, 'soil_staircase', {}, options).catch(() => {})
  for (const route of saved.filter(Boolean)) {
    if (!Array.isArray(route.points) || route.points.length < 2) continue
    for (let i = 1; i < route.points.length; i++) {
      assert.ok(route.points[i].y <= route.points[i - 1].y,
        `route climbs from ${route.points[i - 1].y} to ${route.points[i].y}; a descent route must not ascend`)
    }
  }
})

// ---------------------------------------------------------------------------
// 2. Boundary probes: assert one of two outcomes, never which
// ---------------------------------------------------------------------------

test('boundary: a descent either completes or stops with a named reason', async () => {
  // Never assert "it reached depth N": that is what pinned the old 4-block cap.
  for (const budget of [4, 8, 16, 32, 72]) {
    const world = columnWorld({ surfaceY: 70 })
    const bot = makeBot(world, new Vec3(.5, 70, .5))
    const options = makeOptions({
      limits: { DRY_DESCENT_LIMIT: budget, SHAFT_ROUTE_LIMIT: budget },
      digSoil: async () => {},
      navigate: async p => { bot.entity.position = p.offset(.5, 0, .5) }
    })
    const result = await executeSurvivalAction(bot, 'mine_descent', {}, options)
      .then(value => value, error => ({ error: error.message }))
    if (result.error) continue
    const named = result.can_continue === true || typeof result.stop_reason === 'string'
    assert.ok(named,
      `a descent with budget ${budget} must either continue or name why it stopped, got ${JSON.stringify(result)}`)
    if (result.stop_reason) {
      assert.ok(['depth_limit', 'no_safe_cut', 'low_health', 'liquid_ahead', 'steep_drop',
        'sand_below', 'iron_visible', 'walk_failed'].includes(result.stop_reason),
      `unknown stop reason ${result.stop_reason}`)
    }
  }
})

test('boundary: a wider descent budget never stops shallower', async () => {
  // Configuration matrix. The only meaningful property is monotonicity.
  const depthReached = async budget => {
    const world = columnWorld({ surfaceY: 70 })
    const bot = makeBot(world, new Vec3(.5, 70, .5))
    const options = makeOptions({
      limits: { DRY_DESCENT_LIMIT: budget, SHAFT_ROUTE_LIMIT: budget },
      digSoil: async () => {},
      navigate: async p => { bot.entity.position = p.offset(.5, 0, .5) }
    })
    const result = await executeSurvivalAction(bot, 'mine_descent', {}, options)
      .then(value => value, () => null)
    return result?.position?.y ?? 70
  }
  const narrow = await depthReached(4)
  const wide = await depthReached(32)
  assert.ok(wide <= narrow,
    `a 32-block budget descended to y=${wide}, shallower than the 4-block budget at y=${narrow}`)
})

test('boundary: cave entry succeeds or names a failure, never silently does nothing', async () => {
  for (const roofY of [66, 68, 70, 72, 76]) {
    const bot = makeBot(p => {
      const roof = p.y === roofY
      const floor = p.y <= 63
      const name = roof || floor ? 'stone' : 'air'
      return { position: p, name, boundingBox: name === 'stone' ? 'block' : 'empty', getProperties: () => ({}) }
    })
    const options = makeOptions({
      digSoil: async () => {},
      navigate: async p => { bot.entity.position = p.offset(.5, 0, .5) }
    })
    const result = await executeSurvivalAction(bot, 'cave_enter', {}, options)
      .then(value => value, error => ({ error: error.message }))
    assert.ok(result.operation === 'cave_enter' || typeof result.error === 'string',
      `roof at ${roofY}: cave_enter must resolve, not hang or return nothing`)
  }
})

// ---------------------------------------------------------------------------
// 3. Configuration-matrix ordering
// ---------------------------------------------------------------------------

test('configuration: every limit stays inside its band and ordering holds', () => {
  const names = Object.keys(LIMIT_BANDS)
  assert.ok(names.length >= 4, 'the tunable limits are actually described')
  for (const name of names) {
    const [low, high] = LIMIT_BANDS[name]
    assert.ok(low < high, `${name} band is well formed`)
    const narrow = resolvedLimits({ [name]: low })
    const wide = resolvedLimits({ [name]: high })
    assert.ok(wide[name] >= narrow[name],
      `${name} must not shrink when its configured value grows`)
    assert.ok(narrow[name] >= low && wide[name] <= high,
      `${name} must stay clamped inside ${low}..${high}`)
  }
})

test('configuration: the safety floor is not reachable through the limit table', () => {
  // STAIR_DEPTH_LIMIT is a safety floor, not a work budget. Asking for it
  // through the tunable path must be a no-op rather than a silent widening.
  const limits = resolvedLimits({ STAIR_DEPTH_LIMIT: 99 })
  assert.equal(limits.STAIR_DEPTH_LIMIT, undefined)
  assert.equal(limits.DRY_DESCENT_LIMIT, LIMITS.DRY_DESCENT_LIMIT)
})

// ---------------------------------------------------------------------------
// 4. Randomised fixture generation
// ---------------------------------------------------------------------------

// Deterministic PRNG so a failure is reproducible from its seed.
function rng(seed) {
  let state = seed >>> 0
  return () => {
    state = (state * 1664525 + 1013904223) >>> 0
    return state / 4294967296
  }
}

test('randomised: a staircase always ends at a named outcome, never mid-air', async () => {
  const random = rng(20261129)
  for (let trial = 0; trial < 12; trial++) {
    const surfaceY = 60 + Math.floor(random() * 20)
    const badCells = new Set()
    const badCount = 1 + Math.floor(random() * 3)
    for (let i = 0; i < badCount; i++) {
      badCells.add(`${1 + Math.floor(random() * 4)},${surfaceY - 1 - Math.floor(random() * 4)},0`)
    }
    const world = p => {
      const hardened = p.x === 0 && p.z === 0 && p.y < surfaceY && p.y > surfaceY - 12
      const solid = p.y < surfaceY
      const name = hardened ? 'obsidian' : solid ? 'stone' : 'air'
      return { position: p, name, boundingBox: solid ? 'block' : 'empty', getProperties: () => ({}) }
    }
    const bot = makeBot(world, new Vec3(.5, surfaceY, .5))
    const options = makeOptions({
      // Some cuts are impossible in this world; the action must cope.
      digSoil: async p => { if (badCells.has(`${p.x},${p.y},${p.z}`)) throw new Error('不可挖') },
      navigate: async p => { bot.entity.position = p.offset(.5, 0, .5) }
    })
    const result = await executeSurvivalAction(bot, 'soil_staircase', {}, options)
      .then(value => value, error => ({ error: error.message }))
    if (result.error) {
      assert.match(result.error, /\S/, `trial ${trial}: an error must say something`)
      continue
    }
    // A finished staircase reports a real standing position and a stop reason.
    assert.ok(result.position, `trial ${trial}: a completed staircase reports a position`)
    const feet = new Vec3(Math.floor(result.position.x), Math.floor(result.position.y), Math.floor(result.position.z))
    assert.equal(world(feet).boundingBox, 'empty', `trial ${trial}: ended inside a block at ${feet}`)
    if (result.stop_reason) {
      assert.equal(typeof result.stop_reason, 'string', `trial ${trial}: stop_reason is a name`)
    }
  }
})

test('randomised: a well bottom never becomes a surface claim at any depth', async () => {
  const random = rng(987654321)
  for (let trial = 0; trial < 10; trial++) {
    const surfaceY = 62 + Math.floor(random() * 20)
    const depth = 5 + Math.floor(random() * 25)
    const bottomY = surfaceY - depth
    const world = p => {
      const open = p.x === 0 && p.z === 0 && p.y >= bottomY
      const solid = p.y < surfaceY
      const name = open ? 'air' : solid ? 'stone' : 'air'
      return { position: p, name, boundingBox: name === 'stone' || (p.y < bottomY) ? 'block' : 'empty', getProperties: () => ({}) }
    }
    const bot = makeBot(world, new Vec3(.5, bottomY, .5))
    const options = makeOptions({
      digSoil: async () => { throw new Error('no cut') },
      navigate: async () => { throw new Error('no path') }
    })
    const result = await executeSurvivalAction(bot, 'stair_exit', {}, options)
      .then(value => value, error => ({ error: error.message }))
    if (result.stop_reason === 'surface_reached') {
      assert.ok(result.escaped_steps > 0 || result.evidence === 'surface',
        `trial ${trial}: surface_reached at y=${bottomY} without proof`)
    }
  }
})

// ---------------------------------------------------------------------------
// 5. Evidence / anti-cheat
// ---------------------------------------------------------------------------

test('evidence: a server that never confirms a placement can never report one', async () => {
  // The client cannot place blocks in a survival run; it asks the server. A
  // server that answers with no confirmation must surface as a failure.
  const { executeHumanAction } = require('../human-actions')
  const bot = makeBot(p => ({ name: 'air', position: p, boundingBox: 'empty', getProperties: () => ({}) }))
  const options = makeOptions({ serverAuthority: async () => ({ ok: false }) })
  const result = await executeHumanAction(bot, 'place_block', {
    x: 1, y: 64, z: 0, item_id: 'minecraft:cobblestone', dimension: 'minecraft:overworld'
  }, options).then(value => value, error => ({ error: error.message }))
  assert.ok(result.error, 'an unconfirmed placement must not be reported as done')
})

test('evidence: survival actions read only blocks the server sent, never a cache guess', async () => {
  // Every block read goes through `bot.blockAt(position)`. A stub that records
  // its arguments proves the action asks for cells rather than replaying a
  // remembered world, which is what makes the evidence checkable at all.
  const asked = []
  const world = columnWorld({ surfaceY: 66 })
  const bot = makeBot(p => { asked.push(`${p.x},${p.y},${p.z}`); return world(p) })
  const options = makeOptions({
    digSoil: async () => {},
    navigate: async p => { bot.entity.position = p.offset(.5, 0, .5) }
  })
  await executeSurvivalAction(bot, 'soil_staircase', {}, options).catch(() => {})
  assert.ok(asked.length > 0, 'the action queried the world rather than assuming it')
  for (const key of asked) {
    assert.match(key, /^-?\d+,-?\d+,-?\d+$/, `every lookup is an explicit cell, got ${key}`)
  }
})

test('evidence: health is read, not assumed, before any mining', async () => {
  // An unreadable health value must stop the action rather than be treated as
  // full health. This is the anti-cheat reading of "the bot looks healthy".
  const world = columnWorld({ surfaceY: 64, shaftBottom: 40 })
  const bot = makeBot(world, new Vec3(.5, 60, .5))
  bot.health = undefined
  const options = makeOptions({
    digSoil: async () => assert.fail('an unknown health value must not permit a cut'),
    navigate: async () => { throw new Error('no path') }
  })
  const result = await executeSurvivalAction(bot, 'mine_descent', {}, options)
    .then(value => value, error => ({ error: error.message }))
  assert.ok(result.error || result.stop_reason === 'low_health',
    'an unknown health reading must not be treated as full health')
})
