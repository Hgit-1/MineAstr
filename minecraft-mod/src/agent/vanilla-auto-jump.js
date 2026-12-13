'use strict'

const { Vec3 } = require('vec3')
const { PlayerState } = require('prismarine-physics')
const { terrainCell, terrainStandingState } = require('./navigation-policy')

// An input action, not a new A* edge. LocalPlayer.updateAutoJump in 1.21.1
// tests both sides of the player at feet + .51, looks ahead by movement speed
// * 7, and queues one jump for the next tick on a rise in (.5, 1.2]. Here we
// deliberately do not extend that height for potions or jump across gaps.
const EPS = 1e-5, MAX_TICKS = 16
const columnKey = (x, z) => `${x},${z}`
const cellAt = (x, y, z) => new Vec3(Math.floor(x), Math.floor(y), Math.floor(z))
const normalNode = n => n && !n.parkour && !n.climbTo && (!n.routeMode || n.routeMode === 'walk') &&
  !n.toBreak?.length && !n.toPlace?.length && !n.toUse?.length

function intersectsXZ(x, z, dx, dz, len, x0, z0, x1, z1) {
  let lo = 0, hi = len
  for (const [p, d, min, max] of [[x, dx, x0, x1], [z, dz, z0, z1]]) {
    if (Math.abs(d) < EPS) { if (p <= min || p >= max) return false; continue }
    const a = (min - p) / d, b = (max - p) / d
    lo = Math.max(lo, Math.min(a, b)); hi = Math.min(hi, Math.max(a, b))
    if (lo > hi) return false
  }
  return true
}

function freeToWalk(bot) {
  const e = bot.entity, c = bot.controlState
  return c && !c.sneak && !c.back && !c.left && !c.right && !e.isInWater && !e.isInLava && !e.isInWeb &&
    !e.elytraFlying && !bot.vehicle && !bot.isUsingHeldItem && !bot.targetDigBlock &&
    !bot.pathfinder?.isMining?.() && !bot.pathfinder?.isBuilding?.() && !bot.pathfinder?.isInteracting?.()
}

function footing(bot, x, y, z, options) {
  const q = cellAt(x, y - EPS, z), block = bot.blockAt(q, false), known = options.awarenessAt?.(q)
  if (!block || !Array.isArray(block.shapes) || options.isForbidden?.(q) || known?.openable ||
      /^(?:honey_block|slime_block|.*(?:door|fence_gate))$/.test(block.name)) return null
  const t = terrainCell(block, known)
  if (!t.support || t.leaf || t.climbable || !block.shapes.some(s => s[0] <= .2 && s[3] >= .8 &&
      s[2] <= .2 && s[5] >= .8 && Math.abs(q.y + s[4] - y) < EPS)) return null
  if (terrainStandingState(bot, q.offset(0, 1, 0), options) !== 'valid') return null
  return { q, block }
}

// Validate the swept footprint, not just two center cells. A glancing approach
// must not cut over water, a forbidden corner or an unsupported sand stack.
function corridor(bot, from, to, options) {
  const width = bot.physics.playerHalfWidth, height = bot.physics.playerHeight
  const dx = to.x - from.x, dz = to.z - from.z, columns = new Set()
  for (let x = Math.floor(Math.min(from.x, to.x) - width); x <= Math.floor(Math.max(from.x, to.x) + width); x++) {
    for (let z = Math.floor(Math.min(from.z, to.z) - width); z <= Math.floor(Math.max(from.z, to.z) + width); z++) {
      if (!intersectsXZ(from.x, from.z, dx, dz, 1, x - width, z - width, x + 1 + width, z + 1 + width)) continue
      if (!footing(bot, x, to.y, z, options) && !footing(bot, x, from.y, z, options)) return null
      const head = cellAt(x, from.y + height, z)
      for (const [i, q] of [head, head.offset(0, 1, 0)].entries()) {
        const c = terrainCell(bot.blockAt(q, false), options.awarenessAt?.(q))
        // A dry ceiling may clip the top of the arc without preventing the
        // climb. Require body clearance and let the exact simulator decide
        // whether the clipped arc still lands on the intended tread.
        if (!c.loaded || c.hazard || c.climbable || (i === 0 && !c.clear) || options.isForbidden?.(q)) return null
      }
      columns.add(columnKey(x, z))
    }
  }
  return columns
}

