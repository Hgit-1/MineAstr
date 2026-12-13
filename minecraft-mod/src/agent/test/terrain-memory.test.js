'use strict'

const test = require('node:test'), assert = require('node:assert/strict')
const { EventEmitter } = require('node:events')
const { Vec3 } = require('vec3')
const { TerrainMemory, terrainMemoryFor, trackFootfalls } = require('../terrain-memory')

function walker() {
  const start = new Vec3(-1, 64, 3), b = Object.assign(new EventEmitter(), {
    entity: { onGround: true, position: start.offset(.5, 0, .5) },
    blockAt: p => ({ name: p.y < 64 ? 'stone' : 'air', stateId: p.y < 64 ? 1 : 0 })
  })
  return { b, start, step(p, grounded = true) {
    b.entity.position = p.offset(.5, 0, .5); b.entity.onGround = grounded; b.emit('physicsTick')
  } }
}

test('runtime tick subscription remembers grounded cells between actions, never aims, plans or midair samples', () => {
  const { b, start, step } = walker(), next = start.offset(1, 0, 0), samples = []
  let run = 'A', active = false
  const current = () => active && terrainMemoryFor(b, 'W', run, 'overworld') || null
  trackFootfalls(b, current, sample => samples.push(sample))
  step(start); active = true; step(start); b.entity.yaw = Math.PI; step(start)
  step(next, false); step(next); step(start)
  assert.deepEqual(samples.map(s => s.visits), [1, 1, 2]); assert.deepEqual(samples[1].position, next)
  active = false; step(next); active = true; assert.equal(current().visits(b, next), 1)
  run = 'B'; step(next); assert.equal(current().visits(b, start), 0)
  assert.equal(terrainMemoryFor(b, 'W', run, 'nether').visits(b, next), 0)
  assert.equal(terrainMemoryFor(b, 'W2', run, 'overworld').visits(b, next), 0)
  b.emit('end'); assert.equal(b.listenerCount('physicsTick'), 0)
})

test('revalidate visited ground and directed failures, expire failures and bound storage', () => {
  const { b, start } = walker(), mem = new TerrainMemory(), next = start.offset(1, 0, 0)
  mem.observe(b); mem.fail(b, start, next, 0)
  assert.equal(mem.blocked(b, start, next, 59999), true); assert.equal(mem.blocked(b, next, start, 5), false)
  assert.equal(mem.blocked(b, start, next, 60000), false)
  mem.fail(b, start, next, 30)
  const base = b.blockAt
  b.blockAt = p => p.equals(start.offset(0, -1, 0)) ? { name: 'water', stateId: 7 } : base(p)
  assert.equal(mem.visits(b, start), 0); assert.equal(mem.blocked(b, start, next, 40), false)
  b.blockAt = () => null; assert.equal(mem.observe(b), undefined); assert.equal(mem.visits(b, start), 0)
  b.blockAt = base
  for (let x = 0; x < 2050; x++) {
    b.entity.position = new Vec3(x + .5, 64, .5); mem.observe(b)
    const p = b.entity.position.floored(); mem.fail(b, p, p.offset(1, 0, 0), 1)
  }
  assert.equal(mem.visited.size, 2048); assert.equal(mem.failed.size, 256)
  assert.equal(mem.visits(b, new Vec3(0, 64, 0)), 0)
})
