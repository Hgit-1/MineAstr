'use strict'

const { resourceDigAccess, physicalTarget, verifiedContact } = require('./optical-ray')
const { WOOD_LOGS, clientItemCount } = require('./pickup-approach')
const { Vec3 } = require('vec3')
const { canProbeSoil, isSupportingBot } = require('./survival-actions')
const { structureVetoAt } = require('./structure-veto')

// `options.awarenessAt` is the server view; the threshold comes from the shared
// veto so place/dig never drift from the navigation policy again.
function structureVetoError(point, options, noun = '目标位置') {
  const refusal = structureVetoAt(point, {
    awarenessAt: options?.awarenessAt,
    structureVetoThreshold: options?.structureVetoThreshold
  })
  return refusal ? `${noun}属于受保护或高置信人工结构（${refusal.clause}）` : null
}

const ARMOR_MATERIAL = { leather: 1, golden: 2, chainmail: 3, iron: 4, diamond: 5, netherite: 6 }
const ARMOR_SLOT = { helmet: 'head', chestplate: 'torso', leggings: 'legs', boots: 'feet' }
const DIRECTIONS = [new Vec3(1, 0, 0), new Vec3(-1, 0, 0), new Vec3(0, 1, 0), new Vec3(0, -1, 0), new Vec3(0, 0, 1), new Vec3(0, 0, -1)]

async function executeHumanAction(bot, type, args = {}, options = {}) {
  if (!bot?.entity) throw new Error('Bot 尚未进入服务器')
  if (['equip_best', 'place_block', 'craft'].includes(type) && options.inventoryDegraded
      && typeof options.serverAuthority !== 'function') {
    throw new Error('当前 NeoForge 会话无法可靠解码动态物品，且服务端权威背包通道不可用')
  }
  if (type === 'equip_best') {
    if (options.inventoryDegraded) {
      const result = await options.serverAuthority('inventory_equip_best', {})
      options.emit?.({ type: 'equipment_updated', equipped: result.equipped || [], authority: 'minecraft_server' })
      return result
    }
    return equipBest(bot, options)
  }
  if (type === 'inspect_entity') return inspectEntity(bot, args)
  if (type === 'sleep') return sleepInBed(bot, args, options)
  if (type === 'pickup_item') return pickupItem(bot, args, options)
  if (type === 'craft') {
    // A NeoForge-degraded session cannot read its recipe book or decode dynamic
    // recipe components, so mineflayer's `bot.craft` has nothing to search. The
    // server, however, has the full vanilla RecipeManager and its own copy of
    // the inventory, and can match a stock 1.21.1 recipe, consume the real
    // materials and insert the real output. That path was wired for the iron
    // chain (`survival_craft`); routing `craft` through it is what lets the
    // planks/door/slab/fence plans run at all instead of reporting 材料不足.
    //
    // It is only legal inside a survival run: the server checks a per-action
    // lease (`task_id`) before it will touch the inventory. Outside a run the
    // honest answer is still "not available", not a server round trip.
    if (options.inventoryDegraded) {
      if (!options.survival || !(options.taskId || args.task_id)) {
        throw new Error('当前 NeoForge 会话无法可靠解码动态配方；服务端合成只在有界生存运行内可用')
      }
      const count = boundedInteger(args.count, 1, 1, 16)
      const result = await options.serverAuthority('survival_craft', {
        task_id: options.taskId || args.task_id,
        item_id: String(args.item_id || args.item_name || ''), count
      })
      options.emit?.({ type: 'craft_completed', item_id: result.item_id,
                       count: result.crafted_count || count, authority: 'minecraft_server' })
      return result
    }
    return craftItem(bot, args, options)
  }
  if (type === 'place_block') return placeBlock(bot, args, options)
  if (type === 'dig_block') return digBlock(bot, args, options)
  throw new Error(`不支持的拟人动作：${type}`)
}

