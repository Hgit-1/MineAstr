'use strict'

const assert = require('node:assert/strict')
const test = require('node:test')
const {
  executeCodeAction, MAX_API_CALLS, MAX_CODE_LENGTH, MAX_LOGS
} = require('../code-runtime')

function fakeBot() {
  return {
    entity: { position: { x: 0, y: 64, z: 0 } },
    health: 20,
    food: 20,
    inventory: { items: () => [{ name: 'oak_log', count: 3 }] }
  }
}

function fakeCtx(overrides = {}) {
  const calls = []
  const ctx = {
    assertActive() {},
    emit() {},
    navigate(target, opts) {
      calls.push({ name: 'navigate', target: { x: target.x, y: target.y, z: target.z }, opts })
      return { operation: 'goto', position: { x: target.x, y: target.y, z: target.z } }
    },
    digSoil(target) {
      calls.push({ name: 'dig', target: { x: target.x, y: target.y, z: target.z } })
      return { operation: 'dig_block', block_id: 'minecraft:dirt' }
    },
    health() {
      return 20
    },
    inventoryItems() {
      return [{ name: 'oak_log', count: 3 }]
    },
    kb: {
      query(query) {
        return [{ id: 'oak_log', text: `hit:${query}` }]
      },
      recipe_of(id) {
        return id === 'planks' ? { result: 'oak_planks' } : null
      },
      source_of(id) {
        return id === 'oak_log' ? 'oak_tree' : null
      },
      known_sites() {
        return [{ site: 'spawn' }]
      }
    },
    ...overrides
  }
  return { ctx, calls }
}

test('javascript runs api.log, short wait and a returned value', async () => {
  const { ctx } = fakeCtx()
  const result = await executeCodeAction(fakeBot(), {
    language: 'javascript',
    code: `
      api.log('hello', 42)
      await api.wait(5)
      return { seen: api.bot.health, items: api.bot.inventory.length }
    `,
    timeout_seconds: 2
  }, ctx)
  assert.equal(result.operation, 'run_code')
  assert.equal(result.language, 'javascript')
  assert.deepEqual(result.logs, ['hello 42'])
  assert.deepEqual(JSON.parse(JSON.stringify(result.returned)), { seen: 20, items: 1 })
  assert.equal(result.api_calls, 2)  // api.log + api.wait; bot snapshot reads are not counted
  assert.ok(Number.isFinite(result.duration_ms) && result.duration_ms >= 0)
})

test('api navigate/dig/observe are wired to ctx without raw bot access', async () => {
  const { ctx, calls } = fakeCtx()
  const result = await executeCodeAction(fakeBot(), {
    language: 'javascript',
    code: `
      await api.navigate({ x: 1, y: 64, z: 2 }, { tolerance: 1 })
      const dug = await api.dig({ x: 1, y: 63, z: 2 })
      const view = await api.observe(4)
      return { dug: dug.operation, health: view.health, food: api.bot.food }
    `,
    timeout_seconds: 2
  }, ctx)
  assert.deepEqual(JSON.parse(JSON.stringify(result.returned)), { dug: 'dig_block', health: 20, food: 20 })
  assert.deepEqual(JSON.parse(JSON.stringify(calls)), [
    { name: 'navigate', target: { x: 1, y: 64, z: 2 }, opts: { tolerance: 1 } },
    { name: 'dig', target: { x: 1, y: 63, z: 2 } }
  ])
})

test('kb lookups pass through and default to empty structures', async () => {
  const { ctx } = fakeCtx()
  const hit = await executeCodeAction(fakeBot(), {
    language: 'javascript',
    code: `return await api.kb.recipe_of('planks')`,
    timeout_seconds: 2
  }, ctx)
  assert.deepEqual(hit.returned, { result: 'oak_planks' })

  const { ctx: bareCtx } = fakeCtx({ kb: undefined })
  const empty = await executeCodeAction(fakeBot(), {
    language: 'javascript',
    code: `return { q: await api.kb.query('oak'), r: await api.kb.recipe_of('planks'), s: await api.kb.known_sites() }`,
    timeout_seconds: 2
  }, bareCtx)
  assert.deepEqual(empty.returned, { q: [], r: null, s: [] })
})

test('a code timeout rejects with code_timeout', async () => {
  const { ctx } = fakeCtx()
  await assert.rejects(executeCodeAction(fakeBot(), {
    language: 'javascript',
    code: `await api.wait(5000)`,
    timeout_seconds: 0.1
  }, ctx), error => error.code === 'code_timeout')
})

test('an unknown language is rejected before execution', async () => {
  const { ctx } = fakeCtx()
  await assert.rejects(executeCodeAction(fakeBot(), {
    language: 'ruby',
    code: 'puts 1',
    timeout_seconds: 1
  }, ctx), error => error.code === 'unsupported_language')
})

test('the api call budget rejects beyond the limit', async () => {
  const { ctx } = fakeCtx()
  await assert.rejects(executeCodeAction(fakeBot(), {
    language: 'javascript',
    code: `for (let i = 0; i < ${MAX_API_CALLS + 5}; i++) { await api.log(i) }`,
    timeout_seconds: 5
  }, ctx), error => error.code === 'api_call_limit_exceeded')
})

test('python without an injected bridge is rejected', async () => {
  const { ctx } = fakeCtx()
  await assert.rejects(executeCodeAction(fakeBot(), {
    language: 'python',
    code: 'print(1)',
    timeout_seconds: 1
  }, ctx), error => error.code === 'python_not_configured' && /未配置/.test(error.message))
})

test('empty and oversized code are rejected', async () => {
  const { ctx } = fakeCtx()
  await assert.rejects(executeCodeAction(fakeBot(), {
    language: 'javascript', code: '   ', timeout_seconds: 1
  }, ctx), error => error.code === 'empty_code')
  await assert.rejects(executeCodeAction(fakeBot(), {
    language: 'javascript', code: 'x'.repeat(MAX_CODE_LENGTH + 1), timeout_seconds: 1
  }, ctx), error => error.code === 'code_too_large')
})

test('logs are capped and the sandbox exposes no host escape hatches', async () => {
  const { ctx } = fakeCtx()
  const poured = await executeCodeAction(fakeBot(), {
    language: 'javascript',
    code: `for (let i = 0; i < ${MAX_LOGS + 10}; i++) api.log(i)
             return [typeof require, typeof process, typeof api.chat]`,
    timeout_seconds: 5
  }, ctx)
  assert.equal(poured.logs.length, MAX_LOGS)
  assert.deepEqual(poured.returned, ['undefined', 'undefined', 'undefined'])
})
