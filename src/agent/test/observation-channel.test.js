'use strict'

const assert = require('node:assert/strict')
const test = require('node:test')
const { Vec3 } = require('vec3')
const {
  ObservationChannel,
  SCHEMA_VERSION,
  VOLUME,
  createObservationChannel,
  decodeVoxelBitmap,
  observationIntervalFromEnv,
  richObservationEnabled
} = require('../observation-channel')

// A tiny in-memory world: only the cells the test puts in exist, everything
// else is air. That mirrors a partially loaded chunk without pulling in
// prismarine-chunk.
function fakeWorld(blocks = {}) {
  return {
    getBlock(position) {
      const key = `${position.x},${position.y},${position.z}`
      const name = blocks[key] ?? 'air'
      return {
        name,
        position: new Vec3(position.x, position.y, position.z),
        boundingBox: name === 'air' || name === 'water' ? 'empty' : 'block',
        displayName: name
      }
    }
  }
}

function fakeBot(options = {}) {
  const position = new Vec3(options.x ?? 10, options.y ?? 64, options.z ?? -5)
  const entities = options.entities || {}
  return {
    entity: {
      position,
      velocity: new Vec3(0.1, -0.08, 0),
      yaw: 1.25,
      pitch: -0.5,
      onGround: true,
      height: 1.62,
      id: 1
    },
    health: 18,
    food: 12,
    heldItem: { name: 'iron_pickaxe' },
    entities,
    world: fakeWorld(options.blocks),
    blockAt(point) {
      return this.world.getBlock(point)
    }
  }
}

function clock(start = 1_000_000) {
  const state = { now: start }
  return {
    now: () => state.now,
    advance: ms => { state.now += ms }
  }
}

test('the rich observation switch is off unless explicitly enabled', () => {
  for (const value of [undefined, '', '0', 'false', 'off', 'no', 'random']) {
    assert.equal(richObservationEnabled({ MINEASTR_RICH_OBSERVATION: value }), false, String(value))
  }
  for (const value of ['1', 'true', 'TRUE', 'yes', 'on']) {
    assert.equal(richObservationEnabled({ MINEASTR_RICH_OBSERVATION: value }), true, String(value))
  }
})

test('the observation interval is clamped to a sane range', () => {
  assert.equal(observationIntervalFromEnv({}), 100)
  assert.equal(observationIntervalFromEnv({ MINEASTR_OBSERVATION_INTERVAL_MS: '250' }), 250)
  assert.equal(observationIntervalFromEnv({ MINEASTR_OBSERVATION_INTERVAL_MS: '5' }), 20)
  assert.equal(observationIntervalFromEnv({ MINEASTR_OBSERVATION_INTERVAL_MS: '999999' }), 1_000)
})

