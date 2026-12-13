"""Single source of truth for the survival scheduler's budgets.

The diagnostic (docs/lock-and-ai-tradeoff.md §5) found the same handful of
numbers copied into the planner and the runner, and two of them combined to make
the iron band arithmetically unreachable: ``DRY_DESCENT_LIMIT=4`` on the mod
side times ``MAX_RELOCATIONS=2`` here. Separately, ``MAX_SURVEYS=24`` counted
*failed observations*, so a Bot standing in one 6-block pocket consumed the whole
budget without ever relocating (rounds 40, 43, 52, 54).

This module splits the numbers the same way the JS side does:

* ``SAFETY_FLOOR`` - crossing it loses the run irreversibly (health, a lost
  shaft, evidence honesty). Never raised at runtime.
* ``WORK_BUDGET`` - a historical patch sized for one observed failure. Starts
  from measured data, may be raised, and records why.

Environment overrides use ``MINEASTR_SURVIVAL_<NAME>``; absent or unusable
values fall back to the documented default. Every override is clamped to a band
so a typo cannot make the scheduler loop forever.
"""

from __future__ import annotations

import os
from typing import Any, Callable

# --------------------------------------------------------------------------
# Defaults, with the reason for the current value.
# --------------------------------------------------------------------------

# WORK BUDGET. A full run may re-plan a lot: one round dispatched 206 times.
# Never observed as a bottleneck in 30 analysed rounds, so this stays generous.
MAX_REPLANS_DEFAULT = 600  # night 2026-12-12: 160 exhausted mid-descent at ~590s (map02 replay8 ran 523 replans-worth of legs); a 1000s run legitimately replans per leg

# SAFETY FLOOR. Ten consecutive plans without verifiable progress means the
# premise of the plan is wrong; continuing only burns the server budget.
MAX_UNPRODUCTIVE_DEFAULT = 10

# WORK BUDGET, semantics changed. This used to be "24 failed observations", which
# one 6-block pocket could exhaust while standing still. It is now "24
# observations that did not enter a new 4x4x4 cell", so wandering earns budget
# back and standing still does not.
MAX_SURVEYS_DEFAULT = 24

# WORK BUDGET. A survey budget that resets whenever the Bot moves cannot bound a
# run that wanders: round 62 walked 600+ blocks, issued 237 wood surveys in 660 s
# and never tripped MAX_SURVEYS because every survey entered a new 4x4x4 cell.
# This counter is monotonic - every survey that produced no material charges it,
# however far it walked - so an unproductive search ends on a real limit instead
# of the wall clock. It resets only on verified progress.
MAX_BARREN_SURVEYS_DEFAULT = 40

# WORK BUDGET. Two blocked attempts at one site mean "relocate"; the recordings
# never retried the same face a third time.
MAX_SITE_BLOCKS_DEFAULT = 2

# WORK BUDGET. Two relocations was the other half of the unreachable-iron-band
# problem: 4 descent blocks x 1 shaft x 2 sites cannot cover y~70 -> y<=48.
# Six sites is the measured number of distinct terrain columns the recordings
# used before finding exposed stone.
MAX_RELOCATIONS_DEFAULT = 6

# WORK BUDGET. Iron probes before the planner falls back to a tunnel.
MAX_IRON_PROBES_DEFAULT = 8

# WORK BUDGET, semantics changed. This used to be "total cave_enter failures
# before a blind tunnel", so a single unsafe or unreachable mouth (a real result:
# the entrance existed but could not be walked into) burned the whole cave
# budget and the route fell through to a hand-dug shaft. It now counts only
# *consecutive "no mouth anywhere"* results. A mouth that was seen but could not
# be entered is evidence about one entrance, not about the area, so the route
# relocates and tries another mouth. Three consecutive empty areas is the
# measured point at which surface scouting stopped finding openings.
#
# LOWERED TO 2 (2026-12-04). A cave is an accelerator, not a prerequisite: there
# is no evidence it is faster than digging, and three separate measurements say
# the third scan is not worth paying for.
#
#   * The offline audit in docs/cave-recall.md replayed every `cave_enter` that
#     still has its save (rounds 082-097, 19 attempts, 11 distinct
#     walk-reachable mouths). The deployed detector accepted 0 of them; the fixed
#     one accepts 2. That is 18% mouth-level recall, i.e. roughly five scans per
#     real hit - and the fixed detector has not been run in a live round yet.
#   * History holds zero rounds that entered a cave and came back with iron. The
#     best shaft round (72) reached an iron pickaxe in 295.94 s with the descent
#     itself costing only 17 s.
#   * A cave scan is not the cheap option it was assumed to be. The recorded
#     spread is 0.5-17 s normally, but round 089 had one attempt block for
#     362.88 s, and the round ended on that clock.
#
# Two scans plus the relocation walk they need is ~25 s (`CAVE_SEARCH_SECONDS`),
# which is a bounded price for a 1-in-5 chance. The third scan is not: by then
# the known-good path is already cheaper. The third attempt is still reachable
# through `CAVE_ENTRY_RETRIES`, but only for `mouth_unsafe`/`entry_failed` -
# i.e. when a mouth was *seen* and the area is therefore not empty.
CAVE_SEARCHES_BEFORE_TUNNEL_DEFAULT = 2

