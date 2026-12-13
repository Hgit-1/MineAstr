'use strict'

// Learned candidate scorer for the survival planner.
//
// Scope, deliberately narrow:
//   * The rules still decide WHICH actions are legal. This module only receives
//     the candidate list the rule already produced and returns it re-ordered.
//   * Every safety floor (low-health retreat, water/lava/steep-drop edges,
//     protected blocks, no-support digging, command rate limits, route rollback)
//     lives outside this file and is never consulted or overridden here.
//   * Any problem at all -- missing model, bad shape, NaN, out-of-range score,
//     disabled by env, unknown feature layout -- returns the candidates in the
//     original order with an explicit fallback reason, so the caller behaves
//     exactly as it did before this module existed.
//
// The model is a small JSON MLP exported by ml/export_model.py. It is loaded
// once and evaluated with a plain-JS forward pass: no native dependency, no
// network access, no filesystem work at decision time.
//
// Ensemble (EBC-style, per docs/ml-strategy-review.md §5.4): ml/run_parallel.py
// trains several seeds and only exports the single best one. This module can
// instead load every usable seed and fuse their rankings, which is the cheapest
// piece of the JueWu-MC bag of tricks that transfers to a non-visual agent.
// Fusion is Borda average rank: each seed turns its own preference scores into
// ranks, and the seed ranks are averaged. That is invariant to a seed's score
// scale, whereas averaging raw scores would let one seed with a large output
// range dominate. A seed that is missing or malformed is dropped; if every seed
// is unusable the module falls back to the rule's original order.

const fs = require('node:fs')
const nodePath = require('node:path')

const ENABLE_ENV = 'MINEASTR_POLICY_SCORER'
const MODEL_ENV = 'MINEASTR_POLICY_MODEL'
const MODELS_DIR = nodePath.join(__dirname, 'models')
const DEFAULT_MODEL_PATH = nodePath.join(MODELS_DIR, 'policy-scorer.json')
// Seed exports live next to the single-model file, e.g. policy-scorer.seed3.json
// (see ml/run_parallel.py --export-seeds). Globbed so adding a seed needs no code.
const SEED_FILE_PATTERN = /^policy-scorer\.seed(\d+)\.json$/
const SEEDS_DIR = nodePath.join(MODELS_DIR, 'seeds')
// The frozen feature order, shipped next to the model so the JS builder can be
// checked against it at load time.
const POLICY_SPEC_PATH = nodePath.join(MODELS_DIR, 'feature-spec.json')
const FORMAT = 'mineastr-policy-scorer/1'
const MAX_ABS_SCORE = 1e4

// Why a call fell back. Callers may log this; it is never a control decision.
const FALLBACK = Object.freeze({
  disabled: 'disabled',
  no_model: 'model_unavailable',
  bad_model: 'model_invalid',
  bad_input: 'input_invalid',
  overflow: 'output_out_of_range',
  error: 'scorer_error'
})

function parseEnabled(value) {
  if (value == null || value === '') return false
  const text = String(value).trim().toLowerCase()
  return !['0', 'false', 'no', 'off', 'disabled'].includes(text)
}

function isFiniteVector(vector, length) {
  if (!Array.isArray(vector) || vector.length !== length) return false
  for (const value of vector) {
    if (typeof value !== 'number' || !Number.isFinite(value)) return false
  }
  return true
}

function isFiniteMatrix(matrix, rows, columns) {
  if (!Array.isArray(matrix) || matrix.length !== rows) return false
  for (const row of matrix) if (!isFiniteVector(row, columns)) return false
  return true
}

