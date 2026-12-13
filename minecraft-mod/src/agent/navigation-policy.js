'use strict'

const { Vec3 } = require('vec3')
const { structureVetoKnown, vetoThreshold } = require('./structure-veto')

// Glow-berry cave vines are climbable only when the server tags them so.
const CLIMBABLE = /^(?:ladder|vine|scaffolding|(?:weeping|twisting)_vines(?:_plant)?)$/
const FALLING = /^(?:sand|red_sand|gravel|\w+_concrete_powder|anvil|chipped_anvil|damaged_anvil)$/
const DECORATION = /^(?:air|cave_air|void_air|short_grass|tall_grass|fern|large_fern|dead_bush)$/
const bareName = block => String(block?.name || '').split(':').at(-1)

function isClimbable(block, known) {
  return known?.climbable ?? block?.serverClimbable ?? CLIMBABLE.test(bareName(block))
}

function terrainCell(block, known) {
  if (!block?.name) return { loaded: false }
  const name = bareName(block)
  const hazard = Boolean(known?.hazard || block.serverHazard || hazardName(block))
  const climbable = !hazard && isClimbable(block, known)
  const shapes = known?.collision === false ? [] : known?.collision === true
    ? (known.collision_boxes?.length ? known.collision_boxes : [[0, 0, 0, 1, 1, 1]]) : block.shapes
  const boxes = shapes?.filter(([x0, , z0, x1, , z1]) => x0 < .8 && x1 > .2 && z0 < .8 && z1 > .2)
  const layers = Number(block.getProperties?.()?.layers)
  const top = boxes?.length ? Math.max(...boxes.map(box => box[4]))
    : shapes ? 0 : block.boundingBox === 'block' ? 1 : 0
  const stableTop = boxes?.some(([x0, , z0, x1, y1, z1]) =>
    x0 <= .2 && x1 >= .8 && z0 <= .2 && z1 >= .8 && y1 === top) ?? !shapes
  const thin = !hazard && (name === 'snow' && layers === 1 || /(?:^|_)carpet$/.test(name) && top <= .125)
    && !(known?.collision === true && top > .125)
  return { loaded: true, hazard, climbable, thin, falling: FALLING.test(name), leaf: known?.leaf || isLeafLike(block),
    clear: !hazard && !thin && (shapes ? top === 0 : block.boundingBox === 'empty' || DECORATION.test(name)),
    support: !hazard && !climbable && !thin && stableTop && top > 0 && top <= 1,
    fullHeight: stableTop && top === 1 }
}

function terrainStandingState(bot, position, { isForbidden, awarenessAt } = {}) {
  const p = new Vec3(position.x, position.y, position.z)
  const points = [p, p.offset(0, 1, 0), p.offset(0, -1, 0)]
  if (points.some(q => isForbidden?.(q))) return 'invalid'
  const [feet, head, floor] = points.map(q => terrainCell(rawBlockAt(bot, q), awarenessAt?.(q)))
  if (![feet, head, floor].every(cell => cell.loaded)) return 'unknown'
  if (!(feet.clear || feet.thin) || !head.clear || !floor.support || (feet.thin && !floor.fullHeight)) return 'invalid'
  if (floor.falling) {
    // Naturally generated dunes often have several sand layers. The stack is
    // usable for standing only when a loaded, stable bearing is verified.
    for (let depth = 2; depth <= 9; depth++) {
      const base = p.offset(0, -depth, 0)
      if (isForbidden?.(base)) return 'invalid'
      const bearing = terrainCell(rawBlockAt(bot, base), awarenessAt?.(base))
      if (!bearing.loaded) return 'unknown'
      if (!bearing.support || !bearing.fullHeight) return 'invalid'
      if (!bearing.falling) return 'valid'
    }
    return 'invalid'
  }
  return 'valid'
}

// Item coordinates describe the item, not a possible position for the Bot's feet.
// Along an ore face the item can be at head height or just past the edge of
// the only dry stance. Keep contact goals distinct from relaxed walk goals.
function pickupContact(feet, item) {
  return Math.abs(feet.x - item.x) <= .9 && Math.abs(feet.z - item.z) <= .9
    && item.y >= feet.y - .2 && item.y <= feet.y + 1.65
}

function dryPickupStances(bot, item, options) {
  const start = bot.entity.position.floored(), drop = item.floored()
  const sites = []
  for (const dy of [0, -1]) for (let dx = -1; dx <= 1; dx++) for (let dz = -1; dz <= 1; dz++) {
    const p = drop.offset(dx, dy, dz)
    if ((!options.allowLowerWalk && p.y < start.y - 1) || p.equals(start) || !pickupContact(p.offset(.5, 0, .5), item)) continue
    const column = [p.offset(0, -1, 0), p, p.offset(0, 1, 0)]
    const blocks = column.map(q => rawBlockAt(bot, q))
    if (blocks.some(terrainLiquid)) continue
    const floor = terrainCell(blocks[0], options.awarenessAt?.(column[0]))
    if (!floor.fullHeight || floor.falling || floor.leaf) continue
    if (terrainStandingState(bot, p, options) === 'valid') sites.push(p)
  }
  return sites
}

