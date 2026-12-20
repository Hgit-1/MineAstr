'use strict'

const { follow } = require('./follow')
const { routeTask, nextTaskIndex } = require('./task-routing')
const pendingTasks = []
const fs = require('node:fs')
const crypto = require('node:crypto')
const http = require('node:http')
const net = require('node:net')
const path = require('node:path')
const mineflayer = require('mineflayer')
const { pathfinder, Movements, goals } = require('mineflayer-pathfinder')
const { Vec3 } = require('vec3')
const { installExplorationParkour } = require('./exploration-movement')
const { applyPathfinderCollisionCompatibility, navigateTo, runPathfinderSegment } = require('./navigation')
const { rememberPickupSource, takePickupBaseline, tryPickupStep, tryOrePickupView } = require('./pickup-approach')
const { walkCaveLeg } = require('./cave-walk')
const { createNavigationRecorder } = require('./record-navigation')
const { opticalHit, opticalTarget, eyePosition, loadedSight, physicalTarget } = require('./optical-ray')
const { ChunkNavigationCache } = require('./chunk-cache')
const { applyNavigationPolicy, dryPickupStances, estimateDryDetour, installAuthoritativeWorldCollision, installClimbPhysics, installDryTerrainLandings, nearbyStationSites, terrainLiquid, withDryPickupMovement } = require('./navigation-policy')
const { executeJoinCommands, initialJoinCommandState, parseJoinCommands } = require('./join-commands')
const { createCombatController, isAttackableHostile, isRetreatThreat } = require('./combat')
const { SURVIVAL_ACTIONS, executeSurvivalAction, canProbeSoil, isSupportingBot, validDrop, treadSupportCell, navigationCanBreak } = require('./survival-actions')
const { TerrainRouteStore, runIdFromTaskId, worldKey } = require('./terrain-routes')
const { terrainMemoryFor, trackFootfalls } = require('./terrain-memory')
const { PolicyScorer } = require('./policy-scorer')
const { createAuthorityChannel, heldItemMatches } = require('./authority-channel')
const TERRAIN_TASKS = new Set(['soil_staircase', 'stair_exit', 'cave_enter', 'cave_inspect', 'cave_exit', 'survey_terrain', 'mine_descent'])
const { RoadNetwork } = require('./road-network')
const { RESUMABLE_TYPES, TaskStore } = require('./task-store')
const { taskProtectedRegions, insideTaskRegion, hasTaskProtection } = require('./task-protection')
const { canPauseNavigation, navigationThreatName, resumeNavigationRecord, suspendNavigationRecord } = require('./task-lifecycle')
const { AgentEventBuffer } = require('./agent-events')
const { CompanionController } = require('./companion')
const { executeInventoryTask } = require('./inventory-actions')
const { HumanBehaviorController } = require('./human-behavior')
const { executeHumanAction } = require('./human-actions')
const { executeCodeAction } = require('./code-runtime')
const { structureVeto, structureVetoAt, vetoThreshold } = require('./structure-veto')
const { executeWorkAction } = require('./work-actions')
const { dryResourceLanding, offerableDigTarget } = require('./dig-candidates')
const { version: runtimeVersion } = require('./package.json')
const {
  createObservationChannel,
  observationIntervalFromEnv,
  richObservationEnabled
} = require('./observation-channel')

const token = process.env.MINEASTR_AGENT_TOKEN || ''
const dataDir = process.env.MINEASTR_AGENT_DATA_DIR || process.cwd()
const terrainWorld = worldKey(dataDir)
function currentTerrainMemory(owner) {
  if (bot !== owner || !activeTask?.survival || activeTask.state !== 'running') return null
  return terrainMemoryFor(owner, terrainWorld, runIdFromTaskId(activeTask.task_id), normalizeDimension(owner.game?.dimension))
}
const host = process.env.MINEASTR_MC_HOST || '127.0.0.1'
const port = parseInteger(process.env.MINEASTR_MC_PORT, 25565, 1, 65535)
let username = validMinecraftUsername(process.env.MINEASTR_AGENT_USERNAME) || 'MineAstrBot'
const version = process.env.MINEASTR_MC_VERSION || false
const auth = process.env.MINEASTR_AGENT_AUTH === 'microsoft' ? 'microsoft' : 'offline'
const viewDistance = parseInteger(process.env.MINEASTR_AGENT_VIEW_DISTANCE, 32, 2, 32)
const joinCommands = parseJoinCommands(process.env.MINEASTR_AGENT_JOIN_COMMANDS)
const joinCommandDelayMs = parseInteger(process.env.MINEASTR_AGENT_JOIN_COMMAND_DELAY_MS, 1000, 0, 5000)
const joinCommandSettleMs = parseInteger(process.env.MINEASTR_AGENT_JOIN_COMMAND_SETTLE_MS, 1500, 0, 10000)
const neoForgeQuery = decodeBase64(process.env.MINEASTR_NEOFORGE_QUERY_B64)
const neoForgeComponentCount = parseInteger(process.env.MINEASTR_NEOFORGE_COMPONENT_COUNT, 0, 0, 100000)
const serverAuthorityEnabled = process.env.MINEASTR_SERVER_AUTHORITY === 'true'
const useProxyProtocol = process.env.MINEASTR_PROXY_PROTOCOL === 'true'
const configuredSessionPolicy = String(process.env.MINEASTR_AGENT_SESSION_POLICY || 'on_demand').toLowerCase()
const sessionPolicy = ['on_demand', 'players_online', 'always'].includes(configuredSessionPolicy)
  ? configuredSessionPolicy : 'on_demand'
const idleDisconnectSeconds = parseInteger(process.env.MINEASTR_AGENT_IDLE_DISCONNECT_SECONDS, 60, 0, 3600)
const forbiddenRegions = parseForbiddenRegions(process.env.MINEASTR_FORBIDDEN_REGIONS || '')
const neoForgeCustomPackets = neoForgeQuery ? {
  '1.21': {
    play: { toClient: { types: {
      packet_declare_recipes: 'restBuffer',
      // Modded item data components use dynamically negotiated registry IDs.
      // Parsing them with vanilla IDs corrupts the stream; keep the Bot online
      // with inventory features degraded until registry-aware codecs are loaded.
      packet_window_items: 'restBuffer',
      packet_set_slot: 'restBuffer'
    } } }
  }
} : undefined
const maxBodyBytes = 128 * 1024
const navigationAllowDigging = process.env.MINEASTR_NAV_ALLOW_DIGGING === 'true'
const navigationAllowPlacing = process.env.MINEASTR_NAV_ALLOW_PLACING === 'true'
const navigationDigCost = parseInteger(process.env.MINEASTR_NAV_DIG_COST, 12, 1, 99)
const navigationStructureBreakCost = parseInteger(process.env.MINEASTR_NAV_STRUCTURE_BREAK_COST, 70, 1, 99)
const navigationPlaceCost = parseInteger(process.env.MINEASTR_NAV_PLACE_COST, 18, 1, 99)
const navigationLiquidCost = parseInteger(process.env.MINEASTR_NAV_LIQUID_COST, 8, 1, 99)
const roadWeaverRoutingEnabled = process.env.MINEASTR_ROADWEAVER_ROUTING_ENABLED !== 'false'
const resumeInterruptedNavigation = process.env.MINEASTR_RESUME_INTERRUPTED_NAVIGATION !== 'false'
const combatEnabled = process.env.MINEASTR_COMBAT_ENABLED !== 'false'
const combatRadius = parseInteger(process.env.MINEASTR_COMBAT_RADIUS, 6, 3, 16)
const combatMinimumHealth = parseInteger(process.env.MINEASTR_COMBAT_MIN_HEALTH, 10, 1, 20)
const combatAttackCooldownMilliseconds = parseInteger(process.env.MINEASTR_COMBAT_ATTACK_COOLDOWN_MS, 650, 250, 2000)
const companionEnabled = process.env.MINEASTR_COMPANION_ENABLED === 'true'
const companionLingerSeconds = parseInteger(process.env.MINEASTR_COMPANION_LINGER_SECONDS, 600, 60, 3600)
const humanBehaviorEnabled = process.env.MINEASTR_HUMAN_BEHAVIOR_ENABLED !== 'false'
const humanBehaviorIntensity = parseInteger(process.env.MINEASTR_HUMAN_BEHAVIOR_INTENSITY, 50, 0, 100)
const socialDistance = parseInteger(process.env.MINEASTR_SOCIAL_DISTANCE, 3, 2, 8)
const navigationCache = new ChunkNavigationCache(path.join(dataDir, 'navigation-cache'), {
  maxChunks: parseInteger(process.env.MINEASTR_NAV_CACHE_MAX_CHUNKS, 2048, 64, 16384)
})
// Rich observation is opt-in. When the switch is off this stays null and every
// call site below is a single null check, so the legacy observe() payload and
// its cost are untouched.
const richObservation = richObservationEnabled()
  ? createObservationChannel({ intervalMs: observationIntervalFromEnv() })
  : null

let bot = null
let state = 'standby'
let lastError = ''
let activeTask = null
let activeTaskArgs = null
let activeTaskRegions = []
let taskExecution = null
let taskSequence = 0
const recentTasks = new Map()
const fencedTasks = new Set()
let reconnectTimer = null
let idleDisconnectTimer = null
let taskConnectionTimer = null
let stopping = false
let connectionBlocked = false
let sessionDisconnecting = false
let sessionReady = false
const navigationRecorder = createNavigationRecorder(process.env.MINEASTR_RECORD_NAV_TRACE,
  () => sessionReady ? bot?.entity?.position : null)
let humanPlayerCount = 0
let humanPlayers = []
let wakeReason = null
let idleDisconnectAt = 0
let connectedAt = 0
let connectionStartedAt = 0
let connectionAttempts = 0
let lastDisconnectError = ''
let navigationCompatibility = null
let combatController = null
let eating = false
let retreating = false
let hunting = false
let serverAwareness = {}
// The server's own tick counter, mirrored from every /session push. It is the
// only honest source for CommandBudget decay; see command-budget.js.
let serverTickValue = null
let nearbyBlockAwareness = new Map()
let survivalTimer = null
let selfCareRunning = false
let neoForgeNegotiated = false
let taskGeneration = 0
const observedCustomChannels = new Set()
let lastProtocolDiagnostic = null
let lastPhysicalRecovery = null
let pendingSessionExit = null
let lastSessionExit = null
let lastDeathAt = 0
let joinCommandState = initialJoinCommandState(joinCommands.length)
const agentEvents = new AgentEventBuffer(128)
let companionController = null
let humanBehaviorController = null

const waypointFile = path.join(dataDir, 'waypoints.json')
let waypointData = loadWaypointData()
const roadNetwork = new RoadNetwork(path.join(dataDir, 'road-network.json'), { enabled: roadWeaverRoutingEnabled })
const taskStore = new TaskStore(path.join(dataDir, 'tasks.json'), { resumeEnabled: resumeInterruptedNavigation })
const terrainRoutes = new TerrainRouteStore(path.join(dataDir, 'terrain-routes.json'))
// Learned candidate re-ranker. Constructed lazily so a disabled deployment never
// touches the model file, and so a missing model is a no-op rather than a crash.
const policyScorer = new PolicyScorer()
// Bounded history of dispatched survival ops, the model's "recent actions" input.
const recentOps = []
const authorityChannel = createAuthorityChannel({ serverTick: () => serverTickValue })
let restoredNavigationTask = false
restoreTaskState()

function parseInteger(value, fallback, min, max) {
  const parsed = Number.parseInt(String(value ?? ''), 10)
  return Number.isFinite(parsed) ? Math.max(min, Math.min(max, parsed)) : fallback
}

function safeError(error) {
  let value = error?.message || error || 'unknown error'
  if (typeof value === 'object') {
    try { value = JSON.stringify(value) } catch (_) { value = String(value) }
  }
  return String(value).replace(/[\r\n\t]+/g, ' ').slice(0, 500)
}

function validMinecraftUsername(value) {
  const candidate = String(value || '').trim()
  return /^[A-Za-z0-9_]{3,16}$/.test(candidate) ? candidate : null
}

function decodeBase64(value) {
  if (!value) return null
  try {
    const decoded = Buffer.from(value, 'base64')
    return decoded.length ? decoded : null
  } catch (_) {
    return null
  }
}

function parseForbiddenRegions(value) {
  return String(value).split(/\r?\n/).map(line => {
    const fields = line.split(',').map(field => field.trim())
    if (fields.length !== 7) return null
    const numbers = fields.slice(1).map(Number)
    if (numbers.some(number => !Number.isFinite(number))) return null
    return {
      dimension: fields[0],
      minX: Math.min(numbers[0], numbers[3]), minY: Math.min(numbers[1], numbers[4]), minZ: Math.min(numbers[2], numbers[5]),
      maxX: Math.max(numbers[0], numbers[3]), maxY: Math.max(numbers[1], numbers[4]), maxZ: Math.max(numbers[2], numbers[5])
    }
  }).filter(Boolean)
}

function isForbidden(position, dimension = bot?.game?.dimension) {
  if (!position) return false
  const normalized = normalizeDimension(dimension)
  return (hasTaskProtection(activeTask, activeTaskRegions) && insideTaskRegion(activeTaskRegions, position, normalized))
    || forbiddenRegions.some(region => normalizeDimension(region.dimension) === normalized &&
    position.x >= region.minX && position.x <= region.maxX &&
    position.y >= region.minY && position.y <= region.maxY &&
    position.z >= region.minZ && position.z <= region.maxZ)
}

function normalizeDimension(value) {
  const dimension = String(value || '')
  if (dimension === 'overworld') return 'minecraft:overworld'
  if (dimension === 'the_nether' || dimension === 'nether') return 'minecraft:the_nether'
  if (dimension === 'the_end' || dimension === 'end') return 'minecraft:the_end'
  return dimension
}

function validateRestoredTask(task, args) {
  if (!args || typeof args !== 'object') return '持久化任务缺少参数'
  if (task.survival) return '生存调度动作必须由原存档重新核对'
  const target = task.task_type === 'goto_waypoint' ? waypointData.waypoints[String(args.id || '')] : args
  if (!target) return '要恢复的路径点已不存在'
  const x = Number(target.x), y = Number(target.y), z = Number(target.z)
  if (![x, y, z].every(Number.isFinite)) return '要恢复的目标坐标无效'
  const dimension = target.dimension || args.dimension || 'minecraft:overworld'
  let regions
  try { regions = taskProtectedRegions(args.protected_regions) } catch (error) { return error.message }
  if (isForbidden({ x, y, z }, dimension) || insideTaskRegion(regions, { x, y, z }, normalizeDimension(dimension))) {
    return '要恢复的目标位于 Agent 禁区'
  }
  return null
}

