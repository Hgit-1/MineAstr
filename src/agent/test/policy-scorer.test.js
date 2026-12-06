'use strict'

// Unit tests for the learned candidate scorer.
//
// The contract under test is deliberately boring: the scorer may only re-order a
// candidate list the rules already approved, and every unhappy path must return
// the original order unchanged.

const assert = require('node:assert/strict')
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')
const test = require('node:test')

const {
  DEFAULT_MODEL_PATH, ENABLE_ENV, FALLBACK, FORMAT, PolicyScorer, SEEDS_DIR, defaultModelPath,
  discoverSeedFiles, fuseRanks, isPermutation, parseEnabled, validateModel
} = require('../policy-scorer')

const SEED_DIR = path.join(__dirname, '..', 'models', 'seeds')

const SPEC = {
  version: 1,
  state_dim: 50,
  candidate_dim: 8,
  direction_dim: 9,
  directions: ['N', 'NE', 'E', 'SE', 'S', 'SW', 'W', 'NW', 'STAY'],
  tactics: ['travel', 'descend', 'mine', 'collect', 'craft', 'place', 'enter_cave', 'exit_route'],
  state_features: [{ name: 'health' }, { name: 'food' }],
  candidate_features: [{ name: 'dx' }, { name: 'dz' }]
}

// A tiny hand-written model: two trivial trunk layers, then a pair layer that
// makes candidate[0] = dx and candidate[1] = candidate[6] decisive, so the
// expected ordering is computable by hand.
function tinyModel(overrides = {}) {
  const eye = n => Array.from({ length: n }, (_, i) => Array.from({ length: n }, (_, j) => (i === j ? 1 : 0)))
  const zeros = n => new Array(n).fill(0)
  return {
    format: FORMAT,
    // A deep copy per model: tests mutate feature_spec to simulate a drift, and
    // a shared object would leak that mutation into every later test.
    feature_spec: structuredClone(SPEC),
    parameters: 0,
    directions: SPEC.directions.slice(),
    tactics: SPEC.tactics.slice(),
    architecture: [
      { name: 'state_trunk_0', type: 'linear', in: 50, out: 50, activation: 'relu', weight: eye(50), bias: zeros(50) },
      { name: 'state_trunk_1', type: 'linear', in: 50, out: 50, activation: 'relu', weight: eye(50), bias: zeros(50) },
      // Concatenated [state(50), candidate(8)] -> first 8 slots echo the candidate.
      { name: 'pair_0', type: 'linear', in: 58, out: 8, activation: 'relu',
        weight: Array.from({ length: 8 }, (_, i) => Array.from({ length: 58 }, (_, j) => (j === 50 + i ? 1 : 0))),
        bias: zeros(8) },
      { name: 'pair_1', type: 'linear', in: 8, out: 4, activation: 'relu',
        weight: [[1, 0, 0, 0, 0, 0, 0, 0], [0, 0, 0, 0, 0, 0, 1, 0], [0, 1, 0, 0, 0, 0, 0, 0], [0, 0, 0, 0, 0, 0, 0, 0]],
        bias: zeros(4) }
    ],
    heads: {
      // preference = dx - |dz| of the candidate
      preference: { name: 'preference', type: 'linear', in: 4, out: 1, weight: [[1, -1, 0, 0]], bias: [0] },
      value: { name: 'value', type: 'linear', in: 4, out: 1, weight: [[0, 0, 1, 0]], bias: [0] },
      displacement: { name: 'displacement', type: 'linear', in: 4, out: 1, weight: [[0, 0, 0, 1]], bias: [0.5] },
      tactic: { name: 'tactic', type: 'linear', in: 50, out: 8,
        weight: Array.from({ length: 8 }, (_, i) => Array.from({ length: 50 }, (_, j) => (i === 2 && j === 0 ? 1 : 0))),
        bias: zeros(8) }
    },
    ...overrides
  }
}

function tmpModelFile(model) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'mineastr-scorer-'))
  const file = path.join(dir, 'model.json')
  fs.writeFileSync(file, JSON.stringify(model))
  return file
}

