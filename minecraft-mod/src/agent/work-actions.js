'use strict'

const { Vec3 } = require('vec3')
const { terrainLiquid } = require('./navigation-policy')
const { clientItemCount, WOOD_LOGS, takePickupBaseline, takeOreBaseline } = require('./pickup-approach')
const { eyePosition, opticalPointVisible } = require('./optical-ray')

async function executeWorkAction(bot, type, args = {}, options = {}) {
  if (!bot?.entity) throw new Error('Bot 尚未进入服务器')
  if (type === 'farm_tend') return tendFarm(bot, args, options)
  if (type === 'collect_items') return collectItems(bot, args, options)
  if (type === 'interact_entity') return interactEntity(bot, args, options)
  throw new Error(`不支持的工作流动作：${type}`)
}

async function tendFarm(bot, args, options) {
  requireAuthority(options)
  const center = coordinate(args)
  const radius = boundedInteger(args.radius, 6, 1, 8)
  const maximum = boundedInteger(args.max_count, 32, 1, 64)
  const rawCrop = args.crop_id ?? ''
  if (typeof rawCrop !== 'string' || rawCrop.length > 80 || (rawCrop && !/^(?:[a-z0-9_.-]+:)?[a-z0-9_./-]+$/.test(rawCrop))) {
    throw new Error('作物 ID 无效')
  }
  const cropId = rawCrop && (rawCrop.includes(':') ? rawCrop : `minecraft:${rawCrop}`)
  const keepSeeds = args.keep_count ?? 0
  if (!Number.isInteger(keepSeeds) || keepSeeds < 0 || keepSeeds > 2304) throw new Error('种子保留量必须是 0 到 2304 的整数')
  options.assertAllowed?.(center, args.dimension)
  if (bot.entity.position.distanceTo(center) > 5) {
    await options.navigate(center, { ...args, tolerance: 4 })
  }
  options.assertActive?.()
  const dimension = String(args.dimension || bot.game?.dimension || 'minecraft:overworld')
    .replace(/^(overworld|the_nether|the_end)$/, 'minecraft:$1')
  const scan = await options.serverAuthority('farm_scan', {
    x: Math.floor(center.x), y: Math.floor(center.y), z: Math.floor(center.z),
    dimension, radius, max_count: maximum, ...(cropId && { crop_id: cropId })
  })
  const crops = Array.isArray(scan?.crops)
    ? scan.crops.filter(crop => (!cropId || crop.block_id === cropId)
      && !options.isForbidden?.(coordinate(crop), dimension)).slice(0, maximum) : []
  const harvested = []
  const failures = []
  for (const crop of crops) {
    options.assertActive?.()
    const target = coordinate(crop)
    try {
      options.assertAllowed?.(target, dimension)
      if (bot.entity.position.distanceTo(target) > 5) {
        await options.navigate(target, { x: target.x, y: target.y, z: target.z, dimension, tolerance: 4 })
      }
      options.assertActive?.()
      options.assertAllowed?.(target, dimension)
      bot.swingArm?.('right')
      const result = await options.serverAuthority('farm_harvest', {
        x: Math.floor(target.x), y: Math.floor(target.y), z: Math.floor(target.z), dimension,
        ...(cropId && { crop_id: cropId }), ...(keepSeeds && { keep_count: keepSeeds })
      })
      harvested.push(result)
      options.emit?.({
        type: 'crop_harvested', block_id: result.block_id || crop.block_id || null,
        position: vector(target), replanted: Boolean(result.replanted), authority: 'minecraft_server'
      })
    } catch (error) {
      failures.push({ position: vector(target), error: safeError(error) })
    }
  }
  if (crops.length > 0 && harvested.length === 0) {
    throw new Error(`检测到 ${crops.length} 株成熟作物，但全部收割失败：${failures[0]?.error || 'unknown'}`)
  }
  if (harvested.length) await delay(250)
  const pickup = harvested.length ? await collectItems(bot, {
    radius: Math.min(12, radius + 4), max_count: maximum * 2,
    timeout_seconds: boundedInteger(args.pickup_timeout_seconds, 20, 2, 120), dimension
  }, options) : { operation: 'collect_items', collected_entities: 0, entity_ids: [] }
  return {
    operation: 'farm_tend', authority: 'minecraft_server', center: vector(center), radius,
    crop_id: cropId || null, keep_count: keepSeeds,
    mature_detected: crops.length, harvested_count: harvested.length,
    replanted_count: harvested.filter(result => result.replanted === true).length,
    failed_count: failures.length, failures, pickup
  }
}