function restoreTaskState() {
  const restored = taskStore.restore(validateRestoredTask)
  recentTasks.clear()
  for (const task of restored.recentTasks) {
    if (task?.task_id) recentTasks.set(task.task_id, task)
  }
  if (!restored.activeTask) {
    persistTasks()
    return
  }
  activeTask = { ...restored.activeTask, run_id: ++taskGeneration }
  activeTaskArgs = restored.activeTaskArgs
  activeTaskRegions = taskProtectedRegions(activeTaskArgs?.protected_regions)
  restoredNavigationTask = true
  persistTasks()
}

function persistTasks(activeOverride = undefined, argsOverride = undefined) {
  const candidate = activeOverride === undefined ? activeTask : activeOverride
  const args = argsOverride === undefined ? activeTaskArgs : argsOverride
  const resumableActive = candidate && ['waiting_for_connection', 'running', 'suspended'].includes(candidate.state)
    ? candidate : null
  taskStore.save(resumableActive, args, recentTasks.values())
}

function emit(record) {
  const event = agentEvents.append({ time_ms: Date.now(), ...record })
  if (record?.type === 'navigation_physical_unstuck') lastPhysicalRecovery = event
  navigationRecorder?.movement(event)
  process.stdout.write(`${JSON.stringify(event)}\n`)
}

companionController = new CompanionController(path.join(dataDir, 'companion.json'), {
  enabled: companionEnabled,
  lingerSeconds: companionLingerSeconds,
  emit,
  getBot: () => bot,
  shouldPause: () => !bot || !sessionReady || sessionDisconnecting || eating || retreating || hunting
    || activeTask?.state === 'running' || bot.isUsingHeldItem || bot.pathfinder?.isMining?.()
    || bot.pathfinder?.isBuilding?.() || bot.pathfinder?.isInteracting?.()
    || Boolean(nearbySurvivalThreat())
})

humanBehaviorController = new HumanBehaviorController({
  enabled: companionEnabled && humanBehaviorEnabled,
  intensity: humanBehaviorIntensity,
  socialDistance,
  emit,
  getBot: () => bot,
  getCompanion: () => companionController.status(),
  shouldPause: () => !bot || !sessionReady || sessionDisconnecting || eating || retreating || hunting
    || activeTask?.state === 'running' || bot.isUsingHeldItem || bot.pathfinder?.isMining?.()
    || bot.pathfinder?.isBuilding?.() || bot.pathfinder?.isInteracting?.()
    || Boolean(nearbySurvivalThreat())
})

function taskNeedsSession() {
  return ['waiting_for_connection', 'running', 'suspended'].includes(activeTask?.state)
    || companionController.needsSession(humanPlayerCount, humanPlayers)
}

function maintenanceNeedsSession() {
  return eating || retreating || hunting
}

// Cells offered to the planner as probe candidates. They are visible but not
// walked, so a staircase must never record them as travelled ground.
let lastProbeCells = new Set()

function awarenessAt(position) {
  if (!position) return null
  return nearbyBlockAwareness.get(`${Math.floor(position.x)},${Math.floor(position.y)},${Math.floor(position.z)}`) || null
}

// Only a door/gate-like block is worth protecting from the cutter. Blocking
// every "openable" block also blocked cobblestone next to the crafting table
// the Bot itself had placed, which stalled the stone chain for a whole round.
const PROTECTED_OPENABLE = /(_door|_trapdoor|_fence_gate)$/
function automaticNavigationBreakAllowed(block) {
  if (hasTaskProtection(activeTask, activeTaskRegions) && isForbidden(block?.position)) return false
  const known = awarenessAt(block?.position)
  if (structureVeto(block?.position, { awarenessAt })) return false
  if (known?.openable && PROTECTED_OPENABLE.test(String(block?.name || known?.id || ''))) return false
  const origin = bot?.entity?.position
  if (!origin) return true
  // Only a door at the Bot's own level can plausibly be the thing it is
  // trapped behind. A surface door 4 blocks up used to veto every cut, which
  // made deep mining impossible (round 46: can_break:nearby_door:stone at y=58).
  return !(Array.isArray(serverAwareness?.nearby_blocks) ? serverAwareness.nearby_blocks : [])
    .some(entry => entry?.openable && PROTECTED_OPENABLE.test(String(entry?.id || entry?.name || ''))
      && Math.abs(Number(entry.y) - Number(origin.y)) <= 1
      && Math.hypot(Number(entry.x) - Number(origin.x), Number(entry.z) - Number(origin.z)) <= 6)
}

function desiredWakeReason() {
  if (['waiting_for_connection', 'running', 'suspended'].includes(activeTask?.state)) {
    return activeTask?.task_type === 'chat' ? 'conversation_task' : 'task'
  }
  if (companionController.needsSession(humanPlayerCount, humanPlayers)) return 'companion'
  if (maintenanceNeedsSession()) return 'self_care'
  if (sessionPolicy === 'always') return 'always'
  if (sessionPolicy === 'players_online' && humanPlayerCount > 0) return 'players_online'
  return null
}

function clearIdleDisconnect() {
  if (idleDisconnectTimer) clearTimeout(idleDisconnectTimer)
  idleDisconnectTimer = null
  idleDisconnectAt = 0
}

function reconcileSession() {
  if (stopping) return
  const desired = desiredWakeReason()
  wakeReason = desired
  if (desired) {
    clearIdleDisconnect()
    if (!bot && !reconnectTimer && !connectionBlocked) connectBot()
    return
  }
  if (!bot) {
    clearIdleDisconnect()
    state = 'standby'
    return
  }
  if (idleDisconnectTimer) return
  const delayMs = idleDisconnectSeconds * 1000
  idleDisconnectAt = Date.now() + delayMs
  idleDisconnectTimer = setTimeout(() => {
    idleDisconnectTimer = null
    idleDisconnectAt = 0
    if (desiredWakeReason() || !bot) return reconcileSession()
    sessionDisconnecting = true
    sessionReady = false
    state = 'disconnecting_idle'
    pendingSessionExit = {
      code: 'idle_standby', expected: true,
      detail: `按需会话闲置 ${idleDisconnectSeconds} 秒后进入待机`
    }
    emit({
      type: 'bot_idle_disconnect',
      idle_seconds: idleDisconnectSeconds,
      last_task: activeTask ? {
        task_id: activeTask.task_id,
        task_type: activeTask.task_type,
        state: activeTask.state,
        message: activeTask.message || null
      } : null
    })
    try { bot.quit('MineAstr on-demand standby') } catch (_) { bot.end?.('MineAstr on-demand standby') }
  }, delayMs)
  idleDisconnectTimer.unref()
}

function scheduleConnect() {
  if (stopping || connectionBlocked || reconnectTimer || !desiredWakeReason()) return
  reconnectTimer = setTimeout(() => {
    reconnectTimer = null
    reconcileSession()
  }, 5000)
  reconnectTimer.unref()
}

function connectBot() {
  if (stopping || bot || !desiredWakeReason()) return
  sessionDisconnecting = false
  sessionReady = false
  joinCommandState = initialJoinCommandState(joinCommands.length)
  state = 'connecting'
  connectionStartedAt = Date.now()
  connectionAttempts += 1
  neoForgeNegotiated = false
  try {
    const options = {
      host, port, username, auth, version, viewDistance, hideErrors: true,
      customPackets: neoForgeCustomPackets,
      plugins: { craft: !neoForgeQuery }
    }
    if (useProxyProtocol) options.connect = connectWithProxyProtocol
    const created = mineflayer.createBot(options)
    bot = created
    const connectionTimeout = setTimeout(() => {
      if (bot !== created || state !== 'connecting') return
      lastError = `Minecraft 登录超时（协议状态 ${created._client?.state || 'unknown'}）`
      lastDisconnectError = lastError
      pendingSessionExit = { code: 'login_timeout', expected: false, detail: lastError }
      emit({ type: 'bot_connection_timeout', error: lastError })
      try { created.quit('MineAstr login timeout') } catch (_) { created.end?.('MineAstr login timeout') }
    }, 30_000)
    connectionTimeout.unref()
    const recentProtocolFrames = []
    const recentProtocolPackets = []
    const recordFrame = frame => {
      if (!Buffer.isBuffer(frame)) return
      recentProtocolFrames.push({ bytes: frame.length, prefix: frame.subarray(0, 12).toString('hex') })
      while (recentProtocolFrames.length > 8) recentProtocolFrames.shift()
    }
    created._client.decompressor?.prependListener('data', recordFrame)
    created._client.once('set_compression', () => created._client.decompressor?.prependListener('data', recordFrame))
    created._client.once('compress', () => created._client.decompressor?.prependListener('data', recordFrame))
    created.loadPlugin(pathfinder)
    created._client.on('custom_payload', packet => handleNeoForgePayload(created, packet))
    created._client.on('game_state_change', packet => {
      // Minecraft 1.21.1 sends a zero value when opening the vanilla End credits.
      if (created.version === '1.21.1' && activeTask?.survival && activeTask.task_type === 'enter_portal'
          && normalizeDimension(created.game?.dimension) === 'minecraft:the_end'
          && (packet.reason === 4 || packet.reason === 'win_game') && packet.gameMode === 0) {
        created._client.write('client_command', { actionId: 0 })
      }
    })
    created._client.on('packet', (data, metadata) => {
      recentProtocolPackets.push({
        state: metadata?.state || null,
        name: metadata?.name || null
      })
      while (recentProtocolPackets.length > 20) recentProtocolPackets.shift()
      const channel = data?.channel || data?.identifier || null
      if (metadata?.name?.includes('custom') && channel && !observedCustomChannels.has(channel)) {
        observedCustomChannels.add(channel)
        emit({
          type: 'protocol_custom_payload',
          state: metadata.state,
          name: metadata.name,
          channel,
          bytes: Buffer.isBuffer(data?.data) ? data.data.length : null
        })
      }
    })
    created.once('spawn', async () => {
      clearTimeout(connectionTimeout)
      state = 'online'
      connectedAt = Date.now()
      lastError = ''
      lastDisconnectError = ''
      navigationCompatibility = applyPathfinderCollisionCompatibility(created, created.version || version)
      if (navigationCompatibility.applied) {
        emit({ type: 'pathfinder_compatibility_applied', compatibility: navigationCompatibility })
      }
      try {
        installAuthoritativeWorldCollision(created, awarenessAt, { structureVetoThreshold: vetoThreshold() })
        installClimbPhysics(created, { awarenessAt, isForbidden, minimumHealth: combatMinimumHealth })
        // A route to a mining stance may contain implicit digging. Use the
        // same live veto in A* and immediately before executing a planned dig.
        created.mineastrCanDigBlock = block => navigationCanBreak(created, block, automaticNavigationBreakAllowed)
        const movements = new Movements(created)
        applyNavigationPolicy(movements, created, {
          allowDigging: navigationAllowDigging,
          allowPlacing: navigationAllowPlacing,
          digCost: navigationDigCost,
          structureBreakCost: navigationStructureBreakCost,
          placeCost: navigationPlaceCost,
          liquidCost: navigationLiquidCost,
          isForbidden,
          canBreakBlock: created.mineastrCanDigBlock,
          blockAwareness: awarenessAt
        })
        created.pathfinder.setMovements(movements)
      } catch (error) {
        lastError = safeError(error)
      }
      emit({ type: 'bot_online', username: created.username, version: created.version })
      created.world.on('chunkColumnLoad', corner => navigationCache.capture(created, corner, normalizeDimension(created.game?.dimension)))
      created.on('blockUpdate', (_oldBlock, newBlock) => {
        navigationCache.refreshLater(created, newBlock?.position, normalizeDimension(created.game?.dimension))
        // Client-side updates keep the change log complete even when the mod
        // push is off (e.g. a vanilla server), at zero cost when disabled.
        if (richObservation) richObservation.recordClientBlockUpdate(_oldBlock, newBlock,
          normalizeDimension(created.game?.dimension))
      })
      navigationCache.captureLoaded(created, normalizeDimension(created.game?.dimension))
      const joinResult = await executeJoinCommands({
        commands: joinCommands,
        commandDelayMs: joinCommandDelayMs,
        settleDelayMs: joinCommandSettleMs,
        send: command => created.chat(command),
        isActive: () => bot === created && state === 'online',
        onState: nextState => {
          joinCommandState = nextState
          emit({ type: 'bot_join_command_state', join_commands: nextState })
        }
      })
      if (!joinResult.ok) {
        if (joinResult.aborted) return
        const failedNumber = Number.isInteger(joinResult.failed_index) ? joinResult.failed_index + 1 : 0
        lastError = failedNumber > 0
          ? `第 ${failedNumber} 条前置指令发送失败；指令内容已隐藏。`
          : '前置指令发送失败；指令内容已隐藏。'
        lastDisconnectError = lastError
        pendingSessionExit = { code: 'join_command_failed', expected: false, detail: lastError }
        emit({ type: 'bot_join_command_failed', index: joinResult.failed_index, error: 'send_failed' })
        try { created.quit('MineAstr join command failed') } catch (_) { created.end?.('MineAstr join command failed') }
        return
      }
      if (bot !== created || state !== 'online') return
      sessionReady = true
      authorityChannel.setSession(`${created.username}:${connectedAt}:${connectionAttempts}`)
      combatController = createCombatController(created, {
        enabled: combatEnabled,
        radius: combatRadius,
        attackRange: 3.1,
        minimumHealth: combatMinimumHealth,
        attackCooldownMilliseconds: combatAttackCooldownMilliseconds,
        emit,
        isForbidden,
        selectWeapon: async () => {
          if (!neoForgeNegotiated || !serverAuthorityEnabled) return null
          try {
            const result = await requestServerAuthority('inventory_select_weapon', {})
            return result?.selected_item || null
          } catch (error) {
            lastError = `自动选择武器失败：${safeError(error)}`
            return null
          }
        },
        shouldPause: () => bot !== created || !sessionReady || sessionDisconnecting || eating || retreating || hunting
          || created.isUsingHeldItem || created.pathfinder?.isMining?.() || created.pathfinder?.isBuilding?.()
          || created.pathfinder?.isInteracting?.(),
        onDanger: (threat, reason) => handleCombatDanger(threat, reason)
      })
      combatController.start()
      companionController.startMotion()
      // The warmer is what makes observation continuous instead of per-request:
      // it keeps the 16x16x16 census and entity merge fresh between calls.
      if (richObservation) {
        richObservation.start(() => ({
          bot,
          dimension: normalizeDimension(bot?.game?.dimension),
          tick: serverTickValue,
          inventory: inventorySummary(),
          classifyEntity: entity => isAttackableHostile(bot, entity),
          classifyThreat: entity => isRetreatThreat(entity),
          isForbidden
        }))
      }
      // Poll deferred steering at game-tick granularity so a short safe gap
      // between two atomic pathfinder actions doesn't get missed.
      created.on('physicsTick', () => {
        if (bot === created && pendingTasks.some(entry => entry.deferred_run_id === activeTask?.run_id)) drainTasks()
      })
      survivalTimer = setInterval(() => { drainTasks(); void selfCare() }, 1000)
      survivalTimer.unref?.()
      startWaitingTask()
      reconcileSession()
    })
    trackFootfalls(created, () => currentTerrainMemory(created), navigationRecorder?.footfall)
    created.on('health', () => void selfCare())
    created.on('death', () => {
      lastDeathAt = Date.now()
      suspendNavigationTask('自主生存保护：Bot 死亡，等待重生后续行', null, 'death')
      emit({ type: 'bot_death', position: created.entity?.position ? vectorJson(created.entity.position) : null })
    })
    created.on('move', () => {
      if (isForbidden(created.entity?.position)) {
        created.pathfinder?.stop()
        created.clearControlStates()
        finishTask(activeTask?.run_id, false, '安全停止：Bot 进入了服务端禁区边界')
      }
    })
    created.on('kicked', reason => {
      lastError = safeError(reason)
      lastDisconnectError = lastError
      pendingSessionExit = { code: 'kicked', expected: false, detail: lastError }
      // A real spam kick means our own model was wrong; back the next session
      // off instead of reconnecting straight into the same debt.
      const penalty = authorityChannel.penalty(lastError)
      if (penalty > 0) {
        emit({ type: 'bot_spam_penalty', wait_ms: penalty, detail: lastError })
      }
      if (/running NeoForge|install NeoForge|neoforge\.network\.negotiation/i.test(lastError)) {
        connectionBlocked = true
        state = 'incompatible_server'
        emit({
          type: 'bot_incompatible',
          error: neoForgeQuery
            ? `NeoForge 兼容协商失败（已声明 ${neoForgeComponentCount} 个必需频道）；已拒绝继续连接以避免协议错位。`
            : '当前服务器要求 NeoForge 客户端握手；服务端未提供 MineAstr 兼容清单。'
        })
      } else emit({ type: 'bot_kicked', error: lastError })
    })
    created.on('error', error => {
      lastError = safeError(error)
      lastDisconnectError = lastError
      pendingSessionExit ||= { code: 'network_error', expected: false, detail: lastError }
      lastProtocolDiagnostic = {
        frames: recentProtocolFrames.map(frame => ({ ...frame })),
        packets: recentProtocolPackets.map(packet => ({ ...packet }))
      }
      emit({ type: 'bot_error', error: lastError, recent_protocol_frames: recentProtocolFrames,
        recent_protocol_packets: recentProtocolPackets })
    })
    created.once('end', reason => {
      clearTimeout(connectionTimeout)
      combatController?.stop('connection_ended')
      combatController = null
      richObservation?.stop()
      if (survivalTimer) clearInterval(survivalTimer)
      survivalTimer = null
      bot = null
      sessionReady = false
      authorityChannel.setSession(null)
      const expectedIdleDisconnect = sessionDisconnecting
      sessionDisconnecting = false
      const protocolReason = safeError(reason)
      if (!expectedIdleDisconnect && !lastDisconnectError) lastDisconnectError = protocolReason
      const recordedExit = pendingSessionExit || {
        code: stopping ? 'server_stopping' : 'connection_ended',
        expected: stopping,
        detail: protocolReason
      }
      lastSessionExit = {
        ...recordedExit,
        protocol_reason: protocolReason,
        time_ms: Date.now(),
        after_recent_death: Boolean(lastDeathAt && Date.now() - lastDeathAt <= 120_000)
      }
      pendingSessionExit = null
      emit({ type: 'bot_offline', session_exit: lastSessionExit })
      const wakeAfterDisconnect = desiredWakeReason()
      state = stopping ? 'stopped' : connectionBlocked ? 'incompatible_server'
        : wakeAfterDisconnect ? 'disconnected' : 'standby'
      if (activeTask?.state === 'running') {
        if (!suspendNavigationTask(`连接中断：${safeError(reason)}`, null, 'connection_interrupted', false)) {
          finishTask(activeTask.run_id, false, `连接中断：${safeError(reason)}`)
        }
      } else if (activeTask?.state === 'suspended' && !RESUMABLE_TYPES.has(activeTask.task_type)) {
        finishTask(activeTask.run_id, false, `连接中断：${safeError(reason)}`)
      }
      if (!stopping) {
        if (desiredWakeReason()) scheduleConnect()
        else reconcileSession()
      }
    })
  } catch (error) {
    bot = null
    state = 'error'
    lastError = safeError(error)
    scheduleConnect()
  }
}

