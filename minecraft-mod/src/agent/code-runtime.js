'use strict'

const vm = require('node:vm')
const { Vec3 } = require('vec3')

// run_code 执行通道。
//
// JavaScript 在 Node vm 沙箱里执行，Python 只经 ctx.onPythonCode 回调转发
// （由 index.js 注入插件侧子进程桥；agent 仓库本身没有 Python 桥，未注入即
// 明确拒绝）。沙箱里没有任何 bot 原始引用：api 是自包含 realm 里定义的
// 包装对象，每个调用只把纯数据（坐标、字符串、数字）交给宿主侧 bridge，
// 真正的 dig/place/craft/collect/navigate 全部走 ctx 注入的现有通道
// （executeHumanAction / executeWorkAction / navigateTask），本模块不
// require survival-actions 或 human-actions，避免循环依赖。
//
// ctx 接口（index.js 注入，测试可用假对象实现）：
//   assertActive()            必填，任务取消时抛错，桥接调用与等待轮询都会调用
//   emit(event)               可选，事件上报（run_code_started/completed）
//   digSoil(targetVec3)       必填（dig 时），复用 executeHumanAction dig_block
//   navigate(targetVec3,opts) 必填（navigate 时），适配 navigateTask
//   placeBlock(point,itemId)  place 时，复用 place_block
//   craft(itemId,count)       craft 时，复用 craft
//   collect(itemId,max,radius) collect 时，复用 collect_items
//   serverAuthority(...)      约定由注入闭包内部使用，本模块不直接调用
//   kb {query,recipe_of,source_of,known_sites} 可选只读知识查询，缺省返回空结构
//   lookAt(point) / delay(ms) / inventoryItems() / observe(distance) 可选覆盖
//   onPythonCode(payload)     python 时必填的插件侧子进程桥回调

const MAX_CODE_LENGTH = 16384
const MAX_LOGS = 20
const MAX_API_CALLS = 200
const MAX_RETURN_CHARS = 4096
const MAX_LOG_CHARS = 500
const DEFAULT_TIMEOUT_SECONDS = 10
const MAX_TIMEOUT_SECONDS = 120
const ACTIVE_POLL_MS = 25

function codedError(code, message) {
  const error = new Error(message)
  error.code = code
  return error
}

function timeoutError() {
  return codedError('code_timeout', 'run_code 执行超过时限')
}

function channelMissing(name) {
  return codedError('channel_unavailable', `run_code 缺少 ctx.${name} 通道`)
}

function numberOrNull(value) {
  const number = Number(value)
  return Number.isFinite(number) ? number : null
}

function clampInteger(value, fallback, min, max) {
  const number = Number(value)
  if (!Number.isFinite(number)) return fallback
  return Math.min(max, Math.max(min, Math.floor(number)))
}

function normalizeTimeoutSeconds(value) {
  const number = Number(value)
  const seconds = Number.isFinite(number) ? number : DEFAULT_TIMEOUT_SECONDS
  return Math.min(MAX_TIMEOUT_SECONDS, Math.max(0.05, seconds))
}

function validateArgs(args) {
  const rawLanguage = String(args?.language ?? '').trim().toLowerCase()
  const language = rawLanguage === 'js' ? 'javascript'
    : rawLanguage === 'py' || rawLanguage === 'python3' ? 'python'
    : rawLanguage
  if (language !== 'javascript' && language !== 'python') {
    throw codedError('unsupported_language', `不支持的 run_code 语言：${rawLanguage || '(空)'}`)
  }
  const code = args?.code
  if (typeof code !== 'string' || !code.trim()) {
    throw codedError('empty_code', 'run_code 缺少非空 code 字符串')
  }
  if (code.length > MAX_CODE_LENGTH) {
    throw codedError('code_too_large', `run_code 代码长度 ${code.length} 超过上限 ${MAX_CODE_LENGTH}`)
  }
  const timeoutSeconds = normalizeTimeoutSeconds(args?.timeout_seconds)
  return { language, code, timeoutSeconds, timeoutMs: Math.round(timeoutSeconds * 1000) }
}

