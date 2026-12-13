'use strict'

const assert = require('node:assert/strict')
const { EventEmitter } = require('node:events')
const test = require('node:test')
const { Vec3 } = require('vec3')
const minecraftData = require('minecraft-data')('1.21.1')
const Block = require('prismarine-block')(minecraftData)
const { goals, Movements, pathfinder } = require('mineflayer-pathfinder')
const { applyNavigationPolicy, installClimbPhysics, installDryTerrainLandings, terrainLiquid, withDryPickupMovement } = require('../navigation-policy')
const { Physics, PlayerState } = require('prismarine-physics')
const { executeWorkAction } = require('../work-actions')
const { rememberPickupSource, tryPickupStep } = require('../pickup-approach')
const { installExplorationParkour, straightSprintRun } = require('../exploration-movement')

function stateId(properties) {
  const definition = minecraftData.blocksByName.oak_door
  for (let id = definition.minStateId; id <= definition.maxStateId; id++) {
    const block = Block.fromStateId(id, 0)
    const actual = block.getProperties()
    if (Object.entries(properties).every(([name, value]) => actual[name] === value)) return id
  }
  throw new Error(`oak door state not found: ${JSON.stringify(properties)}`)
}

function blockAtState(id, position) {
  const block = Block.fromStateId(id, 0)
  block.position = { x: position.x, y: position.y, z: position.z }
  return block
}

function doorBot(open = false, diagonal = false) {
  const air = minecraftData.blocksByName.air.defaultState
  const stone = minecraftData.blocksByName.stone.defaultState
  const lower = stateId({ half: 'lower', open, powered: false, facing: 'east', hinge: 'left' })
  const upper = stateId({ half: 'upper', open, powered: false, facing: 'east', hinge: 'left' })
  const doorX = 1
  const doorZ = diagonal ? 1 : 0
  return {
    registry: minecraftData,
    inventory: { items: () => [] },
    entities: {},
    entity: { effects: {} },
    pathfinder: { bestHarvestTool: () => null },
    blockAt(position) {
      if (position.x === doorX && position.z === doorZ && position.y === 64) return blockAtState(lower, position)
      if (position.x === doorX && position.z === doorZ && position.y === 65) return blockAtState(upper, position)
      if (position.y === 63) return blockAtState(stone, position)
      return blockAtState(air, position)
    }
  }
}

function movements(bot) {
  return applyNavigationPolicy(new Movements(bot), bot, {
    allowDigging: true,
    allowPlacing: true,
    digCost: 12,
    structureBreakCost: 70,
    placeCost: 18,
    liquidCost: 8
  })
}

test('pathfinder offers reversible bounded vertical edges for vines, ladders and server-tagged blocks', () => {
  for (const name of ['vine', 'ladder', 'cave_vines', 'weeping_vines_plant', 'twisting_vines', 'air']) {
    const bot = doorBot()
    bot.health = 20
    bot.oxygenLevel = 20
    let broken = false
    let top = 66
    bot.blockAt = p => {
      const rung = p.x === 0 && p.z === 0 && p.y >= 64 && p.y <= top
      const platform = p.x === 1 && p.z === 0 && p.y < top
      const block = p.y <= 63 || platform ? 'stone' : rung && !(broken && p.y === 65) ? name : 'air'
      return blockAtState(minecraftData.blocksByName[block].defaultState, p)
    }
    const moves = applyNavigationPolicy(new Movements(bot), bot, {
      blockAwareness: p => ['air', 'cave_vines'].includes(name) && p.x === 0 && p.z === 0 && p.y >= 64 && p.y <= top
        && !(broken && p.y === 65) ? { climbable: true, collision: false } : null
    })
    const objects = (y, up) => {
      const neighbors = []
      moves[up ? 'getMoveUp' : 'getMoveDown']({ x: 0, y, z: 0, remainingBlocks: 0 }, neighbors)
      return neighbors.map(edge => [edge.y, edge.routeMode])
    }
    assert.deepEqual(objects(64, true), [[65, 'climb']], `${name} up`)
    assert.deepEqual(objects(66, false), [[65, 'climb']], `${name} down`)
    broken = true
    assert.deepEqual(objects(64, true), [], `${name} broken column`)
    broken = false
    top = 71
    assert.deepEqual(objects(64, true), [], `${name} exceeds height cap`)
    top = 66
    bot.oxygenLevel = 10
    assert.deepEqual(objects(64, true), [], `${name} low oxygen`)
  }
})