function connectWithProxyProtocol(client) {
  const socket = net.connect(port, host)
  socket.prependOnceListener('connect', () => {
    const localAddress = normalizeProxyAddress(socket.localAddress)
    const remoteAddress = normalizeProxyAddress(socket.remoteAddress)
    const family = net.isIPv6(localAddress) || net.isIPv6(remoteAddress) ? 'TCP6' : 'TCP4'
    const header = `PROXY ${family} ${localAddress} ${remoteAddress} ${socket.localPort} ${socket.remotePort}\r\n`
    socket.write(header)
    emit({ type: 'proxy_protocol_sent', family })
  })
  client.setSocket(socket)
}

function normalizeProxyAddress(value) {
  const address = String(value || '127.0.0.1')
  return address.startsWith('::ffff:') ? address.slice(7) : address
}

function handleNeoForgePayload(clientBot, packet) {
  const channel = String(packet?.channel || '')
  if (channel === 'neoforge:register' && neoForgeQuery) {
    clientBot._client.write('custom_payload', { channel, data: neoForgeQuery })
    neoForgeNegotiated = true
    emit({ type: 'neoforge_compatibility', state: 'manifest_sent', components: neoForgeComponentCount })
  } else if (channel === 'neoforge:extensible_enum_data' && neoForgeNegotiated) {
    clientBot._client.write('custom_payload', { channel: 'neoforge:extensible_enum_ack', data: Buffer.alloc(0) })
  } else if (channel === 'neoforge:feature_flags' && neoForgeNegotiated) {
    clientBot._client.write('custom_payload', { channel: 'neoforge:feature_flags_ack', data: Buffer.alloc(0) })
  }
}

async function sendServerAuthority(taskType, args = {}, timeoutMilliseconds = 12_000) {
  if (!serverAuthorityEnabled || !bot || state !== 'online' || !sessionReady) {
    throw new Error('服务端权威物品操作通道尚未就绪')
  }
  // Rate-limit every authority command before it becomes a chat_command packet.
  await authorityChannel.beforeSend(() => {
    if (!bot || state !== 'online' || !sessionReady) {
      const error = new Error('服务端权威物品操作通道尚未就绪')
      error.code = 'AUTHORITY_CHANNEL_CLOSED'
      throw error
    }
  })
  const operationId = `auth-${crypto.randomBytes(12).toString('base64url')}`
  // Keep ordinary iron smelting within the vanilla command length limit.
  const compact = ['furnace_inspect', 'furnace_collect', 'furnace_process'].indexOf(taskType)
  const compactFuel = ['coal', 'charcoal', ...['oak', 'birch', 'spruce', 'dark_oak', 'acacia', 'jungle', 'mangrove', 'cherry']
    .map(wood => `${wood}_planks`)].findIndex(fuel => args.fuel_item === `minecraft:${fuel}`)
  const furnace = compact >= 0 && args.dimension === 'minecraft:overworld' && args.input_item === 'minecraft:raw_iron'
    && args.wait_mode === 'all' && compactFuel >= 0
    && (args.fuel_count ?? 1) === (compactFuel < 2 ? 1 : args.input_count)
  const station = taskType === 'survival_place'
  const farm = ['farm_scan', 'farm_harvest'].indexOf(taskType)
  const dimension = String(args.dimension || '').replace(/^minecraft:/, '')
  const farmDimension = ['overworld', 'the_nether', 'the_end'].indexOf(dimension)
  const farmCrop = String(args.crop_id || '').replace(/^minecraft:/, '')
  const farmScope = farm >= 0 && activeTask?.task_type === 'farm_tend' && hasTaskProtection(activeTask, activeTaskRegions)
    ? activeTaskArgs?.farm_scope : ''
  if (farm >= 0 && activeTaskRegions.length && activeTask?.task_type === 'farm_tend'
      && (!hasTaskProtection(activeTask, activeTaskRegions) || !/^[a-f0-9]{12}$/.test(farmScope || ''))) {
    throw new Error('农务任务缺少有效的服务端临时禁区引用')
  }
  const payload = Buffer.from(JSON.stringify(station ? [operationId, 'station', args.task_suffix, args.station]
    : farm >= 0 ? [operationId, farm ? 'fh' : 'fs', args.x, args.y, args.z,
      farmDimension < 0 ? args.dimension : farmDimension, farmCrop,
      farm ? args.keep_count || 0 : args.radius, farm ? 0 : args.max_count, ...(farmScope ? [farmScope] : [])]
    : furnace ? [operationId, compact, args.x, args.y, args.z,
    args.input_count, compactFuel] : {
    operation_id: operationId,
    task_type: String(taskType || '').slice(0, 64),
    args
  }), 'utf8').toString('base64url')
  if (payload.length > 16_384) throw new Error('服务端权威物品操作请求过大')
  const proof = crypto.createHmac('sha256', token).update(payload, 'ascii').digest('hex')
  if (farm >= 0 && `/mineastr agent-internal ${payload} ${proof}`.length - 1 > 256) {
    throw new Error('作物或维度 ID 过长，无法发送农务请求')
  }
  bot.chat(`/mineastr agent-internal ${payload} ${proof}`)
  // Selection answers are cached by the authority channel: repeating the same
  // tool/weapon request while the held stack still matches produced a command
  // packet per dig and per combat tick, which is what vanilla metered.
  const deadline = Date.now() + Math.max(2_000, Math.min(30_000, timeoutMilliseconds))
  while (Date.now() < deadline) {
    const operations = Array.isArray(serverAwareness?.agent_operations)
      ? serverAwareness.agent_operations : []
    const completed = operations.find(operation => operation?.operation_id === operationId)
    if (completed) {
      if (!completed.ok) throw new Error(String(completed.error || '服务端权威物品操作失败'))
      return completed.result && typeof completed.result === 'object' ? completed.result : {}
    }
    await delay(100)
  }
  throw new Error(`等待服务端权威物品操作超时：${taskType}`)
}

// Only idempotent "select the best X" reads may be served from cache; every
// state-changing operation still travels on the wire exactly once per request.
const CACHEABLE_SELECTIONS = new Set(['inventory_select_tool', 'inventory_select_weapon'])

// The server selects a tool from the target block state, so two cuts of the
// same block type share one answer. Keying on the live block collapses a
// staircase of eighteen dirt cuts into a single command packet instead of
// eighteen.
function selectionCacheKey(type, args) {
  if (type === 'inventory_select_weapon') return type
  const x = Math.floor(Number(args.x)), y = Math.floor(Number(args.y)), z = Math.floor(Number(args.z))
  const dimension = String(args.dimension || '')
  if (![x, y, z].every(Number.isFinite)) return `${type}:${dimension}`
  const name = String(bot?.blockAt?.(new Vec3(x, y, z))?.name || '')
  return name ? `${type}:${name}:${dimension}` : `${type}:${x},${y},${z}:${dimension}`
}

async function requestServerAuthority(taskType, args = {}, timeoutMilliseconds = 12_000) {
  const type = String(taskType || '')
  if (!CACHEABLE_SELECTIONS.has(type)) return sendServerAuthority(type, args, timeoutMilliseconds)
  return authorityChannel.selectCached(selectionCacheKey(type, args),
    () => sendServerAuthority(type, args, timeoutMilliseconds), {
      validate: result => heldItemMatches(bot, result)
    })
}

