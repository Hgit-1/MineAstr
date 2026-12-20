'use strict'

// Reproductions for the "ore visibility window" defect measured offline.
//
// `tools/ore_window.py` replayed both recorded shafts from their saves:
//
//   round 107 (forest benchmark, 65 steps): 0/65 treads had any iron inside the
//   action's own reach (<= 4.25 blocks from the eye with a clear sight line),
//   even though 76 eye-ore pairs were inside that radius. All 76 were occluded.
//
//   round 72 (34 steps + deep treads): the same rule also reported 0 for the
//   recovered chain, yet the deep tread (4,32,31) stood 1.33 blocks from ore.
//
// The reason the reachable ore was invisible is geometric: the ore sits behind
// one or two blocks of wall, usually *above* the tread, so a horizontal probe at
// the same height never touches it, while a wider staircase at the same height
// still exposes nothing (measured: 3-wide = 0 new ore, 780 cells of cut).
//
// What does pay is peeling a single occluder:
//   peel <= 1 -> 4 ore found for 6 blocks cut
//   peel <= 2 -> 9 ore found for 20 blocks cut
//
// So the descent gains one bounded move: when an iron block is already within
// reach but exactly one *cuttable* block sits between the eye and it, cut that
// one block and look again. Anything more expensive is not attempted.
//
// These tests pin the helper (`peelTarget`) as a pure decision, so the rule can
// be checked without a live world, plus one wiring test through the action.

const test = require('node:test')
const assert = require('node:assert/strict')
const { Vec3 } = require('vec3')
const { rayWorld } = require('./ray-world')
const { occlusionCells, peelTarget, executeSurvivalAction, visibleVeinNeighbor } = require('../survival-actions')

test('vein recheck accepts only a first-hit adjacent or diagonal ore after the old face is removed', () => {
  const face = new Vec3(2, 65, 0), diagonal = face.offset(1, 0, 1)
  const reported = new Set([face.toString()])
  let removed = false, blocked = false, forbidden = false
  const blockAt = p => {
    const name = p.equals(face) && !removed ? 'iron_ore' : p.equals(diagonal) ? 'deepslate_iron_ore'
      : blocked && p.x === face.x ? 'stone' : 'air'
    return { name, position: p, boundingBox: name === 'air' ? 'empty' : 'block' }
  }
  const bot = {
    entity: { position: new Vec3(.5, 64, .5), height: 1.62, onGround: true },
    blockAt: p => {
      assert.ok(p.equals(face) || p.equals(diagonal) && removed && !blocked && !forbidden,
        'read a neighboring target directly only after the ray has identified the exposed ore')
      return blockAt(p)
    },
    world: rayWorld(blockAt)
  }
  const options = { isForbidden: p => forbidden && p.equals(diagonal), protectedAt: () => false }
  assert.equal(visibleVeinNeighbor(bot, options, reported), null)
  removed = true
  assert.ok(visibleVeinNeighbor(bot, options, reported).equals(diagonal))
  blocked = true
  assert.equal(visibleVeinNeighbor(bot, options, reported), null)
  blocked = false; forbidden = true
  assert.equal(visibleVeinNeighbor(bot, options, reported), null)
})

// A block model where every listed cell is air and everything else is stone.
// `named` maps a cell to a specific block (used to place ore and unwalkable
// blocks).
function world({ open = [], named = new Map() } = {}) {
  const air = new Set(open.map(([x, y, z]) => `${x},${y},${z}`))
  return p => {
    const key = `${p.x},${p.y},${p.z}`
    const custom = named.get(key)
    if (custom) return { position: p, name: custom, boundingBox: 'block', getProperties: () => ({}) }
    if (air.has(key)) return { position: p, name: 'air', boundingBox: 'empty', getProperties: () => ({}) }
    return { position: p, name: 'stone', boundingBox: 'block', getProperties: () => ({}) }
  }
}

function botFor(blockAt, position = [0, 64, 0], ironCells = []) {
  const ironKeys = new Set(ironCells.map(([x, y, z]) => `${x},${y},${z}`))
  return {
    entity: { position: new Vec3(position[0] + .5, position[1], position[2] + .5), height: 1.62, onGround: true },
    entities: {},
    health: 20,
    blockAt,
    world: {
      // `clearSight` uses raycast; the helper under test uses its own DDA, so a
      // `null` hit here is only a fallback.
      raycast: (eye, direction, distance) => {
        const target = eye.plus(direction.scaled(distance))
        const cell = target.floored()
        return ironKeys.has(cell.toString()) ? { position: cell, name: 'iron_ore' } : null
      },
    },
    findBlocks: ({ maxDistance, count }) => {
      const eye = { x: position[0], y: position[1], z: position[2] }
      return ironCells
        .map(([x, y, z]) => new Vec3(x, y, z))
        .filter(p => p.distanceTo(new Vec3(eye.x, eye.y, eye.z)) <= maxDistance)
        .slice(0, count)
    },
    registry: { blocksByName: { iron_ore: { id: 1 }, deepslate_iron_ore: { id: 2 } } },
    pathfinder: {},
    lookAt: async () => {},
    setControlState: () => {},
  }
}

