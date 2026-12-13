'use strict'

const { Vec3 } = require('vec3')
const { mayEnterCave } = require('./survival-policy')
const { isAttackableHostile, isRetreatThreat, normalizedEntityName } = require('./combat')

const AIR = new Set(['air', 'cave_air'])
const ROCK = new Set(['stone', 'deepslate', 'granite', 'diorite', 'andesite', 'tuff', 'calcite',
  'dripstone_block', 'sandstone', 'red_sandstone', 'dirt', 'grass_block', 'clay'])
const CONTROLS = ['forward', 'back', 'left', 'right', 'sprint', 'sneak', 'jump']
const active = new WeakSet()
const MAX_TICKS = 44
const MAX_SUBMERGED_TICKS = 22
const TIMEOUT_MS = 2600

function finitePoint(p) {
  return Number.isFinite(p?.x) && Number.isFinite(p.y) && Number.isFinite(p.z)
}

function coordinates(p) {
  return finitePoint(p) ? { x: p.x, y: p.y, z: p.z } : null
}

function fullRock(block) {
  return ROCK.has(block?.name) && block.boundingBox === 'block'
    && block.shapes?.some(shape => shape.length === 6 && shape.every((v, i) => v === (i < 3 ? 0 : 1)))
}

function level(block) {
  const raw = block?.name === 'water' ? block.getProperties?.()?.level : null
  // prismarine-block exposes vanilla's integer property as a decimal string.
  const value = typeof raw === 'string' && /^(?:[0-9]|1[0-5])$/.test(raw) ? Number(raw) : raw
  return Number.isInteger(value) && value >= 0 && value <= 15 ? value : -1
}

function clearSight(bot, point) {
  const pos = bot.entity.position
  const eye = new Vec3(pos.x, pos.y + (bot.entity.eyeHeight || 1.62), pos.z)
  const ray = point.minus(eye)
  // The targets are in the interior of shape-free air or ordinary water, so
  // any collision before reaching the target is an occlusion.
  return !bot.world.raycast(eye, ray.scaled(1 / ray.norm()), ray.norm())
}

function findRoute(bot, direction, isForbidden) {
  const from = bot.entity.position.floored()
  const at = (ahead, up, side = 0) => from.offset(ahead * direction.x - side * direction.z,
    up, ahead * direction.z + side * direction.x)
  const checks = []
  // Record a bounded set of local predicates and check them again before
  // taking control and on every movement tick. Unknown chunks fail closed.
  const add = (p, accepts) => checks.push([p, accepts])
  const air = b => AIR.has(b.name)
  const wallOrAir = b => air(b) || fullRock(b)
  const top = at(1, -1)
  const feedSide = [-1, 1].find(side => level(bot.blockAt(at(1, -1, side))) === 0)
  if (feedSide === undefined) return null
  // The lateral source must be contained and can only feed one column.
  add(at(1, -1, feedSide), b => level(b) === 0)
  for (const [ahead, side] of [[0, feedSide], [2, feedSide], [1, 2 * feedSide], [1, -feedSide]]) {
    add(at(ahead, -1, side), fullRock)
  }
  add(top, b => level(b) === 1)

  // The lip is directly above the incoming flow. Find the bottom of the
  // uninterrupted falling water, terminating on a solid catch floor. The
  // shelf is one block above that bottom water cell so it can stay dry.
  let bottom = -2
  while (bottom >= -4 && level(bot.blockAt(at(1, bottom))) >= 8) bottom--
  if (bottom !== -4 && bottom !== -5) return null
  const shelf = bottom + 2 // dry feet are 2 or 3 blocks below the lip
  add(at(1, bottom), fullRock)
  for (let y = bottom + 1; y <= -2; y++) {
    add(at(1, y), b => level(b) >= 8)
    for (const side of [-1, 1]) add(at(1, y, side), fullRock)
  }
  for (let y = bottom + 1; y <= -1; y++) add(at(0, y), fullRock)
  for (const ahead of [2, 3]) {
    for (const side of [-1, 0, 1]) add(at(ahead, shelf - 1, side), fullRock)
  }
  for (let y = 0; y <= 1; y++) {
    add(at(0, y), air)
    add(at(1, y), air)
    for (const side of [-1, 1]) {
      add(at(0, y, side), wallOrAir)
      add(at(1, y, side), wallOrAir)
    }
  }
  for (let y = shelf; y <= 1; y++) {
    add(at(2, y), air)
    for (const side of [-1, 1]) add(at(2, y, side), wallOrAir)
  }
  for (let y = shelf; y <= shelf + 2; y++) {
    add(at(3, y), air)
    for (const side of [-1, 1]) add(at(3, y, side), wallOrAir)
  }
  const landing = at(2, shelf)
  const egress = at(3, shelf)
  return {
    from, landing, egress, bottomY: from.y + bottom + 1,
    along: p => .5 + (p.x - from.x - .5) * direction.x + (p.z - from.z - .5) * direction.z,
    across: p => .5 - (p.x - from.x - .5) * direction.z + (p.z - from.z - .5) * direction.x,
    check() {
      for (const [p, accepts] of checks) {
        if (isForbidden(p)) return 'forbidden'
        const block = bot.blockAt(p)
        if (!block) return 'unloaded'
        if (!accepts(block)) return 'unsafe_route'
      }
      return null
    },
    visible: () => [top.offset(.5, .45, .5), landing.offset(.5, 1.6, .5), egress.offset(.5, 1.6, .5)]
      .every(point => clearSight(bot, point))
  }
}