test('Prismarine physics can actually ascend the supported custom rung column', () => {
  const bot = doorBot()
  const world = { getBlock: p => bot.blockAt(p.floored()) }
  bot.version = '1.21.1'
  bot.health = 20
  bot.oxygenLevel = 20
  bot.inventory.slots = []
  Object.assign(bot.entity, { position: new Vec3(.5, 64.2, .5), velocity: new Vec3(0, 0, 0), onGround: false, yaw: 0, pitch: 0 })
  let broken = false
  bot.blockAt = p => blockAtState(minecraftData.blocksByName[p.y < 64 || (p.x === 1 && p.z === 0 && p.y < 67)
    ? 'stone' : 'air'].defaultState, p)
  const awarenessAt = p => p.x === 0 && p.z === 0 && p.y >= 64 && p.y <= 67 && !(broken && p.y === 65)
    ? { name: 'example:climbing_vine', climbable: true, collision: false } : null
  bot.physics = Physics(minecraftData, world)
  bot.jumpTicks = 0
  const control = { jump: true, forward: false, back: false, left: false, right: false, sprint: false, sneak: false }
  const step = () => bot.physics.simulatePlayer(new PlayerState(bot, control), world).apply(bot)
  step()
  assert.ok(bot.entity.velocity.y < 0, 'untagged air does not climb')
  assert.equal(installClimbPhysics(bot, { awarenessAt }), true)
  for (let i = 0; i < 35 && bot.entity.position.y < 67; i++) step()
  assert.ok(bot.entity.position.y >= 67, `climbed all rungs, y=${bot.entity.position.y}`)
  assert.equal(world.getBlock(new Vec3(0, 65, 0)).name, 'air', 'the world was not rewritten')
  broken = true
  bot.entity.position = new Vec3(.5, 64.2, .5)
  bot.entity.velocity = new Vec3(0, 0, 0)
  bot.entity.onGround = false
  step()
  assert.ok(bot.entity.velocity.y < 0, 'a broken column does not keep the simulator climbing')
})

test('survey parkour adds only a shallow dry one-block crossing', () => {
  const bot = doorBot()
  bot.game = { minY: -64 }
  bot.health = 20
  bot.food = 20
  let holeFloor = 60
  let wet = false
  bot.blockAt = p => {
    const gap = p.x === 1 && p.z === 0
    const name = gap && wet && p.y === 62 ? 'water' : p.y <= (gap ? holeFloor : 63) ? 'stone' : 'air'
    return blockAtState(minecraftData.blocksByName[name].defaultState, p)
  }
  const moves = movements(bot)
  const before = moves.getMoveParkourForward
  const restore = installExplorationParkour(bot, moves)
  const candidates = () => {
    const result = []
    moves.getMoveParkourForward({ x: 0, y: 64, z: 0, remainingBlocks: 0 }, { x: 1, z: 0 }, result)
    return result.map(move => [move.x, move.y, move.z, move.parkour])
  }
  assert.deepEqual(candidates(), [[2, 64, 0, true]])
  wet = true
  assert.deepEqual(candidates(), [])
  wet = false
  holeFloor = 59
  assert.deepEqual(candidates(), [])
  holeFloor = 60
  bot.health = 13
  assert.deepEqual(candidates(), [])
  restore()
  assert.equal(moves.allowParkour, false)
  assert.equal(moves.getMoveParkourForward, before)
})