async function collectItems(bot, args, options) {
  const radius = boundedInteger(args.radius, 12, 1, 16)
  const maximum = boundedInteger(args.max_count, 32, 1, 128)
  const deadline = Date.now() + boundedInteger(args.timeout_seconds, 20, 2, 120) * 1000
  const attempted = new Set()
  const collected = []
  const requested = String(args.item_id || '').replace(/^minecraft:/, '')
  if (requested && options.survival && (options.inventoryDegraded || WOOD_LOGS.test(requested))) {
    return collectAuthoritativeDrops(bot, args, options, requested, radius, maximum, deadline)
  }
  // The client-side entity list can trail the dig receipt by a few hundred
  // milliseconds. Give a requested item one bounded wait before concluding it
  // does not exist, then classify the failure like the server path does.
  let waited = 0
  if (requested) {
    while (!matchingDrops(bot, requested, radius, options).length && Date.now() < deadline && waited < 2000) {
      options.assertActive?.()
      await delay(200)
      waited += 200
    }
  }
  let hazards = 0
  let navigationError = null
  while (Date.now() < deadline && collected.length < maximum) {
    options.assertActive?.()
    const candidate = (requested
      ? matchingDrops(bot, requested, radius, options)
      : Object.values(bot.entities || {}).filter(entity => isDroppedItem(entity)
        && !options.isForbidden?.(entity.position)))
      .filter(entity => !attempted.has(entity.id) && entity.position.distanceTo(bot.entity.position) <= radius)
      .sort((left, right) => left.position.distanceTo(bot.entity.position)
        - right.position.distanceTo(bot.entity.position))[0]
    if (!candidate) break
    attempted.add(candidate.id)
    options.assertAllowed?.(candidate.position, args.dimension)
    if (dropHazard(bot, candidate.position)) { hazards += 1; continue }
    try {
      await options.navigate(candidate.position, { ...args, tolerance: 1 })
    } catch (error) { options.assertActive?.(); navigationError = safeError(error) }
    const pickupDeadline = Math.min(deadline, Date.now() + 2500)
    while (Date.now() < pickupDeadline && bot.entities?.[candidate.id]) {
      options.assertActive?.()
      await delay(100)
    }
    options.assertActive?.()
    if (!bot.entities?.[candidate.id]) {
      collected.push(candidate.id)
      options.emit?.({ type: 'item_pickup_completed', entity_id: candidate.id, workflow: 'collect_items' })
    }
  }
  if (requested && collected.length === 0) {
    // Reaching a drop and failing to pick it up must not look like success; the
    // scheduler would then dispatch downstream nodes that need the item.
    const reason = hazards ? 'danger' : requested && !matchingDrops(bot, requested, radius, options).length
      ? 'no_entity' : navigationError ? 'unreachable' : 'stolen'
    throw pickupFailure(requested, { reason, detail: navigationError, waited: Math.round(waited / 1000) })
  }
  return {
    operation: 'collect_items', collected_entities: collected.length,
    attempted_entities: attempted.size, entity_ids: collected
  }
}

function matchingDrops(bot, requested, radius, options) {
  return Object.values(bot.entities || {}).filter(entity => isDroppedItem(entity)
    && entity.getDroppedItem?.()?.name === requested
    && entity.position.distanceTo(bot.entity.position) <= radius + 2
    && !options.isForbidden?.(entity.position))
}