# WORK BUDGET. Extra mouth attempts allowed *after* the absence budget is spent
# when the failures were "the mouth was seen but unsafe/unreachable". Those
# results are evidence about one entrance, not about the area, so the route
# relocates and tries another mouth instead of digging.
#
# One, not two. The measured policy is "at most two genuine mouths; a third only
# when a mouth was actually seen" (docs/cave-recall.md §4.4-4.5). With
# `CAVE_SEARCHES_BEFORE_TUNNEL=2` that is a hard total of three attempts, and a
# fourth is exactly the spend the audit says is not worth it: 18% mouth-level
# recall, zero historical iron from caves, and round 089's 362.88 s outlier.
# Keeping two retries would have made "give up after the third" false in the one
# sequence that reaches it (no_mouth -> mouth_unsafe -> no_mouth).
CAVE_ENTRY_RETRIES_DEFAULT = 1

# WORK BUDGET. Total wall clock the whole run may spend on cave searching.
#
# Round 89 spent 365 s of a 900 s budget on nine `no_mouth` scans in three
# bursts of three, and the clock - not the mine - ended the round. The attempt
# count alone cannot bound the search, because a single attempt can block for
# minutes: its measured attempt #6 lasted 362.88 s, which is 14.5x this whole
# budget, so the clock has to be checked between attempts as well as after them.
#
# The offline recall audit (`tools/cave_recall.py`, rounds 082-097) measured
# what a scan is worth: 10 of the 18 logged attempts had a walk-reachable mouth
# inside the searched disc, and the detector accepted none of them before the
# porch/ceiling fix. After the fix the same replay accepts 2 and introduces no
# false positive. A real search that works is also short: the recordings that
# entered a cave walked 8-14 blocks and were inside in under 20 s.
#
# 25 s is kept: it is enough for the three-sector sweep at the measured cost of
# a *non-blocking* scan (0.5-17 s each) and short enough that a broken scan
# cannot eat the descent's time. The real bug was never this number - it was
# that an over-long attempt was invisible to the clock.
CAVE_SEARCH_SECONDS_DEFAULT = 25

# WORK BUDGET. Upper bound the mod itself reports for a soil-staircase descent
# (`0 <= depth <= 6` in the receipt gate). Derived from the mod's own limit so a
# raised descent budget is not silently ignored here.
MAX_REPORTED_DEPTH_DEFAULT = 40

# --------------------------------------------------------------------------
# Exploration leg (the "walk farther" patch)
#
# Measured baseline: 364 real `survey_terrain` dispatches across the 25 rounds in
# `ml/dataset/dataset.json`. Median displacement 7.7 blocks, p90 12.9, maximum
# 14.5, and **no survey above 16 blocks at all**. A quarter of them (26.6%)
# moved less than one block. 54.7% of all measured walking happened inside these
# 5-15 block shuttles, so the walk distance - not the search - bounded how much
# terrain one survey could see.
#
# These two numbers are a WORK BUDGET, not a safety floor. They can only make a
# survey *longer* on ground the navigator already calls safe (`standPositionState`
# == 'valid', no liquid, no lava, at most a one-block step, forbidden cells
# respected). Raising them cannot authorise a drop, a swim or a forbidden cell.
# --------------------------------------------------------------------------

# Mod-side default minimum leg for one survey, in blocks. The mod reads this
# from its own policy (navigation-policy.js `DEFAULT_EXPLORE_LEG.minDistance`)
# and an operator can override it with MINEASTR_EXPLORE_MIN_LEG; the value here
# is what the *planner* budgets time for, so the two must agree.
EXPLORE_LEG_BLOCKS_DEFAULT = 24

# Wall-clock budget for one survey at that leg length. A 24-block leg at 4.3
# blocks/s walking plus a 1.6 detour factor and a 3 s margin is ~12 s; the
# budget is 3x that because a survey also stops to look, and re-plans around
# chunk boundaries. This is still a work budget: safety is enforced by the
# navigator per cell, never by the clock.
SURVEY_SECONDS_DEFAULT = 60

SAFETY_FLOOR = {
    "MAX_UNPRODUCTIVE": MAX_UNPRODUCTIVE_DEFAULT,
}

