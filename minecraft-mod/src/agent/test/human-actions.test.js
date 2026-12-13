'use strict'

const test = require('node:test')
const assert = require('node:assert/strict')
const { Vec3 } = require('vec3')
const { rayWorld } = require('./ray-world')
const { armorScore, executeHumanAction, inspectEntity, weaponScore } = require('../human-actions')

test('scores standard equipment without guessing unknown Mod equipment', () => {
  assert.ok(armorScore('diamond_helmet') > armorScore('iron_helmet'))
  assert.ok(weaponScore('netherite_sword') > weaponScore('wooden_axe'))
  assert.equal(armorScore('modded_quantum_helmet'), 0)
})

test('equip best changes only self-owned equipment slots', async () => {
  const equipped = []
  const bot = {
    entity: { position: new Vec3(0, 64, 0) },
    inventory: { items: () => [
      { name: 'iron_helmet', count: 1 }, { name: 'diamond_helmet', count: 1 }, { name: 'iron_sword', count: 1 }
    ] },
    async equip(item, destination) { equipped.push([item.name, destination]) }
  }
  const result = await executeHumanAction(bot, 'equip_best', {}, { assertActive() {} })
  assert.deepEqual(equipped, [['diamond_helmet', 'head'], ['iron_sword', 'hand']])
  assert.equal(result.operation, 'equip_best')
})

test('inspection returns bounded entity facts and no raw metadata', () => {
  const bot = {
    entity: { position: new Vec3(0, 64, 0) },
    entities: { 4: { id: 4, name: 'cow', type: 'mob', position: new Vec3(2, 64, 0), metadata: { secret: true } } }
  }
  const result = inspectEntity(bot, { entity_id: 4, distance: 8 })
  assert.equal(result.entity.name, 'cow')
  assert.equal(Object.hasOwn(result.entity, 'metadata'), false)
})

test('world-changing actions refuse protected positions before mutation', async () => {
  const bot = { entity: { position: new Vec3(0, 64, 0) }, blockAt: () => ({ name: 'stone', position: new Vec3(1, 64, 0) }) }
  await assert.rejects(executeHumanAction(bot, 'dig_block', { x: 1, y: 64, z: 0 }, {
    assertAllowed() {}, assertActive() {}, awarenessAt: () => ({ protected: true }), navigate: async () => {}
  }), /受保护/)
})

test('inventory-degraded sessions refuse equipment without the server channel', async () => {
  const bot = { entity: { position: new Vec3(0, 64, 0) } }
  await assert.rejects(executeHumanAction(bot, 'equip_best', {}, { inventoryDegraded: true }), /无法可靠解码/)
  await assert.rejects(executeHumanAction(bot, 'craft', { item_id: 'stick' }, { inventoryDegraded: true }), /无法可靠解码/)
})

test('inventory-degraded crafting goes through the server recipe manager', async () => {
  const calls = []
  const emitted = []
  const bot = { entity: { position: new Vec3(0, 64, 0) } }
  const result = await executeHumanAction(bot, 'craft', {
    item_id: 'minecraft:oak_planks', count: 2
  }, {
    inventoryDegraded: true,
    survival: true,
    taskId: 'surv-abc-surv-0123456789abcdef',
    emit: event => emitted.push(event),
    serverAuthority: async (type, args) => {
      calls.push({ type, args })
      return { operation: 'craft', authority: 'minecraft_server', item_id: 'minecraft:oak_planks',
               crafted_count: 8, count: 2, recipe_id: 'minecraft:oak_planks' }
    }
  })
  assert.equal(result.authority, 'minecraft_server')
  assert.equal(result.crafted_count, 8)
  assert.deepEqual(calls, [{ type: 'survival_craft', args: {
    task_id: 'surv-abc-surv-0123456789abcdef', item_id: 'minecraft:oak_planks', count: 2
  } }])
  assert.equal(emitted.length, 1)
  assert.equal(emitted[0].type, 'craft_completed')
  assert.equal(emitted[0].authority, 'minecraft_server')
})

test('inventory-degraded crafting clamps the batch to the server limit', async () => {
  const calls = []
  const bot = { entity: { position: new Vec3(0, 64, 0) } }
  await executeHumanAction(bot, 'craft', { item_id: 'minecraft:stick', count: 999 }, {
    inventoryDegraded: true,
    survival: true,
    taskId: 'surv-abc-surv-fedcba9876543210',
    serverAuthority: async (type, args) => {
      calls.push({ type, args })
      return { operation: 'craft', authority: 'minecraft_server', item_id: 'minecraft:stick', crafted_count: 64 }
    }
  })
  assert.equal(calls[0].args.count, 16, '服务端单次合成上限是 16 次配方执行')
})