test('survey sprint-jump accepts a dry diagonal runway but checks its swept corners', () => {
  const bot = doorBot()
  bot.health = 20
  bot.food = 20
  bot.entity = { position: new Vec3(.5, 64, .5), onGround: true }
  let corner = 'air'
  bot.blockAt = p => {
    const name = p.y === 63 ? 'stone' : p.x === 1 && p.z === 0 && p.y === 65 ? corner : 'air'
    return blockAtState(minecraftData.blocksByName[name].defaultState, p)
  }
  const diagonal = Array.from({ length: 5 }, (_, i) => ({ x: i + 1, y: 64, z: i + 1 }))
  assert.equal(straightSprintRun(bot, diagonal).length, 5)
  corner = 'stone'
  assert.deepEqual(straightSprintRun(bot, diagonal), [])
  corner = 'air'
  assert.deepEqual(straightSprintRun(bot, diagonal, p => p.x === 1 && p.z === 0), [])
  diagonal[3].action = true
  assert.deepEqual(straightSprintRun(bot, diagonal), [])
})

test('ordinary drops can descend a series of steps but cannot jump down a tall cliff', () => {
  const bot = doorBot()
  bot.game = { minY: -64 }
  const floorHeight = [63, 61, 59, 53]
  bot.blockAt = position => {
    const id = position.y <= floorHeight[position.x]
      ? minecraftData.blocksByName.stone.defaultState : minecraftData.blocksByName.air.defaultState
    return blockAtState(id, position)
  }
  const configured = movements(bot)
  let node = { x: 0, y: 64, z: 0, remainingBlocks: 0 }
  const east = { x: 1, z: 0 }
  for (const nextY of [62, 60]) {
    const neighbors = []
    configured.getMoveDropDown(node, east, neighbors)
    assert.deepEqual(neighbors.map(move => move.y), [nextY])
    node = neighbors[0]
  }
  const cliff = []
  configured.getMoveDropDown(node, east, cliff)
  assert.deepEqual(cliff, [])
})

test('survival pickup refuses wet landings and restores movement after failure', async () => {
  const from = { x: -6, y: 63, z: -19, remainingBlocks: 0 }
  const matches = move => move.x === -5 && move.y === 62 && move.z === -20
  let wet = true
  const bot = doorBot()
  bot.game = { minY: -64 }
  bot.blockAt = point => {
    const lower = point.x === -5 && point.z === -20
    const name = lower && wet && point.y === 62 ? 'water'
      : point.y <= (lower ? 61 : 62) ? 'stone' : 'air'
    return blockAtState(minecraftData.blocksByName[name].defaultState, point)
  }
  const moves = movements(bot)
  const getNeighbors = moves.getNeighbors
  assert.ok(moves.getNeighbors(from).some(matches))
  await assert.rejects(withDryPickupMovement(moves, async () => {
    assert.equal(moves.allowParkour, false)
    assert.equal(moves.canDig, false)
    assert.ok(!moves.getNeighbors(from).some(matches))
    wet = false
    assert.ok(moves.getNeighbors(from).some(matches))
    throw new Error('pickup interrupted')
  }), /pickup interrupted/)
  assert.equal(moves.getNeighbors, getNeighbors)
  assert.equal(moves.canDig, true)
})

