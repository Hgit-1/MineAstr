'use strict'

const { Vec3 } = require('vec3')
const { structureVetoAt } = require('./structure-veto')

// These materials transmit a view, not a click and not a player. In
// particular minecraft-data's `transparent` flag is *light* propagation:
// stairs, doors and many other opaque shapes have that flag as well.
const SEE_THROUGH = /^(?:air|cave_air|void_air|water|bubble_column|(?:tinted_|[a-z_]+_stained_)?glass(?:_pane)?|ice|frosted_ice|slime_block|honey_block)$/
const FULL = [[0, 0, 0, 1, 1, 1]]
const NATURAL_COVER = new Set(['vine', 'glow_lichen'])
const T = 1 / 16
const ATTACHED_FACES = { west: [0,0,0,T,1,1], east: [1-T,0,0,1,1,1], north: [0,0,0,1,1,T],
  south: [0,0,1-T,1,1,1], up: [0,1-T,0,1,1,1], down: [0,0,0,1,T,1] }

// prismarine-block exposes COLLISION boxes, not vanilla selection outlines.
// A vine has no collision, but the one-pixel sheet on its attached face
// intercepts the crosshair. Never treat an unknown selectable decoration as air.
function selectionBoxes(block) {
  const name = String(block.name || '').replace(/^minecraft:/, '')
  if (/^(?:air|cave_air|void_air|water|bubble_column)$/.test(name)) return []
  if (NATURAL_COVER.has(name)) {
    const props = block.getProperties?.() || {}
    const boxes = Object.keys(ATTACHED_FACES).filter(side => props[side] === true).map(side => ATTACHED_FACES[side])
    return boxes.length ? boxes : FULL
  }
  return block.shapes?.length ? block.shapes : FULL
}

// prismarine-world skips absent columns in a raycast. Reject the resulting
// sighting if a crossed column is unknown; don't require chunks *past* the hit.
function loadedSight(bot, from, end) {
  let x = Math.floor(from.x / 16), z = Math.floor(from.z / 16)
  const lastX = Math.floor(end.x / 16), lastZ = Math.floor(end.z / 16)
  const dx = end.x - from.x, dz = end.z - from.z, sx = Math.sign(dx), sz = Math.sign(dz)
  const tx = dx ? 16 / Math.abs(dx) : Infinity, tz = dz ? 16 / Math.abs(dz) : Infinity
  let ax = dx ? ((x + (sx > 0 ? 1 : 0)) * 16 - from.x) / dx : Infinity
  let az = dz ? ((z + (sz > 0 ? 1 : 0)) * 16 - from.z) / dz : Infinity
  for (;;) {
    if (!(bot.world.getColumn ? bot.world.getColumn(x, z) : bot.blockAt(new Vec3(x * 16, Math.floor(from.y), z * 16), false))) return false
    if (x === lastX && z === lastZ) return true
    if (x === lastX || z !== lastZ && az < ax) { z += sz; az += tz }
    else if (z === lastZ || ax < az) { x += sx; ax += tx }
    else { x += sx; z += sz; ax += tx; az += tz }
  }
}

// Use the game's state-specific boxes for opaque partial blocks. A ray above
// a bottom slab passes; one through its solid half (or a double slab) stops.
function shapeRay(bot, from, direction, range, physical, skip = null) {
  if (typeof bot.world?.raycast !== 'function') return null
  const hit = bot.world.raycast(from, direction, range, (block, iter) => {
    const name = String(block.name || '').replace(/^minecraft:/, '')
    if (skip?.equals(block.position) || !physical && (SEE_THROUGH.test(name) || NATURAL_COVER.has(name))) return false
    const boxes = physical ? selectionBoxes(block) : name === 'lava' || name === 'powder_snow' ? FULL
      : block.shapes ?? (block.boundingBox === 'empty' ? [] : FULL)
    if (!boxes.length) return false
    let contact
    if (block.position.equals(from.floored())) {
      // Prismarine's intersection is with an infinite line. In the empty
      // half of a slab it can return a surface *behind* the eyes. Keep only
      // forward contacts; starting inside solid material occludes at once.
      const local = from.minus(block.position)
      for (const box of boxes) {
        if (local.x > box[0] && local.x < box[3] && local.y > box[1] && local.y < box[4]
            && local.z > box[2] && local.z < box[5]) { contact = { pos: from, face: iter.block.face }; break }
        const h = iter.intersect([box], block.position)
        if (h && h.pos.minus(from).dot(direction) >= 0 && (!contact || from.distanceTo(h.pos) < from.distanceTo(contact.pos))) contact = h
      }
    } else contact = iter.intersect(boxes, block.position)
    if (!contact || contact.pos.distanceTo(from) > range + 1e-6) return false
    block.intersect = contact.pos
    block.face = contact.face
    return true
  })
  if (!hit?.position) return null
  // A block-face point on a negative ray can floor to the preceding column.
  const end = hit.intersect ? hit.intersect.plus(direction.scaled(1e-6)) : hit.position.offset(.5, .5, .5)
  return loadedSight(bot, from, end) ? hit : null
}

function opticalHit(bot, from, direction, range) { return shapeRay(bot, from, direction, range, false) }

