'use strict'

// Learned PVE advisor: attack / retreat / keep_working, plus an expected-damage
// estimate.  This module is an *advisory* layer with a deliberately narrow
// contract.
//
// What it may do
//   * Re-order the melee targets the rule already decided are attackable.
//   * Say "this fight is not worth it, disengage" or "keep doing the task".
//
// What it may never do
//   * Decide that an action is legal.  Low health, creepers, lava, water and the
//     NEVER_AUTO_ENGAGE denylist are enforced in combat.js *before* the advisor is
//     consulted, and the advisor's answer is discarded when they fire.
//   * Run when disabled.  ``MINEASTR_COMBAT_MODEL`` must be truthy; otherwise the
//     module never touches the filesystem and never calls the network.
//
// Failure policy: every problem (missing/invalid checkpoint, wrong feature
// width, NaN, out-of-range probability, thrown exception) produces
// ``{ action: null, fallback: <reason> }`` and the caller behaves exactly as it
// did before this file existed.

const fs = require('node:fs')
const nodePath = require('node:path')

const ENABLE_ENV = 'MINEASTR_COMBAT_MODEL'
const MODEL_ENV = 'MINEASTR_COMBAT_MODEL_PATH'
const DEFAULT_MODEL_PATH = nodePath.join(__dirname, 'models', 'pve-combat.json')
const FORMAT = 'mineastr-pve-combat/1'

const ACTIONS = Object.freeze(['attack', 'retreat', 'keep_working'])

// Mirrors ml/pve/spec.py.  Kept as literals because the model file carries the
// canonical order and is checked against this list at load time; a drift is a
// load failure, not a silent mis-scoring.
const FEATURE_NAMES = Object.freeze([
  'health', 'health_low', 'health_critical', 'food', 'health_tier',
  'threat_close', 'threat_near', 'threat_closeness', 'threat_melee_count',
  'threat_ranged_count', 'threat_explosive_count', 'hostiles_approaching',
  'target_is_melee', 'target_is_ranged', 'target_is_explosive',
  'target_never_engage', 'target_distance', 'target_health',
  'has_weapon', 'weapon_score', 'weapon_durability', 'armor_points', 'has_shield',
  'in_water', 'in_lava', 'on_ground', 'in_cave', 'light_level', 'sky_exposed',
  'blocked_behind',
  'damage_3s', 'damage_10s', 'time_since_damage', 'under_attack',
  'escape_available', 'escape_distance',
  'task_active', 'task_is_digging', 'night'
])

// Same sets as ml/pve/spec.py and as ALWAYS_HOSTILE/NEVER_AUTO_ENGAGE in
// combat.js.  Duplicated as data so the advisor can bucket a mob without
// reaching into the rule's private module state.
const RANGED_MOBS = new Set([
  'skeleton', 'stray', 'bogged', 'pillager', 'blaze', 'witch', 'shulker',
  'ghast', 'evoker', 'guardian', 'elder_guardian', 'drowned'
])
const EXPLOSIVE_MOBS = new Set(['creeper', 'wither', 'ender_dragon', 'wither_skeleton'])
const NEVER_ENGAGE = new Set([
  'bee', 'creeper', 'ender_dragon', 'enderman', 'ghast', 'goat', 'iron_golem',
  'piglin', 'polar_bear', 'spider', 'trader_llama', 'warden', 'wither', 'wolf',
  'zombified_piglin'
])

const FALLBACK = Object.freeze({
  disabled: 'disabled',
  no_model: 'model_unavailable',
  bad_model: 'model_invalid',
  bad_input: 'input_invalid',
  insufficient_context: 'context_too_thin',
  overflow: 'output_out_of_range',
  error: 'advisor_error'
})

// Advising from a context with too many unknown fields is how a small model
// ends up confidently wrong.  The real-log audit (§4.4 of docs/pve-model.md)
// showed a 12/40 vector is not enough; at runtime combat.js supplies all 39, so
// this gate only fires for callers that pass a partial context.
const MINIMUM_OBSERVABLE = 24

const MAX_ABS_LOGIT = 1e4

function parseEnabled(value) {
  if (value == null || value === '') return false
  const text = String(value).trim().toLowerCase()
  return !['0', 'false', 'no', 'off', 'disabled'].includes(text)
}

