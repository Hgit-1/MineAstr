'use strict'

const test = require('node:test')
const assert = require('node:assert/strict')
const { Vec3 } = require('vec3')
const { inspectVeinWindow } = require('../vein-window')
const { rememberPickupSource, takeOreBaseline } = require('../pickup-approach')
const { collectItems } = require('../work-actions')
const { recordQuarryLanding, rememberClimbedQuarry, takeClimbedQuarry } = require('../quarry-reuse')
const { executeSurvivalAction } = require('../survival-actions')

const dim = 'minecraft:overworld'
function veinFixture() {
  const stance = new Vec3(0,60,0), face = new Vec3(1,61,0), ore = face.offset(0,0,2)
  const removed = new Set([face.toString()]); const route = { veinWindow: { face, stance } }
  const bot = { entity: { position: stance.offset(.5,0,.5), onGround:true, height:1.62 },
    blockAt: p => ({ position:p, name: removed.has(p.toString()) ? 'air' : 'stone' }),
    world: { raycast(eye, dir, len) { return bot.blockAt(eye.plus(dir.scaled(len)).floored()) } } }
  const cuts=[]; const options={ assertActive() {}, isForbidden:()=>false,
    digSoil: async(p,recheck)=>{assert.ok(recheck()); cuts.push(p);removed.add(p.toString())} }
  return {stance,face,ore,removed,route,bot,options,cuts}
}
test('real break gives a single bounded, sighted rock window; newly exposed ore wins immediately',async()=>{
  for (const found of [true,false]) {
    const f=veinFixture()
    const result=await inspectVeinWindow(f.bot,f.route,f.options,()=>true,()=>found?f.ore:null)
    assert.equal(f.cuts.length,found?1:2); assert.equal(result,found?f.ore:null)
    await inspectVeinWindow(f.bot,f.route,f.options,()=>true,()=>assert.fail()); assert.equal(f.cuts.length,found?1:2)
  }
})
test('an unbroken face, a changed stance, denied shoulders and an occluding first hit never cause a window cut',async()=>{
  for(const reason of ['not_broken','moved','veto','occluded']) {
    const f=veinFixture(); if(reason==='not_broken') f.removed.clear()
    if(reason==='moved') f.bot.entity.position=f.stance.offset(1.5,0,.5)
    if(reason==='occluded') f.bot.world.raycast=()=>({position:f.face,name:'stone'})
    assert.equal(await inspectVeinWindow(f.bot,f.route,f.options,()=>reason!=='veto',()=>assert.fail()),null)
    assert.equal(f.cuts.length,0)
  }
})
test('pre-break server count confirms an autopick once and only in the same scope and dimension',async()=>{
  const f=veinFixture();const remember = ()=>rememberPickupSource(f.bot,'r',dim,{operation:'dig_block',block:'iron_ore',position:f.face,raw_iron_before:2})
  remember(); assert.equal(takeOreBaseline(f.bot,'old',dim),null)
  remember(); assert.equal(takeOreBaseline(f.bot,'r','minecraft:the_nether'),null)
  remember(); let queries=0
  const got=await collectItems(f.bot,{item_id:'minecraft:raw_iron',max_count:1},{survival:true,inventoryDegraded:true,
    takeOreBaseline:d=>takeOreBaseline(f.bot,'r',d),serverAuthority:async()=>{queries++;return{dimension:dim,count:3,drops:[]}},navigate:()=>assert.fail()})
  assert.equal(queries,1); assert.equal(got.inventory_confirmed,1); assert.deepEqual(got.entity_ids,[])
  assert.equal(takeOreBaseline(f.bot,'r',dim),null)
  remember();f.removed.clear();assert.equal(takeOreBaseline(f.bot,'r',dim),null)
})
function quarry() {
  const bot={health:20,entities:{},entity:{position:new Vec3(.5,65,.5),height:1.62,onGround:true},world:{raycast:()=>null}}
  const trail=[new Vec3(2,63,0),new Vec3(1,64,0),new Vec3(0,65,0)]
  const open=new Set(); for(const p of trail)for(let y=p.y;y<=66;y++)open.add(new Vec3(p.x,y,p.z).toString())
  const wet=new Set(); bot.blockAt=p=>{const name=wet.has(p.toString())?'water':p.y>=65||open.has(p.toString())?'air':'stone'
    return {position:p,name,boundingBox:name==='stone'?'block':'empty',getProperties:()=>({})}}
  const options={dimension:()=>dim,routeScope:{world:'w',run:'r'},limits:{DRY_DESCENT_LIMIT:4},delay:async()=>{},assertActive(){},
    protectedAt:()=>false,isForbidden:()=>false,canBreak:()=>true,navigate:async p=>{bot.entity.position=p.offset(.5,0,.5)},
    digSoil:async(p,check)=>{assert.ok(check());open.add(p.toString())}}
  return {bot,trail,options,open,wet}
}
test('quarry memory rejects gaps, different runs, distant anchors and repeat use',()=>{
  const {bot,trail,options}=quarry(), remember=()=>rememberClimbedQuarry(bot,options,trail,trail.at(-1))
  assert.equal(rememberClimbedQuarry(bot,options,[trail[0],trail[0].offset(0,1,0),trail[2]],trail[2]),false)
  const list=[];recordQuarryLanding(list,trail[0]);recordQuarryLanding(list,trail[0]);assert.equal(list.length,1)
  assert.ok(remember()); assert.equal(takeClimbedQuarry(bot,{...options,routeScope:{world:'w',run:'other'}}),null)
  assert.ok(remember()); bot.entity.position=bot.entity.position.offset(40,0,0);assert.equal(takeClimbedQuarry(bot,options),null)
  bot.entity.position=trail[2].offset(.5,0,.5);assert.ok(remember());assert.deepEqual(takeClimbedQuarry(bot,options),trail.slice().reverse());assert.equal(takeClimbedQuarry(bot,options),null)
})
test('mining fallback only reuses a dry climbed quarry, retains a partial return on failure, and turns at the bottom',async()=>{
  for(const outcome of ['dry','wet','partial']) {
    const {bot,trail,options,wet}=quarry(), events=[];options.emit=e=>events.push(e)
    assert.ok(rememberClimbedQuarry(bot,options,trail,trail[2]));if(outcome==='wet')wet.add(trail[0].toString())
    if(outcome==='partial'){const move=options.navigate;options.navigate=async p=>{if(p.equals(trail[0]))throw Error('closed');await move(p)}}
    const result=await executeSurvivalAction(bot,'mine_descent',{},options)
    if(outcome==='dry') {
      assert.ok(events.some(e=>e.type==='survival_quarry_reused'))
      const steps=events.filter(e=>e.type==='survival_mine_step').map(e=>e.position)
      assert.deepEqual(steps[0],new Vec3(2,62,1));assert.equal(steps.length,4)
      assert.equal(result.position.y,trail[0].y-4)
    }
    else {assert.ok(!events.some(e=>e.type==='survival_quarry_reused'));if(outcome==='partial'){assert.equal(result.stop_reason,'walk_failed');assert.deepEqual(result.anchor,trail[2]);assert.deepEqual(result.position,trail[1])}}
  }
})