// A model file is only trusted when every declared layer has a usable shape.
function validateModel(model) {
  if (!model || typeof model !== 'object') return 'model is not an object'
  if (model.format !== FORMAT) return `unexpected format ${String(model.format)}`
  const spec = model.feature_spec
  if (!spec || typeof spec !== 'object') return 'missing feature_spec'
  const stateDim = spec.state_dim
  const candidateDim = spec.candidate_dim
  const directionDim = spec.direction_dim
  if (!Number.isInteger(stateDim) || !Number.isInteger(candidateDim)) return 'feature_spec dimensions missing'
  if (!Array.isArray(model.architecture) || model.architecture.length !== 4) return 'architecture must have 4 layers'
  for (const layer of model.architecture) {
    if (layer?.type !== 'linear') return 'only linear layers are supported'
    if (!Number.isInteger(layer.in) || !Number.isInteger(layer.out)) return 'layer shape missing'
    if (!isFiniteMatrix(layer.weight, layer.out, layer.in)) return `layer ${layer.name} weight malformed`
    if (!isFiniteVector(layer.bias, layer.out)) return `layer ${layer.name} bias malformed`
  }
  const heads = model.heads
  if (!heads || typeof heads !== 'object') return 'missing heads'
  for (const name of ['preference', 'tactic', 'value', 'displacement']) {
    const head = heads[name]
    if (!head || !isFiniteMatrix(head.weight, head.out, head.in) || !isFiniteVector(head.bias, head.out)) {
      return `head ${name} malformed`
    }
  }
  const [trunk0, trunk1, pair0, pair1] = model.architecture
  if (trunk0.in !== stateDim) return 'state trunk does not match feature_spec.state_dim'
  if (pair0.in !== trunk1.out + candidateDim) return 'pair trunk does not match candidate_dim'
  if (pair1.in !== pair0.out) return 'pair trunk layers disagree'
  if (heads.preference.in !== pair1.out || heads.preference.out !== 1) return 'preference head shape mismatch'
  if (heads.value.in !== pair1.out || heads.value.out !== 1) return 'value head shape mismatch'
  if (heads.displacement.in !== pair1.out || heads.displacement.out !== 1) return 'displacement head shape mismatch'
  if (heads.tactic.in !== trunk1.out) return 'tactic head shape mismatch'
  if (!Array.isArray(model.directions) || !Array.isArray(model.tactics)) return 'labels missing'
  return null
}

function linear(layer, input) {
  const out = layer.bias.slice()
  const weight = layer.weight
  for (let column = 0; column < input.length; column++) {
    const value = input[column]
    if (value === 0) continue
    for (let row = 0; row < out.length; row++) out[row] += weight[row][column] * value
  }
  return out
}

function relu(vector) {
  for (let i = 0; i < vector.length; i++) if (vector[i] < 0) vector[i] = 0
  return vector
}

function sigmoid(value) {
  if (value >= 0) return 1 / (1 + Math.exp(-value))
  const e = Math.exp(value)
  return e / (1 + e)
}

function ensureDimensions(model, state, candidates) {
  const spec = model.feature_spec
  if (!isFiniteVector(state, spec.state_dim)) return 'state feature vector has the wrong length'
  if (!Array.isArray(candidates) || !candidates.length) return 'candidate list is empty'
  if (candidates.length > spec.direction_dim) return 'more candidates than direction slots'
  for (const row of candidates) {
    if (!isFiniteVector(row, spec.candidate_dim)) return 'candidate feature row has the wrong length'
  }
  return null
}

// Read one checkpoint. Returns {model} or {error, category}.
function readModelFile(path) {
  try {
    const parsed = JSON.parse(fs.readFileSync(path, 'utf8'))
    const problem = validateModel(parsed)
    if (problem) return { model: null, error: problem, category: FALLBACK.bad_model }
    return { model: parsed, error: null, category: null }
  } catch (error) {
    return { model: null, error: String(error?.message || error).slice(0, 160), category: FALLBACK.no_model }
  }
}

