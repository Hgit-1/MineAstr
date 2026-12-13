'use strict'

const ALWAYS_HOSTILE = new Set([
  'blaze', 'bogged', 'breeze', 'cave_spider', 'drowned', 'elder_guardian', 'endermite',
  'evoker', 'guardian', 'hoglin', 'husk', 'magma_cube', 'phantom', 'piglin_brute',
  'pillager', 'ravager', 'shulker', 'silverfish', 'skeleton', 'slime', 'stray', 'vex',
  'vindicator', 'witch', 'wither_skeleton', 'zoglin', 'zombie', 'zombie_villager'
])

// These entities are hostile or can become hostile, but initiating melee against
// them is more dangerous than disengaging. Neutral mobs are also kept here so the
// Agent never starts a fight merely because minecraft-data labels the category hostile.
const NEVER_AUTO_ENGAGE = new Set([
  'bee', 'creeper', 'ender_dragon', 'enderman', 'ghast', 'goat', 'iron_golem',
  'piglin', 'polar_bear', 'spider', 'trader_llama', 'warden', 'wither',
  'wolf', 'zombified_piglin'
])

const RETREAT_ON_SIGHT = new Set(['creeper', 'ender_dragon', 'warden', 'wither'])

function normalizedEntityName(entity) {
  return String(entity?.name || entity?.mobType || '').toLowerCase().replace(/^minecraft:/, '')
}

function registryEntity(bot, entity) {
  const id = Number(entity?.entityType)
  return Number.isInteger(id) ? bot?.registry?.entities?.[id] : null
}

function isAttackableHostile(bot, entity) {
  if (!entity?.position || entity === bot?.entity || entity.type === 'player' || entity.username) return false
  const name = normalizedEntityName(entity)
  if (!name || NEVER_AUTO_ENGAGE.has(name)) return false
  if (ALWAYS_HOSTILE.has(name)) return true
  const registered = registryEntity(bot, entity)
  return String(registered?.category || '').toLowerCase() === 'hostile mobs'
}

function isRetreatThreat(entity) {
  return RETREAT_ON_SIGHT.has(normalizedEntityName(entity))
}

function distanceToBot(bot, entity) {
  try { return Number(entity.position.distanceTo(bot.entity.position)) } catch (_) { return Infinity }
}

function selectCombatTarget(bot, options = {}) {
  return selectCombatTargets(bot, options)[0] || null
}

// Same filter as ``selectCombatTarget`` but returns the full ordered list.  The
// advisor may re-order these; it can never add to them, because that is the
// rule's decision about what is legal to hit.
function selectCombatTargets(bot, options = {}) {
  const radius = finiteNumber(options.radius, 6)
  const forbidden = typeof options.isForbidden === 'function' ? options.isForbidden : () => false
  return Object.values(bot?.entities || {})
    .filter(entity => isAttackableHostile(bot, entity) && !forbidden(entity.position))
    .map(entity => ({ entity, distance: distanceToBot(bot, entity) }))
    .filter(candidate => candidate.distance <= radius)
    .sort((left, right) => left.distance - right.distance)
}

function selectRetreatThreat(bot, options = {}) {
  const radius = finiteNumber(options.radius, 8)
  return Object.values(bot?.entities || {})
    .filter(entity => entity?.position && isRetreatThreat(entity))
    .map(entity => ({ entity, distance: distanceToBot(bot, entity) }))
    .filter(candidate => candidate.distance <= radius)
    .sort((left, right) => left.distance - right.distance)[0] || null
}

function weaponScore(item) {
  const name = String(item?.name || '').toLowerCase().replace(/^minecraft:/, '')
  if (!name) return 0
  const material = name.includes('netherite') ? 50 : name.includes('diamond') ? 40
    : name.includes('iron') ? 30 : name.includes('stone') ? 20
      : name.includes('golden') ? 12 : name.includes('wooden') ? 10 : 5
  if (/(?:^|_)(?:sword|katana|saber|rapier)$/.test(name)) return 100 + material
  if (/(?:^|_)(?:mace|trident)$/.test(name)) return 90 + material
  if (/(?:^|_)(?:axe|battleaxe|warhammer)$/.test(name)) return 75 + material
  return 0
}

function selectBestWeapon(bot) {
  return (bot?.inventory?.items?.() || [])
    .map(item => ({ item, score: weaponScore(item) }))
    .filter(candidate => candidate.score > 0)
    .sort((left, right) => right.score - left.score)[0]?.item || null
}

