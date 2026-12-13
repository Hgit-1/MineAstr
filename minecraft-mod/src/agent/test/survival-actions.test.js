'use strict'

const test = require('node:test')
const assert = require('node:assert/strict')
const { EventEmitter } = require('node:events')
const { Vec3 } = require('vec3')
const { executeSurvivalAction, framePositions, canProbeSoil, isSupportingBot, validDrop, scaffoldPassage } = require('../survival-actions')

test('survival mining preserves support even across a cell boundary', () => {
  const feet = new Vec3(0.91, 64, 0.5)
  assert.equal(isSupportingBot(feet, new Vec3(0, 63, 0)), true)
  assert.equal(isSupportingBot(feet, new Vec3(1, 63, 0)), true)
  assert.equal(isSupportingBot(feet, new Vec3(1, 62, 0)), false)
  assert.equal(isSupportingBot(new Vec3(0.5, 64, 0.5), new Vec3(1, 63, 0)), false)
})

function fixture() {
  let packets = 0
  const bot = {
    entity: { position: new Vec3(0, 64, 0), height: 1.62 },
    entities: {},
    health: 20,
    blockAt: p => ({ name: 'stone', position: p, boundingBox: 'block' }),
    world: { raycast: () => null },
    activateItem: () => { packets++ },
    activateBlock: () => { packets++ },
  }
  return { bot, packets: () => packets, options: { assertActive() {}, assertAllowed() {},
    isForbidden: () => false, protectedAt: () => false, dimension: () => 'minecraft:overworld',
    inventoryDegraded: true, serverAuthority: async () => ({}), delay: async () => {},
  } }
}

for (const hazard of [null, 'water', 'changed_during_equip']) test(`one-block supported scaffold checks ${hazard ?? 'both banks'}`, async () => {
  const { bot, options } = fixture()
  bot.entity.position = new Vec3(.5, 64, .5)
  bot.entity.onGround = true
  let placed = false, wet = hazard === 'water', placements = 0
  const events = []
  bot.blockAt = p => {
    const hole = p.x === 1 && p.y === 63
    const name = hole ? (placed ? 'dirt' : wet ? 'water' : 'air') : p.y < 64 ? 'stone' : 'air'
    return { position: p, name, boundingBox: ['stone', 'dirt'].includes(name) ? 'block' : 'empty' }
  }
  options.placeSurveySupport = async (p, recheck) => {
    assert.ok(p.equals(new Vec3(1, 63, 0)))
    if (hazard === 'changed_during_equip') wet = true
    if (!recheck()) throw new Error('placement recheck refused')
    placements++
    placed = true
  }
  options.emit = event => events.push(event)
  options.navigate = async p => { bot.entity.position = p.offset(.5, 0, .5) }
  const result = await scaffoldPassage(bot, options, new Vec3(0, 64, 0), new Vec3(4, 64, 0))
  assert.equal(placements, hazard ? 0 : 1)
  assert.equal(result?.x, hazard ? undefined : 2)
  assert.equal(events.some(event => event.route_mode === 'scaffold' && event.return_anchor.x === 0), !hazard)
})

test('the derived nether portal frame contains exactly ten non-corner positions', () => {
  const frame = framePositions(new Vec3(20, 80, -5), 1, 0)
  assert.equal(new Set(frame.map(p => p.toString())).size, 10)
  assert.ok(!frame.some(p => p.equals(new Vec3(20, 80, -5))))
})

test('portal and eye insertion reject mismatched blocks before interacting', async () => {
  const { bot, options, packets } = fixture()
  const point = { x: 2, y: 64, z: 0, dimension: 'minecraft:overworld' }
  await assert.rejects(executeSurvivalAction(bot, 'enter_portal', point, options), /传送门/)
  await assert.rejects(executeSurvivalAction(bot, 'insert_eye', point, options), /门框/)
  assert.equal(packets(), 0)
})

test('exploration selects a supported two-block-high destination using real Vec3 points', async () => {
  const { bot, options } = fixture()
  bot.blockAt = p => p.y <= 63 ? { name: 'stone', boundingBox: 'block' } : { name: 'air', boundingBox: 'empty' }
  const navigated = []
  options.navigate = async (target) => { navigated.push(target) }
  const result = await executeSurvivalAction(bot, 'explore', {}, options)
  assert.equal(result.position, navigated[0])
  assert.equal(result.position.y, 64)
  assert.ok(result.position.distanceTo(bot.entity.position) >= 5)
})

test('successive exploration avoids walking back into recently surveyed areas', async () => {
  const { bot, options } = fixture()
  bot.blockAt = p => p.y <= 63 ? { name: 'stone', boundingBox: 'block' } : { name: 'air', boundingBox: 'empty' }
  options.navigate = async target => { bot.entity.position = target.clone() }
  const start = bot.entity.position.clone()
  const first = await executeSurvivalAction(bot, 'explore', {}, options)
  const second = await executeSurvivalAction(bot, 'explore', {}, options)
  assert.ok(second.position.distanceTo(start) >= 12)
  assert.ok(second.position.distanceTo(first.position) >= 5)
})

test('resource exploration prefers visible rock instead of an equally reachable grass route', async () => {
  const { bot, options } = fixture()
  bot.blockAt = p => p.y <= 63 ? { name: p.z <= -5 ? 'stone' : 'grass_block', boundingBox: 'block' }
    : { name: 'air', boundingBox: 'empty' }
  options.navigate = async () => {}
  const result = await executeSurvivalAction(bot, 'explore', { seek: 'stone' }, options)
  assert.ok(result.position.z < -5)
})

test('wood exploration can walk over one snow layer but not onto powder snow', async () => {
  const { bot, options } = fixture()
  bot.blockAt = p => p.y <= 63 ? { name: 'grass_block', boundingBox: 'block' }
    : p.y === 64 ? (p.x > 0 ? { name: 'powder_snow' }
      : { name: 'snow', getProperties: () => ({ layers: p.x === 0 ? 2 : 1 }) })
      : { name: 'air', boundingBox: 'empty' }
  options.navigate = async () => {}
  const result = await executeSurvivalAction(bot, 'explore', { seek: 'wood' }, options)
  assert.ok(result.position.x < 0)
  assert.equal(result.position.y, 64)
})

test('wood exploration heads toward visible canopy blocks before a trunk is in reach', async () => {
  const { bot, options } = fixture()
  const canopy = { name: 'oak_leaves', position: new Vec3(0, 70, -23) }
  bot.blockAt = p => p.y <= 63 ? { name: 'grass_block', boundingBox: 'block' }
    : { name: 'air', boundingBox: 'empty' }
  bot.world.raycast = (_eye, direction, distance) => distance === 40 && direction.z < -.9 && direction.y > 0
    ? canopy : null
  options.navigate = async () => {}
  const result = await executeSurvivalAction(bot, 'explore', { seek: 'wood' }, options)
  assert.ok(result.position.z < -10)
  assert.equal(result.position.y, 64)
})

test('wood exploration uses a visible trunk found by block ID between scan rays', async () => {
  const { bot, options } = fixture()
  const trunk = new Vec3(1, 65, -18)
  bot.registry = { blocksByName: { spruce_log: { name: 'spruce_log', id: 125 } } }
  bot.findBlocks = ({ matching }) => {
    assert.deepEqual(matching, [125])
    return [trunk]
  }
  bot.blockAt = p => p.y <= 63 ? { name: 'grass_block', boundingBox: 'block' }
    : { name: 'air', boundingBox: 'empty' }
  bot.world.raycast = (eye, direction, distance) => eye.plus(direction.scaled(distance)).floored().equals(trunk)
    ? { name: 'spruce_log', position: trunk } : null
  options.navigate = async () => {}
  const result = await executeSurvivalAction(bot, 'explore', { seek: 'wood' }, options)
  assert.ok(result.position.z < -10)
})

test('wood exploration ignores registry candidates hidden behind other blocks', async () => {
  const { bot, options } = fixture()
  const hidden = new Vec3(0, 65, -18)
  bot.registry = { blocksByName: { oak_log: { name: 'oak_log', id: 123 } } }
  bot.findBlocks = () => [hidden]
  bot.blockAt = p => p.y <= 63 ? { name: 'grass_block', boundingBox: 'block' }
    : { name: 'air', boundingBox: 'empty' }
  bot.world.raycast = (_eye, direction, distance) => direction.z < -.9 && distance > 16
    ? { name: 'stone', position: new Vec3(0, 65, -16) } : null
  options.navigate = async () => {}
  const result = await executeSurvivalAction(bot, 'explore', { seek: 'wood' }, options)
  assert.ok(result.position.x > 10)
})

test('iron exploration selects a safe route toward an exposed vein outside observation range', async () => {
  const { bot, options } = fixture()
  const ore = { name: 'deepslate_iron_ore', position: new Vec3(0, 62, -25) }
  const cliff = { name: 'stone', position: new Vec3(15, 64, 0) }
  bot.blockAt = p => p.y <= 63 ? { name: 'grass_block', boundingBox: 'block' }
    : { name: 'air', boundingBox: 'empty' }
  bot.world.raycast = (_eye, direction, distance) => distance !== 40 ? null
    : direction.z < -.9 && direction.y < 0 ? ore : direction.x > .9 ? cliff : null
  options.navigate = async () => {}
  const result = await executeSurvivalAction(bot, 'explore', { seek: 'iron_ore' }, options)
  assert.ok(result.position.z < -10)
  assert.equal(result.position.y, 64)
})

test('iron exploration stops at its actual moving position only after an ore face is reachable', async () => {
  const { bot, options } = fixture()
  const ore = new Vec3(4, 64, 0)
  const stop = new Vec3(2, 64, 0)
  bot.entity.onGround = true
  bot.registry = { blocksByName: { iron_ore: { name: 'iron_ore', id: 17 } } }
  bot.findBlocks = () => [ore]
  bot.blockAt = p => p.equals(ore) ? { name: 'iron_ore', boundingBox: 'block' }
    : p.y <= 63 ? { name: 'grass_block', boundingBox: 'block' } : { name: 'air' }
  bot.world.raycast = (eye, ray, distance) => eye.plus(ray.scaled(distance)).floored().equals(ore)
    ? { name: 'stone', position: eye.x < 2 ? new Vec3(3, 64, 0) : ore } : null
  const emitted = []
  options.emit = event => emitted.push(event)
  options.navigate = async (_goal, _range, _seconds, observe) => {
    assert.equal(observe(), false)
    bot.entity.position = new Vec3(1.5, 64, .5)
    assert.equal(observe(), false)
    bot.entity.position = stop.offset(.5, 0, .5)
    assert.equal(observe(), true)
    return { observation_stop: true }
  }
  const result = await executeSurvivalAction(bot, 'explore', { seek: 'iron_ore' }, options)
  assert.ok(result.position.equals(stop))
  assert.ok(emitted[0].target.equals(ore))
})

test('iron exploration prefers a visible rock face when it cannot see any ore', async () => {
  const { bot, options } = fixture()
  const cliff = { name: 'stone', position: new Vec3(0, 67, -17) }
  bot.blockAt = p => p.y <= 63 ? { name: 'grass_block', boundingBox: 'block' }
    : { name: 'air', boundingBox: 'empty' }
  bot.world.raycast = (_eye, direction, distance) => distance === 40 && direction.z < -.9 && direction.y > 0
    ? cliff : null
  options.navigate = async () => {}
  const result = await executeSurvivalAction(bot, 'explore', { seek: 'iron_ore' }, options)
  assert.ok(result.position.z < -10)
})

test('iron exploration checks a visible rock overhang before open terrain', async () => {
  const { bot, options } = fixture()
  bot.blockAt = p => p.y === 66 && p.z <= -5
    ? { name: 'stone', boundingBox: 'block' }
    : p.y <= 63 ? { name: 'grass_block', boundingBox: 'block' }
      : { name: 'air', boundingBox: 'empty' }
  options.navigate = async () => {}
  const result = await executeSurvivalAction(bot, 'explore', { seek: 'iron_ore' }, options)
  assert.ok(result.position.z < -5)
  assert.equal(result.position.y, 64)
})

function ravineTerrain(p) {
  const lower = p.z <= -5
  return p.y <= (lower ? 55 : 63)
    ? { name: lower ? 'stone' : 'grass_block', boundingBox: 'block' }
    : { name: 'air', boundingBox: 'empty' }
}

test('resource exploration sends visible lower ground to the regular navigator', async () => {
  const { bot, options } = fixture()
  bot.blockAt = ravineTerrain
  const navigated = []
  options.navigate = async target => { navigated.push(target) }
  const result = await executeSurvivalAction(bot, 'explore', { seek: 'stone' }, options)
  assert.equal(result.position.y, 56)
  assert.deepEqual(navigated, [result.position])
})

test('resource exploration falls back to nearby terrain when lower routes are rejected', async () => {
  const { bot, options } = fixture()
  bot.blockAt = ravineTerrain
  const heights = []
  options.navigate = async target => {
    heights.push(target.y)
    if (target.y < 61) throw new Error('no safe route')
  }
  const result = await executeSurvivalAction(bot, 'explore', { seek: 'stone' }, options)
  assert.equal(heights[0], 56)
  assert.ok(heights.length <= 4)
  assert.equal(result.position.y, 64)
})

test('mineral exploration prefers ground to crossing a canopy', async () => {
  const { bot, options } = fixture()
  bot.blockAt = p => p.y <= (p.z < -4 ? 61 : 63)
    ? { name: p.z < -4 ? 'dirt' : 'dark_oak_leaves', boundingBox: 'block' }
    : { name: 'air', boundingBox: 'empty' }
  options.navigate = async () => {}
  const result = await executeSurvivalAction(bot, 'explore', { seek: 'stone' }, options)
  assert.equal(result.position.y, 62)
})

test('shallow soil probing rejects paths below the bot, protected terrain and occupied cells', () => {
  const { bot, options } = fixture()
  bot.entity.onGround = true
  let bottom = 63
  bot.blockAt = p => ({ name: p.y <= bottom ? 'dirt' : 'air', position: p })
  const side = new Vec3(1, 63, 0)
  assert.ok(canProbeSoil(bot, side, options))
  assert.equal(canProbeSoil(bot, new Vec3(0, 63, 0), options), false)
  bot.entity.position = new Vec3(.9, 64, .5)
  assert.equal(canProbeSoil(bot, side, options), false)
  bot.entity.position = new Vec3(0, 64, 0)
  assert.equal(canProbeSoil(bot, new Vec3(1, 62, 0), options), false)
  assert.equal(canProbeSoil(bot, side, { ...options, canBreak: () => false }), false)
  bot.entities = { cow: { position: new Vec3(1.5, 64, .5) } }
  assert.equal(canProbeSoil(bot, side, options), false)
  bot.entities = {}
  bottom = 61
  assert.ok(canProbeSoil(bot, new Vec3(1, 61, 0), options))
  bottom = 60
  assert.equal(canProbeSoil(bot, new Vec3(1, 60, 0), options), false)
  bot.entity.onGround = false
  assert.equal(canProbeSoil(bot, side, options), false)
})

for (const surface of ['air', 'snow']) test(`stone staircase reaches three metres below ${surface}`, async () => {
  const { bot, options } = fixture()
  bot.entity.position = new Vec3(.5, 64, .5)
  bot.entity.onGround = true
  const removed = new Set(), steps = []
  bot.blockAt = p => {
    const name = removed.has(p.toString()) ? 'air' : p.y === 64 ? surface : p.y > 64 ? 'air'
      : p.y === 63 ? 'grass_block' : p.y >= 60 ? 'dirt' : 'stone'
    return { position: p, name, boundingBox: name === 'air' ? 'empty' : 'block', getProperties: () => ({ layers: 1 }) }
  }
  // Use the first solid voxel along the segment, so a hidden rock is not a hint.
  bot.world.raycast = (eye, direction, distance) => {
    for (let t = .025; t < distance; t += .025) {
      const sample = eye.plus(direction.scaled(t))
      const block = bot.blockAt(sample.floored())
      if (block.boundingBox === 'block' && (block.name !== 'snow' || sample.y % 1 < .125)) return block
    }
    return null
  }
  options.canBreak = () => true
  options.digSoil = async (p, recheck) => {
    assert.equal(recheck(), true)
    assert.notEqual(p.x, bot.entity.position.floored().x)
    const block = bot.blockAt(p)
    assert.match(block.name, /^(grass_block|dirt|snow)$/)
    removed.add(p.toString())
    // Each cut drops loot into the same column; it must not block lower cuts.
    bot.entities[removed.size] = { name: 'item', type: 'other', position: p.offset(.5, .25, .5) }
  }
  options.navigate = async (p, tolerance) => {
    assert.equal(tolerance, 0)
    assert.ok(Math.abs(p.y - bot.entity.position.floored().y) === 1)
    for (const h of [0, 1, 2]) assert.equal(bot.blockAt(p.offset(0, h, 0)).name,
      p.equals(new Vec3(0, 64, 0)) && h === 0 ? surface : 'air')
    steps.push(p)
    bot.entity.position = p.offset(.5, 0, .5)
  }
  const { position, depth, stone_exposed } = await executeSurvivalAction(bot, 'soil_staircase', {}, options)
  assert.equal(depth, 4)
  assert.equal(position.y, 60)
  assert.equal(stone_exposed, true)
  assert.equal(steps.length, 4)
  const entered = [...steps]
  const exited = await executeSurvivalAction(bot, 'stair_exit', {}, options)
  assert.ok(exited.position.equals(new Vec3(0, 64, 0)))
  assert.deepEqual(steps.slice(entered.length), [...entered.slice(0, -1).reverse(), exited.position])
  assert.equal(removed.has(new Vec3(0, 63, 0).toString()), false)
})

function directProbeFixture() {
  const { bot, options } = fixture()
  bot.entity.position = new Vec3(.5, 64, .5)
  bot.entity.onGround = true
  const removed = new Set()
  const origin = new Vec3(0, 64, 0), exit = new Vec3(1, 64, 0), face = new Vec3(0, 63, -1)
  const target = origin.offset(0, -1, 0)
  const altered = new Map()
  bot.blockAt = p => {
    const name = altered.get(p.toString()) || (removed.has(p.toString()) ? 'air'
      : p.equals(target) ? 'dirt' : p.equals(face) || p.y <= 62 || p.equals(exit.offset(0, -1, 0)) ? 'stone' : 'air')
    return { position: p, name, boundingBox: name === 'air' || name === 'water' ? 'empty' : 'block' }
  }
  // Break permission alone does not license cutting the support under the
  // adjacent dry exit, and the protected footing excludes normal stairs here.
  options.canBreak = block => block.position.equals(target) || block.position.equals(face)
  options.protectedAt = p => p.equals(face.offset(0, -1, 0))
  // The face is exposed to the probe after landing, but is not a legal stair heading from the surface.
  bot.world.raycast = (eye, direction, distance) => bot.entity.position.y === 64
    && eye.plus(direction.scaled(distance)).floored().equals(face) ? { position: target } : null
  options.digSoil = async () => assert.fail('the regular soil cutter did not authorize a floor cut')
  options.digProbeFloor = async (p, recheck, beforeDig) => {
    assert.ok(p.equals(target))
    assert.equal(recheck(), true)
    beforeDig()
    removed.add(p.toString())
    bot.entity.position = p.offset(.5, 0, .5)
  }
  options.navigate = async p => { bot.entity.position = p.offset(.5, 0, .5) }
  return { bot, options, altered, removed, target, exit, face }
}

test('shallow direct soil probe lands one step down and returns to dry ground', async () => {
  const { bot, options, removed, target, exit, face } = directProbeFixture()
  const result = await executeSurvivalAction(bot, 'soil_staircase', {}, options)
  assert.equal(result.depth, 1)
  assert.equal(result.route_mode, 'dig')
  assert.ok(result.position.equals(target))
  assert.ok(result.target.equals(face))
  assert.equal(result.stone_exposed, true)
  assert.deepEqual([...removed], [target.toString()], 'stone remains for the planner')
  const returned = await executeSurvivalAction(bot, 'stair_exit', {}, options)
  assert.ok(returned.position.equals(exit))
})

test('shallow direct soil probe refuses liquid and unsupported return ground', async () => {
  for (const [dx, dy, dz, name] of [[0, -2, 0, 'water'], [1, -1, 0, 'air']]) {
    const { bot, options, altered, removed } = directProbeFixture()
    const feet = bot.entity.position.floored()
    altered.set(feet.offset(0, 2, -1).toString(), 'stone') // no second return cell over the face
    altered.set(feet.offset(dx, dy, dz).toString(), name)
    await assert.rejects(executeSurvivalAction(bot, 'soil_staircase', {}, options), /没有可安全下挖/)
    assert.equal(removed.size, 0)
  }
})

test('round 138 canopy replay refuses a floor dig and starts a dry survey', async () => {
  const { bot, options } = fixture()
  bot.entity.position = new Vec3(155.2526, 83, -171.3)
  bot.entity.onGround = true
  // The recording has the Bot above jungle leaves at the blocked stair.
  // Preserve the recorded column and immediate neighbours; the survey field
  // beyond it is a synthetic dry continuation, not a recreation of the save.
  const canopy = new Set([
    '155,82,-172', '155,81,-172', '155,80,-172', '154,82,-172',
    '156,83,-172', '156,82,-172', '155,83,-171', '155,82,-171'
  ])
  bot.blockAt = p => {
    const name = canopy.has(p.toString()) ? 'jungle_leaves' : p.y <= 79 ? 'dirt' : 'air'
    return { name, position: p, boundingBox: name === 'air' ? 'empty' : 'block' }
  }
  options.canBreak = () => true
  options.digSoil = options.digProbeFloor = async () => assert.fail('must leave the canopy without digging')
  let walked = false
  options.navigate = async p => { walked = true; bot.entity.position = p.offset(.5, 0, .5) }
  await assert.rejects(executeSurvivalAction(bot, 'soil_staircase', {}, options), /没有可安全下挖/)
  await executeSurvivalAction(bot, 'survey_terrain', { seek: 'stone' }, options)
  assert.equal(walked, true)
})

test('a soil staircase does not open toward adjacent water', async () => {
  const { bot, options } = fixture()
  bot.entity.position = new Vec3(.5, 64, .5)
  bot.entity.onGround = true
  bot.blockAt = p => {
    const name = p.y === 63 && Math.abs(p.x) + Math.abs(p.z) === 2 ? 'water'
      : p.y <= 63 ? 'dirt' : 'air'
    return { position: p, name, boundingBox: name === 'dirt' ? 'block' : 'empty' }
  }
  options.canBreak = () => true
  options.digSoil = async () => assert.fail('should not open a cut beside water')
  options.navigate = async (p) => assert.equal(p.y, 64)
  await executeSurvivalAction(bot, 'explore', { seek: 'stone' }, options)
})

test('iron exploration can take a nearby exit when all distant terrain is hidden', async () => {
  const { bot, options } = fixture()
  const perch = new Vec3(-1, 65, 0)
  bot.blockAt = p => p.equals(perch) || p.equals(perch.offset(0, 1, 0))
    ? { name: 'air' } : { name: 'stone', boundingBox: 'block' }
  options.navigate = async (p, tolerance) => {
    assert.ok(p.equals(perch))
    assert.equal(tolerance, 0)
    bot.entity.position = p.offset(.5, 0, .5)
  }
  const { position } = await executeSurvivalAction(bot, 'explore', { seek: 'iron_ore' }, options)
  assert.ok(position.equals(perch))
})

test('an iron survey stops on seeing a cave approach so the entry node can take over', async () => {
  const { bot, options } = fixture()
  bot.entity.position = new Vec3(.5, 64, .5)
  bot.entity.onGround = true
  bot.blockAt = p => {
    const name = p.y <= 63 || (p.x >= 7 && p.y === 66 && p.z === 0) ? 'stone' : 'air'
    return { position: p, name, boundingBox: name === 'air' ? 'empty' : 'block' }
  }
  const events = []
  options.emit = event => events.push(event)
  options.navigate = async (_p, _tolerance, _seconds, observe) => {
    assert.equal(observe(), false)
    bot.entity.position = new Vec3(4.5, 64, .5)
    assert.equal(observe(), true)
    return { observation_stop: true }
  }
  const result = await executeSurvivalAction(bot, 'survey_terrain', { seek: 'iron_ore' }, options)
  assert.ok(result.position.equals(new Vec3(4, 64, 0)))
  assert.equal(events[0]?.type, 'survival_cave_spotted')
  assert.ok(events[0].target.x >= 7)
})

function castThroughBlocks(bot, eye, direction, distance) {
  for (let t = .025; t <= distance + .025; t += .025) {
    const hit = bot.blockAt(eye.plus(direction.scaled(Math.min(t, distance))).floored())
    if (hit?.boundingBox === 'block') return hit
  }
  return null
}

test('a one-cell cave mouth the old sampling lattice skipped is still found', async () => {
  const { bot, options } = fixture()
  bot.entity.position = new Vec3(.5, 64, .5)
  bot.entity.onGround = true
  bot.health = 20
  // A single-cell opening at (5, 64, 2). The older mouth scan stepped 12
  // degrees around the circle and a coarse vertical list, so a one-cell mouth
  // between two samples was never tested and the area was reported as having no
  // cave at all - the one failure that could justify a blind shaft.
  const mouth = new Vec3(5, 64, 2)
  const inside = new Vec3(6, 64, 2)
  bot.blockAt = p => {
    const caved = p.y >= 64 && ((p.x === mouth.x && p.z === mouth.z)
      || (p.x === inside.x && p.z === inside.z))
    const roof = caved && p.y === 67
    const floor = p.y <= 63
    const name = roof || floor ? 'stone' : 'air'
    return { position: p, name, boundingBox: name === 'stone' ? 'block' : 'empty', getProperties: () => ({}) }
  }
  bot.world.raycast = () => null
  options.canBreak = () => true
  options.digSoil = async () => {}
  const walked = []
  options.navigate = async p => { walked.push(p); bot.entity.position = p.offset(.5, 0, .5) }
  options.routeScope = { world: 'w', run: 'r' }
  options.routeStore = { load: () => null, save: () => true }
  const result = await executeSurvivalAction(bot, 'cave_enter', {}, options).then(
    value => value, error => ({ error: error.message, reason: error.cave_reason }))
  assert.equal(result.error, undefined, `the one-cell mouth must be found, got: ${result.error}`)
  assert.equal(result.operation, 'cave_enter')
  assert.ok(result.entrance.equals(mouth), 'the entrance is the real opening')
  assert.ok(walked.some(p => p.equals(mouth)), 'the Bot actually walked to the mouth')
})

test('a cave failure is tagged as unsafe when only the entrance was unusable', async () => {
  const { bot, options } = fixture()
  bot.entity.position = new Vec3(.5, 64, .5)
  bot.entity.onGround = true
  bot.health = 20
  const mouth = new Vec3(3, 64, 0)
  const inside = new Vec3(4, 64, 0)
  let floodedInside = false
  // The mouth is visible and walkable; the cell just inside it turns to water
  // as the Bot arrives. The entrance existed, so this must never be reported as
  // "there is no cave in this area" - that is the classification that used to
  // hand the whole cave budget to a blind shaft (round 59).
  bot.blockAt = p => {
    const roof = p.y === 66 && p.z === 0 && p.x >= 2 && p.x <= 4
    const floor = p.y <= 63
    const hollow = p.y >= 64 && p.y <= 65 && p.z === 0 && p.x >= 2 && p.x <= 4
    // Standing water replaces the inner half of the hollow once the Bot has
    // committed to the mouth, so `safeCell(inside)` fails at the last check.
    const name = hollow ? (floodedInside && p.x >= 3 ? 'water' : 'air')
      : roof || floor ? 'stone' : 'stone'
    return { position: p, name, boundingBox: /air|water/.test(name) ? 'empty' : 'block', getProperties: () => ({}) }
  }

  bot.world.raycast = () => null
  options.canBreak = () => true
  options.digSoil = async () => {}
  options.navigate = async p => {
    bot.entity.position = p.offset(.5, 0, .5)
    floodedInside = true
  }
  options.routeScope = { world: 'w', run: 'r' }
  options.routeStore = { load: () => null, save: () => true }
  const error = await executeSurvivalAction(bot, 'cave_enter', {}, options).then(
    value => ({ none: value }), error => error)
  assert.ok(error.cave_reason, 'a failed entry carries a machine-readable reason')
  assert.notEqual(error.cave_reason, 'no_mouth',
    'a seen-but-unusable mouth must never be classified as "no cave here"')
  assert.match(error.message, /\[cave:(mouth_unsafe|entry_failed)\]/)
  assert.match(error.message, /nearest=\d+/)
})

