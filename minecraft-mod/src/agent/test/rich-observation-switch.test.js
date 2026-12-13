'use strict'

// Integration-level checks for the rich observation switch:
//   * with MINEASTR_RICH_OBSERVATION unset, /observation answers 409 and status
//     reports disabled (i.e. the old behaviour is fully preserved);
//   * with it set, a batch shaped exactly like the mod's push is accepted and
//     becomes visible through /status counters.
//
// No Minecraft client is started: the Agent stays in standby and the feature is
// exercised over the loopback control API only.

const assert = require('node:assert/strict')
const { spawn } = require('node:child_process')
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')
const test = require('node:test')

function startAgent(env) {
  const dataDir = fs.mkdtempSync(path.join(os.tmpdir(), 'mineastr-rich-observation-'))
  const child = spawn(process.execPath, [path.resolve(__dirname, '..', 'index.js')], {
    env: {
      ...process.env,
      MINEASTR_AGENT_TOKEN: 'rich-test-token',
      MINEASTR_AGENT_DATA_DIR: dataDir,
      MINEASTR_MC_HOST: '127.0.0.1',
      MINEASTR_MC_PORT: '9',
      MINEASTR_AGENT_USERNAME: 'MineAstrRich',
      MINEASTR_AGENT_AUTH: 'offline',
      MINEASTR_MC_VERSION: '1.21.1',
      MINEASTR_AGENT_SESSION_POLICY: 'on_demand',
      ...env
    },
    stdio: ['ignore', 'pipe', 'pipe']
  })
  return { child, dataDir }
}

function readyPort(child) {
  return new Promise((resolve, reject) => {
    const timeout = setTimeout(() => reject(new Error('agent did not report ready')), 15_000)
    child.once('exit', code => {
      clearTimeout(timeout)
      reject(new Error(`agent exited early with code ${code}`))
    })
    child.stdout.on('data', chunk => {
      for (const line of String(chunk).split('\n')) {
        if (!line.trim()) continue
        try {
          const payload = JSON.parse(line)
          if (payload.type === 'ready') {
            clearTimeout(timeout)
            resolve(payload.port)
          }
        } catch (_) {}
      }
    })
  })
}

function postJson(port, endpoint, body) {
  return fetch(`http://127.0.0.1:${port}${endpoint}`, {
    method: 'POST',
    headers: { authorization: 'Bearer rich-test-token', 'content-type': 'application/json' },
    body: JSON.stringify(body)
  })
}

async function stopChild(child) {
  if (child.exitCode != null) return
  const exited = new Promise(resolve => child.once('exit', () => resolve(true)))
  child.kill('SIGTERM')
  if (await Promise.race([exited, new Promise(resolve => setTimeout(() => resolve(false), 4000))])) return
  child.kill('SIGKILL')
  await exited
}

test('with the switch off the observation endpoint and status stay disabled', async () => {
  const { child, dataDir } = startAgent({ MINEASTR_RICH_OBSERVATION: '' })
  try {
    const port = await readyPort(child)
    const status = await (await postJson(port, '/status', {})).json()
    assert.equal(status.rich_observation, undefined, 'a disabled Agent must not add new status keys')
    assert.equal(status.state, 'standby')
    // A push must be refused, not silently swallowed: the mod uses this to stop
    // sending when the operator never enabled the feature.
    const push = await postJson(port, '/observation', {
      tick: 1, block_changes: [{ x: 1, y: 64, z: 1, name: 'stone' }], entities: []
    })
    assert.equal(push.status, 409)
    assert.equal((await push.json()).error, 'rich_observation_disabled')
    const after = await (await postJson(port, '/status', {})).json()
    assert.equal(after.rich_observation, undefined)
  } finally {
    await stopChild(child)
    fs.rmSync(dataDir, { recursive: true, force: true })
  }
})

test('with the switch on a mod-shaped push is accepted and counted', async () => {
  const { child, dataDir } = startAgent({ MINEASTR_RICH_OBSERVATION: '1', MINEASTR_OBSERVATION_INTERVAL_MS: '100' })
  try {
    const port = await readyPort(child)
    const status = await (await postJson(port, '/status', {})).json()
    assert.equal(status.rich_observation.enabled, true)
    assert.equal(status.rich_observation.interval_ms, 100)
    assert.equal(status.rich_observation.pushes, 0)

    const push = await postJson(port, '/observation', {
      tick: 42,
      dimension: 'minecraft:overworld',
      block_changes: [
        { x: 3, y: 70, z: -2, name: 'minecraft:diamond_ore', previous_name: 'minecraft:stone', change: 'block_break' }
      ],
      entities: [
        { id: 12, type: 'minecraft:zombie', x: 4, y: 70, z: -2, health: 20, hostile: true },
        { id: 13, type: 'minecraft:item', x: 3.5, y: 70, z: -2, item_id: 'minecraft:diamond', item_count: 1 }
      ]
    })
    assert.equal(push.status, 200)
    const accepted = await push.json()
    assert.equal(accepted.ok, true)
    assert.equal(accepted.tick, 42)
    assert.equal(accepted.accepted_block_changes, 1)
    assert.equal(accepted.accepted_entity_updates, 2)

    const after = await (await postJson(port, '/status', {})).json()
    assert.equal(after.rich_observation.pushes, 1)
    assert.equal(after.rich_observation.block_changes_received, 1)
    assert.equal(after.rich_observation.entity_updates_received, 2)
    assert.equal(after.rich_observation.server_entities, 2)
    assert.equal(after.rich_observation.block_changes, 1)

    // The legacy observe() path still refuses cleanly while in standby; the new
    // feature must not change that error or make it succeed spuriously.
    const observe = await postJson(port, '/observe', {})
    assert.equal(observe.status, 400)
    assert.match((await observe.json()).error, /待机|尚未进入服务器/)
  } finally {
    await stopChild(child)
    fs.rmSync(dataDir, { recursive: true, force: true })
  }
})

test('a garbage push is rejected without taking the agent down', async () => {
  const { child, dataDir } = startAgent({ MINEASTR_RICH_OBSERVATION: '1' })
  try {
    const port = await readyPort(child)
    const response = await fetch(`http://127.0.0.1:${port}/observation`, {
      method: 'POST',
      headers: { authorization: 'Bearer rich-test-token', 'content-type': 'application/json' },
      body: '{not json'
    })
    assert.equal(response.status, 400)
    const alive = await (await postJson(port, '/status', {})).json()
    assert.equal(alive.ok, true)
    assert.equal(alive.rich_observation.enabled, true)
  } finally {
    await stopChild(child)
    fs.rmSync(dataDir, { recursive: true, force: true })
  }
})
