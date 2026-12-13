'use strict'

const { Vec3 } = require('vec3')
const { terrainLiquid } = require('./navigation-policy')
const { caveEdge, caveStance } = require('./cave-movement')
const { opticalPointVisible } = require('./optical-ray')

const AIR = /^(air|cave_air|void_air)$/
const FLOOR = /^(stone|cobblestone|andesite|granite|diorite|tuff|deepslate|cobbled_deepslate|sandstone|red_sandstone|dirt|grass_block)$/
const DROPS = { stone: 'cobblestone', deepslate: 'cobbled_deepslate', iron_ore: 'raw_iron', deepslate_iron_ore: 'raw_iron' }
const WOOD_LOGS = /^(?:oak|spruce|birch|jungle|acacia|dark_oak|mangrove|cherry)_log$/
const OBSTRUCTIONS = /^vine$/
const recent = new WeakMap()
const woodBaselines = new WeakMap()

function clientItemCount(bot, name) {
  const stacks = bot.inventory?.items?.()
  if (!Array.isArray(stacks)) return null
  return stacks.filter(s => s.name?.replace(/^minecraft:/, '') === name).reduce((n, s) => n + s.count, 0)
}

function rememberPickupSource(bot, scope, dimension, result) {
  recent.delete(bot)
  const p = result?.position
  // Normalize block name: remove minecraft: prefix before pattern matching
  const blockName = String(result?.block || '').replace(/^minecraft:/, '')
  const item = WOOD_LOGS.test(blockName) ? blockName : DROPS[blockName]
  if (!scope || !item || result.operation !== 'dig_block'
      || !p || ![p.x, p.y, p.z].every(Number.isInteger) || !bot.entity?.onGround) return
  recent.set(bot, { scope, dimension, entity: bot.entity, source: new Vec3(p.x, p.y, p.z),
    from: bot.entity.position.floored(), item, before: result.pickup_count_before ?? result.raw_iron_before,
    expires: Date.now() + 15_000 })
}

// A pre-break count can prove auto-pickup before collect_items starts. Never
// use it twice, in another run/dimension, or for a different kind of log.
function freshPickupSource(bot, scope, dimension, item) {
  const dig = recent.get(bot)
  return dig && scope && dig.scope === scope && dig.entity === bot.entity && dig.dimension === dimension
    && dig.item === item && dig.expires >= Date.now() && bot.entity.position.distanceTo(dig.source) <= 6
    && AIR.test(bot.blockAt(dig.source)?.name || '') ? dig : null
}

function takePickupBaseline(bot, scope, dimension, item) {
  if (!(item === 'raw_iron' || WOOD_LOGS.test(item))) return null
  const dig = freshPickupSource(bot, scope, dimension, item)
  if (!dig || dig.baselineUsed || !Number.isSafeInteger(dig.before) || dig.before < 0) return null
  dig.baselineUsed = true
  return dig.before
}

// Only use the known break location to pick a viewpoint. It is not a drop
// location; only a fresh sighted-drop query or backpack increase proves more.
async function tryOrePickupView(bot, dimension, scope, options) {
  options.assertActive()
  const dig = freshPickupSource(bot, scope, dimension, 'raw_iron')
  if (!dig || dig.viewTried || !options.walk || !bot.entity.onGround
      || bot.entity.isInWater || bot.entity.isInLava || options.isForbidden?.(dig.source)) return false
  const { from, source } = dig
  if (!bot.entity.position.floored().equals(from) || source.y >= from.y) return false
  dig.viewTried = true
  const queue = [{ cell: from, path: [] }], seen = new Set([from.toString()])
  const opening = source.offset(.5, .5, .5)
  let best = null
  for (const { cell, path } of queue) {
    if (path.length === 2) continue
    for (const [dx, dz] of [[1, 0], [-1, 0], [0, 1], [0, -1]]) for (const dy of [-1, 0, 1]) {
      const next = cell.offset(dx, dy, dz)
      if (seen.has(next.toString()) || next.y > from.y || next.y < source.y - 1
          || !caveEdge(bot, cell, next, options, true) || !caveEdge(bot, next, cell, options, true)) continue
      seen.add(next.toString())
      const leg = [...path, next]
      queue.push({ cell: next, path: leg })
      const { top } = caveStance(bot, next, options)
      const eye = next.offset(.5, top - next.y + (bot.entity.eyeHeight || 1.62), .5)
      if (eye.distanceTo(opening) > 4.25 || !opticalPointVisible(bot, eye, opening)) continue
      const score = next.distanceTo(source) + Math.max(0, next.y - source.y) + .5 * leg.length
      if (!best || score < best.score) best = { leg, score }
    }
  }
  if (!best) return false
  const end = best.leg.at(-1)
  await options.walk(from, best.leg)
  const standing = () => bot.entity.onGround && bot.entity.position.floored().equals(end)
  for (let i = 0; i < 4 && !standing() && options.wait; i++) await options.wait(50)
  options.assertActive()
  if (!standing()) throw new Error('未踏稳粗铁观察位')
  options.emit?.({ type: 'item_pickup_viewpoint', item: 'raw_iron', from, position: end, source })
  return true
}

