'use strict'

// Rich observation channel: a read-only aggregation layer that sits beside the
// existing mineflayer observation. It never writes to the world and never
// changes the meaning of the legacy observe() fields.
//
// Data comes from three sources:
//   1. mineflayer's decoded world (block census, entities, inventory);
//   2. the same raycast list index.js already computes ("sightline");
//   3. server-authoritative pushes from the Java mod (block changes and the
//      real entity list, including health that the protocol client loses).
//
// Everything is defensive: a malformed push or a partially loaded chunk must
// degrade one field, not throw out of observe().

const { Vec3 } = require('vec3')

const SCHEMA_VERSION = 1
const RICH_OBSERVATION_ENV = 'MINEASTR_RICH_OBSERVATION'
const RICH_OBSERVATION_INTERVAL_ENV = 'MINEASTR_OBSERVATION_INTERVAL_MS'
const VOLUME = 16
// The census window is centred horizontally on the Agent and reaches four
// blocks below its feet so the floor it stands on is always inside the bitmap.
const XZ_OFFSET = -(VOLUME / 2)
const Y_OFFSET = -4
const DEFAULT_INTERVAL_MS = 100
const DEFAULT_BITMAP_INTERVAL_MS = 500
const DEFAULT_CACHE_TTL_MS = 250
const DEFAULT_CHANGE_LIMIT = 32
const DEFAULT_ENTITY_TTL_MS = 3_000
const MAX_NAME_LENGTH = 96

const AIR = 0
const SOLID = 1
const LIQUID = 2
const OTHER = 3
const CLASSIFICATION_NAMES = ['air', 'solid', 'liquid', 'other']
const AIR_NAMES = new Set(['air', 'cave_air', 'void_air'])
const LIQUID_PATTERN = /water|lava/

function richObservationEnabled(env = process.env) {
  const value = String(env?.[RICH_OBSERVATION_ENV] ?? '').trim().toLowerCase()
  return value === '1' || value === 'true' || value === 'yes' || value === 'on'
}

function boundedInteger(value, fallback, min, max) {
  const parsed = Number.parseInt(String(value ?? ''), 10)
  const number = Number.isFinite(parsed) ? parsed : fallback
  return Math.max(min, Math.min(max, number))
}

function observationIntervalFromEnv(env = process.env, fallback = DEFAULT_INTERVAL_MS) {
  return boundedInteger(env?.[RICH_OBSERVATION_INTERVAL_ENV], fallback, 20, 1_000)
}

function safeName(value, fallback = 'unknown') {
  const text = String(value ?? '').replace(/^minecraft:/, '').trim()
  return (text || fallback).slice(0, MAX_NAME_LENGTH)
}

function finiteOrNull(value) {
  const number = Number(value)
  return Number.isFinite(number) ? number : null
}

function rounded(value, digits = 4) {
  const number = finiteOrNull(value)
  if (number == null) return null
  const scale = 10 ** digits
  return Math.round(number * scale) / scale
}

function vectorJson(value) {
  return { x: rounded(value?.x), y: rounded(value?.y), z: rounded(value?.z) }
}

function cellIndex(x, y, z) {
  return (y * VOLUME + z) * VOLUME + x
}

function readBit(buffer, index) {
  return (buffer[index >> 3] >> (index & 7)) & 1
}

function writeBit(buffer, index, value) {
  if (value) buffer[index >> 3] |= 1 << (index & 7)
}

function readTwoBits(buffer, index) {
  return (buffer[index >> 2] >> ((index & 3) * 2)) & 3
}

function writeTwoBits(buffer, index, value) {
  buffer[index >> 2] |= (value & 3) << ((index & 3) * 2)
}

// Public so tooling and tests can rebuild the same volume without trusting the
// snapshot writer. `order` is "x fastest, then z, then y" — see encoding below.
function decodeVoxelBitmap(snapshot) {
  const voxel = snapshot?.voxel
  if (!voxel?.occupancy || !voxel?.classification) return null
  const occupancy = Buffer.from(String(voxel.occupancy), 'base64')
  const classification = Buffer.from(String(voxel.classification), 'base64')
  const cells = []
  for (let y = 0; y < VOLUME; y++) for (let z = 0; z < VOLUME; z++) for (let x = 0; x < VOLUME; x++) {
    const index = cellIndex(x, y, z)
    cells.push({
      x: voxel.origin.x + x,
      y: voxel.origin.y + y,
      z: voxel.origin.z + z,
      occupied: readBit(occupancy, index) === 1,
      classification: CLASSIFICATION_NAMES[readTwoBits(classification, index)] || 'air'
    })
  }
  return { origin: { ...voxel.origin }, size: { x: VOLUME, y: VOLUME, z: VOLUME }, cells }
}