// 沙箱返回值规范化为可_json_ 的普通数据并截断：字符串化后超过上限时返回
// 截断后的字符串本身，其余返回解析后的值（原始 JSON 往返天然剥掉宿主对象
// 的原型与方法）。
function serializeValue(value) {
  const seen = new WeakSet()
  let text
  try {
    text = JSON.stringify(value, (key, entry) => {
      if (typeof entry === 'bigint') return entry.toString()
      if (typeof entry === 'function') return '[function]'
      if (typeof entry === 'undefined') return null
      if (entry && typeof entry === 'object') {
        if (seen.has(entry)) return '[circular]'
        seen.add(entry)
      }
      return entry
    })
  } catch (_) {
    return '[unserializable]'
  }
  if (typeof text !== 'string') return null
  if (text.length > MAX_RETURN_CHARS) return text.slice(0, MAX_RETURN_CHARS)
  try {
    return JSON.parse(text)
  } catch (_) {
    return text
  }
}

function logText(value) {
  if (typeof value === 'string') return value.slice(0, MAX_LOG_CHARS)
  try {
    const text = JSON.stringify(value, (key, entry) => typeof entry === 'bigint'
      ? entry.toString() : typeof entry === 'function' ? '[function]' : entry)
    if (typeof text === 'string') return text.slice(0, MAX_LOG_CHARS)
  } catch (_) {}
  return String(value).slice(0, MAX_LOG_CHARS)
}

function normalizePoint(input, label) {
  let raw
  if (Array.isArray(input)) raw = input
  else if (input && typeof input === 'object') raw = [input.x, input.y, input.z]
  else throw codedError('invalid_point', `${label} 需要 {x,y,z} 或 [x,y,z]，实际收到：${logText(input)}`)
  const [x, y, z] = raw.map(Number)
  if (![x, y, z].every(Number.isFinite) || [x, y, z].some(value => Math.abs(value) > 30000000)) {
    throw codedError('invalid_point', `${label} 坐标无效：${logText(input)}`)
  }
  return new Vec3(x, y, z)
}

function pointJson(point) {
  return { x: point.x, y: point.y, z: point.z }
}

function inventoryItems(bot) {
  try {
    const raw = typeof bot?.inventory?.items === 'function'
      ? bot.inventory.items() : Array.isArray(bot?.inventory) ? bot.inventory : []
    return (raw || []).slice(0, 64).map(item => ({
      name: String(item?.name || item?.id || ''),
      count: Number(item?.count) || 0
    }))
  } catch (_) {
    return []
  }
}

// 执行开始时的一份只读快照（复制而非引用 bot），给 api.bot 使用；需要新鲜值
// 时代码应调用 api.health()/api.inventory()/api.observe()。快照逐层冻结，
// 沙箱里改它也不会影响真实 bot。
function botSnapshot(bot) {
  const position = bot?.entity?.position
  const inventory = inventoryItems(bot)
  for (const item of inventory) Object.freeze(item)
  const snapshot = {
    entity: {
      position: position
        ? Object.freeze({ x: numberOrNull(position.x), y: numberOrNull(position.y), z: numberOrNull(position.z) })
        : null
    },
    health: numberOrNull(bot?.health),
    food: numberOrNull(bot?.food),
    inventory: Object.freeze(inventory)
  }
  Object.freeze(snapshot.entity)
  return Object.freeze(snapshot)
}

async function sleepPolled(milliseconds, assertActive) {
  let remaining = milliseconds
  while (remaining > 0) {
    assertActive()
    const slice = Math.min(remaining, 100)
    await new Promise(resolve => setTimeout(resolve, slice))
    remaining -= slice
  }
  assertActive()
}

// Promise.race 加 assertActive 轮询：沙箱函数的异步等待（api.wait、未注入的
// setTimeout 回调等）无法被 vm 的 timeout 选项中断，只能靠时限与任务取消
// 竞争。注意进程内无法抢占同步死循环——同步段靠 runInContext 的 timeout
// 选项兜底，await 之后的同步段是 Node vm 的已知边界，不在本通道承诺内。
async function raceWithDeadline(promise, timeoutMs, assertActive, onTimeout) {
  let timeoutTimer = null
  let pollTimer = null
  const timeoutPromise = new Promise((resolve, reject) => {
    timeoutTimer = setTimeout(() => {
      try { onTimeout?.() } catch (_) {}
      reject(timeoutError())
    }, timeoutMs)
  })
  const pollPromise = new Promise((resolve, reject) => {
    pollTimer = setInterval(() => {
      try {
        assertActive()
      } catch (error) {
        reject(error)
      }
    }, ACTIVE_POLL_MS)
    pollTimer.unref?.()
  })
  try {
    return await Promise.race([promise, timeoutPromise, pollPromise])
  } finally {
    clearTimeout(timeoutTimer)
    clearInterval(pollTimer)
  }
}