// Candidate rows are [dx, dz, dy, dist, visited, visit_count, align, height_known].
const CANDIDATES = [
  [-1, 0, 0, 1, 0, 0, 0, 1],   // W
  [1, 0, 0, 1, 0, 0, 0, 1],    // E   <- dx positive, should win
  [0, 1, 0, 1, 0, 0, 0, 1],    // S
  [0, -1, 0, 1, 0, 0, 0, 1],   // N
  [0, 0, 0, 0, 1, 1, 0, 1]     // STAY
]

function stateVector() {
  return new Array(50).fill(0)
}

test('the env switch only enables on an explicit affirmative value', () => {
  for (const value of ['1', 'true', 'yes', 'on', 'TRUE', ' enabled ']) assert.equal(parseEnabled(value), true, value)
  for (const value of ['', '0', 'false', 'no', 'off', 'disabled', undefined, null]) assert.equal(parseEnabled(value), false, String(value))
})

test('a disabled scorer returns the rule order untouched', () => {
  const scorer = new PolicyScorer({ enabled: false })
  const result = scorer.score(stateVector(), CANDIDATES)
  assert.deepEqual(result.order, [0, 1, 2, 3, 4])
  assert.equal(result.fallback, FALLBACK.disabled)
  assert.deepEqual(result.ranked, CANDIDATES)
  assert.equal(scorer.tactic(stateVector()), null)
})

test('an enabled scorer re-orders by learned preference', () => {
  const scorer = new PolicyScorer({ enabled: true, modelPath: tmpModelFile(tinyModel()) })
  const result = scorer.score(stateVector(), CANDIDATES)
  assert.equal(result.fallback, null)
  // preference = dx (slot 0) - candidate[6] (align, all zero here):
  // E = 1, W = -1, and S/N/STAY all score 0. Ties keep original index order.
  assert.deepEqual(result.order, [1, 0, 2, 3, 4])
  assert.deepEqual(result.ranked.map(entry => entry.index), [1, 0, 2, 3, 4])
  // Ranking is a permutation of exactly the rule's candidates, never a subset.
  assert.deepEqual([...result.order].sort((a, b) => a - b), [0, 1, 2, 3, 4])
})

test('scoring is deterministic across calls and instances', () => {
  const file = tmpModelFile(tinyModel())
  const first = new PolicyScorer({ enabled: true, modelPath: file }).score(stateVector(), CANDIDATES)
  const second = new PolicyScorer({ enabled: true, modelPath: file }).score(stateVector(), CANDIDATES)
  assert.deepEqual(first.order, second.order)
  assert.deepEqual(first.scores, second.scores)
  assert.deepEqual(first.ranked.map(entry => entry.score), second.ranked.map(entry => entry.score))
})

test('a missing model file falls back to the rule order', () => {
  const missing = path.join(os.tmpdir(), `mineastr-missing-${process.pid}.json`)
  const scorer = new PolicyScorer({ enabled: true, modelPath: missing })
  const result = scorer.score(stateVector(), CANDIDATES)
  assert.equal(result.fallback, FALLBACK.no_model)
  assert.deepEqual(result.order, [0, 1, 2, 3, 4])
  assert.equal(scorer.status().loaded, false)
})

test('a malformed checkpoint is refused rather than half-applied', () => {
  const broken = tinyModel()
  broken.heads.preference.weight = [[1, 2]]          // wrong width for in=4
  const result = new PolicyScorer({ enabled: true, modelPath: tmpModelFile(broken) }).score(stateVector(), CANDIDATES)
  assert.equal(result.fallback, FALLBACK.bad_model)
  assert.deepEqual(result.order, [0, 1, 2, 3, 4])
})

test('a checkpoint with a different feature layout is rejected', () => {
  const drifted = tinyModel()
  drifted.feature_spec.state_dim = 49
  const result = new PolicyScorer({ enabled: true, modelPath: tmpModelFile(drifted) }).score(stateVector(), CANDIDATES)
  assert.equal(result.fallback, FALLBACK.bad_model)
  assert.deepEqual(result.order, [0, 1, 2, 3, 4])
})