function createCombatController(bot, options = {}) {
  const enabled = options.enabled !== false
  const radius = finiteNumber(options.radius, 6)
  const attackRange = Math.min(radius, finiteNumber(options.attackRange, 3.1))
  const minimumHealth = finiteNumber(options.minimumHealth, 10)
  const attackCooldownMilliseconds = finiteNumber(options.attackCooldownMilliseconds, 650)
  const tickMilliseconds = finiteNumber(options.tickMilliseconds, 200)
  const emit = typeof options.emit === 'function' ? options.emit : () => {}
  const selectWeapon = typeof options.selectWeapon === 'function' ? options.selectWeapon : null
  const shouldPause = typeof options.shouldPause === 'function' ? options.shouldPause : () => false
  const onDanger = typeof options.onDanger === 'function' ? options.onDanger : () => {}
  // Advisory layer.  ``options.policy`` is injectable for tests; when it is not
  // supplied the controller builds one lazily from ``MINEASTR_COMBAT_MODEL``.
  // Nothing is loaded while that variable is unset: ``resolvePolicy`` is only
  // called on the first tick that reaches the advisory gate.
  const policy = options.policy || null
  const policyFactory = options.policyFactory
    || (() => require('./policy-combat'))
  const envEnabled = options.policyEnv === undefined
    ? (process.env.MINEASTR_COMBAT_MODEL || '')
    : options.policyEnv
  let advisor = policy
  let advisorResolved = Boolean(policy)
  const shouldRetreatAdvisory = typeof options.shouldRetreatAdvisory === 'function'
    ? options.shouldRetreatAdvisory
    : () => false
  let timer = null
  let busy = false
  let currentTarget = null
  let lastAttackAt = 0
  let attacks = 0
  let dangerEvents = 0
  let lastDanger = null
  let lastError = null
  let lastAdvice = null

  function resolvePolicy() {
    if (advisorResolved) return advisor
    // Cheap gate first: an unset/negative switch must not even require() the
    // module, so a disabled deployment pays nothing and the test can prove it.
    const text = String(envEnabled ?? '').trim().toLowerCase()
    if (!text || ['0', 'false', 'no', 'off', 'disabled'].includes(text)) {
      advisorResolved = true
      advisor = null
      return null
    }
    advisorResolved = true
    try {
      const module = policyFactory()
      advisor = module?.parseEnabled?.(envEnabled) ? module.createCombatPolicy({}) : null
    } catch (_) {
      advisor = null
    }
    return advisor
  }

  function disengage(reason) {
    if (currentTarget) emit({ type: 'combat_ended', target: currentTarget, reason })
    currentTarget = null
  }

  function requestRetreat(candidate, reason, now) {
    dangerEvents += 1
    lastDanger = {
      id: candidate.entity.id,
      name: normalizedEntityName(candidate.entity),
      reason,
      distance: round(candidate.distance),
      time_ms: now
    }
    onDanger(candidate.entity, reason)
  }

  // A compact, client-visible snapshot for the advisor.  Everything here is
  // already in hand: vitals, position, the rendered entity list, the held item
  // and damage we have taken.  Nothing is looked up from the world or a cache.
  function combatContext(candidates) {
    const position = bot.entity.position
    const fluid = bot.entity.isInWater ? 'water' : bot.entity.isInLava ? 'lava' : null
    const hostiles = Object.values(bot.entities || {})
      .filter(entity => entity?.position && entity !== bot.entity && entity.id !== bot.entity.id
        && (isAttackableHostile(bot, entity) || isRetreatThreat(entity)))
      .map(entity => ({ name: normalizedEntityName(entity), distance: distanceToBot(bot, entity) }))
    const held = bot.heldItem || null
    return {
      health: Number(bot.health),
      food: Number(bot.food),
      hostiles,
      target: candidates[0] ? targetContext(candidates[0]) : null,
      // The weapon actually in hand, not the best one in the bag: that is what
      // the next swing will use, and reading it costs nothing.
      weapon: held
        ? { score: weaponScore(held), durability: durabilityRatio(held) }
        : null,
      inWater: fluid === 'water',
      inLava: fluid === 'lava',
      onGround: bot.entity.onGround !== false,
      inCave: Number(position.y) < 56,
      task: {
        active: Boolean(options.taskActive && options.taskActive()),
        digging: Boolean(options.taskDigging && options.taskDigging())
      },
      damage: typeof options.damageSnapshot === 'function' ? options.damageSnapshot() : undefined
    }
  }

  function consultPolicy(advisor, candidates, now) {
    lastAdvice = { action: null, fallback: 'not_consulted', time_ms: now }
    try {
      const context = combatContext(candidates)
      const advice = advisor.advise(context)
      lastAdvice = {
        action: advice.action,
        fallback: advice.fallback,
        detail: advice.detail,
        damage: advice.damage === null ? null : round(advice.damage),
        time_ms: now
      }
      emit({
        type: 'combat_policy_advice',
        action: advice.action,
        fallback: advice.fallback,
        detail: advice.detail,
        targets: candidates.length
      })
      if (!advice.action) return { action: null, ranked: null }
      // Re-order only the rule's own candidates.  A bad permutation is ignored.
      const ranking = advisor.rank(context, candidates)
      const ranked = ranking.fallback ? candidates : ranking.order.map(index => candidates[index])
      return { action: advice.action, ranked }
    } catch (error) {
      const detail = String(error?.message || error).replace(/[\r\n\t]+/g, ' ').slice(0, 160)
      lastAdvice = { action: null, fallback: 'advisor_error', detail, time_ms: now }
      emit({ type: 'combat_policy_advice', action: null, fallback: 'advisor_error', detail })
      return { action: null, ranked: null }
    }
  }

  async function tick(now = Date.now()) {
    if (!enabled || busy || !bot?.entity?.position || shouldPause()) return false
    const retreat = selectRetreatThreat(bot, { radius })
    if (retreat) {
      disengage('dangerous_target')
      requestRetreat(retreat, 'dangerous_target', now)
      return false
    }
    const targetOptions = { radius, isForbidden: options.isForbidden }
    const liveAdvisor = resolvePolicy()
    // Ranking only matters when the advisor is live; otherwise keep the rule's
    // nearest-first choice and skip the extra entity scan entirely.
    let candidates = []
    if (liveAdvisor && liveAdvisor.enabled) candidates = selectCombatTargets(bot, targetOptions).slice(0, 4)
    const candidate = candidates.length ? candidates[0] : selectCombatTarget(bot, targetOptions)
    if (!candidate) {
      disengage('target_gone')
      return false
    }
    // --- hard safety floor, checked before anything learned --------------
    if (Number(bot.health) <= minimumHealth) {
      disengage('low_health')
      requestRetreat(candidate, 'low_health', now)
      return false
    }
    if (shouldRetreatAdvisory()) {
      disengage('hard_rule')
      requestRetreat(candidate, 'hard_rule', now)
      return false
    }
    // Hard environmental floor for the advisory path only: fighting while
    // swimming or standing in lava is never advised, and no model output can
    // re-enable it.  Gated on the advisor being live so that turning the model
    // off reproduces the previous rule behaviour exactly.
    if (liveAdvisor?.enabled && (bot.entity?.isInLava || bot.entity?.isInWater)) {
      disengage('hazard')
      requestRetreat(candidate, bot.entity?.isInLava ? 'lava' : 'water', now)
      return false
    }
    // --- advisory layer --------------------------------------------------
    // Reached only with a rule-approved target and health above the floor.
    // It can order targets or ask to disengage; it cannot loosen the floor.
    let chosen = candidate
    if (liveAdvisor && liveAdvisor.enabled) {
      const advice = consultPolicy(liveAdvisor, candidates, now)
      if (advice.action === 'retreat') {
        disengage('policy_retreat')
        requestRetreat(candidate, 'policy_retreat', now)
        return false
      }
      if (advice.action === 'keep_working') {
        disengage('policy_hold')
        return false
      }
      if (advice.action === 'attack' && advice.ranked && advice.ranked.length) chosen = advice.ranked[0]
    }
    const target = chosen.entity
    const targetName = normalizedEntityName(target)
    if (!currentTarget || currentTarget.id !== target.id) {
      currentTarget = { id: target.id, name: targetName }
      emit({ type: 'combat_started', target: currentTarget, distance: round(chosen.distance) })
    }
    if (chosen.distance > attackRange || now - lastAttackAt < attackCooldownMilliseconds) return false

    busy = true
    try {
      let weapon = null
      let authoritativeWeapon = null
      if (selectWeapon) {
        authoritativeWeapon = await selectWeapon()
      }
      if (!authoritativeWeapon) {
        weapon = selectBestWeapon(bot)
        if (weapon && bot.heldItem?.type !== weapon.type) {
          try { await bot.equip(weapon, 'hand') } catch (_) {}
        }
      }
      const liveTarget = bot.entities?.[target.id]
      if (!liveTarget?.position || distanceToBot(bot, liveTarget) > attackRange) return false
      const aimHeight = Math.max(0.5, Math.min(2, Number(liveTarget.height) || 1.6)) * 0.6
      await bot.lookAt(liveTarget.position.offset(0, aimHeight, 0), true)
      bot.attack(liveTarget, true)
      lastAttackAt = now
      attacks += 1
      emit({
        type: 'combat_attack', target: currentTarget,
        weapon: authoritativeWeapon?.item_id || authoritativeWeapon?.id || weapon?.name || null,
        weapon_authority: authoritativeWeapon ? 'minecraft_server' : 'mineflayer', attack_count: attacks
      })
      return true
    } catch (error) {
      lastError = String(error?.message || error || 'unknown error').replace(/[\r\n\t]+/g, ' ').slice(0, 200)
      emit({ type: 'combat_error', target: currentTarget, error: lastError })
      return false
    } finally {
      busy = false
    }
  }

  return {
    start() {
      if (!enabled || timer) return
      timer = setInterval(() => void tick(), tickMilliseconds)
      timer.unref?.()
    },
    stop(reason = 'stopped') {
      if (timer) clearInterval(timer)
      timer = null
      disengage(reason)
    },
    tick,
    status() {
      return {
        enabled,
        state: currentTarget ? 'engaged' : 'idle',
        target: currentTarget,
        radius,
        attack_range: attackRange,
        minimum_health: minimumHealth,
        attack_cooldown_ms: attackCooldownMilliseconds,
        attacks,
        danger_events: dangerEvents,
        last_danger: lastDanger,
        last_attack_at_ms: lastAttackAt || null,
        last_error: lastError,
        policy: advisor ? { enabled: advisor.enabled, last_advice: lastAdvice } : null
      }
    }
  }
}