async function observeView(bot, ctx, distanceArg) {
  const distance = clampInteger(distanceArg, 8, 1, 32)
  if (typeof ctx?.observe === 'function') return serializeValue(await ctx.observe(distance))
  const position = bot?.entity?.position
  const inventory = typeof ctx?.inventoryItems === 'function'
    ? serializeValue(await ctx.inventoryItems())
    : inventoryItems(bot)
  let entities = []
  try {
    entities = Object.values(bot?.entities || {})
      .filter(entity => entity && entity !== bot.entity && entity.position && position)
      .map(entity => ({
        id: entity.id ?? null,
        name: String(entity.username || entity.displayName || entity.name || entity.type || ''),
        type: String(entity.type || ''),
        distance: Math.hypot(entity.position.x - position.x,
          entity.position.y - position.y, entity.position.z - position.z),
        position: pointJson(entity.position)
      }))
      .filter(entity => entity.distance <= distance)
      .sort((left, right) => left.distance - right.distance)
      .slice(0, 32)
      .map(entity => ({ ...entity, distance: Math.round(entity.distance * 100) / 100 }))
  } catch (_) {
    entities = []
  }
  let targetBlock = null
  try {
    const block = typeof bot?.blockAtCursor === 'function' ? bot.blockAtCursor(distance) : null
    if (block?.position) {
      targetBlock = {
        name: String(block.name || ''), position: pointJson(block.position),
        bounding_box: block.boundingBox ? String(block.boundingBox) : null
      }
    }
  } catch (_) {}
  return {
    position: position ? pointJson(position) : null,
    health: numberOrNull(bot?.health),
    food: numberOrNull(bot?.food),
    dimension: bot?.game?.dimension ? String(bot.game.dimension) : null,
    yaw: numberOrNull(bot?.entity?.yaw),
    pitch: numberOrNull(bot?.entity?.pitch),
    target_block: targetBlock,
    nearby_entities: entities,
    inventory: Array.isArray(inventory) ? inventory : []
  }
}

function kbCall(ctx, method, args) {
  const kb = ctx?.kb
  if (kb && typeof kb[method] === 'function') return kb[method](...args)
  if (method === 'query' || method === 'known_sites') return []
  return null
}

