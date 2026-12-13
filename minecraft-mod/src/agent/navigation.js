'use strict'

const { Vec3 } = require('vec3')
const { straightSprintRun } = require('./exploration-movement')
const { createAutoJump, avoidMissedAscent } = require('./vanilla-auto-jump')
const {
  applySprint, climbColumn, exploreExtensionDistance, exploreLegPolicy, hazardName, plausibleTravelMilliseconds,
  releaseSprint, sprintPolicy, sprintVerdict, terrainStandingState
} = require('./navigation-policy')

function floorNode(position) {
  return {
    x: Math.floor(Number(position.x)),
    y: Math.floor(Number(position.y)),
    z: Math.floor(Number(position.z))
  }
}

function horizontalDistance(left, right) {
  return Math.hypot(Number(left.x) - Number(right.x), Number(left.z) - Number(right.z))
}

function spatialDistance(left, right) {
  return Math.hypot(
    Number(left.x) - Number(right.x),
    Number(left.y) - Number(right.y),
    Number(left.z) - Number(right.z)
  )
}

function goalReached(goal, position) {
  return Boolean(position && goal?.isEnd(floorNode(position)))
}

function boundedInteger(value, fallback, min, max) {
  const parsed = Number.parseInt(String(value ?? ''), 10)
  return Number.isFinite(parsed) ? Math.max(min, Math.min(max, parsed)) : fallback
}

function defaultTimeoutMilliseconds(distance) {
  // Budget for terrain detours and repeated chunk loading, capped so a bad goal
  // cannot occupy the Agent indefinitely.
  return Math.max(120_000, Math.min(900_000, Math.ceil(distance / 2) * 1000))
}

/**
 * Raise a caller's timeout to a physically plausible one.
 *
 * `explore` used to pass a flat 3-7 s for legs that were 8-16 blocks away, so
 * the clock - not the terrain - ended most surveys. The floor is computed from
 * the leg's own length at sprint speed with a detour factor, so a genuinely
 * short hop keeps its short budget and a long leg gets the time it needs.
 */
function effectiveTimeoutMilliseconds(requested, distance, options = {}) {
  const floor = plausibleTravelMilliseconds(distance, options)
  if (!Number.isFinite(requested)) return Math.max(floor, defaultTimeoutMilliseconds(distance))
  return requested >= floor ? requested : floor
}

function applyPathfinderCollisionCompatibility(bot, minecraftVersion = bot?.version) {
  const version = String(minecraftVersion || '')
  const physics = bot?.physics
  const applicable = /^1\.21(?:\.|$)/.test(version) && physics != null
  if (!applicable) return { applicable: false, applied: false, version }

  let applied = false
  if (Math.abs(Number(physics.playerHalfWidth) - 0.3) < 1e-9) {
    physics.playerHalfWidth = 0.30001
    applied = true
  }
  if (Math.abs(Number(physics.playerHeight) - 1.8) < 1e-9) {
    physics.playerHeight = 1.80001
    applied = true
  }
  return {
    applicable: true,
    applied,
    version,
    player_half_width: physics.playerHalfWidth,
    player_height: physics.playerHeight
  }
}

async function navigateTo(bot, goals, target, options = {}) {
  if (!bot?.entity?.position || !bot?.pathfinder?.goto) throw new Error('Bot 尚未准备好寻路')
  // Sprint is opt-in per call and owned here: the pathfinder's own
  // `allowSprinting` would otherwise sprint unconditionally on any straight
  // path, including along one-block ledges and the last two blocks before a
  // goal. See `sprintVerdict` in navigation-policy.js for the full rule.
  const sprint = sprintPolicy(options)
  const sprintState = { sprinting: false, reason: 'init' }
  const movements = bot.pathfinder.movements
  const climbingWasDisabled = movements?.mineastrClimbingDisabled
  try {
    return await navigateWithSprint(bot, goals, target, { ...options, sprintPolicy: sprint }, sprintState)
  } finally {
    releaseSprint(bot, sprintState)
    if (movements) {
      if (climbingWasDisabled === undefined) delete movements.mineastrClimbingDisabled
      else movements.mineastrClimbingDisabled = climbingWasDisabled
    }
  }
}

