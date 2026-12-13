'use strict'

const test = require('node:test'), assert = require('node:assert/strict')
const { EventEmitter } = require('node:events')
const { Vec3 } = require('vec3')
const data = require('minecraft-data')('1.21.1')
const Block = require('prismarine-block')(data), World = require('prismarine-world')('1.21.1')
const { pathfinder, Movements } = require('mineflayer-pathfinder')
const { Physics, PlayerState } = require('prismarine-physics')
const { fallDamage, maxDryDrop, caveStance, caveEdge, caveReturnPath } = require('../cave-movement')
const { walkCaveLeg } = require('../cave-walk')
const { opticalHit, opticalTarget, physicalTarget } = require('../optical-ray')
const { executeSurvivalAction } = require('../survival-actions')
const { executeHumanAction } = require('../human-actions')

const start = new Vec3(0, 64, 0)
const options = { assertActive() {}, assertAllowed() {}, isForbidden: () => false, protectedAt: () => false,
  minimumHealth: 12, dimension: () => 'minecraft:overworld', delay: async () => {} }
const tip = { vertical_direction: 'up', thickness: 'tip', waterlogged: false }
function fixture() {
  const world = new World().sync, states = new Map(), missing = new Set()
  let terrain = p => p.y < 64 ? 'stone' : 'air'
  world.getColumn = (x, z) => missing.has(`${x},${z}`) ? null : true
  const blockAt = pos => {
    const p = pos.floored()
    if (!world.getColumn(Math.floor(p.x / 16), Math.floor(p.z / 16))) return null
    const state = states.get(p.toString()) ?? data.blocksByName[terrain(p)].defaultState
    const block = Block.fromStateId(state, 0); block.position = p; return block
  }
  world.getBlock = blockAt
  const controls = { forward: false, back: false, left: false, right: false, sprint: false, jump: false, sneak: false }
  const bot = Object.assign(new EventEmitter(), { version: '1.21.1', game: { minY: -64, dimension: 'overworld' },
    registry: data, world, blockAt, health: 20, entities: {}, oxygenLevel: 300, inventory: { items: () => [], slots: [] },
    entity: { position: start.offset(.5, 0, .5), onGround: true, velocity: new Vec3(0,0,0), height: 1.8, eyeHeight: 1.62,
      width: .6, yaw: 0, pitch: 0, effects: {}, attributes: {} },
    controlState: controls, getControlState: k => controls[k], setControlState: (k, v) => { controls[k] = v },
    clearControlStates: () => { for (const k of Object.keys(controls)) controls[k] = false },
    look: async (yaw, pitch) => { Object.assign(bot.entity, { yaw, pitch }) },
    jumpTicks: 0, jumpQueued: false, fireworkRocketDuration: 0, physics: Physics(data, world) })
  const set = (p, name, props) => states.set(p.toString(), props
    ? Block.fromProperties(name, props, 0).stateId : data.blocksByName[name].defaultState)
  const tick = () => { bot.physics.simulatePlayer(new PlayerState(bot, controls), world).apply(bot); bot.emit('physicsTick') }
  return { bot, set, terrain: f => { terrain = f }, missing, tick }
}

test('fall budget is inclusive at one heart, rounded up from actual collision heights', () => {
  assert.deepEqual([0, 3, 3.01, 4, 4.5, 5, 6].map(fallDamage), [0,0,1,1,2,2,3])
  assert.deepEqual([undefined, NaN, 12, 13, 14, 20].map(h => maxDryDrop(h,12)), [3,3,3,4,5,5])
  for (const [depth, health, pass] of [[3,12,true], [4,13,true], [5,13,false], [5,14,true], [6,20,false]]) {
    const f = fixture(), end = start.offset(1,-depth,0); f.bot.health = health
    f.terrain(p => p.y < (p.x === 0 ? start.y : end.y) ? 'stone' : 'air')
    assert.equal(caveEdge(f.bot,start,end,options), pass)
    f.set(end.offset(0,2,0),'lava'); assert.equal(caveEdge(f.bot,start,end,options), false)
  }
  const f = fixture(), to = start.offset(1,-5,0)
  f.terrain(p => p.y < (p.x === 0 ? start.y : to.y) ? 'stone' : 'air')
  f.set(start,'stone_slab',{type:'bottom',waterlogged:false})
  assert.equal(caveEdge(f.bot,start,to,options), false, '5.5 blocks is more than one heart')
})