function findShallowCrossing(bot, direction, isForbidden) {
  const from = bot.entity.position.floored()
  const at = (ahead, up, side = 0) => from.offset(ahead * direction.x - side * direction.z,
    up, ahead * direction.z + side * direction.x)
  const cells = []
  for (let i = 1; i <= 3 && level(bot.blockAt(at(i, 0))) === 0; i++) cells.push(i)
  if (!cells.length) return null
  const exit = cells.length + 1
  const landing = at(exit, 0)
  const dry = b => AIR.has(b.name)
  const source = b => level(b) === 0
  const dryOrWall = b => dry(b) || fullRock(b)
  const check = () => {
    for (let i = 0; i <= exit; i++) {
      const wet = i > 0 && i < exit
      const requirements = [[at(i, -1), fullRock], [at(i, 0), wet ? source : dry],
        [at(i, 1), dry], [at(i, 2), dry]]
      if (wet) for (const side of [-1, 1]) {
        requirements.push([at(i, -1, side), fullRock], [at(i, 0, side), b => source(b) || fullRock(b) || dry(b)],
          [at(i, 1, side), dryOrWall])
      }
      for (const [p, accepts] of requirements) {
        if (isForbidden(p)) return 'forbidden'
        const block = bot.blockAt(p)
        if (!block) return 'unloaded'
        if (!accepts(block)) return 'unsafe_route'
      }
    }
    return null
  }
  return {
    from, landing, egress: landing, bottomY: from.y, exit,
    along: p => .5 + (p.x - from.x - .5) * direction.x + (p.z - from.z - .5) * direction.z,
    across: p => .5 - (p.x - from.x - .5) * direction.z + (p.z - from.z - .5) * direction.x,
    check,
    visible: () => [at(1, 0).offset(.5, .45, .5), landing.offset(.5, 1.4, .5)]
      .every(point => clearSight(bot, point))
  }
}

function pathfinderBusy(bot) {
  const pf = bot.pathfinder
  return pf?.goal || pf?.isMoving?.() || pf?.isMining?.() || pf?.isBuilding?.()
}

function nearThreat(bot, route) {
  return Object.values(bot.entities || {}).some(entity => {
    if (entity === bot.entity || entity.isValid === false || !finitePoint(entity.position)) return false
    if (!isAttackableHostile(bot, entity) && !isRetreatThreat(entity)
        && !['spider', 'ghast', 'piglin', 'zombified_piglin'].includes(normalizedEntityName(entity))) return false
    return [route.from, route.landing, route.egress].some(p => p.offset(.5, .5, .5).distanceTo(entity.position) <= 5)
  })
}

/**
 * Try one local waterfall descent; no searching beyond the given cardinal
 * direction, pathfinder goals, mining, placing, or jumping off the lip.
 * The caller must own movement and explicitly enable this for the current
 * task. Pass { enabled: true, isForbidden, assertActive?, signal? } and a
 * cardinal { x, z } offset. Returns status `refused` before acquiring forward
 * input, `stopped` after acquiring it, or `completed` after confirmed dry
 * footing. The receipt includes actual position and the checked shelf cells.
 * A stopped attempt may leave the player in water; neither a stop nor success
 * proves a return route to the upper lip. Unexpected errors reject.
 */
async function tryWaterDescent(bot, direction, options = {}) {
  return tryWaterRoute(bot, direction, options, false)
}

async function tryShallowCrossing(bot, direction, options = {}) {
  return tryWaterRoute(bot, direction, options, true)
}