async function navigateWithSprint(bot, goals, target, options, sprintState) {
  const assertActive = typeof options.assertActive === 'function' ? options.assertActive : () => {}
  const emit = typeof options.emit === 'function' ? options.emit : () => {}
  const tolerance = boundedInteger(options.tolerance, 2, 0, 8)
  const segmentLength = boundedInteger(options.segmentLength, 24, 8, 48)
  const stallTimeoutMilliseconds = boundedInteger(options.stallTimeoutMilliseconds, 8_000, 100, 60_000)
  const actionStallTimeoutMilliseconds = boundedInteger(
    options.actionStallTimeoutMilliseconds, 30_000, stallTimeoutMilliseconds, 120_000
  )
  const interactionStallTimeoutMilliseconds = boundedInteger(
    options.interactionStallTimeoutMilliseconds, 2_500, 500, 10_000
  )
  const segmentTimeoutMilliseconds = boundedInteger(options.segmentTimeoutMilliseconds, 45_000, 1_000, 120_000)
  const watchdogIntervalMilliseconds = boundedInteger(options.watchdogIntervalMilliseconds, 500, 25, 5_000)
  const unstuckMovementMilliseconds = boundedInteger(options.unstuckMovementMilliseconds, 900, 100, 2_000)
  const startedAt = Date.now()
  const initialDistance = horizontalDistance(bot.entity.position, target)
  const surveyStart = isExplorationCall(options)
    ? { x: bot.entity.position.x, z: bot.entity.position.z }
    : null
  const timeoutMilliseconds = boundedInteger(
    options.timeoutMilliseconds,
    defaultTimeoutMilliseconds(initialDistance),
    // A caller's own budget is allowed to be short, but it is raised to a
    // physically plausible floor below. Zero here means "derive from distance".
    0,
    900_000
  )
  const budgetDistance = options.exploreLeg === true && Number.isFinite(options.exploreBudgetDistance)
    ? Math.min(initialDistance, Math.max(segmentLength, options.exploreBudgetDistance)) : initialDistance
  const navigationBudget = options.exploreLeg === true || timeoutMilliseconds === 0
    ? effectiveTimeoutMilliseconds(timeoutMilliseconds || null, budgetDistance,
      { sprint: options.sprintPolicy?.enabled !== false && options.sprintEnabled !== false })
    : timeoutMilliseconds
  const startHealth = Number(bot.health)
  const surveyHealthy = () => !options.explorationMovement || !Number.isFinite(startHealth)
    || (bot.health >= (options.minimumHealth ?? 10) && startHealth - bot.health <= 4)
  const underwater = { since: null, recoveries: 0 }
  let attempts = 0
  let consecutiveStalls = 0
  let zeroMovementRecoveries = 0
  let lastServerUnembedRequestAt = 0
  let recoveryOffset = 0
  const openableFailures = new Map()
  const recoveryOffsets = [3, -3, 5, -5]
  let globalRoute = planGlobalRoute(bot.entity.position, target, { ...options, bot })
  let corridor = globalRoute.points
  let routeBackend = globalRoute.backend
  let corridorIndex = 0
  let globalReroutes = 0
  const localAvoidanceZones = []
  const removeLocalAvoidance = installLocalAvoidance(bot, localAvoidanceZones)

  emit({
    type: 'navigation_route_planned',
    backend: routeBackend,
    route_points: corridor.length,
    road_distance: globalRoute.road_distance || null,
    connector_distance: globalRoute.connector_distance || null,
    global_reroutes: globalReroutes
  })

  try {
    while (true) {
      assertActive()
      const current = bot.entity.position
      if (!surveyHealthy()) throw navigationError('探索受到过多伤害，已停止', target, current, attempts, startedAt)
      if (Date.now() - startedAt >= navigationBudget) {
        throw navigationError('寻路超时', target, current, attempts, startedAt)
      }
      if (mustSurface(bot, underwater)) {
        cancelPathfinder(bot)
        if (++underwater.recoveries > 2) throw navigationError('反复进入深水，停止此路线', target, current, attempts, startedAt)
        await swimToAir(bot, {assertActive, emit, isForbidden: options.isForbidden})
        underwater.since = null
        continue
      }
      while (corridorIndex < corridor.length - 1 && corridorPointReached(current, corridor[corridorIndex])) corridorIndex += 1
      const stitchedTarget = corridor[corridorIndex] || target
      if (routeBackend === 'roadweaver-hybrid' && standPositionState(bot, stitchedTarget) === 'invalid') {
        options.roadNetwork?.invalidateNear?.(stitchedTarget)
        globalReroutes += 1
        globalRoute = planGlobalRoute(current, target, {
          ...(globalReroutes <= 3 ? options : { ...options, roadNetwork: null }), bot
        })
        corridor = globalRoute.points
        routeBackend = globalRoute.backend
        corridorIndex = 0
        emit({
          type: 'navigation_road_segment_invalid',
          point: vectorJson(stitchedTarget),
          fallback_backend: routeBackend,
          global_reroutes: globalReroutes
        })
        continue
      }
      const remainingHorizontal = horizontalDistance(current, stitchedTarget)
      const atFinalCorridorPoint = corridorIndex >= corridor.length - 1
      let finalGoal = atFinalCorridorPoint && horizontalDistance(current, target) <= segmentLength
      const ratio = finalGoal || remainingHorizontal === 0 ? 1 : segmentLength / remainingHorizontal
      let checkpoint = finalGoal ? target : remainingHorizontal <= segmentLength ? stitchedTarget : {
        x: current.x + (stitchedTarget.x - current.x) * ratio,
        y: current.y,
        z: current.z + (stitchedTarget.z - current.z) * ratio
      }
      const recoverySegment = recoveryOffset !== 0
      if (recoverySegment) {
        checkpoint = findEscapeCheckpoint(bot, current, stitchedTarget, recoveryOffset, options.roadNetwork)
        finalGoal = false
      }
      const goal = finalGoal
        ? new goals.GoalNear(target.x, target.y, target.z, tolerance)
        : recoverySegment || checkpoint.require_y
          ? new goals.GoalNear(checkpoint.x, checkpoint.y, checkpoint.z, 1)
          : new goals.GoalNearXZ(checkpoint.x, checkpoint.z, 3)

      if (goalReached(goal, current)) {
        if (finalGoal) {
          return await extendExplorationLeg(
            bot, goals, target, options,
            navigationResult(target, current, tolerance, attempts, startedAt, sprintStats(sprintState, startedAt)),
            sprintState, surveyStart
          )
        }
        if (recoverySegment) recoveryOffset = 0
        else if (corridorIndex < corridor.length - 1) corridorIndex += 1
        else throw navigationError('寻路检查点没有进展', target, current, attempts, startedAt)
        continue
      }

      attempts += 1
      const attemptStart = { x: current.x, y: current.y, z: current.z }
      const beforeTargetDistance = spatialDistance(current, target)
      emit({
        type: 'navigation_segment_started',
        attempt: attempts,
        final_segment: finalGoal,
        target: vectorJson(target),
        checkpoint: vectorJson(checkpoint),
        stitched_corridor_points: corridor.length,
        corridor_index: corridorIndex,
        recovery_offset: recoverySegment ? recoveryOffset : 0,
        remaining_distance: round(beforeTargetDistance)
      })

      // A server-described Mod door can have no usable Prismarine registry ID,
      // so mineflayer-pathfinder may not put a toUse action in the first local
      // path. Open a closed hand-operable block only when it lies directly in
      // the short corridor ahead. This happens before A* is allowed to consider
      // digging around it.
      const proactiveInteraction = await activateNearbyOpenable(
        bot, options.blockAwareness, emit, checkpoint, {
          corridorOnly: true,
          authoritativeBlocks: authoritativeNearbyBlocks(options.getServerAwareness)
        }
      )
      if (proactiveInteraction.attempted) {
        cancelPathfinder(bot)
        const key = nodeKey(proactiveInteraction.position || checkpoint)
        if (proactiveInteraction.activated) {
          openableFailures.delete(key)
          consecutiveStalls = 0
          continue
        }
        const failures = (openableFailures.get(key) || 0) + 1
        openableFailures.set(key, failures)
        if (failures >= 2) throw openableNavigationError(proactiveInteraction)
        await sleep(500)
        continue
      }

      let pathError = null
      try {
        await runPathfinderSegment(bot, goal, {
          deadlineMilliseconds: Math.max(
            1,
            Math.min(segmentTimeoutMilliseconds, navigationBudget - (Date.now() - startedAt))
          ),
          stallTimeoutMilliseconds,
          actionStallTimeoutMilliseconds,
          interactionStallTimeoutMilliseconds,
          watchdogIntervalMilliseconds,
          assertActive,
          emit,
          attempt: attempts,
          getServerAwareness: options.getServerAwareness,
          onRoute: options.onRoute,
          observeProgress: options.observeProgress,
          explorationMovement: options.explorationMovement,
          minimumHealth: options.minimumHealth,
          blockAwareness: options.blockAwareness,
          isForbidden: options.isForbidden,
          surveyHealthy,
          mustSurface: () => mustSurface(bot, underwater),
          sprintPolicy: options.sprintPolicy,
          sprintState,
          sprintTarget: checkpoint,
          sprintGoalDistance: () => horizontalDistance(bot.entity.position, target)
        })
      } catch (error) {
        pathError = error
      }
      assertActive()
      if (pathError?.code === 'NAVIGATION_SURFACE_REQUIRED') continue
      if (pathError?.code === 'NAVIGATION_OBSERVATION_STOP') {
        return {
          ...navigationResult(target, bot.entity.position, tolerance, attempts, startedAt,
            sprintStats(sprintState, startedAt)),
          observation_stop: true
        }
      }
      if (pathError?.code === 'NAVIGATION_PROTECTED_BLOCK' || pathError?.code === 'NAVIGATION_SURVEY_DAMAGE') throw pathError
      if (pathError?.code === 'NAVIGATION_CLIMB_STOPPED' || (pathError?.code === 'NAVIGATION_STALLED'
          && pathError.diagnostics?.last_path_update?.route_modes?.includes('climb'))) {
        const moves = bot.pathfinder.movements
        const safe = bot.entity.onGround && standPositionState(bot, bot.entity.position, options) === 'valid'
        if (!safe || !moves || moves.mineastrClimbingDisabled) throw pathError
        moves.mineastrClimbingDisabled = true
        emit({ type: 'navigation_climb_fallback', position: vectorJson(bot.entity.position) })
        continue
      }

      let physicalRecovery = null
      let pathfinderMovedBeforeRecovery = null
      let stalledAvoidancePoint = null
      let serverUnembedSucceeded = false
      if (['NAVIGATION_STALLED', 'NAVIGATION_SERVER_COLLISION'].includes(pathError?.code)) {
        const serverPhysics = authoritativeServerPhysics(options.getServerAwareness)
        if (serverPhysics?.collision_free === false) {
          if (options.allowServerUnembed === false) throw pathError
          // Do not apply blind movement controls while the authoritative server
          // says the player is already inside a block. In indoor builds that
          // used to push the Bot over a platform edge before the conservative
          // server rescue threshold was reached.
          const stalledAt = { ...bot.entity.position }
          pathfinderMovedBeforeRecovery = spatialDistance(attemptStart, stalledAt)
          const canRequest = Date.now() - lastServerUnembedRequestAt >= 10_000
          if (canRequest) {
            lastServerUnembedRequestAt = Date.now()
            emit({
              type: 'navigation_server_unembed_requested',
              attempt: attempts,
              position: vectorJson(stalledAt),
              target: vectorJson(checkpoint),
              zero_movement_recoveries: zeroMovementRecoveries,
              strategy: 'authoritative_collision_lift'
            })
          }
          await sleep(canRequest ? 1_250 : 500)
          assertActive()
          const corrected = bot.entity.position
          const correctedDistance = spatialDistance(stalledAt, corrected)
          physicalRecovery = {
            attempted: false,
            reason: canRequest ? 'server_collision_unembed_requested' : 'server_collision_unembed_cooldown',
            moved_distance: round(correctedDistance),
            start: vectorJson(stalledAt),
            position: vectorJson(corrected)
          }
          if (correctedDistance >= 0.2) {
            zeroMovementRecoveries = 0
            serverUnembedSucceeded = true
          }
          else zeroMovementRecoveries += 1
        } else {
          const interaction = await activateNearbyOpenable(bot, options.blockAwareness, emit, checkpoint, {
            authoritativeBlocks: authoritativeNearbyBlocks(options.getServerAwareness)
          })
          if (interaction.attempted) {
            const key = nodeKey(interaction.position || checkpoint)
            if (!interaction.activated) {
              const failures = (openableFailures.get(key) || 0) + 1
              openableFailures.set(key, failures)
              if (failures >= 2) throw openableNavigationError(interaction)
            } else openableFailures.delete(key)
            consecutiveStalls = Math.max(0, consecutiveStalls - 1)
            continue
          }
          const stalledAt = { ...bot.entity.position }
          pathfinderMovedBeforeRecovery = spatialDistance(attemptStart, stalledAt)
          stalledAvoidancePoint = obstaclePoint(stalledAt, checkpoint)
          addAvoidanceZone(localAvoidanceZones, stalledAvoidancePoint)
          // Blind control bursts bypass the movement graph: in round 137 a
          // forward jump off a dry tread sent the Bot into a river. Terrain
          // actions keep the avoidance/replan but require a checked path.
          physicalRecovery = options.allowPhysicalUnstuck === false || pathError.auto_jump_missed
            ? { attempted: false, reason: 'verified_terrain_route_required' }
            : await performPhysicalUnstuck(bot, stitchedTarget, {
            durationMilliseconds: unstuckMovementMilliseconds,
            lateralOffset: recoveryOffset || (attempts % 2 === 0 ? -3 : 3),
            strategyIndex: consecutiveStalls,
            assertActive,
            emit,
            attempt: attempts,
            roadNetwork: options.roadNetwork,
            isForbidden: options.isForbidden
          })
          assertActive()
          if (physicalRecovery?.attempted && Number(pathfinderMovedBeforeRecovery || 0) < 0.2
              && Number(physicalRecovery.moved_distance || 0) < 0.2) {
            zeroMovementRecoveries += 1
          } else if (Number(physicalRecovery?.moved_distance || 0) >= 0.2) zeroMovementRecoveries = 0
          if (options.allowServerUnembed !== false && zeroMovementRecoveries >= 3
              && Date.now() - lastServerUnembedRequestAt >= 10_000) {
            lastServerUnembedRequestAt = Date.now()
            emit({
              type: 'navigation_server_unembed_requested',
              attempt: attempts,
              position: vectorJson(bot.entity.position),
              target: vectorJson(checkpoint),
              zero_movement_recoveries: zeroMovementRecoveries,
              strategy: physicalRecovery?.strategy || null
            })
            await sleep(1_250)
            assertActive()
          }
        }
      }

      if (serverUnembedSucceeded) {
        // A teleport invalidates both the current path nodes and the movement
        // controls derived from them. Treat the corrected position as a fresh
        // route origin; otherwise the generic "insufficient target progress"
        // branch schedules a lateral escape checkpoint and can walk straight
        // past a nearby indoor goal.
        cancelPathfinder(bot)
        const corrected = bot.entity.position
        globalRoute = planGlobalRoute(corrected, target, { ...options, bot })
        corridor = globalRoute.points
        routeBackend = globalRoute.backend
        corridorIndex = 0
        consecutiveStalls = 0
        recoveryOffset = 0
        emit({
          type: 'navigation_global_replanned',
          backend: routeBackend,
          route_points: corridor.length,
          global_reroutes: globalReroutes,
          reason: 'server_unembed',
          corrected_position: vectorJson(corrected)
        })
        continue
      }

      const actual = bot.entity.position
      if (goalReached(goal, actual)) {
        consecutiveStalls = 0
        emit({
          type: 'navigation_segment_finished',
          attempt: attempts,
          final_segment: finalGoal,
          position: vectorJson(actual),
          remaining_distance: round(spatialDistance(actual, target))
        })
        if (finalGoal) {
          return await extendExplorationLeg(
            bot, goals, target, options,
            navigationResult(target, actual, tolerance, attempts, startedAt, sprintStats(sprintState, startedAt)),
            sprintState, surveyStart
          )
        }
        options.onCheckpoint?.({
          target: vectorJson(target), position: vectorJson(actual), route_backend: routeBackend,
          corridor_index: corridorIndex, route_points: corridor.length, global_reroutes: globalReroutes
        })
        if (recoverySegment) recoveryOffset = 0
        if (!recoverySegment && remainingHorizontal <= segmentLength && corridorIndex < corridor.length - 1) corridorIndex += 1
        continue
      }

      const moved = spatialDistance(attemptStart, actual)
      const progress = beforeTargetDistance - spatialDistance(actual, target)
      let avoidancePoint = null
      if (moved >= 1 && progress >= 0.5) {
        consecutiveStalls = 0
        zeroMovementRecoveries = 0
        recoveryOffset = 0
      } else {
        consecutiveStalls += 1
        recoveryOffset = recoveryOffsets[Math.min(consecutiveStalls - 1, recoveryOffsets.length - 1)]
        avoidancePoint = stalledAvoidancePoint || obstaclePoint(actual, checkpoint)
        addAvoidanceZone(localAvoidanceZones, avoidancePoint)
      }

      emit({
        type: 'navigation_segment_incomplete',
        attempt: attempts,
        final_segment: finalGoal,
        position: vectorJson(actual),
        moved_distance: round(moved),
        target_progress: round(progress),
        pathfinder_error: pathError ? safeMessage(pathError) : null,
        physical_recovery: physicalRecovery,
        consecutive_stalls: consecutiveStalls,
        avoidance_point: avoidancePoint ? vectorJson(avoidancePoint) : null
      })

      if (consecutiveStalls > recoveryOffsets.length && globalReroutes < 3) {
        globalReroutes += 1
        if (routeBackend === 'roadweaver-hybrid') options.roadNetwork?.invalidateNear?.(actual)
        const replanOptions = routeBackend === 'roadweaver-hybrid' && globalReroutes >= 3
          ? { ...options, roadNetwork: null, bot } : { ...options, bot }
        globalRoute = planGlobalRoute(actual, target, replanOptions)
        corridor = globalRoute.points
        routeBackend = globalRoute.backend
        corridorIndex = 0
        consecutiveStalls = 0
        recoveryOffset = 0
        emit({
          type: 'navigation_global_replanned',
          backend: routeBackend,
          route_points: corridor.length,
          global_reroutes: globalReroutes,
          reason: 'repeated_local_stall',
          failed_position: vectorJson(actual)
        })
        continue
      }

      if (consecutiveStalls > recoveryOffsets.length) {
        const reason = pathError ? `寻路失败：${safeMessage(pathError)}` : '寻路未到达检查点且连续无进展'
        throw navigationError(reason, target, actual, attempts, startedAt)
      }
    }
  } finally {
    removeLocalAvoidance()
  }
}