// 沙箱在 realm 内定义的 api 面。__bridge/__botView 只在 bootstrap 执行期间
// 可见，随即删除；api 函数是沙箱 realm 的函数，其 constructor 也是沙箱的
// Function，加上上下文的 codeGeneration.strings=false，常见的
// `api.health.constructor('return process')()` 逃逸会直接抛 EvalError。
const BOOTSTRAP = `(() => {
  const bridge = globalThis.__bridge;
  const botViewJson = globalThis.__botViewJson;
  const hostSetTimeout = globalThis.__setTimeout;
  const hostClearTimeout = globalThis.__clearTimeout;
  const hostQueueMicrotask = globalThis.__queueMicrotask;
  delete globalThis.__bridge;
  delete globalThis.__botViewJson;
  delete globalThis.__setTimeout;
  delete globalThis.__clearTimeout;
  delete globalThis.__queueMicrotask;
  delete globalThis.require;
  delete globalThis.process;
  delete globalThis.module;
  delete globalThis.Buffer;
  const call = (name, args) => bridge(name, args).then((text) => JSON.parse(text));
  const kb = Object.freeze({
    query: (q) => call('kbQuery', [q]),
    recipe_of: (id) => call('kbRecipeOf', [id]),
    source_of: (id) => call('kbSourceOf', [id]),
    known_sites: () => call('kbKnownSites', []),
  });
  const api = Object.freeze({
    bot: JSON.parse(botViewJson),
    kb,
    navigate: (...args) => call('navigate', args),
    lookAt: (point) => call('lookAt', [point]),
    wait: (ms) => call('wait', [ms]),
    dig: (point) => call('dig', [point]),
    place: (point, itemId) => call('place', [point, itemId]),
    craft: (itemId, count) => call('craft', [itemId, count]),
    collect: (itemId, maxCount, radius) => call('collect', [itemId, maxCount, radius]),
    health: () => call('health', []),
    inventory: () => call('inventory', []),
    observe: (distance) => call('observe', [distance]),
    log: (...parts) => call('log', parts),
  });
  globalThis.api = api;
  // 沙箱内 setTimeout 的回调必须是沙箱函数（吞掉宿主侧误传），且宿主返回的
  // Timeout 对象在沙箱侧只暴露成不透明 id。
  const timers = new Map();
  let nextTimerId = 1;
  if (typeof hostSetTimeout === 'function') {
    globalThis.setTimeout = (fn, ms, ...rest) => {
      const id = nextTimerId++;
      const handle = hostSetTimeout(() => {
        timers.delete(id);
        if (typeof fn === 'function') fn(...rest);
      }, ms);
      timers.set(id, handle);
      return id;
    };
    globalThis.clearTimeout = (id) => {
      const handle = timers.get(id);
      if (handle) { hostClearTimeout(handle); timers.delete(id); }
    };
  }
  if (typeof hostQueueMicrotask === 'function') {
    globalThis.queueMicrotask = (fn) => hostQueueMicrotask(fn);
  }
  globalThis.console = Object.freeze({
    log: (...parts) => call('log', parts),
    info: (...parts) => call('log', parts),
    warn: (...parts) => call('log', parts),
    error: (...parts) => call('log', parts),
  });
})();`

function toJsonText(value) {
  const seen = new WeakSet()
  try {
    const text = JSON.stringify(value === undefined ? null : value, (key, entry) => {
      if (typeof entry === 'bigint') return entry.toString()
      if (typeof entry === 'function') return '[function]'
      if (typeof entry === 'undefined') return null
      if (entry && typeof entry === 'object') {
        if (seen.has(entry)) return '[circular]'
        seen.add(entry)
      }
      return entry
    })
    return typeof text === 'string' ? text : 'null'
  } catch (_) {
    return 'null'
  }
}