// A seed export is a single file, or a directory of policy-scorer.seed<N>.json.
// The returned list is sorted by seed number so fusion never depends on readdir
// order (that would break determinism across machines).
function discoverSeedFiles(modelPath) {
  let stat = null
  try { stat = fs.statSync(modelPath) } catch { stat = null }
  if (stat?.isDirectory()) {
    const found = []
    for (const name of fs.readdirSync(modelPath)) {
      const match = SEED_FILE_PATTERN.exec(name)
      if (match) found.push({ seed: Number(match[1]), path: nodePath.join(modelPath, name) })
    }
    return found.sort((a, b) => a.seed - b.seed)
  }
  const single = SEED_FILE_PATTERN.exec(nodePath.basename(modelPath))
  return [{ seed: single ? Number(single[1]) : 0, path: modelPath }]
}

// Plain-JS forward pass for one checkpoint. Throws on shape problems, which the
// caller turns into a per-seed rejection rather than a global failure.
function forward(model, state, rows) {
  let encoded = relu(linear(model.architecture[0], state.slice()))
  encoded = relu(linear(model.architecture[1], encoded))
  const scores = []
  const values = []
  const displacements = []
  for (const row of rows) {
    const hidden = relu(linear(model.architecture[2], encoded.concat(row)))
    const fused = relu(linear(model.architecture[3], hidden))
    scores.push(linear(model.heads.preference, fused)[0])
    values.push(sigmoid(linear(model.heads.value, fused)[0]))
    displacements.push(linear(model.heads.displacement, fused)[0])
  }
  for (const score of scores) {
    if (!Number.isFinite(score) || Math.abs(score) > MAX_ABS_SCORE) {
      const failure = new Error(`score ${String(score)}`)
      failure.category = FALLBACK.overflow
      throw failure
    }
  }
  for (const value of values) {
    if (!Number.isFinite(value) || value < 0 || value > 1) {
      const failure = new Error(`value ${String(value)}`)
      failure.category = FALLBACK.overflow
      throw failure
    }
  }
  return { scores, values, displacements }
}

// Borda-style fusion: turn each seed's scores into ranks (0 = best), average the
// ranks across seeds, then order by ascending average rank. Score magnitudes
// never mix between seeds, so one over-confident checkpoint cannot dominate.
// Ranks are integers and ties resolve by candidate index, so the result is a
// deterministic permutation no matter how many seeds are present.
function fuseRanks(seedScores, count) {
  const meanRank = new Array(count).fill(0)
  for (const scores of seedScores) {
    const order = scores.map((_, index) => index)
      .sort((a, b) => (scores[b] - scores[a]) || (a - b))
    for (let rank = 0; rank < order.length; rank++) meanRank[order[rank]] += rank
  }
  for (let index = 0; index < count; index++) meanRank[index] /= seedScores.length
  const order = meanRank.map((_, index) => index)
    .sort((a, b) => (meanRank[a] - meanRank[b]) || (a - b))
  return { order, meanRank }
}

// A ranking is only usable if it is a permutation of 0..count-1. Fusion builds
// one by construction, but the caller still refuses anything else: dropping a
// candidate would silently remove a legal move from the rule's list.
function isPermutation(order, count) {
  if (!Array.isArray(order) || order.length !== count) return false
  const seen = new Set()
  for (const index of order) {
    if (!Number.isInteger(index) || index < 0 || index >= count || seen.has(index)) return false
    seen.add(index)
  }
  return true
}

// Default checkpoint location when nothing is overridden. Prefer the ensemble
// directory once it exists, so enabling the scorer picks up every seed; fall
// back to the single exported winner otherwise.
function defaultModelPath() {
  try {
    if (fs.statSync(SEEDS_DIR).isDirectory()) return SEEDS_DIR
  } catch { /* no ensemble on disk */ }
  return DEFAULT_MODEL_PATH
}

class PolicyScorer {
  constructor(options = {}) {
    this.enabled = options.enabled ?? parseEnabled(process.env[ENABLE_ENV])
    this.modelPath = options.modelPath || process.env[MODEL_ENV] || defaultModelPath()
    // Every usable seed, in ascending seed order. `model` stays the first one so
    // existing single-model callers and tests keep working unchanged.
    this.models = []
    this.model = null
    this.loadError = null
    this.loadCategory = null
    this.rejected = []
    this.stats = { scored: 0, fallbacks: 0, lastReason: null }
    if (this.enabled) this.load()
  }

