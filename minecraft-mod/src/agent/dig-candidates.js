'use strict'

const { terrainCell, terrainLiquid, terrainStandingState } = require('./navigation-policy')
const { WOOD_LOGS } = require('./pickup-approach')
const { eyePosition, opticalHit } = require('./optical-ray')
const PICKUP_NEIGHBORS = [[1, 0], [-1, 0], [0, 1], [0, -1]]

// Which visible blocks the scheduler may offer as a *dig* candidate.
//
// Round 80 exposed the failure this guards. The soil staircase cut a tread, the
// verified dig on the face it exposed produced cobblestone, and the next plan
// picked another stone block from the same 4x4x4 window. That block was the
// floor of the tread the Bot had just cut, so the mod refused the dig with
// "不能挖掉原路台阶的支撑方块" - twice in a row, at t=390.88 and t=409.48 - and
// every refusal forced a full replan. The log looks like descent jitter; the
// cause is a candidate the run could never legitimately dig.
//
// The predicate lives here, as a pure function, so it can be unit-tested
// without a live client, and `visibleBlocks()` in index.js applies it to the
// list it hands the planner. `isSupportingBot` and `treadSupportCell` stay the
// authoritative implementations in survival-actions.js; this module receives
// their answers as booleans.

// Plain stone the shaft itself cuts. These are the blocks that can become the
// support of a tread, and the only ones this filter hides on that ground.
const STONE_FACE = /^(stone|cobblestone|deepslate|cobbled_deepslate|andesite|diorite|granite|tuff|calcite)$/

// Everything a pickaxe gathers, including ores. Kept separate because an ore is
// the goal: hiding one would recreate a different round-80 failure where the run
// walks past the vein the shaft just exposed.
const GATHERABLE = new RegExp(`^(?:${STONE_FACE.source.slice(2, -2)}|(?:deepslate_)?(?:coal|iron|copper|gold|redstone|lapis|diamond|emerald)_ore)$`)

function isStoneFace(block) {
  return Boolean(block && typeof block.name === 'string' && STONE_FACE.test(block.name))
}

function isGatherable(block) {
  return Boolean(block && typeof block.name === 'string' && GATHERABLE.test(block.name))
}

// `flags` come straight from the two predicates the mod already owns. Passing
// booleans (instead of the bot) keeps this testable.
//
// Rules, narrow on purpose:
//   * the cell the Bot stands on is never offered (its dig would drop the Bot) -
//     this was already true and stays true;
//   * plain stone that supports a recorded tread is never offered: digging it
//     destroys the only way back out of the shaft, and the mod vetoes it anyway;
//   * an ore is filtered only by "the Bot is standing on it", exactly as before.
//     If an ore ever supports a tread the descent must not stop on it, which is
//     a route problem the receipt reports, not something to hide from the list.
function offerableDigTarget(block, { supportingBot = false, treadSupport = false } = {}) {
  if (!isGatherable(block)) return true // not our business; other gates decide
  if (supportingBot) return false
  if (treadSupport && isStoneFace(block)) return false
  return true
}

// Predict the centre-column landing after a resource block is removed.
// This ranks nearby digs; only the actual server drop can confirm pickup.
function dryResourceLanding(bot, point, options = {}) {
  const feet = bot.entity?.position
  if (!feet || point.y < Math.floor(feet.y + .01) - 1) return null
  const air = { name: 'air', boundingBox: 'empty' }
  const afterBreak = { blockAt: p => p.equals(point) ? air : bot.blockAt(p, false) }
  const awarenessAt = p => p.equals(point) ? null : options.awarenessAt?.(p)
  const terrain = { ...options, awarenessAt }
  const lowest = Math.max(point.y - 5, Math.floor(feet.y + .01) - 1)
  for (let y = point.y; y >= lowest; y--) {
    const p = point.offset(0, y - point.y, 0)
    const block = afterBreak.blockAt(p)
    const cell = terrainCell(block, awarenessAt(p))
    if (!cell.loaded || !(cell.clear || cell.thin) || terrainLiquid(block) || options.isForbidden?.(p)) return null
    const floor = p.offset(0, -1, 0)
    const head = p.offset(0, 1, 0)
    const below = afterBreak.blockAt(floor)
    const above = afterBreak.blockAt(head)
    if (!below || !above || terrainLiquid(below) || terrainLiquid(above)
        || terrainCell(above, awarenessAt(head)).hazard) return null
    if (terrainStandingState(afterBreak, p, terrain) === 'valid') return p
    const support = terrainCell(below, awarenessAt(floor))
    if (support.support) {
      if (support.falling || options.isForbidden?.(floor) || options.isForbidden?.(head)) return null
      // Items fit under a low ceiling and can sometimes be picked up from
      // a neighboring dry cell without the Bot entering the item cell.
      return PICKUP_NEIGHBORS.some(([dx, dz]) => {
        const stance = p.offset(dx, 0, dz)
        return [stance, stance.offset(0, 1, 0), stance.offset(0, -1, 0)]
          .every(q => !terrainLiquid(afterBreak.blockAt(q)))
          && terrainStandingState(afterBreak, stance, terrain) === 'valid'
      }) ? p : null
    }
  }
  return null
}

