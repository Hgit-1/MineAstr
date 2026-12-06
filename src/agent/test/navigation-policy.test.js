'use strict'

const assert = require('node:assert/strict')
const test = require('node:test')
const { Vec3 } = require('vec3')
const {
  applyNavigationPolicy, applySprint, dryPickupStances, estimateLocalStructureConfidence, exploreExtensionDistance,
  installAuthoritativeWorldCollision, isLeafLike, isOpenableBlock, isProtectedNavigationBlock,
  nearbyStationSites, pathfinderDigMultiplier, plausibleTravelMilliseconds, sprintVerdict,
  SPRINT_BLOCKS_PER_SECOND, WALK_BLOCKS_PER_SECOND, terrainStandingState
} = require('../navigation-policy')
const { DEFAULT_STRUCTURE_VETO_THRESHOLD } = require('../structure-veto')

function fakeMovements() {
  return {
    scafoldingBlocks: [1, 2],
    exclusionAreasStep: [],
    exclusionAreasPlace: [],
    exclusionAreasBreak: []
  }
}

test('round 172 dune supports walking only when every layer and the firm base are confirmed', () => {
  const stance = new Vec3(-136, 65, 479)
  const names = new Map([[64, 'sand'], [63, 'sand'], [62, 'sand'], [61, 'sandstone']])
  const bot = { blockAt: ({ y }) => {
    const name = names.get(y) ?? 'air'
    return name === 'unloaded' ? null : { name, boundingBox: name === 'air' ? 'empty' : 'block' }
  } }
  assert.equal(terrainStandingState(bot, stance), 'valid')
  assert.equal(terrainStandingState(bot, stance, { isForbidden: p => p.y === 62 }), 'invalid')
  for (const [name, expected] of [['air', 'invalid'], ['water', 'invalid'], ['unloaded', 'unknown']]) {
    names.set(61, name)
    assert.equal(terrainStandingState(bot, stance), expected)
  }
  for (let y = 56; y <= 64; y++) names.set(y, 'sand')
  names.set(55, 'sandstone')
  assert.equal(terrainStandingState(bot, stance), 'invalid', 'the bearing is below the verification limit')
})

test('round 169 high ore cavity offers the adjacent dry stance, not the buried item cell', () => {
  const stance = new Vec3(62, 47, 68)
  const item = new Vec3(63.32, 48.1, 68.5)
  const blocks = new Map()
  for (const p of [new Vec3(61, 47, 69), stance, stance.offset(0, 1, 0), item.floored()]) {
    blocks.set(String(p), 'air')
  }
  blocks.set(String(stance.offset(0, 0, 1)), 'air')
  blocks.set(String(stance.offset(0, 1, 1)), 'air')
  const bot = { entity: { position: new Vec3(61.68, 47, 69.5) }, blockAt(p) {
    const name = blocks.get(String(p)) || 'stone'
    return { name, boundingBox: ['air', 'water'].includes(name) ? 'empty' : 'block' }
  } }
  assert.deepEqual(dryPickupStances(bot, item, {}), [stance])
  assert.deepEqual(dryPickupStances(bot, item, { isForbidden: p => p.equals(stance.offset(0, -1, 0)) }), [])
  blocks.set(String(stance.offset(0, -1, 0)), 'water')
  assert.deepEqual(dryPickupStances(bot, item, {}), [])
})

test('offers visible station sites near the current stance on broken terrain', () => {
  const feet = new Vec3(.5, 65, .5)
  const local = new Vec3(1, 64, 0)
  const blocks = new Map([
    ['0,64,0', 'stone'], ['1,63,0', 'grass_block'], ['-1,64,0', 'oak_leaves'],
    ['0,64,1', 'stone'], ['0,64,-1', 'water'], ['4,64,0', 'stone']
  ])
  const bot = { entity: { position: feet }, blockAt: position => {
    const name = blocks.get(position.toArray().join(',')) || 'air'
    return { position, name, boundingBox: ['air', 'water'].includes(name) ? 'empty' : 'block' }
  }, world: { raycast: (eye, ray, distance) => eye.plus(ray.scaled(distance)).z > 1 ? {} : null } }
  const eye = feet.offset(0, 1.62, 0)
  assert.deepEqual(nearbyStationSites(bot, eye).map(block => block.position), [local])
  assert.deepEqual(nearbyStationSites(bot, eye, { isForbidden: p => p.equals(local.offset(0, -1, 0)) }), [])
})