// Prefer locally usable station sites over distant visible air above terrain.
// The server still checks visibility, permission, reach, floor and occupancy.
function nearbyStationSites(bot, eye, options = {}) {
  const feet = bot.entity.position
  const center = feet.floored()
  const sites = []
  for (const dy of [0, -1, 1]) for (let dx = -3; dx <= 3; dx++) for (let dz = -3; dz <= 3; dz++) {
    const point = center.offset(dx, dy, dz)
    const floor = point.offset(0, -1, 0)
    if (options.isForbidden?.(point) || options.isForbidden?.(floor)) continue
    if (Math.abs(feet.x - point.x - .5) < .85 && Math.abs(feet.z - point.z - .5) < .85) continue
    const air = rawBlockAt(bot, point)
    const roof = rawBlockAt(bot, point.offset(0, 1, 0))
    const pocket = dy === 0 && Math.abs(dx) + Math.abs(dz) === 1 && roof?.boundingBox === 'block'
    if (air?.name !== 'air' && !(air?.name === 'cave_air' && pocket)) continue
    const foundation = rawBlockAt(bot, floor)
    const known = options.awarenessAt?.(floor)
    const support = terrainCell(foundation, known)
    if (!support.support || !support.fullHeight || support.falling || support.leaf || terrainLiquid(foundation)
        || known?.protected) continue
    const ray = point.offset(.5, .5, .5).minus(eye)
    const distance = ray.norm()
    if (distance > 3.5) continue
    if (bot.world.raycast(eye, ray.scaled(1 / distance), distance)) {
      if (!pocket) continue
      const low = point.offset(.5, .05, .5).minus(eye)
      if (bot.world.raycast(eye, low.scaled(1 / low.norm()), low.norm())) continue
    }
    sites.push({ air, distance, dy })
  }
  return sites.sort((a, b) => a.distance + Math.abs(a.dy) * .3 - b.distance - Math.abs(b.dy) * .3)
    .slice(0, 8).map(site => site.air)
}

const DEFAULT_CONFIGURED_DIG_COST = 12

function terrainLiquid(block) {
  // These plants fill a water cell but do not expose a waterlogged property.
  return /water|lava|bubble_column|powder_snow|^(?:minecraft:)?(?:seagrass|tall_seagrass|kelp|kelp_plant)$/.test(block?.name || '')
    || block?.getProperties?.()?.waterlogged === true
}

function installDryTerrainLandings(moves) {
  const previous = moves.getNeighbors
  const owns = Object.hasOwn(moves, 'getNeighbors')
  moves.getNeighbors = function (node) {
    // The pathfinder's diagonal descent can skip the step exclusion on its
    // actual landing block. Check the emitted feet and head for every edge.
    return previous.call(this, node).filter(landing => {
      if ([-1, 0, 1].some(dy => terrainLiquid(this.getBlock(landing, 0, dy, 0)))) return false
      // Two dry endpoints do not make a dry diagonal. The player's footprint
      // can pass over either inside corner, including its supporting layer.
      const dx = landing.x - node.x, dz = landing.z - node.z
      if (!dx || !dz) return true
      const lower = Math.min(node.y, landing.y) - node.y
      const upper = Math.max(node.y, landing.y) - node.y
      for (let dy = lower - 1; dy <= upper + 1; dy++) {
        if (terrainLiquid(this.getBlock(node, dx, dy, 0)) || terrainLiquid(this.getBlock(node, 0, dy, dz))) return false
      }
      return true
    })
  }
  return () => {
    if (owns) moves.getNeighbors = previous
    else delete moves.getNeighbors
  }
}

async function withDryPickupMovement(moves, operation) {
  const restrictions = { canDig: false, maxDropDown: 2, infiniteLiquidDropdownDistance: false,
    allow1by1towers: false, scafoldingBlocks: [], allowParkour: false, allowSprinting: false, allowFreeMotion: false }
  const saved = Object.keys(restrictions).map(key => [key, Object.hasOwn(moves, key), moves[key]])
  const restoreLandings = installDryTerrainLandings(moves)
  try {
    Object.assign(moves, restrictions)
    return await operation()
  } finally {
    restoreLandings()
    for (const [key, owns, value] of saved) {
      if (owns) moves[key] = value
      else delete moves[key]
    }
  }
}

// A preview is advisory only. Search from the current stance to the same
// verified landing, with no mutation of the pathfinder's active A* context.
async function estimateDryDetour(bot, goal) {
  const pf = bot.pathfinder
  const moves = pf?.movements
  if (!moves || !pf.getPathFromTo || pf.goal) return null
  return withDryPickupMovement(moves, () => {
    const result = pf.getPathFromTo(moves, bot.entity.position, goal, {
      optimizePath: false, timeout: 40, tickTimeout: 40, searchRadius: 48
    }).next().value?.result
    if (result?.status !== 'success' || !result.path?.length) return null
    let last = bot.entity.position.floored(), blocks = 0
    for (const node of result.path) {
      // Keep a usable door ahead of a water crossing. Non-walking previews
      // cannot be compared with a simple distance bound.
      if (node.toUse?.length || node.toBreak?.length || node.toPlace?.length || node.routeMode === 'climb') return null
      blocks += Math.hypot(node.x - last.x, node.y - last.y, node.z - last.z)
      last = node
    }
    // Overestimate dry travel speed so a short or marginal detour wins.
    return Math.floor(blocks / 8 * 1000)
  })
}

// ---------------------------------------------------------------------------
// Sprint policy
//
// The pathfinder enables sprinting on its own (`Movements.allowSprinting`
// defaults to true), so before this module existed the Bot sprint-jumped
// whenever A* produced a straight line - next to water, along one-block
// ledges, inside caves and on the last two blocks before a goal. The governor
// in navigation.js therefore owns that flag and only hands it back when every
// condition below holds. Constants live here so the runner, the tests and an
// operator (MINEASTR_SPRINT_*) read the same numbers.
// ---------------------------------------------------------------------------