function clip01(value) {
  const number = Number(value)
  if (!Number.isFinite(number)) return 0.0
  return number < 0 ? 0 : number > 1 ? 1 : number
}

function normaliseName(entity) {
  return String(entity?.name || entity?.mobType || '')
    .toLowerCase().replace(/^minecraft:/, '')
}

function isFiniteVector(vector, length) {
  if (!Array.isArray(vector) || vector.length !== length) return false
  for (const value of vector) if (typeof value !== 'number' || !Number.isFinite(value)) return false
  return true
}

function isFiniteMatrix(matrix, rows, columns) {
  if (!Array.isArray(matrix) || matrix.length !== rows) return false
  for (const row of matrix) if (!isFiniteVector(row, columns)) return false
  return true
}

const TRUNK_LAYERS = 3
const LAYER_NAMES = ['trunk0', 'trunk2', 'trunk4', 'action_head', 'damage_head']

// A checkpoint is trusted only when every declared layer has a usable shape and
// the feature order matches this module exactly.
function validateModel(model) {
  if (!model || typeof model !== 'object') return 'model is not an object'
  if (model.format !== FORMAT) return `unexpected format ${String(model.format)}`
  const spec = model.spec
  if (!spec || typeof spec !== 'object') return 'missing spec'
  if (!Array.isArray(spec.feature_names) || spec.feature_names.length !== FEATURE_NAMES.length) {
    return 'feature list length mismatch'
  }
  for (let index = 0; index < FEATURE_NAMES.length; index++) {
    if (spec.feature_names[index] !== FEATURE_NAMES[index]) return `feature ${index} order mismatch`
  }
  if (spec.state_dim !== FEATURE_NAMES.length * 2) return 'state_dim does not match 2x feature count'
  const architectures = model.architecture
  if (!Array.isArray(architectures) || architectures.length !== LAYER_NAMES.length) {
    return `architecture must have ${LAYER_NAMES.length} layers`
  }
  for (let index = 0; index < architectures.length; index++) {
    const layer = architectures[index]
    if (layer?.type !== 'linear') return 'only linear layers are supported'
    if (layer.name !== LAYER_NAMES[index]) return `layer ${index} is named ${String(layer.name)}`
    if (!Number.isInteger(layer.in) || !Number.isInteger(layer.out)) return 'layer shape missing'
    if (!isFiniteMatrix(layer.weight, layer.out, layer.in)) return `layer ${layer.name} weight malformed`
    if (!isFiniteVector(layer.bias, layer.out)) return `layer ${layer.name} bias malformed`
  }
  const [trunk0, trunk1, trunk2, actionHead, damageHead] = architectures
  if (trunk0.in !== spec.state_dim) return 'trunk does not accept the feature vector'
  if (trunk1.in !== trunk0.out) return 'trunk layers disagree'
  if (trunk2.in !== trunk1.out) return 'trunk layers disagree'
  if (actionHead.in !== trunk2.out || actionHead.out !== ACTIONS.length) return 'action head shape mismatch'
  if (damageHead.in !== trunk2.out || damageHead.out !== 1) return 'damage head shape mismatch'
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
  for (let index = 0; index < vector.length; index++) if (vector[index] < 0) vector[index] = 0
  return vector
}

function sigmoid(value) {
  if (value >= 0) return 1 / (1 + Math.exp(-value))
  const exponential = Math.exp(value)
  return exponential / (1 + exponential)
}

function softmax(values) {
  let top = -Infinity
  for (const value of values) if (value > top) top = value
  let total = 0
  const out = values.map(value => {
    const exponential = Math.exp(value - top)
    total += exponential
    return exponential
  })
  return out.map(value => value / total)
}

// ---------------------------------------------------------------------------
// Feature construction
// ---------------------------------------------------------------------------

function mobBuckets(name) {
  const normalised = String(name || '').toLowerCase().replace(/^minecraft:/, '')
  return {
    melee: normalised && !RANGED_MOBS.has(normalised) && !EXPLOSIVE_MOBS.has(normalised),
    ranged: RANGED_MOBS.has(normalised),
    explosive: EXPLOSIVE_MOBS.has(normalised)
  }
}