function inside(bot, columns, p, target, options) {
  const width = bot.physics.playerHalfWidth, xCell = Math.floor(p.x), zCell = Math.floor(p.z)
  if (!columns.has(columnKey(xCell, zCell))) return false
  const overLanding = xCell === Math.floor(target.x) && zCell === Math.floor(target.z) && p.y >= target.y - EPS
  for (let x = Math.floor(p.x - width + EPS); x <= Math.floor(p.x + width - EPS); x++) {
    for (let z = Math.floor(p.z - width + EPS); z <= Math.floor(p.z + width - EPS); z++) {
      // A shoulder can extend past the target center line during braking. It
      // may overhang only a verified continuation of the *same* dry platform.
      if (!columns.has(columnKey(x, z)) && (!overLanding || !footing(bot, x, target.y, z, options))) return false
    }
  }
  return true
}

// Include the top of the arc, which can extend slightly into a fourth cell.
function clearAtApex(bot, p, options) {
  const w = bot.physics.playerHalfWidth, y = Math.floor(p.y + bot.physics.playerHeight - EPS)
  for (let x = Math.floor(p.x - w + EPS); x <= Math.floor(p.x + w - EPS); x++) {
    for (let z = Math.floor(p.z - w + EPS); z <= Math.floor(p.z + w - EPS); z++) {
      const q = new Vec3(x, y, z), c = terrainCell(bot.blockAt(q, false), options.awarenessAt?.(q))
      if (!c.loaded || c.hazard || c.climbable || options.isForbidden?.(q)) return false
    }
  }
  return true
}

function steering(p, target) {
  const dx = target.x - p.x, dz = target.z - p.z
  return { yaw: Math.atan2(-dx, -dz), forward: Math.hypot(dx, dz) > .18 }
}

function landed(p, target) {
  return Math.abs(p.y - target.y) < .025 && Math.floor(p.x) === Math.floor(target.x) && Math.floor(p.z) === Math.floor(target.z)
}

function onLandingLip(bot, p, target) {
  if (Math.abs(p.y - target.y) >= .025) return false
  const x = Math.floor(target.x), z = Math.floor(target.z), w = bot.physics.playerHalfWidth - EPS
  return p.x + w > x && p.x - w < x + 1 && p.z + w > z && p.z - w < z + 1
}

// Pathfinder's normal prediction accepts |dy| < 1 even while airborne.
// Check the *first grounded landing* with identical steering and a single
// impulse instead. Simulations never set inputs on the real bot.
function predictsLanding(bot, node, columns, options) {
  const world = { getBlock: p => bot.blockAt(p, false) }
  const control = { forward: true, jump: true, back: false, left: false, right: false, sprint: false, sneak: false }
  const state = new PlayerState(bot, control)
  // Higher or unusually long arcs need a different clearance envelope.
  if (state.jumpBoost || state.levitation || state.slowFalling) return false
  for (let tick = 0; tick < MAX_TICKS; tick++) {
    const steer = steering(state.pos, node)
    state.yaw = steer.yaw; control.forward = steer.forward; control.jump = tick === 0
    bot.physics.simulatePlayer(state, world)
    if (state.isInWater || state.isInLava || state.isInWeb || !inside(bot, columns, state.pos, node, options) ||
        !clearAtApex(bot, state.pos, options)) return false
    if (state.onGround) {
      if (tick > 0 && landed(state.pos, node)) return true
      if (!onLandingLip(bot, state.pos, node)) return false
    }
  }
  return false
}

function ordinaryAscent(from, to) {
  const rise = to?.y - from.y
  return normalNode(to) && rise > .5 && rise <= 1.2 && Math.max(
    Math.abs(Math.floor(to.x) - Math.floor(from.x)), Math.abs(Math.floor(to.z) - Math.floor(from.z))) === 1
}