test('enables real-player digging and placing while applying configured costs', () => {
  const movements = applyNavigationPolicy(fakeMovements(), { game: { dimension: 'overworld' } }, {
    allowDigging: true, allowPlacing: true, digCost: 12, placeCost: 18, liquidCost: 8,
    isForbidden: () => false
  })
  assert.equal(movements.canDig, true)
  assert.equal(movements.allow1by1towers, true)
  assert.deepEqual(movements.scafoldingBlocks, [1, 2])
  assert.equal(movements.digCost, 1)
  assert.equal(movements.placeCost, 18)
})

test('normalizes the public digging cost around the safe pathfinder baseline', () => {
  assert.equal(pathfinderDigMultiplier(12), 1)
  assert.equal(pathfinderDigMultiplier(24), 2)
  assert.equal(pathfinderDigMultiplier(1), 1 / 12)
  assert.equal(pathfinderDigMultiplier(999), 99 / 12)
  assert.equal(pathfinderDigMultiplier('invalid'), 1)
})

test('forbidden regions block walking, breaking, and placing', () => {
  const deniedPosition = { x: 10, y: 64, z: 10 }
  const movements = applyNavigationPolicy(fakeMovements(), { game: { dimension: 'overworld' } }, {
    allowDigging: true, allowPlacing: true, digCost: 12, placeCost: 18, liquidCost: 8,
    isForbidden: position => position === deniedPosition
  })
  const denied = { name: 'stone', position: deniedPosition }
  assert.equal(movements.exclusionAreasStep[0](denied), 100)
  assert.equal(movements.exclusionAreasPlace[0](denied), 100)
  assert.equal(movements.exclusionAreasBreak[0](denied), 100)
})

test('automatic navigation never breaks containers or common machine blocks', () => {
  assert.equal(isProtectedNavigationBlock({ name: 'trapped_chest' }), true)
  assert.equal(isProtectedNavigationBlock({ name: 'create_machine_controller' }), true)
  assert.equal(isProtectedNavigationBlock({ name: 'stone' }), false)
})

test('disabling placement removes all scaffolding candidates', () => {
  const movements = applyNavigationPolicy(fakeMovements(), null, {
    allowDigging: false, allowPlacing: false, digCost: 12, placeCost: 18, liquidCost: 8
  })
  assert.equal(movements.canDig, false)
  assert.equal(movements.allow1by1towers, false)
  assert.deepEqual(movements.scafoldingBlocks, [])
})

test('opens wooden and Mod doors while avoiding iron doors', () => {
  const bot = {
    game: { dimension: 'overworld' },
    registry: { blocksArray: [
      { id: 1, name: 'oak_door' }, { id: 2, name: 'iron_door' },
      { id: 3, name: 'modded_blast_door' }, { id: 4, name: 'spruce_trapdoor' }
    ] }
  }
  const movements = applyNavigationPolicy(fakeMovements(), bot, {
    allowDigging: true, allowPlacing: true, digCost: 12, placeCost: 18, liquidCost: 8
  })
  assert.equal(movements.canOpenDoors, true)
  assert.equal(movements.maxDropDown, 3)
  assert.deepEqual([...movements.openable], [1, 3, 4])
  assert.equal(isOpenableBlock({ name: 'iron_trapdoor' }), false)
})

test('penalizes tree canopies and protects server-described Mod machinery', () => {
  const position = { x: 1, y: 64, z: 2 }
  const movements = applyNavigationPolicy(fakeMovements(), null, {
    allowDigging: true, allowPlacing: true, digCost: 12, placeCost: 18, liquidCost: 8,
    blockAwareness: candidate => candidate === position
      ? { modded: true, protected: true, hazard: false } : null
  })
  assert.equal(isLeafLike({ name: 'modded_maple_leaves' }), true)
  assert.equal(movements.exclusionAreasStep[1]({ name: 'oak_leaves' }), 24)
  assert.equal(movements.exclusionAreasStep[1]({ name: 'unknown', position }), 6)
  assert.equal(movements.exclusionAreasBreak[0]({ name: 'unknown', position }), 100)
})

