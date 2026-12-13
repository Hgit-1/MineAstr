'use strict'

// Round 97 refused a shaft at y=63 and the log could not say why:
//
//   下行起点不合格（no_safe_start）y=63；no_safe_start
//
// The descent had already produced the real clause (`floor:spruce_leaves`), but
// `taskStatus` rebuilds `terrain_result` from a fixed whitelist and `start_refused`
// was not on it. The clause existed at the source and was dropped on the way to
// the scheduler, so the one fact that would have explained the refusal never
// reached the log.
//
// This test reads the same source the runtime ships (the zip is byte-identical
// to `src/agent`, verified by `runtime_identity`), so it fails if the field is
// dropped again.

const test = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')

const source = fs.readFileSync(path.join(__dirname, '..', 'index.js'), 'utf8')
const terrainBlock = source.slice(source.indexOf('result.terrain_result = { operation: receipt.operation'),
  source.indexOf('if (!includeData) delete result.data'))

test('a refused descent start carries its clause to the scheduler', () => {
  assert.match(terrainBlock, /start_refused/,
    'terrain_result must forward start_refused, or the refusal names nothing')
  assert.match(terrainBlock, /receipt\.start_refused/, 'the field comes from the action receipt')
})

test('a descent reports how deep it actually got', () => {
  assert.match(terrainBlock, /receipt\.depth/,
    'depth is what distinguishes "refused to start" from "cut 12 treads"')
})

test('a shallow stair can advertise exactly one bounded stone recheck to the planner', () => {
  assert.match(terrainBlock, /stone_recheckable: receipt\.stone_recheckable === true/)
})

test('a descent that never left its dry anchor can request relocation without a stair exit', () => {
  assert.match(terrainBlock, /\['mine_descent', 'soil_staircase'\]\.includes\(receipt\.operation\) && receipt\.return_required === false/)
})

test('the existing stop-reason contract is unchanged', () => {
  assert.match(terrainBlock, /receipt\.stop_reason/)
  assert.match(terrainBlock, /can_continue: receipt\.can_continue === true/)
  assert.match(terrainBlock, /cut_refused/)
})