async function equipBest(bot, options) {
  const equipped = []
  const items = bot.inventory?.items?.() || []
  for (const [suffix, destination] of Object.entries(ARMOR_SLOT)) {
    const candidate = items.filter(item => String(item.name || '').endsWith(`_${suffix}`))
      .sort((left, right) => armorScore(right.name) - armorScore(left.name))[0]
    if (!candidate) continue
    options.assertActive?.()
    await bot.equip(candidate, destination)
    equipped.push({ destination, item_id: String(candidate.name), count: Number(candidate.count) || 1 })
  }
  const weapon = items.filter(item => /(?:^|_)(?:sword|axe)$/.test(String(item.name || '')))
    .sort((left, right) => weaponScore(right.name) - weaponScore(left.name))[0]
  if (weapon) {
    options.assertActive?.()
    await bot.equip(weapon, 'hand')
    equipped.push({ destination: 'hand', item_id: String(weapon.name), count: Number(weapon.count) || 1 })
  }
  options.emit?.({ type: 'equipment_updated', equipped })
  return { operation: 'equip_best', equipped }
}

function inspectEntity(bot, args) {
  const maximum = boundedInteger(args.distance, 16, 1, 32)
  const entityId = Number(args.entity_id)
  const wanted = String(args.entity_name || '').toLowerCase()
  const candidates = Object.values(bot.entities || {}).filter(entity => entity && entity !== bot.entity && entity.position)
  const entity = candidates.find(item => Number.isFinite(entityId) && item.id === entityId)
    || candidates.find(item => wanted && entityName(item).toLowerCase() === wanted)
  if (!entity || entity.position.distanceTo(bot.entity.position) > maximum) throw new Error('目标实体不在可观察范围内')
  return {
    operation: 'inspect_entity', entity: {
      id: entity.id, name: entityName(entity), type: String(entity.type || ''),
      distance: round(entity.position.distanceTo(bot.entity.position)), position: vector(entity.position),
      width: finite(entity.width), height: finite(entity.height), on_ground: Boolean(entity.onGround)
    }
  }
}

async function sleepInBed(bot, args, options) {
  const radius = boundedInteger(args.distance, 16, 2, 32)
  const ids = Object.values(bot.registry?.blocksByName || {})
    .filter(block => String(block.name || '').endsWith('_bed')).map(block => block.id)
  if (!ids.length || typeof bot.findBlock !== 'function') throw new Error('当前协议中没有可识别的床')
  const bed = bot.findBlock({ matching: ids, maxDistance: radius })
  if (!bed) throw new Error('附近没有可用床')
  options.assertAllowed?.(bed.position, args.dimension)
  if (bot.entity.position.distanceTo(bed.position) > 4) await options.navigate(bed.position, { ...args, tolerance: 3 })
  options.assertActive?.()
  if (typeof bot.sleep !== 'function') throw new Error('当前 Mineflayer 不支持睡觉')
  await bot.sleep(bed)
  options.emit?.({ type: 'agent_sleeping', position: vector(bed.position) })
  return { operation: 'sleep', position: vector(bed.position), sleeping: Boolean(bot.isSleeping) }
}

async function pickupItem(bot, args, options) {
  const id = Number(args.entity_id)
  if (!Number.isInteger(id)) throw new Error('拾取任务需要明确的掉落物实体 ID')
  const entity = bot.entities?.[id]
  if (!entity?.position || !['object', 'item'].includes(String(entity.type || '').toLowerCase())
      && !/item/i.test(String(entity.name || ''))) throw new Error('指定实体不是可确认的掉落物')
  options.assertAllowed?.(entity.position, args.dimension)
  await options.navigate(entity.position, { ...args, tolerance: 1 })
  options.assertActive?.()
  const deadline = Date.now() + boundedInteger(args.timeout_seconds, 8, 2, 30) * 1000
  while (Date.now() < deadline && bot.entities?.[id]) await delay(100)
  if (bot.entities?.[id]) throw new Error('到达掉落物位置后仍未确认拾取成功')
  options.emit?.({ type: 'item_pickup_completed', entity_id: id })
  return { operation: 'pickup_item', entity_id: id, picked_up: true }
}

