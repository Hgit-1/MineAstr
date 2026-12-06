"""Extract PVE decision samples from the real NeoForge client logs.

What the logs actually contain (verified against ``run/logs/*.log.gz``):

* ``combat_started target=<mob> id=<n> distance=<d>`` -- the rule picked a melee
  target.
* ``autonomous_retreat threat=<mob> reason=<low_health|dangerous_target>``.
* ``combat_error <msg>``.
* death lines from the integrated server, e.g. ``AstrBot was slain by Zombie``.
* ``navigation_watchdog_triggered`` lines carrying a full environment snapshot
  (position, ``in_water``, ``in_lava``, ``on_ground``) -- the only place the logs
  ever expose terrain state.
* task start/end lines, so "was the bot mid-task" is observable.

What they do **not** contain: health, food, inventory, armour, per-tick entity
lists, or damage amounts.  Those features therefore stay masked out (mask bit 0)
for every real sample.  They are never guessed from a later line, because that
would be future information.

That leaves a deliberately thin real feature set: target flavour, target
distance, whether any target is in the rule's never-engage list, water, cave
depth, and task activity.  The report says so instead of papering over it.

Usage:
    ml/.venv/bin/python ml/pve/extract_real.py --logs ../auto-survival-mod/run/logs \
        --out ml/pve/data/real.json
"""

from __future__ import annotations

import argparse
import glob
import gzip
import json
import re
import sys
from pathlib import Path
from typing import Dict, Iterable, List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import spec  # noqa: E402

CLOCK_RE = re.compile(r"^\[(\d{1,2})(\d{1,2})月(\d{4}) (\d{2}):(\d{2}):(\d{2})\.(\d{3})\]")
LAUNCH_RE = re.compile(r"ModLauncher running: args")
ENGAGE_RE = re.compile(r"开始自主防卫：target=([a-z_]+) id=(-?\d+) distance=([0-9.]+)")
RETREAT_RE = re.compile(r"自主撤退：threat=([a-z_]+) reason=([a-z_]+)")
COMBAT_ERROR_RE = re.compile(r"自主防卫失败")
DEATH_RE = re.compile(r"^\[[^\]]*\]\s*\[[^\]]*\]\s*\[net\.minecraft\.server\.MinecraftServer/\]: (\w+) (?:was slain by|was shot by|was blown up by|was killed by|drowned|burned to death|hit the ground too hard|fell from a high place|withered away|starved to death|died|went up in flames|tried to swim in lava)")
BOT_NAME_RE = re.compile(r"玩家名已同步为 (\w+)")
WATCHDOG_RE = re.compile(r"寻路看门狗触发：.*?position=\{\"x\":(-?[0-9.]+),\"y\":(-?[0-9.]+),\"z\":(-?[0-9.]+)\}.*?server=\{(.*)$")
TASK_START_RE = re.compile(r"任务开始：id=\S+ type=(\w+)")
TASK_END_RE = re.compile(r"任务结束：id=(\S+) type=(\w+) state=(\w+)")

# A combat burst logs `combat_started` roughly once per second while the target
# stays alive.  Consecutive starts closer than this are the same episode.
EPISODE_GAP_SECONDS = 4.0
# The task's requested look-ahead: what happened in the following 3 seconds.
WINDOW_SECONDS = 3.0
# A death this close after the decision belongs to the same outcome.
DEATH_GRACE_SECONDS = 6.0


def parse_clock(line: str) -> Optional[float]:
    match = CLOCK_RE.match(line)
    if not match:
        return None
    _, _, _, hour, minute, second, milli = match.groups()
    return int(hour) * 3600 + int(minute) * 60 + int(second) + int(milli) / 1000.0


def open_log(path: str):
    if path.endswith(".gz"):
        return gzip.open(path, "rt", encoding="utf-8", errors="replace")
    return open(path, "rt", encoding="utf-8", errors="replace")


def environment_from(blob: str) -> dict:
    """Terrain flags from a watchdog ``server={...}`` fragment."""
    env = {}
    for key in ("in_water", "in_lava", "on_ground", "swimming"):
        match = re.search(rf'"{key}":(true|false)', blob)
        if match:
            env[key] = match.group(1) == "true"
    return env