test('a grounded small tip is passable, but a shaft landing, hanging/stacked/wet tip, veto or low ceiling is not', () => {
  const f = fixture(), p = start.offset(1,0,0)
  f.set(p,'pointed_dripstone',tip)
  assert.equal(caveStance(f.bot,p,options).top,64 + 11/16)
  assert.ok(caveEdge(f.bot,start,p,options))
  assert.ok(caveEdge(f.bot,p,start,options))
  f.set(start,'stone') // a 5/16-block step down from the adjacent full block
  assert.ok(caveEdge(f.bot,start.offset(0,1,0),p,options))
  f.set(start,'air')
  f.set(p.offset(0,2,0),'stone'); assert.equal(caveStance(f.bot,p,options),null)
  f.set(p.offset(0,2,0),'air')
  assert.equal(caveStance(f.bot,p,{ ...options, awarenessAt: () => ({hazard:true}) }),null)
  f.terrain(q => q.y < (q.x === 0 ? 67 : 64) ? 'stone' : 'air')
  assert.equal(caveEdge(f.bot,start.offset(0,3,0),p,options),false)
  for (const props of [{...tip,vertical_direction:'down'},{...tip,thickness:'frustum'},{...tip,waterlogged:true}]) {
    f.set(p,'pointed_dripstone',props); assert.equal(caveStance(f.bot,p,options),null)
  }
  f.set(p,'pointed_dripstone',tip); f.set(p.offset(0,-1,0),'pointed_dripstone',{...tip,thickness:'base'})
  assert.equal(caveStance(f.bot,p,options),null)
})

test('real shape rays distinguish seeing through glass, slab/stair gaps and physical interaction', async () => {
  const f = fixture(), p = new Vec3(1,65,0), ore = p.offset(1,0,0), dir = new Vec3(1,0,0)
  f.set(ore,'iron_ore')
  const hit = (y, z = .5) => opticalHit(f.bot, new Vec3(.5,y,z), dir, 4)?.name
  for (const name of ['glass','glass_pane','red_stained_glass','tinted_glass','water','ice','honey_block','slime_block']) {
    f.set(p,name); assert.equal(hit(65.5),'iron_ore',name)
  }
  f.set(p,'glass'); assert.equal(physicalTarget(f.bot,ore),null)
  let digs = 0; f.bot.dig = async () => { digs++ }
  await assert.rejects(executeHumanAction(f.bot,'dig_block',{x:ore.x,y:ore.y,z:ore.z},
    {...options,survival:true,canBreak:()=>true,recheck:()=>true}), /首个命中/)
  assert.equal(digs,0)
  f.set(p,'stone_slab',{type:'bottom',waterlogged:false}); assert.equal(hit(65.8),'iron_ore'); assert.equal(hit(65.25),'stone_slab')
  f.set(p,'stone_slab',{type:'double',waterlogged:false}); assert.equal(hit(65.8),'stone_slab')
  f.set(p,'oak_stairs',{half:'bottom',facing:'north',shape:'straight',waterlogged:false})
  assert.equal(hit(65.8,.8),'iron_ore'); assert.equal(hit(65.8,.2),'oak_stairs')
  f.set(p,'lava'); assert.equal(hit(65.8),'lava')
  f.set(p,'stone'); assert.equal(hit(65.5),'stone')
  f.set(p,'air'); assert.equal(physicalTarget(f.bot,ore)?.name,'iron_ore')
  const far = new Vec3(32,65,0); f.set(far,'deepslate_iron_ore'); f.set(ore,'air')
  f.missing.add('1,0'); assert.equal(opticalHit(f.bot,new Vec3(.5,65.5,.5),dir,40),null)
  assert.equal(opticalHit(f.bot,new Vec3(32.5,65.5,1.5),new Vec3(0,0,-1),4)?.name,'deepslate_iron_ore')
})

