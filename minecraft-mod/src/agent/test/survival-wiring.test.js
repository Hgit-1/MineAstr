'use strict'

// The stair/cave exit fallback needs a real cutter. A unit test injects
// `options.digSoil` directly, so it can pass while production leaves the
// field undefined and the verified ascent is skipped; that is exactly how
// rounds 23-28 ended on "来路已改变". This guard reads the dispatcher source
// and fails when an exit action is missing from the digSoil allowlist.

const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const test = require('node:test')

const source = fs.readFileSync(path.resolve(__dirname, '..', 'index.js'), 'utf8')

function digSoilTypes() {
  const match = source.match(/digSoil:\s*\[([^\]]+)\]\.includes\(type\)/)
  assert.ok(match, 'the survival dispatcher must gate digSoil on an explicit type list')
  return [...match[1].matchAll(/'([a-z_]+)'/g)].map(m => m[1])
}

test('the survival dispatcher gives every terrain action a real cutter', () => {
  const types = digSoilTypes()
  // soil_staircase mines the staircase, mine_descent deepens it, explore digs
  // out of a stuck cell, and both exits need the cutter for the verified
  // upward fallback when a recorded foothold is gone.
  for (const required of ['soil_staircase', 'mine_descent', 'stair_exit', 'cave_exit']) {
    assert.ok(types.includes(required), `${required} must be allowed to cut, found ${types.join(',')}`)
  }
})

test('every survival action that can trigger the ascent fallback has digSoil', () => {
  const actions = fs.readFileSync(path.resolve(__dirname, '..', 'survival-actions.js'), 'utf8')
  const types = digSoilTypes()
  // `options.digSoil &&` guards the emergency ascent in returnAlong; find the
  // call sites and confirm their action type is wired.
  const guarded = [...actions.matchAll(/type === '([a-z_]+)' && options\.digSoil/g)].map(m => m[1])
  assert.ok(guarded.length > 0, 'returnAlong must keep an explicit action-type guard')
  for (const type of new Set(guarded)) {
    assert.ok(types.includes(type), `${type} guards an ascent behind options.digSoil but never receives it`)
  }
})

test('the break guard protects doors but still allows cobblestone next to a table', () => {
  const source = fs.readFileSync(path.resolve(__dirname, '..', 'index.js'), 'utf8')
  const guard = source.match(/const PROTECTED_OPENABLE = (.+)/)
  assert.ok(guard, 'the break guard must name the openable pattern it protects')
  // A crafting table is reported openable by the server; treating it as
  // protected blocked every nearby cut and stalled the stone chain in round 33.
  assert.ok(/door/.test(guard[1]), 'doors stay protected')
  assert.ok(!/crafting_table/.test(guard[1]), 'a crafting table is not a structure to protect')
})

test('a surface door never vetoes digging deep underground', () => {
  const source = fs.readFileSync(path.resolve(__dirname, '..', 'index.js'), 'utf8')
  const guard = source.match(/entry\?\.openable[\s\S]{0,400}?Math\.abs\(Number\(entry\.y\) - Number\(origin\.y\)\) <= (\d+)/)
  assert.ok(guard, 'the near-door guard must bound its vertical reach')
  // Round 46: a door 4 blocks above the Bot also protected the stone in a shaft
  // at y=58, so the dry descent could never cut and iron was unreachable.
  assert.ok(Number(guard[1]) <= 1, `the door guard is far too tall: +-${guard[1]} blocks`)
})
