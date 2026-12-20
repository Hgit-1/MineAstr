'use strict'

const { Vec3 } = require('vec3')
const { selectBestWeapon, normalizedEntityName, fightDragon, isAttackableHostile, isRetreatThreat } = require('./combat')
const { walkCaveLeg } = require('./cave-walk')
const { TerrainMemory } = require('./terrain-memory')
const { opticalHit, opticalTarget, eyePosition, opticalPointVisible, physicalTarget, resourceDigAccess } = require('./optical-ray')
const { caveStance, caveEdge, caveReturnPath, maxDryDrop } = require('./cave-movement')
const { passagePreview, routeToCaveFrontier } = require('./cave-frontier')
const { planQuarrySteps } = require('./quarry-return')
const { naturalGrade, walkableGradeEdge } = require('./natural-grade')
const { inspectVeinWindow } = require('./vein-window')
const { recordQuarryLanding, rememberClimbedQuarry, climbedQuarry, takeClimbedQuarry } = require('./quarry-reuse')
const {
  HEALTH, STAIR_DEPTH_LIMIT,
  hazardStop, mayEnterCave, mayMine, mustLeaveCave, resolvedLimits
} = require('./survival-policy')
const { vetoThreshold } = require('./structure-veto')
const { terrainCell, terrainLiquid, terrainStandingState } = require('./navigation-policy')
const { dryResourceLanding } = require('./dig-candidates')
const { tryShallowCrossing, tryWaterDescent } = require('./water-descent')
const POINTS = new Set(['build_portal', 'ignite_portal', 'enter_portal', 'insert_eye', 'fill_bucket', 'pour_water'])
const SURVIVAL_ACTIONS = new Set([...POINTS, 'explore', 'survey_terrain', 'soil_staircase', 'stair_exit',
  'mine_descent', 'cave_enter', 'cave_inspect', 'cave_exit', 'hunt', 'barter', 'follow_eye', 'dragon_fight'])
const QUARRY = new Set(['cow', 'pig', 'chicken', 'sheep', 'rabbit', 'blaze', 'enderman', 'skeleton', 'spider'])
const AIR = new Set(['air', 'cave_air', 'void_air'])
const DIRECTIONS = [new Vec3(1,0,0), new Vec3(-1,0,0), new Vec3(0,1,0), new Vec3(0,-1,0), new Vec3(0,0,1), new Vec3(0,0,-1)]
const lastVisits = new WeakMap()
const woodSurveyFrontiers = new WeakMap()
const failedSurveyRoutes = new WeakMap()
const SURVEY_ROUTE_RETRY_MS = 75_000
const SURVEY_RESELECT_MS = 18_000
const caveFrontiers = new WeakMap()
const stoneSurveyCounts = new WeakMap()
// Track self-dug tread coordinates by bot + world scope, to distinguish
// previously excavated stairs from naturally formed caves during inspection.
const selfDugTreads = new WeakMap()
const SURVEY_HORIZON_BLOCKS = 32 * 16
const SURVEY_FRONTIER_LEG_BLOCKS = 64
const IRON_SURVEY_FRONTIER_RANGES = [64, 96, 128]
const CAVE_WALL_NEAR_RANGE = 14
const CAVE_WALL_OPEN_RANGE = 24

function clearSight(bot, point) {
  const eye = eyePosition(bot)
  const vector = point.minus(eye)
  const distance = vector.norm()
  if (distance < 0.1) return true
  const hit = bot.world.raycast(eye, vector.scaled(1 / distance), distance)
  return !hit || hit.position?.equals(point.floored())
}

// The raycaster skips missing blocks. A long sightline is usable only in
// chunks the client has received, including the intervening columns.
function loadedView(bot, from, to) {
  for (let x = Math.floor(Math.min(from.x, to.x) / 16); x <= Math.floor(Math.max(from.x, to.x) / 16); x++) {
    for (let z = Math.floor(Math.min(from.z, to.z) / 16); z <= Math.floor(Math.max(from.z, to.z) / 16); z++) {
      if (!bot.blockAt(new Vec3(x * 16, Math.floor(from.y), z * 16))) return false
    }
  }
  return true
}

async function equip(bot, id, options) {
  options.assertActive()
  if (options.inventoryDegraded) {
    await options.serverAuthority('inventory_select', { item_id: `minecraft:${id}` })
  } else {
    const item = bot.inventory.items().find(stack => stack.name === id)
    if (!item) throw new Error(`背包中没有 ${id}`)
    if (bot.heldItem?.type !== item.type) await bot.equip(item, 'hand')
  }
  options.assertActive()
}

async function near(bot, point, options, range = 3) {
  options.assertAllowed(point)
  if (bot.entity.position.distanceTo(point) > range + 1) await options.navigate(point, range)
  options.assertActive()
  options.assertAllowed(point)
}

async function useOn(bot, p, item, options, face = DIRECTIONS[2]) {
  await near(bot, p, options)
  const block = bot.blockAt(p)
  if (!block || !clearSight(bot, p.offset(0.5, 0.5, 0.5))) throw new Error('交互目标已不可见')
  await equip(bot, item, options)
  await bot.activateBlock(block, face)
  await options.delay(300)
}

function framePositions(base, dx, dz) {
  const points = []
  for (const h of [0, 4]) for (const w of [1, 2]) points.push(base.offset(w * dx, h, w * dz))
  for (const w of [0, 3]) for (const h of [1, 2, 3]) points.push(base.offset(w * dx, h, w * dz))
  return points
}

async function buildPortal(bot, base, options) {
  // The model may select a visible anchor, never the coordinates of the individual placements.
  const axes = [[1, 0], [0, 1], [-1, 0], [0, -1]]
  const frame = axes.map(([dx, dz]) => framePositions(base, dx, dz)).find(points => points.every(p => {
    const block = bot.blockAt(p)
    return block && !options.isForbidden(p) && !options.protectedAt(p)
      && (AIR.has(block.name) || block.name === 'obsidian')
  }) && points.slice(0, 2).every(p => bot.blockAt(p.offset(0, -1, 0))?.boundingBox === 'block'))
  if (!frame) throw new Error('所选表面上没有可安全建造的 4×5 门框空地')
  // Build the two base blocks first and then climb outward from the base. Add two
  // structural corner blocks only when no neighboring face can support the pillars.
  const ordered = [frame[0], frame[1], ...frame.slice(4), frame[2], frame[3]]
  const corners = [frame[4].offset(0, -1, 0), frame[7].offset(0, -1, 0)]
  for (const p of [...corners, ...ordered]) {
    if (p === corners[0] || p === corners[1]) {
      if (bot.blockAt(p)?.boundingBox === 'block') continue
      if (bot.blockAt(p.offset(0, -1, 0))?.boundingBox !== 'block' || !AIR.has(bot.blockAt(p)?.name)) {
        throw new Error('门框柱底部缺少支撑')
      }
    }
    if (bot.blockAt(p)?.name === 'obsidian') continue
    await near(bot, p, options)
    if (options.protectedAt(p) || !AIR.has(bot.blockAt(p)?.name)) throw new Error('门框位置已改变')
    const support = DIRECTIONS.map(face => [bot.blockAt(p.minus(face)), face]).find(([b]) => b?.boundingBox === 'block'
      && !options.isForbidden(b.position) && clearSight(bot, b.position.offset(.5, .5, .5)))
    if (!support) throw new Error('门框缺少可见支撑面')
    await equip(bot, p === corners[0] || p === corners[1] ? 'cobblestone' : 'obsidian', options)
    await bot.placeBlock(...support)
  }
  return { operation: 'build_portal' }
}

async function enterPortal(bot, p, options) {
  const before = options.dimension()
  const kind = bot.blockAt(p)?.name
  if (!['nether_portal', 'end_portal'].includes(kind)) throw new Error('没有已激活的传送门')
  // Aim for the exact cell, then stand inside it until the vanilla transition.
  await near(bot, p, options, 1)
  const timeout = Date.now() + 16000
  try {
    while (Date.now() < timeout && options.dimension() === before) {
      options.assertActive()
      if (bot.blockAt(p)?.name !== kind) throw new Error('传送门已消失')
      const target = p.offset(.5, 0, .5)
      const delta = target.minus(bot.entity.position)
      if (Math.hypot(delta.x, delta.z) > .18) {
        options.assertAllowed(bot.entity.position.plus(delta.scaled(Math.min(1, .5 / Math.max(.01, delta.norm())))))
        await bot.lookAt(bot.entity.position.offset(delta.x, 1.62, delta.z), true)
        options.assertActive()
        bot.setControlState('forward', true)
      } else bot.setControlState('forward', false)
      await options.delay(75)
    }
  } finally { bot.setControlState('forward', false) }
  if (options.dimension() === before) throw new Error('未观察到维度切换')
  return { operation: 'enter_portal', dimension: options.dimension() }
}

function dryClear(block) {
  const cell = terrainCell(block)
  return cell.clear || cell.thin
}

function safeCell(bot, p, options, requireSight = true) {
  const head = p.offset(0, 1, 0)
  return terrainStandingState(bot, p, options) === 'valid'
    && (!requireSight || clearSight(bot, p.offset(.5, .5, .5)) || clearSight(bot, head.offset(.5, .5, .5)))
}

function actualStep(bot, point) {
  return bot.entity.onGround && bot.entity.position.floored().equals(point)
}

function lowerCardinalTreadApproach(bot, from, tread, options) {
  if (from.y !== tread.y || Math.abs(from.x - tread.x) !== 1 || Math.abs(from.z - tread.z) !== 1) return null
  const dry = point => safeCell(bot, point, options, false) && [-1, 0, 1].every(dy =>
    !terrainLiquid(bot.blockAt(point.offset(0, dy, 0))))
  if (!actualStep(bot, from) || !dry(from) || !dry(tread)) return null
  const corners = [new Vec3(tread.x, from.y - 1, from.z), new Vec3(from.x, from.y - 1, tread.z)]
  return corners.find(point => {
    const overhead = point.offset(0, 2, 0)
    const block = bot.blockAt(overhead)
    return dry(point) && !options.isForbidden?.(overhead) && block && !terrainLiquid(block)
      && terrainCell(block, options.awarenessAt?.(overhead)).clear
  }) ?? null
}

function liveRoute(bot, options, routes) {
  const route = routes.get(bot)
  if (!route || route.entity !== bot.entity || route.dimension !== options.dimension()) return null
  if (route.history && route.history !== explorationHistory(bot, options)) return null
  return route
}

// Routes are keyed by world + survival run so a reconnecting Bot can resume
// the same shaft instead of starting from an empty in-memory map. The scope
// comes from the agent (world = per-save data directory, run = surv-<id>).
function routeScope(options, kind) {
  const base = typeof options.routeScope === 'function' ? options.routeScope() : options.routeScope
  if (!base || !base.world || !base.run) return null
  return { world: String(base.world), run: String(base.run), kind }
}

function routeStore(options) {
  return typeof options.routeStore?.load === 'function'
    && typeof options.routeStore?.save === 'function' ? options.routeStore : null
}

function persistRoute(bot, options, route, kind) {
  const store = routeStore(options)
  const scope = routeScope(options, kind)
  if (!store || !scope) return false
  return store.save(scope, {
    dimension: route.dimension,
    anchor: route.points[0] || route.anchor || null,
    points: route.points,
    mine: route.mine === true,
    ...(route.mine && Number.isSafeInteger(route.probeSteps) ? { probeSteps: route.probeSteps } : {}),
    ...(route.inGallery ? { inGallery: true } : {}),
    heading: route.heading || null,
    mouth: route.mouth || null,
    inward: route.inward || null
  }) !== false
}

function forgetRoute(options, kind) {
  const store = routeStore(options)
  const scope = routeScope(options, kind)
  if (store && scope) store.save(scope, null)
}

// Keep only the current world's/run's visit history. A restarted run must
// neither inherit old cave counts nor keep every previous run alive in RAM.
function explorationHistory(bot, options) {
  const scope = routeScope(options, 'stair')
  const key = JSON.stringify([scope?.world, scope?.run, options.dimension()])
  let record = selfDugTreads.get(bot)
  if (!record || record.key !== key || (!scope && record.entity !== bot.entity)) {
    const history = { key, entity: bot.entity, stairs: new Set(), cave: new Set(), mouths: [],
      probeExhausted: [], sweep: { index: 0 } }
    const store = routeStore(options)
    const scope = routeScope(options, 'probe-sites')
    const saved = store && scope ? store.load(scope) : null
    for (const p of saved?.points || []) history.probeExhausted.push(new Vec3(p.x, p.y, p.z))
    record = history
    selfDugTreads.set(bot, record)
  }
  return record
}

function probeSiteNearby(history, point) {
  if (!point) return false
  return history.probeExhausted?.some(site => Math.abs(site.x - point.x) <= 2
    && Math.abs(site.y - point.y) <= 2 && Math.abs(site.z - point.z) <= 2) ?? false
}

function rememberProbeExhausted(bot, options, route) {
  const history = explorationHistory(bot, options)
  const anchor = route.points?.[0]
  if (!anchor) return
  history.probeExhausted ??= []
  if (!probeSiteNearby(history, anchor)) {
    history.probeExhausted.push(anchor.clone())
    const store = routeStore(options)
    const scope = routeScope(options, 'probe-sites')
    if (store && scope) store.save(scope, { dimension: options.dimension(), anchor,
      points: history.probeExhausted, mine: false })
  }
}

function recordSelfDugTreads(bot, options, route) {
  const { stairs } = explorationHistory(bot, options)
  for (const point of route.points) stairs.add(point.toString())
}

// Rebuild a live route from persisted coordinates. Every stored foothold is
// re-validated against the current world; nothing is assumed reachable. The
// Bot must itself be standing on (or beside) one of the stored points.
//
// This runs right after a reconnect, when the entity may not yet be grounded
// and the chunks around the shaft are still arriving. Failing instantly there
// is what turned a recoverable kick into "没有可用的原路返回记录", so the
// restore waits a bounded amount for the world to answer.
async function restoreRoute(bot, options, kind, forReturn = false) {
  const store = routeStore(options)
  const scope = routeScope(options, kind)
  if (!store || !scope || !bot?.entity) return null
  let saved
  try { saved = store.load(scope) } catch (_) { return null }
  if (!saved || saved.dimension !== options.dimension()) return null
  const storedPoints = Array.isArray(saved.points) ? saved.points : []
  if (!storedPoints.length) return null
  const deadline = Date.now() + 6_000
  for (;;) {
    if (bot.entity.onGround || Date.now() >= deadline) break
    options.assertActive?.()
    await (options.delay ? options.delay(200) : new Promise(resolve => setTimeout(resolve, 200)))
  }
  const storedAll = storedPoints.map(p => new Vec3(p.x, p.y, p.z))
  // Keep every stored foothold and let the return walk decide point by point:
  // one blocked cell is a sidestep, not a lost route. Only a route whose
  // deepest point is above the Bot is genuinely foreign.
  const stored = storedAll
  const feet = bot.entity.position.floored()
  // A nearby broken tread with a short open drop is still identifiable on
  // reconnect. Keep the actual stored points; never label the pit a tread.
  if (forReturn && kind === 'stair' && belowBrokenQuarryTip(bot, options, stored)) {
    return { dimension: options.dimension(), entity: bot.entity, points: stored,
      anchor: stored[0], mine: saved.mine === true, restored: true }
  }
  // Routes are recorded surface-first with the deepest foothold last, and the
  // Bot stands on the deepest one. Searching from the shallow end matched a
  // tread *above* the Bot whenever it stood within two cells underneath one
  // (a Euclidean distance of 2 also covers two cells of vertical gap); the
  // route was trimmed above the Bot and then thrown away as "a shaft the Bot
  // never entered", which is how a recorded climb died on its own first step.
  // Walk from the deep end instead, and never re-anchor the Bot above itself.
  const standsNear = p => p.distanceTo(feet) <= 2 && p.y <= feet.y + 1
  let at = -1
  for (let i = stored.length - 1; i >= 0; i--) {
    if (standsNear(stored[i])) { at = i; break }
  }
  if (at === -1) {
    // The Bot may be standing beside the deepest stored step after a small
    // slide; accept a two-cell tolerance at the tip only. A tip more than one
    // block above the Bot means the recorded shaft continues above where the
    // Bot stands, so claiming it would invent a return the Bot never made.
    const tip = stored.length - 1
    if (stored[tip].y <= feet.y + 1 && stored[tip].distanceTo(feet) <= 3) {
      stored[tip] = feet
    } else return null
  }
  const points = stored.slice(0, (at === -1 ? stored.length : at + 1))
  // The deepest stored point must be at or below the Bot; otherwise the route
  // claims to know a shaft the Bot never entered.
  if (points.at(-1).y > feet.y + 1) return null
  const route = { dimension: options.dimension(), entity: bot.entity, points, restored: true }
  if (saved.mine) {
    route.mine = true
    // Older snapshots did not distinguish walking from digging. Count the
    // whole saved route rather than grant a fresh blind budget on reconnect.
    route.probeSteps = saved.probeSteps ?? storedAll.length - 1
    route.probeExhausted = saved.probeExhausted === true
    route.inGallery = saved.inGallery === true
  }
  if (saved.heading) route.heading = new Vec3(saved.heading.x, saved.heading.y, saved.heading.z)
  // Record self-dug treads for stair routes so cave inspection won't count
  // traversing them again as "new" cells when exploring natural caves.
  if (kind === 'stair') recordSelfDugTreads(bot, options, route)
  return route
}

// Only recognize a local collapse of an actual stair: a missing floor, its
// surviving adjacent upper tread, and an open column to the grounded miner.
// This does not adopt arbitrary underground anchors, caves, or unfetched cells.
function belowBrokenQuarryTip(bot, options, points) {
  const feet = bot.entity.position.floored(), tip = points.at(-1), upper = points.at(-2)
  if (!tip || !upper || !actualStep(bot, feet) || !safeCell(bot, feet, options, false)) return false
  const gap = tip.y - feet.y
  if (gap < 2 || gap > 4 || Math.abs(tip.x - feet.x) + Math.abs(tip.z - feet.z) > 1
      || upper.y !== tip.y + 1 || Math.abs(upper.x - tip.x) + Math.abs(upper.z - tip.z) !== 1
      || !safeCell(bot, upper, options, false)) return false
  const open = p => !options.isForbidden?.(p) && stairClear(bot.blockAt(p))
  if (![tip.offset(0, -1, 0), tip, tip.offset(0, 1, 0)].every(open)) return false
  for (let dy = 0; dy <= gap; dy++) if (!open(feet.offset(0, dy, 0))) return false
  return true
}

async function rejoinQuarry(bot, options, route, climbedTrail) {
  const start = bot.entity.position.floored(), tread = route.points.at(-2)
  const permitted = p => !options.isForbidden?.(p) && !options.protectedAt?.(p)
  const floor = p => {
    const b = bot.blockAt(p), shape = terrainCell(b, options.awarenessAt?.(p))
    return permitted(p) && shape.support && shape.fullHeight && !shape.falling && !shape.leaf && !terrainLiquid(b)
  }
  const passage = (p, sight = false) => {
    const b = bot.blockAt(p)
    if (!permitted(p) || !b || terrainLiquid(b) || terrainCell(b, options.awarenessAt?.(p)).hazard) return 'blocked'
    if (stairClear(b)) return 'clear'
    return !protectsTread(route, p) && stairCutAllowed(bot, p, options, sight) ? 'cut' : 'blocked'
  }
  if (!options.digSoil || !mayMine(bot.health)) return false
  const steps = planQuarrySteps(start, tread, { floor, passage })
  if (!steps) return false
  for (const { from, to, clearance } of steps) {
    options.assertActive()
    const ready = () => actualStep(bot, from) && safeCell(bot, from, options, false) && mayMine(bot.health)
      && floor(to.offset(0, -1, 0)) && clearance.every(q => passage(q) !== 'blocked')
    if (!ready()) return false
    for (const p of clearance) {
      if (passage(p) === 'clear') continue
      const recheck = () => ready() && passage(p, true) === 'cut'
      if (!recheck()) return false
      await options.digSoil(p, recheck)
      options.assertActive()
      if (passage(p) !== 'clear') return false
    }
    if (!ready() || !clearance.every(p => passage(p) === 'clear') || !safeCell(bot, to, options, false)) return false
    if (!await confirmedLanding(bot, options, to, 4)) return false
    recordQuarryLanding(climbedTrail, bot.entity.position.floored())
    options.emit?.({ type: 'survival_quarry_step', route: 'stair_exit', from, position: to, tread })
  }
  return actualStep(bot, tread)
}

