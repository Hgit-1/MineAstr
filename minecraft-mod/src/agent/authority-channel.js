'use strict'

const { CommandBudget } = require('./command-budget')

// All server-authority calls travel as vanilla command packets
// (/mineastr agent-internal ...). Vanilla charges each of them 20 ticks of
// spam debt, decays one tick per server tick and disconnects above 200, so the
// only safe shape is a paced channel plus fewer packets.
//
// The second source of packets was redundancy: every dig asked the server to
// select a tool and every combat tick asked it to select a weapon. Cache those
// answers while the held stack still matches, and invalidate on demand.
function createAuthorityChannel(options = {}) {
  const now = options.now || Date.now
  const budget = options.budget || new CommandBudget({ now, serverTick: options.serverTick })
  const toolTtlMs = Number.isFinite(options.toolTtlMs) ? options.toolTtlMs : 10_000
  const entryLimit = Number.isFinite(options.entryLimit) ? options.entryLimit : 12
  const cache = new Map()
  let session = null
  let sent = 0
  let waitedMs = 0
  let penaltyMs = 0
  let kickedForSpam = 0

  function setSession(value) {
    if (value === session) return
    session = value
    cache.clear()
    budget.reset()
  }

  async function beforeSend(assertActive) {
    const startedAt = now()
    // After a real spam kick, wait out the server's remaining debt before the
    // first command of the next session. The modelled debt is reset on
    // reconnect, so without this the Bot would immediately re-offend.
    if (penaltyMs > 0) {
      const wait = penaltyMs
      penaltyMs = 0
      await budget.sleep(wait)
    }
    await budget.acquire(assertActive)
    waitedMs += Math.max(0, now() - startedAt)
    sent += 1
  }

  // Called when the server actually disconnected us. Each penalty grows so a
  // repeated kick backs off instead of hot-looping the same burst.
  function penalty(reason) {
    if (!/spam/i.test(String(reason || ''))) return 0
    kickedForSpam += 1
    penaltyMs = Math.min(60_000, 5_000 * kickedForSpam)
    budget.reserve = Math.min(budget.limit - budget.debtPerCommand,
      (budget.reserve || 0) + 20 * kickedForSpam)
    return penaltyMs
  }

  function invalidate(key = null) {
    if (key == null) cache.clear()
    else cache.delete(String(key))
  }

  // load() must be the function that actually sends the paced command.
  async function selectCached(key, load, options = {}) {
    const name = String(key || '')
    if (!name) throw new Error('命令缓存缺少键')
    const assertActive = options.assertActive
    assertActive?.()
    const cached = cache.get(name)
    if (cached && cached.session === session && now() - cached.at <= toolTtlMs
        && (typeof options.validate !== 'function' || options.validate(cached.result))) {
      return cached.result
    }
    if (cached?.pending && cached.session === session) return cached.pending
    const pending = Promise.resolve().then(load)
    cache.set(name, { session, at: now(), result: null, pending })
    try {
      const result = await pending
      cache.set(name, { session, at: now(), result, pending: null })
      while (cache.size > entryLimit) cache.delete(cache.keys().next().value)
      return result
    } catch (error) {
      cache.delete(name)
      throw error
    }
  }

  function status() {
    return {
      commands_sent: sent,
      waited_ms: waitedMs,
      budget: budget.status(),
      cached_selections: cache.size,
      tool_ttl_ms: toolTtlMs,
      spam_kicks: kickedForSpam,
      next_penalty_ms: penaltyMs
    }
  }

  return { beforeSend, invalidate, penalty, selectCached, setSession, status, budget }
}

// The server returns `selected_item` for selection commands. Comparing that to
// the live held stack is enough to notice a broken tool without sending a probe.
function heldItemMatches(bot, result) {
  const selected = result?.selected_item
  if (!selected) return true
  const expected = String(selected.item_id || selected.id || selected.name || '')
    .replace(/^minecraft:/, '')
  if (!expected) return true
  const held = bot?.heldItem
  // NeoForge sessions may not decode the client inventory. The server keeps
  // the real held stack, so an unknown client copy is not a reason to resend.
  if (!held) return true
  return String(held.name || '').replace(/^minecraft:/, '') === expected
}

function selectionChangesHeldItem(taskType) {
  return ['inventory_select', 'inventory_select_tool', 'inventory_select_weapon',
    'inventory_equip_best', 'inventory_eat'].includes(String(taskType || ''))
}

module.exports = { createAuthorityChannel, heldItemMatches, selectionChangesHeldItem }