const DEFAULT_SPRINT_POLICY = Object.freeze({
  enabled: true,
  // Vanilla refuses to sprint at or below this food level, so sprinting there
  // only desynchronises the client from the server.
  minFood: 6,
  // Flat, unobstructed cells that must be visible ahead before sprinting.
  lookahead: 3,
  // Never sprint this close to the goal: the arrival step needs a precise,
  // short hop, not a 5.6 block/s slide.
  goalClearance: 2,
  // A run is only "wide" when at least this many cells to each side of the
  // path are walkable. One-block ledges and corridors stay at walking speed.
  lateralClearance: 1,
  // Head room that must be free above every path cell. Three blocks is the
  // surface/open-sky case; a 2-3 block cave tunnel fails it.
  minHeadroom: 3,
  // The governor recomputes the verdict this often.
  intervalMilliseconds: 100
})

function boundedNumber(value, fallback, min, max) {
  const parsed = Number(value)
  return Number.isFinite(parsed) ? Math.max(min, Math.min(max, parsed)) : fallback
}

function sprintPolicy(options = {}) {
  const base = DEFAULT_SPRINT_POLICY
  const source = options.sprintPolicy && typeof options.sprintPolicy === 'object' ? options.sprintPolicy : {}
  const pick = (name, key, min, max) => boundedNumber(source[name] ?? options[key], base[name], min, max)
  return {
    enabled: (source.enabled ?? options.sprintEnabled ?? options.enabled ?? base.enabled) !== false,
    minFood: pick('minFood', 'sprintMinFood', 1, 19),
    lookahead: pick('lookahead', 'sprintLookahead', 1, 8),
    goalClearance: pick('goalClearance', 'sprintGoalClearance', 0, 12),
    lateralClearance: pick('lateralClearance', 'sprintLateralClearance', 0, 3),
    minHeadroom: pick('minHeadroom', 'sprintMinHeadroom', 1, 8),
    intervalMilliseconds: pick('intervalMilliseconds', 'sprintIntervalMilliseconds', 25, 1_000)
  }
}

// ---------------------------------------------------------------------------
// Exploration travel policy
//
// `hardMinimumTravelMilliseconds` is the point below which a timeout is not a
// budget, it is a bug: a 30-block leg cannot be walked in three seconds. The
// navigator keeps a caller's shorter budget for genuinely short hops and
// raises it to this physically plausible floor otherwise.
// ---------------------------------------------------------------------------

// Measured with prismarine-physics 1.11.1 on a flat stone floor over 10 s at
// 20 tps: 4.317 blocks/s walking, 5.612 blocks/s sprinting. Rounded down so a
// derived timeout is never tighter than the engine it budgets for.
const WALK_BLOCKS_PER_SECOND = 4.3
const SPRINT_BLOCKS_PER_SECOND = 5.6
const DETOUR_FACTOR = 1.6
const TRAVEL_OVERHEAD_MILLISECONDS = 3_000

function plausibleTravelMilliseconds(distance, options = {}) {
  const blocks = Math.max(0, Number(distance) || 0)
  const speed = options.sprint === false ? WALK_BLOCKS_PER_SECOND : SPRINT_BLOCKS_PER_SECOND
  return Math.ceil((blocks * DETOUR_FACTOR / speed) * 1_000 + TRAVEL_OVERHEAD_MILLISECONDS)
}

// ---------------------------------------------------------------------------
// Exploration leg length
//
// Measured baseline (364 real `survey_terrain` dispatches across 25 recorded
// rounds): median displacement 7.7 blocks, p90 12.9, maximum 14.5 and *no*
// survey above 16 blocks. The walk was therefore never a survey of an area; it
// was a shuffle inside the 5-15 block ring `explore` samples, and a quarter of
// all surveys moved less than one block.
//
// The numbers below are a work budget, not a safety floor: the extra leg only
// ever lands on a cell the navigator's own `standPositionState` already calls
// valid, never crosses liquid, never changes Y by more than a step, and is
// abandoned the moment `observeProgress` spots a resource or a cave mouth. An
// operator can shorten it (or disable it) with MINEASTR_EXPLORE_MIN_LEG.
// ---------------------------------------------------------------------------

const DEFAULT_EXPLORE_LEG = Object.freeze({
  enabled: true,
  // A leg shorter than this is extended, so no survey stays a 5-block shuffle.
  minDistance: 20,
  // Hard cap on the extended leg, so one survey cannot become a marathon.
  maxDistance: 30,
  // Do not bother extending by less than this many blocks.
  minExtension: 4,
  // The extension must stay this close in Y to the requested cell, i.e. it is
  // the same terrace and not a climb or a descent.
  maxStep: 1
})

function exploreLegPolicy(options = {}) {
  const base = DEFAULT_EXPLORE_LEG
  const source = options.exploreLegPolicy && typeof options.exploreLegPolicy === 'object'
    ? options.exploreLegPolicy : {}
  const pick = (name, key, min, max) => boundedNumber(source[name] ?? options[key], base[name], min, max)
  return {
    enabled: (source.enabled ?? options.exploreLegEnabled ?? base.enabled) !== false,
    minDistance: pick('minDistance', 'exploreMinDistance', 4, 96),
    maxDistance: pick('maxDistance', 'exploreMaxDistance', 4, 128),
    minExtension: pick('minExtension', 'exploreMinExtension', 0, 32),
    maxStep: pick('maxStep', 'exploreMaxStep', 0, 2)
  }
}

/**
 * How far past a requested exploration cell to keep walking.
 *
 * Returns 0 when the leg is already long enough or the policy is disabled, so
 * the caller can skip the extra search entirely. A short leg doubles in length
 * (a 5-block candidate becomes 20, a 15-block one becomes 30) which puts every
 * survey in the 20-30 block band instead of the measured 5-15 one.
 */