function status() {
  const entity = bot?.entity
  return {
    ok: true,
    runtime_version: runtimeVersion,
    state,
    last_error: lastError || null,
    username: bot?.username || username,
    preferred_username: username,
    identity_change_pending: Boolean(bot?.username && bot.username !== username),
    version: bot?.version || version || null,
    connected_at_ms: connectedAt || null,
    connection_started_at_ms: connectionStartedAt || null,
    connection_attempts: connectionAttempts,
    protocol_state: bot?._client?.state || null,
    last_disconnect_error: lastDisconnectError || null,
    last_session_exit: lastSessionExit,
    last_death_at_ms: lastDeathAt || null,
    health: numberOrNull(bot?.health),
    food: numberOrNull(bot?.food),
    position: entity ? vectorJson(entity.position) : null,
    dimension: normalizeDimension(bot?.game?.dimension) || null,
    active_task: taskStatus(activeTask, true),
    queued_tasks: pendingTasks.map(({ request: { task_id, task_type }, deferred_run_id }) =>
      ({ task_id, task_type, state: 'queued', routing: deferred_run_id == null ? 'queue' : 'defer' })),
    recent_tasks: Array.from(recentTasks.values()).slice(-10).map(task => taskStatus(task, false)),
    session_policy: sessionPolicy,
    human_player_count: humanPlayerCount,
    human_players: humanPlayers,
    wake_reason: wakeReason,
    idle_disconnect_seconds: idleDisconnectSeconds,
    idle_disconnect_at_ms: idleDisconnectAt || null,
    join_commands: joinCommandState,
    maintenance_state: retreating ? 'retreating_from_threat' : hunting ? 'emergency_hunting' : eating ? 'eating' : 'idle',
    server_awareness: serverAwareness,
    combat: combatController?.status() || {
      enabled: combatEnabled,
      state: 'idle',
      target: null,
      radius: combatRadius,
      attack_range: 3.1,
      minimum_health: combatMinimumHealth,
      attack_cooldown_ms: combatAttackCooldownMilliseconds,
      attacks: 0,
      danger_events: 0,
      last_danger: null,
      last_attack_at_ms: null,
      last_error: null
    },
    waypoint_count: Object.keys(waypointData.waypoints).length,
    neoforge_compatibility: {
      available: Boolean(neoForgeQuery),
      negotiated: neoForgeNegotiated,
      component_count: neoForgeComponentCount,
      degraded_mod_data: neoForgeNegotiated,
      inventory_authority: serverAuthorityEnabled,
      inventory_source: neoForgeNegotiated && serverAuthorityEnabled ? 'minecraft_server' : 'mineflayer'
    },
    proxy_protocol: useProxyProtocol,
    last_protocol_diagnostic: lastProtocolDiagnostic,
    // Present only when the feature is on, so a disabled Agent's payload is
    // byte-for-byte what it was before this file learned about the channel.
    ...(richObservation ? { rich_observation: { enabled: true, ...richObservation.status() } } : {}),
    navigation: {
      backend: roadNetwork.status().available ? 'roadweaver-hybrid' : 'mineflayer-pathfinder-a-star',
      segmented: true,
      stitched_chunk_corridor: true,
      hierarchical_long_distance_a_star: true,
      canopy_exit_planning: true,
      openable_block_interaction: true,
      mod_block_awareness: true,
      tool_aware_dig_cost: true,
      allow_digging: navigationAllowDigging,
      allow_placing: navigationAllowPlacing,
      dig_cost: navigationDigCost,
      structure_break_cost: navigationStructureBreakCost,
      place_cost: navigationPlaceCost,
      liquid_cost: navigationLiquidCost,
      cache: navigationCache.status(),
      road_network: roadNetwork.status(),
      task_persistence: taskStore.status(),
      collision_compatibility: navigationCompatibility,
      last_physical_recovery: lastPhysicalRecovery
    },
    companion: companionController.status(),
    behavior: humanBehaviorController.status(),
    capabilities: {
      companion_sessions: companionEnabled,
      human_motion: companionEnabled,
      human_attention: companionEnabled && humanBehaviorEnabled,
      agent_events: true,
      container_inspect: !neoForgeNegotiated || serverAuthorityEnabled,
      container_transfer: !neoForgeNegotiated || serverAuthorityEnabled,
      furnace_inspect: !neoForgeNegotiated || serverAuthorityEnabled,
      furnace_process: !neoForgeNegotiated || serverAuthorityEnabled,
      inventory_read: !neoForgeNegotiated || serverAuthorityEnabled,
      inventory_select: !neoForgeNegotiated || serverAuthorityEnabled,
      use_item: !neoForgeNegotiated || serverAuthorityEnabled,
      equip_best: !neoForgeNegotiated || serverAuthorityEnabled,
      farm_tend: serverAuthorityEnabled,
      collect_items: true,
      interact_entity: !neoForgeNegotiated || serverAuthorityEnabled,
      container_deposit: serverAuthorityEnabled,
      sleep: true,
      inspect_entity: true,
      pickup_item: true,
      // Crafting is not available through the client in a degraded session (it
      // cannot decode the recipe book), but the server authority can match a
      // stock recipe against the real inventory. Claiming `false` here made the
      // planner treat planks/doors/slabs/fences as permanently 材料不足.
      craft: !neoForgeNegotiated || serverAuthorityEnabled,
      place_block: !neoForgeNegotiated || serverAuthorityEnabled,
      dig_block: navigationAllowDigging,
      inventory_protocol_degraded: neoForgeNegotiated
    }
  }
}

function taskStatus(task, includeData) {
  if (!task) return null
  const result = { ...task }
  const receipt = result.data?.operation_result
  // A failed terrain action has no `operation_result` (the action threw), but a
  // classified cave failure still has to reach the planner as data - the prose
  // message alone forces it back to substring matching. `action_error` is set by
  // `finishTask` from the thrown error's own tags when they are present.
  const failure = result.data?.action_error
  if (task.survival && TERRAIN_TASKS.has(task.task_type) && !receipt && failure) {
    result.terrain_result = { operation: task.task_type, resource_seen: false, target: null,
      can_continue: false, position: failure.terrain_position ? vectorJson(failure.terrain_position) : null,
      ...(failure.terminal_hazard ? { terminal_hazard: failure.terminal_hazard } : {}),
      ...(failure.cave_reason ? { cave_reason: String(failure.cave_reason).slice(0, 32) } : {}),
      ...(Number.isFinite(failure.cave_nearest) ? { cave_nearest: failure.cave_nearest } : {}) }
  }
  if (task.survival && TERRAIN_TASKS.has(task.task_type)
      && receipt?.operation === task.task_type) {
    result.terrain_result = { operation: receipt.operation, resource_seen: Boolean(receipt.target),
      target: receipt.target ? vectorJson(receipt.target) : null,
      ...(receipt.target_name ? { target_name: String(receipt.target_name).slice(0, 64) } : {}),
      can_continue: receipt.can_continue === true, position: vectorJson(receipt.position),
      ...(receipt.stop_reason ? { stop_reason: String(receipt.stop_reason).slice(0, 40) } : {}),
      ...(receipt.recovered ? { recovered: true } : {}),
      ...(['mine_descent', 'soil_staircase'].includes(receipt.operation) && receipt.return_required === false ? { return_required: false } : {}),
      ...(receipt.cave_entrance ? { cave_entrance: vectorJson(receipt.cave_entrance) } : {}),
      // A cave failure is classified, not just reported: the planner uses it to
      // decide between "relocate and look for another mouth" and "this area has
      // no cave". Both the token and the nearest candidate are carried.
      ...(receipt.cave_reason ? { cave_reason: String(receipt.cave_reason).slice(0, 32) } : {}),
      ...(Number.isFinite(receipt.cave_nearest) ? { cave_nearest: receipt.cave_nearest } : {}),
      ...(receipt.operation === 'soil_staircase' ? { depth: receipt.depth, stone_block: receipt.stone_block,
        iron_block: receipt.iron_block, stone_exposed: receipt.stone_exposed === true,
        stone_recheckable: receipt.stone_recheckable === true } : {}),
      ...(receipt.operation === 'emergency_ascent' || receipt.escaped_steps
        ? { escaped_steps: receipt.escaped_steps } : {}),
      // Why a cut was refused, so a shallow shaft can be diagnosed without a
      // debugger (every descent otherwise looks identical as "no_safe_cut").
      ...(Array.isArray(receipt.cut_refused) ? { cut_refused: receipt.cut_refused.slice(0, 6) } : {}),
      // Why a shaft may not *start*, and how deep a descent actually got. A
      // refusal without its clause made round 97's log read
      // "下行起点不合格…；no_safe_start", which names nothing.
      ...(receipt.start_refused ? { start_refused: String(receipt.start_refused).slice(0, 48) } : {}),
      ...(Number.isFinite(receipt.depth) ? { depth: receipt.depth } : {}) }
  }
  if (task.task_type === 'follow_player' && (receipt || result.data?.follow_metrics)) {
    result.follow_metrics = receipt || result.data.follow_metrics
  }
  if (!includeData) delete result.data
  return result
}

function numberOrNull(value) {
  return Number.isFinite(value) ? value : null
}

function vectorJson(value) {
  return { x: round(value.x), y: round(value.y), z: round(value.z) }
}

function round(value) {
  return Math.round(Number(value) * 100) / 100
}

function inventorySummary() {
  if (!bot) return []
  if (neoForgeNegotiated && serverAuthorityEnabled) {
    const inventory = serverAwareness?.agent_inventory
    if (inventory && typeof inventory === 'object') {
      return ['hotbar', 'inventory', 'armor', 'offhand'].flatMap(section =>
        (Array.isArray(inventory[section]) ? inventory[section] : []).map(item => ({
          name: item.id,
          display_name: item.name,
          count: item.count,
          slot: item.slot,
          slot_index: item.slot_index,
          section,
          enchanted: Boolean(item.enchanted),
          remaining_durability: item.remaining_durability ?? null
        }))).slice(0, 64)
    }
  }
  return bot.inventory.items().slice(0, 64).map(item => ({
    name: item.name,
    display_name: item.displayName,
    count: item.count,
    slot: item.slot
  }))
}

function observe(distance = 8) {
  if (!bot?.entity) throw new Error(state === 'standby' ? 'Agent 正在按需待机，尚未进入服务器' : 'Bot 尚未进入服务器')
  const target = bot.blockAtCursor(Math.max(1, Math.min(32, distance)))
  const nearby = Object.values(bot.entities)
    .filter(entity => entity !== bot.entity && entity.position.distanceTo(bot.entity.position) <= distance)
    .sort((left, right) => left.position.distanceTo(bot.entity.position) - right.position.distanceTo(bot.entity.position))
    .slice(0, 32)
    .map(entity => ({
      id: entity.id,
      name: entity.username || entity.displayName || entity.name || entity.type,
      type: entity.type,
      distance: round(entity.position.distanceTo(bot.entity.position)),
      position: vectorJson(entity.position)
    }))
  const visible = visibleBlocks(distance)
  const inventory = inventorySummary()
  const result = {
    ...status(),
    yaw: round(bot.entity.yaw),
    pitch: round(bot.entity.pitch),
    target_block: target ? blockJson(target) : null,
    visible_blocks: visible,
    nearby_entities: nearby,
    inventory
  }
  // Rich fields are additive and namespaced: every key above keeps its old
  // meaning, so existing plugins can ignore `rich_observation` entirely.
  if (richObservation) result.rich_observation = richObservationView(distance, visible, inventory)
  return result
}

// Builds the additive payload. Any failure here must leave the legacy view
// intact, which is why the whole block is guarded instead of only its inputs.
function richObservationView(distance, visible, inventory) {
  try {
    return richObservation.snapshot(bot, {
      distance,
      dimension: normalizeDimension(bot?.game?.dimension),
      tick: serverTickValue,
      inventory,
      visibleBlocks: visible,
      serverAwareness,
      classifyEntity: entity => isAttackableHostile(bot, entity),
      classifyThreat: entity => isRetreatThreat(entity),
      isForbidden
    })
  } catch (error) {
    return { schema_version: 1, error: safeError(error), entities: [], visible_blocks: [], recent_block_changes: [] }
  }
}

function blockJson(block) {
  return {
    name: block.name,
    display_name: block.displayName,
    position: vectorJson(block.position),
    bounding_box: block.boundingBox
  }
}

function visibleBlocks(distance) {
  if (!bot?.entity || typeof bot.world?.raycast !== 'function') return []
  const origin = eyePosition(bot)
  const seen = new Map()
  // Retain the physical foreground (e.g. the pane itself) as well as the
  // optical background. Reject a physical ray over a missing chunk too.
  const remember = hit => {
    if (hit?.position && loadedSight(bot, origin, hit.position.offset(.5, .5, .5))) {
      seen.set(`${hit.position.x},${hit.position.y},${hit.position.z}`, blockJson(hit))
    }
  }
  for (const yawOffset of [0, -0.35, 0.35, -0.7, 0.7, -1.2, 1.2, -1.8, 1.8, -2.4, 2.4, Math.PI]) {
    for (const pitchOffset of [0, -0.35, 0.35, -0.65, 0.65]) {
      const yaw = bot.entity.yaw + yawOffset
      const pitch = bot.entity.pitch + pitchOffset
      const direction = new Vec3(-Math.sin(yaw) * Math.cos(pitch), Math.sin(pitch), -Math.cos(yaw) * Math.cos(pitch))
      remember(bot.world.raycast(origin, direction, distance))
      remember(opticalHit(bot, origin, direction, distance))
    }
  }
  // Absolute downward rays keep surface ores and nearby stations visible even
  // when the previous dig left the camera pointing straight up or down.
  for (let step = 0; step < 20; step++) {
    const yaw = step * Math.PI / 10
    for (const pitch of [-1.25, -0.75, -0.35, 0, 0.55]) {
      const hit = opticalHit(bot, origin, new Vec3(-Math.sin(yaw) * Math.cos(pitch),
        Math.sin(pitch), -Math.cos(yaw) * Math.cos(pitch)), distance)
      if (hit?.position && /^(crafting_table|furnace|(?:deepslate_)?(?:coal|iron)_ore|stone|cobblestone|\w+_log)$/.test(hit.name)) {
        seen.set(`${hit.position.x},${hit.position.y},${hit.position.z}`, blockJson(hit))
      }
    }
  }
  // Nearby blocks can lie between angular samples, particularly on steep terrain.
  const feet = bot.entity.position.floored()
  for (let x = -4; x <= 4; x++) for (let z = -4; z <= 4; z++) for (let y = -4; y <= 3; y++) {
    if (x*x + y*y + z*z > 25) continue
    const point = feet.offset(x, y, z)
    const block = bot.blockAt(point)
    if (!block || !/^(crafting_table|furnace|stone|cobblestone|(?:deepslate_)?(?:coal|iron)_ore)$/.test(block.name)) continue
    const ray = point.offset(.5, .5, .5).minus(origin)
    const length = ray.norm()
    const hit = /_ore$/.test(block.name) ? opticalTarget(bot, point, distance, origin)
      : length > 0 && length <= distance ? opticalHit(bot, origin, ray.scaled(1 / length), length) : null
    if (hit?.position?.equals(point)) remember(hit)
  }
  // Find scarce blocks even when they fall between angular samples. Loaded
  // block data only supplies candidates: every result still needs a clear ray.
  if (bot.findBlocks && bot.registry?.blocksByName) {
    const registered = Object.values(bot.registry.blocksByName)
    // Dense forest must not exhaust the candidate budget for ore or stations.
    for (const [pattern, count] of [[/^(?:deepslate_)?(?:iron|coal)_ore$/, 64], [/^(?:crafting_table|furnace)$/, 16], [/^\w+_log$/, 64]]) {
      const matching = registered.filter(block => pattern.test(block.name)).map(block => block.id)
      if (!matching.length) continue
      for (const point of bot.findBlocks({ matching, maxDistance: Math.min(distance, 16), count })) {
        if (seen.has(`${point.x},${point.y},${point.z}`)) continue
        const ray = point.offset(.5, .5, .5).minus(origin)
        const length = ray.norm()
        if (length <= 0 || length > distance) continue
        const hit = /_ore$/.test(bot.blockAt(point, false)?.name || '') ? opticalTarget(bot, point, distance, origin)
          : opticalHit(bot, origin, ray.scaled(1 / length), length)
        if (hit?.position?.equals(point)) remember(hit)
      }
    }
  }
  const priority = block => /crafting_table|furnace|_ore$/.test(block.name) ? 0 : /^(stone|cobblestone)$|_log$/.test(block.name) ? 1 : 2
  const distanceToBot = block => bot.entity.position.distanceTo(block.position)
  // Round 80's replan churn came from this list, not from the descent: a stone
  // face that supported the tread the staircase had just cut was offered as a
  // dig target, the mod refused it ("不能挖掉原路台阶的支撑方块"), and each refusal
  // cost a full replan. Both support predicates are the mod's own, and the
  // decision lives in `dig-candidates.js` so it is unit-tested without a client.
  const pickupTerrain = { isForbidden, awarenessAt }
  const nearbyDropRisk = new Map()
  const dropRisk = block => nearbyDropRisk.get(block) ?? 1
  const blocks = [...seen.values()]
    .filter(block => {
      const supportingBot = isSupportingBot(bot.entity.position, block.position)
      const { x, y, z } = block.position
      const p = new Vec3(x, y, z)
      if (/_log$/.test(block.name)) {
        return !supportingBot && Boolean(dryResourceLanding(bot, p, pickupTerrain))
      }
      if (!offerableDigTarget(block, { supportingBot, treadSupport: treadSupportCell(bot, block.position) })) return false
      if (/_ore$/.test(block.name)) {
        block.dig_reachable = Boolean(physicalTarget(bot, p, 4.25, origin))
      }
      // A nearby block can be in digging reach yet drop into a pit below
      // pickup's safe limit. Prefer supported drops before risking a replan;
      // keep distant faces because their eventual digging stance can be lower.
      if (/^(stone|cobblestone|(?:deepslate_)?(?:coal|iron)_ore)$/.test(block.name) && distanceToBot(block) <= 5) {
        nearbyDropRisk.set(block, dryResourceLanding(bot, p, pickupTerrain) ? 0 : 2)
      }
      return true
    })
    .sort((a, b) => priority(a) - priority(b) || dropRisk(a) - dropRisk(b) || distanceToBot(a) - distanceToBot(b))
  const stands = []
  const center = bot.entity.position.floored()
  const probes = []
  // A column the Bot can see into but has not walked is NOT proof of travel.
  // The old probe candidates put such cells on the staircase path, so a probe
  // the Bot never used still got recorded as a route point (round 51: a route
  // at (19,66,15) while the Bot actually stood at (8.66,66,11.5)).
  const probeCells = new Set()
  const probeOptions = { isForbidden, canBreak: automaticNavigationBreakAllowed }
  lastProbeCells = probeCells
  for (const depth of [3, 2, 1]) for (let x = -1; x <= 1; x++) for (let z = -1; z <= 1; z++) {
    const point = center.offset(x, -depth, z)
    if (canProbeSoil(bot, point, probeOptions)) {
      probeCells.add(point.toString())
      probes.push({ ...blockJson(bot.blockAt(point)), probe: true })
    }
  }
  for (const air of nearbyStationSites(bot, origin, { isForbidden, awarenessAt })) {
    probeCells.add(air.position.toString())
    stands.push({ ...blockJson(air), name: 'air' })
  }
  for (const block of blocks) {
    if (block.bounding_box !== 'block' || stands.length >= 10) continue
    const p = new Vec3(block.position.x, block.position.y + 1, block.position.z)
    const air = bot.blockAt(p)
    if (!air || air.name !== 'air' || isForbidden(p)) continue
    const vector = p.offset(.5, .5, .5).minus(origin)
    const distance = vector.norm()
    const hit = distance > 0 ? bot.world.raycast(origin, vector.scaled(1 / distance), distance) : null
    if (!hit) stands.push(blockJson(air))
  }
  return [...probes.slice(0, 6), ...blocks.slice(0, 30), ...stands].slice(0, 46)
}

