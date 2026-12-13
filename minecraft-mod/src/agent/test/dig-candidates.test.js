'use strict'

// Round 80's "descent jitter" was not the descent: it was the scheduler being
// offered a stone face that was the floor of the tread the Bot had just cut.
// The mod refused the dig ("不能挖掉原路台阶的支撑方块"), the refusal counted as a
// failed node, and every retry forced a full replan (t=390.88 and t=409.48: two
// refusals, two round trips through soil_staircase + survey_terrain).
//
// The fix is at the candidate list, not in the descent: stone that supports a
// recorded tread is never offered as a dig target, so the refusal cannot happen.

const assert = require('node:assert/strict')
const test = require('node:test')
const { Vec3 } = require('vec3')
const { dryResourceLanding, isGatherable, isStoneFace, offerableDigTarget } = require('../dig-candidates')

const block = name => ({ name })

test('plain stone a recorded tread rests on is not offered', () => {
  // The exact pairing from round 80: a stone face is visible, but the cell is
  // the support of the tread the staircase just cut.
  assert.equal(offerableDigTarget(block('stone'), { treadSupport: true }), false)
  assert.equal(offerableDigTarget(block('cobblestone'), { treadSupport: true }), false)
  assert.equal(offerableDigTarget(block('deepslate'), { treadSupport: true }), false)
  // Standing on it is still an outright veto.
  assert.equal(offerableDigTarget(block('stone'), { supportingBot: true }), false)
  assert.equal(offerableDigTarget(block('stone'), { supportingBot: true, treadSupport: true }), false)
})

test('a plain stone face away from the route is still offered', () => {
  assert.equal(offerableDigTarget(block('stone'), {}), true)
  assert.equal(offerableDigTarget(block('cobblestone'), { supportingBot: false, treadSupport: false }), true)
  assert.equal(offerableDigTarget(block('iron_ore'), {}), true)
  assert.equal(offerableDigTarget(block('deepslate_iron_ore'), {}), true)
})

test('the tread filter covers stone only, so logs and stations stay reachable', () => {
  // A log lying on a tread, or the crafting table the plan needs, must not be
  // hidden by support bookkeeping: they are not cut to clear a shaft.
  for (const name of ['oak_log', 'jungle_log', 'crafting_table', 'furnace', 'dirt', 'grass_block']) {
    assert.equal(isGatherable(block(name)), false, `${name} is not a gatherable block`)
    assert.equal(isStoneFace(block(name)), false, `${name} is not a stone face`)
    assert.equal(offerableDigTarget(block(name), { supportingBot: true, treadSupport: true }), true,
      `${name} must not be filtered out by tread bookkeeping`)
  }
  for (const name of ['stone', 'cobblestone', 'deepslate', 'andesite', 'tuff',
    'coal_ore', 'iron_ore', 'deepslate_iron_ore', 'diamond_ore']) {
    assert.equal(isGatherable(block(name)), true, `${name} is a gatherable block`)
  }
  for (const name of ['stone', 'cobblestone', 'deepslate', 'tuff']) {
    assert.equal(isStoneFace(block(name)), true, `${name} is a stone face`)
  }
  for (const name of ['iron_ore', 'coal_ore', 'diamond_ore']) {
    assert.equal(isStoneFace(block(name)), false, `${name} is an ore, not a plain stone face`)
  }
})

test('a canopy log is offered only when the drop has a nearby dry landing', () => {
  const trunk = new Vec3(2, 70, 0)
  const solid = name => ({ name, boundingBox: 'block' })
  const air = { name: 'air', boundingBox: 'empty' }
  const profile = new Map([[70, solid('birch_log')], [66, solid('grass_block')]])
  const bot = { entity: { position: new Vec3(0.5, 69, 0.5) },
    blockAt: p => profile.has(p.y) ? profile.get(p.y) : air }
  assert.equal(dryResourceLanding(bot, trunk), null, 'the drop would be two blocks below the bot')
  profile.set(67, solid('oak_leaves'))
  assert.deepEqual(dryResourceLanding(bot, trunk), new Vec3(2, 68, 0))
  profile.set(68, { name: 'water', boundingBox: 'empty' })
  assert.equal(dryResourceLanding(bot, trunk), null)
  profile.set(68, null)
  assert.equal(dryResourceLanding(bot, trunk), null, 'an unloaded column is not a landing')
  profile.delete(68)
  assert.equal(dryResourceLanding(bot, trunk, { isForbidden: p => p.y === 68 }), null)
})

test('a ground-level trunk with log overhead can be picked up from an adjacent dry cell', () => {
  const trunk = new Vec3(2, 64, 0)
  const bot = { entity: { position: new Vec3(0.5, 64, 0.5) }, blockAt: p => {
    const trunkColumn = p.x === trunk.x && p.z === trunk.z
    const name = p.y < 64 ? 'grass_block' : trunkColumn && p.y < 67 ? 'oak_log' : 'air'
    return { name, boundingBox: name === 'air' ? 'empty' : 'block' }
  } }
  assert.deepEqual(dryResourceLanding(bot, trunk), trunk)
  assert.equal(dryResourceLanding(bot, trunk, { isForbidden: p => p.x !== trunk.x || p.z !== trunk.z }), null)
})

test('a dry stone face is favored over one with a deep drop column', () => {
  const wall = new Vec3(2, 64, 0)
  const lip = new Vec3(0, 63, 1)
  const bot = { entity: { position: new Vec3(0.5, 64, 0.5) }, blockAt: p => {
    const solid = p.equals(wall) || p.equals(lip) || (p.x === 2 && p.y <= 63) || p.y <= 60
    return { name: solid ? 'stone' : 'air', boundingBox: solid ? 'block' : 'empty' }
  } }
  assert.deepEqual(dryResourceLanding(bot, wall), wall)
  assert.equal(dryResourceLanding(bot, lip), null)
  assert.equal(offerableDigTarget(block('stone')), true, 'the fallback face can still be offered for a lower approach')
})

test('an ore is never hidden by a tread flag, only by standing on it', () => {
  // Iron is the goal. If the descent could stop on a face whose cell supported a
  // tread, that is a route bug the receipt names; hiding the ore here would make
  // the run walk past the vein it just exposed instead.
  assert.equal(offerableDigTarget(block('iron_ore'), { treadSupport: true }), true)
  assert.equal(offerableDigTarget(block('iron_ore'), { supportingBot: true }), false)
})