async function returnAlong(bot, options, routes, type) {
  let route = liveRoute(bot, options, routes)
  let restored = false
  // Bounded repair attempts over the whole call. Every rung below either lands
  // the Bot, shortens the route, or counts here, so a shape the repairs cannot
  // solve ends with a named failure instead of an endless loop.
  let repairs = 0
  const REPAIR_BUDGET = 12
  const kind = type === 'cave_exit' ? 'cave' : 'stair'
  // Every failed return step has to say *which* tread failed, *why*, and how
  // much of the route was left. Round 61 spent 6 s inside the tread walker and
  // then raised a bare "来路已改变"; no survival_* event was emitted at all, so
  // the log could not distinguish a dead foothold from a failed hop or a lost
  // route. This event is the single place that answer comes from.
  const stepFailed = (clause, tread, extra = {}) => {
    options.emit?.({
      type: 'survival_exit_step_failed',
      route: type,
      tread: tread || null,
      clause: String(clause),
      remaining: Array.isArray(route?.points) ? route.points.length : 0,
      position: bot.entity.position.floored(),
      ...extra,
    })
  }
  // Being in liquid is judged before the route is even read. Round 108 walked
  // off its fourth tread into a pond, sank to (-62,56,-15), and every later
  // step was judged from eight blocks underwater: the dry tread it had cut was
  // reported as `tread_above_reach:2`, when the two-block rise was really a
  // swim back to a foothold. This runs before the route restore and the
  // "already outdoors" shortcuts so none of them can answer for a submerged
  // Bot, and the swim is bounded to the water column's own height.
  {
    const here = bot.entity.position.floored()
    const wetCell = () => /water|lava|bubble_column/.test(bot.blockAt(bot.entity.position.floored())?.name || '')
      || /water|lava|bubble_column/.test(bot.blockAt(bot.entity.position.floored().offset(0, 1, 0))?.name || '')
    if (wetCell()) {
      options.emit?.({ type: 'survival_exit_in_liquid', route: type, position: here,
        tread: route?.points?.at(-1) || null, remaining: Array.isArray(route?.points) ? route.points.length : 0 })
      let surfaced = null
      for (let dy = 0; dy <= 16; dy++) {
        const cell = here.offset(0, dy, 0)
        const head = cell.offset(0, 1, 0)
        const wet = name => /water|lava|bubble_column/.test(name || '')
        if (wet(bot.blockAt(cell)?.name) || wet(bot.blockAt(head)?.name)) continue
        surfaced = cell
        break
      }
      if (surfaced) {
        try { await confirmedWalk(bot, options, surfaced, 6) } catch (_) { options.assertActive() }
      }
      const nowAt = bot.entity.position.floored()
      if (!wetCell() && !nowAt.equals(here)) {
        options.emit?.({ type: 'survival_exit_surfaced', route: type, from: here, to: nowAt })
      } else {
        stepFailed('submerged', route?.points?.at(-1) || null, { position: nowAt })
        throw new Error('回程起点在水下，拒绝在液体中开挖')
      }
    }
  }
  if (!route) {
    route = await restoreRoute(bot, options, kind, true)
    restored = Boolean(route)
    if (route) {
      routes.set(bot, route)
      options.emit?.({ type: 'survival_route_restored', route: kind, points: route.points.length })
    }
  }
  if (!route) {
    // Last resort: walk to the persisted surface anchor with the normal
    // navigator and only report success after standing on it.
    const store = routeStore(options)
    const scope = routeScope(options, kind)
    const anchor = store && scope ? store.load(scope)?.anchor : null
    // The persisted anchor is only a surface proof when it really is one. Round
    // 76 persisted an anchor at y=31 after a descent stopped deep, and this
    // branch then walked the Bot onto it and reported a completed exit - 37
    // blocks under the real surface, in 2.4 s. A cell is a surface anchor only
    // if its whole column is open to the sky.
    if (anchor && safeCell(bot, new Vec3(anchor.x, anchor.y, anchor.z), options, false)
        && skyColumnClear(bot, new Vec3(anchor.x, anchor.y, anchor.z))) {
      try {
        await confirmedWalk(bot, options, new Vec3(anchor.x, anchor.y, anchor.z), 10)
      } catch (error) {
        options.assertActive()
        stepFailed(`anchor_walk_failed:${String(error?.message || error).slice(0, 40)}`, null, { anchor })
        throw error
      }
      // Standing on the anchor is proof, so the persisted route is spent too.
      forgetRoute(options, kind)
      routes.delete(bot)
      options.emit?.({ type: 'survival_route_recovered', route: type, position: bot.entity.position.floored() })
      return { operation: type, position: bot.entity.position.floored(), recovered: true }
    }
    // A reconnect destroys the in-memory route. The persisted route is the
    // primary recovery; when even that is gone, climb out instead of claiming
    // a return that did not happen.
    if (type === 'stair_exit' && options.digSoil) {
      // Already out: a descent can stop before cutting anything (liquid ahead
      // at the surface, round 42), leaving no shaft to walk. If the Bot is
      // verifiably outdoors the exit's goal is already true - but only the
      // persisted anchor, not an open column over a well, can prove that.
      const store = routeStore(options)
      const scope = routeScope(options, kind)
      const anchor = store && scope ? store.load(scope)?.anchor : null
      const feet = bot.entity.position.floored()
      const outdoor = skySurface(bot, feet, anchor?.y)
      if (bot.entity.onGround && outdoor) {
        // Standing on the anchor (or on terrain the Bot's own surroundings
        // expose) is an independent proof, so zero climbed steps are
        // acceptable here - and only here.
        const claim = surfaceClaim(feet, 0, outdoor.source === 'anchor' || outdoor.source === 'terrain')
        if (claim) {
          routes.delete(bot)
          options.emit?.({ type: 'survival_route_already_surface', route: type, position: feet,
            evidence: claim.evidence, surface: outdoor.surface })
          return { operation: type, position: feet, escaped_steps: 0, ...claim, recovered: true }
        }
      }
      const climbed = await emergencyAscent(bot, options)
      if (climbed) { spendAscentRoute(bot, options, routes, kind); return { operation: type, ...climbed, recovered: true } }
      // `remaining` reports the route still on record at the moment the ascent
      // failed. A restore that produced points but could not be walked keeps a
      // positive count; only a genuinely empty route reports 0.
      const remaining = Array.isArray(route?.points) ? route.points.length : 0
      options.emit?.({ type: 'survival_exit_ascent_failed', route: type, tread: null,
        remaining, position: bot.entity.position.floored() })
    }
    stepFailed('no_route_and_no_anchor', null)
    throw new Error('没有可用的原路返回记录，且已知出口坐标不可达')
  }
  // Mining can leave the Bot below the recorded tip. Keep the original
  // treads and anchor: the return loop walks from the actual position and
  // verifies each landing, including the approach to the old tip.
  // The Bot is above the deepest recorded point, so it is already out of the
  // shaft. Round 50: it dug to y=66, mined the exposed stone, then stepped up
  // to y=67; the exit still tried to walk back into a tread it had left and
  // reported "来路已改变". A route only applies while the Bot is at or below
  // its tip - otherwise the exit's goal is already satisfied.
  {
    const tip = route.points.at(-1)
    const feet = bot.entity.position.floored()
    // Climbing above the tip only proves the exit once the Bot is genuinely
    // outdoors. Inside a 1x1 well the column is always open, so a Bot one step
    // up its own wall would otherwise claim `surface_reached` (the documented
    // false success). `skySurface` requires the column and the surface height.
    const outdoor = tip && feet.y > tip.y && bot.entity.onGround
      ? skySurface(bot, feet, route.points[0]?.y) : null
    if (outdoor && safeCell(bot, feet, options, false)) {
      const claim = surfaceClaim(feet, feet.y - tip.y, true)
      if (claim) {
        routes.delete(bot)
        forgetRoute(options, kind)
        options.emit?.({ type: 'survival_route_above_tip', route: type, position: feet, tip,
          evidence: claim.evidence, surface: outdoor.surface })
        return { operation: type, position: feet, recovered: true, ...claim }
      }
    }
  }
  // Standing on the recorded anchor is only a surface claim when that anchor
  // really is a surface cell. A descent that stopped with the Bot already deep
  // re-anchored its route underground (round 76: anchor and single point at
  // y=31 while the real surface was y=71), and the loop below then popped that
  // one point and returned `recovered: true` without walking a single block -
  // `stair_exit` "completed" in 2.4 s with the Bot 37 blocks underground, so the
  // run kept planning from inside the shaft and never found iron.
  if (route.points.length === 1) {
    const only = route.points[0]
    const anchoredAtSurface = skySurface(bot, only, route.points[0]?.y)
    if (!anchoredAtSurface) {
      const remaining = route.points.length
      options.emit?.({ type: 'survival_exit_anchor_underground', route: type,
        tread: only, remaining, position: bot.entity.position.floored() })
      // A single stored anchor that is *not* the surface is not proof the shaft
      // is lost. A staircase that stopped after its first cut stores exactly
      // that shape (round 112: anchor (-80,65,-41) one cell below its own rim,
      // open sky above, run blocked at t=144 s with a stone pickaxe already
      // crafted). When the Bot can still dig, climb out and report the ascent
      // instead of refusing outright; only a failed ascent is a real failure.
      if (type === 'stair_exit' && options.digSoil) {
        const climbed = await emergencyAscent(bot, options)
        if (climbed) {
          spendAscentRoute(bot, options, routes, kind)
          return { operation: type, ...climbed, recovered: true }
        }
        options.emit?.({ type: 'survival_exit_ascent_failed', route: type, tread: only,
          remaining, position: bot.entity.position.floored() })
      }
      stepFailed('anchor_underground', only, { anchor: only })
      throw new Error('记录的返程锚点仍在地下，不能当作已回到地面')
    }
  }
  // The exit consumes the active route by popping treads. Keep their visit
  // history before that happens; a later cave inspection has no stair route.
  if (kind === 'stair') recordSelfDugTreads(bot, options, route)
  const quarryAnchor = kind === 'stair' && !route.mine ? route.points[0] : null
  const climbedTrail = quarryAnchor && actualStep(bot, bot.entity.position.floored()) ? [] : null
  while (route.points.length) {
    options.assertActive()
    if (bot.entity.onGround) recordQuarryLanding(climbedTrail, bot.entity.position.floored())
    const p = route.points.at(-1)
    // The pre-loop liquid check covers a submerged start. A Bot that only
    // slips into water later is caught here on the next iteration, so the
    // two paths share one rule instead of one verdict pretending to be two.
    if (/water|lava|bubble_column/.test(bot.blockAt(bot.entity.position.floored())?.name || '')) {
      options.emit?.({ type: 'survival_exit_in_liquid', route: type,
        position: bot.entity.position.floored(), tread: p, remaining: route.points.length })
      stepFailed('submerged', p, { position: bot.entity.position.floored() })
      throw new Error('回程起点在水下，拒绝在液体中开挖')
    }
    // The last waypoint can be bypassed only with independent surface proof.
    // A cave mouth can sit under a steep outdoor slope (round 205), so prove
    // nearby ground by its dry, open connection to the actual outdoor anchor.
    const nearbySurface = () => {
      if (route.points.length !== 1) return null
      const anchor = route.anchor ?? p
      const feet = bot.entity.position.floored()
      if (feet.equals(p) || !actualStep(bot, feet) || feet.y < anchor.y || feet.distanceTo(anchor) > 5
          || !safeCell(bot, feet, options, false)) return null
      if (kind === 'cave' ? !connectedCaveSurface(bot, feet, anchor, options) : !skySurface(bot, feet)) return null
      options.emit?.({ type: 'survival_exit_surface_detour', route: type, tread: p, position: feet })
      spendAscentRoute(bot, options, routes, kind)
      return { operation: type, position: feet, recovered: true }
    }
    const alreadyOutside = nearbySurface()
    if (alreadyOutside) return alreadyOutside
    // A foothold whose floor was removed is no longer a foothold. Checking the
    // support block explicitly catches the case a `safeCell` pass would miss
    // when the cell itself is still open air.
    const support = bot.blockAt(p.offset(0, -1, 0))
    const feetNow = bot.entity.position.floored()
    const caveSurface = kind === 'cave' && caveStance(bot, p, options)
    if (route.points.length > 1 && caveSurface && actualStep(bot, feetNow)
        && Math.abs(p.x - feetNow.x) + Math.abs(p.z - feetNow.z) === 1) {
      const leg = options.walkCaveLeg || (bot.pathfinder?.goto && bot.on ? walkCaveLeg : null)
      if (!caveEdge(bot, feetNow, p, options, true)) {
        if (!await walkCaveRamp(bot, feetNow, p, options, leg)) {
          stepFailed('no_dry_return_path', p); throw new Error('洞内返程坡道已改变')
        }
      } else if (leg) {
        await leg(bot, feetNow, [p], () => !caveEdge(bot, feetNow, p, options, true), options)
        for (let i = 0; !bot.entity.onGround && i < 8; i++) { options.assertActive(); await options.delay(50) }
      } else await confirmedWalk(bot, options, p, 4)
      if (!actualStep(bot, p)) { stepFailed('cave_landing_unconfirmed', p); throw new Error('洞内返程落脚点未确认') }
    }
    const floorHeld = caveSurface || (support?.boundingBox === 'block' && !/magma|cactus|campfire|lava|pointed_dripstone/.test(support.name))
    // A single spoiled foothold is not proof the whole shaft is gone: the
    // recordings walk around one shifted block and only climb out when the
    // route as a whole is unusable. Try a one-step side adjustment first.
    if (!(kind === 'cave' ? caveSurface : safeCell(bot, p, options, false)) || !floorHeld) {
      if (kind === 'stair' && belowBrokenQuarryTip(bot, options, route.points)) {
        // A standable cell at the old height is not a side step from three
        // blocks below. Reconnect to the preceding real tread, not a height.
        const upper = route.points.at(-2)
        try {
          if (!await rejoinQuarry(bot, options, route, climbedTrail)) throw new Error('未找到或未能走完通往原台阶的安全路径')
        } catch (error) {
          options.assertActive()
          stepFailed('quarry_rejoin_failed', p, { to: upper, detail: String(error.message) })
          throw error
        }
        route.points.pop() // only the broken tip; the landed-on upper tread stays on record
        persistRoute(bot, options, route, kind)
        options.emit?.({ type: 'survival_quarry_rejoined', route: type, tread: upper, position: bot.entity.position.floored() })
        continue
      }
      const sidestep = HORIZONTAL.map(direction => p.plus(direction))
        .filter(q => safeCell(bot, q, options, false)
          && Math.abs(q.y - p.y) <= 1 && q.distanceTo(p) > 0)
        .sort((a, b) => a.distanceTo(bot.entity.position) - b.distanceTo(bot.entity.position))[0]
      if (!sidestep) {
        // Fall back to a verified upward exit rather than claiming success.
        if (type === 'stair_exit' && options.digSoil) {
          const climbed = await emergencyAscent(bot, options)
          if (climbed) { spendAscentRoute(bot, options, routes, kind); return { operation: type, ...climbed, recovered: true } }
          // A lost route plus a failed ascent is two different failures. The
          // log used to report only "来路已改变" and the ascent's own cause (no
          // legal cut, liquid overhead, a walk that never landed) was lost.
          options.emit?.({ type: 'survival_exit_ascent_failed', route: type, tread: p,
            remaining: route.points.length, position: bot.entity.position.floored() })
        }
        stepFailed(`tread_unusable:${floorHeld ? 'unsafe_cell' : `floor:${support?.name || 'none'}`}`, p)
        throw new Error('来路已改变，拒绝强行返回')
      }
      try {
        await confirmedWalk(bot, options, sidestep, 4)
        options.emit?.({ type: 'survival_route_sidestep', from: p, to: sidestep })
      } catch (error) {
        options.assertActive()
        stepFailed(`sidestep_walk_failed:${String(error?.message || error).slice(0, 40)}`, p, { to: sidestep })
        throw error
      }
      route.points[route.points.length - 1] = sidestep
      persistRoute(bot, options, route, kind)
      continue
    }
    // A step more than one block above the bot is not walkable *directly*, but
    // it is not proof the route is lost. Two shapes reach this branch:
    //   * A recorded gap of one missing tread (round 96: two up, three across).
    //   * A distant surface anchor after a cave exploration (round 104: the
    //     route was consumed down to the outside anchor (-75,63,-25) while the
    //     Bot stood at (-82,61,-27); the save shows an open cave floor from
    //     x=-82..-77 at y=61 and a one-block step up at x=-76..-75, i.e. an
    //     ordinary walkable ramp, not a wall).
    // `tread_above_reach:3` was reported in 8 s without a single move.
    //
    // The pathfinder climbs one-block steps on its own, so the first and
    // cheapest answer is a real walk toward the target. Only when that fails
    // does the climb ladder apply, and only then is the step reported lost.
    const climb = p.y - bot.entity.position.floored().y
    if (climb > 1) {
      try {
        await confirmedWalk(bot, options, p, 8)
      } catch (_) { options.assertActive() }
      const outsideAfterApproach = nearbySurface()
      if (outsideAfterApproach) return outsideAfterApproach
      if (actualStep(bot, p)) {
        route.points.pop()
        continue
      }
      // A recorded gap of one missing tread is crossable by standing on a
      // one-up rung (existing cell first, then a verified cut). Round 96's
      // route held (359,25,426) followed by (358,23,428) with no point between.
      await climbToTread(bot, options, p)
      options.assertActive()
      if (actualStep(bot, p)) {
        route.points.pop()
        continue
      }
      // A genuine wall still has to be answered honestly. For a dig-capable
      // stair exit the verified ascent remains the fallback; a cave exit has no
      // shaft to dig through, so it reports instead.
      if (type === 'stair_exit' && options.digSoil) {
        const climbed = await emergencyAscent(bot, options)
        if (climbed) { spendAscentRoute(bot, options, routes, kind); return { operation: type, ...climbed, recovered: true } }
        options.emit?.({ type: 'survival_exit_ascent_failed', route: type, tread: p, climb,
          remaining: route.points.length, position: bot.entity.position.floored() })
      }
      stepFailed(`tread_above_reach:${p.y - bot.entity.position.floored().y}`, p, { climb })
      throw new Error('来路已改变，拒绝强行返回')
    }
    // Reached only by standing ON the tread cell itself. A neighbouring or
    // adjacent column is not the tread: accepting it skipped the real move and
    // stranded the exit (rounds 34 and 41 both showed this shape).
    const standsAtTread = () => actualStep(bot, p)
    if (!standsAtTread()) {
      // A tread directly under the Bot needs a jump, not a walk: the generic
      // navigator gets a goal it is already overlapping and never lands on it
      // (round 34 stalled this way at (1.3,68,-12.5) under (1,69,-12)).
      const feet = bot.entity.position.floored()
      // Straddling a block boundary means the tread can share either column,
      // but a jump only helps straight up: jumping from a diagonal cell lands
      // back in the same column and never on the tread (round 41).
      const sameColumn = feet.x === p.x && feet.z === p.z && p.y - feet.y === 1
      const adjacentUp = Math.abs(feet.x - p.x) <= 1 && Math.abs(feet.z - p.z) <= 1
        && p.y - feet.y === 1
      // Round 58: after collecting the cobblestone it had just mined, the Bot
      // stepped back to (4,62,103.69) while the next tread was (4,63,104.7) -
      // one block up and one block across, but two cells away on the diagonal.
      // Neither the jump branch (needs adjacency) nor the walker (the goal is
      // two blocks off and the hop never lands) could close that, and the exit
      // died with "来路已改变". A miner shifts one cell toward the stair first,
      // then hops. Do that before the jump/walk attempts.
      const horizontal = Math.abs(feet.x - p.x) + Math.abs(feet.z - p.z)
      if (!sameColumn && !adjacentUp && p.y - feet.y === 1 && horizontal > 1) {
        const toward = HORIZONTAL.map(d => feet.plus(d))
          .filter(q => safeCell(bot, q, options, false)
            && Math.abs(q.x - p.x) + Math.abs(q.z - p.z) < horizontal)
          .sort((a, b) => (Math.abs(a.x - p.x) + Math.abs(a.z - p.z))
            - (Math.abs(b.x - p.x) + Math.abs(b.z - p.z)))[0]
        if (toward) {
          try {
            await confirmedWalk(bot, options, toward, 4)
            options.emit?.({ type: 'survival_tread_approach', from: feet, to: toward, tread: p })
          } catch (error) {
            options.assertActive()
            // A blocked approach is a bad tread, not a lost shaft: fall through
            // to the repair below instead of raising here.
          }
        }
      }
      // A same-height diagonal can straddle two walls even though its ends
      // are both valid. On a shaft return, try the loaded, dry cardinal notch
      // one step lower without rewriting or skipping the recorded tread.
      const lower = type === 'stair_exit' && lowerCardinalTreadApproach(bot, feet, p, options)
      if (lower && await confirmedLanding(bot, options, lower, 3)) {
        options.emit?.({ type: 'survival_tread_approach', from: feet, to: lower, tread: p })
        await climbToTread(bot, options, p)
      }
      // A hop moves one axis at a time, so a diagonal tread is two hops, not
      // one. `climbToTread` judges each hop by the landing cell, which is what
      // separates "needs another hop" from "not reachable".
      if (climb === 1) await climbToTread(bot, options, p)
      const outsideAfterHop = nearbySurface()
      if (outsideAfterHop) return outsideAfterHop
      // Give a long approach one retry, but do not repeat a local walk that
      // never left the same cell. Let the verified lateral/re-cut path try next.
      let landed = standsAtTread()
      for (const seconds of [5, 9]) {
        if (landed) break
        const before = bot.entity.position.floored()
        try {
          await confirmedWalk(bot, options, p, seconds)
          landed = standsAtTread()
        } catch (error) {
          options.assertActive()
          const outsideAfterWalk = nearbySurface()
          if (outsideAfterWalk) return outsideAfterWalk
          if (!safeCell(bot, p, options, false)) throw error
        }
        const after = bot.entity.position.floored()
        if (type === 'stair_exit' && !landed && seconds === 5 && before.equals(after)
            && Math.abs(before.y - p.y) <= 1 && Math.abs(before.x - p.x) <= 1 && Math.abs(before.z - p.z) <= 1) {
          options.emit?.({ type: 'survival_exit_walk_stalled', route: type, tread: p, position: after, walkBudget: seconds })
          break
        }
      }
      if (!landed) {
        // One bad tread in a long recorded climb used to end the whole run
        // (round 55: 25 steps climbed correctly, then one hop failed, and the
        // surface was two steps away). The repairs below are tried in order,
        // and each one has to be *proven by where the Bot actually stands*.
        //
        // Round 68/69 exposed the defect this guards against: the detour rung
        // rewrote the recorded tip to a neighbouring cell without ever walking
        // there, so the next iteration found the same dead tread from the new
        // name and the loop ping-ponged between two cells forever (detour
        // (2,55,-23) -> (1,55,-23) -> (2,55,-23) ...). Detour and re-cut are
        // now independent attempts and neither may consume the other; a repair
        // that does not move the Bot is a failed attempt, not a fix.
        const feetNow = bot.entity.position.floored()
        repairs += 1
        if (repairs > REPAIR_BUDGET) {
          options.emit?.({ type: 'survival_exit_step_failed', route: type, tread: p,
            clause: `repair_budget:${repairs - 1}`, remaining: route.points.length, position: feetNow })
          if (type === 'stair_exit' && options.digSoil) {
            const climbed = await emergencyAscent(bot, options)
            if (climbed) { spendAscentRoute(bot, options, routes, kind); return { operation: type, ...climbed, recovered: true } }
            options.emit?.({ type: 'survival_exit_ascent_failed', route: type, tread: p,
              remaining: route.points.length, position: feetNow })
          }
          throw new Error('来路已改变，拒绝强行返回')
        }
        // A staircase records every tread one block apart, so simply dropping
        // one leaves a two-block gap no hop can cross; only a tread whose next
        // point stays within one block may be skipped, otherwise the climb
        // would die one step later with the same symptom.
        const dropAndCheck = (target) => {
          const popped = route.points.pop()
          const beyond = target || route.points.at(-1)
          const ok = Boolean(beyond)
            && beyond.y - feetNow.y <= 1
            && Math.abs(beyond.x - feetNow.x) + Math.abs(beyond.z - feetNow.z) <= 4
            && safeCell(bot, beyond, options, false)
          if (!ok) route.points.push(popped)
          return { ok, beyond }
        }
        // Every repair keeps the route surface-first with the deepest last, so
        // a replacement step replaces the tip; never append past it.
        //
        // 1. Detour through a neighbouring cell that is no lower than the dead
        //    tread. Cheapest repair: no cut and no two-block hop, and it must
        //    keep the climb's height. The Bot has to end up standing on it -
        //    rewriting the record alone is what made round 68/69 spin.
        const around = HORIZONTAL.map(d => p.plus(d))
          .filter(q => q.y >= feetNow.y && q.y <= feetNow.y + 1
            && q.y >= p.y
            && !q.equals(p)
            && safeCell(bot, q, options, false))
          .sort((a, b) => a.distanceTo(feetNow) - b.distanceTo(feetNow))[0]
        // A detour may never replace a tread the Bot can still reach directly.
        // Round 77's tread (-71,32,0) was three cells away and *was* reachable
        // by one diagonal hop, but the detour rung ran first, rewrote the tip to
        // the neighbouring cell, and dropped the real tread from the route; the
        // climb then ran out of repairs and reported `tread_unreachable:1` while
        // the tread was still standing there.
        const detourIsSubstitute = around && !diagonalHopLegal(bot, options, feetNow, p)
        if (around && detourIsSubstitute) {
          if (await confirmedLanding(bot, options, around, 4)) {
            route.points[route.points.length - 1] = around
            options.emit?.({ type: 'survival_tread_skipped', route: type, tread: p,
              remaining: route.points.length, around })
            persistRoute(bot, options, route, kind)
            continue
          }
          // The detour is open but unwalkable. Say so and keep going: the cut
          // below is a separate attempt, not a consequence of this one.
          options.emit?.({ type: 'survival_tread_detour_failed', route: type, tread: p,
            around, remaining: route.points.length })
        }
        // 2. No cell at the climb's height: drop the tread when the next
        //    recorded one is still within reach. This shortens the route, so it
        //    always terminates.
        const skipped = dropAndCheck(null)
        if (skipped.ok) {
          options.emit?.({ type: 'survival_tread_skipped', route: type, tread: p,
            remaining: route.points.length, next: skipped.beyond })
          persistRoute(bot, options, route, kind)
          continue
        }
        // 3. A two-block gap is crossable only by cutting a step into it, so
        //    replace the unlandable tread with a freshly verified one. The cut
        //    must not consume the hop attempt: round 69's recut finished and the
        //    exit conceded straight to the ascent even though the newly cut
        //    cell may need one more hop. Try the new cell before moving on.
        const repaired = await cutClimbStep(bot, options, p)
        if (repaired) {
          route.points[route.points.length - 1] = repaired.step
          persistRoute(bot, options, route, kind)
          // The cut is real even when the walk onto it failed, so it replaces
          // the dead tread either way; what it may not do is stand in for a
          // landing. Retry the climb against the new cell - including the
          // diagonal hop - and only continue once the Bot actually stands on it.
          if (!actualStep(bot, repaired.step)
              && repaired.step.y - bot.entity.position.floored().y <= 1) {
            await climbToTread(bot, options, repaired.step)
          }
          const onRecut = actualStep(bot, repaired.step)
          options.emit?.({ type: 'survival_tread_recut', route: type, tread: p,
            remaining: route.points.length, landed_at: repaired.step, reached: onRecut })
          if (onRecut) continue
        }
        if (type === 'stair_exit' && options.digSoil) {
          const climbed = await emergencyAscent(bot, options)
          if (climbed) { spendAscentRoute(bot, options, routes, kind); return { operation: type, ...climbed, recovered: true } }
          options.emit?.({ type: 'survival_exit_ascent_failed', route: type, tread: p,
            remaining: route.points.length, position: feetNow })
        }
        // This is the branch round 61 actually reached: the tread walk, the
        // jump and all three repairs failed. Name the tread and the reason so
        // the next log does not have to guess.
        stepFailed(`tread_unreachable:${p.y - bot.entity.position.floored().y}`, p, { from: feetNow })
        throw new Error('来路已改变，拒绝强行返回')
      }
    }
    route.points.pop()
  }
  // A route that was walked out completely still has to end somewhere a player
  // would call "out". Round 76's persisted route had been re-anchored
  // underground (a single point at y=31 while the real surface was y=71), so
  // the loop above popped that one point and the exit reported success without
  // climbing a block: `stair_exit` "completed" in 2.4 s with the Bot 37 blocks
  // down, and the run kept mining from inside its own shaft.
  //
  // The test is deliberately narrow. A deep route is only refused when the Bot
  // is genuinely enclosed - solid geometry overhead on every column it could
  // have come through - so a shaft that opens into a forest, a snow field or a
  // leaf canopy still counts as out.
  {
    const feet = bot.entity.position.floored()
    const anchorY = route.points[0]?.y ?? route.anchor?.y
    const deep = Number.isFinite(Number(anchorY)) && feet.y <= Number(anchorY) - 8
    if (deep && !skyColumnClear(bot, feet)) {
      options.emit?.({ type: 'survival_exit_underground', route: type,
        remaining: 0, position: feet, anchor: route.points[0] ?? route.anchor ?? null })
      stepFailed('walked_out_underground', null, { position: feet })
      throw new Error('返程走完仍在地下，不能当作已回到地面')
    }
  }
  const landed = bot.entity.position.floored()
  if (climbedTrail && actualStep(bot, landed) && landed.equals(quarryAnchor) && skyColumnClear(bot, landed)) {
    recordQuarryLanding(climbedTrail, landed)
    if (rememberClimbedQuarry(bot, options, climbedTrail, landed)) options.emit?.({
      type: 'survival_quarry_remembered', position: landed, steps: climbedTrail.length - 1 })
  }
  routes.delete(bot)
  forgetRoute(options, type === 'cave_exit' ? 'cave' : 'stair')
  return { operation: type, position: landed, recovered: restored || undefined }
}

// A cell that does not block the sky. Air, non-colliding plants, a single snow
// layer and a leaf canopy all still mean "outdoors"; water and lava do not.
function skyClear(block) {
  if (!block) return false
  const name = String(block.name || '')
  if (/water|lava|bubble_column|powder_snow/.test(name)) return false
  if (/_leaves$/.test(name)) return true
  if (name === 'snow' && Number(block.getProperties?.().layers) === 1) return true
  return block.boundingBox === 'empty'
}

function worldCeiling(bot) {
  const height = Number(bot?.game?.height)
  return Number.isFinite(height) && height > 0 ? height : 320
}

// The whole column must be open to the sky, not just the six cells overhead.
function skyColumnClear(bot, feet) {
  const ceiling = worldCeiling(bot)
  for (let y = feet.y; y < ceiling; y++) {
    if (!skyClear(bot.blockAt(new Vec3(feet.x, y, feet.z)))) return false
  }
  return true
}

// Evidence that the ground the Bot stands on continues around it, i.e. that it
// is standing *on* the terrain rather than at the bottom of a hole it cut. A
// 1x1 shaft is open to the sky at any depth, so the column alone cannot tell
// the two apart (the `escaped_steps: 0` false success).
//
// The ring at the Bot's own level must be nearly clear - a tree trunk or a
// single step is tolerated - and the ring one block lower must be nearly solid.
function terrainFloorEvidence(bot, feet) {
  const ring = []
  for (const direction of HORIZONTAL) ring.push(feet.plus(direction))
  for (const [dx, dz] of [[1, 1], [1, -1], [-1, 1], [-1, -1]]) ring.push(feet.offset(dx, 0, dz))
  let solidAtFeet = 0
  let floorBelow = 0
  for (const cell of ring) {
    if (bot.blockAt(cell)?.boundingBox === 'block') solidAtFeet += 1
    if (bot.blockAt(cell.offset(0, -1, 0))?.boundingBox === 'block') floorBelow += 1
  }
  // Two of eight walls is a tree or a step beside the Bot; three or more means
  // the Bot is inside a cut. Six of eight floor cells means the terrain really
  // continues; a ledge edge with only a couple of supporting cells is not a
  // verified surface.
  return solidAtFeet <= 2 && floorBelow >= Math.ceil(ring.length * 0.75)
}

// True only when the Bot is verifiably outdoors: solid non-hazardous floor, the
// whole column above it open to the sky, and either a caller-supplied surface
// height (`surfaceY`, normally the route anchor) that the Bot has reached, or
// terrain that visibly continues around it.
//
// The old check inspected dy 2..6 only. In a 1x1 shaft that window is always
// air, so a Bot at the bottom of a 37-block well reported `surface_reached`
// with `escaped_steps: 0` - a claim the server could not verify and that the
// run's evidence never supported.
function skySurface(bot, feet, surfaceY) {
  const floor = bot.blockAt(feet.offset(0, -1, 0))
  if (floor?.boundingBox !== 'block') return null
  if (/magma|cactus|campfire|lava|pointed_dripstone/.test(String(floor.name || ''))) return null
  if (!skyColumnClear(bot, feet)) return null
  const trusted = Number(surfaceY)
  if (Number.isFinite(trusted)) return feet.y >= trusted ? { surface: trusted, source: 'anchor' } : null
  return terrainFloorEvidence(bot, feet) ? { surface: feet.y, source: 'terrain' } : null
}

// Verify a short cardinal connection along the surface instead of accepting
// a different open column (which might be a hole, across a ravine, or wet).
function connectedCaveSurface(bot, feet, anchor, options) {
  const dry = p => [-1, 0, 1].every(dy => !terrainLiquid(bot.blockAt(p.offset(0, dy, 0))))
  const proof = new Map()
  const proven = p => {
    const key = p.toString()
    if (!proof.has(key)) proof.set(key, dry(p) && safeCell(bot, p, options, false) && skySurface(bot, p, anchor.y - 1))
    return proof.get(key)
  }
  if (!proven(feet) || !proven(anchor)) return false
  const queue = [[feet, 0]]
  const visited = new Set([feet.toString()])
  for (let i = 0; i < queue.length && i < 64; i++) {
    const [p, steps] = queue[i]
    if (p.equals(anchor)) return true
    if (steps >= 8) continue
    for (const direction of HORIZONTAL) for (const dy of [0, 1, -1]) {
      const q = p.plus(direction).offset(0, dy, 0)
      const key = q.toString()
      if (visited.has(key) || q.y < anchor.y - 1 || q.distanceTo(anchor) > 5) continue
      if (dy !== 0) {
        const headroom = (dy > 0 ? p : q).offset(0, 2, 0)
        const block = bot.blockAt(headroom)
        if (terrainLiquid(block) || options.isForbidden?.(headroom)
            || !terrainCell(block, options.awarenessAt?.(headroom)).clear) continue
      }
      if (!proven(q)) continue
      visited.add(key)
      queue.push([q, steps + 1])
    }
  }
  return false
}

function skyAbove(bot, feet, surfaceY) {
  return Boolean(skySurface(bot, feet, surfaceY))
}

// A `surface_reached` report is evidence, so it must name the proof. Two are
// acceptable: the Bot really climbed at least one block, or it stands on a
// surface the caller can verify. Zero steps alone is never proof.
function surfaceClaim(feet, steps, proof) {
  const climbed = Number.isFinite(steps) && steps > 0
  if (!climbed && !proof) return null
  return {
    stop_reason: 'surface_reached',
    escaped_steps: climbed ? Number(steps) : 0,
    evidence: climbed ? 'climbed' : 'surface'
  }
}

// A completed ascent ends the shaft. The route is spent even though it was
// climbed by digging rather than by walking, and leaving it behind makes the
// next mine_descent refuse with "先退出已有的采石台阶" (round 37).
function spendAscentRoute(bot, options, routes, kind) {
  routes.delete(bot)
  forgetRoute(options, kind)
}

// When every recorded foothold is lost (a reconnect can outlive the persisted
// route), the operator's fallback is an upward staircase. This only reports
// success after the Bot stands in daylight on solid ground; otherwise it
// returns null and the caller keeps reporting the real failure.
// A real climb is its own proof: at least one cut, on solid ground, with the
// whole column above open to the sky. The ascent starts deep in the shaft, so
// an unclimbed position is never reported as the surface. The full column can
// still be blocked by the canopy the Bot was trapped under, which is exactly
// the walled-in pit the recordings dig out of, so the proof here is the climb
// plus a *local* sky window rather than a claim about the world above.
function climbedOut(bot, feet, steps) {
  if (!(steps > 0) || !bot.entity.onGround) return false
  return skyColumnOpenLocally(bot, feet)
}

function skyColumnOpenLocally(bot, feet) {
  for (let dy = 2; dy <= 12; dy++) {
    if (!skyClear(bot.blockAt(feet.offset(0, dy, 0)))) return false
  }
  return true
}

// A 1-wide ascending step whose head room is part of the same cut. Cutting
// only the foothold leaves a step that is open at the feet and solid at the
// head, so `confirmedWalk` can never land in it: round 61's third shaft died
// exactly there, because the dirt beside the well was solid at y=61 *and* y=62
// while the ascent only opened y=61. `emergencyAscent` and `cutClimbStep`
// therefore always open the cell the Bot has to stand up into.//
// Returns the cells to cut, feet cell first, or null when this heading is not
// usable. A heading is refused - rather than half-cut - when its head room is
// liquid, forbidden, or protected.
function climbCut(bot, options, feet, avoid = null, only = null) {
  const direction = (only ? [only] : HORIZONTAL).find(heading => {
    const support = feet.plus(heading)
    const floor = bot.blockAt(support)
    if (floor?.boundingBox !== 'block' || /magma|cactus|campfire|lava|dripstone/.test(floor.name)) return false
    const step = support.offset(0, 1, 0)
    const head = step.offset(0, 1, 0)
    if (step.y - feet.y !== 1) return false
    // A dead tread must never be offered back as "already open, free".
    if (avoid && (step.equals(avoid) || head.equals(avoid))) return false
    for (const cell of [step, head]) {
      if (options.isForbidden(cell) || options.protectedAt(cell)) return false
      if (/water|lava|bubble_column|powder_snow/.test(bot.blockAt(cell)?.name || '')) return false
      if (bot.blockAt(cell)?.getProperties?.().waterlogged === true) return false
    }
    if (!stairClear(bot.blockAt(step)) && !stairCutAllowed(bot, step, options)) return false
    if (!stairClear(bot.blockAt(head)) && !stairCutAllowed(bot, head, options, false)) return false
    return true
  })
  if (!direction) return null
  const support = feet.plus(direction)
  const step = support.offset(0, 1, 0)
  const head = step.offset(0, 1, 0)
  // The head cell is cut through the foothold the Bot is standing in, so it is
  // not always inside a direct sight line from the eye - and it does not need
  // to be: the recheck below still refuses it if the world changed. Only the
  // foothold itself must be visibly reachable.
  const cells = [
    { cell: step, requireSight: true },
    { cell: head, requireSight: false },
  ]
  return {
    step, head, support, heading: direction,
    cuts: cells.filter(({ cell }) => !stairClear(bot.blockAt(cell)))
  }
}

async function emergencyAscent(bot, options) {
  const start = bot.entity.position.floored()
  if (start.y >= 200) return null
  let feet = start
  let steps = 0
  const limits = resolvedLimits(options.limits)
  for (let i = 0; i < limits.EMERGENCY_ASCENT_LIMIT; i++) {
    options.assertActive()
    if (climbedOut(bot, feet, steps)) {
      const claim = surfaceClaim(feet, steps, false)
      if (claim) return { position: bot.entity.position.floored(), ...claim }
    }
    if (!mayMine(bot.health)) return null
    // Never cut into water or lava from below; sealing off is safer.
    const above = feet.offset(0, 1, 0)
    const overhead = feet.offset(0, 2, 0)
    if (options.isForbidden(above) || options.isForbidden(overhead)
        || options.protectedAt(overhead)
        || /water|lava|bubble_column|powder_snow/.test(bot.blockAt(overhead)?.name || '')
        || /water|lava|bubble_column/.test(bot.blockAt(above)?.name || '')) return null
    // A 1-wide ascending step: cut the cell one across and one up *and the
    // head room above it*, then stand on the block that was already supporting
    // it. Requires that support, so the fallback can never create a floating
    // step.
    const cut = climbCut(bot, options, feet)
    if (!cut) return null
    for (const { cell, requireSight } of cut.cuts) {
      // Re-checking is about the world not having changed under the Bot, not
      // about the cell still being solid: the preceding cut of the same step
      // may already have cleared it (a shaft wall can collapse or a previous
      // cut can reach it), and refusing that would abort a legal climb.
      const recheck = () => actualStep(bot, feet)
        && (stairClear(bot.blockAt(cell)) || stairCutAllowed(bot, cell, options, requireSight))
      if (!recheck()) return null
      if (stairClear(bot.blockAt(cell))) continue
      try { await options.digSoil(cell, recheck) } catch (_) { options.assertActive(); return null }
    }
    if (!safeCell(bot, cut.step, options, false)) return null
    steps += 1
    try { await confirmedWalk(bot, options, cut.step, 4) } catch (_) { options.assertActive(); return null }
    feet = cut.step
    options.emit?.({ type: 'survival_emergency_step', position: feet, depth: feet.y - start.y })
  }
  return null
}

// A recorded tread that cannot be landed leaves a two-block gap when simply
// dropped, and two one-block hops back to back cannot be jumped. A miner in
// that position cuts a fresh step instead of abandoning the shaft, so do the
// same - one verified cut at a time - and only report failure when no step can
// be opened at all. The new cell is returned so the caller can splice it into
// the recorded route.
async function cutClimbStep(bot, options, avoid = null) {
  const feet = bot.entity.position.floored()
  const candidates = HORIZONTAL.map(heading => {
    // Same head-room rule as the emergency ascent: a step whose head cell stays
    // solid can be opened at the feet but never occupied, so the walker fails
    // one cell later with an identical symptom.
    const cut = climbCut(bot, options, feet, avoid, heading)
    if (!cut) return null
    // An already open step is free and preferred; otherwise the cheaper cut.
    return { ...cut, cost: cut.cuts.length }
  }).filter(Boolean)
  if (!candidates.length) return null
  const best = candidates.sort((a, b) => a.cost - b.cost
    || a.step.distanceTo(bot.entity.position) - b.step.distanceTo(bot.entity.position))[0]
  for (const { cell, requireSight } of best.cuts) {
    const recheck = () => actualStep(bot, feet)
      && (stairClear(bot.blockAt(cell)) || stairCutAllowed(bot, cell, options, requireSight))
    if (!recheck()) return null
    if (stairClear(bot.blockAt(cell))) continue
    try { await options.digSoil(cell, recheck) } catch (_) { options.assertActive(); return null }
    options.assertActive()
  }
  if (!safeCell(bot, best.step, options, false)) return null
  // The cut is real whether or not the walk onto it lands, so a failed walk must
  // not erase it: the caller retries the climb (including a diagonal hop) on the
  // freshly cut cell. Returning `landed: false` is what keeps "cut" and "step
  // onto the cut" as independent attempts.
  let landed = false
  try { await confirmedWalk(bot, options, best.step, 4); landed = actualStep(bot, best.step) } catch (_) {
    options.assertActive()
    landed = actualStep(bot, best.step)
  }
  return { step: best.step, landed, cuts: best.cuts.map(({ cell }) => cell) }
}

// A single hop toward one specific cell: hold jump plus forward and report where
// the Bot actually landed.
async function hopToward(bot, options, aim) {
  const before = bot.entity.position.floored()
  try { await bot.lookAt?.(aim.offset(.5, 0, .5), true) } catch (_) { /* not fatal */ }
  options.assertActive()
  bot.setControlState?.('jump', true)
  bot.setControlState?.('forward', true)
  for (let i = 0; i < 12; i++) {
    if (actualStep(bot, aim)) break
    await options.delay(80)
  }
  bot.setControlState?.('jump', false)
  bot.setControlState?.('forward', false)
  options.assertActive()
  // Let the landing settle before reading it; a hop still in the air is not a
  // landing, and reading early reports the take-off cell.
  for (let i = 0; i < 8 && !bot.entity.onGround; i++) await options.delay(50)
  const after = bot.entity.position.floored()
  return { landed: actualStep(bot, aim), from: before, to: after }
}

// A true diagonal tread: one block up and one block across on BOTH axes, with
// no standable axis landing. Vanilla lets a player jump straight at it while
// holding forward, so this is a legal move - it simply cannot be decomposed
// into "one axis first" the way a single-axis diagonal can.
//
// The gap can be wider than one cell per axis: round 74's tread (-1,58,43) was
// three cells from the Bot at (1,57,44) on the diagonal, one block up, and the
// old `dx === 1 && dz === 1` test refused it without a single hop - the exit
// then failed at 288 s with `tread_unreachable:1` right after a good descent.
// A sprint jump covers three cells horizontally, so allow up to three in total
// while still requiring the diagonal to be genuine (both axes non-zero).
// Step one cell closer to a tread that is still out of hop range.
//
// Round 77: the Bot stood on (-70,31,-2) and the recorded tread was
// (-71,32,0) - two cells across and one up. No hop covers that, and the old
// climb fell straight through to `tread_unreachable:1` even though the
// intermediate column (-71,31,-2) was ordinary walkable shaft floor. Walking is
// the honest move here: it is one block, it is verified by `actualStep`, and it
// leaves the Bot one hop away instead of declaring the shaft lost.
async function walkOneCellCloser(bot, options, target) {
  const from = bot.entity.position.floored()
  const distance = Math.abs(target.x - from.x) + Math.abs(target.z - from.z)
  if (distance < 2 || target.y - from.y > 1) return false
  const candidates = HORIZONTAL.map(d => from.plus(d))
    .filter(q => q.y === from.y && safeCell(bot, q, options, false)
      && Math.abs(q.x - target.x) + Math.abs(q.z - target.z) < distance)
    .sort((a, b) => a.distanceTo(target) - b.distanceTo(target))
  for (const step of candidates) {
    try {
      await confirmedWalk(bot, options, step, 5)
    } catch (_) {
      options.assertActive()
      continue
    }
    if (actualStep(bot, step)) return true
  }
  return false
}