async function selfCare() {
  if (selfCareRunning) return
  selfCareRunning = true
  try {
    if (bot?.health != null && bot.health <= combatMinimumHealth
        && activeTask?.state === 'running' && activeTask.task_type !== 'eat') {
      suspendNavigationTask('自主生存保护：生命值过低', null, 'low_health')
    }
    const ate = await autoEat(false)
    const nearbyThreat = activeTask?.state === 'suspended' ? nearbySurvivalThreat() : null
    if (!ate && bot?.health != null && bot.health <= combatMinimumHealth) {
      await retreatFromThreat(nearbyThreat, 'low_health')
    } else if (!ate && nearbyThreat) {
      await retreatFromThreat(nearbyThreat, 'navigation_safety')
    } else if (!ate && serverAwareness?.hunting_needed) {
      await huntForFood()
    }
    tryResumeSuspendedNavigation()
  } finally {
    selfCareRunning = false
  }
}

function handleCombatDanger(threat, reason) {
  if (!threat || retreating || eating) return
  if (activeTask?.state === 'running' && !suspendNavigationTask(
    `自主生存保护：检测到${reason === 'low_health' ? '低生命值与' : ''}高危生物 ${String(threat.name || threat.mobType || 'unknown').slice(0, 40)}`,
    threat, reason)) return // Non-navigation actions own the pathfinder until they settle.
  void retreatFromThreat(threat, reason)
}

function suspendNavigationTask(message, threat = null, reason = 'survival', reconcile = true) {
  if (!resumeInterruptedNavigation || !activeTask || activeTask.state !== 'running'
      || !canPauseNavigation(activeTask, reason)) return false
  const threatName = navigationThreatName(threat)
  const checkpoint = activeTask.navigation_checkpoint || (bot?.entity?.position
    ? { position: vectorJson(bot.entity.position), reason } : null)
  activeTask = suspendNavigationRecord(activeTask, {
    runId: ++taskGeneration, message, reason, checkpoint, threat: threatName
  })
  clearTaskMovement(bot)
  persistTasks()
  emit({
    type: 'task_suspended', task: taskStatus(activeTask, false), reason,
    threat: threatName, checkpoint
  })
  if (reconcile) reconcileSession()
  return true
}

function nearbySurvivalThreat(radius = combatRadius + 2) {
  if (!bot?.entity?.position) return null
  return Object.values(bot.entities || {})
    .filter(entity => entity?.position && (isAttackableHostile(bot, entity) || isRetreatThreat(entity)))
    .map(entity => ({ entity, distance: entity.position.distanceTo(bot.entity.position) }))
    .filter(candidate => candidate.distance <= radius)
    .sort((left, right) => left.distance - right.distance)[0]?.entity || null
}

function tryResumeSuspendedNavigation() {
  if (!activeTask || activeTask.state !== 'suspended' || !canPauseNavigation(activeTask, activeTask.navigation_interruption?.reason)
      || !bot || state !== 'online' || !sessionReady || retreating || eating || hunting) return false
  const safeHealth = Math.min(20, combatMinimumHealth + 2)
  if (Number(bot.health) < safeHealth || nearbySurvivalThreat()) return false
  activeTask = resumeNavigationRecord(activeTask, { runId: ++taskGeneration })
  persistTasks()
  emit({ type: 'task_resumed', task: taskStatus(activeTask, false), checkpoint: activeTask.navigation_checkpoint || null })
  startWaitingTask()
  reconcileSession()
  return true
}

function clearTaskMovement(client) {
  if (client?.pathfinder?.setGoal) client.pathfinder.setGoal(null)
  else client?.pathfinder?.stop()
  client?.clearControlStates()
}

async function retreatFromThreat(providedThreat = null, reason = 'threat') {
  if (!bot?.entity || retreating || eating || hunting || activeTask?.state === 'running') return
  const threat = providedThreat || Object.values(bot.entities)
    .filter(entity => entity.position && (isAttackableHostile(bot, entity) || isRetreatThreat(entity)))
    .sort((left, right) => left.position.distanceTo(bot.entity.position) - right.position.distanceTo(bot.entity.position))[0]
  if (!threat || threat.position.distanceTo(bot.entity.position) > 16) return
  const away = bot.entity.position.minus(threat.position)
  const length = Math.max(0.01, Math.sqrt(away.x * away.x + away.z * away.z))
  const x = Math.floor(bot.entity.position.x + (away.x / length) * 12)
  const z = Math.floor(bot.entity.position.z + (away.z / length) * 12)
  const target = new Vec3(x, Math.floor(bot.entity.position.y), z)
  if (isForbidden(target)) return
  retreating = true
  const client = bot
  const suspended = activeTask?.state === 'suspended' ? activeTask.run_id : null
  let timer
  try {
    // The previous navigation watchdog can still clear the pathfinder after
    // suspension. Wait for its cleanup before handing movement to a new goal.
    if (taskExecution) await taskExecution
    if (bot !== client || !sessionReady || sessionDisconnecting || stopping
        || (suspended !== null && (activeTask?.run_id !== suspended || activeTask.state !== 'suspended'))) return
    const live = client.entities?.[threat.id]
    if (!live?.position || live.position.distanceTo(client.entity.position) > 16) return
    emit({ type: 'autonomous_retreat', threat: live.name, reason, target: vectorJson(target) })
    await Promise.race([
      client.pathfinder.goto(new goals.GoalNear(target.x, target.y, target.z, 2)),
      new Promise((_, reject) => {
        timer = setTimeout(() => reject(new Error('避险路线超过 6 秒预算')), 6_000)
        timer.unref?.()
      })
    ])
  } catch (error) {
    lastError = `自主避险失败：${safeError(error)}`
  } finally {
    if (timer) clearTimeout(timer)
    try {
      if (bot === client) clearTaskMovement(client)
    } finally {
      retreating = false
      tryResumeSuspendedNavigation()
      startWaitingTask()
      reconcileSession()
    }
  }
}

async function autoEat(force = false) {
  const knownFood = Number.isFinite(Number(serverAwareness?.food))
    ? Number(serverAwareness.food) : bot?.food
  if (!bot || eating || knownFood == null || (!force && knownFood > 14) || bot.isUsingHeldItem) return false
  if (neoForgeNegotiated) {
    if (!serverAuthorityEnabled) return false
    eating = true
    try {
      await requestServerAuthority('inventory_eat', {})
      return true
    } catch (error) {
      lastError = `自动进食失败：${safeError(error)}`
      return false
    } finally {
      eating = false
      reconcileSession()
    }
  }
  const candidates = bot.inventory.items()
    .map(item => ({ item, food: bot.registry?.foodsByName?.[item.name] }))
    .filter(entry => entry.food && !entry.food.effects?.length)
    .sort((left, right) => (right.food.foodPoints || 0) - (left.food.foodPoints || 0))
  if (!candidates.length) return false
  eating = true
  try {
    await bot.equip(candidates[0].item, 'hand')
    await bot.consume()
    return true
  } catch (error) {
    lastError = `自动进食失败：${safeError(error)}`
    return false
  } finally {
    eating = false
    reconcileSession()
  }
}

async function huntForFood() {
  if (!bot?.entity || hunting || eating || retreating || !serverAwareness?.hunting_needed) return false
  const permitted = Array.isArray(serverAwareness.permitted_prey) ? serverAwareness.permitted_prey : []
  const candidates = permitted.map(entry => ({ entry, entity: bot.entities?.[Number(entry.entity_id)] }))
    .filter(candidate => candidate.entity?.position && !isForbidden(candidate.entity.position))
    .sort((left, right) => left.entity.position.distanceTo(bot.entity.position) - right.entity.position.distanceTo(bot.entity.position))
  const selected = candidates[0]
  if (!selected) return false
  if (activeTask?.state === 'running' && RESUMABLE_TYPES.has(activeTask.task_type)) {
    suspendNavigationTask('自主生存保护：背包无食物，开始受控紧急捕猎', selected.entity, 'hunger', false)
  }
  hunting = true
  const targetId = Number(selected.entry.entity_id)
  emit({
    type: 'autonomous_hunt_started', entity_id: targetId, entity_type: selected.entry.type || null,
    reason: 'critical_hunger_no_food', food: serverAwareness.food ?? bot.food ?? null
  })
  reconcileSession()
  const deadline = Date.now() + 30_000
  let attacks = 0
  try {
    while (Date.now() < deadline && attacks < 16) {
      const entity = bot.entities?.[targetId]
      if (!entity?.position) break
      const distance = entity.position.distanceTo(bot.entity.position)
      if (distance > 3.2) {
        bot.pathfinder.setGoal(new goals.GoalFollow(entity, 2), true)
        await delay(350)
        continue
      }
      bot.pathfinder.setGoal(null)
      await bot.lookAt(entity.position.offset(0, Math.max(0.5, entity.height || 1) * 0.6, 0), true)
      bot.attack(entity)
      attacks += 1
      await delay(Math.max(650, combatAttackCooldownMilliseconds))
    }
    bot.pathfinder.setGoal(null)
    await delay(1500)
    emit({ type: 'autonomous_hunt_finished', entity_id: targetId, attacks,
      food: serverAwareness.food ?? bot.food ?? null })
    return attacks > 0
  } catch (error) {
    lastError = `紧急捕猎失败：${safeError(error)}`
    emit({ type: 'autonomous_hunt_failed', entity_id: targetId, attacks, error: safeError(error) })
    return false
  } finally {
    try { bot.pathfinder.setGoal(null) } catch (_) {}
    hunting = false
    tryResumeSuspendedNavigation()
    reconcileSession()
  }
}

function finishTask(runId, ok, message, data = null) {
  if (!activeTask || activeTask.run_id !== runId
      || !(['waiting_for_connection', 'running'].includes(activeTask.state)
        || (!ok && activeTask.state === 'suspended'))) return false
  if (taskConnectionTimer) clearTimeout(taskConnectionTimer)
  taskConnectionTimer = null
  activeTaskArgs = null
  activeTask = { ...activeTask, state: ok ? 'completed' : 'failed', finished_at_ms: Date.now(), message, data }
  recentTasks.set(activeTask.task_id, activeTask)
  while (recentTasks.size > 100) recentTasks.delete(recentTasks.keys().next().value)
  persistTasks()
  // The Java supervisor only needs the audit fields. Keep the potentially large
  // final observation available through the control API, but do not duplicate it
  // onto the line-oriented child-process event stream.
  emit({ type: 'task_finished', task: taskStatus(activeTask, false) })
  queueMicrotask(drainTasks)
  reconcileSession()
  return true
}

function inAtomicMovement() {
  return Boolean(bot?.targetDigBlock || bot?.isUsingHeldItem || bot?.pathfinder?.isMining?.() ||
    bot?.pathfinder?.isBuilding?.() || bot?.pathfinder?.isInteracting?.())
}

function drainTasks() {
  if (!pendingTasks.length || stopping || retreating || hunting || eating) return
  const index = nextTaskIndex(pendingTasks, activeTask, inAtomicMovement())
  if (index < 0 || (taskExecution && pendingTasks[index].deferred_run_id !== activeTask?.run_id)) return
  const { request } = pendingTasks.splice(index, 1)[0]
  void runTask(request).catch(error => {
    recentTasks.set(request.task_id, { task_id: request.task_id, task_type: request.task_type,
      state: 'failed', message: safeError(error) })
    while (recentTasks.size > 100) recentTasks.delete(recentTasks.keys().next().value)
    drainTasks()
  })
}

