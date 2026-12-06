'use strict'

// Tests for the learned PVE advisor and its wiring into combat.js.
//
// The contract under test is narrow and, deliberately, mostly about *refusal*:
//   1. with the switch off there is zero model work (no file read, no forward),
//   2. a model retreat advice is honoured,
//   3. a model attack advice is still overridden by a hard rule,
//   4. every malformed model fails closed to the rule.

const assert = require('node:assert/strict')
const fs = require('node:fs')
const nodePath = require('node:path')
const test = require('node:test')
const { Vec3 } = require('vec3')

const {
  ACTIONS,
  DEFAULT_MODEL_PATH,
  FEATURE_NAMES,
  FALLBACK,
  buildFeatures,
  createCombatPolicy,
  parseEnabled,
  validateModel
} = require('../policy-combat')
const { createCombatController, selectCombatTargets } = require('../combat')

const MODEL_PATH = DEFAULT_MODEL_PATH
const PARITY_PATH = nodePath.join(__dirname, '..', 'models', 'pve-combat.parity.json')
const hasModel = fs.existsSync(MODEL_PATH)
const parity = fs.existsSync(PARITY_PATH) ? JSON.parse(fs.readFileSync(PARITY_PATH, 'utf8')) : null

function entity(id, name, x, health = 20, maxHealth = 20) {
  return {
    id, name, type: 'mob', entityType: id, height: 1.8,
    position: new Vec3(x, 64, 0), health, maxHealth
  }
}

function fakeBot(entities = {}, overrides = {}) {
  const attacks = []
  const bot = {
    entity: { id: 1, position: new Vec3(0, 64, 0), onGround: true },
    entities,
    health: 20,
    food: 20,
    heldItem: null,
    registry: { entities: {} },
    inventory: { items: () => [] },
    equip: async item => { bot.heldItem = item },
    lookAt: async () => {},
    attack: target => { attacks.push(target) },
    ...overrides
  }
  return { bot, attacks }
}

// A counting fake advisor: proves whether the wiring called the model at all.
function countingPolicy(action, damage = 0.1) {
  const calls = { advise: 0, rank: 0, loaded: 0 }
  return {
    calls,
    enabled: true,
    load() { calls.loaded += 1; return {} },
    advise() {
      calls.advise += 1
      return { action, probabilities: [0.1, 0.8, 0.1], damage, fallback: null, detail: null }
    },
    rank(context, candidates) {
      calls.rank += 1
      return { order: candidates.map((_, index) => index), fallback: null, detail: null }
    },
    status() { return { enabled: true } }
  }
}

// ---------------------------------------------------------------------------
// 1. Switch off -> zero model calls
// ---------------------------------------------------------------------------

const FULL_CONTEXT = Object.freeze({
  health: 18, food: 16, hostiles: [{ name: 'zombie', distance: 3 }],
  target: { name: 'zombie', distance: 3, hp: 20, maxHp: 20 },
  weapon: { score: 130, durability: 0.9 }, armorPoints: 7, hasShield: false,
  inWater: false, inLava: false, onGround: true, inCave: true, lightLevel: 2,
  skyExposed: false, blockedBehind: false,
  damage: { last3s: 0, last10s: 0, sinceMs: 8000 },
  escape: { available: true, distance: 7 },
  task: { active: true, digging: false }, night: false
})

function context(overrides = {}) {
  return { ...FULL_CONTEXT, ...overrides }
}

test('with the switch unset, the controller never constructs or calls the model', async () => {
  const { bot, attacks } = fakeBot({ 2: entity(2, 'zombie', 2) })
  let factoryCalls = 0
  const controller = createCombatController(bot, {
    tickMilliseconds: 10_000,
    policyEnv: '',                      // MINEASTR_COMBAT_MODEL unset
    policyFactory: () => { factoryCalls += 1; return require('../policy-combat') }
  })
  await controller.tick(1000)
  // Fighting happened normally through the rule path.
  assert.equal(attacks.length, 1)
  assert.equal(factoryCalls, 0, 'the model module must not even be required')
  assert.equal(controller.status().policy, null)
  controller.stop()
})