test('hard-protects high-confidence structures rather than treating them as expensive shortcuts', () => {
  const position = { x: 4, y: 70, z: 9 }
  const movements = applyNavigationPolicy(fakeMovements(), null, {
    allowDigging: true, allowPlacing: true, digCost: 12, structureBreakCost: 70,
    placeCost: 18, liquidCost: 8,
    blockAwareness: candidate => candidate === position
      ? { structure_confidence: 100, protected: false, hazard: false } : null
  })
  assert.equal(movements.exclusionAreasBreak[0]({ name: 'glass', position }), 100)
})

test('keeps low-confidence terrain diggable with its configured relative cost', () => {
  const position = { x: 4, y: 12, z: 9 }
  const movements = applyNavigationPolicy(fakeMovements(), null, {
    allowDigging: true, allowPlacing: true, digCost: 12, structureBreakCost: 70,
    placeCost: 18, liquidCost: 8,
    blockAwareness: candidate => candidate === position
      ? { structure_confidence: 40, protected: false, hazard: false } : null
  })
  assert.equal(movements.exclusionAreasBreak[0]({ name: 'stone', position }), 28)
})

test('a nearby-door safety guard disables all fallback digging even for an unclassified wall', () => {
  const movements = applyNavigationPolicy(fakeMovements(), null, {
    allowDigging: true, allowPlacing: true, digCost: 12, structureBreakCost: 70,
    placeCost: 18, liquidCost: 8, canBreakBlock: () => false
  })
  assert.equal(movements.exclusionAreasBreak[0]({ name: 'glass', position: { x: 3, y: 70, z: 4 } }), 100)
})

test('authoritative Mod collision overrides a locally passable unknown block', () => {
  const position = { x: 2, y: 65, z: 3 }
  const base = {
    ...fakeMovements(),
    getBlock() {
      return { name: 'unknown', position, safe: true, physical: false, replaceable: true }
    }
  }
  const movements = applyNavigationPolicy(base, null, {
    allowDigging: true, allowPlacing: true, digCost: 12, structureBreakCost: 70,
    placeCost: 18, liquidCost: 8,
    blockAwareness: () => ({ modded: true, collision: true, leaf: true })
  })
  const block = movements.getBlock(position, 0, 0, 0)
  assert.equal(block.serverAuthoritative, true)
  assert.equal(block.physical, true)
  assert.equal(block.safe, false)
  assert.equal(block.leaf, true)
})

test('the collision overlay honours the configured structure threshold', () => {
  // A fixed 80 inside the overlay disagreed with an operator-set threshold:
  // the pathfinder would still plan a cut the break guard then refused. Both
  // copies now resolve through structure-veto, so setting 90 lifts the overlay
  // veto for the same 85-confidence cell.
  const at = confidence => position => ({ position, modded: true, collision: true,
    collision_boxes: [[0, 0, 0, 1, 1, 1]], structure_confidence: confidence, protected: false })
  const withDefault = { getBlock: position => ({ name: 'unknown', position, boundingBox: 'empty', shapes: [] }) }
  installAuthoritativeWorldCollision({ world: withDefault }, at(85), { structureVetoThreshold: 80 })
  assert.equal(withDefault.getBlock({ x: 1, y: 64, z: 0 }).mineastrBreakProtected, true,
    '85 clears the default 80 veto')
  const raised = { getBlock: position => ({ name: 'unknown', position, boundingBox: 'empty', shapes: [] }) }
  installAuthoritativeWorldCollision({ world: raised }, at(85), { structureVetoThreshold: 90 })
  assert.equal(raised.getBlock({ x: 1, y: 64, z: 0 }).mineastrBreakProtected, false,
    'the same cell is cuttable once the operator raises the threshold to 90')
  assert.equal(raised.getBlock({ x: 1, y: 64, z: 0 }).structureConfidence, 85,
    'the overlay carries the score forward for the estimator')
})