function addAvoidanceZone(zones, point) {
  if (!point || zones.some(existing => spatialDistance(existing, point) < 0.75)) return false
  zones.push(point)
  while (zones.length > 64) zones.shift()
  return true
}

function authoritativeServerPhysics(getServerAwareness) {
  if (typeof getServerAwareness !== 'function') return null
  try {
    const physics = getServerAwareness()?.server_physics
    return physics && typeof physics === 'object' ? physics : null
  } catch (_) {
    return null
  }
}

async function performPhysicalUnstuck(bot, target, options = {}) {
  if (!bot?.entity?.position || typeof bot.setControlState !== 'function'
      || typeof bot.clearControlStates !== 'function') return { attempted: false, reason: 'controls_unavailable' }
  const start = { ...bot.entity.position }
  const escape = findEscapeCheckpoint(
    bot, start, target, Number(options.lateralOffset) || 3, options.roadNetwork
  )
  if (typeof options.isForbidden === 'function') {
    const midpoint = {
      x: (Number(start.x) + Number(escape.x)) / 2,
      y: (Number(start.y) + Number(escape.y)) / 2,
      z: (Number(start.z) + Number(escape.z)) / 2
    }
    if (options.isForbidden(midpoint) || options.isForbidden(escape)) {
      return { attempted: false, reason: 'forbidden_direction' }
    }
  }
  const dx = Number(escape.x) - Number(start.x)
  const dz = Number(escape.z) - Number(start.z)
  if (!Number.isFinite(dx) || !Number.isFinite(dz) || Math.hypot(dx, dz) < 0.5) {
    return { attempted: false, reason: 'no_safe_direction' }
  }
  const durationMilliseconds = boundedInteger(options.durationMilliseconds, 900, 100, 2_000)
  const strategy = recoveryStrategy(options.strategyIndex)
  try {
    options.assertActive?.()
    if (typeof bot.look === 'function') {
      const yaw = Math.atan2(-dx, -dz)
      await bot.look(yaw, 0, true)
    }
    for (const control of strategy.controls) bot.setControlState(control, true)
    const deadline = Date.now() + durationMilliseconds
    while (Date.now() < deadline) {
      options.assertActive?.()
      await new Promise(resolve => setTimeout(resolve, Math.min(100, deadline - Date.now())))
    }
  } finally {
    bot.clearControlStates()
  }
  const moved = spatialDistance(start, bot.entity.position)
  const result = {
    attempted: true,
    strategy: strategy.name,
    moved_distance: round(moved),
    start: vectorJson(start),
    target: vectorJson(escape),
    position: vectorJson(bot.entity.position)
  }
  try {
    options.emit?.({ type: 'navigation_physical_unstuck', attempt: options.attempt, ...result })
  } catch (_) {}
  return result
}

function recoveryStrategy(index) {
  const strategies = [
    { name: 'forward_jump_sprint', controls: ['forward', 'jump', 'sprint'] },
    { name: 'backward_jump', controls: ['back', 'jump'] },
    { name: 'strafe_left_jump', controls: ['left', 'jump', 'sprint'] },
    { name: 'strafe_right_jump', controls: ['right', 'jump', 'sprint'] }
  ]
  return strategies[Math.abs(Number(index) || 0) % strategies.length]
}

function sleep(milliseconds) {
  return new Promise(resolve => setTimeout(resolve, milliseconds))
}

function planGlobalRoute(start, target, options) {
  const road = options.roadNetwork?.plan?.(start, target, options.dimension)
  if (road?.points?.length > 1) return road
  const longDistance = horizontalDistance(start, target) >= 512
  const terrain = longDistance
    ? options.cache?.planLongDistanceCorridor?.(start, target, options.dimension) || []
    : options.cache?.planChunkCorridor?.(start, target, options.dimension) || []
  const canopyPath = findCanopyExitPath(options.bot, start, target, options.blockAwareness)
  const canopyExit = canopyPath.at(-1) || null
  const points = canopyPath.length ? [...canopyPath, ...terrain] : terrain
  return {
    backend: terrain.length
      ? (longDistance ? 'hierarchical-chunk-a-star' : 'chunk-corridor')
      : 'direct-local-a-star',
    points,
    canopy_exit: canopyExit,
    canopy_path_points: canopyPath.length
  }
}

function corridorPointReached(current, point) {
  return point?.require_y ? spatialDistance(current, point) <= 3 : horizontalDistance(current, point) <= 5
}