test('a low opening can reveal a corner without making the ore centre clickable', () => {
  const f = fixture(), slab = new Vec3(1,65,0), ore = slab.offset(1,0,0), eye = new Vec3(.5,65.45,.5)
  f.set(slab,'stone_slab',{type:'bottom',waterlogged:false}); f.set(ore,'iron_ore')
  const ray = ore.offset(.5,.5,.5).minus(eye)
  assert.equal(opticalHit(f.bot,eye,ray.unit(),ray.norm())?.name,'stone_slab')
  assert.equal(opticalTarget(f.bot,ore,4.25,eye)?.name,'iron_ore')
  assert.equal(physicalTarget(f.bot,ore,4.25,eye)?.name,'iron_ore', 'the exposed corner is a legal click although the centre is hidden')
  // Starting inside the *empty* half of that same cell and looking up must
  // not hit the slab behind us. Looking down into it must still stop.
  const above = slab.offset(.5,.6,.5)
  assert.equal(opticalHit(f.bot,above,new Vec3(1,.3,0).unit(),3)?.name,'iron_ore')
  assert.equal(opticalHit(f.bot,above,new Vec3(1,-.4,0).unit(),3)?.name,'stone_slab')
  f.set(slab,'stone_slab',{type:'double',waterlogged:false}); assert.equal(opticalTarget(f.bot,ore,4.25,eye),null)
  f.set(slab,'stone'); assert.equal(opticalTarget(f.bot,ore,4.25,eye),null)
})

test('cave inspection hands off iron behind exactly one removable vine without cutting glass', async () => {
  for (const [cover, protectedCover, mineable] of [['vine', false, true], ['vine', true, false], ['glass', false, false]]) {
    const f = fixture(), layer = start.offset(1,1,0), ore = layer.offset(1,0,0), digs = []
    f.set(ore, 'iron_ore')
    f.set(layer, cover, cover === 'vine' ? { east: true } : undefined)
    f.bot.dig = async (block, force, face) => {
      assert.ok(face.mineastrContact.recheck())
      digs.push(block.name)
      f.set(block.position, 'air')
    }
    const policy = { ...options, survival: true, canBreak: () => true,
      protectedAt: p => protectedCover && p.equals(layer) }
    const action = () => executeHumanAction(f.bot, 'dig_block', { x: ore.x, y: ore.y, z: ore.z }, policy)
    if (mineable) await action()
    else await assert.rejects(action(), /站位|够不到/)
    assert.deepEqual(digs, mineable ? ['vine', 'iron_ore'] : [])
  }
})

// Use the installed 1.21.1 block states, A*, movement controls and physics.
// No server or client is started, and no fixture teleports the player.
test('real cave movement gets onto and off a small tip and a bottom slab', async () => {
  for (const [name, props] of [['pointed_dripstone',tip],['stone_slab',{type:'bottom',waterlogged:false}]]) {
    const f = fixture(), middle = start.offset(1,0,0), end = start.offset(2,0,0)
    f.set(middle,name,props); pathfinder(f.bot); const moves = new Movements(f.bot); f.bot.pathfinder.setMovements(moves)
    const prev = moves.getNeighbors, originalLimit = moves.maxDropDown
    let onShape = false, done = false
    const walking = walkCaveLeg(f.bot,start,[middle,end],() => {
      const e = f.bot.entity
      if (e.onGround && e.position.floored().equals(middle) && e.position.y > 64.4) onShape = true
      return false
    },options)
    walking.then(()=>{done=true},()=>{done=true})
    for (let i=0; i<100 && !done; i++) { f.tick(); await new Promise(resolve=>setImmediate(resolve)) }
    await walking
    for (let i=0;i<10&&!f.bot.entity.onGround;i++) f.tick()
    assert.ok(onShape, name); assert.ok(f.bot.entity.position.floored().equals(end), `${name}: ${f.bot.entity.position}`)
    assert.equal(moves.maxDropDown,originalLimit); assert.equal(moves.getNeighbors,prev)
  }
})

test('one cave movement leg takes a verified bend without skipping its grounded waypoint', async () => {
  const f = fixture(), bend = start.offset(2,0,0), first = start.offset(1,0,0), end = bend.offset(0,0,2)
  const cells = [first, bend, bend.offset(0,0,1), end], allowed = new Set([start, ...cells].map(p => p.toString()))
  f.terrain(p => p.y < 64 || p.y >= 67 || !allowed.has(p.offset(0,64-p.y,0).toString()) ? 'stone' : 'air')
  pathfinder(f.bot); f.bot.pathfinder.setMovements(new Movements(f.bot)); f.bot.pathfinder.enablePathShortcut = true
  const landings = []
  let done = false
  const walking = walkCaveLeg(f.bot, start, cells, () => {
    const p = f.bot.entity.position.floored()
    assert.ok(allowed.has(p.toString()), `off the authorized leg: ${p}`)
    if (f.bot.entity.onGround && !p.equals(start) && !p.equals(landings.at(-1) || start)) landings.push(p)
    return false
  }, options)
  walking.then(() => { done = true }, () => { done = true })
  for (let i = 0; i < 120 && !done; i++) { f.tick(); await new Promise(resolve => setImmediate(resolve)) }
  await walking
  assert.deepEqual(landings, cells)
  assert.equal(f.bot.pathfinder.enablePathShortcut, true, 'restored the outer movement policy')
})

