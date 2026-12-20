'use strict'

// Standalone client for explicitly approved Java servers. All controls come
// from the configured AstrBot bridge, never from arbitrary in-game chat.
const fs = require('node:fs')
const { WebSocket } = require('ws')
const { createBot } = require('mineflayer')
const { pathfinder, Movements, goals } = require('mineflayer-pathfinder')
const { applyNavigationPolicy } = require('./navigation-policy')
const { follow } = require('./follow')
const { Vec3 } = require('vec3')

const LOGIN_TIMEOUT_MS = 120000

function validate (config, token) {
  if (!config || typeof config !== 'object' || Array.isArray(config)) throw new Error('外部客户端配置无效')
  const { host, port, account, auth, allowedServers, serverId } = config
  if (config.ownerApproved !== true || !Array.isArray(allowedServers) || !allowedServers.includes(host + ':' + port) ||
      !/^[a-z0-9.-]+$/i.test(host) || !Number.isInteger(port) || port < 1 || port > 65535) {
    throw new Error('未获服主授权或目标不在允许列表')
  }
  if (typeof account !== 'string' || !account.trim() || typeof serverId !== 'string' || !/^[a-z0-9_.-]{1,64}$/i.test(serverId) ||
      !(auth === 'microsoft' || (auth === 'offline' && host === '127.0.0.1' && /^[a-z0-9_]{3,16}$/i.test(account)))) {
    throw new Error('需要专用账号、服务器标识及正常认证，离线仅限本机测试服')
  }
  let endpoint
  try { endpoint = new URL(config.bridge) } catch { throw new Error('AstrBot 桥接地址无效') }
  if (typeof token !== 'string' || !token.trim() || token === 'change-me' || endpoint.username || endpoint.password || endpoint.hash ||
      !(endpoint.protocol === 'wss:' || (endpoint.protocol === 'ws:' && endpoint.hostname === '127.0.0.1'))) {
    throw new Error('需要独立 Token 和本机 ws 或远程 wss 地址')
  }
}