  load() {
    if (this.models.length) return this.model
    this.models = []
    this.rejected = []
    this.model = null
    const files = discoverSeedFiles(this.modelPath)
    if (!files.length) {
      this.loadError = 'no seed checkpoints found'
      this.loadCategory = FALLBACK.no_model
      return null
    }
    const firstCategory = { category: null }
    for (const file of files) {
      const loaded = readModelFile(file.path)
      if (!loaded.model) {
        if (!firstCategory.category) firstCategory.category = loaded.category
        this.rejected.push({ seed: file.seed, path: file.path, reason: loaded.error })
        continue
      }
      this.models.push({ seed: file.seed, path: file.path, model: loaded.model })
    }
    if (!this.models.length) {
      this.loadError = this.rejected.map(entry => `seed${entry.seed}: ${entry.reason}`).join('; ').slice(0, 160)
      this.loadCategory = firstCategory.category || FALLBACK.bad_model
      return null
    }
    this.model = this.models[0].model
    // A partially broken ensemble is still usable: the survivors vote, and the
    // dropped seeds stay visible in status() for auditing.
    this.loadError = this.rejected.length
      ? `ignored ${this.rejected.length} unusable seed(s)`
      : null
    this.loadCategory = this.rejected.length ? FALLBACK.bad_model : null
    return this.model
  }

  // Feature-order guard: a checkpoint whose inputs no longer line up must not
  // be applied to a different feature layout. With an ensemble every member has
  // to agree, otherwise one seed would score a different vector than the rest.
  matchesSpec(spec) {
    if (!this.models.length || !spec) return false
    const names = (list) => (Array.isArray(list) ? list.map(item => item.name).join(',') : '')
    return this.models.every(({ model }) => {
      const mine = model.feature_spec
      if (!mine || mine.version !== spec.version) return false
      if (mine.state_dim !== spec.state_dim || mine.candidate_dim !== spec.candidate_dim) return false
      return names(mine.state_features) === names(spec.state_features)
        && names(mine.candidate_features) === names(spec.candidate_features)
    })
  }

  /**
   * Re-order the rule's legal candidates by learned preference.
   * @param {number[]} state frozen state vector (feature_spec.state_features)
   * @param {Array<{id?: string, features: number[]}>} candidates legal candidates
   * @returns {{order: number[], scores: number[], ranked: Array, fallback: string|null, detail: (string|null)}}
   */
  score(state, candidates) {
    const passthrough = (category, detail = null) => {
      const list = Array.isArray(candidates) ? candidates : []
      const order = list.map((_, index) => index)
      if (category) this.recordFallback(category, detail)
      return {
        order,
        scores: [],
        ranked: list.slice(),
        fallback: category || (this.enabled ? null : FALLBACK.disabled),
        detail
      }
    }
    if (!this.enabled) return passthrough(null)
    if (!Array.isArray(candidates) || !candidates.length) return passthrough(FALLBACK.bad_input, 'no candidates')
    const rows = candidates.map(candidate => (Array.isArray(candidate) ? candidate : candidate?.features))
    if (!this.models.length) {
      const model = this.load()
      if (!model) return passthrough(this.loadError ? this.loadCategory : FALLBACK.no_model, this.loadError)
    }

    try {
      // Each seed either contributes a ranking or is dropped for this call only;
      // a single bad seed must not cost the ensemble its vote.
      const perSeed = []
      const dropped = []
      let failureCategory = null
      for (const entry of this.models) {
        const problem = ensureDimensions(entry.model, state, rows)
        if (problem) {
          dropped.push({ seed: entry.seed, reason: problem })
          failureCategory = failureCategory || FALLBACK.bad_input
          continue
        }
        try {
          perSeed.push(forward(entry.model, state, rows))
        } catch (error) {
          failureCategory = failureCategory || error?.category || FALLBACK.bad_input
          dropped.push({ seed: entry.seed, reason: String(error?.message || error).slice(0, 80) })
        }
      }
      if (!perSeed.length) {
        return passthrough(failureCategory || FALLBACK.bad_input,
          dropped.length ? dropped.map(entry => `seed${entry.seed}: ${entry.reason}`).join('; ').slice(0, 160) : 'no usable seeds')
      }
      const { order, meanRank } = fuseRanks(perSeed.map(entry => entry.scores), rows.length)
      if (!isPermutation(order, rows.length)) {
        return passthrough(FALLBACK.error, 'ensemble produced a non-permutation')
      }
      const average = (head) => rows.map((_, index) =>
        perSeed.reduce((total, entry) => total + entry[head][index], 0) / perSeed.length)
      const values = average('values')
      const displacements = average('displacements')
      // Report the fused score as negative mean rank so "higher is better" still
      // holds for anything that inspects scores; it is monotone with `order`.
      const scores = meanRank.map(rank => round6(-rank))
      const ranked = order.map(index => ({
        ...candidates[index],
        index,
        score: scores[index],
        success: round6(values[index]),
        displacement: round6(displacements[index]),
        vote: round6(meanRank[index])
      }))
      this.stats.scored += 1
      return {
        order,
        scores,
        ranked,
        fallback: null,
        detail: dropped.length ? dropped.map(entry => `seed${entry.seed}: ${entry.reason}`).join('; ').slice(0, 160) : null,
        ensemble: {
          method: 'average_rank',
          seeds: this.models.map(entry => entry.seed),
          used: this.models.length - dropped.length,
          dropped
        }
      }
    } catch (error) {
      return passthrough(FALLBACK.error, String(error?.message || error).slice(0, 160))
    }
  }

