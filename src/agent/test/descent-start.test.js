'use strict'

// Round 94's descent stopped at y=78 with `floor:air` on all four headings and
// never cut a single tread:
//
//   下行到 y=78；停止原因 no_safe_cut；拒绝原因 floor:air,floor:air,floor:air,floor:air
//
// The world save for that run answers the "why": the Bot stood on a spruce
// canopy. At (217,78,-184) the blocks are
//
//   y=79 airh  y=78 spruce_leaves  y=77 spruce_leaves  y=76 air
//   y=75 grass_block  (and stone below)
//
// so the cell it reported as ground had leaves under it (leaves are a solid
// bounding box for collision) and was 3 blocks above the real floor. Every
// heading's first tread would have had its floor cut as `air`, which is
// exactly the four refusals in the log. The descent then had no route to
// return on, because it never cut anything.
//
// The rule: a shaft may only start where the Bot's own supporting cell is a
// *diggable ground* block and the three cells above are clear. Leaves, logs,
// snow layers, scaffolding and water are not ground for a shaft. When the
// current cell is not legal, the action does not cut blind - it reports why,
// and the caller walks to a legal start.

const test = require('node:test')
const assert = require('node:assert/strict')
const { Vec3 } = require('vec3')
const { executeSurvivalAction, descentStart } = require('../survival-actions')

const GROUND = new Set(['stone', 'deepslate', 'dirt', 'grass_block', 'cobblestone', 'andesite',
  'diorite', 'granite', 'tuff', 'sandstone', 'calcite'])

// A world described per cell. `overrides` wins over the default solid ground.
// The two cells a standing Bot occupies are air unless an override says
// otherwise, which is what a real standing position looks like.
function world(overrides = {}, top = 61) {
  const cells = new Map(Object.entries(overrides))
  return p => {
    const key = `${p.x},${p.y},${p.z}`
    if (cells.has(key)) {
      const name = cells.get(key)
      const empty = /air|cave_air/.test(name)
      return { position: p, name, boundingBox: empty ? 'empty' : 'block', getProperties: () => ({}) }
    }
    const name = p.y <= top ? 'stone' : 'air'
    return { position: p, name, boundingBox: p.y <= top ? 'block' : 'empty', getProperties: () => ({}) }
  }
}

function fixture(overrides = {}, position = new Vec3(.5, 62, .5)) {
  // Position is the Bot's feet cell; the block below decides whether it stands.
  const blockAt = world(overrides, 61)
  const bot = {
    entity: { position, height: 1.62, onGround: true, velocity: new Vec3(0, 0, 0) },
    entities: {},
    health: 20,
    world: { raycast: () => null },
    setControlState: () => {},
    lookAt: async () => {},
    blockAt
  }
  const events = []
  const options = {
    assertActive() {}, assertAllowed() {},
    isForbidden: () => false, protectedAt: () => false, awarenessAt: () => null,
    dimension: () => 'minecraft:overworld', inventoryDegraded: true,
    serverAuthority: async () => ({}), delay: async () => {}, canBreak: () => true,
    emit: event => events.push(event),
    routeScope: { world: 'w', run: 'r' },
    routeStore: { load: () => null, save: () => true }
  }
  return { bot, options, events, blockAt }
}

test('a Bot standing on a spruce canopy is not a legal shaft start', () => {
  // Round 94's exact column: leaves at 77/78, air at 76, real grass at 75.
  const { bot, options } = fixture({
    '0,63,0': 'spruce_leaves', '0,62,0': 'spruce_leaves', '0,61,0': 'air', '0,60,0': 'grass_block',
    '0,64,0': 'air', '0,65,0': 'air'
  }, new Vec3(.5, 63, .5))
  const verdict = descentStart(bot, options)
  assert.equal(verdict.ok, false, 'leaves under the feet are not shaft ground')
  assert.equal(verdict.reason, 'floor:spruce_leaves',
    `the refusal must name the real floor block, got ${verdict.reason}`)
})