test('survey cannot take the diagonal descent into water from round 126', () => {
  const from = { x: 113, y: 63, z: -605, remainingBlocks: 0 }
  const isLanding = move => move.x === 114 && move.y === 62 && move.z === -604
  let wet = true
  const bot = doorBot()
  bot.game = { minY: -64 }
  bot.blockAt = point => {
    const landingColumn = point.x === 114 && point.z === -604
    const name = landingColumn && wet && point.y === 62 ? 'water'
      : point.y <= (landingColumn ? 61 : 62) ? 'stone' : 'air'
    return blockAtState(minecraftData.blocksByName[name].defaultState, point)
  }
  const moves = movements(bot)
  moves.canDig = false
  moves.liquidCost = 100
  moves.exclusionAreasStep = [block => terrainLiquid(block) ? 100 : 0]
  assert.ok(moves.getNeighbors(from).some(isLanding), 'cost alone misses the actual wet landing')
  const original = moves.getNeighbors
  const restore = installDryTerrainLandings(moves)
  const neighbors = moves.getNeighbors(from)
  assert.ok(neighbors.length > 0, 'ordinary dry neighbors are still usable')
  assert.ok(!neighbors.some(isLanding))
  wet = false
  assert.ok(moves.getNeighbors(from).some(isLanding), 'equivalent dry step remains allowed')
  restore()
  assert.equal(moves.getNeighbors, original)
})

test('survey treats submerged plants without a waterlogged property as wet landings', () => {
  const from = { x: 157, y: 63, z: 56, remainingBlocks: 0 }
  const landing = move => move.x === 157 && move.y === 62 && move.z === 55
  const dry = move => move.x === 158 && move.y === 63 && move.z === 56
  const bot = doorBot()
  bot.game = { minY: -64 }
  let plant = 'seagrass'
  bot.blockAt = point => {
    const lower = point.x === 157 && point.z === 55
    const name = lower && point.y === 62 ? plant : point.y <= (lower ? 61 : 62) ? 'stone' : 'air'
    return blockAtState(minecraftData.blocksByName[name].defaultState, point)
  }
  const moves = movements(bot)
  moves.canDig = false
  assert.equal(bot.blockAt(new Vec3(157, 62, 55)).getProperties().waterlogged, undefined)
  assert.ok(moves.getNeighbors(from).some(landing))
  const restore = installDryTerrainLandings(moves)
  try {
    for (const name of ['seagrass', 'tall_seagrass', 'kelp', 'kelp_plant']) {
      plant = name
      assert.ok(terrainLiquid(bot.blockAt(new Vec3(157, 62, 55))), name)
      assert.ok(!moves.getNeighbors(from).some(landing), name)
    }
    assert.ok(moves.getNeighbors(from).some(dry))
    plant = 'air'
    assert.ok(moves.getNeighbors(from).some(landing))
  } finally { restore() }
})

test('a dry diagonal cannot clip the flooded inside corner from round 175', () => {
  const from = { x: -215, y: 63, z: 42, remainingBlocks: 0 }
  const diagonal = move => move.x === -216 && move.y === 63 && move.z === 43
  const dryTurn = move => move.x === -216 && move.y === 63 && move.z === 42
  let wet = true
  const bot = doorBot()
  bot.game = { minY: -64 }
  bot.blockAt = point => {
    const shoreCorner = point.x === -215 && point.z === 43
    const name = shoreCorner && wet && point.y === 62 ? 'water' : point.y < 63 ? 'sandstone' : 'air'
    return blockAtState(minecraftData.blocksByName[name].defaultState, point)
  }
  const moves = movements(bot)
  moves.canDig = false
  assert.ok(moves.getNeighbors(from).some(diagonal), 'both endpoints can be stood on')
  const restore = installDryTerrainLandings(moves)
  try {
    assert.ok(!moves.getNeighbors(from).some(diagonal), 'the swept corner is wet')
    assert.ok(moves.getNeighbors(from).some(dryTurn), 'the dry cardinal approach remains available')
    wet = false
    assert.ok(moves.getNeighbors(from).some(diagonal), 'the same diagonal is valid on dry terrain')
  } finally { restore() }
})