test('projects authoritative Mod collision boxes into Mineflayer world physics', () => {
  const original = { name: 'unknown', position: { x: 2, y: 64, z: 3 }, boundingBox: 'empty', shapes: [] }
  const world = { getBlock: () => original }
  const bot = { world }
  assert.equal(installAuthoritativeWorldCollision(bot, () => ({
    modded: true, collision: true, collision_boxes: [[0, 0, 0, 1, 0.5, 1]]
  })), true)
  const block = world.getBlock(original.position)
  assert.notEqual(block, original)
  assert.equal(block.boundingBox, 'block')
  assert.deepEqual(block.shapes, [[0, 0, 0, 1, 0.5, 1]])
  assert.equal(block.serverAuthoritative, true)
  assert.equal(original.boundingBox, 'empty')
  assert.deepEqual(original.shapes, [])
})

test('keeps a continuous server-described Mod floor solid across repeated physics reads', () => {
  const world = {
    getBlock(position) {
      return { name: 'unknown', position, boundingBox: 'empty', shapes: [] }
    }
  }
  const known = new Map(Array.from({ length: 12 }, (_, x) => [
    `${x},63,0`, { modded: true, collision: true, collision_boxes: [[0, 0, 0, 1, 1, 1]] }
  ]))
  assert.equal(installAuthoritativeWorldCollision({ world }, position =>
    known.get(`${position.x},${position.y},${position.z}`) || null), true)
  assert.equal(installAuthoritativeWorldCollision({ world }, () => null), true)
  for (let x = 0; x < 12; x++) {
    const support = world.getBlock({ x, y: 63, z: 0 })
    assert.equal(support.boundingBox, 'block')
    assert.deepEqual(support.shapes, [[0, 0, 0, 1, 1, 1]])
  }
  assert.equal(world.getBlock({ x: 12, y: 63, z: 0 }).boundingBox, 'empty')
})

test('authoritative empty collision clears a locally solid stale Mod door', () => {
  const world = {
    getBlock(position) {
      return { name: 'unknown', position, boundingBox: 'block', shapes: [[0, 0, 0, 1, 1, 1]] }
    }
  }
  installAuthoritativeWorldCollision({ world }, () => ({ modded: true, collision: false, collision_boxes: [] }))
  const block = world.getBlock({ x: 1, y: 64, z: 0 })
  assert.equal(block.boundingBox, 'empty')
  assert.deepEqual(block.shapes, [])
})

test('a natural stone pocket is not a built structure', () => {
  // The diagnostic found this exact false positive on the server side (rounds
  // 43-48, 52-53): four stone walls and a stone roof describe a cave, not a
  // room. The local estimator must not hand that pocket the veto score.
  const bot = {
    blockAt(position) {
      const wall = position.x === 0 || position.x === 5 || position.z === -2 || position.z === 2
      const floor = position.y === 63
      const roof = position.y === 68
      return { name: wall || floor || roof ? 'stone' : 'air', boundingBox: wall || floor || roof ? 'block' : 'empty' }
    }
  }
  assert.ok(estimateLocalStructureConfidence(bot, { x: 0, y: 64, z: 0 })
    < DEFAULT_STRUCTURE_VETO_THRESHOLD, 'natural rock is never an absolute veto')
})

test('a worked-material pocket is recognised as a built structure', () => {
  const bot = {
    blockAt(position) {
      const wall = position.x === 0 || position.x === 5 || position.z === -2 || position.z === 2
      const floor = position.y === 63
      const roof = position.y === 68
      const built = wall || roof
      const name = built ? 'oak_planks' : floor ? 'stone' : 'air'
      return { name, boundingBox: built || floor ? 'block' : 'empty' }
    }
  }
  assert.ok(estimateLocalStructureConfidence(bot, { x: 0, y: 64, z: 0 })
    >= DEFAULT_STRUCTURE_VETO_THRESHOLD, 'a planked room is still protected from the cutter')
})

