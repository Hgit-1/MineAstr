'use strict'

// Only a successfully climbed stone quarry is a candidate for later *fallback*
// mining. This is an observed walk, not a saved destination or a mineral map.
const recentQuarries = new WeakMap()
const MAX_TREADS = 16

function scope(options) {
  const s = typeof options.routeScope === 'function' ? options.routeScope() : options.routeScope
  return s?.world && s.run ? JSON.stringify([s.world, s.run, options.dimension()]) : null
}
function recordQuarryLanding(trail, p) {
  if (trail && p && trail.length <= MAX_TREADS && (!trail.length || !p.equals(trail.at(-1)))) trail.push(p.clone())
}
function rememberClimbedQuarry(bot, options, trail, anchor) {
  const key = scope(options)
  if (!key || !trail || trail.length < 3 || trail.length > MAX_TREADS || !trail.at(-1).equals(anchor)
      || trail.at(-1).y - trail[0].y < 2) return false
  for (let i = 1; i < trail.length; i++) {
    const a = trail[i-1], b = trail[i]
    if (Math.abs(a.x-b.x)+Math.abs(a.z-b.z)!==1 || b.y < a.y || b.y-a.y>1) return false
  }
  recentQuarries.set(bot, { key, entity: bot.entity, points: trail.slice().reverse(), until: Date.now()+180_000 })
  return true
}
function climbedQuarry(bot, options) {
  const q = recentQuarries.get(bot)
  if (!q || q.entity !== bot.entity || q.key !== scope(options) || Date.now() > q.until
      || q.points[0].distanceTo(bot.entity.position) > 32) return null
  return q.points
}
function takeClimbedQuarry(bot, options) {
  const points = climbedQuarry(bot, options)
  recentQuarries.delete(bot) // one attempted reuse, never repeatedly walk back
  return points
}
module.exports = { recordQuarryLanding, rememberClimbedQuarry, climbedQuarry, takeClimbedQuarry }