async function craftItem(bot, args, options) {
  const requested = normalizeName(args.item_id || args.item_name)
  const item = bot.registry?.itemsByName?.[requested] || bot.registry?.itemsByName?.[requested.split(':').pop()]
  if (!item) throw new Error(`无法识别合成目标：${requested}`)
  const count = boundedInteger(args.count, 1, 1, 64)
  let table = null
  const tableId = bot.registry?.blocksByName?.crafting_table?.id
  if (Number.isInteger(tableId) && typeof bot.findBlock === 'function') {
    table = bot.findBlock({ matching: tableId, maxDistance: boundedInteger(args.distance, 16, 2, 32) })
  }
  if (table && bot.entity.position.distanceTo(table.position) > 4) {
    options.assertAllowed?.(table.position, args.dimension)
    await options.navigate(table.position, { ...args, tolerance: 3 })
  }
  options.assertActive?.()
  const recipes = bot.recipesFor?.(item.id, null, 1, table) || []
  if (!recipes.length) throw new Error(`当前背包和工作台无法合成：${requested}`)
  await bot.craft(recipes[0], count, table)
  options.emit?.({ type: 'craft_completed', item_id: requested, count })
  return { operation: 'craft', item_id: requested, count, crafting_table: table ? vector(table.position) : null }
}

async function placeBlock(bot, args, options) {
  const target = coordinate(args)
  options.assertAllowed?.(target, args.dimension)
  const veto = structureVetoError(target, options)
  if (veto) throw new Error(veto)
  if (bot.entity.position.distanceTo(target) > 5) await options.navigate(target, { ...args, tolerance: 4 })
  options.assertActive?.()
  const current = bot.blockAt(target)
  if (current && !['air', 'cave_air', 'void_air', 'water', 'tall_grass', 'short_grass'].includes(String(current.name || ''))) {
    throw new Error('目标位置不可安全替换')
  }
  const requested = normalizeName(args.item_id || args.item_name)
  if (!requested) throw new Error('放置方块需要背包物品 ID')
  let item = null
  // The NeoForge session cannot decode dynamic item components, so the client's
  // own hotbar is frequently empty even though the server knows better. In that
  // case the *server* picks the hotbar slot and the proxy path below sends the
  // placement with the slot the server confirmed.
  let selection = null
  if (options.inventoryDegraded) {
    selection = await options.serverAuthority('inventory_select', { item_id: requested })
  } else {
    item = (bot.inventory?.items?.() || []).find(entry => normalizeName(entry.name) === requested
      || normalizeName(entry.name).split(':').pop() === requested.split(':').pop())
    if (!item) throw new Error(`背包中没有可放置物品：${requested}`)
  }
  let reference = null
  let face = null
  for (const direction of DIRECTIONS) {
    const candidate = bot.blockAt(target.minus(direction))
    if (candidate && candidate.boundingBox === 'block' && !options.awarenessAt?.(candidate.position)?.protected) {
      reference = candidate
      face = direction
      break
    }
  }
  if (!reference) throw new Error('目标位置周围没有安全支撑面')
  if (item) {
    await bot.equip(item, 'hand')
  } else if (Number.isInteger(selection?.selected_hotbar_slot)) {
    // Mirror the server's choice locally so mineflayer's own packet built from
    // `bot.heldItem` points at the same slot. `setQuickBarSlot` only sends
    // `held_item_slot`, it does not move items, so this grants nothing.
    if (typeof bot.setQuickBarSlot === 'function' && bot.quickBarSlot !== selection.selected_hotbar_slot) {
      bot.setQuickBarSlot(selection.selected_hotbar_slot)
    }
  }
  options.assertActive?.()
  if (options.recheck && !options.recheck()) throw new Error('目标位置已不满足放置条件')
  // Keep the view when the crosshair already hits a usable support face for
  // this target. Directional or half-height blocks keep ordinary placement.
  const facing = aimedBuildingFace(bot, target, requested, options)
  if (facing) ({ reference, face } = facing)
  if (bot.heldItem) {
    if (facing && typeof bot._placeBlockWithOptions === 'function') {
      await bot._placeBlockWithOptions(reference, face, { swingArm: 'right', forceLook: 'ignore' })
    } else await bot.placeBlock(reference, face)
  } else if (typeof bot._client?.write === 'function') {
    // A NeoForge session cannot decode dynamic item components, so the client's
    // hotbar copy is empty while the server holds the real stack. mineflayer's
    // `_genericPlace` refuses that state with "must be holding an item to place"
    // before any packet is sent - which is the literal reason this project never
    // placed a block in game. The packet itself does not carry the item in
    // 1.21.1: the server resolves it from the slot the server already selected
    // via `inventory_select`. So send the same vanilla `block_place` payload
    // mineflayer would have sent, with the server-confirmed slot.
    if (!Number.isInteger(selection?.selected_hotbar_slot)) {
      throw new Error('当前会话无法解码背包，且服务端没有确认可放置的物品槽位')
    }
    await placeThroughPacket(bot, reference, face, Boolean(facing))
  } else {
    throw new Error('must be holding an item to place')
  }
  const after = await confirmPlaced(bot, target, requested)
  options.emit?.({ type: 'block_place_completed', position: vector(target), item_id: requested })
  return { operation: 'place_block', position: vector(target), block: after, item_id: requested }
}