test('degraded crafting outside a survival run is refused, not silently routed', async () => {
  const bot = { entity: { position: new Vec3(0, 64, 0) } }
  let called = false
  await assert.rejects(executeHumanAction(bot, 'craft', { item_id: 'minecraft:stick' }, {
    inventoryDegraded: true,
    survival: false,
    serverAuthority: async () => { called = true; return {} }
  }), /有界生存运行/)
  assert.equal(called, false, '没有生存租约时不得发出服务端合成请求')
})

test('inventory-degraded equipment uses the server-authoritative backpack', async () => {
  const calls = []
  const bot = { entity: { position: new Vec3(0, 64, 0) } }
  const result = await executeHumanAction(bot, 'equip_best', {}, {
    inventoryDegraded: true,
    serverAuthority: async (type, args) => {
      calls.push({ type, args })
      return { operation: 'inventory_equip_best', authority: 'minecraft_server', equipped: [
        { item_id: 'example:steel_helmet', destination: 'head' }
      ] }
    }
  })
  assert.equal(result.authority, 'minecraft_server')
  assert.deepEqual(calls, [{ type: 'inventory_equip_best', args: {} }])
})

test('building keeps the view only for an already-aimed ordinary block face', async () => {
  const target = new Vec3(1, 64, 0)
  const below = target.offset(0, -1, 0)
  for (const [item, hitFace, keepView] of [['dirt', 1, true], ['dirt', 2, false], ['oak_stairs', 1, false]]) {
    let looks = 0
    const packets = []
    const bot = {
      entity: { position: new Vec3(1.5, 65, .5), eyeHeight: 1.62, yaw: 0, pitch: -Math.PI / 2 },
      lookAt: async () => { looks++ },
      world: { raycast: () => ({ position: below, boundingBox: 'block', face: hitFace,
        intersect: new Vec3(1.5, 64, .5) }) },
      blockAt(point) {
        const position = point.floored()
        if (position.equals(target)) return { name: packets.length ? item : 'air', position }
        return { name: 'stone', boundingBox: 'block', position }
      },
      _client: { write: (name, packet) => packets.push({ name, packet }) }
    }
    const result = await executeHumanAction(bot, 'place_block', { ...target, item_id: `minecraft:${item}` }, {
      inventoryDegraded: true,
      serverAuthority: async () => ({ selected_hotbar_slot: 1 })
    })
    assert.equal(result.block, item)
    assert.equal(looks, keepView ? 0 : 1)
    if (keepView) {
      assert.deepEqual(packets[0].packet.location, below)
      assert.equal(packets[0].packet.direction, 1)
    }
  }
})

test('inventory-degraded placement selects the requested server item before placing', async () => {
  const calls = []
  const packets = []
  const target = new Vec3(1, 64, 0)
  const bot = {
    entity: { position: new Vec3(0, 64, 0) },
    // A degraded session has no client-side item view at all.
    heldItem: undefined,
    quickBarSlot: 0,
    blockAt(position) {
      if (position.equals(target)) {
        return packets.length
          ? { name: 'example_block', position, boundingBox: 'block' }
          : { name: 'air', position, boundingBox: 'empty' }
      }
      return { name: 'stone', position, boundingBox: 'block' }
    },
    on() {}, removeListener() {},
    setQuickBarSlot(slot) { this.quickBarSlot = slot },
    _client: { write(name, packet) { packets.push({ name, packet }) } }
  }
  const result = await executeHumanAction(bot, 'place_block', {
    x: 1, y: 64, z: 0, item_name: 'example:example_block'
  }, {
    inventoryDegraded: true, awarenessAt: () => ({}), assertAllowed() {}, assertActive() {},
    navigate: async () => {},
    serverAuthority: async (type, args) => {
      calls.push({ type, args })
      return type === 'inventory_select'
        ? { operation: 'inventory_select', selected_item: { item_id: 'example:example_block' },
            selected_hotbar_slot: 2 }
        : {}
    }
  })
  assert.equal(result.block, 'example_block')
  assert.equal(calls[0].type, 'inventory_select')
  assert.equal(calls[0].args.item_id, 'example:example_block')
  assert.equal(calls.length, 1, 'no invented authority operation for the placement itself')
  assert.equal(packets.length, 1)
  assert.equal(packets[0].name, 'block_place')
  assert.equal(bot.quickBarSlot, 2)
})