test('a snapshot describes self, voxel census, entities and drops in one object', () => {
  const time = clock()
  const channel = createObservationChannel({ now: time.now, intervalMs: 100 })
  const bot = fakeBot({
    blocks: {
      '10,63,-5': 'stone', // under the feet
      '11,64,-5': 'coal_ore',
      '10,64,-4': 'water'
    },
    entities: {
      2: {
        id: 2, name: 'zombie', type: 'hostile', position: new Vec3(12, 64, -5), health: 20,
        getDroppedItem: () => null
      },
      3: {
        id: 3, name: 'item', type: 'item', position: new Vec3(10.5, 64.2, -4.5),
        getDroppedItem: () => ({ name: 'raw_iron', count: 2 })
      }
    }
  })
  const snapshot = channel.snapshot(bot, {
    distance: 8,
    dimension: 'minecraft:overworld',
    tick: 1234,
    inventory: [{ name: 'iron_pickaxe', count: 1 }],
    visibleBlocks: [{
      name: 'coal_ore', display_name: 'Coal Ore',
      position: { x: 11, y: 64, z: -5 }, bounding_box: 'block'
    }],
    classifyEntity: entity => entity.name === 'zombie',
    classifyThreat: () => false
  })

  assert.equal(snapshot.schema_version, SCHEMA_VERSION)
  assert.equal(snapshot.tick, 1234)
  assert.equal(snapshot.dimension, 'minecraft:overworld')
  assert.deepEqual(snapshot.self.position, { x: 10, y: 64, z: -5 })
  assert.equal(snapshot.self.held_item, 'iron_pickaxe')
  assert.equal(snapshot.self.on_ground, true)
  assert.equal(snapshot.self.health, 18)

  // 16^3 cells centred on the Agent, reaching four blocks down.
  assert.equal(snapshot.voxel.size.x, VOLUME)
  assert.equal(snapshot.voxel.origin.x, 10 - 8)
  assert.equal(snapshot.voxel.origin.y, 64 - 4)
  assert.equal(snapshot.voxel.counts.solid, 2)
  assert.equal(snapshot.voxel.counts.liquid, 1)
  assert.ok(snapshot.voxel.block_counts.coal_ore >= 1)
  assert.equal(Buffer.from(snapshot.voxel.occupancy, 'base64').length, Math.ceil(VOLUME ** 3 / 8))

  assert.equal(snapshot.entities.length, 2)
  const zombie = snapshot.entities.find(entity => entity.id === 2)
  assert.equal(zombie.kind, 'hostile')
  assert.equal(zombie.health, 20)
  assert.equal(zombie.distance, 2)
  assert.deepEqual(zombie.source, ['client'])

  assert.equal(snapshot.dropped_items.length, 1)
  assert.equal(snapshot.dropped_items[0].item_id, 'raw_iron')
  assert.equal(snapshot.dropped_items[0].count, 2)

  // Sightline provenance is explicit so callers can rank sight above pushes.
  assert.equal(snapshot.visible_blocks[0].source, 'sightline')
  assert.equal(snapshot.inventory.length, 1)
  assert.equal(snapshot.stale, false)
  assert.equal(snapshot.cached, false)
})

test('the voxel bitmap round-trips through its public decoder', () => {
  const time = clock()
  const channel = createObservationChannel({ now: time.now })
  const bot = fakeBot({ blocks: { '10,63,-5': 'stone' } })
  const snapshot = channel.snapshot(bot, { distance: 8 })
  const decoded = decodeVoxelBitmap(snapshot)
  assert.equal(decoded.cells.length, VOLUME ** 3)
  const floorCell = decoded.cells.find(cell => cell.x === 10 && cell.y === 63 && cell.z === -5)
  assert.equal(floorCell.occupied, true)
  assert.equal(floorCell.classification, 'solid')
  const headCell = decoded.cells.find(cell => cell.x === 10 && cell.y === 64 && cell.z === -5)
  assert.equal(headCell.occupied, false)
  assert.equal(headCell.classification, 'air')
})

test('snapshots are served from cache until the TTL expires', () => {
  const time = clock()
  const channel = createObservationChannel({ now: time.now, intervalMs: 100, cacheTtlMs: 250 })
  const bot = fakeBot()
  const first = channel.snapshot(bot, { distance: 8 })
  assert.equal(first.cached, false)
  time.advance(100)
  const second = channel.snapshot(bot, { distance: 8 })
  assert.equal(second.cached, true, 'a snapshot inside the TTL must not walk the volume again')
  assert.equal(second.age_ms, 100)
  assert.equal(second.stale, false)
  time.advance(200)
  const third = channel.snapshot(bot, { distance: 8 })
  assert.equal(third.cached, false, 'an expired snapshot must be rebuilt')
  assert.equal(channel.status().cache_hits, 1)
})

test('a server push inside the volume invalidates the cached snapshot immediately', () => {
  const time = clock()
  const channel = createObservationChannel({ now: time.now, intervalMs: 100, cacheTtlMs: 60_000 })
  const bot = fakeBot()
  channel.snapshot(bot, { distance: 8 })
  assert.equal(channel.status().cache_age_ms, 0)
  const result = channel.ingestServerPush({
    tick: 9, dimension: 'minecraft:overworld',
    block_changes: [{ x: 11, y: 64, z: -5, name: 'diamond_ore', previous_name: 'stone', change: 'block_break' }],
    entities: []
  })
  assert.equal(result.ok, true)
  assert.equal(result.accepted_block_changes, 1)
  const rebuilt = channel.snapshot(bot, { distance: 8 })
  assert.equal(rebuilt.cached, false, 'mining must not be invisible for a whole interval')
  assert.equal(rebuilt.recent_block_changes.length, 1)
  assert.equal(rebuilt.recent_block_changes[0].name, 'diamond_ore')
  assert.equal(rebuilt.recent_block_changes[0].source, 'server_push')
})