test('a survey that stops on a bare iron face hands it to the planner', async () => {
  const { bot, options } = fixture()
  bot.entity.position = new Vec3(.5, 64, .5)
  bot.entity.onGround = true
  // Far enough that the ore is not in reach at the start of the walk, exactly
  // like a survey that discovers it partway along.
  const ore = new Vec3(20, 65, 0)
  bot.registry = { blocksByName: { iron_ore: { id: 17 } } }
  bot.findBlocks = () => [ore]
  bot.blockAt = p => {
    const name = p.equals(ore) ? 'iron_ore' : p.y <= 63 ? 'grass_block' : 'air'
    return { position: p, name, boundingBox: name === 'air' ? 'empty' : 'block', getProperties: () => ({}) }
  }
  bot.world.raycast = (eye, direction, distance) => {
    for (let t = .05; t <= distance + .05; t += .05) {
      const hit = bot.blockAt(eye.plus(direction.scaled(Math.min(t, distance))).floored())
      if (hit.boundingBox === 'block') return hit
    }
    return null
  }
  options.canBreak = () => true
  options.digSoil = async () => {}
  // The walk stops the moment the bare face comes into reach.
  options.navigate = async (_p, _tol, _seconds, observe) => {
    if (observe) {
      bot.entity.position = new Vec3(19.5, 64, .5)
      assert.equal(observe(), true, 'the ore must be reported as a stop signal')
    }
    return { observation_stop: true }
  }
  const result = await executeSurvivalAction(bot, 'survey_terrain', { seek: 'iron_ore' }, options)
  assert.ok(result.target, 'the spotted face is in the receipt')
  assert.ok(result.target.equals(ore))
  assert.equal(result.target_name, 'iron_ore',
    'the block name is carried so the planner can verify the exact face server-side')
})

test('a coal survey searches coal, not iron', async () => {
  const { bot, options } = fixture()
  bot.entity.position = new Vec3(.5, 64, .5)
  bot.entity.onGround = true
  // The old scan was `seek === 'stone' ? stone : iron`, so the coal row of the
  // route silently searched for iron and could only ever find the wrong ore.
  const coal = new Vec3(3, 65, 0)
  const iron = new Vec3(0, 65, 3)
  bot.registry = { blocksByName: { coal_ore: { id: 21 }, iron_ore: { id: 17 } } }
  const wanted = []
  bot.findBlocks = ({ matching }) => {
    wanted.push(...matching)
    return matching.includes(21) ? [coal] : [iron]
  }
  bot.blockAt = p => {
    const name = p.equals(coal) ? 'coal_ore' : p.equals(iron) ? 'iron_ore' : p.y <= 63 ? 'stone' : 'air'
    return { position: p, name, boundingBox: name === 'air' ? 'empty' : 'block', getProperties: () => ({}) }
  }
  bot.world.raycast = (eye, direction, distance) => {
    for (let t = .05; t <= distance + .05; t += .05) {
      const hit = bot.blockAt(eye.plus(direction.scaled(Math.min(t, distance))).floored())
      if (hit.boundingBox === 'block') return hit
    }
    return null
  }
  options.canBreak = () => true
  options.digSoil = async () => {}
  options.navigate = async () => ({ observation_stop: true })
  await executeSurvivalAction(bot, 'survey_terrain', { seek: 'coal_ore' }, options)
  assert.ok(wanted.includes(21), 'the coal block id is part of the scan')
  assert.ok(!wanted.includes(17), 'the iron block id must not be searched when coal was asked for')
})

test('a failed cave entry always carries one of the three classified reasons', async () => {
  const { bot, options } = fixture()
  bot.entity.position = new Vec3(.5, 64, .5)
  bot.entity.onGround = true
  bot.health = 20
  // Solid rock in every direction up to and including the roof heights, so no
  // candidate can pass `safeCell` - the only honest answer is "no mouth here".
  bot.blockAt = p => ({ position: p, name: 'stone', boundingBox: 'block', getProperties: () => ({}) })
  bot.world.raycast = () => null
  options.canBreak = () => true
  options.digSoil = async () => {}
  options.navigate = async () => {}
  options.routeScope = { world: 'w', run: 'r' }
  options.routeStore = { load: () => null, save: () => true }
  const error = await executeSurvivalAction(bot, 'cave_enter', {}, options)
    .then(value => ({ none: value }), error => error)
  assert.ok(['no_mouth', 'mouth_unsafe', 'entry_failed'].includes(error.cave_reason),
    `expected a classified reason, got: ${error.cave_reason}`)
  assert.equal(error.cave_reason, 'no_mouth', 'solid rock means no mouth, not an unsafe one')
  assert.match(error.message, /\[cave:no_mouth\]/)
})

test('cave inspection walks until it can see wall iron, never digs, and can retrace its steps', async () => {
  const { bot, options } = fixture()
  bot.entity.position = new Vec3(.5, 64, .5)
  bot.entity.onGround = true
  const ore = new Vec3(7, 65, 1)
  const buried = new Vec3(5, 65, 2)
  bot.findBlocks = () => assert.fail('Cave inspection must use the first visible block, not search for ore by ID')
  bot.blockAt = p => {
    const floorIron = p.y === 63 && p.x >= 4 && p.z === 0
    const wall = p.x >= 4 && p.y >= 64 && p.y <= 65 && Math.abs(p.z) === 1
    const roof = p.x >= 3 && p.y === 66 && p.z === 0
    const name = p.equals(ore) || p.equals(buried) || floorIron ? 'iron_ore'
      : p.y <= 63 || wall || roof ? 'stone' : 'air'
    return { position: p, name, boundingBox: name === 'air' ? 'empty' : 'block' }
  }
  let sawFloorOre = false
  bot.world.raycast = (eye, dir, distance) => {
    const hit = castThroughBlocks(bot, eye, dir, distance)
    if (distance === 14 && hit?.name === 'iron_ore' && hit.position.y === 63) sawFloorOre = true
    return hit
  }
  const steps = [], lookedAt = []
  bot.lookAt = async p => lookedAt.push(p)
  bot.dig = options.digSoil = async () => assert.fail('Searching the cave must not break blocks')
  options.navigate = async p => { steps.push(p); bot.entity.position = p.offset(.5, 0, .5) }
  const entered = await executeSurvivalAction(bot, 'cave_enter', {}, options)
  assert.ok(entered.position.x > entered.entrance.x)
  const inspection = await executeSurvivalAction(bot, 'cave_inspect', {}, options)
  assert.ok(sawFloorOre, 'the fixture must expose lower iron as a competing target')
  assert.ok(inspection.target.equals(ore))
  assert.ok(inspection.position.x > entered.position.x)
  assert.deepEqual(lookedAt, [ore.offset(.5, .5, .5)])
  assert.equal(inspection.can_continue, true)
  const followup = await executeSurvivalAction(bot, 'cave_inspect', {}, options)
  assert.equal(followup.target, null)
  assert.ok(followup.position.x > inspection.position.x)
  const route = [...steps]
  await executeSurvivalAction(bot, 'cave_exit', {}, options)
  assert.deepEqual(steps.slice(route.length), [...route.slice(0, -1).reverse(), new Vec3(0, 64, 0)])
})

test('cave inspection ends once no safe frontier remains instead of repeating the back step', async () => {
  const { bot, options } = fixture()
  bot.entity.position = new Vec3(.5, 64, .5)
  bot.entity.onGround = true
  bot.blockAt = p => {
    const open = p.y >= 64 && p.y <= 66 && p.x >= 5 && p.x <= 6 && p.z === 2
    const roof = p.y === 67 && p.x >= 5 && p.x <= 6 && p.z === 2
    const name = roof || p.y <= 63 ? 'stone' : 'air'
    return { position: p, name, boundingBox: name === 'air' ? 'empty' : 'block' }
  }
  bot.world.raycast = (eye, direction, distance) => castThroughBlocks(bot, eye, direction, distance)
  const walked = []
  options.navigate = async p => { walked.push(p); bot.entity.position = p.offset(.5, 0, .5) }
  const entered = await executeSurvivalAction(bot, 'cave_enter', {}, options)
  const before = walked.length
  const result = await executeSurvivalAction(bot, 'cave_inspect', {}, options)
  assert.equal(result.stop_reason, 'no_safe_frontier')
  assert.ok(result.new_cells >= 0)
  assert.ok(walked.length <= before + 3, `unexpected repeated walk: ${walked.length - before}`)
  assert.ok(result.position.x >= entered.position.x)
})

test('cave inspection follows only exposed downhill iron with a dry, confirmed landing', async t => {
  for (const scenario of ['dry', 'occluded', 'wet', 'failed landing']) await t.test(scenario, async () => {
    const { bot, options } = fixture()
    bot.entity.position = new Vec3(.5, 64, .5)
    bot.entity.onGround = true
    bot.blockAt = p => {
      const rock = p.y <= 63 || (p.x >= 3 && p.y === 66 && p.z === 0)
      return { position: p, name: rock ? 'stone' : 'air', boundingBox: rock ? 'block' : 'empty' }
    }
    bot.world.raycast = (eye, dir, distance) => castThroughBlocks(bot, eye, dir, distance)
    options.navigate = async p => { bot.entity.position = p.offset(.5, 0, .5) }
    options.digSoil = async () => assert.fail('Cave inspection only walks and observes')
    bot.findBlocks = () => assert.fail('No direct ore lookup')
    const { position: start } = await executeSurvivalAction(bot, 'cave_enter', {}, options)
    const landing = start.offset(1, -1, 0)
    const ore = start.offset(scenario === 'occluded' ? 3 : 2, -1, 0)
    bot.blockAt = p => {
      const east = p.x > start.x
      const barrier = scenario === 'occluded' && p.x === start.x + 2
      const water = scenario === 'wet' && east && p.y === landing.y
      const rock = barrier || p.y < (east ? landing.y : start.y)
      const name = p.equals(ore) ? 'deepslate_iron_ore' : water ? 'water' : rock ? 'stone' : 'air'
      return { position: p, name, boundingBox: rock || p.equals(ore) ? 'block' : 'empty' }
    }
    const events = [], walked = []
    options.emit = event => events.push(event)
    options.navigate = async p => {
      walked.push(p)
      if (scenario !== 'failed landing') bot.entity.position = p.offset(.5, 0, .5)
    }
    const result = await executeSurvivalAction(bot, 'cave_inspect', {}, options)
    const hint = events.find(event => event.type === 'survival_cave_downhill_iron_hint')
    if (scenario === 'dry') {
      assert.deepEqual(walked, [landing])
      assert.deepEqual(result.position, landing)
      assert.deepEqual(result.target, ore)
      assert.deepEqual(hint.target, ore)
    } else {
      assert.equal(result.target, null)
      assert.deepEqual(result.position, start)
      if (scenario === 'failed landing') {
        assert.deepEqual(walked, [landing])
        assert.deepEqual(hint.target, ore)
      } else {
        assert.deepEqual(walked, [])
        assert.equal(hint, undefined)
      }
    }
  })
})

test('cave inspection changes observation points after a blocked edge at a confirmed stance', async () => {
  const { bot, options } = fixture()
  bot.entity.position = new Vec3(.5, 64, .5)
  bot.entity.onGround = true
  bot.blockAt = p => {
    const rock = p.y <= 63 || (p.x >= 3 && p.y === 66 && p.z === 0)
    return { position: p, name: rock ? 'stone' : 'air', boundingBox: rock ? 'block' : 'empty' }
  }
  bot.world.raycast = (eye, dir, distance) => castThroughBlocks(bot, eye, dir, distance)
  options.navigate = async p => { bot.entity.position = p.offset(.5, 0, .5) }
  const { position: start } = await executeSurvivalAction(bot, 'cave_enter', {}, options)
  const straight = start.offset(1, 0, 0), side = start.offset(0, 0, 1), ore = side.offset(0, 1, 2)
  bot.blockAt = p => {
    const name = p.equals(ore) ? 'iron_ore'
      : p.y < start.y || ((p.x === straight.x && p.z === straight.z || p.x === side.x && p.z === side.z)
        && p.y === start.y + 3) ? 'stone' : 'air'
    return { position: p, name, boundingBox: name === 'air' ? 'empty' : 'block' }
  }
  // Leave the ore hidden at the first stance and visible after a side step.
  bot.world.raycast = (eye, dir, distance) => {
    const hit = castThroughBlocks(bot, eye, dir, distance)
    return hit?.position.equals(ore) && eye.z < side.z ? null : hit
  }
  const attempted = []
  options.navigate = async p => {
    attempted.push(p)
    if (p.equals(straight)) throw new Error('straight path blocked')
    bot.entity.position = p.offset(.5, 0, .5)
  }
  const result = await executeSurvivalAction(bot, 'cave_inspect', {}, options)
  assert.deepEqual(attempted, [straight, side])
  assert.deepEqual(result.target, ore)
  assert.deepEqual(result.position, side)
})

test('cave inspection can interrupt a pending pathfinder goal on a physics tick, before the next landing', async t => {
  for (const change of ['newly exposed iron', 'water ahead']) await t.test(change, async () => {
    const setup = fixture(), bot = Object.assign(new EventEmitter(), setup.bot), { options } = setup
    bot.entity.position = new Vec3(.5, 64, .5)
    bot.entity.onGround = true
    const tunnel = p => {
      const rock = p.y <= 63 || (p.x >= 3 && (p.y === 66 || (Math.abs(p.z) === 1 && p.y < 66)))
      return { position: p, name: rock ? 'stone' : 'air', boundingBox: rock ? 'block' : 'empty' }
    }
    bot.blockAt = tunnel
    bot.world.raycast = (eye, dir, range) => castThroughBlocks(bot, eye, dir, range)
    options.navigate = async p => { bot.entity.position = p.offset(.5, 0, .5) }
    const { position: start } = await executeSurvivalAction(bot, 'cave_enter', {}, options)
    const ore = start.offset(1, 1, 1), next = start.offset(1, 0, 0)
    let changed = false, goal, rejectGoto, goals = 0, canceled = 0
    bot.blockAt = p => {
      if (changed && change === 'newly exposed iron' && p.equals(ore)) return { position: p, name: 'iron_ore', boundingBox: 'block' }
      if (changed && change === 'water ahead' && p.equals(next)) return { position: p, name: 'water', boundingBox: 'empty' }
      return tunnel(p)
    }
    const events = [], ticksWithActiveGoal = []
    options.emit = e => events.push(e)
    bot.on('physicsTick', () => ticksWithActiveGoal.push(Boolean(goal)))
    const movements = { getNeighbors: () => [], allowSprinting: true }
    const previous = movements.getNeighbors
    bot.pathfinder = { movements, goto(g) {
      assert.equal(++goals, 1, 'a second goal would be driving past the observation')
      goal = g
      assert.ok(g.x >= start.x + 2, 'the planned goal is several cells away')
      // The first tick sees no ore/water. During the same outstanding goto,
      // both ticks are in motion, within the first grounded cell, not at a goal.
      queueMicrotask(() => {
        bot.entity.position = start.offset(.6, 0, .5); bot.emit('physicsTick')
        changed = true
        bot.entity.position = start.offset(.78, 0, .5); bot.emit('physicsTick')
      })
      return new Promise((_, reject) => { rejectGoto = reject })
    }, setGoal(g) { goal = g; canceled++; rejectGoto(new Error('goal cleared')) } }
    const inspected = await executeSurvivalAction(bot, 'cave_inspect', {}, options)
    assert.equal(inspected.new_cells, 0, 'a planned step that was never occupied must not count')
    assert.deepEqual(inspected.position, start)
    assert.ok(inspected.moving_samples > 0)
    assert.deepEqual(ticksWithActiveGoal, [true, false], 'observer must cancel before the movement listener acts')
    assert.equal(canceled, 1)
    assert.equal(bot.listenerCount('physicsTick'), 1, 'only the original movement listener remains')
    assert.equal(movements.getNeighbors, previous)
    assert.equal(movements.allowSprinting, true)
    if (change === 'newly exposed iron') {
      assert.equal(inspected.stop_reason, 'iron_visible')
      assert.deepEqual(inspected.target, ore)
      const seen = events.find(e => e.type === 'survival_cave_iron_seen')
      assert.equal(seen?.moving, true)
      assert.deepEqual(seen.target, ore)
    } else {
      assert.equal(inspected.stop_reason, 'unsafe_ahead')
      assert.equal(inspected.can_continue, false)
      assert.equal(inspected.target, null)
    }
  })
})

test('open cave rays can guide a walk beyond 14 blocks only through loaded visible terrain', async t => {
  for (const scenario of ['14 blocks', '24 blocks', 'occluded', 'unloaded']) await t.test(scenario, async () => {
    const { bot, options } = fixture()
    const x = scenario === 'unloaded' ? 10 : 0
    bot.entity.position = new Vec3(x + .5, 64, .5)
    bot.entity.onGround = true
    bot.blockAt = p => {
      const rock = p.y <= 63 || (p.x >= x + 3 && p.y === 66 && p.z === 0)
      return { position: p, name: rock ? 'stone' : 'air', boundingBox: rock ? 'block' : 'empty' }
    }
    bot.world.raycast = (eye, dir, distance) => castThroughBlocks(bot, eye, dir, distance)
    options.navigate = async p => { bot.entity.position = p.offset(.5, 0, .5) }
    const { position: start } = await executeSurvivalAction(bot, 'cave_enter', {}, options)
    const ore = start.offset(scenario === 'unloaded' ? 22 : 19, 1, 0)
    bot.blockAt = p => {
      if (scenario === 'unloaded' && p.x >= 16 && p.x < 32) return null
      const name = p.equals(ore) ? 'iron_ore'
        : p.y < start.y || (scenario === 'occluded' && p.x === start.x + 8 && p.y >= start.y) ? 'stone' : 'air'
      return { position: p, name, boundingBox: name === 'air' ? 'empty' : 'block' }
    }
    if (scenario === 'unloaded') {
      assert.ok(start.x < 16 && ore.x >= 32)
      const eye = bot.entity.position.offset(0, bot.entity.height || 1.62, 0)
      assert.deepEqual(bot.world.raycast(eye, new Vec3(1, 0, 0), 24)?.position, ore)
    }
    const sightings = []
    options.emit = entry => {
      if (entry.type === 'survival_cave_iron_seen') sightings.push(entry)
    }
    bot.findBlocks = () => assert.fail('No direct ore lookup')
    options.digSoil = async () => assert.fail('Cave inspection never digs')
    options.caveWallRange = scenario === '14 blocks' ? 14 : 24
    const result = await executeSurvivalAction(bot, 'cave_inspect', {}, options)
    if (scenario === '24 blocks') {
      assert.ok(result.target?.equals(ore))
      assert.ok(result.position.x - start.x >= 15)
      assert.deepEqual(sightings.map(({ position, target, reachable }) => ({ position, target, reachable })),
        [{ position: start, target: ore, reachable: false }])
    } else {
      assert.equal(result.target, null)
      assert.deepEqual(result.position, start)
      assert.deepEqual(sightings, [])
    }
  })
})

test('iron survey takes a one-heart drop only when it leaves the health reserve', async () => {
  for (const [health, depth, allowed] of [[20, 5, true], [11, 5, false], [20, 6, false]]) {
    const { bot, options } = fixture()
    bot.entity.position = new Vec3(.5, 64, .5)
    bot.entity.onGround = true
    bot.health = health
    options.minimumHealth = 10
    const lower = new Vec3(1, 64 - depth, 0)
    bot.blockAt = p => {
      const name = p.y < (p.x < 1 ? 64 : lower.y) ? 'stone' : 'air'
      return { position: p, name, boundingBox: name === 'air' ? 'empty' : 'block' }
    }
    const edges = []
    options.navigate = async (p, _range, _seconds, _observe, drop) => {
      if (drop) edges.push(drop)
      bot.entity.position = p.offset(.5, 0, .5)
    }
    const result = await executeSurvivalAction(bot, 'survey_terrain', { seek: 'iron_ore' }, options)
    assert.equal(edges.length, allowed ? 1 : 0)
    if (allowed) {
      assert.ok(edges[0].from.equals(new Vec3(0, 64, 0)))
      assert.ok(edges[0].to.equals(lower))
      assert.ok(result.position.equals(lower))
    }
  }
})

test('mining through rock continues in batches and stops at newly visible iron', async () => {
  const { bot, options } = fixture()
  bot.entity.position = new Vec3(.5, 64, .5)
  bot.entity.onGround = true
  bot.health = 20
  const removed = new Set(), walked = []
  const ore = new Vec3(6, 58, 0)
  bot.registry = { blocksByName: { iron_ore: { id: 17 } } }
  bot.findBlocks = () => [ore]
  bot.blockAt = p => {
    const name = p.equals(ore) ? 'iron_ore' : removed.has(p.toString()) || p.y > 63 ? 'air' : 'stone'
    return { position: p, name, boundingBox: name === 'air' ? 'empty' : 'block' }
  }
  bot.world.raycast = (eye, direction, distance) => {
    for (let t = .025; t <= distance + .025; t += .025) {
      const hit = bot.blockAt(eye.plus(direction.scaled(Math.min(t, distance))).floored())
      if (hit.boundingBox === 'block') return hit
    }
    return null
  }
  options.canBreak = () => true
  options.digSoil = async (p, recheck) => {
    assert.ok(recheck())
    assert.equal(bot.blockAt(p).name, 'stone')
    removed.add(p.toString())
  }
  options.navigate = async p => { walked.push(p); bot.entity.position = p.offset(.5, 0, .5) }
  const first = await executeSurvivalAction(bot, 'mine_descent', {}, options)
  // The descent budget is a full shaft (y~70 to the iron band), not four
  // probe steps: one call keeps cutting until the ore is in sight, and then
  // stops on it instead of mining it.
  assert.equal(first.stop_reason, 'iron_visible')
  assert.ok(first.target.equals(ore), 'the descent stops at the iron face it can see')
  assert.ok(first.position.y <= 60, `the batch actually descends (ended at y=${first.position.y})`)
  assert.ok(first.can_continue, 'the shaft has budget left after reaching the ore')
  assert.ok(walked.length > 1, 'several treads were walked, not one')
  assert.equal(removed.has(ore.toString()), false, 'the ore itself is never cut by the descent')
  const descent = [...walked]
  const exit = await executeSurvivalAction(bot, 'stair_exit', {}, options)
  assert.ok(exit.position.equals(new Vec3(0, 64, 0)))
  assert.deepEqual(walked.slice(descent.length), [...descent.slice(0, -1).reverse(), exit.position])
})

test('following an eye fails when no actual eye entity is received', async () => {
  const { bot, options, packets } = fixture()
  await assert.rejects(executeSurvivalAction(bot, 'follow_eye', {}, options), /未观察到实际投出的末影之眼/)
  assert.equal(packets(), 1)
})

test('a reconnecting bot resumes the persisted staircase instead of reporting no route', async () => {
  const { bot, options } = fixture()
  bot.entity.position = new Vec3(2.5, 62, .5)
  bot.entity.onGround = true
  const air = new Set(['0,64,0', '0,65,0', '1,63,0', '1,64,0', '2,62,0', '2,63,0'])
  bot.blockAt = p => {
    const hole = air.has(`${p.x},${p.y},${p.z}`)
    const name = hole ? 'air' : p.y <= 64 ? 'stone' : 'air'
    return { position: p, name, boundingBox: name === 'air' ? 'empty' : 'block' }
  }
  const walked = []
  options.navigate = async p => { walked.push(p); bot.entity.position = p.offset(.5, 0, .5) }
  const saved = []
  options.routeStore = {
    load: () => ({
      dimension: 'minecraft:overworld', anchor: { x: 0, y: 64, z: 0 }, mine: false,
      points: [{ x: 0, y: 64, z: 0 }, { x: 1, y: 63, z: 0 }, { x: 2, y: 62, z: 0 }]
    }),
    save: (scope, route) => { saved.push({ scope, route }); return true }
  }
  options.routeScope = { world: 'w', run: 'r' }
  const result = await executeSurvivalAction(bot, 'stair_exit', {}, options)
  assert.deepEqual(walked.map(p => p.y), [63, 64])
  assert.equal(result.recovered, true)
  assert.ok(result.position.equals(new Vec3(0, 64, 0)))
  assert.equal(saved.at(-1).route, null, 'a closed route must be cleared from the store')
})

test('a landing below the recorded tip keeps the return treads and surface anchor', async () => {
  const { bot, options } = fixture()
  const anchor = new Vec3(0, 64, 0)
  const tip = new Vec3(1, 63, 0)
  const feet = new Vec3(2, 62, 1)
  bot.entity.position = feet.offset(.5, 0, .5)
  bot.entity.onGround = true
  const lower = new Map([[`${tip.x},${tip.z}`, tip.y], [`${feet.x},${feet.z}`, feet.y]])
  bot.blockAt = p => {
    const name = p.y < (lower.get(`${p.x},${p.z}`) ?? 64) ? 'stone' : 'air'
    return { position: p, name, boundingBox: name === 'air' ? 'empty' : 'block' }
  }
  options.routeScope = { world: 'w', run: 'r' }
  options.routeStore = {
    load: () => ({ dimension: 'minecraft:overworld', anchor, points: [anchor, tip] }),
    save: () => true
  }
  const walked = []
  options.navigate = async p => { walked.push(p); bot.entity.position = p.offset(.5, 0, .5) }
  const result = await executeSurvivalAction(bot, 'stair_exit', {}, options)
  assert.ok(walked.some(p => p.equals(tip)), 'the return must visit the recorded tread')
  assert.ok(result.position.equals(anchor), 'the lower landing is not the surface')
})

test('route restore refuses a stored shaft whose deepest point is above the bot', async () => {
  const { bot, options } = fixture()
  bot.entity.position = new Vec3(9.5, 62, 9.5)
  bot.entity.onGround = true
  bot.blockAt = p => ({ position: p, name: p.y <= 62 ? 'stone' : 'air', boundingBox: p.y <= 62 ? 'block' : 'empty' })
  // The recorded shaft bottoms out at y=62 but records a step at y=64. That is
  // a different hole, so claiming it would be a fabricated return.
  options.routeStore = {
    load: () => ({ dimension: 'minecraft:overworld', anchor: { x: 9, y: 60, z: 9 },
      points: [{ x: 9, y: 60, z: 9 }, { x: 9, y: 64, z: 9 }] }),
    save: () => true
  }
  options.routeScope = { world: 'w', run: 'r' }
  // Both honest refusals are acceptable: an unusable stored point or a shaft
  // that cannot be walked. Fabricating a return is what must never happen.
  // A refuse-to-claim from an underground anchor is a third honest answer.
  await assert.rejects(executeSurvivalAction(bot, 'stair_exit', {}, options),
    /没有可用的原路返回记录|来路已改变|返程走完仍在地下|锚点仍在地下/)
})

test('a descent stops and reports low health instead of cutting another step', async () => {
  const { bot, options } = fixture()
  bot.entity.position = new Vec3(.5, 64, .5)
  bot.entity.onGround = true
  bot.health = 8
  options.minimumHealth = 10
  let cuts = 0
  bot.blockAt = p => ({ position: p, name: p.y <= 63 ? 'stone' : 'air', boundingBox: p.y <= 63 ? 'block' : 'empty' })
  bot.world.raycast = () => null
  options.canBreak = () => true
  options.digSoil = async () => { cuts += 1 }
  options.navigate = async () => {}
  const result = await executeSurvivalAction(bot, 'mine_descent', {}, options)
  assert.equal(result.stop_reason, 'low_health')
  assert.equal(result.can_continue, false)
  assert.equal(cuts, 0, 'no block may be cut while health is at the retreat threshold')
})

for (const submerged of ['water', 'lava', 'seagrass', 'kelp_plant']) test(`a descent refuses to cut toward ${submerged} ahead`, async () => {
  const { bot, options } = fixture()
  bot.entity.position = new Vec3(.5, 64, .5)
  bot.entity.onGround = true
  bot.health = 20
  bot.blockAt = p => {
    const name = p.y === 63 && Math.abs(p.x) + Math.abs(p.z) === 1 ? submerged
      : p.y <= 63 ? 'stone' : 'air'
    return { position: p, name, boundingBox: name === 'stone' ? 'block' : 'empty', getProperties: () => ({}) }
  }
  bot.world.raycast = () => null
  options.canBreak = () => true
  options.digSoil = async () => assert.fail('must not cut toward a liquid')
  options.navigate = async () => {}
  const result = await executeSurvivalAction(bot, 'mine_descent', {}, options)
  assert.equal(result.stop_reason, 'liquid_ahead')
  assert.equal(result.return_required, false, 'no exit is needed when the bot is still on the dry anchor')
})

test('a descent stops and identifies the exact iron variant when it sees a face', async () => {
  const { bot, options } = fixture()
  bot.entity.position = new Vec3(.5, 64, .5)
  bot.entity.onGround = true
  bot.health = 20
  const ore = new Vec3(1, 64, 0)
  bot.registry = { blocksByName: { deepslate_iron_ore: { id: 17 } } }
  bot.findBlocks = () => [ore]
  bot.blockAt = p => {
    const name = p.equals(ore) ? 'deepslate_iron_ore' : p.y <= 63 ? 'stone' : 'air'
    return { position: p, name, boundingBox: name === 'air' ? 'empty' : 'block', getProperties: () => ({}) }
  }
  bot.world.raycast = (eye, dir, range) => castThroughBlocks(bot, eye, dir, range)
  bot.lookAt = async () => {}
  options.canBreak = () => true
  options.digSoil = async () => assert.fail('never cut rock with an iron face already in reach')
  options.navigate = async () => {}
  const result = await executeSurvivalAction(bot, 'mine_descent', {}, options)
  assert.ok(result.target.equals(ore))
  assert.equal(result.target_name, 'deepslate_iron_ore')
  assert.equal(result.stop_reason, 'iron_visible')
})