  recordFallback(category, detail) {
    this.stats.fallbacks += 1
    this.stats.lastReason = detail ? `${category}: ${detail}` : category
  }

  // Which macro op the rules should prefer next, or null when unavailable.
  // With an ensemble every seed votes for a tactic; the majority wins and ties
  // resolve to the lowest index, which keeps the output deterministic.
  tactic(state) {
    if (!this.enabled) return null
    if (!this.models.length) {
      const model = this.load()
      if (!model) return null
    }
    const usable = this.models.filter(({ model }) => isFiniteVector(state, model.feature_spec.state_dim))
    if (!usable.length) return null
    try {
      const votes = new Map()
      let reference = null
      const logits = []
      for (const { model } of usable) {
        let encoded = relu(linear(model.architecture[0], state.slice()))
        encoded = relu(linear(model.architecture[1], encoded))
        const output = linear(model.heads.tactic, encoded)
        if (!reference) reference = model
        let best = 0
        for (let i = 1; i < output.length; i++) if (output[i] > output[best]) best = i
        votes.set(best, (votes.get(best) || 0) + 1)
        logits.push(output)
      }
      if (!reference) return null
      let best = -1
      let bestVotes = -1
      for (const [index, count] of [...votes.entries()].sort((a, b) => a[0] - b[0])) {
        if (count > bestVotes) { best = index; bestVotes = count }
      }
      // Average the logits across seeds so the reported confidence is fused too.
      const fused = logits[0].map((_, index) => logits.reduce((sum, row) => sum + row[index], 0) / logits.length)
      return {
        tactic: reference.tactics[best],
        index: best,
        logits: fused.map(round6),
        votes: bestVotes,
        seeds: usable.length
      }
    } catch {
      return null
    }
  }

  status() {
    return {
      enabled: this.enabled,
      loaded: Boolean(this.model),
      load_error: this.loadError,
      model_path: this.modelPath,
      parameters: this.model?.parameters ?? null,
      ensemble: this.models.length > 1
        ? { method: 'average_rank', seeds: this.models.map(entry => entry.seed) }
        : null,
      seeds: this.models.map(entry => entry.seed),
      rejected: this.rejected.slice(),
      stats: { ...this.stats }
    }
  }
}

function round6(value) {
  return Math.round(value * 1e6) / 1e6
}