// The two defects below are the literal reason in-game building never worked.
// Both were confirmed against a live Minecraft 1.21.1 server on an isolated
// display before these tests were written; the strings quoted in the comments
// are the runtime's actual output.
test('a degraded session places with the vanilla packet when the client cannot see its own hand', async () => {
  // Live failure this replaces: `must be holding an item to place` from
  // mineflayer's _genericPlace, thrown before any packet was sent, because a
  // NeoForge session cannot decode dynamic item components so bot.heldItem is
  // undefined even though the server holds 6 dirt.
  const target = new Vec3(1, 64, 0)
  const packets = []
  const looks = []
  let placed = false
  const bot = {
    entity: { position: new Vec3(0, 64, 0) },
    quickBarSlot: 0,
    get heldItem() { return undefined },
    inventory: { items: () => [], slots: [] },
    blockAt(position) {
      if (position.equals(target)) {
        return placed ? { name: 'dirt', position, boundingBox: 'block' }
          : { name: 'air', position, boundingBox: 'empty' }
      }
      return { name: 'stone', position, boundingBox: 'block' }
    },
    on() {}, removeListener() {},
    async lookAt(point) { looks.push(point) },
    swingArm() {},
    async placeBlock() { throw new Error('must be holding an item to place') },
    setQuickBarSlot(slot) { this.quickBarSlot = slot },
    _client: {
      write(name, packet) {
        packets.push({ name, packet })
        placed = true
      }
    }
  }
  const result = await executeHumanAction(bot, 'place_block', {
    x: 1, y: 64, z: 0, item_name: 'minecraft:dirt'
  }, {
    inventoryDegraded: true, awarenessAt: () => ({}), assertAllowed() {}, assertActive() {},
    navigate: async () => {},
    serverAuthority: async type => type === 'inventory_select'
      ? { operation: 'inventory_select', selected_item: { item_id: 'minecraft:dirt' }, selected_hotbar_slot: 3 }
      : {}
  })
  assert.equal(result.block, 'dirt')
  assert.equal(bot.quickBarSlot, 3, 'the server-selected slot is mirrored locally')
  assert.equal(packets.length, 1)
  assert.equal(packets[0].name, 'block_place')
  assert.deepEqual(packets[0].packet.location, new Vec3(0, 64, 0), 'the packet carries the reference block')
  assert.equal(packets[0].packet.direction, 5, 'placing east onto the west face of the target')
  assert.equal(packets[0].packet.hand, 0)
  assert.equal(looks.length, 1)
})

test('placement waits for the block update instead of reading the cell once', async () => {
  // Live failure this replaces: `放置后未观察到方块` after a placement the server
  // had already applied (inventory 6 -> 5, cell read back as minecraft:dirt).
  // The read happened before the client received the chunk update.
  const target = new Vec3(1, 64, 0)
  const listeners = new Map()
  let placed = false
  const bot = {
    entity: { position: new Vec3(0, 64, 0) },
    heldItem: { name: 'dirt', count: 4 },
    quickBarSlot: 0,
    inventory: { items: () => [{ name: 'dirt', count: 4 }] },
    blockAt(position) {
      if (position.equals(target)) {
        return placed ? { name: 'dirt', position, boundingBox: 'block' }
          : { name: 'air', position, boundingBox: 'empty' }
      }
      return { name: 'stone', position, boundingBox: 'block' }
    },
    on(channel, listener) { listeners.set(channel, listener) },
    removeListener(channel) { listeners.delete(channel) },
    async equip() {},
    async placeBlock() {
      // The server applies the block a moment after the packet, and the update
      // arrives asynchronously - which is exactly the window that broke this.
      setTimeout(() => {
        placed = true
        listeners.get(`blockUpdate:${target}`)?.()
      }, 20)
    }
  }
  const result = await executeHumanAction(bot, 'place_block', {
    x: 1, y: 64, z: 0, item_name: 'minecraft:dirt'
  }, {
    inventoryDegraded: false, awarenessAt: () => ({}), assertAllowed() {}, assertActive() {},
    navigate: async () => {}
  })
  assert.equal(result.block, 'dirt')
  assert.equal(listeners.size, 0, 'the update listener is removed once it fires')
})