WORK_BUDGET = {
    "MAX_REPLANS": MAX_REPLANS_DEFAULT,
    "MAX_SURVEYS": MAX_SURVEYS_DEFAULT,
    "MAX_BARREN_SURVEYS": MAX_BARREN_SURVEYS_DEFAULT,
    "MAX_SITE_BLOCKS": MAX_SITE_BLOCKS_DEFAULT,
    "MAX_RELOCATIONS": MAX_RELOCATIONS_DEFAULT,
    "MAX_IRON_PROBES": MAX_IRON_PROBES_DEFAULT,
    "CAVE_SEARCHES_BEFORE_TUNNEL": CAVE_SEARCHES_BEFORE_TUNNEL_DEFAULT,
    "CAVE_ENTRY_RETRIES": CAVE_ENTRY_RETRIES_DEFAULT,
    "CAVE_SEARCH_SECONDS": CAVE_SEARCH_SECONDS_DEFAULT,
    "MAX_REPORTED_DEPTH": MAX_REPORTED_DEPTH_DEFAULT,
    "EXPLORE_LEG_BLOCKS": EXPLORE_LEG_BLOCKS_DEFAULT,
    "SURVEY_SECONDS": SURVEY_SECONDS_DEFAULT,
}

# Every work budget gets a band. The lower bound is the point below which the
# scheduler would give up before the recordings did; the upper bound is where a
# run has already spent its wall clock.
BANDS: dict[str, tuple[int, int]] = {
    "MAX_REPLANS": (16, 4096),
    "MAX_SURVEYS": (4, 512),
    "MAX_BARREN_SURVEYS": (8, 512),
    "MAX_SITE_BLOCKS": (1, 16),
    "MAX_RELOCATIONS": (2, 64),
    "MAX_IRON_PROBES": (1, 64),
    "CAVE_SEARCHES_BEFORE_TUNNEL": (1, 16),
    "CAVE_ENTRY_RETRIES": (0, 12),
    # 10 s cannot walk to one mouth and look in; 300 s is more than the whole
    # round's remaining budget after the stone tier.
    "CAVE_SEARCH_SECONDS": (10, 300),
    "MAX_REPORTED_DEPTH": (6, 320),
    # Below 8 blocks the survey is the old 5-15 block shuffle again; above 48 it
    # is a different kind of run (a trek, not a survey) and the wall clock wins.
    "EXPLORE_LEG_BLOCKS": (8, 48),
    # 15 s cannot walk a 24-block leg; 300 s is already a whole iron descent.
    "SURVEY_SECONDS": (15, 300),
}


def _read(name: str, default: int) -> int:
    band = BANDS.get(name)
    raw = os.environ.get(f"MINEASTR_SURVIVAL_{name}")
    try:
        parsed = int(str(raw), 10)
    except (TypeError, ValueError):
        return default
    if band is None:
        return parsed
    return max(band[0], min(band[1], parsed))


class SurvivalLimits:
    """The resolved budgets for one runner.

    Reading through the object (instead of module constants) means a test or an
    operator can widen one budget without monkeypatching the module, and the
    values are snapshotted at construction so a mid-run env change cannot move a
    threshold under a live plan.
    """

    def __init__(self, **overrides: Any):
        self._values: dict[str, int] = {}
        for name, default in {**SAFETY_FLOOR, **WORK_BUDGET}.items():
            self._values[name] = _read(name, default)
        for name, value in overrides.items():
            if name not in self._values:
                continue
            band = BANDS.get(name)
            try:
                parsed = int(value)
            except (TypeError, ValueError):
                continue
            self._values[name] = max(band[0], min(band[1], parsed)) if band else parsed

    # Attribute access keeps the call sites readable: limits.MAX_SURVEYS.
    def __getattr__(self, name: str) -> int:
        try:
            return self._values[name]
        except KeyError as error:  # pragma: no cover - defensive
            raise AttributeError(name) from error

    def as_dict(self) -> dict[str, int]:
        return dict(self._values)

    def with_(self, **overrides: Any) -> "SurvivalLimits":
        clone = SurvivalLimits.__new__(SurvivalLimits)
        clone._values = dict(self._values)
        for name, value in overrides.items():
            if name not in clone._values:
                continue
            band = BANDS.get(name)
            try:
                parsed = int(value)
            except (TypeError, ValueError):
                continue
            clone._values[name] = max(band[0], min(band[1], parsed)) if band else parsed
        return clone


def default_limits() -> SurvivalLimits:
    return SurvivalLimits()


def survey_counts_as_new_cell(previous: Any, current: Any) -> bool:
    """True when `current` left the 4x4x4 cell that held `previous`.

    A survey only refreshes the budget when it actually moved to a new cell.
    `previous`/`current` are ``{"x": .., "y": .., "z": ..}`` (or None).
    """
    if not isinstance(current, dict):
        return False
    try:
        cell = tuple(int(current[axis]) >> 2 for axis in ("x", "y", "z"))
    except (KeyError, TypeError, ValueError):
        return False
    if not isinstance(previous, dict):
        return True
    try:
        before = tuple(int(previous[axis]) >> 2 for axis in ("x", "y", "z"))
    except (KeyError, TypeError, ValueError):
        return True
    return cell != before