function createBridge(bot, ctx, state) {
  // 同步登记调用：计数与上限、任务存活检查在桥接返回 Promise 之前完成，
  // 因此即使用户代码没有 await，超限也会当场同步抛错，不会被吞进悬空
  // Promise 的 rejection 里。桥接只回传 JSON 文本（基元），沙箱在自己的
  // realm 里 JSON.parse 重建对象，宿主返回值（包括 Vec3、Error）的原型链
  // 不会泄漏给用户代码；这条边界挡住 `x.constructor.constructor(...)` 一类
  // 经宿主对象逃逸 vm 的已知手法。
  const bridge = (name, bridgeArgs) => {
    ctx.assertActive()
    state.apiCalls += 1
    if (state.apiCalls > MAX_API_CALLS) {
      throw codedError('api_call_limit_exceeded',
        `run_code api 调用超过上限 ${MAX_API_CALLS}/次执行`)
    }
    return Promise.resolve()
      .then(() => dispatch(name, bridgeArgs))
      .then(value => toJsonText(value))
  }

  async function dispatch(name, args) {
    switch (name) {
      case 'navigate': {
        let target
        let opts = {}
        if (args.length >= 3 && [args[0], args[1], args[2]].every(value => Number.isFinite(Number(value)))
          && (typeof args[0] === 'number' || typeof args[1] === 'number' || typeof args[2] === 'number')) {
          target = normalizePoint({ x: args[0], y: args[1], z: args[2] }, 'navigate 目标')
          opts = args[3] && typeof args[3] === 'object' ? args[3] : {}
        } else {
          target = normalizePoint(args[0], 'navigate 目标')
          opts = args[1] && typeof args[1] === 'object' ? args[1] : {}
        }
        if (typeof ctx.navigate !== 'function') throw channelMissing('navigate')
        ctx.assertActive()
        return ctx.navigate(target, opts)
      }
      case 'lookAt': {
        const point = normalizePoint(args[0], 'lookAt 目标')
        if (typeof ctx.lookAt === 'function') return ctx.lookAt(point)
        if (typeof bot?.lookAt === 'function') return bot.lookAt(point, true)
        throw channelMissing('lookAt')
      }
      case 'wait': {
        const milliseconds = clampInteger(args[0], 0, 0, 30000)
        if (typeof ctx.delay === 'function') return ctx.delay(milliseconds)
        return sleepPolled(milliseconds, () => ctx.assertActive())
      }
      case 'dig': {
        const point = normalizePoint(args[0], 'dig 目标').floored()
        const dig = ctx.digSoil || ctx.digBlock || ctx.dig
        if (typeof dig !== 'function') throw channelMissing('digSoil')
        ctx.assertActive()
        return dig(point)
      }
      case 'place': {
        const point = normalizePoint(args[0], 'place 目标').floored()
        const itemId = String(args[1] || '')
        if (!itemId) throw codedError('invalid_argument', 'place 需要 itemId')
        ctx.assertActive()
        if (typeof ctx.placeBlock === 'function') return ctx.placeBlock(point, itemId)
        if (typeof ctx.place === 'function') return ctx.place(point, itemId)
        if (typeof ctx.humanAction === 'function') {
          return ctx.humanAction('place_block', { ...pointJson(point), item_id: itemId })
        }
        throw channelMissing('placeBlock')
      }
      case 'craft': {
        const itemId = String(args[0] || '')
        if (!itemId) throw codedError('invalid_argument', 'craft 需要 itemId')
        const count = clampInteger(args[1], 1, 1, 64)
        ctx.assertActive()
        if (typeof ctx.craft === 'function') return ctx.craft(itemId, count)
        if (typeof ctx.humanAction === 'function') {
          return ctx.humanAction('craft', { item_id: itemId, count })
        }
        throw channelMissing('craft')
      }
      case 'collect': {
        const itemId = String(args[0] || '')
        const maxCount = clampInteger(args[1], 32, 1, 128)
        const radius = clampInteger(args[2], 12, 1, 16)
        ctx.assertActive()
        if (typeof ctx.collect === 'function') return ctx.collect(itemId, maxCount, radius)
        if (typeof ctx.workAction === 'function') {
          return ctx.workAction('collect_items', {
            ...(itemId ? { item_id: itemId } : {}), max_count: maxCount, radius
          })
        }
        throw channelMissing('collect')
      }
      case 'health': {
        if (typeof ctx.health === 'function') return ctx.health()
        return numberOrNull(bot?.health)
      }
      case 'inventory': {
        if (typeof ctx.inventoryItems === 'function') {
          const items = await ctx.inventoryItems()
          return (Array.isArray(items) ? items : []).slice(0, 64).map(item => ({
            name: String(item?.name || item?.id || ''), count: Number(item?.count) || 0
          }))
        }
        if (typeof ctx.inventory === 'function') {
          const items = await ctx.inventory()
          return (Array.isArray(items) ? items : []).slice(0, 64).map(item => ({
            name: String(item?.name || item?.id || ''), count: Number(item?.count) || 0
          }))
        }
        return inventoryItems(bot)
      }
      case 'observe':
        return observeView(bot, ctx, args[0])
      case 'log': {
        if (state.logs.length < MAX_LOGS) {
          state.logs.push(args.map(logText).join(' '))
        }
        return null
      }
      case 'kbQuery':
        return kbCall(ctx, 'query', args)
      case 'kbRecipeOf':
        return kbCall(ctx, 'recipe_of', args)
      case 'kbSourceOf':
        return kbCall(ctx, 'source_of', args)
      case 'kbKnownSites':
        return kbCall(ctx, 'known_sites', [])
      default:
        throw codedError('channel_unavailable', `run_code 未知 api 调用：${name}`)
    }
  }

  return bridge
}