/**
 * Map a client-visible combat context onto the frozen feature vector.
 *
 * Every field is optional.  A field the caller cannot observe is left out and
 * its mask bit becomes 0, so the network receives "unknown" rather than a
 * guessed value.  At runtime combat.js can observe all of them, so the mask is
 * normally all ones.
 *
 * @param {object} context see combat.js `combatContext()`
 * @returns {{vector: number[], mask: number[], values: object}}
 */
function buildFeatures(context = {}) {
  const values = {}
  const known = new Set()
  const put = (name, value) => {
    if (value === undefined || value === null || !Number.isFinite(Number(value))) return
    values[name] = clip01(value)
    known.add(name)
  }

  const health = Number(context.health)
  if (Number.isFinite(health)) {
    put('health', health / 20)
    put('health_low', health < 10 ? 1 : 0)
    put('health_critical', health < 6 ? 1 : 0)
    put('health_tier', (health >= 16 ? 0 : health >= 12 ? 1 : health >= 8 ? 2 : health >= 6 ? 3 : 4) / 4)
  }
  if (Number.isFinite(Number(context.food))) put('food', Number(context.food) / 20)

  const hostiles = Array.isArray(context.hostiles)
    ? context.hostiles.filter(entry => entry && Number.isFinite(Number(entry.distance)))
    : []
  if (Array.isArray(context.hostiles)) {
    const close = hostiles.filter(entry => Number(entry.distance) <= 6)
    const near = hostiles.filter(entry => Number(entry.distance) <= 12)
    const nearest = hostiles.reduce((best, entry) => Math.min(best, Number(entry.distance)), Infinity)
    put('threat_close', Math.min(close.length, 4) / 4)
    put('threat_near', Math.min(near.length, 8) / 8)
    put('threat_closeness', Number.isFinite(nearest) ? 1 - Math.min(nearest, 12) / 12 : 0)
    put('threat_melee_count', Math.min(hostiles.filter(entry => mobBuckets(entry.name).melee).length, 4) / 4)
    put('threat_ranged_count', Math.min(hostiles.filter(entry => mobBuckets(entry.name).ranged).length, 4) / 4)
    put('threat_explosive_count', Math.min(hostiles.filter(entry => mobBuckets(entry.name).explosive).length, 2) / 2)
    if (close.length) put('hostiles_approaching', Number.isFinite(Number(context.closingCount))
      ? Math.min(Number(context.closingCount), 4) / 4
      : 1)
    else put('hostiles_approaching', 0)
  }

  const target = context.target
  if (target && Number.isFinite(Number(target.distance))) {
    const buckets = mobBuckets(target.name)
    put('target_is_melee', buckets.melee ? 1 : 0)
    put('target_is_ranged', buckets.ranged ? 1 : 0)
    put('target_is_explosive', buckets.explosive ? 1 : 0)
    put('target_never_engage', NEVER_ENGAGE.has(normaliseName(target)) ? 1 : 0)
    put('target_distance', 1 - Math.min(Number(target.distance), 6) / 6)
    const hp = Number(target.hp)
    const maxHp = Number(target.maxHp ?? target.max_hp)
    if (Number.isFinite(hp) && Number.isFinite(maxHp) && maxHp > 0) put('target_health', hp / maxHp)
  }

  const weapon = context.weapon
  if (weapon !== undefined) {
    const score = Number(weapon?.score)
    put('has_weapon', weapon ? 1 : 0)
    put('weapon_score', Number.isFinite(score) ? Math.min(score * 0.6, 150) / 150 : (weapon ? 0.5 : 0))
    const durability = Number(weapon?.durability)
    if (Number.isFinite(durability)) put('weapon_durability', durability)
  }
  if (Number.isFinite(Number(context.armorPoints))) put('armor_points', Number(context.armorPoints) / 20)
  if (context.hasShield !== undefined) put('has_shield', context.hasShield ? 1 : 0)

  if (context.inWater !== undefined) put('in_water', context.inWater ? 1 : 0)
  if (context.inLava !== undefined) put('in_lava', context.inLava ? 1 : 0)
  if (context.onGround !== undefined) put('on_ground', context.onGround ? 1 : 0)
  if (context.inCave !== undefined) put('in_cave', context.inCave ? 1 : 0)
  if (Number.isFinite(Number(context.lightLevel))) put('light_level', Number(context.lightLevel) / 15)
  if (context.skyExposed !== undefined) put('sky_exposed', context.skyExposed ? 1 : 0)
  if (context.blockedBehind !== undefined) put('blocked_behind', context.blockedBehind ? 1 : 0)

  const damage = context.damage || {}
  if (Number.isFinite(Number(damage.last3s))) put('damage_3s', Number(damage.last3s) / 20)
  if (Number.isFinite(Number(damage.last10s))) put('damage_10s', Number(damage.last10s) / 20)
  if (Number.isFinite(Number(damage.sinceMs))) put('time_since_damage', Math.min(Number(damage.sinceMs) / 10000, 1))
  if (Number.isFinite(Number(damage.last3s))) put('under_attack', Number(damage.last3s) > 0 ? 1 : 0)

  const escape = context.escape
  if (escape !== undefined) {
    put('escape_available', escape?.available === false ? 0 : 1)
    if (Number.isFinite(Number(escape?.distance))) put('escape_distance', Number(escape.distance) / 8)
  }

  const task = context.task
  if (task !== undefined) {
    put('task_active', task?.active ? 1 : 0)
    put('task_is_digging', task?.digging ? 1 : 0)
  }
  if (context.night !== undefined) put('night', context.night ? 1 : 0)

  const vector = []
  const mask = []
  for (const name of FEATURE_NAMES) {
    const available = known.has(name)
    vector.push(available ? clip01(values[name]) : 0)
    mask.push(available ? 1 : 0)
  }
  return { vector: vector.concat(mask), mask, values }
}

