'use strict'

const test = require('node:test')
const assert = require('node:assert/strict')
const { Vec3 } = require('vec3')
const { executeSurvivalAction } = require('../survival-actions')

function world(start, material) {
  const cut = new Set(), walked = [], events = []
  const bot = { entity: { position: start.offset(.5, 0, .5), onGround: true, eyeHeight: 1.62 },
    health: 20, entities: {}, world: { raycast: () => null },
    blockAt(p) {
      const name = cut.has(p.toString()) ? 'air' : material(p)
      return { name, position: p, boundingBox: name === 'air' ? 'empty' : 'block' }
    } }
  const opts = { dimension: () => 'minecraft:overworld', isForbidden: () => false, protectedAt: () => false,
    canBreak: () => true, assertActive() {}, delay: async () => {}, emit: e => events.push(e),
    digSoil: async (p, check) => { assert.ok(check()); cut.add(p.toString()) },
    navigate: async p => { walked.push(p); bot.entity.position = p.offset(.5, 0, .5) } }
  return { bot, opts, walked, cut, events, run: op => executeSurvivalAction(bot, op, {}, opts) }
}

for (const op of ['soil_staircase', 'mine_descent']) {
  test(`${op} follows an existing descending hillside without cutting or claiming a shaft`, async () => {
    const f = world(new Vec3(0, 88, 0), p => p.y < 88 - Math.max(0, Math.min(3, p.x)) ? 'dirt' : 'air')
    const result = await f.run(op)
    assert.equal(result.stop_reason, 'natural_passage')
    assert.equal(result.return_required, false)
    assert.ok(f.walked.length >= 3 && result.position.y === 85 && result.position.x >= 3)
    assert.equal(f.cut.size, 0)
  })
}

test('stone beside the player is a real dig target even high above the iron generation band', async () => {
  const face = new Vec3(1, 106, 0)
  const f = world(new Vec3(0, 106, 0), p => p.equals(face) ? 'stone' : p.y < 106 ? 'dirt' : 'air')
  f.bot.world.raycast = (origin, dir, len) => origin.plus(dir.scaled(len)).floored().equals(face) ? f.bot.blockAt(face) : null
  const result = await f.run('soil_staircase')
  assert.deepEqual(result.target, face); assert.equal(result.depth, 0); assert.equal(result.return_required, false)
  assert.deepEqual(f.walked, []); assert.equal(f.cut.size, 0)
})

test('a newly sighted dry underground gallery is walked forward without excavating its floor', async () => {
  const f = world(new Vec3(0, 43, 0), p => p.z === 0 && p.x >= 0 && p.x <= 4 && [43, 44].includes(p.y) ? 'air' : 'stone')
  const result = await f.run('mine_descent')
  assert.equal(result.stop_reason, 'natural_passage')
  assert.equal(result.can_continue, false)
  assert.deepEqual(f.walked.map(p => p.x), [1, 2, 3, 4]); assert.equal(f.cut.size, 0)
  assert.ok(f.events.some(e => e.type === 'survival_mine_gallery_walk'))
})

test('a blind probe budget applies across multiple planner calls, independent of Y', async () => {
  for (const y of [91, 20]) {
    const f = world(new Vec3(0, y, 0), p => p.y < y ? 'stone' : 'air')
    f.opts.limits = { DRY_DESCENT_LIMIT: 2, IRON_PROBE_STEPS: 3 }
    assert.equal((await f.run('mine_descent')).can_continue, true)
    const exhausted = await f.run('mine_descent')
    assert.equal(exhausted.stop_reason, 'probe_exhausted'); assert.equal(exhausted.can_continue, false)
    assert.equal(exhausted.position.y, y - 3)
    const count = f.cut.size
    assert.equal((await f.run('mine_descent')).stop_reason, 'probe_exhausted'); assert.equal(f.cut.size, count)
    const skipped = await f.run('mine_descent')
    assert.equal(skipped.stop_reason, 'probe_exhausted')
    assert.equal(skipped.probe_site_skipped, true)
    assert.equal(f.cut.size, count)
  }
})

test('an exhausted probe site survives route exit and blocks a fresh descent', async () => {
  const f = world(new Vec3(0, 91, 0), p => p.y < 91 ? 'stone' : 'air')
  f.opts.limits = { DRY_DESCENT_LIMIT: 2, IRON_PROBE_STEPS: 1 }
  const records = new Map()
  f.opts.routeScope = { world: 'w', run: 'probe-site' }
  f.opts.routeStore = {
    load: scope => records.get(scope.kind) ?? null,
    save: (scope, value) => { records.set(scope.kind, value); return true }
  }
  const exhausted = await f.run('mine_descent')
  assert.equal(exhausted.stop_reason, 'probe_exhausted')
  assert.ok(records.get('probe-sites')?.points?.length >= 1)
  const exit = await f.run('stair_exit')
  assert.equal(exit.operation, 'stair_exit')
  const fresh = world(new Vec3(0, 91, 0), p => p.y < 91 ? 'stone' : 'air')
  fresh.opts.limits = { DRY_DESCENT_LIMIT: 2, IRON_PROBE_STEPS: 1 }
  fresh.opts.routeScope = { world: 'w', run: 'probe-site' }
  fresh.opts.routeStore = {
    load: scope => records.get(scope.kind) ?? null,
    save: (scope, value) => { records.set(scope.kind, value); return true }
  }
  const cutCount = fresh.cut.size
  const skipped = await fresh.run('mine_descent')
  assert.equal(skipped.stop_reason, 'probe_exhausted')
  assert.equal(skipped.probe_site_skipped, true)
  assert.equal(fresh.cut.size, cutCount)
})

test('losing the last suitable pick ends prospecting and keeps the walked exit', async () => {
  const f = world(new Vec3(0, 71, 0), p => p.y < 71 ? 'stone' : 'air')
  f.opts.hasIronMiningTool = async () => f.walked.length < 1
  const result = await f.run('mine_descent')
  assert.equal(result.stop_reason, 'tool_missing'); assert.equal(result.can_continue, false)
  assert.ok(result.anchor && f.walked.length === 1 && result.return_required !== false)
})
