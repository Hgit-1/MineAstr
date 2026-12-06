'use strict'

// Vanilla ServerGamePacketListenerImpl.detectRateSpam charges every command
// packet (ServerboundChatCommandPacket) and every chat message 20 ticks of
// "spam debt", decays exactly one tick per *server* tick, and disconnects above
// 200. The Mod's server-authority channel travels over chat commands, so those
// requests share the same counter as chat tasks, join commands and combat
// weapon selection.
//
// The first version decayed by wall-clock time at a nominal 20 TPS. That is
// only honest while the integrated server keeps up. run/logs contains
// "Can't keep up! Is the server overloaded? Running 3853ms or 77 ticks behind"
// followed within seconds by "Kicked for spamming", because the client believed
// 20 ticks of debt had decayed while the server had ticked only a handful of
// times. Phantom decay is the kick.
//
// The budget therefore decays only by ticks the server actually reports. When
// no tick counter is available at all (an older Mod build), it falls back to
// the slowest plausible wall-clock rate rather than the nominal one.
const DEBT_PER_COMMAND = 20
const DEBT_LIMIT = 200
const SERVER_TICK_MS = 50
// Fallback decay rate when the server tick is unknown: half of nominal, so a
// lagging server cannot be outpaced by assumption.
const CONSERVATIVE_TICK_MS = 2 * SERVER_TICK_MS
// A tick sample older than this means the counter went silent; the wall clock
// fallback takes over instead of freezing the channel forever.
const STALE_TICK_MS = 4_000

class CommandBudget {
  constructor(options = {}) {
    this.debtPerCommand = options.debtPerCommand ?? DEBT_PER_COMMAND
    this.limit = options.limit ?? DEBT_LIMIT
    this.tickMs = options.tickMs ?? CONSERVATIVE_TICK_MS
    this.reserve = options.reserve ?? 40
    this.now = options.now || Date.now
    // Returns the server's tick counter, or a non-finite value when unknown.
    this.serverTick = options.serverTick || null
    this.sleep = options.sleep || (ms => new Promise(resolve => setTimeout(resolve, ms)))
    this.debt = 0
    this.updatedAt = this.now()
    this.tick = null
    this.tickAt = 0
    this.sent = 0
    this.waited = 0
    this.lastSource = 'none'
  }

  readTick() {
    if (typeof this.serverTick !== 'function') return null
    let tick
    try { tick = this.serverTick() } catch (_) { return null }
    return Number.isFinite(tick) ? Math.floor(tick) : null
  }

  // Only real elapsed server ticks decay debt. Wall-clock time is used solely
  // when the tick counter is missing or has gone silent.
  decay(now = this.now()) {
    const tick = this.readTick()
    if (tick != null) {
      if (this.tick == null || tick < this.tick) {
        // First sample, or the counter restarted with the server: no decay is
        // assumed for the gap.
        this.tick = tick
        this.tickAt = now
        this.updatedAt = now
        this.lastSource = 'server'
        return this.debt
      }
      const delta = tick - this.tick
      if (delta > 0) {
        this.tick = tick
        this.tickAt = now
        this.updatedAt = now
        this.debt = Math.max(0, this.debt - delta)
      }
      this.lastSource = 'server'
      if (now - this.tickAt <= STALE_TICK_MS) return this.debt
      // The server stopped reporting ticks; treat that as a stalled server and
      // decay nothing rather than inventing progress.
      return this.debt
    }
    const delta = Math.max(0, now - this.updatedAt)
    const ticks = Math.floor(delta / this.tickMs)
    if (ticks > 0) {
      this.debt = Math.max(0, this.debt - ticks)
      this.updatedAt += ticks * this.tickMs
    }
    this.lastSource = 'wall-clock'
    return this.debt
  }

  reset() {
    this.debt = 0
    this.updatedAt = this.now()
    this.tick = null
    this.tickAt = 0
  }

  // Milliseconds to wait before one more command still fits the budget.
  waitFor(now = this.now()) {
    const debt = this.decay(now)
    const headroom = this.limit - this.reserve - this.debtPerCommand
    if (debt <= headroom) return 0
    return Math.ceil((debt - headroom) * this.tickMs)
  }

  // Waits until the command fits, then charges it. Never lets the modelled
  // debt exceed limit - reserve, so this channel cannot produce a kick.
  async acquire(assertActive) {
    for (;;) {
      assertActive?.()
      const wait = this.waitFor()
      if (wait === 0) {
        this.debt += this.debtPerCommand
        this.sent += 1
        return
      }
      this.waited += wait
      await this.sleep(Math.min(wait, 250))
    }
  }

  status() {
    return { debt: this.debt, limit: this.limit, reserve: this.reserve,
      decay_source: this.lastSource, sent: this.sent, waited_ms: this.waited }
  }
}

module.exports = { CommandBudget, DEBT_LIMIT, DEBT_PER_COMMAND, SERVER_TICK_MS, CONSERVATIVE_TICK_MS, STALE_TICK_MS }