// ---------------------------------------------------------------------------
// Advisor
// ---------------------------------------------------------------------------

class CombatPolicy {
  constructor(options = {}) {
    this.enabled = options.enabled ?? parseEnabled(process.env[ENABLE_ENV])
    this.modelPath = options.modelPath || process.env[MODEL_ENV] || DEFAULT_MODEL_PATH
    this.minimumObservable = Number.isFinite(Number(options.minimumObservable))
      ? Number(options.minimumObservable)
      : MINIMUM_OBSERVABLE
    this.model = null
    this.loadError = null
    this.loadCategory = null
    this.stats = { advised: 0, retreats: 0, holdOffs: 0, fallbacks: 0, lastReason: null, forwardCalls: 0 }
    if (this.enabled) this.load()
  }

  load() {
    if (this.model) return this.model
    try {
      const parsed = JSON.parse(fs.readFileSync(this.modelPath, 'utf8'))
      const problem = validateModel(parsed)
      if (problem) {
        this.loadError = problem
        this.loadCategory = FALLBACK.bad_model
        return null
      }
      this.model = parsed
      return this.model
    } catch (error) {
      this.loadError = String(error?.message || error).slice(0, 160)
      this.loadCategory = FALLBACK.no_model
      return null
    }
  }

  forward(vector) {
    const model = this.model
    const layers = model.architecture
    let hidden = relu(linear(layers[0], vector.slice()))
    hidden = relu(linear(layers[1], hidden))
    hidden = relu(linear(layers[2], hidden))
    const logits = linear(layers[3], hidden)
    const damage = sigmoid(linear(layers[4], hidden)[0])
    for (const logit of logits) {
      if (!Number.isFinite(logit) || Math.abs(logit) > MAX_ABS_LOGIT) {
        const failure = new Error(`logit ${String(logit)}`)
        failure.category = FALLBACK.overflow
        throw failure
      }
    }
    if (!Number.isFinite(damage) || damage < 0 || damage > 1) {
      const failure = new Error(`damage ${String(damage)}`)
      failure.category = FALLBACK.overflow
      throw failure
    }
    const probabilities = softmax(logits)
    for (const probability of probabilities) {
      if (!Number.isFinite(probability) || probability < 0 || probability > 1) {
        const failure = new Error(`probability ${String(probability)}`)
        failure.category = FALLBACK.overflow
        throw failure
      }
    }
    let best = 0
    for (let index = 1; index < probabilities.length; index++) {
      if (probabilities[index] > probabilities[best]) best = index
    }
    return { action: ACTIONS[best], probabilities, damage, logits }
  }

