'use strict'

const test = require('node:test')
const assert = require('node:assert/strict')
const { Vec3 } = require('vec3')
const { executeSurvivalAction, navigationCanBreak } = require('../survival-actions')

// Cross-section from the saved field round. The tip lost its dirt floor;
// all four cardinal neighbours of the actual landing are stone at y=98.
const anchor = new Vec3(93, 103, -79), pit = new Vec3(97, 97, -79)
const points = [anchor, new Vec3(94, 102, -79), new Vec3(95, 101, -79), new Vec3(96, 100, -79)]
function field({ veto = false } = {}) {
  const opened = new Set()
  for (const p of points) {
    for (let y = p.y; y < 103; y++) opened.add(new Vec3(p.x, y, p.z).toString())
  }
  for (const [x, y, z] of [[93,103,-79],[94,103,-79],[95,103,-79],[96,99,-79],
    [97,97,-79],[97,98,-79],[97,99,-79],[97,100,-79],[97,101,-79],[98,99,-79],[96,100,-78],[96,101,-78]]) opened.add(new Vec3(x,y,z).toString())
  const air = p => p.y >= 104 || opened.has(p.toString())
  const events = [], cuts = [], landed = [], saved = []
  const bot = { entity: {position: pit.offset(.4658, 0, .5), onGround: true, height: 1.62}, health: 20, entities: {},
    world: { raycast: () => null }, blockAt: p => ({ position: p, name: air(p) ? 'air' : p.y < 100 ? 'stone' : 'dirt',
      boundingBox: air(p) ? 'empty' : 'block', getProperties: () => ({}) }) }
  const move = p => {
    const a = bot.entity.position.floored(), dy = p.y - a.y
    if (Math.abs(p.x-a.x)+Math.abs(p.z-a.z) !== 1 || dy < 0 || dy > 1 || !air(p) || !air(p.offset(0,1,0))
        || air(p.offset(0,-1,0)) || (dy === 1 && !air(a.offset(0,2,0)))) return false
    bot.entity.position = p.offset(.5,0,.5); landed.push(p); return true
  }
  const controls = {}; bot.lookAt = async p => { bot.aim = p.floored() }
  bot.setControlState = (key, pressed) => { controls[key] = pressed; if (controls.jump && controls.forward) move(bot.aim) }
  const options = { assertActive() {}, assertAllowed() {}, isForbidden: () => false, protectedAt: () => veto,
    dimension: () => 'minecraft:overworld', routeScope: {world:'same-save',run:'field'},
    routeStore: { load: () => ({dimension:'minecraft:overworld',anchor,points}), save: (_,v) => {saved.push(v);return true} },
    delay: async () => {}, emit: e => events.push(e), canBreak: () => !veto,
    digSoil: async (p, check) => { assert.ok(check()); assert.ok(!points.some(q => p.equals(q.offset(0,-1,0)))); cuts.push(p); opened.add(p.toString()) },
    navigate: async p => { if (!move(p)) throw new Error('noPath') } }
  return {bot,options,cuts,landed,saved,events}
}

test('quarry return restores the original damaged tip from below and rejoins a real tread one step at a time', async () => {
  const {bot, options, cuts, landed, saved, events} = field()
  const result = await executeSurvivalAction(bot,'stair_exit',{},options)
  assert.ok(result.position.equals(anchor)); assert.ok(landed.some(p => p.equals(points[2])))
  assert.ok(cuts.length > 0 && cuts.length <= 10); assert.ok(events.some(e => e.type === 'survival_quarry_rejoined'))
  assert.equal(saved.at(-1), null)
})

test('protected quarry refuses the repair without spending the recorded way out', async () => {
  const {bot, options, cuts, saved} = field({veto:true})
  await assert.rejects(executeSurvivalAction(bot,'stair_exit',{},options)); assert.ok(bot.entity.position.floored().equals(pit))
  assert.deepEqual(cuts,[]); assert.ok(!saved.includes(null))
})

test('navigation cannot mine a live tread support, even when it is not underneath the miner', async () => {
  const {bot, options} = field()
  const beforeCut = options.digSoil
  let checked = false
  options.digSoil = async (p, check) => {
    assert.equal(navigationCanBreak(bot, bot.blockAt(points[2].offset(0, -1, 0)), () => true), false)
    assert.equal(navigationCanBreak(bot, bot.blockAt(bot.entity.position.floored().offset(0, -1, 0)), () => true), false)
    assert.equal(navigationCanBreak(bot, bot.blockAt(p), () => true), true)
    assert.equal(navigationCanBreak(bot, bot.blockAt(p), () => false), false)
    checked = true
    await beforeCut(p, check)
  }
  await executeSurvivalAction(bot, 'stair_exit', {}, options)
  assert.ok(checked)
})

test('a hole with an unloaded or wet wall or an unconfirmed landing is not a successful repair', async () => {
  for (const reason of ['unloaded', 'water', 'landing']) {
    const {bot, options, cuts, events, saved} = field()
    if (reason === 'landing') options.navigate = async () => {} // Promise resolution alone is not a landing.
    else {
      const original = bot.blockAt
      bot.blockAt = p => p.y === pit.y + 1 && Math.abs(p.x-pit.x) + Math.abs(p.z-pit.z) === 1
        ? reason === 'water' ? {position:p, name:'water', boundingBox:'empty'} : null : original(p)
    }
    await assert.rejects(executeSurvivalAction(bot, 'stair_exit', {}, options))
    if (reason !== 'landing') assert.deepEqual(cuts, [])
    assert.ok(!events.some(e => e.type === 'survival_quarry_rejoined'))
    assert.ok(!saved.includes(null))
  }
})