async function tryWaterRoute(bot, direction, options, shallow) {
  let route = null
  let enteredWater = false
  const report = (status, reason) => ({ status, reason, enteredWater, mode: shallow ? 'wade' : 'water_descent',
    position: coordinates(bot.entity?.position), landing: coordinates(route?.landing), egress: coordinates(route?.egress) })
  const refuse = reason => report('refused', reason)
  if (options.enabled !== true) return refuse('disabled')
  if (typeof options.isForbidden !== 'function' || !Number.isInteger(direction?.x) || !Number.isInteger(direction?.z)
      || Math.abs(direction.x) + Math.abs(direction.z) !== 1 || (direction.y != null && direction.y !== 0)) {
    return refuse('invalid_options')
  }
  if (active.has(bot)) return refuse('movement_busy')
  const entity = bot.entity
  const world = bot.world
  const dimension = bot.game?.dimension
  if (!['overworld', 'minecraft:overworld'].includes(dimension)) return refuse('wrong_dimension')
  const stopped = () => {
    if (options.signal?.aborted) return true
    try { options.assertActive?.(); return false } catch (_) { return true }
  }
  const runtimeCheck = initialHealth => {
    if (stopped()) return 'cancelled'
    if (!entity || bot.entity !== entity || bot.world !== world || bot.game?.dimension !== dimension
        || bot.isAlive === false) return 'context_changed'
    if (!Number.isFinite(bot.health) || !mayEnterCave(bot.health)
        || (Number.isFinite(options.minimumHealth) && bot.health < options.minimumHealth)) return 'low_health'
    if (bot.health < initialHealth) return 'damage_taken'
    if (Number.isFinite(bot.oxygenLevel) && bot.oxygenLevel < 16) return 'low_oxygen'
    if (entity.isInLava || entity.isInWeb || entity.isInPowderSnow) return 'hazard'
    if (bot.vehicle || entity.elytraFlying || pathfinderBusy(bot)) return 'movement_busy'
    return null
  }
  const initialHealth = bot.health
  const refusal = runtimeCheck(initialHealth)
  if (refusal) return refuse(refusal)
  if (typeof bot.on !== 'function' || typeof bot.removeListener !== 'function' || typeof bot.look !== 'function'
      || typeof bot.setControlState !== 'function' || typeof bot.getControlState !== 'function'
      || typeof bot.blockAt !== 'function' || typeof bot.world?.raycast !== 'function') return refuse('unsupported_bot')
  if (CONTROLS.some(control => bot.getControlState(control))) return refuse('movement_busy')
  function atLip() {
    const p = entity.position
    const v = entity.velocity
    return finitePoint(p) && finitePoint(v) && typeof p.floored === 'function'
      && entity.onGround === true && !entity.isInWater && !bot.jumpQueued
      && p.y === Math.floor(p.y) && Math.abs(v.y) <= .1 && Math.hypot(v.x, v.z) <= .04
      && Math.abs(p.x - Math.floor(p.x) - .5) <= .16 && Math.abs(p.z - Math.floor(p.z) - .5) <= .16
  }
  if (!atLip()) return refuse('unsafe_start')

  route = (shallow ? findShallowCrossing : findRoute)(bot, direction, options.isForbidden)
  if (!route || options.acceptLanding?.(route.landing) === false) return refuse('unsafe_route')
  const unsafe = route.check()
  if (unsafe) return refuse(unsafe)
  if (nearThreat(bot, route)) return refuse('hostile_near')
  if (!route.visible()) return refuse('not_visible')
  // The caller may compare the checked crossing against a dry detour. No
  // movement input has been acquired yet, and execution still rechecks it.
  if (options.preferRoute && !await options.preferRoute({ from: route.from, landing: route.landing,
    maximumMilliseconds: TIMEOUT_MS })) return refuse('dry_route_preferred')
  if (active.has(bot) || !atLip() || runtimeCheck(initialHealth) || route.check() || nearThreat(bot, route)
      || !entity.position.floored().equals(route.from) || CONTROLS.some(control => bot.getControlState(control))) {
    return refuse('unsafe_start')
  }

  active.add(bot)
  try {
    return await new Promise((resolve, reject) => {
      let done = false
      let started = false
      let ticks = 0
      let submerged = 0
      let grounded = 0
      let exiting = false
      let coasting = false
      let timer
      const forced = () => finish('context_changed')
      const cancelled = () => finish('cancelled')
      const contextEvents = ['end', 'death', 'respawn', 'forcedMove', 'mount']
      function finish(reason, error) {
        if (done) return
        done = true
        clearTimeout(timer)
        bot.removeListener('physicsTick', tick)
        for (const event of contextEvents) bot.removeListener(event, forced)
        options.signal?.removeEventListener('abort', cancelled)
        if (started) {
          try { bot.setControlState('forward', false) } catch (cleanupError) { error ||= cleanupError }
        }
        if (error) reject(error)
        else resolve(report(reason === 'landed' ? 'completed' : started ? 'stopped' : 'refused', reason))
      }
      function commonCheck() {
        return runtimeCheck(initialHealth) || route.check() || (nearThreat(bot, route) ? 'hostile_near' : null)
      }
      function tick() {
        if (done) return
        try {
          const problem = commonCheck()
          if (problem) return finish(problem)
          if (++ticks > MAX_TICKS) return finish('tick_limit')
          const p = entity.position
          const v = entity.velocity
          if (!finitePoint(p) || !finitePoint(v)) return finish('left_corridor')
          const along = route.along(p)
          const across = route.across(p)
          if (shallow) {
            if (p.y < route.bottomY - .01 || p.y > route.from.y + .2 || along < .25
                || along > route.exit + .8 || across < .29 || across > .71) return finish('left_corridor')
            if (entity.isInWater === true && along >= 1 && along < route.exit + .3) enteredWater = true
            if (!enteredWater && along >= route.exit) return finish('water_not_observed')
            const eye = p.offset(0, entity.eyeHeight || 1.62, 0).floored()
            if (!AIR.has(bot.blockAt(eye)?.name)) return finish('head_not_clear')
            coasting ||= along >= route.exit + .36
            if (coasting && entity.onGround === true && !entity.isInWater && p.floored().equals(route.landing)
                && Math.hypot(v.x, v.z) <= .06) {
              if (++grounded === 2) return finish('landed')
            } else grounded = 0
            bot.setControlState('forward', !coasting)
            return
          }
          // The air/rock shoulders and their solid floors are checked on both
          // sides of the shelf. Permit a little current drift only once the
          // entire player is over it; the upper approach remains centered.
          const sideMargin = along >= 2.30 ? .15 : .30
          if (p.y < route.bottomY - .01 || p.y > route.from.y + .1
              || along < .30 || along > 3.65 || across < sideMargin - .001 || across > 1 - sideMargin + .001) {
            return finish('left_corridor')
          }
          if (entity.isInWater === true && along > 1 && along < 2 && p.y < route.from.y) enteredWater = true
          if (!enteredWater && (p.y <= route.landing.y || along >= 2.1)) return finish('water_not_observed')
          const eye = new Vec3(p.x, p.y + (entity.eyeHeight || 1.62), p.z).floored()
          if (level(bot.blockAt(eye)) >= 0 && ++submerged > MAX_SUBMERGED_TICKS) return finish('submerged_limit')
          if (enteredWater && p.y <= route.landing.y + .28) exiting = true
          if (exiting && along >= 2.50) coasting = true
          const feet = p.floored()
          if (coasting && entity.onGround === true && !entity.isInWater
              && (feet.equals(route.landing) || feet.equals(route.egress)) && Math.hypot(v.x, v.z) <= .06) {
            if (++grounded === 2) return finish('landed')
          } else grounded = 0
          bot.setControlState('forward', !coasting && (exiting || along < 1.44))
        } catch (error) { finish('error', error) }
      }
      try {
        for (const event of contextEvents) bot.on(event, forced)
        options.signal?.addEventListener('abort', cancelled, { once: true })
        timer = setTimeout(() => finish(stopped() ? 'cancelled' : 'timeout'), TIMEOUT_MS)
        // Forced Mineflayer look updates local yaw immediately; the deadline and
        // AbortSignal also cover the await, with no late movement after settling.
        Promise.resolve(bot.look(Math.atan2(-direction.x, -direction.z), 0, true)).then(() => {
          if (done) return
          const problem = commonCheck()
          if (problem) return finish(problem)
          if (!atLip() || !entity.position.floored().equals(route.from)) return finish('unsafe_start')
          if (CONTROLS.some(control => bot.getControlState(control))) return finish('movement_busy')
          if (!route.visible()) return finish('not_visible')
          bot.on('physicsTick', tick)
          started = true
          bot.setControlState('forward', true)
        }).catch(error => finish('error', error))
      } catch (error) { finish('error', error) }
    })
  } finally {
    active.delete(bot)
  }
}

module.exports = { tryShallowCrossing, tryWaterDescent }