function blockClassification(block) {
  const name = String(block?.name || '')
  if (!name || AIR_NAMES.has(name)) return AIR
  if (LIQUID_PATTERN.test(name)) return LIQUID
  if (block?.boundingBox === 'block') return SOLID
  return OTHER
}

function classifyEntityKind(entity, classifyEntity) {
  if (entity?.kind) return entity.kind
  const name = safeName(entity?.name || entity?.type, '')
  if (entity?.type === 'player' || entity?.username) return 'player'
  if (name === 'item' || name === 'item_stack' || entity?.type === 'item') return 'item'
  try {
    if (typeof classifyEntity === 'function' && classifyEntity(entity)) return 'hostile'
  } catch (_) {
    // A classifier failure must not remove the entity from the snapshot.
  }
  return 'other'
}

class ObservationChannel {
  constructor(options = {}) {
    this.now = typeof options.now === 'function' ? options.now : Date.now
    this.intervalMs = boundedInteger(options.intervalMs, DEFAULT_INTERVAL_MS, 20, 1_000)
    this.bitmapIntervalMs = boundedInteger(options.bitmapIntervalMs,
      Math.max(this.intervalMs, DEFAULT_BITMAP_INTERVAL_MS), this.intervalMs, 10_000)
    this.cacheTtlMs = boundedInteger(options.cacheTtlMs,
      Math.max(this.intervalMs, DEFAULT_CACHE_TTL_MS), 20, 60_000)
    this.changeLimit = boundedInteger(options.changeLimit, DEFAULT_CHANGE_LIMIT, 4, 128)
    this.entityTtlMs = boundedInteger(options.entityTtlMs, DEFAULT_ENTITY_TTL_MS, 500, 60_000)
    this.maxEntities = boundedInteger(options.maxEntities, 64, 8, 128)
    this.maxVisibleBlocks = boundedInteger(options.maxVisibleBlocks, 64, 8, 128)

    this.worldCache = null
    this.bitmap = null
    this.bitmapCapturedAt = 0
    this.changes = []
    this.serverBlocks = new Map()
    this.serverEntities = new Map()
    this.timer = null
    this.stats = {
      snapshots: 0,
      rebuilds: 0,
      cache_hits: 0,
      bitmap_rebuilds: 0,
      pushes: 0,
      block_changes_received: 0,
      entity_updates_received: 0,
      rejected_pushes: 0,
      last_push_at_ms: null,
      last_error: null
    }
  }

  invalidate() {
    this.worldCache = null
    this.bitmap = null
    this.bitmapCapturedAt = 0
  }