test('switch off means advise/rank are never called and behaviour equals the rule', async () => {
  const { bot } = fakeBot({ 2: entity(2, 'zombie', 2) })
  const policy = countingPolicy('retreat')
  policy.enabled = false
  const controller = createCombatController(bot, {
    tickMilliseconds: 10_000, policy, policyEnv: '1'
  })
  await controller.tick(1000)
  assert.equal(policy.calls.advise, 0)
  assert.equal(policy.calls.rank, 0)
  assert.equal(controller.status().danger_events, 0, 'rule path attacked, no retreat requested')
  controller.stop()
})

test('parseEnabled matches the documented truthy spellings', () => {
  for (const value of ['1', 'true', 'YES', 'on', 'model']) assert.equal(parseEnabled(value), true)
  for (const value of ['', '0', 'false', 'no', 'off', 'disabled', undefined, null]) {
    assert.equal(parseEnabled(value), false)
  }
})

// ---------------------------------------------------------------------------
// 2. A model retreat advice is honoured
// ---------------------------------------------------------------------------

test('a model retreat advice stops the attack and raises a danger event', async () => {
  const { bot, attacks } = fakeBot({ 2: entity(2, 'zombie', 2) })
  const dangers = []
  const events = []
  const policy = countingPolicy('retreat', 0.9)
  const controller = createCombatController(bot, {
    tickMilliseconds: 10_000,
    policy,
    policyEnv: '1',
    emit: event => events.push(event),
    onDanger: (threat, reason) => dangers.push({ name: threat.name, reason })
  })
  await controller.tick(1000)
  assert.equal(policy.calls.advise, 1, 'the advisor was consulted exactly once')
  assert.equal(attacks.length, 0, 'no attack when the advisor says retreat')
  assert.deepEqual(dangers, [{ name: 'zombie', reason: 'policy_retreat' }])
  assert.equal(controller.status().last_danger.reason, 'policy_retreat')
  const advice = events.find(event => event.type === 'combat_policy_advice')
  assert.equal(advice.action, 'retreat')
  controller.stop()
})

test('a model keep_working advice halts the fight without raising a retreat', async () => {
  const { bot, attacks } = fakeBot({ 2: entity(2, 'zombie', 2) })
  const dangers = []
  const controller = createCombatController(bot, {
    tickMilliseconds: 10_000, policy: countingPolicy('keep_working'), policyEnv: '1',
    onDanger: (threat, reason) => dangers.push(reason)
  })
  await controller.tick(1000)
  assert.equal(attacks.length, 0)
  assert.deepEqual(dangers, [])
  controller.stop()
})

// ---------------------------------------------------------------------------
// 3. A hard rule beats a model attack advice
// ---------------------------------------------------------------------------

test('low health still forces a retreat even when the model says attack', async () => {
  const { bot, attacks } = fakeBot({ 2: entity(2, 'zombie', 2) }, { health: 7 })
  const policy = countingPolicy('attack')
  const dangers = []
  const controller = createCombatController(bot, {
    tickMilliseconds: 10_000, policy, policyEnv: '1',
    onDanger: (threat, reason) => dangers.push(reason)
  })
  await controller.tick(1000)
  assert.equal(policy.calls.advise, 0, 'the floor runs before the advisor is consulted')
  assert.equal(attacks.length, 0)
  assert.deepEqual(dangers, ['low_health'])
  controller.stop()
})

test('a creeper in range forces a retreat even when the model says attack', async () => {
  const { bot, attacks } = fakeBot({ 2: entity(2, 'zombie', 2), 3: entity(3, 'creeper', 3) })
  const policy = countingPolicy('attack')
  const dangers = []
  const controller = createCombatController(bot, {
    tickMilliseconds: 10_000, policy, policyEnv: '1',
    onDanger: (threat, reason) => dangers.push(reason)
  })
  await controller.tick(1000)
  assert.equal(policy.calls.advise, 0)
  assert.equal(attacks.length, 0)
  assert.deepEqual(dangers, ['dangerous_target'])
  controller.stop()
})