// Wait for the block update instead of reading the cell once.
//
// A single `bot.blockAt(target)` right after the packet reads the *old* state:
// the server placed the block (inventory 6 -> 5, cell becomes dirt) while the
// client-side chunk copy had not received the update yet, so a correct
// placement was reported as "放置后未观察到方块". The server is the authority,
// but the client must at least wait for the update it is entitled to.
async function confirmPlaced(bot, target, requested, timeoutMilliseconds = 2500) {
  const settled = () => {
    const block = bot.blockAt(target)
    const name = String(block?.name || '')
    return name && !['air', 'cave_air', 'void_air'].includes(name) ? name : null
  }
  const immediate = settled()
  if (immediate) return immediate
  const update = new Promise(resolve => {
    const channel = `blockUpdate:${target}`
    const listener = () => {
      const name = settled()
      if (name) {
        bot.removeListener(channel, listener)
        resolve(name)
      }
    }
    bot.on(channel, listener)
    setTimeout(() => {
      bot.removeListener(channel, listener)
      resolve(settled())
    }, timeoutMilliseconds).unref?.()
  })
  const name = await update
  if (!name) {
    throw new Error(`放置后未观察到方块（目标 ${requested}；服务端可能已放置但客户端未收到更新）`)
  }
  return name
}

// Vanilla `block_place` for a degraded session.
//
// Field order and types come from minecraft-data 1.21.1
// (`protocol.play.toServer.types.packet_block_place`): hand, location,
// direction, cursorX/Y/Z as f32, insideBlock, sequence. The cursor is the point
// on the reference face that the placement is aimed at; 0.5/0.5/0.5 plus half
// the face vector is the same centre of face mineflayer uses.
// Keep cursor coordinates and orientation-sensitive recipes on the original path.
const SIMPLE_BUILDING_ITEMS = /^(?:minecraft:)?(?:dirt|stone|cobblestone|andesite|diorite|granite|deepslate|cobbled_deepslate|bricks|stone_bricks|glass|(?:oak|spruce|birch|jungle|acacia|dark_oak|mangrove|cherry|bamboo|crimson|warped)_planks)$/
function aimedBuildingFace(bot, target, requested, options) {
  const { position, eyeHeight, yaw, pitch } = bot.entity
  if (!SIMPLE_BUILDING_ITEMS.test(requested) || typeof bot.world?.raycast !== 'function'
      || ![eyeHeight, yaw, pitch].every(Number.isFinite)) return null
  const eye = position.offset(0, eyeHeight, 0)
  const view = new Vec3(-Math.sin(yaw) * Math.cos(pitch), Math.sin(pitch), -Math.cos(yaw) * Math.cos(pitch))
  const hit = bot.world.raycast(eye, view, 4.25)
  if (hit?.boundingBox !== 'block' || !hit.intersect || options.awarenessAt?.(hit.position)?.protected) return null
  const face = DIRECTIONS.find(direction => directionOf(direction) === hit.face)
  if (!face || !hit.position.plus(face).equals(target)) return null
  const center = hit.position.offset(.5 + face.x * .5, .5 + face.y * .5, .5 + face.z * .5)
  if (center.distanceTo(hit.intersect) > .125 || eye.distanceTo(center) > 4.25) return null
  // prismarine-world skips unloaded cells, so confirm that this short ray
  // doesn't cross a missing chunk before trusting its hit.
  for (let distance = 0; distance < eye.distanceTo(hit.intersect); distance += .25) {
    if (!bot.blockAt(eye.plus(view.scaled(distance)))) return null
  }
  return { reference: hit, face }
}