function exploreExtensionDistance(requestedDistance, options = {}) {
  const policy = exploreLegPolicy(options)
  if (!policy.enabled) return 0
  const requested = Math.max(0, Number(requestedDistance) || 0)
  if (requested >= policy.minDistance) return 0
  const goal = Math.max(policy.minDistance, Math.min(policy.maxDistance, requested * 2))
  const extra = goal - requested
  return extra >= policy.minExtension ? extra : 0
}

function pathfinderDigMultiplier(configuredCost) {
  const parsed = Number(configuredCost)
  const safeCost = Number.isFinite(parsed) ? Math.max(1, Math.min(99, parsed)) : DEFAULT_CONFIGURED_DIG_COST
  // mineflayer-pathfinder already multiplies this value by the block's tool-aware
  // dig time and discards any single movement whose accumulated cost exceeds 100.
  // Treat the public default (12) as 1x so ordinary two-block tunnels remain
  // feasible without erasing the relative cost advantage of proper tools.
  return safeCost / DEFAULT_CONFIGURED_DIG_COST
}

function isProtectedNavigationBlock(block) {
  const name = String(block?.name || block?.displayName || '').toLowerCase()
  if (!name) return false
  return /(?:^|_)(?:chest|barrel|shulker_box|ender_chest|furnace|blast_furnace|smoker|hopper|dispenser|dropper|brewing_stand|beacon|spawner|trial_spawner|vault|command_block)$/.test(name) ||
    /(?:machine|controller|storage|drive|terminal|interface)/.test(name)
}

function isLeafLike(block) {
  const name = String(block?.name || block?.displayName || '').toLowerCase()
  return /(?:^|_)(?:leaves|leaf|foliage)(?:$|_)/.test(name) || /leaves$/.test(name)
}

function isOpenableBlock(block) {
  const name = String(block?.name || block?.displayName || '').toLowerCase()
  return !/(?:^|_)iron_(?:door|trapdoor)$/.test(name) &&
    /(?:^|_)(?:door|trapdoor|fence_gate)$/.test(name)
}

function installAuthoritativeWorldCollision(bot, blockAwareness, options = {}) {
  const world = bot?.world
  if (!world || typeof world.getBlock !== 'function') return false
  if (world.mineastrAuthoritativeCollision) return true
  const awareness = typeof blockAwareness === 'function' ? blockAwareness : () => null
  const localGetBlock = world.getBlock.bind(world)
  world.getBlock = function (...args) {
    const block = localGetBlock(...args)
    return applyAuthoritativeCollisionShape(block, awareness(block?.position || args[0]), options)
  }
  world.mineastrAuthoritativeCollision = true
  return true
}

function applyAuthoritativeCollisionShape(block, known, options = {}) {
  if (!block || !known || typeof known.collision !== 'boolean') return block
  const copy = Object.assign(Object.create(Object.getPrototypeOf(block)), block)
  const boxes = normalizeCollisionBoxes(known.collision_boxes)
  copy.serverAuthoritative = true
  copy.serverClimbable = known.climbable
  copy.serverHazard = known.hazard === true
  copy.modded = Boolean(known.modded)
  copy.structureConfidence = Number(known.structure_confidence)
  // The threshold is resolved through the shared veto, so an operator-set
  // MINEASTR_STRUCTURE_VETO governs the overlay too instead of a frozen 80.
  // An openable block stays protected even when it carries no structure score.
  copy.mineastrBreakProtected = Boolean(known.openable)
    || structureVetoKnown(known, options) !== null
  if (known.id && (!copy.name || copy.name === 'unknown')) {
    copy.name = String(known.id).split(':').pop()
  }
  copy.shapes = known.collision ? (boxes.length > 0 ? boxes : [[0, 0, 0, 1, 1, 1]]) : []
  copy.boundingBox = known.collision ? 'block' : 'empty'
  return copy
}

function normalizeCollisionBoxes(value) {
  if (!Array.isArray(value)) return []
  return value.filter(box => Array.isArray(box) && box.length === 6 && box.every(Number.isFinite))
    .map(box => box.map(Number))
}

// Only expose vertical edges on a short, completely loaded column with dry
// exits at both ends. A long or partially observed vine is not a return route.
function climbColumn(bot, node, options = {}) {
  if (!Number.isFinite(bot.health) || bot.health < (options.minimumHealth ?? 10)
      || bot.entity?.isInWater || bot.entity?.isInLava
      || (Number.isFinite(bot.oxygenLevel) && bot.oxygenLevel <= 12)) return null
  const p = new Vec3(node.x, node.y, node.z)
  const sides = [[1, 0], [-1, 0], [0, 1], [0, -1]]
  const at = q => options.isForbidden?.(q) ? {} : terrainCell(rawBlockAt(bot, q), options.awarenessAt?.(q))
  const rung = q => { const c = at(q); return c.climbable && c.clear }
  if (!rung(p)) return null
  let bottom = p, top = p
  while (rung(bottom.offset(0, -1, 0))) {
    bottom = bottom.offset(0, -1, 0)
    if (top.y - bottom.y >= 6) return null
  }
  while (rung(top.offset(0, 1, 0))) {
    top = top.offset(0, 1, 0)
    if (top.y - bottom.y >= 6) return null
  }
  if (top.equals(bottom) || !at(top.offset(0, 1, 0)).clear || !at(top.offset(0, 2, 0)).clear) return null
  const dryExit = q => sides.some(([x, z]) => terrainStandingState(bot, q.offset(x, 0, z), options) === 'valid')
  const base = at(bottom.offset(0, -1, 0))
  if (!(base.support && base.fullHeight && !base.falling) && !dryExit(bottom)) return null
  if (!dryExit(top)) return null
  return { bottom, top }
}

