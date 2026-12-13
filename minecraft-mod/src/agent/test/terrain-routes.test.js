'use strict'

const assert = require('node:assert/strict')
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')
const test = require('node:test')
const { TerrainRouteStore, runIdFromTaskId, worldKey } = require('../terrain-routes')

function temporaryStore(options = {}) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'mineastr-terrain-'))
  return { dir, store: new TerrainRouteStore(path.join(dir, 'terrain-routes.json'), options) }
}

const scope = { world: 'abc123', run: 'a'.repeat(32), kind: 'stair' }
const point = (x, y, z) => ({ x, y, z })

test('a stored staircase route is readable under the same world and run', () => {
  const { store } = temporaryStore()
  const saved = store.save(scope, {
    dimension: 'minecraft:overworld', anchor: point(0, 76, 0),
    points: [point(0, 76, 0), point(0, 75, 1), point(0, 74, 2)], mine: true
  })
  assert.equal(saved, true)
  const loaded = store.load(scope)
  assert.deepEqual(loaded.points, [point(0, 76, 0), point(0, 75, 1), point(0, 74, 2)])
  assert.equal(loaded.mine, true)
})

test('a cave return route retains the occupied cells past the first 128-cell round', () => {
  const { dir, store } = temporaryStore()
  const cave = { ...scope, kind: 'cave' }
  const points = [point(0, 64, 0), ...Array.from({ length: 140 }, (_, i) => point(3 + i, 64, 0))]
  try {
    assert.equal(store.save(cave, { dimension: 'minecraft:overworld', anchor: points[0], points }), true)
    assert.deepEqual(new TerrainRouteStore(store.file).load(cave).points, points)
  } finally { fs.rmSync(dir, { recursive: true, force: true }) }
})

test('a route is never visible to another run or another world', () => {
  const { store } = temporaryStore()
  store.save(scope, { dimension: 'minecraft:overworld', anchor: point(0, 76, 0), points: [point(0, 76, 0)] })
  assert.equal(store.load({ ...scope, run: 'b'.repeat(32) }), null)
  assert.equal(store.load({ ...scope, world: 'other000' }), null)
  assert.equal(store.load({ ...scope, kind: 'cave' }), null)
})

test('stale, foreign-dimension and malformed routes are rejected instead of trusted', () => {
  let now = 1_000_000
  const { store } = temporaryStore({ now: () => now, maxAgeMs: 60_000 })
  store.save(scope, { dimension: 'minecraft:overworld', anchor: point(0, 76, 0), points: [point(0, 76, 0)] })
  now += 61_000
  assert.equal(store.load(scope), null)

  const second = temporaryStore()
  second.store.save(scope, { dimension: 'minecraft:the_nether', anchor: point(0, 76, 0), points: [point(0, 76, 0)] })
  assert.equal(second.store.load(scope), null)

  const third = temporaryStore()
  third.store.save(scope, { dimension: 'minecraft:overworld', anchor: point(0, 76, 0),
    points: [point(Number.NaN, 76, 0), point(0, 76, 0)] })
  assert.deepEqual(third.store.load(scope).points, [point(0, 76, 0)])
})

test('a completed return clears the stored route entirely', () => {
  const { store } = temporaryStore()
  store.save(scope, { dimension: 'minecraft:overworld', anchor: point(4, 72, 4), points: [point(4, 72, 4)] })
  store.save(scope, null)
  assert.equal(store.load(scope), null)
})

test('route scope uses the survival run id, not the per-task suffix', () => {
  assert.equal(runIdFromTaskId(`surv-${'c'.repeat(32)}-0123456789abcdef`), 'c'.repeat(32))
  assert.equal(runIdFromTaskId('surv-short-0123456789abcdef'), null)
  assert.equal(runIdFromTaskId('chat'), null)
})

test('the world key is stable per data directory and different elsewhere', () => {
  assert.equal(worldKey('/saves/a/data/mineastr/agent'), worldKey('/saves/a/data/mineastr/agent'))
  assert.notEqual(worldKey('/saves/a/data/mineastr/agent'), worldKey('/saves/b/data/mineastr/agent'))
})