function probeStep(bot, node, motion, options) {
  const e = bot.entity, p = e.position
  if (!ordinaryAscent(p, node) || !e.onGround || !freeToWalk(bot) || !bot.controlState.forward ||
      bot.jumpQueued || bot.controlState.jump || bot.jumpTicks > 1 ||
      typeof bot.physics?.simulatePlayer !== 'function') return { reason: 'input_unavailable' }
  const start = footing(bot, p.x, p.y, p.z, options), end = footing(bot, node.x, node.y, node.z, options)
  if (!start || !end) return { reason: 'unsafe_footing' }

  const fx = -Math.sin(e.yaw), fz = -Math.cos(e.yaw)
  const speed = bot.physics.playerSpeed
  let mx = motion?.x ?? 0, mz = motion?.z ?? 0, length = Math.hypot(mx, mz)
  if (length * length <= .001 || length > .65) { mx = fx * speed; mz = fz * speed; length = speed }
  if (!(length > 0)) return { reason: 'no_motion' }
  const dx = mx / length, dz = mz / length, reach = length + Math.max(speed * 7, length)
  const alignment = fx * dx + fz * dz
  if (alignment < -.15) return { reason: 'heading_away' }
  const { q, block } = end, w = bot.physics.playerHalfWidth
  const touches = (sx, sz, distance) => block.shapes.some(([x0, y0, z0, x1, y1, z1]) =>
    q.y + y0 <= p.y + .51 && q.y + y1 >= p.y + .51 && [-w, w].some(side =>
      intersectsXZ(p.x - sz * side, p.z + sx * side, sx, sz, distance, q.x + x0, q.z + z0, q.x + x1, q.z + z1)))
  // Pathfinder changes its heading at a bend before the previous tick's
  // sideways displacement decays. Try its new forward input too; the full
  // simulation below still includes the carried velocity and actual collision.
  if (!touches(dx, dz, reach) && (alignment >= .7 || !touches(fx, fz, speed * 8))) return { reason: 'outside_sweep' }
  const columns = corridor(bot, p, node, options)
  if (!columns) return { reason: 'unsafe_corridor' }
  if (!predictsLanding(bot, node, columns, options)) return { reason: 'no_predicted_landing' }
  return { plan: { from: p.clone(), node, columns } }
}

function planStep(bot, node, motion, options = {}) {
  return probeStep(bot, node, motion, options).plan ?? null
}

const stepKey = (from, to) => `${cellAt(from.x, from.y, from.z)}>${cellAt(to.x, to.y, to.z)}`
const avoidance = new WeakMap()
function missedSteps(bot) {
  const dimension = bot.game?.dimension
  const old = avoidance.get(bot)
  if (old?.entity === bot.entity && old.dimension === dimension) return old.edges
  const edges = new Map()
  avoidance.set(bot, { entity: bot.entity, dimension, edges })
  return edges
}

function avoidMissedAscent(bot, moves) {
  if (typeof moves?.getNeighbors !== 'function') return () => {}
  const neighbors = moves.getNeighbors, own = Object.hasOwn(moves, 'getNeighbors')
  const filter = function (node) {
    const edges = missedSteps(bot), now = Date.now()
    return neighbors.call(this, node).filter(to => !ordinaryAscent(node, to) || !(edges.get(stepKey(node, to)) > now))
  }
  moves.getNeighbors = filter
  return () => {
    if (moves.getNeighbors !== filter) return
    if (own) moves.getNeighbors = neighbors
    else delete moves.getNeighbors
  }
}