function targetContext(candidate) {
  const entity = candidate?.entity || {}
  return {
    name: normalizedEntityName(entity),
    distance: candidate?.distance,
    hp: entity.health,
    maxHp: entity.maxHealth
  }
}

function durabilityRatio(item) {
  const max = Number(item?.maxDurability)
  if (!Number.isFinite(max) || max <= 0) return undefined
  const used = Number(item?.durabilityUsed)
  if (!Number.isFinite(used)) return 1
  return Math.max(0, Math.min(1, 1 - used / max))
}

function finiteNumber(value, fallback) {
  const parsed = Number(value)
  return Number.isFinite(parsed) && parsed > 0 ? parsed : fallback
}

function round(value) {
  return Math.round(Number(value) * 100) / 100
}

async function fightDragon(bot, options) {
  const minHealth = Math.max(8, options.minimumHealth || 0)
  const limit = Date.now() + 240_000
  let weapon = ''
  let lastSeen = Date.now()
  async function select(item) {
    if (weapon !== item) {
      await options.equip(item)
      weapon = item
    }
  }
  const visible = (entity, radius) => entity?.position && distanceToBot(bot, entity) <= radius
    && !options.isForbidden(entity.position) && options.clearSight(bot, entity.position.offset(0, .45, 0))
  while (Date.now() < limit) {
    options.assertActive()
    if (options.dimension() !== 'minecraft:the_end') throw new Error('Bot 已离开末地')
    if (bot.health <= minHealth) throw new Error('生命值低于末地战斗下限，请重新补给')
    const entities = Object.values(bot.entities || {})
    const byDistance = (a, b) => distanceToBot(bot, a) - distanceToBot(bot, b)
    const crystal = entities.filter(e => normalizedEntityName(e) === 'end_crystal' && visible(e, 55)).sort(byDistance)[0]
    const dragon = entities.find(e => normalizedEntityName(e) === 'ender_dragon')
    if (!dragon && Date.now() - lastSeen > 12000) return { operation: 'dragon_fight', dragon_visible: false }
    if (dragon) lastSeen = Date.now()
    const breath = entities.some(e => normalizedEntityName(e) === 'area_effect_cloud' && distanceToBot(bot, e) < 4)
    if (breath) {
      bot.setControlState('back', true)
      try { await options.delay(850) } finally { bot.setControlState('back', false) }
      continue
    }
    // Vanilla's dragon is multipart; the head is the first server entity ID
    // after the parent. Use melee only when a tracked, reachable head is present.
    const head = dragon && bot.entities[dragon.id + 1]
    if (head && ['ender_dragon_part', 'dragon_part'].includes(normalizedEntityName(head)) && visible(head, 3)) {
      if (options.inventoryDegraded) await options.serverAuthority('inventory_select_weapon', {})
      else {
        const melee = selectBestWeapon(bot)
        if (melee) await bot.equip(melee, 'hand')
      }
      weapon = ''
      await bot.lookAt(head.position.offset(0, .45, 0), true)
      options.assertActive()
      bot.attack(head)
      await options.delay(650)
      continue
    }
    const target = crystal || (visible(dragon, 54) ? dragon : null)
    if (target && (!crystal || distanceToBot(bot, crystal) >= 9)) {
      await select('bow')
      const range = distanceToBot(bot, target)
      await bot.lookAt(target.position.offset(0, .45 + .0018 * range * range, 0), true)
      options.assertActive()
      bot.activateItem()
      try { await options.delay(1080) } finally { bot.deactivateItem() }
      options.assertActive()
    } else await options.delay(300)
  }
  throw new Error('末影龙战斗超过单次预算')
}

module.exports = {
  fightDragon,
  normalizedEntityName,
  ALWAYS_HOSTILE,
  NEVER_AUTO_ENGAGE,
  createCombatController,
  isAttackableHostile,
  isRetreatThreat,
  selectBestWeapon,
  selectCombatTarget,
  selectCombatTargets,
  selectRetreatThreat,
  weaponScore
}