test('a caller-supplied hard rule forces a retreat even when the model says attack', async () => {
  const { bot, attacks } = fakeBot({ 2: entity(2, 'zombie', 2) })
  const policy = countingPolicy('attack')
  const dangers = []
  const controller = createCombatController(bot, {
    tickMilliseconds: 10_000, policy, policyEnv: '1',
    shouldRetreatAdvisory: () => true,
    onDanger: (threat, reason) => dangers.push(reason)
  })
  await controller.tick(1000)
  assert.equal(policy.calls.advise, 0)
  assert.equal(attacks.length, 0)
  assert.deepEqual(dangers, ['hard_rule'])
  controller.stop()
})

test('fighting while swimming is refused regardless of the model', async () => {
  const { bot, attacks } = fakeBot({ 2: entity(2, 'zombie', 2) })
  bot.entity.isInWater = true
  const dangers = []
  const controller = createCombatController(bot, {
    tickMilliseconds: 10_000, policy: countingPolicy('attack'), policyEnv: '1',
    onDanger: (threat, reason) => dangers.push(reason)
  })
  await controller.tick(1000)
  assert.equal(attacks.length, 0)
  assert.deepEqual(dangers, ['water'])
  controller.stop()
})

test('a thin context is refused instead of answered confidently', () => {
  const policy = createCombatPolicy({ enabled: true, modelPath: MODEL_PATH })
  if (!policy.model) return
  // Health alone: 4 of 40 features.  The advisor must not guess.
  const advice = policy.advise({ health: 20 })
  assert.equal(advice.action, null)
  assert.equal(advice.fallback, FALLBACK.insufficient_context)
  assert.equal(policy.stats.forwardCalls, 0, 'no forward pass on a context it cannot judge')
})

test('a context with enough observables is answered', () => {
  const policy = createCombatPolicy({ enabled: true, modelPath: MODEL_PATH })
  if (!policy.model) return
  const advice = policy.advise(context())
  assert.equal(advice.fallback, null)
  assert.equal(ACTIONS.includes(advice.action), true)
  assert.equal(policy.stats.forwardCalls, 1)
})

// ---------------------------------------------------------------------------
// 4. Model faults fall back to the rule
// ---------------------------------------------------------------------------

test('a throwing advisor falls back to the rule path and reports the reason', async () => {
  const { bot, attacks } = fakeBot({ 2: entity(2, 'zombie', 2) })
  const events = []
  const broken = {
    enabled: true,
    advise() { throw new Error('boom') },
    rank() { throw new Error('boom') },
    status() { return {} }
  }
  const controller = createCombatController(bot, {
    tickMilliseconds: 10_000, policy: broken, policyEnv: '1',
    emit: event => events.push(event)
  })
  await controller.tick(1000)
  assert.equal(attacks.length, 1, 'the rule still attacks')
  const advice = events.find(event => event.type === 'combat_policy_advice')
  assert.equal(advice.action, null)
  assert.equal(advice.fallback, 'advisor_error')
  controller.stop()
})

test('a null advice (missing model) leaves the rule in charge', async () => {
  const { bot, attacks } = fakeBot({ 2: entity(2, 'zombie', 2) })
  const policy = {
    enabled: true,
    advise: () => ({ action: null, probabilities: null, damage: null,
      fallback: FALLBACK.no_model, detail: 'missing' }),
    rank: () => ({ order: [0], fallback: FALLBACK.no_model, detail: 'missing' }),
    status: () => ({})
  }
  const controller = createCombatController(bot, {
    tickMilliseconds: 10_000, policy, policyEnv: '1'
  })
  await controller.tick(1000)
  assert.equal(attacks.length, 1)
  controller.stop()
})