  // The mod batches events and posts them to /observation. Payload is treated
  // as untrusted: every coordinate must be finite and every list is bounded.
  ingestServerPush(payload) {
    if (!payload || typeof payload !== 'object' || Array.isArray(payload)) {
      this.stats.rejected_pushes += 1
      return { ok: false, error: 'invalid_payload' }
    }
    const at = this.now()
    let blockChanges = 0
    let entityUpdates = 0
    const tick = finiteOrNull(payload.tick)
    const dimension = typeof payload.dimension === 'string' ? payload.dimension.slice(0, 80) : null
    for (const change of Array.isArray(payload.block_changes) ? payload.block_changes.slice(0, 128) : []) {
      if (![change?.x, change?.y, change?.z].every(value => Number.isFinite(Number(value)))) continue
      this.recordBlockChange({
        x: Math.floor(Number(change.x)),
        y: Math.floor(Number(change.y)),
        z: Math.floor(Number(change.z)),
        name: safeName(change.name ?? change.state, 'unknown'),
        previous_name: change.previous_name == null ? null : safeName(change.previous_name, 'unknown'),
        change: String(change.change || 'server_update').slice(0, 24),
        source: 'server_push',
        at_ms: at
      })
      blockChanges += 1
    }
    for (const entity of Array.isArray(payload.entities) ? payload.entities.slice(0, 128) : []) {
      const id = Number(entity?.id)
      if (!Number.isInteger(id)) continue
      if (entity.change === 'despawn' || entity.removed === true) {
        this.serverEntities.delete(id)
        entityUpdates += 1
        continue
      }
      if (![entity?.x, entity?.y, entity?.z].every(value => Number.isFinite(Number(value)))) continue
      this.serverEntities.set(id, {
        id,
        type: safeName(entity.type, 'unknown'),
        name: entity.name == null ? null : safeName(entity.name, 'unknown'),
        position: { x: rounded(entity.x), y: rounded(entity.y), z: rounded(entity.z) },
        health: finiteOrNull(entity.health),
        hostile: entity.hostile === true,
        player: entity.player === true,
        item_id: entity.item_id == null ? null : safeName(entity.item_id, 'unknown'),
        item_count: finiteOrNull(entity.item_count),
        dimension,
        tick,
        at_ms: at
      })
      entityUpdates += 1
    }
    this.stats.pushes += 1
    this.stats.block_changes_received += blockChanges
    this.stats.entity_updates_received += entityUpdates
    this.stats.last_push_at_ms = at
    // Entity truth is part of every snapshot, so any entity update invalidates
    // it. Block changes are handled per-cell by recordBlockChange(): an edit
    // outside the census window must not throw away a valid bitmap.
    if (entityUpdates > 0) this.worldCache = null
    return {
      ok: true,
      tick,
      dimension,
      accepted_block_changes: blockChanges,
      accepted_entity_updates: entityUpdates
    }
  }

  recordClientBlockUpdate(oldBlock, newBlock, dimension = null) {
    const position = newBlock?.position || oldBlock?.position
    if (!position) return null
    return this.recordBlockChange({
      x: Math.floor(Number(position.x)),
      y: Math.floor(Number(position.y)),
      z: Math.floor(Number(position.z)),
      name: safeName(newBlock?.name, 'unknown'),
      previous_name: oldBlock?.name == null ? null : safeName(oldBlock.name, 'unknown'),
      change: 'client_update',
      source: 'client_update',
      dimension,
      at_ms: this.now()
    })
  }

  recordBlockChange(change) {
    if (!change) return null
    const entry = {
      x: Math.floor(Number(change.x)),
      y: Math.floor(Number(change.y)),
      z: Math.floor(Number(change.z)),
      name: safeName(change.name, 'unknown'),
      previous_name: change.previous_name == null ? null : safeName(change.previous_name, 'unknown'),
      change: String(change.change || 'update').slice(0, 24),
      source: change.source === 'server_push' ? 'server_push' : 'client_update',
      at_ms: Number.isFinite(Number(change.at_ms)) ? Number(change.at_ms) : this.now()
    }
    if (![entry.x, entry.y, entry.z].every(Number.isFinite)) return null
    this.changes.push(entry)
    while (this.changes.length > this.changeLimit) this.changes.shift()
    this.serverBlocks.set(`${entry.x},${entry.y},${entry.z}`, entry)
    while (this.serverBlocks.size > this.changeLimit * 2) {
      this.serverBlocks.delete(this.serverBlocks.keys().next().value)
    }
    // A block change inside the census window invalidates the bitmap; a change
    // outside it does not, so mining far away stays cheap.
    if (this.bitmap && this.insideVolume(entry, this.bitmap.origin)) this.bitmap = null
    // Cached snapshots inside the same window are equally stale: a just-mined
    // block must not keep being reported as present for a whole interval.
    if (this.worldCache && (this.worldCache.voxel?.origin
      ? this.insideVolume(entry, this.worldCache.voxel.origin)
      : true)) this.worldCache = null
    return entry
  }

  insideVolume(entry, origin) {
    if (!origin) return false
    return entry.x >= origin.x && entry.x < origin.x + VOLUME
      && entry.y >= origin.y && entry.y < origin.y + VOLUME
      && entry.z >= origin.z && entry.z < origin.z + VOLUME
  }

  liveChanges(at) {
    return this.changes
      .slice(-this.changeLimit)
      .map(change => ({ ...change, age_ms: Math.max(0, at - change.at_ms) }))
  }