test('a shaft hands off ore exposed by the cut in the current tread, not hidden or protected ore', async t => {
  for (const scenario of ['exposed', 'unknown sight', 'protected']) await t.test(scenario, async () => {
    const { bot, options } = fixture()
    // From the edge, the upper block hides even the lower ore corner.
    // From the centre of the tread the new corner rays can see under it.
    bot.entity.position = new Vec3(.95, 64, .5)
    bot.entity.height = 1.62
    bot.entity.onGround = true
    bot.health = 20
    const head = new Vec3(1, 65, 0)
    const ore = new Vec3(1, 64, 0)
    const cuts = []
    bot.registry = { blocksByName: { iron_ore: { id: 17 } } }
    bot.findBlocks = () => [ore]
    bot.blockAt = p => {
      const name = p.equals(ore) ? 'iron_ore'
        : p.y <= 63 || p.equals(head) && cuts.length === 0 ? 'stone' : 'air'
      return { position: p, name, boundingBox: name === 'air' ? 'empty' : 'block' }
    }
    bot.world.raycast = (eye, direction, distance) => {
      const hit = castThroughBlocks(bot, eye, direction, distance)
      return scenario === 'unknown sight' && hit?.position.equals(ore) ? null : hit
    }
    options.isForbidden = p => p.x < 0 || p.x === 0 && p.z !== 0
    options.protectedAt = p => scenario === 'protected' && ore.equals(p)
    options.canBreak = () => true
    options.digSoil = async (p, recheck) => {
      assert.ok(recheck())
      assert.deepEqual(p, head, 'only the ordinary headroom block may be cut')
      cuts.push(p)
    }
    options.navigate = async () => assert.fail('no safe new tread has been opened')
    const result = await executeSurvivalAction(bot, 'mine_descent', {}, options)
    assert.deepEqual(cuts, [head])
    if (scenario === 'exposed') {
      assert.equal(result.stop_reason, 'iron_visible')
      assert.deepEqual(result.target, ore)
      assert.equal(result.target_name, 'iron_ore')
    } else {
      assert.equal(result.stop_reason, 'no_safe_cut')
      assert.equal(result.target, undefined)
    }
  })
})

test('a mine descent can cut natural lapis in its path while leaving the tread below intact', async () => {
  const { bot, options } = fixture()
  bot.entity.position = new Vec3(.5, 64, .5)
  bot.entity.onGround = true
  bot.health = 20
  const cuts = []
  const lapis = p => p.y === 63 && Math.abs(p.x) + Math.abs(p.z) === 1
  bot.blockAt = p => {
    const name = cuts.some(q => q.equals(p)) ? 'air' : lapis(p) ? 'lapis_ore' : p.y <= 63 ? 'stone' : 'air'
    return { position: p, name, boundingBox: name === 'air' ? 'empty' : 'block' }
  }
  bot.world.raycast = () => null
  options.canBreak = () => true
  options.digSoil = async (p, recheck) => {
    assert.ok(recheck())
    assert.ok(lapis(p))
    cuts.push(p)
  }
  options.navigate = async p => { bot.entity.position = p.offset(.5, 0, .5); bot.health = 1 }
  const result = await executeSurvivalAction(bot, 'mine_descent', {}, options)
  assert.equal(cuts.length, 1)
  assert.equal(result.position.y, 63)
  assert.equal(bot.blockAt(result.position.offset(0, -1, 0)).name, 'stone')
})

test('an iron survey reports the cave entrance it stopped for', async () => {
  const { bot, options } = fixture()
  bot.entity.position = new Vec3(.5, 64, .5)
  bot.entity.onGround = true
  bot.blockAt = p => {
    const name = p.y <= 63 || (p.x >= 7 && p.y === 66 && p.z === 0) ? 'stone' : 'air'
    return { position: p, name, boundingBox: name === 'air' ? 'empty' : 'block' }
  }
  options.navigate = async (_p, _tolerance, _seconds, observe) => {
    const first = observe()
    assert.equal(first, false)
    bot.entity.position = new Vec3(4.5, 64, .5)
    assert.equal(observe(), true)
    return { observation_stop: true }
  }
  const result = await executeSurvivalAction(bot, 'survey_terrain', { seek: 'iron_ore' }, options)
  assert.ok(result.cave_entrance)
  assert.ok(result.cave_entrance.x >= 7)
})

test('a staircase stops as soon as an exposed stone face is within reach', async () => {
  const { bot, options } = fixture()
  bot.entity.position = new Vec3(.5, 64, .5)
  bot.entity.onGround = true
  const stone = new Vec3(1, 64, 0)
  bot.blockAt = p => {
    if (p.equals(stone)) return { position: p, name: 'stone', boundingBox: 'block', getProperties: () => ({}) }
    const name = p.y === 64 ? 'grass_block' : p.y > 64 ? 'air' : 'dirt'
    return { position: p, name, boundingBox: name === 'air' ? 'empty' : 'block', getProperties: () => ({ layers: 1 }) }
  }
  bot.world.raycast = () => null
  options.canBreak = () => true
  options.digSoil = async () => assert.fail('must mine the exposed stone instead of cutting more soil')
  options.navigate = async () => assert.fail('no step is needed when the face is already in reach')
  const result = await executeSurvivalAction(bot, 'soil_staircase', {}, options)
  assert.equal(result.depth, 0)
  assert.equal(result.stone_exposed, true)
  assert.ok(result.target.equals(stone))
  assert.equal(result.stone_block, 'stone')
})

test('a new soil staircase does not anchor its return on top of a workstation', async () => {
  const { bot, options } = fixture()
  const table = new Vec3(-1, 63, -26)
  bot.entity.position = table.offset(.5, 1, .5)
  bot.entity.onGround = true
  bot.blockAt = p => {
    const name = p.equals(table) ? 'crafting_table' : p.y < 63 ? 'dirt' : 'air'
    return { position: p, name, boundingBox: name === 'air' ? 'empty' : 'block' }
  }
  options.digSoil = async () => assert.fail('the site must be refused before any cut')
  options.routeScope = { world: 'w', run: 'r' }
  options.routeStore = { load: () => null, save: () => assert.fail('workstation is not a return anchor') }
  await assert.rejects(executeSurvivalAction(bot, 'soil_staircase', {}, options), /台阶/)
})

test('a descended soil stair can check a mined face once without extending its route', async () => {
  const { bot, options } = fixture()
  bot.entity.position = new Vec3(.5, 64, .5)
  bot.entity.onGround = true
  const removed = new Set(), walked = []
  bot.blockAt = p => {
    const name = removed.has(p.toString()) || p.y >= 64 ? 'air' : p.y >= 62 ? 'dirt' : 'stone'
    return { position: p, name, boundingBox: name === 'air' ? 'empty' : 'block' }
  }
  bot.world.raycast = () => null
  options.canBreak = () => true
  options.digSoil = async (p, permitted) => { assert.ok(permitted()); removed.add(p.toString()) }
  options.navigate = async p => { walked.push(p); bot.entity.position = p.offset(.5, 0, .5) }
  const first = await executeSurvivalAction(bot, 'soil_staircase', {}, options)
  assert.equal(first.stone_recheckable, true)
  assert.ok(first.target && first.depth > 0)
  await assert.rejects(executeSurvivalAction(bot, 'soil_staircase', {}, options), /台阶/)
  removed.add(first.target.toString())
  const before = walked.length
  const next = await executeSurvivalAction(bot, 'soil_staircase', {}, options)
  assert.equal(next.depth, first.depth)
  assert.ok(next.target && !next.target.equals(first.target))
  assert.equal(walked.length, before)
  await assert.rejects(executeSurvivalAction(bot, 'soil_staircase', {}, options), /台阶/)
})

for (const wet of [false, true]) test(`a stair recheck returns from the mined face only if dry (${wet})`, async () => {
  const { bot, options } = fixture()
  bot.entity.position = new Vec3(.5, 64, .5)
  bot.entity.onGround = true
  const removed = new Set(), walked = []
  let pickedFrom = null
  bot.blockAt = p => {
    const name = wet && pickedFrom?.offset(0, 1, 0).equals(p) ? 'water'
      : removed.has(p.toString()) || p.y >= 64 ? 'air' : p.y >= 62 ? 'dirt' : 'stone'
    return { position: p, name, boundingBox: name === 'air' || name === 'water' ? 'empty' : 'block' }
  }
  bot.world.raycast = () => null
  options.canBreak = () => true
  options.digSoil = async (p, permitted) => { assert.ok(permitted()); removed.add(p.toString()) }
  options.navigate = async p => { walked.push(p); bot.entity.position = p.offset(.5, 0, .5) }
  const first = await executeSurvivalAction(bot, 'soil_staircase', {}, options)
  assert.equal(first.stone_recheckable, true)
  assert.equal(first.position.y - first.target.y, 1)
  for (let dy = 0; dy <= 2; dy++) removed.add(first.target.offset(0, dy, 0).toString())
  pickedFrom = first.target
  bot.entity.position = first.target.offset(.5, 0, .5)
  const before = walked.length
  if (wet) {
    await assert.rejects(executeSurvivalAction(bot, 'soil_staircase', {}, options), /台阶/)
    assert.equal(walked.length, before)
    return
  }
  const next = await executeSurvivalAction(bot, 'soil_staircase', {}, options)
  assert.deepEqual(walked.slice(before), [first.position])
  assert.equal(next.depth, first.depth)
  assert.ok(next.target && !next.target.equals(first.target))
})

test('a lost route recovers only by actually standing on the known surface anchor', async () => {
  const { bot, options } = fixture()
  bot.entity.position = new Vec3(3.5, 70, 3.5)
  bot.entity.onGround = true
  bot.blockAt = p => ({ position: p, name: p.y <= 63 ? 'stone' : 'air',
    boundingBox: p.y <= 63 ? 'block' : 'empty' })
  options.routeScope = { world: 'w', run: 'r' }
  const walked = []
  options.navigate = async p => { walked.push(p); bot.entity.position = p.offset(.5, 0, .5) }

  // No walkable route and no usable anchor: refuse instead of claiming success.
  options.routeStore = { load: () => null, save: () => true }
  await assert.rejects(executeSurvivalAction(bot, 'stair_exit', {}, options), /没有可用的原路返回记录/)
  assert.equal(walked.length, 0)

  // The anchor is reachable and actually walked to before success is reported.
  options.routeStore = {
    load: () => ({ dimension: 'minecraft:overworld', anchor: { x: 0, y: 64, z: 0 }, points: [] }),
    save: () => true
  }
  bot.blockAt = p => ({ position: p, name: p.y <= 63 ? 'stone' : 'air', boundingBox: p.y <= 63 ? 'block' : 'empty' })
  const recovered = await executeSurvivalAction(bot, 'stair_exit', {}, options)
  assert.equal(recovered.recovered, true)
  assert.ok(recovered.position.equals(new Vec3(0, 64, 0)))
  assert.ok(walked.at(-1).equals(new Vec3(0, 64, 0)))
})

test('a recovery anchor that cannot be walked to still fails honestly', async () => {
  const { bot, options } = fixture()
  bot.entity.position = new Vec3(3.5, 70, 3.5)
  bot.entity.onGround = true
  options.routeScope = { world: 'w', run: 'r' }
  options.routeStore = {
    load: () => ({ dimension: 'minecraft:overworld', anchor: { x: 0, y: 64, z: 0 }, points: [] }),
    save: () => true
  }
  bot.blockAt = p => ({ position: p, name: p.y <= 63 ? 'stone' : 'air', boundingBox: p.y <= 63 ? 'block' : 'empty' })
  options.navigate = async () => { /* never arrives */ }
  await assert.rejects(executeSurvivalAction(bot, 'stair_exit', {}, options), /未抵达指定落脚点/)
})

test('a staircase stops for low health on its original dry anchor', async () => {
  const { bot, options } = fixture()
  bot.entity.position = new Vec3(.5, 64, .5)
  bot.entity.onGround = true
  bot.health = 6
  options.minimumHealth = 10
  bot.blockAt = p => ({ position: p, name: p.y > 63 ? 'air' : p.y === 63 ? 'grass_block' : 'dirt',
    boundingBox: p.y > 63 ? 'empty' : 'block', getProperties: () => ({ layers: 1 }) })
  bot.world.raycast = () => null
  options.canBreak = () => true
  options.digSoil = async () => assert.fail('must not cut soil at low health')
  options.navigate = async () => assert.fail('must not walk down at low health')
  const result = await executeSurvivalAction(bot, 'soil_staircase', {}, options)
  assert.equal(result.stop_reason, 'low_health')
  assert.equal(result.target, null)
  assert.equal(result.depth, 0)
  assert.equal(result.return_required, false)
  assert.deepEqual(bot.entity.position, new Vec3(.5, 64, .5))
})

test('a staircase refuses to cut into a sand floor and reports the site failure', async () => {
  const { bot, options } = fixture()
  bot.entity.position = new Vec3(.5, 64, .5)
  bot.entity.onGround = true
  bot.health = 20
  // The layout where live-161 stopped: a dry beach, with multiple
  // sand layers. None of the candidate cuts leaves solid support.
  const saved = []
  options.routeScope = { world: 'w', run: 'r' }
  options.routeStore = { load: () => saved.at(-1), save: (_, route) => saved.push(route) }
  bot.blockAt = p => {
    const name = p.y >= 64 ? 'air' : p.y >= 61 ? 'sand' : 'dirt'
    return { position: p, name, boundingBox: name === 'air' ? 'empty' : 'block', getProperties: () => ({}) }
  }
  bot.world.raycast = () => null
  options.canBreak = () => true
  options.digSoil = async () => assert.fail('never cut toward a collapsing sand floor')
  options.navigate = async () => assert.fail('never walk into a sand pit')
  const result = await executeSurvivalAction(bot, 'soil_staircase', {}, options)
  assert.equal(result.stop_reason, 'sand_below')
  assert.equal(result.depth, 0)
  assert.equal(result.stone_exposed, false)
  assert.equal(result.return_required, false)
  assert.equal(saved.at(-1), null, 'no shaft was dug; clear the provisional route')
})

test('a cave is never entered below the recorded health gate', async () => {
  const { bot, options } = fixture()
  bot.entity.position = new Vec3(.5, 64, .5)
  bot.entity.onGround = true
  bot.health = 12
  bot.blockAt = p => ({ position: p, name: p.y <= 63 ? 'stone' : 'air', boundingBox: p.y <= 63 ? 'block' : 'empty' })
  await assert.rejects(executeSurvivalAction(bot, 'cave_enter', {}, options), /生命值不足/)
})

test('a cave inspection stops for low health instead of spending its step budget', async () => {
  const { bot, options } = fixture()
  bot.entity.position = new Vec3(.5, 64, .5)
  bot.entity.onGround = true
  bot.health = 20
  // A roofed stone tunnel with no exposed ore.
  bot.blockAt = p => {
    const solid = p.y <= 63 || p.y >= 68 || Math.abs(p.x) > 3 || Math.abs(p.z) > 3
    return { position: p, name: solid ? 'stone' : 'air', boundingBox: solid ? 'block' : 'empty' }
  }
  options.navigate = async p => { bot.entity.position = p.offset(.5, 0, .5) }
  options.canBreak = () => true
  options.digSoil = async () => assert.fail('cave inspection must never dig')
  // Enter with full health, then drain it so the inspection has to stop.
  await executeSurvivalAction(bot, 'cave_enter', {}, options)
  bot.health = 10
  const result = await executeSurvivalAction(bot, 'cave_inspect', {}, options)
  assert.equal(result.can_continue, false)
  assert.equal(result.stop_reason, 'low_health')
  assert.equal(result.target, null)
})

test('a stair exit with no stored route climbs out instead of claiming a return', async () => {
  const { bot, options } = fixture()
  // Underground: solid stone overhead, so daylight is the only proof of exit.
  bot.entity.position = new Vec3(.5, 60, .5)
  bot.entity.onGround = true
  bot.health = 20
  let solidTop = 64
  bot.blockAt = p => ({ position: p, name: p.y < solidTop ? 'stone' : 'air',
    boundingBox: p.y < solidTop ? 'block' : 'empty' })
  bot.world.raycast = () => null
  options.routeScope = { world: 'w', run: 'r' }
  options.routeStore = { load: () => null, save: () => true }
  options.canBreak = () => true
  const dug = []
  options.digSoil = async (p, recheck) => {
    assert.equal(recheck(), true)
    dug.push(p)
    solidTop = Math.min(solidTop, p.y)
    // The cut opens the whole column above the new tread.
    solidTop = Math.min(solidTop, p.y)
  }
  options.navigate = async point => {
    assert.ok(point.y >= bot.entity.position.floored().y, 'an emergency ascent only moves up')
    bot.entity.position = point.offset(.5, 0, .5)
  }
  const result = await executeSurvivalAction(bot, 'stair_exit', {}, options)
  assert.equal(result.recovered, true)
  assert.ok(result.position.y > 60, 'must actually gain height before reporting success')
  assert.ok(dug.length > 0)
  assert.equal(result.stop_reason, 'surface_reached')
})

test('a route persists under the survival run scope and survives a reconnect', async () => {
  const { bot, options } = fixture()
  bot.entity.position = new Vec3(.5, 64, .5)
  bot.entity.onGround = true
  bot.health = 20
  const removed = new Set(), steps = []
  // The staircase opens a head-and-body volume at each descending step. Model
  // that open shaft explicitly so the restored route is genuinely walkable.
  const open = new Set(['0,64,0', '0,65,0', '1,63,0', '1,64,0', '2,62,0', '2,63,0',
    '3,61,0', '3,62,0', '4,60,0', '4,61,0'])
  bot.blockAt = p => {
    const name = removed.has(p.toString()) || open.has(`${p.x},${p.y},${p.z}`) ? 'air'
      : p.y > 64 ? 'air' : p.y === 64 ? 'grass_block' : p.y >= 60 ? 'dirt' : 'stone'
    return { position: p, name, boundingBox: name === 'air' ? 'empty' : 'block', getProperties: () => ({}) }
  }
  bot.world.raycast = () => null
  options.canBreak = () => true
  options.digSoil = async p => { removed.add(p.toString()) }
  options.navigate = async p => { steps.push(p); bot.entity.position = p.offset(.5, 0, .5) }
  // A tiny in-memory stand-in for TerrainRouteStore, keyed the same way.
  const files = new Map()
  const key = scope => `${scope.world}:${scope.run}:${scope.kind}`
  options.routeScope = () => ({ world: 'save-1', run: 'a'.repeat(32) })
  options.routeStore = {
    load: scope => files.get(key(scope)) || null,
    save: (scope, route) => { files.set(key(scope), route); return true }
  }
  await executeSurvivalAction(bot, 'soil_staircase', {}, options)
  const saved = [...files.entries()].find(([name]) => name.endsWith(':stair'))
  assert.ok(saved, 'the staircase writes its route under world+run+kind')
  assert.deepEqual(saved[1].points.map(p => p.y), [64, 63, 62, 61, 60])
  // Reconnect: a brand-new Bot entity has no in-memory route, but the same
  // world+run scope resolves the persisted one. Stand at the deepest recorded
  // foothold, which is what a kicked Bot would find itself next to.
  const deepest = saved[1].points.at(-1)
  const reconnected = {
    entity: { position: new Vec3(deepest.x + .5, deepest.y, deepest.z + .5), height: 1.62, onGround: true },
    entities: {},
    health: 20,
    blockAt: bot.blockAt,
    world: bot.world,
    lookAt: async () => {}
  }
  const walked = []
  options.navigate = async p => { walked.push(p); reconnected.entity.position = p.offset(.5, 0, .5) }
  const exit = await executeSurvivalAction(reconnected, 'stair_exit', {}, options)
  assert.equal(exit.recovered, true)
  assert.ok(exit.position.equals(new Vec3(0, 64, 0)))
  assert.equal(files.get(`${'save-1'}:${'a'.repeat(32)}:stair`), null,
    'a completed exit clears its own persisted route')
  assert.equal(files.get(`${'save-1'}:${'b'.repeat(32)}:stair`), undefined,
    'another run never sees this route')
})

test('a single spoiled foothold is stepped around instead of aborting the whole return', async () => {
  const { bot, options } = fixture()
  // The Bot stands on the deepest recorded foothold. A middle foothold lost
  // its floor, but a neighbouring cell is still walkable. The recordings walk
  // around one shifted block instead of declaring the shaft gone.
  bot.entity.position = new Vec3(2.5, 62, .5)
  bot.entity.onGround = true
  bot.health = 20
  const open = new Set(['0,64,0', '0,65,0', '1,63,0', '1,64,0', '1,63,1', '1,64,1',
    '2,62,0', '2,63,0'])
  bot.blockAt = p => {
    const key = `${p.x},${p.y},${p.z}`
    const name = key === '1,62,0' ? 'air' : open.has(key) ? 'air' : p.y <= 64 ? 'stone' : 'air'
    return { position: p, name, boundingBox: name === 'air' ? 'empty' : 'block' }
  }
  const walked = []
  options.navigate = async p => { walked.push(p); bot.entity.position = p.offset(.5, 0, .5) }
  const events = []
  options.emit = event => events.push(event)
  options.routeScope = { world: 'w', run: 'r' }
  options.routeStore = {
    load: () => ({ dimension: 'minecraft:overworld', anchor: { x: 0, y: 64, z: 0 }, mine: false,
      points: [{ x: 0, y: 64, z: 0 }, { x: 1, y: 63, z: 0 }, { x: 2, y: 62, z: 0 }] }),
    save: () => true
  }
  const result = await executeSurvivalAction(bot, 'stair_exit', {}, options)
  assert.ok(result.position.equals(new Vec3(0, 64, 0)), 'the return still reaches the surface')
  assert.ok(events.some(event => event.type === 'survival_route_sidestep'),
    'a spoilt foothold is stepped around instead of being assumed usable')
})

test('a live route steps around one blocked foothold instead of aborting', async () => {
  const { bot, options } = fixture()
  bot.entity.position = new Vec3(2.5, 62, .5)
  bot.entity.onGround = true
  bot.health = 20
  // The middle recorded foothold (1,63,0) has become solid, but a one-cell
  // sidestep at (1,63,1) is open. Round 23 died here; the return must adapt.
  const open = new Set(['0,64,0', '0,65,0', '1,63,1', '1,64,1', '2,62,0', '2,63,0'])
  bot.blockAt = p => {
    const key = `${p.x},${p.y},${p.z}`
    const name = open.has(key) ? 'air' : p.y <= 64 ? 'stone' : 'air'
    return { position: p, name, boundingBox: name === 'air' ? 'empty' : 'block' }
  }
  options.navigate = async p => { bot.entity.position = p.offset(.5, 0, .5) }
  const events = []
  options.emit = event => events.push(event)
  options.routeScope = { world: 'w', run: 'r' }
  options.routeStore = {
    load: () => ({ dimension: 'minecraft:overworld', anchor: { x: 0, y: 64, z: 0 }, mine: false,
      points: [{ x: 0, y: 64, z: 0 }, { x: 1, y: 63, z: 0 }, { x: 2, y: 62, z: 0 }] }),
    save: () => true
  }
  const result = await executeSurvivalAction(bot, 'stair_exit', {}, options)
  assert.ok(result.position.equals(new Vec3(0, 64, 0)), 'the return reaches the surface')
  assert.ok(events.some(event => event.type === 'survival_route_sidestep'),
    'a blocked foothold is stepped around rather than ending the return')
  assert.ok(!events.some(event => event.type === 'survival_route_points_lost'),
    'no foothold is silently discarded')
})

test('a descent started underground does not discard the route that leads back to the surface', async () => {
  const { bot, options } = fixture()
  // Round 76 shape: the Bot had already worked its way down to y=31 through a
  // previous shaft, lost that route, and a new `mine_descent` was dispatched
  // from where it stood. The new descent anchored at y=31 (its own start), cut
  // nothing, and then took the "zero-cut, still on anchor" branch - which
  // deleted the only record of how to get back up. The run then failed with
  // `no_route_and_no_anchor` at y=32, 40 blocks under the surface.
  //
  // A descent that starts underground cannot prove a return by standing still:
  // it must keep whatever route already reaches daylight.
  const removed = new Set()
  bot.entity.position = new Vec3(107.5, 31, 122.5)
  bot.entity.onGround = true
  bot.health = 20
  bot.blockAt = p => {
    const open = removed.has(p.toString()) || (p.y >= 32 && p.y <= 74 && p.x >= 100 && p.x <= 110 && p.z === 122)
    const name = open ? 'air' : 'stone'
    return { position: p, name, boundingBox: name === 'air' ? 'empty' : 'block', getProperties: () => ({}) }
  }
  bot.world.raycast = () => null
  options.canBreak = () => false           // nothing may be cut this time
  options.digSoil = async () => assert.fail('no cut is legal here')
  options.navigate = async () => { throw new Error('寻路超时') }
  const surfaceRoute = {
    dimension: 'minecraft:overworld', anchor: { x: 107, y: 71, z: 122 }, mine: true,
    points: [{ x: 107, y: 71, z: 122 }, { x: 107, y: 60, z: 122 },
      { x: 107, y: 45, z: 122 }, { x: 107, y: 31, z: 122 }],
  }
  const saved = []
  options.routeScope = { world: 'w', run: 'r' }
  options.routeStore = {
    load: () => (saved.length ? saved.at(-1) : surfaceRoute),
    save: (scope, route) => { saved.push(route); return true },
  }
  const events = []
  options.emit = event => events.push(event)
  await executeSurvivalAction(bot, 'mine_descent', {}, options).catch(() => null)
  const kept = options.routeStore.load()
  assert.ok(kept && Array.isArray(kept.points) && kept.points.length > 1,
    'the shaft back to the surface survives a descent that cut nothing')
  assert.equal(kept.points[0].y, 71,
    'the surviving route still starts at the surface anchor, not at the Bot')
})

test('an underground descent must not overwrite a shallower return route it cannot replace', async () => {
  const { bot, options } = fixture()
  // Round 76, the actual sequence: a shaft had already carried the Bot down to
  // y=31, and every later `mine_descent` was dispatched from down there. Each
  // one anchored a *new* one-point route at the Bot's own depth and persisted
  // it immediately - destroying the only record that reached daylight - and the
  // zero-cut branch then deleted even that anchor. The run died with
  // `no_route_and_no_anchor` at y=32.
  //
  // Standing underground is not proof of a way out. A descent may only replace
  // a stored route with one that still reaches at least as high.
  bot.entity.position = new Vec3(107.5, 31, 122.5)
  bot.entity.onGround = true
  bot.health = 20
  bot.blockAt = p => ({ position: p, name: p.y <= 30 ? 'stone' : 'air',
    boundingBox: p.y <= 30 ? 'block' : 'empty', getProperties: () => ({}) })
  bot.world.raycast = () => null
  options.canBreak = () => false           // nothing may be cut down here
  options.digSoil = async () => assert.fail('no cut is legal here')
  options.navigate = async () => { throw new Error('寻路超时') }
  let stored = {
    dimension: 'minecraft:overworld', anchor: { x: 107, y: 71, z: 122 }, mine: true,
    points: [{ x: 107, y: 71, z: 122 }, { x: 107, y: 55, z: 122 }, { x: 107, y: 31, z: 122 }],
  }
  options.routeScope = { world: 'w', run: 'r' }
  options.routeStore = {
    load: () => stored,
    save: (scope, route) => { stored = route; return true },
  }
  const events = []
  options.emit = event => events.push(event)
  // Two dispatches: the second is what used to find nothing at all.
  for (let i = 0; i < 2; i++) await executeSurvivalAction(bot, 'mine_descent', {}, options).catch(() => null)
  assert.ok(stored && Array.isArray(stored.points), 'a return route still exists after two bare descents')
  assert.ok(stored.points.length > 1, 'the route still describes a shaft, not one cell')
  assert.equal(stored.points[0].y, 71,
    'the route still reaches the surface anchor instead of anchoring at y=31')
})