  /**
   * Ask for an action.  Never throws; never returns an action it cannot justify.
   * @returns {{action: string|null, probabilities: number[]|null, damage: number|null,
   *            fallback: string|null, detail: string|null}}
   */
  advise(context) {
    const passthrough = (category, detail = null) => {
      if (category) this.recordFallback(category, detail)
      return {
        action: null,
        probabilities: null,
        damage: null,
        fallback: category || (this.enabled ? null : FALLBACK.disabled),
        detail
      }
    }
    if (!this.enabled) return passthrough(null)
    if (!this.model) {
      this.load()
      if (!this.model) return passthrough(this.loadCategory || FALLBACK.no_model, this.loadError)
    }
    try {
      const features = buildFeatures(context)
      const known = features.mask.reduce((total, bit) => total + bit, 0)
      // Refuse to advise on a context this thin.  The real-log evaluation showed
      // that a 12/40 observable vector is not enough to decide a fight, and a
      // confident answer from it would be worse than the rule.
      if (known < this.minimumObservable) {
        return passthrough(FALLBACK.insufficient_context,
          `${known}/${FEATURE_NAMES.length} features observable`)
      }
      if (!isFiniteVector(features.vector, this.model.spec.state_dim)) {
        return passthrough(FALLBACK.bad_input, 'feature vector shape mismatch')
      }
      this.stats.forwardCalls += 1
      const result = this.forward(features.vector)
      this.stats.advised += 1
      if (result.action === 'retreat') this.stats.retreats += 1
      if (result.action === 'keep_working') this.stats.holdOffs += 1
      return { ...result, fallback: null, detail: null }
    } catch (error) {
      return passthrough(error?.category || FALLBACK.error,
        String(error?.message || error).slice(0, 160))
    }
  }

  /**
   * Order rule-approved candidates by expected damage under "attack".
   *
   * Only a permutation is returned: the advisor can never add, drop or invent a
   * target.  A malformed or partial result falls back to the input order.
   */
  rank(context, candidates) {
    const list = Array.isArray(candidates) ? candidates : []
    const identity = { order: list.map((_, index) => index), fallback: null, detail: null }
    if (!this.enabled) return { ...identity, fallback: FALLBACK.disabled }
    if (list.length < 2) return identity
    if (!this.model) {
      this.load()
      if (!this.model) return { ...identity, fallback: this.loadCategory || FALLBACK.no_model, detail: this.loadError }
    }
    try {
      const scored = list.map((candidate, index) => {
        const advice = this.advise({ ...context, target: candidate?.entity ? targetContext(candidate) : candidate })
        if (!advice.action) return { index, score: null }
        // Prefer an attack whose predicted damage is low.  A retreat advice for a
        // specific target ranks it last.
        const score = advice.action === 'retreat' ? 1e6 : advice.damage
        return { index, score }
      })
      if (scored.some(entry => entry.score === null)) {
        return { ...identity, fallback: FALLBACK.bad_input, detail: 'advisor returned no action' }
      }
      const order = scored
        .slice()
        .sort((left, right) => (left.score - right.score) || (left.index - right.index))
        .map(entry => entry.index)
      return { order, fallback: null, detail: null }
    } catch (error) {
      this.recordFallback(FALLBACK.error, String(error?.message || error).slice(0, 160))
      return { ...identity, fallback: FALLBACK.error, detail: String(error?.message || error).slice(0, 160) }
    }
  }

  recordFallback(category, detail) {
    this.stats.fallbacks += 1
    this.stats.lastReason = detail ? `${category}: ${detail}` : category
  }

  status() {
    return {
      enabled: this.enabled,
      loaded: Boolean(this.model),
      model_path: this.modelPath,
      load_error: this.loadError,
      params: this.model?.parameters ?? null,
      format: this.model?.format ?? null,
      stats: { ...this.stats }
    }
  }
}

function targetContext(candidate) {
  const entity = candidate?.entity || {}
  return {
    name: normaliseName(entity),
    distance: candidate?.distance,
    hp: entity.health,
    maxHp: entity.maxHealth
  }
}

function createCombatPolicy(options = {}) {
  return new CombatPolicy(options)
}

module.exports = {
  ACTIONS,
  DEFAULT_MODEL_PATH,
  ENABLE_ENV,
  FALLBACK,
  FEATURE_NAMES,
  FORMAT,
  MINIMUM_OBSERVABLE,
  MODEL_ENV,
  NEVER_ENGAGE,
  buildFeatures,
  createCombatPolicy,
  normaliseName,
  parseEnabled,
  validateModel
}