  // Snapshot assembly is split in two:
  //   * the *world* part (voxel bitmap + merged entities) is expensive and comes
  //     from the protocol/server, so it is cached for cacheTtlMs;
  //   * the *self* part (position, velocity, inventory, sightline blocks) is
  //     cheap and is always read live, because a warmer running 100 ms ago must
  //     never report a stale position as current.
  // Both parts are merged into a fresh object on every call, so a caller can
  // never accidentally mutate the cache.
  snapshot(bot, context = {}) {
    const at = this.now()
    const cached = this.worldCache
    const fresh = cached && at - cached.generated_at_ms < this.cacheTtlMs && !context.force
    if (!bot?.entity?.position) {
      if (!cached) return null
      return this.assemble(cached, bot, context, at, { cached: true, stale: true })
    }
    if (fresh) {
      this.stats.cache_hits += 1
      try {
        return this.assemble(cached, bot, context, at, { cached: true, stale: false })
      } catch (error) {
        this.stats.last_error = String(error?.message || error).slice(0, 200)
        this.worldCache = null
      }
    }
    try {
      const world = this.buildWorld(bot, context, at)
      this.worldCache = world
      this.stats.rebuilds += 1
      this.stats.snapshots += 1
      return this.assemble(world, bot, context, at, { cached: false, stale: false })
    } catch (error) {
      this.stats.last_error = String(error?.message || error).slice(0, 200)
      if (!cached) return null
      return this.assemble(cached, bot, context, at, { cached: true, stale: true })
    }
  }

  buildWorld(bot, context, at) {
    const previousBitmap = this.bitmap
    const bitmapFresh = previousBitmap && at - this.bitmapCapturedAt < this.bitmapIntervalMs
    const voxel = bitmapFresh
      ? { ...previousBitmap, age_ms: at - this.bitmapCapturedAt }
      : this.buildVoxel(bot, at)
    const merged = this.mergeEntities(bot, context, at)
    return {
      generated_at_ms: at,
      voxel,
      entities: merged.entities,
      droppedItems: merged.droppedItems
    }
  }

  assemble(world, bot, context, at, options) {
    const entity = bot?.entity
    const position = entity?.position || null
    const voxel = world.voxel
      ? { ...world.voxel, age_ms: Math.max(world.voxel.age_ms || 0, at - world.generated_at_ms) }
      : null
    return {
      schema_version: SCHEMA_VERSION,
      generated_at_ms: world.generated_at_ms,
      assembled_at_ms: at,
      cached: options.cached,
      age_ms: Math.max(0, at - world.generated_at_ms),
      stale: options.stale,
      tick: finiteOrNull(context.tick),
      dimension: typeof context.dimension === 'string' ? context.dimension : null,
      // A departed bot has no meaningful self: reporting (0,0,0) would look like
      // a real position to the planner, so the field is null instead.
      self: position ? {
        position: { x: rounded(position.x), y: rounded(position.y), z: rounded(position.z) },
        velocity: vectorJson(entity?.velocity),
        yaw: rounded(entity?.yaw, 4),
        pitch: rounded(entity?.pitch, 4),
        on_ground: entity?.onGround === true,
        height: rounded(entity?.height, 3),
        health: finiteOrNull(bot?.health),
        food: finiteOrNull(bot?.food),
        held_item: bot?.heldItem?.name ? safeName(bot.heldItem.name) : null
      } : null,
      voxel,
      visible_blocks: this.mergeVisibleBlocks(voxel, context, at),
      entities: world.entities.map(item => ({ ...item })),
      dropped_items: world.droppedItems.map(item => ({ ...item })),
      inventory: Array.isArray(context.inventory) ? context.inventory.slice(0, 64) : [],
      recent_block_changes: this.liveChanges(at),
      server_push: {
        tick: finiteOrNull(context.serverAwareness?.tick),
        last_push_at_ms: this.stats.last_push_at_ms,
        age_ms: this.stats.last_push_at_ms == null ? null : Math.max(0, at - this.stats.last_push_at_ms),
        pushes: this.stats.pushes,
        block_changes_received: this.stats.block_changes_received,
        entity_updates_received: this.stats.entity_updates_received
      }
    }
  }

