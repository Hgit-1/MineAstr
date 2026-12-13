'use strict'

// Integration test for the opt-in learned re-ranker inside explore().
//
// The contract: the scorer may re-order only cells the rule already approved,
// and every refusal path (disabled, missing model, bad output) must leave the
// rule's ordering and the eventual walk goal untouched.

const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const test = require('node:test')
const { Vec3 } = require('vec3')

const { PolicyScorer, buildCandidates, buildState } = require('../policy-scorer')
const { executeSurvivalAction } = require('../survival-actions')

const MODEL = path.join(__dirname, '..', 'models', 'policy-scorer.json')
const hasModel = fs.existsSync(MODEL)

function makeBot(start = new Vec3(0.5, 64, 0.5)) {
  const bot = {
    entity: { position: start, onGround: true, height: 1.62, yaw: 0 },
    health: 20,
    food: 20,
    game: { dimension: 'minecraft:overworld' },
    entities: {},
    inventory: { items: () => [] },
    world: { raycast: () => null },
    // Flat ground at y=63 with open air above: the same fixture the existing
    // explore tests use, so the rule can always find a supported cell.
    blockAt: position => (position.y <= 63
      ? { name: 'stone', position, boundingBox: 'block' }
      : { name: 'air', position, boundingBox: 'empty' }),
    lookAt: async () => {},
    setControlState: () => {},
    clearControlStates: () => {}
  }
  return bot
}

function options(bot, overrides = {}) {
  const visited = []
  return {
    assertActive: () => {},
    assertAllowed: () => {},
    isForbidden: () => false,
    protectedAt: () => false,
    canBreak: () => true,
    dimension: () => 'minecraft:overworld',
    delay: async () => {},
    emit: () => {},
    minimumHealth: 10,
    // The navigator moves the bot, exactly like the real one lands it on the
    // destination block. Returning without moving would make explore() think the
    // walk failed and try every other candidate.
    navigate: async target => { visited.push(target.clone()); bot.entity.position = target.clone() },
    digSoil: async () => {},
    ...overrides
  }
}

// A scorer stub records what it was asked to rank and returns a fixed order.
function recordingScorer(order) {
  const seen = []
  return {
    enabled: true,
    seen,
    score(state, candidates) {
      seen.push({ state, candidates })
      return { order, scores: order.map(index => -index), ranked: candidates, fallback: null, detail: null }
    }
  }
}

test('explore walks to the rule goal when the scorer is absent', async () => {
  const bot = makeBot()
  const opts = options(bot)
  const result = await executeSurvivalAction(bot, 'survey_terrain', {}, opts)
  assert.equal(result.operation, 'survey_terrain')
  assert.ok(result.position instanceof Vec3)
})

test('a disabled scorer never takes part in the decision', async () => {
  const bot = makeBot()
  const scorer = new PolicyScorer({ enabled: false })
  const opts = options(bot, { policyScorer: scorer })
  const result = await executeSurvivalAction(bot, 'survey_terrain', {}, opts)
  assert.ok(result.position instanceof Vec3)
  assert.equal(scorer.stats.scored, 0)
})

test('an enabled scorer with no model file falls back and still walks', async () => {
  const bot = makeBot()
  const scorer = new PolicyScorer({ enabled: true, modelPath: path.join(__dirname, 'no-such-model.json') })
  const events = []
  const opts = options(bot, { policyScorer: scorer, emit: event => events.push(event) })
  const result = await executeSurvivalAction(bot, 'survey_terrain', {}, opts)
  assert.ok(result.position instanceof Vec3)
  const fallbacks = events.filter(event => event.type === 'survival_policy_scorer_fallback')
  // Either the explore candidate list was too small to bother, or it reported a
  // fallback; both are legal. What is illegal is a ranked event with no model.
  assert.equal(events.filter(event => event.type === 'survival_policy_scorer_ranked').length, 0)
  if (fallbacks.length) assert.equal(fallbacks[0].reason, 'model_unavailable')
})

test('a scorer whose order is not a permutation is rejected', async () => {
  const bot = makeBot()
  const bad = recordingScorer([0, 0, 1, 2, 3, 4, 5, 6])
  const events = []
  const opts = options(bot, { policyScorer: bad, emit: event => events.push(event) })
  const result = await executeSurvivalAction(bot, 'survey_terrain', {}, opts)
  assert.ok(result.position instanceof Vec3)
  // A duplicate cell would drop a legitimate candidate, so the rule order stands.
  assert.equal(events.filter(event => event.type === 'survival_policy_scorer_ranked').length, 0)
})