// Blocks that make a dropped item not worth walking to. Lava and fire destroy
// the drop outright; a cactus or magma block would kill the Bot that stepped on
// it. `powder_snow` and `pointed_dripstone` are here for the same reason.
const PICKUP_HAZARD_BLOCKS = /^(?:lava|fire|soul_fire|campfire|magma_block|cactus|powder_snow|pointed_dripstone)$/

function dropHazard(bot, point, dryOnly = false) {
  const cell = point.floored()
  for (const candidate of [cell, cell.offset(0, -1, 0), cell.offset(0, 1, 0)]) {
    const block = bot.blockAt?.(candidate)
    const name = String(block?.name || '')
    if (PICKUP_HAZARD_BLOCKS.test(name) || (dryOnly && terrainLiquid(block))) return name
  }
  // A drop more than one block below the feet is inside the shaft the Bot just
  // dug. Climbing back out is not part of collecting; the descent's own treads
  // are the only legal way down.
  if (cell.y < Math.floor(bot.entity.position.y + 0.01) - 1) return 'deep'
  return null
}

// A failed pickup is a classified result, not one sentence. The scheduler has to
// tell "the drop entity never spawned" (wait longer, or the server ate it) from
// "another entity took it" (nothing to do here) from "it fell somewhere lethal"
// (never walk there). Round 72 lost 9.9 s re-digging a second log after the
// first pickup failed with one opaque message.
function pickupFailure(requested, failure) {
  const { reason, detail, waited } = failure
  const text = {
    danger: `掉落物掉进危险处（${detail || '岩浆/火/深坑'}）；拒绝靠近`,
    stolen: '掉落物已被其他实体拾取，服务端未确认拾取',
    unreachable: `掉落物存在但走不过去（${detail || '导航失败'}）`,
    no_entity: `等待 ${waited} 秒后仍未观察到掉落物，服务端未确认拾取`,
  }[reason] || '服务端未确认拾取'
  const error = new Error(`未拾取到 ${requested}：[pickup:${reason}] ${text}`)
  error.pickup_reason = reason
  error.pickup_detail = String(detail || '').slice(0, 120)
  return error
}

