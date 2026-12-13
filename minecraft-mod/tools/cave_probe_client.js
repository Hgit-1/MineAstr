'use strict'

// Drives the actual Mineflayer survival action against a private vanilla server.
// Only the fixture controller knows the ore location; no coordinates are passed
// to cave_enter or cave_inspect. Stdout rows are observations, not expectations.
const { createRequire } = require('node:module')
const path = require('node:path')
const readline = require('node:readline')
const agent = createRequire(path.join(__dirname, '../src/agent/index.js'))
const mineflayer = agent('mineflayer')
const { goals, Movements, pathfinder } = agent('mineflayer-pathfinder')
const { executeSurvivalAction } = agent('./survival-actions')
const { TerrainRouteStore } = agent('./terrain-routes')
const { withDryPickupMovement } = agent('./navigation-policy')
const { navigateTo } = agent('./navigation')
const bot = mineflayer.createBot({host: '127.0.0.1', port: Number(process.argv[2]),
  username: 'CaveTester', auth: 'offline', version: '1.21.1'})
bot.loadPlugin(pathfinder)
const log = event => process.stdout.write(JSON.stringify(event) + '\n')
const delay = ms => new Promise(resolve => setTimeout(resolve, ms))
let phase = 'setup', running = false, connected = true
bot.on('error', e => log({type: 'client_error', message: e.message}))
bot.on('end', reason => { connected = false; log({type: 'disconnected', reason}); process.exitCode = running ? 1 : 0; input.close() })
bot.once('spawn', () => {
  bot.pathfinder.setMovements(new Movements(bot))
  log({type: 'joined'})
})
bot.on('physicsTick', () => {
  if (running) log({type: 'pose', phase, position: bot.entity.position, grounded: bot.entity.onGround, health: bot.health})
})
const assertActive = () => { if (!connected) throw new Error('Client disconnected') }
const options = {
  assertActive, assertAllowed() {}, isForbidden: () => false, protectedAt: () => false,
  dimension: () => 'minecraft:overworld', delay, emit: log,
  routeStore: new TerrainRouteStore(path.join(process.argv[3], 'route.json')),
  routeScope: {world: 'isolated-corridor', run: 'single-inspection-test'},
  navigate: (target, tolerance, seconds, observeProgress) => withDryPickupMovement(bot.pathfinder.movements, () =>
    navigateTo(bot, goals, target, {tolerance, timeoutMilliseconds: 1000 * seconds, exploreLeg: false,
      observeProgress, assertActive, emit: log, allowServerUnembed: false, allowPhysicalUnstuck: false}))
}
async function exercise() {
  await bot.waitForChunksToLoad()
  const until = Date.now() + 10000
  while (Date.now() < until && !(bot.entity.onGround && bot.entity.position.floored().x === 0
      && bot.entity.position.floored().y === 64 && bot.entity.position.floored().z === 0
      && bot.inventory.items().some(item => item.name === 'stone_pickaxe'))) await delay(50)
  if (!bot.entity.onGround || bot.entity.position.floored().x !== 0 || bot.entity.position.floored().y !== 64
      || bot.entity.position.floored().z !== 0 || !bot.inventory.items().some(item => item.name === 'stone_pickaxe')) throw new Error('Fixture spawn or equipment was not confirmed by the client')
  phase = 'enter'; running = true
  log({type: 'start', position: bot.entity.position, health: bot.health})
  const entry = await executeSurvivalAction(bot, 'cave_enter', {}, options)
  log({type: 'entry', receipt: entry})
  phase = 'inspect'
  // One test session. Request the second round only if the first actually
  // yielded with a remaining safe route. Never retry a failed session.
  for (let round = 1; round <= 2; round++) {
    log({type: 'round_start', round, position: bot.entity.position})
    const receipt = await executeSurvivalAction(bot, 'cave_inspect', {}, options)
    log({type: 'round_end', round, receipt, position: bot.entity.position})
    if (receipt.target || !receipt.can_continue) break
  }
  // Ask only for the production return action. The client is given no map,
  // branch selection, ore position, exit coordinate, or navigation waypoints.
  if (process.argv.includes('--exit')) {
    phase = 'exit'
    log({type: 'exit_start', position: bot.entity.position, health: bot.health})
    const receipt = await executeSurvivalAction(bot, 'cave_exit', {}, options)
    log({type: 'exit_end', receipt, position: bot.entity.position, health: bot.health})
  }
}
const input = readline.createInterface({input: process.stdin})
let started = false
input.on('line', async line => {
  if (line === 'quit') { input.close(); bot.quit(); return }
  if (line !== 'run' || started) return
  started = true
  try { await exercise(); running = false; log({type: 'done', position: bot.entity.position}) }
  catch (error) { running = false; log({type: 'failed', phase, position: bot.entity?.position, message: String(error.stack || error)}) }
})