/** The argument signature `explore()` uses for its loose survey candidates.
 *
 * `explore` dispatches a candidate as
 * `navigate(candidate.p, candidate.exact ? 0 : 1, candidate.exact ? 3 : 7, observeProgress)`
 * (survival-actions.js). Precise landings - a stair step, a cave mouth, a
 * controlled drop - always use tolerance 0 and a 3-5 s budget; `near()` uses
 * tolerance = its approach range (2) with the 18 s default. Only the loose
 * exploration candidate is `(1, 7)`.
 */
const EXPLORE_LOOSE_TOLERANCE = 1
const EXPLORE_LOOSE_SECONDS = 7

/**
 * Whether this call is an exploration survey rather than a precise landing.
 *
 * A precise step is judged by whether the Bot ended on one exact cell, so
 * extending it would break the caller's own post-condition. Two independent
 * signals are accepted:
 *
 * * a progress observer (which only the mineral seeks install), and
 * * the loose explore signature above, which is how a wood or stone survey is
 *   dispatched - exactly the surveys that used to shuffle 5-15 blocks.
 *
 * `options.exploreLeg` lets a caller or a test opt in or out explicitly, so
 * this never depends on guessing alone.
 */
function isExplorationCall(options) {
  if (options.exploreLeg === false) return false
  if (options.exploreLeg === true) return true
  if (typeof options.observeProgress === 'function') return true
  const tolerance = boundedInteger(options.tolerance, -1, -1, 8)
  const seconds = boundedInteger(options.timeoutMilliseconds, -1, -1, 900_000)
  return tolerance === EXPLORE_LOOSE_TOLERANCE
    && seconds === EXPLORE_LOOSE_SECONDS * 1_000
}

/**
 * Continue an exploration leg past the requested cell, along the same bearing.
 *
 * The baseline this fixes (364 real surveys, 25 recorded rounds) is a median of
 * 7.7 blocks per survey and a hard maximum of 14.5: the walk never left the
 * 5-15 block ring `explore` samples. The extension only ever lands on a cell
 * that is (a) the same terrace (|dy| <= 1), (b) reachable through a connected
 * chain of standable cells, and (c) not adjacent to liquid or lava. It is
 * abandoned silently if no such chain exists, so a survey that could already
 * complete today still completes.
 */
function extendedExploreTarget(bot, target, options = {}, start = bot?.entity?.position) {
  if (!isExplorationCall(options) || !start || !target) return null
  const arrival = bot?.entity?.position
  if (!arrival) return null
  // Use the outbound bearing between block centers, never the residual
  // offset between the bot's arrival and the integer goal coordinates.
  const startX = Math.floor(start.x) + 0.5
  const startZ = Math.floor(start.z) + 0.5
  const targetX = Math.floor(target.x) + 0.5
  const targetZ = Math.floor(target.z) + 0.5
  const bearingX = targetX - startX
  const bearingZ = targetZ - startZ
  const requested = Math.hypot(bearingX, bearingZ)
  if (!(requested > 0.5)) return null
  const extra = exploreExtensionDistance(requested, options)
  if (extra <= 0) return null
  const policy = exploreLegPolicy(options)
  const stepX = bearingX / requested
  const stepZ = bearingZ / requested
  const goal = Math.min(policy.maxDistance, requested + extra)
  const forbidden = typeof options.isForbidden === 'function' ? options.isForbidden : () => false
  const dimension = typeof options.dimension === 'function' ? options.dimension() : options.dimension
  const baseY = Math.floor(Number(target.y))
  const forward = (x, z) => (x - targetX) * stepX + (z - targetZ) * stepZ
  const arrivalForward = Math.max(0, forward(arrival.x, arrival.z))
  let best = null
  let progress = 0
  // Sample the forward chain from the target, not the route already walked.
  // A far cell behind a wall is not a longer survey, it is a failed survey.
  for (let offset = 1; requested + offset <= goal; offset++) {
    const cell = {
      x: Math.floor(targetX + stepX * offset),
      y: baseY,
      z: Math.floor(targetZ + stepZ * offset)
    }
    if (cell.x === best?.x && cell.z === best?.z) continue
    const standing = { x: cell.x, y: cell.y, z: cell.z }
    if (forbidden(standing, dimension)) break
    // Same terrace only: a survey that climbs or descends is a different walk.
    if (Math.abs(standing.y - baseY) > policy.maxStep) break
    const support = safeBlockAt(bot, { x: cell.x, y: cell.y - 1, z: cell.z })
    if (!support || support.boundingBox === 'empty') break
    if (hazardName(support)) break
    if (standPositionState(bot, standing) !== 'valid') break
    if (adjacentHazard(bot, standing)) break
    // The cell in between must be walkable too, otherwise this would ask the
    // pathfinder for a jump the survey is not allowed to make.
    if (!isSafeStandPosition(bot, { x: cell.x, y: cell.y, z: cell.z })) break
    const cellForward = forward(cell.x + 0.5, cell.z + 0.5)
    if (cellForward <= arrivalForward) continue
    best = standing
    progress = cellForward - arrivalForward
  }
  if (!best || progress < policy.minExtension) return null
  const reached = Math.hypot(best.x + 0.5 - startX, best.z + 0.5 - startZ)
  return { target: best, requested_distance: round(requested), extended_distance: round(reached) }
}

function adjacentHazard(bot, position) {
  for (const [dx, dz] of [[1, 0], [-1, 0], [0, 1], [0, -1]]) {
    for (const dy of [-1, 0, 1]) {
      if (hazardName(safeBlockAt(bot, { x: position.x + dx, y: position.y + dy, z: position.z + dz }))) return true
    }
  }
  return false
}

/**
 * After a survey reaches its requested cell, try one bounded extension.
 *
 * A failure here is not a survey failure: the walk already produced the
 * observation the caller asked for, so the original result is returned and the
 * caller loses nothing but the extra distance.
 */
async function extendExplorationLeg(bot, goals, target, options, result, sprintState, surveyStart) {
  if (!surveyStart) return result
  let extension = null
  try {
    extension = extendedExploreTarget(bot, target, options, surveyStart)
  } catch (_) {
    return result
  }
  if (!extension) return result
  const from = { ...bot.entity.position }
  try {
    const before = horizontalDistance(bot.entity.position, target)
    const remaining = extension.extended_distance - extension.requested_distance
    const extended = await navigateWithSprint(bot, goals, extension.target, {
      ...options,
      tolerance: 1,
      timeoutMilliseconds: effectiveTimeoutMilliseconds(
        plausibleTravelMilliseconds(Math.max(1, remaining)), extension.extended_distance,
        { sprint: options.sprintPolicy?.enabled !== false }
      ),
      // The extension is one bounded leg; it must not extend itself again.
      exploreLeg: false
    }, sprintState)
    const walked = horizontalDistance(from, bot.entity.position)
    if (walked < 1 && !extended.observation_stop) return result
    try {
      options.emit?.({
        type: 'navigation_explore_leg_extended',
        requested_distance: extension.requested_distance,
        extended_distance: round(walked),
        target: vectorJson(extension.target),
        position: vectorJson(bot.entity.position),
        before_distance: round(before)
      })
    } catch (_) {}
    return {
      ...extended,
      observation_stop: extended.observation_stop === true || result.observation_stop === true,
      explore_extension: { requested_distance: extension.requested_distance, extended_distance: round(walked) }
    }
  } catch (error) {
    // The requested leg already succeeded; a refused extension is not a fault.
    try { cancelPathfinder(bot) } catch (_) {}
    try { options.assertActive?.() } catch (activeError) { throw activeError }
    return result
  }
}

/**
 * Cells of the local path the pathfinder is currently following.
 *
 * The verdict must judge the *actual* next steps, not the straight line to the
 * checkpoint: a path that bends into a one-block ledge looks open from a
 * bearing and is a cliff from the corridor. `bot.pathfinder` keeps its node
 * list in closure scope and exposes no accessor, so the segment runner records
 * the last `path_update` it received into the sprint state.
 */
function sprintLookaheadCells(bot, fallbackTarget, limit, recorded = null) {
  const cells = []
  for (const node of Array.isArray(recorded) ? recorded : []) {
    if (!node || !Number.isFinite(Number(node.x))) continue
    cells.push({ x: Math.floor(Number(node.x)), y: Math.floor(Number(node.y)), z: Math.floor(Number(node.z)) })
    if (cells.length >= limit) break
  }
  if (!cells.length && fallbackTarget) {
    const start = bot?.entity?.position
    if (start) {
      const dx = Number(fallbackTarget.x) - Number(start.x)
      const dz = Number(fallbackTarget.z) - Number(start.z)
      const span = Math.hypot(dx, dz)
      if (span > 0.5) {
        const stepX = dx / span
        const stepZ = dz / span
        for (let step = 1; step <= limit; step++) {
          cells.push({
            x: Math.floor(Number(start.x) + stepX * step),
            y: Math.floor(Number(start.y)),
            z: Math.floor(Number(start.z) + stepZ * step)
          })
        }
      }
    }
  }
  return cells
}

/**
 * Decide and apply sprint for the next lookahead window.
 *
 * Rate-limited by `policy.intervalMilliseconds` because each verdict samples
 * the world, but a refusal is applied immediately - the whole point of the
 * governor is that releasing sprint cannot wait for the next tick.
 */