test('round 127 pickup makes one reversible step and only trusts backpack growth', async () => {
  const dimension = 'minecraft:overworld'
  const bot = doorBot()
  bot.game = { minY: -64 }
  bot.entity.onGround = true
  const stance = new Vec3(104.4934, 61, -579.4217)
  const source = new Vec3(104, 60, -579)
  const dig = { operation: 'dig_block', block: 'stone', position: source }
  let lowerFloor = 'stone'
  bot.blockAt = p => {
    const inSource = p.x === source.x && p.z === source.z
    const name = inSource && p.y === 59 ? lowerFloor
      : p.y <= (inSource ? 58 : 60) ? 'stone' : 'air'
    return blockAtState(minecraftData.blocksByName[name].defaultState, p)
  }
  bot.entity.position = stance
  const moves = bot.pathfinder.movements = movements(bot)
  const original = moves.getNeighbors
  const visited = []
  let count = 0
  const options = {
    isForbidden: () => false, assertActive: () => {},
    wait: async () => { count += 1 },
    step: async p => { visited.push(p); bot.entity.position = p.offset(.5, 0, .5) }
  }
  rememberPickupSource(bot, 'run', dimension, dig)
  assert.equal(await tryPickupStep(bot, 'cobblestone', dimension, 'other-run', options), false)
  lowerFloor = 'water'
  assert.equal(await tryPickupStep(bot, 'cobblestone', dimension, 'run', options), false)
  lowerFloor = 'stone'
  const result = await executeWorkAction(bot, 'collect_items', { item_id: 'minecraft:cobblestone', timeout_seconds: 8 }, {
    survival: true, inventoryDegraded: true,
    serverAuthority: async () => ({ dimension, count, drops: [] }),
    recoverPickup: (item, dim) => tryPickupStep(bot, item, dim, 'run', options),
    navigate: async () => { assert.fail('generic navigation is not needed') }
  })
  assert.deepEqual(visited, [source, stance.floored()])
  assert.equal(result.inventory_confirmed, 1)
  assert.equal(moves.getNeighbors, original)
  assert.equal(await tryPickupStep(bot, 'cobblestone', dimension, 'run', options), false)
})

test('closed two-block doors are used without breaking or consuming scaffolding', () => {
  const bot = doorBot(false)
  const output = []
  movements(bot).getMoveForward({ x: 0, y: 64, z: 0, remainingBlocks: 10 }, { x: 1, z: 0 }, output)
  assert.equal(output.length, 1)
  assert.deepEqual(output[0].toBreak, [])
  assert.equal(output[0].toPlace.length, 0)
  assert.equal(output[0].toUse.length, 1)
  assert.equal(output[0].remainingBlocks, 10)
})

test('open doors are traversed without toggling them closed', () => {
  const bot = doorBot(true)
  const output = []
  movements(bot).getMoveForward({ x: 0, y: 64, z: 0, remainingBlocks: 0 }, { x: 1, z: 0 }, output)
  assert.equal(output.length, 1)
  assert.deepEqual(output[0].toBreak, [])
  assert.deepEqual(output[0].toUse, [])
})

test('diagonal movement never breaks a closed door', () => {
  const bot = doorBot(false, true)
  const output = []
  movements(bot).getMoveDiagonal({ x: 0, y: 64, z: 0, remainingBlocks: 10 }, { x: 1, z: 1 }, output)
  assert.equal(output.length, 0)
})