async function runTask(input) {
  const taskId = String(input.task_id || `task-${Date.now()}-${++taskSequence}`).slice(0, 80)
  const type = String(input.task_type || '').toLowerCase()
  const args = input.args && typeof input.args === 'object' ? input.args : {}
  const survival = input.survival_task === true && /^surv-[a-f0-9]{32}-[a-f0-9]{16}$/.test(taskId)
  if (SURVIVAL_ACTIONS.has(type) && !survival) throw new Error('需要单人存档生存运行授权')
  if (retreating || hunting || eating) {
    // Never queue an action behind self-care: the Java bridge may time out
    // before the task starts and the scheduler must not dispatch it twice.
    if (survival) return { ok: false, retryable: 'self_care', error: 'Bot 正在避险、进食或捕猎' }
    throw new Error('Bot 正在执行自主生存维护，请稍后重试')
  }
  if (fencedTasks.has(taskId)) throw new Error('该生存任务已被停止')
  if (activeTask?.task_id === taskId) return { ok: true, accepted: false, duplicate: true, task: activeTask }
  if (recentTasks.has(taskId)) return { ok: true, accepted: false, duplicate: true, task: recentTasks.get(taskId) }
  const regions = taskProtectedRegions(args.protected_regions)
  if (regions.length && type === 'use_item') throw new Error('无明确方块目标的物品使用不能搭配临时禁区')
  const pending = pendingTasks.find(entry => entry.request.task_id === taskId)
  if (pending) return { ok: true, duplicate: true, pending: true,
    routing: pending.deferred_run_id == null ? 'queue' : 'defer', task: { task_id: taskId, state: 'queued' } }
  let steering = false
  if (['waiting_for_connection', 'running', 'suspended'].includes(activeTask?.state)) {
    const route = routeTask(activeTask, input, inAtomicMovement())
    if (route !== 'steer') {
      if (pendingTasks.length >= 16) throw new Error('任务队列已满')
      const request = { ...input, task_id: taskId }
      pendingTasks.push({ request, deferred_run_id: route === 'defer' ? activeTask.run_id : null })
      return { ok: true, accepted: true, pending: true, completed: false, routing: route,
        message: route === 'defer' ? '正在等安全中断点' : '已排队', task: { task_id: taskId, state: 'queued' } }
    }
    cancelTask()
    steering = true
  }
  const runId = ++taskGeneration
  activeTask = {
    task_id: taskId, task_type: type, run_id: runId, state: 'waiting_for_connection',
    accepted_at_ms: Date.now(), started_at_ms: null,
    requester_id: String(input.requester_id || '').slice(0, 100) || null,
    requester_name: String(input.requester_name || '').slice(0, 100) || null,
    requester_platform: String(input.requester_platform || '').slice(0, 50) || null,
    survival
  }
  activeTaskArgs = args
  activeTaskRegions = regions
  if (sessionDisconnecting || state === 'disconnecting_idle') {
    pendingSessionExit = {
      code: 'idle_disconnect_superseded',
      expected: true,
      detail: '闲置断开已开始后收到新任务；会话结束后将自动重连并继续等待任务。'
    }
  }
  taskConnectionTimer = setTimeout(() => {
    taskConnectionTimer = null
    finishTask(runId, false, 'Bot 在 90 秒内未能进入服务器，任务已取消')
  }, 90_000)
  taskConnectionTimer.unref()
  reconcileSession()
  persistTasks()
  startWaitingTask()
  return { ok: true, accepted: true, task: activeTask, ...(steering ? { routing: 'steer', pending: true, completed: false, message: '已转向' } : {}) }
}