// Request #6: Locate actual drop landing position for wood (may differ from break position)
// Handles falls, merges on terrain/leaves, finds lowest dry cell within 1 block
function findWoodCandidates(bot, dropPosition, options = {}) {
  if (!bot || !dropPosition) return null
  const feet = bot.entity?.position
  if (!feet || dropPosition.y < Math.floor(feet.y + .01) - 1) return null
  const air = { name: 'air', boundingBox: 'empty' }
  const afterBreak = { blockAt: p => p.equals(dropPosition) ? air : bot.blockAt(p, false) }
  const awarenessAt = p => p.equals(dropPosition) ? null : options.awarenessAt?.(p)
  const terrain = { ...options, awarenessAt }
  const lowest = Math.max(dropPosition.y - 5, Math.floor(feet.y + .01) - 1)
  
  for (let y = dropPosition.y; y >= lowest; y--) {
    const p = dropPosition.offset(0, y - dropPosition.y, 0)
    const block = afterBreak.blockAt(p)
    const cell = terrainCell(block, awarenessAt(p))
    if (!cell.loaded || !(cell.clear || cell.thin) || terrainLiquid(block) || options.isForbidden?.(p)) return null
    const floor = p.offset(0, -1, 0)
    const head = p.offset(0, 1, 0)
    const below = afterBreak.blockAt(floor)
    const above = afterBreak.blockAt(head)
    if (!below || !above || terrainLiquid(below) || terrainLiquid(above)
        || terrainCell(above, awarenessAt(head)).hazard) return null
    if (terrainStandingState(afterBreak, p, terrain) === 'valid') return p
    const support = terrainCell(below, awarenessAt(floor))
    if (support.support) {
      if (support.falling || options.isForbidden?.(floor) || options.isForbidden?.(head)) return null
      return PICKUP_NEIGHBORS.some(([dx, dz]) => {
        const stance = p.offset(dx, 0, dz)
        return [stance, stance.offset(0, 1, 0), stance.offset(0, -1, 0)]
          .every(q => !terrainLiquid(afterBreak.blockAt(q)))
          && terrainStandingState(afterBreak, stance, terrain) === 'valid'
      }) ? p : null
    }
  }
  return null
}

// Request #6: Check if wood position is reachable with obstruction detection
// Returns true if reachable directly or after clearing vine obstructions
function isWoodReachableAfterClearing(bot, woodPosition, options = {}) {
  if (!bot || !woodPosition) return false
  const eye = options.eyePosition || eyePosition(bot)
  const reach = options.reach || 4.25
  const stepResolution = options.stepResolution || 0.3
  
  // Calculate distance to wood center
  const target = woodPosition.offset(0.5, 0.5, 0.5)
  const distance = eye.distanceTo(target)
  
  // If beyond reach, unreachable
  if (distance > reach + 0.1) return false
  
  // If too close, assume reachable
  if (distance < 0.1) return true
  
  // Raycast in steps along the line of sight
  const ray = target.minus(eye)
  const direction = ray.scaled(1 / distance)
  
  for (let t = 0; t <= distance; t += stepResolution) {
    const checkPoint = eye.plus(direction.scaled(t))
    const checkBlock = bot.blockAt(checkPoint, false)
    if (!checkBlock || !checkBlock.name) continue
    
    const name = String(checkBlock.name || '').replace(/^minecraft:/, '')
    // Air or see-through: continue
    if (/^(air|cave_air|void_air|water|glass)/.test(name)) continue
    // Vine: clearable, but we found obstruction - report true (can be cleared)
    if (name === 'vine') return true
    // Other opaque block: blocked permanently
    if (!/^(air|cave_air|void_air)$/.test(name)) return false
  }
  
  // All clear or only vines found
  return true
}

module.exports = { 
  GATHERABLE, STONE_FACE, isGatherable, isStoneFace, offerableDigTarget, dryResourceLanding,
  findWoodCandidates, isWoodReachableAfterClearing 
}