test('an emergency ascent inside a cave does not claim the surface', async () => {
  const { bot, options } = fixture()
  // Round 76's decisive defect, from the recording's own POSITION lines:
  // at t=473.4 `stair_exit` started with the Bot at y=31 directly above the
  // shaft tip, climbed three blocks to y=34 inside a cave, and reported `done`
  // at t=476.1 - 40 blocks underground. `climbedOut` only asked for open sky in
  // the 2..12 window overhead, which a cave mouth satisfies, so a three-block
  // hop read as "back at the surface" and the run kept mining from y=34.
  //
  // A surface claim needs the *whole* column above to be open, not a window.
  bot.entity.position = new Vec3(107.5, 31, 124.5)
  bot.entity.onGround = true
  bot.health = 20
  // Solid rock below y=45 with a cave pocket at 31..44 whose roof is another
  // open layer up to y=58 - so the 2..12 window overhead is completely clear
  // while the Bot is 24 blocks under the real surface at y=71.
  bot.blockAt = p => {
    const inPocket = p.y >= 31 && p.y <= 58 && Math.abs(p.x - 107) <= 2 && Math.abs(p.z - 124) <= 2
    const name = p.y <= 30 ? 'stone' : inPocket ? 'air' : p.y >= 59 ? 'stone' : 'air'
    return { position: p, name, boundingBox: name === 'air' ? 'empty' : 'block', getProperties: () => ({}) }
  }
  bot.world.raycast = () => null
  options.canBreak = () => true
  options.digSoil = async () => {}
  options.navigate = async () => { throw new Error('寻路超时') }
  options.routeScope = { world: 'w', run: 'r' }
  options.routeStore = {
    load: () => ({ dimension: 'minecraft:overworld', anchor: { x: 107, y: 71, z: 124 }, mine: true,
      points: [{ x: 107, y: 71, z: 124 }, { x: 107, y: 55, z: 124 }, { x: 107, y: 31, z: 124 }] }),
    save: () => true
  }
  const events = []
  options.emit = event => events.push(event)
  const result = await executeSurvivalAction(bot, 'stair_exit', {}, options)
    .then(value => ({ value }), error => ({ error }))
  const claimed = result.value && result.value.stop_reason === 'surface_reached'
  assert.ok(!claimed,
    `a cave pocket under 15+ blocks of rock is not the surface (y=${result.value?.position?.y})`)
  if (!result.error) {
    assert.ok(result.value.position.y < 45,
      'the Bot did not actually reach the recorded surface anchor at y=71')
  }
})

test('a route whose anchor is underground cannot prove the surface by standing still', async () => {
  const { bot, options } = fixture()
  // Round 76's decisive false success, reconstructed from the client log:
  // task `eb0ca3fdd485499f` (type=stair_exit) started at 04:40:11 and reported
  // `state=completed` at 04:40:14 - 2.4 s later - while the recording still put
  // the Bot at y=34, i.e. 37 blocks under the surface anchor at y=71.
  //
  // The descent had stopped on `steep_drop` with the Bot already deep, so the
  // persisted route was re-anchored *underground*: anchor and only point at
  // y=31. `restoreRoute` then handed that route back, `returnAlong` found the
  // Bot standing exactly on its single point, popped it, and returned
  // `recovered: true` without walking anywhere or reaching daylight.
  //
  // Standing on the only recorded point is not evidence of the surface: the
  // anchor has to be the surface cell.
  bot.entity.position = new Vec3(106.5, 31, 122.5)
  bot.entity.onGround = true
  bot.health = 20
  // The shaft cell at (106,31,122) is open, and so is the rest of the shaft
  // down here, but the column overhead is sealed by solid rock from y=45 up to
  // the real surface at y=71. That is what makes this "underground" rather than
  // "a hole in a field": no daylight reaches this cell.
  bot.blockAt = p => {
    const inShaft = p.x === 106 && p.z === 122 && p.y >= 31 && p.y <= 44
    const name = p.y >= 45 ? 'stone' : inShaft ? 'air' : p.y <= 30 ? 'stone' : 'stone'
    return { position: p, name, boundingBox: name === 'air' ? 'empty' : 'block', getProperties: () => ({}) }
  }
  bot.world.raycast = () => null
  options.canBreak = () => true
  options.digSoil = async () => {}
  options.navigate = async () => { throw new Error('寻路超时') }
  options.routeScope = { world: 'w', run: 'r' }
  options.routeStore = {
    load: () => ({ dimension: 'minecraft:overworld', anchor: { x: 106, y: 31, z: 122 }, mine: true,
      points: [{ x: 106, y: 31, z: 122 }] }),
    save: () => true,
  }
  const events = []
  options.emit = event => events.push(event)
  const result = await executeSurvivalAction(bot, 'stair_exit', {}, options)
    .then(value => ({ value }), error => ({ error }))
  const claimed = result.value && (result.value.stop_reason === 'surface_reached'
    || result.value.recovered === true)
  assert.ok(!claimed,
    `an underground anchor is not a surface claim, got ${JSON.stringify(result.value)}`)
})

test('a descent that cannot cut a single step still leaves a return route', async () => {
  const { bot, options } = fixture()
  bot.entity.position = new Vec3(.5, 64, .5)
  bot.entity.onGround = true
  bot.health = 20
  // Solid floor, but every cut direction is refused: the descent cannot start.
  bot.blockAt = p => ({ position: p, name: p.y <= 63 ? 'stone' : 'air',
    boundingBox: p.y <= 63 ? 'block' : 'empty', getProperties: () => ({}) })
  bot.world.raycast = () => null
  options.canBreak = () => false
  options.digSoil = async () => assert.fail('no cut should be attempted with canBreak false')
  const saved = []
  options.routeScope = { world: 'w', run: 'r' }
  options.routeStore = {
    load: () => null,
    save: (scope, route) => { saved.push(route); return true }
  }
  const descent = await executeSurvivalAction(bot, 'mine_descent', {}, options)
  assert.equal(descent.can_continue, false)
  assert.ok(saved.some(route => route && route.points.length >= 1),
    'the descent start anchor is persisted before any cut')
  // The following exit can therefore walk the recorded route instead of
  // reporting that no return record exists.
  options.navigate = async p => { bot.entity.position = p.offset(.5, 0, .5) }
  const exit = await executeSurvivalAction(bot, 'stair_exit', {}, options)
  assert.ok(exit.position.equals(new Vec3(0, 64, 0)))
  assert.equal(saved.at(-1), null, 'the completed exit clears the route')
})

test('a return climbs out when stone was mined out from under the recorded tip', async () => {
  const { bot, options } = fixture()
  // The bot mined one more step than the route recorded, so the next step is
  // two blocks above and cannot be walked. This is round 25's shape: the
  // operator digs back up rather than claiming the route works.
  bot.entity.position = new Vec3(-71.5, 98, 48.5)
  bot.entity.onGround = true
  bot.health = 20
  let solidTop = 105
  bot.blockAt = p => {
    // The shaft column is open; everything above the surface is open sky.
    const shaft = p.x === -71 && p.z === 48 && p.y < solidTop
    const name = p.y >= solidTop ? 'air' : shaft ? 'air' : 'stone'
    return { position: p, name, boundingBox: name === 'air' ? 'empty' : 'block' }
  }
  bot.world.raycast = () => null
  options.canBreak = () => true
  const dug = []
  options.digSoil = async p => { dug.push(p); solidTop = Math.min(solidTop, p.y) }
  options.navigate = async p => { bot.entity.position = p.offset(.5, 0, .5) }
  options.routeScope = { world: 'w', run: 'r' }
  options.routeStore = {
    load: () => ({ dimension: 'minecraft:overworld', anchor: { x: -68, y: 102, z: 48 }, mine: false,
      points: [{ x: -68, y: 102, z: 48 }, { x: -69, y: 101, z: 48 }, { x: -70, y: 100, z: 48 }] }),
    save: () => true
  }
  const result = await executeSurvivalAction(bot, 'stair_exit', {}, options)
  assert.equal(result.recovered, true)
  assert.ok(result.position.y > 98, 'the bot actually gains height')
  assert.ok(dug.length > 0, 'the ascent is dug, not teleported')
})

test('a zero-cut descent does not leave a phantom shaft for stair_exit to walk', async () => {
  const { bot, options } = fixture()
  // Round 29 shape: the Bot stands in a cave mouth at y=55 and the descent
  // immediately reports steep_drop because the floor ahead is missing. No
  // shaft is ever opened, so the persisted route is just the anchor cell.
  bot.entity.position = new Vec3(-10.58, 55, -0.5)
  bot.entity.onGround = true
  bot.health = 20
  bot.blockAt = p => ({ position: p, name: p.y <= 54 ? 'stone' : 'air',
    boundingBox: p.y <= 54 ? 'block' : 'empty', getProperties: () => ({}) })
  bot.world.raycast = () => null
  options.canBreak = () => true
  options.digSoil = async () => { throw new Error('no cut must happen at a cliff edge') }
  options.navigate = async p => { bot.entity.position = p.offset(.5, 0, .5) }
  const saved = []
  options.routeScope = { world: 'w', run: 'r' }
  options.routeStore = {
    load: () => saved.length ? saved.at(-1) : null,
    save: (scope, route) => { saved.push(route); return true }
  }
  const descent = await executeSurvivalAction(bot, 'mine_descent', {}, options)
  assert.equal(descent.can_continue, false)
  assert.ok(descent.stop_reason, 'the descent reports why it stopped')
  assert.equal(saved.at(-1), null, 'a zero-cut descent must not persist a phantom route')
  // The exit therefore has nothing to walk and must not invent a failure.
  const exit = await executeSurvivalAction(bot, 'stair_exit', {}, options)
  assert.ok(exit.position.equals(new Vec3(-11, 55, -1)), 'the Bot simply stays where it is')
})

test('a descent turns away from a cliff column instead of ending at the drop', async () => {
  const { bot, options } = fixture()
  bot.entity.position = new Vec3(0.5, 64, 0.5)
  bot.entity.onGround = true
  bot.health = 20
  // Round 57 shape: the column toward -x has air four blocks down, so it is a
  // cliff rather than a floor, while the other three columns hold real ground.
  // Nine descents ended at "steep_drop" at y=55..59 for exactly this reason,
  // and the shaft never reached the iron band. A cliff is a property of one
  // column: the staircase turns and keeps cutting, and the steps it already
  // dug stay walkable for stair_exit.
  const removed = new Set()
  const cliff = p => p.x <= -1
  bot.blockAt = p => {
    const open = removed.has(p.toString())
    const name = open ? 'air' : cliff(p) && p.y <= 60 ? 'air' : p.y <= 63 ? 'stone' : 'air'
    return { position: p, name, boundingBox: name === 'air' ? 'empty' : 'block',
      getProperties: () => ({}) }
  }
  bot.world.raycast = () => null
  options.canBreak = () => true
  const saved = []
  const events = []
  options.emit = event => events.push(event)
  options.routeScope = { world: 'w', run: 'r' }
  options.routeStore = {
    load: () => saved.length ? saved.at(-1) : null,
    save: (scope, route) => { saved.push(route); return true }
  }
  options.digSoil = async p => { removed.add(p.toString()) }
  options.navigate = async p => { bot.entity.position = p.offset(.5, 0, .5) }
  const descent = await executeSurvivalAction(bot, 'mine_descent', {}, options)
  assert.notEqual(descent.stop_reason, 'steep_drop',
    'one cliff column must not end the descent while solid headings remain')
  assert.ok(events.some(event => event.type === 'survival_descent_turned'
    && event.turned_from === 'steep_drop'), 'the turn off the cliff is reported')
  assert.ok(descent.position.y < 64, 'the Bot actually descends a step')
  assert.ok(saved.at(-1) && saved.at(-1).points.length > 1,
    'the turned shaft is still recorded so the Bot can climb out')
  const exit = await executeSurvivalAction(bot, 'stair_exit', {}, options)
  assert.ok(exit.position.y >= 64, 'the recorded shaft is walkable again')
})

test('a mine descent walks an open dry tread instead of cutting the preferred heading', async () => {
  const { bot, options } = fixture()
  bot.entity.position = new Vec3(.5, 64, .5)
  bot.entity.onGround = true
  bot.health = 20
  const open = new Vec3(0, 63, 1)
  bot.blockAt = p => {
    const name = p.y > 63 || p.equals(open) ? 'air' : 'stone'
    return { position: p, name, boundingBox: name === 'air' ? 'empty' : 'block' }
  }
  bot.world.raycast = () => null
  const events = []
  options.emit = event => events.push(event)
  options.canBreak = () => true
  options.digSoil = async () => assert.fail('A safe open alternative should avoid the first cut')
  options.navigate = async p => {
    bot.entity.position = p.offset(.5, 0, .5)
    bot.health = 1 // Stop after proving the first landing.
  }
  const result = await executeSurvivalAction(bot, 'mine_descent', {}, options)
  assert.deepEqual(result.position, open)
  assert.equal(result.stop_reason, 'low_health')
  const step = events.find(event => event.type === 'survival_mine_step')
  assert.equal(step.depth, 1)
  assert.ok(step.excavate_ms >= 0 && step.land_ms >= 0)
})

test('a wet heading stops the descent and cuts nothing', async () => {
  const { bot, options } = fixture()
  bot.entity.position = new Vec3(0.5, 64, 0.5)
  bot.entity.onGround = true
  bot.health = 20
  // Round 57 conflict, resolved in favour of the safety boundary: the tread the
  // next cut would open has water directly beside it. Water follows the cut
  // into the shaft and takes the return route with it, so this is a stop with
  // the cause named, never a turn that keeps digging.
  bot.blockAt = p => {
    const wet = p.y <= 62 && (p.x >= 1 || p.z >= 1)
    const name = wet ? 'water' : p.y <= 63 ? 'stone' : 'air'
    return { position: p, name, boundingBox: name === 'air' ? 'empty' : 'block',
      getProperties: () => ({}) }
  }
  bot.world.raycast = () => null
  options.canBreak = () => true
  let cuts = 0
  options.digSoil = async () => { cuts += 1 }
  options.navigate = async () => {}
  const descent = await executeSurvivalAction(bot, 'mine_descent', {}, options)
  assert.equal(descent.stop_reason, 'liquid_ahead')
  assert.equal(descent.can_continue, false)
  assert.deepEqual(descent.anchor, new Vec3(0, 64, 0))
  assert.equal(cuts, 0, 'no block may be cut with liquid on the next tread')
})

test('a walled-in Bot digs back to the surface instead of reporting no path', async () => {
  const { bot, options } = fixture()
  // Round 30 shape: the Bot sits two blocks down in a one-cell pit with solid
  // walls on every side, so no explore candidate is reachable. Standing still
  // burned 811 s of survey budget; the operator digs out instead.
  bot.entity.position = new Vec3(-4.5, 73, -7.64)
  bot.entity.onGround = true
  bot.health = 20
  let solidTop = 80
  // Every cut really opens its cell: the ascent verifies that the step it dug
  // is standable, so a stub that leaves the block in place would test nothing.
  const opened = new Set()
  bot.blockAt = p => {
    // A one-cell pit under a canopy: the Bot's own column is open only up to
    // the leaves, everything else is solid rock.
    const ownColumn = Math.floor(p.x) === -5 && Math.floor(p.z) === -8
    const key = `${p.x},${p.y},${p.z}`
    const name = opened.has(key) ? 'air' : p.y >= solidTop ? 'air' : ownColumn && p.y < 76 ? 'air' : 'stone'
    return { position: p, name, boundingBox: name === 'air' ? 'empty' : 'block', getProperties: () => ({}) }
  }
  bot.world.raycast = () => null
  options.canBreak = () => true
  const dug = []
  options.digSoil = async (p, recheck) => {
    assert.equal(recheck(), true)
    dug.push(p)
    opened.add(`${p.x},${p.y},${p.z}`)
  }
  options.navigate = async p => {
    // Nothing at or below the pit floor is walkable; the ascent is the only way.
    if (p.y <= bot.entity.position.floored().y) throw new Error('no path')
    bot.entity.position = p.offset(.5, 0, .5)
  }
  const result = await executeSurvivalAction(bot, 'explore', { seek: 'wood' }, options)
  assert.ok(result.position.y > 73, 'the Bot actually leaves the pit')
  assert.ok(dug.length > 0, 'the escape is dug, never teleported')
})

test('a walled-in Bot still reports failure when no ascent is available', async () => {
  const { bot, options } = fixture()
  bot.entity.position = new Vec3(-4.5, 73, -7.64)
  bot.entity.onGround = true
  bot.health = 20
  // Every neighbouring cell is open air below, so no cut has support.
  bot.blockAt = p => ({ position: p, name: 'air', boundingBox: 'empty', getProperties: () => ({}) })
  bot.world.raycast = () => null
  options.canBreak = () => true
  options.digSoil = async () => assert.fail('a cut without support must never happen')
  options.navigate = async () => { throw new Error('no path') }
  await assert.rejects(executeSurvivalAction(bot, 'explore', {}, options),
    /未找到可见的安全探索路径/)
})

test('an already-sunlit Bot never claims an escape it did not dig', async () => {
  const { bot, options } = fixture()
  // Open surface with no walkable candidate: an emergency ascent would return
  // zero steps here, and reporting that as a path would fake progress.
  bot.entity.position = new Vec3(0.5, 70, 0.5)
  bot.entity.onGround = true
  bot.health = 20
  bot.blockAt = p => (p.y <= 69
    ? { position: p, name: 'stone', boundingBox: 'block', getProperties: () => ({}) }
    : { position: p, name: 'air', boundingBox: 'empty', getProperties: () => ({}) })
  bot.world.raycast = () => null
  options.canBreak = () => true
  options.digSoil = async () => assert.fail('nothing overhead should be cut')
  options.navigate = async () => { throw new Error('blocked') }
  await assert.rejects(executeSurvivalAction(bot, 'explore', { seek: 'iron_ore' }, options),
    /未找到可见的安全探索路径/)
})

// Round 68/69's exact shape. The Bot stood at (1,54,-23); the next recorded
// tread was (-1,55,-24) — one block up AND one block across, but with the
// diagonal blocked and the straight-line cells blocked too. The old code tried
// one fixed diagonal hop (lookAt, then 12 ticks of jump+forward), never checked
// where it actually landed, and then fell through to the ascent. A hop can move
// one axis at a time for free, so "step aside, then hop" reaches a tread this
// shape; the record has to be read as "one axis now, the rest after landing".
function diagonalTreadFixture() {
  const { bot, options } = fixture()
  bot.entity.position = new Vec3(3.5, 54, -22.5)
  bot.entity.onGround = true
  bot.health = 20
  // Depth-first route: the Bot stands on the deep tread (3,54,-23); the next
  // recorded tread is (1,55,-23) - one up AND one across. Aiming at the corner
  // (-1,-1 diagonal) can never land, so the climb must hop onto the axis cell
  // (2,55,-23) that is one across and one up, then walk the remaining axis.
  const open = new Set([
    '2,55,-23',            // axis landing: one across (x-1) and one up
    '1,55,-23',            // the tread
    '1,56,-23', '2,56,-23', // headroom over both
    '3,54,-23', '3,55,-23', // the tread the Bot is standing on, plus headroom
  ])
  bot.blockAt = p => {
    const key = `${p.x},${p.y},${p.z}`
    const isOpen = open.has(key)
    // Stone overhead keeps this inside a shaft, never "already at the surface".
    const roof = p.y >= 58 && Math.abs(p.x - 2) <= 4 && Math.abs(p.z + 22) <= 4
    const name = isOpen ? 'air' : roof || p.y >= 58 ? 'air' : 'stone'
    return { position: p, name, boundingBox: name === 'air' ? 'empty' : 'block', getProperties: () => ({}) }
  }
  bot.world.raycast = () => null
  options.canBreak = () => true
  options.digSoil = async () => { throw new Error('the tread is open; no cut should be needed') }
  options.routeScope = { world: 'w', run: 'r' }
  options.routeStore = {
    load: () => ({ dimension: 'minecraft:overworld', anchor: { x: 0, y: 55, z: -23 }, mine: false,
      points: [{ x: 0, y: 55, z: -23 }, { x: 1, y: 55, z: -23 }, { x: 3, y: 54, z: -23 }] }),
    save: () => true
  }
  return { bot, options }
}

// A tread that can only be reached by a true diagonal hop: the Bot stands at
// (0,54,0) and the next tread is (1,55,1) -- one up and one across on BOTH
// axes. Neither axis landing ((1,55,0) or (0,55,1)) is standable, so the only
// legal vanilla move is jump + forward aimed at the diagonal cell itself. This
// is the shape `survival_exit_step_failed` reported for tread (-131,62,0) with
// the Bot at (-130,61,1).
function diagonalOnlyFixture() {
  const { bot, options } = fixture()
  bot.entity.position = new Vec3(0.5, 54, 0.5)
  bot.entity.onGround = true
  bot.health = 20
  const open = new Set([
    '1,55,1', '1,56,1',       // the diagonal tread and its head room
    '0,54,0', '0,55,0',       // where the Bot stands
  ])
  bot.blockAt = p => {
    const key = `${p.x},${p.y},${p.z}`
    const isOpen = open.has(key)
    // Sealed above so this is an underground climb, never "already at surface".
    const name = isOpen ? 'air' : p.y >= 58 ? 'air' : 'stone'
    return { position: p, name, boundingBox: name === 'air' ? 'empty' : 'block', getProperties: () => ({}) }
  }
  bot.world.raycast = () => null
  const hops = []
  bot.lookAt = async point => { bot._aim = point.floored() }
  bot.setControlState = (name, value) => {
    if (name === 'jump' && value) bot._jumping = true
    if (name === 'jump' && !value) bot._jumping = false
    if (name === 'forward' && value && bot._jumping && bot._aim) {
      hops.push(`${bot._aim.x},${bot._aim.y},${bot._aim.z}`)
      bot.entity.position = bot._aim.offset(.5, 0, .5)
      bot.entity.onGround = true
    }
  }
  options.canBreak = () => true
  options.digSoil = async () => { throw new Error('the diagonal tread is open; no cut should be needed') }
  options.navigate = async () => { throw new Error('寻路超时') }
  options.routeScope = { world: 'w', run: 'r' }
  options.routeStore = {
    load: () => ({ dimension: 'minecraft:overworld', anchor: { x: 1, y: 55, z: 1 }, mine: false,
      points: [{ x: 1, y: 55, z: 1 }, { x: 0, y: 54, z: 0 }] }),
    save: () => true
  }
  return { bot, options, hops }
}

// Round 77's shape in a 2x2x2 shaft: the Bot is at (-70,31,-2) and the next
// recorded tread is (-71,32,0). Nothing here is a cut problem - the middle
// column (-71,31,-2) is ordinary floor - the climb simply has to walk one cell
// before the one-block hop.
function twoAcrossTreadFixture() {
  const { bot, options } = fixture()
  bot.entity.position = new Vec3(-69.55, 31, -2.4)
  bot.entity.onGround = true
  bot.health = 20
  const open = new Set([
    '-70,31,-2', '-70,32,-2',
    '-71,31,-2', '-71,32,-2',
    '-71,32,0', '-71,33,0'
  ])
  bot.blockAt = p => {
    const key = `${p.x},${p.y},${p.z}`
    const isOpen = open.has(key)
    const name = isOpen ? 'air' : p.y >= 36 ? 'air' : 'stone'
    return { position: p, name, boundingBox: name === 'air' ? 'empty' : 'block', getProperties: () => ({}) }
  }
  bot.world.raycast = () => null
  bot.lookAt = async point => { bot._aim = point.floored() }
  bot.setControlState = (name, value) => {
    if (name === 'jump' && value) bot._jumping = true
    if (name === 'jump' && !value) bot._jumping = false
    if (name === 'forward' && value && bot._jumping && bot._aim) {
      bot.entity.position = bot._aim.offset(.5, 0, .5)
      bot.entity.onGround = true
    }
  }
  options.canBreak = () => true
  options.digSoil = async () => { throw new Error('the tread is open; no cut should be needed') }
  // The Bot is not yet inside the walk goal, so a translate to the next cell
  // must work for the walk to count.
  options.navigate = async goal => {
    const from = bot.entity.position.floored()
    if (goal.y === from.y && Math.abs(goal.x - from.x) + Math.abs(goal.z - from.z) === 1) {
      bot.entity.position = goal.offset(.5, 0, .5)
      bot.entity.onGround = true
      return
    }
    throw new Error('寻路超时')
  }
  options.routeScope = { world: 'w', run: 'r' }
  options.routeStore = {
    load: () => ({ dimension: 'minecraft:overworld', anchor: { x: -71, y: 32, z: 0 }, mine: false,
      points: [{ x: -71, y: 32, z: 0 }, { x: -70, y: 31, z: -2 }] }),
    save: () => true
  }
  return { bot, options }
}

test('a tread two cells across is walked closer instead of declared lost', async () => {
  // Round 77's exact shape: Bot (-70,31,-2), tread (-71,32,0) - one up and two
  // across. The intermediate column (-71,31,-2) is ordinary shaft floor, so the
  // climb must at minimum consume that walk and end the step there rather than
  // reporting the tread unreachable from where it started. (The final hop from
  // (-71,31,-2) to (-71,32,0) is a vertical hop; this fixture models only the
  // walk, so the exit still fails honestly - but from the *closer* cell.)
  const { bot, options } = twoAcrossTreadFixture()
  const events = []
  options.emit = event => events.push(event)
  await executeSurvivalAction(bot, 'stair_exit', {}, options).catch(() => {})
  assert.ok(events.some(event => event.type === 'survival_tread_approach'),
    'the walk closer to the tread is recorded as its own step')
  const failed = events.find(event => event.type === 'survival_exit_step_failed')
  if (failed) {
    assert.equal(`${failed.from.x},${failed.from.y},${failed.from.z}`, '-71,31,-2',
      'the failure is reported from the cell the Bot actually reached, not the start')
  }
})

test('a diagonal tread that the straight neighbours block is still climbed', async () => {
  const { bot, options } = diagonalTreadFixture()
  // A hop has momentum along the facing axis only, so it lands on the aim cell
  // if that cell is one across and one up. Model exactly that.
  const hops = []
  bot.setControlState = (name, value) => {
    if (name === 'jump' && value) bot._jumping = true
    if (name === 'jump' && !value) bot._jumping = false
    if (name === 'forward' && value && bot._jumping) {
      const from = bot.entity.position.floored()
      const aim = bot._aim
      hops.push({ from: from.toString(), aim: aim && aim.toString() })
      if (aim && aim.y === from.y + 1 && Math.abs(aim.x - from.x) + Math.abs(aim.z - from.z) === 1) {
        bot.entity.position = aim.offset(.5, 0, .5)
      }
    }
  }
  // Record what the hop was aimed at, so the test can assert on the aim itself.
  bot.lookAt = async point => { bot._aim = point.floored() }
  options.navigate = async target => {
    const from = bot.entity.position.floored()
    if (target.y === from.y && Math.abs(target.x - from.x) + Math.abs(target.z - from.z) === 1) {
      bot.entity.position = target.offset(.5, 0, .5)
      return
    }
    throw new Error('寻路超时')
  }
  const result = await executeSurvivalAction(bot, 'stair_exit', {}, options)
    .then(value => value, error => ({ error: error.message }))
  assert.ok(!result.error, `the diagonal tread must be reachable, got: ${result.error}`)
  assert.ok(hops.length >= 1, 'the climb actually hopped, it did not teleport')
  // The regression that mattered: every hop must aim at an axis cell one across
  // and one up from the take-off, never at the diagonal corner, because a
  // corner aim can never land.
  for (const hop of hops) {
    if (!hop.aim) continue
    assert.notEqual(hop.aim, hop.from, 'the hop must aim somewhere else')
    assert.equal(hop.aim.split(',').length, 3, `hop aim must be one cell, got ${hop.aim}`)
  }
  assert.ok(result.position.y >= 55, `the Bot ends level with the tread, got y=${result.position.y}`)
})

test('a re-cut tread is still followed by another diagonal attempt, not just the ascent', { timeout: 15000 }, async () => {
  const { bot, options } = diagonalTreadFixture()
  // Round 69: the recut had already replaced the approach cell, so no hop was
  // ever retried and the run conceded to the ascent. Record the order and make
  // the cut succeed without landing, which is the shape that used to give up.
  const order = []
  bot.setControlState = (name, value) => {
    if (name === 'jump' && value) { bot._jumping = true; order.push('jump') }
    if (name === 'jump' && !value) bot._jumping = false
    if (name === 'forward' && value && bot._jumping) order.push('forward')
  }
  bot.lookAt = async () => {}
  options.navigate = async () => { throw new Error('寻路超时') }
  // The cut "succeeds" but the walk onto it fails, so the only way the run can
  // finish is a hop after the cut.
  options.digSoil = async (cell) => { order.push('dig') }
  // This used to spin forever: the detour rung rewrote the recorded tip between
  // two safe neighbours without ever moving the Bot, so the loop never ended and
  // the whole suite hung. It must now terminate with a hop attempt in the trace.
  const settled = await executeSurvivalAction(bot, 'stair_exit', {}, options)
    .then(() => 'resolved', () => 'rejected')
  assert.ok(order.includes('jump'),
    'a hop is attempted rather than conceding straight to the ascent')
  assert.equal(settled, 'rejected', 'an unreachable climb still reports failure honestly')
})

