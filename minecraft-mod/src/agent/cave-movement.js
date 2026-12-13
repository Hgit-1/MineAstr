'use strict'

const { terrainCell, terrainLiquid, terrainStandingState } = require('./navigation-policy')

// Health is measured in HP (2 HP = one heart). Use the collision surface,
// not the integer cell delta: falling 3.5 blocks can already cost 1 HP.
const FREE_FALL = 3, MAX_DAMAGE = 2
const EPS = 1e-6, BODY = 1.8
const FULL = [[0, 0, 0, 1, 1, 1]]
const CARDINAL = [[1, 0], [-1, 0], [0, 1], [0, -1]]

function fallDamage(drop) {
  return Number.isFinite(drop) ? Math.max(0, Math.ceil(drop - FREE_FALL)) : Infinity
}

function maxDryDrop(health, reserve = 10) {
  return FREE_FALL + (Number.isFinite(health) && Number.isFinite(reserve)
    ? Math.max(0, Math.min(MAX_DAMAGE, Math.floor(health - Math.max(1, reserve)))) : 0)
}

function smallUprightTip(block) {
  const s = block?.getProperties?.()
  return block?.name?.replace(/^minecraft:/, '') === 'pointed_dripstone'
    && s?.vertical_direction === 'up' && s.thickness === 'tip' && !terrainLiquid(block)
}

// A server veto is never overridden by a client shape. The one local
// exception to the sprint hazard list is an isolated dry stalagmite tip;
// it is a raised WALKING surface, never a drop landing.
function geometry(bot, p, options, permitTip = false) {
  if (options.isForbidden?.(p)) return null
  const block = bot.blockAt(p, false), known = options.awarenessAt?.(p)
  if (!block?.name || terrainLiquid(block) || known?.fluid || known?.hazard || block.serverHazard) return null
  const tip = smallUprightTip(block)
  const cell = terrainCell(block, known)
  if (cell.hazard && !(permitTip && tip)) return null
  const boxes = known?.collision === false ? [] : known?.collision === true
    ? (known.collision_boxes?.length ? known.collision_boxes : FULL)
    : block.shapes ?? (cell.thin && block.getProperties?.()?.layers === 1 ? [] : block.boundingBox === 'block' ? FULL : [])
  const center = boxes.filter(([x0, , z0, x1, , z1]) => x1 > .2 && x0 < .8 && z1 > .2 && z0 < .8)
  return { block, known, center, top: center.reduce((v, b) => Math.max(v, b[4]), 0), tip }
}

function bodyClear(bot, p, bottom, top, options) {
  for (let y = Math.floor(bottom + EPS); y < top - EPS; y++) {
    const g = geometry(bot, p.offset(0, y - p.y, 0), options, y === p.y)
    if (!g || g.center.some(b => y + b[1] < top - EPS && y + b[4] > bottom + EPS)) return false
  }
  return true
}

// p names the cell containing the player's actual feet. A* instead names
// the node ABOVE a physical slab or tip, then adjusts its waypoint to the
// real shape top. Keep those coordinates distinct from occupied breadcrumbs.
function caveStance(bot, p, options = {}) {
  const g = geometry(bot, p, options, true)
  if (!g || g.top >= 1 || g.tip && !g.top) return null
  const base = p.offset(0, -1, 0), floor = geometry(bot, base, options)
  if (!floor) return null
  const top = p.y + g.top
  if (!g.top || g.tip || terrainCell(g.block, g.known).thin) {
    if (floor.top !== 1) return null
    // Preserve the existing bearing check for sand/gravel and thin coverings.
    if (terrainCell(floor.block, floor.known).falling && terrainStandingState(bot, p, options) !== 'valid') return null
  }
  if (g.top && terrainCell(g.block, g.known).falling) return null
  if (!bodyClear(bot, p, top, top + BODY, options)) return null
  const offset = g.top && !bot.pathfinder?.movements?.emptyBlocks?.has(g.block.type) ? 1 : 0
  return { top, node: p.offset(0, offset, 0), tip: g.tip }
}

// Only cardinal walking edges. Check the whole dry shaft, headroom at the
// lip, and the extra clearance needed to jump up a real step (>0.6 blocks).
function caveEdge(bot, from, to, options = {}, backOnly = false) {
  if (Math.abs(from.x - to.x) + Math.abs(from.z - to.z) !== 1) return false
  const a = caveStance(bot, from, options), b = caveStance(bot, to, options)
  if (!a || !b) return false
  const drop = a.top - b.top
  // A shallow step down onto a single tip is also walking (e.g. from the
  // adjacent full block). Do not use a stalagmite to land a real drop.
  if (drop < -1.2 || backOnly && drop > 1 || b.tip && drop > .6 + EPS
      || fallDamage(drop) > maxDryDrop(bot.health, options.minimumHealth) - FREE_FALL) return false
  if (drop > 0) return bodyClear(bot, to, b.top, a.top + BODY, options)
  // A normal one-block jump peaks just above the ledge. A harmless ceiling
  // at ledge + 2 clips the last few centimetres of the arc; it doesn't prevent
  // the player from landing. Requiring the *unclipped* arc here rejected both
  // the uphill step AND the reverse proof for walking downhill under that roof.
  const head = b.top + BODY
  if (!bodyClear(bot, from, a.top, head, options) || !bodyClear(bot, to, b.top, head, options)) return false
  if (-drop > .6) {
    const apexHead = a.top + 1.25 + BODY
    for (let y = Math.floor(head); y < apexHead - EPS; y++) {
      if (![from, to].every(p => geometry(bot, p.offset(0, y - p.y, 0), options))) return false
    }
  }
  return true
}

// A drop shortcut is useful when a short ordinary ramp returns to the lip.
// This dry, loaded, bounded search neither digs nor adds speculative route
// points. It is run again on return; an altered ramp is not a valid exit.
function caveReturnPath(bot, lower, lip, options = {}) {
  const queue = [lower], parent = new Map([[lower.toString(), null]])
  for (let i = 0; i < queue.length && i < 160; i++) {
    const here = queue[i]
    for (const [x, z] of CARDINAL) for (const dy of [1, 0, -1]) {
      const p = here.offset(x, dy, z), key = p.toString()
      if (parent.has(key) || p.y < lower.y - 1 || p.y > lip.y + 1
          || Math.abs(p.x - lower.x) + Math.abs(p.z - lower.z) > 6 || !caveEdge(bot, here, p, options, true)) continue
      parent.set(key, here)
      if (p.equals(lip)) {
        const path = []
        for (let cur = p; !cur.equals(lower); cur = parent.get(cur.toString())) path.push(cur)
        return path.length <= 16 ? path.reverse() : null
      }
      queue.push(p)
    }
  }
  return null
}

module.exports = { fallDamage, maxDryDrop, smallUprightTip, caveStance, caveEdge, caveReturnPath }