function pickupStep(bot, from, source, isForbidden) {
  if (Math.abs(source.x - from.x) + Math.abs(source.z - from.z) !== 1
      || source.y !== from.y - 1) return false
  const clear = p => {
    const b = bot.blockAt(p)
    return !isForbidden(p) && AIR.test(b?.name || '') && !terrainLiquid(b)
  }
  const support = p => {
    const floor = p.offset(0, -1, 0)
    const b = bot.blockAt(floor)
    return !isForbidden(floor) && b?.boundingBox === 'block' && FLOOR.test(b.name) && !terrainLiquid(b)
  }
  return support(from) && support(source)
    && [from, from.offset(0, 1, 0), source, source.offset(0, 1, 0), source.offset(0, 2, 0)].every(clear)
}

async function tryPickupStep(bot, item, dimension, scope, options) {
  const dig = recent.get(bot)
  const moves = bot.pathfinder?.movements
  const standing = p => bot.entity?.onGround && bot.entity.position.floored().equals(p)
  // Raw iron cannot use the special one-block descent pickup; use normal collection instead.
  if (!dig || item === 'raw_iron' || !moves || dig.scope !== scope || dig.dimension !== dimension || dig.entity !== bot.entity
      || dig.item !== item || dig.expires < Date.now() || !standing(dig.from)) return false
  if (!pickupStep(bot, dig.from, dig.source, options.isForbidden)) return false
  recent.delete(bot) // At most one round trip per fresh dig, even on a retry.

  const { from, source } = dig
  const previous = moves.getNeighbors
  const own = Object.hasOwn(moves, 'getNeighbors')
  const settings = { canDig: false, allow1by1towers: false, allowParkour: false, allowSprinting: false,
    scafoldingBlocks: [], maxDropDown: 2, infiniteLiquidDropdownDistance: false }
  const old = Object.fromEntries(Object.keys(settings).map(key => [key, moves[key]]))
  const same = (a, b) => a.x === b.x && a.y === b.y && a.z === b.z
  moves.getNeighbors = function (node) {
    const next = same(node, from) ? source : same(node, source) ? from : null
    return next && pickupStep(bot, from, source, options.isForbidden)
      ? previous.call(this, node).filter(p => same(p, next) && !p.toBreak?.length && !p.toPlace?.length) : []
  }
  Object.assign(moves, settings)
  try {
    const available = (a, b) => moves.getNeighbors({ x: a.x, y: a.y, z: a.z, remainingBlocks: 0 }).some(p => same(p, b))
    if (!available(from, source) || !available(source, from)) return false
    options.assertActive()
    try {
      await options.step(source)
      await options.wait(350) // Let a one-block descent settle and let vanilla collect.
      if (!standing(source)) throw new Error('未踏稳圆石落点')
    } finally {
      options.assertActive()
      if (bot.entity.position.floored().equals(source) && available(source, from)) {
        await options.step(from)
        for (let i = 0; i < 4 && !standing(from); i++) await options.wait(50)
      }
      if (!standing(from)) throw new Error('未返回采集前落脚点')
    }
    return true
  } finally {
    Object.assign(moves, old)
    if (own) moves.getNeighbors = previous
    else delete moves.getNeighbors
  }
}

const takeOreBaseline = (bot, scope, dimension) => takePickupBaseline(bot, scope, dimension, 'raw_iron')

// Request #1: Track wood break with pre-break inventory baseline for verification
function rememberWoodPickupSource(bot, scope, dimension, blockName, breakPosition) {
  if (!bot || !scope || !dimension || !blockName || !breakPosition) return
  if (!WOOD_LOGS.test(blockName)) return
  const key = `${scope}:${dimension}:${bot.entity?.id || 'unknown'}`
  const baseline = clientItemCount(bot, blockName)
  if (typeof baseline !== 'number' || baseline < 0) return
  if (!woodBaselines.has(bot)) woodBaselines.set(bot, {})
  const store = woodBaselines.get(bot)
  store[key] = { item: blockName, before: baseline, expires: Date.now() + 10_000 }
}

// Request #1: Retrieve pre-break inventory baseline for wood, validates scope/dimension/expiry
function getWoodPickupBaseline(bot, scope, dimension, woodItem) {
  if (!bot || !scope || !dimension || !woodItem || !WOOD_LOGS.test(woodItem)) return null
  if (!woodBaselines.has(bot)) return null
  const store = woodBaselines.get(bot)
  const key = `${scope}:${dimension}:${bot.entity?.id || 'unknown'}`
  const record = store[key]
  if (!record || record.item !== woodItem || record.expires < Date.now()) return null
  delete store[key] // One-time use, never twice in same run
  return Number.isSafeInteger(record.before) && record.before >= 0 ? record.before : null
}

// Request #1: Get current wood count in inventory
function getCurrentWoodCount(bot, woodItem) {
  if (!woodItem || !WOOD_LOGS.test(woodItem)) return 0
  return clientItemCount(bot, woodItem) ?? 0
}

// Request #6: Check if a block at position is a clearable obstruction (vine)
function clearObstruction(bot, obstructionPos, options = {}) {
  if (!bot || !obstructionPos) return false
  const block = bot.blockAt(obstructionPos, false)
  if (!block || !block.name) return false
  const name = String(block.name || '').replace(/^minecraft:/, '')
  return OBSTRUCTIONS.test(name)
}

module.exports = {
  rememberPickupSource, takePickupBaseline, takeOreBaseline, tryPickupStep, tryOrePickupView,
  rememberWoodPickupSource, getWoodPickupBaseline, getCurrentWoodCount, clearObstruction,
  WOOD_LOGS, OBSTRUCTIONS, clientItemCount
}
