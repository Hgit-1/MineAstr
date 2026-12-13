'use strict'

const assert = require('node:assert/strict')
const test = require('node:test')
const {
  CAVE_STEP_LIMIT, DRY_DESCENT_LIMIT, HEALTH, LIMITS, LIMIT_BANDS, SAFETY_FLOOR, STAIR_DEPTH_LIMIT,
  hazardStop, healthTier, mayEnterCave, mayMine, mustLeaveCave, resolvedLimits
} = require('../survival-policy')

test('health tiers match the three recorded runs', () => {
  // Video 2 entered at 16/20 and left at 10/20; video 3 lost the run by
  // ignoring the same drop.
  assert.equal(healthTier(20), 'normal')
  assert.equal(healthTier(16), 'normal')
  assert.equal(healthTier(15.9), 'cautious')
  assert.equal(healthTier(12), 'cautious')
  assert.equal(healthTier(11.9), 'retreat')
  assert.equal(healthTier(8), 'retreat')
  assert.equal(healthTier(7.9), 'evacuate')
  assert.equal(healthTier(6), 'evacuate')
  assert.equal(healthTier(5.9), 'critical')
})

test('an unreadable health value is never treated as full health', () => {
  assert.equal(healthTier(undefined), 'unknown')
  assert.equal(healthTier(null), 'unknown')
  assert.equal(healthTier(Number.NaN), 'unknown')
  assert.equal(mayEnterCave(undefined), false)
  assert.equal(mayMine(undefined), false)
  assert.equal(mustLeaveCave(undefined), false)
})

test('cave entry needs a near-full bar and a cave is left under eight', () => {
  assert.equal(mayEnterCave(16), true)
  assert.equal(mayEnterCave(15), false)
  assert.equal(mustLeaveCave(8), false)
  assert.equal(mustLeaveCave(7), true)
})

test('the first matching hazard wins and low health outranks the rest', () => {
  assert.equal(hazardStop({ health: 9, lavaNear: true, waterNear: true }), 'low_health')
  assert.equal(hazardStop({ health: 20, lavaNear: true, waterNear: true, steepDrop: true }), 'lava_near')
  assert.equal(hazardStop({ health: 20, waterNear: true, steepDrop: true }), 'water_near')
  assert.equal(hazardStop({ health: 20, steepDrop: true, hostileNear: true }), 'steep_drop')
  assert.equal(hazardStop({ health: 20, hostileNear: true }), 'hostile_near')
  assert.equal(hazardStop({ health: 20 }), null)
})

test('the safety floor is fixed and the work budgets are configurable', () => {
  // The diagnostic's discipline rule: never assert `constant === literal`.
  // What matters is *which* limits may move and that the moving ones keep
  // their ordering, not that a number still equals the value it had yesterday.
  assert.equal(STAIR_DEPTH_LIMIT, SAFETY_FLOOR.STAIR_DEPTH_LIMIT,
    'the probe depth has a single safety-floor source')
  assert.equal(LIMITS.STAIR_DEPTH_LIMIT, undefined,
    'the probe depth is not a work budget and must not be tunable')
  assert.deepEqual(Object.keys(SAFETY_FLOOR), ['STAIR_DEPTH_LIMIT'],
    'the safety floor is the probe depth and nothing else')

  // Every work budget is a positive integer inside its documented band.
  for (const [name, band] of Object.entries(LIMIT_BANDS)) {
    assert.ok(Number.isInteger(LIMITS[name]), `${name} is an integer`);
    assert.ok(LIMITS[name] >= band[0] && LIMITS[name] <= band[1],
      `${name}=${LIMITS[name]} must sit inside ${band.join('..')}`)
  }
  // A blind local probe yields to exploration without committing to an iron
  // altitude. Its site-wide cap cannot be renewed by scheduling another batch.
  assert.ok(LIMITS.IRON_PROBE_STEPS <= 8)
  assert.ok(LIMITS.DRY_DESCENT_LIMIT <= LIMITS.IRON_PROBE_STEPS)
  assert.ok(LIMITS.IRON_PROBE_STEPS < LIMITS.SHAFT_ROUTE_LIMIT)
})

test('the health tiers are the safety floor and never move', () => {
  // These are the only numbers that cannot be raised: crossing them costs
  // health, which is irreversible. Assert the ordering that makes the tiers
  // meaningful rather than the literals.
  assert.ok(HEALTH.critical < HEALTH.leaveCave)
  assert.ok(HEALTH.leaveCave < HEALTH.stopMining)
  assert.ok(HEALTH.stopMining < HEALTH.enterCave)
  assert.ok(HEALTH.enterCave <= 20, 'the cave bar is inside a full health bar')
})

test('a configured limit is honoured and clamped, never unbounded', () => {
  const wider = resolvedLimits({ DRY_DESCENT_LIMIT: 64, CAVE_STEP_LIMIT: 40 })
  const narrower = resolvedLimits({ DRY_DESCENT_LIMIT: 8, CAVE_STEP_LIMIT: 6 })
  // Ordering, not equality: a larger budget never reaches less deep.
  assert.ok(wider.DRY_DESCENT_LIMIT >= narrower.DRY_DESCENT_LIMIT)
  assert.ok(wider.CAVE_STEP_LIMIT >= narrower.CAVE_STEP_LIMIT)
  // Out-of-band values are clamped into the band instead of disabling the cap.
  assert.equal(resolvedLimits({ DRY_DESCENT_LIMIT: 1 }).DRY_DESCENT_LIMIT, LIMIT_BANDS.DRY_DESCENT_LIMIT[0])
  assert.equal(resolvedLimits({ DRY_DESCENT_LIMIT: 9999 }).DRY_DESCENT_LIMIT, LIMIT_BANDS.DRY_DESCENT_LIMIT[1])
  // Safety floors are not exposed as overridable keys at all.
  assert.equal(resolvedLimits({ STAIR_DEPTH_LIMIT: 99 }).STAIR_DEPTH_LIMIT, undefined)
})