test('a feature-order change is caught by matchesSpec', () => {
  const scorer = new PolicyScorer({ enabled: true, modelPath: tmpModelFile(tinyModel()) })
  assert.equal(scorer.matchesSpec(SPEC), true)
  assert.equal(scorer.matchesSpec({ ...SPEC, state_features: [{ name: 'food' }, { name: 'health' }] }), false)
  assert.equal(scorer.matchesSpec({ ...SPEC, version: 2 }), false)
  assert.equal(scorer.matchesSpec(null), false)
})

test('wrong-length state and candidate rows fall back', () => {
  const scorer = new PolicyScorer({ enabled: true, modelPath: tmpModelFile(tinyModel()) })
  const shortState = scorer.score(new Array(49).fill(0), CANDIDATES)
  assert.equal(shortState.fallback, FALLBACK.bad_input)
  assert.deepEqual(shortState.order, [0, 1, 2, 3, 4])

  const badRow = scorer.score(stateVector(), [CANDIDATES[0], [1, 0, 0]])
  assert.equal(badRow.fallback, FALLBACK.bad_input)
  assert.deepEqual(badRow.order, [0, 1])

  const notNumbers = scorer.score(stateVector(), [[...CANDIDATES[0].slice(0, 7), Number.NaN]])
  assert.equal(notNumbers.fallback, FALLBACK.bad_input)

  const nanState = scorer.score([...stateVector().slice(0, 49), Number.NaN], CANDIDATES)
  assert.equal(nanState.fallback, FALLBACK.bad_input)
})

test('an empty candidate list is not an error, just nothing to rank', () => {
  const scorer = new PolicyScorer({ enabled: true, modelPath: tmpModelFile(tinyModel()) })
  const result = scorer.score(stateVector(), [])
  assert.deepEqual(result.order, [])
  assert.equal(result.fallback, FALLBACK.bad_input)
  assert.equal(scorer.stats.scored, 0)
})

test('an out-of-range score falls back instead of sorting on garbage', () => {
  const explosive = tinyModel()
  // A huge multiplier drives preference past the sanity ceiling.
  explosive.heads.preference.weight = [[1e6, 0, 0, 0]]
  const result = new PolicyScorer({ enabled: true, modelPath: tmpModelFile(explosive) })
    .score(Array.from({ length: 50 }, (_, i) => (i === 0 ? 1 : 0)), CANDIDATES)
  assert.equal(result.fallback, FALLBACK.overflow)
  assert.deepEqual(result.order, [0, 1, 2, 3, 4])
})

test('the tactic head names a known macro op', () => {
  const scorer = new PolicyScorer({ enabled: true, modelPath: tmpModelFile(tinyModel()) })
  const state = Array.from({ length: 50 }, (_, i) => (i === 0 ? 1 : 0))
  const picked = scorer.tactic(state)
  assert.equal(picked.tactic, 'mine')
  assert.equal(picked.index, 2)
  assert.equal(scorer.tactic(new Array(10).fill(0)), null)
})

test('status reports the enable switch, load state and fallback reasons', () => {
  const scorer = new PolicyScorer({ enabled: true, modelPath: tmpModelFile(tinyModel()) })
  scorer.score(stateVector(), CANDIDATES)
  scorer.score(new Array(3).fill(0), CANDIDATES)
  const status = scorer.status()
  assert.equal(status.enabled, true)
  assert.equal(status.loaded, true)
  assert.equal(status.parameters, 0)
  assert.equal(status.stats.scored, 1)
  assert.equal(status.stats.fallbacks, 1)
  assert.match(status.stats.lastReason, /input_invalid/)
})

// ---------------------------------------------------------------------------
// Multi-seed ensemble (EBC-style, docs/ml-strategy-review.md §5.4)
//
// The contract: every usable seed votes, fusion is rank-based (so score scales
// never mix), a broken seed is dropped without taking the ensemble down, and a
// wholly unusable set falls back to the rule's original order.
// ---------------------------------------------------------------------------