test('a placement the server never applied still fails with a structured reason', async () => {
  const target = new Vec3(1, 64, 0)
  const bot = {
    entity: { position: new Vec3(0, 64, 0) },
    heldItem: { name: 'dirt', count: 4 },
    quickBarSlot: 0,
    inventory: { items: () => [{ name: 'dirt', count: 4 }] },
    blockAt(position) {
      if (position.equals(target)) return { name: 'air', position, boundingBox: 'empty' }
      return { name: 'stone', position, boundingBox: 'block' }
    },
    on() {}, removeListener() {},
    async equip() {},
    async placeBlock() {}
  }
  await assert.rejects(executeHumanAction(bot, 'place_block', {
    x: 1, y: 64, z: 0, item_name: 'minecraft:dirt'
  }, {
    inventoryDegraded: false, awarenessAt: () => ({}), assertAllowed() {}, assertActive() {},
    navigate: async () => {}
  }), /放置后未观察到方块/)
})

test('a protected cell is refused before the placement packet with the named clause', async () => {
  const bot = {
    entity: { position: new Vec3(0, 64, 0) },
    blockAt: () => ({ name: 'air', position: new Vec3(1, 64, 0), boundingBox: 'empty' })
  }
  await assert.rejects(executeHumanAction(bot, 'place_block', {
    x: 1, y: 64, z: 0, item_name: 'minecraft:dirt'
  }, {
    inventoryDegraded: false, assertAllowed() {}, assertActive() {},
    awarenessAt: () => ({ protected: true })
  }), /受保护或高置信人工结构（protected）/)
})

test('a high-confidence structure cell is refused with its own clause', async () => {
  const bot = {
    entity: { position: new Vec3(0, 64, 0) },
    blockAt: () => ({ name: 'air', position: new Vec3(1, 64, 0), boundingBox: 'empty' })
  }
  await assert.rejects(executeHumanAction(bot, 'place_block', {
    x: 1, y: 64, z: 0, item_name: 'minecraft:dirt'
  }, {
    inventoryDegraded: false, assertAllowed() {}, assertActive() {},
    awarenessAt: () => ({ structure_confidence: 90 })
  }), /受保护或高置信人工结构（structure）/)
})

test('survival mining walks to a reachable stance, not the target block', async () => {
  const target = new Vec3(0, 65, 0), steps = []
  const bot = {
    entity: { position: new Vec3(5.25, 64, .5) },
    blockAt(p) { return { name: p.equals(target) || p.y <= 63 ? 'stone' : 'air', position: p,
      boundingBox: p.equals(target) || p.y <= 63 ? 'block' : 'empty' } },
    canDigBlock: () => true, async dig(p) { assert.ok(p.position.equals(target)) }
  }
  bot.world = rayWorld(bot.blockAt)
  await executeHumanAction(bot, 'dig_block', { x: 0, y: 65, z: 0 }, { survival: true,
    navigate: async (stand, args) => {
      steps.push(stand)
      assert.equal(args.tolerance, 0)
      assert.notEqual(bot.blockAt(stand).name, 'stone')
      bot.entity.position = stand.offset(.5, 0, .5)
    } })
  assert.equal(steps.length, 1)
})

test('inventory-degraded digging asks the server to select the best real tool', async () => {
  const calls = []
  const target = new Vec3(1, 64, 0)
  const block = { name: 'example_ore', position: target, boundingBox: 'block' }
  const bot = {
    entity: { position: new Vec3(0, 64, 0) }, blockAt: () => block,
    canDigBlock: () => true, async dig() { calls.push({ type: 'dig' }) }
  }
  await executeHumanAction(bot, 'dig_block', {
    x: 1, y: 64, z: 0, dimension: 'minecraft:overworld'
  }, {
    inventoryDegraded: true, awarenessAt: () => ({}), assertAllowed() {}, assertActive() {},
    navigate: async () => {}, canBreak: () => true,
    serverAuthority: async (type, args) => calls.push({ type, args })
  })
  assert.equal(calls[0].type, 'inventory_select_tool')
  assert.deepEqual(calls[0].args, { x: 1, y: 64, z: 0, dimension: 'minecraft:overworld' })
  assert.equal(calls[1].type, 'dig')
})