// Prismarine Physics only recognizes three vanilla climbable IDs. Supply the
// vine ID only to the simulator, on the observed rung containing its player
// state. Preserve that block's real collision geometry and registry identity
// everywhere else, including digging and server validation.
function installClimbPhysics(bot, options = {}) {
  const physics = bot.physics
  const vine = bot.registry?.blocksByName?.vine?.id
  if (!Number.isInteger(vine) || typeof physics?.simulatePlayer !== 'function' || physics.mineastrClimbPhysics) return false
  const simulate = physics.simulatePlayer
  physics.simulatePlayer = function (state, world) {
    if (!state?.pos?.floored || typeof world?.getBlock !== 'function') return simulate.call(this, state, world)
    const overlay = Object.create(world)
    overlay.getBlock = function (p) {
      const block = world.getBlock(p)
      if (!block || block.type === vine || !p.floored().equals(state.pos.floored())
          || ['ladder', 'scaffolding'].includes(bareName(block))) return block
      const q = p.floored()
      const c = terrainCell(block, options.awarenessAt?.(q))
      if (!c.climbable || !c.clear || !climbColumn(bot, q, options)) return block
      return Object.assign(Object.create(block), { type: vine })
    }
    return simulate.call(this, state, overlay)
  }
  physics.mineastrClimbPhysics = true
  return true
}

function installClimbing(movements, bot, options) {
  if (movements.mineastrClimbing || typeof movements.getMoveUp !== 'function') return
  movements.climbables ??= new Set()
  for (const block of bot.registry?.blocksArray || []) {
    if (Number.isFinite(block.id) && isClimbable(block)) movements.climbables.add(block.id)
  }
  const originalUp = movements.getMoveUp
  const originalDown = movements.getMoveDown
  const climbOptions = { awarenessAt: options.blockAwareness, isForbidden: options.isForbidden,
    minimumHealth: options.minimumHealth }
  const offer = (moves, node, neighbors, dy) => {
    const here = moves.getBlock(node, 0, 0, 0)
    if (!here.climbable) {
      const start = neighbors.length
      ;(dy > 0 ? originalUp : originalDown)?.call(moves, node, neighbors)
      if (dy < 0) {
        // A native in-place drop into a climbable is not a verified climb.
        for (let i = neighbors.length - 1; i >= start; i--) {
          if (moves.getBlock(neighbors[i], 0, 0, 0).climbable) neighbors.splice(i, 1)
        }
      }
      return
    }
    if (moves.mineastrClimbingDisabled) return
    const column = climbColumn(bot, node, climbOptions)
    if (!column || node.y + dy > column.top.y || node.y + dy < column.bottom.y) return
    if (moves.getNumEntitiesAt?.(node, 0, dy, 0) > 0) return
    const cover = moves.getBlock(node, 0, dy > 0 ? 2 : 1, 0)
    if (!cover.safe || cover.liquid || climbOptions.isForbidden?.(cover.position)) return
    const Move = require('mineflayer-pathfinder/lib/move')
    const edge = new Move(node.x, node.y + dy, node.z, node.remainingBlocks, 4)
    edge.routeMode = 'climb'
    edge.climbFrom = { x: node.x, y: node.y, z: node.z }
    edge.climbTo = { x: edge.x, y: edge.y, z: edge.z }
    neighbors.push(edge)
  }
  movements.getMoveUp = function (node, neighbors) { offer(this, node, neighbors, 1) }
  movements.getMoveDown = function (node, neighbors) { offer(this, node, neighbors, -1) }
  movements.mineastrClimbing = true
}