test('a cliff edge with air on both sides is not a legal shaft start', () => {
  const { bot, options } = fixture({
    '0,63,0': 'air', '0,62,0': 'air', '0,61,0': 'stone',
    '1,63,0': 'air', '-1,63,0': 'air', '0,63,1': 'air', '0,63,-1': 'air'
  }, new Vec3(.5, 63, .5))
  const verdict = descentStart(bot, options)
  assert.equal(verdict.ok, false)
  assert.match(verdict.reason, /floor:air/, 'the denominator is the cell under the feet')
})

test('stable ore can support the first landing but protected ground cannot', () => {
  const { bot, options } = fixture({ '0,61,0': 'coal_ore' })
  assert.equal(descentStart(bot, options).ok, true)
  options.protectedAt = p => p.equals(new Vec3(0, 61, 0))
  assert.deepEqual(descentStart(bot, options), { ok: false, reason: 'floor:coal_ore', position: new Vec3(0, 62, 0) })
})

test('shaft start accepts passable short grass but refuses water and a blocked head', () => {
  const grass = fixture({ '0,62,0': 'short_grass' })
  const grassBlock = grass.bot.blockAt
  grass.bot.blockAt = p => {
    const b = grassBlock(p)
    return b.name === 'short_grass' ? { ...b, shapes: [], boundingBox: 'empty' } : b
  }
  assert.equal(descentStart(grass.bot, grass.options).ok, true)
  const wet = fixture({ '0,62,0': 'water' })
  assert.equal(descentStart(wet.bot, wet.options).reason, 'headroom:water')
  const blocked = fixture({ '0,63,0': 'stone' })
  assert.equal(descentStart(blocked.bot, blocked.options).reason, 'headroom:stone')
  grass.options.isForbidden = p => p.y === 63
  assert.equal(descentStart(grass.bot, grass.options).ok, false)
})

test('a canopy hides the shaft ground: the Bot must be told to walk, not to cut', async () => {
  const { bot, options, events } = fixture({
    '0,63,0': 'spruce_leaves', '0,62,0': 'spruce_leaves', '0,61,0': 'air', '0,60,0': 'grass_block',
    '0,64,0': 'air', '0,65,0': 'air'
  }, new Vec3(.5, 63, .5))
  options.digSoil = async () => assert.fail('a canopy is never cut into a shaft')
  options.navigate = async () => {}
  const result = await executeSurvivalAction(bot, 'mine_descent', {}, options)
  assert.equal(result.stop_reason, 'no_safe_start')
  assert.equal(result.start_refused, 'floor:spruce_leaves',
    'no cut happened, so the reason says the START was refused, not the cuts')
  assert.ok(events.some(event => event.type === 'survival_descent_start_refused'),
    'the refusal has to be observable in the run log')
})

test('a legal start under the Bot still opens the shaft', async () => {
  // Feet at y=62 with stone up to 61: ground under the feet, air at 62..64.
  const { bot, options } = fixture({}, new Vec3(.5, 62, .5))
  const removed = new Set()
  const inner = bot.blockAt
  bot.blockAt = p => (removed.has(p.toString())
    ? { position: p, name: 'air', boundingBox: 'empty', getProperties: () => ({}) }
    : inner(p))
  options.digSoil = async (p, recheck) => {
    assert.ok(recheck())
    assert.equal(bot.blockAt(p).boundingBox, 'block', 'only a solid cell is cut')
    removed.add(p.toString())
  }
  options.navigate = async p => { bot.entity.position = p.offset(.5, 0, .5) }
  const result = await executeSurvivalAction(bot, 'mine_descent', {}, options)
  assert.notEqual(result.stop_reason, 'no_safe_start', `refused as ${result.start_refused}`)
  assert.ok(result.position.y < 62, `the shaft descends from legal ground (y=${result.position.y})`)
  assert.ok(removed.size > 0, 'the shaft actually cut treads')
})

test('three blocks of headroom are required: a low ceiling is not a shaft start', () => {
  // A Bot whose head cell is solid cannot open a staircase at all.
  const { bot, options } = fixture({ '0,62,0': 'stone' }, new Vec3(.5, 61, .5))
  const verdict = descentStart(bot, options)
  assert.equal(verdict.ok, false)
  assert.match(verdict.reason, /headroom|ceiling/)
})