async function executeJavaScript(bot, code, timeoutMs, ctx, state) {
  // bot 视图只以 JSON 文本把宿主对象送进沙箱，由沙箱 realm 的 JSON.parse
  // 重建成沙箱自己的对象；沙箱内取回的任何对象原型都在沙箱内。
  const sandbox = {
    __bridge: createBridge(bot, ctx, state),
    __botViewJson: toJsonText(botSnapshot(bot)),
    __setTimeout: setTimeout,
    __clearTimeout: clearTimeout,
    __queueMicrotask: queueMicrotask
  }
  const context = vm.createContext(sandbox, {
    name: 'mineastr-run-code',
    codeGeneration: { strings: false, wasm: false }
  })
  new vm.Script(BOOTSTRAP, { filename: 'run_code.bootstrap.js' })
    .runInContext(context, { timeout: 5000 })
  // bootstrap 已经把桥接闭包藏进沙箱 realm 的 api 里；宿主侧再清掉沙箱
  // 对象上的原始引用，用户代码没有任何路径回到宿主闭包。
  sandbox.__bridge = undefined
  sandbox.__botViewJson = undefined
  sandbox.__setTimeout = undefined
  sandbox.__clearTimeout = undefined
  sandbox.__queueMicrotask = undefined
  const wrapped = `;(async () => {\n${code}\n})()`
  const script = new vm.Script(wrapped, { filename: 'run_code.js' })
  let promise
  try {
    // vm timeout 只覆盖同步执行段（异步函数的首个 await 之前）；await 之后的
    // 等待由 raceWithDeadline 的时限与取消轮询兜底。
    promise = script.runInContext(context, { timeout: Math.max(1, timeoutMs) })
  } catch (error) {
    if (/timed out/i.test(error?.message || '')) throw timeoutError()
    throw error
  }
  promise = Promise.resolve(promise)
  // race 超时后弃置的沙箱 Promise 若稍后 rejection，不应变成未处理拒绝。
  promise.catch(() => {})
  return raceWithDeadline(promise, timeoutMs, () => ctx.assertActive())
}

async function executePython(bot, code, timeoutSeconds, timeoutMs, ctx, state) {
  if (typeof ctx.onPythonCode !== 'function') {
    throw codedError('python_not_configured',
      'python 通道未配置：未注入 ctx.onPythonCode 子进程桥')
  }
  const controller = new AbortController()
  const payload = {
    language: 'python',
    code,
    timeout_seconds: timeoutSeconds,
    timeout_ms: timeoutMs,
    bot: botSnapshot(bot),
    signal: controller.signal
  }
  let promise = Promise.resolve().then(() => ctx.onPythonCode(payload))
  promise.catch(() => {})
  const result = await raceWithDeadline(promise, timeoutMs,
    () => ctx.assertActive(), () => controller.abort())
  // 桥可以返回 {returned, logs, api_calls} 的规范化结果，也可以直接返回裸
  // 返回值；两种形态都收敛到同一 operation_result 形状。
  if (result && typeof result === 'object' && !Array.isArray(result)
    && ('returned' in result || 'logs' in result || 'api_calls' in result || 'apiCalls' in result)) {
    if (Array.isArray(result.logs)) state.logs = result.logs.slice(0, MAX_LOGS).map(logText)
    const calls = Number(result.api_calls ?? result.apiCalls)
    if (Number.isFinite(calls)) state.apiCalls = Math.max(0, Math.floor(calls))
    return result.returned
  }
  return result
}

async function executeCodeAction(bot, args = {}, ctx = {}) {
  if (!ctx || typeof ctx.assertActive !== 'function') {
    throw codedError('missing_context', 'run_code 需要 ctx.assertActive')
  }
  const { language, code, timeoutSeconds, timeoutMs } = validateArgs(args)
  ctx.assertActive()
  const startedAt = Date.now()
  ctx.emit?.({ type: 'run_code_started', language })
  const state = { apiCalls: 0, logs: [] }
  const rawReturned = language === 'python'
    ? await executePython(bot, code, timeoutSeconds, timeoutMs, ctx, state)
    : await executeJavaScript(bot, code, timeoutMs, ctx, state)
  const durationMs = Date.now() - startedAt
  const result = {
    operation: 'run_code',
    language,
    duration_ms: durationMs,
    logs: state.logs.slice(0, MAX_LOGS),
    returned: serializeValue(rawReturned),
    api_calls: state.apiCalls
  }
  ctx.emit?.({
    type: 'run_code_completed', language, duration_ms: durationMs, api_calls: state.apiCalls
  })
  return result
}

module.exports = {
  executeCodeAction,
  MAX_API_CALLS,
  MAX_CODE_LENGTH,
  MAX_LOGS
}
