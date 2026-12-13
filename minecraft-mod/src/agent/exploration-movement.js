'use strict'

const { Vec3 } = require('vec3')
const { terrainCell } = require('./navigation-policy')

function loadedDry(bot, p, isForbidden, collision) {
  if (isForbidden?.(p)) return false
  const cell = terrainCell(bot.blockAt(p, false))
  if (!cell.loaded || cell.hazard || cell.climbable) return false
  if (collision === 'empty') return cell.clear
  if (collision === 'full') return cell.support && cell.fullHeight && !cell.falling && !cell.leaf
  return true
}

function gapIsSafe(bot, node, dir, isForbidden) {
  if (Math.abs(dir.x) + Math.abs(dir.z) !== 1) return false
  const from = new Vec3(node.x, node.y, node.z)
  const gap = from.offset(dir.x, 0, dir.z)
  const landing = from.offset(2 * dir.x, 0, 2 * dir.z)
  const next = landing.offset(dir.x, 0, dir.z)
  // A missed jump needs a real dry bottom, at most three blocks below our
  // feet. Keep unknown terrain, deep ravines and liquids out of the graph.
  for (const p of [from, gap, landing, next]) {
    for (let y = 0; y <= 2; y++) if (!loadedDry(bot, p.offset(0, y, 0), isForbidden, 'empty')) return false
  }
  for (const p of [from, landing, next]) {
    if (!loadedDry(bot, p.offset(0, -1, 0), isForbidden, 'full')) return false
  }
  for (let depth = 1; depth <= 4; depth++) {
    const p = gap.offset(0, -depth, 0)
    if (depth >= 2 && loadedDry(bot, p, isForbidden, 'full')) return true
    if (!loadedDry(bot, p, isForbidden, 'empty')) return false
  }
  return false
}

function installExplorationParkour(bot, moves, { isForbidden, minimumHealth = 10 } = {}) {
  const previous = moves.getMoveParkourForward
  const owns = Object.hasOwn(moves, 'getMoveParkourForward')
  const oldAllowed = moves.allowParkour
  if (typeof previous !== 'function') return () => {}
  moves.allowParkour = true
  moves.getMoveParkourForward = function (node, dir, neighbors) {
    if (!Number.isFinite(bot.health) || bot.health < Math.max(14, minimumHealth + 4)
        || !Number.isFinite(bot.food) || bot.food <= 6 || !gapIsSafe(bot, node, dir, isForbidden)) return
    const proposed = []
    previous.call(this, node, dir, proposed)
    for (const landing of proposed) {
      if (landing.x === node.x + 2 * dir.x && landing.z === node.z + 2 * dir.z && landing.y === node.y) {
        // Prefer a short walk to a jump; use the jump instead of a large detour.
        landing.cost += 2
        neighbors.push(landing)
      }
    }
  }
  return () => {
    moves.allowParkour = oldAllowed
    if (owns) moves.getMoveParkourForward = previous
    else delete moves.getMoveParkourForward
  }
}

function straightSprintRun(bot, path, isForbidden) {
  if (!Array.isArray(path) || !bot.entity?.onGround || !Number.isFinite(bot.health) || bot.health < 14
      || !Number.isFinite(bot.food) || bot.food <= 10) return []
  const from = bot.entity.position.floored()
  // Pathfinder prunes its private path while moving. Synchronize against the
  // current cell before reading the next nodes from the recorded path.
  const index = path.findLastIndex(node => Math.floor(node.x) === from.x && Math.floor(node.y) === from.y
    && Math.floor(node.z) === from.z)
  const cells = path.slice(index + 1, index + 6)
  if (cells.length < 5) return []
  const dx = cells[0].x - from.x, dz = cells[0].z - from.z
  if (Math.max(Math.abs(dx), Math.abs(dz)) !== 1) return []
  const runway = p => {
    if (!loadedDry(bot, p.offset(0, -1, 0), isForbidden, 'full')) return false
    for (let y = 0; y <= 3; y++) if (!loadedDry(bot, p.offset(0, y, 0), isForbidden, 'empty')) return false
    return true
  }
  for (const [i, p] of [from, ...cells].entries()) {
    if (p.action || p.x !== from.x + i * dx || p.z !== from.z + i * dz || p.y !== from.y) return []
    const feet = new Vec3(p.x, p.y, p.z)
    if (!runway(feet)) return []
    // Diagonal jumps sweep both corner cells, not just the route centerline.
    if (i > 0 && dx && dz && (!runway(feet.offset(-dx, 0, 0)) || !runway(feet.offset(0, 0, -dz)))) return []
  }
  return cells
}

module.exports = { gapIsSafe, installExplorationParkour, straightSprintRun }
