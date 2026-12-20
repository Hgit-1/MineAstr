'use strict'

// Sample actual movement independently of pathfinder's progress reports.
async function follow (bot, name, distance, seconds, { movements, goal, forbidden, wait, report, now = Date.now }) {
  const path = bot.pathfinder
  const previous = path.movements
  const normalizedDimension = value => String(value || '').replace(/^minecraft:/, '')
  const dimension = normalizedDimension(bot.game.dimension)
  const deadline = now() + seconds * 1000
  const stats = { losses: 0, recoveries: 0, replans: 0, recovery_ms: 0 }
  let tracked = null
  // Losing sight clears the path, but does not mean the bot reached its
  // stop radius. Resume an interrupted approach until it actually does.
  let approaching = false
  let missing = null
  let sample = bot.entity.position.clone()
  let lastMove = now()
  let retries = 0
  let phase = ''
  const error = message => Object.assign(new Error(message), { followMetrics: { ...stats } })
  const tell = message => {
    if (phase !== message) report(message)
    phase = message
  }
  const pause = () => {
    if (tracked) path.setGoal(null)
    tracked = null
  }
  path.setMovements(movements)
  try {
    while (now() < deadline) {
      const player = bot.players[name]
      const entity = player?.entity
      if (normalizedDimension(bot.game.dimension) !== dimension || (entity?.dimension && normalizedDimension(entity.dimension) !== dimension)) {
        throw error('跟随结束：维度已改变')
      }
      if (!entity?.position || entity.isValid === false) {
        pause()
        if (missing == null) { missing = now(); stats.losses++ }
        tell('暂时失去目标，等待重新出现')
        if (now() - missing >= 5000) throw error(player ? '目标长时间不可见或已跨维度' : '目标已离线')
      } else {
        if (missing != null) {
          stats.recoveries++
          stats.recovery_ms += now() - missing
          missing = null
        }
        if (forbidden(entity.position)) throw error('跟随路径不安全：目标进入禁区')
        const gap = bot.entity.position.distanceTo(entity.position)
        if (gap <= distance + (approaching ? 0.35 : 1.5)) {
          pause()
          approaching = false
          retries = 0
          tell('已到达跟随距离，等待目标移动')
        } else {
          if (tracked !== entity) {
            approaching = true
            tracked = entity
            path.setGoal(goal(entity, distance), true)
            sample = bot.entity.position.clone()
            lastMove = now()
            tell('正在跟随')
          } else if (sample.distanceTo(bot.entity.position) >= 0.6) {
            sample = bot.entity.position.clone()
            lastMove = now()
            retries = 0
            tell('正在跟随')
          } else if (now() - lastMove >= 2500 + retries * 1000) {
            if (retries >= 3) throw error('目标当前不可达，已停止跟随')
            retries++
            stats.replans++
            tell('暂时追不上，重新寻路')
            lastMove = now()
            path.setGoal(goal(entity, distance), true)
          }
        }
      }
      await wait(Math.max(1, Math.min(250, deadline - now())))
    }
    // Recheck positions at the deadline rather than assuming the previous
    // sample is still correct. The target can cross the threshold in 250 ms.
    const target = bot.players[name]?.entity
    if (normalizedDimension(bot.game.dimension) !== dimension ||
        (target?.dimension && normalizedDimension(target.dimension) !== dimension)) {
      throw error('跟随结束：维度已改变')
    }
    if (!target?.position || target.isValid === false ||
        bot.entity.position.distanceTo(target.position) > distance + (approaching ? 0.35 : 1.5)) {
      throw error('跟随时间已到，尚未追上目标')
    }
    if (forbidden(target.position)) throw error('跟随路径不安全：目标进入禁区')
    return stats
  } finally {
    path.setGoal(null)
    if (previous) path.setMovements(previous)
  }
}

module.exports = { follow }