function diagonalHopLegal(bot, options, feet, target) {  const dx = Math.abs(target.x - feet.x)
  const dz = Math.abs(target.z - feet.z)
  const climb = target.y - feet.y
  return climb === 1 && dx >= 1 && dz >= 1 && dx + dz <= 3
    && safeCell(bot, target, options, false)
}

// Step off a one-block ledge onto a recorded tread directly below it.
//
// Round 99's climb put the Bot one cell above and across its own tread: the
// recorded tread was (-1,65,80), the jump landed on the dirt at (-1,65,81)
// whose feet floor to (-2,66,81), and from then on every move was judged
// against a tread *below* the Bot. `climbToTread` refused it (`climb:-1`), the
// level branch could not cross the two-cell diagonal, and the exit reported
// `tread_unreachable:1` while the tread was open air with solid floor under it.
//
// A player simply walks off the edge. Do the same, but only onto a cell whose
// floor and head room are proven, and judge it by where the Bot actually
// stands.
async function stepDownToTread(bot, options, target) {
  const feet = bot.entity.position.floored()
  if (target.y !== feet.y - 1) return false
  if (!safeCell(bot, target, options, false)) return false
  // The two cells must be horizontally adjacent, or this is a fall rather than
  // a step.
  if (Math.abs(target.x - feet.x) + Math.abs(target.z - feet.z) !== 1) return false
  try {
    await bot.lookAt?.(target.offset(.5, 0, .5), true)
  } catch (_) { /* look direction is advisory */ }
  options.assertActive()
  bot.setControlState?.('forward', true)
  for (let i = 0; i < 12; i++) {
    if (actualStep(bot, target)) break
    await options.delay(80)
  }
  bot.setControlState?.('forward', false)
  options.assertActive()
  for (let i = 0; i < 8 && !bot.entity.onGround; i++) await options.delay(50)
  return actualStep(bot, target)
}

// Climb to a tread at most one block up, one axis at a time.
//
// Round 68/69 held a single hop aimed at the DIAGONAL CORNER of the tread
// ((-131.5, 62, -0.5) for a tread at (-131, 62, 0)). A Minecraft hop has no
// diagonal velocity: the Bot leaves with momentum on the axis it faces, so a
// corner aim lands on whichever cell that axis reaches and never on the corner
// itself. The single attempt then read as a flat failure and the exit fell
// through to the ascent.
//
// There are two shapes to handle, and they need different moves:
//  * A single-axis diagonal (one across, one up). Step onto the axis cell that
//    is one across and one up, then walk the remaining axis.
//  * A true diagonal (one across on both axes, no standable axis landing). Aim
//    at the diagonal cell itself, jump with forward held, and confirm with the
//    actual standing cell. Round 68's tread (-131,62,0) from (-130,61,1) is
//    exactly this shape.
async function climbToTread(bot, options, target) {
  if (actualStep(bot, target)) return true
  for (let attempt = 0; attempt < 4; attempt++) {
    const feet = bot.entity.position.floored()
    const climb = target.y - feet.y
    if (climb > 1) {
      // Two recorded treads 8..60 s of walking apart do not normally leave a
      // two-block rise, but a descent that stepped sideways while cutting does
      // exactly that: round 96's route tip was (358,23,428) while the next
      // recorded tread was (359,25,426), two up and three across, and the exit
      // reported `tread_above_reach:2` without trying a single move.
      //
      // A one-up neighbouring cell is a legal intermediate step, and from
      // there the recorded tread is level. Try that ladder before declaring
      // the tread out of reach; only a genuine two-block wall has no rung.
      const rung = HORIZONTAL.map(d => feet.plus(d).offset(0, 1, 0))
        .filter(q => safeCell(bot, q, options, false)
          && Math.abs(q.y - target.y) < climb
          && Math.abs(q.x - target.x) + Math.abs(q.z - target.z)
            <= Math.abs(feet.x - target.x) + Math.abs(feet.z - target.z))
        .sort((a, b) => a.distanceTo(target) - b.distanceTo(target))[0]
      if (rung && await confirmedLanding(bot, options, rung, 4)) {
        options.emit?.({ type: 'survival_tread_ladder', tread: target,
          from: feet, via: rung })
        continue
      }
      // No existing cell is a legal rung, so cut one. A two-block rise is
      // crossable by cutting a step into the wall at the intermediate height -
      // exactly what `cutClimbStep` builds - and the recorded tread is then a
      // single hop away. Round 96's route held (359,25,426) followed by
      // (358,23,428) with no point between them, so this is the only way the
      // recorded climb can continue without discarding 44 treads.
      const cutRung = await cutClimbStep(bot, options, null)
      if (cutRung && actualStep(bot, cutRung.step)) {
        options.emit?.({ type: 'survival_tread_ladder', tread: target,
          from: feet, via: cutRung.step, cut: true })
        continue
      }
      // A recut can hand back a step that is no longer a single climb from
      // where the Bot stands. Say so instead of returning silently: rounds 74
      // and 75 both ended at `tread_unreachable:1` with no hop attempt in the
      // log at all, so the log could not tell "never tried" from "tried and
      // failed".
      options.emit?.({ type: 'survival_tread_hop_skipped', tread: target, from: feet,
        reason: `climb:${climb}`, ladder: Boolean(rung), cut_ladder: Boolean(cutRung) })
      return false
    }
    if (climb < 0) {
      // The Bot is standing *above* the recorded tread. A hop that overshoots
      // onto a block beside the target does exactly this: round 99's tread was
      // (-1,65,80), the Bot stood at (-1.3,64,80.5), and the jump landed on the
      // dirt at (-1,65,81) - feet floored to (-2,66,81), one cell across and one
      // block up. From there every later move was judged against a tread that
      // was below it, the level branch could not cross the two-cell diagonal,
      // and the exit declared `tread_unreachable:1` while the tread was open.
      //
      // Walking off the ledge is legal and lands exactly on the tread, so try
      // that before treating the route as lost.
      if (climb === -1 && await stepDownToTread(bot, options, target)) {
        options.emit?.({ type: 'survival_tread_step_down', tread: target, from: feet })
        return true
      }
      options.emit?.({ type: 'survival_tread_hop_skipped', tread: target, from: feet,
        reason: `climb:${climb}` })
      return false
    }
    const before = feet
    if (climb === 1) {
      // Prefer the axis cells that are one across and one up from where the Bot
      // stands: the hop can actually land on those, and from any of them the
      // tread is level, so the next step is a walk. Never aim at the corner
      // unless the corner is the only legal cell.
      const landings = HORIZONTAL.map(d => feet.plus(d).offset(0, 1, 0))
        .filter(q => safeCell(bot, q, options, false)
          && Math.abs(q.x - target.x) + Math.abs(q.z - target.z) <= 1)
        .sort((a, b) => a.distanceTo(target) - b.distanceTo(target))
      // An axis landing that `safeCell` accepts can still be a hop that never
      // lands: `safeCell` reads the block grid, while a hop is a physics move.
      // Round 70's tread (-131,62,0) had exactly this shape - the axis cell was
      // open, the hop onto it came back with no landing, and the old code fell
      // straight through to the repairs without ever trying the diagonal cell
      // that *was* reachable. Ask the hop for its result and, when it did not
      // land and the true diagonal is legal, spend the attempt there instead.
      let hopped = null
      if (landings.length) hopped = await hopToward(bot, options, landings[0])
      const axisLanded = Boolean(hopped?.landed)
        || landings.some(q => actualStep(bot, q))
      if (!axisLanded && diagonalHopLegal(bot, options, bot.entity.position.floored(), target)) {
        // No standable axis landing in practice, so the diagonal cell itself is
        // the only move left. Aim there, hop, and judge the result by where the
        // Bot actually stands.
        const diagonal = await hopToward(bot, options, target)
        options.emit?.({ type: 'survival_tread_diagonal_hop', tread: target,
          from: diagonal.from, to: diagonal.to, landed: diagonal.landed,
          after_dead_axis: landings.length > 0 })
      } else if (!landings.length) {
        // No axis cell at all, and the true diagonal is not legal either.
        // Returning silently here is what made rounds 74 and 75 look like the
        // hop was never attempted: the log ended at `tread_unreachable:1` with
        // a single line for the tread and no hop for it. Name the reason so the
        // next round can tell "no legal aim" from "aimed and did not land".
        const diagonal = diagonalHopLegal(bot, options, feet, target)
        // Round 77's tread (-71,32,0) was two cells away from the Bot at
        // (-70,31,-2): a one-block hop cannot cross that, so the climb has to
        // walk one cell across first (still one block up), and only then hop.
        // A real miner does exactly this; before, the tread was reported as
        // unreachable even though every intermediate cell was walkable.
        const stepped = await walkOneCellCloser(bot, options, target)
        if (stepped) {
          options.emit?.({ type: 'survival_tread_approach', tread: target,
            from: feet, to: bot.entity.position.floored() })
          continue
        }
        options.emit?.({ type: 'survival_tread_hop_skipped', tread: target, from: feet,
          reason: `no_landing:diagonal_legal:${diagonal}`,
          axis_open: HORIZONTAL.map(d => feet.plus(d).offset(0, 1, 0))
            .filter(q => safeCell(bot, q, options, false)).length })
        return false
      }
    } else {
      // Level with the tread: a jump would overshoot. Walk one axis at a time.
      const step = HORIZONTAL.map(d => target.plus(d))
        .filter(q => q.y === feet.y && Math.abs(q.x - feet.x) + Math.abs(q.z - feet.z) === 1
          && safeCell(bot, q, options, false))
        .sort((a, b) => a.distanceTo(feet) - b.distanceTo(feet))[0]
      if (!step) return false
      try { await confirmedWalk(bot, options, step, 4) } catch (_) { options.assertActive() }
    }
    if (actualStep(bot, target)) return true
    const now = bot.entity.position.floored()
    // No progress at all means this tread is genuinely stuck; another repair
    // (sidestep, re-cut, ascent) has to run instead.
    if (now.equals(before)) {
      options.emit?.({ type: 'survival_tread_hop_skipped', tread: target, from: before,
        reason: 'no_progress' })
      return false
    }
    options.emit?.({ type: 'survival_tread_hop_progress', tread: target, from: before, to: now })
  }
  return actualStep(bot, target)
}

// A tread the Bot already cut can still be unwalkable: the navigator timed out
// on the hop, a block shifted under it, or the Bot was pushed off the edge by
// water it did not see. `returnAlong` answers that with a four-stage repair
// (sidestep at the same height, safe skip, re-cut, dig up), but the descent
// only ever *built* treads: the first hop that failed ended the whole shaft
// (round 63: 8 mine_descent dispatches, y=32 twice and y=22 twice, all
// `walk_failed`, both rebuilts never reaching the iron band).
//
// This is the same repair, shared by both directions, so a descent authors its
// route with the exit's own recovery rules. It is deliberately *bounded*:
// `attempts` counts consecutive failures that this function could not fix, and
// the caller ends the shaft only after the budget is spent. A repair that lands
// the Bot returns immediately and resets the count.
const TREAD_REPAIR_ATTEMPTS = 3

async function confirmedLanding(bot, options, point, seconds) {
  try {
    await confirmedWalk(bot, options, point, seconds)
    return true
  } catch (error) {
    options.assertActive()
    return false
  }
}

// Repair a single unwalkable next tread. Returns `{ landed }` when the Bot now
// stands somewhere usable (the caller continues from there), `{ step }` when a
// fresh verified tread replaced the old one, or `null` when nothing worked.
async function repairTread(bot, options, target, route, kind = 'stair') {
  const feet = bot.entity.position.floored()
  // 1. Same-height sidestep. Cheapest repair: no cut, no two-block hop. It must
  //    be reachable without a jump, or it just moves the same failure along
  //    (round 61 looped here until the exit ran out of repairs).
  const around = HORIZONTAL.map(d => target.plus(d))
    .filter(q => Math.abs(q.y - feet.y) <= 1 && q.y <= feet.y + 1
      && safeCell(bot, q, options, false)
      && (!route?.points?.some(p => protectsTreadPoint(p, q))))
    .sort((a, b) => a.distanceTo(feet) - b.distanceTo(feet))[0]
  if (around && await confirmedLanding(bot, options, around, 4)) {
    options.emit?.({ type: 'survival_tread_sidestep', route: kind, tread: target, landed_at: around })
    return { step: around, repair: 'sidestep' }
  }
  // 2. Re-cut the tread where it actually is. A descent's next tread is only
  //    one block down, so cutting a fresh one at the same relative position is
  //    usually a single dig and does not depend on the failed hop working.
  const recut = await cutClimbStep(bot, options, target)
  if (recut && await confirmedLanding(bot, options, recut.step, 4)) {
    options.emit?.({ type: 'survival_tread_recut', route: kind, tread: target, landed_at: recut.step })
    return { step: recut.step, repair: 'recut' }
  }
  // 3. Step onto the cell the Bot is already standing over, then try again.
  //    A tread directly beneath the feet needs a jump, not a walk.
  if (target.y - feet.y === 1 && target.x === feet.x && target.z === feet.z) {
    bot.setControlState?.('jump', true)
    for (let i = 0; i < 12 && !actualStep(bot, target); i++) await options.delay(80)
    bot.setControlState?.('jump', false)
    options.assertActive()
    if (actualStep(bot, target)) return { step: target, repair: 'jump' }
  }
  // 4. Last resort for a descent: the tread is one block *below* the Bot, so a
  //    failed hop there means the cut opened nothing walkable. Re-place the
  //    tread from the material the shaft already produced, then hop again.
  if (options.placeSoil && target.y <= feet.y && await options.placeSoil(target)) {
    if (await confirmedLanding(bot, options, target, 4)) {
      options.emit?.({ type: 'survival_tread_replaced', route: kind, tread: target })
      return { step: target, repair: 'replaced' }
    }
  }
  options.emit?.({ type: 'survival_tread_repair_failed', route: kind, tread: target, position: feet })
  return null
}

// A descent's next tread is one block *below* the Bot, so the exit's re-cut
// cannot help: `cutClimbStep` only climbs. The descent repair is the same idea
// in the other direction - keep the target, fix the footing, and when that
// column is genuinely dead, cut a fresh tread one heading over at the same
// depth instead of ending the shaft. That last step is what round 63 was
// missing: it retried the identical cell three times and reported
// `walk_failed` at y=32 and y=22, losing both shafts before the iron band.
async function repairDescentTread(bot, options, feet, headings, route, failed) {
  const target = failed.step
  // 1. The cut opened the cell but the floor under it went with it (a collapse
  //    or a two-deep cut). Put support back and walk the same tread.
  const under = bot.blockAt(target.offset(0, -1, 0))
  if (options.placeSoil && under?.boundingBox !== 'block'
      && await options.placeSoil(target.offset(0, -1, 0))) {
    if (await confirmedLanding(bot, options, target, 4)) {
      options.emit?.({ type: 'survival_tread_replaced', route: 'mine', tread: target })
      return { step: target, heading: failed.heading, repair: 'support' }
    }
  }
  // 2. Cut the next tread under another heading at the same depth. The heading
  //    that just failed is excluded, so this cannot re-open the dead cell.
  const others = headings.filter(heading => !heading.equals(failed.heading))
  if (others.length) {
    const cut = await excavateStep(bot, options, feet, others, route)
    if (cut?.iron) return cut
    if (cut?.step && !cut.refused && await confirmedLanding(bot, options, cut.step, 4)) {
      options.emit?.({ type: 'survival_tread_recut', route: 'mine',
        tread: target, landed_at: cut.step, heading: cut.heading })
      return { step: cut.step, heading: cut.heading, repair: 'recolumn' }
    }
  }
  return null
}

// A route point that must stay walkable. Same rule as `protectsTread`, but on a
// plain Vec3 so the repair helper does not need the whole route object shape.
function protectsTreadPoint(point, candidate) {
  return Boolean(point) && (candidate.equals(point) || candidate.equals(point.offset(0, -1, 0)))
}

const PROBE_SOIL = new Set(['grass_block', 'dirt'])
const STAIR_GROUND = /^(grass_block|dirt|coarse_dirt|rooted_dirt|stone|cobblestone|andesite|diorite|granite|tuff|deepslate|cobbled_deepslate|sandstone|red_sandstone|terracotta|calcite|sand|red_sand|gravel|snow_block)$/
const STAIR_CUT = /^(snow|short_grass|tall_grass|fern|large_fern|dead_bush)$/
const isStoneSource = block => ['stone', 'cobblestone'].includes(block?.name)
const stairClear = block => AIR.has(block?.name)
const SHAFT_LAPIS = /^(deepslate_)?lapis_ore$/
const HORIZONTAL = DIRECTIONS.filter(p => p.y === 0)
// Only the unglazed colours used by vanilla badlands strata. A coloured
// building block is not made cuttable merely by having a terracotta suffix.
const BANDED_CLAY = /^(?:orange|yellow|red|brown|white|light_gray)_terracotta$/
const BADLANDS = /^(?:minecraft:)?(?:badlands|wooded_badlands|eroded_badlands)$/
function clayStratum(bot, block) {
  if (block?.boundingBox !== 'block' || !BANDED_CLAY.test(block.name) || !BADLANDS.test(block.biome?.name || '')) return false
  const p = block.position
  if (!p) return false
  const earthen = b => b?.boundingBox === 'block' && (b.name === 'terracotta' || BANDED_CLAY.test(b.name))
  const base = bot.blockAt(p.offset(0, -1, 0))
  if (!earthen(base) && !(base?.boundingBox === 'block' && /^(?:stone|sandstone|red_sandstone|andesite|granite|diorite)$/.test(base.name))) return false
  // A band has width and depth: a free-standing decorative wall, a single
  // tile, or a floor over an empty room does not qualify. Missing data fails closed.
  const acrossX = earthen(bot.blockAt(p.offset(1, 0, 0))) || earthen(bot.blockAt(p.offset(-1, 0, 0)))
  const acrossZ = earthen(bot.blockAt(p.offset(0, 0, 1))) || earthen(bot.blockAt(p.offset(0, 0, -1)))
  return acrossX && acrossZ
}
const stairTread = (bot, block) => block?.boundingBox === 'block' && (STAIR_GROUND.test(block.name) || SHAFT_LAPIS.test(block.name) || clayStratum(bot, block))
const stairCutMaterial = (bot, block, mine = false) => STAIR_GROUND.test(block.name) || STAIR_CUT.test(block.name)
  || (mine && (SHAFT_LAPIS.test(block.name) || clayStratum(bot, block)))
// A shaft needs real ground under the Bot, not merely a collision-solid cell.
// Round 94 stood on a spruce canopy at (217,78,-184): the save has leaves at
// y=77/78, air at 76 and grass at 75 under it. Leaves collide, so
// `onGround` was true and the cell looked like a foothold - but the first
// tread's floor (two cells down, outside the canopy) was `air`, which is
// exactly the four `floor:air` refusals in the log. The shaft never cut
// anything either, so the return route was empty.
//
// Coal and iron can support the first landing without becoming shaft cuts.
const SHAFT_GROUND = /^(grass_block|dirt|coarse_dirt|rooted_dirt|podzol|mycelium|mud|clay|stone|cobblestone|andesite|diorite|granite|tuff|deepslate|cobbled_deepslate|sandstone|red_sandstone|terracotta|calcite|sand|red_sand|gravel|snow_block|netherrack|basalt|blackstone|(?:deepslate_)?(?:coal|iron|lapis)_ore)$/

// Why a descent may not start at this cell. Non-destructive: it reads three
// cells and returns a clause, so the caller can report a real reason instead
// of cutting into a canopy and calling the result `no_safe_cut`.
function descentStart(bot, options = {}) {
  if (!bot?.entity?.position) return { ok: false, reason: 'position:unknown' }
  const feet = bot.entity.position.floored()
  const below = feet.offset(0, -1, 0)
  const floor = bot.blockAt(below)
  const name = String(floor?.name || '')
  const bearing = terrainCell(floor, options.awarenessAt?.(below))
  if (!bearing.support || !bearing.fullHeight || bearing.hazard || !(SHAFT_GROUND.test(name) || clayStratum(bot, floor))
      || options.isForbidden?.(below) || options.protectedAt?.(below)) {
    // Leaves, logs, snow layers, scaffolding and liquids all land here. Saying
    // *which* block is the difference between "the site is bad" and "the Bot is
    // standing on a tree".
    return { ok: false, reason: `floor:${name || 'none'}`, position: feet }
  }
  // The two cells the Bot itself occupies must be open. The cell above them is
  // what the first cut removes (`head.offset(0,1,0)` in `excavateStep`), so a
  // normal 2-high pocket is a legal start: the shaft opens its own headroom.
  for (const dy of [0, 1]) {
    const cell = feet.offset(0, dy, 0)
    const block = bot.blockAt(cell)
    const space = terrainCell(block, options.awarenessAt?.(cell))
    if (!(space.clear || (dy === 0 && space.thin)) || space.climbable || terrainLiquid(block)
        || options.isForbidden?.(cell)) {
      return { ok: false, reason: `headroom:${block?.name || 'none'}`, position: feet }
    }
  }
  return { ok: true, position: feet }
}

const stairSites = new WeakMap()
const stairRoutes = new WeakMap()
const caveRoutes = new WeakMap()

// --- cave recall: "a suspicious roof was seen in this direction" ------------
//
// The offline audit (docs/cave-recall.md) found that only 3 of 11 real cave
// mouths beside the recorded search positions ever entered the field of view.
// The other 8 were never *noticed*, not rejected: the Bot scanned from one cell,
// the mouth was behind a brow or beyond the 16-block lattice, and the survey
// walked on in an unrelated direction.
//
// A covered cell that is visible but whose inside is hidden is the cheap signal
// that something is there. Remembering the bearing lets the next survey walk
// toward it and look again from a closer cell instead of re-scanning the same
// spot. The budget is bounded (explore only detours once per survey, at most
// CAVE_RECALL_LOOKS times per Bot) and it never relaxes `safeCell`: the detour
// target is an ordinary surveyed candidate that passed the same checks, and the
// mouth still has to pass `caveMouths` to be reported.
const caveRecalls = new WeakMap()
const CAVE_RECALL_MAX_LOOKS = 2
const CAVE_RECALL_STEP = 8

function caveRecall(bot) {
  let state = caveRecalls.get(bot)
  if (!state) {
    state = { looks: 0 }
    caveRecalls.set(bot, state)
  }
  return state
}

// Bearings (one per compass octant) whose roof was seen but whose mouth was not.
function noteSuspiciousRoof(bot, options, from, mouths = []) {
  if (!bot.entity.onGround) return
  const state = caveRecall(bot)
  if (state.looks >= CAVE_RECALL_MAX_LOOKS) return
  // `caveMouths` is the only accepted definition of a mouth, and the caller has
  // just run it. A roof it already accepts needs no recall, so remember only
  // the octants whose visible roof was rejected for a reason a closer look could
  // fix. Re-running the scan here would double the cost of every survey.
  const accepted = mouths.map(mouth => mouth.p)
  const roofed = []
  for (let i = 0; i < 8; i++) {
    const angle = i * Math.PI / 4
    const dx = Math.round(Math.cos(angle))
    const dz = Math.round(Math.sin(angle))
    let seen = null
    for (const r of [2, 3, 4, 6, 8, 10, 12]) {
      seen = [0, 1, -1].map(y => from.offset(dx * r, y, dz * r)).find(p =>
        safeCell(bot, p, options, false) && visibleCaveRoof(bot, p)
        && accepted.every(point => point.distanceTo(p) > 4))
      if (seen) break
    }
    if (seen) roofed.push({ bearing: [dx, dz], at: seen, key: `${dx},${dz}` })
  }
  if (!roofed.length) return
  const known = new Map((state.bearings || []).map(item => [item.key, item]))
  for (const item of roofed) known.set(item.key, { ...item, from, at: item.at })
  state.bearings = [...known.values()].slice(-8)
}

// The one detour this survey is allowed: walk CAVE_RECALL_STEP blocks along the
// oldest unlooked bearing and let the normal survey observe from there.
function caveRecallTarget(bot, options, visitedKeys, avoidGoal = () => false) {
  const state = caveRecall(bot)
  if (state.looks >= CAVE_RECALL_MAX_LOOKS) return null
  const start = bot.entity.position.floored()
  const bearings = (state.bearings || [])
    .filter(item => !item.looked)
    .sort((a, b) => a.at.distanceTo(start) - b.at.distanceTo(start))
  for (const item of bearings) {
    const [dx, dz] = item.bearing
    // Walk toward the bearing, never past the remembered roof: the point is to
    // look at the same place from a nearer cell.
    const aim = item.at.distanceTo(start) > CAVE_RECALL_STEP
      ? start.offset(dx * CAVE_RECALL_STEP, 0, dz * CAVE_RECALL_STEP)
      : item.at
    const candidates = [aim, aim.offset(dx, 0, dz), aim.offset(0, -1, 0), aim.offset(0, 1, 0)]
    for (const p of candidates) {
      if (!safeCell(bot, p, options) || avoidGoal(p)) continue
      if (visitedKeys.has(`${options.dimension()}:${p.x >> 2},${p.y >> 2},${p.z >> 2}`)) continue
      item.looked = true
      state.looks += 1
      options.emit?.({ type: 'survival_cave_recall', position: start, target: p,
        bearing: [dx, dz], looks: state.looks, max_looks: CAVE_RECALL_MAX_LOOKS })
      return p
    }
  }
  return null
}
// Observation results survive the single explore call so the action receipt can
// tell the scheduler what the walk actually saw.
const spottedCaves = new WeakMap()
// The ore face a survey stopped on. Without this the receipt carried only the
// new position, so the planner could not tell "the walk stopped because a bare
// iron face was in reach" from "the walk just ended here" - and the next plan
// either surveyed again or entered a cave, walking away from the ore it had
// just seen. Confirmed server-side by the plugin before any dig.
const spottedMinerals = new WeakMap()

function staircaseOccupant(entity) {
  // Loot and XP spawned by the preceding cut do not occupy a walking cell.
  // Leave the guard in place for players, mobs and unknown entities.
  const name = String(entity.name || '').replace(/^minecraft:/, '')
  return !['item', 'experience_orb'].includes(name)
    && !['item', 'experience_orb'].includes(entity.type)
    && entity.objectType !== 'Item'
}

function stairCutAllowed(bot, p, options, requireSight = true, mine = false) {
  const block = bot.blockAt(p)
  const checks = [...HORIZONTAL.map(side => p.plus(side)), p.offset(0, 1, 0), p.offset(0, -1, 0)]
  return !!block && stairCutMaterial(bot, block, mine) && options.canBreak(block) && !options.protectedAt(p)
    && !options.isForbidden(p) && !isSupportingBot(bot.entity.position, p)
    && !Object.values(bot.entities || {}).some(e => e !== bot.entity && e.position && staircaseOccupant(e)
      && overlapsFootprint(e.position, p) && Math.abs(e.position.y - p.y) < 2)
    && checks.every(q => {
      const neighbor = bot.blockAt(q)
      if (!neighbor || options.isForbidden(q) || terrainLiquid(neighbor)) return false
      // Only the block directly overhead would lose its support. A sand or
      // gravel block alongside a cut does not fall when the cut is opened.
      return q.y !== p.y + 1 || !/sand|gravel|concrete_powder/.test(neighbor.name)
    }) && (!requireSight || clearSight(bot, p.offset(.5, .5, .5)))
}

function stairHeadings(bot, start, options) {
  return HORIZONTAL.filter(direction => {
    const front = start.plus(direction)
    const step = front.offset(0, -1, 0)
    const first = [front.offset(0, 1, 0), front, step].find(p => !stairClear(bot.blockAt(p)))
    return first && stairCutAllowed(bot, first, options) && stairTread(bot, bot.blockAt(step.offset(0, -1, 0)))
  })
}

// A probe candidate is a cell the planner offered but the Bot never walked.
// Recording one as a route point fabricates travel (round 51) and the exit
// later refuses a shelf the Bot is not standing on.
function untravelledCell(options, p) {
  const set = options?.untravelled
  if (!set) return false
  if (typeof set.has === 'function') return set.has(p.toString())
  return Array.isArray(set) && set.includes(p.toString())
}

function protectsTread(route, p) {
  return route.points.some(q => p.equals(q) || p.equals(q.offset(0, -1, 0)))
}

// A recorded tread is only a foothold while the block under it is still there.
// Rounds 58 and 61 both died the same way: the Bot mined the cobblestone that
// happened to be the support of its own deepest recorded tread, so stair_exit
// found `floorHeld === false`, had no sidestep, and reported "来路已改变" while
// standing inside a shaft it had just cut. The mining action itself must refuse
// that cell - the return route is the only way out and cannot be traded for one
// more cobblestone.
function treadSupportCell(bot, point) {
  if (!point) return false
  for (const routes of [stairRoutes, caveRoutes]) {
    const route = routes.get(bot)
    if (!route?.points?.length) continue
    if (route.points.some(q => q.offset(0, -1, 0).equals(point))) return true
  }
  return false
}

function navigationCanBreak(bot, block, canBreak) {
  const point = block?.position
  return Boolean(point && bot?.entity?.position) && !isSupportingBot(bot.entity.position, point)
    && !treadSupportCell(bot, point) && canBreak(block)
}

function exposedStairStone(bot, options, feet, route) {
  for (const direction of HORIZONTAL) for (const dy of [1, 0, 2, -1]) {
    const p = feet.plus(direction).offset(0, dy, 0)
    if (isStoneSource(bot.blockAt(p)) && !protectsTread(route, p) && stairCutAllowed(bot, p, options)) return p
  }
  return null
}

// A cut is only re-validated against the tread the descent *thinks* it is on.
// Between the walk and the dig the server can report the Bot mid-tick, and a
// one-cell slide is a positioning fact, not a verdict about the site. Round 89
// turned exactly that into `no_safe_cut` at y=-13 and abandoned a 40-block shaft
// in the deepslate band where the iron is. The window is bounded so a Bot that
// really cannot stand on its tread still ends the descent.
async function anchoredOnTread(bot, options, feet, tries = 8) {
  for (let i = 0; i < tries; i++) {
    if (actualStep(bot, feet)) return true
    await options.delay?.(50)
    options.assertActive()
  }
  return actualStep(bot, feet)
}

// "Still in the column this cut was planned from". A physics tick can report
// the Bot a fraction of a block into the next cell, or one step up/down the
// tread it is cutting; refusing the cut for that costs the whole shaft. A Bot
// that genuinely left the column is still caught, and `stairCutAllowed` - which
// refuses any cell under the Bot - is what keeps the cut itself safe.
function sameColumn(bot, feet) {
  if (actualStep(bot, feet)) return true
  const at = bot.entity.position.floored()
  if (at.x !== feet.x || at.z !== feet.z || Math.abs(at.y - feet.y) > 1) return false
  // Round 89's `off_tread:deepslate` was reported with the Bot demonstrably in
  // the right column (the trace holds (-16.5,-12,48.51) for twenty seconds),
  // so the false answer came from `onGround` being read mid-tick. A Bot that is
  // in the right column and drifting downwards is on its tread; only a Bot that
  // is airborne *and* not falling from that tread is somewhere else.
  const velocity = bot.entity?.velocity
  const falling = velocity && Number.isFinite(velocity.y) && velocity.y <= 0.5
  return Boolean(falling || bot.entity?.onGround)
}