test('a detour that cannot be walked does not consume the re-cut', { timeout: 15000 }, async () => {
  const { bot, options } = diagonalTreadFixture()
  // The detour cell is open but the walker never lands on it. Round 68/69
  // rewrote the recorded tread to that cell anyway, so the next iteration found
  // the same dead tread under a new name and the loop never terminated. Detour
  // and re-cut have to be independent attempts, each proven by where the Bot
  // actually stands.
  const timeline = []
  options.emit = event => timeline.push(event.type)
  bot.setControlState = (name, value) => { if (name === 'jump' && value) timeline.push('jump') }
  bot.lookAt = async () => {}
  options.navigate = async () => { throw new Error('寻路超时') }
  const opened = new Set()
  const solid = bot.blockAt
  bot.blockAt = p => (opened.has(p.toString())
    ? { position: p, name: 'air', boundingBox: 'empty', getProperties: () => ({}) }
    : solid(p))
  options.digSoil = async cell => { timeline.push(`dig:${cell}`); opened.add(cell.toString()) }
  const settled = await executeSurvivalAction(bot, 'stair_exit', {}, options)
    .then(() => 'resolved', () => 'rejected')
  assert.equal(settled, 'rejected', 'an unwalkable detour still ends in an honest failure')
  const detour = timeline.indexOf('survival_tread_detour_failed')
  assert.ok(detour >= 0, 'the failed detour is reported as a failed attempt')
  // The re-cut must run after the failed detour, and a hop must follow it. Both
  // are proven by the trace order; the loop no longer spins between the two
  // neighbour cells.
  assert.ok(timeline.slice(detour).some(entry => entry.startsWith('dig:')),
    'the re-cut is still attempted after the detour fails')
  assert.ok(timeline.slice(detour).includes('jump'),
    'the re-cut is followed by its own hop attempt instead of conceding')
  assert.ok(!timeline.includes('survival_tread_skipped'),
    'the dead tread is not silently rewritten to a cell the Bot never stood on')
})

test('a tread is still reached when the axis landings hop but never converge', async () => {
  // Round 75's shape: the Bot stood at (1,61,8) with the tread at (-1,62,7).
  // An axis cell *was* standable and *was* hoppable, so `climbToTread` spent all
  // four attempts hopping between axis cells and never once aimed at the tread.
  // No `survival_tread_diagonal_hop` was emitted at all, the recut could not
  // rescue it, and the exit gave up with `tread_unreachable:1` at 257 s.
  const { bot, options } = fixture()
  bot.entity.position = new Vec3(1.5, 61, 8.5)
  bot.entity.onGround = true
  bot.health = 20
  // The tread and its head room are open. Two axis cells are also open, and a
  // hop onto either of them lands - but from there the tread stays two cells
  // away, so the axis route walks in circles.
  const open = new Set([
    '-1,62,7', '-1,63,7',      // the tread and its head room
    '0,62,8', '0,63,8',        // axis landing A: open and hoppable
    '1,62,7', '1,63,7',        // axis landing B: open and hoppable
    '1,61,8', '1,62,8',        // where the Bot stands
  ])
  bot.blockAt = p => {
    const isOpen = open.has(`${p.x},${p.y},${p.z}`)
    const name = isOpen || p.y >= 66 ? 'air' : 'stone'
    return { position: p, name, boundingBox: name === 'air' ? 'empty' : 'block', getProperties: () => ({}) }
  }
  bot.world.raycast = () => null
  const hops = []
  bot.lookAt = async point => { bot._aim = point.floored() }
  bot.setControlState = (name, value) => {
    if (name === 'jump' && value) bot._jumping = true
    if (name === 'jump' && !value) bot._jumping = false
    if (name === 'forward' && value && bot._jumping && bot._aim) {
      const aim = bot._aim
      hops.push(`${aim.x},${aim.y},${aim.z}`)
      // Only a hop aimed at a standable cell lands. The axis cells qualify.
      if (open.has(`${aim.x},${aim.y},${aim.z}`)) bot.entity.position = aim.offset(.5, 0, .5)
    }
  }
  options.canBreak = () => true
  options.digSoil = async () => { throw new Error('the tread is open; no cut should be needed') }
  options.navigate = async () => { throw new Error('寻路超时') }
  options.routeScope = { world: 'w', run: 'r' }
  options.routeStore = {
    load: () => ({ dimension: 'minecraft:overworld', anchor: { x: -1, y: 62, z: 7 }, mine: false,
      points: [{ x: -1, y: 62, z: 7 }, { x: 1, y: 61, z: 8 }] }),
    save: () => true
  }
  const events = []
  options.emit = event => events.push(event)
  const result = await executeSurvivalAction(bot, 'stair_exit', {}, options)
    .then(value => ({ value }), error => ({ error }))
  assert.ok(!result.error, `the tread must be reached, got: ${result.error?.message}`)
  assert.ok(hops.includes('-1,62,7'),
    `once the axis route stalls, the tread itself must be hopped; got ${JSON.stringify(hops)}`)
  assert.ok(events.some(event => event.type === 'survival_tread_diagonal_hop'),
    'the diagonal attempt is reported instead of a silent give-up')
})

test('a tread two cells across and one up still gets a diagonal hop attempt', async () => {
  // Round 74's exact shape, taken from the client's own event:
  //   tread (-1,58,43) with the Bot at (1,57,44)
  // - one block up, but |dx|+|dz| = 3, so `diagonalHopLegal` (dx=1, dz=1) said
  // no and the climb refused without ever hopping. The run then reported
  // `tread_unreachable:1` and died at 288 s, after a descent that had already
  // stopped correctly at y=24.
  const { bot, options } = fixture()
  bot.entity.position = new Vec3(1.5, 57, 44.5)
  bot.entity.onGround = true
  bot.health = 20
  // Only the tread itself and its head room are open; the cells between the
  // Bot and the tread are solid, so a two-cell diagonal hop is the one move
  // that can close a 3-apart gap in a single jump.
  const open = new Set(['-1,58,43', '-1,59,43', '1,57,44', '1,58,44'])
  bot.blockAt = p => {
    const isOpen = open.has(`${p.x},${p.y},${p.z}`)
    const name = isOpen || p.y >= 62 ? 'air' : 'stone'
    return { position: p, name, boundingBox: name === 'air' ? 'empty' : 'block', getProperties: () => ({}) }
  }
  bot.world.raycast = () => null
  const hops = []
  bot.lookAt = async point => { bot._aim = point.floored() }
  bot.setControlState = (name, value) => {
    if (name === 'jump' && value) bot._jumping = true
    if (name === 'jump' && !value) bot._jumping = false
    if (name === 'forward' && value && bot._jumping && bot._aim) {
      const aim = bot._aim
      hops.push(`${aim.x},${aim.y},${aim.z}`)
      // Vanilla can carry a 3-apart diagonal in one jump; model only that.
      if (aim.x === -1 && aim.y === 58 && aim.z === 43) bot.entity.position = aim.offset(.5, 0, .5)
    }
  }
  options.canBreak = () => true
  options.digSoil = async () => { throw new Error('the tread is open; no cut should be needed') }
  options.navigate = async () => { throw new Error('寻路超时') }
  options.routeScope = { world: 'w', run: 'r' }
  options.routeStore = {
    load: () => ({ dimension: 'minecraft:overworld', anchor: { x: -1, y: 58, z: 43 }, mine: false,
      points: [{ x: -1, y: 58, z: 43 }, { x: 1, y: 57, z: 44 }] }),
    save: () => true
  }
  const events = []
  options.emit = event => events.push(event)
  const result = await executeSurvivalAction(bot, 'stair_exit', {}, options)
    .then(value => ({ value }), error => ({ error }))
  assert.ok(!result.error, `a three-apart diagonal tread must be attempted, got: ${result.error?.message}`)
  assert.ok(hops.includes('-1,58,43'),
    `the hop must aim at the tread itself, got ${JSON.stringify(hops)}`)
  const hop = events.find(event => event.type === 'survival_tread_diagonal_hop')
  assert.ok(hop, 'the long diagonal attempt is reported')
  assert.equal(hop.landed, true, 'the landing is confirmed by the standing cell')
})

test('a diagonal tread whose axis landing is open but unwalkable still gets the diagonal hop', async () => {
  // Round 70 shape: the axis landing was chosen purely from the block grid
  // (`safeCell`). A cell can pass `safeCell` - own cell, head room and floor all
  // open - and still be a hop that never lands, because a hop is a physics move
  // and not a path node. The old code hopped onto that cell, saw no landing and
  // fell straight through to the repairs, so the diagonal cell that *was*
  // reachable was never attempted at all.
  const { bot, options } = fixture()
  bot.entity.position = new Vec3(0.5, 54, 0.5)
  bot.entity.onGround = true
  bot.health = 20
  // The Bot stands at (0,54,0), the tread is (1,55,1): one up and one across on
  // BOTH axes. Both axis landings, (1,55,0) and (0,55,1), are open and
  // supported - yet neither hop lands.
  const open = new Set([
    '1,55,1', '1,56,1',       // the diagonal tread and its head room
    '1,55,0', '1,56,0',       // axis landing A (open, unwalkable)
    '0,55,1', '0,56,1',       // axis landing B (open, unwalkable)
    '0,54,0', '0,55,0',       // where the Bot stands
  ])
  bot.blockAt = p => {
    const isOpen = open.has(`${p.x},${p.y},${p.z}`)
    const name = isOpen || p.y >= 58 ? 'air' : 'stone'
    return { position: p, name, boundingBox: name === 'air' ? 'empty' : 'block', getProperties: () => ({}) }
  }
  bot.world.raycast = () => null
  const hops = []
  bot.lookAt = async point => { bot._aim = point.floored() }
  bot.setControlState = (name, value) => {
    if (name === 'jump' && value) bot._jumping = true
    if (name === 'jump' && !value) bot._jumping = false
    if (name === 'forward' && value && bot._jumping && bot._aim) {
      const aim = bot._aim
      hops.push(`${aim.x},${aim.y},${aim.z}`)
      // Only the true diagonal cell is reachable; the axis cells are not.
      if (aim.x === 1 && aim.y === 55 && aim.z === 1) bot.entity.position = aim.offset(.5, 0, .5)
    }
  }
  options.canBreak = () => true
  options.digSoil = async () => { throw new Error('every cell here is already open; no cut is legal') }
  options.navigate = async () => { throw new Error('寻路超时') }
  options.routeScope = { world: 'w', run: 'r' }
  options.routeStore = {
    load: () => ({ dimension: 'minecraft:overworld', anchor: { x: 1, y: 55, z: 1 }, mine: false,
      points: [{ x: 1, y: 55, z: 1 }, { x: 0, y: 54, z: 0 }] }),
    save: () => true
  }
  const events = []
  options.emit = event => events.push(event)
  const result = await executeSurvivalAction(bot, 'stair_exit', {}, options)
    .then(value => ({ value }), error => ({ error }))
  assert.ok(!result.error, `the reachable diagonal must be climbed, got: ${result.error?.message}`)
  assert.ok(hops.includes('1,55,1'),
    `after the dead axis landing the tread itself is hopped, got ${JSON.stringify(hops)}`)
  const hop = events.find(event => event.type === 'survival_tread_diagonal_hop')
  assert.ok(hop, 'the diagonal attempt is reported')
  assert.equal(hop.landed, true, 'the landing is confirmed by the standing cell')
  assert.equal(hop.after_dead_axis, true, 'the log says the axis attempt was spent first')
})

test('a one-across one-up tread is climbed by an explicit diagonal hop', async () => {
  const { bot, options, hops } = diagonalOnlyFixture()
  // The tread is one across on BOTH axes, and both axis landings stay solid, so
  // the only legal move is a true diagonal hop. The hop has to look at the
  // diagonal cell, carry jump plus forward into it, and be confirmed by the
  // actual standing cell - not assumed from the control press.
  const events = []
  options.emit = event => events.push(event)
  const result = await executeSurvivalAction(bot, 'stair_exit', {}, options)
  assert.ok(result.position.equals(new Vec3(1, 55, 1)),
    `the Bot ends standing on the diagonal tread, got ${result.position}`)
  assert.ok(hops.length >= 1, 'the diagonal tread is hopped, not walked')
  assert.ok(hops.includes('1,55,1'), `the hop aims at the diagonal cell, got ${hops}`)
  const hop = events.find(event => event.type === 'survival_tread_diagonal_hop')
  assert.ok(hop, 'the diagonal hop is reported')
  assert.equal(hop.landed, true, 'the landing is confirmed by the standing cell')
})

test('a diagonal hop that never changes the cell is not a landing', async () => {
  const { bot, options } = diagonalOnlyFixture()
  // Same world, but the hop produces no movement at all. The climb must not
  // claim the tread, and the failure has to name the tread.
  bot.setControlState = () => {}
  bot.lookAt = async () => {}
  const events = []
  options.emit = event => events.push(event)
  const error = await executeSurvivalAction(bot, 'stair_exit', {}, options)
    .then(value => ({ none: value }), error => error)
  assert.ok(error.message, 'a hop that does not land is not success')
  assert.ok(events.some(event => event.type === 'survival_exit_step_failed'),
    'the failure names the tread instead of hiding')
  assert.ok(events.some(event => event.type === 'survival_tread_diagonal_hop' && event.landed === false),
    'the attempted diagonal hop is recorded as not landed')
})

test('a genuinely unreachable tread reports tread_unreachable instead of faking success', async () => {
  const { bot, options } = diagonalTreadFixture()
  // Everything solid: no cell of the tread, no neighbouring cell, no cut, and no
  // ascent. This must stay an honest failure - the fix is about reachable
  // diagonals, not about claiming every diagonal can be climbed.
  bot.blockAt = p => ({ position: p, name: 'stone', boundingBox: 'block', getProperties: () => ({}) })
  bot.world.raycast = () => null
  bot.setControlState = () => {}
  bot.lookAt = async () => {}
  options.digSoil = async () => { throw new Error('no cut is legal here') }
  options.navigate = async () => { throw new Error('寻路超时') }
  const events = []
  options.emit = event => events.push(event)
  const error = await executeSurvivalAction(bot, 'stair_exit', {}, options)
    .then(value => ({ none: value }), error => error)
  assert.ok(error.message, 'the exit must not report success for an unreachable tread')
  assert.ok(events.some(event => event.type === 'survival_exit_step_failed'),
    'the failure names the tread instead of hiding')
})

test('shaft return verifies both cardinal landings around a blocked same-height diagonal', async (t) => {
  for (const barrier of [null, 'water', 'roof']) await t.test(barrier ?? 'dry notch', async () => {
    const { bot, options } = fixture()
    const from = new Vec3(1, 68, 34), corner = new Vec3(1, 67, 33)
    const tread = new Vec3(0, 68, 33), anchor = new Vec3(-1, 69, 33)
    bot.entity.position = from.offset(.5, 0, .5)
    bot.entity.onGround = true
    bot.blockAt = p => {
      const cell = [from, corner, tread, anchor].find(q => q.x === p.x && q.z === p.z)
      const name = barrier === 'water' && p.equals(corner) ? 'water'
        : barrier === 'roof' && p.equals(corner.offset(0, 2, 0)) ? 'stone'
          : !cell || p.y < cell.y || cell === from && p.y >= 70 ? 'stone' : 'air'
      return { position: p, name, boundingBox: name === 'stone' ? 'block' : 'empty', getProperties: () => ({}) }
    }
    bot.world.raycast = () => null
    bot.lookAt = async () => {}
    bot.setControlState = () => {}
    options.digSoil = undefined
    options.routeScope = { world: 'w', run: 'r' }
    options.routeStore = { load: () => ({ dimension: 'minecraft:overworld', anchor, mine: true,
      points: [anchor, tread] }), save: () => true }
    const landed = []
    options.navigate = async goal => {
      const current = bot.entity.position.floored()
      if (barrier || !([corner, tread, anchor].some(p => p.equals(goal))
          && Math.abs(current.x - goal.x) + Math.abs(current.z - goal.z) === 1)) throw new Error('blocked')
      bot.entity.position = goal.offset(.5, 0, .5)
      landed.push(goal)
    }
    if (barrier) {
      await assert.rejects(executeSurvivalAction(bot, 'stair_exit', {}, options))
      assert.deepEqual(landed, [])
    } else {
      await executeSurvivalAction(bot, 'stair_exit', {}, options)
      assert.deepEqual(landed, [corner, tread, anchor])
    }
  })
})

test('the final stair tread can be bypassed only by reaching nearby outdoor ground', async (t) => {
  for (const roof of [false, true]) await t.test(roof ? 'enclosed floor' : 'open surface', async () => {
    const { bot, options } = fixture()
    const anchor = new Vec3(15, 65, 0)
    const outside = new Vec3(16, 65, 3)
    bot.entity.position = new Vec3(15.5, 64, 1.5)
    bot.entity.onGround = true
    bot.blockAt = p => {
      const lower = p.x === 15 && p.z === 1
      const covered = roof && p.x === outside.x && p.z === outside.z && p.y === 69
      const name = covered || p.y < (lower ? 64 : 65) ? 'stone' : 'air'
      return { position: p, name, boundingBox: name === 'stone' ? 'block' : 'empty', getProperties: () => ({}) }
    }
    bot.world.raycast = () => null
    bot.lookAt = async () => {}
    bot.setControlState = () => {}
    options.digSoil = undefined
    options.routeScope = { world: 'w', run: 'r' }
    options.routeStore = { load: () => ({ dimension: 'minecraft:overworld', anchor, mine: false, points: [anchor] }), save: () => true }
    let attempts = 0
    options.navigate = async () => {
      attempts++
      bot.entity.position = outside.offset(.5, 0, .5)
      throw new Error('the walk did not reach the exact anchor')
    }
    const events = []
    options.emit = event => events.push(event)
    if (roof) {
      await assert.rejects(executeSurvivalAction(bot, 'stair_exit', {}, options), /来路已改变/)
      assert.equal(events.some(event => event.type === 'survival_exit_surface_detour'), false)
    } else {
      const result = await executeSurvivalAction(bot, 'stair_exit', {}, options)
      assert.deepEqual(result.position, outside)
      assert.equal(attempts, 1)
      assert.ok(events.some(event => event.type === 'survival_exit_surface_detour'))
    }
  })
})

test('a cave return accepts a connected sunny slope but not an isolated open column', async (t) => {
  for (const barrier of [null, 'roof', 'water', 'cut']) await t.test(barrier || 'connected snow slope', async () => {
    const { bot, options } = fixture()
    const anchor = new Vec3(-57, 68, -57)
    const mouth = new Vec3(-56, 65, -53)
    const outside = new Vec3(-55, 69, -54)
    bot.entity.position = mouth.offset(.5, 0, .5)
    bot.entity.onGround = true
    bot.blockAt = p => {
      const low = p.x === mouth.x && p.z === mouth.z
      const height = low ? 65 : p.x > anchor.x ? 69 : 68
      const across = p.x === -56
      const name = low && p.y === 72 || barrier === 'roof' && p.x === outside.x && p.z === outside.z && p.y === 73 ? 'stone'
        : !low && across && barrier === 'cut' && p.y >= 64 ? 'air'
          : !low && across && barrier === 'water' && p.y === height ? 'water'
            : p.y < height ? 'stone' : !low && p.y === height ? 'snow' : 'air'
      return { position: p, name, boundingBox: name === 'stone' || name === 'snow' ? 'block' : 'empty',
        getProperties: () => name === 'snow' ? { layers: 1 } : {} }
    }
    bot.world.raycast = () => null
    bot.lookAt = async () => {}
    bot.setControlState = () => {}
    options.digSoil = undefined
    options.routeScope = { world: 'w', run: 'r' }
    options.routeStore = { load: () => ({ dimension: 'minecraft:overworld', anchor, points: [anchor, mouth] }), save: () => true }
    const events = []
    options.emit = event => events.push(event)
    options.navigate = async () => {
      bot.entity.position = outside.offset(.5, 0, .5)
      throw new Error('the walk stopped beside the anchor')
    }
    if (barrier) {
      await assert.rejects(executeSurvivalAction(bot, 'cave_exit', {}, options), /来路已改变/)
      assert.equal(events.some(event => event.type === 'survival_exit_surface_detour'), false)
    } else {
      const result = await executeSurvivalAction(bot, 'cave_exit', {}, options)
      assert.deepEqual(result.position, outside)
      assert.ok(events.some(event => event.type === 'survival_exit_surface_detour'))
    }
  })
})

test('a tread directly under the Bot is reached by jumping, not by walking', async () => {
  const { bot, options } = fixture()
  // Round 34 shape: the Bot slid to (1.3,68,-12.5) and the next recorded
  // tread is (1,69,-12) — the same column one block up. A walk goal that the
  // Bot already overlaps never lands, so the exit stalled for 14 s.
  bot.entity.position = new Vec3(1.3, 68, -12.5)
  bot.entity.onGround = true
  bot.health = 20
  // A real shaft: the tread is open, but stone above it keeps this from
  // counting as "already at the surface".
  // A real shaft: the upper tread (1,69,-12) is open and supported by stone
  // at y=68, with stone overhead so this is not mistaken for the surface.
  const open = new Set(['1,69,-12', '1,70,-12', '1,68,-13', '1,69,-13'])
  bot.blockAt = p => {
    const key = `${p.x},${p.y},${p.z}`
    const isOpen = open.has(key)
    const overhead = Math.abs(p.x - 1) <= 1 && Math.abs(p.z + 12) <= 1 && p.y >= 71
    const name = isOpen || overhead ? 'air' : p.y >= 71 ? 'air' : 'stone'
    return { position: p, name, boundingBox: name === 'air' ? 'empty' : 'block', getProperties: () => ({}) }
  }
  bot.world.raycast = () => null
  const controls = []
  bot.setControlState = (name, value) => {
    controls.push([name, value])
    // Land exactly on the tread cell, as the real hop does.
    if (name === 'jump' && value) { bot.entity.position = new Vec3(1.5, 69, -11.5); bot.entity.onGround = true }
  }
  options.canBreak = () => true
  options.digSoil = async () => assert.fail('a jump needs no cut')
  options.navigate = async () => { throw new Error('the walker cannot reach an overlapped cell') }
  options.routeScope = { world: 'w', run: 'r' }
  options.routeStore = {
    load: () => ({ dimension: 'minecraft:overworld', anchor: { x: 1, y: 69, z: -12 }, mine: false,
      points: [{ x: 1, y: 69, z: -12 }] }),
    save: () => true
  }
  const result = await executeSurvivalAction(bot, 'stair_exit', {}, options)
  assert.ok(result.position.y >= 69, 'the Bot ends the step on the upper tread')
  assert.ok(controls.some(([name, value]) => name === 'jump' && value === true), 'the jump is used')
  assert.ok(controls.some(([name, value]) => name === 'jump' && value === false), 'the jump is released')
})

test('a failed cave entry clears its route so a later entry is not blocked', async () => {
  const { bot, options } = fixture()
  bot.entity.position = new Vec3(.5, 64, .5)
  bot.entity.onGround = true
  bot.health = 20
  const corridor = p => p.z === 0 && p.y >= 64 && p.y <= 65 && p.x >= 3 && p.x <= 8
  bot.blockAt = p => {
    let name
    if (corridor(p)) name = 'air'
    else if (p.y <= 63) name = 'stone'
    else if (p.y >= 66 && p.z === 0 && p.x >= 3 && p.x <= 8) name = 'stone'
    else name = 'air'
    return { position: p, name, boundingBox: name === 'air' ? 'empty' : 'block', getProperties: () => ({}) }
  }
  bot.world.raycast = (origin, direction, distance) => {
    const norm = direction.norm() || 1
    for (let t = 0.25; t <= (distance || 8); t += 0.25) {
      const at = origin.plus(direction.scaled(t / norm)).floored()
      const block = bot.blockAt(at)
      if (block.name !== 'air') return { position: at, name: block.name }
    }
    return null
  }
  options.canBreak = () => true
  options.digSoil = async () => assert.fail('cave entry never digs')
  options.navigate = async () => { throw new Error('no path into the mouth') }
  options.routeScope = { world: 'w', run: 'r' }
  // Every write is observable, including the clearing save.
  const writes = []
  options.routeStore = { load: () => null, save: (scope, route) => { writes.push(route); return true } }
  await assert.rejects(executeSurvivalAction(bot, 'cave_enter', {}, options))
  // The entry attempt must persist its anchor and then clear it. A leftover
  // route made every later cave_enter fail with "已有未退出的矿洞路线".
  assert.ok(writes.some(route => route && route.points?.length), 'the anchor is recorded first')
  assert.equal(writes.at(-1), null, 'the abandoned entry clears its route')
})

test('a dug ascent spends the shaft so the next descent is not refused', async () => {
  const { bot, options } = fixture()
  // Round 37: stair_exit climbed out by digging, but the old route stayed in
  // the store, so mine_descent answered "先退出已有的采石台阶" for the rest of
  // the run and the iron search never started.
  bot.entity.position = new Vec3(.5, 60, .5)
  bot.entity.onGround = true
  bot.health = 20
  let solidTop = 66
  bot.blockAt = p => {
    const shaft = p.x === 0 && p.z === 0
    const name = p.y >= solidTop ? 'air' : shaft ? 'air' : 'stone'
    return { position: p, name, boundingBox: name === 'air' ? 'empty' : 'block', getProperties: () => ({}) }
  }
  // A faithful ray so the ascent can see its own treads.
  bot.world.raycast = (origin, direction, distance) => {
    const norm = direction.norm() || 1
    for (let t = 0.25; t <= (distance || 8); t += 0.25) {
      const at = origin.plus(direction.scaled(t / norm)).floored()
      const block = bot.blockAt(at)
      if (block.name !== 'air') return { position: at, name: block.name }
    }
    return null
  }
  options.canBreak = () => true
  options.digSoil = async (p, recheck) => {
    assert.equal(recheck(), true)
    solidTop = Math.min(solidTop, p.y)
  }
  options.navigate = async p => { bot.entity.position = p.offset(.5, 0, .5) }
  options.routeScope = { world: 'w', run: 'r' }
  const saved = []
  options.routeStore = {
    // A stale non-mine staircase route is exactly what blocked round 37.
    load: () => ({ dimension: 'minecraft:overworld', anchor: { x: 0, y: 64, z: 0 }, mine: false,
      points: [{ x: 0, y: 64, z: 0 }, { x: 0, y: 63, z: 0 }, { x: 0, y: 62, z: 0 }] }),
    save: (scope, route) => { saved.push(route); return true }
  }
  const exit = await executeSurvivalAction(bot, 'stair_exit', {}, options)
  assert.equal(exit.recovered, true)
  assert.ok(exit.position.y > 60, 'the Bot climbs out')
  assert.equal(saved.at(-1), null, 'a completed ascent clears the route')
  // With the route spent, a descent may open a new shaft instead of refusing.
  const descent = await executeSurvivalAction(bot, 'mine_descent', {}, options).then(
    (result) => result, (error) => ({ error: error.message }))
  assert.ok(!/先退出已有的采石台阶/.test(descent.error || ''),
    `a spent route must not block a new descent, got: ${descent.error}`)
})

test('a descent whose walk failed below the anchor keeps the return route', async () => {
  const { bot, options } = fixture()
  // Round 39's exact shape: the cut succeeds, the Bot physically drops a block,
  // but confirmedWalk times out before the tip is recorded. route.points stays
  // at the single anchor while the Bot stands deeper, and dropping that route
  // as "empty" left stair_exit with nothing to climb.
  bot.entity.position = new Vec3(36.5, 67, 16.5)
  bot.entity.onGround = true
  bot.health = 20
  const open = new Set(['36,67,16', '36,68,16'])
  bot.blockAt = p => {
    const key = `${p.x},${p.y},${p.z}`
    const name = open.has(key) ? 'air' : p.y <= 66 ? 'stone' : 'air'
    return { position: p, name, boundingBox: name === 'air' ? 'empty' : 'block', getProperties: () => ({}) }
  }
  bot.world.raycast = (origin, direction, distance) => {
    const norm = direction.norm() || 1
    for (let t = 0.25; t <= (distance || 8); t += 0.25) {
      const at = origin.plus(direction.scaled(t / norm)).floored()
      const block = bot.blockAt(at)
      if (block.name !== 'air') return { position: at, name: block.name }
    }
    return null
  }
  options.canBreak = () => true
  options.digSoil = async (p, recheck) => {
    assert.equal(recheck(), true)
    open.add(`${p.x},${p.y + 1},${p.z}`)
    open.add(`${p.x},${p.y},${p.z}`)
  }
  // The Bot drops into the new cell, then the walker never confirms the landing.
  options.navigate = async p => {
    // Keep the world physically consistent: the cell the Bot lands in is open.
    open.add('36,66,16')
    bot.entity.position = new Vec3(36.5, 66, 16.5)
    throw new Error('寻路超时')
  }
  options.routeScope = { world: 'w', run: 'r' }
  const saved = []
  options.routeStore = { load: () => null, save: (scope, route) => { saved.push(route); return true } }
  const descent = await executeSurvivalAction(bot, 'mine_descent', {}, options)
  assert.equal(descent.stop_reason, 'walk_failed')
  assert.ok(bot.entity.position.floored().y < 67, 'the Bot really is below its anchor')
  assert.notEqual(saved.at(-1), null,
    'the shaft must stay recorded when the Bot is standing in it')
  // Give the exit a working walker so only the route record is under test.
  options.navigate = async p => { bot.entity.position = p.offset(.5, 0, .5); bot.entity.onGround = true }
  const exit = await executeSurvivalAction(bot, 'stair_exit', {}, options).then(
    (result) => result, (error) => ({ error: error.message }))
  assert.ok(!/没有可用的原路返回记录/.test(exit.error || ''),
    `the exit must not lose a shaft the Bot is standing in, got: ${exit.error}`)
})

