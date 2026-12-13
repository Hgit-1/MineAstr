'use strict'

function taskProtectedRegions(input) {
  if (input === undefined) return []
  if (!Array.isArray(input) || input.length > 8) throw new Error('临时禁区必须是最多八个区域的数组')
  return input.map(region => {
    if (!Array.isArray(region) || region.length !== 7) throw new Error('临时禁区需要维度和两个角的坐标')
    const [dimension, ...coords] = region
    if (typeof dimension !== 'string' || dimension.length > 80 || !/^[a-z0-9_.-]+:[a-z0-9_./-]+$/.test(dimension)
        || !coords.every(n => Number.isInteger(n) && Math.abs(n) <= 30_000_000)) {
      throw new Error('临时禁区需要完整维度 ID 与有效整数坐标')
    }
    const [x1, y1, z1, x2, y2, z2] = coords
    return { dimension, minX: Math.min(x1, x2), minY: Math.min(y1, y2), minZ: Math.min(z1, z2),
      maxX: Math.max(x1, x2), maxY: Math.max(y1, y2), maxZ: Math.max(z1, z2) }
  })
}

function insideTaskRegion(regions, position, dimension) {
  if (!position || !regions.length || ![position.x, position.y, position.z].every(Number.isFinite)) return false
  const x = Math.floor(position.x), y = Math.floor(position.y), z = Math.floor(position.z)
  return regions.some(r => r.dimension === dimension && x >= r.minX && x <= r.maxX
    && y >= r.minY && y <= r.maxY && z >= r.minZ && z <= r.maxZ)
}

function hasTaskProtection(task, regions) {
  return regions.length > 0 && ['waiting_for_connection', 'running', 'suspended'].includes(task?.state)
}

module.exports = { taskProtectedRegions, insideTaskRegion, hasTaskProtection }