test('shaft dig timing records only a matching server tool receipt', async () => {
  const target = new Vec3(1, 65, 0)
  const block = { name: 'stone', position: target, boundingBox: 'block' }
  const bot = { entity: { position: new Vec3(.5, 64, .5) },
    blockAt: () => block, async dig() {} }
  const details = []
  for (const target_block of ['minecraft:stone', 'minecraft:granite']) {
    await executeHumanAction(bot, 'dig_block', { x: 1, y: 65, z: 0, dimension: 'minecraft:overworld' }, {
      inventoryDegraded: true, recheck: () => true, recordDig: value => details.push(value),
      serverAuthority: async () => ({ target_block, break_ticks: 12,
        selected_item: { item_id: 'minecraft:stone_pickaxe' } })
    })
  }
  assert.ok(details.every(value => Number.isFinite(value.elapsedMs) && value.elapsedMs >= 0))
  assert.deepEqual(details.map(({ elapsedMs, ...value }) => value), [
    { target, block: 'stone', tool: 'minecraft:stone_pickaxe', breakTicks: 12 },
    { target, block: 'stone', tool: null, breakTicks: null }
  ])
})

test('a canopy clearance packet requires bounded server confirmation of that leaf', async () => {
  const leaf = new Vec3(1, 65, 0)
  const block = { name: 'spruce_leaves', position: leaf, boundingBox: 'block' }
  let digs = 0
  const bot = { entity: { position: new Vec3(.5, 64, .5) },
    blockAt: p => p.equals(leaf) ? block : { name: 'air' }, async dig() { digs++ } }
  const args = { x: 1, y: 65, z: 0, dimension: 'minecraft:overworld' }
  const cut = (target_block, break_ticks) => executeHumanAction(bot, 'dig_block', args, {
    survival: true, inventoryDegraded: true, requireDigAuthority: true,
    recheck: () => true, serverAuthority: async () => ({ target_block, break_ticks })
  })
  await assert.rejects(cut('minecraft:oak_leaves', 5), /服务端未确认/)
  await assert.rejects(cut('minecraft:spruce_leaves', 61), /服务端未确认/)
  assert.equal(digs, 0)
  await cut('minecraft:spruce_leaves', 5)
  assert.equal(digs, 1)
})

// --- approachSurvivalDig search reach ------------------------------------
// Rounds 40/45/46/55 spent 30 dispatches on "没有找到能安全走到且够得着目标的站位"
// because the search only looked +-3 around the target and only walked to three
// of the candidates. These tests describe the *reach*, and check that widening
// it never relaxes the safety predicates.

function approachWorld(target, { ground = true } = {}) {
  // Flat ground with a two-block headroom everywhere except the target itself.
  return position => {
    const key = `${position.x},${position.y},${position.z}`
    if (key === `${target.x},${target.y},${target.z}`) {
      return { name: 'stone', position, boundingBox: 'block', getProperties: () => ({}) }
    }
    const solid = ground && position.y < target.y
    return { name: solid ? 'stone' : 'air', position,
      boundingBox: solid ? 'block' : 'empty', getProperties: () => ({}) }
  }
}

// Round 73's shape: the Bot was walled in on the chosen approach axis, so
// `navigate` never landed inside its full 5 s budget, and the search then paid
// that same budget on every remaining candidate - 30-60 s per dispatch, three
// dead descents in one run (180 s, 36% of the round). Once an approach has
// already consumed its whole budget without landing, the remaining candidates
// may only be tried with a settle-only probe: a stance the Bot is already
// standing in, within a few cells. This is the same evidence rule the rest of
// the survival path uses - a timeout is a result, not a reason to keep betting.
test('a stalled approach does not spend its budget again on every candidate', async () => {
  const target = new Vec3(6, 64, 0)
  const bot = {
    entity: { position: new Vec3(0.5, 64, 0.5), eyeHeight: 1.62 },
    blockAt: approachWorld(target)
  }
  bot.world = rayWorld(bot.blockAt)
  const attempts = []
  const error = await executeHumanAction(bot, 'dig_block', {
    x: target.x, y: target.y, z: target.z, dimension: 'minecraft:overworld'
  }, {
    survival: true, awarenessAt: () => ({}), assertAllowed() {}, assertActive() {},
    isForbidden: () => false, canBreak: () => true,
    navigate: async (stand, args) => {
      attempts.push({ stand, seconds: args?.timeout_seconds })
      throw new Error('寻路超时')
    }
  }).then(() => null, error => error)
  assert.ok(error, 'an unreachable target still fails honestly')
  assert.match(error.message, /没有找到能安全走到且够得着目标的站位/)
  assert.ok(attempts.length >= 1, 'the first candidate is really attempted')
  const full = attempts.filter(attempt => attempt.seconds >= 5)
  assert.equal(full.length, 1,
    `exactly one full-budget attempt is allowed, got ${full.length} (of ${attempts.length})`)
  assert.ok(attempts.length <= 3,
    `the search must stop after the budget is spent, tried ${attempts.length} candidates`)
})

