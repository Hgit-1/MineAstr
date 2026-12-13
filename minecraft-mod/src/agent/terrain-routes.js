'use strict'

const crypto = require('node:crypto')
const fs = require('node:fs')
const path = require('node:path')

const SCHEMA_VERSION = 1
const MAX_AGE_MS = 2 * 60 * 60 * 1000
const MAX_ENTRIES = 16
// Up to 1024 newly occupied cave cells, plus outside, mouth and entry.
const MAX_POINTS = 1027
const COORDINATE_LIMIT = 30_000_000

// Staircase and cave routes are deliberately small: a monotonic descent never
// needs more than a few dozen confirmed footholds, and every stored point is
// re-checked against the live world before it is walked again.
class TerrainRouteStore {
  constructor(file, options = {}) {
    this.file = path.resolve(file)
    this.enabled = options.enabled !== false
    this.maxAgeMs = Number.isFinite(options.maxAgeMs) ? options.maxAgeMs : MAX_AGE_MS
    this.maxEntries = Number.isFinite(options.maxEntries) ? options.maxEntries : MAX_ENTRIES
    this.now = options.now || Date.now
    this.lastError = ''
  }

  load(scope) {
    if (!this.enabled) return null
    const key = scopeKey(scope)
    if (!key) return null
    const data = this.read()
    return sanitizeRoute(data.routes[key], this.now(), this.maxAgeMs)
  }

  save(scope, route) {
    if (!this.enabled) return false
    const key = scopeKey(scope)
    if (!key) return false
    try {
      const data = this.read()
      const now = this.now()
      data.routes[key] = route ? sanitizeRoute({ ...route, updated_at_ms: now }, now, this.maxAgeMs) : null
      const entries = Object.entries(data.routes)
        .filter(([, value]) => value && now - value.updated_at_ms <= this.maxAgeMs)
        .sort((left, right) => right[1].updated_at_ms - left[1].updated_at_ms)
        .slice(0, this.maxEntries)
      const payload = { schema_version: SCHEMA_VERSION, saved_at_ms: now, routes: Object.fromEntries(entries) }
      fs.mkdirSync(path.dirname(this.file), { recursive: true, mode: 0o700 })
      const temporary = `${this.file}.tmp`
      fs.writeFileSync(temporary, JSON.stringify(payload), { mode: 0o600 })
      fs.renameSync(temporary, this.file)
      this.lastError = ''
      return true
    } catch (error) {
      this.lastError = String(error?.message || error || 'unknown error').slice(0, 200)
      return false
    }
  }

  read() {
    let parsed
    try { parsed = JSON.parse(fs.readFileSync(this.file, 'utf8')) } catch (_) {
      return { schema_version: SCHEMA_VERSION, routes: {} }
    }
    if (parsed?.schema_version !== SCHEMA_VERSION || !parsed.routes || typeof parsed.routes !== 'object') {
      return { schema_version: SCHEMA_VERSION, routes: {} }
    }
    return { schema_version: SCHEMA_VERSION, routes: { ...parsed.routes } }
  }

  status() {
    return { enabled: this.enabled, file: path.basename(this.file), last_error: this.lastError || null }
  }
}

// The agent data directory is already rooted inside one save, so hashing its
// absolute path gives a stable per-world identity without leaking the path.
function worldKey(dataDir) {
  return crypto.createHash('sha256').update(path.resolve(String(dataDir || '.'))).digest('hex').slice(0, 16)
}

function runIdFromTaskId(taskId) {
  const match = String(taskId || '').match(/^surv-([a-f0-9]{32})-[a-f0-9]{16}$/)
  return match ? match[1] : null
}

function scopeKey(scope) {
  const world = String(scope?.world || '').slice(0, 64)
  const run = String(scope?.run || '').slice(0, 64)
  const kind = String(scope?.kind || '')
  if (!world || !run || !kind) return null
  return `${world}:${run}:${kind}`
}

function sanitizeRoute(route, now, maxAgeMs) {
  if (!route || typeof route !== 'object') return null
  const updated = Number(route.updated_at_ms)
  if (!Number.isFinite(updated) || now - updated > maxAgeMs || now < updated - 60_000) return null
  if (String(route.dimension || '') !== 'minecraft:overworld') return null
  const points = Array.isArray(route.points) ? route.points.map(sanitizePoint).filter(Boolean) : []
  const anchor = sanitizePoint(route.anchor)
  if (!anchor) return null
  return {
    dimension: 'minecraft:overworld',
    anchor,
    points: points.slice(0, MAX_POINTS),
    mine: route.mine === true,
    ...(route.mine === true && Number.isSafeInteger(route.probeSteps) && route.probeSteps >= 0
      ? { probeSteps: Math.min(MAX_POINTS, route.probeSteps) } : {}),
    ...(route.mine === true && route.inGallery === true ? { inGallery: true } : {}),
    heading: sanitizePoint(route.heading),
    mouth: sanitizePoint(route.mouth),
    inward: sanitizePoint(route.inward),
    updated_at_ms: updated
  }
}

function sanitizePoint(point) {
  if (!point || typeof point !== 'object') return null
  const x = Number(point.x), y = Number(point.y), z = Number(point.z)
  if (![x, y, z].every(Number.isFinite) || Math.abs(x) > COORDINATE_LIMIT || Math.abs(z) > COORDINATE_LIMIT
      || Math.abs(y) > 4096) return null
  return { x: Math.floor(x), y: Math.floor(y), z: Math.floor(z) }
}

module.exports = {
  TerrainRouteStore, runIdFromTaskId, sanitizePoint, scopeKey, worldKey,
  MAX_AGE_MS, MAX_ENTRIES, MAX_POINTS, SCHEMA_VERSION
}