test('a broken checkpoint file fails closed at load time', () => {
  const directory = fs.mkdtempSync(nodePath.join(require('node:os').tmpdir(), 'mineastr-pve-'))
  const path = nodePath.join(directory, 'bad.json')
  fs.writeFileSync(path, JSON.stringify({ format: 'nope' }))
  const policy = createCombatPolicy({ enabled: true, modelPath: path })
  assert.equal(policy.model, null)
  assert.equal(policy.loadCategory, FALLBACK.bad_model)
  const advice = policy.advise({ health: 20 })
  assert.equal(advice.action, null)
  assert.equal(advice.fallback, FALLBACK.bad_model)
  assert.equal(policy.stats.forwardCalls, 0, 'no forward pass on an invalid model')
  fs.rmSync(directory, { recursive: true, force: true })
})

test('a missing checkpoint file is a clean fallback, not a crash', () => {
  const policy = createCombatPolicy({ enabled: true, modelPath: '/nonexistent/pve.json' })
  assert.equal(policy.model, null)
  assert.equal(policy.loadCategory, FALLBACK.no_model)
  const advice = policy.advise({ health: 20, target: { name: 'zombie', distance: 2 } })
  assert.equal(advice.action, null)
  assert.equal(advice.fallback, FALLBACK.no_model)
})

test('out-of-range logits are rejected as a fallback', () => {
  const policy = createCombatPolicy({ enabled: true, modelPath: MODEL_PATH })
  if (!policy.model) return // no shipped model in this checkout
  // Corrupt one action-head row far beyond the sanity bound.
  policy.model.architecture[3].weight[0] = policy.model.architecture[3].weight[0].map(() => 1e7)
  const advice = policy.advise(context())
  assert.equal(advice.action, null)
  assert.equal(advice.fallback, FALLBACK.overflow)
})

test('a feature-order mismatch refuses to load', { skip: !hasModel }, () => {
  const model = JSON.parse(fs.readFileSync(MODEL_PATH, 'utf8'))
  const broken = JSON.parse(JSON.stringify(model))
  broken.spec.feature_names = [...broken.spec.feature_names].reverse()
  assert.match(validateModel(broken), /order mismatch/)
  assert.equal(validateModel(model), null)
})

// ---------------------------------------------------------------------------
// 5. Features, ranking, and Python/JS numerical parity
// ---------------------------------------------------------------------------

test('buildFeatures emits the frozen width and masks what it cannot see', () => {
  const sparse = buildFeatures({ health: 18 })
  assert.equal(sparse.vector.length, FEATURE_NAMES.length * 2)
  assert.equal(sparse.mask.length, FEATURE_NAMES.length)
  assert.equal(sparse.mask[FEATURE_NAMES.indexOf('health')], 1)
  assert.equal(sparse.mask[FEATURE_NAMES.indexOf('in_water')], 0, 'unobserved terrain stays masked')
  assert.equal(sparse.vector[FEATURE_NAMES.indexOf('in_water')], 0)

  const full = buildFeatures({
    health: 18, food: 12, hostiles: [{ name: 'zombie', distance: 3 }],
    target: { name: 'skeleton', distance: 4, hp: 10, maxHp: 20 },
    weapon: { score: 130, durability: 0.5 }, armorPoints: 7, hasShield: false,
    inWater: false, inLava: false, onGround: true, inCave: true, lightLevel: 4,
    skyExposed: false, blockedBehind: false,
    damage: { last3s: 2, last10s: 6, sinceMs: 1000 },
    escape: { available: true, distance: 6 },
    task: { active: true, digging: true }, night: true
  })
  assert.equal(full.mask.every(bit => bit === 1), true, 'a full runtime context is fully observed')
  for (const value of full.vector) {
    assert.equal(Number.isFinite(value), true)
    assert.equal(value >= 0 && value <= 1, true)
  }
})