function governSprint(bot, options, state, checkpoint, goalDistance) {
  const policy = state.policy || (state.policy = sprintPolicy(options))
  const now = Date.now()
  if (now - (state.lastCheck || 0) < policy.intervalMilliseconds && state.lastVerdict) {
    return state.lastVerdict
  }
  state.lastCheck = now
  const cells = sprintLookaheadCells(bot, checkpoint, policy.lookahead, state.pathCells)
  const verdict = sprintVerdict(bot, {
    ...policy,
    sprintPolicy: policy,
    cells,
    goalDistance,
    roofed: options.sprintRoofed === true
  })
  state.lastVerdict = verdict
  const applied = applySprint(bot, verdict, state)
  if (applied.changed) {
    try {
      options.emit?.({
        type: 'navigation_sprint_changed',
        sprint: applied.sprint,
        reason: applied.reason,
        position: vectorJson(bot.entity.position),
        goal_distance: round(goalDistance)
      })
    } catch (_) {}
  }
  state.sprintSamples = (state.sprintSamples || 0) + 1
  if (applied.sprint) state.sprintTicks = (state.sprintTicks || 0) + 1
  return verdict
}

function isLeafLike(block) {
  const name = String(block?.name || block?.displayName || '').toLowerCase()
  return /(?:^|_)(?:leaves|leaf|foliage)(?:$|_)/.test(name) || /leaves$/.test(name)
}

function findCanopyExit(bot, current, target) {
  return findCanopyExitPath(bot, current, target).at(-1) || null
}

function findCanopyExitPath(bot, current, target, blockAwareness = null) {
  if (!bot?.entity) return []
  const awareness = typeof blockAwareness === 'function' ? blockAwareness : () => null
  const start = floorNode(current)
  const startSupport = { x: start.x, y: start.y - 1, z: start.z }
  if (!isLeafSupport(safeBlockAt(bot, startSupport), awareness(startSupport))) return []
  const queue = [{ point: start, cost: 0 }]
  const best = new Map([[nodeKey(start), 0]])
  const cameFrom = new Map()
  let selected = null
  let expanded = 0
  while (queue.length && expanded < 2048) {
    queue.sort((left, right) => left.cost - right.cost)
    const currentNode = queue.shift()
    const node = currentNode.point
    if (currentNode.cost !== best.get(nodeKey(node))) continue
    expanded += 1
    const supportPos = { x: node.x, y: node.y - 1, z: node.z }
    if (horizontalDistance(start, node) >= 2
        && !isLeafSupport(safeBlockAt(bot, supportPos), awareness(supportPos))) {
      selected = node
      break
    }
    for (const [dx, dz] of [[1, 0], [-1, 0], [0, 1], [0, -1]]) {
      const x = node.x + dx
      const z = node.z + dz
      if (horizontalDistance(start, { x, z }) > 18) continue
      let next = null
      for (let y = node.y + 1; y >= node.y - 3; y--) {
        const candidate = { x, y, z }
        if (isSafeStandPositionAuthoritative(bot, candidate, awareness)) {
          next = candidate
          break
        }
      }
      if (!next) continue
      const nextSupport = { x: next.x, y: next.y - 1, z: next.z }
      const leafPenalty = isLeafSupport(safeBlockAt(bot, nextSupport), awareness(nextSupport)) ? 6 : 0
      const verticalPenalty = Math.max(0, node.y - next.y) * 0.5
      const targetGain = horizontalDistance(node, target) - horizontalDistance(next, target)
      const cost = currentNode.cost + 1 + leafPenalty + verticalPenalty - targetGain * 0.1
      const key = nodeKey(next)
      if (cost >= (best.get(key) ?? Infinity)) continue
      best.set(key, cost)
      cameFrom.set(key, node)
      queue.push({ point: next, cost })
    }
  }
  if (!selected) return []
  const path = []
  let cursor = selected
  while (nodeKey(cursor) !== nodeKey(start)) {
    path.push({ ...cursor, require_y: true, purpose: 'canopy_exit' })
    cursor = cameFrom.get(nodeKey(cursor))
    if (!cursor) return []
  }
  path.reverse()
  return path.filter((point, index) => index === path.length - 1 || index % 3 === 2
    || point.y !== path[Math.max(0, index - 1)].y)
}

function nodeKey(point) {
  return `${Math.floor(point.x)},${Math.floor(point.y)},${Math.floor(point.z)}`
}

function isLeafSupport(block, known) {
  return known?.leaf === true || isLeafLike(block)
}

function isSafeStandPositionAuthoritative(bot, point, awareness) {
  const supportPos = { x: point.x, y: point.y - 1, z: point.z }
  const headPos = { x: point.x, y: point.y + 1, z: point.z }
  const supportKnown = awareness(supportPos)
  const feetKnown = awareness(point)
  const headKnown = awareness(headPos)
  const support = safeBlockAt(bot, supportPos)
  const feet = safeBlockAt(bot, point)
  const head = safeBlockAt(bot, headPos)
  const supportSolid = supportKnown ? supportKnown.collision === true : support?.boundingBox !== 'empty'
  const feetPassable = feetKnown ? feetKnown.collision === false
    || (feetKnown.open === true && feetKnown.center_passable !== false) : passable(feet)
  const headPassable = headKnown ? headKnown.collision === false
    || (headKnown.open === true && headKnown.center_passable !== false) : passable(head)
  return supportSolid && feetPassable && headPassable && !supportKnown?.hazard
}

async function activateNearbyOpenable(bot, blockAwareness, emit = () => {}, target = null, options = {}) {
  if (!bot?.entity?.position || typeof bot.activateBlock !== 'function') return { activated: false }
  const awareness = typeof blockAwareness === 'function' ? blockAwareness : () => null
  const origin = floorNode(bot.entity.position)
  const candidates = []
  const seen = new Set()
  const consider = (position, knownOverride = null) => {
    const key = nodeKey(position)
    if (seen.has(key)) return
    seen.add(key)
    const block = safeBlockAt(bot, position)
    const name = String(block?.name || '').toLowerCase()
    const known = knownOverride || awareness(position)
    if (!known?.openable && !/(?:door|trapdoor|fence_gate)$/.test(name)) return
    if (/(?:^|_)iron_(?:door|trapdoor)$/.test(name)) return
    if (known?.hand_openable === false || known?.open === true || blockOpen(block) === true) return
    const distance = spatialDistance(origin, position)
    let directionPenalty = 0
    if (target) {
      const tx = Number(target.x) - Number(origin.x)
      const tz = Number(target.z) - Number(origin.z)
      const bx = Number(position.x) - Number(origin.x)
      const bz = Number(position.z) - Number(origin.z)
      const targetLength = Math.hypot(tx, tz) || 1
      const forward = (tx * bx + tz * bz) / targetLength
      if (forward <= 0) return
      directionPenalty = Math.abs(tx * bz - tz * bx) / targetLength
      if (options.corridorOnly && (directionPenalty > 1.25 || forward > 5)) return
    }
    if (block) candidates.push({ block, position, distance, score: distance + directionPenalty, known })
  }
  for (const known of Array.isArray(options.authoritativeBlocks) ? options.authoritativeBlocks : []) {
    if (!known?.openable || ![known.x, known.y, known.z].every(Number.isFinite)) continue
    const position = { x: Math.floor(known.x), y: Math.floor(known.y), z: Math.floor(known.z) }
    if (Math.abs(position.y - origin.y) > 2 || horizontalDistance(position, origin) > 5) continue
    consider(position, known)
  }
  for (let y = -1; y <= 2; y++) {
    for (let x = -2; x <= 2; x++) {
      for (let z = -2; z <= 2; z++) {
        consider({ x: origin.x + x, y: origin.y + y, z: origin.z + z })
      }
    }
  }
  candidates.sort((left, right) => left.score - right.score)
  const candidate = candidates[0]
  if (!candidate?.block) return { activated: false, attempted: false }
  try {
    await bot.activateBlock(candidate.block)
    for (let attempt = 0; attempt < 7; attempt++) {
      await sleep(350)
      const refreshed = safeBlockAt(bot, candidate.position)
      const refreshedKnown = awareness(candidate.position)
      if (blockOpen(refreshed) === true || refreshedKnown?.open === true) {
        emit({ type: 'navigation_openable_activated', position: vectorJson(candidate.position),
          block: candidate.known?.id || candidate.block.name || null })
        return { activated: true, attempted: true, position: candidate.position }
      }
    }
    emit({ type: 'navigation_openable_unchanged', position: vectorJson(candidate.position),
      block: candidate.known?.id || candidate.block.name || null })
    return { activated: false, attempted: true, position: candidate.position,
      block: candidate.known?.id || candidate.block.name || null,
      error: 'openable state unchanged' }
  } catch (error) {
    return { activated: false, attempted: true, position: candidate.position,
      block: candidate.known?.id || candidate.block.name || null, error: safeMessage(error) }
  }
}

function authoritativeNearbyBlocks(getServerAwareness) {
  try {
    const awareness = typeof getServerAwareness === 'function' ? getServerAwareness() : null
    return Array.isArray(awareness?.nearby_blocks) ? awareness.nearby_blocks : []
  } catch (_) {
    return []
  }
}

function openableNavigationError(interaction) {
  const position = interaction?.position ? vectorJson(interaction.position) : null
  const error = new Error(`无法确认门已打开；为保护建筑停止寻路${position ? ` (${position.x}, ${position.y}, ${position.z})` : ''}`)
  error.code = 'NAVIGATION_OPENABLE_FAILED'
  error.interaction = interaction
  return error
}

