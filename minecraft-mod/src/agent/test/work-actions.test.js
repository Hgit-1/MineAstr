'use strict'

const assert = require('node:assert/strict')
const { EventEmitter } = require('node:events')
const test = require('node:test')
const { Vec3 } = require('vec3')
const { dropHazard, executeWorkAction, isDroppedItem } = require('../work-actions')

function botAt(position = new Vec3(0, 64, 0)) {
  return {
    entity: { id: 1, position }, entities: {}, game: { dimension: 'minecraft:overworld' },
    inventory: { items: () => [] }, swingArm() {}
  }
}

test('farm workflow scans mature crops, harvests each through server authority, and replants', async () => {
  const bot = botAt()
  const calls = []
  const result = await executeWorkAction(bot, 'farm_tend', {
    x: 0, y: 64, z: 0, radius: 4, max_count: 8, pickup_timeout_seconds: 2
  }, {
    assertAllowed() {}, assertActive() {}, navigate: async () => {},
    serverAuthority: async (type, args) => {
      calls.push({ type, args })
      if (type === 'farm_scan') return { crops: [
        { x: 1, y: 64, z: 0, block_id: 'minecraft:wheat', age: 7, max_age: 7 },
        { x: 2, y: 64, z: 0, block_id: 'example:rice_crop', age: 5, max_age: 5 }
      ] }
      return { operation: 'farm_harvest', block_id: args.x === 1 ? 'minecraft:wheat' : 'example:rice_crop', replanted: true }
    }
  })
  assert.equal(result.mature_detected, 2)
  assert.equal(result.harvested_count, 2)
  assert.equal(result.replanted_count, 2)
  assert.deepEqual(calls.map(call => call.type), ['farm_scan', 'farm_harvest', 'farm_harvest'])
})

test('farm workflow filters by crop and excludes a protected neighbor before sending harvest', async () => {
  const bot = botAt()
  const calls = []
  const result = await executeWorkAction(bot, 'farm_tend', { x: 0, y: 64, z: 0, crop_id: 'wheat', keep_count: 8 }, {
    isForbidden: p => p.x === 2,
    serverAuthority: async (op, args) => {
      calls.push([op, args])
      if (op === 'farm_scan') return { crops: [
        { x: 1, y: 64, z: 0, block_id: 'minecraft:carrots' },
        { x: 2, y: 64, z: 0, block_id: 'minecraft:wheat' },
        { x: 3, y: 64, z: 0, block_id: 'minecraft:wheat' }
      ] }
      return { block_id: 'minecraft:wheat', replanted: true, seed_remaining_after_replant: 8 }
    }
  })
  assert.equal(calls[0][1].crop_id, 'minecraft:wheat')
  assert.deepEqual(calls[1], ['farm_harvest', {
    x: 3, y: 64, z: 0, dimension: 'minecraft:overworld', crop_id: 'minecraft:wheat', keep_count: 8
  }])
  assert.equal(calls.length, 2)
  assert.equal(result.harvested_count, 1)
  assert.equal(result.keep_count, 8)
})

test('farm workflow reports a server reserve refusal without reporting a harvest', async () => {
  await assert.rejects(executeWorkAction(botAt(), 'farm_tend', { x: 0, y: 64, z: 0, crop_id: 'wheat', keep_count: 8 }, {
    serverAuthority: async op => {
      if (op === 'farm_scan') return { crops: [{ x: 1, y: 64, z: 0, block_id: 'minecraft:wheat' }] }
      throw new Error('补种会使 minecraft:wheat_seeds 少于保留量 8')
    }
  }), /补种会使 minecraft:wheat_seeds 少于保留量 8/)
})

test('collect workflow visits bounded dropped-item entities and confirms disappearance', async () => {
  const bot = botAt()
  const drop = { id: 7, name: 'item', type: 'object', position: new Vec3(2, 64, 0) }
  bot.entities = { 7: drop }
  const result = await executeWorkAction(bot, 'collect_items', {
    radius: 8, max_count: 4, timeout_seconds: 2
  }, {
    assertAllowed() {}, assertActive() {}, isForbidden: () => false,
    navigate: async () => { delete bot.entities[7] }
  })
  assert.equal(isDroppedItem(drop), true)
  assert.equal(result.collected_entities, 1)
  assert.deepEqual(result.entity_ids, [7])
})

test('collect workflow fails instead of reporting success when the requested item is not picked up', async () => {
  const bot = botAt()
  bot.entities = {}
  await assert.rejects(executeWorkAction(bot, 'collect_items', {
    item_id: 'dark_oak_log', radius: 8, max_count: 2, timeout_seconds: 2
  }, {
    assertAllowed() {}, assertActive() {}, isForbidden: () => false, navigate: async () => {}
  }), /未拾取到 dark_oak_log/)
})