async function excavateStep(bot, options, feet, headings, route, stopAtStone = false) {
  // Why a cut was refused is otherwise invisible, and every descent simply
  // reported "no_safe_cut", so the shaft could never be diagnosed from a log.
  const refused = []
  if (!await anchoredOnTread(bot, options, feet)) {
    // The Bot is not on the tread this step was planned from. The shaft it cut
    // is still there and still walkable, so the caller adopts the cell the Bot
    // actually occupies instead of declaring the site dead (round 89 reported
    // `off_tread:deepslate` at y=-13, one cell above its own tread, and threw a
    // 40-block shaft away).
    const at = bot.entity.position.floored()
    return at.equals(feet) ? { refused: ['off_tread:unsettled'] } : { reanchor: at }
  }
  // Use an existing one-block descent before extending a tunnel. The same
  // support, sight, and protected-tread checks still gate the chosen column.
  if (route.mine && headings.length > 1) {
    const open = headings.find(heading => {
      const step = feet.plus(heading).offset(0, -1, 0)
      const floor = step.offset(0, -1, 0)
      const cuts = [step.offset(0, 2, 0), step.offset(0, 1, 0), step]
      return !options.isForbidden(floor) && !options.protectedAt(floor)
        && stairTread(bot, bot.blockAt(floor)) && safeCell(bot, step, options)
        && cuts.every(q => !options.isForbidden(q) && !protectsTread(route, q) && stairClear(bot.blockAt(q)))
    })
    if (open) headings = [open, ...headings.filter(heading => !heading.equals(open))]
  }
  for (const heading of headings) {
    const head = feet.plus(heading)
    const step = head.offset(0, -1, 0)
    const floor = step.offset(0, -1, 0)
    const cuts = [head.offset(0, 1, 0), head, step]
    if ([...cuts, floor].some(options.isForbidden)) { refused.push('forbidden'); continue }
    if (cuts.some(q => protectsTread(route, q))) { refused.push('protects_tread'); continue }
    if (!stairTread(bot, bot.blockAt(floor))) { refused.push(`floor:${bot.blockAt(floor)?.name || 'none'}`); continue }
    if (options.protectedAt(floor)) { refused.push('protected_floor'); continue }
    let opened = true
    for (const p of cuts) {
      const nextBlock = bot.blockAt(p)
      if (stairClear(nextBlock)) continue
      // An ordinary cut can expose the next block in this same tread. Hand a
      // confirmed iron face to the planner instead of treating it as an unsafe cut.
      if (route.mine && IRON_FACES.has(bareBlockName(nextBlock?.name))
          && !route.reported?.has(p.toString()) && mayMine(bot.health) && actualStep(bot, feet)
          && !options.protectedAt(p) && options.canBreak(nextBlock) && !isSupportingBot(bot.entity.position, p)) {
        const eye = eyePosition(bot)
        const line = p.offset(.5, .5, .5).minus(eye)
        const range = line.norm()
        if (range >= .1 && range <= 4.25) {
          const hit = bot.world.raycast(eye, line.scaled(1 / range), range)
          if (hit?.position?.equals(p) && IRON_FACES.has(bareBlockName(hit.name))) return { iron: p }
        }
      }
      const recheck = () => sameColumn(bot, feet) && stairCutAllowed(bot, p, options, true, route.mine === true)
      if (!recheck()) {
        opened = false
        // Naming the failing clause is the difference between "no idea" and a
        // one-line fix; every descent used to collapse into "no_safe_cut".
        const block = bot.blockAt(p)
        let clause = 'unknown'
        if (!sameColumn(bot, feet)) clause = 'off_tread'
        else if (!block) clause = 'no_block'
        else if (!stairCutMaterial(bot, block, route.mine === true)) clause = `block:${block.name}`
        else if (!options.canBreak(block)) {
          // The break policy has three very different reasons (a protected
          // structure, a protected door/gate nearby, or a structure score at
          // the veto threshold). Collapsing them into "can_break:<block>" told
          // us the Bot may not cut but never why (round 45: can_break:stone for
          // the Bot's own shaft, where nothing is protected at all).
          const known = options.awarenessAt?.(p)
          const confidence = Number(known?.structure_confidence) || 0
          const threshold = vetoThreshold(options)
          if (known?.protected) clause = `can_break:protected:${block.name}`
          else if (confidence >= threshold) {
            // Name the contributing fields so a high score is explainable
            // instead of a mystery number (round 52: stone scored as a structure).
            const parts = Object.entries(known || {})
              .filter(([key]) => /confidence|enclos|wall|roof|door|entity|built/i.test(key))
              .map(([key, value]) => `${key}=${value}`).slice(0, 4).join(',')
            clause = `can_break:structure:${block.name}:${confidence}${parts ? `(${parts})` : ''}`
          }
          else clause = `can_break:nearby_door:${block.name}`
        }
        else if (options.protectedAt(p)) clause = 'protected'
        else if (options.isForbidden(p)) clause = 'forbidden'
        else if (isSupportingBot(bot.entity.position, p)) clause = 'supporting_bot'
        else if (Object.values(bot.entities || {}).some(e => e !== bot.entity && e.position
            && staircaseOccupant(e) && overlapsFootprint(e.position, p) && Math.abs(e.position.y - p.y) < 2)) clause = 'occupied'
        else if (!clearSight(bot, p.offset(.5, .5, .5))) clause = 'no_sight'
        else clause = 'neighbour'
        refused.push(`${clause}:${block?.name || 'none'}`)
        break
      }
      if (stopAtStone && isStoneSource(bot.blockAt(p))) return { stone: p }
      try { await options.digSoil(p, recheck) } catch (error) {
        options.assertActive()
        opened = false
        refused.push(`dig_failed:${String(error?.message || error).slice(0, 40)}`)
        break
      }
      options.assertActive()
      if (!stairClear(bot.blockAt(p))) { opened = false; refused.push('cut_not_cleared'); break }
    }
    if (!sameColumn(bot, feet)) {
      // The Bot left the planned tread mid-cut. That is a positioning fact, so
      // the caller re-anchors on the cell it now occupies and keeps the shaft;
      // it is never reported as a refused cut (round 89: `moved_off_tread` at
      // y=-13 ended a 40-block descent).
      return { reanchor: bot.entity.position.floored() }
    }
    if (opened && safeCell(bot, step, options)) {
      // The probe set is the survey's 3x3x3 of cells under the Bot, and a
      // staircase's next tread is exactly one of them (one down, one across).
      // Treating that as "a probe the Bot never walked" refused all four
      // headings on round 60's first descent (refusal reason untravelled x4 at
      // y=67, then no route at all). The set never shrinks either, so every
      // step of every later shaft hit it. Route points are only recorded after
      // confirmedWalk now, so the guard is narrowed to the deeper probe cells
      // it was written for (round 51): the immediate next tread is proven by
      // the walk that follows, not by this set.
      if (step.y < feet.y - 1 && untravelledCell(options, step)) { refused.push('untravelled'); continue }
      return { step, heading }
    }
    if (opened) refused.push('step_not_safe')
  }
  return { refused }
}

// A visible iron face means "stop and mine here". Only a sight line to the
// actual ore block counts; hidden IDs and remembered coordinates do not.
function visibleIronAt(bot, options, reported) {
  return visibleVeinNeighbor(bot, options, reported)
    || visibleNearbyMineral(bot, options, 'iron_ore', null, reported)
}

// Revisit the neighborhood of the last reported face only once it has actually
// been removed. Aim at adjacent/diagonal cells, but inspect only the first ray
// hit, never the hidden block at the intended endpoint.
function visibleVeinNeighbor(bot, options, reported, exclude = null, sightOnly = false) {
  if (!reported?.size || !bot.entity.onGround) return null
  const key = [...reported].at(-1)
  const coords = key.match(/^\((-?\d+), (-?\d+), (-?\d+)\)$/)?.slice(1).map(Number)
  if (!coords) return null
  const face = new Vec3(...coords)
  if (!AIR.has(bot.blockAt(face)?.name)) return null
  const feet = bot.entity.position
  const eye = eyePosition(bot)
  const hits = []
  for (let dx = -1; dx <= 1; dx++) for (let dy = -1; dy <= 1; dy++) for (let dz = -1; dz <= 1; dz++) {
    if (!dx && !dy && !dz) continue
    const point = face.offset(dx, dy, dz)
    if (reported.has(point.toString()) || options.isForbidden(point) || options.protectedAt(point)
        || exclude?.(point) || isSupportingBot(feet, point)) continue
    const delta = point.offset(.5, .5, .5).minus(eye)
    const distance = delta.norm()
    // A vein just beyond reach is useful for choosing a short side-step. It
    // may only be reported for mining after a physical first hit at arrival.
    const range = sightOnly ? 8 : 4.25
    if (distance < .1 || distance > range + (sightOnly ? 1 : 0)) continue
    const hit = opticalTarget(bot, point, range, eye)
    if (hit && IRON_FACES.has(bareBlockName(hit.name))
        && (sightOnly || resourceDigAccess(bot, point, options, eye))) hits.push({ point, distance })
  }
  hits.sort((a, b) => a.distance - b.distance)
  return hits[0]?.point || null
}

// Only these hazards may be answered by turning the staircase. A steep drop is
// a property of one column: the shaft can be cut in another direction and the
// already-dug steps stay walkable, so round 57 does not have to end nine
// descents at y=55..59 while three other headings are open ground.
//
// Liquid is deliberately absent. Water or lava next to a cut does not stay
// where it is: it flows into the newly opened cell and takes the only route
// back out with it. Turning away from it would trade a safe stop for an
// irreversible cut, so a wet or molten heading ends the descent and the
// recorded shaft is walked out instead.
const TURNABLE_HAZARDS = new Set(['steep_drop'])

// Low health and immediate hazards end a descent instead of gambling on the
// next cut: falling water/lava, a drop beyond the safe limit, or a health
// reading under the mining floor all return control to the planner.
function descentHazard(bot, options, feet, heading) {
  if (!mayMine(bot.health)) return 'low_health'
  const ahead = heading ? feet.plus(heading) : null
  if (!ahead) return null
  for (const dy of [0, -1, -2, -3]) {
    const block = bot.blockAt(ahead.offset(0, dy, 0))
    if (terrainLiquid(block)) return 'liquid_ahead'
  }
  const floor = bot.blockAt(ahead.offset(0, -4, 0))
  if (floor && AIR.has(floor.name)) return 'steep_drop'
  return null
}

// A sand floor defeats the whole point of a staircase: the next cut collapses
// and the operator wasted a dozen seconds in video 1. Check the block a cut
// would expose before committing to it.
function sandBelow(bot, feet, heading) {
  const step = feet.plus(heading).offset(0, -1, 0)
  return /^(sand|red_sand|gravel|\w*concrete_powder)$/.test(bot.blockAt(step.offset(0, -1, 0))?.name || '')
}

function sandboundSite(bot, feet) {
  return HORIZONTAL.every(heading => sandBelow(bot, feet, heading))
}

// Non-destructive look-ahead that mirrors excavateStep's stopAtStone branch: a
// stone block sitting exactly where the next tread would be cut is already an
// exposed face. Used at the four-step cap so a stone revealed by the last cut
// still counts as "found stone" rather than a failed site.
function peekStairStone(bot, options, feet, headings, route) {
  for (const heading of headings) {
    const head = feet.plus(heading)
    const step = head.offset(0, -1, 0)
    const floor = step.offset(0, -1, 0)
    const cuts = [head.offset(0, 1, 0), head, step]
    if ([...cuts, floor].some(options.isForbidden)
        || cuts.some(q => protectsTread(route, q)) || !stairTread(bot, bot.blockAt(floor))
        || options.protectedAt(floor)) continue
    const face = cuts.find(q => isStoneSource(bot.blockAt(q)) && stairCutAllowed(bot, q, options))
    if (face) return face
  }
  return null
}

// A one-block vertical drop leaves a normal jump back to a neighbouring
// surface cell. Never extend it into a shaft without a separately proven exit.
function shallowProbeExit(bot, options, feet) {
  const point = feet.offset(0, -1, 0)
  const pos = bot.entity.position
  const block = bot.blockAt(point)
  if (!actualStep(bot, feet) || !mayMine(bot.health) || !/^(?:grass_block|dirt|coarse_dirt|rooted_dirt|sand|red_sand)$/.test(block?.name || '')
      || !options.canBreak(block) || options.protectedAt(point)
      || Math.abs(pos.x - feet.x - .5) > .18 || Math.abs(pos.z - feet.z - .5) > .18
      || Math.abs(pos.y - feet.y) > .06 || (bot.entity.velocity?.norm() ?? 0) > .08) return null
  const terrain = p => terrainCell(bot.blockAt(p), options.awarenessAt?.(p))
  const floor = point.offset(0, -1, 0)
  const occupied = q => Object.values(bot.entities || {}).some(e => e !== bot.entity && e.position
    && staircaseOccupant(e) && overlapsFootprint(e.position, q) && Math.abs(e.position.y - q.y) < 2)
  if ([point, floor, feet, feet.offset(0, 1, 0), feet.offset(0, 2, 0)].some(q => options.isForbidden(q) || occupied(q))
      || ![feet, feet.offset(0, 1, 0), feet.offset(0, 2, 0)].every(q => terrain(q).clear)) return null
  const bearing = terrain(floor)
  if (!bearing.support || !bearing.fullHeight || bearing.falling || bearing.leaf || options.protectedAt(floor)) return null
  if (!HORIZONTAL.every(d => {
    const side = point.plus(d)
    const cell = terrain(side)
    return !options.isForbidden(side) && cell.loaded && !cell.hazard && !cell.falling
  })) return null
  return HORIZONTAL.map(d => feet.plus(d)).find(q => {
    const base = terrain(q.offset(0, -1, 0))
    const above = q.offset(0, 2, 0)
    return base.support && base.fullHeight && !base.falling && !base.leaf && safeCell(bot, q, options, false)
      && !options.isForbidden(above) && terrain(above).clear && !occupied(q)
  }) || null
}

async function shallowDirectDescent(bot, options, feet) {
  if (!options.digProbeFloor) return null
  const exit = shallowProbeExit(bot, options, feet)
  if (!exit) return null
  const landing = feet.offset(0, -1, 0)
  const route = { dimension: options.dimension(), entity: bot.entity, points: [exit] }
  // Keep the verified surface anchor if cancellation interrupts the landing.
  const recheck = () => shallowProbeExit(bot, options, feet)?.equals(exit) === true
  await options.digProbeFloor(landing, recheck, () => {
    stairRoutes.set(bot, route)
    persistRoute(bot, options, route, 'stair')
  })
  const confirmed = await anchoredOnTread(bot, options, landing)
  if (!confirmed || !safeCell(bot, landing, options, false)) {
    const error = new Error('直下探测未确认安全落脚，已保留返程锚点')
    error.terminal_hazard = 'unconfirmed_probe_landing'
    error.terrain_position = bot.entity.position.floored()
    throw error
  }
  route.points.push(landing)
  stairRoutes.set(bot, route)
  persistRoute(bot, options, route, 'stair')
  const stone = mayMine(bot.health) && exposedStairStone(bot, options, landing, route)
  options.emit?.({ type: 'survival_shallow_descent', position: landing, return_anchor: exit, target: stone || null })
  return { position: landing, depth: 1, target: stone || null, stone_exposed: Boolean(stone),
    stone_block: stone ? bot.blockAt(stone)?.name : null, route_mode: 'dig',
    ...(stone ? {} : { stop_reason: 'depth_limit' }) }
}

// At the staircase cap a side wall can still shield the next stone face.
// Open at most two soil blocks in one column, without removing a tread.
async function openStairStoneWindow(bot, options, feet, route) {
  for (const direction of HORIZONTAL) {
    const wall = feet.plus(direction)
    const head = wall.offset(0, 1, 0)
    const face = wall.offset(0, -1, 0)
    const cuts = [head, wall].filter(q => !stairClear(bot.blockAt(q)))
    const local = q => actualStep(bot, feet) && mayMine(bot.health)
      && !protectsTread(route, q) && PROBE_SOIL.has(bot.blockAt(q)?.name)
    if (!cuts.length || !cuts.every(q => local(q) && stairCutAllowed(bot, q, options, false))
        || !stairCutAllowed(bot, cuts[0], options) || protectsTread(route, face)) continue
    for (const q of cuts) {
      const permitted = () => local(q) && stairCutAllowed(bot, q, options)
      if (!permitted()) return null
      try { await options.digSoil(q, permitted) } catch (_) { options.assertActive(); return null }
      options.assertActive()
      const stone = exposedStairStone(bot, options, feet, route)
      if (stone) return stone
    }
    return null
  }
  return null
}

// Mining stone is a face/reach decision, not an altitude decision. Include
// the surface *beside* the player; their own footing and return treads stay intact.
function localQuarryStone(bot, options, feet) {
  if (!actualStep(bot, feet) || !mayMine(bot.health)) return null
  const likely = visibleNearbyMineral(bot, options, 'stone')
  const near = HORIZONTAL.flatMap(d => [0, -1, 1, 2].map(y => feet.plus(d).offset(0, y, 0)))
  for (const p of likely ? [likely, ...near] : near) {
    if (isStoneSource(bot.blockAt(p)) && !treadSupportCell(bot, p) && stairCutAllowed(bot, p, options, false)
        && physicalTarget(bot, p)) return p
  }
  return null
}

function localStoneReceipt(bot, at, stone, mode) {
  return { position: at, depth: 0, target: stone, stone_block: bot.blockAt(stone).name,
    stone_exposed: true, return_required: false, route_mode: mode }
}

// Try an existing reversible outdoor grade first. Recheck after EACH real
// landing; a changed/failed step never turns into a permission to excavate it.
async function walkNaturalGrade(bot, options, start, mine) {
  if (!options.navigate || !actualStep(bot, start) || !mayMine(bot.health)) return null
  const outdoors = p => skyColumnClear(bot, p)
  const used = explorationHistory(bot, options).stairs
  const quarry = climbedQuarry(bot, options) || []
  // A sunlit quarry mouth can have exactly the shape of a natural slope.
  // Leave the known treads to the separate, revalidated quarry-return path.
  const walked = new Set([start.toString()])
  const exclude = p => used.has(p.toString()) || walked.has(p.toString()) || quarry.some(q => q.equals(p))
  let path = naturalGrade(bot, options, start, outdoors, exclude)
  if (!path.length) return null
  const route = { mine, dimension: options.dimension(), entity: bot.entity, points: [start], reported: new Set(), probeSteps: 0 }
  let at = start
  stairRoutes.set(bot, route)
  persistRoute(bot, options, route, 'stair')
  let target = null, stopped = null
  // Follow a longer hillside in short, freshly sighted strides. Don't fall
  // back to digging because the previous observation only saw four treads.
  const maxTreads = 16
  while (path.length && walked.size <= maxTreads && !target && !stopped) {
    for (const next of path) {
      options.assertActive()
      stopped = caveRisk(bot)
      if (stopped || walked.size > maxTreads) break
      if (!actualStep(bot, at) || !walkableGradeEdge(bot, options, at, next, outdoors)) { stopped = 'walk_failed'; break }
      try { await confirmedWalk(bot, options, next, 3) } catch (_) { options.assertActive() }
      if (!actualStep(bot, next)) {
        if (actualStep(bot, at)) options.terrainMemory?.fail(bot, at, next)
        stopped = 'walk_failed'; break
      }
      const from = at
      at = next; route.points.push(at); walked.add(at.toString())
      persistRoute(bot, options, route, 'stair')
      options.emit?.({ type: 'survival_natural_grade', from, position: at, seek: mine ? 'iron_ore' : 'stone' })
      target = mine ? visibleIronAt(bot, options, route.reported) : localQuarryStone(bot, options, at)
      if (target) break
    }
    if (!target && !stopped && walked.size <= maxTreads) path = naturalGrade(bot, options, at, outdoors, exclude)
  }
  const outside = actualStep(bot, at) && safeCell(bot, at, options, false) && outdoors(at)
  if (outside && !(mine && target)) { stairRoutes.delete(bot); forgetRoute(options, 'stair') }
  if (outside && target && !mine) return localStoneReceipt(bot, at, target, 'walk')
  if (target && mine) {
    await bot.lookAt?.(target.offset(.5, .5, .5), true); options.assertActive()
    return { operation: 'mine_descent', position: at, target, target_name: bot.blockAt(target)?.name,
      stop_reason: 'iron_visible', depth: 0, can_continue: false }
  }
  return { operation: mine ? 'mine_descent' : 'soil_staircase', position: bot.entity.position.floored(),
    target: null, depth: 0, stone_exposed: false, route_mode: 'walk', can_continue: false,
    stop_reason: stopped || (outside ? 'natural_passage' : 'walk_failed'), ...(outside ? { return_required: false } : {}) }
}

// At a dirt bank a single horizontal opening may reveal stone. Choose the
// bank by its *visible soil*, never by the ID of a block concealed behind it.
async function sampleEarthBank(bot, options, feet) {
  if (!actualStep(bot, feet) || !mayMine(bot.health)) return null
  for (const d of HORIZONTAL) {
    const p = feet.plus(d)
    if (!PROBE_SOIL.has(bot.blockAt(p.offset(0, 1, 0))?.name)) continue
    const allowed = () => actualStep(bot, feet) && mayMine(bot.health) && PROBE_SOIL.has(bot.blockAt(p)?.name)
      && !treadSupportCell(bot, p) && stairCutAllowed(bot, p, options) && Boolean(physicalTarget(bot, p))
    if (!allowed()) continue
    await options.digSoil(p, allowed); options.assertActive()
    if (!stairClear(bot.blockAt(p))) return null
    return localQuarryStone(bot, options, feet)
  }
  return null
}

async function soilStaircase(bot, options) {
  if (!options.digSoil || !bot.entity.onGround || options.dimension() !== 'minecraft:overworld') return null
  const existing = liveRoute(bot, options, stairRoutes)
  if (existing) {
    // After the planner collected the first exposed block, check the same dry
    // tread once before abandoning it. Never extend the staircase here or
    // widen a one-cell direct probe.
    const tip = existing.points.at(-1)
    const face = existing.stoneFace
    if (existing.mine || !face || existing.stoneRechecked || existing.points.length < 2
        || !safeCell(bot, tip, options, false) || !mayMine(bot.health)
        || !/^(?:air|cave_air|void_air)$/.test(bot.blockAt(face)?.name || '')) return null
    if (!actualStep(bot, tip)) {
      // A cobblestone pickup can step into the just-mined face (round 177).
      // Walk back to the known tread only from that one adjacent dry cell;
      // neither the pickup cell nor the recovery creates a new route tread.
      const at = bot.entity.position.floored()
      const dryColumn = p => [-1, 0, 1].every(dy => !terrainLiquid(bot.blockAt(p.offset(0, dy, 0))))
      if (!at.equals(face) || Math.abs(at.x - tip.x) + Math.abs(at.z - tip.z) !== 1
          || tip.y - at.y < 0 || tip.y - at.y > 1 || !safeCell(bot, at, options, false)
          || !dryColumn(at) || !dryColumn(tip)) return null
      if (at.y < tip.y) {
        const headroom = at.offset(0, 2, 0)
        if (options.isForbidden(headroom) || !terrainCell(bot.blockAt(headroom), options.awarenessAt?.(headroom)).clear
            || terrainLiquid(bot.blockAt(headroom))) return null
      }
      try { await confirmedWalk(bot, options, tip, 2) } catch (_) { options.assertActive(); return null }
    }
    if (!actualStep(bot, tip) || !safeCell(bot, tip, options) || !mayMine(bot.health)
        || !/^(?:air|cave_air|void_air)$/.test(bot.blockAt(face)?.name || '')) return null
    existing.stoneRechecked = true
    const stone = exposedStairStone(bot, options, tip, existing)
      || await openStairStoneWindow(bot, options, tip, existing)
    if (stone) await bot.lookAt?.(stone.offset(.5, .5, .5), true)
    options.assertActive()
    return { position: tip, target: stone, stone_block: stone ? bot.blockAt(stone)?.name : null,
      depth: existing.points[0].y - tip.y, stone_exposed: Boolean(stone) }
  }
  const start = bot.entity.position.floored()
  // Placement can leave the Bot on a workbench, one block above the true
  // surface. Do not record an exit it may be unable to jump back onto.
  const foundation = bot.blockAt(start.offset(0, -1, 0))
  if (/^(?:crafting_table|furnace|blast_furnace|smoker)$/.test(foundation?.name || '')) return null
  const remembered = stairSites.get(bot) || []
  // Why this radius exists: a *failed* site must not be retried from the same
  // spot, or round 95 cut the same wall into the same water four times. Why it
  // is only charged on a real attempt: round 118 showed the other failure mode.
  // The Bot visited 89 cells inside one crater; 78 of them were within 5 blocks
  // of an earlier attempt, so every `soil_staircase` dispatch returned in 0.00 s
  // with "附近没有可安全下挖且可回程的台阶" (23 in a row) and the run never dug at
  // all - 193 s burned without a single descent. A site is now remembered only
  // when it actually opened something; a site that could not start is not a
  // reason to refuse the next cell, because it never cut a block.
  const distanceToSite = p => Math.min(...remembered.map(site => site.distanceTo(p)), Infinity)
  // One cell is the smallest honest move; 3 blocks is far enough that the four
  // headings of the new cell genuinely differ from the old one's.
  if (remembered.length && distanceToSite(start) < 3) return null
  // A route persisted for this world+run means a shaft already exists near
  // here. Do not open a second one on top of it; the planner must exit first.
  const stored = await restoreRoute(bot, options, 'stair')
  if (stored?.points?.some(p => p.distanceTo(start) <= 3)) return null
  const exposed = localQuarryStone(bot, options, start)
  if (exposed) return localStoneReceipt(bot, start, exposed, 'in_reach')
  const walked = await walkNaturalGrade(bot, options, start, false)
  if (walked) return walked
  const bankStone = await sampleEarthBank(bot, options, start)
  if (bankStone) return localStoneReceipt(bot, start, bankStone, 'bank')
  const directions = stairHeadings(bot, start, options)
  if (!directions.length) return shallowDirectDescent(bot, options, start)
  // Prefer the cut whose lower tread lines up best with the current footing.
  // At a block boundary, a cut on the opposite side gives the Bot more room.
  const relative = bot.entity.position.minus(start.offset(.5, 0, .5))
  directions.sort((a, b) => relative.dot(a) - relative.dot(b))
  let direction = directions[0]
  // Charged only after the first tread is confirmed below, not here: a site
  // that never broke a block has not been tried in any meaningful sense.
  const route = { dimension: options.dimension(), entity: bot.entity, points: [start] }
  persistRoute(bot, options, route, 'stair')
  let feet = start
  let stone = null
  let stopReason = null
  let cutAttempted = false
  // Four steps is the hard cap from the recordings. Reaching it without stone
  // is a site failure, not a reason to keep drilling.
  for (let depth = 0; depth < STAIR_DEPTH_LIMIT; depth++) {
    options.assertActive()
    if (!actualStep(bot, feet)) break
    // Low health or a hazard directly ahead ends the descent; the planner then
    // walks the recorded route back out instead of cutting one more step.
    const hazard = descentHazard(bot, options, feet, direction)
    if (hazard) { stopReason = hazard; break }
    // A rock face already within reach ends the descent immediately; the
    // verified dig task then mines it in place.
    stone = exposedStairStone(bot, options, feet, route)
    if (stone) break
    // A visible iron face also ends the descent: mining it is the goal.
    route.reported ??= new Set()
    const iron = visibleIronAt(bot, options, route.reported)
    if (iron) {
      route.reported.add(iron.toString())
      stairRoutes.set(bot, route)
      persistRoute(bot, options, route, 'stair')
      await bot.lookAt?.(iron.offset(.5, .5, .5), true)
      options.assertActive()
      return { position: feet, target: iron, iron_block: bot.blockAt(iron)?.name,
        depth: start.y - feet.y, stone_exposed: false, stop_reason: 'iron_visible' }
    }
    // A sand/gravel floor vetoes that heading outright; walking into it costs
    // a collapse and yields nothing. As in mine_descent the veto applies to the
    // heading, not to the site: round 56 burned 5 full cycles reporting
    // "实际下行 0 格" because the one heading it kept trying was vetoed while
    // the others were fine.
    const candidates = (depth === 0 ? directions : [direction, ...HORIZONTAL.filter(d => !d.equals(direction))])
      .filter(heading => !sandBelow(bot, feet, heading))
    if (!candidates.length) { stopReason = 'sand_below'; break }
    if (candidates.length < (depth === 0 ? directions.length : HORIZONTAL.length)
        && sandBelow(bot, feet, direction)) {
      options.emit?.({ type: 'survival_stair_turned', position: feet, turned_from: 'sand_below',
        heading: candidates[0] })
    }
    cutAttempted = true
    const cut = await excavateStep(bot, options, feet, candidates, route, true)
    if (!cut) { stopReason ||= 'no_safe_cut'; break }
    if (cut.reanchor) {
      // Same positioning fact as in `mineDescent`: adopt the cell the Bot is
      // actually on and keep cutting. A staircase has no shaft to lose, but a
      // `no_safe_cut` here still costs a full relocate-plus-survey cycle.
      options.emit?.({ type: 'survival_stair_reanchor', position: cut.reanchor, from: feet })
      feet = cut.reanchor
      continue
    }
    if (cut.refused) {
      stopReason ||= 'no_safe_cut'
      options.cutRefused = cut.refused.slice(0, 6)
      options.emit?.({ type: 'survival_cut_refused', reason: 'stair', details: options.cutRefused })
      break
    }
    if (cut.stone) { stone = cut.stone; break }
    // Preserve the last confirmed return anchor if motion stalls after leaving it.
    stairRoutes.set(bot, route)
    try {
      await confirmedWalk(bot, options, cut.step, 4)
    } catch (error) { options.assertActive(); break }
    direction = cut.heading
    // Record the cell the Bot *actually* stands on, not only the planned one.
    // Round 99's three-step staircase persisted a two-point route while the
    // Bot walked four cells down: the first tread was recorded as the start,
    // and every later cut was recorded as `cut.step`, but the walk onto it can
    // settle one cell over (the trace holds (-1.3,64,80.5) while the planned
    // tread was (-2,63,80.5)). The tip then pointed at a cell the Bot had never
    // occupied, and the climb refused it.
    const landed = bot.entity.position.floored()
    feet = actualStep(bot, cut.step) ? cut.step : (safeCell(bot, landed, options, false) ? landed : cut.step)
    if (!route.points.at(-1)?.equals(feet)) route.points.push(feet)
    persistRoute(bot, options, route, 'stair')
    options.emit?.({ type: 'survival_stair_step', position: feet, depth: start.y - feet.y })
    // The site is real now: at least one tread opened and the Bot stood on it.
    // Only here does the "do not retry this area" charge apply.
    stairSites.set(bot, [...(stairSites.get(bot) || remembered), start].slice(-32))
    // A fresh cut tread must be a cell the Bot can stand in. The walking
    // confirmation above can be won by a slide that lands somewhere else, and a
    // tread recorded in water is not a foothold: round 108 descended four steps
    // to (-65,63,-14) beside a pond, stepped into the pond, and the recorded
    // tip `(-65,63,-14)` then read as `tread_above_reach:2` because the Bot had
    // sunk to (-63,61,-15). Refuse to record a wet tip and stop the staircase
    // here; the planner walks out from the last dry tread instead of the exit
    // discovering the pond as a wall.
    const wet = bot.blockAt(feet)
    const wetHead = bot.blockAt(feet.offset(0, 1, 0))
    if (/water|lava|bubble_column|powder_snow/.test(wet?.name || '')
        || /water|lava|bubble_column/.test(wetHead?.name || '')) {
      stopReason = 'liquid_at_tread'
      options.emit?.({ type: 'survival_stair_wet_tread', position: feet,
        cell: wet?.name || 'none', head: wetHead?.name || 'none',
        previous: route.points.at(-2) || null })
      break
    }
  }
  if (!stone && actualStep(bot, feet) && route.points.length > 1) stone = exposedStairStone(bot, options, feet, route)
  // At the cap, the last cut may have exposed stone exactly where the next
  // tread would go. That is a found face, not a failed site.
  if (!stone && !stopReason && start.y - feet.y >= STAIR_DEPTH_LIMIT) {
    stone = peekStairStone(bot, options, feet, HORIZONTAL, route) || exposedStairStone(bot, options, feet, route)
      || await openStairStoneWindow(bot, options, feet, route)
  }
  if (!stone && stopReason === 'no_safe_cut' && !liveRoute(bot, options, stairRoutes) && actualStep(bot, start)) {
    const probe = await shallowDirectDescent(bot, options, start)
    if (probe) return probe
  }
  if (stone) {
    route.stoneFace = stone
    stairRoutes.set(bot, route)
    persistRoute(bot, options, route, 'stair')
    await bot.lookAt?.(stone.offset(.5, .5, .5), true)
    options.assertActive()
  }
  if (stopReason) {
    // A beach can have several layers of sand below the Bot. It is not a
    // valid cut support, but if no cut started and the Bot never left the
    // dry anchor there is no shaft to climb out of.
    if (!cutAttempted && route.points.length === 1 && actualStep(bot, start)
        && !bot.entity.isInWater && !bot.entity.isInLava
        && dryClear(bot.blockAt(start)) && dryClear(bot.blockAt(start.offset(0, 1, 0)))) {
      stairRoutes.delete(bot)
      forgetRoute(options, 'stair')
      return { position: start, target: null, stone_block: null,
        depth: 0, stone_exposed: false, stop_reason: stopReason, return_required: false }
    }
    // A hazard stop still leaves a usable return route, so record it and let
    // the scheduler walk out instead of reporting an unusable staircase.
    stairRoutes.set(bot, route)
    persistRoute(bot, options, route, 'stair')
    return { position: feet, target: null, stone_block: null,
      depth: start.y - feet.y, stone_exposed: false, stop_reason: stopReason }
  }
  if (!stone && start.y - feet.y >= STAIR_DEPTH_LIMIT && liveRoute(bot, options, stairRoutes)) {
    // Four steps without stone means this site is spent. The route stays so
    // stair_exit can walk out; the caller must relocate instead of retrying.
    return { position: feet, target: null, stone_block: null,
      depth: start.y - feet.y, stone_exposed: false, stop_reason: 'depth_limit' }
  }
  return liveRoute(bot, options, stairRoutes) ? { position: feet, target: stone,
    stone_block: stone ? bot.blockAt(stone)?.name : null, depth: start.y - feet.y, stone_exposed: Boolean(stone),
    stone_recheckable: Boolean(stone && route.points.length >= 2) } : null
}