function blockOpen(block) {
  try {
    const value = block?.getProperties?.()?.open
    return typeof value === 'boolean' ? value : null
  } catch (_) {
    return null
  }
}

function obstaclePoint(current, target) {
  const dx = Number(target.x) - Number(current.x)
  const dz = Number(target.z) - Number(current.z)
  const length = Math.hypot(dx, dz) || 1
  return {
    x: Number(current.x) + dx / length,
    y: Number(current.y),
    z: Number(current.z) + dz / length
  }
}

function localAvoidanceCost(block, zones) {
  if (!block?.position || !Array.isArray(zones)) return 0
  return zones.some(zone =>
    Math.abs(Number(block.position.y) - Number(zone.y)) <= 2 &&
    horizontalDistance(block.position, zone) <= 1.75
  ) ? 32 : 0
}

function installLocalAvoidance(bot, zones) {
  const exclusions = bot?.pathfinder?.movements?.exclusionAreasStep
  if (!Array.isArray(exclusions)) return () => {}
  const avoidance = block => localAvoidanceCost(block, zones)
  exclusions.push(avoidance)
  return () => {
    const index = exclusions.indexOf(avoidance)
    if (index >= 0) exclusions.splice(index, 1)
  }
}

function recoveryCheckpoint(current, target, lateralOffset) {
  const dx = Number(target.x) - Number(current.x)
  const dz = Number(target.z) - Number(current.z)
  const length = Math.hypot(dx, dz) || 1
  const forward = Math.min(4, length)
  const unitX = dx / length
  const unitZ = dz / length
  return {
    x: Number(current.x) + unitX * forward - unitZ * lateralOffset,
    y: Number(current.y),
    z: Number(current.z) + unitZ * forward + unitX * lateralOffset
  }
}

function findEscapeCheckpoint(bot, current, target, lateralOffset, roadNetwork = null) {
  if (typeof bot?.blockAt !== 'function') return recoveryCheckpoint(current, target, lateralOffset)
  const originY = Math.floor(Number(current.y))
  const desired = recoveryCheckpoint(current, target, lateralOffset)
  const candidates = []
  for (let radius = 3; radius <= 12; radius += 3) {
    for (let step = 0; step < 16; step++) {
      const angle = (Math.PI * 2 * step) / 16
      const x = Math.floor(Number(current.x) + Math.cos(angle) * radius)
      const z = Math.floor(Number(current.z) + Math.sin(angle) * radius)
      for (let y = originY + 3; y >= originY - 6; y--) {
        const point = { x, y, z }
        if (!isSafeStandPosition(bot, point)) continue
        const targetGain = spatialDistance(current, target) - spatialDistance(point, target)
        const desiredDistance = spatialDistance(point, desired)
        const verticalPenalty = Math.abs(y - originY) * 1.5
        const roadDistance = Math.min(32, Number(roadNetwork?.distanceToRoad?.(point) ?? 32))
        const support = safeBlockAt(bot, { x, y: y - 1, z })
        const leafPenalty = isLeafLike(support) ? 6 : 0
        candidates.push({ point, score: targetGain * 2 - desiredDistance - verticalPenalty - roadDistance * 0.15 - leafPenalty })
        break
      }
    }
    if (candidates.length >= 4) break
  }
  candidates.sort((left, right) => right.score - left.score)
  return candidates[0]?.point || recoveryCheckpoint(current, target, lateralOffset)
}

function isSafeStandPosition(bot, point) {
  return standPositionState(bot, point) === 'valid'
}

function standPositionState(bot, point, options) {
  return terrainStandingState(bot, new Vec3(point.x, point.y, point.z).floored(), {
    awarenessAt: options?.blockAwareness, isForbidden: options?.isForbidden
  })
}

function passable(block) {
  const name = String(block?.name || '')
  return block?.boundingBox === 'empty' && !/(?:lava|fire|cobweb|sweet_berry_bush|powder_snow)/i.test(name)
}

function safeBlockAt(bot, position) {
  try {
    const point = position instanceof Vec3
      ? position : new Vec3(Number(position.x), Number(position.y), Number(position.z))
    return bot.blockAt(point, false)
  } catch (_) { return null }
}

function waterAt(block) {
  return block?.name === 'water' || block?.name === 'bubble_column' || block?.getProperties?.()?.waterlogged === true
}

function navigationEye(bot) {
  const {x, y, z} = bot.entity.position
  return new Vec3(x, y + (bot.entity.eyeHeight || 1.62), z)
}

function mustSurface(bot, state) {
  if (!waterAt(safeBlockAt(bot, navigationEye(bot)))) {
    state.since = null
    return false
  }
  state.since ??= Date.now()
  return (Number.isFinite(bot.oxygenLevel) && bot.oxygenLevel <= 12) || Date.now() - state.since >= 2000
}

async function swimToAir(bot, {assertActive, emit, isForbidden}) {
  emit({type: 'navigation_swim_recovery_started', position: vectorJson(bot.entity.position)})
  let clearSamples = 0
  try {
    for (let tick = 0; tick < 50; tick++) {
      assertActive()
      const eye = navigationEye(bot)
      const current = safeBlockAt(bot, eye)
      if (current && !waterAt(current)) {
        if (++clearSamples >= 3) {
          emit({type: 'navigation_swim_recovery_completed', position: vectorJson(bot.entity.position)})
          return
        }
      } else clearSamples = 0
      const above = eye.offset(0, .55, 0)
      const overhead = safeBlockAt(bot, above)
      if (!overhead || isForbidden?.(above) || !passable(overhead)) {
        if (clearSamples === 0) break
        bot.setControlState('jump', false)
      } else bot.setControlState('jump', true)
      await sleep(100)
    }
    const error = new Error('上浮失败：上方没有可安全抵达的空气')
    error.code = 'NAVIGATION_SWIM_BLOCKED'
    emit({type: 'navigation_swim_recovery_failed', position: vectorJson(bot.entity.position)})
    throw error
  } finally {
    bot.setControlState('jump', false)
  }
}

