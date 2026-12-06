'use strict'

const { Vec3 } = require('vec3')
const { terrainLiquid } = require('./navigation-policy')

const AIR = /^(air|cave_air|void_air)$/
const FLOOR = /^(stone|cobblestone|andesite|granite|diorite|tuff|deepslate|cobbled_deepslate|sandstone|red_sandstone|dirt|grass_block)$/
const DROPS = { stone: 'cobblestone', deepslate: 'cobbled_deepslate' }
const recent = new WeakMap()

function rememberPickupSource(bot, scope, dimension, result) {
  recent.delete(bot)
  const p = result?.position
  if (!scope || !DROPS[result?.block] || result.operation !== 'dig_block'
      || !p || ![p.x, p.y, p.z].every(Number.isInteger) || !bot.entity?.onGround) return
  recent.set(bot, { scope, dimension, entity: bot.entity, source: new Vec3(p.x, p.y, p.z),
    from: bot.entity.position.floored(), item: DROPS[result.block], expires: Date.now() + 15_000 })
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
  if (!dig || !moves || dig.scope !== scope || dig.dimension !== dimension || dig.entity !== bot.entity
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

module.exports = { rememberPickupSource, tryPickupStep }
