'use strict'

const test = require('node:test')
const assert = require('node:assert/strict')
const { once } = require('node:events')
const { setTimeout: delay } = require('node:timers/promises')
const { WebSocketServer } = require('ws')
const { Vec3 } = require('vec3')
const { start, validate } = require('../external-client')

const host = '127.0.0.1'
const version = '1.21.1'
const config = { ownerApproved: true, host, port: 25565, account: 'TestAgent',
  serverId: 'test', allowedServers: [host + ':25565'], auth: 'offline', bridge: 'ws://127.0.0.1:8765/ws' }

test('external client rejects missing consent, unlisted servers and remote offline login', () => {
  for (const overrides of [{ ownerApproved: false }, { port: 1234 }, { host: 'example.com', allowedServers: ['example.com:25565'] },
    { bridge: 'ws://example.com/ws' }]) assert.throws(() => validate({ ...config, ...overrides }, 'local-test'))
  assert.throws(() => validate(config, 'change-me'))
  assert.throws(() => validate(null, 'local-test'), /配置无效/)
  assert.throws(() => validate({ ...config, bridge: 'not a URL' }, 'local-test'), /桥接地址无效/)
})

for (const route of ['flat', 'forest', 'door and step', 'brief target loss']) {
  test('loopback Java server without MineAstr supports chat, motion and follow on ' + route, { timeout: 19000 }, async t => {
    const server = require('minecraft-protocol').createServer({ host, port: 0, version, 'online-mode': false, encryption: false })
    t.after(() => server.close())
    await once(server, 'listening')
    const port = server.socketServer.address().port
    const bridge = new WebSocketServer({ host, port: 0 })
    t.after(() => bridge.close())
    await once(bridge, 'listening')
    const data = require('minecraft-data')(version)
    const Chunk = require('prismarine-chunk')(version)
    const chunk = new Chunk()
    for (let x = 0; x < 16; x++) for (let z = 0; z < 16; z++) {
      chunk.setBlockStateId(new Vec3(x, 63, z), data.blocksByName.stone.defaultState)
    }
    const chats = []
    let lastX = 0
    let peer
    server.on('playerJoin', client => {
      peer = client
      client.on('chat_message', packet => chats.push(packet.message))
      for (const event of ['position', 'position_look']) client.on(event, packet => { lastX = packet.x })
      client.write('login', { ...data.loginPacket, entityId: client.id })
      client.write('map_chunk', { x: 0, z: 0, heightmaps: { type: 'compound', name: '', value: {} },
        chunkData: chunk.dump(), blockEntities: [], ...chunk.dumpLight() })
      client.write('position', { x: 5.5, y: 64, z: 5.5, yaw: 0, pitch: 0, flags: 0, teleportId: 1 })
      client.write('update_health', { health: 20, food: 20, foodSaturation: 5 })
    })
    const signal = AbortSignal.timeout(15000)
    const connected = once(bridge, 'connection', { signal })
    const client = start({ ...config, port, allowedServers: [host + ':' + port],
      bridge: 'ws://' + host + ':' + bridge.address().port + '/ws' }, 'local-test')
    t.after(() => client.stop())
    const [socket, request] = await connected
    assert.equal(request.headers.authorization, 'Bearer local-test')
    const receive = async () => JSON.parse((await once(socket, 'message', { signal }))[0])
    assert.equal((await receive()).protocol, 1)
    let id = 0
    async function ask (query, body) {
      socket.send(JSON.stringify({ type: 'query', query, message_id: String(++id), ...body }))
      return receive()
    }
    assert.equal((await ask('agent_observe')).data.username, 'TestAgent')
    const chat = { task_type: 'chat', task_id: 'chat1', args: { message: 'hello' } }
    assert.equal((await ask('agent_task', chat)).ok, false)
    chat.approved_by_admin = true
    assert.ok((await ask('agent_task', chat)).data.accepted)
    assert.ok((await ask('agent_task', chat)).data.duplicate)
    assert.ok((await ask('agent_task', { task_type: 'goto', task_id: 'walk', approved_by_admin: true,
      args: { x: 10, y: 64, z: 5 } })).data.accepted)
    for (let n = 0; n < 50 && lastX < 8; n++) await delay(100)
    assert.deepEqual(chats, ['hello'])
    assert.ok(lastX >= 8, 'server observed movement')
    // Add obstacles after the initial walk so only follow can clear the route.
    const change = (x, y, z, type) => peer.write('block_change', { location: { x, y, z }, type })
    let doorOpened = false
    let maxY = 64
    let detour = 0
    let digs = 0
    for (const event of ['position', 'position_look']) peer.on(event, packet => {
      maxY = Math.max(maxY, packet.y)
      detour = Math.max(detour, Math.abs(packet.z - 5.5))
    })
    peer.on('block_dig', packet => { if (packet.status === 0) digs++ })
    if (route === 'forest') {
      for (const z of [5, 6]) {
        for (const y of [64, 65, 66]) change(7, y, z, data.blocksByName.oak_log.defaultState)
        change(7, 67, z, data.blocksByName.oak_leaves.defaultState)
      }
    } else if (route === 'door and step') {
      const Block = require('prismarine-block')(version)
      const door = open => {
        for (const half of ['lower', 'upper']) {
          const block = Block.fromProperties(data.blocksByName.oak_door.id,
            { half, facing: 'west', open, hinge: 'left', powered: false }, 0)
          change(7, half === 'lower' ? 64 : 65, 5, block.stateId)
        }
      }
      for (let z = 0; z < 16; z++) {
        if (z !== 5) for (const y of [64, 65, 66]) change(7, y, z, data.blocksByName.stone.defaultState)
      }
      door(false)
      for (let z = 0; z < 16; z++) change(5, 64, z, data.blocksByName.stone.defaultState)
      peer.on('block_place', ({ location }) => {
        if (location.x === 7 && location.z === 5) {
          doorOpened = true
          door(true)
        }
      })
    }
    const uuid = 'a0111111-1111-4111-8111-000000000001'
    peer.write('player_info', { action: { add_player: true, update_listed: true },
      data: [{ uuid, player: { name: 'Alex', properties: [] }, listed: 1 }] })
    const spawnTarget = () => peer.write('spawn_entity', { entityId: 42, objectUUID: uuid, type: data.entitiesByName.player.id,
      x: 2.5, y: 64, z: 5.5, pitch: 0, yaw: 0, headPitch: 0, objectData: 0, velocity: { x: 0, y: 0, z: 0 } })
    spawnTarget()
    await delay(400)
    assert.ok((await ask('agent_task', { task_type: 'follow_player', task_id: 'follow', approved_by_admin: true,
      args: { player_name: 'Alex', distance: 2, seconds: 5 } })).data.accepted)
    assert.equal((await ask('agent_cancel')).ok, false)
    if (route === 'brief target loss') {
      await delay(300)
      peer.write('entity_destroy', { entityIds: [42] })
      await delay(650)
      spawnTarget()
    }
    for (let n = 0; n < 55 && (await ask('agent_status')).data.agent.active_task; n++) await delay(100)
    const status = (await ask('agent_status')).data.agent
    assert.equal(status.recent_tasks.at(-1).state, 'completed', JSON.stringify(status.recent_tasks))
    const { losses, recoveries, recovery_ms: recovery, replans } = status.recent_tasks.at(-1).metrics
    t.diagnostic(JSON.stringify({ route, losses, recoveries, recovery, replans, lastX, maxY, detour, doorOpened }))
    assert.ok(lastX < 5, 'server observed follow movement')
    assert.equal(digs, 0)
    assert.equal(replans, 0)
    assert.equal(losses, route === 'brief target loss' ? 1 : 0)
    assert.equal(recoveries, losses)
    if (losses) assert.ok(recovery > 0 && recovery < 2500)
    if (route === 'forest') assert.ok(detour > 0.7)
    if (route === 'door and step') {
      assert.ok(doorOpened)
      assert.ok(maxY >= 65)
    }
    assert.ok((await ask('agent_task', { task_type: 'follow_player', task_id: 'cancel-me', approved_by_admin: true,
      args: { player_name: 'Alex', seconds: 15 } })).data.accepted)
    assert.equal((await ask('agent_cancel', { approved_by_admin: true })).data.canceled, true)
    const end = once(peer, 'end', { signal })
    client.stop()
    await end
  })
}

for (const [reason, message] of [
  ['multiplayer.disconnect.unverified_username', /身份验证失败/],
  ['multiplayer.disconnect.not_whitelisted', /白名单及 Bot 许可/],
  ['multiplayer.disconnect.incompatible', /协议版本不兼容/]
]) {
  test('external login stops on ' + reason, { timeout: 5000 }, async t => {
    const server = require('minecraft-protocol').createServer({ host, port: 0, version, 'online-mode': false, encryption: false })
    t.after(() => server.close())
    await once(server, 'listening')
    const port = server.socketServer.address().port
    let attempts = 0
    server.on('connection', () => { attempts++ })
    server.on('playerJoin', peer => peer.end(reason + ' private-detail'))
    const errors = t.mock.method(console, 'error', () => {})
    const client = start({ ...config, port, allowedServers: [host + ':' + port] }, 'local-test')
    t.after(() => client.stop())
    await once(client.bot, 'end', { signal: AbortSignal.timeout(3500) })
    await delay(200)
    assert.equal(attempts, 1)
    assert.equal(errors.mock.callCount(), 1)
    const [detail] = errors.mock.calls[0].arguments
    assert.match(detail, message)
    assert.doesNotMatch(detail, /private-detail|local-test/)
  })
}