test('survival pickup follows a server-observed drop and recognizes its own pickup packet', async () => {
  const bot = Object.assign(new EventEmitter(), botAt())
  const drop = { id: 7, x: 2.5, y: 64, z: 0.5 }
  let collected = false
  const result = await executeWorkAction(bot, 'collect_items', { item_id: 'minecraft:oak_log', max_count: 1 }, {
    survival: true, inventoryDegraded: true,
    serverAuthority: async (op, args) => {
      assert.equal(op, 'item_drops')
      assert.deepEqual(args, { id: 'oak_log' })
      return { count: collected ? 1 : 0, drops: collected ? [] : [drop], dimension: 'minecraft:overworld' }
    },
    navigate: async (point, args) => {
      assert.deepEqual(point, new Vec3(2, 64, 0))
      assert.equal(args.tolerance, 0)
      collected = true
      bot.emit('playerCollect', bot.entity, drop)
    }
  })
  assert.deepEqual(result.entity_ids, [7])
  assert.equal(bot.listenerCount('playerCollect'), 0)
})

test('survival pickup uses authoritative inventory changes without misidentifying the drop entity', async () => {
  const bot = Object.assign(new EventEmitter(), botAt())
  const drop = { id: 7, x: 2.5, y: 64, z: 0.5 }
  let count = 0
  const result = await executeWorkAction(bot, 'collect_items', { item_id: 'minecraft:oak_log', max_count: 1 }, {
    survival: true, inventoryDegraded: true,
    serverAuthority: async () => ({ count, drops: count ? [] : [drop], dimension: 'minecraft:overworld' }),
    navigate: async () => { count += 1 }
  })
  assert.equal(result.collected_entities, 1)
  assert.equal(result.inventory_confirmed, 1)
  assert.deepEqual(result.entity_ids, [])
  assert.equal(bot.listenerCount('playerCollect'), 0)
})

test('survival pickup skips a deep drop and tries another without descending', async () => {
  const bot = Object.assign(new EventEmitter(), botAt())
  const lowDrop = { id: 7, x: 1.5, y: 61.5, z: 0.5 }
  const safeDrop = { id: 8, x: 2.5, y: 64, z: 0.5 }
  const result = await executeWorkAction(bot, 'collect_items', { item_id: 'minecraft:cobblestone', max_count: 1 }, {
    survival: true, inventoryDegraded: true,
    serverAuthority: async () => ({ count: 0, drops: [lowDrop, safeDrop], dimension: 'minecraft:overworld' }),
    navigate: async point => {
      assert.deepEqual(point, new Vec3(2, 64, 0))
      bot.emit('playerCollect', bot.entity, safeDrop)
    }
  })
  assert.deepEqual(result.entity_ids, [8])
})

test('a stale deep drop does not hide a fresh safe drop from the next cut', async () => {
  const bot = Object.assign(new EventEmitter(), botAt())
  const deep = { id: 7, x: 2.5, y: 60, z: 0.5 }
  const fresh = { id: 8, x: 1.5, y: 64, z: 0.5 }
  const approached = []
  let samples = 0
  const result = await executeWorkAction(bot, 'collect_items', {
    item_id: 'minecraft:cobblestone', max_count: 1, timeout_seconds: 2
  }, {
    survival: true, inventoryDegraded: true,
    serverAuthority: async () => ({ count: 0, drops: ++samples < 2 ? [deep] : [deep, fresh], dimension: 'minecraft:overworld' }),
    navigate: async point => {
      approached.push(point)
      bot.emit('playerCollect', bot.entity, { id: fresh.id })
    }
  })
  assert.deepEqual(approached, [new Vec3(1, 64, 0)])
  assert.deepEqual(result.entity_ids, [fresh.id])
  assert.equal(result.refused_hazards, 1)
})

test('survival pickup rejects a drop taken by another player', async () => {
  const bot = Object.assign(new EventEmitter(), botAt())
  const drop = { id: 7, x: 2.5, y: 64, z: 0.5 }
  let taken = false
  await assert.rejects(executeWorkAction(bot, 'collect_items', { item_id: 'minecraft:oak_log', max_count: 1 }, {
    survival: true, inventoryDegraded: true,
    serverAuthority: async () => ({ count: 0, drops: taken ? [] : [drop], dimension: 'minecraft:overworld' }),
    navigate: async () => { taken = true; bot.emit('playerCollect', { id: 9 }, drop) }
  }), /服务端未确认拾取/)
  assert.equal(bot.listenerCount('playerCollect'), 0)
})

test('entity interaction selects a real server item before activating a Mod entity', async () => {
  const bot = botAt()
  const target = { id: 9, name: 'example_machine_cart', type: 'mob', position: new Vec3(2, 64, 0) }
  bot.entities = { 9: target }
  let activated = null
  bot.activateEntity = async entity => { activated = entity.id }
  const calls = []
  const result = await executeWorkAction(bot, 'interact_entity', {
    entity_id: '9', item_name: 'example:wrench', distance: 8
  }, {
    inventoryDegraded: true, assertAllowed() {}, assertActive() {}, navigate: async () => {},
    serverAuthority: async (type, args) => calls.push({ type, args })
  })
  assert.equal(activated, 9)
  assert.deepEqual(calls, [{ type: 'inventory_select', args: { item_id: 'example:wrench' } }])
  assert.equal(result.inventory_authority, 'minecraft_server')
})

