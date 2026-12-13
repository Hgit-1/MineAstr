
'use strict'

const test = require('node:test')
const assert = require('node:assert')
const { Vec3 } = require('vec3')
const { rememberPickupSource, takePickupBaseline, takeOreBaseline, tryOrePickupView } = require('../pickup-approach')
const { collectItems } = require('../work-actions')
const { eyePosition, opticalPointVisible } = require('../optical-ray')
const { rayWorld } = require('./ray-world')
const { caveEdge } = require('../cave-movement')

// Mock bot for testing
function createMockBot() {
  const blocks = new Map()
  
  return {
    entity: {
      id: 'test-bot',
      position: new Vec3(100, 64, 100),
      onGround: true
    },
    blockAt: (pos) => {
      if (!pos) return { name: 'air' }
      const key = `${Math.floor(pos.x)},${Math.floor(pos.y)},${Math.floor(pos.z)}`
      return blocks.get(key) || { name: 'air', boundingBox: 'empty' }
    },
    _blocks: blocks
  }
}

test('Item name normalization: rememberPickupSource stores item without minecraft: prefix', () => {
  const bot = createMockBot()
  const result = {
    operation: 'dig_block',
    block: 'minecraft:jungle_log',
    position: { x: 101, y: 64, z: 100 },
    pickup_count_before: 1
  }
  
  rememberPickupSource(bot, 'test-scope', 'minecraft:overworld', result)
  
  // Verify: takePickupBaseline should work with the normalized name (without prefix)
  const baseline = takePickupBaseline(bot, 'test-scope', 'minecraft:overworld', 'jungle_log')
  assert.strictEqual(baseline, 1, 'Should retrieve baseline with normalized item name (no minecraft: prefix)')
})

test('Item name normalization: different wood types have separate baselines', () => {
  const bot1 = createMockBot()
  const bot2 = createMockBot()
  
  // Record jungle_log
  rememberPickupSource(bot1, 'scope1', 'minecraft:overworld', {
    operation: 'dig_block',
    block: 'minecraft:jungle_log',
    position: { x: 101, y: 64, z: 100 },
    pickup_count_before: 2
  })
  
  // Record oak_log on separate bot instance
  rememberPickupSource(bot2, 'scope1', 'minecraft:overworld', {
    operation: 'dig_block',
    block: 'minecraft:oak_log',
    position: { x: 102, y: 64, z: 100 },
    pickup_count_before: 3
  })
  
  // Each should have their own baseline
  const baseline1 = takePickupBaseline(bot1, 'scope1', 'minecraft:overworld', 'jungle_log')
  assert.strictEqual(baseline1, 2, 'jungle_log baseline should be 2')
  
  const baseline2 = takePickupBaseline(bot2, 'scope1', 'minecraft:overworld', 'oak_log')
  assert.strictEqual(baseline2, 3, 'oak_log baseline should be 3')
})

test('Item name normalization: takeOreBaseline works with prefix-removed item', () => {
  const bot = createMockBot()
  
  rememberPickupSource(bot, 'scope1', 'minecraft:overworld', {
    operation: 'dig_block',
    block: 'minecraft:deepslate_iron_ore',
    position: { x: 101, y: 64, z: 100 },
    raw_iron_before: 5
  })
  
  // takeOreBaseline should work correctly
  const baseline = takeOreBaseline(bot, 'scope1', 'minecraft:overworld')
  assert.strictEqual(baseline, 5, 'Should retrieve raw_iron baseline via takeOreBaseline')
})

test('Item name normalization: minecraft: prefix is properly stripped', () => {
  const bot = createMockBot()
  
  // Test with multiple wood types that have minecraft: prefix
  const woodTypes = ['oak_log', 'spruce_log', 'birch_log', 'jungle_log', 'acacia_log']
  
  for (const wood of woodTypes) {
    const bot_instance = createMockBot()
    const beforeCount = woodTypes.indexOf(wood) + 1
    
    rememberPickupSource(bot_instance, 'scope1', 'minecraft:overworld', {
      operation: 'dig_block',
      block: `minecraft:${wood}`,
      position: { x: 101, y: 64, z: 100 },
      pickup_count_before: beforeCount
    })
    
    // Should retrieve with just the wood name (no prefix)
    const baseline = takePickupBaseline(bot_instance, 'scope1', 'minecraft:overworld', wood)
    assert.strictEqual(baseline, beforeCount, `Baseline for ${wood} should be ${beforeCount}`)
  }
})