async function collectAuthoritativeDrops(bot, args, options, requested, radius, maximum, deadline) {
  if (options.inventoryDegraded) requireAuthority(options)
  const wood = WOOD_LOGS.test(requested)
  const inspect = async () => {
    options.assertActive?.()
    const result = options.inventoryDegraded ? await options.serverAuthority('item_drops', { id: requested }, 2000) : {
      count: clientItemCount(bot, requested), dimension: args.dimension || bot.game?.dimension,
      drops: matchingDrops(bot, requested, radius, options)
        .filter(e => bot.world?.raycast && opticalPointVisible(bot, eyePosition(bot), e.position.offset(0, .125, 0)))
        .map(e => ({ id: e.id, x: e.position.x, y: e.position.y, z: e.position.z }))
    }
    options.assertActive?.()
    if (!Number.isSafeInteger(result.count) || result.count < 0 || !Array.isArray(result.drops)) throw new Error('拾取观察或背包计数无效')
    return result
  }
  const attempted = new Set()
  const collected = []
  const hazards = []
  let navigationError = null
  let inventoryConfirmed = 0
  let sawDrop = false
  let vanished = false
  let observed = await inspect()
  const beforeBreak = options.takePickupBaseline?.(requested, observed.dimension)
    ?? (requested === 'raw_iron' ? options.takeOreBaseline?.(observed.dimension) : null)
  // Compare only to a one-shot, same-run measurement at a real recent break.
  // Otherwise a pre-existing iron stack could make every future pickup succeed.
  const initialCount = Number.isSafeInteger(beforeBreak) && beforeBreak >= 0 && beforeBreak <= observed.count
    ? beforeBreak : observed.count
  // Phase 1: wait for the drop to exist. A block broken this tick has a vanilla
  // pickup delay of 10 ticks (0.5 s) and its entity packet can trail the dig
  // receipt. A 0.1 s give-up is not an observation of "no drop", yet that is
  // exactly what round 85 recorded four times in one round.
  const waitSeconds = Math.max(1, Math.min(8, Math.floor(boundedInteger(args.timeout_seconds, 20, 2, 120) / 3)))
  const appearDeadline = Math.min(deadline, Date.now() + waitSeconds * 1000)
  const tryStepAt = Date.now() + 750
  let checkedStep = false
  while (!observed.drops.length && observed.count === initialCount && Date.now() < appearDeadline) {
    const recoveryBudget = requested === 'raw_iron' ? 6500 : 5000
    if (!checkedStep && options.recoverPickup && Date.now() >= tryStepAt && deadline - Date.now() >= recoveryBudget) {
      checkedStep = true
      let moved = false
      try { moved = await options.recoverPickup(requested, observed.dimension) }
      catch (error) {
        options.assertActive?.()
        navigationError = safeError(error)
        moved = true // Recheck inventory even if the return walk failed.
      }
      if (moved) {
        observed = await inspect()
        if (observed.count > initialCount || observed.drops.length) break
      }
    }
    // Poll at the same 250 ms cadence the command channel uses; faster polling
    // buys nothing and every poll is one more server command packet.
    await delay(250)
    observed = await inspect()
  }
  if (observed.drops.length) sawDrop = true
  if (observed.count > initialCount) inventoryConfirmed += 1
  // A prior drop in a pit can already be within the server's query radius
  // while a freshly broken block's drop has not appeared yet. Give the new
  // entity one pickup-delay window without ever revisiting the refused one.
  const refreshUntil = Math.min(appearDeadline, Date.now() + 750)
  while (Date.now() < deadline && attempted.size < 8 && collected.length + inventoryConfirmed < maximum) {
    // The server's own drop query is already bounded to ~8 blocks around the
    // Bot, so a client-side radius test that rejects its answer is a geometry
    // mismatch, not evidence the drop is out of reach. Only a *wider* answer is
    // refused, and only after the walk has actually been tried.
    const candidate = observed.drops.find(drop => Number.isSafeInteger(drop.id) && !attempted.has(drop.id)
      && [drop.x, drop.y, drop.z].every(Number.isFinite)
      && bot.entity.position.distanceTo(drop) <= radius + 2 && !options.isForbidden?.(drop))
    if (!candidate) {
      if (!hazards.length || Date.now() >= refreshUntil) break
      const before = observed.count
      await delay(250)
      observed = await inspect()
      if (observed.count > before) inventoryConfirmed += 1
      continue
    }
    attempted.add(candidate.id)
    const before = observed.count
    const safeDrop = drop => drop && [drop.x, drop.y, drop.z].every(Number.isFinite)
      && bot.entity.position.distanceTo(drop) <= radius + 2 && !options.isForbidden?.(drop, observed.dimension)
    let point = new Vec3(candidate.x, candidate.y, candidate.z)
    options.assertAllowed?.(point, observed.dimension)
    const hazardAt = p => {
      const reason = dropHazard(bot, p, options.survival)
      // A log lower on the hillside is not a shaft. Only permit a walker
      // constrained to dry, no-dig, single-step edges to approach it.
      return reason === 'deep' && wood && options.dryPickupWalker ? null : reason
    }
    const hazard = hazardAt(point)
    if (hazard) {
      hazards.push({ id: candidate.id, position: point, hazard })
      options.emit?.({ type: 'item_pickup_refused', entity_id: candidate.id, position: vector(point),
        reason: hazard, workflow: 'collect_items' })
      continue
    }
    let collectedByBot = false
    const onCollect = (collector, drop) => {
      if (collector?.id === bot.entity?.id && drop?.id === candidate.id) collectedByBot = true
    }
    bot.on?.('playerCollect', onCollect)
    try {
      // Try the item's cell first, then a dry standing cell near the actual
      // drop. A head-height drop may be reachable from one block lower and
      // one block sideways, outside the old tolerance-1 sphere.
      for (const approach of [{ tolerance: 0, offset: 0 }, { tolerance: 1, offset: 0.5 }]) {
        if (Date.now() >= deadline || collectedByBot || bot.entity.position.distanceTo(point) <= 0.7) break
        if (wood && approach.tolerance) {
          // The item can slide, fall off leaves or merge while we are walking.
          // Never repeat a walk to its old coordinates or assume it is ours.
          observed = await inspect()
          const live = observed.drops.find(d => d.id === candidate.id)
          if (observed.count > before || !safeDrop(live)) break
          point = new Vec3(live.x, live.y, live.z)
          options.assertAllowed?.(point, observed.dimension)
          if (hazardAt(point)) { hazards.push({ id: live.id, position: point, hazard: hazardAt(point) }); break }
        }
        try {
          await options.navigate(point.floored().offset(approach.offset, 0, approach.offset), {
            ...args, dimension: observed.dimension, tolerance: approach.tolerance, pickupPoint: point,
            allowLowerWalk: wood && options.dryPickupWalker === true,
            timeout_seconds: Math.min(4, Math.max(1, Math.floor((deadline - Date.now()) / 1000)))
          })
        } catch (error) { options.assertActive?.(); navigationError = safeError(error) }
      }
      const pickupDeadline = Math.min(deadline, Date.now() + 650)
      while (!collectedByBot && Date.now() < pickupDeadline) {
        options.assertActive?.()
        await delay(50)
      }
    } finally {
      bot.removeListener?.('playerCollect', onCollect)
    }
    options.assertActive?.()
    // Reaching a block or losing sight of a drop is not proof of pickup.
    // NeoForge may omit item metadata, so use the real backpack as a fallback.
    if (collectedByBot && !wood) {
      collected.push(candidate.id)
      if (collected.length + inventoryConfirmed >= maximum) break
    }
    observed = await inspect()
    if (wood && collectedByBot && observed.count <= before && Date.now() + 250 < deadline) {
      await delay(250) // entity and inventory packets need not arrive together
      observed = await inspect()
    }
    if (observed.count > before) {
      if (wood && collectedByBot) collected.push(candidate.id)
      else if (!collectedByBot) inventoryConfirmed++
    }
    if (observed.count <= before && !observed.drops.some(drop => drop.id === candidate.id)) {
      // The drop was on the server, we walked to it, and it is gone without the
      // backpack growing: another entity took it.
      vanished = true
    }
  }
  const confirmed = collected.length + inventoryConfirmed
  // Nothing left in reach is not the same as nothing left at all. A renamed or
  // respawning drop after a failed walk keeps the reason at "unreachable"; only
  // an empty server answer (no entity, no inventory change) is "no_entity".
  if (!confirmed && !hazards.length && !vanished && observed.drops.length) navigationError ||= 'drop_out_of_reach'
  if (!confirmed) {
    const reason = hazards.length ? 'danger'
      : vanished || sawDrop && !navigationError ? 'stolen'
      : navigationError ? 'unreachable'
      : 'no_entity'
    throw pickupFailure(requested, { reason, detail: hazards[0]?.hazard || navigationError, waited: waitSeconds })
  }
  return { operation: 'collect_items', authority: options.inventoryDegraded ? 'minecraft_server' : 'mineflayer',
    collected_entities: confirmed,
    inventory_confirmed: inventoryConfirmed, attempted_entities: attempted.size, entity_ids: collected,
    refused_hazards: hazards.length }
}