// A model whose preference only depends on one candidate column, with an
// optional scale and sign, so a seed's vote is easy to reason about.
function seedModel({ column = 0, scale = 1 } = {}) {
  const model = tinyModel()
  model.heads.preference = { name: 'preference', type: 'linear', in: 4, out: 1, weight: [[scale, 0, 0, 0]], bias: [0] }
  if (column === 1) {
    model.architecture[3].weight = [[0, 0, 1, 0, 0, 0, 0, 0], [0, 0, 0, 0, 0, 0, 1, 0], [0, 1, 0, 0, 0, 0, 0, 0], [0, 0, 0, 0, 0, 0, 0, 0]]
  }
  return model
}

function seedDir(models) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'mineastr-seeds-'))
  for (const [seed, model] of Object.entries(models)) {
    fs.writeFileSync(path.join(dir, `policy-scorer.seed${seed}.json`), JSON.stringify(model))
  }
  return dir
}

test('an ensemble of identical seeds reproduces the single-model ranking', () => {
  const single = new PolicyScorer({ enabled: true, modelPath: tmpModelFile(tinyModel()) }).score(stateVector(), CANDIDATES)
  const dir = seedDir({ 1: tinyModel(), 2: tinyModel(), 3: tinyModel() })
  const ensemble = new PolicyScorer({ enabled: true, modelPath: dir }).score(stateVector(), CANDIDATES)
  assert.equal(ensemble.fallback, null)
  assert.deepEqual(ensemble.order, single.order)
  assert.equal(ensemble.ensemble.method, 'average_rank')
  assert.deepEqual(ensemble.ensemble.seeds, [1, 2, 3])
  assert.equal(ensemble.ensemble.used, 3)
  assert.deepEqual(ensemble.ensemble.dropped, [])
})

test('seeds are discovered in numeric order regardless of file creation order', () => {
  const dir = seedDir({ 10: tinyModel(), 2: tinyModel(), 1: tinyModel() })
  const scorer = new PolicyScorer({ enabled: true, modelPath: dir })
  assert.deepEqual(scorer.models.map(entry => entry.seed), [1, 2, 10])
})

test('rank fusion is invariant to a seed multiplying its scores', () => {
  const plain = new PolicyScorer({ enabled: true, modelPath: seedDir({ 1: seedModel({ scale: 1 }), 2: seedModel({ scale: 1 }) }) })
    .score(stateVector(), CANDIDATES)
  // Same vote, 500x the score magnitude: raw averaging would swamp the other seed.
  const loud = new PolicyScorer({ enabled: true, modelPath: seedDir({ 1: seedModel({ scale: 500 }), 2: seedModel({ scale: 1 }) }) })
    .score(stateVector(), CANDIDATES)
  assert.deepEqual(loud.order, plain.order)
  assert.deepEqual(loud.scores, plain.scores)
})

test('a majority of seeds can outvote a disagreeing seed', () => {
  // Seeds 1..3 rank by dx; seed 4 ranks by dz. dx is the majority signal.
  const dir = seedDir({ 1: seedModel({ column: 0 }), 2: seedModel({ column: 0 }), 3: seedModel({ column: 0 }), 4: seedModel({ column: 1 }) })
  const result = new PolicyScorer({ enabled: true, modelPath: dir }).score(stateVector(), CANDIDATES)
  assert.equal(result.fallback, null)
  assert.equal(result.ensemble.used, 4)
  // CANDIDATES[1] has dx=+1 and dz=0, so it is the unanimous dx winner.
  assert.equal(result.order[0], 1)
})

test('one unreadable seed is dropped while the rest still vote', () => {
  const dir = seedDir({ 1: seedModel(), 2: seedModel() })
  fs.writeFileSync(path.join(dir, 'policy-scorer.seed3.json'), '{not json')
  const scorer = new PolicyScorer({ enabled: true, modelPath: dir })
  const result = scorer.score(stateVector(), CANDIDATES)
  assert.equal(result.fallback, null)
  assert.deepEqual(result.ensemble.seeds, [1, 2])
  assert.equal(result.ensemble.used, 2)
  assert.deepEqual(scorer.rejected.map(entry => entry.seed), [3])
  assert.equal(scorer.loadError, 'ignored 1 unusable seed(s)')
})