test('a target five blocks away is still approached', async () => {
  const target = new Vec3(5, 64, 0)
  const bot = {
    entity: { position: new Vec3(0.5, 64, 0.5), eyeHeight: 1.62 },
    blockAt: approachWorld(target),
    canDigBlock: () => true, async dig(block) { assert.ok(block.position.equals(target)) }
  }
  bot.world = rayWorld(bot.blockAt)
  const walked = []
  await executeHumanAction(bot, 'dig_block', {
    x: target.x, y: target.y, z: target.z, dimension: 'minecraft:overworld'
  }, {
    survival: true, awarenessAt: () => ({}), assertAllowed() {}, assertActive() {},
    isForbidden: () => false, canBreak: () => true,
    navigate: async stand => {
      walked.push(stand)
      bot.entity.position = stand.offset(.5, 0, .5)
    }
  })
  assert.ok(walked.length > 0,
    'a target five blocks away must produce at least one approach attempt')
})

test('the approach search still refuses a stand with no support or no sight', async () => {
  const target = new Vec3(6, 64, 0)
  const bot = {
    entity: { position: new Vec3(0.5, 64, 0.5), eyeHeight: 1.62 },
    // The target exists, but every candidate cell is air with no floor: no legal
    // standing place exists anywhere in the widened search. The ray is blocked
    // so the Bot cannot already reach the target from where it stands.
    blockAt: position => position.equals(target)
      ? { name: 'stone', position, boundingBox: 'block', getProperties: () => ({}) }
      : { name: 'air', position, boundingBox: 'empty', getProperties: () => ({}) },
    world: { raycast: (origin, direction, distance) => ({ position: origin.plus(direction.scaled(distance)).floored() }) }
  }
  const walked = []
  await assert.rejects(executeHumanAction(bot, 'dig_block', {
    x: target.x, y: target.y, z: target.z, dimension: 'minecraft:overworld'
  }, {
    survival: true, awarenessAt: () => ({}), assertAllowed() {}, assertActive() {},
    isForbidden: () => false, canBreak: () => true,
    navigate: async stand => { walked.push(stand) }
  }), /站位|够不到/)
  assert.equal(walked.length, 0, 'no candidate may be walked to when none is legal')
})

test('a task dig refuses the block supporting its own return tread', async () => {
  // Rounds 58 and 61 both ended in "来路已改变" while the Bot stood inside a
  // shaft it had just cut. In round 61 the descent recorded (-7,64,19) ..
  // (-7,61,22); the stone chain then dispatched dig_block at (-7,60,22), which
  // is the support of the deepest recorded tread. stair_exit then saw
  // floorHeld === false, found no sidestep, and reported a lost route.
  const target = new Vec3(-7, 60, 22)
  const bot = {
    entity: { position: new Vec3(-6.5, 60, 23.7) },
    blockAt: p => ({ name: 'stone', position: p, boundingBox: 'block' }),
    world: { raycast: () => ({ position: target }) },
    canDigBlock: () => true,
    dig: async () => assert.fail('the load-bearing cell must never be mined')
  }
  await assert.rejects(executeHumanAction(bot, 'dig_block', { x: -7, y: 60, z: 22 }, {
    survival: true, canBreak: () => true, assertActive() {},
    navigate: async () => {},
    treadSupportAt: point => point.equals(target)
  }), /支撑方块/)
})

test('a task dig still works on stone that carries no recorded tread', async () => {
  // Negative control: the guard is about the return route, not about mining.
  const target = new Vec3(-7, 60, 22)
  let dug = null
  const bot = {
    entity: { position: new Vec3(-6.5, 60, 23.7) },
    blockAt: approachWorld(target),
    canDigBlock: () => true,
    dig: async block => { dug = block.position }
  }
  bot.world = rayWorld(bot.blockAt)
  await executeHumanAction(bot, 'dig_block', { x: -7, y: 60, z: 22 }, {
    survival: true, canBreak: () => true, assertActive() {},
    navigate: async () => {},
    treadSupportAt: () => false
  })
  assert.ok(dug && dug.equals(target), 'an ordinary stone face is still mined')
})