test('a low but legal cave stair is walked in both directions with real movement controls', async () => {
  const f = fixture(), high = start.offset(1,1,0)
  f.terrain(p => p.y < (p.x >= 1 ? 65 : 64) || p.y >= 67 ? 'stone' : 'air')
  pathfinder(f.bot); f.bot.pathfinder.setMovements(new Movements(f.bot))
  for (const [from, to] of [[start, high], [high, start]]) {
    assert.ok(caveEdge(f.bot, from, to, options))
    let done = false
    const events = []
    const walking = walkCaveLeg(f.bot, from, [to], () => false, { ...options, emit: e => events.push(e) })
    walking.then(() => { done = true }, () => { done = true })
    for (let i=0; i<120 && !done; i++) { f.tick(); await new Promise(resolve => setImmediate(resolve)) }
    await walking.catch(error => { throw new Error(JSON.stringify(events), { cause: error }) })
    for (let i=0; i<10 && !f.bot.entity.onGround; i++) f.tick()
    assert.ok(f.bot.entity.onGround && f.bot.entity.position.floored().equals(to))
  }
  f.set(start.offset(0,3,0),'lava'); assert.equal(caveEdge(f.bot,start,high,options),false)
  f.set(start.offset(0,3,0),'air'); f.set(start.offset(0,2,0),'stone')
  assert.equal(caveEdge(f.bot,start,high,options),false, 'too low above take-off')
})

test('controlled 3- and 5-block drops reach the verified landing without jumping off the lip', async () => {
  for (const depth of [3, 5]) {
    const f = fixture(), low = start.offset(1,-depth,0)
    f.terrain(p => p.y < (p.x > start.x ? low.y : start.y) ? 'stone' : 'air')
    pathfinder(f.bot); f.bot.pathfinder.setMovements(new Movements(f.bot))
    let airborne = false, peak = start.y, done = false
    const walking = walkCaveLeg(f.bot,start,[low],() => {
      airborne ||= !f.bot.entity.onGround; peak = Math.max(peak, f.bot.entity.position.y); return false
    },options)
    walking.then(() => {done = true}, () => {done = true})
    for (let i = 0; i < 100 && !done; i++) { f.tick(); await new Promise(resolve => setImmediate(resolve)) }
    await walking
    for (let i = 0; i < 10 && !f.bot.entity.onGround; i++) f.tick()
    assert.ok(airborne); assert.equal(peak,start.y)
    assert.ok(f.bot.entity.onGround && f.bot.entity.position.floored().equals(low))
  }
})

test('inspect finds foot-level wall ore under an overhang and follows the exposed vein before walking again', async () => {
  const f = fixture(), o = { ...options, navigate: async p => { f.bot.entity.position = p.offset(.5,0,.5) } }
  f.terrain(p => p.y < 64 || p.x >= 3 && p.y === 66 && p.z === 0 ? 'stone' : 'air')
  const { position: lip } = await executeSurvivalAction(f.bot,'cave_enter',{},o)
  f.bot.entity.position = lip.offset(.1,0,.5)
  f.bot.findBlocks = () => assert.fail('the blind side of the wall is not a cue')
  o.navigate = () => assert.fail('the next exposed block is already in reach')
  const ores = [0,1,2].map(dz => lip.offset(1,0,dz))
  for (const p of ores) { f.set(p,'iron_ore'); f.set(p.offset(0,1,0),'stone') }
  let sweeps = 0
  const raycast = f.bot.world.raycast.bind(f.bot.world)
  f.bot.world.raycast = (eye,dir,range,match) => { if (range >= 14) sweeps++; return raycast(eye,dir,range,match) }
  for (const [i,p] of ores.entries()) {
    const before = sweeps, result = await executeSurvivalAction(f.bot,'cave_inspect',{},o)
    assert.deepEqual(result.target,p); assert.deepEqual(result.position,lip); assert.equal(result.new_cells,0)
    if (i) assert.equal(sweeps,before,'follow a physically verified neighbour without re-surveying the cave')
    f.set(p,'air') // a confirmed removal, not just a remembered target
  }
})

