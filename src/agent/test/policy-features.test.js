'use strict'

// These tests keep the JS feature builder in lockstep with ml/feature_spec.py.
// If either side drifts, the exported model silently scores garbage, so the
// widths and the candidate order are asserted against the shipped spec file.

const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const test = require('node:test')

const {
  ACTION_VOCAB, DEFAULT_MODEL_PATH, POLICY_SPEC_PATH, VIDEO_PHASES,
  buildCandidates, buildState
} = require('../policy-scorer')

const SPEC_PATH = path.join(__dirname, '..', 'models', 'feature-spec.json')
const hasSpec = fs.existsSync(SPEC_PATH)
const spec = hasSpec ? JSON.parse(fs.readFileSync(SPEC_PATH, 'utf8')) : null

function facts(overrides = {}) {
  return {
    health: 20,
    food: 20,
    position: { x: 1.5, y: 70, z: -3.5 },
    startY: 80,
    inventory: {},
    speeds: [0, 0, 0],
    stallRatio: 1,
    cells: 1,
    elapsedSeconds: 0,
    target: null,
    recentOps: [],
    blockedRatio: 0,
    ...overrides
  }
}

test('the state vector matches the frozen feature_spec width', { skip: !hasSpec }, () => {
  const state = buildState(facts())
  assert.equal(state.length, spec.state_dim)
  assert.equal(state.length, spec.state_features.length + 2 * spec.action_vocab.length)
  assert.deepEqual(spec.action_vocab, ACTION_VOCAB)
})

test('every state value is finite and inside its declared range', { skip: !hasSpec }, () => {
  const state = buildState(facts({
    health: 3.5, food: 7, inventory: { 'minecraft:oak_log': 40, 'minecraft:cobblestone': 99 },
    speeds: [9, 9, 0], elapsedSeconds: 5000, blockedRatio: 4
  }))
  for (const [index, value] of state.entries()) {
    assert.equal(Number.isFinite(value), true, `feature ${spec.state_features[index]?.name || index}`)
    if (index < spec.state_features.length) assert.ok(Math.abs(value) <= 1.000001, `feature ${index} = ${value}`)
  }
})

test('health tiers follow survival-policy.js thresholds', { skip: !hasSpec }, () => {
  const tierIndex = spec.state_features.findIndex(feature => feature.name === 'health_tier')
  const sample = health => buildState(facts({ health }))[tierIndex]
  assert.equal(sample(20), 1)
  assert.equal(sample(16), 1)
  assert.equal(sample(15.9), 0.75)
  assert.equal(sample(12), 0.75)
  assert.equal(sample(11.9), 0.5)
  assert.equal(sample(8), 0.5)
  assert.equal(sample(7.9), 0.25)
  assert.equal(sample(5.9), 0)
  // Unreadable health must not look like full health.
  assert.equal(sample(undefined), 1)
})

test('inventory suffixes are aggregated per pickaxe family', { skip: !hasSpec }, () => {
  const modded = buildState(facts({
    inventory: { 'minecraft:spruce_log': 2, 'minecraft:acacia_log': 1, 'minecraft:stone_pickaxe': 1 }
  }))
  const logIndex = spec.state_features.findIndex(feature => feature.name === 'obs_log')
  const stonePickIndex = spec.state_features.findIndex(feature => feature.name === 'obs_stone_pickaxe')
  assert.equal(modded[logIndex], 3 / 8)
  assert.equal(modded[stonePickIndex], 1)
})

test('recent ops populate counts and a last-op one-hot', { skip: !hasSpec }, () => {
  const state = buildState(facts({ recentOps: ['survey_terrain', 'craft', 'craft', 'craft'] }))
  const base = spec.state_features.length
  const craftIndex = spec.action_vocab.indexOf('craft')
  assert.equal(state[base + craftIndex], 3 / 6)
  const onehotBase = base + spec.action_vocab.length
  assert.equal(state[onehotBase + craftIndex], 1)
  assert.equal(state.filter((value, index) => index >= onehotBase && value === 1).length, 1)
})

test('buildState is deterministic for identical facts', { skip: !hasSpec }, () => {
  const input = facts({ recentOps: ['dig_block'], target: { x: 4, y: 68, z: 4 } })
  assert.deepEqual(buildState(input), buildState(input))
})

test('candidate rows match the frozen order and width', { skip: !hasSpec }, () => {
  const rows = buildCandidates({ x: 0.5, y: 64, z: 0.5 })
  assert.equal(rows.length, spec.direction_dim)
  assert.deepEqual(rows.map(row => row.id), spec.directions)
  for (const row of rows) assert.equal(row.features.length, spec.candidate_dim)
  // N is -z and E is +x in Minecraft's coordinate system.
  assert.equal(rows[0].id, 'N')
  assert.equal(rows[0].features[1], -1)
  assert.equal(rows[2].id, 'E')
  assert.equal(rows[2].features[0], 1)
  assert.equal(rows[8].id, 'STAY')
  assert.deepEqual(rows[8].features.slice(0, 4), [0, 0, 0, 0])
})

test('candidate weights respond to the announced target', { skip: !hasSpec }, () => {
  const rows = buildCandidates({ x: 0.5, y: 64, z: 0.5 }, { target: { x: 30, y: 64, z: 0.5 } })
  const alignIndex = spec.candidate_features.findIndex(feature => feature.name === 'target_align')
  const east = rows.find(row => row.id === 'E').features[alignIndex]
  const west = rows.find(row => row.id === 'W').features[alignIndex]
  assert.equal(east, 1)
  assert.equal(west, -1)
})

test('visited cells and known heights are reported honestly', { skip: !hasSpec }, () => {
  const rows = buildCandidates({ x: 0.5, y: 64, z: 0.5 }, {
    heights: { '0,0': 62 },
    visited: { '0,62,0': 3 }
  })
  const stay = rows.find(row => row.id === 'STAY')
  assert.equal(stay.features[4], 1)          // visited
  assert.equal(stay.features[5], 3 / 8)      // visit count
  assert.equal(stay.features[7], 1)          // height known
  assert.equal(stay.features[2], (62 - 64) / 4)
  const north = rows.find(row => row.id === 'N')
  assert.equal(north.features[7], 0)         // height unknown
})

test('video phase table only names the three analysed recordings', () => {
  assert.deepEqual(Object.keys(VIDEO_PHASES).sort(), ['video1', 'video2', 'video3'])
  for (const phase of Object.values(VIDEO_PHASES)) {
    for (const span of [phase.descend, phase.cave, phase.smelt].filter(Boolean)) {
      assert.equal(span.length, 2)
      assert.ok(span[0] < span[1])
    }
  }
})