async function placeThroughPacket(bot, reference, face, keepView = false) {
  const dx = 0.5 + face.x * 0.5
  const dy = 0.5 + face.y * 0.5
  const dz = 0.5 + face.z * 0.5
  const look = reference.position.offset(dx, dy, dz)
  if (!keepView && typeof bot.lookAt === 'function') await bot.lookAt(look, true)
  if (typeof bot.swingArm === 'function') bot.swingArm('right')
  bot._client.write('block_place', {
    hand: 0,
    location: reference.position,
    direction: directionOf(face),
    cursorX: dx,
    cursorY: dy,
    cursorZ: dz,
    insideBlock: false,
    sequence: 0
  })
}

function directionOf(vector) {
  if (vector.y < 0) return 0
  if (vector.y > 0) return 1
  if (vector.z < 0) return 2
  if (vector.z > 0) return 3
  if (vector.x < 0) return 4
  if (vector.x > 0) return 5
  throw new Error('放置面方向无效')
}

function gatherableResource(name) {
  return WOOD_LOGS.test(name) || /^(?:(?:deepslate_)?[a-z]+_ore|stone|cobblestone|deepslate|cobbled_deepslate|blackstone)$/.test(name)
}
function accessFrom(bot, feet, target, options) {
  const eye = feet.offset(0, bot.entity.eyeHeight || 1.62, 0)
  return resourceDigAccess(bot, target, options, eye, gatherableResource(bot.blockAt(target)?.name))
}

// How far the approach search reaches, and how many standings it will actually
// walk to. ±3 with three tries missed every trunk 4-6 blocks away (rounds 40,
// 45, 46, 55: 30 x "没有找到能安全走到且够得着目标的站位"). Both numbers are
// work budgets: they widen the *search*, not the safety rule - every candidate
// still has to pass forbidden cells, support, liquid and sight-line checks.
const APPROACH_REACH = 5
const APPROACH_DEPTH = [0, -1, 1, -2, 2, -3, 3, -4]
const APPROACH_TRIES = 6
// Round 73 measured what a failed approach really costs: one `navigate` that
// never lands burns its whole 5 s budget, so six candidates cost 30 s and the
// descent's 60 s dispatch budget died before the shaft was a single step deep
// (three dead descents per run, 36% of the round). A timeout is therefore a
// result: after the first full-budget failure the search only still offers the
// cell the Bot already stands in, and stops as soon as that is gone.

