'use strict'

// Memory describes ground actually occupied. It can order already legal
// moves, but it can never make a remembered cell pass today's collision check.
const MAX_FOOTFALLS = 2048, MAX_FAILED_EDGES = 256
const key = p => `${p.x},${p.y},${p.z}`
const sessions = new WeakMap()

function column(bot, p) {
  const blocks = [-1, 0, 1].map(dy => bot.blockAt(p.offset(0, dy, 0), false))
  if (blocks.some(b => !b?.name)) return null
  return blocks.map(b => `${b.name}:${b.stateId ?? ''}`).join('|')
}

function put(map, k, value, cap) {
  map.delete(k)
  map.set(k, value)
  if (map.size > cap) map.delete(map.keys().next().value)
}

class TerrainMemory {
  constructor() {
    this.visited = new Map()
    this.failed = new Map()
    this.last = null
  }

  observe(bot) {
    if (!bot.entity?.onGround || !bot.entity.position) return
    const p = bot.entity.position.floored(), k = key(p)
    // Standing still, even if the camera turns, is not another footfall.
    if (k === this.last) return
    const shape = column(bot, p)
    if (shape === null) return
    const old = this.visited.get(k)
    const visits = old?.shape === shape ? Math.min(255, old.visits + 1) : 1
    put(this.visited, k, { shape, visits }, MAX_FOOTFALLS)
    this.last = k
    return { position: p, visits }
  }

  visits(bot, p) {
    const k = key(p), known = this.visited.get(k)
    if (!known) return 0
    const shape = column(bot, p)
    if (shape === known.shape) return known.visits
    if (shape !== null) { // unloaded is unknown, not evidence of a changed floor
      this.visited.delete(k)
      if (this.last === k) this.last = null
    }
    return 0
  }

  fail(bot, from, to, now = Date.now()) {
    const a = column(bot, from), b = column(bot, to)
    if (a && b) put(this.failed, `${key(from)}>${key(to)}`, { a, b, until: now + 60_000 }, MAX_FAILED_EDGES)
  }

  blocked(bot, from, to, now = Date.now()) {
    const k = `${key(from)}>${key(to)}`, f = this.failed.get(k)
    if (!f) return false
    if (f.until > now && column(bot, from) === f.a && column(bot, to) === f.b) return true
    this.failed.delete(k)
    return false
  }
}

function terrainMemoryFor(bot, world, run, dimension) {
  if (!bot || !world || !run || !dimension) return null
  let entry = sessions.get(bot)
  if (!entry || entry.world !== world || entry.run !== run || entry.dimension !== dimension || entry.entity !== bot.entity) {
    entry = { world, run, dimension, entity: bot.entity, memory: new TerrainMemory() }
    sessions.set(bot, entry)
  }
  return entry.memory
}

// Sample all authorised survival actions, including ordinary walks to drops
// and workstations, not just explicit cave goals. No idle camera polling.
function trackFootfalls(bot, currentMemory, onFootfall) {
  const tick = () => {
    const footfall = currentMemory()?.observe(bot)
    if (footfall) onFootfall?.(footfall)
  }
  bot.on('physicsTick', tick)
  bot.once('end', () => bot.removeListener('physicsTick', tick))
}

module.exports = { TerrainMemory, terrainMemoryFor, trackFootfalls }