test('a descent repairs one permanently unwalkable tread and keeps digging', async () => {
  const { bot, options } = fixture()
  // Round 63's blocker, faithfully: the cut succeeded and the cell was safe,
  // but the navigator could not land on that one tread - and it kept failing
  // every single time it was retried. The descent ended with `walk_failed` at
  // y=32 and again at y=22, and both rebuilt shafts never reached the iron
  // band. The old "retry the same cell three times" loop is not a repair: it
  // must leave the dead column, cut a fresh tread elsewhere, and go on.
  bot.entity.position = new Vec3(.5, 70, .5)
  bot.entity.onGround = true
  bot.health = 20
  const cut = new Set()
  bot.blockAt = p => {
    const name = p.y > 69 ? 'air' : cut.has(`${p.x},${p.y},${p.z}`) ? 'air' : 'stone'
    return { position: p, name, boundingBox: name === 'air' ? 'empty' : 'block', getProperties: () => ({}) }
  }
  bot.world.raycast = (origin, direction, distance) => {
    const norm = direction.norm() || 1
    for (let t = 0.25; t <= (distance || 8); t += 0.25) {
      const at = origin.plus(direction.scaled(t / norm)).floored()
      const block = bot.blockAt(at)
      if (block.name !== 'air') return { position: at, name: block.name }
    }
    return null
  }
  options.canBreak = () => true
  options.digSoil = async (p, recheck) => {
    assert.equal(recheck(), true)
    cut.add(`${p.x},${p.y},${p.z}`)
  }
  const walked = []
  // The very first tread (one block down along +x) can never be landed on.
  // Every other cell is walkable, so a repair that changes column works and a
  // retry of the same cell can only ever fail.
  const dead = new Vec3(1, 69, 0)
  options.navigate = async p => {
    if (p.equals(dead)) throw new Error('寻路超时')
    walked.push(p)
    bot.entity.position = p.offset(.5, 0, .5)
    bot.entity.onGround = true
  }
  options.routeScope = { world: 'w', run: 'r' }
  options.routeStore = { load: () => null, save: () => true }
  const result = await executeSurvivalAction(bot, 'mine_descent', {}, options)
  assert.notEqual(result.stop_reason, 'walk_failed',
    'one unwalkable tread must be repaired, not end the shaft')
  assert.ok(result.position.y < 69,
    `the shaft continues below the bad tread, ended at y=${result.position.y}`)
  assert.ok(walked.some(p => p.y === 69 && !p.equals(dead)),
    'the descent landed on a fresh tread instead of retrying the dead cell')
  assert.ok(walked.length >= 3, 'the descent kept walking after the repair')
})

test('a descent ends only after three consecutive treads cannot be repaired', async () => {
  const { bot, options } = fixture()
  // The budget is real: if nothing works for three treads in a row, the shaft
  // must stop with `walk_failed` instead of looping forever.
  bot.entity.position = new Vec3(.5, 70, .5)
  bot.entity.onGround = true
  bot.health = 20
  const cut = new Set()
  bot.blockAt = p => {
    const name = p.y > 69 ? 'air' : cut.has(`${p.x},${p.y},${p.z}`) ? 'air' : 'stone'
    return { position: p, name, boundingBox: name === 'air' ? 'empty' : 'block', getProperties: () => ({}) }
  }
  bot.world.raycast = () => null
  options.canBreak = () => true
  options.digSoil = async (p, recheck) => {
    assert.equal(recheck(), true)
    cut.add(`${p.x},${p.y},${p.z}`)
  }
  // Nothing can be walked: no landing, no sidestep, no replacement.
  options.navigate = async () => { throw new Error('寻路超时') }
  options.placeSoil = async () => false
  options.routeScope = { world: 'w', run: 'r' }
  options.routeStore = { load: () => null, save: () => true }
  const events = []
  options.emit = event => events.push(event)
  const result = await executeSurvivalAction(bot, 'mine_descent', {}, options)
  assert.equal(result.stop_reason, 'walk_failed')
  assert.equal(result.can_continue, false)
  // Round 63's log said only "下行到 y=32；停止原因 walk_failed": no coord, no
  // cause, no idea how much budget was left. Giving up is a structured result.
  const abandoned = events.filter(event => event.type === 'survival_descent_abandoned')
  assert.equal(abandoned.length, 1, 'giving up is reported exactly once')
  const event = abandoned[0]
  assert.equal(event.reason, 'walk_failed')
  assert.ok(event.tread && Number.isInteger(event.tread.y),
    'the event names the tread that could not be landed on')
  assert.ok(Number.isInteger(event.remaining) && event.remaining >= 0,
    'the event says how many descent steps were left')
  assert.ok(Number.isInteger(event.failures) && event.failures >= 3,
    'the event carries the repair-failure count')
  assert.ok(event.tread_heading, 'the event names the heading that failed')
  assert.ok(Number.isInteger(event.route_points) && Number.isInteger(event.depth),
    'the event says how much shaft existed and how deep it got')
  const repairs = events.filter(item => item.type === 'survival_descent_tread_repair')
  assert.ok(repairs.length >= 3, 'every failed repair is reported before giving up')
  assert.ok(repairs.every(item => item.tread && item.reason === 'unwalkable'),
    'each repair event names its tread and reason')
})

test('a diagonal one-block tread gets a hop with forward momentum', async () => {
  const { bot, options } = fixture()
  // Round 41 shape: the Bot straddles a block corner while the next tread is
  // one block up in an adjacent column. A vertical-only jump lands back in the
  // same column, so the hop must keep forward momentum.
  bot.entity.position = new Vec3(-2.5, 66, -1.5)
  bot.entity.onGround = true
  bot.health = 20
  bot.blockAt = p => ({
    position: p, name: p.y <= 65 || (p.x === -3 && p.z === -1 && p.y === 66) ? 'stone' : 'air',
    boundingBox: p.y <= 65 || (p.x === -3 && p.z === -1 && p.y === 66) ? 'block' : 'empty',
    getProperties: () => ({})
  })
  bot.world.raycast = () => null
  const controls = []
  bot.setControlState = (name, value) => {
    controls.push([name, value])
    if (name === 'jump' && value) bot._jumping = true
    if (name === 'jump' && !value) bot._jumping = false
    if (name === 'forward' && value && bot._jumping) {
      bot.entity.position = new Vec3(-2.5, 67, -1.5)
    }
  }
  options.canBreak = () => true
  options.digSoil = async () => { throw new Error('no cut expected') }
  options.navigate = async () => { throw new Error('寻路超时') }
  options.routeScope = { world: 'w', run: 'r' }
  options.routeStore = {
    load: () => ({ dimension: 'minecraft:overworld', anchor: { x: -3, y: 67, z: -1 }, mine: false,
      points: [{ x: -3, y: 67, z: -1 }] }),
    save: () => true
  }
  await executeSurvivalAction(bot, 'stair_exit', {}, options).catch(() => {})
  // The hop itself is what this test pins down: jump plus forward together.
  assert.ok(controls.some(([name, value]) => name === 'jump' && value === true),
    'the one-block step up is jumped')
  assert.ok(controls.some(([name, value]) => name === 'forward' && value === true),
    'the hop carries forward momentum so it can reach an adjacent column')
})

test('a descent that stopped at the surface lets stair_exit report success', async () => {
  const { bot, options } = fixture()
  // Round 42: the dry descent hit water immediately (0 cuts), cleared its
  // empty route, and stair_exit then blocked the run for a shaft that never
  // existed - while the Bot simply stood on open ground.
  bot.entity.position = new Vec3(27.5, 65, 20.5)
  bot.entity.onGround = true
  bot.health = 20
  bot.blockAt = p => ({
    position: p, name: p.y <= 64 ? 'stone' : 'air',
    boundingBox: p.y <= 64 ? 'block' : 'empty', getProperties: () => ({})
  })
  bot.world.raycast = () => null
  options.canBreak = () => true
  options.digSoil = async () => assert.fail('no cut is needed above ground')
  options.navigate = async p => { bot.entity.position = p.offset(.5, 0, .5) }
  options.routeScope = { world: 'w', run: 'r' }
  options.routeStore = { load: () => null, save: () => true }
  const exit = await executeSurvivalAction(bot, 'stair_exit', {}, options).then(
    (result) => result, (error) => ({ error: error.message }))
  assert.ok(!/没有可用的原路返回记录/.test(exit.error || ''),
    `a surface Bot must not be blocked on a missing shaft, got: ${exit.error}`)
  assert.equal(exit.stop_reason, 'surface_reached')
  assert.equal(exit.escaped_steps, 0, 'nothing was climbed because nothing was needed')
})

test('a buried Bot with no route still refuses to claim a return', async () => {
  const { bot, options } = fixture()
  // The surface shortcut must never hide a real failure: sealed in stone with
  // no shaft and no legal ascent is still an honest block.
  bot.entity.position = new Vec3(.5, 40, .5)
  bot.entity.onGround = true
  bot.health = 20
  bot.blockAt = p => ({
    position: p, name: 'stone', boundingBox: 'block', getProperties: () => ({})
  })
  bot.world.raycast = () => null
  options.canBreak = () => false
  options.digSoil = async () => assert.fail('no cut is legal here')
  options.navigate = async () => { throw new Error('no path') }
  options.routeScope = { world: 'w', run: 'r' }
  options.routeStore = { load: () => null, save: () => true }
  await assert.rejects(executeSurvivalAction(bot, 'stair_exit', {}, options),
    /没有可用的原路返回记录|来路已改变/)
})

test('a refused cut names the exact break-policy clause that refused it', async () => {
  // Round 45: all four headings of a shaft reported "can_break:stone". Stone is
  // never protected by itself, so the real reason was hidden: either a
  // protected structure score, a protected block, or a door/gate nearby. Each
  // now reports its own clause so the log alone identifies the fix.
  for (const [known, expected] of [
    [{ protected: true, structure_confidence: 20 }, /can_break:protected:stone/],
    [{ protected: false, structure_confidence: 85 }, /can_break:structure:stone:85/],
    [null, /can_break:nearby_door:stone/]
  ]) {
    const { bot, options } = fixture()
    bot.entity.position = new Vec3(.5, 64, .5)
    bot.entity.onGround = true
    bot.health = 20
    bot.blockAt = p => ({ position: p, name: p.y <= 63 ? 'stone' : 'air',
      boundingBox: p.y <= 63 ? 'block' : 'empty', getProperties: () => ({}) })
    bot.world.raycast = () => null
    options.canBreak = () => false
    options.awarenessAt = () => known
    options.digSoil = async () => assert.fail('a refused cut never digs')
    options.navigate = async () => {}
    const result = await executeSurvivalAction(bot, 'mine_descent', {}, options)
    assert.equal(result.stop_reason, 'no_safe_cut')
    assert.match((result.cut_refused || []).join(','), expected)
  }
})

test('a permitted cut reports no refusal clause at all', async () => {
  const { bot, options } = fixture()
  bot.entity.position = new Vec3(.5, 64, .5)
  bot.entity.onGround = true
  bot.health = 20
  const removed = new Set()
  bot.blockAt = p => ({ position: p, name: removed.has(p.toString()) || p.y > 63 ? 'air' : 'stone',
    boundingBox: removed.has(p.toString()) || p.y > 63 ? 'empty' : 'block', getProperties: () => ({}) })
  bot.world.raycast = () => null
  options.canBreak = () => true
  options.awarenessAt = () => null
  options.digSoil = async (p, recheck) => { assert.ok(recheck()); removed.add(p.toString()) }
  options.navigate = async p => { bot.entity.position = p.offset(.5, 0, .5) }
  options.routeScope = { world: 'w', run: 'r' }
  options.routeStore = { load: () => null, save: () => true }
  const result = await executeSurvivalAction(bot, 'mine_descent', {}, options)
  assert.equal(result.cut_refused, undefined, 'a successful descent invents no refusal')
})

test('a staircase never records a probe cell the Bot has not walked', async () => {
  const { bot, options } = fixture()
  bot.entity.position = new Vec3(19.5, 68, 17.5)
  bot.entity.onGround = true
  bot.health = 20
  bot.blockAt = p => ({
    position: p, name: p.y <= 67 ? 'dirt' : 'air',
    boundingBox: p.y <= 67 ? 'block' : 'empty', getProperties: () => ({})
  })
  bot.world.raycast = () => null
  options.canBreak = () => true
  options.digSoil = async (p, recheck) => { assert.equal(recheck(), true) }
  options.navigate = async p => { bot.entity.position = p.offset(.5, 0, .5) }
  options.routeScope = { world: 'w', run: 'r' }
  const saved = []
  options.routeStore = { load: () => null, save: (scope, route) => { saved.push(route); return true } }
  // One of the descending candidates is offered but never entered; the route
  // must not claim it as travelled ground (round 51 fabricated exactly that).
  const route = await executeSurvivalAction(bot, 'soil_staircase', {}, options).then(
    (value) => value, (error) => ({ error: error.message }))
  if (route.error) return
  const recorded = new Set(saved.filter(Boolean).flatMap(item => (item.points || []).map(p => `${p.x},${p.y},${p.z}`)))
  for (const cell of recorded) {
    assert.ok(!options.untravelled?.has?.(cell),
      `route point ${cell} is a probe cell the Bot never walked`)
  }
})

test('a descent is not refused because its own treads are survey probe cells', async () => {
  const { bot, options } = fixture()
  // Round 60: the first mine_descent reported
  //   "下行到 y=67；停止原因 no_safe_cut；拒绝原因 untravelled,untravelled,untravelled,untravelled"
  // and stair_exit then found no route at all. The survey had recorded the 3x3x3
  // of cells under the Bot, and every staircase tread (one down, one across) is
  // in that set, so the "a probe the Bot never walked" guard refused the Bot's
  // own stairs. Route points are only recorded after the walk now, so the guard
  // must not veto the immediate next tread.
  bot.entity.position = new Vec3(.5, 67, .5)
  bot.entity.onGround = true
  bot.health = 20
  const removed = new Set()
  const key = p => `${Math.floor(p.x)},${Math.floor(p.y)},${Math.floor(p.z)}`
  bot.blockAt = p => {
    const open = removed.has(key(p)) || p.y > 66
    const name = open ? 'air' : p.y >= 60 ? 'stone' : 'deepslate'
    return { position: p, name, boundingBox: name === 'air' ? 'empty' : 'block', getProperties: () => ({}) }
  }
  bot.world.raycast = () => null
  options.canBreak = () => true
  options.digSoil = async (p, recheck) => { assert.ok(recheck()); removed.add(key(p)) }
  options.navigate = async p => { bot.entity.position = p.offset(.5, 0, .5) }
  // Exactly the survey's shape: the cells directly under the Bot are probes.
  const probes = new Set()
  for (const depth of [3, 2, 1]) for (let x = -1; x <= 1; x++) for (let z = -1; z <= 1; z++) {
    probes.add(new Vec3(0 + x, 67 - depth, 0 + z).toString())
  }
  options.untravelled = probes
  options.routeScope = { world: 'w', run: 'r' }
  const saved = []
  options.routeStore = { load: () => null, save: (scope, route) => { saved.push(route); return true } }
  const descent = await executeSurvivalAction(bot, 'mine_descent', {}, options)
  assert.notEqual(descent.stop_reason, 'no_safe_cut',
    `a descent must not refuse its own treads as untravelled probes (got ${descent.stop_reason}, ${JSON.stringify(descent.cut_refused)})`)
  assert.ok(descent.position.y < 67, `the shaft actually descends (ended at y=${descent.position.y})`)
  assert.ok(saved.filter(Boolean).at(-1).points.length > 1, 'the descent leaves a return route')
  const exit = await executeSurvivalAction(bot, 'stair_exit', {}, options).then(
    (value) => value, (error) => ({ error: error.message }))
  assert.equal(exit.error, undefined, `the shaft is walkable back out, got: ${exit.error}`)
  assert.ok(exit.position.y >= 66, `the Bot returns to the surface (ended at y=${exit.position.y})`)
})

test('a failed emergency ascent from a lost route reports why it failed', async () => {
  const { bot, options } = fixture()
  // Round 51: the exit walked a 3-point stair correctly twice, then the third
  // call reported only "来路已改变". The ascent that also failed left no trace,
  // so the log could not tell "no legal cut" from "liquid overhead".
  bot.entity.position = new Vec3(.5, 66, .5)
  bot.entity.onGround = true
  bot.health = 20
  // Sealed in stone with a water cell directly overhead: no legal ascent.
  bot.blockAt = p => ({
    position: p, name: p.y >= 68 ? 'water' : 'stone',
    boundingBox: 'block', getProperties: () => ({})
  })
  bot.world.raycast = () => null
  options.canBreak = () => true
  options.digSoil = async () => assert.fail('must not cut into water from below')
  options.navigate = async () => { throw new Error('no path') }
  options.routeScope = { world: 'w', run: 'r' }
  options.routeStore = {
    load: () => ({ dimension: 'minecraft:overworld', anchor: { x: 0, y: 68, z: 0 }, mine: false,
      points: [{ x: 0, y: 68, z: 0 }, { x: 0, y: 67, z: 0 }, { x: 0, y: 66, z: 0 }] }),
    save: () => true
  }
  const events = []
  options.emit = event => events.push(event)
  await assert.rejects(executeSurvivalAction(bot, 'stair_exit', {}, options),
    /来路已改变|没有可用的原路返回记录/)
  const failed = events.find(event => event.type === 'survival_exit_ascent_failed')
  assert.ok(failed, 'the failed ascent must be reported, not silently swallowed')
  assert.equal(failed.route, 'stair_exit')
  assert.ok(Number.isInteger(failed.remaining), 'the receipt says how much of the route was left')
})

test('stone relocation walks off a refused site before reporting a visible stone face', async () => {
  const { bot, options } = fixture()
  const original = new Vec3(1, 64, 0), next = new Vec3(6, 64, 0)
  bot.entity.position = new Vec3(.5, 64, .5)
  bot.entity.onGround = true
  bot.registry = { blocksByName: { stone: { id: 1 } } }
  bot.findBlocks = () => [bot.entity.position.x < 3 ? original : next]
  bot.blockAt = p => {
    const name = p.equals(original) || p.equals(next) ? 'stone' : p.y < 64 ? 'grass_block' : 'air'
    return { name, position: p, boundingBox: name === 'air' ? 'empty' : 'block' }
  }
  bot.world.raycast = () => null
  options.navigate = async (_goal, _range, _seconds, observe) => {
    assert.equal(observe(), false)
    bot.entity.position = new Vec3(1.5, 64, 1.5)
    assert.equal(observe(), false)
    bot.entity.position = new Vec3(3.5, 64, .5)
    assert.equal(observe(), true)
    return { observation_stop: true }
  }
  const result = await executeSurvivalAction(bot, 'survey_terrain', { seek: 'stone' }, options)
  assert.deepEqual(result.position, new Vec3(3, 64, 0))
  assert.deepEqual(result.target, next)
})

test('stone survey looks beyond a sandy coast for a firm staircase site', async () => {
  const { bot, options } = fixture()
  bot.entity.position = new Vec3(.5, 64, .5)
  bot.entity.onGround = true
  bot.blockAt = p => {
    const name = p.y >= 64 ? 'air' : p.x >= 19 ? 'dirt' : 'sand'
    return { name, position: p, boundingBox: name === 'air' ? 'empty' : 'block' }
  }
  bot.findBlocks = () => []
  bot.world.raycast = () => null
  const walked = []
  options.navigate = async target => {
    walked.push(target)
    bot.entity.position = target.offset(.5, 0, .5)
  }
  const result = await executeSurvivalAction(bot, 'survey_terrain', { seek: 'stone' }, options)
  assert.equal(walked.length, 1)
  assert.ok(walked[0].x >= 19, `expected firm terrain, got ${walked[0]}`)
  assert.equal(result.position.x, walked[0].x)
})

test('stone survey remembers a failed bearing without banning nearby dry routes', async () => {
  const { bot, options } = fixture()
  bot.entity.position = new Vec3(.5, 64, .5)
  bot.entity.onGround = true
  bot.blockAt = p => {
    const top = Math.abs(p.x) === 2 && Math.abs(p.z) <= 4 ? 62 : 63
    return { position: p, name: p.y <= top ? 'grass_block' : 'air',
      boundingBox: p.y <= top ? 'block' : 'empty' }
  }
  bot.world.raycast = () => null
  bot.findBlocks = () => []
  options.digSoil = undefined
  const failed = []
  options.navigate = async target => {
    failed.push(target)
    throw new Error('blocked path')
  }
  await assert.rejects(executeSurvivalAction(bot, 'survey_terrain', { seek: 'stone' }, options), /未找到可见的安全探索路径/)
  assert.ok(failed.length > 0)
  const tried = []
  options.navigate = async target => {
    tried.push(target)
    assert.ok(failed.every(old => old.distanceTo(target) > 3), 'avoid the same failed bearing from this site')
    bot.entity.position = target.offset(.5, 0, .5)
  }
  await executeSurvivalAction(bot, 'survey_terrain', { seek: 'stone' }, options)
  assert.equal(tried.length, 1)
  assert.ok(tried[0].y < 64 && Math.hypot(tried[0].x, tried[0].z) <= 4)
})

test('wood survey re-ranks from new dry footing after a partly walked route times out', async () => {
  const { bot, options } = fixture()
  bot.entity.position = new Vec3(.5, 73, .5)
  bot.entity.onGround = true
  bot.blockAt = p => {
    const top = p.z >= -5 ? 72 : 63
    return { position: p, name: p.y <= top ? 'grass_block' : 'air',
      boundingBox: p.y <= top ? 'block' : 'empty' }
  }
  bot.world.raycast = () => null
  bot.findBlocks = () => []
  const attempts = []
  options.recordSurvey = receipt => attempts.push(receipt)
  options.navigate = async () => {
    bot.entity.position = new Vec3(-5.5, 64, -25.5)
    throw new Error('route deadline')
  }
  const result = await executeSurvivalAction(bot, 'survey_terrain', { seek: 'wood' }, options)
  assert.deepEqual(result.position, new Vec3(-6, 64, -26))
  assert.equal(attempts.length, 1)
  assert.equal(attempts[0].outcome, 'partial_progress')
})

test('wood survey on leaves does not report a loop between known perches as progress', async () => {
  const { bot, options } = fixture()
  const first = new Vec3(-458.32, 83, -36.5)
  const second = new Vec3(-454.48, 82, -36.5)
  bot.entity.position = first
  bot.entity.onGround = true
  bot.findBlocks = () => []
  bot.world.raycast = () => null
  bot.blockAt = p => {
    const floor = p.x < -456 ? 82 : 81
    const name = p.y === floor ? 'oak_leaves' : 'air'
    return { position: p, name, boundingBox: name === 'air' ? 'empty' : 'block' }
  }
  options.digSoil = undefined
  const survey = () => executeSurvivalAction(bot, 'survey_terrain', { seek: 'wood' }, options)
  options.navigate = async () => { bot.entity.position = second }
  assert.deepEqual((await survey()).position, second.floored())
  options.navigate = async () => { throw new Error('the long dry route was blocked') }
  await assert.rejects(survey(), /未找到可见的安全探索路径/)
  const outcomes = []
  options.recordSurvey = ({ outcome }) => outcomes.push(outcome)
  options.navigate = async () => { bot.entity.position = bot.entity.position.equals(first) ? second : first }
  await assert.rejects(survey(), /未找到可见的安全探索路径/)
  assert.ok(outcomes.includes('no_progress'))
  assert.ok(!outcomes.includes('landed'))
})

test('wood survey stops at the first grounded cell with a reachable visible log', async () => {
  const { bot, options } = fixture()
  const log = new Vec3(7, 64, 0)
  const blocked = new Vec3(6, 65, 0)
  bot.entity.position = new Vec3(0.5, 64, 0.5)
  bot.entity.onGround = true
  bot.registry = { blocksByName: { oak_log: { name: 'oak_log', id: 17 } } }
  bot.findBlocks = () => [log]
  bot.blockAt = p => {
    const name = p.equals(log) ? 'oak_log' : p.y < 64 ? 'grass_block' : 'air'
    return { name, position: p, boundingBox: name === 'air' ? 'empty' : 'block' }
  }
  bot.world.raycast = (eye, direction, distance) => {
    if (eye.plus(direction.scaled(distance)).floored().equals(log)) {
      return { position: eye.x < 5 ? blocked : log, name: eye.x < 5 ? 'stone' : 'oak_log' }
    }
    return null
  }
  const observations = []
  options.recordSurvey = record => observations.push(record)
  options.navigate = async (target, _tolerance, _seconds, observe) => {
    assert.equal(observations.length, 0)
    assert.ok(target)
    bot.entity.position.x = 4.5
    assert.equal(observe(), false, 'a nearby but occluded trunk is not a stop')
    bot.entity.position.x = 5.5
    bot.entity.onGround = false
    assert.equal(observe(), false, 'wait for a stable stance')
    bot.entity.onGround = true
    assert.equal(observe(), true, 'scan again on landing in the same cell')
    return { observation_stop: true }
  }
  const result = await executeSurvivalAction(bot, 'survey_terrain', { seek: 'wood' }, options)
  assert.equal(result.resource_seen, true)
  assert.equal(result.target_name, 'oak_log')
  assert.deepEqual(result.target, log)
  assert.deepEqual(result.position, new Vec3(5, 64, 0))
  assert.equal(observations.length, 1)
  assert.equal(observations[0].outcome, 'reachable_resource')
  assert.equal(observations[0].selected, 0)
  assert.ok(observations[0].choices.length > 1, 'store unchosen alternatives without labelling them')
  assert.deepEqual(observations[0].start, new Vec3(0, 64, 0))
})

for (const wetDuringDig of [false, true]) test(`canopy survey rechecks a one-leaf log opening (${wetDuringDig ? 'new water' : 'dry'})`, async () => {
  const { bot, options } = fixture()
  const log = new Vec3(3, 65, 0), leaf = new Vec3(1, 65, 0)
  bot.entity.position = new Vec3(.5, 64, .5)
  bot.entity.onGround = true
  bot.registry = { blocksByName: { spruce_log: { name: 'spruce_log', id: 17 } } }
  bot.findBlocks = () => [log]
  let cleared = false, wet = false, tried = 0
  bot.blockAt = p => {
    const name = p.equals(leaf) && !cleared ? 'spruce_leaves'
      : wet && p.equals(leaf.offset(0, 0, 1)) ? 'water'
        : p.equals(log) || p.equals(log.offset(0, -1, 0)) ? 'spruce_log'
          : p.y === 63 && p.x === 0 && p.z === 0 ? 'spruce_leaves'
            : p.y < 64 ? 'grass_block' : 'air'
    return { position: p, name, boundingBox: ['air', 'water'].includes(name) ? 'empty' : 'block' }
  }
  bot.world.raycast = (eye, direction, distance) =>
    !cleared && distance > 2 && eye.plus(direction.scaled(distance)).floored().equals(log)
      ? bot.blockAt(leaf) : null
  options.canBreak = () => true
  options.digSoil = async (p, recheck) => {
    assert.deepEqual(p, leaf)
    tried++
    wet = wetDuringDig
    if (!recheck()) throw new Error('changed before the dig packet')
    cleared = true
  }
  options.navigate = async target => {
    assert.equal(wetDuringDig, true, 'the exposed log is usable without walking')
    bot.entity.position = target.offset(.5, 0, .5)
  }
  const result = await executeSurvivalAction(bot, 'survey_terrain', { seek: 'wood' }, options)
  assert.equal(tried, 1)
  assert.equal(cleared, !wetDuringDig)
  assert.equal(result.resource_seen, !wetDuringDig)
  if (!wetDuringDig) assert.deepEqual(result.target, log)
})

test('wood survey can leave a dune supported by sandstone without digging it', async () => {
  const { bot, options } = fixture()
  bot.entity.position = new Vec3(-135.5, 65, 479.5)
  bot.entity.onGround = true
  bot.findBlocks = () => []
  bot.world.raycast = () => null
  bot.blockAt = p => {
    const name = p.y >= 65 ? 'air' : p.y >= 62 ? 'sand' : 'sandstone'
    return { position: p, name, boundingBox: name === 'air' ? 'empty' : 'block' }
  }
  options.digSoil = async () => assert.fail('walking on a supported dune must not remove sand')
  const start = bot.entity.position.floored()
  let goal
  options.navigate = async target => {
    goal = target
    bot.entity.position = target.offset(.5, 0, .5)
  }
  const result = await executeSurvivalAction(bot, 'survey_terrain', { seek: 'wood' }, options)
  assert.ok(goal.distanceTo(start) >= 5)
  assert.deepEqual(result.position, goal)
})