function applyNavigationPolicy(movements, bot, options) {
  const allowDigging = Boolean(options.allowDigging)
  const allowPlacing = Boolean(options.allowPlacing)
  const forbidden = typeof options.isForbidden === 'function' ? options.isForbidden : () => false
  const canBreakBlock = typeof options.canBreakBlock === 'function' ? options.canBreakBlock : () => true
  const awareness = typeof options.blockAwareness === 'function' ? options.blockAwareness : () => null
  const structureCache = new Map()
  movements.canDig = allowDigging
  movements.digCost = pathfinderDigMultiplier(options.digCost)
  movements.placeCost = options.placeCost
  movements.liquidCost = options.liquidCost
  movements.allow1by1towers = allowPlacing
  movements.allowParkour = false
  movements.maxDropDown = Math.min(Number(movements.maxDropDown) || 4, 3)
  movements.canOpenDoors = true
  if (!allowPlacing) movements.scafoldingBlocks = []

  // mineflayer-pathfinder only enables fence gates by default. Add ordinary
  // wooden doors/trapdoors and any server-described Mod openable block IDs.
  if (!(movements.openable instanceof Set)) movements.openable = new Set(movements.openable || [])
  for (const block of bot?.registry?.blocksArray || []) {
    if (Number.isFinite(block?.id) && isOpenableBlock(block)) movements.openable.add(block.id)
  }

  // Overlay the authoritative server view onto Mineflayer's vanilla registry.
  // This is essential when a NeoForge block state has no faithful prismarine
  // representation (for example BOP leaves or a Mod door).
  if (!movements.mineastrAuthoritativeGetBlock && typeof movements.getBlock === 'function') {
    const localGetBlock = movements.getBlock.bind(movements)
    movements.getBlock = function (...args) {
      const block = localGetBlock(...args)
      const known = awareness(block?.position)
      if (!block) return block
      if (known?.climbable != null) block.climbable = known.climbable === true
      if (!known) return block
      block.serverAuthoritative = true
      block.modded = Boolean(known.modded)
      block.leaf = Boolean(known.leaf)
      block.mineastrBreakProtected = Boolean(known.protected || known.openable
        || Number(known.structure_confidence) >= vetoThreshold(options))
      if (known.openable) {
        block.openable = known.hand_openable !== false
        block.open = known.open === true
      }
      if (known.hazard) {
        block.safe = false
      } else if (block.climbable && known.center_passable !== false && !terrainLiquid(block)) {
        block.safe = true
        block.physical = false
        block.replaceable = false
      } else if (known.openable && known.open === true && known.center_passable !== false) {
        block.safe = true
        block.physical = false
        block.replaceable = false
      } else if (known.collision === true) {
        block.safe = false
        block.physical = true
        block.replaceable = false
      } else if (known.modded && known.collision === false) {
        block.safe = true
        block.physical = false
      }
      return block
    }
    movements.mineastrAuthoritativeGetBlock = true
  }
  installClimbing(movements, bot, options)

  const dimension = bot?.game?.dimension
  const forbiddenCost = block => forbidden(block?.position, dimension) ? 100 : 0
  movements.exclusionAreasStep.push(forbiddenCost)
  movements.exclusionAreasStep.push(block => {
    const known = awareness(block?.position)
    if (known?.leaf || isLeafLike(block)) return 24
    if (known?.hazard) return 100
    // Unknown Mod geometry is traversable only at an explicit detour cost.
    return known?.modded ? (known.openable ? 1 : known.collision ? 16 : 6) : 0
  })
  movements.exclusionAreasPlace.push(forbiddenCost)
  movements.exclusionAreasBreak.push(block => {
    if (forbidden(block?.position, dimension)) return 100
    if (!canBreakBlock(block)) return 100
    const known = awareness(block?.position)
    if (known?.protected || known?.hazard || known?.openable || isProtectedNavigationBlock(block)) return 100
    const key = block?.position ? `${block.position.x},${block.position.y},${block.position.z}` : null
    let localConfidence = 0
    if (!known && key) {
      if (!structureCache.has(key)) {
        if (structureCache.size >= 2048) structureCache.delete(structureCache.keys().next().value)
        structureCache.set(key, estimateLocalStructureConfidence(bot, block.position, options))
      }
      localConfidence = structureCache.get(key) || 0
    }
    const confidence = Math.max(0, Math.min(100,
      Number(known?.structure_confidence) || localConfidence))
    // Automatic navigation must never regard a verified building envelope as
    // a merely expensive shortcut. The live BOP-door regression demonstrated
    // that a cost of 70 still lets A* choose glass walls after an interaction
    // failure. Keep ordinary terrain diggable, but make high-confidence
    // structures an absolute exclusion. The threshold is the shared one so the
    // pathfinder, place_block and dig_block cannot disagree.
    if (confidence >= vetoThreshold(options)) return 100
    const configured = Math.max(1, Math.min(99, Number(options.structureBreakCost) || 70))
    return Math.round(configured * confidence / 100)
  })
  return movements
}

function estimateLocalStructureConfidence(bot, position, options = {}) {
  if (!position || typeof bot?.blockAt !== 'function') return 0
  let best = 0
  for (const [dx, dz] of [[1, 0], [-1, 0], [0, 1], [0, -1]]) {
    const inside = { x: position.x + dx, y: position.y, z: position.z + dz }
    if (!localColumnPassable(bot, inside)) continue
    let walls = 0
    let builtWalls = 0
    for (const [rayX, rayZ] of [[1, 0], [-1, 0], [0, 1], [0, -1]]) {
      for (let distance = 1; distance <= 8; distance++) {
        const cursor = { x: inside.x + rayX * distance, y: inside.y, z: inside.z + rayZ * distance }
        const hit = localFirstCollision(bot, cursor)
        if (hit) {
          walls += 1
          if (localLooksConstructed(hit, options)) builtWalls += 1
          break
        }
      }
    }
    let roof = false
    let builtRoof = false
    for (let distance = 2; distance <= 8; distance++) {
      const hit = localFirstCollision(bot, { x: inside.x, y: inside.y + distance, z: inside.z })
      if (hit) { roof = true; builtRoof = localLooksConstructed(hit, options); break }
    }
    // Geometry alone is not a structure: a natural cave is walled on all four
    // sides and roofed by stone. Without at least one worked-material wall (or
    // a worked roof) the same false positive would mark every underground
    // pocket as protected, exactly as the server-side scorer did in rounds
    // 43-48 / 52-53.
    if (roof && walls >= 3 && builtWalls >= 2 && builtRoof) {
      best = Math.max(best, Math.min(90, 35 + walls * 10 + 10))
    }
  }
  return best
}

function localFirstCollision(bot, position) {
  // A wall is either the cell itself or the cell at head height, matching the
  // server's "collision at the block or the block above it" rule.
  const at = localBlock(bot, position)
  if (at) return at
  return localBlock(bot, { x: position.x, y: position.y + 1, z: position.z })
}

function localBlock(bot, position) {
  try {
    const block = bot.blockAt(position, false)
    return block && block.boundingBox !== 'empty' && block.name !== 'air' ? block : null
  } catch (_) {
    return null
  }
}

const LOCAL_NATURAL = /(?:^|_)(?:stone|deepslate|andesite|diorite|granite|tuff|dirt|grass_block|gravel|sand|calcite|netherrack|basalt|blackstone|obsidian|clay|mud)$/i
const LOCAL_BUILT = /(?:plank|brick|polished|chiseled|smooth|tiles?|concrete|terracotta|wool|carpet|glass|quartz|prismarine|purpur|copper_block|_door|_trapdoor|_fence_gate|glowstone|torch|lantern)/i