  // 16x16x16 census. Occupancy is one bit per cell; material class is two bits
  // per cell. Both are base64 so the payload survives JSON transports intact.
  buildVoxel(bot, at) {
    const position = bot?.entity?.position
    if (!position) return null
    const origin = {
      x: Math.floor(position.x) + XZ_OFFSET,
      y: Math.floor(position.y) + Y_OFFSET,
      z: Math.floor(position.z) + XZ_OFFSET
    }
    const total = VOLUME * VOLUME * VOLUME
    const occupancy = Buffer.alloc(Math.ceil(total / 8))
    const classification = Buffer.alloc(Math.ceil(total / 4))
    const counts = { air: 0, solid: 0, liquid: 0, other: 0 }
    const names = new Map()
    let block = null
    for (let y = 0; y < VOLUME; y++) for (let z = 0; z < VOLUME; z++) for (let x = 0; x < VOLUME; x++) {
      try {
        block = bot.blockAt(new Vec3(origin.x + x, origin.y + y, origin.z + z), false)
      } catch (_) {
        block = null
      }
      const index = cellIndex(x, y, z)
      const code = blockClassification(block)
      counts[CLASSIFICATION_NAMES[code]] += 1
      if (code !== AIR) {
        writeBit(occupancy, index, 1)
        const name = safeName(block?.name, 'unknown')
        names.set(name, (names.get(name) || 0) + 1)
      }
      writeTwoBits(classification, index, code)
    }
    const blockCounts = {}
    for (const [name, count] of [...names.entries()].sort((left, right) => right[1] - left[1]).slice(0, 24)) {
      blockCounts[name] = count
    }
    this.bitmap = {
      origin,
      size: { x: VOLUME, y: VOLUME, z: VOLUME },
      encoding: { occupancy: '1bit', classification: '2bit', order: 'x-fastest,then-z,then-y' },
      occupancy: occupancy.toString('base64'),
      classification: classification.toString('base64'),
      counts,
      block_counts: blockCounts
    }
    this.bitmapCapturedAt = at
    this.stats.bitmap_rebuilds += 1
    return { ...this.bitmap, age_ms: 0 }
  }

  mergeEntities(bot, context, at) {
    const centre = bot?.entity?.position
    const merged = new Map()
    for (const [key, entity] of Object.entries(bot?.entities || {})) {
      if (!entity || entity === bot.entity || !entity.position) continue
      const id = finiteOrNull(entity.id) ?? Number(key)
      if (!Number.isFinite(id)) continue
      const distance = centre ? entity.position.distanceTo(centre) : null
      if (distance != null && distance > (context.distance ?? 16) + 8) continue
      let dropped = null
      try {
        dropped = typeof entity.getDroppedItem === 'function' ? entity.getDroppedItem() : null
      } catch (_) {
        dropped = null
      }
      merged.set(id, {
        id,
        name: safeName(entity.username || entity.displayName || entity.name || entity.type, 'unknown'),
        type: safeName(entity.name || entity.type, 'unknown'),
        kind: classifyEntityKind(entity, context.classifyEntity),
        distance: distance == null ? null : rounded(distance, 2),
        position: vectorJson(entity.position),
        hostile: safeBoolean(() => context.classifyEntity?.(entity)),
        retreat_threat: safeBoolean(() => context.classifyThreat?.(entity)),
        health: finiteOrNull(entity.health),
        item_id: dropped?.name ? safeName(dropped.name) : null,
        item_count: dropped?.count == null ? null : finiteOrNull(dropped.count),
        source: ['client'],
        observed_at_ms: at
      })
    }
    for (const [id, record] of this.serverEntities) {
      if (at - record.at_ms > this.entityTtlMs) {
        this.serverEntities.delete(id)
        continue
      }
      const existing = merged.get(id)
      const distance = centre
        ? Math.hypot(record.position.x - centre.x, record.position.y - centre.y, record.position.z - centre.z)
        : null
      const kind = record.player ? 'player' : record.type === 'item' ? 'item'
        : record.hostile ? 'hostile' : existing?.kind || 'other'
      merged.set(id, {
        ...(existing || {}),
        id,
        name: record.name || existing?.name || safeName(record.type, 'unknown'),
        type: record.type,
        kind,
        distance: distance == null ? existing?.distance ?? null : rounded(distance, 2),
        position: record.position,
        hostile: record.hostile || Boolean(existing?.hostile),
        retreat_threat: Boolean(existing?.retreat_threat),
        health: record.health ?? existing?.health ?? null,
        item_id: record.item_id ?? existing?.item_id ?? null,
        item_count: record.item_count ?? existing?.item_count ?? null,
        server_at_ms: record.at_ms,
        source: existing ? ['client', 'server_push'] : ['server_push'],
        observed_at_ms: at
      })
    }
    const entities = [...merged.values()]
      .sort((left, right) => (left.distance ?? Infinity) - (right.distance ?? Infinity))
      .slice(0, this.maxEntities)
    const droppedItems = entities
      .filter(entity => entity.kind === 'item')
      .map(entity => ({
        id: entity.id,
        item_id: entity.item_id,
        count: entity.item_count,
        distance: entity.distance,
        position: entity.position,
        source: entity.source
      }))
    return { entities, droppedItems }
  }