async function approachSurvivalDig(bot, target, args, options) {
  const reach = Number.isFinite(Number(options.approachReach)) ? Number(options.approachReach) : APPROACH_REACH
  const tries = Number.isFinite(Number(options.approachTries)) ? Number(options.approachTries) : APPROACH_TRIES
  const reachable = () => {
    const position = bot.entity.position
    return !isSupportingBot(position, target) && accessFrom(bot, position, target, options)
  }
  if (reachable()) return
  if (!options.navigate) throw new Error('当前站位够不到可见目标')
  const starts = []
  for (let dx = -reach; dx <= reach; dx++) for (let dz = -reach; dz <= reach; dz++) for (const dy of APPROACH_DEPTH) {
    const stand = target.offset(dx, dy, dz)
    const support = stand.offset(0, -1, 0)
    const head = stand.offset(0, 1, 0)
    const center = stand.offset(.5, 0, .5)
    if ([stand, head, support].some(p => options.isForbidden?.(p)) || isSupportingBot(center, target)
        || stand.y < Math.floor(bot.entity.position.y) - 4 || ![stand, head].every(p => /^(air|cave_air|void_air)$/.test(bot.blockAt(p)?.name || ''))) continue
    const ground = bot.blockAt(support)
    if (ground?.boundingBox !== 'block' || /lava|magma|cactus|dripstone|campfire/.test(ground.name)
        || ground.getProperties?.().waterlogged === true || !accessFrom(bot, center, target, options)) continue
    const horizontal = Math.hypot(center.x - bot.entity.position.x, center.z - bot.entity.position.z)
    starts.push({ stand, score: horizontal + Math.abs(center.y - bot.entity.position.y) * 1.5 })
  }
  starts.sort((a, b) => a.score - b.score)
  let stalled = false
  let tried = 0
  for (const { stand } of starts) {
    if (tried >= tries) break
    // After a full-budget miss, only a stance the Bot already occupies is still
    // worth asking for: every other candidate would pay the same failed budget
    // again. Round 73 lost three whole descents to exactly that (60 s each, 36%
    // of the run).
    //
    // The test for "already occupies" must be the Bot's own cell, not a radius
    // around it. A naive radius is satisfied by every candidate at once when the
    // Bot never moves - which is precisely the stalled case - so the guard let
    // all six through and re-paid the budget six times.
    if (stalled) {
      const here = bot.entity.position.floored()
      if (!stand.equals(here)) break
    }
    tried += 1
    const before = bot.entity.position
    try { await options.navigate(stand, { ...args, tolerance: 0, timeout_seconds: 5 }) } catch (_) { options.assertActive?.() }
    if (reachable()) return
    // No movement at all and still not in reach: the budget is spent, not
    // "the next candidate will be different".
    if (bot.entity.position.distanceTo(before) < 0.5) stalled = true
  }
  throw new Error('没有找到能安全走到且够得着目标的站位')
}