async function interactEntity(bot, args, options) {
  const entityId = Number(args.entity_id)
  const entityName = String(args.entity_name || '').trim().toLowerCase()
  const candidates = Object.values(bot.entities || {}).filter(entity => entity && entity !== bot.entity && entity.position)
  const entity = candidates.find(candidate => Number.isInteger(entityId) && candidate.id === entityId)
    || candidates.find(candidate => entityName && normalizedEntityName(candidate) === entityName)
  if (!entity) throw new Error('未找到要交互的实体')
  const maximumDistance = boundedInteger(args.distance, 16, 2, 32)
  if (entity.position.distanceTo(bot.entity.position) > maximumDistance) throw new Error('目标实体超出允许交互范围')
  options.assertAllowed?.(entity.position, args.dimension)
  if (entity.position.distanceTo(bot.entity.position) > 3.5) {
    await options.navigate(entity.position, { ...args, tolerance: 2 })
  }
  options.assertActive?.()
  const requested = String(args.item_name || args.item_id || '').trim().toLowerCase()
  let authority = 'mineflayer'
  if (requested) {
    if (options.inventoryDegraded) {
      requireAuthority(options)
      await options.serverAuthority('inventory_select', { item_id: requested })
      authority = 'minecraft_server'
    } else {
      const shortName = requested.includes(':') ? requested.slice(requested.indexOf(':') + 1) : requested
      const item = (bot.inventory?.items?.() || []).find(candidate =>
        String(candidate.name || '').toLowerCase() === requested
        || String(candidate.name || '').toLowerCase() === shortName)
      if (!item) throw new Error(`背包中没有交互物品：${requested}`)
      await bot.equip(item, 'hand')
    }
  }
  bot.swingArm?.('right')
  if (typeof bot.activateEntity !== 'function') throw new Error('当前 Mineflayer 不支持实体交互')
  await bot.activateEntity(entity)
  options.emit?.({
    type: 'entity_interacted', entity_id: entity.id, entity_name: normalizedEntityName(entity),
    item_id: requested || null, inventory_authority: authority
  })
  return {
    operation: 'interact_entity', entity_id: entity.id, entity_name: normalizedEntityName(entity),
    item_id: requested || null, inventory_authority: authority
  }
}