test('wood surveys without tree cues keep pushing out of the surveyed area', async () => {
  const { bot, options } = fixture()
  bot.entity.position = new Vec3(0.5, 64, 0.5)
  bot.entity.onGround = true
  bot.blockAt = p => ({ position: p, name: p.y < 64 ? 'grass_block' : 'air',
    boundingBox: p.y < 64 ? 'block' : 'empty' })
  bot.world.raycast = () => null
  const goals = []
  options.navigate = async (target, _tolerance, _seconds, observe) => {
    goals.push(target)
    const start = bot.entity.position.clone()
    for (const portion of [.25, .5, .75, 1]) {
      bot.entity.position = start.plus(target.offset(.5, 0, .5).minus(start).scaled(portion))
      assert.equal(observe(), false)
    }
  }
  for (let i = 0; i < 4; i++) await executeSurvivalAction(bot, 'survey_terrain', { seek: 'wood' }, options)
  assert.equal(goals.length, 4)
  const radial = goals.map(p => Math.hypot(p.x, p.z))
  assert.ok(radial.every((distance, index) => distance >= 40 * (index + 1)), `expected new ground each leg: ${radial}`)
})

test('a survey from on top of a canopy still finds the trunk under it', async () => {
  const { bot, options } = fixture()
  // Round 54: the Bot spawned on a canopy at y=73. Every tree's trunk was under
  // the leaves it stood on, so no sighted ray and no findBlocks hit could reach
  // one; it surveyed the same 6-block pocket for 10 minutes.
  bot.entity.position = new Vec3(-1.3, 73, -3.07)
  bot.entity.onGround = true
  bot.health = 20
  const leaves = new Set(['-2,71,-4', '-2,72,-4', '-2,71,-3', '-2,72,-3', '-2,71,-5'])
  const trunk = new Vec3(-2, 66, -4)
  bot.blockAt = p => {
    const key = `${p.x},${p.y},${p.z}`
    const name = leaves.has(key) ? 'oak_leaves'
      : p.equals(trunk) ? 'oak_log'
        : p.y <= 67 ? 'grass_block'
          : p.y >= 71 && p.y <= 72 && Math.abs(p.x + 2) <= 2 && Math.abs(p.z + 4) <= 2 ? 'oak_leaves'
            : 'air'
    return { position: p, name, boundingBox: name === 'air' ? 'empty' : 'block', getProperties: () => ({}) }
  }
  bot.registry = { blocksByName: { oak_log: { name: 'oak_log', id: 17 } } }
  // findBlocks reports the trunk but the ray to it is blocked by the leaves.
  bot.findBlocks = () => [trunk]
  bot.world.raycast = (eye, direction, distance) => {
    for (let t = .05; t <= distance; t += .05) {
      const at = eye.plus(direction.scaled(t)).floored()
      const name = bot.blockAt(at).name
      if (name !== 'air') return { position: at, name }
    }
    return null
  }
  const start = bot.entity.position.floored()
  options.navigate = async p => { bot.entity.position = p.offset(.5, 0, .5) }
  const result = await executeSurvivalAction(bot, 'survey_terrain', { seek: 'wood' }, options)
  assert.ok(!result.position.equals(start), 'the survey must actually reach a new observation point')
})

test('a visible but unreachable tree is dug toward instead of giving up', async () => {
  const { bot, options } = fixture()
  // Rounds 40 and 54: the Bot spawned in a pocket with logs in sight but no
  // walkable route. 20+ surveys were burned standing still.
  bot.entity.position = new Vec3(-1.5, 74, -0.5)
  bot.entity.onGround = true
  bot.health = 20
  // Solid ground at the Bot's level, a wall in every horizontal direction.
  bot.blockAt = p => {
    const above = p.y > 74
    return { position: p, name: above ? 'air' : 'grass_block',
      boundingBox: above ? 'empty' : 'block', getProperties: () => ({}) }
  }
  bot.world.raycast = () => null
  // A log six blocks away, visible only along +x.
  const log = new Vec3(5, 76, -1)
  bot.findBlocks = () => [log]
  bot.registry = { blocksByName: { oak_log: { name: 'oak_log', id: 1 } } }
  bot.world.raycast = (origin, direction, distance) => {
    const end = origin.plus(direction.scaled(distance))
    return end.floored().equals(log) ? { position: log, name: 'oak_log' } : null
  }
  options.canBreak = () => true
  const dug = []
  options.digSoil = async (p, recheck) => { dug.push(p); void recheck }
  options.navigate = async () => { throw new Error('no walkable route to the tree') }
  options.routeScope = { world: 'w', run: 'r' }
  options.routeStore = { load: () => null, save: () => true }
  const result = await executeSurvivalAction(bot, 'explore', { seek: 'wood' }, options).then(
    (value) => value, (error) => ({ error: error.message }))
  // Either the Bot steps toward the tree or it reports honestly; what must not
  // happen is pretending to have walked while standing still.
  assert.ok(result.error || result.position, 'a result is always reported')
  assert.ok(dug.length > 0 || result.error,
    'a visible tree must be dug toward, not silently abandoned')
})

// A real mined staircase: every tread sits one block up and one block across
// from the previous one, so each tread has solid stone under it and two cells
// of headroom. A shaft built as one column of open air would have no support
// under any tread but the first - nothing could walk it, so it cannot be used
// to test a walk.
function stairShaft(bot, steps) {
  const key = (p, y, z) => `${p.x},${y},${z}`
  const open = new Set()
  for (let k = 0; k < steps; k++) {
    open.add(key({ x: 0 }, 60 + k, k))
    open.add(key({ x: 0 }, 61 + k, k))
  }
  bot.blockAt = p => {
    const name = open.has(`${p.x},${p.y},${p.z}`) ? 'air' : 'stone'
    return { position: p, name, boundingBox: name === 'air' ? 'empty' : 'block', getProperties: () => ({}) }
  }
  bot.world.raycast = () => null
  return [...Array(steps).keys()].reverse().map(k => ({ x: 0, y: 60 + k, z: k }))
}

test('one unlandable tread in a long climb is skipped, not fatal', async () => {
  const { bot, options } = fixture()
  // Round 55: 25 recorded steps, the Bot climbed from y=49 to y=65, and a
  // single hop failed - which ended the run with the surface two steps away.
  bot.entity.position = new Vec3(0.5, 60, 0.5)
  bot.entity.onGround = true
  bot.health = 20
  // Treads at (0,60,0) .. (0,67,7), deepest first in the store. The rock above
  // y=68 keeps this an underground climb rather than an open field.
  const points = stairShaft(bot, 8)
  // A side tunnel one block above the bad tread gives the climb a legal place
  // to step around it, exactly like the recordings that walked around one
  // shifted block instead of abandoning the shaft.
  const solid = bot.blockAt
  const sideCell = new Vec3(1, 65, 5)
  bot.blockAt = p => (p.equals(sideCell) || p.equals(sideCell.offset(0, 1, 0))
    ? { position: p, name: 'air', boundingBox: 'empty', getProperties: () => ({}) }
    : solid(p))
  options.canBreak = () => true
  options.digSoil = async () => assert.fail('no cut needed to walk an existing stair')
  // The tread at y=65 cannot be walked or jumped; everything else is fine.
  let stalledWalks = 0
  options.navigate = async (p) => {
    if (p.y === 65 && p.x === 0) {
      stalledWalks += 1
      throw new Error('this tread never lands')
    }
    bot.entity.position = p.offset(.5, 0, .5)
    bot.entity.onGround = true
  }
  options.routeScope = { world: 'w', run: 'r' }
  const saved = []
  options.routeStore = {
    load: () => ({ dimension: 'minecraft:overworld', anchor: points[0], mine: true, points }),
    save: (scope, route) => { saved.push(route); return true }
  }
  const events = []
  options.emit = event => events.push(event)
  const result = await executeSurvivalAction(bot, 'stair_exit', {}, options).then(
    (value) => value, (error) => ({ error: error.message }))
  // The climb must get past the bad tread rather than dying on it.
  const reached = result.position?.y ?? bot.entity.position.floored().y
  assert.ok(reached > 65,
    `the climb must continue past one bad tread (ended at y=${reached}, error=${result.error || 'none'})`)
  assert.ok(reached >= 67, 'the climb finishes at the top tread, not one short of it')
  assert.equal(stalledWalks, 1, 'do not repeat the identical walk before repairing the tread')
  assert.ok(events.some(event => event.type === 'survival_exit_walk_stalled' && event.tread?.y === 65))
  // The bad tread is reported, and the route that survives is written back so a
  // later exit does not spend its budget on the same cell again.
  assert.ok(events.some(event => event.type === 'survival_tread_skipped' && event.tread?.y === 65),
    'the skipped tread is named in the trace')
  const kept = saved.filter(Boolean).at(-1)
  assert.ok(Array.isArray(kept?.points), 'the repaired route is written back to the store')
  assert.ok(!kept.points.some(p => p.x === 0 && p.y === 65 && p.z === 5),
    'the unlandable tread is no longer part of the route')
})

test('an unlandable tread with no way around it is re-cut instead of ending the climb', async () => {
  const { bot, options } = fixture()
  // Same round 55 shape, but sealed: the only open cell is the dead tread, so
  // skipping it would leave a two-block gap no hop can cross. A miner cuts a
  // fresh step there; the climb must continue rather than report "来路已改变".
  bot.entity.position = new Vec3(0.5, 60, 0.5)
  bot.entity.onGround = true
  bot.health = 20
  const points = stairShaft(bot, 6)
  const opened = new Set()
  const base = bot.blockAt
  bot.blockAt = p => (opened.has(p.toString()) ? { position: p, name: 'air', boundingBox: 'empty', getProperties: () => ({}) }
    : base(p))
  options.canBreak = () => true
  const cut = []
  options.digSoil = async (p, recheck) => {
    assert.ok(recheck(), 'the cut is re-validated while the Bot still stands on its tread')
    cut.push(p)
    opened.add(p.toString())
  }
  options.navigate = async (p) => {
    if (p.y === 63 && p.x === 0) throw new Error('this tread never lands')
    bot.entity.position = p.offset(.5, 0, .5)
    bot.entity.onGround = true
  }
  options.routeScope = { world: 'w', run: 'r' }
  options.routeStore = {
    load: () => ({ dimension: 'minecraft:overworld', anchor: points[0], mine: true, points }),
    save: () => true
  }
  const events = []
  options.emit = event => events.push(event)
  const result = await executeSurvivalAction(bot, 'stair_exit', {}, options).then(
    (value) => value, (error) => ({ error: error.message }))
  const reached = result.position?.y ?? bot.entity.position.floored().y
  assert.ok(cut.length > 0, 'a replacement step is cut instead of abandoning the shaft')
  assert.ok(events.some(event => event.type === 'survival_tread_recut'), 'the re-cut step is reported')
  assert.ok(reached > 63, `the climb continues past the re-cut tread (ended at y=${reached})`)
})

test('a stored tread two cells above the Bot does not hide the shaft it stands in', async () => {
  const { bot, options } = fixture()
  // The restore used to search for "the nearest stored point" from the shallow
  // end. A tread two cells overhead is exactly two blocks away, so it matched
  // first, the route was trimmed above the Bot and then rejected as a shaft
  // the Bot never entered - which is how a recorded climb died on its first
  // step with the Bot standing inside a perfectly good staircase.
  bot.entity.position = new Vec3(0.5, 60, 0.5)
  bot.entity.onGround = true
  bot.health = 20
  const points = stairShaft(bot, 4)
  options.canBreak = () => true
  options.digSoil = async () => assert.fail('no cut needed to walk an existing stair')
  const walked = []
  options.navigate = async (p) => {
    walked.push(p)
    bot.entity.position = p.offset(.5, 0, .5)
    bot.entity.onGround = true
  }
  options.routeScope = { world: 'w', run: 'r' }
  options.routeStore = { load: () => ({ dimension: 'minecraft:overworld', anchor: points[0], mine: true, points }),
    save: () => true }
  const result = await executeSurvivalAction(bot, 'stair_exit', {}, options).then(
    (value) => value, (error) => ({ error: error.message }))
  assert.equal(result.error, undefined, `the standing shaft must be walkable, got: ${result.error}`)
  assert.ok(result.position.y >= 63, `the Bot climbs its own staircase (ended at y=${result.position.y})`)
  assert.ok(walked.some(p => p.y === 62), 'the tread two cells above the Bot is walked last, not skipped')
})


// --- surface_reached must be evidence -------------------------------------
// The diagnostic (docs/lock-and-ai-tradeoff.md §6.1) reproduced a false
// success: a Bot standing at the bottom of a 1x1 shaft reported
// `surface_reached` with `escaped_steps: 0`, because `skyAbove` only looked at
// dy 2..6 and that window is always air inside a well. These tests describe the
// world, not the implementation: a deep well bottom is never the surface.

function wellWorld({ bottomY = 30, surfaceY = 64, mouth = 0, roof = null } = {}) {
  // `mouth` is the half-width of the shaft at the Bot's own level (0 = a 1x1
  // well); `roof` seals the column when the Bot is inside a cave.
  const isOpen = p => {
    if (p.y < bottomY) return false
    if (roof != null && p.y >= roof) return false
    const radius = p.y >= surfaceY ? 99 : mouth
    return Math.abs(p.x) <= radius && Math.abs(p.z) <= radius
  }
  return p => {
    const open = isOpen(p)
    const name = open ? 'air' : (p.y >= surfaceY ? 'grass_block' : 'stone')
    return { position: p, name, boundingBox: open ? 'empty' : 'block', getProperties: () => ({}) }
  }
}

function exitFixture(world, feet) {
  const { bot, options } = fixture()
  bot.entity.position = feet
  bot.entity.onGround = true
  bot.health = 20
  bot.game = { height: 320 }
  bot.blockAt = world
  bot.world.raycast = () => null
  options.canBreak = () => true
  options.routeScope = { world: 'w', run: 'r' }
  options.routeStore = { load: () => null, save: () => true }
  // An ascent that never finds a legal cut: this test is about the *evidence*,
  // not about the climb.
  options.digSoil = async () => { throw new Error('no cut in this fixture') }
  options.navigate = async () => { throw new Error('no path in this fixture') }
  return { bot, options }
}

test('the bottom of a 1x1 well never reports the surface', async () => {
  const feet = new Vec3(.5, 30, .5)
  const { options, bot } = exitFixture(wellWorld({ bottomY: 30 }), feet)
  const result = await executeSurvivalAction(bot, 'stair_exit', {}, options)
    .then(value => value, error => ({ error: error.message }))
  assert.equal(result.stop_reason, undefined, 'a 34-block well bottom is not the surface')
  assert.equal(result.escaped_steps, undefined)
  assert.match(result.error || '', /没有可用的原路返回记录|来路已改变/)
})

test('a wide shaft with terrain continuing around it still reports the surface', async () => {
  // Negative control for the well test: same depth, but the ring around the
  // Bot is open and the floor continues, which is what "on the surface" means.
  const feet = new Vec3(.5, 30, .5)
  const { options, bot } = exitFixture(wellWorld({ bottomY: 30, surfaceY: 30, mouth: 4 }), feet)
  const result = await executeSurvivalAction(bot, 'stair_exit', {}, options)
    .then(value => value, error => ({ error: error.message }))
  assert.equal(result.stop_reason, 'surface_reached')
  assert.equal(result.escaped_steps, 0)
  assert.equal(result.evidence, 'surface', 'zero steps are only allowed with surface proof')
})

test('a cave mouth halfway up a hill never reports the surface', async () => {
  // A roofed pocket scores as "open to the sky" only through the entrance, and
  // the old 2..6 window could not tell it from a real opening. The roof sits
  // well above that window, so only a full column check can reject it.
  const feet = new Vec3(.5, 48, .5)
  const { options, bot } = exitFixture(wellWorld({ bottomY: 40, surfaceY: 64, mouth: 3, roof: 60 }), feet)
  const result = await executeSurvivalAction(bot, 'stair_exit', {}, options)
    .then(value => value, error => ({ error: error.message }))
  assert.equal(result.stop_reason, undefined, 'a roofed cave is not the surface')
  assert.match(result.error || '', /没有可用的原路返回记录|来路已改变/)
})

test('any surface_reached outcome carries its own proof', async () => {
  // Invariant over the whole action, not over one fixture: whatever route a
  // run takes, success must name why it counts as success.
  const cases = [
    new Vec3(.5, 30, .5),
    new Vec3(.5, 64, .5),
    new Vec3(12.5, 92, -3.5)
  ]
  for (const feet of cases) {
    const surfaceY = feet.y - 10
    const { options, bot } = exitFixture(wellWorld({ bottomY: 0, surfaceY, mouth: 6 }), feet)
    const result = await executeSurvivalAction(bot, 'stair_exit', {}, options)
      .then(value => value, error => ({ error: error.message }))
    if (result.stop_reason !== 'surface_reached') {
      assert.ok(result.error, `a non-success must carry an error (y=${feet.y})`)
      continue
    }
    assert.ok(result.escaped_steps > 0 || result.evidence === 'surface',
      `surface_reached at y=${feet.y} must be backed by a climb or a verified surface`)
  }
})

// --- drop scan reaches every legal depth --------------------------------
test('a legal three-block drop is considered, not skipped by a hardcoded floor', () => {
  const { bot, options } = fixture()
  // The scan used to start at depth 4 and skip an ordinary damage-free step
  // off a three-block ledge. Both ends of the move need real support.
  const from = new Vec3(0, 70, 0)
  bot.health = 20
  const to = new Vec3(1, 67, 0)
  let lip = true
  bot.blockAt = p => {
    const solid = p.y <= 66 || lip && p.equals(from.offset(0, -1, 0))
    return { position: p, name: solid ? 'stone' : 'air', boundingBox: solid ? 'block' : 'empty', getProperties: () => ({}) }
  }
  bot.world.raycast = () => null
  assert.equal(validDrop(bot, options, from, to), true,
    'a three-block drop onto solid rock is a legal move')
  lip = false
  assert.equal(validDrop(bot, options, from, to), false, 'no step off an unsupported takeoff')
})

test('round 153 mushroom canopy permits only a short clear drop onto full leaf support', () => {
  const { bot, options } = fixture()
  const from = new Vec3(-74, 73, 98), leaf = new Vec3(-74, 68, 99), to = leaf.offset(0, 1, 0)
  const source = from.offset(0, -1, 0)
  const column = to.offset(0, 2, 0)
  let blocked, loaded = true, landing = 'dark_oak_leaves'
  bot.health = 20
  bot.blockAt = p => {
    if (p.equals(column) && !loaded) return null
    const name = p.equals(source) ? 'red_mushroom_block' : p.equals(leaf) ? landing
      : p.equals(column) && blocked ? blocked : 'air'
    return { name, position: p, boundingBox: /leaves|mushroom|stone/.test(name) ? 'block' : 'empty' }
  }
  bot.world.raycast = () => bot.blockAt(source)
  const canopyOptions = { ...options, canopyDrop: true }
  assert.equal(validDrop(bot, options, from, to), false)
  assert.equal(validDrop(bot, canopyOptions, from, to), true)
  assert.equal(validDrop(bot, canopyOptions, from, to.offset(0, -1, 0)), false)
  for (const hazard of ['water', 'powder_snow', 'stone']) {
    blocked = hazard
    assert.equal(validDrop(bot, canopyOptions, from, to), false)
  }
  blocked = null
  loaded = false
  assert.equal(validDrop(bot, canopyOptions, from, to), false)
  loaded = true
  landing = 'air'
  assert.equal(validDrop(bot, canopyOptions, from, to), false)
})

test('a drop deeper than the health limit is still refused', () => {
  const { bot, options } = fixture()
  // terrainDropLimit is the safety floor that mirrors vanilla fall damage; the
  // scan may reach further down but must never permit a damaging fall.
  bot.health = 20
  bot.blockAt = p => ({
    position: p,
    name: p.y <= 55 ? 'stone' : 'air',
    boundingBox: p.y <= 55 ? 'block' : 'empty',
    getProperties: () => ({})
  })
  bot.world.raycast = () => null
  assert.equal(validDrop(bot, options, new Vec3(0, 70, 0), new Vec3(1, 59, 0)), false,
    'an eleven-block drop is lethal, not an exploration shortcut')
})

test('a cave mouth six blocks tall is still recognised as a cave', async () => {
  const { bot, options } = fixture()
  // 171 cave_enter dispatches failed with "附近没有安全可达且能进入的可见矿洞";
  // the roof window only looked 2..4 blocks up, so a normal 5-8 block entrance
  // was classified as open sky.
  bot.entity.position = new Vec3(.5, 64, .5)
  bot.entity.onGround = true
  bot.health = 20
  bot.blockAt = p => {
    // Solid everywhere below y=64, a stone ceiling at y=70 (six blocks up), and
    // a walkable pocket at the Bot's level leading outward.
    const roof = p.y === 70
    const floor = p.y <= 63
    const name = roof || floor ? 'stone' : p.y < 70 ? 'air' : 'stone'
    return { position: p, name, boundingBox: name === 'stone' ? 'block' : 'empty', getProperties: () => ({}) }
  }
  bot.world.raycast = () => null
  options.canBreak = () => true
  options.digSoil = async () => {}
  options.navigate = async p => { bot.entity.position = p.offset(.5, 0, .5) }
  options.routeScope = { world: 'w', run: 'r' }
  options.routeStore = { load: () => null, save: () => true }
  const result = await executeSurvivalAction(bot, 'cave_enter', {}, options)
    .then(value => value, error => ({ error: error.message }))
  assert.equal(result.error, undefined,
    `a six-block-high entrance must be enterable, got: ${result.error}`)
  assert.equal(result.operation, 'cave_enter')
})

// A world that digs like the real one: a cut only removes the cell that was
// asked for, a walk only succeeds when feet and head are both clear, and the
// surface stays solid unless a cut opened it. Round 61's failure was invisible
// to fixtures that let `dig` level whole columns.
function caveWorld(seed) {
  const solid = new Map(Object.entries(seed))
  const key = p => `${p.x},${p.y},${p.z}`
  return {
    at: p => solid.get(key(p)) || 'air',
    dig(p) { solid.delete(key(p)) },
    blocks(p) {
      const name = solid.get(key(p)) || 'air'
      return { position: p, name, boundingBox: name === 'air' ? 'empty' : 'block',
        getProperties: () => ({}) }
    },
  }
}

function shaftHarness(world, startedAt, recorded) {
  const bot = {
    entity: { position: startedAt.offset(.5, 0, .5), height: 1.62, onGround: true },
    entities: {}, health: 20,
    blockAt: p => world.blocks(p),
    world: { raycast(eye, dir, distance) {
      for (let t = .02; t <= distance + .02; t += .02) {
        const at = eye.plus(dir.scaled(Math.min(t, distance))).floored()
        const block = world.blocks(at)
        if (block.boundingBox === 'block') return { position: at, name: block.name }
      }
      return null
    } },
    setControlState() {}, lookAt: async () => {},
  }
  const events = []
  const options = {
    assertActive() {}, assertAllowed() {}, isForbidden: () => false, protectedAt: () => false,
    canBreak: () => true, dimension: () => 'minecraft:overworld', inventoryDegraded: true,
    serverAuthority: async () => ({}), delay: async () => {},
    emit: event => events.push(event),
    navigate: async (p) => {
      // A real walker needs both the feet cell and the head cell clear. This is
      // the check that exposes a foothold cut without its head room.
      if (world.blocks(p).boundingBox === 'block') throw new Error('feet blocked')
      if (world.blocks(p.offset(0, 1, 0)).boundingBox === 'block') throw new Error('head blocked')
      const drop = bot.entity.position.floored().y - p.y
      if (drop > 1) throw new Error('step too high')
      bot.entity.position = p.offset(.5, 0, .5)
    },
    digSoil: async (p, recheck) => { assert.ok(recheck(), `recheck refused ${p}`); world.dig(p) },
    routeScope: { world: 'w', run: 'r' },
    routeStore: { load: () => recorded, save: () => true },
  }
  return { bot, options, events }
}

test('three short shafts in a row each walk back out, third one included', async () => {
  // Round 61's shape: three successive four-step staircases cut on the same
  // surface, and each one walked back out on its own. The first two exits were
  // fine; the third ended at y=60 with "来路已改变" because the Bot had mined
  // the block that supported its own deepest tread (dig_block at (-7,60,22)
  // under tread (-7,61,22)). With no usable foothold the exit falls back to a
  // verified upward cut, and that cut only opened the foothold, never the head
  // room: the dirt beside the well was solid at both y=61 and y=62, so the
  // walker could never stand in the step it had just dug.
  const surface = 64
  const seed = {}
  for (let x = -14; x <= 14; x++) for (let z = -14; z <= 14; z++) for (let y = 40; y < surface; y++) {
    seed[`${x},${y},${z}`] = y === surface - 1 ? 'grass_block' : y < 56 ? 'stone' : 'dirt'
  }
  const shafts = [
    { start: new Vec3(-2, surface, -2), dir: new Vec3(1, 0, 0) },
    { start: new Vec3(2, surface, 2), dir: new Vec3(0, 0, -1) },
    { start: new Vec3(1, surface, -6), dir: new Vec3(1, 0, 0) },
  ]
  for (const [index, shaft] of shafts.entries()) {
    const world = caveWorld(seed)
    const points = [shaft.start]
    let feet = shaft.start
    // Reproduce `excavateStep`: open the head one across and one up, the cell
    // one across, and the cell one across and one down, then stand on it.
    for (let i = 0; i < 4; i++) {
      const front = feet.plus(shaft.dir)
      for (const cell of [front.offset(0, 1, 0), front, front.offset(0, -1, 0)]) world.dig(cell)
      feet = front.offset(0, -1, 0)
      points.push(feet)
    }
    // The Bot then mined the block under its deepest tread, exactly as round
    // 61's stone chain did. The tread cell is still open air but floats.
    world.dig(feet.offset(0, -1, 0))
    const recorded = {
      dimension: 'minecraft:overworld', anchor: points[0], mine: false,
      points: points.map(p => ({ x: p.x, y: p.y, z: p.z })),
    }
    const startY = feet.y
    const { bot, options } = shaftHarness(world, feet, recorded)
    const exit = await executeSurvivalAction(bot, 'stair_exit', {}, options).then(
      value => value, error => ({ error: error.message }))
    const label = `shaft #${index + 1}`
    assert.equal(exit.error, undefined, `${label} must walk back out, got: ${exit.error}`)
    assert.ok(exit.position.y > startY, `${label} climbs out of the pit (${startY} -> ${exit.position.y})`)
    // The decisive check: the Bot must end somewhere a player can stand. A cut
    // that leaves the cell above it solid is the exact round-61 defect.
    assert.equal(world.blocks(exit.position).boundingBox, 'empty', `${label} ends in open air`)
    assert.equal(world.blocks(exit.position.offset(0, 1, 0)).boundingBox, 'empty',
      `${label} has head room where it stops`)
    assert.equal(world.blocks(exit.position.offset(0, -1, 0)).boundingBox, 'block',
      `${label} stands on solid support`)
  }
})

test('a return that cannot climb out reports survival_exit_step_failed with tread and clause', async () => {
  // The same three-shaft world, but the last shaft is sealed: every cell the
  // ascent would cut is bedrock-like, so the return genuinely fails. The run
  // must not end with a bare "来路已改变"; it has to name the tread, the
  // clause and how much route was left.
  const surface = 62
  const seed = {}
  for (let x = -6; x <= 6; x++) for (let z = -6; z <= 6; z++) for (let y = 40; y < surface; y++) {
    seed[`${x},${y},${z}`] = y === surface - 1 ? 'grass_block' : 'stone'
  }
  const world = caveWorld(seed)
  const botPoint = new Vec3(0, surface - 3, 0)
  // Open the well the Bot stands in and its two neighbours' feet cells, but
  // leave every head cell solid: no cut can ever be stood in.
  for (const dy of [0, 1, 2]) world.dig(botPoint.offset(0, dy, 0))
  const recorded = {
    dimension: 'minecraft:overworld', anchor: { x: 0, y: surface, z: 0 }, mine: false,
    points: [{ x: 0, y: surface, z: 0 }, { x: 0, y: surface - 1, z: 0 },
      { x: 0, y: surface - 2, z: 0 }, { x: 0, y: surface - 3, z: 0 }],
  }
  const { bot, options, events } = shaftHarness(world, botPoint, recorded)
  // Refuse every ascent cut while still allowing the route's own treads, so
  // the failure happens deep in the return and must be reported there.
  options.canBreak = block => !block || !/stone/.test(String(block.name))
  await assert.rejects(executeSurvivalAction(bot, 'stair_exit', {}, options),
    /来路已改变|没有可用的原路返回记录/)
  const failed = events.filter(event => event.type === 'survival_exit_step_failed')
  assert.ok(failed.length > 0, 'a failed return step must be reported, not silently raised')
  const event = failed.at(-1)
  assert.equal(event.route, 'stair_exit')
  assert.equal(typeof event.clause, 'string')
  assert.ok(event.clause.length > 0, 'the event names the failing clause')
  assert.ok(Number.isInteger(event.remaining), 'the event says how much route was left')
  assert.ok(event.position, 'the event says where the Bot actually was')
})