test('after a confirmed opening, a low diagonal vein behind glass prompts a short sidestep, not a dig', async () => {
  const f = fixture(), walked = [], o = { ...options, navigate: async p => {
    walked.push(p); f.bot.entity.position = p.offset(.5,0,.5)
  } }
  f.terrain(p => p.y < 64 || p.x >= 3 && p.y === 66 && p.z === 0 ? 'stone' : 'air')
  const { position: lip } = await executeSurvivalAction(f.bot,'cave_enter',{},o)
  const first = lip.offset(1,1,1), next = lip.offset(2,0,1), barrier = lip.offset(1,1,0)
  f.set(first,'iron_ore')
  assert.deepEqual((await executeSurvivalAction(f.bot,'cave_inspect',{},o)).target,first)
  f.set(first,'air'); f.set(barrier,'red_stained_glass'); f.set(next,'deepslate_iron_ore')
  assert.ok(opticalTarget(f.bot,next,8)); assert.equal(physicalTarget(f.bot,next),null)
  f.bot.findBlocks = () => assert.fail('the new face must be a real sighting')
  f.bot.dig = () => assert.fail('observation must not attack glass or ore')
  walked.length = 0
  const result = await executeSurvivalAction(f.bot,'cave_inspect',{},o)
  assert.deepEqual(walked,[lip.offset(0,0,1)])
  assert.deepEqual(result.position,walked[0]); assert.deepEqual(result.target,next)
  assert.ok(physicalTarget(f.bot,next)); assert.equal(f.bot.blockAt(barrier).name,'red_stained_glass')
})

test('a soil-roof cave chooses the fresh branch and keeps moving forward past a bend', async () => {
  const { TerrainMemory, trackFootfalls } = require('../terrain-memory')
  const f = fixture(), memory = new TerrainMemory(), walked = []
  const o = { ...options, terrainMemory: memory, limits: { CAVE_STEP_LIMIT: 4 }, navigate: async p => {
    f.bot.entity.position = p.offset(.5,0,.5); f.bot.emit('physicsTick')
  } }
  trackFootfalls(f.bot, () => memory)
  f.terrain(p => p.y < 64 || p.x >= 3 && p.y === 66 && p.z === 0 ? 'stone' : 'air')
  const { position: entry } = await executeSurvivalAction(f.bot,'cave_enter',{},o)
  const east = entry.offset(1,0,0), south = n => entry.offset(0,0,n)
  const roof = new Set([entry,east,south(1),south(2),south(3),south(4),south(5),south(2).offset(1,0,0)]
    .map(p => `${p.x},${p.z}`))
  f.terrain(p => p.y < 64 ? 'stone' : p.y === 67 && roof.has(`${p.x},${p.z}`) ? 'dirt' : 'air')
  await o.navigate(east); await o.navigate(entry) // a previous pickup walk, not cave inspection
  let sweeps = 0; const raycast = f.bot.world.raycast.bind(f.bot.world)
  f.bot.world.raycast = (eye,dir,r,match) => { if (r >= 14) sweeps++; return raycast(eye,dir,r,match) }
  o.walkCaveLeg = async (_bot, from, cells, observe) => {
    const n = sweeps; assert.equal(observe(), false); assert.equal(observe(), false)
    assert.equal(sweeps, n, 'no repeated wall sweeps on stationary ticks')
    for (const p of cells) { walked.push(p); await o.navigate(p); if (observe()) break }
  }
  const result = await executeSurvivalAction(f.bot,'cave_inspect',{},o)
  assert.deepEqual(walked, [1,2,3,4].map(south)); assert.equal(result.new_cells, 4)
  assert.equal(result.moving_samples, 4); assert.equal(result.stop_reason, 'round_budget')
  assert.equal(memory.visits(f.bot, south(4)), 1); assert.equal(memory.visits(f.bot, south(5)), 0)
})