function runPathfinderSegment(bot, goal, options) {
  const startedAt = Date.now()
  let lastProgressAt = startedAt
  let blockActionStartedAt = null
  const segmentStartPosition = { ...bot.entity.position }
  const initialGoalDistance = distanceToGoal(goal, segmentStartPosition)
  let lastPosition = { ...bot.entity.position }
  let settled = false
  let interval = null
  let deadline = null
  let lastPathUpdate = null
  let lastPathReset = null
  let earlyResolve = null
  let incompletePlan = null
  const sprintState = options.sprintState || { sprinting: false }
  if (options.sprintPolicy) sprintState.policy = options.sprintPolicy

  return new Promise((resolve, reject) => {
    let jumpOwned = false
    let climb = null
    let climbEdges = []
    const autoJump = createAutoJump(bot, goal, { awarenessAt: options.blockAwareness, isForbidden: options.isForbidden,
      emit: options.emit, onMiss: reason => stopWith('NAVIGATION_STALLED', '一格起跳未确认落地，需重新寻路', { auto_jump_missed: reason }) })
    const previousJump = bot.pathfinder.mineastrAutoJump
    const restoreMissedAscent = avoidMissedAscent(bot, bot.pathfinder.movements)
    const resetJump = () => autoJump.reset('movement_reset')
    const climbOptions = { awarenessAt: options.blockAwareness, isForbidden: options.isForbidden,
      minimumHealth: options.minimumHealth }
    const climbHealth = bot.health
    const onPathUpdate = results => {
      // Pathfinder 2.4.5 projects empty collision nodes onto the nearest
      // support (one rung too low in a vine column). Preserve centered rungs.
      for (const node of Array.isArray(results?.path) ? results.path : []) {
        if (!node.climbTo) continue
        Object.assign(node, { x: node.climbTo.x + .5, y: node.climbTo.y, z: node.climbTo.z + .5 })
      }
      autoJump.notePath(results?.path)
      const edges = describeRouteEdges(bot, results?.path)
      lastPathUpdate = summarizePathUpdate(bot, results, edges)
      climbEdges = edges.filter(edge => edge.modes.includes('climb'))
      if (edges.some(edge => edge.mode !== 'walk')) options.emit?.({ type: 'navigation_route_modes',
        attempt: options.attempt, edges: edges.filter(edge => edge.mode !== 'walk').slice(0, 24) })
      sprintState.pathCells = Array.isArray(results?.path) ? results.path.map(node => ({
        ...floorNode(node), action: Boolean(node.parkour || node.toBreak?.length || node.toPlace?.length || node.toUse?.length)
      })) : []
      options.onRoute?.(Array.isArray(results?.path) ? results.path : [])
    }
    const onPathReset = reason => {
      lastPathReset = String(reason || 'unknown').slice(0, 80)
      autoJump.reset(lastPathReset)
      if (!climb) climbEdges = []
      sprintState.pathCells = []
      options.onRoute?.([])
    }
    const onPhysicsTick = () => {
      if (settled) return
      if (options.observeTick) {
        try {
          options.assertActive()
          if (options.observeTick()) {
            finish(null, { observation_stop: true })
            cancelPathfinder(bot)
            return
          }
        } catch (error) {
          finish(error)
          cancelPathfinder(bot)
          return
        }
      }
      if (options.surveyHealthy?.() === false) {
        stopWith('NAVIGATION_SURVEY_DAMAGE', '探索受到过多伤害，已停止')
        return
      }
      const p = bot.entity.position
      if (autoJump.active) return // the ordinary ascent owns this movement tick
      const cell = floorNode(p)
      if (!climb && typeof bot.setControlState === 'function') {
        const first = climbEdges.findIndex(edge => edge.from.x === cell.x && edge.from.z === cell.z
          && edge.from.y === cell.y)
        if (first >= 0) {
          const edge = climbEdges[first]
          const direction = Math.sign(edge.to.y - edge.from.y)
          let last = edge.to
          for (const next of climbEdges.slice(first + 1)) {
            if (next.from.x !== last.x || next.from.y !== last.y || next.from.z !== last.z
                || Math.sign(next.to.y - next.from.y) !== direction) break
            last = next.to
          }
          climb = { start: cell, goal: last, direction, since: Date.now() }
        }
      }
      if (climb) {
        const done = climb.direction > 0 ? p.y >= climb.goal.y : p.y < climb.goal.y + .30
        if (done) {
          climbEdges = climbEdges.filter(edge => edge.from.x !== climb.start.x || edge.from.z !== climb.start.z
            || (edge.from.y - climb.start.y) * climb.direction < 0
            || (climb.goal.y - edge.to.y) * climb.direction < 0)
          bot.setControlState('jump', false)
          jumpOwned = false
          climb = null
        } else {
          if (cell.x !== climb.start.x || cell.z !== climb.start.z
              || !climbColumn(bot, cell, climbOptions) || Date.now() - climb.since > 2600
              || (Number.isFinite(climbHealth) && climbHealth - bot.health > 4)) {
            stopWith('NAVIGATION_CLIMB_STOPPED', '攀爬条件改变或超时，已停止')
            return
          }
          for (const control of ['forward', 'back', 'left', 'right', 'sprint', 'sneak']) bot.setControlState(control, false)
          bot.setControlState('jump', climb.direction > 0)
          jumpOwned = true
          return
        }
      }
      if (!options.explorationMovement || !bot.entity.onGround) return
      if (!bot.getControlState?.('forward') || bot.getControlState?.('jump')
          || distanceToGoal(goal, bot.entity.position) < 6) return
      const cells = straightSprintRun(bot, sprintState.pathCells, options.isForbidden)
      if (!cells.length || !sprintVerdict(bot, { sprintPolicy: options.sprintPolicy, cells }).sprint) return
      // Run after the pathfinder's physics listener; otherwise it clears these
      // flags before Mineflayer can use them on the following tick.
      bot.setControlState('sprint', true)
      bot.setControlState('jump', true)
      jumpOwned = true
      try { options.emit?.({ type: 'navigation_sprint_jump', position: vectorJson(bot.entity.position) }) } catch (_) {}
    }
    const onGoalReached = reachedGoal => {
      if (reachedGoal === goal || goalReached(goal, bot.entity.position)) {
        finish(null, { elapsed_ms: Date.now() - startedAt, early_resolve: earlyResolve })
      }
    }
    bot.on?.('path_update', onPathUpdate)
    bot.on?.('path_reset', onPathReset)
    bot.on?.('goal_reached', onGoalReached)
    if (options.observeTick && bot.prependListener) bot.prependListener('physicsTick', onPhysicsTick)
    else bot.on?.('physicsTick', onPhysicsTick)

    const finish = (error, value) => {
      if (settled) return
      settled = true
      if (interval) clearInterval(interval)
      if (deadline) clearTimeout(deadline)
      bot.removeListener?.('path_update', onPathUpdate)
      bot.removeListener?.('path_reset', onPathReset)
      bot.removeListener?.('goal_reached', onGoalReached)
      bot.removeListener?.('path_interaction_failed', onInteractionFailed)
      bot.removeListener?.('path_dig_protected', onProtectedDig)
      bot.removeListener?.('physicsTick', onPhysicsTick)
      for (const event of ['forcedMove', 'path_stop', 'goal_updated']) bot.removeListener?.(event, resetJump)
      autoJump.reset('segment_finished')
      if (error) autoJump.noteUnselected()
      restoreMissedAscent()
      if (bot.pathfinder.mineastrAutoJump === autoJump) {
        if (previousJump === undefined) delete bot.pathfinder.mineastrAutoJump
        else bot.pathfinder.mineastrAutoJump = previousJump
      }
      if (jumpOwned) {
        bot.setControlState('jump', false)
        bot.setControlState('sprint', false)
      }
      sprintState.pathCells = []
      // Sprint must never survive the segment: the next caller may be a
      // 1-block hop onto a ledge, and a stale flag would carry the speed over.
      releaseSprint(bot, sprintState)
      options.onRoute?.([])
      if (error) reject(error)
      else resolve(value)
    }
    const stopWith = (code, message, extra = {}) => {
      const diagnostics = pathfinderDiagnostics(
        bot, lastPathUpdate, lastPathReset, earlyResolve, incompletePlan, options.getServerAwareness
      )
      cancelPathfinder(bot)
      const error = new Error(message)
      error.code = code
      Object.assign(error, extra, { diagnostics })
      try {
        options.emit({
          type: 'navigation_watchdog_triggered',
          attempt: options.attempt,
          code,
          position: vectorJson(bot.entity.position),
          ...extra,
          diagnostics
        })
      } catch (_) {}
      finish(error)
    }
    const onInteractionFailed = error => stopWith(
      'NAVIGATION_INTERACTION_FAILED', `方块交互失败：${safeMessage(error)}`, { interaction_failed: true }
    )
    const onProtectedDig = block => stopWith(
      'NAVIGATION_PROTECTED_BLOCK', '自动寻路拒绝破坏建筑结构', {
        protected_block: blockJsonForNavigation(block)
      }
    )
    bot.on?.('path_interaction_failed', onInteractionFailed)
    bot.on?.('path_dig_protected', onProtectedDig)

    let pathPromise
    bot.pathfinder.mineastrAutoJump = autoJump
    for (const event of ['forcedMove', 'path_stop', 'goal_updated']) bot.on?.(event, resetJump)
    try {
      pathPromise = bot.pathfinder.goto(goal)
    } catch (error) {
      finish(error)
      return
    }
    Promise.resolve(pathPromise).then(value => {
      if (goalReached(goal, bot.entity.position)) {
        finish(null, value)
        return
      }
      const goalProgress = initialGoalDistance - distanceToGoal(goal, bot.entity.position)
      if (horizontalDistance(segmentStartPosition, bot.entity.position) >= 1 && goalProgress >= 0.5) {
        finish(null, value)
        return
      }
      // mineflayer-pathfinder 2.4.5 resolves goto() when a path_update contains
      // an empty path, even when the goal has not been reached. This is common
      // just after login while the surrounding chunks are still arriving. Keep
      // the goal alive so chunk_loaded can trigger a new plan, and let the real
      // movement watchdog decide whether this segment is genuinely stalled.
      earlyResolve = {
        elapsed_ms: Date.now() - startedAt,
        position: vectorJson(bot.entity.position),
        path_update: lastPathUpdate
      }
      try {
        options.emit({
          type: 'navigation_pathfinder_early_resolve',
          attempt: options.attempt,
          ...earlyResolve
        })
      } catch (_) {}
    }, error => {
      if (['NoPath', 'Timeout'].includes(String(error?.name)) && !goalReached(goal, bot.entity.position)) {
        // goto() rejects as soon as the initial A* result is incomplete, but
        // mineflayer-pathfinder assigns its best partial path immediately after
        // emitting path_update. Do not replace the goal before that path can be
        // followed to the loaded-chunk boundary; chunk_loaded will then replan.
        incompletePlan = {
          reason: String(error.name),
          elapsed_ms: Date.now() - startedAt,
          position: vectorJson(bot.entity.position),
          path_update: lastPathUpdate
        }
        try {
          options.emit({
            type: 'navigation_pathfinder_incomplete_plan',
            attempt: options.attempt,
            ...incompletePlan
          })
        } catch (_) {}
        return
      }
      finish(error)
    })

    interval = setInterval(() => {
      if (settled) return
      try {
        options.assertActive()
      } catch (error) {
        cancelPathfinder(bot)
        finish(error)
        return
      }
      const now = Date.now()
      const current = bot.entity.position
      if (options.mustSurface?.()) {
        stopWith('NAVIGATION_SURFACE_REQUIRED', '连续潜水，需要先上浮换气')
        return
      }
      const serverPhysics = authoritativeServerPhysics(options.getServerAwareness)
      if (serverPhysics?.collision_free === false) {
        stopWith('NAVIGATION_SERVER_COLLISION', '服务端检测到玩家碰撞嵌入', {
          inactive_ms: now - lastProgressAt,
          server_collision: true
        })
        return
      }
      if (spatialDistance(lastPosition, current) >= 0.2) {
        lastPosition = { ...current }
        lastProgressAt = now
      }
      const activeInteraction = Boolean(bot.pathfinder.isInteracting?.())
      const activeBlockAction = Boolean(bot.pathfinder.isMining?.() || bot.pathfinder.isBuilding?.())
      if (!activeInteraction && !activeBlockAction && options.observeProgress) {
        try {
          if (options.observeProgress()) {
            cancelPathfinder(bot)
            const error = new Error('途中发现可采目标，停下重新观察')
            error.code = 'NAVIGATION_OBSERVATION_STOP'
            finish(error)
            return
          }
        } catch (error) {
          cancelPathfinder(bot)
          finish(error)
          return
        }
      }
      if (activeBlockAction && blockActionStartedAt == null) blockActionStartedAt = now
      if (!activeBlockAction) blockActionStartedAt = null
      // Sprint is re-decided on every watchdog tick. A refusal is applied at
      // once; a grant waits for the next sample, so the cost stays bounded and
      // the Bot never accelerates into a corner it has already entered.
      if (options.sprintState) {
        try {
          const goalDistance = typeof options.sprintGoalDistance === 'function'
            ? Number(options.sprintGoalDistance()) : distanceToGoal(goal, current)
          governSprint(bot, options, sprintState, options.sprintTarget || null, goalDistance)
        } catch (_) {
          releaseSprint(bot, sprintState)
        }
      }
      const allowedIdle = activeInteraction
        ? options.interactionStallTimeoutMilliseconds
        : activeBlockAction ? options.actionStallTimeoutMilliseconds : options.stallTimeoutMilliseconds
      const idleReferenceAt = activeInteraction || activeBlockAction
        ? Math.max(lastProgressAt, blockActionStartedAt)
        : lastProgressAt
      if (now - idleReferenceAt >= allowedIdle) {
        stopWith('NAVIGATION_STALLED', '局部寻路长时间没有产生实际位移', {
          inactive_ms: now - idleReferenceAt,
          block_action_active: activeBlockAction,
          interaction_active: activeInteraction
        })
      }
    }, options.watchdogIntervalMilliseconds)
    interval.unref?.()

    deadline = setTimeout(() => {
      stopWith('NAVIGATION_SEGMENT_TIMEOUT', '局部寻路超过单段时间预算', {
        elapsed_ms: Date.now() - startedAt
      })
    }, options.deadlineMilliseconds)
    deadline.unref?.()
  })
}