// ---------------------------------------------------------------------------
// Feature assembly
//
// The frozen order lives in ml/feature_spec.py and travels with the model file.
// Everything below is derived only from what the client can already see; no
// seed, chunk cache or hidden map data is consulted.
// ---------------------------------------------------------------------------

const ACTION_VOCAB = [
  'dig_block', 'collect_items', 'craft', 'place_block',
  'soil_staircase', 'mine_descent', 'stair_exit', 'survey_terrain',
  'cave_enter', 'cave_inspect', 'cave_exit', 'explore'
]
const ACTION_HISTORY = 6

const clamp = (value, lo = 0, hi = 1) => Math.min(hi, Math.max(lo, Number.isFinite(value) ? value : lo))
const count = (inventory, suffixes) => {
  let total = 0
  for (const [key, value] of Object.entries(inventory || {})) {
    const name = String(key).replace(/^minecraft:/, '')
    if (suffixes.some(suffix => name === suffix || name.endsWith(`_${suffix}`))) total += Number(value) || 0
  }
  return total
}

function healthTier(health) {
  const value = Number(health)
  if (!Number.isFinite(value)) return 1
  if (value < 6) return 0
  if (value < 8) return 0.25
  if (value < 12) return 0.5
  if (value < 16) return 0.75
  return 1
}

/**
 * Build the frozen state vector.
 * @param {object} facts client-visible facts for this decision
 * @param {number} facts.health
 * @param {number} facts.food
 * @param {{x:number,y:number,z:number}} facts.position
 * @param {number} facts.startY run start Y (for the descent feature)
 * @param {object} facts.inventory verified inventory counts by item id
 * @param {number[]} facts.speeds recent speeds, m/s
 * @param {number} facts.stallRatio share of the last 30 s with no movement
 * @param {number} facts.cells distinct 16-block cells in the last 30 s
 * @param {number} facts.elapsedSeconds
 * @param {{x:number,y:number,z:number}|null} facts.target announced route/dispatch target
 * @param {string[]} facts.recentOps recent dispatched op names, oldest first
 * @param {number} facts.blockedRatio share of recent graph nodes that were blocked
 * @returns {number[]} frozen-order state vector
 */
function buildState(facts = {}) {
  const health = Number(facts.health)
  const position = facts.position || { x: 0, y: 64, z: 0 }
  const inventory = facts.inventory || {}
  const speeds = Array.isArray(facts.speeds) ? facts.speeds : []
  const mean = speeds.length ? speeds.reduce((a, b) => a + b, 0) / speeds.length : 0
  const variance = speeds.length ? speeds.reduce((a, b) => a + (b - mean) ** 2, 0) / speeds.length : 0
  const target = facts.target || null
  let dx = 0
  let dy = 0
  let dz = 0
  if (target) {
    const dist = Math.hypot(target.x - position.x, target.y - position.y, target.z - position.z) || 1
    dx = (target.x - position.x) / dist
    dy = (target.y - position.y) / dist
    dz = (target.z - position.z) / dist
  }
  const recentOps = Array.isArray(facts.recentOps) ? facts.recentOps.slice(-ACTION_HISTORY) : []
  const counts = Object.fromEntries(ACTION_VOCAB.map(op => [op, 0]))
  for (const op of recentOps) if (op in counts) counts[op] += 1
  const lastOp = recentOps.length ? recentOps[recentOps.length - 1] : null

  const state = [
    clamp(health / 20),
    clamp((Number(facts.food) || 0) / 20),
    clamp((position.y - 64) / 64, -1, 1),
    clamp(((Number(facts.startY) || position.y) - position.y) / 24),
    Math.min(count(inventory, ['log']), 8) / 8,
    Math.min(count(inventory, ['planks']), 8) / 8,
    Math.min(count(inventory, ['stick']), 8) / 8,
    Math.min(count(inventory, ['cobblestone']), 16) / 16,
    count(inventory, ['wooden_pickaxe']) ? 1 : 0,
    count(inventory, ['stone_pickaxe']) ? 1 : 0,
    count(inventory, ['iron_pickaxe']) ? 1 : 0,
    Math.min(count(inventory, ['raw_iron']), 4) / 4,
    Math.min(count(inventory, ['iron_ingot']), 4) / 4,
    count(inventory, ['furnace']) ? 1 : 0,
    clamp(mean / 4),
    clamp(Math.sqrt(variance) / 2),
    clamp(Number(facts.stallRatio) || 0),
    Math.min(Number(facts.cells) || 0, 16) / 16,
    clamp((Number(facts.elapsedSeconds) || 0) / 600),
    target ? 1 : 0,
    clamp(dx, -1, 1),
    clamp(dz, -1, 1),
    clamp(dy, -1, 1),
    healthTier(health),
    position.y < 62 ? 1 : 0,
    clamp(Number(facts.blockedRatio) || 0)
  ]
  for (const op of ACTION_VOCAB) state.push(Math.min(counts[op], ACTION_HISTORY) / ACTION_HISTORY)
  for (const op of ACTION_VOCAB) state.push(op === lastOp ? 1 : 0)
  return state.map(value => round6(value))
}