function localLooksConstructed(block, options = {}) {
  const name = String(block?.name || '').toLowerCase()
  if (!name) return false
  if (block.serverAuthoritative && structureVetoKnown({
    structure_confidence: block.structureConfidence,
    protected: block.mineastrBreakProtected === true
  }, options)) return true
  if (LOCAL_NATURAL.test(name)) return false
  return LOCAL_BUILT.test(name)
}

function localColumnPassable(bot, position) {
  return !localCollision(bot, position)
    && !localCollision(bot, { x: position.x, y: position.y + 1, z: position.z })
    && localCollision(bot, { x: position.x, y: position.y - 1, z: position.z })
}

function localCollision(bot, position) {
  try {
    const block = bot.blockAt(position, false)
    return block != null && block.boundingBox !== 'empty' && block.name !== 'air'
  } catch (_) {
    return false
  }
}

// ---------------------------------------------------------------------------
// Sprint governor
// ---------------------------------------------------------------------------

const SPRINT_HAZARD = /(?:^|[:_])(?:water|lava|bubble_column|powder_snow|magma_block|cactus|fire|soul_fire|campfire|cobweb|sweet_berry_bush|pointed_dripstone)(?:_|$)/

function hazardName(block) {
  const name = String(block?.name || '').toLowerCase()
  if (!name || name === 'air' || name === 'cave_air' || name === 'void_air') return ''
  if (terrainLiquid(block)) return name
  return SPRINT_HAZARD.test(name) ? name : ''
}

function solidAt(bot, position) {
  return Boolean(localBlock(bot, position))
}

/**
 * The raw block, including empty-collision shapes.
 *
 * `localBlock` deliberately hides anything with an empty bounding box because
 * that is what "walkable" means for a path step. Water, lava, fire and cobweb
 * all have an empty collision box, so a hazard test built on `localBlock`
 * silently never sees them - which is exactly the mistake this function
 * exists to prevent.
 */
function rawBlockAt(bot, position) {
  try {
    return bot.blockAt(position, false) || null
  } catch (_) {
    return null
  }
}

function hazardAt(bot, position) {
  return hazardName(rawBlockAt(bot, position))
}

/**
 * A cell counts as standable when the block below is solid and both body cells
 * are free. Air, a wall and an unloaded chunk all fail it, so a side cell that
 * cannot be tested also cannot justify sprinting.
 */
function cellStandable(bot, position, options) {
  return terrainStandingState(bot, position, options) === 'valid'
}

/**
 * A side cell that is open *and* has nothing to land on nearby.
 *
 * This is the difference between "the path runs beside a tree/hillside" (a
 * wall: sprinting there is safe, the Bot cannot leave the path) and "the path
 * runs along a ledge or a ravine" (a drop: sprinting there is how a run dies).
 * Requiring every side cell to be walkable conflated the two, and on real
 * forest terrain a single trunk or bush then disabled sprint on every path -
 * which is why the governor never granted it in a live round.
 */
function ledgeBeside(bot, position, fallLimit = 3) {
  if (hazardAt(bot, position)
      || hazardAt(bot, { x: position.x, y: position.y - 1, z: position.z })) {
    return 'hazard'
  }
  // A wall or tree beside the path is not a fall risk.
  if (solidAt(bot, position) || solidAt(bot, { x: position.x, y: position.y + 1, z: position.z })) return 'wall'
  // Open cell with support under it: a shoulder, still walkable ground.
  if (solidAt(bot, { x: position.x, y: position.y - 1, z: position.z })) return 'shoulder'
  // Open cell with nothing under it for several blocks: a ledge.
  for (let down = 2; down <= fallLimit; down++) {
    if (solidAt(bot, { x: position.x, y: position.y - down, z: position.z })) return 'drop'
  }
  return 'cliff'
}

function isOnPath(position, cells, skipIndex = -1) {
  for (let index = 0; index < cells.length; index++) {
    if (index === skipIndex) continue
    const cell = cells[index]
    if (!cell) continue
    if (Math.floor(Number(cell.x)) === position.x
        && Math.floor(Number(cell.y)) === position.y
        && Math.floor(Number(cell.z)) === position.z) return true
  }
  return false
}

function entityInPath(bot, cells, padding = 1.4) {  const entries = bot?.entities && typeof bot.entities === 'object' ? Object.values(bot.entities) : []
  const selfId = bot?.entity?.id
  for (const entity of entries) {
    if (!entity?.position || (selfId != null && entity.id === selfId)) continue
    const target = entity.type === 'player' || entity.type === 'mob' || entity.type === 'animal'
      || entity.kind === 'Hostile mobs' || entity.kind === 'Passive mobs' || entity.kind === 'Players'
    if (!target) continue
    for (const cell of cells) {
      const dx = Number(entity.position.x) - (Number(cell.x) + 0.5)
      const dz = Number(entity.position.z) - (Number(cell.z) + 0.5)
      const dy = Number(entity.position.y) - Number(cell.y)
      if (Math.abs(dy) <= 2 && Math.hypot(dx, dz) <= padding) return true
    }
  }
  return false
}

/**
 * Decide whether the Bot may sprint *at this instant*.
 *
 * Every check is a refusal, not a preference: a wrong "yes" turns a walk into
 * a 5.6 block/s fall off a ledge, so the default answer is "no sprint". The
 * caller samples the actual pathfinder corridor (`cells`) rather than a
 * straight line, so a bend inside the lookahead disables sprinting.
 */
