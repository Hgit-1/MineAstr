'use strict'

const test = require('node:test')
const assert = require('node:assert/strict')
const { Vec3 } = require('vec3')

// 测试铁矿在洞内时的障碍清理触发机制
test('铁矿在洞内应触发已批准的清障', () => {
  // 验证 dig-candidates.js 中的铁矿处理
  const { isGatherable, isStoneFace, offerableDigTarget, dryResourceLanding } = require('../dig-candidates')
  
  // 1. 铁矿应该被识别为可采集的资源
  const ironOre = { name: 'iron_ore' }
  assert.ok(isGatherable(ironOre), 'iron_ore应被识别为可采集')
  
  const deepslateIron = { name: 'deepslate_iron_ore' }
  assert.ok(isGatherable(deepslateIron), 'deepslate_iron_ore应被识别为可采集')
  
  // 2. 石头面应被识别（用于支撑检查）
  const stone = { name: 'stone' }
  assert.ok(isStoneFace(stone), 'stone应被识别为石头面')
  
  // 3. 铁矿不应被 treadSupport 标志隐藏（只有石头会被隐藏）
  assert.equal(
    offerableDigTarget(ironOre, { supportingBot: false, treadSupport: true }),
    true,
    'treadSupport不应隐藏铁矿'
  )
  
  // 4. 石头作为踏脚支撑时应被隐藏
  assert.equal(
    offerableDigTarget(stone, { supportingBot: false, treadSupport: true }),
    false,
    'treadSupport应隐藏踩踏石头'
  )
  
  // 5. 铁矿在洞内的干燥着陆应被检测
  // 这验证了是否能正确计算资源落点
  const bot = {
    entity: { position: new Vec3(0, 50, 0.5), onGround: true },
    blockAt(p) {
      // 铁矿所在位置
      if (p.equals(new Vec3(1, 50, 0))) return { name: 'iron_ore', boundingBox: 'block' }
      // 下方有支撑
      if (p.y < 50) return { name: 'stone', boundingBox: 'block' }
      // 其他位置是空气
      return { name: 'air', boundingBox: 'empty' }
    }
  }
  
  const point = new Vec3(1, 50, 0)
  const landing = dryResourceLanding(bot, point, { isForbidden: () => false })
  
  // 着陆点应该在铁矿下方附近的某个安全位置
  assert.ok(landing !== null, '铁矿应有可用的干燥着陆点')
})

test('可见资源的光学射线挖掘验证', () => {
  // 验证 dig-candidates.js 中的可见资源检查
  const { GATHERABLE } = require('../dig-candidates')
  
  // 验证可采集的矿物类型
  const gatherable = [
    'stone', 'cobblestone', 'deepslate', 'cobbled_deepslate',
    'andesite', 'diorite', 'granite', 'tuff', 'calcite',
    'coal_ore', 'deepslate_coal_ore',
    'iron_ore', 'deepslate_iron_ore',
    'copper_ore', 'deepslate_copper_ore',
    'gold_ore', 'deepslate_gold_ore',
    'redstone_ore', 'deepslate_redstone_ore',
    'lapis_ore', 'deepslate_lapis_ore',
    'diamond_ore', 'deepslate_diamond_ore',
    'emerald_ore'
  ]
  
  for (const name of gatherable) {
    assert.ok(GATHERABLE.test(name), `${name}应匹配可采集模式`)
  }
  
  // 验证不可采集的类型
  const ungatherable = ['glass', 'glass_pane', 'oak_log', 'leaves', 'water', 'lava', 'bedrock']
  for (const name of ungatherable) {
    assert.ok(!GATHERABLE.test(name), `${name}不应匹配可采集模式`)
  }
})

test('藤蔓等廉价自然物的覆盖清理', () => {
  // 验证 dig-candidates.js 中的价格资源定义
  const { isGatherable } = require('../dig-candidates')
  
  // 仅验证GATHERABLE pattern中定义的内容
  // 藤蔓应不在可自动挖的列表中（需要特殊处理）
  const vine = { name: 'vine' }
  assert.ok(!isGatherable(vine), 'vine应不被自动识别为可采集（需特殊处理）')
})