function optionsFor(extra = {}) {
  const events = []
  return {
    events,
    options: {
      assertActive() {}, assertAllowed() {},
      isForbidden: () => false,
      protectedAt: () => false,
      dimension: () => 'minecraft:overworld',
      inventoryDegraded: true,
      serverAuthority: async () => ({}),
      delay: async () => {},
      canBreak: () => true,
      emit: event => events.push(event),
      routeScope: { world: 'w', run: 'r' },
      routeStore: { load: () => null, save: () => true },
      ...extra,
    },
  }
}

test('the occlusion ray checks the entire line but excludes the ore itself', () => {
  const eye = new Vec3(.5, 65.5, .5)
  const centre = new Vec3(4.5, 65.5, .5)
  const bot = { blockAt: world({ open: [[0, 65, 0], [1, 65, 0]] }) }
  assert.deepEqual(occlusionCells(bot, eye, centre).map(({ cell }) => cell.x), [2, 3])
})

// --- 1. Exactly one occluder: the helper names it --------------------------
//
// Round 107's first real case: tread (-26,21,-48), ore (-24,22,-46), and the
// single block (-25,22,-47) in between. A 2.83-block reach that the action could
// not see because one stone was in the way.
test('a single cuttable occluder in front of nearby ore is named', () => {
  // Round 107's actual geometry: tread at (-26,21,-48), ore at (-24,22,-46),
  // one block at (-25,22,-47) in between. Rewritten as offsets from the eye.
  const eye = new Vec3(0, 65, 0)
  const ore = new Vec3(2, 66, 2)
  const occluder = new Vec3(1, 66, 1)
  const named = new Map([
    [ore.toString(), 'iron_ore'],
  ])
  const bot = {
    blockAt: world({ open: [[0, 64, 0], [0, 65, 0]], named }),
  }
  const { options } = optionsFor()
  const target = peelTarget(bot, options, eye, ore, [occluder], new Set())
  assert.ok(target, 'a single occluder must produce a peel target')
  assert.ok(target.equals(occluder), `expected ${occluder}, got ${target}`)
})

// --- 2. Two occluders: refused --------------------------------------------
//
// The measured cost curve says peel<=2 costs 20 blocks for 9 ore, and peel<=1
// costs 6 for 4. This change only buys the cheap half: two blockers is where
// "peel" starts looking like a second tunnel, so it must decline.
test('two occluders are refused so the descent never becomes a tunnel', () => {
  const eye = new Vec3(0, 65, 0)
  const ore = new Vec3(4, 67, 4)
  const named = new Map([['4,67,4', 'iron_ore']])
  const bot = { blockAt: world({ open: [], named }) }
  const { options } = optionsFor()
  const target = peelTarget(bot, options, eye, ore, [new Vec3(1, 66, 1), new Vec3(2, 66, 2)], new Set())
  assert.equal(target, null, 'two blockers must not be peeled; that is a tunnel, not a window')
})

// --- 3. An unbreakable occluder is refused ---------------------------------
//
// The block between the eye and the ore can be something the run may not cut
// (a placed support, a protected structure). Peeling must respect the same
// `canBreak`/`protectedAt` rules as every other cut.
test('an occluder the run may not cut is refused', () => {
  const eye = new Vec3(0, 65, 0)
  const ore = new Vec3(2, 66, 2)
  const named = new Map([['2,66,2', 'iron_ore']])
  const bot = { blockAt: world({ open: [], named }) }
  const { options } = optionsFor({ canBreak: () => false })
  const target = peelTarget(bot, options, eye, ore, [new Vec3(1, 66, 1)], new Set())
  assert.equal(target, null, 'a protected blocker must not be cut for a look')
})

// --- 4. A blocker that is one of the Bot's own treads is refused -----------
//
// The return route is the most fragile part of the run (rounds 96/99/108 all
// died in `stair_exit`). Peeling must never cut a cell the route walks on.
test('an occluder that is a recorded tread is refused', () => {
  const eye = new Vec3(0, 65, 0)
  const ore = new Vec3(2, 66, 2)
  const named = new Map([['2,66,2', 'iron_ore']])
  const bot = { blockAt: world({ open: [], named }) }
  const { options } = optionsFor()
  const tread = new Vec3(1, 66, 1)
  const route = { points: [tread] }
  const target = peelTarget(bot, options, eye, ore, [tread], new Set(), route)
  assert.equal(target, null, 'a tread on the return route is never peeled')
})