function startWaitingTask() {
  if (taskExecution || retreating || !activeTask || activeTask.state !== 'waiting_for_connection'
      || !bot || state !== 'online' || !sessionReady) return
  if (taskConnectionTimer) clearTimeout(taskConnectionTimer)
  taskConnectionTimer = null
  const runId = activeTask.run_id
  const type = activeTask.task_type
  const args = activeTaskArgs || {}
  const executingBot = bot
  activeTask = { ...activeTask, state: 'running', started_at_ms: Date.now() }
  persistTasks()
  emit({ type: 'task_started', task: activeTask })
  const execution = Promise.resolve().then(async () => {
    let operationResult = null
    try {
      if (type === 'chat') {
        bot.chat(String(args.message || '').slice(0, 256))
      } else if (type === 'crouch_greet') {
        const count = parseInteger(args.count, 2, 1, 5)
        for (let index = 0; index < count; index++) {
          assertTaskActive(runId)
          bot.setControlState('sneak', true)
          await taskDelay(300, runId)
          bot.setControlState('sneak', false)
          await taskDelay(250, runId)
        }
      } else if (type === 'goto') {
        const x = finiteCoordinate(args.x, 'x')
        const y = finiteCoordinate(args.y, 'y')
        const z = finiteCoordinate(args.z, 'z')
        const target = new Vec3(x, y, z)
        assertAllowedTarget(target, args.dimension)
        await navigateTask(target, args, runId)
      } else if (type === 'goto_waypoint') {
        const waypoint = waypointData.waypoints[String(args.id || '')]
        if (!waypoint) throw new Error('未找到路径点')
        if (normalizeDimension(waypoint.dimension) !== normalizeDimension(bot.game?.dimension)) throw new Error('路径点与 Bot 不在同一维度')
        assertAllowedTarget(waypoint, waypoint.dimension)
        await navigateTask(new Vec3(waypoint.x, waypoint.y, waypoint.z), args, runId)
      } else if (type === 'follow_player') {
        const playerName = String(args.player_name || '').slice(0, 16)
        const movements = new Movements(executingBot)
        applyNavigationPolicy(movements, executingBot, {
          allowDigging: false, allowPlacing: false, isForbidden, blockAwareness: awarenessAt,
          canBreakBlock: () => false, liquidCost: navigationLiquidCost, digCost: navigationDigCost,
          placeCost: navigationPlaceCost, structureBreakCost: navigationStructureBreakCost
        })
        operationResult = await follow(executingBot, playerName, parseInteger(args.distance, 3, 2, 8),
          parseInteger(args.seconds, 10, 1, 120), {
            movements, goal: (entity, range) => new goals.GoalFollow(entity, range),
            forbidden: isForbidden, wait: ms => taskDelay(ms, runId),
            report: message => { assertTaskActive(runId); activeTask.message = message }
          })
      } else if (type === 'look_at') {
        const target = new Vec3(finiteNumber(args.x, 'x'), finiteNumber(args.y, 'y'), finiteNumber(args.z, 'z'))
        assertAllowedTarget(target, args.dimension)
        await bot.lookAt(target, true)
      } else if (type === 'wait') {
        await taskDelay(parseInteger(args.milliseconds, 1000, 100, 30000), runId)
      } else if (type === 'eat') {
        if (!await autoEat(true)) throw new Error('背包中没有服务端可安全识别的食物，或当前无需进食')
      } else if (activeTask.survival && type === 'place_block' && neoForgeNegotiated) {
        const target = new Vec3(finiteCoordinate(args.x, 'x'), finiteCoordinate(args.y, 'y'), finiteCoordinate(args.z, 'z'))
        assertAllowedTarget(target, args.dimension)
        // A distant observation is not a license to spend the general travel
        // timeout approaching a workbench site. Replan from the current area.
        // The build driver owns its stance. Walking toward a corner here
        // can put the bot inside the next cell of the blueprint.
        if (['minecraft:crafting_table', 'minecraft:furnace'].includes(args.item_id) &&
            bot.entity.position.distanceTo(target) > 4) {
          await navigateTask(target, { ...args, tolerance: 2, timeout_seconds: 5 }, runId)
        }
        assertTaskActive(runId)
        if (structureVeto(target, { awarenessAt })) {
          const refusal = structureVetoAt(target, { awarenessAt })
          throw new Error(`目标位置属于受保护或高置信人工结构（${refusal?.clause}）`)
        }
        operationResult = await requestServerAuthority('survival_place', {
          task_suffix: activeTask.task_id.slice(-16), station: args.item_id === 'minecraft:crafting_table' ? 0 : args.item_id === 'minecraft:furnace' ? 1 : 2
        })
      } else if (activeTask.survival && SURVIVAL_ACTIONS.has(type)) {
        // Record the op before dispatch so a re-rank inside this action sees the
        // same "recent actions" history the model was trained on.
        recentOps.push(type)
        while (recentOps.length > 64) recentOps.shift()
        operationResult = await executeSurvivalAction(bot, type, args, {
          assertActive: () => assertTaskActive(runId),
          assertAllowed: assertAllowedTarget,
          isForbidden,
          emit,
          protectedAt: point => structureVeto(point, { awarenessAt }),
          // Needed so a refused cut can name the real clause (protected vs
          // structure score vs a nearby door) instead of the generic label.
          awarenessAt,
          // Route bookkeeping must not claim a cell the Bot never stood in.
          untravelled: lastProbeCells,
          dimension: () => normalizeDimension(bot?.game?.dimension),
          navigate: async (target, tolerance, seconds = 18, observeProgress, drop, surveyLeg = false, exploreBudgetDistance) => {
            if (!TERRAIN_TASKS.has(type)) {
              return navigateTask(target, { tolerance, timeout_seconds: seconds }, runId, observeProgress)
            }
            const moves = bot.pathfinder.movements
            if (!moves) throw new Error('步行路径配置未就绪')
            const dry = block => terrainLiquid(block) ? 100 : 0
            const restoreLandings = installDryTerrainLandings(moves)
            const restoreParkour = surveyLeg && type === 'survey_terrain'
              ? installExplorationParkour(bot, moves, { isForbidden, minimumHealth: combatMinimumHealth })
              : () => {}
            const old = { canDig: moves.canDig, maxDropDown: moves.maxDropDown,
              infiniteLiquidDropdownDistance: moves.infiniteLiquidDropdownDistance, allow1by1towers: moves.allow1by1towers,
              scafoldingBlocks: moves.scafoldingBlocks, liquidCost: moves.liquidCost }
            const previousDrop = moves.getMoveDropDown
            const ownsDrop = Object.hasOwn(moves, 'getMoveDropDown')
            const ordinaryLimit = type === 'survey_terrain' ? 4 : 2 // Pathfinder measures to the supporting block.
            moves.exclusionAreasStep.push(dry)
            Object.assign(moves, { canDig: false, maxDropDown: ordinaryLimit, infiniteLiquidDropdownDistance: false,
              allow1by1towers: false, scafoldingBlocks: [], liquidCost: 100 })
            if (type === 'survey_terrain' && drop) {
              // Permit exactly the named edge, never a chain of damaging drops.
              moves.getMoveDropDown = function (node, dir, neighbors) {
                const { from, to } = drop
                const allowed = node.x === from.x && node.y === from.y && node.z === from.z
                  && node.x + dir.x === to.x && node.z + dir.z === to.z
                  && validDrop(bot, { isForbidden, minimumHealth: combatMinimumHealth, canopyDrop: drop.canopyDrop }, from, to)
                if (!allowed) return previousDrop.call(this, node, dir, neighbors)
                this.maxDropDown = from.y - to.y + 1
                try { return previousDrop.call(this, node, dir, neighbors) }
                finally { this.maxDropDown = ordinaryLimit }
              }
            }
            try {
              return await navigateTask(target, { tolerance, timeout_seconds: seconds,
                exploreLeg: surveyLeg, exploreBudgetDistance,
                explorationMovement: surveyLeg && type === 'survey_terrain', allowPhysicalUnstuck: false }, runId, observeProgress)
            } finally {
              restoreParkour()
              restoreLandings()
              Object.assign(moves, old)
              if (type === 'survey_terrain' && drop) {
                if (ownsDrop) moves.getMoveDropDown = previousDrop
                else delete moves.getMoveDropDown
              }
              const i = moves.exclusionAreasStep.indexOf(dry)
              if (i !== -1) moves.exclusionAreasStep.splice(i, 1)
            }
          },
          delay: ms => taskDelay(ms, runId),
          inventoryDegraded: neoForgeNegotiated,
          serverAuthority: requestServerAuthority,
          hasIronMiningTool: type === 'mine_descent' ? async () => {
            const canMineIron = stack => /^(?:minecraft:)?(?:stone|iron|diamond|netherite)_pickaxe$/
              .test(stack?.id || stack?.name || '') && stack.count > 0
            if (!neoForgeNegotiated) return bot.inventory.items().some(canMineIron)
            // On a modded server the client may not know its inventory, and
            // periodic awareness can lag a craft or a broken tool. Ask the bag.
            const bag = await requestServerAuthority('inventory_inspect', {}, 2000)
            assertTaskActive(runId)
            return [...(bag.hotbar || []), ...(bag.inventory || [])].some(canMineIron)
          } : undefined,
          minimumHealth: combatMinimumHealth,
          canBreak: automaticNavigationBreakAllowed,
          // Opt-in learned re-ranker. Off unless MINEASTR_POLICY_SCORER is set;
          // it only orders cells the rule already approved, and every failure
          // path keeps the rule's own ordering.
          policyScorer,
          recordSurvey: navigationRecorder?.survey,
          recordCavePath: navigationRecorder?.route,
          getServerAwareness: () => serverAwareness,
          estimateDryDetour: type === 'survey_terrain' ? target => estimateDryDetour(bot,
            new goals.GoalBlock(target.x, target.y, target.z)) : undefined,
          waterDescent: process.env.MINEASTR_AGENT_WATER_DESCENT === '1',
          startY: bot.entity?.position?.y,
          elapsedSeconds: () => Math.round((Date.now() - (activeTask?.started_at_ms || Date.now())) / 1000),
          recentOps: () => recentOps,
          terrainMemory: currentTerrainMemory(bot),
          routeStore: terrainRoutes,
          routeScope: () => {
            const run = runIdFromTaskId(activeTask?.task_id)
            return run ? { world: terrainWorld, run } : null
          },
          // stair_exit/cave_exit also need a cutter: when a recorded foothold
          // is genuinely gone they fall back to a verified upward staircase,
          // and without this the fallback was skipped and the exit reported
          // "来路已改变" while the Bot still had a legal way out.
          // survey_terrain needs it too: a survey that walks into a hole had no
          // way out and burned the whole survey budget standing at y=55.
          digSoil: ['soil_staircase', 'mine_descent', 'explore', 'survey_terrain', 'stair_exit', 'cave_exit'].includes(type) ? (target, recheck) => executeHumanAction(bot, 'dig_block', { ...vectorJson(target), dimension: 'minecraft:overworld' }, {
            inventoryDegraded: neoForgeNegotiated, survival: true, recheck,
            recordDig: type === 'mine_descent' ? navigationRecorder?.shaftDig : undefined,
            requireDigAuthority: type === 'survey_terrain' && /_leaves$/.test(bot.blockAt(target)?.name || ''),
            assertActive: () => assertTaskActive(runId), assertAllowed: assertAllowedTarget,
            isForbidden, canBreak: automaticNavigationBreakAllowed, awarenessAt, emit,
            structureVetoThreshold: vetoThreshold(),
            serverAuthority: requestServerAuthority
          }) : undefined,
          digProbeFloor: type === 'soil_staircase' ? (target, recheck, beforeProbeFloorDig) => executeHumanAction(bot,
            'dig_block', { ...vectorJson(target), dimension: 'minecraft:overworld' }, {
              inventoryDegraded: neoForgeNegotiated, survival: true, recheck, beforeProbeFloorDig,
              assertActive: () => assertTaskActive(runId), assertAllowed: assertAllowedTarget,
              isForbidden, canBreak: automaticNavigationBreakAllowed, awarenessAt, emit,
              structureVetoThreshold: vetoThreshold(), serverAuthority: requestServerAuthority
            }) : undefined,
          placeSurveySupport: type === 'survey_terrain' ? (target, recheck) => executeHumanAction(bot, 'place_block', {
            ...vectorJson(target), dimension: 'minecraft:overworld', item_id: 'minecraft:dirt'
          }, {
            inventoryDegraded: neoForgeNegotiated, survival: true, recheck,
            assertActive: () => assertTaskActive(runId), assertAllowed: assertAllowedTarget,
            isForbidden, awarenessAt, emit, structureVetoThreshold: vetoThreshold(),
            serverAuthority: requestServerAuthority
          }) : undefined,
          // A descent can cut a tread the walker then cannot step onto (round
          // 63: y=32 and y=22 both died on `walk_failed`). Re-placing one block
          // is the fourth repair rung; without this hook the descent could only
          // re-cut, never level its own floor.
          placeSoil: ['mine_descent', 'stair_exit'].includes(type) ? (target) => executeHumanAction(bot, 'place_block', {
            ...vectorJson(target), dimension: 'minecraft:overworld', item_id: 'minecraft:cobblestone'
          }, {
            inventoryDegraded: neoForgeNegotiated, survival: true,
            assertActive: () => assertTaskActive(runId), assertAllowed: assertAllowedTarget,
            isForbidden, awarenessAt, emit, structureVetoThreshold: vetoThreshold(),
            serverAuthority: requestServerAuthority
          }).then(() => true, () => false) : undefined
        })
      } else if (type === 'run_code') {
        if (!activeTask.survival) throw new Error('需要单人存档生存运行授权')
        const kbContext = args.kb_context && typeof args.kb_context === 'object' && !Array.isArray(args.kb_context)
          ? args.kb_context : {}
        const kbEntries = Array.isArray(kbContext.entries) ? kbContext.entries : []
        const kbRecipes = kbContext.recipes && typeof kbContext.recipes === 'object' && !Array.isArray(kbContext.recipes)
          ? kbContext.recipes : {}
        const kbSources = kbContext.sources && typeof kbContext.sources === 'object' && !Array.isArray(kbContext.sources)
          ? kbContext.sources : {}
        const kbSites = Array.isArray(kbContext.known_sites) ? kbContext.known_sites
          : Array.isArray(kbContext.sites) ? kbContext.sites : []
        const bareItemName = value => String(value || '').replace(/^minecraft:/, '').toLowerCase()
        const kb = {
          query: (query) => {
            const needle = String(query || '').trim().toLowerCase()
            if (!needle) return kbEntries.slice(0, 20)
            return kbEntries.filter(entry => entry && typeof entry === 'object'
              && [entry.id, entry.name, entry.title, entry.item_id, entry.item, entry.block_id,
                entry.text, entry.summary, entry.content, entry.description]
                .some(value => String(value || '').toLowerCase().includes(needle))).slice(0, 20)
          },
          recipe_of: (itemId) => kbRecipes[bareItemName(itemId)] ?? kbRecipes[`minecraft:${bareItemName(itemId)}`] ?? null,
          source_of: (itemId) => kbSources[bareItemName(itemId)] ?? kbSources[`minecraft:${bareItemName(itemId)}`] ?? null,
          known_sites: () => kbSites.slice()
        }
        const humanOptions = {
          inventoryDegraded: neoForgeNegotiated,
          survival: true,
          taskId: activeTask.task_id,
          assertActive: () => assertTaskActive(runId),
          assertAllowed: assertAllowedTarget,
          awarenessAt,
          isForbidden,
          canBreak: automaticNavigationBreakAllowed,
          structureVetoThreshold: vetoThreshold(),
          treadSupportAt: point => treadSupportCell(bot, point),
          serverAuthority: requestServerAuthority,
          emit
        }
        operationResult = await executeCodeAction(bot, args, {
          assertActive: () => assertTaskActive(runId),
          emit,
          serverAuthority: requestServerAuthority,
          kb,
          delay: ms => taskDelay(ms, runId),
          lookAt: point => bot.lookAt(point, true),
          digSoil: (target) => executeHumanAction(bot, 'dig_block', { ...vectorJson(target), dimension: 'minecraft:overworld' }, {
            ...humanOptions,
            trackOrePickup: true,
            selectDigTarget: neoForgeNegotiated
              ? coords => sendServerAuthority('inventory_select_tool', coords, 2500) : undefined
          }),
          humanAction: (action, actionArgs) => executeHumanAction(bot, action, actionArgs, {
            ...humanOptions,
            navigate: (target, navigationArgs) => action === 'dig_block'
              ? navigateDryPickup(target, navigationArgs, runId) : navigateTask(target, navigationArgs, runId)
          }),
          workAction: (action, actionArgs) => executeWorkAction(bot, action, actionArgs, {
            inventoryDegraded: neoForgeNegotiated,
            survival: true,
            serverAuthority: requestServerAuthority,
            navigate: (target, navigationArgs) => navigateTask(target, navigationArgs, runId),
            assertAllowed: assertAllowedTarget,
            assertActive: () => assertTaskActive(runId),
            isForbidden,
            emit
          }),
          navigate: (target, opts = {}) => navigateTask(target, {
            ...(opts && typeof opts === 'object' ? opts : {}),
            tolerance: opts?.tolerance,
            timeout_seconds: opts?.timeout_seconds
          }, runId),
          inventoryItems: () => inventorySummary()
        })
      } else if (type === 'interact_block') {
        const position = new Vec3(finiteCoordinate(args.x, 'x'), finiteCoordinate(args.y, 'y'), finiteCoordinate(args.z, 'z'))
        assertAllowedTarget(position, args.dimension)
        if (bot.entity.position.distanceTo(position) > 5) await navigateTask(position, { ...args, tolerance: 4 }, runId)
        assertTaskActive(runId)
        const block = bot.blockAt(position)
        if (!block) throw new Error('目标方块不可见')
        await bot.activateBlock(block)
      } else if (['container_inspect', 'container_transfer', 'container_deposit',
        'furnace_inspect', 'furnace_process'].includes(type)) {
        operationResult = await executeInventoryTask(bot, type, args, {
          inventoryDegraded: neoForgeNegotiated,
          serverAuthority: requestServerAuthority,
          navigate: (target, navigationArgs) => navigateTask(target, navigationArgs, runId),
          assertAllowed: assertAllowedTarget,
          assertActive: () => assertTaskActive(runId),
          emit
        })
      } else if (['farm_tend', 'collect_items', 'interact_entity'].includes(type)) {
        const survivalPickup = activeTask.survival && type === 'collect_items'
        operationResult = await executeWorkAction(bot, type, args, {
          inventoryDegraded: neoForgeNegotiated,
          survival: activeTask.survival,
          serverAuthority: requestServerAuthority,
          dryPickupWalker: survivalPickup,
          navigate: (target, navigationArgs) => survivalPickup
            ? navigateDryPickup(target, navigationArgs, runId)
            : navigateTask(target, navigationArgs, runId),
          assertAllowed: assertAllowedTarget,
          assertActive: () => assertTaskActive(runId),
          isForbidden,
          takePickupBaseline: survivalPickup ? (item, dimension) => takePickupBaseline(bot,
            runIdFromTaskId(activeTask.task_id), normalizeDimension(dimension), item) : undefined,
          recoverPickup: survivalPickup ? (item, dimension) => {
            const scope = runIdFromTaskId(activeTask.task_id), dim = normalizeDimension(dimension)
            const assertActive = () => assertTaskActive(runId)
            const forbidden = point => isForbidden(point, dim)
            if (item === 'raw_iron') {
              const client = bot
              if (!client.pathfinder?.movements) return false
              const view = { assertActive, isForbidden: forbidden, emit, awarenessAt, minimumHealth: combatMinimumHealth,
                recordCavePath: navigationRecorder?.route, getServerAwareness: () => serverAwareness,
                wait: ms => taskDelay(ms, runId) }
              return tryOrePickupView(client, dim, scope, { ...view,
                walk: (from, path) => walkCaveLeg(client, from, path, undefined, view) })
            }
            return tryPickupStep(bot, item, dim, scope, {
              isForbidden: forbidden,
              assertActive,
              wait: ms => taskDelay(ms, runId),
              step: point => runPathfinderSegment(bot, new goals.GoalBlock(point.x, point.y, point.z), {
                assertActive, emit, attempt: 1,
                deadlineMilliseconds: 1600, watchdogIntervalMilliseconds: 100,
                stallTimeoutMilliseconds: 1200, actionStallTimeoutMilliseconds: 1200,
                interactionStallTimeoutMilliseconds: 1200, onRoute: navigationRecorder?.route
              })
            })
          } : undefined,
          emit
        })
      } else if (['equip_best', 'sleep', 'inspect_entity', 'pickup_item', 'craft', 'place_block', 'dig_block'].includes(type)) {
        operationResult = await executeHumanAction(bot, type, args, {
          inventoryDegraded: neoForgeNegotiated,
          survival: activeTask.survival,
          // The server's crafting lease is keyed on the task id, and the plugin
          // does not put it in `args` (it travels as the dispatch id). Without
          // this the server would refuse the craft as unauthorised.
          trackOrePickup: type === 'dig_block' && activeTask.survival,
          // Tool speed may be cached by material; a crosshair hit belongs to
          // this player position and this block, and must never use that cache.
          selectDigTarget: type === 'dig_block' && activeTask.survival && neoForgeNegotiated
            ? coords => sendServerAuthority('inventory_select_tool', coords, 2500) : undefined,
          taskId: activeTask.task_id,
          serverAuthority: requestServerAuthority,
          // An approach to a visible resource must not dig a path through glass.
          navigate: (target, navigationArgs) => activeTask.survival && type === 'dig_block'
            ? navigateDryPickup(target, navigationArgs, runId) : navigateTask(target, navigationArgs, runId),
          assertAllowed: assertAllowedTarget,
          assertActive: () => assertTaskActive(runId),
          awarenessAt,
          isForbidden,
          canBreak: automaticNavigationBreakAllowed,
          structureVetoThreshold: vetoThreshold(),
          // The task-level cutter is the one that mined its own return treads
          // (rounds 58 and 61). A survival staircase's own cuts build the
          // route, so this guard is deliberately not wired into digSoil.
          treadSupportAt: point => treadSupportCell(bot, point),
          emit
        })
        if (type === 'dig_block') rememberPickupSource(bot, activeTask.survival ? runIdFromTaskId(activeTask.task_id) : null,
          normalizeDimension(bot.game?.dimension), operationResult)
      } else if (type === 'use_item') {
        const itemName = String(args.item_name || '').toLowerCase()
        if (!itemName) throw new Error('使用背包物品需要 item_name')
        let selected = null
        if (neoForgeNegotiated) {
          selected = await requestServerAuthority('inventory_select', { item_id: itemName })
        } else {
          const shortName = itemName.includes(':') ? itemName.slice(itemName.indexOf(':') + 1) : itemName
          const item = bot.inventory.items().find(entry => entry.name.toLowerCase() === itemName || entry.name.toLowerCase() === shortName)
          if (!item) throw new Error(`背包中没有物品：${itemName}`)
          await bot.equip(item, 'hand')
        }
        bot.activateItem(Boolean(args.offhand))
        await taskDelay(parseInteger(args.milliseconds, 500, 100, 5000), runId)
        bot.deactivateItem()
        operationResult = {
          operation: 'use_item', authority: neoForgeNegotiated ? 'minecraft_server' : 'mineflayer',
          requested_item: itemName, selected_item: selected?.selected_item || null
        }
      } else {
        throw new Error(`不支持的任务类型：${type}`)
      }
      assertTaskActive(runId)
      let observation = null
      try { observation = observe(8) } catch (_) {}
      if (operationResult) observation = { ...(observation || {}), operation_result: operationResult }
      finishTask(runId, true, '任务完成', observation)
    } catch (error) {
      if (error?.code !== 'TASK_CANCELED') {
        // Keep the action's own machine-readable tags. A classified cave
        // failure is data the planner acts on ("relocate and try another
        // mouth"), and collapsing it to a string would force the scheduler back
        // to matching Chinese prose.
        const tagged = error?.terminal_hazard ? { action_error: {
          terminal_hazard: error.terminal_hazard, terrain_position: vectorJson(error.terrain_position)
        } } : error?.cave_reason ? { action_error: {
          cave_reason: String(error.cave_reason).slice(0, 32),
          ...(Number.isFinite(error.cave_nearest) ? { cave_nearest: error.cave_nearest } : {}) } } : null
        finishTask(runId, false, safeError(error),
          error?.followMetrics ? { follow_metrics: error.followMetrics } : tagged)
      }
    } finally {
      executingBot?.clearControlStates()
    }
  })
  taskExecution = execution
  const settled = () => {
    if (taskExecution === execution) taskExecution = null
    drainTasks()
    startWaitingTask()
  }
  void execution.then(settled, settled)
}