// --- dig then pick up ------------------------------------------------------
//
// These three cases are the ones round 71/72/85 actually hit: a drop that is
// already on the server, a drop that appears 1.5 s late, and a drop that lands
// in lava. The old single 1.4 s look plus a tolerance-0 walk turned the last two
// into "服务端未确认拾取", which the scheduler reported as a blocker.

test('a drop that appears immediately is picked up and counted once', async () => {
  const bot = Object.assign(new EventEmitter(), botAt())
  const drop = { id: 7, x: 2.5, y: 64, z: 0.5 }
  let count = 0
  const result = await executeWorkAction(bot, 'collect_items', { item_id: 'minecraft:spruce_log', max_count: 1 }, {
    survival: true, inventoryDegraded: true,
    serverAuthority: async () => ({ count, drops: count ? [] : [drop], dimension: 'minecraft:overworld' }),
    navigate: async () => { count = 1 }
  })
  assert.equal(result.collected_entities, 1)
  assert.equal(result.inventory_confirmed, 1)
  assert.equal(result.refused_hazards, 0)
})

test('a drop that appears 1.5 s after the dig is still waited for', async () => {
  const bot = Object.assign(new EventEmitter(), botAt())
  const drop = { id: 11, x: 1.5, y: 64, z: 0.5 }
  const started = Date.now()
  let polls = 0
  const result = await executeWorkAction(bot, 'collect_items', {
    item_id: 'minecraft:cobblestone', max_count: 1, timeout_seconds: 30
  }, {
    survival: true, inventoryDegraded: true,
    serverAuthority: async () => {
      polls += 1
      // Visible only after ~1.5 s: the vanilla pickup delay plus the entity
      // packet. The old 1.4 s discovery window gave up just before this.
      const visible = Date.now() - started >= 1500
      return { count: 0, drops: visible ? [drop] : [], dimension: 'minecraft:overworld' }
    },
    navigate: async () => { bot.emit('playerCollect', bot.entity, drop) }
  })
  assert.equal(result.collected_entities, 1, `waited ${Date.now() - started} ms over ${polls} polls`)
  assert.deepEqual(result.entity_ids, [11])
})

test('a drop that falls into lava is refused and reported as danger, never walked into', async () => {
  const bot = Object.assign(new EventEmitter(), botAt())
  const drop = { id: 3, x: 0.5, y: 63.5, z: 0.5 }
  bot.blockAt = point => ({ name: point.y === 63 && point.x === 0 && point.z === 0 ? 'lava' : 'stone' })
  let walked = 0
  const error = await executeWorkAction(bot, 'collect_items', {
    item_id: 'minecraft:raw_iron', max_count: 1, timeout_seconds: 3
  }, {
    survival: true, inventoryDegraded: true,
    serverAuthority: async () => ({ count: 0, drops: [drop], dimension: 'minecraft:overworld' }),
    navigate: async () => { walked += 1 }
  }).then(value => ({ none: value }), error => error)
  assert.equal(error.pickup_reason, 'danger')
  assert.match(error.message, /\[pickup:danger\]/)
  assert.match(error.message, /岩浆|危险/)
  assert.equal(walked, 0, 'a lethal drop must not be approached at all')
})

test('a drop more than one block below the feet is refused instead of descended into', () => {
  const bot = botAt()
  assert.equal(dropHazard(bot, new Vec3(0.5, 62.5, 0.5)), 'deep')
  assert.equal(dropHazard(bot, new Vec3(0.5, 63.5, 0.5)), null)
})

test('an empty server answer is reported as "no entity yet", not as a stolen drop', async () => {
  const bot = Object.assign(new EventEmitter(), botAt())
  const error = await executeWorkAction(bot, 'collect_items', {
    item_id: 'minecraft:oak_log', max_count: 1, timeout_seconds: 3
  }, {
    survival: true, inventoryDegraded: true,
    serverAuthority: async () => ({ count: 0, drops: [], dimension: 'minecraft:overworld' }),
    navigate: async () => {}
  }).then(value => ({ none: value }), error => error)
  assert.equal(error.pickup_reason, 'no_entity')
  assert.match(error.message, /仍未观察到/)
})

test('a drop that vanishes without the backpack growing is reported as stolen', async () => {
  const bot = Object.assign(new EventEmitter(), botAt())
  const drop = { id: 5, x: 1.5, y: 64, z: 0.5 }
  let seen = 0
  const error = await executeWorkAction(bot, 'collect_items', {
    item_id: 'minecraft:oak_log', max_count: 1, timeout_seconds: 4
  }, {
    survival: true, inventoryDegraded: true,
    serverAuthority: async () => {
      seen += 1
      // The drop is visible on the first look, then another entity takes it.
      return { count: 0, drops: seen === 1 ? [drop] : [], dimension: 'minecraft:overworld' }
    },
    navigate: async () => {}
  }).then(value => ({ none: value }), error => error)
  assert.equal(error.pickup_reason, 'stolen')
  assert.match(error.message, /其他实体/)
})