// --- 5. Nothing within reach: no work done --------------------------------
test('ore outside the action reach is not peeled for', () => {
  const eye = new Vec3(0, 65, 0)
  const ore = new Vec3(6, 68, 6)
  const named = new Map([['6,68,6', 'iron_ore']])
  const bot = { blockAt: world({ open: [], named }) }
  const { options } = optionsFor()
  const target = peelTarget(bot, options, eye, ore, [new Vec3(1, 66, 1)], new Set())
  assert.equal(target, null, 'peeling is only for ore the action could already reach')
})

// --- 6. Already-visible ore needs no peel ---------------------------------
test('ore that is already visible produces no peel', () => {
  const eye = new Vec3(0, 65, 0)
  const open = []
  for (let x = 0; x <= 3; x++) for (let y = 65; y <= 66; y++) open.push([x, y, 0])
  const named = new Map([['3,65,0', 'iron_ore']])
  const bot = { blockAt: world({ open, named }) }
  const { options } = optionsFor()
  // Nothing between eye and ore: an empty occluder list means "already visible".
  const target = peelTarget(bot, options, eye, new Vec3(3, 65, 0), [], new Set())
  assert.equal(target, null, 'visible ore is mined, not peeled for')
})

// --- 7. The descent peels one block and then reports the ore --------------
//
// The older one-block peel is retained here as a historical geometry fixture;
// the live descent must not use that information to choose a cut.
async function runOrdinaryDescent(oreName) {
  const removed = new Set()
  const walked = []
  const trace = []
  const ore = new Vec3(6, 59, 0)
  // A stone column the stair cuts into, with the ore embedded in its face.
  const bot = {
    entity: { position: new Vec3(.5, 64, .5), height: 1.62, onGround: true },
    entities: {}, health: 20,
    registry: { blocksByName: { iron_ore: { id: 17 } } },
    findBlocks: () => oreName === 'iron_ore' ? [ore] : [],
    blockAt: p => {
      const key = p.toString()
      if (p.equals(ore)) return { position: p, name: oreName, boundingBox: 'block', getProperties: () => ({}) }
      const open = removed.has(key)
      const name = open || p.y > 63 ? 'air' : 'stone'
      return { position: p, name, boundingBox: name === 'air' ? 'empty' : 'block', getProperties: () => ({}) }
    },
    world: {
      raycast: (eye, direction, distance) => {
        for (let t = .025; t <= distance + .025; t += .025) {
          const hit = bot.blockAt(eye.plus(direction.scaled(Math.min(t, distance))).floored())
          if (hit.boundingBox === 'block') return hit
        }
        return null
      },
    },
    pathfinder: {},
    lookAt: async () => {},
    setControlState: () => {},
  }
  const events = []
  const options = {
    assertActive() {}, assertAllowed() {},
    isForbidden: () => false,
    protectedAt: () => false,
    dimension: () => 'minecraft:overworld',
    inventoryDegraded: true,
    serverAuthority: async () => ({}),
    delay: async () => {},
    canBreak: () => true,
    emit: event => events.push(event),
    routeScope: { world: 'w', run: 'r' },
    routeStore: { load: () => null, save: () => true },
    digSoil: async (p, recheck) => {
      assert.ok(recheck(), `cut recheck failed at ${p}`)
      removed.add(p.toString())
      trace.push(['cut', p.toString()])
    },
    navigate: async p => { walked.push(p); trace.push(['walk', p.toString()]); bot.entity.position = p.offset(.5, 0, .5) },
  }
  const result = await executeSurvivalAction(bot, 'mine_descent', {}, options)
  return { result, walked, events, ore, trace }
}

test('hidden iron and stone select identical actions until the iron is actually exposed', async () => {
  const { result, walked, events, ore, trace } = await runOrdinaryDescent('iron_ore')
  const stone = await runOrdinaryDescent('stone')
  assert.deepEqual(stone.trace.slice(0, trace.length), trace,
    'a hidden ore block cannot change the order of cuts or walks before the visible-iron stop')
  assert.notEqual(stone.result.stop_reason, 'iron_visible')
  assert.equal(result.stop_reason, 'iron_visible',
    'the descent has to end on a visible iron face, not exhaust its depth budget')
  assert.ok(result.target && result.target.equals(ore), 'the reported target is the real ore')
  assert.ok(walked.length > 1, 'the shaft was actually cut, not stubbed')
  assert.equal(events.filter(event => ['survival_ore_peel', 'survival_sight_recheck'].includes(event.type)).length, 0,
    'a hidden ore coordinate must not trigger a special excavation')
})