test('one dead-end entrance step does not discard a visible side passage at the mouth', async () => {
  for (const closed of [false, true]) {
    const f = fixture(), walked = []
    let mouth, open = true
    f.terrain(p => {
      const entrance = !mouth ? p.x >= 3 && p.x <= 4 && p.z === 0
        : p.x >= mouth.x && p.x <= mouth.x + 1 && p.z === mouth.z
      const branch = mouth && open && p.x === mouth.x && p.z > mouth.z && p.z <= mouth.z + 5
      return p.y < 64 ? 'stone' : p.y === 67 && (entrance || branch) ? 'dirt' : 'air'
    })
    const o = { ...options, limits: { CAVE_STEP_LIMIT: 4 }, navigate: async p => {
      mouth ??= p; walked.push(p); f.bot.entity.position = p.offset(.5,0,.5)
    } }
    const {position: entry} = await executeSurvivalAction(f.bot,'cave_enter',{},o)
    assert.deepEqual(entry, mouth.offset(1,0,0)); walked.length = 0
    open = !closed // stale sighting is not a reason to walk or claim a new cell
    const receipt = await executeSurvivalAction(f.bot,'cave_inspect',{},o)
    assert.deepEqual(walked, closed ? [] : [mouth, ...[1,2,3,4].map(z => mouth.offset(0,0,z))])
    assert.equal(receipt.new_cells, closed ? 0 : 4)
    assert.equal(receipt.backtrack_steps, closed ? 0 : 1)
  }
})

const caveLoopVersions = [['current', executeSurvivalAction, 1]]
// Opt-in comparison against the read-only runtime from a recorded baseline.
// The same geometry, start, clock, simulated walker and exit go to both builds.
if (process.env.MINEASTR_CAVE_REFERENCE_RUNTIME) {
  const reference = require(require('node:path').join(process.env.MINEASTR_CAVE_REFERENCE_RUNTIME, 'survival-actions.js'))
  caveLoopVersions.push(['reference', reference.executeSurvivalAction, 7])
}
for (const [version, action, repeat] of caveLoopVersions) test(`cave loop (${version}): ${repeat} repeat steps, then iron and a safe exit`, async t => {
  const f = fixture(), walked = [], events = [], moves = []
  const o = { ...options, emit: e => events.push(e), navigate: async p => {
    f.bot.entity.position = p.offset(.5, 0, .5)
  } }
  f.terrain(p => p.y < 64 || p.x >= 3 && p.y === 66 && p.z === 0 ? 'stone' : 'air')
  const { position: entry, entrance } = await action(f.bot, 'cave_enter', {}, o)
  const cell = (x, z) => entry.offset(x, 0, z), fork = cell(1,0), loopEnd = cell(1,1)
  const east = [1,2,3,4].map(x => cell(x,0)), west = [4,3,2,1].map(x => cell(x,1))
  const branch = [cell(1,-1), cell(1,-2), cell(0,-2), cell(-1,-2)], ore = cell(-2,-2)
  const interior = new Set([entry, ...east, ...west, ...branch].map(p => p.toString()))
  f.terrain(p => p.y < 64 || (!p.offset(0, 64 - p.y, 0).equals(entrance) && p.x >= entry.x - 2 && p.y <= 68
    && (p.y >= 67 || !interior.has(p.offset(0, 64 - p.y, 0).toString()))) ? 'stone' : 'air')
  f.set(ore, 'iron_ore')
  // Stop the test's execution at individual grounded waypoints, exactly as
  // the live cave walker reports progress, without trusting planned cells.
  o.walkCaveLeg = async (_bot, _from, cells, observe) => {
    moves.push(cells)
    for (const p of cells) { walked.push(p); await o.navigate(p); if (observe()) return }
  }
  const r = await action(f.bot, 'cave_inspect', {}, o)
  assert.deepEqual(walked.slice(0, east.length + west.length), [...east,...west])
  assert.equal(r.backtrack_steps, repeat)
  if (version === 'current') {
    const transfer = events.find(e => e.type === 'survival_cave_junction_transfer')
    assert.deepEqual(transfer.from, loopEnd); assert.deepEqual(transfer.to, fork)
    assert.equal(transfer.steps, 1); assert.equal(r.repeated_cells, 1)
    assert.ok(moves.length < walked.length, 'used batched legs')
  }
  assert.deepEqual(r.target, ore)
  const inspectionSteps = walked.length, movementLegs = moves.length
  const result = await action(f.bot, 'cave_exit', {}, o)
  assert.deepEqual(result.position, start)
  if (caveLoopVersions.length > 1) t.diagnostic(`${inspectionSteps} grounded inspection steps, ${movementLegs} movement legs, ${r.new_cells} new cells`)
})