// ---------------------------------------------------------------------------
// Sprint policy
//
// The physics baseline these tests defend: prismarine-physics on a flat stone
// floor measures 4.32 blocks/s walking and 5.61 blocks/s sprinting over 10 s
// (`SPRINT_BLOCKS_PER_SECOND` / `WALK_BLOCKS_PER_SECOND`). Sprinting is only
// worth having if it cannot also carry the Bot off a ledge, into water or into
// a goal it then overshoots.
// ---------------------------------------------------------------------------

function flatWorld(height = 64) {
  return (position) => ({
    name: position.y < height ? 'stone' : 'air',
    boundingBox: position.y < height ? 'block' : 'empty'
  })
}

function sprintBot(overrides = {}, world = flatWorld()) {
  const controls = { sprint: false }
  return Object.assign({
    entity: {
      position: { x: 0.5, y: 64, z: 0.5 }, onGround: true,
      isInWater: false, isInLava: false, isInWeb: false, isCollidedHorizontally: false
    },
    food: 20,
    entities: {},
    controlState: controls,
    blockAt: (position) => world(position),
    setControlState(name, value) { controls[name] = value }
  }, overrides)
}

function straightCells(length = 4, y = 64) {
  return Array.from({ length }, (_, index) => ({ x: index + 1, y, z: 0 }))
}

test('sprints on a long flat open path', () => {
  const bot = sprintBot()
  const verdict = sprintVerdict(bot, { cells: straightCells(4), goalDistance: 24 })
  assert.equal(verdict.sprint, true, `expected a sprint grant, got ${verdict.reason}`)
  const state = {}
  const applied = applySprint(bot, verdict, state)
  assert.equal(applied.changed, true)
  assert.equal(bot.controlState.sprint, true)
})

test('releases sprint within the goal clearance instead of sliding past the target', () => {
  const bot = sprintBot()
  const state = { sprinting: true }
  const verdict = sprintVerdict(bot, { cells: straightCells(4), goalDistance: 1.5 })
  assert.equal(verdict.sprint, false)
  assert.equal(verdict.reason, 'near_goal')
  assert.equal(applySprint(bot, verdict, state).changed, true)
  assert.equal(bot.controlState.sprint, false)
})

test('refuses to sprint on a one-block ledge', () => {
  // A 1-wide strip: every lateral cell is open with nothing under it for
  // several blocks, i.e. a real fall rather than a wall.
  const strip = (position) => position.z === 0
    ? flatWorld()(position)
    : { name: 'air', boundingBox: 'empty' }
  const bot = sprintBot({}, strip)
  const verdict = sprintVerdict(bot, { cells: straightCells(4), goalDistance: 20 })
  assert.equal(verdict.sprint, false)
  assert.equal(verdict.reason, 'ledge_adjacent')
})

test('a wall or tree beside the path is not a reason to stop sprinting', () => {
  // Same corridor, but the side cells are solid: a cutting, a hedge or a
  // forest. The Bot cannot leave the path, so this is not a fall risk - the
  // earlier "every side cell must be walkable" rule disabled sprint on every
  // forest path and therefore never granted it in a live round.
  const walled = (position) => position.z === 0
    ? flatWorld()(position)
    : { name: 'oak_log', boundingBox: 'block' }
  const bot = sprintBot({}, walled)
  const verdict = sprintVerdict(bot, { cells: straightCells(4), goalDistance: 20 })
  assert.equal(verdict.sprint, true, `expected a grant, got ${verdict.reason}`)
})

test('refuses to sprint beside water or lava', () => {
  const waterEdge = (position) => {
    if (position.z === 1 && position.y <= 64) return { name: 'water', boundingBox: 'empty' }
    return flatWorld()(position)
  }
  const bot = sprintBot({}, waterEdge)
  const verdict = sprintVerdict(bot, { cells: straightCells(4), goalDistance: 20 })
  assert.equal(verdict.sprint, false)
  assert.equal(verdict.reason, 'hazard_adjacent')

  // Lava directly on the path's own column, with both sides walkable, so the
  // refusal cannot be explained away as the ledge rule.
  const lavaFloor = (position) => {
    if (position.y === 63 && position.z === 0 && position.x === 2) return { name: 'lava', boundingBox: 'empty' }
    return flatWorld()(position)
  }
  const lavaBot = sprintBot({}, lavaFloor)
  const lavaVerdict = sprintVerdict(lavaBot, { cells: straightCells(4), goalDistance: 20 })
  assert.equal(lavaVerdict.sprint, false)
  assert.ok(['hazard_on_path', 'obstructed'].includes(lavaVerdict.reason), lavaVerdict.reason)
})