test('a block change outside the volume keeps the cached snapshot', () => {
  const time = clock()
  const channel = createObservationChannel({ now: time.now, intervalMs: 100, cacheTtlMs: 60_000 })
  const bot = fakeBot()
  channel.snapshot(bot, { distance: 8 })
  channel.ingestServerPush({
    tick: 3, block_changes: [{ x: 500, y: 64, z: 500, name: 'stone' }], entities: []
  })
  const snapshot = channel.snapshot(bot, { distance: 8 })
  assert.equal(snapshot.cached, true)
  // It still lands in the change log; only the bitmap stays valid.
  assert.equal(snapshot.recent_block_changes.at(-1).x, 500)
})

test('the change log is bounded and newest-last', () => {
  const time = clock()
  const channel = createObservationChannel({ now: time.now, changeLimit: 4 })
  for (let index = 0; index < 10; index++) {
    time.advance(1)
    channel.recordBlockChange({ x: index, y: 64, z: 0, name: `block_${index}`, change: 'block_break' })
  }
  const snapshot = channel.snapshot(fakeBot(), { distance: 8 })
  assert.equal(snapshot.recent_block_changes.length, 4)
  assert.deepEqual(snapshot.recent_block_changes.map(change => change.name),
    ['block_6', 'block_7', 'block_8', 'block_9'])
})

test('malformed server pushes are rejected without throwing', () => {
  const time = clock()
  const channel = createObservationChannel({ now: time.now })
  assert.equal(channel.ingestServerPush(null).ok, false)
  assert.equal(channel.ingestServerPush([]).ok, false)
  assert.equal(channel.ingestServerPush('nope').ok, false)
  const result = channel.ingestServerPush({
    block_changes: [null, { x: 'a', y: 1, z: 2 }, { x: 1, y: 2, z: 3, name: 'stone' }],
    entities: [null, { id: 'x' }, { id: 7, type: 'zombie', x: 1, y: 2, z: 3, health: 4 }]
  })
  assert.equal(result.ok, true)
  assert.equal(result.accepted_block_changes, 1)
  assert.equal(result.accepted_entity_updates, 1)
  assert.equal(channel.status().rejected_pushes, 3)
})

test('server-pushed entities merge with client entities and expire', () => {
  const time = clock()
  const channel = createObservationChannel({ now: time.now, entityTtlMs: 1_000 })
  const bot = fakeBot({
    entities: { 5: { id: 5, name: 'zombie', type: 'hostile', position: new Vec3(11, 64, -5) } }
  })
  channel.ingestServerPush({
    tick: 1,
    entities: [
      // Same id as the client entity: health and hostility are server truth.
      { id: 5, type: 'minecraft:zombie', x: 11, y: 64, z: -5, health: 17, hostile: true },
      // A drop the client never decoded.
      { id: 6, type: 'minecraft:item', x: 10, y: 64, z: -5, item_id: 'minecraft:coal', item_count: 3 }
    ]
  })
  const merged = channel.snapshot(bot, { distance: 8, classifyEntity: () => true })
  const zombie = merged.entities.find(entity => entity.id === 5)
  assert.equal(zombie.health, 17)
  assert.deepEqual(zombie.source, ['client', 'server_push'])
  const drop = merged.entities.find(entity => entity.id === 6)
  assert.equal(drop.kind, 'item')
  assert.equal(drop.item_id, 'coal')
  assert.equal(drop.item_count, 3)
  assert.equal(merged.dropped_items.some(item => item.id === 6), true)

  // Past the TTL the server-only entity is gone but the client entity remains.
  time.advance(1_500)
  const expired = channel.snapshot(bot, { distance: 8, force: true })
  assert.equal(expired.entities.some(entity => entity.id === 6), false)
  assert.equal(expired.entities.some(entity => entity.id === 5), true)
  assert.deepEqual(expired.entities.find(entity => entity.id === 5).source, ['client'])
})

test('a despawn push removes a server entity', () => {
  const time = clock()
  const channel = createObservationChannel({ now: time.now })
  channel.ingestServerPush({ entities: [{ id: 9, type: 'minecraft:item', x: 10, y: 64, z: -5, item_id: 'coal' }] })
  assert.equal(channel.status().server_entities, 1)
  channel.ingestServerPush({ entities: [{ id: 9, change: 'despawn' }] })
  assert.equal(channel.status().server_entities, 0)
})

