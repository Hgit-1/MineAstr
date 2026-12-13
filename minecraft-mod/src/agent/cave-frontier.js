'use strict'

const CARDINAL = [[1, 0], [-1, 0], [0, 1], [0, -1]]

// Adjacent covered lanes tend to show the same room. Look a few visible
// steps along each bearing; prefer a lane that leads out of the room into
// a narrower continuation. Never mark a preview (or a parallel lane) as visited.
function passagePreview(from, first, canSeeStep, untried) {
  const dir = first.minus(from)
  if (dir.y !== 0) return { length: 1, passage: false }
  let last = first, length = 1, narrowRun = 0, longestNarrow = 0
  while (length <= 4) {
    const side = last.offset(dir.z, 0, -dir.x)
    const other = last.offset(-dir.z, 0, dir.x)
    if (canSeeStep(last, side) || canSeeStep(last, other)) narrowRun = 0
    else longestNarrow = Math.max(longestNarrow, ++narrowRun)
    const p = last.plus(dir)
    if (length === 4 || !untried(p) || !canSeeStep(last, p)) break
    last = p; length++
  }
  return { length, passage: length >= 3 && longestNarrow >= 2 }
}

// Look for the closest remembered branch through occupied cells. A neighbour
// must still be legal in both directions; neither old visits nor sight from a
// past eye authorize new movement. The final, unoccupied step is NOT returned.
// A small extra cost discourages climbing over a lip for an equally short route.
function routeToCaveFrontier(from, occupied, junctions, canTraverse, canResume) {
  const start = from.toString(), cost = new Map([[start, 0]]), parent = new Map()
  const buckets = [[from]], settled = new Set()
  for (let i = 0; i < buckets.length; i++) {
    for (const p of buckets[i] || []) {
      const key = p.toString()
      if (settled.has(key)) continue
      settled.add(key)
      const targets = junctions.get(key)
      if (key !== start && targets && [...targets.values()].some(target => canResume(p, target))) {
        const steps = []
        for (let cur = p; !cur.equals(from); cur = parent.get(cur.toString())) steps.push(cur)
        return steps.reverse()
      }
      for (const [dx, dz] of CARDINAL) for (const dy of [0, -1, 1]) {
        const next = p.offset(dx, dy, dz), k = next.toString(), w = i + (dy ? 2 : 1)
        if (!occupied.has(k) || (cost.get(k) ?? Infinity) <= w || !canTraverse(p, next)) continue
        cost.set(k, w); parent.set(k, p)
        if (!buckets[w]) buckets[w] = []
        buckets[w].push(next)
      }
    }
  }
  return []
}

module.exports = { passagePreview, routeToCaveFrontier }