/**
 * Build the eight walk candidates plus STAY in the frozen DIRECTIONS order:
 * N, NE, E, SE, S, SW, W, NW, STAY. x grows east, z grows south.
 */
const CANDIDATE_DIRECTIONS = [
  ['N', 0, -1], ['NE', 1, -1], ['E', 1, 0], ['SE', 1, 1],
  ['S', 0, 1], ['SW', -1, 1], ['W', -1, 0], ['NW', -1, -1], ['STAY', 0, 0]
]

function buildCandidates(position, options = {}) {
  const visited = options.visited || {}
  const heights = options.heights || {}
  const target = options.target || null
  return CANDIDATE_DIRECTIONS.map(([name, dx, dz]) => {
    const cx = Math.floor(position.x) + dx
    const cz = Math.floor(position.z) + dz
    const known = Object.prototype.hasOwnProperty.call(heights, `${cx},${cz}`)
    const height = known ? heights[`${cx},${cz}`] : position.y
    const dy = height - position.y
    const dist = Math.hypot(dx, dz)
    const visits = visited[`${cx},${height},${cz}`] || 0
    let align = 0
    if (target && dist > 0) {
      const tdx = target.x - position.x
      const tdz = target.z - position.z
      const norm = Math.hypot(tdx, tdz) || 1
      align = (dx * tdx + dz * tdz) / (dist * norm)
    }
    return {
      id: name,
      features: [
        round6(dx / Math.max(1, dist)),
        round6(dz / Math.max(1, dist)),
        round6(clamp(dy / 4, -1, 1)),
        round6(clamp(dist / 16)),
        visits ? 1 : 0,
        Math.min(visits, 8) / 8,
        round6(clamp(align, -1, 1)),
        known ? 1 : 0
      ]
    }
  })
}

// Human recording time -> decision phase, from docs/video{1,2,3}-analysis.md.
// Only used for the annotation/telemetry side, never as a control input.
const VIDEO_PHASES = Object.freeze({
  video1: { descend: [142, 190], cave: [205, 355], smelt: [392, 461] },
  video2: { descend: [30, 52], cave: [184, 286], smelt: [344, 356] },
  video3: { descend: [48, 70], cave: [134, 525], smelt: null }
})

module.exports = {
  ACTION_VOCAB,
  DEFAULT_MODEL_PATH,
  ENABLE_ENV,
  FALLBACK,
  FORMAT,
  MODEL_ENV,
  MODELS_DIR,
  POLICY_SPEC_PATH,
  PolicyScorer,
  SEED_FILE_PATTERN,
  SEEDS_DIR,
  VIDEO_PHASES,
  buildCandidates,
  buildState,
  defaultModelPath,
  discoverSeedFiles,
  fuseRanks,
  isPermutation,
  parseEnabled,
  validateModel
}