function start (config, token) {
  validate(config, token)
  const name = config.serverId
  const bot = createBot({ host: config.host, port: config.port, username: config.account, auth: config.auth,
    version: '1.21.1', hideErrors: true, profilesFolder: config.profilesFolder })
  bot.loadPlugin(pathfinder)
  let ws, active, stopping = false
  const loginTimer = setTimeout(() => stop('Minecraft 登录超时，已停止且不自动重试'), LOGIN_TIMEOUT_MS)
  loginTimer.unref()
  const history = new Map()
  const unsupported = ['knowledge_sync', 'mod_recipes', 'survival_evidence', 'server_authority']
  function send (payload) {
    if (ws?.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ server_id: name, ...payload }))
  }
  function stop (reason) {
    if (stopping) return
    stopping = true
    clearTimeout(loginTimer)
    if (reason) console.error(reason)
    if (active) active.state = 'canceled'
    bot.pathfinder?.setGoal(null)
    ws?.close()
    bot.quit()
  }
  const observation = () => ({ username: bot.username, position: bot.entity.position, dimension: bot.game.dimension,
    health: bot.health, food: bot.food, players: Object.keys(bot.players), unsupported,
    nearby_entities: Object.values(bot.entities).filter(e => e.position.distanceTo(bot.entity.position) <= 16)
      .slice(0, 32).map(e => ({ name: e.username || e.name, position: e.position })) })
  async function execute (task, args) {
    const check = () => {
      if (stopping || task.state !== 'running' || active !== task) throw new Error('已取消')
    }
    try {
      check()
      if (task.task_type === 'chat') {
        if (typeof args.message !== 'string' || !args.message.trim() || args.message.length > 240 ||
            /[\r\n]|^\s*\//.test(args.message)) throw new Error('仅允许单行普通聊天')
        bot.chat(args.message)
      } else if (task.task_type === 'goto') {
        const point = new Vec3(args.x, args.y, args.z)
        if (![args.x, args.y, args.z].every(Number.isSafeInteger) || point.distanceTo(bot.entity.position) > 64 ||
            (args.dimension && args.dimension.replace(/^minecraft:/, '') !== bot.game.dimension.replace(/^minecraft:/, ''))) {
          throw new Error('目标须在当前维度 64 格内')
        }
        const timeout = setTimeout(() => bot.pathfinder.setGoal(null), 30000)
        try {
          await bot.pathfinder.goto(new goals.GoalNear(point.x, point.y, point.z, 2))
          if (point.distanceTo(bot.entity.position) > 3) throw new Error('尚未到达')
        } finally { clearTimeout(timeout) }
      } else {
        task.metrics = await follow(bot, String(args.player_name), Math.min(8, Math.max(2, Number(args.distance) || 3)),
          Math.min(120, Math.max(1, Number(args.seconds) || 10)), {
            movements: bot.pathfinder.movements, goal: (entity, range) => new goals.GoalFollow(entity, range),
            forbidden: () => false, report: message => { task.message = message },
            wait: async ms => { await new Promise(resolve => setTimeout(resolve, ms)); check() }
          })
      }
      check()
      task.state = 'completed'
      task.message = '客户端动作完成，无服务端验收'
    } catch (error) {
      if (task.state === 'running') {
        task.state = 'failed'
        if (error.followMetrics) task.metrics = error.followMetrics
        task.message = task.task_type === 'follow_player' ? error.message : '动作不允许、不可达或已超时'
      }
    } finally {
      history.set(task.task_id, task)
      if (history.size > 100) history.delete(history.keys().next().value)
      active = null
    }
  }
  function query (request) {
    const { query, task_type: type, args = {} } = request
    if (query === 'agent_status') return { execution_backend: 'external_client', unsupported,
      agent: { ...observation(), state: 'online', active_task: active, recent_tasks: [...history.values()].slice(-10) } }
    if (query === 'agent_observe') return observation()
    if (query === 'players') return { players: Object.keys(bot.players) }
    if (request.approved_by_admin !== true) throw new Error('外部客户端操作需要管理员授权')
    if (query === 'agent_cancel') {
      if (active) { active.state = 'canceled'; bot.pathfinder.setGoal(null) }
      return { canceled: !!active }
    }
    if (query !== 'agent_task' || !['goto', 'chat', 'follow_player'].includes(type) || args.protected_regions?.length) {
      throw new Error('外部客户端不支持该能力或临时禁区')
    }
    const id = request.task_id || request.message_id
    if (history.has(id)) return { task: history.get(id), duplicate: true }
    if (active?.task_id === id) return { task: active, duplicate: true }
    if (active) throw new Error('请等待当前动作结束')
    active = { task_id: id, task_type: type, state: 'running' }
    const task = active
    queueMicrotask(() => execute(task, args))
    return { accepted: true, task }
  }
  bot.once('spawn', () => {
    clearTimeout(loginTimer)
    if (stopping) return
    const moves = new Movements(bot)
    applyNavigationPolicy(moves, bot, { allowDigging: false, allowPlacing: false, canBreakBlock: () => false,
      isForbidden: () => false, digCost: 12, placeCost: 18, liquidCost: 8, structureBreakCost: 70 })
    bot.pathfinder.setMovements(moves)
    ws = new WebSocket(config.bridge, { headers: { Authorization: 'Bearer ' + token }, handshakeTimeout: 8000 })
    ws.on('error', () => stop('AstrBot 连接或鉴权失败，已停止'))
    ws.on('close', () => stop('AstrBot 已断开，退出游戏'))
    ws.on('open', () => send({ type: 'hello', protocol: 1, server_name: name,
      mod_version: 'external-client', minecraft_version: bot.version, query_capabilities: ['players', 'agent_status',
        'agent_observe', 'agent_task', 'agent_cancel'], unsupported }))
    ws.on('message', data => {
      let request
      try { request = JSON.parse(data) } catch { return }
      if (request?.type !== 'query' || !request.message_id) return
      const reply = { type: 'query_result', message_id: request.message_id, query: request.query }
      try { send({ ...reply, ok: true, data: query(request) }) } catch (error) {
        send({ ...reply, ok: false, error: error.message })
      }
    })
  })
  bot.on('kicked', reason => {
    const description = JSON.stringify(reason)
    stop(/version|outdated|incompatible/i.test(description) ? 'Minecraft 协议版本不兼容，要求 1.21.1'
      : /auth|session|verify|unverified_username/i.test(description) ? 'Minecraft 身份验证失败' : '服务器拒绝登录或踢出，请检查白名单及 Bot 许可')
  })
  bot.on('error', error => stop(/version|outdated|protocol|packet/i.test(error.message)
    ? '协议不兼容，需要 Java 1.21.1' : error.code === 'ECONNREFUSED' ? '服务器拒绝连接' : '登录失败，请检查账号认证及服务器地址'))
  bot.once('end', () => stop('游戏连接结束，不自动重试'))
  return { bot, stop }
}

if (require.main === module) {
  try {
    const client = start(JSON.parse(fs.readFileSync(process.argv[2], 'utf8')), process.env.MINEASTR_AGENT_TOKEN)
    process.once('SIGINT', () => client.stop())
    process.once('SIGTERM', () => client.stop())
  } catch (error) {
    console.error(error instanceof SyntaxError || error.code ? '外部客户端配置文件或地址无效' : error.message)
    process.exitCode = 1
  }
}

module.exports = { validate, start }