async function navigateDryPickup(target, args, runId) {
  assertTaskActive(runId)
  assertAllowedTarget(target, args.dimension)
  const client = bot
  const moves = client?.pathfinder?.movements
  if (!moves) throw new Error('拾取路径配置未就绪')
  const point = target.floored()
  const start = client.entity.position.floored()
  if (client.entity.isInWater || client.entity.isInLava || terrainLiquid(client.blockAt(start))) {
    throw new Error('拾取要求从干燥落脚点出发')
  }
  const tolerance = parseInteger(args.tolerance, 0, 0, 1)
  const stances = tolerance && args.pickupPoint ? dryPickupStances(client, args.pickupPoint, {
    isForbidden: position => isForbidden(position, args.dimension || client.game?.dimension),
    allowLowerWalk: args.allowLowerWalk === true, awarenessAt
  }) : []
  const goal = stances.length
    ? new goals.GoalCompositeAny(stances.map(p => new goals.GoalBlock(p.x, p.y, p.z)))
    : tolerance ? new goals.GoalNear(point.x, point.y, point.z, tolerance)
      : new goals.GoalBlock(point.x, point.y, point.z)
  // Use a single local segment: no detours, jump recovery or generic navigation fallback.
  return withDryPickupMovement(moves, () => runPathfinderSegment(client, goal, {
    assertActive: () => assertTaskActive(runId), emit, attempt: 1,
    isForbidden: position => isForbidden(position, args.dimension || client.game?.dimension),
    deadlineMilliseconds: parseInteger(args.timeout_seconds, 4, 1, 4) * 1000,
    watchdogIntervalMilliseconds: 100, stallTimeoutMilliseconds: 1200,
    actionStallTimeoutMilliseconds: 1200, interactionStallTimeoutMilliseconds: 1200,
    sprintPolicy: { enabled: false }, onRoute: navigationRecorder?.route
  }))
}

async function navigateTask(target, args, runId, observeProgress) {
  return navigateTo(bot, goals, target, {
    observeProgress,
    exploreLeg: args.exploreLeg,
    exploreBudgetDistance: args.exploreBudgetDistance,
    explorationMovement: args.explorationMovement === true,
    allowPhysicalUnstuck: args.allowPhysicalUnstuck,
    minimumHealth: combatMinimumHealth,
    tolerance: parseInteger(args.tolerance, 2, 0, 8),
    timeoutMilliseconds: parseInteger(args.timeout_seconds, 0, 0, 900) * 1000 || undefined,
    assertActive: () => assertTaskActive(runId),
    dimension: normalizeDimension(args.dimension || bot?.game?.dimension),
    isForbidden: position => isForbidden(position, args.dimension || bot?.game?.dimension),
    cache: navigationCache,
    roadNetwork,
    blockAwareness: awarenessAt,
    getServerAwareness: () => serverAwareness,
    onRoute: navigationRecorder?.route,
    allowServerUnembed: !activeTask?.survival,
    onCheckpoint: checkpoint => {
      if (!activeTask || activeTask.run_id !== runId) return
      activeTask = { ...activeTask, navigation_checkpoint: checkpoint, updated_at_ms: Date.now() }
      persistTasks()
    },
    emit
  })
}

function finiteCoordinate(value, name) {
  const parsed = Number(value)
  if (!Number.isFinite(parsed) || Math.abs(parsed) > 30000000) throw new Error(`无效坐标 ${name}`)
  return Math.floor(parsed)
}

function finiteNumber(value, name) {
  const parsed = Number(value)
  if (!Number.isFinite(parsed) || Math.abs(parsed) > 30000000) throw new Error(`无效坐标 ${name}`)
  return parsed
}

function assertAllowedTarget(position, dimension = bot?.game?.dimension) {
  if (dimension && bot?.game?.dimension && normalizeDimension(dimension) !== normalizeDimension(bot.game.dimension)) throw new Error('目标维度与 Bot 当前维度不一致')
  if (isForbidden(position, dimension)) throw new Error('目标坐标位于 Agent 禁区内')
}

function assertTaskActive(runId) {
  if (!activeTask || activeTask.run_id !== runId || activeTask.state !== 'running') {
    const error = new Error('任务已取消')
    error.code = 'TASK_CANCELED'
    throw error
  }
}

async function taskDelay(milliseconds, runId) {
  let remaining = milliseconds
  while (remaining > 0) {
    assertTaskActive(runId)
    const slice = Math.min(remaining, 100)
    await delay(slice)
    remaining -= slice
  }
  assertTaskActive(runId)
}

function delay(milliseconds) {
  return new Promise(resolve => setTimeout(resolve, milliseconds))
}

function cancelTask() {
  if (!activeTask || !['waiting_for_connection', 'running', 'suspended'].includes(activeTask.state)) {
    return { ok: true, canceled: false }
  }
  if (taskConnectionTimer) clearTimeout(taskConnectionTimer)
  taskConnectionTimer = null
  activeTaskArgs = null
  activeTask = { ...activeTask, state: 'canceled', finished_at_ms: Date.now() }
  clearTaskMovement(bot)
  recentTasks.set(activeTask.task_id, activeTask)
  while (recentTasks.size > 100) recentTasks.delete(recentTasks.keys().next().value)
  persistTasks()
  emit({ type: 'task_canceled', task: activeTask })
  reconcileSession()
  return { ok: true, canceled: true, task: activeTask }
}

function updateSession(input) {
  humanPlayerCount = parseInteger(input.human_player_count, 0, 0, 100000)
  humanPlayers = Array.isArray(input.human_players)
    ? input.human_players.map(value => String(value || '').slice(0, 16)).filter(Boolean).slice(0, 100)
    : []
  const preferredUsername = validMinecraftUsername(input.preferred_username)
  if (preferredUsername && preferredUsername !== username) {
    const previous = username
    username = preferredUsername
    emit({
      type: 'agent_identity_updated', previous_username: previous,
      preferred_username: username, applies_after_reconnect: Boolean(bot)
    })
  }
  serverAwareness = input.server_awareness && typeof input.server_awareness === 'object'
    ? input.server_awareness : {}
  // Mirror the server tick for the command budget. A missing or non-numeric
  // value clears it so the budget falls back instead of trusting a stale one.
  const reportedTick = Number(serverAwareness.tick)
  serverTickValue = Number.isFinite(reportedTick) && reportedTick >= 0 ? reportedTick : null
  nearbyBlockAwareness = new Map()
  for (const block of Array.isArray(serverAwareness.nearby_blocks) ? serverAwareness.nearby_blocks : []) {
    if (![block?.x, block?.y, block?.z].every(Number.isFinite)) continue
    nearbyBlockAwareness.set(`${Math.floor(block.x)},${Math.floor(block.y)},${Math.floor(block.z)}`, block)
  }
  humanBehaviorController.ingest(Array.isArray(input.social_events) ? input.social_events : [])
  emit({
    type: 'session_presence', human_player_count: humanPlayerCount, human_players: humanPlayers,
    session_policy: sessionPolicy, preferred_username: username
  })
  reconcileSession()
  return status()
}

function companionOperation(input) {
  const result = companionController.operate(input)
  reconcileSession()
  return result
}

function loadWaypointData() {
  try {
    const parsed = JSON.parse(fs.readFileSync(waypointFile, 'utf8'))
    if (parsed && typeof parsed.waypoints === 'object' && typeof parsed.links === 'object') return parsed
  } catch (_) {}
  return { schema_version: 1, waypoints: {}, links: {} }
}

function saveWaypointData() {
  fs.mkdirSync(dataDir, { recursive: true })
  const temporary = `${waypointFile}.tmp`
  fs.writeFileSync(temporary, JSON.stringify(waypointData, null, 2), { mode: 0o600 })
  fs.renameSync(temporary, waypointFile)
}

function waypointOperation(input) {
  const action = String(input.action || 'list').toLowerCase()
  if (action === 'list') return { ok: true, waypoints: Object.values(waypointData.waypoints), links: Object.values(waypointData.links) }
  const id = String(input.id || '').replace(/[^A-Za-z0-9_.-]/g, '').slice(0, 64)
  if (!id) throw new Error('路径点 ID 不能为空')
  if (action === 'delete') {
    delete waypointData.waypoints[id]
    for (const key of Object.keys(waypointData.links)) {
      if (waypointData.links[key].from === id || waypointData.links[key].to === id) delete waypointData.links[key]
    }
  } else if (action === 'set') {
    waypointData.waypoints[id] = {
      id,
      name: String(input.name || id).slice(0, 100),
      type: String(input.waypoint_type || 'generic').slice(0, 32),
      dimension: String(input.dimension || bot?.game?.dimension || 'minecraft:overworld').slice(0, 128),
      x: finiteCoordinate(input.x, 'x'), y: finiteCoordinate(input.y, 'y'), z: finiteCoordinate(input.z, 'z'),
      risk: String(input.risk || 'unknown').slice(0, 32),
      updated_at_ms: Date.now()
    }
  } else if (action === 'link') {
    const to = String(input.to || '').replace(/[^A-Za-z0-9_.-]/g, '').slice(0, 64)
    if (!waypointData.waypoints[id] || !waypointData.waypoints[to]) throw new Error('连接两端的路径点必须存在')
    const mode = String(input.mode || 'walk').toLowerCase()
    if (!['walk', 'rail'].includes(mode)) throw new Error('交通连接模式必须是 walk 或 rail')
    const key = `${id}->${to}`
    waypointData.links[key] = { id: key, from: id, to, mode, updated_at_ms: Date.now() }
  } else {
    throw new Error(`不支持的路径点操作：${action}`)
  }
  saveWaypointData()
  return waypointOperation({ action: 'list' })
}

function readJson(request) {
  return new Promise((resolve, reject) => {
    let size = 0
    const chunks = []
    request.on('data', chunk => {
      size += chunk.length
      if (size > maxBodyBytes) {
        reject(new Error('请求体过大'))
        request.destroy()
      } else chunks.push(chunk)
    })
    request.on('end', () => {
      if (!chunks.length) return resolve({})
      try { resolve(JSON.parse(Buffer.concat(chunks).toString('utf8'))) } catch (_) { reject(new Error('无效 JSON')) }
    })
    request.on('error', reject)
  })
}

function send(response, statusCode, payload) {
  const encoded = Buffer.from(JSON.stringify(payload))
  response.writeHead(statusCode, { 'content-type': 'application/json; charset=utf-8', 'content-length': encoded.length })
  response.end(encoded)
}

const control = http.createServer(async (request, response) => {
  if (!token || request.headers.authorization !== `Bearer ${token}`) return send(response, 401, { ok: false, error: 'unauthorized' })
  try {
    const body = request.method === 'POST' ? await readJson(request) : {}
    if (request.url === '/health') return send(response, 200, status())
    if (request.url === '/status') return send(response, 200, status())
    if (request.url === '/observe') return send(response, 200, observe(parseInteger(body.distance, 8, 1, 32)))
    // Mod-side push sink. Disabled deployments answer 409 so the caller can tell
    // "feature off" apart from "wrong path", and no state changes either way.
    if (request.url === '/observation') {
      if (!richObservation) return send(response, 409, { ok: false, error: 'rich_observation_disabled' })
      return send(response, 200, { ok: true, ...richObservation.ingestServerPush(body) })
    }
    if (request.url === '/task') return send(response, 202, await runTask(body))
    if (request.url === '/cancel') {
      const id = String(body.task_id || '')
      if (!id) {
        for (const { request: queued } of pendingTasks.splice(0)) {
          recentTasks.set(queued.task_id, { task_id: queued.task_id, task_type: queued.task_type, state: 'canceled' })
        }
        while (recentTasks.size > 100) recentTasks.delete(recentTasks.keys().next().value)
        return send(response, 200, cancelTask())
      }
      if (!/^surv-[a-f0-9]{32}-[a-f0-9]{16}$/.test(id)) throw new Error('无效的生存任务标识')
      fencedTasks.add(id)
      if (fencedTasks.size > 256) fencedTasks.delete(fencedTasks.values().next().value)
      return send(response, 200, { ...(activeTask?.task_id === id ? cancelTask() : { ok: true, canceled: false }), fenced: true })
    }
    if (request.url === '/companion') return send(response, 200, companionOperation(body))
    if (request.url === '/events') return send(response, 200,
      agentEvents.since(parseInteger(body.since_sequence, 0, 0, Number.MAX_SAFE_INTEGER),
        parseInteger(body.limit, 64, 1, 128)))
    if (request.url === '/waypoints') return send(response, 200, waypointOperation(body))
    if (request.url === '/session') return send(response, 200, updateSession(body))
    return send(response, 404, { ok: false, error: 'not_found' })
  } catch (error) {
    return send(response, 400, { ok: false, error: safeError(error) })
  }
})

function shutdown() {
  if (stopping) return
  stopping = true
  state = 'stopping'
  if (reconnectTimer) clearTimeout(reconnectTimer)
  clearIdleDisconnect()
  if (taskConnectionTimer) clearTimeout(taskConnectionTimer)
  taskConnectionTimer = null
  if (survivalTimer) clearInterval(survivalTimer)
  survivalTimer = null
  companionController.stopMotion()
  humanBehaviorController.reset()
  if (activeTask && ['waiting_for_connection', 'running'].includes(activeTask.state)) {
    if (resumeInterruptedNavigation && RESUMABLE_TYPES.has(activeTask.task_type)) {
      const suspended = { ...activeTask, state: 'suspended', suspended_at_ms: Date.now(), updated_at_ms: Date.now() }
      persistTasks(suspended, activeTaskArgs)
      emit({ type: 'task_suspended', task: taskStatus(suspended, false), reason: 'agent_process_stopping' })
      activeTask = null
      activeTaskArgs = null
    } else {
      finishTask(activeTask.run_id, false, '服务端停止导致任务中断')
    }
  }
  pendingSessionExit = { code: 'server_stopping', expected: true, detail: 'MineAstr Agent 控制进程正在停止' }
  try { bot?.quit('MineAstr server stopping') } catch (_) {}
  control.close(() => process.exit(0))
  setTimeout(() => process.exit(0), 3000).unref()
}

process.on('SIGTERM', shutdown)
process.on('SIGINT', shutdown)
process.on('uncaughtException', error => {
  lastError = safeError(error)
  emit({ type: 'uncaught_exception', error: lastError })
})
process.on('unhandledRejection', error => {
  lastError = safeError(error)
  emit({ type: 'unhandled_rejection', error: lastError })
})

fs.mkdirSync(dataDir, { recursive: true })
control.listen(0, '127.0.0.1', () => {
  emit({ type: 'ready', port: control.address().port, runtime_version: runtimeVersion })
  if (restoredNavigationTask && activeTask) {
    emit({ type: 'task_resumed', task: taskStatus(activeTask, false), checkpoint: activeTask.navigation_checkpoint || null })
  }
  reconcileSession()
})
