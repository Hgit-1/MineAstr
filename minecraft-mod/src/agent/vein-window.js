'use strict'

// Inspect the sides of a face we actually mined, not the IDs of blocks behind
// those sides. At most two *visible* pieces of ordinary rock, once per break.
const WALL_ROCK = new Set(['stone', 'andesite', 'granite', 'diorite', 'tuff', 'deepslate'])
const AIR = new Set(['air', 'cave_air', 'void_air'])

async function inspectVeinWindow(bot, route, options, allowed, sightIron) {
  const sighting = route.veinWindow
  if (!sighting) return null
  delete route.veinWindow // Never turn an abandoned/failed look into a repeated dig.
  const { face, stance } = sighting
  function current() {
    return bot.entity.onGround && bot.entity.position.floored().equals(stance)
      && AIR.has(bot.blockAt(face)?.name) && !options.isForbidden(face)
  }
  if (!current() || face.y < stance.y || face.y > stance.y + 2) return null
  const eye = bot.entity.position.offset(0, bot.entity.height || 1.62, 0)
  const delta = face.offset(.5,.5,.5).minus(eye)
  // Use the two horizontal shoulders and the back of the old face. Do not
  // reach into the floor, dig under the bot, move off its tread, or open a tunnel.
  if (Math.max(Math.abs(delta.x), Math.abs(delta.z)) < .5) return null
  const dx = Math.abs(delta.x) >= Math.abs(delta.z) ? Math.sign(delta.x) : 0
  const dz = dx ? 0 : Math.sign(delta.z)
  const candidates = [face.offset(-dz, 0, dx), face.offset(dz, 0, -dx), face.offset(dx, 0, dz)]
  function visibleRock(p) {
    if (!current()) return false
    const line = p.offset(.5,.5,.5).minus(bot.entity.position.offset(0, bot.entity.height || 1.62, 0))
    const range = line.norm()
    if (range < .1 || range > 4.25) return false
    const hit = bot.world.raycast(bot.entity.position.offset(0, bot.entity.height || 1.62, 0), line.scaled(1 / range), range)
    return hit?.position?.equals(p) && WALL_ROCK.has(hit.name) && allowed(p)
  }
  let cuts = 0
  for (const p of candidates) {
    options.assertActive()
    if (!visibleRock(p)) continue
    try { await options.digSoil(p, () => visibleRock(p)) } catch (_) { options.assertActive(); break }
    options.assertActive()
    if (!current() || !AIR.has(bot.blockAt(p)?.name)) break
    cuts++
    options.emit?.({ type: 'survival_vein_window', position: stance, target: p, cuts })
    const ore = sightIron()
    if (ore) return ore
    if (cuts >= 2) break
  }
  return null
}

module.exports = { inspectVeinWindow }