function sprintVerdict(bot, options = {}) {
  const policy = sprintPolicy(options)
  const refusal = reason => ({ sprint: false, reason })
  if (!policy.enabled) return refusal('disabled')
  if (typeof bot?.setControlState !== 'function') return refusal('controls_unavailable')
  const entity = bot.entity
  if (!entity?.position) return refusal('no_position')
  if (entity.onGround === false) return refusal('airborne')
  if (entity.isInWater === true) return refusal('in_water')
  if (entity.isInLava === true) return refusal('in_lava')
  if (entity.isInWeb === true) return refusal('in_web')
  if (entity.isCollidedHorizontally === true) return refusal('collided')
  // Vanilla refuses sprint at 6 or below, so a starving Bot would silently
  // lose the flag and the server would reject the entity action.
  const food = Number(bot.food)
  if (Number.isFinite(food) && food <= policy.minFood) return refusal('low_food')
  if (bot.pathfinder?.isMining?.() || bot.pathfinder?.isBuilding?.() || bot.pathfinder?.isInteracting?.()) {
    return refusal('busy')
  }
  if (bot.isUsingHeldItem === true) return refusal('using_item')
  const cells = Array.isArray(options.cells) ? options.cells : []
  if (!cells.length) return refusal('no_path')
  if (Number.isFinite(Number(options.goalDistance)) && Number(options.goalDistance) <= policy.goalClearance) {
    return refusal('near_goal')
  }
  if (options.roofed === true) return refusal('underground')
  const eyeY = Number(entity.position.y)
  const ahead = cells.slice(0, policy.lookahead)
  for (let index = 0; index < ahead.length; index++) {
    const cell = ahead[index]
    if (!cell) return refusal('path_gap')
    const p = { x: Math.floor(Number(cell.x)), y: Math.floor(Number(cell.y)), z: Math.floor(Number(cell.z)) }
    // A drop or a rise inside the lookahead is a corner, and cornering at
    // sprint speed overshoots the next path node.
    if (p.y !== Math.floor(ahead[0].y)) return refusal('uneven_path')
    // Hazard first: lava and water have an empty collision box, so a
    // standability test would call them "obstructed" and hide the real reason.
    if (hazardAt(bot, p) || hazardAt(bot, { x: p.x, y: p.y - 1, z: p.z })) {
      return refusal('hazard_on_path')
    }
    if (!cellStandable(bot, p)) return refusal('obstructed')
    for (let up = 2; up < policy.minHeadroom; up++) {
      if (solidAt(bot, { x: p.x, y: p.y + up, z: p.z })) return refusal('low_ceiling')
    }
    // The reference is the Bot's own feet height, not the first path cell: a
    // step up right in front is still a step.
    if (Math.abs(p.y - Math.floor(eyeY)) > 1) return refusal('step_ahead')
    for (let side = 1; side <= policy.lateralClearance; side++) {
      for (const [dx, dz] of [[side, 0], [-side, 0], [0, side], [0, -side]]) {
        const neighbour = { x: p.x + dx, y: p.y, z: p.z + dz }
        // A side cell that is itself on the path is judged by the path rules
        // above, not as an edge.
        if (isOnPath(neighbour, ahead, index)) continue
        const beside = ledgeBeside(bot, neighbour)
        if (beside === 'hazard' || beside === 'drop' || beside === 'cliff') {
          return refusal(beside === 'hazard' ? 'hazard_adjacent' : 'ledge_adjacent')
        }
        // `wall` and `shoulder` are both safe: a tree, a hillside or a wider
        // terrace cannot take the Bot off the path.
      }
    }
  }
  if (entityInPath(bot, ahead)) return refusal('entity_in_way')
  return { sprint: true, reason: 'flat_open_path' }
}

/**
 * Apply the verdict to the Bot's control state.
 *
 * Separate from the verdict so a caller can rate-limit the expensive world
 * sampling while still releasing sprint immediately on a refusal.
 */
function applySprint(bot, verdict, state = {}) {
  const wanted = Boolean(verdict?.sprint)
  const previous = state.sprinting === true
  state.sprinting = wanted
  if (wanted === previous) return { changed: false, sprint: wanted, reason: verdict?.reason || '' }
  try {
    bot.setControlState('sprint', wanted)
  } catch (_) {
    state.sprinting = previous
    return { changed: false, sprint: previous, reason: 'control_failed' }
  }
  return { changed: true, sprint: wanted, reason: verdict?.reason || '' }
}

function releaseSprint(bot, state = {}) {
  if (state.sprinting !== true) return false
  state.sprinting = false
  try { bot.setControlState('sprint', false) } catch (_) {}
  return true
}

module.exports = {
  DEFAULT_EXPLORE_LEG,
  DEFAULT_SPRINT_POLICY,
  applyAuthoritativeCollisionShape, applyNavigationPolicy, applySprint,
  cellStandable, climbColumn, dryPickupStances, entityInPath, estimateDryDetour, exploreExtensionDistance, exploreLegPolicy, hazardAt, ledgeBeside,
  estimateLocalStructureConfidence, hazardName,
  installAuthoritativeWorldCollision, installClimbPhysics, isLeafLike, isOpenableBlock, isProtectedNavigationBlock,
  nearbyStationSites, normalizeCollisionBoxes, pathfinderDigMultiplier, plausibleTravelMilliseconds, releaseSprint,
  sprintPolicy, sprintVerdict, terrainCell, terrainStandingState, terrainLiquid, installDryTerrainLandings, withDryPickupMovement,
  WALK_BLOCKS_PER_SECOND, SPRINT_BLOCKS_PER_SECOND
}
