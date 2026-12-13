'use strict'

const assert = require('node:assert/strict')
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')
const test = require('node:test')
const { createNavigationRecorder } = require('../record-navigation')

test('records observed positions and only the supplied active path', async t => {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'mineastr-navigation-'))
  t.after(() => fs.rmSync(directory, { recursive: true, force: true }))
  assert.equal(createNavigationRecorder('relative.jsonl', () => null), null)
  const file = path.join(directory, 'trace.jsonl')
  let at = 1000
  let pos = { x: 1.25, y: 69, z: -2.123 }
  const recorder = createNavigationRecorder(file, () => pos, () => at)
  t.after(() => recorder.close())
  recorder.route([{ x: 2, y: 69, z: -2 }, { x: NaN, y: 0, z: 0 }])
  const read = () => fs.readFileSync(file, 'utf8').trim().split('\n').map(line => JSON.parse(line))
  assert.deepEqual(read(), [{ time_ms: 1000, type: 'route', points: [[1.25, 69, -2.12], [2, 69, -2]] }])
  pos = { x: 1.75, y: 69, z: -2 }
  at = 1250
  await new Promise(resolve => setTimeout(resolve, 300))
  recorder.close()
  recorder.route([])
  const records = read()
  assert.deepEqual(records[1], { time_ms: 1250, type: 'position', point: [1.75, 69, -2] })
  assert.deepEqual(records.at(-1), { time_ms: 1250, type: 'route', points: [] })
  recorder.survey({ seek: 'wood', start: pos, end: { x: 2.5, y: 69, z: -2 }, selected: 0,
    elapsedMs: 412.4, outcome: 'reachable_resource', choices: [
      { p: { x: 3, y: 69, z: -2 }, score: 6, visited: false },
      { p: { x: 2, y: 68, z: -3 }, score: 2, visited: true, exact: true }
    ] })
  assert.deepEqual(read().at(-1), { time_ms: 1250, type: 'survey_attempt', version: 1, seek: 'wood',
    start: [1.75, 69, -2], end: [2.5, 69, -2], selected: 0, elapsed_ms: 412,
    outcome: 'reachable_resource', choices: [
      { point: [3, 69, -2], score: 6, visited: false, exact: false, recall: false },
      { point: [2, 68, -3], score: 2, visited: true, exact: true, recall: false }
    ] })
  recorder.movement({ type: 'navigation_auto_jump', phase: 'landed', position: pos,
    target: { x: 1.5, y: 69, z: -2.5 }, ticks: 8 })
  assert.deepEqual(read().at(-1), { time_ms: 1250, type: 'navigation_auto_jump', phase: 'landed',
    point: [1.75, 69, -2], target: [1.5, 69, -2.5], ticks: 8 })
  recorder.movement({ type: 'survival_cave_iron_seen', position: pos,
    target: { x: 21, y: 71, z: -2 }, reachable: false })
  recorder.movement({ type: 'survival_resource_spotted', seek: 'iron_ore', position: pos,
    target: { x: 4, y: 69, z: -2 } })
  assert.deepEqual(read().slice(-2), [
    { time_ms: 1250, type: 'survival_cave_iron_seen', seek: 'iron_ore',
      point: [1.75, 69, -2], target: [21, 71, -2], reachable: false },
    { time_ms: 1250, type: 'survival_resource_spotted', seek: 'iron_ore',
      point: [1.75, 69, -2], target: [4, 69, -2], reachable: true }
  ])
  recorder.movement({ type: 'survival_cave_inspected', position: pos, target: null,
    new_cells: 0, route_new_cells: 0, moving_samples: 7, old_tread_cells: 4,
    backtrack_steps: 1, failed_edges: 0, can_continue: false, stop_reason: 'no_safe_frontier' })
  assert.deepEqual(read().at(-1), { time_ms: 1250, type: 'survival_cave_inspected', point: [1.75,69,-2], target: null,
    new_cells: 0, route_new_cells: 0, moving_samples: 7, old_tread_cells: 4,
    backtrack_steps: 1, failed_edges: 0, can_continue: false, stop_reason: 'no_safe_frontier' })
  recorder.movement({ type: 'survival_cave_junction_transfer', from: pos,
    to: { x: 2, y: 69, z: -2 }, position: { x: 2, y: 69, z: -2 }, steps: 1, elapsed_ms: 231, reached: true })
  assert.deepEqual(read().at(-1), { time_ms: 1250, type: 'survival_cave_junction_transfer',
    from: [1.75,69,-2], to: [2,69,-2], point: [2,69,-2], steps: 1, elapsed_ms: 231, reached: true })
  recorder.shaftDig({ target: { x: 4, y: 69, z: -2 }, block: 'stone',
    tool: 'minecraft:stone_pickaxe', breakTicks: 12, elapsedMs: 704.8 })
  assert.deepEqual(read().at(-1), { time_ms: 1250, type: 'survival_shaft_dig', target: [4, 69, -2],
    block: 'stone', tool: 'minecraft:stone_pickaxe', break_ticks: 12, dig_ms: 705 })
})