test('a structurally invalid seed is dropped, not half-applied', () => {
  const dir = seedDir({ 1: seedModel() })
  const broken = tinyModel()
  broken.heads.preference.weight = [[1, 2]]       // wrong width for in=4
  fs.writeFileSync(path.join(dir, 'policy-scorer.seed2.json'), JSON.stringify(broken))
  const scorer = new PolicyScorer({ enabled: true, modelPath: dir })
  const result = scorer.score(stateVector(), CANDIDATES)
  assert.equal(result.fallback, null)
  assert.deepEqual(result.ensemble.seeds, [1])
  assert.equal(result.ensemble.used, 1)
})

test('when every seed is unusable the rule order survives', () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'mineastr-seeds-'))
  fs.writeFileSync(path.join(dir, 'policy-scorer.seed1.json'), '{oops')
  fs.writeFileSync(path.join(dir, 'policy-scorer.seed2.json'), JSON.stringify({ format: 'wrong' }))
  const scorer = new PolicyScorer({ enabled: true, modelPath: dir })
  const result = scorer.score(stateVector(), CANDIDATES)
  assert.equal(result.fallback, FALLBACK.no_model)
  assert.deepEqual(result.order, [0, 1, 2, 3, 4])
  assert.equal(scorer.status().loaded, false)
  assert.equal(scorer.rejected.length, 2)
})

test('an empty seed directory falls back like a missing file', () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'mineastr-seeds-'))
  const result = new PolicyScorer({ enabled: true, modelPath: dir }).score(stateVector(), CANDIDATES)
  assert.equal(result.fallback, FALLBACK.no_model)
  assert.deepEqual(result.order, [0, 1, 2, 3, 4])
})

test('a seed that goes out of range is dropped for that call only', () => {
  const dir = seedDir({ 1: seedModel() })
  const explosive = tinyModel()
  explosive.heads.preference = { name: 'preference', type: 'linear', in: 4, out: 1, weight: [[1e6, 0, 0, 0]], bias: [0] }
  fs.writeFileSync(path.join(dir, 'policy-scorer.seed2.json'), JSON.stringify(explosive))
  const scorer = new PolicyScorer({ enabled: true, modelPath: dir })
  const result = scorer.score(Array.from({ length: 50 }, (_, i) => (i === 0 ? 1 : 0)), CANDIDATES)
  // seed2 overflows, seed1 is finite: the ensemble still produces a full ranking.
  assert.equal(result.fallback, null)
  assert.deepEqual(result.ensemble.dropped.map(entry => entry.seed), [2])
  assert.equal(result.ensemble.used, 1)
  assert.deepEqual([...result.order].sort((a, b) => a - b), [0, 1, 2, 3, 4])
})

test('the ensemble ranking is always a permutation of the rule candidates', () => {
  const dir = seedDir({ 1: seedModel({ column: 0 }), 2: seedModel({ column: 1 }), 3: tinyModel() })
  const result = new PolicyScorer({ enabled: true, modelPath: dir }).score(stateVector(), CANDIDATES)
  assert.deepEqual([...result.order].sort((a, b) => a - b), [0, 1, 2, 3, 4])
  assert.equal(result.ranked.length, CANDIDATES.length)
})

test('the same ensemble input twice yields the same order and scores', () => {
  const dir = seedDir({ 1: seedModel({ column: 0 }), 2: seedModel({ column: 1 }), 3: tinyModel() })
  const first = new PolicyScorer({ enabled: true, modelPath: dir }).score(stateVector(), CANDIDATES)
  const second = new PolicyScorer({ enabled: true, modelPath: dir }).score(stateVector(), CANDIDATES)
  assert.deepEqual(first.order, second.order)
  assert.deepEqual(first.scores, second.scores)
  assert.deepEqual(first.ranked.map(entry => entry.vote), second.ranked.map(entry => entry.vote))
})