function isDroppedItem(entity) {
  const type = String(entity?.type || '').toLowerCase()
  const name = String(entity?.name || '').toLowerCase()
  return Boolean(entity?.position) && (type === 'item' || name === 'item'
    || (type === 'object' && /item/i.test(String(entity?.displayName || entity?.objectType || ''))))
}

function requireAuthority(options) {
  if (typeof options.serverAuthority !== 'function') throw new Error('服务端权威工作流通道不可用')
}

function coordinate(args) {
  const values = ['x', 'y', 'z'].map(name => Number(args?.[name]))
  if (!values.every(Number.isFinite) || values.some(value => Math.abs(value) > 30_000_000)) {
    throw new Error('工作流坐标无效')
  }
  return new Vec3(Math.floor(values[0]), Math.floor(values[1]), Math.floor(values[2]))
}

function normalizedEntityName(entity) {
  return String(entity?.username || entity?.displayName || entity?.name || entity?.type || '').toLowerCase()
}

function boundedInteger(value, fallback, minimum, maximum) {
  const parsed = Number.parseInt(String(value ?? ''), 10)
  return Number.isFinite(parsed) ? Math.max(minimum, Math.min(maximum, parsed)) : fallback
}

function vector(value) { return { x: round(value.x), y: round(value.y), z: round(value.z) } }
function round(value) { return Math.round(Number(value) * 100) / 100 }
function safeError(error) { return String(error?.message || error || 'unknown').replace(/[\r\n\t]+/g, ' ').slice(0, 200) }
function delay(milliseconds) { return new Promise(resolve => setTimeout(resolve, milliseconds)) }

module.exports = { collectItems, dropHazard, executeWorkAction, interactEntity, isDroppedItem, tendFarm }