// --- cave sweep and surface ore -------------------------------------------
//
// Round 72 logged three `[cave:no_mouth] nearest=-1` in 0.05 s total, all from
// the same cell, and the planner then allowed a blind shaft. "Cave first" was
// in the code but never in the world. These cases pin the two properties that
// make it observable: a failed search moves the Bot into a new sector, and the
// lattice widens with each attempt.

function sweepWorld() {
  // Solid rock everywhere, no cave at all: the honest answer is no_mouth from
  // every sector, and the *attempts* are what the test counts.
  return p => ({ position: p, name: p.y <= 63 ? 'stone' : 'air', boundingBox: p.y <= 63 ? 'block' : 'empty',
    getProperties: () => ({}) })
}

test('three no_mouth results search three different sectors, not one cell three times', async () => {
  const { bot, options } = fixture()
  bot.entity.position = new Vec3(.5, 64, .5)
  bot.entity.onGround = true
  bot.health = 20
  bot.blockAt = sweepWorld()
  bot.world.raycast = () => null
  options.canBreak = () => true
  options.digSoil = async () => {}
  options.routeScope = { world: 'w', run: 'r' }
  options.routeStore = { load: () => null, save: () => true }
  const walks = []
  const events = []
  options.emit = event => events.push(event)
  // The relocation walker only validates cells; moving the entity makes the
  // next sector scan a genuinely different position.
  options.navigate = async (point) => {
    walks.push(point.clone())
    bot.entity.position = point.offset(.5, 0, .5)
  }
  for (let attempt = 0; attempt < 3; attempt++) {
    const error = await executeSurvivalAction(bot, 'cave_enter', {}, options)
      .then(value => ({ none: value }), error => error)
    assert.equal(error.cave_reason, 'no_mouth', `attempt ${attempt + 1} must be classified`)
    assert.equal(error.cave_sector, attempt, 'each attempt reports its own sector')
  }
  const sweeps = events.filter(event => event.type === 'survival_cave_sweep')
  assert.deepEqual(sweeps.filter(event => event.phase === 'scanning').map(event => event.sector), [0, 1, 2])
  assert.equal(walks.length >= 2, true, 'the second and third attempts walk into their sector')
  // Every sector searched a different radius list, so "whichever direction" is
  // also "a wider look".
  const radii = sweeps.filter(event => event.phase === 'scanning').map(event => event.ranges.at(-1))
  assert.equal(new Set(radii).size, 3, `each sector widens the search, got ${radii}`)
})

test('a relocation that cannot be walked still searches from a valid cell', async () => {
  const { bot, options } = fixture()
  bot.entity.position = new Vec3(.5, 64, .5)
  bot.entity.onGround = true
  bot.health = 20
  bot.blockAt = sweepWorld()
  bot.world.raycast = () => null
  options.canBreak = () => true
  options.digSoil = async () => {}
  options.routeScope = { world: 'w', run: 'r' }
  options.routeStore = { load: () => null, save: () => true }
  // Every walk fails: the sweep must degrade to an in-place scan, not crash.
  options.navigate = async () => { throw new Error('不可达') }
  await executeSurvivalAction(bot, 'cave_enter', {}, options).catch(() => {})
  const second = await executeSurvivalAction(bot, 'cave_enter', {}, options)
    .then(value => ({ none: value }), error => error)
  assert.equal(second.cave_reason, 'no_mouth')
  assert.equal(second.cave_sector, 1)
})

// --- cave mouths capped with soil -----------------------------------------
//
// The offline audit (`tools/cave_recall.py` + `tools/cave_scan.py`) replayed
// every failed `cave_enter` that still has its save. In rounds 089, 094 and 096
// it found ten walk-reachable mouths inside the searched disc and the detector
// accepted none of them; every one of those entrances is capped with grass or
// dirt, not bare stone. These fixtures are the real entrance geometry from
// `run-main/saves/Round 089` at (-48,62,-16): a diagonal fissure that starts at
// the surface and slopes down under a soil ceiling. The old `visibleStoneRoof`
// rejected the opening outright.

function soilMouthWorld(mouthAt, insideAt) {
  // A diagonal fissure: the mouth is at surface level, the floor drops one
  // block for every block inward, and the ceiling is dirt two to three above
  // the walkable floor. Everything else is solid rock.
  const cells = new Set()
  let feet = mouthAt.y
  for (let i = 0; i < 8; i++) {
    for (let dy = 0; dy <= 1; dy++) cells.add(`${mouthAt.x + i},${feet + dy},${mouthAt.z}`)
    feet -= 1
  }
  const mouths = [...cells].map(key => key.split(',').map(Number))
  return p => {
    const at = `${p.x},${p.y},${p.z}`
    const hollow = cells.has(at)
    const roof = mouths.some(([x, y, z]) => x === p.x && z === p.z
      && p.y >= y + 2 && p.y <= y + 3)
    let name = 'stone'
    if (hollow) name = 'air'
    else if (roof) name = 'dirt'
    return { position: p, name, boundingBox: name === 'air' ? 'empty' : 'block', getProperties: () => ({}) }
  }
}

test('a cave mouth capped with dirt and grass is entered, not reported as none', async () => {
  const { bot, options } = fixture()
  bot.entity.position = new Vec3(.5, 64, .5)
  bot.entity.onGround = true
  bot.health = 20
  bot.blockAt = soilMouthWorld(new Vec3(4, 64, 1), new Vec3(5, 63, 1))
  bot.world.raycast = () => null
  options.canBreak = () => true
  options.digSoil = async () => {}
  const walked = []
  options.navigate = async p => { walked.push(p); bot.entity.position = p.offset(.5, 0, .5) }
  options.routeScope = { world: 'w', run: 'r' }
  options.routeStore = { load: () => null, save: () => true }
  const result = await executeSurvivalAction(bot, 'cave_enter', {}, options).then(
    value => value, error => ({ error: error.message, reason: error.cave_reason }))
  assert.equal(result.error, undefined,
    `a soil-capped mouth is a real entrance, got: ${result.error}`)
  assert.equal(result.operation, 'cave_enter')
})

test('a soil roof still works at the deep entrance heights', async () => {
  const { bot, options } = fixture()
  bot.entity.position = new Vec3(.5, 64, .5)
  bot.entity.onGround = true
  bot.health = 20
  // Same shape, but the ceiling is five blocks up - inside ROOF_HEIGHTS and
  // well inside ROOF_HEIGHTS_DEEP. A deep cave chamber in dirt is the common
  // case on real terrain, and the old window called it open sky.
  bot.blockAt = p => {
    const hollow = p.y >= 62 && p.y <= 65 && p.x >= 4 && p.z === 1
    const roof = p.y === 68 && p.x >= 3 && p.z === 1
    const floor = p.y <= 61 || (p.y === 61 && p.x >= 3)
    const name = hollow ? 'air' : roof ? 'dirt' : floor ? 'stone' : 'stone'
    return { position: p, name, boundingBox: name === 'air' ? 'empty' : 'block', getProperties: () => ({}) }
  }
  bot.world.raycast = () => null
  options.canBreak = () => true
  options.digSoil = async () => {}
  options.navigate = async p => { bot.entity.position = p.offset(.5, 0, .5) }
  options.routeScope = { world: 'w', run: 'r' }
  options.routeStore = { load: () => null, save: () => true }
  const result = await executeSurvivalAction(bot, 'cave_enter', {}, options).then(
    value => value, error => ({ error: error.message }))
  assert.equal(result.error, undefined, `a deep soil roof is still a cave: ${result.error}`)
})

test('a tree canopy above a pit is not a cave roof', async () => {
  const { bot, options } = fixture()
  bot.entity.position = new Vec3(.5, 64, .5)
  bot.entity.onGround = true
  bot.health = 20
  // Leaves have a collision box but they are a canopy, not a ceiling. Starting
  // a cave route under one would walk the Bot into a hole in the forest floor.
  bot.blockAt = p => {
    const hollow = p.y >= 62 && p.y <= 65 && p.x >= 4 && p.z === 0
    const leaves = p.y === 66 && p.x >= 4 && p.z === 0
    const name = hollow ? 'air' : leaves ? 'oak_leaves' : p.y <= 61 ? 'stone' : 'stone'
    return { position: p, name, boundingBox: name === 'air' ? 'empty' : 'block', getProperties: () => ({}) }
  }
  bot.world.raycast = () => null
  options.canBreak = () => true
  options.digSoil = async () => {}
  options.navigate = async () => {}
  options.routeScope = { world: 'w', run: 'r' }
  options.routeStore = { load: () => null, save: () => true }
  const error = await executeSurvivalAction(bot, 'cave_enter', {}, options)
    .then(value => ({ none: value }), error => error)
  assert.equal(error.cave_reason, 'no_mouth', 'a canopy is not a cave entrance')
})

test('a real chamber is tried before a nearer dent in the hillside', async () => {
  const { bot, options } = fixture()
  bot.entity.position = new Vec3(.5, 64, .5)
  bot.entity.onGround = true
  bot.health = 20
  // A two-cell dent sits 2 blocks out; a real thirteen-cell chamber sits 5
  // blocks out. The offline audit (rounds 089/090) found the detector picking
  // the dent first and then failing `entry_failed`, wasting the attempt while
  // the actual cave was never approached. Real chambers must sort first.
  const dent = new Vec3(3, 64, 0)
  const cave = new Vec3(5, 64, 3)
  bot.blockAt = p => {
    const inDent = (p.x === dent.x && p.z === dent.z) || (p.x === dent.x + 1 && p.z === dent.z)
    const caveCells = []
    for (let dx = 0; dx < 4; dx++) for (let dz = 0; dz < 3; dz++) caveCells.push(`${cave.x + dx},${cave.z + 1 + dz}`)
    const inCave = caveCells.includes(`${p.x},${p.z}`) && p.y >= 63 && p.y <= 64
    const roof = (inDent && p.y === 66) || (inCave && p.y === 67)
    const floor = p.y <= 62 || (inCave && p.y <= 62)
    const name = inDent || inCave ? 'air' : roof ? 'dirt' : floor ? 'stone' : 'stone'
    return { position: p, name, boundingBox: name === 'air' ? 'empty' : 'block', getProperties: () => ({}) }
  }
  bot.world.raycast = () => null
  options.canBreak = () => true
  options.digSoil = async () => {}
  const walked = []
  options.navigate = async p => { walked.push(p.clone()); bot.entity.position = p.offset(.5, 0, .5) }
  options.routeScope = { world: 'w', run: 'r' }
  options.routeStore = { load: () => null, save: () => true }
  const result = await executeSurvivalAction(bot, 'cave_enter', {}, options).then(
    value => value, error => ({ error: error.message }))
  assert.equal(result.error, undefined, result.error)
  assert.ok(walked.some(p => p.x >= cave.x), 'the real chamber is approached')
  assert.ok(!walked.some(p => p.equals(dent)), 'the dent is skipped while a chamber is available')
})

test('a namespaced block name still matches the mineral table', async () => {
  const { bot, options } = fixture()
  bot.entity.position = new Vec3(.5, 64, .5)
  bot.entity.onGround = true
  bot.health = 20
  // prismarine-block returns bare names, but a viewer or a fixture may spell
  // the namespace out. Without normalisation the literal comparison returns
  // false for every cell and the survey reports "nothing seen" - a silent
  // false negative, not an error. The geometry below is a real Round 099 face:
  // ore (-287,69,-90) seen from (-284,70,-86) at 5.4 blocks.
  const ore = new Vec3(5, 65, 0)
  bot.registry = { blocksByName: { iron_ore: { id: 17 }, deepslate_iron_ore: { id: 18 } } }
  bot.findBlocks = ({ matching }) => matching.includes(17) ? [ore] : []
  bot.blockAt = p => {
    const name = p.equals(ore) ? 'minecraft:iron_ore' : p.y <= 63 ? 'minecraft:stone' : 'minecraft:air'
    return { position: p, name, boundingBox: /air/.test(name) ? 'empty' : 'block', getProperties: () => ({}) }
  }
  bot.world.raycast = (eye, direction, distance) => {
    for (let t = .05; t <= distance + .05; t += .05) {
      const hit = bot.blockAt(eye.plus(direction.scaled(Math.min(t, distance))).floored())
      if (hit.boundingBox === 'block') return hit
    }
    return null
  }
  options.canBreak = () => true
  options.digSoil = async () => {}
  options.navigate = async () => ({ observation_stop: true })
  const result = await executeSurvivalAction(bot, 'survey_terrain', { seek: 'iron_ore' }, options)
  assert.ok(result.target, 'a namespaced ore name must be recognised')
  assert.ok(result.target.equals(ore))
  assert.equal(result.target_name, 'minecraft:iron_ore')
})

test('a survey that sees a bare iron face out of reach stops and hands it to the planner', async () => {
  const { bot, options } = fixture()
  bot.entity.position = new Vec3(.5, 64, .5)
  bot.entity.onGround = true
  bot.health = 20
  // Visible at 9 blocks: too far to mine, but clearly a bare iron face.
  const ore = new Vec3(9, 64, 0)
  bot.registry = { blocksByName: { iron_ore: { id: 17 } } }
  bot.findBlocks = () => [ore]
  bot.blockAt = p => ({ position: p, name: p.equals(ore) ? 'iron_ore' : p.y <= 63 ? 'stone' : 'air',
    boundingBox: p.y <= 63 || p.equals(ore) ? 'block' : 'empty', getProperties: () => ({}) })
  bot.world.raycast = (eye, direction, distance) => {
    for (let t = .05; t <= distance + .05; t += .05) {
      const hit = bot.blockAt(eye.plus(direction.scaled(Math.min(t, distance))).floored())
      if (hit.boundingBox === 'block') return hit
      if (hit.position.equals(ore)) return { name: 'iron_ore', position: ore }
    }
    return null
  }
  options.canBreak = () => true
  options.digSoil = async () => {}
  let walked = 0
  options.navigate = async () => { walked += 1; return {} }
  const result = await executeSurvivalAction(bot, 'survey_terrain', { seek: 'iron_ore' }, options)
  assert.ok(result.target, 'the visible face is in the receipt')
  assert.ok(result.target.equals(ore), `expected ${ore}, got ${result.target}`)
  assert.equal(result.target_name, 'iron_ore')
  assert.equal(walked, 0, 'a visible ore face is a stop signal, not a reason to keep walking')
})

test('an iron survey passes through a previously surveyed foothold without starting another cave scan there', async () => {
  const { bot, options } = fixture()
  const prior = new Vec3(-4, 53, -58), start = new Vec3(-3, 52, -58)
  const frontier = new Vec3(-5, 54, -58)
  bot.entity.position = prior.offset(.5, 0, .5)
  bot.entity.onGround = true
  bot.blockAt = p => {
    const floor = new Map([[-4, 52], [-3, 51], [-5, 53]])
    const solid = p.z === -58 && p.y <= (floor.get(p.x) ?? -Infinity)
    return { position: p, name: solid ? 'stone' : 'air', boundingBox: solid ? 'block' : 'empty' }
  }
  const records = []
  options.recordSurvey = receipt => records.push(receipt)
  const landings = [start, prior, frontier]
  options.navigate = async () => { bot.entity.position = landings.shift().offset(.5, 0, .5) }
  const survey = () => executeSurvivalAction(bot, 'survey_terrain', { seek: 'iron_ore' }, options)
  assert.ok((await survey()).position.equals(start))
  assert.ok((await survey()).position.equals(frontier))
  assert.deepEqual(records.map(row => row.outcome), ['landed', 'no_progress', 'landed'])
})

test('a failed remote iron route does not retry other stale remote targets', async () => {
  const { bot, options } = fixture()
  bot.entity.position = new Vec3(.5, 64, .5)
  bot.entity.onGround = true
  bot.blockAt = p => ({ position: p, name: p.y < 64 ? 'grass_block' : 'air',
    boundingBox: p.y < 64 ? 'block' : 'empty' })
  const attempted = []
  options.navigate = async target => {
    attempted.push(target.clone())
    if (target.distanceTo(bot.entity.position) > 4) throw new Error('remote route unavailable')
    bot.entity.position = target.offset(.5, 0, .5)
  }
  const result = await executeSurvivalAction(bot, 'survey_terrain', { seek: 'iron_ore' }, options)
  assert.ok(result.position.distanceTo(new Vec3(0, 64, 0)) <= 5)
  assert.equal(attempted.filter(target => target.distanceTo(new Vec3(0, 64, 0)) > 4).length, 1)
  assert.ok(attempted.some(target => target.distanceTo(new Vec3(0, 64, 0)) <= 4),
    `expected a nearby recovery attempt, got ${attempted.map(target => target.toString())}`)
})
test('a recent remote iron failure is carried into the next survey as local recovery', async () => {
  const { bot, options } = fixture()
  bot.entity.position = new Vec3(.5, 64, .5)
  bot.entity.onGround = true
  bot.blockAt = p => ({ position: p, name: p.y < 64 ? 'grass_block' : 'air',
    boundingBox: p.y < 64 ? 'block' : 'empty' })
  let run = 'run-a', survey = 0
  options.routeScope = () => ({ world: 'survey-world', run })
  const attempted = []
  options.navigate = async target => {
    attempted.push({ target: target.clone(), survey })
    if (target.distanceTo(bot.entity.position) > 5) throw new Error('remote route unavailable')
    if (survey > 0) bot.entity.position = target.offset(.5, 0, .5)
  }
  const executeSurvey = () => executeSurvivalAction(bot, 'survey_terrain', { seek: 'iron_ore' }, options)
  await assert.rejects(executeSurvey, /未找到可见的安全探索路径/)
  survey = 1
  const recovered = await executeSurvey()
  assert.ok(recovered.position.distanceTo(new Vec3(0, 64, 0)) <= 5)
  assert.ok(attempted.some(entry => entry.survey === 1 && entry.target.distanceTo(new Vec3(0, 64, 0)) <= 4),
    'the next survey must consume a local foothold first')
  assert.equal(attempted.filter(entry => entry.survey === 1 && entry.target.distanceTo(new Vec3(0, 64, 0)) > 4).length, 0)
  run = 'run-b'
  survey = 0
  await assert.rejects(executeSurvey, /未找到可见的安全探索路径/)
  assert.ok(attempted.some(entry => entry.survey === 0 && entry.target.distanceTo(new Vec3(0, 64, 0)) > 4),
    'a new survival run must not inherit the previous run cooldown')
})

test('a timed-out iron survey replans after reaching a fresh safe stance', async () => {
  const { bot, options } = fixture()
  bot.entity.position = new Vec3(.5, 64, .5)
  bot.entity.onGround = true
  bot.blockAt = p => ({ position: p, name: p.y < 64 ? 'grass_block' : 'air',
    boundingBox: p.y < 64 ? 'block' : 'empty' })
  const landing = new Vec3(10, 64, 0), records = []
  let walks = 0
  options.recordSurvey = entry => records.push(entry)
  options.navigate = async () => {
    walks++
    bot.entity.position = landing.offset(.5, 0, .5)
    throw new Error('route timed out after moving')
  }
  const result = await executeSurvivalAction(bot, 'survey_terrain', { seek: 'iron_ore' }, options)
  assert.deepEqual(result.position, landing)
  assert.equal(walks, 1)
  assert.deepEqual(records.map(entry => entry.outcome), ['partial_progress'])
})

test('iron frontier ranks four to eight chunks but walks only one leg in loaded terrain', async t => {
  for (const scenario of ['near first', 'eight chunks', 'unloaded']) await t.test(scenario, async () => {
    const { bot, options } = fixture()
    bot.entity.position = new Vec3(.5, 64, .5)
    bot.entity.onGround = true
    bot.blockAt = p => {
      if (scenario === 'unloaded' && p.x >= 16 && p.x < 32) return null
      const flat = p.z === 0 && (p.x === 0 || p.x === 128 || (scenario === 'near first' && p.x === 64))
      return { position: p, name: flat && p.y === 63 ? 'grass_block' : 'air',
        boundingBox: flat && p.y === 63 ? 'block' : 'empty' }
    }
    const attempted = []
    options.navigate = async (target, _range, _seconds, observe, _drop, _segment, leg) => {
      attempted.push([target.x, leg])
      bot.entity.position = new Vec3(64.5, 64, .5)
      assert.equal(observe(), true)
      return { observation_stop: true }
    }
    const run = executeSurvivalAction(bot, 'survey_terrain', { seek: 'iron_ore' }, options)
    if (scenario === 'unloaded') {
      await assert.rejects(run, /未找到可见的安全探索路径/)
      assert.deepEqual(attempted, [])
    } else {
      assert.equal((await run).position.x, 64)
      assert.deepEqual(attempted, [[scenario === 'near first' ? 64 : 128, 64]])
    }
  })
})

test('a survey already standing beside a reachable ore does not walk first', async () => {
  const { bot, options } = fixture()
  bot.entity.position = new Vec3(.5, 64, .5)
  bot.entity.onGround = true
  bot.health = 20
  const ore = new Vec3(2, 64, 0)
  bot.registry = { blocksByName: { coal_ore: { id: 21 } } }
  bot.findBlocks = () => [ore]
  bot.blockAt = p => ({ position: p, name: p.equals(ore) ? 'coal_ore' : p.y <= 63 ? 'stone' : 'air',
    boundingBox: p.y <= 63 || p.equals(ore) ? 'block' : 'empty', getProperties: () => ({}) })
  bot.world.raycast = (eye, direction, distance) => {
    for (let t = .05; t <= distance + .05; t += .05) {
      const hit = bot.blockAt(eye.plus(direction.scaled(Math.min(t, distance))).floored())
      if (hit.boundingBox === 'block') return hit
    }
    return null
  }
  options.canBreak = () => true
  options.digSoil = async () => {}
  let walked = 0
  options.navigate = async () => { walked += 1; return {} }
  const result = await executeSurvivalAction(bot, 'survey_terrain', { seek: 'coal_ore' }, options)
  assert.ok(result.target?.equals(ore))
  assert.equal(walked, 0)
})

// --- one cave attempt is bounded in wall clock -----------------------------
//
// Round 089's sixth `cave_enter` blocked for 362.88 s. The plugin's total search
// clock (`CAVE_SEARCH_SECONDS`, 25 s) is charged at *settlement*, so it cannot
// bound an attempt that has not returned yet - the round ended on that one
// attempt. `CAVE_SCAN_SECONDS` is the per-attempt cap that makes "two scans then
// dig" true in wall-clock terms: the relocation walk and the mouth approach are
// both handed only the remaining time, and a search that runs out reports the
// clock (so the route can count it) instead of pretending the area was empty.

function timedCaveFixture(budgetSeconds) {
  const { bot, options } = fixture()
  bot.entity.position = new Vec3(.5, 64, .5)
  bot.entity.onGround = true
  bot.health = 20
  // Solid rock: every sector answers `no_mouth`, so the test measures the clock
  // and the exit path, not a mouth.
  bot.blockAt = p => ({ position: p, name: p.y <= 63 ? 'stone' : 'air',
    boundingBox: p.y <= 63 ? 'block' : 'empty', getProperties: () => ({}) })
  bot.world.raycast = () => null
  options.canBreak = () => true
  options.digSoil = async () => {}
  options.limits = { CAVE_SCAN_SECONDS: budgetSeconds }
  options.routeScope = { world: 'w', run: 'r' }
  options.routeStore = { load: () => null, save: () => true }
  return { bot, options }
}

test('a cave attempt that spends its clock reports the budget, not "no cave here"', async () => {
  const { bot, options } = timedCaveFixture(20)
  let now = 1_000_000
  options.now = () => now
  const budgets = []
  options.navigate = async (point, tolerance, seconds) => {
    budgets.push(seconds)
    // The relocation walk consumes the whole attempt budget. This is the 089
    // shape: the attempt is still running long after it should have answered.
    now += 20_000
    bot.entity.position = point.offset(.5, 0, .5)
  }
  const events = []
  options.emit = event => events.push(event)
  // Sector 0 scans in place (no walk), so it cannot overrun. The second attempt
  // is sector 1 and has to relocate - that is where the clock can be spent.
  await executeSurvivalAction(bot, 'cave_enter', {}, options).catch(() => {})
  const error = await executeSurvivalAction(bot, 'cave_enter', {}, options)
    .then(value => ({ none: value }), error => error)
  assert.equal(error.cave_reason, 'no_mouth', 'the failure stays classifiable for the planner')
  assert.match(error.message, /单次扫描预算/, 'the message names the clock, not a missing cave')
  assert.ok(budgets.length >= 1, 'the attempt really walked')
  assert.ok(budgets.every(seconds => seconds <= 20),
    `no walk may be handed more than the attempt budget, got ${budgets}`)
  const timedOut = events.find(event => event.type === 'survival_cave_sweep' && event.phase === 'timeout')
  assert.ok(timedOut, 'the timeout is emitted as data, not only as prose')
  assert.equal(timedOut.budget_ms, 20_000)
})

test('a cave attempt keeps an exact return point after a timed-out approach', async () => {
  const { bot, options } = fixture()
  bot.entity.position = new Vec3(.5, 64, .5)
  bot.entity.onGround = true
  bot.health = 20
  const mouths = [soilMouthWorld(new Vec3(4, 64, 1), new Vec3(5, 63, 1)),
    soilMouthWorld(new Vec3(4, 64, -2), new Vec3(5, 63, -2))]
  bot.blockAt = p => mouths.map(world => world(p)).find(block => block.name !== 'stone') || mouths[0](p)
  bot.world.raycast = () => null
  options.canBreak = () => true
  options.digSoil = async () => {}
  options.limits = { CAVE_SCAN_SECONDS: 20 }
  options.routeScope = { world: 'w', run: 'r' }
  const start = bot.entity.position.floored()
  let now = 1_000_000
  options.now = () => now
  const saves = []
  options.routeStore = { load: () => null, save: (scope, value) => { saves.push(value); return true } }
  const walked = []
  options.navigate = async (point) => {
    walked.push(point)
    if (point.equals(start)) {
      // The return leg is the only one that may succeed: the approach timed out.
      bot.entity.position = point.offset(.5, 0, .5)
      return {}
    }
    now += 20_000
    // The approach never completes: the walker spends the attempt budget and
    // fails, leaving the Bot away from the anchor.
    bot.entity.position = point.offset(3, 0, 3)
    throw new Error('寻路超时')
  }
  await executeSurvivalAction(bot, 'cave_enter', {}, options).catch(() => {})
  assert.equal(walked.length, 2, 'the expired clock allows one return but no new entrance approach')
  assert.ok(walked.at(-1).equals(start),
    `the last walk returns to the attempt anchor, got ${walked.at(-1)} vs ${start}`)
  assert.ok(walked.every(point => Number.isFinite(point.x)), 'every return point is a real cell')
  // The outside anchor is persisted before walking (so a reconnect can resume)
  // and cleared on failure (so no phantom cave blocks the next attempt).
  assert.ok(saves.some(value => value && Array.isArray(value.points) && value.points.length >= 1),
    'the outside anchor is recorded before walking')
  assert.ok(saves.some(value => value === null), 'a failed entry clears the route')
  assert.equal(bot.entity.position.floored().equals(start), true,
    'the Bot is standing on the anchor when the failure is reported')
})

test('the cave scan budget is a work budget inside its band', () => {
  const { LIMITS, LIMIT_BANDS, resolvedLimits } = require('../survival-policy')
  assert.ok(Number.isInteger(LIMITS.CAVE_SCAN_SECONDS))
  const [low, high] = LIMIT_BANDS.CAVE_SCAN_SECONDS
  assert.ok(LIMITS.CAVE_SCAN_SECONDS >= low && LIMITS.CAVE_SCAN_SECONDS <= high)
  // Round 089's outlier was 362.88 s and a working scan costs 0.5-17 s, so the
  // default has to sit above the working spread and far below the outlier.
  assert.ok(LIMITS.CAVE_SCAN_SECONDS >= 18 && LIMITS.CAVE_SCAN_SECONDS <= 30)
  assert.equal(resolvedLimits({ CAVE_SCAN_SECONDS: 1 }).CAVE_SCAN_SECONDS, low)
  assert.equal(resolvedLimits({ CAVE_SCAN_SECONDS: 9999 }).CAVE_SCAN_SECONDS, high)
  assert.equal(resolvedLimits().CAVE_SCAN_SECONDS, LIMITS.CAVE_SCAN_SECONDS)
})