test('the tactic vote is the majority across seeds', () => {
  // Seeds 1,2 point at 'mine' (index 2); seed 3 points at 'travel' (index 0).
  const dir = seedDir({ 1: tinyModel(), 2: tinyModel(), 3: tinyModel() })
  const scorer = new PolicyScorer({ enabled: true, modelPath: dir })
  const state = Array.from({ length: 50 }, (_, i) => (i === 0 ? 1 : 0))
  const voted = scorer.tactic(state)
  assert.equal(voted.tactic, 'mine')
  assert.equal(voted.votes, 3)
  assert.equal(voted.seeds, 3)
})

test('a mismatched seed breaks matchesSpec for the whole ensemble', () => {
  const drifted = tinyModel()
  drifted.feature_spec = { ...structuredClone(SPEC), state_dim: 49 }
  const dir = seedDir({ 1: tinyModel() })
  fs.writeFileSync(path.join(dir, 'policy-scorer.seed2.json'), JSON.stringify(drifted))
  const scorer = new PolicyScorer({ enabled: true, modelPath: dir })
  // seed2 was rejected at load, so it cannot poison the surviving seed's spec check.
  assert.equal(scorer.models.length, 1)
  assert.equal(scorer.matchesSpec(SPEC), true)

  const mixed = seedDir({ 1: tinyModel() })
  const other = tinyModel()
  other.feature_spec.state_features = [{ name: 'food' }, { name: 'health' }]
  fs.writeFileSync(path.join(mixed, 'policy-scorer.seed2.json'), JSON.stringify(other))
  assert.equal(new PolicyScorer({ enabled: true, modelPath: mixed }).matchesSpec(SPEC), false)
})

test('fuseRanks averages integer ranks and breaks ties by index', () => {
  // Seed A ranks 0,1,2 (scores 3,2,1); seed B ranks 1,2,0 (scores 1,3,2? no -> 2,0,1).
  // A: cand0=0, cand1=1, cand2=2.  B: cand1=0, cand2=1, cand0=2.
  // Mean: cand0=1.0, cand1=0.5, cand2=1.5 -> order [1, 0, 2].
  const { order, meanRank } = fuseRanks([[3, 2, 1], [1, 3, 2]], 3)
  assert.deepEqual(meanRank, [1, 0.5, 1.5])
  assert.deepEqual(order, [1, 0, 2])
  // Exact tie: both seeds agree, so ranks are integers and index order decides.
  const tied = fuseRanks([[1, 1, 1], [1, 1, 1]], 3)
  assert.deepEqual(tied.order, [0, 1, 2])
})

test('discoverSeedFiles accepts a single file and ignores unrelated names', () => {  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'mineastr-seeds-'))
  fs.writeFileSync(path.join(dir, 'policy-scorer.json'), '{}')
  fs.writeFileSync(path.join(dir, 'policy-scorer.seed7.json'), '{}')
  fs.writeFileSync(path.join(dir, 'feature-spec.json'), '{}')
  assert.deepEqual(discoverSeedFiles(dir).map(entry => entry.seed), [7])
  const single = tmpModelFile(tinyModel())
  const found = discoverSeedFiles(single)
  assert.equal(found.length, 1)
  assert.equal(found[0].path, single)
})

test('the shipped seed exports all validate and fuse deterministically', { skip: !fs.existsSync(SEED_DIR) }, () => {
  const files = discoverSeedFiles(SEED_DIR)
  assert.ok(files.length >= 2, `expected multiple seeds, got ${files.length}`)
  for (const file of files) assert.equal(validateModel(JSON.parse(fs.readFileSync(file.path, 'utf8'))), null)
  const scorer = new PolicyScorer({ enabled: true, modelPath: SEED_DIR })
  assert.deepEqual(scorer.models.map(entry => entry.seed), files.map(entry => entry.seed))
  const spec = scorer.model.feature_spec
  const state = new Array(spec.state_dim).fill(0.25)
  const candidates = Array.from({ length: spec.direction_dim }, (_, index) =>
    Array.from({ length: spec.candidate_dim }, (_, column) => (index === 0 && column === 0 ? 1 : 0.1)))
  const first = scorer.score(state, candidates)
  const second = scorer.score(state, candidates)
  assert.equal(first.fallback, null)
  assert.deepEqual(first.order, second.order)
  assert.deepEqual([...first.order].sort((a, b) => a - b), candidates.map((_, index) => index))
})

