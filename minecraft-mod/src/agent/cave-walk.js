'use strict'

const { goals } = require('mineflayer-pathfinder')
const { withDryPickupMovement } = require('./navigation-policy')
const { runPathfinderSegment } = require('./navigation')
const { caveStance, caveEdge } = require('./cave-movement')

// Work in pathfinder-node coordinates for A*, but keep actual feet cells for
// geometry, damage and recording. Only the authorised edge gets a larger
// dropdown limit (the pathfinder measures to the supporting block).
async function walkCaveLeg(bot, from, cells, observeTick, options) {
  const moves = bot.pathfinder.movements, key = p => `${p.x},${p.y},${p.z}`
  const edges = new Map()
  let prev = from, a = caveStance(bot, prev, options)
  for (const p of cells) {
    const b = caveStance(bot, p, options)
    if (!a || !b || !caveEdge(bot, prev, p, options)) throw new Error('洞道落脚点或净空已改变')
    edges.set(key(a.node), { from: prev, to: p, node: b.node })
    prev = p; a = b
  }
  const goal = a.node
  options.assertActive()
  return withDryPickupMovement(moves, async () => {
    const getNeighbors = moves.getNeighbors, shortcut = bot.pathfinder.enablePathShortcut
    // Keep each cardinal waypoint even at a bend. The generic optimizer can
    // skip a tread by drawing a diagonal across a corner we never approved.
    bot.pathfinder.enablePathShortcut = false
    moves.getNeighbors = function (node) {
      const edge = edges.get(key(node))
      if (!edge || !caveEdge(bot, edge.from, edge.to, options)) return []
      const saved = this.maxDropDown
      try {
        this.maxDropDown = Math.max(saved, node.y - edge.node.y + 1)
        return getNeighbors.call(this, node).filter(p => key(p) === key(edge.node) && !p.parkour
          && !p.toBreak?.length && !p.toPlace?.length && !p.toUse?.length && !p.climbTo)
      } finally { this.maxDropDown = saved }
    }
    try {
      return await runPathfinderSegment(bot, new goals.GoalBlock(goal.x, goal.y, goal.z), {
        assertActive: options.assertActive, emit: options.emit || (() => {}), attempt: 1,
        observeTick, isForbidden: options.isForbidden, blockAwareness: options.awarenessAt,
        getServerAwareness: options.getServerAwareness, onRoute: options.recordCavePath,
        deadlineMilliseconds: 4000 + 700 * cells.length, stallTimeoutMilliseconds: 2000,
        watchdogIntervalMilliseconds: 100, actionStallTimeoutMilliseconds: 2000,
        interactionStallTimeoutMilliseconds: 2000, sprintPolicy: { enabled: false }
      })
    } finally {
      moves.getNeighbors = getNeighbors
      bot.pathfinder.enablePathShortcut = shortcut
    }
  })
}

module.exports = { walkCaveLeg }
