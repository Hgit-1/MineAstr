'use strict'

// Executable rules extracted from three first-person recordings of an empty
// inventory -> iron pickaxe run. Every threshold below is a number the footage
// actually showed: the operators stopped cutting at four steps, refused to
// enter a cave below a near-full bar, and left a cave when the bar dropped
// under half. Keeping them in one module means the stair, cave and descent
// actions cannot drift apart.
//
// ---------------------------------------------------------------------------
// Limits are split into two kinds, and the distinction is the whole point of
// this file (see docs/lock-and-ai-tradeoff.md §5):
//
//   * SAFETY FLOOR  - crossing it causes irreversible loss (health, lava, a
//     lost shaft). These values are never raised at runtime; the environment
//     can only make them *stricter*.
//   * WORK BUDGET   - a historical patch sized for one observed failure. These
//     start from measured data but may be raised per deployment, and every one
//     of them has a documented reason to grow.
//
// Finding exposed iron does not require reaching a particular altitude. The
// per-site probe budget counts work, including across action boundaries;
// the larger route limit reserves room to walk a real passage and return.
// ---------------------------------------------------------------------------

const HEALTH = {
  // Video 2 enters a cave at 16/20 and leaves at 10/20; video 3 lost the run
  // by ignoring the same signal.
  enterCave: 16,
  // Below this the operator stopped mining and only walked.
  stopMining: 12,
  // Below this the operator took the shortest known route out of the cave.
  leaveCave: 8,
  // Self-care takes over completely.
  critical: 6
}

// SAFETY FLOOR. Video 1 dug three to four steps and stopped on the fourth with
// no stone; that is the probe depth for the soil staircase, not a shaft limit.
const STAIR_DEPTH_LIMIT = 4

// Salt for the limits object. Values are the *defaults* measured in the
// recordings; the environment may override each WORK BUDGET entry, and the
// overrides are clamped to a band that still keeps the action terminating.
const LIMITS = {
  // Budgets in *physical steps*, never a preferred Y. A blind search on
  // jungle terrain consumed an entire stone pick without finding ore. Yield
  // quickly, even when the same probe is dispatched in more than one batch.
  DRY_DESCENT_LIMIT: 8,
  IRON_PROBE_STEPS: 8,
  // New, actually occupied cells per inspection. Backtracking and failed edges
  // cost time, not exploration distance. At the boundary yield to the planner.
  CAVE_STEP_LIMIT: 128,
  // WORK BUDGET. An emergency ascent must cover shaft depth plus margin; the
  // 25-step shaft in round 55 exactly equalled the old 24.
  EMERGENCY_ASCENT_LIMIT: 96,
  // Backstop for bounded route storage (or an explicit operator override),
  // not the normal exit condition. Reserve actual wall time for the walk out.
  CAVE_INSPECTION_LIMIT: 1024,
  CAVE_ROUTE_SECONDS: 300,
  // WORK BUDGET. A shaft records one point per tread. 72 points is ~70 blocks of
  // depth; the deployed 24 ended descents still inside the stone band (round 55).
  SHAFT_ROUTE_LIMIT: 72,
  // WORK BUDGET. Wall clock for one complete cave-search attempt: the sector
  // relocation walk, the mouth lattice scan, and the approach to a mouth.
  //
  // The recorded spread of a *working* scan is 0.5-17 s, so 20 s is above every
  // normal attempt and only bites a pathological one. That is the point: round
  // 089's attempt #6 lasted 362.88 s and consumed a whole round, and the
  // plugin's total search clock (`CAVE_SEARCH_SECONDS`, 25 s) is only charged
  // at settlement - i.e. after the blocking attempt has already returned. A
  // per-attempt cap is the only thing that turns that tail risk into a bounded
  // cost, and it is what makes "two attempts then dig" true in wall-clock terms
  // rather than in attempt-count terms.
  //
  // Enforced between navigation calls (the navigator's physically plausible
  // floor for the leg can exceed the remaining time). Stepping through a mouth
  // that was already reached is exempt: that entrance is proven, and charging
  // the last 1-2 blocks would throw away a real cave.
  CAVE_SCAN_SECONDS: 20
}

// ENVIRONMENT OVERRIDES. Only WORK BUDGET entries are overridable, and only in
// the direction that keeps the action finite. A safety floor has no override.
const LIMIT_BANDS = {
  DRY_DESCENT_LIMIT: [1, 128],
  IRON_PROBE_STEPS: [1, 72],
  CAVE_STEP_LIMIT: [4, 512],
  EMERGENCY_ASCENT_LIMIT: [8, 320],
  CAVE_INSPECTION_LIMIT: [8, 1024],
  CAVE_ROUTE_SECONDS: [30, 900],
  SHAFT_ROUTE_LIMIT: [8, 512],
  // A cave scan is a work budget, not a safety rule: it can be widened, but the
  // floor keeps it above the 0.5-17 s a working scan actually costs.
  CAVE_SCAN_SECONDS: [5, 120]
}