test('refuses to sprint with a low cave ceiling', () => {
  // A two-block-high tunnel: floor at 63, body at 64-65, ceiling at 66.
  const cave = (position) => {
    if (position.y <= 63) return { name: 'stone', boundingBox: 'block' }
    if (position.y <= 65) return { name: 'air', boundingBox: 'empty' }
    return { name: 'stone', boundingBox: 'block' }
  }
  const bot = sprintBot({}, cave)
  const verdict = sprintVerdict(bot, { cells: straightCells(4), goalDistance: 20 })
  assert.equal(verdict.sprint, false)
  assert.equal(verdict.reason, 'low_ceiling')
})

test('refuses to sprint on a step or a drop inside the lookahead', () => {
  const bot = sprintBot()
  const stepped = sprintVerdict(bot, {
    cells: [{ x: 1, y: 64, z: 0 }, { x: 2, y: 65, z: 0 }, { x: 3, y: 65, z: 0 }],
    goalDistance: 20
  })
  assert.equal(stepped.sprint, false)
  assert.equal(stepped.reason, 'uneven_path')

  const lowered = sprintVerdict(bot, {
    cells: [{ x: 1, y: 64, z: 0 }, { x: 2, y: 63, z: 0 }, { x: 3, y: 63, z: 0 }],
    goalDistance: 20
  })
  assert.equal(lowered.sprint, false)
  assert.equal(lowered.reason, 'uneven_path')
})

test('refuses to sprint when hunger is at or below the vanilla threshold', () => {
  for (const food of [0, 6]) {
    const bot = sprintBot({ food })
    const verdict = sprintVerdict(bot, { cells: straightCells(4), goalDistance: 20 })
    assert.equal(verdict.sprint, false, `food=${food} must not sprint`)
    assert.equal(verdict.reason, 'low_food')
  }
  const fed = sprintBot({ food: 7 })
  assert.equal(sprintVerdict(fed, { cells: straightCells(4), goalDistance: 20 }).sprint, true)
})

test('refuses to sprint while in water, in the air, or against a wall', () => {
  const cases = [
    [{ entity: { ...sprintBot().entity, onGround: false } }, 'airborne'],
    [{ entity: { ...sprintBot().entity, isInWater: true } }, 'in_water'],
    [{ entity: { ...sprintBot().entity, isCollidedHorizontally: true } }, 'collided']
  ]
  for (const [overrides, reason] of cases) {
    const bot = sprintBot(overrides)
    const verdict = sprintVerdict(bot, { cells: straightCells(4), goalDistance: 20 })
    assert.equal(verdict.sprint, false)
    assert.equal(verdict.reason, reason)
  }
})

test('refuses to sprint toward an entity standing on the path', () => {
  const bot = sprintBot({
    entities: { 7: { id: 7, type: 'player', position: { x: 2.5, y: 64, z: 0.5 } } }
  })
  const verdict = sprintVerdict(bot, { cells: straightCells(4), goalDistance: 20 })
  assert.equal(verdict.sprint, false)
  assert.equal(verdict.reason, 'entity_in_way')
})

test('sprint can be disabled outright and never touches the control state', () => {
  const bot = sprintBot()
  const verdict = sprintVerdict(bot, { cells: straightCells(4), goalDistance: 20, enabled: false })
  assert.equal(verdict.sprint, false)
  assert.equal(verdict.reason, 'disabled')
  assert.equal(bot.controlState.sprint, false)
})