class LogTimeline:
    """Ordered view of the events we care about inside one client log."""

    def __init__(self, path: str, world_id: str):
        self.path = path
        self.world_id = world_id
        self.engagements: List[dict] = []
        self.retreats: List[dict] = []
        self.deaths: List[dict] = []
        self.errors: List[dict] = []
        self.env: List[dict] = []
        self.tasks: List[dict] = []
        self.bot_names = set()

    def parse(self, lines: Iterable[str]) -> None:
        active_tasks: Dict[str, str] = {}
        for line in lines:
            clock = parse_clock(line)
            if clock is None:
                continue
            name_match = BOT_NAME_RE.search(line)
            if name_match:
                self.bot_names.add(name_match.group(1))
            engage = ENGAGE_RE.search(line)
            if engage:
                self.engagements.append({
                    "t": clock, "name": engage.group(1),
                    "id": int(engage.group(2)), "distance": float(engage.group(3)),
                })
                continue
            retreat = RETREAT_RE.search(line)
            if retreat:
                self.retreats.append({"t": clock, "name": retreat.group(1), "reason": retreat.group(2)})
                continue
            if COMBAT_ERROR_RE.search(line):
                self.errors.append({"t": clock})
                continue
            death = DEATH_RE.search(line)
            if death:
                self.deaths.append({"t": clock, "player": death.group(1), "cause": death.group(0).split("]: ")[-1]})
                continue
            watchdog = WATCHDOG_RE.search(line)
            if watchdog:
                env = environment_from(watchdog.group(4))
                env["t"] = clock
                env["x"] = float(watchdog.group(1))
                env["y"] = float(watchdog.group(2))
                env["z"] = float(watchdog.group(3))
                self.env.append(env)
                continue
            start = TASK_START_RE.search(line)
            if start:
                # Task ids are unique per dispatch; we only need "busy" state.
                active_tasks["*"] = start.group(1)
                self.tasks.append({"t": clock, "state": "start", "type": start.group(1)})
                continue
            end = TASK_END_RE.search(line)
            if end:
                active_tasks.pop(end.group(1), None)
                active_tasks.pop("*", None)
                self.tasks.append({"t": clock, "state": "end", "type": end.group(2), "result": end.group(3)})
        # A log that never announced a bot name still refers to AstrBot by default.
        if not self.bot_names:
            self.bot_names.add("AstrBot")

    def bot_deaths(self) -> List[dict]:
        return [d for d in self.deaths if d["player"] in self.bot_names]

    def env_at(self, when: float, tolerance: float = 20.0) -> dict:
        best = None
        for entry in self.env:
            delta = when - entry["t"]
            if delta < -tolerance:
                break
            if -tolerance <= delta <= tolerance and (best is None or abs(delta) < abs(when - best["t"])):
                best = entry
        return best or {}

    def task_at(self, when: float, tolerance: float = 20.0) -> Optional[str]:
        current = None
        for entry in self.tasks:
            if entry["t"] > when:
                break
            current = entry
        if current is None or when - current["t"] > tolerance:
            return None
        return current["type"] if current["state"] == "start" else None


def samples_from_timeline(timeline: LogTimeline) -> List[dict]:
    events = sorted(
        [("engage", e) for e in timeline.engagements]
        + [("retreat", r) for r in timeline.retreats]
        + [("death", d) for d in timeline.bot_deaths()],
        key=lambda pair: pair[1]["t"],
    )
    samples = []
    last_episode = None
    for kind, event in events:
        if kind == "death":
            continue
        if kind == "retreat":
            # A retreat that is not part of a running episode is still a real
            # decision point: the bot saw a threat and chose to disengage.
            if last_episode is not None and event["t"] - last_episode <= EPISODE_GAP_SECONDS:
                continue
            samples.append(build_sample(timeline, event["t"], event["name"], None, forced_action="retreat"))
            last_episode = event["t"]
            continue
        if last_episode is not None and event["t"] - last_episode <= EPISODE_GAP_SECONDS:
            continue
        last_episode = event["t"]
        samples.append(build_sample(timeline, event["t"], event["name"], event["distance"]))
    return samples