test('the real executor activates a door only once while awaiting confirmation', async () => {
  let open = false
  let activations = 0
  const controls = { forward: false, back: false, left: false, right: false, jump: false, sprint: false, sneak: false }
  const bot = Object.assign(new EventEmitter(), {
    version: '1.21.1',
    registry: minecraftData,
    game: { minY: -64 },
    entity: { position: new Vec3(0.5, 64, 0.5), velocity: new Vec3(0, 0, 0), onGround: true,
      effects: {}, attributes: {}, yaw: 0, pitch: 0, height: 1.8, width: 0.6 },
    inventory: { items: () => [], slots: [] },
    entities: {},
    controlState: controls,
    physics: { simulatePlayer() {} },
    blockAt(position) {
      let id = minecraftData.blocksByName.air.defaultState
      if (position.x === 1 && position.z === 0 && position.y === 64) {
        id = stateId({ half: 'lower', open, powered: false, facing: 'east', hinge: 'left' })
      } else if (position.x === 1 && position.z === 0 && position.y === 65) {
        id = stateId({ half: 'upper', open, powered: false, facing: 'east', hinge: 'left' })
      } else if (position.x === 1 && Math.abs(position.z) <= 5 && (position.y === 64 || position.y === 65)) {
        id = minecraftData.blocksByName.bedrock.defaultState
      } else if (position.y === 63) id = minecraftData.blocksByName.stone.defaultState
      return blockAtState(id, position)
    },
    setControlState(name, value) { controls[name] = value },
    clearControlStates() { for (const name of Object.keys(controls)) controls[name] = false },
    look() { return Promise.resolve() },
    activateBlock() { activations += 1; open = true; return Promise.resolve() },
    dig() { return Promise.resolve() },
    equip() { return Promise.resolve() }
  })
  pathfinder(bot)
  const configured = movements(bot)
  configured.allowSprinting = false
  bot.pathfinder.setMovements(configured)
  bot.pathfinder.setGoal(new goals.GoalBlock(2, 64, 0))
  for (let tick = 0; tick < 10; tick++) {
    bot.emit('physicsTick')
    await new Promise(resolve => setTimeout(resolve, 40))
  }
  assert.equal(activations, 1)
  assert.equal(bot.pathfinder.isInteracting(), true)
  await new Promise(resolve => setTimeout(resolve, 800))
  assert.equal(activations, 1)
  assert.equal(bot.pathfinder.isInteracting(), false)
})

test('the real executor refuses a stale plan that attempts to dig a protected structure', async () => {
  let digs = 0
  let protectedEvents = 0
  const controls = { forward: false, back: false, left: false, right: false, jump: false, sprint: false, sneak: false }
  const bot = Object.assign(new EventEmitter(), {
    version: '1.21.1',
    registry: minecraftData,
    game: { minY: -64 },
    entity: { position: new Vec3(0.5, 64, 0.5), velocity: new Vec3(0, 0, 0), onGround: true,
      effects: {}, attributes: {}, yaw: 0, pitch: 0, height: 1.8, width: 0.6 },
    inventory: { items: () => [], slots: [] },
    entities: {}, controlState: controls,
    physics: { simulatePlayer() {} },
    blockAt(position) {
      const obstructing = position.x === 1 && position.y === 64 && position.z === 0
      const wall = position.x === 1 && Math.abs(position.z) <= 5
        && (position.y === 64 || (position.y === 65 && position.z !== 0))
      const id = obstructing || position.y === 63
        ? minecraftData.blocksByName.stone.defaultState
        : wall ? minecraftData.blocksByName.bedrock.defaultState : minecraftData.blocksByName.air.defaultState
      const block = blockAtState(id, position)
      block.position = new Vec3(position.x, position.y, position.z)
      return block
    },
    setControlState(name, value) { controls[name] = value },
    clearControlStates() { for (const name of Object.keys(controls)) controls[name] = false },
    look() { return Promise.resolve() },
    dig() { digs += 1; return Promise.resolve() },
    equip() { return Promise.resolve() }
  })
  bot.mineastrCanDigBlock = () => false
  bot.on('path_dig_protected', () => { protectedEvents += 1 })
  pathfinder(bot)
  const configured = new Movements(bot)
  configured.allowSprinting = false
  bot.pathfinder.setMovements(configured)
  bot.pathfinder.setGoal(new goals.GoalBlock(1, 64, 0))
  for (let tick = 0; tick < 8; tick++) {
    bot.emit('physicsTick')
    await new Promise(resolve => setTimeout(resolve, 30))
  }
  assert.equal(digs, 0)
  assert.ok(protectedEvents >= 1)
})
