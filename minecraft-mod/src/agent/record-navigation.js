'use strict'

const fs = require('node:fs')
const path = require('node:path')

function point(value) {
  if (!value || ![value.x, value.y, value.z].every(Number.isFinite)) return null
  const round = n => Math.round(n * 100) / 100
  return [round(value.x), round(value.y), round(value.z)]
}

// Recording is local and opt-in; it does not send coordinates to the planner.
function createNavigationRecorder(file, position, now = Date.now) {
  if (!file || !path.isAbsolute(file)) return null
  let failed = false
  function write(record) {
    if (failed) return
    try {
      fs.appendFileSync(file, JSON.stringify({ time_ms: now(), ...record }) + '\n', { mode: 0o600 })
    } catch (error) {
      failed = true
      process.stderr.write(`Navigation recording disabled: ${error.code || 'write failed'}\n`)
    }
  }
  const timer = setInterval(() => {
    const current = point(position())
    if (current) write({ type: 'position', point: current })
  }, 250)
  timer.unref()
  return {
    footfall({ position, visits }) {
      write({ type: 'terrain_footfall', point: point(position), visits })
    },
    route(nodes) {
      const current = point(position())
      const planned = nodes.slice(0, 128).map(point).filter(Boolean)
      write({ type: 'route', points: planned.length && current ? [current, ...planned] : planned })
    },
    survey({ seek, start, choices, selected, elapsedMs, end, outcome }) {
      write({ type: 'survey_attempt', version: 1, seek, start: point(start),
        choices: choices.map(choice => ({ point: point(choice.p), score: choice.score,
          visited: choice.visited, exact: Boolean(choice.exact), recall: Boolean(choice.recall) })),
        selected, elapsed_ms: Math.round(elapsedMs), end: point(end), outcome })
    },
    shaftDig({ target, block, tool, breakTicks, elapsedMs }) {
      write({ type: 'survival_shaft_dig', target: point(target), block, tool,
        break_ticks: breakTicks, dig_ms: Math.round(elapsedMs) })
    },
    movement(event) {
      if (event.type === 'navigation_auto_jump') {
        write({ type: event.type, phase: event.phase, point: point(event.position), target: point(event.target),
          ...(event.from ? { from: point(event.from) } : {}), ticks: event.ticks, reason: event.reason })
      } else if (event.type === 'navigation_sprint_jump') {
        write({ type: event.type, point: point(event.position) })
      } else if (event.type === 'survival_mine_step') {
        write({ type: event.type, point: point(event.position), depth: event.depth,
          excavate_ms: event.excavate_ms, land_ms: event.land_ms, repair: event.repair })
      } else if (event.type === 'survival_exit_walk_stalled' || event.type === 'survival_exit_step_failed'
          || event.type === 'survival_quarry_step' || event.type === 'survival_quarry_rejoined'
          || event.type === 'survival_tread_recut' || event.type === 'survival_tread_skipped') {
        write({ type: event.type, route: event.route, tread: point(event.tread),
          point: point(event.position ?? event.landed_at), clause: event.clause, walk_seconds: event.walkBudget })
      } else if (event.type === 'survival_cave_iron_seen' || event.type === 'survival_mine_iron_seen'
          || event.type === 'survival_resource_spotted') {
        write({ type: event.type, seek: event.seek ?? 'iron_ore',
          point: point(event.position), target: point(event.target), reachable: event.reachable ?? !event.visible_only })
      } else if (['survival_quarry_remembered', 'survival_quarry_unavailable', 'survival_quarry_reused'].includes(event.type)) {
        write({ type: event.type, point: point(event.position), steps: event.steps, clause: event.clause })
      } else if (event.type === 'survival_vein_window') {
        write({ type: event.type, point: point(event.position), target: point(event.target), cuts: event.cuts })
      } else if (event.type === 'survival_cave_inspected') {
        write({ type: event.type, point: point(event.position), target: point(event.target),
          new_cells: event.new_cells, route_new_cells: event.route_new_cells, moving_samples: event.moving_samples,
          old_tread_cells: event.old_tread_cells, backtrack_steps: event.backtrack_steps,
          failed_edges: event.failed_edges, stop_reason: event.stop_reason, can_continue: event.can_continue,
          movement_legs: event.movement_legs, repeated_cells: event.repeated_cells, junction_transfers: event.junction_transfers,
          junction_steps: event.junction_steps, junction_ms: event.junction_ms })
      } else if (event.type === 'survival_cave_junction_transfer') {
        write({ type: event.type, from: point(event.from), to: point(event.to), point: point(event.position),
          steps: event.steps, elapsed_ms: event.elapsed_ms, reached: event.reached, stop_reason: event.stop_reason })
      } else if (event.type === 'survival_cave_edge_failed') {
        write({ type: event.type, from: point(event.from), to: point(event.to), point: point(event.position),
          code: event.code, detail: event.detail })
      } else if (event.type === 'survival_cave_downhill_iron_hint') {
        write({ type: event.type, from: point(event.from), to: point(event.to), target: point(event.target) })
      } else if (event.type === 'survival_water_descent') {
        write({ type: event.type, status: event.status, reason: event.reason,
          entered_water: event.enteredWater === true, point: point(event.position),
          landing: point(event.landing), egress: point(event.egress) })
      }
    },
    close() { clearInterval(timer) }
  }
}

module.exports = { createNavigationRecorder }
