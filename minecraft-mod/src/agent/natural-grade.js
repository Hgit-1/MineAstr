'use strict'

const { caveEdge } = require('./cave-movement')
const { eyePosition, opticalPointVisible } = require('./optical-ray')

const CARDINAL = [[1, 0], [-1, 0], [0, 1], [0, -1]]
const EARTH = /^(?:grass_block|dirt|coarse_dirt|rooted_dirt|podzol|mycelium|mud|clay|stone|andesite|diorite|granite|deepslate|tuff|calcite|terracotta|(?:orange|yellow|red|brown|white|light_gray)_terracotta|sandstone|red_sandstone|sand|red_sand|gravel|snow_block)$/

function walkableGradeEdge(bot, options, from, to, outdoors) {
  const floor = to.offset(0, -1, 0)
  return EARTH.test(bot.blockAt(floor, false)?.name || '') && !options.protectedAt?.(floor)
    && !options.isForbidden?.(floor) && caveEdge(bot, from, to, options) && caveEdge(bot, to, from, options)
    && opticalPointVisible(bot, eyePosition(bot), to.offset(.5, 1.2, .5)) && outdoors(to)
}

// Look up to four visible treads ahead, including one bend around a tree or
// rock. Caches are for THIS observation only; the walker checks each edge again.
function naturalGrade(bot, options, start, outdoors, exclude = () => false) {
  const floor = start.offset(0, -1, 0)
  if (!bot.entity.onGround || !EARTH.test(bot.blockAt(floor, false)?.name || '')
      || options.isForbidden?.(floor) || options.protectedAt?.(floor) || !outdoors(start)) return []
  const edges = new Map(), sky = new Map(), candidates = []
  const outside = p => {
    const k = p.toString()
    if (!sky.has(k)) sky.set(k, outdoors(p))
    return sky.get(k)
  }
  const usable = (a, b) => {
    const k = `${a}>${b}`
    if (!edges.has(k)) edges.set(k, !exclude(b) && !options.terrainMemory?.blocked(bot, a, b)
      && walkableGradeEdge(bot, options, a, b, outside))
    return edges.get(k)
  }
  // A lone raised block or the edge of a small pit is not a hillside. A
  // single drop needs a broad shoulder; two downhill treads are evidence
  // on their own. Known quarry treads are excluded by the caller.
  const broadLip = (lip, lower, dx, dz) => {
    const sides = [-1, 1].filter(s => {
      const a = lip.offset(-dz * s, 0, dx * s), b = lower.offset(-dz * s, 0, dx * s)
      return usable(lip, a) && usable(a, b)
    })
    const rear = lip.offset(-dx, 0, -dz)
    return sides.length === 2 || sides.length === 1 && usable(lip, rear) && usable(rear, rear.offset(-dx, 0, -dz))
  }
  function follow(path, from, dir, turned, firstDown, broad, visits) {
    const [dx, dz] = dir
    const next = [-1, 0].map(dy => from.offset(dx, dy, dz)).find(p => usable(from, p))
    if (!next) return
    if (firstDown < 0 && next.y < from.y) {
      firstDown = path.length
      broad = broadLip(from, next, dx, dz)
    }
    path = [...path, next]
    visits += options.terrainMemory?.visits(bot, next) || 0
    if (firstDown >= 0 && firstDown < path.length - 1 && (start.y - next.y >= 2 || broad)) {
      candidates.push({ path, firstDown, turned, visits })
    }
    if (path.length === 4) return
    follow(path, next, dir, turned, firstDown, broad, visits)
    if (!turned) for (const side of [[-dz, dx], [dz, -dx]]) follow(path, next, side, true, firstDown, broad, visits)
  }
  for (const dir of CARDINAL) follow([], start, dir, false, -1, false, 0)
  candidates.sort((a, b) => a.firstDown - b.firstDown || a.path.at(-1).y - b.path.at(-1).y
    || a.visits - b.visits || Number(a.turned) - Number(b.turned) || b.path.length - a.path.length)
  return candidates[0]?.path || []
}

module.exports = { naturalGrade, walkableGradeEdge }