async function digBlock(bot, args, options) {
  const target = coordinate(args)
  options.assertAllowed?.(target, args.dimension)
  if (options.survival && options.treadSupportAt?.(target)) throw new Error('不能挖掉原路台阶的支撑方块')
  const probeOptions = { canBreak: options.canBreak, isForbidden: options.isForbidden }
  if (args.probe === true) {
    if (!canProbeSoil(bot, target, probeOptions)) throw new Error('目标不再是可以原地安全探挖的土层')
  } else if (options.survival && !options.recheck) {
    const initial = bot.blockAt(target)
    if (!initial || options.canBreak?.(initial) === false || structureVetoError(target, options)) throw new Error('服务端策略禁止破坏该方块')
    await approachSurvivalDig(bot, target, args, options)
    options.assertActive?.()
    if (bot.blockAt(target)?.name !== initial.name) throw new Error('走近后目标方块已经改变')
    const layer = accessFrom(bot, bot.entity.position, target, options)?.cover
    if (layer) {
      const here = bot.entity.position.floored(), p = layer.position
      const stillCover = () => bot.entity.onGround && bot.entity.position.floored().equals(here)
        && bot.blockAt(target)?.name === initial.name && bot.blockAt(p)?.name === layer.name
        && accessFrom(bot, bot.entity.position, target, options)?.cover?.position.equals(p)
      if (!stillCover()) throw new Error('遮挡物或落脚点已改变')
      await digBlock(bot, { x: p.x, y: p.y, z: p.z, dimension: args.dimension }, {
        ...options, recheck: stillCover, exactCover: true, trackOrePickup: false, requireDigAuthority: options.inventoryDegraded
      })
      options.assertActive?.()
      if (bot.blockAt(target)?.name !== initial.name || !physicalTarget(bot, target)) throw new Error('移除薄层后仍不能命中目标')
      options.emit?.({ type: 'survival_cover_cleared', position: p, target, cover: layer.name })
    }
  } else if (bot.entity.position.distanceTo(target) > 5) {
    await options.navigate(target, { ...args, tolerance: 4 })
  }
  options.assertActive?.()
  const block = bot.blockAt(target)
  if (!block || ['air', 'cave_air', 'void_air'].includes(String(block.name || ''))) throw new Error('目标位置没有可挖掘方块')
  if (options.canBreak && !options.canBreak(block)) throw new Error('服务端策略禁止破坏该方块')
  const veto = structureVetoError(target, options, '目标方块')
  if (veto) throw new Error(veto)
  const exactDig = options.survival && (options.exactCover || /_ore$/.test(block.name) || (!options.recheck && args.probe !== true))
  let tool = null
  if ((options.inventoryDegraded || options.beforeProbeFloorDig) && typeof options.serverAuthority === 'function') {
    const coords = { x: target.x, y: target.y, z: target.z, dimension: String(args.dimension || 'minecraft:overworld') }
    tool = exactDig && options.selectDigTarget ? await options.selectDigTarget(coords)
      : await options.serverAuthority('inventory_select_tool', coords)
  }
  // A drop in the player's pickup box often disappears before the *next*
  // task starts. Sample the real bag before the break, not the client stack.
  let rawIronBefore = null, woodBefore = null
  const wood = WOOD_LOGS.test(block.name)
  if (options.trackOrePickup && options.survival && (wood || /^(?:deepslate_)?iron_ore$/.test(block.name))) {
    const id = wood ? block.name : 'raw_iron'
    if (options.inventoryDegraded) {
      try {
        const bag = await options.serverAuthority('item_drops', { id }, 1500)
        if (bag?.dimension === (args.dimension || 'minecraft:overworld') && Number.isSafeInteger(bag.count) && bag.count >= 0) {
          if (wood) woodBefore = bag.count
          else rawIronBefore = bag.count
        }
      } catch (_) { /* An unavailable baseline never proves a pickup. */ }
    } else if (wood) woodBefore = clientItemCount(bot, id)
  }
  options.assertActive?.()
  if (options.recheck && !options.recheck()) throw new Error('台阶的站位或安全条件已改变')
  let digFace
  if (exactDig) {
    let hit = physicalTarget(bot, target)
    if (options.selectDigTarget) {
      const a = tool?.outline_hit
      hit = a && tool.target_block === `minecraft:${block.name}`
        && verifiedContact(bot, target, new Vec3(a.x, a.y, a.z), a.face)
    }
    if (!hit || bot.blockAt(target)?.name !== block.name) throw new Error('采集前未确认首个命中方块就是目标方块')
    if (hit.intersect) {
      const point = hit.intersect.clone(), face = hit.face
      const recheck = () => {
        options.assertActive?.()
        return (!options.recheck || options.recheck()) && bot.blockAt(target)?.name === block.name
          && !!verifiedContact(bot, target, point, face) && !options.isForbidden?.(target)
          && !structureVetoError(target, options) && !isSupportingBot(bot.entity.position, target)
          && !options.treadSupportAt?.(target)
      }
      if (!recheck()) throw new Error('目标面已被遮挡')
      digFace = { mineastrContact: { point, face, recheck } }
    } else {
      throw new Error('未取得可交互的实际命中点')
    }
  }
  if (args.probe === true && !canProbeSoil(bot, target, probeOptions)) throw new Error('探挖开始前站位或土层已改变')
  const ticks = tool?.break_ticks
  const authorityMatches = tool?.target_block === `minecraft:${block.name}`
    && bot.blockAt(target)?.name === block.name && Number.isSafeInteger(ticks) && ticks >= 1 && ticks <= 12000
  if (options.requireDigAuthority && (!authorityMatches || ticks > 60)) {
    throw new Error('服务端未确认该方块可安全清除')
  }
  const directProbe = typeof options.beforeProbeFloorDig === 'function' && typeof options.recheck === 'function'
    && target.equals(bot.entity.position.floored().offset(0, -1, 0))
    && /^(?:grass_block|dirt|coarse_dirt|rooted_dirt|sand|red_sand)$/.test(block.name)
    && authorityMatches && ticks <= 60
  if (options.beforeProbeFloorDig && !directProbe) throw new Error('服务端未确认该脚下土层可安全探挖')
  if (options.survival && isSupportingBot(bot.entity.position, target) && !directProbe) {
    throw new Error('生存采集不能破坏 Bot 脚下的支撑方块')
  }
  // The recorded return route is the only way out of the shaft. Mining the
  // block under one of its treads destroys that route while the Bot is still
  // inside it (rounds 58 and 61 both ended in "来路已改变" this way), so the
  // cell is refused and the planner picks stone that is not load-bearing.
  if (options.survival && options.treadSupportAt?.(target)) throw new Error('不能挖掉原路台阶的支撑方块')
  if (typeof bot.canDigBlock === 'function' && !bot.canDigBlock(block)) throw new Error('当前距离或工具无法安全挖掘目标')
  if (options.survival && (headUnderwater(bot) || bot.blockAt?.(target.offset(0, 1, 0))?.name === 'water')) {
    throw new Error('跳过可能导致长时间潜水的采集点')
  }
  const originalDigTime = bot.digTime
  if (authorityMatches && typeof originalDigTime === 'function') {
    // The NeoForge client may not know the equipped stack. Use the server's
    // actual break progress, with two extra ticks for packet scheduling.
    bot.digTime = candidate => candidate === block ? (ticks + 2) * 50 : originalDigTime.call(bot, candidate)
  }
  const safety = options.survival && typeof bot.on === 'function' ? () => {
    if (bot.targetDigBlock === block && headUnderwater(bot)) bot.stopDigging?.()
  } : null
  if (safety) bot.on('physicsTick', safety)
  const started = options.recordDig ? performance.now() : 0
  try {
    if (directProbe) options.beforeProbeFloorDig()
    await bot.dig(block, true, digFace)
  } finally {
    if (safety) bot.removeListener('physicsTick', safety)
    if (bot.digTime !== originalDigTime) bot.digTime = originalDigTime
  }
  options.recordDig?.({ target, block: block.name, elapsedMs: performance.now() - started,
    tool: authorityMatches ? tool.selected_item?.item_id ?? null : null,
    breakTicks: authorityMatches ? ticks : null })
  options.emit?.({ type: 'block_dig_completed', position: vector(target), block: String(block.name || '') })
  return { operation: 'dig_block', position: vector(target), block: String(block.name || ''),
    ...(woodBefore !== null ? { pickup_count_before: woodBefore } : {}),
    ...(rawIronBefore !== null ? { raw_iron_before: rawIronBefore } : {}) }
}