// A fallback mine is a local probe with a walkable exit, not a trip to a fixed Y.
// Only after the planner selected fallback mining: reuse the confirmed exit
// from a nearby stone quarry rather than paying to dig the overburden again.
async function revisitQuarry(bot, options) {
  const path = takeClimbedQuarry(bot, options)
  if (!path || caveRisk(bot) || !options.navigate) return null
  const dry = p => safeCell(bot, p, options, false) && [-1,0,1].every(dy => {
    const q = p.offset(0,dy,0), b = bot.blockAt(q)
    return b && !options.isForbidden(q) && !terrainLiquid(b) && !terrainCell(b, options.awarenessAt?.(q)).hazard
  })
  const safeEdge = (a,b) => {
    const clearance = (a.y < b.y ? a : b).offset(0,2,0)
    return dry(a) && dry(b) && (a.y === b.y || (stairClear(bot.blockAt(clearance)) && !options.isForbidden(clearance)))
  }
  const anchor = path[0], outside = bot.entity.position.floored()
  if (!skyColumnClear(bot, outside) || !skyColumnClear(bot, anchor)
      || !path.every((p,i) => i ? safeEdge(path[i-1],p) : dry(p))) return null
  if (!actualStep(bot, anchor) && !await confirmedLanding(bot, options, anchor, 8)) {
    options.emit?.({ type: 'survival_quarry_unavailable', position: bot.entity.position.floored(), clause: 'approach' })
    return null
  }
  const route = { entity: bot.entity, dimension: options.dimension(), mine: true, points: [anchor],
    reported: new Set(), compact: true, probeSteps: 0 }
  stairRoutes.set(bot, route)
  persistRoute(bot, options, route, 'stair')
  for (const next of path.slice(1)) {
    options.assertActive()
    const from = route.points.at(-1)
    if (caveRisk(bot) || !actualStep(bot, from) || !safeEdge(from,next) || !await confirmedLanding(bot,options,next,3)) {
      // The breadcrumb chain exists from the first landing; never start a
      // fresh shaft down here or claim an unwalked cell as part of the return.
      return { stop: { operation: 'mine_descent', position: bot.entity.position.floored(),
        anchor, can_continue: false, stop_reason: 'walk_failed' } }
    }
    route.heading = next.minus(from).offset(0, from.y - next.y, 0)
    route.points.push(next)
    persistRoute(bot, options, route, 'stair')
  }
  options.emit?.({ type: 'survival_quarry_reused', position: route.points.at(-1), steps: path.length-1 })
  return { route }
}

// A side opening encountered by a probe is a reason to WALK, not to cut the
// next tread under it. Two fresh, reversible, roofed cells distinguish an
// actual passage from the headroom we just made for our own staircase.
function galleryStep(bot, options, feet, route) {
  if (!actualStep(bot, feet) || !mayEnterCave(bot.health) || !options.navigate) return null
  const history = explorationHistory(bot, options)
  const used = new Set(route.points.map(p => p.toString()))
  const next = (from, heading) => {
    const dirs = heading ? [heading, ...HORIZONTAL.filter(d => !d.equals(heading))] : HORIZONTAL
    return dirs.flatMap(d => [0, -1, 1].map(y => from.plus(d).offset(0, y, 0)))
      .filter(p => !used.has(p.toString()) && !history.stairs.has(p.toString()) && !history.cave.has(p.toString())
        && !options.protectedAt?.(p) && !options.protectedAt?.(p.offset(0, -1, 0))
        && !options.terrainMemory?.blocked(bot, from, p)
        && caveEdge(bot, from, p, options) && caveEdge(bot, p, from, options, true)
        && hasCaveRoof(bot, p) && visibleCaveStance(bot, p, options))
      .sort((a, b) => (options.terrainMemory?.visits(bot, a) || 0) - (options.terrainMemory?.visits(bot, b) || 0))
  }
  return next(feet, route.heading).find(p => route.inGallery || next(p, null).some(q => !q.equals(feet))) || null
}

async function mineDescent(bot, options) {
  if (!options.digSoil || !bot.entity.onGround || options.dimension() !== 'minecraft:overworld') {
    throw new Error('需要主世界落脚点和原版挖掘能力')
  }
  const limits = resolvedLimits(options.limits)
  const shaftLimit = limits.SHAFT_ROUTE_LIMIT
  let start = bot.entity.position.floored()
  // Health is a safety floor and is answered before anything about the site:
  // an unreadable or low health value must not turn into "the ground is wrong".
  if (!mayMine(bot.health)) {
    return { operation: 'mine_descent', position: start, can_continue: false,
      stop_reason: 'low_health', depth: 0 }
  }
  let route = liveRoute(bot, options, stairRoutes)
  if (!route && probeSiteNearby(explorationHistory(bot, options), start)) {
    return { operation: 'mine_descent', position: start, can_continue: false,
      stop_reason: 'probe_exhausted', probe_site_skipped: true, return_required: false }
  }
  if (!route) {
    const stored = await restoreRoute(bot, options, 'stair')
    if (stored?.mine) route = stored
    if (!route && !stored) {
      if (options.hasIronMiningTool && !await options.hasIronMiningTool()) {
        return { operation: 'mine_descent', position: start, depth: 0, stop_reason: 'tool_missing',
          can_continue: false, return_required: false }
      }
      const face = visibleIronAt(bot, options)
      if (!face) {
        const natural = await walkNaturalGrade(bot, options, start, true)
        if (natural) return natural
      }
      const visited = face ? null : await revisitQuarry(bot, options)
      if (visited?.stop) return visited.stop
      route = visited?.route || null
      // An unsuccessful walk to the entrance may still have moved the bot.
      const now = bot.entity.position.floored()
      if (!route && !now.equals(start) && !skyColumnClear(bot, now)) {
        // An approach from a dry surface is not an underground mining permit.
        stairRoutes.set(bot, { dimension: options.dimension(), entity: bot.entity, points: [start], mine: true })
        persistRoute(bot, options, stairRoutes.get(bot), 'stair')
        return { operation: 'mine_descent', position: now, anchor: start, can_continue: false, stop_reason: 'walk_failed' }
      }
      start = now
    }
  }
  if (route && !route.inGallery && route.probeSteps >= limits.IRON_PROBE_STEPS
      && probeSiteNearby(explorationHistory(bot, options), route.points?.[0])) {
    return { operation: 'mine_descent', position: bot.entity.position.floored(),
      can_continue: false, stop_reason: 'probe_exhausted', probe_site_skipped: true,
      return_required: route.points.length > 1 }
  }
  if (!route && probeSiteNearby(explorationHistory(bot, options), start)) {
    return { operation: 'mine_descent', position: start, can_continue: false,
      stop_reason: 'probe_exhausted', probe_site_skipped: true, return_required: false }
  }
  // A shaft that already has treads is resumed in place; only a *new* shaft
  // has to prove its start. Resuming skips this so a descent interrupted mid-air
  // (a physics tick, a canceled task) is not re-judged from a worse position.
  if (!route) {
    // Round 94: the Bot stood on a spruce canopy, so the descent's first tread
    // had `air` under it on all four headings and the whole shaft ended at
    // `no_safe_cut, floor:air x4` in 1 s, with no return route (nothing was
    // cut). The start is a precondition, not a cut: report it as such and let
    // the planner walk to a legal cell instead of drilling into a tree.
    const verdict = descentStart(bot, options)
    if (!verdict.ok) {
      options.emit?.({ type: 'survival_descent_start_refused', position: verdict.position ?? start,
        clause: verdict.reason })
      return { operation: 'mine_descent', position: verdict.position ?? start, can_continue: false,
        stop_reason: 'no_safe_start', start_refused: verdict.reason, depth: 0 }
    }
  }
  route ||= { dimension: options.dimension(), entity: bot.entity,
    points: [start], mine: true, reported: new Set(), probeSteps: 0 }
  if (!route.mine) throw new Error('先退出已有的采石台阶')
  route.probeSteps ??= route.points.length - 1
  route.reported ??= new Set()
  // Persist the very first anchor before any cut. A descent that cannot cut a
  // single step still has to leave a walkable return route for stair_exit.
  stairRoutes.set(bot, route)
  persistRoute(bot, options, route, 'stair')
  let feet = bot.entity.position.floored()
  if (!actualStep(bot, feet)) feet = start
  let canContinue = true
  let stopReason = null
  // Consecutive treads the descent could not walk onto and could not repair.
  let walkFailures = 0
  const handOffIron = async (target, position) => {
    route.veinWindow = { face: target, stance: bot.entity.position.floored() }
    route.reported.add(target.toString())
    persistRoute(bot, options, route, 'stair')
    await bot.lookAt?.(target.offset(.5, .5, .5), true)
    options.assertActive()
    options.emit?.({ type: 'survival_mine_iron_seen', position, target, reachable: true })
    return { operation: 'mine_descent', position, target, target_name: bot.blockAt(target)?.name,
      can_continue: route.points.length <= shaftLimit, stop_reason: 'iron_visible' }
  }
  for (let i = 0; i < limits.DRY_DESCENT_LIMIT && route.points.length <= shaftLimit; i++) {
    options.assertActive()
    if (!mayMine(bot.health)) {
      canContinue = false; stopReason = 'low_health'; break
    }
    if (options.hasIronMiningTool && !await options.hasIronMiningTool()) {
      canContinue = false; stopReason = 'tool_missing'; break
    }
    // A real face at the last landing still wins; only blind work is capped.
    const visible = visibleIronAt(bot, options, route.reported)
    if (visible) return handOffIron(visible, feet)
    // Remember only a face previously seen by raycast. Never use buried
    // chunk IDs to choose a direction for excavation.
    const glimpse = visibleExposedOre(bot, options, 'iron_ore', route.reported)
    if (glimpse) route.lastGlimpse = glimpse
    if (route.lastGlimpse && !route.checkedGlimpse) {
      const seen = await reopenSight(bot, options, route)
      if (seen) return handOffIron(seen, feet)
    }
    const open = galleryStep(bot, options, feet, route)
    if (open) {
      const risk = caveRisk(bot)
      if (risk) { canContinue = false; stopReason = risk; break }
      // Constrain the live navigator to this exact no-dig edge, just as in a
      // cave inspection. A simulated/failed arrival is never a return point.
      try {
        if (bot.pathfinder?.goto && bot.on) {
          const changed = () => Boolean(caveRisk(bot)) || !caveEdge(bot, feet, open, options)
          await walkCaveLeg(bot, feet, [open], changed, options)
          await anchoredOnTread(bot, options, open)
        } else await confirmedWalk(bot, options, open, 3)
      } catch (_) { options.assertActive() }
      if (!actualStep(bot, open)) { canContinue = false; stopReason = 'walk_failed'; break }
      route.inGallery = true
      route.heading = open.minus(feet).offset(0, feet.y - open.y, 0)
      route.points.push(open)
      explorationHistory(bot, options).cave.add(open.toString())
      persistRoute(bot, options, route, 'stair')
      options.emit?.({ type: 'survival_mine_gallery_walk', from: feet, position: open })
      feet = open
      continue
    }
    if (route.inGallery) { canContinue = false; stopReason = 'natural_passage'; break }
    if (route.probeSteps >= limits.IRON_PROBE_STEPS) {
      canContinue = false; stopReason = 'probe_exhausted'; break
    }
    // In a reused quarry, a quarter-turn per step keeps the workings near the
    // proven exit. Four turns descend four levels, leaving overhead clearance.
    // This is merely a preference: every heading still faces the same hazard,
    // entity, excavation and return-support checks before the bot can cut it.
    const preferred = route.compact && route.heading ? new Vec3(-route.heading.z, 0, route.heading.x) : route.heading
    const headings = preferred ? [preferred, ...HORIZONTAL.filter(d => !d.equals(preferred))] : HORIZONTAL
    // A hazard is a property of one heading, not of the whole descent. Round
    // 57 stopped at "steep_drop" nine times in a row at y=55..59 while three
    // other columns were diggable, so the shaft never reached the iron band.
    // A steep drop is therefore answered by turning the staircase: the cliff
    // column is left alone, the already-dug steps stay walkable, and the cut
    // continues where there is real floor underneath.
    //
    // Liquid is not turnable (see TURNABLE_HAZARDS): flowing water or lava
    // would follow the Bot into the freshly opened cell. A wet heading ends the
    // descent with its cause named, and the recorded shaft is walked out.
    const hazards = headings.map(heading => ({ heading, hazard: descentHazard(bot, options, feet, heading) }))
    const fatal = hazards.find(item => item.hazard !== null && !TURNABLE_HAZARDS.has(item.hazard))
    if (fatal) {
      canContinue = false; stopReason = fatal.hazard
      if (!fatal.heading.equals(headings[0])) {
        options.emit?.({ type: 'survival_descent_refused', position: feet,
          refused: fatal.hazard, heading: fatal.heading })
      }
      break
    }
    const safeHeadings = hazards.filter(item => !item.hazard).map(item => item.heading)
    if (!safeHeadings.length) {
      // Every direction is equally bad: report the preferred heading's cause so
      // the log still names why the shaft ended.
      const blocked = hazards[0]
      canContinue = false; stopReason = blocked.hazard
      options.emit?.({ type: 'survival_descent_turned', position: feet, tried: hazards.length,
        stop_reason: blocked.hazard })
      break
    }
    if (safeHeadings.length !== headings.length) {
      const turned = hazards.find(item => item.hazard === 'steep_drop')
      options.emit?.({ type: 'survival_descent_turned', position: feet,
        turned_from: turned.hazard, heading: safeHeadings[0] })
    }
    // Re-scan first. After a real break only, allow one bounded look beside
    // that opening. Wet headings still end the shaft *before* any extra cut.
    const nearVein = await inspectVeinWindow(bot, route, options,
      p => !caveRisk(bot) && safeCell(bot, bot.entity.position.floored(), options, false)
        && !protectsTread(route, p) && !treadSupportCell(bot, p) && stairCutAllowed(bot, p, options, true, true),
      () => visibleIronAt(bot, options, route.reported))
    if (nearVein) return handOffIron(nearVein, bot.entity.position.floored())
    // Charge the site before opening a tread. Cancellation or reconnect
    // midway through the cut cannot reset the blind search budget.
    route.probeSteps++
    persistRoute(bot, options, route, 'stair')
    const cutStarted = performance.now()
    const cut = await excavateStep(bot, options, feet, safeHeadings, route)
    const excavateMs = Math.round(performance.now() - cutStarted)
    if (!cut) { canContinue = false; stopReason = 'no_safe_cut'; break }
    if (cut.iron) return handOffIron(cut.iron, feet)
    if (cut.reanchor) {
      // The Bot is standing on a different cell than the one this step was
      // planned from. Adopt it and continue: the treads already cut are still
      // the return route, and reporting `no_safe_cut` here threw away a
      // 40-block shaft in round 89.
      options.emit?.({ type: 'survival_descent_reanchor', position: cut.reanchor, from: feet })
      feet = cut.reanchor
      if (!bot.entity.onGround) break
      continue
    }
    if (cut.refused) {
      canContinue = false; stopReason = 'no_safe_cut'
      options.cutRefused = cut.refused.slice(0, 6)
      options.emit?.({ type: 'survival_cut_refused', reason: 'mine', details: options.cutRefused })
      break
    }
    stairRoutes.set(bot, route)
    persistRoute(bot, options, route, 'stair')
    // A single unwalkable tread is not the end of the shaft. Round 63 lost two
    // shafts to `walk_failed` because the descent had no repair ladder at all;
    // reusing the exit's ladder verbatim was not enough either, because its
    // re-cut only climbs. `repairDescentTread` answers the downward case (put
    // the support back, else cut one heading over) and only a tread it cannot
    // fix at all counts against the budget.
    const landingStarted = performance.now()
    let landed = await confirmedLanding(bot, options, cut.step, 4)
    let repaired = null
    if (!landed) {
      repaired = await repairDescentTread(bot, options, feet, safeHeadings, route, cut)
      if (repaired?.iron) return handOffIron(repaired.iron, feet)
      landed = Boolean(repaired)
      options.emit?.({ type: 'survival_descent_tread_repair', position: cut.step,
        tread: cut.step, reason: 'unwalkable', repair: repaired?.repair || 'failed',
        failures: walkFailures + 1, remaining: limits.DRY_DESCENT_LIMIT - i })
    }
    if (!landed) {
      walkFailures += 1
      if (walkFailures >= TREAD_REPAIR_ATTEMPTS) {
        options.assertActive(); canContinue = false; stopReason = 'walk_failed'
        // Giving up must say which tread died and why, or the next log has to
        // guess exactly like round 63 did ("walk_failed" with no coord).
        options.emit?.({ type: 'survival_descent_abandoned', reason: 'walk_failed',
          tread: cut.step, tread_heading: cut.heading, position: bot.entity.position.floored(),
          failures: walkFailures, remaining: limits.DRY_DESCENT_LIMIT - i,
          route_points: route.points.length, depth: route.points[0].y - feet.y })
        break
      }
      // The Bot is still on its previous tread; try the next loop from there.
      // The route is unchanged, so the shaft stays walkable either way.
      feet = bot.entity.position.floored()
      continue
    }
    walkFailures = 0
    feet = repaired?.step || cut.step
    route.heading = repaired?.heading || cut.heading
    route.points.push(feet)
    persistRoute(bot, options, route, 'stair')
    options.emit?.({ type: 'survival_mine_step', position: feet, depth: route.points[0].y - feet.y,
      excavate_ms: excavateMs, land_ms: Math.round(performance.now() - landingStarted), repair: repaired?.repair ?? null })
    const target = visibleNearbyMineral(bot, options, 'iron_ore', null, route.reported)
    if (target) return handOffIron(target, feet)
    // Searching a shaft is independent of buried ore IDs. If no exposed
    // face is visible, continue the verified staircase, not an ore-directed
    // cut through an opaque wall.
  }
  // A stop reason is a real result: the caller must retreat instead of
  // pretending the shaft is usable, and must not be told the action crashed.
  // Reaching the route cap without iron ends this fallback for good.
  if (!stopReason && route.points.length > shaftLimit) { canContinue = false; stopReason = 'depth_limit' }
  if (!stopReason && !route.inGallery && route.probeSteps >= limits.IRON_PROBE_STEPS) {
    const face = visibleIronAt(bot, options, route.reported)
    if (face) return handOffIron(face, feet)
    if (!galleryStep(bot, options, feet, route)) { canContinue = false; stopReason = 'probe_exhausted' }
  }
  if (stopReason) {
    if (stopReason === 'probe_exhausted') rememberProbeExhausted(bot, options, route)
    // Even a one-step descent must leave a return route, or the following
    // stair_exit has nothing to walk and the run dies on a lost route.
    // Record where the Bot actually ended up. Descents that stopped before
    // confirmedWalk returned (liquid_ahead on the first step) left the list at
    // one point even though the Bot had moved several blocks down, and the
    // "empty route" rule below then deleted a shaft with the Bot inside it
    // (round 49: y=59 anchor, Bot at y=49, route dropped).
    {
      const now = bot.entity.position.floored()
      if (!route.points.some(p => p.distanceTo(now) <= 2)) route.points.push(now)
      stairRoutes.set(bot, route)
      persistRoute(bot, options, route, 'stair')
    }
    // A descent that stopped before cutting anything never opened a shaft.
    // Keeping a single-point route makes the following stair_exit try to walk
    // a tunnel that does not exist and report "来路已改变" even though the Bot
    // is standing exactly where it started. Drop the empty route instead.
    // Only when the Bot is still on that anchor, though: if a cut moved it even
    // one step, the route is the only way back up and must be kept (round 39
    // cleared it while the Bot stood lower than its anchor and the exit died).
    const anchorPoint = route.points[0]
    // Exact cell equality: a Bot one block below the anchor is already inside
    // a shaft, and a Euclidean <=1 test wrongly calls that "still on the anchor".
    const stillOnDryAnchor = anchorPoint && actualStep(bot, anchorPoint) && safeCell(bot, anchorPoint, options)
    const noReturnNeeded = route.points.length === 1 && stillOnDryAnchor
    if (noReturnNeeded) { stairRoutes.delete(bot); forgetRoute(options, 'stair') }
    return { operation: 'mine_descent', position: bot.entity.position.floored(),
      can_continue: false, stop_reason: stopReason,
      ...(anchorPoint ? { anchor: anchorPoint } : {}),
      ...(noReturnNeeded ? { return_required: false } : {}),
      ...(options.cutRefused ? { cut_refused: options.cutRefused } : {}) }
  }
  if (!liveRoute(bot, options, stairRoutes)) throw new Error('当前岩面无法挖出带退路的下行通道')
  return { operation: 'mine_descent', position: bot.entity.position.floored(),
    can_continue: canContinue && route.points.length <= shaftLimit }
}

function overlapsFootprint(position, point) {
  return Math.abs(position.x - point.x - .5) < .8 && Math.abs(position.z - point.z - .5) < .8
}

function isSupportingBot(position, point) {
  // Include the cell under a Bot straddling a block boundary, not only floored X/Z.
  return point.y === Math.floor(position.y - .01) && overlapsFootprint(position, point)
}

function canProbeSoil(bot, point, options = {}) {
  if (!bot.entity.onGround) return false
  const feet = bot.entity.position.floored()
  const position = bot.entity.position
  const dx = Math.abs(point.x - feet.x), dz = Math.abs(point.z - feet.z)
  const depth = feet.y - point.y
  if (overlapsFootprint(position, point) || dx + dz === 0 || dx > 1 || dz > 1 || depth < 1 || depth > 3) return false
  const block = bot.blockAt(point)
  const above = point.offset(0, 1, 0)
  if (!PROBE_SOIL.has(block?.name) || !AIR.has(bot.blockAt(above)?.name)
      || options.isForbidden?.(point) || options.isForbidden?.(above) || options.canBreak?.(block) === false) return false
  if (Object.values(bot.entities || {}).some(entity => entity !== bot.entity && entity.position
      && Math.abs(entity.position.x - point.x - .5) < 1 && Math.abs(entity.position.z - point.z - .5) < 1
      && entity.position.y >= point.y && entity.position.y <= point.y + 4)) return false
  return clearSight(bot, point.offset(.5, .5, .5))
}

const MINERAL_SURVEYS = new Set(['stone', 'iron_ore', 'coal_ore'])
// One table for both the ray scan and the block-ID scan. Before this, asking
// for `coal_ore` silently searched for iron (`seek === 'stone' ? ... : iron`),
// so the coal step of the route could only ever find iron.
const MINERAL_BLOCKS = {
  stone: ['stone', 'cobblestone'],
  iron_ore: ['iron_ore', 'deepslate_iron_ore'],
  coal_ore: ['coal_ore', 'deepslate_coal_ore']
}

// prismarine-block exposes bare block names (`iron_ore`), which is what the
// table above and every fixture use. The normalisation is defensive only: a
// viewer or a fixture that does spell out `minecraft:iron_ore` must not silently
// fail every comparison and turn "no ore here" into a false negative.
function bareBlockName(name) {
  return String(name || '').replace(/^minecraft:/, '')
}
const TREE_BLOCK = /^(?:oak|birch|spruce|dark_oak|acacia|jungle|mangrove|cherry)_(log|leaves)$/
const EXPOSED_ROCK = /^(?:stone|cobblestone|deepslate|andesite|diorite|granite|tuff|calcite|dripstone_block|(?:deepslate_)?(?:iron|coal)_ore)$/

function visibleResourceHints(bot, options, seek) {
  const searchingWood = seek === 'wood'
  // Same table as `visibleNearbyMineral`, so a `coal_ore` survey approaches coal
  // and never mistakes an iron face for the thing it is looking for.
  const wanted = searchingWood ? null : MINERAL_BLOCKS[seek] || []
  const isTarget = searchingWood ? name => TREE_BLOCK.exec(name || '')?.[1] === 'log'
    : name => wanted.includes(bareBlockName(name))
  const isHint = searchingWood ? name => TREE_BLOCK.test(name || '') : name => EXPOSED_ROCK.test(name || '')
  const eye = eyePosition(bot)
  const hits = new Map()
  const add = (point, name) => {
    if (point && isHint(name) && !options.isForbidden(point)) {
      hits.set(point.toString(), { point, target: isTarget(name) })
    }
  }
  // Find target block IDs between rays, but never use hidden positions.
  if (bot.findBlocks && bot.registry?.blocksByName) {
    const matching = Object.values(bot.registry.blocksByName).filter(block => isTarget(block.name)).map(block => block.id)
    const points = matching.length ? bot.findBlocks({ matching, maxDistance: 24, count: 48 }) : []
    for (const point of points) {
      const ray = point.offset(.5, .5, .5).minus(eye)
      const length = ray.norm()
      const hit = seek.endsWith('_ore') ? opticalTarget(bot, point, 24, eye)
        : length > 0 ? opticalHit(bot, eye, ray.scaled(1 / length), length) : null
      if (hit?.position?.equals(point)) add(hit.position, hit.name)
    }
  }
  const pitches = searchingWood ? [-75, -60, -45, -30, -15, -7, 0, 7, 15, 25, 40, 55]
    : [-60, -42, -30, -20, -12, -5, 0, 10, 22, 35]
  for (let yaw = 0; yaw < 32; yaw++) {
    const theta = yaw * Math.PI / 16
    for (const degrees of pitches) {
      const pitch = degrees * Math.PI / 180
      const direction = new Vec3(Math.cos(theta) * Math.cos(pitch), Math.sin(pitch), Math.sin(theta) * Math.cos(pitch))
      const hit = opticalHit(bot, eye, direction, 40)
      add(hit?.position, hit?.name)
    }
  }
  if (searchingWood) {
    // A Bot standing on a canopy is above the trunks that matter: every nearby
    // tree's log is directly below it, hidden by the leaves it stands on, so
    // neither the sighted rays nor the findBlocks filter can ever accept one
    // (round 54: 10 minutes of surveys at y=73 with the trunk 4 blocks down).
    // A leaf block that is visible and has a trunk column under it is a real
    // tree, and its base is a legitimate target.
    for (const { point } of [...hits.values()]) {
      if (!/_leaves$/.test(nameOfBlock(bot, point) || '')) continue
      for (let dy = 1; dy <= 8; dy++) {
        const below = point.offset(0, -dy, 0)
        const name = nameOfBlock(bot, below)
        if (!name) break
        if (TREE_BLOCK.exec(name)?.[1] === 'log') {
          hits.set(`canopy:${point}`, { point: below, target: true, canopy: true })
          break
        }
        if (!/^_?[a-z_]*(?:air|leaves)$/.test(name)) break
      }
    }
  }
  return [...hits.values()]
}

function nameOfBlock(bot, point) {
  return bot.blockAt(point)?.name || ''
}

// --- peel: one bounded look through a single wall --------------------------
//
// Measured offline (`tools/ore_window.py`) on the round-107 shaft: 76 eye-ore
// pairs were inside the action's own reach (<= 4.25 blocks) and *all 76 were
// occluded*, so a 65-step descent reported `iron_visible` zero times. The ore
// was not far away - it was one or two blocks behind the stair wall, usually
// above the tread.
//
// Widening the staircase does not fix this: a 3-wide stair exposed **0** new ore
// for 260 cut cells, and even 3-deep side probes at every tread exposed 5 for
// 780. What does pay is removing the single block that sits in the sight line:
//
//     peel <= 1  ->  4 ore found for   6 blocks cut
//     peel <= 2  ->  9 ore found for  20 blocks cut
//
// So this buys exactly the cheap half and nothing more. It is a *look*, not a
// branch: at most one block per tread, only when an iron face is already inside
// reach, only when exactly one cuttable block blocks the line, and never a cell
// the return route walks on.
const PEEL_REACH = 4.25
const PEEL_MAX_BLOCKERS = 1

// Solid cells strictly between `eye` and `centre` (the ore's centre point).
function occlusionCells(bot, eye, centre) {
  const delta = centre.minus(eye)
  const distance = delta.norm()
  if (!(distance > 0)) return []
  const steps = Math.ceil(distance * 12) + 1
  const step = delta.scaled(1 / steps)
  const target = centre.floored()
  const out = []
  const seen = new Set()
  let cursor = eye.clone()
  for (let i = 0; i < steps; i++) {
    cursor = cursor.plus(step)
    const cell = cursor.floored()
    if (cell.equals(target)) break
    const key = cell.toString()
    if (seen.has(key)) continue
    seen.add(key)
    const block = bot.blockAt(cell)
    if (block && block.boundingBox !== 'empty') out.push({ cell, block })
  }
  return out
}

/**
 * The one block worth cutting for a look at nearby ore, or null.
 *
 * `occluders` is what the caller's own ray already found, so this function is a
 * pure decision: it re-checks that the ore is inside the action's reach, that
 * there is exactly one blocker, and that cutting it is allowed by the same rules
 * every other cut obeys (`canBreak`, `protectedAt`, `isForbidden`, and the
 * return route).
 */
function peelTarget(bot, options, eye, ore, occluders, excluded, route = null) {
  if (!ore) return null
  // The ore has to be inside the action's own reach first. Peeling is a *look*
  // at something the descent could already mine, never a way to chase a vein.
  const centre = ore.offset(.5, .5, .5)
  if (centre.distanceTo(eye) > PEEL_REACH) return null
  if (!occluders || !occluders.length) return null          // already visible
  if (occluders.length > PEEL_MAX_BLOCKERS) return null      // a tunnel, not a look
  const only = occluders[0]
  const cell = only.cell || only
  const block = only.block || bot.blockAt(cell)
  if (!block) return null
  // Only blocks the stair already considers cuttable. This keeps the peel from
  // becoming a general "dig anything for a peek" rule.
  const name = bareBlockName(block.name)
  if (!STAIR_GROUND.test(name) && !STAIR_CUT.test(name)) return null
  if (excluded?.has(cell.toString())) return null
  if (options.isForbidden?.(cell) || options.protectedAt?.(cell)) return null
  if (options.canBreak?.(block) === false) return null
  // The return route is the most fragile part of the run (rounds 96, 99 and 108
  // all died inside `stair_exit`). A tread is never traded for a look.
  if (route?.points?.some(point => point.equals(cell) || point.offset(0, -1, 0).equals(cell))) return null
  return cell
}

// Live descent may re-open sight of a previously raycast-confirmed face only.
// It never uses a hidden ore coordinate to choose or revalidate an excavation.
async function reopenSight(bot, options, route) {
  const ore = route.lastGlimpse
  if (!ore || !options.digSoil || route.checkedGlimpse) return null
  const eye = eyePosition(bot)
  const centre = ore.offset(.5, .5, .5)
  if (centre.distanceTo(eye) > PEEL_REACH || !mayMine(bot.health) || !bot.entity.onGround) return null
  const choose = () => {
    const current = eyePosition(bot)
    const blockers = occlusionCells(bot, current, centre)
    const cell = peelTarget(bot, options, current, ore, blockers, route.reported, route)
    return cell && mayMine(bot.health) && bot.entity.onGround && stairCutAllowed(bot, cell, options, true, true)
      ? cell : null
  }
  const cell = choose()
  if (!cell) return null
  route.checkedGlimpse = true
  const started = performance.now()
  let seen = null
  let outcome = 'not_cleared'
  try {
    // A rejected optional peek must not discard the real return route.
    // Cancellation still propagates via the active-task guard.
    try {
      await options.digSoil(cell, () => Boolean(choose()?.equals(cell)))
    } catch (_) {
      options.assertActive()
      outcome = 'cut_rejected'
      return null
    }
    options.assertActive()
    if (AIR.has(bot.blockAt(cell)?.name)) {
      seen = visibleIronAt(bot, options, route.reported)
      outcome = seen ? 'iron_visible' : 'no_visible_iron'
    }
    return seen
  } finally {
    options.emit?.({ type: 'survival_sight_recheck', position: cell, seen: Boolean(seen), outcome,
      elapsed_ms: Math.round(performance.now() - started) })
  }
}

const SURVEY_LOG_NAMES = ['oak', 'birch', 'spruce', 'dark_oak', 'acacia', 'jungle', 'mangrove', 'cherry']
  .map(wood => `${wood}_log`)

function visibleNearbyMineral(bot, options, seek, skipped, excluded) {
  if (!bot.findBlocks || !bot.registry?.blocksByName || !bot.entity.onGround) return null
  // Wood uses the same strict reach and line-of-sight checks as ore. Canopy
  // hints can guide a walk, but cannot stop it as if a log were mineable.
  const names = seek === 'wood' ? SURVEY_LOG_NAMES : MINERAL_BLOCKS[seek]
  if (!names) return null
  const matching = names.map(name => bot.registry.blocksByName[name]?.id).filter(Number.isInteger)
  if (!matching.length) return null
  const feet = bot.entity.position
  const eye = eyePosition(bot)
  for (const p of bot.findBlocks({ matching, maxDistance: 6, count: 24 })) {
    if (skipped?.equals(p) || excluded?.has(p.toString()) || options.isForbidden(p) || options.protectedAt(p) || isSupportingBot(feet, p)
        || !names.includes(bareBlockName(bot.blockAt(p)?.name))) continue
    if (seek === 'wood' && !dryResourceLanding(bot, p, options)) continue
    if (seek.endsWith('_ore')) {
      if (resourceDigAccess(bot, p, options, eye)) return p
    } else if (p.offset(.5, .5, .5).distanceTo(eye) <= 4.25 && clearSight(bot, p.offset(.5, .5, .5))) return p
  }
  return null
}

