'use strict'

// Round 89 abandoned a 40-block shaft at y=-13 - inside the deepslate band where
// the iron is - and reported it as a *site* failure:
//
//   下行到 y=-13；停止原因 no_safe_cut；拒绝原因 off_tread:deepslate,moved_off_tread
//
// `off_tread` is not evidence about the site. It means the Bot's floored cell
// was not the tread the descent thought it was standing on. That is a
// *positioning* fact, and the descent already owns two answers to it: the
// settle window in `confirmedWalk` and `repairDescentTread`'s ladder.
// Collapsing it into `no_safe_cut` routes to `stair_exit`, throws away every
// tread below the surface, and the run has to start the descent again.
//
// Two properties are pinned here:
//
// 1. A Bot that is between physics ticks mid-cut is not refused. The cut's own
//    recheck used to require `onGround`; one unstable tick refused all four
//    headings and reported `off_tread`.
// 2. A Bot that is genuinely a cell off its planned tread re-anchors on the
//    cell it occupies and keeps the shaft. Only a cut refused for a *cut*
//    reason may end the descent.

const test = require('node:test')
const assert = require('node:assert/strict')
const { Vec3 } = require('vec3')
const { executeSurvivalAction } = require('../survival-actions')

// Solid rock everywhere; only cells the fixture opens become air. A descent cuts
// one tread at a time, so the world answers per cell rather than as one plane
// (a plane opens the whole column at once and the follow-up `safeCell` check
// then fails for reasons unrelated to this bug).
function fixture(position = new Vec3(0.5, 62, 0.5)) {
  const opened = new Set(['0,62,0', '0,63,0'])
  const key = p => `${p.x},${p.y},${p.z}`
  const bot = {
    entity: { position, height: 1.62, onGround: true, velocity: new Vec3(0, 0, 0) },
    entities: {},
    health: 20,
    world: { raycast: () => null },
    setControlState: () => {},
    lookAt: async () => {},
    blockAt: p => {
      const open = opened.has(key(p))
      return { position: p, name: open ? 'air' : 'deepslate',
        boundingBox: open ? 'empty' : 'block', getProperties: () => ({}) }
    }
  }
  return {
    bot,
    opened,
    key,
    options: {
      assertActive() {},
      assertAllowed() {},
      isForbidden: () => false,
      protectedAt: () => false,
      awarenessAt: () => null,
      dimension: () => 'minecraft:overworld',
      inventoryDegraded: true,
      serverAuthority: async () => ({}),
      delay: async () => {},
      canBreak: () => true,
      routeScope: { world: 'w', run: 'r' },
      routeStore: { load: () => null, save: () => true }
    }
  }
}

test('an unstable physics tick mid-cut is not refused', async () => {
  const { bot, opened, key, options } = fixture()
  // The real contract: `digSoil` validates through `recheck` *before* it removes
  // the block. The instability is one tick of `onGround === false`, which is
  // what round 89 reported as `off_tread` at y=-13.
  options.digSoil = async (p, recheck) => {
    assert.ok(recheck(), 'the pre-dig recheck must pass on the planned tread')
    // Mid-dig the server reports the Bot between ticks but still falling from
    // its own tread, which is round 89's shape. The recheck must still pass:
    // the block is untouched yet, only the physics sample is unstable.
    bot.entity.onGround = false
    bot.entity.velocity = new Vec3(0, -0.08, 0)
    assert.ok(recheck(), 'a mid-cut physics tick must not refuse the cut')
    bot.entity.onGround = true
    bot.entity.velocity = new Vec3(0, 0, 0)
    opened.add(key(p))
  }
  options.navigate = async p => {
    bot.entity.position = p.offset(.5, 0, .5)
    bot.entity.onGround = true
  }

  const result = await executeSurvivalAction(bot, 'mine_descent', {}, options)
  assert.notEqual(result.stop_reason, 'no_safe_cut',
    `one unstable tick must not end the shaft (got ${result.stop_reason}, ${JSON.stringify(result.cut_refused)})`)
  assert.ok(bot.entity.position.y < 62, 'the descent still goes down')
})

test('a Bot a cell off its tread re-anchors instead of losing the shaft', async () => {
  const { bot, opened, key, options } = fixture()
  // The Bot stops one block over from the tread it was walking to, which is
  // round 89's shape (-16.5,-12,48.51 against a tread at (-17,-13,48)). The
  // shaft is still under it, so the answer is "adopt where I am".
  options.digSoil = async (p, recheck) => {
    assert.ok(recheck())
    opened.add(key(p))
  }
  let steps = 0
  options.navigate = async p => {
    steps += 1
    bot.entity.position = steps % 2 ? p.offset(1.5, 0, .5) : p.offset(.5, 0, .5)
    bot.entity.onGround = true
  }

  const result = await executeSurvivalAction(bot, 'mine_descent', {}, options)
  assert.notEqual(result.stop_reason, 'no_safe_cut',
    `one cell off the tread is a positioning fact, not a dead site (got ${result.stop_reason}, ${JSON.stringify(result.cut_refused)})`)
  assert.equal(result.cut_refused, undefined,
    'a re-anchor is not recorded as a refused cut')
})

test('a cut refused for a real reason still ends the descent', async () => {
  const { bot, options } = fixture()
  // Nothing may be broken at all: this is a genuine site answer and must keep
  // reporting `no_safe_cut` with the clause that refused it.
  options.canBreak = () => false
  options.digSoil = async () => assert.fail('a refused cut never digs')
  options.navigate = async () => {}

  const result = await executeSurvivalAction(bot, 'mine_descent', {}, options)
  assert.equal(result.stop_reason, 'no_safe_cut')
  assert.match((result.cut_refused || []).join(','), /can_break|off_tread/,
    'the refusal still names its clause')
})