function headUnderwater(bot) {
  const eye = bot.entity.position.offset(0, bot.entity.eyeHeight || 1.62, 0)
  const block = bot.blockAt?.(eye)
  return block?.name === 'water' || block?.getProperties?.().waterlogged === true
}

function armorScore(name) {
  const value = String(name || '')
  for (const [material, score] of Object.entries(ARMOR_MATERIAL)) if (value.startsWith(`${material}_`)) return score
  return 0
}

function weaponScore(name) {
  const value = String(name || '')
  const suffix = value.endsWith('_sword') ? 2 : value.endsWith('_axe') ? 1 : 0
  return armorScore(value.replace(/_(?:sword|axe)$/, '_helmet')) * 10 + suffix
}

function coordinate(args) {
  const values = ['x', 'y', 'z'].map(name => Number(args[name]))
  if (!values.every(Number.isFinite) || values.some(value => Math.abs(value) > 30_000_000)) throw new Error('动作坐标无效')
  return new Vec3(Math.floor(values[0]), Math.floor(values[1]), Math.floor(values[2]))
}

function normalizeName(value) { return String(value || '').trim().toLowerCase().replace(/^minecraft:/, '') }
function entityName(entity) { return String(entity.username || entity.displayName || entity.name || entity.type || '') }
function vector(value) { return { x: round(value.x), y: round(value.y), z: round(value.z) } }
function round(value) { return Math.round(Number(value) * 100) / 100 }
function finite(value) { return Number.isFinite(value) ? Number(value) : null }
function boundedInteger(value, fallback, min, max) {
  const parsed = Number.parseInt(String(value ?? ''), 10)
  return Number.isFinite(parsed) ? Math.max(min, Math.min(max, parsed)) : fallback
}
function delay(ms) { return new Promise(resolve => setTimeout(resolve, ms)) }

module.exports = { ARMOR_SLOT, armorScore, executeHumanAction, inspectEntity, weaponScore }