  // Sightline blocks come from index.js's existing raycast sampler, so the rich
  // view never disagrees with `visible_blocks`. Server pushes are appended with
  // an explicit source so the planner can tell direct sight from server truth.
  mergeVisibleBlocks(voxel, context, at) {
    const blocks = []
    const seen = new Set()
    for (const block of Array.isArray(context.visibleBlocks) ? context.visibleBlocks : []) {
      const position = block?.position
      if (![position?.x, position?.y, position?.z].every(Number.isFinite)) continue
      const key = `${Math.floor(position.x)},${Math.floor(position.y)},${Math.floor(position.z)}`
      if (seen.has(key)) continue
      seen.add(key)
      blocks.push({ ...block, source: 'sightline' })
    }
    const origin = voxel?.origin
    for (const [key, change] of this.serverBlocks) {
      if (blocks.length >= this.maxVisibleBlocks) break
      if (seen.has(key)) continue
      if (at - change.at_ms > this.entityTtlMs) continue
      if (origin && !this.insideVolume(change, origin)) continue
      seen.add(key)
      blocks.push({
        name: change.name,
        display_name: change.name,
        position: { x: change.x, y: change.y, z: change.z },
        bounding_box: change.name === 'air' ? 'empty' : 'block',
        source: 'server_push',
        changed: change.change
      })
    }
    return blocks.slice(0, this.maxVisibleBlocks)
  }

  // Optional periodic warmer. index.js starts it only when the feature is on,
  // so a disabled deployment keeps its exact previous CPU and event footprint.
  start(provider) {
    if (this.timer || typeof provider !== 'function') return false
    this.provider = provider
    this.timer = setInterval(() => {
      try {
        const context = provider() || {}
        if (context.bot) this.snapshot(context.bot, context)
      } catch (error) {
        this.stats.last_error = String(error?.message || error).slice(0, 200)
      }
    }, this.intervalMs)
    this.timer.unref?.()
    return true
  }

  stop() {
    if (this.timer) clearInterval(this.timer)
    this.timer = null
    this.provider = null
  }

  status() {
    const at = this.now()
    return {
      schema_version: SCHEMA_VERSION,
      running: Boolean(this.timer),
      interval_ms: this.intervalMs,
      bitmap_interval_ms: this.bitmapIntervalMs,
      cache_ttl_ms: this.cacheTtlMs,
      cache_age_ms: this.worldCache ? Math.max(0, at - this.worldCache.generated_at_ms) : null,
      cached_at_ms: this.worldCache?.generated_at_ms ?? null,
      block_changes: this.changes.length,
      server_entities: this.serverEntities.size,
      snapshots: this.stats.snapshots,
      rebuilds: this.stats.rebuilds,
      cache_hits: this.stats.cache_hits,
      bitmap_rebuilds: this.stats.bitmap_rebuilds,
      pushes: this.stats.pushes,
      block_changes_received: this.stats.block_changes_received,
      entity_updates_received: this.stats.entity_updates_received,
      rejected_pushes: this.stats.rejected_pushes,
      last_push_at_ms: this.stats.last_push_at_ms,
      last_error: this.stats.last_error
    }
  }
}

function safeBoolean(predicate) {
  try {
    return Boolean(predicate?.())
  } catch (_) {
    return false
  }
}

function createObservationChannel(options = {}) {
  return new ObservationChannel(options)
}

module.exports = {
  SCHEMA_VERSION,
  VOLUME,
  RICH_OBSERVATION_ENV,
  RICH_OBSERVATION_INTERVAL_ENV,
  ObservationChannel,
  createObservationChannel,
  decodeVoxelBitmap,
  observationIntervalFromEnv,
  richObservationEnabled
}