def build_sample(timeline: LogTimeline, when: float, target: str,
                 distance: Optional[float], forced_action: Optional[str] = None) -> dict:
    window_end = when + WINDOW_SECONDS
    grace_end = when + DEATH_GRACE_SECONDS

    retreated = forced_action == "retreat" or any(when <= r["t"] <= window_end for r in timeline.retreats)
    died = any(when <= d["t"] <= grace_end for d in timeline.bot_deaths())
    kept_fighting = any(when < e["t"] <= window_end for e in timeline.engagements)

    if retreated:
        action = "retreat"
    elif kept_fighting:
        action = "attack"
    else:
        action = "keep_working"
    outcome = "death" if died else "none"

    env = timeline.env_at(when)
    task = timeline.task_at(when)
    in_water = bool(env.get("in_water"))
    y = env.get("y")

    values = {}
    known = set()
    # --- observable from the combat_started / retreat line itself ----------
    buckets = spec.mob_buckets(target)
    for name, value in buckets.items():
        values[name] = value
        known.add(name)
    values["target_never_engage"] = 1.0 if spec.is_never_engage(target) else 0.0
    known.add("target_never_engage")
    if distance is None:
        # A retreat line reports the escape target, not the mob distance, so the
        # distance is unknown rather than inferred from unrelated coordinates.
        pass
    else:
        values["target_distance"] = spec.clip01(1.0 - min(distance, 6.0) / 6.0)
        values["threat_closeness"] = spec.clip01(1.0 - min(distance, 12.0) / 12.0)
        known.update({"target_distance", "threat_closeness"})
    # --- observable from a nearby watchdog snapshot ------------------------
    if env:
        values["in_water"] = 1.0 if in_water else 0.0
        values["in_lava"] = 1.0 if env.get("in_lava") else 0.0
        values["on_ground"] = 1.0 if env.get("on_ground") else 0.0
        known.update({"in_water", "in_lava", "on_ground"})
        if y is not None:
            values["in_cave"] = 1.0 if y < 56 else 0.0
            known.add("in_cave")
    # --- observable from the task stream -----------------------------------
    values["task_active"] = 1.0 if task else 0.0
    known.add("task_active")
    if task:
        values["task_is_digging"] = 1.0 if task in ("dig_block", "mine_descent", "soil_staircase") else 0.0
        known.add("task_is_digging")
    else:
        values["task_is_digging"] = 0.0
        known.add("task_is_digging")

    vector, mask, problems = spec.build_vector(values, known)
    return {
        "source": "real",
        "world_id": timeline.world_id,
        "log": Path(timeline.path).name,
        "t": round(when, 3),
        "target": target,
        "action": action,
        "outcome": outcome,
        "expected_damage": 0.0 if outcome != "death" else 1.0,
        "expected_damage_known": 1 if outcome != "none" else 0,
        # The log never records a damage number, so the regression target is only
        # "did it die" and is flagged as such. Evaluation keeps it separate.
        "features": vector,
        "mask": mask,
        "known_features": sorted(known),
        "problems": problems,
    }


def world_id_for(path: str) -> str:
    """One client log = one launched world session, so it is the split unit.

    The real world UUID is not in the logs (the save directory name is, but the
    directory does not appear in the log lines we parse).  Using the log file
    keeps the split honest: no decision from the same session can land in two
    splits, which is the property that matters for leakage.
    """
    return Path(path).name.replace(".log.gz", "").replace(".log", "")


def run(logs_dir: str) -> dict:
    paths = sorted(glob.glob(str(Path(logs_dir) / "*.log.gz")))
    latest = Path(logs_dir) / "latest.log"
    if latest.exists():
        paths.append(str(latest))
    timelines = []
    for path in paths:
        timeline = LogTimeline(path, world_id_for(path))
        with open_log(path) as handle:
            timeline.parse(handle)
        if timeline.engagements or timeline.retreats:
            timelines.append(timeline)

    samples = []
    for timeline in timelines:
        samples.extend(samples_from_timeline(timeline))

    counts = {}
    for sample in samples:
        counts[sample["action"]] = counts.get(sample["action"], 0) + 1
    deaths = sum(1 for sample in samples if sample["outcome"] == "death")
    return {
        "source": "real",
        "logs_scanned": len(paths),
        "logs_with_combat": len(timelines),
        "worlds": len({s["world_id"] for s in samples}),
        "samples": samples,
        "summary": {
            "samples": len(samples),
            "by_action": counts,
            "deaths": deaths,
            "observable_features": sorted({name for s in samples for name in s["known_features"]}),
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--logs", default="../auto-survival-mod/run/logs")
    parser.add_argument("--out", default="ml/pve/data/real.json")
    args = parser.parse_args()
    root = Path(__file__).resolve().parent.parent.parent
    logs_dir = args.logs if Path(args.logs).is_absolute() else str((root / args.logs).resolve())
    out = Path(args.out) if Path(args.out).is_absolute() else root / args.out
    result = run(logs_dir)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(result["summary"], ensure_ascii=False, indent=2))
    print(f"wrote {out} ({out.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