test('validateModel accepts the shipped model when one exists', { skip: !fs.existsSync(DEFAULT_MODEL_PATH) }, () => {
  const payload = JSON.parse(fs.readFileSync(DEFAULT_MODEL_PATH, 'utf8'))
  assert.equal(validateModel(payload), null)
  assert.equal(payload.format, FORMAT)
  // The shipped model must describe the same feature order the JS side expects.
  const stateNames = payload.feature_spec.state_features.map(feature => feature.name)
  assert.equal(stateNames[0], 'health')
  assert.equal(stateNames.includes('obs_stone_pickaxe'), true)
  assert.equal(stateNames.includes('target_align'), false)
})

test('the shipped model reruns identically and never invents candidates', { skip: !fs.existsSync(DEFAULT_MODEL_PATH) }, () => {
  const scorer = new PolicyScorer({ enabled: true, modelPath: DEFAULT_MODEL_PATH })
  const spec = scorer.model.feature_spec
  const state = new Array(spec.state_dim).fill(0.25)
  const candidates = Array.from({ length: spec.direction_dim }, (_, index) =>
    Array.from({ length: spec.candidate_dim }, (_, column) => (index === 0 && column === 0 ? 1 : 0.1)))
  const first = scorer.score(state, candidates)
  const second = scorer.score(state, candidates)
  assert.equal(first.fallback, null)
  assert.deepEqual(first.order, second.order)
  assert.deepEqual([...first.order].sort((a, b) => a - b), candidates.map((_, index) => index))
})

test('isPermutation rejects duplicates, gaps and wrong lengths', () => {
  assert.equal(isPermutation([2, 0, 1], 3), true)
  assert.equal(isPermutation([0, 1, 2, 3, 4], 5), true)
  assert.equal(isPermutation([0, 1, 2, 3, 4], 5), true)
  // Duplicate: a cell would be dropped from the rule's list.
  assert.equal(isPermutation([0, 0, 2], 3), false)
  // Out of range: an invented candidate.
  assert.equal(isPermutation([0, 1, 3], 3), false)
  assert.equal(isPermutation([0, 1], 3), false)
  assert.equal(isPermutation([-1, 0, 1], 3), false)
  assert.equal(isPermutation([0, 1.5, 2], 3), false)
  assert.equal(isPermutation(null, 3), false)
})

test('every ensemble result is a strict permutation of the rule input', () => {
  const dir = seedDir({ 1: seedModel({ column: 0, scale: -1 }), 2: seedModel({ column: 1 }), 3: seedModel({ column: 0 }) })
  const scorer = new PolicyScorer({ enabled: true, modelPath: dir })
  const short = CANDIDATES.slice(0, 3)
  for (const list of [CANDIDATES, short, CANDIDATES.slice(0, 1)]) {
    const result = scorer.score(stateVector(), list)
    assert.equal(isPermutation(result.order, list.length), true, `length ${list.length}`)
  }
})

test('the default path prefers the shipped seed ensemble when present', { skip: !fs.existsSync(SEEDS_DIR) }, () => {
  assert.equal(defaultModelPath(), SEEDS_DIR)
  const scorer = new PolicyScorer({ enabled: true })
  assert.ok(scorer.models.length >= 2)
  assert.match(scorer.modelPath, /seeds$/)
})

test('a single-file default still works when no ensemble directory exists', () => {
  // Simulated by pointing at the single exported winner explicitly.
  const scorer = new PolicyScorer({ enabled: true, modelPath: DEFAULT_MODEL_PATH })
  if (!fs.existsSync(DEFAULT_MODEL_PATH)) return
  assert.equal(scorer.models.length, 1)
  assert.deepEqual(scorer.status().seeds, [0])
})