// A canopy perch can have a collectable log within reach but one visible leaf
// across its face. Open only that leaf, from the existing stance, without
// removing a foothold or turning a tree hint into collection evidence.
async function uncoverCanopyLog(bot, options, start) {
  if (!options.digSoil || !actualStep(bot, start) || !mayMine(bot.health) || !bot.findBlocks) return null
  const ids = SURVEY_LOG_NAMES.map(name => bot.registry?.blocksByName?.[name]?.id).filter(Number.isInteger)
  if (!ids.length) return null
  const eye = () => bot.entity.position.offset(0, bot.entity.height || 1.62, 0)
  const isSafe = (log, leaf) => {
    if (!actualStep(bot, start) || !mayMine(bot.health) || !safeCell(bot, start, options, false)
        || !CANOPY_SUPPORT.test(bot.blockAt(start.offset(0, -1, 0))?.name || '')) return false
    const canopy = bot.blockAt(leaf)
    if (!/_leaves$/.test(canopy?.name || '') || options.canBreak?.(canopy) !== true
        || options.protectedAt?.(leaf) || options.isForbidden(leaf) || isSupportingBot(bot.entity.position, leaf)
        || treadSupportCell(bot, leaf) || options.protectedAt?.(log) || options.isForbidden(log)
        || isSupportingBot(bot.entity.position, log) || !SURVEY_LOG_NAMES.includes(bot.blockAt(log)?.name)) return false
    if (Object.values(bot.entities || {}).some(entity => entity !== bot.entity && entity.position
        && staircaseOccupant(entity) && overlapsFootprint(entity.position, leaf)
        && Math.abs(entity.position.y - leaf.y) < 2)) return false
    if (!DIRECTIONS.every(dir => {
      const cell = leaf.plus(dir), block = bot.blockAt(cell)
      const terrain = terrainCell(block, options.awarenessAt?.(cell))
      return terrain.loaded && !terrain.hazard && !terrainLiquid(block) && !options.isForbidden(cell)
        && !(dir.y === 1 && terrain.falling)
    })) return false
    const center = log.offset(.5, .5, .5)
    if (center.distanceTo(eye()) > 4.25 || !clearSight(bot, leaf.offset(.5, .5, .5))) return false
    const blockers = occlusionCells(bot, eye(), center)
    if (blockers.length !== 1 || !blockers[0].cell.equals(leaf)) return false
    const afterCut = { entity: bot.entity, blockAt: p => p.equals(leaf)
      ? { name: 'air', boundingBox: 'empty' } : bot.blockAt(p, false) }
    return Boolean(dryResourceLanding(afterCut, log, { ...options,
      awarenessAt: p => p.equals(leaf) ? null : options.awarenessAt?.(p) }))
  }
  for (const log of bot.findBlocks({ matching: ids, maxDistance: 6, count: 24 })) {
    const center = log.offset(.5, .5, .5)
    if (center.distanceTo(eye()) > 4.25) continue
    const blockers = occlusionCells(bot, eye(), center)
    const leaf = blockers[0]?.cell
    if (blockers.length !== 1 || !isSafe(log, leaf)) continue
    try { await options.digSoil(leaf, () => isSafe(log, leaf)) } catch (_) { options.assertActive(); return null }
    options.assertActive()
    const exposed = visibleNearbyMineral(bot, options, 'wood')
    options.emit?.({ type: 'survival_canopy_opened', position: start, cut: leaf, target: exposed })
    return exposed
  }
  return null
}

// An exposed ore face that is *visible* but not yet in reach. Round 72 walked
// past surface iron because the survey only stopped for an ore it could already
// mine (<= 4.25 blocks); the walk therefore had to pass the face, turn around on
// the next survey, and see it a second time before anything was dug. Stopping on
// sight is both the user's rule and one fewer survey per vein.
function visibleExposedOre(bot, options, seek, excluded) {
  const names = MINERAL_BLOCKS[seek]
  if (!names || !bot.findBlocks || !bot.registry?.blocksByName || !bot.entity.onGround) return null
  const matching = names.map(name => bot.registry.blocksByName[name]?.id).filter(Number.isInteger)
  if (!matching.length) return null
  const feet = bot.entity.position
  const eye = eyePosition(bot)
  const found = []
  for (const p of bot.findBlocks({ matching, maxDistance: 12, count: 48 })) {
    if (excluded?.has(p.toString()) || options.isForbidden?.(p) || options.protectedAt?.(p)
        || isSupportingBot(feet, p) || !names.includes(bareBlockName(bot.blockAt(p)?.name))) continue
    const centre = p.offset(.5, .5, .5)
    const distance = centre.distanceTo(eye)
    if (distance <= 4.25 || !(seek.endsWith('_ore') ? opticalTarget(bot, p, 14, eye) : clearSight(bot, centre))) continue
    found.push({ point: p, distance })
  }
  return found.sort((left, right) => left.distance - right.distance)[0]?.point || null
}

function resourceApproach(origin, candidate, hints, seek) {
  let best = 0
  const searchingWood = seek === 'wood'
  const distance = p => searchingWood ? Math.hypot(p.x, p.z) : Math.hypot(p.x, p.y, p.z)
  for (const { point, target } of hints) {
    // For trees, approach the base instead of climbing toward the leaves.
    // For ore, height matters: a lower ledge can be much closer to the vein.
    const before = distance(point.minus(origin))
    const after = distance(point.minus(candidate))
    const improvement = Math.max(0, before - Math.max(2, after))
    if (improvement <= 0) continue
    const score = searchingWood ? 4 * improvement + (target ? 22 : 12) - after
      : target ? 5 * improvement + 32 - after : 2 * improvement + 8 - after
    best = Math.max(best, score)
  }
  return best
}

// Heights at which a stone ceiling marks a cave mouth. A natural entrance is
// often 5-8 blocks high, so the old [2,3,4] window rejected most real mouths
// (171 cave_enter dispatches, 0 successes). The list is a work budget in
// survival-policy's LIMITS sense: it can widen without weakening a safety rule.
const ROOF_HEIGHTS = Array.from({ length: 7 }, (_, i) => i + 2)
const ROOF_HEIGHTS_DEEP = Array.from({ length: 11 }, (_, i) => i + 2)
const INSIDE_ROOF_HEIGHTS = Array.from({ length: 15 }, (_, i) => i + 2)

// Mouth search lattice. The older 24 x 11 grid is too coarse for a one-cell
// opening: at r=2..5 twelve degrees is under a block of arc, and the vertical
// list skipped the -5/-7/-9 bands entirely. Both are work budgets (search
// breadth), not safety rules - every candidate still passes `safeCell`.
const CAVE_MOUTH_RANGES = [2, 3, 4, 5, 6, 7, 9, 11, 13, 16]
const CAVE_MOUTH_ANGLES = 36
const CAVE_MOUTH_HEIGHTS = [0, -1, 1, -2, 2, -3, 3, -4, 4, -5, -6, -7, -8, -10, -12, -14]

// A cave roof is any solid ceiling, not only stone. Real entrances in the
// recorded saves are capped with dirt and grass far more often than with bare
// rock: of the ten mouths the offline audit found beside round 089/094/096
// search positions, every single one had a grass or dirt roof. Requiring
// `EXPOSED_ROCK` there rejected the entrance before the Bot ever looked inside,
// and `no_mouth` then claimed the area had no cave at all. Leaves, logs, snow
// and vines are excluded: they are a canopy, not a ceiling.
const CEILING = /^(?:stone|cobblestone|deepslate|andesite|diorite|granite|tuff|calcite|dripstone_block|sandstone|red_sandstone|dirt|coarse_dirt|rooted_dirt|podzol|mycelium|mud|grass_block|gravel|clay|.*_terracotta|snow_block|(?:deepslate_)?(?:iron|coal|copper)_ore)$/
const CEILING_EXCLUDED = /_leaves$|_log$|_wood$|_stem$|_hyphae$|^(?:snow|vine|glow_lichen|moss_carpet|short_grass|tall_grass|fern|large_fern|dead_bush)$/

function caveCeiling(bot, position, heights) {
  for (const dy of heights) {
    const name = bareBlockName(bot.blockAt(position.offset(0, dy, 0))?.name || '')
    if (!name) return null
    if (AIR.has(name) || /^(?:vine|glow_lichen|hanging_roots|cave_vines(?:_plant)?)$/.test(name)) continue
    if (CEILING_EXCLUDED.test(name)) return null
    return CEILING.test(name) ? dy : null
  }
  return null
}

function visibleCaveRoof(bot, position, heights = ROOF_HEIGHTS) {
  const dy = caveCeiling(bot, position, heights)
  if (dy === null) return false
  return clearSight(bot, position.offset(0, dy, 0).offset(.5, .5, .5))
}

// Kept as the rock-only predicate for callers that need a stone overhang
// specifically (the descent-start and staging checks); cave mouths use the
// wider `visibleCaveRoof`.
function visibleStoneRoof(bot, position, heights = ROOF_HEIGHTS) {
  return heights.some(dy => {
    const roof = position.offset(0, dy, 0)
    return EXPOSED_ROCK.test(bot.blockAt(roof)?.name || '') && clearSight(bot, roof.offset(.5, .5, .5))
  })
}

// A cave has volume behind its entrance, and volume is how the offline audit
// tells a real mouth from a dent: the ten true mouths in rounds 089/094/096 sit
// in chambers of 13-70 covered cells, while the two false positives were
// two-cell dents in a hillside. A dent is not worth *rejecting* outright -
// walking to one costs a few seconds and fails as `entry_failed`, then the
// planner relocates - but a real chamber must be tried first, because missing a
// cave costs the whole cave route and unlocks a blind shaft.
const CAVE_CHAMBER_CELLS = 6
const CAVE_CHAMBER_SPAN = 5

function caveChamberSize(bot, inside, options) {
  const cells = new Set([inside.toString()])
  const queue = [inside]
  while (queue.length && cells.size < CAVE_CHAMBER_CELLS) {
    const at = queue.shift()
    for (const side of HORIZONTAL) for (const dy of [0, 1, -1, -2, -3]) {
      const next = at.plus(side).offset(0, dy, 0)
      if (cells.has(next.toString())) continue
      if (Math.abs(next.x - inside.x) > CAVE_CHAMBER_SPAN
          || Math.abs(next.z - inside.z) > CAVE_CHAMBER_SPAN
          || Math.abs(next.y - inside.y) > CAVE_CHAMBER_SPAN) continue
      if (!safeCell(bot, next, options, false)) continue
      if (caveCeiling(bot, next, ROOF_HEIGHTS_DEEP) === null) continue
      cells.add(next.toString())
      queue.push(next)
      if (cells.size >= CAVE_CHAMBER_CELLS) break
    }
  }
  return cells.size
}

function caveMouths(bot, options, ranges = CAVE_MOUTH_RANGES) {
  const start = bot.entity.position.floored()
  const visited = explorationHistory(bot, options).mouths
  const mouths = []
  const seen = new Set()
  // Angular and vertical sampling used to be a fixed 24 x 11 lattice, which is
  // ~12 degrees and one block of vertical resolution at the near ranges. That
  // misses a mouth whose opening is a single cell wide, and a single missed
  // mouth is reported as "the area has no cave at all" - the one failure that
  // may eventually justify a blind shaft. Both lattices are now denser; the
  // candidate still has to pass the unchanged `safeCell` and roof-then-inside
  // checks below, so this raises recall without loosening safety.
  const angular = CAVE_MOUTH_ANGLES
  const vertical = CAVE_MOUTH_HEIGHTS
  for (const r of ranges) for (let i = 0; i < angular; i++) {
    const angle = i * 2 * Math.PI / angular
    for (const dy of vertical) {
      const p = start.offset(Math.round(r * Math.cos(angle)), dy, Math.round(r * Math.sin(angle)))
      const key = p.toString()
      if (seen.has(key)) continue
      seen.add(key)
      if (visited.some(v => v.distanceTo(p) < 6) || !safeCell(bot, p, options) || !visibleCaveRoof(bot, p)) continue
      // A rocky overhang alone need not be a cave. Look for a covered first
      // step that opens into a chamber before committing.
      //
      // The previous rule accepted a cell merely because a *second* standable
      // cell existed beyond the first, sight unseen. That is not a cave: the
      // offline audit found an accepted candidate in rounds 089/090 that was a
      // two-cell dent in a hillside with no chamber behind it, while a genuine
      // diagonal fissure was rejected because its inner cells were hidden by
      // the near wall. Requiring the first inside step to be covered is both
      // stricter about dents and blind to line of sight, which is what a real
      // entrance behind a brow needs.
      const entry = HORIZONTAL.flatMap(inward => [0, -1, 1].map(dy => ({ inward, inside: p.plus(inward).offset(0, dy, 0) })))
        .find(({ inward, inside }) => {
          if (inside.plus(inward).distanceTo(start) <= p.distanceTo(start)) return false
          if (!safeCell(bot, inside, options)) return false
          if (caveCeiling(bot, inside, ROOF_HEIGHTS_DEEP) !== null) return true
          // A mouth may also step straight down into dark: the cell beyond the
          // first step is then covered even though the first is not.
          return caveCeiling(bot, inside.plus(inward), ROOF_HEIGHTS_DEEP) !== null
        })
      if (!entry) continue
      // Rank real chambers above dents. The sort already uses `score`, so the
      // chamber bonus has to dominate the distance term: a 4-block dent must
      // never be tried before a real cave 8 blocks away.
      const capacity = caveChamberSize(bot, entry.inside, options)
      mouths.push({ p, ...entry, capacity,
        score: p.distanceTo(start) - (capacity >= CAVE_CHAMBER_CELLS ? 100 : 0) })
    }
  }
  return mouths.sort((a, b) => a.score - b.score)
}

function terrainDropLimit(health, minimumHealth = 10) {
  return maxDryDrop(health, minimumHealth)
}

const CANOPY_SUPPORT = /(?:_leaves|(?:red|brown)_mushroom_block)$/

function validDrop(bot, options, from, to) {
  const depth = from.y - to.y
  const canopy = options.canopyDrop === true && CANOPY_SUPPORT.test(bot.blockAt(from.offset(0, -1, 0))?.name || '')
  // A canopy edge can hide its lower landing behind its own lip. In that
  // case verify the entire loaded adjacent column, not a line through the lip.
  if (Math.abs(from.x - to.x) + Math.abs(from.z - to.z) !== 1 || depth < MINIMUM_DROP_DEPTH
      || depth > terrainDropLimit(bot.health, options.minimumHealth) || (canopy && (depth > 4 || !safeCell(bot, from, options, false)))
      || !safeCell(bot, to, options, !canopy) || !caveEdge(bot, from, to, options)) return false
  const floor = bot.blockAt(to.offset(0, -1, 0))
  const cover = canopy && CANOPY_SUPPORT.test(floor?.name || '') && terrainCell(floor).fullHeight
  if (!cover && !EXPOSED_ROCK.test(floor?.name || '') && !STAIR_GROUND.test(floor?.name || '')) return false
  for (let y = to.y; y <= from.y + 1; y++) {
    const p = new Vec3(to.x, y, to.z)
    if (options.isForbidden(p) || !dryClear(bot.blockAt(p))) return false
  }
  return true
}

// The smallest vertical gap that counts as a drop rather than a step.
const MINIMUM_DROP_DEPTH = 2

function minimumDropDepth() {
  return MINIMUM_DROP_DEPTH
}

async function confirmedWalk(bot, options, point, seconds, drop, observeProgress) {
  let navigationError
  try {
    const nav = await options.navigate(point, 0, seconds, observeProgress, drop)
    if (observeProgress && nav?.observation_stop) return
  } catch (error) { navigationError = error }
  // The generic navigator can declare a block goal while the Bot is still
  // stepping or falling into it. Confirm the same cell after physics settles.
  for (let i = 0; i < 8; i++) {
    options.assertActive()
    if (actualStep(bot, point)) return
    await options.delay(100)
  }
  options.assertActive()
  if (!actualStep(bot, point)) throw navigationError || new Error('未抵达指定落脚点')
}

// --- cave sweep -------------------------------------------------------------
//
// "Prefer a cave" is only a strategy if a failed scan actually looks somewhere
// else. Before this, every `cave_enter` in a run re-scanned the same lattice
// from the same cell, so three failures were one observation repeated three
// times (round 72: three `no_mouth`, 0.05 s total, then a blind shaft). The
// sweep gives each attempt its own compass sector and its own (widening)
// radius list, so three consecutive attempts are three real areas.
const CAVE_SWEEP_SECTORS = [
  { name: 'north', heading: [0, -1], ranges: CAVE_MOUTH_RANGES },
  { name: 'east', heading: [1, 0], ranges: [4, 5, 6, 8, 10, 12, 14, 17, 20, 24] },
  { name: 'south', heading: [0, 1], ranges: [6, 7, 8, 10, 12, 15, 18, 22, 26, 30] }
]
const CAVE_SWEEP_STEP = 16
const CAVE_SWEEP_MAX_STEP = 40

// One attempt's wall clock. `CAVE_SCAN_SECONDS` is a work budget in
// survival-policy: the recorded cost of a working scan is 0.5-17 s, and round
// 089 measured a 362.88 s outlier that ate the round. The clock is checked
// between every awaited step, so a blocked navigator is bounded by the step it
// is in and never by the attempt as a whole.
function caveScanClock(options, limits) {
  const now = typeof options.now === 'function' ? options.now : Date.now
  const started = now()
  const budget = Math.max(1, Number(limits.CAVE_SCAN_SECONDS) || 20) * 1000
  const remaining = () => budget - (now() - started)
  return {
    started,
    budget,
    elapsed: () => now() - started,
    remaining,
    expired: () => remaining() <= 0,
    // Seconds to hand to a navigator. Never below one: a navigator called with
    // zero seconds still has to be allowed to stop in place.
    walkSeconds: (cap) => Math.max(1, Math.min(cap, Math.floor(remaining() / 1000)))
  }
}

// Move into the sector this attempt is going to search. The walk is bounded and
// every landing cell is validated; a sector that cannot be reached keeps the
// wider lattice but searches from where the Bot already stands, which is still
// a different observation than the previous attempt.
async function relocateForCaveSearch(bot, options, plan, start, clock) {
  const state = explorationHistory(bot, options).sweep
  const reach = Math.min(CAVE_SWEEP_MAX_STEP, CAVE_SWEEP_STEP * Math.max(1, state.index))
  const [dx, dz] = plan.heading
  const point = (r) => {
    const p = start.offset(dx * r, 0, dz * r)
    if (safeCell(bot, p, options)) return p
    for (const dy of [-1, 1, -2, 2, -3, 3]) {
      const q = p.offset(0, dy, 0)
      if (safeCell(bot, q, options)) return q
    }
    return null
  }
  const targets = []
  for (let r = reach; r >= 4; r -= 2) {
    const p = point(r)
    if (p) { targets.push(p); break }
  }
  for (const target of targets) {
    // The relocation is part of the attempt, not free time. A sector that is
    // too far to reach inside the scan budget is searched from where the Bot
    // already stands (the wider lattice still makes it a different look).
    if (clock?.expired()) {
      options.emit?.({ type: 'survival_cave_sweep_walk_failed', sector: plan.name,
        target, detail: 'scan_budget_spent' })
      return false
    }
    try {
      await confirmedWalk(bot, options, target, clock?.walkSeconds(18) ?? 18)
      return true
    } catch (error) {
      options.assertActive()
      options.emit?.({ type: 'survival_cave_sweep_walk_failed', sector: plan.name,
        target, detail: String(error?.message || error).slice(0, 80) })
    }
  }
  return false
}

async function enterCave(bot, options) {
  if (!bot.entity.onGround) throw new Error('着地后才能检查矿洞入口')
  if (liveRoute(bot, options, caveRoutes)) throw new Error('已有未退出的矿洞路线')
  // Record any self-dug treads from the current staircase before cave inspection,
  // so cave inspection won't count traversing them again as "new" cells.
  const stairRoute = liveRoute(bot, options, stairRoutes)
  if (stairRoute) recordSelfDugTreads(bot, options, stairRoute)
  // A cave is only entered with a near-full bar; the recordings show that an
  // already-wounded Bot just loses the rest of its health in the dark.
  if (!mayEnterCave(bot.health)) throw new Error(`生命值不足，拒绝进洞（需要 ${HEALTH.enterCave}）`)
  const start = bot.entity.position.floored()
  const limits = resolvedLimits(options.limits)
  // One attempt = one bounded clock. Round 089's sixth `cave_enter` blocked for
  // 362.88 s and the round ended on that clock, not on the search. The plugin's
  // 25 s total is charged at settlement, so it cannot bound an attempt that has
  // not returned yet; this one can.
  const clock = caveScanClock(options, limits)
  // A mouth scan from one spot is not a search of the area. Round 72 reported
  // `no_mouth nearest=-1` three times in 0.05 s total, all from the same cell,
  // and then dug a blind shaft: the cave-first rule existed but never moved the
  // Bot, so every attempt observed exactly the same 48x16 lattice. Each attempt
  // now searches one of three sectors, walks into that sector first, and
  // widens the lattice, so three consecutive attempts are three real areas.
  const sweep = explorationHistory(bot, options).sweep
  const sector = sweep.index % CAVE_SWEEP_SECTORS.length
  const plan = CAVE_SWEEP_SECTORS[sector]
  // The failure cause is data, not prose: the planner needs to tell "there is
  // no mouth in this area" (which may eventually justify a blind shaft) from
  // "a mouth was seen but was unsafe or unwalkable" (which must send the Bot to
  // another area instead). Round 59 fell through to a shaft after exactly two
  // seen-but-unusable mouths because everything collapsed into one message.
  const failure = (reason, nearest, detail) => {
    const problem = new Error(`[cave:${reason}] ${detail} nearest=${nearest ?? -1} sector=${sector} sweep=${sweep.index}`)
    problem.cave_reason = reason
    problem.cave_nearest = Number.isFinite(nearest) ? nearest : null
    problem.cave_sector = sector
    problem.cave_sweep = sweep.index
    return problem
  }
  const sweepEvent = (phase, extra = {}) => options.emit?.({ type: 'survival_cave_sweep', phase,
    sector, sectors: CAVE_SWEEP_SECTORS.length, attempt: sweep.index + 1,
    ranges: plan.ranges, position: bot.entity.position.floored(),
    elapsed_ms: Math.round(clock.elapsed()), ...extra })
  sweep.index += 1
  if (sector !== 0) {
    const moved = await relocateForCaveSearch(bot, options, plan, start, clock)
    sweepEvent('relocated', { to: bot.entity.position.floored(), moved })
  }
  // The scan is pure world reads, so it cannot block; still refuse to start one
  // with no budget left so the failure names the clock instead of "no mouth".
  if (clock.expired()) {
    sweepEvent('timeout', { budget_ms: clock.budget })
    throw failure('no_mouth', null, `本次搜洞超过单次扫描预算（已用 ${Math.round(clock.elapsed() / 1000)} 秒）`)
  }
  sweepEvent('scanning')
  const mouths = caveMouths(bot, options, plan.ranges).slice(0, 3)
  if (!mouths.length) {
    sweepEvent('no_mouth')
    throw failure('no_mouth', null, '这一扇区没有安全可达且能进入的可见矿洞')
  }
  let nearestFailed = null
  for (const { p, inward, inside } of mouths) {
    if (clock.expired()) break
    const history = explorationHistory(bot, options)
    history.mouths.push(p)
    if (history.mouths.length > 32) history.mouths.shift()
    const route = { dimension: options.dimension(), entity: bot.entity, points: [start], mouth: p, inward, history }
    // Remember the outside anchor before moving: even an incomplete approach
    // can leave the Bot partway down a ledge.
    caveRoutes.set(bot, route)
    persistRoute(bot, options, route, 'cave')
    try {
      // The approach is part of the attempt's budget. A candidate that cannot be
      // reached inside it is exactly the 089-style tail risk (one approach ate
      // six minutes), and the route anchor above is what lets the next attempt
      // start from wherever this one stopped.
      await confirmedWalk(bot, options, p, clock.walkSeconds(8))
      route.points.push(p)
      // A mouth may be a junction. Remember the other covered openings we
      // can actually see while standing here. These aren't visited cells.
      route.mouthBranches = HORIZONTAL.flatMap(d => [0, -1, 1].map(dy => p.plus(d).offset(0, dy, 0)))
        .filter(q => !q.equals(inside) && !q.equals(start) && hasCaveRoof(bot, q)
          && visibleCaveStance(bot, q, options) && caveEdge(bot, p, q, options) && caveEdge(bot, q, p, options, true))
      caveRoutes.set(bot, route)
      persistRoute(bot, options, route, 'cave')
      if (!safeCell(bot, inside, options)) throw new Error('洞内落脚点已改变')
      // The last step is inside the budget too, but it is exempt from the
      // "give up and search elsewhere" branch: the entrance above is already
      // reached and recorded, so the one-block step in is worth the second it
      // may overrun by. It still cannot be an unbounded walk.
      await confirmedWalk(bot, options, inside, Math.min(4, clock.walkSeconds(4)))
      route.points.push(inside)
      persistRoute(bot, options, route, 'cave')
      sweepEvent('entered', { entrance: p, inside })
      return { operation: 'cave_enter', position: inside, entrance: p, cave_sector: sector, cave_sweep: sweep.index }
    } catch (error) {
      options.assertActive()
      // A failed entry must not keep its in-memory route: that route is not a
      // real cave the Bot entered, and leaving it makes every later cave_enter
      // fail with "已有未退出的矿洞路线" for the rest of the run (round 35).
      caveRoutes.delete(bot)
      forgetRoute(options, 'cave')
      // Classify the failure at the point it happened: an unsound inside cell
      // is "the mouth is unsafe"; a walker that never arrived is "could not get
      // in". Both are site problems, never area problems.
      const unsafe = /落脚点|不安全/.test(String(error?.message || ''))
      const reason = unsafe ? 'mouth_unsafe' : 'entry_failed'
      const distance = Math.round(p.distanceTo(start))
      nearestFailed = nearestFailed === null ? distance : Math.min(nearestFailed, distance)
      options.emit?.({ type: 'survival_cave_entry_failed', entrance: p, reason,
        nearest: distance, detail: String(error?.message || '').slice(0, 80) })
    }
  }
  // Return to the anchor before reporting. A timed-out approach can leave the
  // Bot partway down a ledge with no recorded cave route (a failed entry must
  // not keep one - see above), so the surface cell is the last known-good
  // return point. It is bounded by the same clock and its own failure is
  // swallowed: the classified cave result is the thing the planner acts on.
  if (!actualStep(bot, start)) {
    try { await confirmedWalk(bot, options, start, clock.walkSeconds(8)) } catch (_) { options.assertActive() }
  }
  throw failure(nearestFailed === null ? 'no_mouth' : 'entry_failed', nearestFailed,
    clock.expired()
      ? `本次搜洞超过单次扫描预算（已用 ${Math.round(clock.elapsed() / 1000)} 秒）`
      : nearestFailed === null ? '这一扇区没有安全可达且能进入的可见矿洞' : '洞口不可用或走不进去')
}

const IRON_FACES = new Set(['iron_ore', 'deepslate_iron_ore'])


function hasCaveRoof(bot, feet) {
  // Use the same natural materials as the mouth detector. Requiring stone
  // here made the bot enter a dirt-capped cave and immediately turn back.
  return caveCeiling(bot, feet, INSIDE_ROOF_HEIGHTS) !== null
}

// A steep downward ray can hit a wall block at the *same* Y as the feet.
// Separate the pitch of the scan from the safety decision about its result.
const CAVE_PITCHES = [-82, -74, -66, -52, -38, -24, -12, 0, 12, 24, 38, 52, 66]
function caveIronFaces(bot, options, route, firstYaw = 0, yawCount = 48) {
  const feet = bot.entity.position
  const eye = eyePosition(bot)
  const hits = new Map()
  // Extend only clear rays. A distant face only guides a safe approach.
  for (let i = 0; i < yawCount; i++) {
    const yaw = ((firstYaw + i) % 48) * Math.PI / 24
    for (const degrees of CAVE_PITCHES) {
      const pitch = degrees * Math.PI / 180
      const direction = new Vec3(Math.cos(yaw) * Math.cos(pitch), Math.sin(pitch), Math.sin(yaw) * Math.cos(pitch))
      let hit = opticalHit(bot, eye, direction, CAVE_WALL_NEAR_RANGE)
      if (!hit && options.caveWallRange !== CAVE_WALL_NEAR_RANGE) {
        hit = opticalHit(bot, eye, direction, CAVE_WALL_OPEN_RANGE)
      }
      const p = hit?.position
      if (!p || !IRON_FACES.has(bareBlockName(hit.name)) || route.reported.has(p.toString())
          || options.isForbidden(p) || options.protectedAt(p) || isSupportingBot(feet, p) || protectsTread(route, p)) continue
      hits.set(p.toString(), p)
    }
  }
  return [...hits.values()].sort((a, b) => a.offset(.5, .5, .5).distanceTo(eye) - b.offset(.5, .5, .5).distanceTo(eye))
}

// A moving sighting is a lead, not a dig target. Cast again from the new eye
// to the same face; a vanished block or an intervening wall cancels the lead.
function liveCaveFace(bot, options, route, p) {
  if (!p || route.reported.has(p.toString()) || options.isForbidden(p) || options.protectedAt(p)
      || protectsTread(route, p) || isSupportingBot(bot.entity.position, p)) return false
  const range = options.caveWallRange === CAVE_WALL_NEAR_RANGE ? CAVE_WALL_NEAR_RANGE : CAVE_WALL_OPEN_RANGE
  const hit = opticalTarget(bot, p, range)
  return Boolean(hit && IRON_FACES.has(bareBlockName(hit.name)))
}

// A near optical sighting behind glass is a reason to change stance, not to
// interrupt the same stride repeatedly or send a dig through the glass.
function reachableCaveFace(bot, p, options, eye) {
  // The preceding cave scan already identified this as iron. Revalidate its
  // name and the current interaction route before handing it off to dig.
  return IRON_FACES.has(bareBlockName(bot.blockAt(p)?.name))
    && Boolean(resourceDigAccess(bot, p, options, eye))
}

function visibleCaveStance(bot, p, options) {
  const stance = caveStance(bot, p, options)
  if (!stance) return false
  const eye = eyePosition(bot), foot = p.offset(.5, stance.top - p.y, .5)
  return opticalPointVisible(bot, eye, foot.offset(0, .4, 0)) || opticalPointVisible(bot, eye, foot.offset(0, 1.4, 0))
}

// A skylight in a continuing tunnel is not a dead end. Only bridge a short
// roof gap straight ahead when the onward covered tread and the reversible
// path to it are both in sight. Do not wander out through an open cave mouth.
function resumesCoveredPassage(bot, options, from, gap, untried) {
  const dx = gap.x - from.x, dz = gap.z - from.z
  let frontier = [gap]
  for (let i = 0; i < 2; i++) {
    const next = []
    for (const a of frontier) for (const dy of [0, -1, 1]) {
      const b = a.offset(dx, dy, dz)
      if (!untried(b) || options.terrainMemory?.blocked(bot, a, b) || !caveEdge(bot, a, b, options)
          || !caveEdge(bot, b, a, options, true) || !visibleCaveStance(bot, b, options)) continue
      if (visibleCaveRoof(bot, b, INSIDE_ROOF_HEIGHTS)) return true
      next.push(b)
    }
    frontier = next
  }
  return false
}

// Recompute the lip's dry ramp. Each intermediate arrival must be real; if
// the ramp changed since the outward drop, never try to jump up the cliff.
async function walkCaveRamp(bot, from, lip, options, walkLeg) {
  const ramp = caveReturnPath(bot, from, lip, options)
  if (!ramp) return false
  let prev = from
  for (const cell of ramp) {
    options.assertActive()
    if (!actualStep(bot, prev) || !caveEdge(bot, prev, cell, options, true)) return false
    if (walkLeg) {
      const changed = () => !caveEdge(bot, prev, cell, options, true)
      await walkLeg(bot, prev, [cell], changed, options)
      for (let i = 0; !bot.entity.onGround && i < 8; i++) { options.assertActive(); await options.delay(50) }
    } else await confirmedWalk(bot, options, cell, 3)
    if (!actualStep(bot, cell)) return false
    prev = cell
  }
  return true
}

function caveRisk(bot) {
  if (!mayMine(bot.health)) return 'low_health'
  if (bot.entity.isInLava) return 'lava_near'
  if (bot.entity.isInWater) return 'water_near'
  const feet = bot.entity.position
  if (Object.values(bot.entities || {}).some(e => e?.position?.distanceTo(feet) <= 6
      && (isAttackableHostile(bot, e) || isRetreatThreat(e))
      && clearSight(bot, e.position.offset(0, (e.height || 1) / 2, 0)))) return 'hostile_near'
  return null
}