test('an exploration leg is doubled into the 20-30 block band', () => {
  // Measured baseline: median 7.7 blocks, max 14.5, none above 16.
  assert.equal(exploreExtensionDistance(5), 15)
  assert.equal(exploreExtensionDistance(8), 12)
  assert.equal(exploreExtensionDistance(12), 12)
  // Already long enough, and a long leg is never shortened.
  assert.equal(exploreExtensionDistance(20), 0)
  assert.equal(exploreExtensionDistance(32), 0)
  // Policy is a work budget: disabling it restores the old leg length.
  assert.equal(exploreExtensionDistance(5, { exploreLegPolicy: { enabled: false } }), 0)
})

test('the timeout floor is derived from the leg, not a flat literal', () => {
  // 3 s cannot walk 12 blocks; the old explore call asked for exactly that.
  assert.ok(plausibleTravelMilliseconds(12) > 3_000)
  assert.ok(plausibleTravelMilliseconds(24) > plausibleTravelMilliseconds(12))
  // Walking is slower than sprinting, so the same leg needs a bigger budget
  // when sprint is unavailable.
  assert.ok(plausibleTravelMilliseconds(24, { sprint: false })
    > plausibleTravelMilliseconds(24, { sprint: true }))
})

// ---------------------------------------------------------------------------
// Offline speed comparison: sprint on vs sprint off
//
// This is the number the progress journal quotes. It uses prismarine-physics
// (the same engine mineflayer drives the Bot with) on a flat stone floor, so
// the comparison is a simulation, not a guess. `blockAt` is callable from the
// governor as well, which is why the world object doubles as a bot.
// ---------------------------------------------------------------------------

test('sprinting measurably shortens a 24-block walk in the physics simulation', () => {
  const { Physics, PlayerState } = require('prismarine-physics')
  const { Vec3 } = require('vec3')
  const mcData = require('minecraft-data')('1.21.1')
  const Block = require('prismarine-block')('1.21.1')

  const world = {
    getBlock: (pos) => {
      const block = new Block(pos.y < 63 ? mcData.blocksByName.stone.id : mcData.blocksByName.air.id, 0, 0)
      block.position = pos
      return block
    }
  }
  const physics = Physics(mcData, world)

  function distanceAfter(sprint, ticks) {
    const player = {
      entity: {
        position: new Vec3(0.5, 64, 0.5), velocity: new Vec3(0, 0, 0), onGround: false,
        isInWater: false, isInLava: false, isInWeb: false, elytraFlying: false,
        isCollidedHorizontally: false, isCollidedVertically: false, yaw: 0, pitch: 0, effects: {}
      },
      inventory: { slots: [] }, jumpTicks: 0, jumpQueued: false, fireworkRocketDuration: 0,
      version: '1.21.1'
    }
    const controls = { forward: true, back: false, left: false, right: false, jump: false, sprint, sneak: false }
    const state = new PlayerState(player, controls)
    // Settle onto the floor first so neither run pays for the initial fall.
    for (let tick = 0; tick < 40; tick++) physics.simulatePlayer(state, world).apply(player)
    const start = player.entity.position.clone()
    for (let tick = 0; tick < ticks; tick++) physics.simulatePlayer(state, world).apply(player)
    return Math.hypot(player.entity.position.x - start.x, player.entity.position.z - start.z)
  }

  const ticks = 200 // 10 s at the vanilla 20 tps
  const walk = distanceAfter(false, ticks) / (ticks / 20)
  const sprint = distanceAfter(true, ticks) / (ticks / 20)
  assert.ok(Math.abs(walk - WALK_BLOCKS_PER_SECOND) < 0.1, `walk speed ${walk}`)
  assert.ok(Math.abs(sprint - SPRINT_BLOCKS_PER_SECOND) < 0.1, `sprint speed ${sprint}`)
  assert.ok(sprint / walk >= 1.25, `sprint must be at least 25% faster, got ${sprint / walk}`)
  // 24 blocks is the default survey leg: it is the distance the governor's
  // grant is worth, at roughly this many seconds saved.
  const savedSeconds = 24 / walk - 24 / sprint
  assert.ok(savedSeconds > 1, `a 24-block leg must save > 1 s, saved ${savedSeconds}`)
})
