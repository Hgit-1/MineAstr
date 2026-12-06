'use strict'

const assert = require('node:assert/strict')
const test = require('node:test')
const { taskProtectedRegions, insideTaskRegion, hasTaskProtection } = require('../task-protection')

const dimension = 'minecraft:overworld'

test('task regions are dimension-specific, inclusive, and accept reversed corners', () => {
  const zones = taskProtectedRegions([[dimension, 4, 70, 2, -2, 62, -1]])
  assert.equal(insideTaskRegion(zones, { x: -1.8, y: 70.9, z: 2 }, dimension), true)
  assert.equal(insideTaskRegion(zones, { x: -2.1, y: 70, z: 2 }, dimension), false)
  assert.equal(insideTaskRegion(zones, { x: 0, y: 71, z: 2 }, dimension), false)
  assert.equal(insideTaskRegion(zones, { x: 0, y: 70, z: 2 }, 'minecraft:the_nether'), false)
  for (const state of ['waiting_for_connection', 'running', 'suspended']) {
    assert.equal(hasTaskProtection({ state }, zones), true)
  }
  for (const state of ['completed', 'failed', 'canceled']) {
    assert.equal(hasTaskProtection({ state }, zones), false)
  }
})

test('malformed task regions fail closed rather than disabling protection', () => {
  assert.throws(() => taskProtectedRegions(null), /临时禁区/)
  assert.throws(() => taskProtectedRegions([[dimension, 0, 1, 2, '3', 4, 5]]), /整数/)
  assert.throws(() => taskProtectedRegions([['overworld', 0, 1, 2, 3, 4, 5]]), /维度/)
  assert.throws(() => taskProtectedRegions(Array(9).fill([dimension, 0, 1, 2, 3, 4, 5])), /最多八个/)
})