function eyePosition(bot) {
  return bot.entity.position.offset(0, bot.entity.eyeHeight || 1.62, 0)
}

function opticalPointVisible(bot, eye, point) {
  if (!loadedSight(bot, eye, point)) return false
  const ray = point.minus(eye), d = ray.norm()
  if (d < 1e-6) return true
  const hit = opticalHit(bot, eye, ray.scaled(1 / d), d)
  return !hit || hit.position.equals(point.floored())
}

// The view of a cube is not limited to its centre. A small exposed corner
// beside a stair can be an approach cue even when a centre-directed dig
// would hit the stair. Every accepted sample is an actual optical first hit.
const FACE_SAMPLES = [[.5, .5, .5]]
for (const x of [.1, .9]) for (const y of [.1, .9]) for (const z of [.1, .9]) FACE_SAMPLES.push([x, y, z])
function opticalTarget(bot, p, range, eye = eyePosition(bot)) {
  if (eye.distanceTo(p.offset(.5, .5, .5)) > range + 1) return null
  for (const [x, y, z] of FACE_SAMPLES) {
    const ray = p.offset(x, y, z).minus(eye), d = ray.norm()
    if (d < 1e-6 || d > range) continue
    const hit = opticalHit(bot, eye, ray.scaled(1 / d), d)
    if (hit?.position.equals(p)) return hit
  }
  return null
}

// Find a genuine first hit, not just a clear centre line. As a last resort
// offer ONE attached layer to clear, only if that exact ray would then hit
// the named resource. A pane behind a vine is never permission to cut either.
//
// Return format (normalized): { hit: Block|null, cover: Block|null, aim: Vec3 }
// - hit: direct physical contact with target
// - cover: removable natural cover (vine/glow_lichen) blocking target
// - aim: contact point sampled for the successful ray
// Returns null if target unreachable or not loaded.
function digAccess(bot, p, reach = 4.25, eye = eyePosition(bot), allowCover = false) {
  if (!bot.world?.raycast || eye.distanceTo(p.offset(.5,.5,.5)) > reach + 1) return null
  const target = bot.blockAt(p, false)
  if (!target || !loadedSight(bot, eye, p.offset(.5,.5,.5))) return null
  let cover = null
  let directHit = null
  const samples = NATURAL_COVER.has(target.name) ? selectionBoxes(target).map(b =>
    [(b[0]+b[3])/2, (b[1]+b[4])/2, (b[2]+b[5])/2]).concat(FACE_SAMPLES) : FACE_SAMPLES
  for (const [x,y,z] of samples) {
    const aim = p.offset(x,y,z), ray = aim.minus(eye), d = ray.norm()
    if (d < 1e-6) continue
    const dir = ray.scaled(1 / d), hit = shapeRay(bot, eye, dir, Math.min(reach,d), true)
    if (hit?.position.equals(p)) {
      directHit = { hit, aim }
      break  // Found direct hit, can return immediately
    }
    if (!cover && allowCover && hit && NATURAL_COVER.has(hit.name)
        && hit.position.manhattanDistanceTo(p) === 1
        && shapeRay(bot, eye, dir, Math.min(reach,d), true, hit.position)?.position.equals(p)) {
      cover = hit
    }
  }
  // Return normalized result: direct hit if found, else report cover if found, else null
  if (directHit) return { hit: directHit.hit, cover: null, aim: directHit.aim }
  if (cover) return { hit: null, cover, aim: null }
  return null
}
function physicalTarget(bot, p, reach = 4.25, eye = eyePosition(bot)) {
  const access = digAccess(bot, p, reach, eye, false)
  return access?.hit || null
}

function verifiedContact(bot, p, point, face) {
  if (!point || ![point.x, point.y, point.z].every(Number.isFinite) || !Number.isInteger(face) || face < 0 || face > 5) return null
  const eye = eyePosition(bot), ray = point.minus(eye), d = ray.norm()
  if (!(d > .001 && d <= 4.25 + 1e-6) || !loadedSight(bot, eye, p.offset(.5,.5,.5))) return null
  const hit = shapeRay(bot, eye, ray.scaled(1 / d), Math.min(4.25, d + .015), true)
  return hit?.position.equals(p) && hit.face === face && hit.intersect?.distanceTo(point) < .025 ? hit : null
}

// Task planning and execution must agree on which one-layer approaches are
// actionable. A cover rejected here must never be advertised as mineable.
function resourceDigAccess(bot, p, options, eye = eyePosition(bot), allowCover = true) {
  const access = digAccess(bot, p, 4.25, eye, allowCover)
  if (access?.cover) {
    const cover = access.cover, at = cover.position
    if (options.isForbidden?.(at) || options.protectedAt?.(at) || options.treadSupportAt?.(at)
        || options.canBreak?.(cover) === false || structureVetoAt(at, options)
        || cover.getProperties?.().waterlogged === true) return null
  }
  return access
}

module.exports = { opticalHit, opticalTarget, loadedSight, eyePosition, opticalPointVisible, physicalTarget, digAccess, resourceDigAccess, verifiedContact, NATURAL_COVER }