test('cave leg stops before a changed tread and keeps its last real return point', async () => {
  const f = fixture(), events = []
  const o = { ...options, emit: e => events.push(e), navigate: async p => {
    f.bot.entity.position = p.offset(.5, 0, .5)
  } }
  f.terrain(p => p.y < 64 || p.x >= 3 && p.y === 66 && p.z === 0 ? 'stone' : 'air')
  const { position: entry } = await executeSurvivalAction(f.bot, 'cave_enter', {}, o)
  const first = entry.offset(1,0,0), changed = entry.offset(2,0,0)
  f.terrain(p => p.y < 64 || (p.y === 67 && p.z === 0 && p.x >= entry.x && p.x < entry.x + 5) ? 'stone' : 'air')
  o.walkCaveLeg = async (_bot, _from, cells, observe) => {
    assert.deepEqual(cells.slice(0, 2), [first, changed])
    await o.navigate(first)
    f.set(changed, 'lava')
    assert.equal(observe(), true)
  }
  const r = await executeSurvivalAction(f.bot, 'cave_inspect', {}, o)
  assert.equal(r.stop_reason, 'unsafe_ahead')
  assert.equal(r.new_cells, 1); assert.deepEqual(r.position, first)
  assert.equal(events.at(-1).type, 'survival_cave_inspected')
  delete o.walkCaveLeg
  const exited = await executeSurvivalAction(f.bot, 'cave_exit', {}, o)
  assert.ok(exited.position.equals(start) || (exited.recovered && exited.position.x < entry.x))
})

function ledge(f, lip, depth, withRamp, approach) {
  const low = lip.offset(1,-depth,0), heights = new Map([[`${lip.x},${lip.z}`,lip.y],[`${low.x},${low.z}`,low.y]])
  for (const p of approach) heights.set(`${p.x},${p.z}`,p.y)
  if (withRamp) { // a visible staircase up and around the drop
    for (let z=1;z<=depth;z++) heights.set(`${low.x},${lip.z+z}`,low.y+z)
    for (let z=1;z<=depth;z++) heights.set(`${lip.x},${lip.z+z}`,lip.y)
  }
  heights.set(`${low.x+1},${low.z}`,low.y)
  f.terrain(p=>p.y<(heights.get(`${p.x},${p.z}`)??lip.y+4) ? 'stone':'air')
  return low
}
test('cave_inspect uses a reversible 3/5-block descent; only a grounded landing counts', async () => {
  for (const [depth,ramp,health,allowed] of [[3,true,20,true],[5,true,14,true],[3,false,20,false],[5,true,13,false],[6,true,20,false]]) {
    const f=fixture(), o={...options, navigate:async p=>{ f.bot.entity.position=p.offset(.5,0,.5) }}
    f.terrain(p=>p.y<64 || p.x>=3 && p.y===66 && p.z===0 ? 'stone':'air')
    const {position:lip,entrance}=await executeSurvivalAction(f.bot,'cave_enter',{},o)
    const low=ledge(f,lip,depth,ramp,[start,entrance]), ore=low.offset(1,0,0); f.set(ore,'iron_ore'); f.bot.health=health
    f.bot.entity.position=lip.offset(.9,0,.5) // from the lip the lower shelf is actually visible
    const returned=caveReturnPath(f.bot,low,lip,o); assert.equal(Boolean(returned),ramp)
    if (ramp) assert.ok(returned.every((q,i)=>caveEdge(f.bot,i?returned[i-1]:low,q,o,true)))
    let dropped=false
    o.walkCaveLeg=async (bot, from, cells, tick) => {
      if (cells[0].equals(low)) {
        dropped=true; assert.ok(allowed,'unexpected dry drop')
        bot.entity.onGround=false
        for (let y=lip.y;y>low.y;y--) { bot.entity.position=new Vec3(low.x+.5,y+.1,low.z+.5); assert.equal(tick(),false) }
        bot.health-=fallDamage(depth); bot.entity.onGround=true
      }
      for (const p of cells) { bot.entity.position=p.offset(.5,0,.5); tick() }
    }
    const result=await executeSurvivalAction(f.bot,'cave_inspect',{},o)
    assert.equal(dropped,allowed,`depth=${depth}, ramp=${ramp}, health=${health}: ${JSON.stringify(result)}`)
    assert.equal(result.target?.equals(ore) ?? false,allowed,`${ore}: ${JSON.stringify(result)}`)
    if (allowed) { assert.ok(result.position.equals(low)); assert.equal(result.new_cells,1); assert.ok(result.moving_samples>0) }
  }
})