async function inspectCave(bot, options) {
  const route = liveRoute(bot, options, caveRoutes)
  if (!route) throw new Error('尚未进入有记录的矿洞')
  const limits = resolvedLimits(options.limits), now = options.now || Date.now
  options = { ...options, minimumHealth: Math.max(HEALTH.stopMining, options.minimumHealth ?? 10) }
  const started = now(), deadline = started + 120_000 // yield before the planner's 150 s cancellation
  route.caveDeadline ??= started + 1000 * limits.CAVE_ROUTE_SECONDS
  route.inspected ??= new Set(route.points.map(p => p.toString()))
  const memory = options.terrainMemory || (route.localMemory ??= new TerrainMemory())
  memory.observe(bot)
  route.reported ??= new Set()
  route.inspectionSteps ??= 0 // successful first visits over this route
  const occupied = route.occupiedCave ??= new Map()
  const junctions = route.caveJunctions ??= new Map()
  for (const p of route.points.slice(1)) occupied.set(p.toString(), p) // the outdoor anchor is not a cave shortcut
  if (route.mouthBranches?.length && !junctions.has(route.mouth.toString())) {
    junctions.set(route.mouth.toString(), new Map(route.mouthBranches.map(p => [p.toString(), p])))
  }
  const history = explorationHistory(bot, options)
  for (const p of route.points) history.cave.add(p.toString())
  const previouslyWalked = p => history.stairs.has(p.toString()) || history.cave.has(p.toString())
  const untried = p => !route.inspected.has(p.toString())
  const isOpen = (a, b) => untried(b) && !memory.blocked(bot, a, b, now()) && caveEdge(bot, a, b, options)
  const canReturn = (a, b) => caveEdge(bot, b, a, options, true) || Boolean(caveReturnPath(bot, b, a, options))
  const canRetrace = (a, b) => !memory.blocked(bot, a, b, now()) && caveEdge(bot, a, b, options, true)
  const levelStep = (a, b) => {
    const aTop = caveStance(bot, a, options)?.top, bTop = caveStance(bot, b, options)?.top
    return a.y === b.y && aTop !== undefined && aTop === bTop
  }
  const rememberFork = (from, alternatives) => {
    const p = from.toString()
    if (!alternatives.length) junctions.delete(p)
    else junctions.set(p, new Map(alternatives.map(cell => [cell.toString(), cell])))
  }
  let fresh = 0, oldTreads = 0, backtracks = 0, failures = 0, samples = 0, scanYaw = 0, lead = null
  let legs = 0, repeated = 0, junctionTransfers = 0, junctionSteps = 0, junctionMs = 0
  const walkLeg = options.walkCaveLeg || (bot.pathfinder?.goto && bot.on ? walkCaveLeg : null)
  const result = (target = null, canContinue = false, reason = null) => {
    const receipt = { operation: 'cave_inspect', position: bot.entity.position.floored(), target,
      can_continue: canContinue, new_cells: fresh, route_new_cells: route.inspectionSteps,
      backtrack_steps: backtracks, old_tread_cells: oldTreads, failed_edges: failures, moving_samples: samples,
      movement_legs: legs, repeated_cells: repeated, junction_transfers: junctionTransfers,
      junction_steps: junctionSteps, junction_ms: junctionMs,
      ...(reason ? { stop_reason: reason } : {}) }
    options.emit?.({ ...receipt, type: 'survival_cave_inspected' })
    return receipt
  }
  const returnTimeLow = () => {
    // Include the approach from the outdoor anchor. Leave margin for replans;
    // the independently scheduled cave_exit has a 180 s budget of its own.
    const cells = route.points.length + (route.mouth?.distanceTo(route.points[0]) || 0)
    const reserve = 5000 + cells * 750
    return reserve >= Math.min(180_000, route.caveDeadline - now())
  }
  const noteSight = (point, reachable, moving = false) => {
    if (!point || route.firstIronSeen) return
    route.firstIronSeen = true
    options.emit?.({ type: 'survival_cave_iron_seen', position: bot.entity.position.floored(), target: point,
      reachable, moving })
  }
  for (;;) {
    options.assertActive()
    const risk = caveRisk(bot)
    if (risk) return result(null, false, risk)
    if (returnTimeLow()) return result(null, false, 'return_time')
    if (!actualStep(bot, route.points.at(-1)) || !caveStance(bot, route.points.at(-1), options)) {
      return result(null, false, 'off_return_route')
    }
    const feet = bot.entity.position.floored()
    // Recheck the neighbours of an actual opening before paying for another
    // full scan. Skip protected treads during selection, not just after it.
    const protectedTread = p => protectsTread(route, p)
    const neighbor = visibleVeinNeighbor(bot, options, route.reported, protectedTread)
    const veinLead = !neighbor && visibleVeinNeighbor(bot, options, route.reported, protectedTread, true)
    const swept = neighbor ? [] : caveIronFaces(bot, options, route)
    const faces = veinLead ? [veinLead, ...swept.filter(p => !p.equals(veinLead))] : swept
    const wall = faces.filter(p => p.y >= feet.y)
    if (!neighbor && lead && lead.y >= feet.y && liveCaveFace(bot, options, route, lead)
        && !wall.some(p => p.equals(lead))) wall.unshift(lead)
    const ore = neighbor || wall.find(p => reachableCaveFace(bot, p, options))
    noteSight(ore || wall[0], Boolean(ore))
    if (ore) {
      route.reported.add(ore.toString())
      await bot.lookAt?.(ore.offset(.5, .5, .5))
      return result(ore, route.inspectionSteps < limits.CAVE_INSPECTION_LIMIT, 'iron_visible')
    }
    if (route.inspectionSteps >= limits.CAVE_INSPECTION_LIMIT) return result(null, false, 'route_capacity')
    const face = wall[0]
    // Keep walking in the direction of the last confirmed stride, not the
    // entrance's original compass bearing (which is wrong after a bend).
    const prev = route.points.at(-2)
    const forward = prev ? feet.minus(prev) : route.inward
    const alignment = p => (p.x - feet.x) * forward.x + (p.z - feet.z) * forward.z
    const depths = [0, -1, 1, ...Array.from({ length: maxDryDrop(bot.health, options.minimumHealth) - 1 }, (_, i) => -2 - i)]
    const nearby = HORIZONTAL
      .flatMap(d => depths.map(dy => feet.plus(d).offset(0, dy, 0)))
      .filter(p => !route.inspected.has(p.toString()) && !memory.blocked(bot, feet, p, now())
        && caveEdge(bot, feet, p, options) && visibleCaveStance(bot, p, options)
        && (caveEdge(bot, p, feet, options, true) || caveReturnPath(bot, p, feet, options)))
    // Prefer a short verified stand with a clear interaction ray over walking
    // straight towards an ore on the other side of glass. This is a proposed
    // stance only: re-cast from the real player's eyes after actually landing.
    const workable = new Set()
    if (face) for (const p of nearby) {
      const stand = caveStance(bot, p, options)
      const eye = p.offset(.5, stand.top - p.y + (bot.entity.eyeHeight || 1.62), .5)
      if (!protectsTreadPoint(p, face) && reachableCaveFace(bot, face, options, eye)) workable.add(p.toString())
    }
    const choices = nearby.filter(p => workable.has(p.toString()) || hasCaveRoof(bot, p)
      || (face && p.distanceTo(face) < feet.distanceTo(face))
      || (alignment(p) > 0 && resumesCoveredPassage(bot, options, feet, p, q => !route.inspected.has(q.toString()))))
    const fromStand = p => workable.has(p.toString())
    const previews = new Map(), visibleSteps = new Map()
    const seeLevel = (a, b) => {
      const k = `${a}>${b}`
      if (!visibleSteps.has(k)) visibleSteps.set(k, hasCaveRoof(bot, b) && levelStep(a, b)
        && caveEdge(bot, a, b, options) && canRetrace(b, a) && visibleCaveStance(bot, b, options))
      return visibleSteps.get(k)
    }
    if (!face && choices.length > 1) for (const p of choices) {
      previews.set(p, passagePreview(feet, p, seeLevel, untried))
    }
    choices.sort((a, b) => Number(fromStand(b)) - Number(fromStand(a))
      || (face ? a.distanceTo(face) - b.distanceTo(face) : 0)
      || Number(previouslyWalked(a)) - Number(previouslyWalked(b))
      || memory.visits(bot, a) - memory.visits(bot, b)
      || Number(previews.get(b)?.passage ?? false) - Number(previews.get(a)?.passage ?? false)
      || (previews.get(b)?.length ?? 0) - (previews.get(a)?.length ?? 0) || alignment(b) - alignment(a))
    // Lower ore guides a dry descent, never an attack through the ledge.
    const downhill = actualStep(bot, feet) ? nearby.filter(p => p.y < feet.y) : []
    let lowerHint, lowerStep
    if (downhill.length && !choices.some(p => face && p.distanceTo(face) < feet.distanceTo(face))) {
      const hints = faces.filter(p => p.y < feet.y)
      if (lead && lead.y < feet.y && liveCaveFace(bot, options, route, lead) && !hints.some(p => p.equals(lead))) hints.unshift(lead)
      for (const hint of hints) {
        noteSight(hint, false)
        const steps = downhill.filter(p => !protectsTreadPoint(p, hint) && p.distanceTo(hint) < feet.distanceTo(hint))
        if (!steps.length) continue
        lowerHint = hint
        lowerStep = steps.sort((a, b) => a.distanceTo(hint) - b.distanceTo(hint))[0]
        break
      }
    }
    const next = lowerStep || choices[0]
    rememberFork(feet, [...new Map([...(lowerStep ? [lowerStep] : []), ...choices]
      .map(p => [p.toString(), p])).values()])
    if (fresh >= limits.CAVE_STEP_LIMIT || now() >= deadline) return result(null, true, 'round_budget')
    // Use the shortest dry path through grounded, known cells, not the order
    // in which those cells were discovered. The recorded exit route remains
    // available even if a shortcut becomes invalid or a drop needs a ramp.
    const transfer = next ? [] : routeToCaveFrontier(feet, occupied, junctions,
      (a, b) => canRetrace(a, b) && canRetrace(b, a),
      (a, b) => isOpen(a, b) && hasCaveRoof(bot, b) && canReturn(a, b))
    const back = route.points.length > 3 ? prev : null
    if (!next && !transfer.length) {
      if (back && !caveEdge(bot, feet, back, options, true)) {
        if (!await walkCaveRamp(bot, feet, back, options, walkLeg)) return result(null, false, 'return_path_changed')
        route.points.pop(); backtracks++; persistRoute(bot, options, route, 'cave')
        continue
      }
      return result(null, false, failures ? 'blocked_edges' : 'no_safe_frontier')
    }
    const destination = next || transfer[0]
    if (!destination || !caveStance(bot, destination, options)) {
      return result(null, false, failures ? 'blocked_edges' : 'no_safe_frontier')
    }
    if (!next && !caveEdge(bot, feet, destination, options, true)) {
      if (!await walkCaveRamp(bot, feet, destination, options, walkLeg)) return result(null, false, 'return_path_changed')
      route.points.pop(); backtracks++; persistRoute(bot, options, route, 'cave')
      continue
    }
    if (lowerStep) options.emit?.({ type: 'survival_cave_downhill_iron_hint', from: feet, to: lowerStep, target: lowerHint })

    const cells = [destination]
    if (walkLeg && levelStep(feet, destination)) {
      if (transfer.length) {
        for (const p of transfer.slice(1, 8)) {
          if (!levelStep(cells.at(-1), p)) break
          cells.push(p)
        }
      } else if (next) {
        const count = Math.min(8, limits.CAVE_STEP_LIMIT - fresh, limits.CAVE_INSPECTION_LIMIT - route.inspectionSteps)
        let from = feet, turned = false
        const canBatch = (a, b) => untried(b) && !cells.some(p => p.equals(b))
          && !memory.blocked(bot, a, b, now()) && !previouslyWalked(b) && !memory.visits(bot, b)
          && (!face || b.distanceTo(face) < a.distanceTo(face)) && seeLevel(a, b)
        while (cells.length < count) {
          const at = cells.at(-1), dir = at.minus(from), straight = at.plus(dir)
          if (canBatch(at, straight)) cells.push(straight)
          else if (!turned && !face) {
            const bends = [at.offset(dir.z, 0, -dir.x), at.offset(-dir.z, 0, dir.x)].filter(p => canBatch(at, p))
            if (bends.length !== 1) break
            cells.push(bends[0]); turned = true
          } else break
          from = at
        }
      } else if (back) {
        for (const p of route.points.slice(Math.max(2, route.points.length - 9), -2).reverse()) {
          if (!levelStep(cells.at(-1), p) || !canRetrace(cells.at(-1), p) || !visibleCaveStance(bot, p, options)) break
          cells.push(p)
        }
      }
    }
    // Snapshot before movement: the physics listener may have already recorded
    // this tick's new cell by the time we get its grounded confirmation.
    const knownBefore = new Set(cells.filter(p => previouslyWalked(p) || memory.visits(bot, p) > 0).map(p => p.toString()))
    const shortcut = transfer.length > 0, transferStarted = now()
    let landed = 0, stop = null
    const recordLanding = () => {
      const p = cells[landed]
      if (!p || !actualStep(bot, p) || !caveStance(bot, p, options)) return
      landed++
      if (!next || knownBefore.has(p.toString())) repeated++
      if (!options.terrainMemory) memory.observe(bot) // embedded walker without the runtime tick listener
      occupied.set(p.toString(), p)
      const prior = route.points.findIndex(q => q.equals(p))
      if (prior > 0) route.points.length = prior + 1
      else route.points.push(p) // includes a verified cross-link to the return route
      if (next) {
        if (!route.inspected.has(p.toString())) {
          route.inspected.add(p.toString())
          if (!knownBefore.has(p.toString())) { fresh++; route.inspectionSteps++ }
          else if (history.stairs.has(p.toString())) oldTreads++
          history.cave.add(p.toString())
        }
        if (landed < cells.length) {
          // Capture forks seen from the real eye even when the current leg
          // walks past them; future candidate cells alone are not breadcrumbs.
          const onward = cells[landed]
          const branches = HORIZONTAL.flatMap(d => depths.map(dy => p.plus(d).offset(0, dy, 0)))
            .filter(q => !q.equals(onward) && untried(q) && hasCaveRoof(bot, q) && isOpen(p, q)
              && visibleCaveStance(bot, q, options) && canReturn(p, q))
          rememberFork(p, branches)
        }
      } else backtracks++
      persistRoute(bot, options, route, 'cave')
    }
    let lastScanPose = bot.entity.position.clone()
    const observe = () => {
      options.assertActive()
      recordLanding()
      const here = bot.entity.position.floored(), last = route.points.at(-1), ahead = cells[landed]
      const inColumn = p => p && here.x === p.x && here.z === p.z
        && here.y >= Math.min(last.y, ahead?.y ?? last.y) && here.y <= Math.max(last.y, ahead?.y ?? last.y) + 2
      stop ||= caveRisk(bot)
      if (!stop && !inColumn(last) && !inColumn(ahead)) stop = 'off_return_route'
      if (!stop && (!caveStance(bot, last, options)
          || route.points.length > 1 && !caveStance(bot, route.points.at(-2), options))) stop = 'return_path_changed'
      if (!stop && cells.slice(landed, landed + 2).some((p, i) => {
        const from = i ? cells[landed] : last
        return !caveEdge(bot, from, p, options, !next) || (next && !canReturn(from, p))
          || (shortcut && (!canRetrace(from, p) || !canRetrace(p, from)))
      })) stop = 'unsafe_ahead'
      if (!stop && returnTimeLow()) stop = 'return_time'
      if (!stop && now() >= deadline) stop = 'round_budget'
      if (stop) return true
      // Spread the scan over physics ticks; never turn the head or take movement
      // control from the navigator. Rotate even in a long, straight tunnel.
      const moving = bot.entity.position.distanceTo(lastScanPose) > .001
      lastScanPose = bot.entity.position.clone()
      if (!moving) return false // hazards were checked above; turning in place adds no view of the terrain
      samples++
      const seenFaces = caveIronFaces(bot, options, route, scanYaw, 4)
      scanYaw = (scanYaw + 4) % 48
      // A nearby unclickable sighting must not mask a reachable foot-level
      // face in the same scan slice. Lower ore is a lead, not a midair dig.
      const reachable = seenFaces.find(p => p.y >= here.y && reachableCaveFace(bot, p, options))
      const seen = reachable || seenFaces.find(p => p.y >= here.y) || seenFaces[0]
      if (seen) {
        const near = Boolean(reachable)
        noteSight(seen, near, moving)
        const newHeading = !seen.equals(face || feet) && !seen.equals(lead || feet)
          && cells.at(-1).distanceTo(seen) >= here.distanceTo(seen)
        lead = seen
        if ((near || newHeading) && actualStep(bot, last) && liveCaveFace(bot, options, route, seen)) stop = 'reobserve'
      }
      return Boolean(stop)
    }
    let error = null
    legs++
    try {
      if (walkLeg) {
        await walkLeg(bot, feet, cells, observe, options)
        // A just-reached step up/down can be airborne on goal_reached.
        for (let i = 0; !stop && !bot.entity.onGround && i < 8; i++) {
          await options.delay(50)
          observe()
        }
      } else {
        await confirmedWalk(bot, options, destination, 3, undefined, observe)
      }
    } catch (e) { options.assertActive(); error = e }
    options.assertActive()
    recordLanding()
    if (shortcut) {
      const elapsed = Math.max(0, Math.round(now() - transferStarted))
      junctionTransfers++; junctionSteps += landed; junctionMs += elapsed
      options.emit?.({ type: 'survival_cave_junction_transfer', from: feet, to: transfer.at(-1),
        position: bot.entity.position.floored(), steps: landed, elapsed_ms: elapsed,
        reached: landed === transfer.length, ...(stop ? { stop_reason: stop } : {}) })
    }
    if (stop && stop !== 'reobserve') return result(null, stop === 'round_budget', stop)
    if (!actualStep(bot, route.points.at(-1))) return result(null, false, 'off_return_route')
    if (stop === 'reobserve' || landed === cells.length) continue
    // Refuse only this directed edge. A later branch can still approach the
    // same cell from elsewhere; a failed destination is never a breadcrumb.
    const from = route.points.at(-1), to = cells[landed]
    failures++
    memory.fail(bot, from, to, now())
    options.emit?.({ type: 'survival_cave_edge_failed', from, to, position: bot.entity.position.clone(),
      code: error?.code || 'unconfirmed_landing', detail: String(error?.message || '').slice(0, 160) })
    if (!next || failures >= 8) return result(null, false, 'blocked_edges')
  }
}

function surveyTerrain(bot, position, seek) {
  if (!MINERAL_SURVEYS.has(seek)) return 0
  const floor = bot.blockAt(position.offset(0, -1, 0))
  // A visible stone ceiling marks a natural opening worth checking for ore.
  const cave = seek === 'iron_ore' && visibleStoneRoof(bot, position)
  // Canopies remain usable as stepping stones when the Bot starts in one,
  // but continuing across leaves is rarely productive when looking for ore.
  let score = (cave ? 16 : 0) + (EXPOSED_ROCK.test(floor?.name || '') ? 16 : /_leaves$/.test(floor?.name || '') ? -18 : 0)
  // A dry walking cell can still be useless for finding stone. On a sandy
  // coast, prefer sites where the next staircase would have a solid tread.
  // Keep sand walkable and keep visible rock hints; either may lead us out.
  if (seek === 'stone' && sandboundSite(bot, position)) score -= 36
  for (const [dx, dz] of [[2, 0], [-2, 0], [0, 2], [0, -2]]) {
    for (const dy of [-1, 0, 1, 2]) {
      const p = position.offset(dx, dy, dz)
      const name = bot.blockAt(p)?.name
      if (name && EXPOSED_ROCK.test(name) && clearSight(bot, p.offset(.5, .5, .5))) {
        // Match through the same table the scans use: `deepslate_${seek}` only
        // spells a real block for iron/coal, and a hardcoded string cannot know
        // that. `wanted` is the identical list `visibleNearbyMineral` scans.
        score += (MINERAL_BLOCKS[seek] || []).includes(name) ? 20 : 3
        break
      }
    }
  }
  return score
}

function assertDrySurveyPosition(bot) {
  const position = bot.entity.position.floored()
  if (!bot.entity.isInWater && !bot.entity.isInLava && !terrainLiquid(bot.blockAt(position))
      && !terrainLiquid(bot.blockAt(position.offset(0, 1, 0)))) return
  const error = new Error(`地形观察停止：当前位置涉水或有流体危险 (${position.x}, ${position.y}, ${position.z})`)
  error.terminal_hazard = 'unsafe_survey_liquid'
  error.terrain_position = position
  throw error
}

async function digPassage(bot, options, start, headings) {
  if (!safeCell(bot, start, options, false) || !mayMine(bot.health)) return null
  for (const heading of headings) {
    const step = start.plus(heading)
    const cells = [step.offset(0, 1, 0), step]
    const solidFloor = () => {
      const floor = step.offset(0, -1, 0)
      const support = terrainCell(bot.blockAt(floor), options.awarenessAt?.(floor))
      return !options.isForbidden(floor) && support.support && support.fullHeight && !support.falling
    }
    const soil = q => /^(?:grass_block|dirt|coarse_dirt|rooted_dirt)$/.test(bot.blockAt(q)?.name || '')
    const clear = q => terrainCell(bot.blockAt(q), options.awarenessAt?.(q)).clear
    const cut = cells.filter(q => !clear(q))
    if (!cut.length || !solidFloor() || !cut.every(q => soil(q) && stairCutAllowed(bot, q, options, false))) continue
    // Commit to at most one direction, even if the first opening fails.
    for (const q of cut) {
      const recheck = () => actualStep(bot, start) && mayMine(bot.health) && solidFloor()
        && soil(q) && stairCutAllowed(bot, q, options)
      if (!recheck()) return null
      try { await options.digSoil(q, recheck) } catch (_) { options.assertActive(); return null }
    }
    if (!safeCell(bot, step, options, false)) return null
    try { await confirmedWalk(bot, options, step, 3, 1) } catch (_) { options.assertActive(); return null }
    return safeCell(bot, step, options, false) ? { step, heading, cuts: cut, return_anchor: start } : null
  }
  return null
}

// A single supported fill can connect two same-height dry banks. Never
// build a tower, bridge over fluid, or spend stone reserved for progression.
async function scaffoldPassage(bot, options, start, goal) {
  if (!options.placeSurveySupport || !actualStep(bot, start) || !mayMine(bot.health)
      || options.dimension() !== 'minecraft:overworld') return null
  if (!options.inventoryDegraded && !bot.inventory?.items?.().some(item => item.name === 'dirt' && item.count > 0)) return null
  const qualifies = q => !options.isForbidden(q) && !options.protectedAt?.(q)
  const dryAir = q => qualifies(q) && /^(?:air|cave_air|void_air)$/.test(bot.blockAt(q)?.name || '')
    && terrainCell(bot.blockAt(q), options.awarenessAt?.(q)).clear
  const here = (p, dy) => p.offset(0, dy, 0)
  for (const dir of HORIZONTAL) {
    const gap = start.plus(dir)
    const landing = gap.plus(dir)
    if (landing.distanceTo(goal) >= start.distanceTo(goal)) continue
    const fill = here(gap, -1)
    const base = here(gap, -2)
    const recheck = () => {
      const support = terrainCell(bot.blockAt(base), options.awarenessAt?.(base))
      return actualStep(bot, start) && mayMine(bot.health) && safeCell(bot, start, options, false)
        && safeCell(bot, landing, options, false) && qualifies(base) && support.support && support.fullHeight
        && !support.falling && [fill, gap, here(gap, 1)].every(dryAir)
        && !Object.values(bot.entities || {}).some(entity => entity !== bot.entity && entity.position
          && Math.abs(entity.position.x - (fill.x + .5)) < .85
          && Math.abs(entity.position.z - (fill.z + .5)) < .85
          && entity.position.y >= fill.y - 1 && entity.position.y < fill.y + 2)
    }
    if (!recheck()) continue
    try {
      // This action selects an existing dirt stack (on the server for
      // degraded inventory), rechecks before the packet, and awaits the block.
      await options.placeSurveySupport(fill, recheck)
      options.assertActive()
      if (!safeCell(bot, gap, options, false) || bot.blockAt(fill)?.name !== 'dirt'
          || !safeCell(bot, landing, options, false)) return null
      await confirmedWalk(bot, options, landing, 3)
    } catch (_) { options.assertActive(); return null }
    if (!safeCell(bot, landing, options, false) || !safeCell(bot, gap, options, false)
        || !safeCell(bot, start, options, false)) return null
    options.emit?.({ type: 'survival_scaffold_crossing', route_mode: 'scaffold', position: landing,
      placed: fill, item: 'minecraft:dirt', count: 1, return_anchor: start })
    return landing
  }
  return null
}