test('Item name normalization: validatePickupBaseline rejects mismatched items', () => {
  const bot = createMockBot()
  
  rememberPickupSource(bot, 'scope1', 'minecraft:overworld', {
    operation: 'dig_block',
    block: 'minecraft:oak_log',
    position: { x: 101, y: 64, z: 100 },
    pickup_count_before: 2
  })
  
  // Wrong item type should not match
  const baseline = takePickupBaseline(bot, 'scope1', 'minecraft:overworld', 'jungle_log')
  assert.strictEqual(baseline, null, 'Should return null for mismatched item type')
})

function ledgeFixture() {
  const bot = createMockBot()
  const start = new Vec3(0, 64, 0), tread = new Vec3(1, 63, 0), end = new Vec3(2, 62, 0)
  const source = new Vec3(3, 62, 0), drop = new Vec3(2.4, 62, 1.5)
  const open = [start, start.offset(0, 1, 0), start.offset(0, 2, 0), tread, tread.offset(0, 1, 0),
    tread.offset(0, 2, 0), end, end.offset(0, 1, 0), end.offset(0, 2, 0), source, source.offset(0, 1, 0), drop.floored()]
  bot.blockAt = p => open.some(cell => cell.equals(p))
    ? { name: 'air', boundingBox: 'empty', shapes: [] }
    : { name: 'stone', boundingBox: 'block', shapes: [[0, 0, 0, 1, 1, 1]] }
  bot.world = rayWorld(bot.blockAt)
  bot.entity.position = start.offset(.5, 0, .5)
  const dimension = 'minecraft:overworld', scope = 'test-run'
  rememberPickupSource(bot, scope, dimension, {
    operation: 'dig_block', block: 'minecraft:iron_ore', position: source, raw_iron_before: 3
  })
  return { bot, start, tread, end, source, drop, dimension, scope }
}

test('a fresh ore break gives one reversible viewpoint; only the newly sighted drop is approached and verified', async () => {
  const { bot, start, tread, end, source, drop, dimension, scope } = ledgeFixture()
  for (const [a, b] of [[start, tread], [tread, end]]) {
    assert.ok(caveEdge(bot, a, b, {}, true), `${a} -> ${b}`)
    assert.ok(caveEdge(bot, b, a, {}, true), `${b} -> ${a}`)
  }
  assert.ok(opticalPointVisible(bot, end.offset(.5, 1.62, .5), source.offset(.5, .5, .5)))
  const canSee = () => opticalPointVisible(bot, eyePosition(bot), drop.offset(0, .125, 0))
  assert.equal(canSee(), false, 'blocked by the ledge from the break stance')
  let count = 3, walks = 0
  const recovery = {
    assertActive() {},
    async walk(from, path) {
      assert.deepEqual(from, start)
      assert.deepEqual(path, [tread, end])
      walks++
      bot.entity.position = end.offset(.5, 0, .5)
      assert.equal(canSee(), true, 'visible from the bottom tread')
    }
  }
  const result = await collectItems(bot, { item_id: 'minecraft:raw_iron', timeout_seconds: 10, max_count: 1 }, {
    survival: true, inventoryDegraded: true,
    takePickupBaseline: item => takePickupBaseline(bot, scope, dimension, item),
    recoverPickup: (item, dim) => {
      assert.equal(item, 'raw_iron')
      return tryOrePickupView(bot, dim, scope, recovery)
    },
    serverAuthority: async () => ({ dimension, count, drops: canSee() && count === 3
      ? [{ id: 497, x: drop.x, y: drop.y, z: drop.z }] : [] }),
    navigate: async (p, args) => {
      assert.deepEqual(p, drop.floored())
      assert.deepEqual(args.pickupPoint, drop)
      bot.entity.position = drop.clone()
      count++
    }
  })
  assert.equal(walks, 1)
  assert.equal(result.inventory_confirmed, 1)
  assert.equal(takeOreBaseline(bot, scope, dimension), null)
  bot.entity.position = start.offset(.5, 0, .5)
  assert.equal(await tryOrePickupView(bot, dimension, scope, recovery), false)
})

test('ore viewpoint rejects a forbidden tread, a replaced block and an unrelated run or dimension', async () => {
  for (const reason of ['protected', 'not_broken', 'wrong_run', 'wrong_dimension']) {
    const f = ledgeFixture()
    if (reason === 'not_broken') {
      const blockAt = f.bot.blockAt
      f.bot.blockAt = p => p.equals(f.source) ? { name: 'iron_ore' } : blockAt(p)
    }
    assert.equal(await tryOrePickupView(f.bot,
      reason === 'wrong_dimension' ? 'minecraft:the_nether' : f.dimension,
      reason === 'wrong_run' ? 'another-run' : f.scope,
      { assertActive() {}, walk: () => assert.fail(reason),
        isForbidden: p => reason === 'protected' && p.equals(f.tread) }), false, reason)
  }
})
