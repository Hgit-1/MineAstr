'use strict'

const test = require('node:test'), assert = require('node:assert/strict')
const { Vec3 } = require('vec3')
const { passagePreview, routeToCaveFrontier } = require('../cave-frontier')
const point = (x, z) => new Vec3(x, 64, z)
const cells = list => new Map(list.map(p => [p.toString(), p]))

test('lookahead prefers the actual exit lane over overlapping room views', () => {
  const from = point(0, 0), north = point(0, -1), east = point(1, 0)
  const room = cells([from, east, point(2, 0), point(3, 0), point(4, 0),
    ...[1, 2, 3, 4].map(x => point(x, 1)), north, point(0, -2), point(0, -3)])
  const clear = (_a, b) => room.has(b.toString())
  assert.deepEqual(passagePreview(from, east, clear, () => true), { length: 4, passage: false })
  assert.deepEqual(passagePreview(from, north, clear, () => true), { length: 3, passage: true })
  assert.deepEqual(passagePreview(from, north, clear, p => !p.equals(point(0, -2))), { length: 1, passage: false })
})

test('occupied loop takes one step to its fork instead of reversing seven breadcrumbs', () => {
  const fork = point(0, 0), target = point(0, -1), finish = point(0, 1)
  const spine = [fork, ...[1, 2, 3].map(x => point(x, 0)), ...[3, 2, 1, 0].map(x => point(x, 1))]
  const occupied = cells(spine), junctions = new Map([[fork.toString(), cells([target])]])
  const route = (canTraverse, canResume = () => true) => routeToCaveFrontier(finish, occupied, junctions, canTraverse, canResume)
  assert.equal(spine.length - 1, 7)
  assert.deepEqual(route(() => true), [fork])
  // All side crossings were vetoed/changed, including the last step to the closest fork.
  assert.deepEqual(route((a, b) => a.z === b.z || a.x === 3), spine.slice(0, -1).reverse())
  assert.deepEqual(route(() => true, () => false), [])
  assert.equal(occupied.has(target.toString()), false, 'a remembered fork does not authorize unoccupied cells')
})

test('prefers a closer viable branch and avoids a stale opening', () => {
  const from = point(0, 0), near = point(1, 0), far = point(2, 0), nearExit = point(1, -1), farExit = point(2, -1)
  const occupied = cells([from, near, far]), junctions = new Map([[near.toString(), cells([nearExit])], [far.toString(), cells([farExit])]])
  assert.deepEqual(routeToCaveFrontier(from, occupied, junctions, () => true, () => true), [near])
  assert.deepEqual(routeToCaveFrontier(from, occupied, junctions, () => true, (_a, b) => b.equals(farExit)), [near, far])
})