function limitFromEnv(name, fallback) {
  const band = LIMIT_BANDS[name]
  if (!band) return fallback
  // Both a generic prefix and a per-key name are accepted so a deployment can
  // pin just one budget without spelling out every other one.
  const raw = process.env[`MINEASTR_SURVIVAL_${name}`] ?? process.env.MINEASTR_SURVIVAL_LIMITS
  const parsed = Number.parseInt(String(raw ?? ''), 10)
  if (!Number.isFinite(parsed)) return fallback
  return Math.max(band[0], Math.min(band[1], parsed))
}

function resolvedLimits(overrides = {}) {
  const limits = { ...LIMITS }
  for (const name of Object.keys(LIMIT_BANDS)) {
    limits[name] = limitFromEnv(name, limits[name])
  }
  // Explicit call-site overrides win over the environment: tests and a future
  // config file both go through here.
  for (const [name, value] of Object.entries(overrides || {})) {
    const band = LIMIT_BANDS[name]
    const parsed = Number(value)
    if (!band || !Number.isFinite(parsed)) continue
    limits[name] = Math.max(band[0], Math.min(band[1], Math.round(parsed)))
  }
  return limits
}

// Backwards-compatible named exports. They are the *defaults*; callers that
// want the configured value must ask `resolvedLimits()`.
const DRY_DESCENT_LIMIT = LIMITS.DRY_DESCENT_LIMIT
const CAVE_STEP_LIMIT = LIMITS.CAVE_STEP_LIMIT
const EMERGENCY_ASCENT_LIMIT = LIMITS.EMERGENCY_ASCENT_LIMIT

function healthTier(health) {
  // Only a real number is a reading. null/undefined/NaN are "unknown", not 0.
  if (health == null || typeof health === 'boolean') return 'unknown'
  const value = Number(health)
  if (!Number.isFinite(value)) return 'unknown'
  if (value < HEALTH.critical) return 'critical'
  if (value < HEALTH.leaveCave) return 'evacuate'
  if (value < HEALTH.stopMining) return 'retreat'
  if (value < HEALTH.enterCave) return 'cautious'
  return 'normal'
}

function mayEnterCave(health) {
  if (health == null || typeof health === 'boolean') return false
  const value = Number(health)
  return Number.isFinite(value) && value >= HEALTH.enterCave
}

function mayMine(health) {
  if (health == null || typeof health === 'boolean') return false
  const value = Number(health)
  // An unreadable health value must not be treated as full health.
  return Number.isFinite(value) && value >= HEALTH.stopMining
}

function mustLeaveCave(health) {
  if (health == null || typeof health === 'boolean') return false
  const value = Number(health)
  return Number.isFinite(value) && value < HEALTH.leaveCave
}

// One ordered decision instead of three independent ifs: the first matching
// reason wins, exactly like the operator's "stop everything and back out".
function hazardStop(facts = {}) {
  const health = Number(facts.health)
  if (Number.isFinite(health) && health < HEALTH.stopMining) return 'low_health'
  if (facts.lavaNear) return 'lava_near'
  if (facts.waterNear) return 'water_near'
  if (facts.steepDrop) return 'steep_drop'
  if (facts.hostileNear) return 'hostile_near'
  return null
}

// A stop reason is a real outcome: the caller must retreat, not pretend the
// shaft is usable.
const HAZARD_STOPS = new Set(['low_health', 'lava_near', 'water_near', 'steep_drop', 'hostile_near'])

// Failures that mean "this site is spent" rather than "the action crashed".
const SITE_FAILURES = new Set(['depth_limit', 'sand_below', 'no_safe_cut'])

module.exports = {
  CAVE_STEP_LIMIT,
  DRY_DESCENT_LIMIT,
  EMERGENCY_ASCENT_LIMIT,
  HAZARD_STOPS,
  HEALTH,
  LIMITS,
  LIMIT_BANDS,
  SAFETY_FLOOR: Object.freeze({ STAIR_DEPTH_LIMIT }),
  SITE_FAILURES,
  STAIR_DEPTH_LIMIT,
  hazardStop,
  healthTier,
  mayEnterCave,
  mayMine,
  mustLeaveCave,
  resolvedLimits
}