function distanceToGoal(goal, position) {
  if (!position || !Number.isFinite(Number(goal?.x)) || !Number.isFinite(Number(goal?.z))) return Infinity
  const dx = Number(goal.x) - Number(position.x)
  const dz = Number(goal.z) - Number(position.z)
  if (!Number.isFinite(Number(goal?.y))) return Math.hypot(dx, dz)
  return Math.hypot(dx, Number(goal.y) - Number(position.y), dz)
}

function describeRouteEdges(bot, path) {
  if (!Array.isArray(path)) return []
  let from = floorNode(bot.entity.position)
  return path.map(node => {
    const to = floorNode(node)
    const modes = []
    if (node.toUse?.length) modes.push('door')
    if (node.toBreak?.length) modes.push('dig')
    if (node.toPlace?.length) modes.push('scaffold')
    if (node.routeMode === 'climb') modes.push('climb')
    if (node.parkour) modes.push('parkour')
    if (waterAt(safeBlockAt(bot, to))) modes.push('swim')
    if (!modes.length) modes.push('walk')
    const edge = { from: node.climbFrom || from, to: node.climbTo || to, mode: modes[0], modes, cost: finiteOrNull(node.cost),
      break_count: node.toBreak?.length || 0, place_count: node.toPlace?.length || 0,
      drop_height: Math.max(0, from.y - to.y) }
    from = to
    return edge
  })
}

function summarizePathUpdate(bot, results, edges = describeRouteEdges(bot, results?.path)) {
  const path = Array.isArray(results?.path) ? results.path : []
  const routeModes = [...new Set(edges.flatMap(edge => edge.modes))]
  const action = path.find(node => node?.toBreak?.length || node?.toPlace?.length || node?.toUse?.length)
  return {
    status: String(results?.status || 'unknown').slice(0, 40),
    path_length: path.length,
    route_modes: routeModes,
    visited_nodes: finiteOrNull(results?.visitedNodes),
    generated_nodes: finiteOrNull(results?.generatedNodes),
    first_action: action ? {
      position: vectorJson(action),
      to_break: (action.toBreak || []).slice(0, 3).map(position => blockDiagnostic(bot, position)),
      to_place_count: Array.isArray(action.toPlace) ? action.toPlace.length : 0,
      to_use: (action.toUse || []).slice(0, 3).map(position => blockDiagnostic(bot, position))
    } : null
  }
}

function pathfinderDiagnostics(bot, lastPathUpdate, lastPathReset, earlyResolve = null, incompletePlan = null,
  getServerAwareness = null) {
  let serverAuthority = null
  try { serverAuthority = typeof getServerAwareness === 'function' ? getServerAwareness()?.server_physics || null : null } catch (_) {}
  return {
    on_ground: Boolean(bot?.entity?.onGround),
    is_in_water: Boolean(bot?.entity?.isInWater),
    velocity: bot?.entity?.velocity ? vectorJson(bot.entity.velocity) : null,
    moving: Boolean(bot?.pathfinder?.isMoving?.()),
    mining: Boolean(bot?.pathfinder?.isMining?.()),
    building: Boolean(bot?.pathfinder?.isBuilding?.()),
    interacting: Boolean(bot?.pathfinder?.isInteracting?.()),
    controls: {
      forward: Boolean(bot?.controlState?.forward),
      jump: Boolean(bot?.controlState?.jump),
      sprint: Boolean(bot?.controlState?.sprint)
    },
    last_path_reset: lastPathReset,
    last_path_update: lastPathUpdate,
    early_resolve: earlyResolve,
    incomplete_plan: incompletePlan,
    server_authority: serverAuthority
  }
}

function blockDiagnostic(bot, position) {
  let name = null
  try { name = bot?.blockAt?.(position, false)?.name || null } catch (_) {}
  return { position: vectorJson(position), name: name ? String(name).slice(0, 100) : null }
}

function blockJsonForNavigation(block) {
  return {
    name: block?.name ? String(block.name).slice(0, 100) : null,
    position: block?.position ? vectorJson(block.position) : null,
    server_authoritative: Boolean(block?.serverAuthoritative),
    structure_protected: Boolean(block?.mineastrBreakProtected)
  }
}

function finiteOrNull(value) {
  return Number.isFinite(value) ? Number(value) : null
}

function cancelPathfinder(bot) {
  try {
    if (typeof bot.pathfinder.setGoal === 'function') bot.pathfinder.setGoal(null)
    else bot.pathfinder.stop?.()
  } catch (_) {
    try { bot.pathfinder.stop?.() } catch (_) {}
  }
  try { bot.clearControlStates?.() } catch (_) {}
}

function navigationResult(target, actual, tolerance, attempts, startedAt, sprintStats = null) {
  return {
    target: vectorJson(target),
    actual: vectorJson(actual),
    remaining_distance: round(spatialDistance(actual, target)),
    tolerance,
    path_segments: attempts,
    elapsed_ms: Date.now() - startedAt,
    ...(sprintStats ? { sprint: sprintStats } : {})
  }
}

/**
 * Sprint telemetry for one navigation call.
 *
 * The task receipt needs the ratio, not just the flag, so a round can be
 * compared against the 4.32 / 5.61 blocks-per-second physics baseline in the
 * progress journal.
 */
function sprintStats(state, startedAt) {
  const samples = Number(state?.sprintSamples) || 0
  const sprinted = Number(state?.sprintTicks) || 0
  return {
    samples,
    sprint_samples: sprinted,
    sprint_ratio: samples > 0 ? round(sprinted / samples) : 0,
    elapsed_ms: Date.now() - startedAt,
    last_reason: String(state?.lastVerdict?.reason || '')
  }
}

function navigationError(reason, target, actual, attempts, startedAt = Date.now()) {
  const error = new Error(
    `${reason}；目标=(${round(target.x)}, ${round(target.y)}, ${round(target.z)})，` +
    `当前位置=(${round(actual.x)}, ${round(actual.y)}, ${round(actual.z)})，` +
    `剩余=${round(spatialDistance(actual, target))} 格，尝试段数=${attempts}`
  )
  error.code = 'NAVIGATION_FAILED'
  error.navigation = navigationResult(target, actual, null, attempts, startedAt)
  return error
}

function vectorJson(value) {
  return { x: round(value.x), y: round(value.y), z: round(value.z) }
}

function round(value) {
  return Math.round(Number(value) * 100) / 100
}

function safeMessage(error) {
  return String(error?.message || error || 'unknown error').replace(/[\r\n\t]+/g, ' ').slice(0, 300)
}

module.exports = {
  applyPathfinderCollisionCompatibility,
  defaultTimeoutMilliseconds,
  effectiveTimeoutMilliseconds,
  extendExplorationLeg,
  extendedExploreTarget,
  governSprint,
  sprintLookaheadCells,
  sprintStats,
  floorNode,
  goalReached,
  horizontalDistance,
  localAvoidanceCost,
  navigateTo,
  obstaclePoint,
  performPhysicalUnstuck,
  recoveryStrategy,
  recoveryCheckpoint,
  findEscapeCheckpoint,
  findCanopyExit,
  findCanopyExitPath,
  isSafeStandPosition,
  planGlobalRoute,
  activateNearbyOpenable,
  runPathfinderSegment,
  spatialDistance
}
