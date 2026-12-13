'use strict'

const test = require('node:test')
const assert = require('node:assert/strict')
const {
  DEFAULT_STRUCTURE_VETO_THRESHOLD, structureVeto, structureVetoAt, vetoThreshold
} = require('../structure-veto')

function at(confidence, extra = {}) {
  return () => ({ structure_confidence: confidence, ...extra })
}

test('one threshold governs every caller and defaults to the documented 80', () => {
  assert.equal(DEFAULT_STRUCTURE_VETO_THRESHOLD, 80)
  assert.equal(vetoThreshold({}), 80)
  assert.equal(vetoThreshold({ structureVetoThreshold: 60 }), 60)
})

test('the configured threshold is clamped to the useful band', () => {
  // Below 50 an ordinary cave would be vetoed again (the exact bug the
  // diagnostic found); above 100 nothing is vetoed and real buildings lose
  // their protection.
  assert.equal(vetoThreshold({ structureVetoThreshold: 10 }), 50)
  assert.equal(vetoThreshold({ structureVetoThreshold: 0 }), 50)
  assert.equal(vetoThreshold({ structureVetoThreshold: 140 }), 100)
  assert.equal(vetoThreshold({ structureVetoThreshold: 'abc' }), 80)
})

test('the veto is inclusive at the threshold and exclusive below it', () => {
  for (const threshold of [50, 65, 80, 95, 100]) {
    const options = { awarenessAt: at(threshold - 1), structureVetoThreshold: threshold }
    assert.equal(structureVetoAt({ x: 0, y: 0, z: 0 }, options), null,
      `score ${threshold - 1} must pass a ${threshold} veto`)
    const hit = structureVetoAt({ x: 0, y: 0, z: 0 },
      { awarenessAt: at(threshold), structureVetoThreshold: threshold })
    assert.equal(hit?.clause, 'structure', `score ${threshold} must be vetoed`)
    assert.equal(hit.threshold, threshold)
  }
})

test('a protected block is vetoed regardless of its score', () => {
  const options = { awarenessAt: at(0, { protected: true }), structureVetoThreshold: 80 }
  const hit = structureVetoAt({ x: 1, y: 2, z: 3 }, options)
  assert.equal(hit?.clause, 'protected')
  assert.equal(structureVeto({ x: 1, y: 2, z: 3 }, options), true)
})

test('an unseen cell or a missing server view never vetoes', () => {
  // Offline and reconnecting sessions have no awareness; refusing every cut
  // there would deadlock the descent (the failure mode this whole change is
  // about). Only an actual server judgement may refuse.
  assert.equal(structureVeto({ x: 0, y: 0, z: 0 }, {}), false)
  assert.equal(structureVeto({ x: 0, y: 0, z: 0 }, { awarenessAt: () => null }), false)
  assert.equal(structureVeto(null, { awarenessAt: at(100) }), false)
  assert.equal(structureVeto({ x: 0, y: 0, z: 0 }, { awarenessAt: () => ({}) }), false)
})

test('natural rock at any plausible score stays cuttable under the default', () => {
  // The server now scores natural rock far below the veto, and the client must
  // agree: nothing the diagnostic observed (45-60 for buried rock) may veto.
  for (const score of [0, 20, 40, 45, 55, 60, 70, 79]) {
    assert.equal(structureVeto({ x: 0, y: 0, z: 0 }, { awarenessAt: at(score) }), false,
      `a natural-rock score of ${score} must not freeze the shaft`)
  }
})

test('the threshold is readable from the environment for field tuning', () => {
  const previous = process.env.MINEASTR_STRUCTURE_VETO
  try {
    process.env.MINEASTR_STRUCTURE_VETO = '90'
    assert.equal(vetoThreshold(), 90)
    delete process.env.MINEASTR_STRUCTURE_VETO
    assert.equal(vetoThreshold(), DEFAULT_STRUCTURE_VETO_THRESHOLD)
  } finally {
    if (previous === undefined) delete process.env.MINEASTR_STRUCTURE_VETO
    else process.env.MINEASTR_STRUCTURE_VETO = previous
  }
})
