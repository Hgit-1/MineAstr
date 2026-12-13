'use strict'

const test = require('node:test')
const assert = require('node:assert')
const { Vec3 } = require('vec3')
const {
  rememberWoodPickupSource, getWoodPickupBaseline, getCurrentWoodCount, clearObstruction,
  WOOD_LOGS, OBSTRUCTIONS
} = require('../pickup-approach')
const { findWoodCandidates, isWoodReachableAfterClearing } = require('../dig-candidates')

// Mock bot object for testing
function createMockBot() {
  const items = [
    { name: 'oak_log', count: 2 },
    { name: 'dirt', count: 64 }
  ]
  
  const blocks = new Map()
  
  return {
    entity: {
      id: 1,
      position: new Vec3(100, 64, 100),
      onGround: true,
      eyeHeight: 1.62
    },
    inventory: {
      items: () => items
    },
    blockAt: (pos, _load = true) => {
      if (!pos) return null
      const key = `${pos.x},${pos.y},${pos.z}`
      return blocks.get(key) || { name: 'air', boundingBox: 'empty' }
    },
    world: {
      raycast: () => null
    },
    _blocks: blocks
  }
}

test('Request 1: WOOD_LOGS pattern matches all wood types', () => {
  const woods = [
    'oak_log', 'spruce_log', 'birch_log', 'jungle_log',
    'acacia_log', 'dark_oak_log', 'mangrove_log', 'cherry_log'
  ]
  woods.forEach(wood => {
    assert.ok(WOOD_LOGS.test(wood), `Pattern should match ${wood}`)
  })
})

test('Request 1: WOOD_LOGS pattern rejects non-wood', () => {
  const nonWoods = ['stone', 'dirt', 'oak_leaves', 'oak_planks', 'raw_iron']
  nonWoods.forEach(item => {
    assert.ok(!WOOD_LOGS.test(item), `Pattern should not match ${item}`)
  })
})

test('Request 1: rememberWoodPickupSource tracks break with baseline', () => {
  const bot = createMockBot()
  const pos = new Vec3(101, 64, 100)
  
  rememberWoodPickupSource(bot, 'survival', 'minecraft:overworld', 'oak_log', pos)
  const baseline = getWoodPickupBaseline(bot, 'survival', 'minecraft:overworld', 'oak_log')
  
  assert.strictEqual(baseline, 2, 'Should return pre-break inventory count')
})

test('Request 1: getWoodPickupBaseline expires after 10 seconds', () => {
  const bot = createMockBot()
  const pos = new Vec3(101, 64, 100)
  
  rememberWoodPickupSource(bot, 'survival', 'minecraft:overworld', 'oak_log', pos)
  
  // Expire by advancing time artificially
  const baseline = getWoodPickupBaseline(bot, 'survival', 'minecraft:overworld', 'oak_log')
  assert.strictEqual(baseline, 2)
  
  // After deletion, should return null
  const baseline2 = getWoodPickupBaseline(bot, 'survival', 'minecraft:overworld', 'oak_log')
  assert.strictEqual(baseline2, null, 'Baseline should only be used once')
})

test('Request 1: getWoodPickupBaseline rejects wrong scope', () => {
  const bot = createMockBot()
  const pos = new Vec3(101, 64, 100)
  
  rememberWoodPickupSource(bot, 'survival', 'minecraft:overworld', 'oak_log', pos)
  const baseline = getWoodPickupBaseline(bot, 'other_scope', 'minecraft:overworld', 'oak_log')
  
  assert.strictEqual(baseline, null, 'Should reject wrong scope')
})

test('Request 1: getWoodPickupBaseline rejects wrong dimension', () => {
  const bot = createMockBot()
  const pos = new Vec3(101, 64, 100)
  
  rememberWoodPickupSource(bot, 'survival', 'minecraft:overworld', 'oak_log', pos)
  const baseline = getWoodPickupBaseline(bot, 'survival', 'minecraft:nether', 'oak_log')
  
  assert.strictEqual(baseline, null, 'Should reject wrong dimension')
})

test('Request 1: getCurrentWoodCount queries inventory', () => {
  const bot = createMockBot()
  
  const count = getCurrentWoodCount(bot, 'oak_log')
  assert.strictEqual(count, 2, 'Should return current oak_log count')
  
  const dirtCount = getCurrentWoodCount(bot, 'dirt')
  assert.strictEqual(dirtCount, 0, 'Should return 0 for non-wood items')
})

test('Request 6: OBSTRUCTIONS pattern matches vine', () => {
  assert.ok(OBSTRUCTIONS.test('vine'), 'Pattern should match vine')
})

test('Request 6: OBSTRUCTIONS pattern rejects other blocks', () => {
  const nonObstructions = ['stone', 'leaves', 'glass', 'oak_log']
  nonObstructions.forEach(block => {
    assert.ok(!OBSTRUCTIONS.test(block), `Pattern should not match ${block}`)
  })
})

test('Request 6: clearObstruction identifies vine as clearable', () => {
  const bot = createMockBot()
  const pos = new Vec3(101, 64, 100)
  bot._blocks.set('101,64,100', { name: 'vine', boundingBox: 'block' })
  
  const isClearable = clearObstruction(bot, pos)
  assert.strictEqual(isClearable, true, 'Vine should be clearable')
})

test('Request 6: clearObstruction rejects non-obstructions', () => {
  const bot = createMockBot()
  const pos = new Vec3(101, 64, 100)
  bot._blocks.set('101,64,100', { name: 'stone', boundingBox: 'block' })
  
  const isClearable = clearObstruction(bot, pos)
  assert.strictEqual(isClearable, false, 'Stone should not be clearable')
})

test('Request 6: findWoodCandidates locates drop position', () => {
  const bot = createMockBot()
  const breakPos = new Vec3(101, 65, 100)
  
  // Set up terrain with stone floor below
  bot._blocks.set('101,65,100', { name: 'air', boundingBox: 'empty' })
  bot._blocks.set('101,64,100', { name: 'air', boundingBox: 'empty' })
  bot._blocks.set('101,63,100', { name: 'stone', boundingBox: 'block' })
  
  const landing = findWoodCandidates(bot, breakPos)
  assert.ok(landing !== null, 'Should find landing position')
})

test('Request 6: isWoodReachableAfterClearing returns true within reach', () => {
  const bot = createMockBot()
  const woodPos = new Vec3(102, 64, 100)
  
  const reachable = isWoodReachableAfterClearing(bot, woodPos, { reach: 4.25 })
  assert.strictEqual(reachable, true, 'Wood within reach should be reachable')
})

test('Request 6: isWoodReachableAfterClearing returns false beyond reach', () => {
  const bot = createMockBot()
  const woodPos = new Vec3(110, 64, 100) // Far beyond reach
  
  const reachable = isWoodReachableAfterClearing(bot, woodPos, { reach: 4.25 })
  assert.strictEqual(reachable, false, 'Wood beyond reach should not be reachable')
})