test('every feature value is inside [0,1] even for absurd inputs', () => {
  const features = buildFeatures({
    health: 999, food: -5, hostiles: Array.from({ length: 40 }, (_, index) => ({ name: 'zombie', distance: index })),
    target: { name: 'zombie', distance: 1e9, hp: 1e9, maxHp: 1 }, weapon: { score: 1e9, durability: -4 },
    armorPoints: 1e9, lightLevel: 1e9, damage: { last3s: 1e9, last10s: 1e9, sinceMs: 1e9 },
    escape: { available: true, distance: 1e9 }
  })
  for (const value of features.vector) assert.equal(value >= 0 && value <= 1, true)
})

test('ranking returns a permutation of the rule candidates only', () => {
  const policy = createCombatPolicy({ enabled: true, modelPath: MODEL_PATH })
  if (!policy.model) return
  const candidates = [
    { entity: entity(2, 'zombie', 1.5), distance: 1.5 },
    { entity: entity(3, 'skeleton', 2.5), distance: 2.5 },
    { entity: entity(4, 'husk', 4.0), distance: 4.0 }
  ]
  const context = {
    health: 20, food: 20, hostiles: candidates.map(c => ({ name: c.entity.name, distance: c.distance })),
    weapon: { score: 130, durability: 0.9 }, armorPoints: 7, hasShield: false,
    inWater: false, inLava: false, onGround: true, inCave: true, lightLevel: 2,
    skyExposed: false, blockedBehind: false,
    damage: { last3s: 0, last10s: 0, sinceMs: 8000 },
    escape: { available: true, distance: 7 },
    task: { active: true, digging: false }, night: false
  }
  const ranking = policy.rank(context, candidates)
  assert.equal(ranking.fallback, null)
  assert.deepEqual([...ranking.order].sort(), [0, 1, 2], 'a full permutation of the input')
  const ids = ranking.order.map(index => candidates[index].entity.id)
  assert.equal(new Set(ids).size, 3, 'no candidate invented or duplicated')
})

test('the rule candidate list is what the advisor may re-order', () => {  const { bot } = fakeBot({
    2: entity(2, 'zombie', 3.5),
    3: entity(3, 'skeleton', 1.2),
    4: entity(4, 'creeper', 9.0)
  })
  const ordered = selectCombatTargets(bot, { radius: 6 })
  assert.deepEqual(ordered.map(candidate => candidate.entity.name), ['skeleton', 'zombie'],
    'nearest first, and the creeper is never a candidate')
})

test('JS forward matches the exported Python reference', { skip: !hasModel || !parity }, () => {
  const policy = createCombatPolicy({ enabled: true, modelPath: MODEL_PATH })
  assert.equal(policy.model !== null, true)
  assert.equal(parity.fixtures.length > 0, true)
  for (const fixture of parity.fixtures) {
    const vector = [...fixture.features, ...fixture.mask]
    const result = policy.forward(vector)
    for (let index = 0; index < ACTIONS.length; index++) {
      assert.ok(Math.abs(result.probabilities[index] - fixture.reference.probabilities[index]) < 1e-5,
        `probability ${index} drifted: ${result.probabilities[index]} vs ${fixture.reference.probabilities[index]}`)
    }
    assert.ok(Math.abs(result.damage - fixture.reference.damage) < 1e-5, 'damage head drifted')
    assert.equal(result.action, fixture.reference.action)
  }
})

test('a shipped checkpoint fits the parameter budget and the safety denylist', { skip: !hasModel }, () => {
  const model = JSON.parse(fs.readFileSync(MODEL_PATH, 'utf8'))
  assert.equal(model.parameters < 50_000, true)
  assert.deepEqual(model.spec.actions, ACTIONS)
  // The advisor must agree with combat.js about what may never be attacked.
  const { NEVER_AUTO_ENGAGE } = require('../combat')
  for (const name of model.spec.never_engage) {
    assert.equal(NEVER_AUTO_ENGAGE.has(name), true, `${name} missing from combat.js denylist`)
  }
})
