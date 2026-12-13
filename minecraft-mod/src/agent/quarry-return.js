'use strict'

// A short connection to a *known* intact quarry tread. Preview only; the caller
// checks sight/permissions, performs each cut and proves each physical landing.
// Never create a floor, descend, tower, or use a proposed cut as later support.
const HORIZONTAL = [[1, 0], [-1, 0], [0, 1], [0, -1]]
const MAX_RISE = 6, MAX_CUTS = 10, MAX_EXPANSIONS = 192
const horizontal = (a, b) => Math.abs(a.x - b.x) + Math.abs(a.z - b.z)

function planQuarrySteps(start, target, { floor, passage }) {
  const rise = target.y - start.y
  if (rise < 1 || rise > MAX_RISE || horizontal(start, target) > rise + 2) return null
  const queue = [{ at: start, steps: [], removed: new Set(), cost: 0 }]
  const visited = new Set()
  for (let expanded = 0; expanded < MAX_EXPANSIONS && queue.length; expanded++) {
    const state = queue.shift()
    if (state.at.equals(target)) return state.steps
    const left = rise + 2 - state.steps.length
    if (left <= 0) continue
    for (const dy of [1, 0]) for (const [dx, dz] of HORIZONTAL) {
      const to = state.at.offset(dx, dy, dz)
      if (to.y > target.y || Math.max(horizontal(to, target), target.y - to.y) > left - 1) continue
      const support = to.offset(0, -1, 0)
      if (!floor(support) || state.removed.has(support.toString())) continue
      const clearance = dy ? [state.at.offset(0, 2, 0), to, to.offset(0, 1, 0)] : [to, to.offset(0, 1, 0)]
      const cuts = []
      let valid = true
      for (const p of clearance) {
        if (state.removed.has(p.toString())) continue
        const kind = passage(p)
        if (kind === 'clear') continue
        if (dy === 0 || kind !== 'cut') { valid = false; break }
        cuts.push(p)
      }
      if (!valid || state.removed.size + cuts.length > MAX_CUTS) continue
      const removed = new Set([...state.removed, ...cuts.map(p => p.toString())])
      const key = `${to}:${[...removed].sort().join(';')}`
      if (visited.has(key)) continue
      visited.add(key)
      queue.push({ at: to, steps: [...state.steps, { from: state.at, to, clearance }], removed,
        cost: state.steps.length + 1 + 2 * removed.size })
    }
    // Prefer unmodified terrain and short connections. Never search beyond
    // the local repair budget even if every ordinary material is breakable.
    queue.sort((a, b) => a.cost + Math.max(horizontal(a.at, target), target.y - a.at.y)
      - b.cost - Math.max(horizontal(b.at, target), target.y - b.at.y))
  }
  return null
}

module.exports = { planQuarrySteps }