function createAutoJump(bot, goal, options) {
  let flight = null, previous = null, selected = null
  const observed = new Set(), planned = new Set()
  const diagnostics = {
    selected: 0, not_queued: 0, queued: 0, landed: 0, missed: 0, misses_by_reason: {}
  }
  const report = (attempt, phase, reason) => {
    const { x, y, z } = attempt.node
    options.emit?.({ type: 'navigation_auto_jump', phase, reason, from: attempt.from,
      position: bot.entity.position.clone(), target: { x, y, z }, ...(attempt.ticks === undefined ? {} : { ticks: attempt.ticks }) })
  }
  const flushSelected = () => {
    if (!selected) return
    diagnostics.not_queued++
    report(selected, 'not_queued', selected.reason)
    selected = null
  }
  function reset(reason = 'path_reset') {
    previous = null
    flushSelected()
    if (!flight) return
    if (reason !== 'landed') report(flight, 'aborted', reason)
    // setControlState(false) by itself does not clear Mineflayer's one-shot
    // queued input if the task is cancelled before the next physics tick.
    if (flight.ticks === 0) bot.jumpQueued = false
    bot.setControlState('jump', false); bot.setControlState('forward', false)
    flight = null
  }
  return {
    get active() { return flight !== null }, reset, diagnostics,
    notePath(path) {
      let from = bot.entity.position
      for (const to of path || []) {
        if (ordinaryAscent(from, to)) planned.add(stepKey(from, to))
        from = to
      }
    },
    noteUnselected() {
      if (goal?.constructor?.name !== 'GoalBlock' || !bot.entity.onGround || !Number.isInteger(goal.y)) return
      const from = bot.entity.position, node = { x: goal.x + .5, y: goal.y, z: goal.z + .5 }
      if (!ordinaryAscent(from, node) || !footing(bot, node.x, node.y, node.z, options)) return
      const key = stepKey(from, node)
      if (!observed.has(key) && !planned.has(key)) report({ from, node }, 'not_selected', 'no_direct_ascent_on_route')
    },
    start(node, activeGoal) {
      const p = bot.entity.position, motion = previous && p.minus(previous)
      previous = p.clone()
      if (goal !== activeGoal || flight) return false
      if (!ordinaryAscent(p, node)) { flushSelected(); return false }
      const key = stepKey(p, node)
      if (selected?.key !== key) {
        flushSelected()
        diagnostics.selected++
        observed.add(key)
        selected = { key, from: p.clone(), node }
      }
      const { plan, reason } = probeStep(bot, node, motion, options)
      if (!plan) { selected.reason = reason; return false }
      selected = null
      flight = { ...plan, ticks: 0 }
      bot.setControlState('sprint', false); bot.setControlState('jump', true)
      diagnostics.queued++
      report(flight, 'queued'); return true
    },
    holdStockJump(node) {
      if (!selected || selected.node !== node || !['heading_away','outside_sweep','unsafe_corridor','no_predicted_landing'].includes(selected.reason)) return false
      // A stock fallback can otherwise jump while this controller is still
      // waiting for its sweep or refusing the arc. Let the bot close the
      // distance only if the next unjumped tick stays on dry, supported ground.
      const controls = { forward: true, jump: false, back: false, left: false, right: false, sprint: false, sneak: false }
      const state = new PlayerState(bot, controls), from = state.pos.clone()
      bot.physics.simulatePlayer(state, { getBlock: p => bot.blockAt(p, false) })
      const forward = state.onGround && Math.abs(state.pos.y - from.y) < .025 && !state.isInWater
        && !state.isInLava && !state.isInWeb && Boolean(corridor(bot, from, state.pos, options))
      bot.setControlState('forward', forward)
      bot.setControlState('sprint', false)
      return true
    },
    advance(node, activeGoal) {
      if (!flight) return false
      if (goal !== activeGoal || node !== flight.node) { reset('path_changed'); return false }
      const e = bot.entity, p = e.position
      flight.ticks++
      bot.setControlState('jump', false)
      let miss = null
      if (!normalNode(node) || !freeToWalk(bot)) miss = 'movement_interrupted'
      else if (!inside(bot, flight.columns, p, node, options)) miss = 'left_corridor'
      else if (!footing(bot, node.x, node.y, node.z, options) || !corridor(bot, flight.from, node, options) ||
          !clearAtApex(bot, p, options)) miss = 'geometry_changed'
      else if (e.onGround && !landed(p, node) && !onLandingLip(bot, p, node)) miss = 'wrong_landing'
      else if (flight.ticks >= MAX_TICKS && !(e.onGround && landed(p, node))) miss = 'flight_timeout'
      if (miss) {
        const edges = missedSteps(bot), now = Date.now()
        for (const [edge, until] of edges) if (until <= now || edges.size >= 64) edges.delete(edge)
        edges.set(stepKey(flight.from, node), now + 4000)
        diagnostics.missed++
        diagnostics.misses_by_reason[miss] = (diagnostics.misses_by_reason[miss] ?? 0) + 1
        report(flight, 'missed', miss)
        reset('landed') // the outcome was emitted above, not an external abort
        options.onMiss?.(miss)
        return true
      }
      if (e.onGround && landed(p, node)) { report(flight, 'landed'); diagnostics.landed++; reset('landed'); return false }
      const steer = steering(p, node)
      if (steer.forward) bot.look(steer.yaw, 0)
      bot.setControlState('forward', steer.forward); bot.setControlState('sprint', false)
      return true
    }
  }
}

module.exports = { createAutoJump, planStep, avoidMissedAscent }