// --- 8. A site that never cut a block must not lock out its neighbours -----
//
// Round 118 (benchmark peel-b2): the Bot spent the whole round inside one
// crater. It visited 89 cells; 78 were within 5 blocks of an earlier
// `soil_staircase` attempt, so every dispatch returned in 0.00 s with
// "附近没有可安全下挖且可回程的台阶" - 23 times in a row - and the run finished
// without digging at all (193.69 s, no stone pickaxe).
//
// The "do not retry this site" charge existed to stop round 95 repeating the
// same cut into the same water. It must therefore be charged only when a cut
// actually happened; a site that could not start has refused nothing, and the
// next cell deserves its own judgement.
test('a staircase site that never cut a block does not lock out the next cell', async () => {
  // Solid ground with no valid heading anywhere: every `soil_staircase` call
  // refuses before cutting. The charge must stay off, so a later call from a
  // *different* cell is judged on its own merits.
  const bot = {
    entity: { position: new Vec3(.5, 64, .5), height: 1.62, onGround: true },
    entities: {}, health: 20,
    blockAt: p => ({ position: p, name: p.y <= 63 ? 'stone' : 'air',
                     boundingBox: p.y <= 63 ? 'block' : 'empty', getProperties: () => ({}) }),
    world: { raycast: () => null },
    pathfinder: {},
    lookAt: async () => {},
    setControlState: () => {},
  }
  const events = []
  const options = {
    assertActive() {}, assertAllowed() {},
    isForbidden: () => false, protectedAt: () => false,
    dimension: () => 'minecraft:overworld', inventoryDegraded: true,
    serverAuthority: async () => ({}), delay: async () => {},
    // Nothing in this world may be cut, so no attempt can ever open a tread.
    canBreak: () => false,
    emit: event => events.push(event),
    routeScope: { world: 'w', run: 'r' },
    routeStore: { load: () => null, save: () => true },
    digSoil: async () => { throw new Error('nothing may be cut') },
    navigate: async () => {},
  }
  const first = await executeSurvivalAction(bot, 'soil_staircase', {}, options)
    .then(() => 'opened', error => error.message)
  // Second call from a cell 2 blocks away: if the first attempt charged the
  // 5-block site, this is refused as a "remembered" site; it must instead be
  // judged by its own (still impossible) geometry.
  bot.entity.position = new Vec3(2.5, 64, .5)
  const second = await executeSurvivalAction(bot, 'soil_staircase', {}, options)
    .then(() => 'opened', error => error.message)
  // The distinguishing property: both calls must reach the *real* geometry
  // check, so both report the same reason rather than one of them reporting a
  // remembered-site refusal without trying.
  assert.equal(first, second,
    `a refused site must not change how the next cell is judged (first=${first}, second=${second})`)
})

test('a remembered iron face is rechecked only after one verified, safe obstruction is removed', async () => {
  const { reopenSight } = require('../survival-actions')
  const ore = new Vec3(3, 65, 0)
  const blocker = new Vec3(2, 65, 0)
  let cuts = 0
  const blockAt = p => {
    const name = p.equals(ore) ? 'iron_ore' : !cuts && p.equals(blocker) ? 'dirt' : 'air'
    return { name, position: p, shapes: name === 'air' ? [] : [[0, 0, 0, 1, 1, 1]], boundingBox: name === 'air' ? 'empty' : 'block', getProperties: () => ({}) }
  }
  const bot = botFor(blockAt, [0, 64, 0], [[3, 65, 0]])
  bot.world = rayWorld(blockAt)
  const { options, events } = optionsFor({ digSoil: async (p, check) => {
    assert.ok(p.equals(blocker) && check())
    cuts++
  } })
  const route = { reported: new Set(), points: [] }
  assert.equal(await reopenSight(bot, options, route), null)
  route.lastGlimpse = ore
  route.points.push(blocker.offset(0, 1, 0))
  assert.equal(await reopenSight(bot, options, route), null)
  route.points = []
  const rejected = { ...route }
  assert.equal(await reopenSight(bot, { ...options, digSoil: async () => {
    throw new Error('server refused the optional cut')
  } }, rejected), null)
  assert.equal(cuts, 0)
  assert.equal(events.at(-1).outcome, 'cut_rejected')
  assert.equal(await reopenSight(bot, options, rejected), null, 'one optional cut attempt per descent')
  const canceled = { ...route }
  await assert.rejects(reopenSight(bot, { ...options, digSoil: async () => {
    throw new Error('transport canceled')
  }, assertActive: () => { throw new Error('task canceled') } }, canceled), /task canceled/)

  assert.deepEqual(await reopenSight(bot, options, route), ore)
  assert.equal(cuts, 1)
  assert.equal(events.at(-1).seen, true)
  assert.equal(events.at(-1).outcome, 'iron_visible')
})
