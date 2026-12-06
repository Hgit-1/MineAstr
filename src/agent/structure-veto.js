'use strict'

// Single source of truth for "may the Bot cut this cell?".
//
// The diagnostic (docs/lock-and-ai-tradeoff.md, item #8) found the same
// threshold copied into five places:
//
//   index.js:300           automaticNavigationBreakAllowed
//   index.js:1382          survival place_block authority path
//   index.js:1398          protectedAt passed to every survival action
//   human-actions.js:132   place_block
//   human-actions.js:225   dig_block
//
// All five computed `Number(known?.structure_confidence) >= 80`. Because the
// number was duplicated, the server-side test could define 85 as a *valid*
// strong structure while the client treated the same 85 as a permanent ban -
// the only real cross-language lock in the repository. One function, one
// configurable threshold, one place to test.

const DEFAULT_STRUCTURE_VETO_THRESHOLD = 80

function vetoThreshold(options = {}) {
  const configured = Number(options.structureVetoThreshold ?? process.env.MINEASTR_STRUCTURE_VETO)
  if (!Number.isFinite(configured)) return DEFAULT_STRUCTURE_VETO_THRESHOLD
  // Below 50 an ordinary cave would be vetoed again; above 100 nothing is, and
  // the Bot loses protection for real buildings. Clamp to the useful band.
  return Math.max(50, Math.min(100, Math.round(configured)))
}

// `awarenessAt` is the server's per-cell view; it may be absent (offline, a
// reconnecting session, a unit test), in which case only `protected` can veto.
function structureConfidenceAt(awarenessAt, point) {
  if (typeof awarenessAt !== 'function' || !point) return null
  const known = awarenessAt(point)
  const confidence = Number(known?.structure_confidence)
  return { known, confidence: Number.isFinite(confidence) ? confidence : 0 }
}

// The same veto for a caller that already holds the server's view of the cell
// (the collision overlay and the local structure estimator do). Keeping it here
// means the configured threshold is resolved in exactly one place even when an
// operator sets MINEASTR_STRUCTURE_VETO: a fixed 80 in a second copy made the
// pathfinder plan a cut that the break guard then refused.
function structureVetoKnown(known, options = {}) {
  if (!known) return null
  if (known.protected) return { clause: 'protected', known }
  const confidence = Number(known.structure_confidence)
  if (!Number.isFinite(confidence)) return null
  const threshold = vetoThreshold(options)
  if (confidence >= threshold) return { clause: 'structure', known, confidence, threshold }
  return null
}

// The one veto. Returns the clause that refused the cell, or null when the cut
// is allowed. Callers only need the boolean, but naming the clause is what made
// round 45-48 diagnosable ("can_break:structure:stone:85"), so keep it.
function structureVetoAt(point, options = {}) {
  const { known } = structureConfidenceAt(options.awarenessAt, point) || {}
  return structureVetoKnown(known, options)
}

function structureVeto(point, options = {}) {
  return structureVetoAt(point, options) !== null
}

module.exports = {
  DEFAULT_STRUCTURE_VETO_THRESHOLD,
  structureConfidenceAt,
  structureVeto,
  structureVetoAt,
  structureVetoKnown,
  vetoThreshold
}