test('a thrown scorer error is swallowed and the rule order survives', async () => {
  const bot = makeBot()
  const throwing = { enabled: true, score() { throw new Error('boom') } }
  const events = []
  const opts = options(bot, { policyScorer: throwing, emit: event => events.push(event) })
  const result = await executeSurvivalAction(bot, 'survey_terrain', {}, opts)
  assert.ok(result.position instanceof Vec3)
  const fallback = events.find(event => event.type === 'survival_policy_scorer_fallback')
  assert.ok(fallback)
  assert.equal(fallback.reason, 'scorer_error')
})

test('the scout can be ranked and the emitted order is a permutation', { skip: !hasModel }, async () => {
  const bot = makeBot()
  const scorer = new PolicyScorer({ enabled: true, modelPath: MODEL })
  const events = []
  const opts = options(bot, { policyScorer: scorer, emit: event => events.push(event) })
  const result = await executeSurvivalAction(bot, 'survey_terrain', {}, opts)
  assert.ok(result.position instanceof Vec3)
  const ranked = events.find(event => event.type === 'survival_policy_scorer_ranked')
  if (!ranked) return   // fewer than two rule candidates: nothing to rank, also fine
  assert.deepEqual([...ranked.order].sort((a, b) => a - b), ranked.order.map((_, index) => index))
  assert.equal(ranked.scores.length, ranked.order.length)
})

test('a real model scores the frozen candidate layout without touching safety', { skip: !hasModel }, () => {
  const scorer = new PolicyScorer({ enabled: true, modelPath: MODEL })
  const spec = scorer.model.feature_spec
  const state = buildState({
    health: 9,
    food: 6,
    position: { x: 3.5, y: 44, z: -12.5 },
    inventory: { 'minecraft:stone_pickaxe': 1, 'minecraft:cobblestone': 11 },
    recentOps: ['mine_descent', 'stair_exit'],
    target: { x: 20, y: 45, z: -12 }
  })
  const candidates = buildCandidates({ x: 3.5, y: 44, z: -12.5 })
  assert.equal(state.length, spec.state_dim)
  assert.equal(candidates.length, spec.direction_dim)
  const first = scorer.score(state, candidates)
  const second = scorer.score(state, candidates)
  assert.equal(first.fallback, null)
  assert.deepEqual(first.order, second.order)
  // Low health must not change the scorer's *ordering contract* -- the safety
  // floor is the rule's job, and the scorer still only permutes candidates.
  assert.deepEqual([...first.order].sort((a, b) => a - b), candidates.map((_, index) => index))
})

// The ensemble path has to be a drop-in for the single-model path: same events,
// same permutation guarantee, plus the seed metadata needed to audit a ranking.
const SEEDS = path.join(__dirname, '..', 'models', 'seeds')
const hasSeeds = fs.existsSync(SEEDS)

test('the shipped ensemble re-ranks explore() and names its voters', { skip: !hasSeeds }, async () => {
  const bot = makeBot()
  const scorer = new PolicyScorer({ enabled: true, modelPath: SEEDS })
  const events = []
  const opts = options(bot, { policyScorer: scorer, emit: event => events.push(event) })
  const result = await executeSurvivalAction(bot, 'survey_terrain', {}, opts)
  assert.ok(result.position instanceof Vec3)
  const ranked = events.find(event => event.type === 'survival_policy_scorer_ranked')
  if (!ranked) return   // fewer than two rule candidates: nothing to rank, also fine
  assert.deepEqual([...ranked.order].sort((a, b) => a - b), ranked.order.map((_, index) => index))
  assert.ok(ranked.ensemble, 'ranked event must carry ensemble metadata')
  assert.equal(ranked.ensemble.method, 'average_rank')
  assert.ok(ranked.ensemble.used >= 2, `used ${ranked.ensemble.used} seeds`)
  assert.deepEqual(ranked.ensemble.dropped, [])
})

test('an ensemble whose seeds all fail is a silent no-op for the rules', async () => {
  const dir = fs.mkdtempSync(path.join(require('node:os').tmpdir(), 'mineastr-empty-'))
  const bot = makeBot()
  const scorer = new PolicyScorer({ enabled: true, modelPath: dir })
  const events = []
  const opts = options(bot, { policyScorer: scorer, emit: event => events.push(event) })
  const result = await executeSurvivalAction(bot, 'survey_terrain', {}, opts)
  assert.ok(result.position instanceof Vec3)
  assert.equal(events.filter(event => event.type === 'survival_policy_scorer_ranked').length, 0)
  const fallback = events.find(event => event.type === 'survival_policy_scorer_fallback')
  if (fallback) assert.equal(fallback.reason, 'model_unavailable')
})