async function explore(bot, options, heading = null, seek = null, useLegacyApproach = true) {
  const initialHealth = bot.health
  const assertSurveySafe = () => {
    if (useLegacyApproach) return
    assertDrySurveyPosition(bot)
    if (Number.isFinite(initialHealth) && (bot.health < (options.minimumHealth ?? 10) || initialHealth - bot.health > 4)) {
      const error = new Error('地形观察已达到伤害上限，停止移动')
      error.terminal_hazard = 'survey_damage_limit'
      error.terrain_position = bot.entity.position.floored()
      throw error
    }
  }
  assertSurveySafe()
  const position = bot.entity.position.floored()
  const dimension = options.dimension()
  // Keep survey failures separate from persisted stair/cave routes. The Bot
  // owns this memory, while world + run + dimension isolate reconnects and
  // dimension changes.
  const scope = !useLegacyApproach ? routeScope(options, 'survey') : null
  const scopeKey = JSON.stringify([scope?.world ?? null, scope?.run ?? null, dimension])
  let routeState = useLegacyApproach ? null : failedSurveyRoutes.get(bot)
  if (!useLegacyApproach && (!routeState || routeState.key !== scopeKey)) {
    routeState = { key: scopeKey, routes: [], remoteRetryAt: 0 }
    failedSurveyRoutes.set(bot, routeState)
  }
  if (!useLegacyApproach) {
    routeState.routes = routeState.routes.filter(record =>
      record.dimension === dimension && performance.now() < record.retryAt)
  }
  const routeFailures = useLegacyApproach ? [] : routeState.routes
  // A remote failure discovered in this survey is consumed by local recovery
  // in the current survey and remains active for the next survey call. The
  // following survey may clear it only after an exact local foothold actually
  // changes position.
  const recoveryAtStart = !useLegacyApproach && seek === 'iron_ore'
    && routeState.remoteRetryAt > performance.now()
  const avoidFailedGoal = (p, from = bot.entity.position) => routeFailures.some(record =>
    record.from.distanceTo(from) <= 12 && record.target.distanceTo(p) <= 3)
  const visits = lastVisits.get(bot) || new Map()
  lastVisits.set(bot, visits)
  const cellKey = p => `${dimension}:${p.x >> 2},${p.y >> 2},${p.z >> 2}`
  // A trip to a workstation or a drop leaves tracks too, even if it wasn't a survey.
  const walkedPenalty = p => 8 * Math.min(3, options.terrainMemory?.visits(bot, p) || 0)
  const rememberVisit = p => {
    const key = cellKey(p)
    visits.delete(key)
    visits.set(key, { dimension, position: p })
    while (visits.size > 96) visits.delete(visits.keys().next().value)
  }
  const coveredIron = seek === 'iron_ore' && !useLegacyApproach ? new Set(visits.keys()) : null
  rememberVisit(position)
  spottedCaves.delete(bot)
  spottedMinerals.delete(bot)
  let lastScanFrom = position
  // Gate on the shared table, not on a hardcoded pair: `coal_ore` is a legal
  // survey target and its row exists in MINERAL_BLOCKS, but listing only iron
  // and stone here meant a coal survey never ran the mineral scan at all.
  const scanForMinerals = MINERAL_SURVEYS.has(seek)
  const scanForWood = seek === 'wood'
  const relocateStone = seek === 'stone' && !useLegacyApproach
  const alreadyReachable = (scanForMinerals && !relocateStone) || scanForWood ? visibleNearbyMineral(bot, options, seek) : null
  // For a stone relocation, the planner has already declined to mine from this
  // stance. Round 220 kept returning the same sighting without taking a step.
  let spotilable = scanForMinerals && !relocateStone ? visibleExposedOre(bot, options, seek) : null
  let spotted = null
  let caveCheckAt = position
  let spottedEntrance = null
  // Already looking at a bare ore face at the start of the walk: there is
  // nothing to survey, the next plan is its dig.
  if (scanForMinerals && !relocateStone && (alreadyReachable || spotilable)) {
    const face = alreadyReachable || spotilable
    spottedMinerals.set(bot, { position, target: face, target_name: bot.blockAt(face)?.name || seek,
      distance: Math.round(face.distanceTo(position)) })
    options.emit?.({ type: 'survival_resource_spotted', seek, position, target: face,
      visible_only: !alreadyReachable })
    return position
  }
  const observeProgress = scanForMinerals || scanForWood ? () => {
    const current = bot.entity.position.floored()
    if (current.equals(lastScanFrom) || !bot.entity.onGround) return false
    rememberVisit(current)
    lastScanFrom = current
    if (relocateStone && Math.abs(current.x - position.x) + Math.abs(current.z - position.z) <= 2) return false
    spotted = visibleNearbyMineral(bot, options, seek, alreadyReachable)
    if (scanForWood) return spotted !== null
    if (!spotted) spotilable = visibleExposedOre(bot, options, seek) || spotilable
    // Seeing a safe mouth is a reason to stop walking and enter, in both the
    // segmented survey and the ordinary explore walk.
    if (!spotted && !spotilable && seek === 'iron_ore' && bot.entity.onGround
        && current.distanceTo(caveCheckAt) >= 4) {
      caveCheckAt = current
      const mouths = caveMouths(bot, options, useLegacyApproach ? [2, 3, 4, 5] : [2, 3, 4, 5, 7, 10, 14])
      spottedEntrance = mouths[0]?.p || null
      // A roof in view whose mouth was *not* accepted is the miss this recall
      // exists for: remember the bearing so a later survey looks from closer.
      if (!spottedEntrance) noteSuspiciousRoof(bot, options, current, mouths)
    }
    return spotted !== null || spotilable !== null || spottedEntrance !== null
  } : undefined
  const recent = [...visits.values()].filter(visit => visit.dimension === dimension)
  const candidates = []
  const hints = seek === 'wood' || MINERAL_SURVEYS.has(seek) ? visibleResourceHints(bot, options, seek) : []
  const lookingForNewWood = scanForWood && !useLegacyApproach && hints.length === 0
  let woodFrontier = lookingForNewWood ? woodSurveyFrontiers.get(bot) : null
  if (lookingForNewWood && (!woodFrontier || woodFrontier.dimension !== dimension || position.distanceTo(woodFrontier.last) > 8)) {
    woodFrontier = { dimension, origin: position, last: position }
    woodSurveyFrontiers.set(bot, woodFrontier)
  } else if (!woodFrontier) woodSurveyFrontiers.delete(bot)
  const woodCoverage = p => {
    if (!woodFrontier) return 0
    const { origin } = woodFrontier
    // In open ground without tree cues, cover new ground instead of choosing
    // another long chord inside the same treeless area. This is a preference,
    // not a restriction: a visible tree or a terrain barrier can turn us.
    const outward = Math.hypot(p.x - origin.x, p.z - origin.z)
      - Math.hypot(position.x - origin.x, position.z - origin.z)
    let known = 0
    for (const fraction of [.35, .65, 1]) {
      const x = position.x + (p.x - position.x) * fraction
      const z = position.z + (p.z - position.z) * fraction
      if (recent.some(visit => Math.hypot(x - visit.position.x, z - visit.position.z) < 7)) known++
    }
    return outward * .85 - known * 9
  }
  if (seek === 'stone' && useLegacyApproach) {
    const surveys = (stoneSurveyCounts.get(bot) || 0) + 1
    stoneSurveyCounts.set(bot, surveys)
    // Distant rock can remain visible across several surveys without a usable
    // approach. Give the local staircase a chance before walking another loop.
    if (!hints.length || surveys % 3 === 0) {
      const opened = await soilStaircase(bot, options)
      if (opened) return opened.position
    }
  }
  const verticalBands = [[0, 1, -1, 2, -2, 3, -3]]
  // Probe visible lower ground when seeking minerals. This only changes goal
  // selection: the regular navigator still decides how to reach each goal.
  if (MINERAL_SURVEYS.has(seek)) verticalBands.push([-4, -5, -6, -7, -8, -9, -10, -11, -12])
  const distances = seek === 'stone' && sandboundSite(bot, position) ? [5, 8, 12, 15, 21] : [5, 8, 12, 15]
  if (!useLegacyApproach && !hints.some(hint => hint.target)) distances.push(24, 32, 48)
  for (const r of distances) for (let i = 0; i < 16; i++) {
    const theta = i * Math.PI / 8
    const dx = Math.cos(theta), dz = Math.sin(theta)
    for (const band of verticalBands) for (const vertical of band) {
      const p = position.offset(Math.round(r * dx), vertical, Math.round(r * dz))
      if (!safeCell(bot, p, options)) continue
      const key = cellKey(p)
      const lower = vertical < -3
      // Penalize the whole recently surveyed area, not only the exact cell.
      // The latter lets successive walks oscillate between adjacent cells.
      const nearest = Math.min(...recent.map(visit => Math.hypot(p.x - visit.position.x, p.z - visit.position.z)))
      candidates.push({ p, key, lower, score: (visits.has(key) ? -120 : 0) + r - Math.min(12, Math.abs(vertical) * 2)
        - walkedPenalty(p) - Math.max(0, 12 - nearest) * 5 + surveyTerrain(bot, p, seek) + resourceApproach(position, p, hints, seek)
        + woodCoverage(p) + (heading ? heading.x * dx * 22 + heading.z * dz * 22 : 0) })
      break
    }
  }
  const ranked = candidates.filter(candidate => !avoidFailedGoal(candidate.p)).sort((a, b) => b.score - a.score)
  // The rules above decide which cells are legal and reachable. Only the order
  // of the top slice is offered to the learned scorer, and only when the scorer
  // is explicitly enabled and healthy; otherwise the rule order stands.
  const reranked = rerankCandidateCells(bot, position, ranked, options, seek, visits, heading)
  const attempts = reranked.slice(0, 4)
  let frontiers = null
  if (seek === 'iron_ore') {
    frontiers = caveFrontiers.get(bot) || new Map()
    caveFrontiers.set(bot, frontiers)
    // Remember only openings that were actually in view, not empty voxels
    // hidden inside a chunk. A recalled entrance is a navigation goal only.
    const remembered = [...frontiers.values()]
      .filter(candidate => candidate.dimension === dimension && candidate.p.distanceTo(position) <= 32
        && candidate.p.distanceTo(position) >= 3 && !visits.has(candidate.key)
        && safeCell(bot, candidate.p, options, false) && !avoidFailedGoal(candidate.p))
      .sort((a, b) => b.score - a.score)[0]
    for (const candidate of ranked.slice(0, 12)) {
      if (visits.has(candidate.key) || !visibleStoneRoof(bot, candidate.p)) continue
      frontiers.set(candidate.key, { ...candidate, dimension, exact: true })
    }
    while (frontiers.size > 24) frontiers.delete(frontiers.keys().next().value)
    if (remembered && !attempts.some(candidate => candidate.key === remembered.key)
        && !hints.some(hint => hint.target)) attempts.splice(1, 0, remembered)
  }
  const local = ranked.find(candidate => !candidate.lower)
  if (local && attempts.every(candidate => candidate.lower)) attempts[attempts.length - 1] = local
  // A roof seen but never looked inside is a survey that learned nothing. Walk
  // toward that bearing once (bounded) instead of scanning the same spot again.
  // It goes first because the ordinary candidates are exactly the cells the
  // previous walk already covered, and revisiting them is the 8-of-11 miss.
  if (seek === 'iron_ore') {
    const recall = caveRecallTarget(bot, options, visits, avoidFailedGoal)
    if (recall && !attempts.some(candidate => candidate.p.equals(recall))) {
      attempts.unshift({ p: recall, key: cellKey(recall), exact: false, recall: true,
        score: 1 + surveyTerrain(bot, recall, seek) })
    }
    noteSuspiciousRoof(bot, options, position, caveMouths(bot, options, [2, 3, 4, 5]))
  }
  const nearby = []
  if (seek === 'iron_ore' || attempts.length === 0 || routeFailures.some(record => record.from.distanceTo(position) <= 12)) {
    for (const r of [1, 2, 3, 4]) for (const direction of HORIZONTAL) for (const dy of [0, 1, -1, 2, -2]) {
      const p = position.plus(direction.scaled(r)).offset(0, dy, 0)
      if (!safeCell(bot, p, options) || (!recoveryAtStart && avoidFailedGoal(p))) continue
      const key = cellKey(p)
      const nearest = Math.min(...recent.map(visit => Math.hypot(p.x - visit.position.x, p.z - visit.position.z)))
      nearby.push({ p, key, exact: true, score: r - Math.abs(dy) + Math.min(12, nearest) * 3
        + surveyTerrain(bot, p, seek) + resourceApproach(position, p, hints, seek) - walkedPenalty(p) - (visits.has(key) ? 24 : 0) })
      break
    }
    nearby.sort((a, b) => b.score - a.score)
  }
  const fromCanopy = CANOPY_SUPPORT.test(bot.blockAt(position.offset(0, -1, 0))?.name || '')
  if (!useLegacyApproach && scanForWood && fromCanopy && !alreadyReachable) {
    const exposed = await uncoverCanopyLog(bot, options, position)
    assertSurveySafe()
    if (exposed) {
      spottedMinerals.set(bot, { position, target: exposed, target_name: bot.blockAt(exposed)?.name })
      return position
    }
  }
  const canopyDrop = scanForWood && fromCanopy && !alreadyReachable
    && routeFailures.some(record => record.from.distanceTo(position) <= 8)
  if (!useLegacyApproach && (seek === 'iron_ore' || canopyDrop) && bot.entity.onGround) {
    // The scan used to start at depth 4, so a legal three-block drop (the first
    // depth vanilla charges a single health point for) was never considered even
    // though `validDrop` accepts it. Start at the *smallest* legal drop so the
    // search covers exactly what the safety rule permits.
    const drops = []
    const dropFloor = minimumDropDepth(options)
    const dropCeiling = terrainDropLimit(bot.health, options.minimumHealth)
    for (const direction of HORIZONTAL) for (let depth = dropFloor; depth <= dropCeiling; depth++) {
      const p = position.plus(direction).offset(0, -depth, 0)
      if (!validDrop(bot, { ...options, canopyDrop }, position, p) || visits.has(cellKey(p))) continue
      const cover = CANOPY_SUPPORT.test(bot.blockAt(p.offset(0, -1, 0))?.name || '')
      const score = canopyDrop ? (cover ? 4 : 12) : surveyTerrain(bot, p, seek) + resourceApproach(position, p, hints, seek)
      if (score > 0) drops.push({ p, score: score - (depth - dropFloor) * 2 })
    }
    const drop = drops.sort((a, b) => b.score - a.score)[0]
    if (drop) {
      try {
        await confirmedWalk(bot, options, drop.p, 5, { from: position, to: drop.p, ...(canopyDrop && { canopyDrop: true }) })
        assertSurveySafe()
        rememberVisit(drop.p)
        options.emit?.({ type: 'survival_controlled_drop', position: drop.p, depth: position.y - drop.p.y })
        return drop.p
      } catch (error) { options.assertActive(); assertSurveySafe() }
    }
  }
  let choices = [...attempts, ...nearby.slice(0, 3)]
  // A remote failure from the previous survey enters a local recovery phase.
  // Use only fresh nearby footholds for this call; this prevents the planner
  // from immediately selecting a different stale long-range target.
  const localRecovery = recoveryAtStart ? nearby.filter(candidate => !visits.has(candidate.key)) : []
  if (recoveryAtStart) choices = localRecovery
  const surveyChoices = choices
  // On a canopy where a route has already failed, walking back and forth
  // between two known perches does not constitute another successful survey.
  const coveredCanopy = canopyDrop ? new Set(visits.keys()) : null
  // When the local ring is exhausted, choose a visible bearing in loaded
  // terrain. For iron try four chunks first; extend to six or eight only
  // if no closer fresh bearing qualifies. Stop after one navigation leg.
  if (!useLegacyApproach && !recoveryAtStart && !attempts.some(candidate => !visits.has(candidate.key))
      && !hints.some(hint => hint.target) && !choices.some(candidate => candidate.recall)) {
    let frontier = null
    const ranges = seek === 'iron_ore' ? IRON_SURVEY_FRONTIER_RANGES
      : [SURVEY_HORIZON_BLOCKS, 384, 256, 192, 128, 96, 64]
    for (const r of ranges) {
      for (let i = 0; i < 8 && !frontier; i++) {
        const angle = i * Math.PI / 4
        const x = Math.round(r * Math.cos(angle)), z = Math.round(r * Math.sin(angle))
        const p = [0, -1, 1, -2, 2].map(y => position.offset(x, y, z))
          .find(point => !visits.has(cellKey(point)) && !avoidFailedGoal(point)
            && (seek !== 'iron_ore' || loadedView(bot, position, point)) && safeCell(bot, point, options))
        if (p) frontier = { p, key: cellKey(p), frontier: true, score: 0 }
      }
      if (frontier) break
    }
    if (frontier) choices.unshift(frontier)
  }
  // After a blocked long bearing, try a nearby confirmed foothold to change
  // course; do not spend the whole round on serial 12–17 s path timeouts.
  const lowerStep = nearby.find(candidate => candidate.p.y < position.y && !visits.has(candidate.key))
  if (lowerStep && seek === 'stone' && routeFailures.some(record => record.from.distanceTo(position) <= 12)) {
    const index = choices.findIndex(candidate => candidate.p.equals(lowerStep.p))
    if (index >= 0) choices.splice(index, 1)
    choices.unshift(lowerStep)
  }
  const waterRoute = async (compareDry = false) => {
    if (useLegacyApproach || spottedEntrance || spotted || spotilable) return null
    const from = bot.entity.position.floored()
    const preferred = choices[0]?.p
    if (compareDry && (!preferred || typeof options.estimateDryDetour !== 'function')) return null
    const dirs = preferred ? [...HORIZONTAL].sort((a, b) =>
      b.dot(preferred.minus(from)) - a.dot(preferred.minus(from))) : HORIZONTAL
    const acceptLanding = p => ![...visits.values()].some(visit =>
      visit.dimension === dimension && visit.position.equals(p))
    const modes = [tryShallowCrossing]
    if (!compareDry && seek === 'iron_ore' && options.waterDescent === true) modes.push(tryWaterDescent)
    for (const traverse of modes) for (const direction of dirs) {
      const water = await traverse(bot, direction, {
        enabled: true, isForbidden: options.isForbidden, assertActive: options.assertActive,
        minimumHealth: options.minimumHealth, acceptLanding,
        preferRoute: compareDry ? async ({ from, landing, maximumMilliseconds }) => {
          // A cheap river crossing in the wrong direction is not a shortcut.
          if (landing.distanceTo(preferred) > from.distanceTo(preferred) - 1) return false
          const dryMilliseconds = await options.estimateDryDetour(landing)
          options.assertActive()
          return Number.isFinite(dryMilliseconds) && dryMilliseconds >= maximumMilliseconds + 1000
        } : undefined
      })
      options.assertActive()
      if (water.status === 'refused') continue
      options.emit?.({ type: water.mode === 'wade' ? 'survival_water_crossing' : 'survival_water_descent',
        ...water, selected_by: compareDry ? 'shorter_than_verified_dry_detour' : 'dry_route_failed' })
      const landed = bot.entity.position.floored()
      if (water.status !== 'completed') {
        const error = new Error(`水路未确认干地落点（${water.reason}），已停止探索`)
        error.terminal_hazard = 'unconfirmed_water_landing'
        error.terrain_position = landed
        throw error
      }
      assertSurveySafe()
      rememberVisit(landed)
      observeProgress?.()
      const face = spotted || spotilable
      if (face) spottedMinerals.set(bot, { position: landed, target: face,
        target_name: bot.blockAt(face)?.name || seek, distance: Math.round(face.distanceTo(landed)) })
      if (spottedEntrance) spottedCaves.set(bot, { position: landed, cave_entrance: spottedEntrance })
      return landed
    }
    return null
  }
  const shortcut = await waterRoute(true)
  if (shortcut) return shortcut
  const recordSurvey = useLegacyApproach ? undefined : options.recordSurvey
  const surveyStarted = performance.now()
  // A failed long-range route is evidence about the current loaded frontier,
  // not a reason to spend the same survey budget on three more distant
  // guesses. Once one unverified iron target fails without meaningful local
  // progress, only exact nearby footholds remain eligible for this survey.
  // This preserves the existing re-observation path when navigation did make
  // real progress, while preventing the field test's 16-20 s remote retry
  // loop at a blocked cave edge.
  let remoteFailureWithoutProgress = false
  for (const [selected, candidate] of surveyChoices.entries()) {
    if (!useLegacyApproach && (avoidFailedGoal(candidate.p) ||
        (remoteFailureWithoutProgress && !candidate.exact) ||
        (!candidate.exact && selected > 0 && performance.now() - surveyStarted >= SURVEY_RESELECT_MS))) continue
    const started = recordSurvey ? performance.now() : 0
    const from = bot.entity.position.floored()
    const snapshot = recordSurvey ? choices.slice(selected).map(choice => ({
      ...choice, visited: visits.has(choice.key)
    })) : null
    let outcome = 'interrupted'
    try {
      const observe = candidate.frontier ? () => {
        if (observeProgress?.()) return true
        const p = bot.entity.position
        return bot.entity.onGround && Math.hypot(p.x - position.x, p.z - position.z) >= SURVEY_FRONTIER_LEG_BLOCKS
      } : observeProgress
      const navigation = await options.navigate(candidate.p, candidate.exact ? 0 : 1, candidate.exact ? 3 : 7,
        observe, undefined, !useLegacyApproach && !candidate.exact,
        candidate.frontier ? SURVEY_FRONTIER_LEG_BLOCKS : undefined)
      options.assertActive()
      assertSurveySafe()
      const actual = bot.entity.position.floored()
      rememberVisit(actual)
      if (navigation?.observation_stop) {
        if (spotted) options.emit?.({ type: 'survival_resource_spotted', seek, position: actual, target: spotted })
        else if (spotilable) options.emit?.({ type: 'survival_resource_spotted', seek, position: actual,
          target: spotilable, visible_only: true })
        else if (spottedEntrance) options.emit?.({ type: 'survival_cave_spotted', position: actual, target: spottedEntrance })
      }
      if (spottedEntrance) spottedCaves.set(bot, { position: actual, cave_entrance: spottedEntrance })
      else spottedCaves.delete(bot)
      // An exposed-but-distant face is reported exactly like a reachable one:
      // the planner builds the same verified dig from it, and the run stops
      // walking instead of losing the vein behind the horizon.
      const face = spotted || spotilable
      if (face) spottedMinerals.set(bot, { position: actual, target: face,
        target_name: bot.blockAt(face)?.name || seek, distance: Math.round(face.distanceTo(actual)) })
      else spottedMinerals.delete(bot)
      const revisitedCanopy = coveredCanopy?.has(cellKey(actual))
        && CANOPY_SUPPORT.test(bot.blockAt(actual.offset(0, -1, 0))?.name || '')
      // A known foothold may be a waypoint, but revisiting it with no new
      // sighting must not trigger another cave scan (round 346).
      const revisitedIron = coveredIron?.has(cellKey(actual))
      outcome = navigation?.observation_stop && spotted ? 'reachable_resource'
        : navigation?.observation_stop && spotilable ? 'exposed_resource'
        : navigation?.observation_stop && spottedEntrance ? 'cave_entrance'
        : actual.equals(from) || revisitedCanopy || revisitedIron ? 'no_progress' : 'landed'
      if (!useLegacyApproach && outcome === 'no_progress' && !face && !spottedEntrance) {
        // A successful walk to a known cell is not a pathfinding failure.
        // Do not black-list the nearby, unvisited cells when trying next.
        if (!revisitedIron || actual.equals(from)) {
          routeFailures.push({ dimension, from, target: candidate.p, retryAt: performance.now() + SURVEY_ROUTE_RETRY_MS })
          if (routeFailures.length > 32) routeFailures.shift()
          if (seek === 'iron_ore' && !candidate.exact) {
            routeState.remoteRetryAt = performance.now() + SURVEY_ROUTE_RETRY_MS
          }
        }
        continue
      }
      if (candidate.exact && !actual.equals(from) && routeState) routeState.remoteRetryAt = 0
      return useLegacyApproach && !navigation?.observation_stop ? candidate.p : actual
    } catch (error) {
      options.assertActive()
      outcome = 'navigation_failed'
      try { assertSurveySafe() } catch (hazard) { outcome = 'unsafe_landing'; throw hazard }
      if (!useLegacyApproach) {
        routeFailures.push({ dimension, from, target: candidate.p, retryAt: performance.now() + SURVEY_ROUTE_RETRY_MS })
        if (routeFailures.length > 32) routeFailures.shift()
        const landed = bot.entity.position.floored()
        const partialFace = spotted || spotilable
        const movedHorizontally = Math.hypot(landed.x - from.x, landed.z - from.z) >= 4
        if (!partialFace && !spottedEntrance && !movedHorizontally && !candidate.exact) {
          // The route failed at the current loaded frontier. Do not spend the
          // remaining survey on other remote targets selected from the same
          // stale view; the exact local ring below can still change footing.
          remoteFailureWithoutProgress = true
          if (seek === 'iron_ore') routeState.remoteRetryAt = performance.now() + SURVEY_ROUTE_RETRY_MS
        }
        const reobserve = (lookingForNewWood && !fromCanopy) || seek === 'iron_ore'
        if (reobserve && bot.entity.onGround
            && (partialFace || spottedEntrance || (Math.hypot(landed.x - from.x, landed.z - from.z) >= 4
                && !recent.some(visit => cellKey(visit.position) === cellKey(landed))))
            && safeCell(bot, landed, options, false)) {
          // Replan from the actual footing; goals chosen from the old side of
          // the slope can send the Bot straight back through surveyed ground.
          observeProgress?.()
          rememberVisit(landed)
          const face = spotted || spotilable
          if (face) spottedMinerals.set(bot, { position: landed, target: face,
            target_name: bot.blockAt(face)?.name || seek, distance: Math.round(face.distanceTo(landed)) })
          else spottedMinerals.delete(bot)
          if (spottedEntrance) spottedCaves.set(bot, { position: landed, cave_entrance: spottedEntrance })
          else spottedCaves.delete(bot)
          outcome = 'partial_progress'
          return landed
        }
      }
    } finally {
      if (woodFrontier && bot.entity?.position && bot.entity.onGround) woodFrontier.last = bot.entity.position.floored()
      recordSurvey?.({ seek, start: from, choices: snapshot, selected: 0,
        elapsedMs: performance.now() - started, end: bot.entity?.position, outcome })
    }
  }
  const crossing = await waterRoute()
  if (crossing) return crossing
  if (!recoveryAtStart && !useLegacyApproach && attempts.length) {
    const scaffold = await scaffoldPassage(bot, options, bot.entity.position.floored(), attempts[0].p)
    if (scaffold) {
      assertSurveySafe()
      rememberVisit(scaffold)
      observeProgress?.()
      return scaffold
    }
  }
  // A tree the Bot can SEE but cannot reach is still the next step of the run.
  // Rounds 40 and 54 both died here: spawn in a pocket, every log unreachable,
  // 20+ surveys burned with nothing. Cut a step toward the nearest visible tree
  // and report real progress instead of standing still.
  if (seek === 'wood' && hints.length) {
    const nearestLog = hints.filter(hint => hint.target)
      .sort((a, b) => a.point.distanceTo(bot.entity.position) - b.point.distanceTo(bot.entity.position))[0]
    if (nearestLog) {
      const delta = nearestLog.point.minus(bot.entity.position.floored())
      const headings = HORIZONTAL.filter(d => Math.sign(d.x) === Math.sign(delta.x) || Math.sign(d.z) === Math.sign(delta.z))
        .sort((a, b) => b.dot(delta) - a.dot(delta))
      for (const heading of [...headings, ...HORIZONTAL]) {
        const cut = await excavateStep(bot, options, position, [heading], { points: [position] }, false)
        if (!cut || cut.refused) continue
        // `excavateStep` has three outcomes, and only one of them carries a
        // `step`: a cut opened at { step, heading }, a refusal, or a re-anchor
        // after the Bot left the planned tread mid-cut. Round 107 crashed here
        // with `Cannot read properties of undefined (reading 'x')` because the
        // re-anchor case (no `step`) was passed straight to `rememberVisit`,
        // which hashes `p.x`. The whole survey failed after 29 s of walking.
        const landed = cut.step || cut.reanchor
        if (!landed) continue
        options.emit?.({ type: 'survival_wood_dig_through', position: landed, target: nearestLog.point })
        rememberVisit(landed)
        return landed
      }
    }
  }
  // Walled in: every distant candidate and every nearby cell was unreachable.
  // The recordings always dig back up here (t≈355-392) instead of standing in
  // the pit until the survey budget runs out. Only a verified ascent counts,
  // so a failed climb still reports the honest failure.
  //
  // Round 109 is the case this order was wrong for: the Bot sat in a one-wide
  // field trench for 50 s and issued 25 sub-second surveys that walked one cell
  // back and forth, because every candidate cell was behind the trench wall and
  // `emergencyAscent` only ever climbs *up*. A player in that trench cuts one
  // block through the wall. Do that first, bounded to a single verified step
  // toward the best surveyed cell, and only fall back to the ascent when no
  // heading can be opened. It is the same primitive the wood branch above
  // already uses, so it inherits the same `excavateStep` safety checks.
  if (!recoveryAtStart && options.digSoil && bot.entity.onGround && attempts.length) {
    const goal = attempts[0].p
    const delta = goal.minus(position)
    const headings = HORIZONTAL
      .filter(d => Math.sign(d.x) === Math.sign(delta.x) || Math.sign(d.z) === Math.sign(delta.z))
      .sort((a, b) => b.dot(delta) - a.dot(delta))
    const passage = await digPassage(bot, options, bot.entity.position.floored(), [...new Set([...headings, ...HORIZONTAL])])
    if (passage) {
      options.emit?.({ type: 'survival_explore_dig_through', position: passage.step,
        target: goal, heading: [passage.heading.x, passage.heading.z], seek, route_mode: 'dig',
        cuts: passage.cuts, return_anchor: passage.return_anchor })
      rememberVisit(passage.step)
      return passage.step
    }
  }
  if (options.digSoil && bot.entity.onGround) {
    const climbed = await emergencyAscent(bot, options)
    // A zero-step "ascent" means the Bot was already under open sky, so
    // nothing was escaped. Only real dug progress may be reported as a path.
    if (climbed && climbed.escaped_steps > 0) {
      rememberVisit(climbed.position)
      options.emit?.({ type: 'survival_escape_ascent', position: climbed.position,
        escaped_steps: climbed.escaped_steps })
      return climbed.position
    }
  }
  throw new Error('未找到可见的安全探索路径')
}

// ---------------------------------------------------------------------------
// Learned candidate re-ranking (opt-in, rule-first)
//
// The rule has already filtered these cells for safety: they are dry, have
// support, have a sight line, respect forbidden cells and the drop limit. This
// function only decides which of them to try first. It is consulted at most
// once per explore() call, and any failure returns the rule's own order.
// ---------------------------------------------------------------------------

// Bearing bucket for the scorer's frozen DIRECTIONS order.
const SCORER_DIRECTIONS = [[0, -1], [1, -1], [1, 0], [1, 1], [0, 1], [-1, 1], [-1, 0], [-1, -1]]

function scorerCandidateRows(bot, position, cells, visits) {
  return SCORER_DIRECTIONS.map(([dx, dz]) => {
    const match = cells.find(cell => Math.sign(Math.round(cell.p.x - position.x)) === dx
      && Math.sign(Math.round(cell.p.z - position.z)) === dz)
    const key = match?.key || `${Math.floor(position.x) + dx},${Math.floor(position.y)},${Math.floor(position.z) + dz}`
    const count = visits.get(key) || 0
    const point = match?.p
    return {
      id: `${dx},${dz}`,
      features: [
        dx / Math.hypot(dx, dz),
        dz / Math.hypot(dx, dz),
        point ? Math.max(-1, Math.min(1, (point.y - position.y) / 4)) : 0,
        point ? Math.min(1, point.distanceTo(position) / 16) : 0,
        count ? 1 : 0,
        Math.min(count, 8) / 8,
        0,
        point ? 1 : 0
      ],
      cell: match || null
    }
  })
}

function rerankCandidateCells(bot, position, ranked, options, seek, visits, heading) {
  const scorer = options?.policyScorer
  if (!scorer || typeof scorer.score !== 'function' || !scorer.enabled) return ranked
  // Only dust off the model when the rule actually has a choice to make.
  if (ranked.length < 2) return ranked
  try {
    const top = ranked.slice(0, 8)
    const rows = scorerCandidateRows(bot, position, top, visits)
    const facts = {
      health: bot.health,
      food: bot.food,
      position,
      startY: options?.startY ?? position.y,
      inventory: Object.fromEntries((bot.inventory?.items?.() || []).map(item => [`minecraft:${item.name}`, item.count])),
      speeds: [],
      stallRatio: 0,
      cells: 1,
      elapsedSeconds: options?.elapsedSeconds?.() ?? 0,
      target: heading ? { x: position.x + heading.x * 16, y: position.y, z: position.z + heading.z * 16 } : null,
      recentOps: options?.recentOps?.() ?? [],
      blockedRatio: 0
    }
    const state = require('./policy-scorer').buildState(facts)
    const outcome = scorer.score(state, rows)
    if (outcome.fallback) {
      options?.emit?.({ type: 'survival_policy_scorer_fallback', reason: outcome.fallback, detail: outcome.detail })
      return ranked
    }
    const reordered = outcome.order
      .map(index => rows[index]?.cell)
      .filter(Boolean)
    if (reordered.length !== top.length) return ranked   // never drop or invent a cell
    const kept = ranked.slice(8).filter(cell => !reordered.includes(cell))
    options?.emit?.({
      type: 'survival_policy_scorer_ranked',
      seek: seek || 'any',
      order: outcome.order,
      scores: outcome.scores.map(value => Math.round(value * 1000) / 1000),
      // Which seeds voted and which were dropped, so a ranking can be audited
      // against the checkpoints that produced it.
      ...(outcome.ensemble ? { ensemble: outcome.ensemble } : {})
    })
    return [...reordered, ...kept]
  } catch (error) {
    // A scorer bug must never block the run: keep the rule's ordering.
    options?.emit?.({ type: 'survival_policy_scorer_fallback', reason: 'scorer_error',
      detail: String(error?.message || error).slice(0, 160) })
    return ranked
  }
}

function visibleEntity(bot, name, options, distance) {
  return Object.values(bot.entities).filter(e => e.position && normalizedEntityName(e) === name
    && !options.isForbidden(e.position) && bot.entity.position.distanceTo(e.position) < distance
    && clearSight(bot, e.position.offset(0, .5, 0)))
    .sort((a,b) => bot.entity.position.distanceTo(a.position) - bot.entity.position.distanceTo(b.position))[0]
}

async function hunt(bot, mob, options) {
  if (!QUARRY.has(mob)) throw new Error('不允许主动攻击此生物')
  const target = visibleEntity(bot, mob, options, 16)
  if (!target) throw new Error('没有可达的指定生物')
  if (options.inventoryDegraded) await options.serverAuthority('inventory_select_weapon', {}).catch(() => null)
  else {
    const weapon = selectBestWeapon(bot)
    if (weapon) await bot.equip(weapon, 'hand')
  }
  for (let strike = 0; strike < 22; strike++) {
    options.assertActive()
    const entity = bot.entities[target.id]
    if (!entity?.position) return { operation: 'hunt' }
    if (bot.health <= options.minimumHealth) throw new Error('生命值过低，停止战斗')
    await near(bot, entity.position, options, 2)
    const current = bot.entities[target.id]
    if (current?.position && bot.entity.position.distanceTo(current.position) <= 3.2 && clearSight(bot, current.position.offset(0, .5, 0))) {
      await bot.lookAt(current.position.offset(0, .65, 0), true)
      options.assertActive()
      bot.attack(current)
    }
    await options.delay(700)
  }
  throw new Error('生物交战预算耗尽')
}

async function followEye(bot, options) {
  await equip(bot, 'ender_eye', options)
  const origin = bot.entity.position.clone()
  const known = new Set(Object.keys(bot.entities))
  bot.activateItem()
  let farthest = null
  for (let i = 0; i < 35; i++) {
    await options.delay(90)
    const eye = Object.values(bot.entities).find(e => !known.has(String(e.id))
      && ['eye_of_ender', 'ender_eye', 'eye_of_ender_signal'].includes(normalizedEntityName(e))
      && e.position?.distanceTo(origin) < 32)
    if (eye && (!farthest || eye.position.distanceTo(origin) > farthest.distanceTo(origin))) farthest = eye.position.clone()
  }
  if (!farthest) throw new Error('未观察到实际投出的末影之眼')
  const offset = farthest.minus(origin)
  const horizontal = Math.hypot(offset.x, offset.z)
  if (horizontal < 2) throw new Error('末影之眼未提供有效水平方向，检查脚下要塞入口')
  const heading = new Vec3(offset.x / horizontal, 0, offset.z / horizontal)
  for (let i = 0; i < (offset.y < -1 ? 1 : 3); i++) await explore(bot, options, heading)
  return { operation: 'follow_eye', observed_eye: true }
}

async function executeSurvivalAction(bot, type, args, options) {
  options.assertActive()
  const p = POINTS.has(type) ? new Vec3(args.x, args.y, args.z) : null
  if (p) options.assertAllowed(p, args.dimension)
  switch (type) {
    case 'soil_staircase': {
      const stairs = await soilStaircase(bot, options)
      if (!stairs) throw new Error('附近没有可安全下挖且可回程的台阶')
      return { operation: type, ...stairs }
    }
    case 'mine_descent': return mineDescent(bot, options)
    case 'stair_exit': return returnAlong(bot, options, stairRoutes, type)
    case 'cave_enter': return enterCave(bot, options)
    case 'cave_inspect': return inspectCave(bot, options)
    case 'cave_exit': return returnAlong(bot, options, caveRoutes, type)
    case 'survey_terrain': {
      const position = await explore(bot, options, null, args.seek, false)
      assertDrySurveyPosition(bot)
      // The scan runs while walking; only its actual stop can report a face.
      const seen = spottedMinerals.get(bot)
      return { operation: type, position,
        ...(seen?.target ? { resource_seen: true, target: seen.target,
          target_name: seen.target_name } : { resource_seen: false }),
        ...(spottedCaves.get(bot)?.cave_entrance ? { cave_entrance: spottedCaves.get(bot).cave_entrance } : {}) }
    }
    case 'explore': {
      const position = await explore(bot, options, null, args.seek)
      const seen = spottedMinerals.get(bot)
      return { operation: type, position,
        ...(seen?.target ? { resource_seen: true, target: seen.target,
          target_name: seen.target_name } : { resource_seen: false }),
        ...(spottedCaves.get(bot)?.cave_entrance ? { cave_entrance: spottedCaves.get(bot).cave_entrance } : {}) }
    }
    case 'build_portal': return buildPortal(bot, p, options)
    case 'ignite_portal':
      if (bot.blockAt(p)?.name !== 'obsidian') throw new Error('只能点燃可见黑曜石门框')
      return useOn(bot, p, 'flint_and_steel', options)
    case 'enter_portal': return enterPortal(bot, p, options)
    case 'insert_eye':
      if (bot.blockAt(p)?.name !== 'end_portal_frame' || bot.blockAt(p)?.getProperties()?.eye) throw new Error('门框已改变')
      return useOn(bot, p, 'ender_eye', options)
    case 'fill_bucket':
      if (bot.blockAt(p)?.name !== 'water') throw new Error('只能从可见水源取水')
      return useOn(bot, p, 'bucket', options)
    case 'pour_water':
      if (options.dimension() === 'minecraft:the_nether' || !AIR.has(bot.blockAt(p.offset(0, 1, 0))?.name) || options.isForbidden(p.offset(0, 1, 0))) throw new Error('无法安全放水')
      return useOn(bot, p, 'water_bucket', options)
    case 'hunt': return hunt(bot, args.mob, options)
    case 'barter': {
      const piglin = visibleEntity(bot, 'piglin', options, 12)
      if (!piglin) throw new Error('没有可见的猪灵')
      await near(bot, piglin.position, options, 2)
      await equip(bot, 'gold_ingot', options)
      if (bot.entity.position.distanceTo(piglin.position) > 3.2) throw new Error('猪灵已离开交易范围')
      options.assertAllowed(piglin.position)
      await bot.activateEntity(piglin)
      await options.delay(8500)
      return { operation: 'barter' }
    }
    case 'follow_eye': return followEye(bot, options)
    case 'dragon_fight': return fightDragon(bot, { ...options, equip: id => equip(bot, id, options), clearSight,
      approach: (p, range) => near(bot, p, options, range) })
    default: throw new Error('未知生存动作')
  }
}

module.exports = { SURVIVAL_ACTIONS, executeSurvivalAction, framePositions, canProbeSoil, isSupportingBot, validDrop,
  treadSupportCell, navigationCanBreak, descentStart, reopenSight, peelTarget, occlusionCells, scaffoldPassage, PEEL_REACH, visibleVeinNeighbor }