test('a bot without an entity position yields null instead of throwing', () => {
  const channel = createObservationChannel()
  assert.equal(channel.snapshot({}, {}), null)
  assert.equal(channel.snapshot(null, {}), null)
  // And a broken world degrades one field rather than the whole snapshot.
  const broken = { entity: { position: new Vec3(0, 64, 0) }, entities: {}, world: { getBlock() { throw new Error('boom') } } }
  const snapshot = channel.snapshot(broken, { distance: 8 })
  assert.ok(snapshot)
  assert.equal(snapshot.voxel.counts.air, VOLUME ** 3)
})

test('the periodic warmer refreshes the cache without a caller', async () => {
  const channel = createObservationChannel({ intervalMs: 20, cacheTtlMs: 20 })
  const bot = fakeBot()
  assert.equal(channel.start(() => ({ bot, distance: 8 })), true)
  await new Promise(resolve => setTimeout(resolve, 90))
  channel.stop()
  assert.equal(channel.status().running, false)
  assert.ok(channel.status().rebuilds >= 1)
})

test('status exposes the counters an operator needs', () => {
  const time = clock()
  const channel = createObservationChannel({ now: time.now })
  assert.equal(channel.status().running, false)
  channel.ingestServerPush({ entities: [] })
  const status = channel.status()
  assert.equal(status.schema_version, SCHEMA_VERSION)
  assert.equal(status.pushes, 1)
  assert.equal(status.block_changes, 0)
  assert.equal(channel.status().cache_age_ms, null, 'no snapshot means no cache age')
})

test('a warmer snapshot never reports a stale self position', () => {
  const time = clock()
  const channel = createObservationChannel({ now: time.now, intervalMs: 100, cacheTtlMs: 60_000 })
  const at = new Vec3(0, 64, 0)
  const bot = {
    entity: { position: at, velocity: new Vec3(0, 0, 0), yaw: 0, pitch: 0, onGround: true, height: 1.62 },
    entities: {}, health: 20, food: 20, blockAt: point => ({ name: 'air', position: point, boundingBox: 'empty' })
  }
  const warmed = channel.snapshot(bot, { distance: 8 })
  assert.equal(warmed.self.position.x, 0)
  // Move the bot without letting the world cache expire, as a 100 ms warmer
  // would. Self must be live, world may be cached.
  bot.entity.position = new Vec3(5, 64, 5)
  time.advance(50)
  const live = channel.snapshot(bot, { distance: 8 })
  assert.equal(live.cached, true, 'the world census is reused')
  assert.equal(live.self.position.x, 5, 'self is always read from the live entity')
  assert.deepEqual(live.self.position, { x: 5, y: 64, z: 5 })
})

test('sightline blocks are recomputed on a cache hit', () => {
  const time = clock()
  const channel = createObservationChannel({ now: time.now, cacheTtlMs: 60_000 })
  const bot = fakeBot()
  const first = channel.snapshot(bot, {
    distance: 8,
    visibleBlocks: [{ name: 'stone', display_name: 'Stone', position: { x: 1, y: 64, z: 1 }, bounding_box: 'block' }]
  })
  assert.equal(first.visible_blocks.length, 1)
  time.advance(10)
  // A cache hit must still reflect how the bot is currently looking.
  const second = channel.snapshot(bot, { distance: 8, visibleBlocks: [] })
  assert.equal(second.cached, true)
  assert.equal(second.visible_blocks.length, 0, 'looking away must not keep stale sightline blocks')
})

test('mutating a returned snapshot cannot corrupt the cache', () => {
  const time = clock()
  const channel = createObservationChannel({ now: time.now, cacheTtlMs: 60_000 })
  const bot = fakeBot({
    entities: { 2: { id: 2, name: 'zombie', type: 'hostile', position: new Vec3(11, 64, -5) } }
  })
  const first = channel.snapshot(bot, { distance: 8, classifyEntity: () => true })
  first.entities[0].health = 999
  first.entities.length = 0
  time.advance(10)
  const second = channel.snapshot(bot, { distance: 8, classifyEntity: () => true })
  assert.equal(second.cached, true)
  assert.equal(second.entities.length, 1)
  assert.notEqual(second.entities[0].health, 999)
})
