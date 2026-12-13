'use strict'

const World = require('prismarine-world')('1.21.1')

// Exercise the same voxel traversal and shape intersection as Mineflayer.
function rayWorld(blockAt) {
  const world = new World().sync
  world.getColumn = () => true
  world.getBlock = p => {
    const position = p.floored()
    const block = blockAt(position)
    return block && { boundingBox: 'block', ...block, position }
  }
  return world
}

module.exports = { rayWorld }
