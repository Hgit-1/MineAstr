"""Persistent scheduler for opt-in singleplayer survival runs."""
import asyncio
import json
import os
import time
import uuid
from pathlib import Path
from typing import Any

try:
    from astrbot.api import logger
except ModuleNotFoundError as exc:
    if exc.name != "astrbot":
        raise
    # The standalone Minecraft acceptance drivers run without an AstrBot host.
    import logging
    logger = logging.getLogger(__name__)

from . import cave_pickup_proof, iron_policy, mining_probe, survival_planner

from .task_graph import COORDINATE_ACTIONS, MILESTONES, PlanError, evaluate, observed_targets, parse_plan

STATE_PATH = Path("data/plugin_data/astrbot_plugin_mineastr/survival/runs.json")
GOAL_TITLE = "击败末影龙并返回主世界"
GOAL = {"kind": "milestone", "mark": "returned_home"}
TERMINAL = {"stopped", "completed"}
LIVE_TASK = {"running", "waiting_for_connection", "suspended"}
# Every budget below lives in survival_limits.py, where each one is labelled as
# either a SAFETY FLOOR (never raised) or a WORK BUDGET (configurable, with the
# reason for its current value). The module-level names are kept as the
# *defaults* so existing imports keep working; the runner reads its own
# `self.limits` snapshot so one run cannot move thresholds under a live plan.
from .survival_limits import (  # noqa: E402  (kept after the constants for diff locality)
    CAVE_SEARCHES_BEFORE_TUNNEL_DEFAULT as CAVE_SEARCHES_BEFORE_TUNNEL,
    MAX_IRON_PROBES_DEFAULT as MAX_IRON_PROBES,
    MAX_RELOCATIONS_DEFAULT as MAX_RELOCATIONS,
    MAX_REPLANS_DEFAULT as MAX_REPLANS,
    MAX_SITE_BLOCKS_DEFAULT as MAX_SITE_BLOCKS,
    MAX_SURVEYS_DEFAULT as MAX_SURVEYS,
    MAX_UNPRODUCTIVE_DEFAULT as MAX_UNPRODUCTIVE,
    SurvivalLimits,
    survey_counts_as_new_cell,
)
LOCAL_MINING_NODES = frozenset({"starter_break_log", "tools_break_cobblestone", "tools_break_raw_iron", "tools_break_coal"}) | frozenset(
    f"tools_break_{wood}_log" for wood in survival_planner.STARTER_WOODS)
# A dig the server refuses because of *the cell* will be refused again for ever:
# the block is the support of the Bot or of a recorded tread, or it is inside a
# forbidden region. Round 80 sent one of these twice ("不能挖掉原路台阶的支撑方块",
# t=390.88 and t=409.48) and each refusal bought a full replan. These markers are
# final for the site, so the first refusal already blocks it and records it.
PERMANENT_DIG_VETO = ("支撑方块", "禁区", "受保护", "不允许破坏",
                      "support", "protected", "forbidden")
# A descent or cave that reports these must retreat along the recorded route
# rather than try another cut from a worse position. `depth_limit` is a site
# failure, not a hazard, but it still ends the descent immediately.
TERRAIN_HAZARD_STOPS = frozenset({"low_health", "liquid_ahead", "steep_drop",
                                  "lava_near", "water_near", "hostile_near", "evacuate"})
TERRAIN_SITE_STOPS = frozenset({"depth_limit", "sand_below", "no_safe_cut", "liquid_at_tread",
                                "probe_exhausted", "natural_passage", "tool_missing"})
# How many times an *interrupted* (not stopped) descent may be resumed in place
# before the route gives up and walks out. Two covers a slow server plus one
# reconnect; more than that means the shaft itself is the problem.
SHAFT_RESUME_LIMIT = 3
# A spare-pickaxe node that cannot be crafted is a material gap, not a transient
# failure: retrying it only re-dispatches the same impossible craft. Round 91
# spent 160 s exactly this way. Two blocked attempts stop the rule for the run.
SPARE_TOOL_FAILURE_LIMIT = 2
# Health tiers copied from the recordings: enter a cave only near full, stop
# mining under half, take the recorded exit under 8/20.
CAVE_ENTER_HEALTH = 16
CAVE_STOP_HEALTH = 12
CAVE_LEAVE_HEALTH = 8
RUN_SECONDS = 8 * 3600
ACTIVE_INTERVAL = 0.25
WAITING_INTERVAL = 2.0
CONTROL_PENDING = {"stopping", "pausing", "finishing", "recovering"}
# Opt-in: let the model pick one atomic skill (id + params) when local rules
# cannot produce a starter, or after repeated local failures. Off by default;
# when off the planner never calls the model and behaves exactly as before.
# Five-state survival AI mode replaces this single switch:
#   off -> never call the model; skill -> only _choose_skill;
#   graph -> only _choose_graph; code -> only _choose_code;
#   auto -> skill, then graph, then code (in that order).
# _plugin_config() (injected by main.py via attribute) may supply the mode;
# the runner itself has no config handle, so env is the only live source here
# and a missing/invalid value defaults to "auto".
AI_SKILL_SELECT = os.environ.get("MINEASTR_AI_SKILL_SELECT", "0") == "1"
SURVIVAL_AI_MODES = ("off", "skill", "graph", "code", "auto", "remote", "operator")
AI_GRAPH_MAX_CALLS = int(os.environ.get("MINEASTR_AI_GRAPH_MAX_CALLS", "12"))
AI_CODE_MAX_CALLS = int(os.environ.get("MINEASTR_AI_CODE_MAX_CALLS", "8"))
# Remote reasoning models routinely need >75s for a full graph; the old
# 75s cap timed out exactly when the (slower, correct) answer arrived.
AI_GRAPH_TIMEOUT = float(os.environ.get("MINEASTR_AI_GRAPH_TIMEOUT", "180"))
AI_CODE_TIMEOUT = float(os.environ.get("MINEASTR_AI_CODE_TIMEOUT", "60"))


def survival_ai_mode():
    """Resolve the five-state AI mode at call time (tests monkeypatch env).

    Precedence: MINEASTR_SURVIVAL_AI_MODE -> MINEASTR_AI_SKILL_SELECT
    (present in env: "1"->skill else off) -> injected plugin config
    (``_plugin_config()`` supplied by main.py) -> module default "auto".
    ``os.environ.get(..., None)`` distinguishes unset from explicit "0",
    which the legacy ``AI_SKILL_SELECT`` default ("0") cannot.
    """
    raw = os.environ.get("MINEASTR_SURVIVAL_AI_MODE")
    if raw is not None:
        mode = str(raw).strip().lower()
        return mode if mode in SURVIVAL_AI_MODES else "auto"
    legacy = os.environ.get("MINEASTR_AI_SKILL_SELECT")
    if legacy is not None:
        return "skill" if str(legacy) == "1" else "off"
    injected = _plugin_config()
    if injected is not None:
        mode = str(injected).strip().lower()
        if mode in SURVIVAL_AI_MODES:
            return mode
    # Module-import default: AI_SKILL_SELECT was fixed from the same env var
    # at import time. Preserve it so an import-time "1" still enables skill
    # mode even if the env var is later removed (old skill_select_enabled
    # semantics); with neither source set, default to auto.
    if AI_SKILL_SELECT:
        return "skill"
    return "auto"


def _plugin_config():
    """Return the survival_ai_mode value injected by main.py, or None.

    main.py sets ``task_runner._PLUGIN_CONFIG`` at plugin init from its own
    ``_config`` dict; tests can monkeypatch the attribute directly. Any
    failure (missing attribute, non-string value) degrades to None so the
    env/default chain above stays in charge.
    """
    try:
        value = globals().get("_PLUGIN_CONFIG")
        getter = value if callable(value) else None
        if getter is None:
            return None
        configured = getter()
        return str(configured) if configured is not None else None
    except Exception:
        return None


def _mode_allows(mode, tier):
    if mode == "auto":
        return tier in ("skill", "graph", "code")
    return mode == tier
# Failures at one site that permit exactly one model choice per plan, and the
# hard per-run cap on model skill-selection calls.
AI_SKILL_FAILURE_THRESHOLD = int(os.environ.get("MINEASTR_AI_SKILL_FAILURE_THRESHOLD", "3"))
AI_SKILL_MAX_CALLS = int(os.environ.get("MINEASTR_AI_SKILL_MAX_CALLS", "12"))
AI_SKILL_TIMEOUT = float(os.environ.get("MINEASTR_AI_SKILL_TIMEOUT", "20"))


def skill_select_enabled():
    """Legacy switch: True exactly when the resolved mode allows skill tier.

    Kept for existing tests that monkeypatch ``MINEASTR_AI_SKILL_SELECT``:
    ``=1`` enables skill mode, ``=0`` disables it. With neither env var set
    the mode defaults to ``auto``, which also allows the skill tier; tests
    that must stay model-free set the legacy env explicitly (as before).
    """
    return _mode_allows(survival_ai_mode(), "skill")


def mining_site(block):
    return [block[axis] for axis in ("dimension", "x", "y", "z", "name")]


def current_stage(marks):
    for mark, title in MILESTONES.items():
        if mark not in marks:
            return mark, title
    return None, GOAL_TITLE


def response_data(response: Any) -> dict:
    if not isinstance(response, dict) or response.get("ok") is False:
        raise RuntimeError("Minecraft 拒绝请求或未返回确认")
    data = response.get("data", response)
    if not isinstance(data, dict) or data.get("ok") is False:
        raise RuntimeError("Minecraft 未确认操作")
    return data


def ready_survival_nodes(run, evidence, now):
    settled = {n["id"] for n in run["nodes"] if n["state"] == "verified" or (n.get("terrain") and n["state"] == "done")}
    eligible, stale = [], ""
    for node in run["nodes"]:
        if node["state"] not in {"pending", "active"} or not set(node["depends_on"]) <= settled:
            continue
        if not (node.get("survey") or node.get("terrain")) and all(evaluate(p, evidence) for p in node["done_when"]):
            return node, [], ""
        resume_furnace = node.get("resume_furnace") is True
        if not all(evaluate(r["fact"], evidence) or cave_pickup_proof.allows(run, node, r["fact"], evidence)
                   for r in node["requires"]
                   if not (resume_furnace and r["fact"]["kind"] == "inventory_at_least")):
            stale = stale or "先前所需资源已消耗或丢失"
            continue
        if node["step"] >= len(node["actions"]) or (node.get("started") is not None and now - node["started"] >= node["budget"]["seconds"]):
            stale = stale or "未观测到完成证据，正在更新计划"
            continue
        eligible.append(node)

    def priority(node):
        role = node.get("iron_role")
        step = node["actions"][node["step"]]
        if node.get("source_dig"):
            return (-1, 0)  # Finish this server-confirmed cave break's own pickup first.
        if node["state"] == "active" or (role and step["op"] == "collect_items"):
            return (0, 0)  # Finish the in-progress action or pick up before walking away.
        if not role:
            return (1, 0)  # Keep the established order outside the iron subgraph.
        main = role == "main"
        if run.get("iron_side_streak", 0) >= 1:
            return (1 if main else 2, 0)
        point = run.get("targets", {}).get(step.get("target"))
        origin = evidence.get("position")
        distance = sum((point[a] - origin[a]) ** 2 for a in "xyz") if point and isinstance(origin, dict) and all(
            type(origin.get(a)) in (int, float) for a in "xyz") else 16
        # Costs are squared block distances; the preference only wins nearby
        # choices, never a large detour from an already visible iron face.
        bias = -4 if main else -6 if role == "preferred_side" else 12
        return (1, distance + bias)

    return None, sorted(eligible, key=priority), stale


class SurvivalRunner:
    def __init__(self, adapter_getter, generate, *, path=STATE_PATH, clock=time.time, limits=None):
        self.adapter_getter = adapter_getter
        self.generate = generate
        self.path = path
        self.clock = clock
        # Snapshot the budgets once: a live plan must not see a threshold move
        # because an operator edited the environment mid-run.
        self.limits = limits if isinstance(limits, SurvivalLimits) else SurvivalLimits()
        self.runs = {}
        self.tokens = {}
        self.evidence_cursor = {}
        self.live_evidence = {}
        # Latest server-reported backpack per run, kept in memory only: it
        # changes on almost every tick, so persisting it would rewrite the run
        # store for no benefit. `_public` reads it to answer "what is next".
        self.live_inventory = {}
        self.jobs = {}
        self.next_poll = {}
        self.wakeup = asyncio.Event()
        self.loop = None
        self.lock = asyncio.Lock()
        self.store_error = ""
        try:
            values = json.loads(path.read_text(encoding="utf-8"))
            self.runs = {r["run_id"]: r for r in values if isinstance(r, dict)}
            for run in self.runs.values():
                if run["state"] not in TERMINAL:
                    run["reason"] = "正在等待同一存档上线并核对未决动作"
        except FileNotFoundError:
            pass
        except (ValueError, KeyError, TypeError, OSError):
            self.store_error = "运行记录无法读取；请先恢复运行记录，系统不会启动新任务"

    def _save(self):
        if self.store_error:
            raise RuntimeError(self.store_error)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        path = self.path.with_suffix(".tmp")
        with path.open("w", encoding="utf-8") as stream:
            json.dump(list(self.runs.values()), stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        path.replace(self.path)

    def _update(self, run, **values):
        if any(run.get(k) != v for k, v in values.items()):
            run.update(values)
            run["version"] += 1
            self._save()

    def _node(self, run, node, **values):
        if any(node.get(k) != v for k, v in values.items()):
            node.update(values)
            run["version"] += 1
            self._save()

    @staticmethod
    def _cave_event(run, phase, **fields):
        """Append one structured cave-search event to the run record.

        Kept inside `run["cave_events"]` (capped) so a复盘 can see, per attempt,
        whether the area had no mouth, the mouth was unsafe, or the Bot could
        not walk in - the three cases that used to collapse into one message.
        """
        event = {"phase": phase, "tick": run.get("tick_ms"), **{k: v for k, v in fields.items() if v is not None}}
        events = [*run.get("cave_events", []), event][-24:]
        run["cave_events"] = events
        logger.info("mineastr cave search: %s", json.dumps(event, ensure_ascii=False))
        return event

    def _public(self, run):
        result = {k: run[k] for k in ("run_id", "server_id", "world_id", "version", "state", "goal", "reason")}
        live = self.live_evidence.get(run["run_id"], {})
        result["nodes"] = [{**{k: n[k] for k in ("id", "title", "state", "depends_on", "reason", "navigation_safety") if k in n},
                            "action": (n["actions"][n["step"]]["op"] if n["state"] == "active"
                                       and n["step"] < len(n["actions"]) else None),
                            "implementation": n.get("implementation", n.get("actions", [])),
                            "requires": n.get("requires", []),
                            "provider_options": n.get("provider_options", []),
                            "evidence": n.get("evidence", live.get(n["id"], []))} for n in run["nodes"]]
        marks = run.get("milestones", {})
        result["stage"] = current_stage(marks)[1]
        result["milestones"] = [{"id": mark, "title": title, "verified": mark in marks}
                                for mark, title in MILESTONES.items()]
        result["progress"] = {"verified": sum(mark in marks for mark in MILESTONES), "total": len(MILESTONES)}
        # Cave-search telemetry: the snapshot has to distinguish "the area truly
        # has no mouth" from "the detector missed one". `attempts` and
        # `absence_streak` are what allow the shaft; `reason` is the last
        # classified failure and `nearest` the closest candidate the client saw.
        result["cave_search"] = survival_planner.cave_search_state(run)
        # What is left to do after the iron pickaxe. Derived from the same tables
        # the planner dispatches from, so the page never needs its own copy of
        # the milestone list: server-confirmed inventory first, then the table's
        # ordering. An empty list means all three milestones are done.
        inventory = self.live_inventory.get(run["run_id"], {})
        result["milestones_remaining"] = survival_planner.tables.milestone_remaining(inventory)
        result["goals_remaining"] = survival_planner.tables.chain_remaining(inventory)
        return result

    def owns(self, server_id):
        return any(r["server_id"] == server_id and r["state"] not in TERMINAL for r in self.runs.values())

    def start(self):
        if self.loop is None:
            self.loop = asyncio.create_task(self._loop(), name="mineastr-survival")

    async def close(self):
        tasks = [*self.jobs.values(), *([self.loop] if self.loop else [])]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self.jobs.clear()
        self.next_poll.clear()
        self.loop = None

    async def _loop(self):
        clock = asyncio.get_running_loop().time
        while True:
            self.wakeup.clear()
            now = clock()
            next_due = None
            for ident, run in tuple(self.runs.items()):
                if run["state"] in TERMINAL | {"paused", "blocked"} or ident in self.jobs:
                    continue
                due = self.next_poll.get(ident, now)
                if due > now:
                    next_due = due if next_due is None else min(due, next_due)
                    continue
                self.next_poll.pop(ident, None)
                job = asyncio.create_task(self._tick(run))
                self.jobs[ident] = job
                job.add_done_callback(lambda done, key=ident: self._job_done(key, done))
            if next_due is None:
                await self.wakeup.wait()
            else:
                try:
                    await asyncio.wait_for(self.wakeup.wait(), max(0, next_due - clock()))
                except TimeoutError:
                    pass

    def _job_done(self, ident, job):
        if self.jobs.get(ident) is not job:
            return
        self.jobs.pop(ident)
        if not job.cancelled():
            delay = WAITING_INTERVAL if job.exception() else job.result()
            run = self.runs.get(ident)
            if run is not None and run["state"] not in TERMINAL | {"paused", "blocked"}:
                self.next_poll.setdefault(ident, asyncio.get_running_loop().time() + delay)
            else:
                self.next_poll.pop(ident, None)
        self.wakeup.set()

    def _wake_run(self, ident):
        self.next_poll[ident] = 0
        self.wakeup.set()

    async def _query(self, adapter, run, operation, **extra):
        params = {"run_id": run["run_id"], "world_id": run["world_id"], **extra}
        if run["run_id"] in self.tokens:
            params["authorization"] = self.tokens[run["run_id"]]
        response = await adapter.query_survival(run["server_id"], operation, params)
        return response_data(response)

    async def panel(self, operator):
        adapter = self.adapter_getter()
        servers = []
        if adapter is not None:
            ids = (await adapter.survival_server_ids())[:12]
            replies = await asyncio.gather(*(adapter.query_survival(s, "session") for s in ids), return_exceptions=True)
            for server_id, reply in zip(ids, replies):
                try:
                    status = response_data(reply)
                except RuntimeError:
                    continue
                servers.append({"server_id": server_id, "world_id": status.get("world_id"),
                                "available": status.get("protocol") == 2 and bool(status.get("available")),
                                "owner_online": status.get("owner_online"), "paused": status.get("paused")})
        return {"servers": servers, "runs": [self._public(r) for r in reversed(tuple(self.runs.values()))
                                              if r["operator"] == operator],
                "goal": GOAL_TITLE, "error": self.store_error}

    async def control(self, payload, operator):
        if not operator or not isinstance(payload, dict):
            raise PlanError("缺少已验证的管理身份或请求")
        adapter = self.adapter_getter()
        async with self.lock:
            command = payload.get("action")
            if command == "start":
                if self.store_error:
                    raise RuntimeError(self.store_error)
                if payload.get("goal") not in (GOAL_TITLE, None, ""):
                    raise PlanError("未知的生存运行目标")
                server_id, world_id = payload.get("server_id"), payload.get("world_id")
                if (adapter is None or not isinstance(server_id, str)
                        or server_id not in await adapter.survival_server_ids() or self.owns(server_id)):
                    raise PlanError("服务器未连接或已有运行")
                session = response_data(await adapter.query_survival(server_id, "session"))
                if not isinstance(world_id, str) or not world_id or session.get("protocol") != 2 or session.get("world_id") != world_id or not session.get("available") or not session.get("owner_online") or session.get("paused"):
                    raise PlanError("需要配对版本、已授权且正在运行的私有单人存档")
                if len(self.runs) >= 50:
                    removable = next((key for key, run in self.runs.items() if run["state"] in TERMINAL), None)
                    if removable is None:
                        raise PlanError("运行记录已达上限")
                    self.runs.pop(removable)
                ident = uuid.uuid4().hex
                run = {"run_id": ident, "version": 1, "server_id": server_id, "world_id": world_id,
                       "goal": GOAL_TITLE, "state": "running", "reason": "", "nodes": [],
                       "targets": {}, "operator": operator, "inflight": None, "replans": 0,
                       "bot_uuid": None, "created_at": self.clock()}
                self.runs[ident] = run
                self._save()
                self._wake_run(ident)
                return self._public(run)
            ident = payload.get("run_id")
            run = self.runs.get(ident) if isinstance(ident, str) else None
            if run is None or run["operator"] != operator:
                raise PlanError("当前账号不能控制该运行")
            if type(payload.get("version")) is not int or run["version"] != payload["version"]:
                raise PlanError("运行状态已更新，请刷新后再操作")
            if run["state"] in TERMINAL:
                raise PlanError("运行已经结束")
            if run["state"] == "finishing":
                raise PlanError("正在等待 Minecraft 确认通关运行已结束")
            node = next((n for n in run["nodes"] if n["id"] == payload.get("node_id")), None)
            if command in {"stop", "pause", "resume"}:
                if command == "resume":
                    if run["state"] not in {"paused", "blocked"}:
                        raise PlanError("当前状态无法继续")
                    self._update(run, state="running", reason="")
                else:
                    if run["state"] == "stopping" and command != "stop":
                        raise PlanError("运行正在停止")
                    self._update(run, state="stopping" if command == "stop" else "pausing", reason="")
            elif command in {"hold", "retry", "cancel", "replan"} and node is not None:
                if node["state"] == "verified" or run["state"] == "stopping" or (run.get("inflight") or {}).get("node") == node["id"]:
                    raise PlanError("不能直接修改已核验或动作未结算的节点")
                if command == "retry":
                    if node["state"] not in {"blocked", "held", "canceled"}:
                        raise PlanError("该节点当前不需要重试")
                    self._node(run, node, state="pending", step=0, started=None, reason="")
                elif command == "replan":
                    self._update(run, needs_replan=True)
                else:
                    self._node(run, node, state="held" if command == "hold" else "canceled", reason="管理员操作")
                    if any(p["selected"] == node["id"] for n in run["nodes"] for p in n.get("provider_options", [])):
                        self._update(run, needs_replan=True)
                if run["state"] == "blocked":
                    self._update(run, state="running", reason="")
            else:
                raise PlanError("未知运行或节点操作")
            self._wake_run(ident)
            return self._public(run)

    async def _tick(self, run):
        adapter = self.adapter_getter()
        if adapter is None:
            return WAITING_INTERVAL
        try:
            delay = await self._advance(adapter, run)
            return ACTIVE_INTERVAL if delay is None else delay
        except asyncio.CancelledError:
            raise
        except PlanError as exc:
            if run["state"] == "running":
                self._update(run, state="blocked", reason=str(exc))
        except (OSError, RuntimeError) as exc:
            logger.exception("Survival transport or evidence failure")
            if run["state"] == "running":
                self._update(run, reason=f"连接或证据暂不可用；保留检查点，等待重新核对 ({type(exc).__name__})")
        except Exception as exc:
            logger.exception("Survival scheduler error")
            if run["state"] == "running":
                self._update(run, state="blocked", reason=f"调度器异常 {type(exc).__name__}: {str(exc)[:180]}")
        return WAITING_INTERVAL

    async def _advance(self, adapter, run):
        session = response_data(await adapter.query_survival(run["server_id"], "session"))
        if session.get("protocol") != 2:
            self._update(run, reason="等待支持完整生存运行协议的 Mod")
            return WAITING_INTERVAL
        if session.get("world_id") != run["world_id"]:
            self._update(run, reason="等待原单人存档重新上线")
            return WAITING_INTERVAL
        if run["state"] in CONTROL_PENDING:
            requested = run["state"]
            try:
                reply = await self._query(adapter, run, "stop")
            except RuntimeError:
                self.tokens.pop(run["run_id"], None)
                granted = await self._query(adapter, run, "start")
                token = granted.get("authorization")
                if not isinstance(token, str) or not token:
                    return
                self.tokens[run["run_id"]] = token
                reply = await self._query(adapter, run, "stop")
            if reply.get("stopped") is True:
                self.tokens.pop(run["run_id"], None)
                if run["state"] == requested:
                    inflight = run.get("inflight")
                    for node in run["nodes"] if inflight else ():
                        if node["id"] == inflight["node"] and node.get("navigation_safety", {}).get("state") == "protecting":
                            node["navigation_safety"] = {**node["navigation_safety"], "state": "interrupted"}
                            break
                    if requested == "stopping":
                        self._update(run, state="stopped", reason="已停止；已经发生的游戏变更不会回滚", inflight=None)
                    elif requested == "finishing":
                        self._update(run, state="completed", reason="服务端已核验击败本次运行的末影龙并通过返回门回到主世界")
                    elif requested == "recovering":
                        self._update(run, state="running", inflight=None, needs_replan=True,
                                     reason="Minecraft 已取消或隔离未决动作；根据当前证据重新规划")
                    else:
                        self._update(run, state="paused", reason="已暂停；继续时先核对未决动作")
            return
        if run["state"] != "running":
            return
        if self.clock() - run["created_at"] > RUN_SECONDS:
            self._update(run, state="stopping", reason="超过八小时运行预算")
            return
        if not session.get("available") or not session.get("owner_online") or session.get("paused"):
            self._update(run, reason="等待世界主人在线并继续游戏")
            return WAITING_INTERVAL
        if run["run_id"] not in self.tokens:
            granted = await self._query(adapter, run, "start")
            token = granted.get("authorization")
            if not isinstance(token, str) or not token:
                raise RuntimeError("未授予运行权限")
            self.tokens[run["run_id"]] = token
        try:
            evidence = await self._query(adapter, run, "evidence", targets=run["targets"])
        except RuntimeError:
            self.tokens.pop(run["run_id"], None)
            raise
        if (evidence.get("world_id") != run["world_id"] or evidence.get("run_id") != run["run_id"]
                or not isinstance(evidence.get("bot_uuid"), str) or not evidence["bot_uuid"]
                or run["bot_uuid"] not in (None, evidence["bot_uuid"]) or type(evidence.get("tick")) is not int):
            raise PlanError("服务端证据与本次运行、存档或 Bot 不匹配")
        if not self._fresh(run, evidence):
            self._update(run, reason="等待本次运行的新鲜服务器证据")
            return
        if run["bot_uuid"] is None:
            self._update(run, bot_uuid=evidence["bot_uuid"])
        if run["state"] != "running":
            return
        self.live_evidence[run["run_id"]] = {n["id"]: self._summary(n.get("done_when", []), evidence)
                                             for n in run["nodes"] if n["state"] != "verified"}
        if isinstance(evidence.get("inventory"), dict):
            self.live_inventory[run["run_id"]] = evidence["inventory"]
        marks = evidence.get("milestones", {})
        changed = marks != run.get("milestones", {})
        died = evidence.get("deaths", 0) != run.get("deaths", 0)
        if changed or died:
            if died:
                run.pop("terrain_route", None)
                run.pop("stair_stone_target", None)
                run.pop("stair_stone_recheckable", None)
                run.pop("cave_continue", None)
                run.pop("cave_wall_target", None)
                run.pop("mine_continue", None)
                run.pop("terrain_mine_tried", None)
                run.pop("iron_natural_rounds", None)
                run.pop("terrain_surface_retry", None)
            self._update(run, milestones=marks, deaths=evidence.get("deaths", 0),
                         needs_replan=True, unproductive=0,
                         reason="Bot 死亡，正在重新核对资源与路线" if died else "")
        inflight = run.get("inflight")
        if inflight is not None:
            await self._reconcile(adapter, run, evidence, inflight)
            return
        if evaluate(GOAL, evidence) and evidence["dimension"] == "minecraft:overworld":
            self._update(run, state="finishing", reason="已取得通关证据，等待服务端确认停止派发")
            return
        if evidence.get("remaining", 0) <= 0:
            raise PlanError("服务端动作预算已耗尽")
        if run.get("needs_replan") or not run["nodes"]:
            if run["replans"] >= self.limits.MAX_REPLANS:
                raise PlanError("自动重规划次数已达上限")
            if run.get("needs_replan") and await self._switch_provider(adapter, run, evidence):
                return
            await self._plan(adapter, run, evidence)
            return
        proven, ready, stale = ready_survival_nodes(run, evidence, self.clock())
        if proven is not None:
            self._record_iron_priority(run, proven)
            self._node(run, proven, state="verified", reason="", evidence=self._summary(proven["done_when"], evidence))
            return
        if ready:
            return await self._dispatch(adapter, run, ready[0], evidence)
        if stale:
            self._update(run, needs_replan=True, reason=stale)
            return
        if all(n["state"] == "verified" for n in run["nodes"]):
            self._update(run, needs_replan=True, reason="当前子图已核验，正在规划下一步")
        else:
            self._update(run, state="blocked", reason="没有可运行的节点，请检查暂停或取消的依赖")

    @staticmethod
    def _record_iron_priority(run, node):
        if node.get("iron_role") == "main":
            run["iron_side_streak"] = 0
        elif node.get("iron_role") and node["actions"][0]["op"] == "collect_items":
            run["iron_side_streak"] = min(1, run.get("iron_side_streak", 0) + 1)

    def _fresh(self, run, evidence):
        epoch, tick = evidence.get("epoch"), evidence.get("tick")
        if not isinstance(epoch, str) or not epoch or type(tick) is not int:
            return False
        previous = self.evidence_cursor.get(run["run_id"])
        if previous is not None and previous[0] == epoch and tick <= previous[1]:
            return False
        self.evidence_cursor[run["run_id"]] = (epoch, tick)
        return True

    @staticmethod
    def _summary(rules, evidence):
        def observation(rule):
            if rule["kind"] == "inventory_at_least":
                return evidence.get("inventory", {}).get(rule["item"], 0)
            if rule["kind"] == "block_is":
                return evidence.get("blocks", {}).get(rule["target"])
            if rule["kind"] in ("food_at_least", "health_at_least"):
                return evidence.get(rule["kind"].split("_")[0])
            if rule["kind"] in {"milestone", "frame_filled"}:
                return evaluate(rule, evidence)
            return evidence.get("dimension")

        return [{**rule, "observed": observation(rule), "tick": evidence["tick"]} for rule in rules]

    async def _switch_provider(self, adapter, run, evidence):
        raw = run.get("provider_plan")
        if not raw:
            return False
        blocked = {n["id"] for n in run["nodes"] if n["state"] in {"blocked", "held", "canceled"}}
        selected = {(n["id"], p["requirement_index"]): p["selected"]
                    for n in run["nodes"] for p in n.get("provider_options", [])}
        if not blocked or not selected:
            return False
        excluded = set(run.get("provider_excluded", [])) | blocked
        version = run["version"]
        mark, _ = current_stage(evidence.get("milestones", {}))
        try:
            graph, targets, checks = survival_planner.validate_candidate(
                raw, {"kind": "milestone", "mark": mark}, evidence, run["provider_targets"], unavailable=excluded)
            if not any((key := (n["id"], p["requirement_index"])) in selected and selected[key] != p["selected"]
                       for n in graph for p in n.get("provider_options", [])):
                return False
            current = observed_targets(await self._query(adapter, run, "observe", distance=16))
            if any(target not in current.values() for target in targets.values()):
                return False
            for i in range(0, len(checks), 128):
                if (await self._query(adapter, run, "validate", checks=checks[i:i + 128])).get("invalid") != []:
                    return False
        except PlanError:
            return False
        if run["version"] != version or run["state"] != "running":
            return True
        self._update(run, nodes=graph, targets=targets, needs_replan=False, provider_excluded=sorted(excluded),
                     replans=run["replans"] + 1, reason="已将失效依赖切换到同产出的备选节点")
        return True

    def _baritone_survey(self, run, seek, *, probe=False):
        terrain = survival_planner.terrain_plan("survey_terrain", seek=seek)
        terrain[0]["baritone_survey"] = True
        terrain[0]["title"] = {
            "mine_shallow": "沿浅台阶下探最多六格，再水平找洞",
            "mine_drift": "开挖至铁矿层后水平探寻洞道，发现矿面或洞道即停",
            "mine_leg": "沿可回走的台阶下矿，见到洞道或裸露铁矿即停",
            "stone": "换到可见的安全干地，寻找裸露石面",
            "stone_probe": f"逐块开挖安全短台阶，目标 {run.get('probe_goal', 3)} 块圆石",
            "stone_return": "沿已核验的短台阶回到起点",
            "stone_site": "换到可见且适合试挖的干地站位",
            "escape": "改走可见的斜向、台阶或短退路",
            "worksite": "换到可操作工作站的安全干地",
            "cover": "避开可见的敌怪，优先撤到能挡住攻击的站位",
            "table_return": "返回本次放置工作台时的安全站位",
        }.get(seek, terrain[0]["title"])
        if seek.startswith('land_'):
            terrain[0]["title"] = "沿干地寻找浅洞，方向 " + seek[5:]
        if probe:
            run["baritone_probe"] = "active"
            run["baritone_probe_sites"] = run.get("baritone_probe_sites", 0) + 1
        self._update(run, nodes=terrain, targets={}, needs_replan=False, reason=terrain[0]["title"])

    def _settle_baritone_survey(self, run, node, state, message, receipt=None, code=None):
        receipt = receipt or {}
        seek = node["actions"][0]["seek"]
        if survival_ai_mode() in {"remote","operator"}:
            run["last_remote_terrain"] = {k: receipt[k] for k in
                ("mine_stop", "mine_steps", "mine_gallery", "lead_reachable_on_arrival", "movement",
                 "position", "under_rock_roof", "visible_lead", "vein_step", "water_transit_observed") if k in receipt}
            run["last_remote_terrain"].update(seek=seek, outcome=code or state)
        completed = state == "completed"
        reason = str(message or state)[:360]
        stop = False
        if seek == "cover":
            # Avoiding an arrow is neither a failed mine nor a resource milestone.
            run["baritone_cover_failures"] = 0 if completed else run.get("baritone_cover_failures", 0) + 1
            stop = run["baritone_cover_failures"] >= 3
        elif seek in {"mine_shallow", "mine_leg", "mine_drift"}:
            run["baritone_mine_started"] = True
            why = receipt.get("mine_stop", code)
            # Request #5: Stop excavation if natural_passage found (don't force Y16 descent)
            if why == "natural_passage":
                stop = True
                run.pop("baritone_mine_started", None)
            # Resume the same geometric stair only while it is advancing. A new
            # gallery or exposed ore hands control back to sight-based surveys.
            steps = receipt.get("mine_steps")
            advanced = type(steps) is int and steps > 0
            resume = advanced and (why == "leg_limit" or state == "failed") and why != "natural_passage"
            run["baritone_iron_looks"] = 3 if resume else 0
            run["baritone_mine_failures"] = 0 if advanced else run.get("baritone_mine_failures", 0) + 1
            if why == "mine_relocated":
                run.pop("baritone_mine_started", None)
                run["baritone_surface_sectors"] = []
                run["baritone_iron_looks"] = 0
                run["baritone_mine_failures"] = 0
            elif why == "returning_barren":
                # Returning over old steps is neither ore progress nor another failed search.
                run["baritone_iron_looks"] = 3
                run["baritone_mine_failures"] = 0 if completed else run["baritone_mine_failures"]
            if run["baritone_mine_failures"] >= 6:
                stop = True
        elif seek in {"stone_probe", "stone_return"}:
            phase = receipt.get("probe_phase")
            if type(receipt.get("probe_depth")) is int:
                run["baritone_probe_depth"] = receipt["probe_depth"]
            anchored = receipt.get("probe_at_anchor") is True
            if code in {"probe_at_anchor", "probe_no_site", "probe_not_needed"} or (phase == "return" and anchored):
                run.pop("baritone_probe", None)
                run.pop("baritone_probe_depth", None)
                run.pop("probe_goal", None)
                run["baritone_stone_observations"] = []
                run["baritone_escape_pending"] = True
                if code == "probe_no_site" and run.get("baritone_probe_sites", 0) < 2:
                    run["baritone_probe_relocate"] = "seeking"
            elif seek == "stone_return" and not completed:
                # Never send the ordinary explorer into an unverified exit from a cut.
                stop = True
            elif not completed or phase == "return":
                run["baritone_probe"] = "return"
        elif seek == "escape":
            run["baritone_escape_attempts"] = run.get("baritone_escape_attempts", 0) + 1
            if completed:
                run.pop("baritone_escape_pending", None)
                run["baritone_stone_observations"] = []
                run["baritone_survey_streak"] = 0
            elif code == "escape_exhausted":
                stop = True
        elif seek == "stone_site":
            if completed and receipt.get("movement") == "walk":
                run["baritone_probe_relocate"] = "ready"
                run.pop("baritone_escape_pending", None)
            elif not completed:
                run.pop("baritone_probe_relocate", None)
                run["baritone_escape_pending"] = True
        elif seek == "table_return":
            # Arrival is not a recipe receipt. Replan from fresh station and inventory evidence.
            pass
        elif seek == "worksite":
            run["baritone_worksite_attempts"] = run.get("baritone_worksite_attempts", 0) + 1
            if code in {"survey_exhausted", "no_visible_route"}:
                run["baritone_escape_pending"] = True
            if completed and receipt.get("movement") != "turn":
                run.pop("baritone_worksite_move", None)
        else:
            if seek == "iron_ore" or seek.startswith("land_"):
                if completed and receipt.get("movement") == "walk" and not receipt.get("under_rock_roof"):
                    run["land_walks"] = run.get("land_walks", 0) + 1
                    run.pop("baritone_mine_failures", None)
                    pos = receipt.get('position') or {}
                    if all(type(pos.get(k)) is int for k in 'xyz'):
                        run['land_trace'] = [*run.get('land_trace', []), [pos[k] for k in 'xyz']][-24:]
                # Follow a newly seen gallery or ore lead rather than switching
                # to blind stairs just as the Bot crosses a cave entrance.
                pos = receipt.get("position", {})
                sector = ([pos[k] // 8 for k in "xyz"] if all(type(pos.get(k)) is int for k in "xyz") else None)
                visited = run.setdefault("baritone_cave_sectors", [])
                fresh = receipt.get("mine_gallery") and sector is not None and sector not in visited
                if fresh:
                    visited.append(sector)
                advance = completed and receipt.get("movement") == "walk"
                surface = run.setdefault("baritone_surface_sectors", [])
                new_surface = (advance and sector is not None and sector not in surface and not run.get("baritone_mine_started")
                               and not visited and len(surface) < 5)
                if new_surface:
                    surface.append(sector)
                advance = (advance and (fresh or new_surface or receipt.get("lead_reachable_on_arrival") is True)
                           or completed and receipt.get('vein_step') in {'CLEAR_STONE', 'MOVE', 'LOOK_AT_ORE'})
                run["baritone_iron_looks"] = 0 if advance else run.get("baritone_iron_looks", 0) + 1
            run["barren_surveys"] = run.get("barren_surveys", 0) + 1
            # Walking to a genuinely new stand is progress in exploration (but
            # never a material milestone). Do not abort a meadow crossing after
            # eight successful walks just because no tree has been reached yet.
            moved = completed and receipt.get("movement") == "walk" and receipt.get("position")
            run["baritone_survey_streak"] = 0 if moved else run.get("baritone_survey_streak", 0) + 1
            if seek == "stone":
                run["baritone_stone_surveys"] = run.get("baritone_stone_surveys", 0) + 1
            if seek == "stone" and completed and receipt.get("movement") != "turn" and not receipt.get("visible_lead"):
                pos = receipt.get("position") or {}
                if all(type(pos.get(axis)) is int for axis in "xyz"):
                    point = [pos[axis] for axis in "xyz"]
                    seen = run.setdefault("baritone_stone_observations", [])
                    if point not in seen:
                        seen.append(point)
            if seek != "iron_ore" and (code in {"survey_exhausted", "no_visible_route"} or run["baritone_survey_streak"] >= 8):
                run["baritone_escape_pending"] = True
        node.update(state="done" if completed else "blocked", reason=reason)
        self._update(run, inflight=None, needs_replan=not stop, reason=reason,
                     **({"state": "blocked"} if stop else {}))

    async def _plan(self, adapter, run, evidence):
        observation = await self._query(adapter, run, "observe", distance=16)
        baritone = observation.get("backend") == "baritone"
        targets = observed_targets(observation, reachable_only=baritone)
        if run["state"] != "running":
            return
        mark, title = current_stage(evidence.get("milestones", {}))
        goal = {"kind": "milestone", "mark": mark}
        if run.get("unproductive", 0) >= self.limits.MAX_UNPRODUCTIVE:
            raise PlanError("多次规划未取得可核验进展；请检查路线、模型或游戏状态")
        self._update(run, replans=run["replans"] + 1)
        version = run["version"]
        inventory = evidence.get("inventory", {})
        local_route = (mark == "nether_entered" and evidence.get("dimension") == "minecraft:overworld"
                       and not inventory.get("minecraft:iron_pickaxe") and not run.get("iron_route_finished"))
        route = run.get("terrain_route")
        if (not baritone and mark == "nether_entered" and evidence.get("dimension") == "minecraft:overworld"
                and route in {"mine", "stair", "cave"}
                and (inventory.get("minecraft:iron_pickaxe") or run.get("iron_route_finished"))):
            # An underground craft can finish the iron milestone before the
            # excavation route has been unwound. Exit before planning surface goals.
            exit_op = "cave_exit" if route == "cave" else "stair_exit"
            terrain = survival_planner.terrain_plan(exit_op, active_route="cave_route" if route == "cave" else "stair_route")
            self._update(run, nodes=terrain, targets={}, needs_replan=False, reason=terrain[0]["title"])
            return
        # Cover must win while threatened OR hurt (night 2026-12-12, map02
        # replay3: health 4.5 with hostile_pressure sampled False on the
        # planning tick let ordinary wood survey keep dispatching into the
        # mob). Health is server evidence, fresher than the observe sample.
        _health = evidence.get("health")
        directed = survival_ai_mode() in {"operator", "remote"}
        _hurt = isinstance(_health, (int, float)) and _health < (10 if directed else 12)
        if baritone and local_route and directed and _hurt and not observation.get("hostile_pressure"):
            self._update(run, state="blocked", reason="低于执行动作的生命下限且没有可躲避的威胁，停止重复撤离")
            return
        if baritone and local_route and (observation.get("hostile_pressure") is True or _hurt):
            self._baritone_survey(run, "cover")
            return
        if not _hurt:
            run.pop("baritone_cover_failures", None)
        if baritone and (probe_state := run.get("baritone_probe")):
            returning = (probe_state == "return" or inventory.get("minecraft:cobblestone", 0) >= run.get("probe_goal", 3)
                         or not inventory.get("minecraft:wooden_pickaxe"))
            self._baritone_survey(run, "stone_return" if returning else "stone_probe")
            return
        if baritone and run.get("baritone_worksite_recovery") and survival_ai_mode() != "operator":
            if evidence.get("dry_worksite") is True and not run.get("baritone_worksite_move"):
                run.pop("baritone_worksite_recovery", None)
            elif not run.get("baritone_escape_pending"):
                if run.get("baritone_worksite_attempts", 0) >= 5:
                    raise PlanError("已用完安全工作站位备选；原工作站动作未满足条件")
                self._baritone_survey(run, "worksite")
                return
            else:
                if run.get("baritone_escape_attempts", 0) >= 4:
                    raise PlanError("工作站位无安全短退路")
                self._baritone_survey(run, "escape")
                return
        starter = None
        underground = None
        iron_roles = {}
        pack_pending = False
        if local_route:
            # A furnace can fall between observation rays after a smelt. Ask
            # the server about the last used station before making another one.
            stations = {f"recent_{name}": site for name, site in run.get("iron_stations", {}).items()
                        if name in {"furnace", "crafting_table"} and site["dimension"] == evidence["dimension"]}
            targets = {**stations, **targets}
            if (stone := run.get("stair_stone_target")):
                # Put the exact exposed face first, even if the general view omitted it.
                targets = {"stair_stone": stone, **targets}
            if (iron := run.get("terrain_iron_target")):
                # A descent or staircase that stopped on iron hands the exact
                # ore face to the verified dig node.
                targets = {"terrain_iron": iron, **targets}
            # Filter the client's candidates with the same server visibility used by dispatch.
            # Keep the remembered candidates first without exceeding the
            # server's 48-target evidence limit.
            targets = dict(list(targets.items())[:48])
            checked = await self._query(adapter, run, "evidence", targets=targets) if targets else {}
            if targets and (checked.get("world_id"), checked.get("run_id"), checked.get("bot_uuid")) != (
                    run["world_id"], run["run_id"], run["bot_uuid"]):
                raise PlanError("观察目标与本次运行的服务器证据不匹配")
            rejected = {tuple(point) for point in run.get("iron_rejected_sites", [])}
            nearby = {key: block for key, block in targets.items()
                      if checked.get("blocks", {}).get(key) == 'minecraft:' + block["name"].removeprefix("minecraft:")
                      and (not survival_planner.placement_candidate(block)
                           or tuple(block[axis] for axis in ("dimension", "x", "y", "z")) not in rejected)}
            rejected_ore = {tuple(point) for point in run.get("iron_rejected_mining", [])}
            candidates = {key: block for key, block in nearby.items()
                          if tuple(mining_site(block)) not in rejected_ore}
            # Drop a remembered face the server no longer confirms, so a stale
            # target cannot keep steering the plan after the ore was mined.
            for key, field in (("terrain_iron", "terrain_iron_target"), ("stair_stone", "stair_stone_target")):
                if field in run and key not in nearby:
                    face = run.pop(field)
                    logger.info("Terrain face rejected by server (run %s; face=%s; server=%s)",
                                 run["run_id"], face, checked.get("blocks", {}).get(key))
            if run.get("terrain_route") == "cave":
                # JavaScript reports a first-hit wall face; only the server can
                # verify that the same coordinate still holds visible ore.
                wall = run.get("cave_wall_target")
                candidates = {key: block for key, block in candidates.items()
                              if block["name"].removeprefix("minecraft:") not in {"iron_ore", "deepslate_iron_ore"}
                              or [block[axis] for axis in "xyz"] == wall}
            origin = observation.get("position")
            if isinstance(origin, dict) and all(type(origin.get(axis)) in (int, float) for axis in "xyz"):
                evidence = {**evidence, "position": origin}
            if (baritone and observation.get("mine_gallery") is not True and observation.get("gallery_mine") is not True
                    and not (survival_ai_mode() in {"remote","operator"} and observation.get("visible_iron_allowed") is True)):
                candidates = {key: block for key, block in candidates.items() if block["name"].removeprefix(
                    "minecraft:") not in {"iron_ore", "deepslate_iron_ore"}}
            pack_pending, pack = survival_planner.opening_mine_pack(evidence, candidates) if baritone else (False, None)
            starter = pack if pack_pending else survival_planner.iron_plan(evidence, candidates)
            # The table we used for the stone pick is also the table we need to
            # make the furnace underground. Never take a pre-existing station.
            own = stations.get("recent_crafting_table")
            leaving_table = ((inventory.get("minecraft:stone_pickaxe") and starter is None)
                             or (inventory.get("minecraft:wooden_pickaxe") and not inventory.get("minecraft:stone_pickaxe")
                                 and inventory.get("minecraft:cobblestone", 0) < 3))
            if (baritone and leaving_table and not inventory.get("minecraft:crafting_table")
                    and own and "recent_crafting_table" in candidates and observation.get("own_table_in_reach") == {
                        k: own[k] for k in "xyz"}):
                steps = survival_planner.dig_nodes("crafting_table", "recent_crafting_table", candidates, evidence)
                starter = {"schema_version": 1, "objective": steps[-1]["produces"][0], "nodes": steps}
            if (not baritone and run.get("terrain_route") in {"mine", "cave", "stair"}
                    and not run.get("underground_finish_failed")
                    and run.get("terrain_stop_reason") not in TERRAIN_HAZARD_STOPS | TERRAIN_SITE_STOPS
                    and evidence.get("health", 0) >= CAVE_STOP_HEALTH):
                underground = survival_planner.underground_iron_plan(evidence, candidates, checked)
                if underground:
                    starter = underground
            # Stay on an exposed ore face before gathering optional materials.
            if not baritone and not run.get("terrain_route") and not run.get("terrain_iron_target"):
                starter, iron_roles = survival_planner.iron_mining_branches(
                    evidence, candidates, starter, iron_policy.configured_policy() if starter is not None else None)
            # A verified face exposed in a descent must survive this planning
            # pass. Do not replace it with a coal-only proposal and exit.
            if (run.get("terrain_route") == "mine" and run.get("terrain_stop_reason") == "iron_visible"
                    and not any(n["id"] == "tools_raw_iron" for n in (starter or {}).get("nodes", []))):
                logger.info("Mine descent reported iron but no eligible dig remained (run %s; confirmed=%s; rejected=%s)",
                             run["run_id"], "terrain_iron" in nearby,
                             "terrain_iron" in nearby and "terrain_iron" not in candidates)
            if starter is None and not pack_pending:
                needs_ore = (inventory.get("minecraft:stone_pickaxe", 0) > 0
                             and inventory.get("minecraft:raw_iron", 0) + inventory.get("minecraft:iron_ingot", 0) < 3)
                # A spare preserves the iron route. Leave optional coal to
                # iron_plan once ore is secured, without disabling other
                # registered goal chains or the spare-tool fallback.
                starter = survival_planner.dispatch_starter(
                    evidence, candidates,
                    allow_spare=not (baritone and inventory.get("minecraft:stone_pickaxe")) and run.get("spare_tool_failures", 0) < SPARE_TOOL_FAILURE_LIMIT,
                    defer_outputs={"coal"} if needs_ore else ())
            if starter is None and not run.get("spare_tool_failures", 0):
                # The spare cannot be made yet. `dispatch_starter` only returns a
                # plan it can prove; the gap itself has to reach the log, or the
                # next round repeats the same 160 s craft loop in silence
                # (round 91).
                gap = survival_planner.spare_tool_gap(evidence, candidates)
                if gap:
                    run["reason"] = gap
        if (starter is None and not local_route and mark == "nether_entered"
                and evidence.get("dimension") == "minecraft:overworld"
                and (inventory.get("minecraft:iron_pickaxe") or run.get("iron_route_finished"))):
            # The iron pickaxe ends the local route, so this is the first plan
            # that can see the milestones after it. Which milestone comes next,
            # and every material/station it needs, is the table's answer
            # (`MILESTONE_GOALS` order, `RECIPES`/`SMELT` for inputs). A missing
            # input surfaces as `reason` instead of a craft that must fail.
            name, plan, gap = survival_planner.next_milestone_plan(evidence, targets)
            if plan is not None:
                starter = plan
                # The reason is overwritten later in `_plan` when the graph is
                # stored, so the milestone name rides on the plan itself and is
                # copied into `run` there. It is dropped again when a later plan
                # is not a milestone, so a stale name cannot relabel an unrelated
                # survey.
                run["milestone"] = name
            else:
                run.pop("milestone", None)
                if gap:
                    run["reason"] = gap
        if run["state"] != "running" or run["version"] != version:
            return
        mining_failures = run.get("iron_mining_failures", 0) if local_route else 0
        seek = "wood" if pack_pending else survival_planner.iron_survey_target(evidence) if local_route else None
        if seek and mining_failures >= 3:
            self._update(run, iron_mining_failures=0, unproductive=max(0, run.get("unproductive", 0) - 3),
                         terrain_surface_retry=True)
            version = run["version"]
            starter = None
        if not baritone and local_route and not run.get("terrain_route") and evidence.get("health", 20) >= CAVE_STOP_HEALTH:
            # Server observations are hints, not inventory evidence. Re-query
            # the live drop and bag during collect_items. Don't keep offering
            # the same inaccessible entity at the expense of every later plan.
            tried = run.get("loose_material_tried", [])
            loose = survival_planner.loose_material_plan(evidence, starter, seek,
                    (observation.get("server_awareness") or {}).get("visible_drops"), tried)
            if loose:
                drop_id, starter = loose
                run["loose_material_tried"] = [*tried, drop_id][-32:]
        if survival_ai_mode() in {"remote","operator"}:
            if not baritone or not local_route:
                raise PlanError("远端铁镐模式需要 Baritone 主世界生存任务")
            from .remote_survival import decide
            return await decide(self, adapter, run, evidence, candidates, goal, starter, seek, observation,
                                operator=survival_ai_mode() == 'operator')
        # AI eligibility snapshot BEFORE the baritone survey block
        # (2026-12-13, map03-ai-vision2): the baritone starter-None branch
        # ends in _baritone_survey(...) + return, which starved every AI
        # tier on the acceptance chain for 166s (skill_calls stayed None).
        # When an AI tier is eligible, a bare baritone survey must fall
        # through to the tier routing below instead of returning here.
        _ai_mode_now = survival_ai_mode()
        _ai_eligible_now = (not underground and _mode_allows(_ai_mode_now, "skill")
                            and run.get("skill_select_calls", 0) < AI_SKILL_MAX_CALLS)
        if baritone and local_route and starter is None and not _ai_eligible_now:
            if seek is None:
                # Three stones make the recipe possible, but the Bot may have
                # left its only workbench behind. Return once to a verified
                # placement, then seek the missing wood or a placement stance.
                table = stations.get("recent_crafting_table")
                if (table and survival_planner.pickaxe_choice(evidence) in {"stone_pickaxe", "iron_pickaxe"}
                        and not inventory.get("minecraft:crafting_table")
                        and run.get("baritone_table_return_tried") != table):
                    run["baritone_table_return_tried"] = table
                    self._baritone_survey(run, "table_return")
                    return
                planks = max((inventory.get(f"minecraft:{wood}_planks", 0)
                              for wood in survival_planner.STARTER_WOODS), default=0)
                seek = "worksite" if inventory.get("minecraft:crafting_table") or planks >= 4 else "wood"
            if seek == "iron_ore" and run.get("baritone_iron_looks", 0) >= 3:
                self._baritone_survey(run, "mine_leg")
                return
            stone_first = (seek == "stone" and inventory.get("minecraft:wooden_pickaxe", 0) > 0
                           and not inventory.get("minecraft:stone_pickaxe") and inventory.get("minecraft:cobblestone", 0) < 3)
            if stone_first and run.get("baritone_probe_relocate") == "seeking":
                self._baritone_survey(run, "stone_site")
                return
            # Night 2026-12-12, map02 replay4: stone_first stayed true for
            # 170s+ while relocate never became ready and observations never
            # reached 2 (each dry survey only records an observation when it
            # completes WITHOUT a visible lead, and cold snaps kept
            # interrupting), so stone_probe never fired. Also allow probe
            # after several dry stone surveys in a row.
            _stone_surveys = run.get("baritone_stone_surveys", 0)
            # Night 2026-12-13, map03-ai-vision4: jungle spawn had no stone
            # within sweep reach, so stone_probe never fired (relocate never
            # ready, observations <2, stone surveys counted only on the
            # non-baritone path) and the run died on the barren-survey cap
            # at 334s. Count EVERY baritone stone survey towards the probe
            # and drop the threshold to 2 dry surveys.
            _stone_surveys_total = _stone_surveys + run.get("surveys", 0) + run.get("barren_surveys", 0)
            if (stone_first and run.get("baritone_probe_sites", 0) < 2
                    and (run.get("baritone_probe_relocate") == "ready"
                         or len(run.get("baritone_stone_observations", [])) >= 2
                         or _stone_surveys_total >= 2
                         or (run.get("baritone_escape_pending") and not run.get("baritone_probe_sites")))):
                run.pop("baritone_probe_relocate", None)
                run.pop("baritone_escape_pending", None)
                self._baritone_survey(run, "stone_probe", probe=True)
                return
            if (run.get("baritone_escape_pending")
                    or (seek == "worksite" and run.get("baritone_worksite_attempts", 0) >= 5)):
                if run.get("baritone_escape_attempts", 0) >= 4:
                    raise PlanError("已用完短退路和其他取材方法；没有新增材料")
                self._baritone_survey(run, "escape")
                return
            self._baritone_survey(run, seek)
            return
        if baritone and local_route and starter is None and _ai_eligible_now and seek is None:
            _planks = max((inventory.get(f"minecraft:{w}_planks", 0)
                           for w in survival_planner.STARTER_WOODS), default=0)
            seek = "worksite" if inventory.get("minecraft:crafting_table") or _planks >= 4 else "wood"
        stalled = run.get("local_failures", 0) >= AI_SKILL_FAILURE_THRESHOLD
        # Five-state routing. Hard safety gates (hostile pressure, probe
        # states, worksite recovery, underground exit) run BEFORE this block
        # and are untouched.
        #
        # Backend eligibility (honest split, 2026-12-13): the Baritone
        # execution surface (MineAstrBaritoneBackend.submit) accepts only
        # goto / survey_terrain / dig_block / collect_items / craft /
        # place_block / furnace_process -- every other op is refused with
        # "unsupported_action". The Mineflayer surface accepts the full
        # whitelist including run_code. So:
        #   - Mineflayer: skill + graph + code are all eligible (underground
        #     excluded, existing behaviour).
        #   - Baritone: skill + graph are eligible ONLY for nodes whose
        #     actions stay inside that surface (enforced in _choose_skill /
        #     _choose_graph via baritone_supported()); code is never
        #     eligible and records an explicit refusal reason instead of
        #     silently never being tried.
        # The old blanket `ai_eligible = not baritone` made --ai-mode auto a
        # no-op on the acceptance chain (which forces Baritone), which is
        # exactly the "remote AI never actually controls" trap.
        mode = survival_ai_mode()
        _code_eligible = not baritone and not underground
        select = (_mode_allows(mode, "skill") and not underground
                  and run.get("skill_select_calls", 0) < AI_SKILL_MAX_CALLS)
        want_graph = (_mode_allows(mode, "graph") and not underground
                      and run.get("ai_graph_calls", 0) < AI_GRAPH_MAX_CALLS)
        want_code = (_code_eligible and _mode_allows(mode, "code")
                     and run.get("ai_code_calls", 0) < AI_CODE_MAX_CALLS)
        # In skill-only/graph-only/code-only modes the AI tier runs even when a
        # starter exists (explicit user choice); in auto it runs first, then
        # starter, then survey fallback. Legacy skill gating (starter None or
        # stalled) is preserved when mode==skill via the old tests' env path:
        # skill_select_enabled() tests set =1 and expect the model only when
        # starter is None or stalled, EXCEPT the stalled-mine tests which
        # rely on starter being not-None (iron_plan) — handled below by
        # trying skill first whenever select is true and (starter is None or
        # stalled or mode != "skill").
        def _ai_first():
            return select and (starter is None or stalled or mode != "skill")
        if local_route and not baritone and not underground and (terrain := self._terrain_route(run, evidence, starter, seek)):
            # A bare survey is the local rule's weakest answer: it only walks to
            # another observation point. When the opt-in selector is available
            # and the local rule produced nothing stronger, consult the model
            # first instead of spending the turn on a survey the model could
            # have replaced (a dig, a cave entry, a descent). Every real terrain
            # node - descent, cave, exit - still wins over the model.
            only_survey = len(terrain) == 1 and terrain[0]["actions"][0]["op"] == "survey_terrain"
            # AI tiers replace a bare survey but never a real terrain node.
            if not (only_survey and (select or want_graph or want_code)):
                self._update(run, nodes=terrain, targets={}, needs_replan=False, reason=terrain[0]["title"])
                return
        raw_provider_plan = None
        provider_targets = None
        # Decision source for the archive below; defaults to the rule that wins.
        decision_source = "rule_starter" if starter is not None else "rule_survey"
        try:
            picked = (None, "")
            _observed_targets = targets
            graph = checks = None
            reason = ""
            # Tier order: skill -> graph -> code -> starter -> survey/local
            # fallback -> original else graph mode. In auto all three AI tiers
            # are tried in order; single-mode settings try only their tier.
            # The legacy skill gate (starter None or stalled) applies only in
            # pure "skill" mode; auto tries skill first this episode (the
            # per-episode marker inside _choose_skill still caps repeats).
            tried_skill = False
            if select:  # skill tier first whenever eligible (2026-12-13: old pure-skill gate left skill_calls=0 on Baritone acceptance runs)
                picked = await self._choose_skill(adapter, run, evidence, targets, goal, title, seek, mode=mode, baritone=baritone)
                tried_skill = True
                if picked[0] is not None:
                    graph, targets, checks = picked[0]
                    reason = picked[1]
                    decision_source = "ai_skill"
            if graph is None and want_graph:
                attempt = await self._choose_graph(adapter, run, evidence, targets, observation, goal, title, baritone=baritone)
                if attempt[0] is not None:
                    graph, targets, checks = attempt[0]
                    raw_provider_plan, provider_targets = attempt[2], attempt[3]
                    reason = attempt[1]
                    decision_source = "ai_graph"
                elif attempt[1]:
                    reason = attempt[1]
            if graph is None and _mode_allows(mode, "code") and baritone and not underground:
                # Explicit refusal record (not a silent skip): without this
                # the run looks like code tier simply never fired.
                reason = reason or "代码档在 Baritone 后端不可用：run_code 仅 Mineflayer 沙箱支持"
                run["ai_refusals"] = [*run.get("ai_refusals", []),
                    {"tick": evidence.get("tick"), "tier": "code", "reason": reason}][-32:]
            if graph is None and want_code:
                attempt = await self._choose_code(adapter, run, evidence, targets, observation, goal, title)
                if attempt[0] is not None:
                    graph, targets, checks = attempt[0]
                    reason = attempt[1]
                    decision_source = "ai_code"
                    raw_provider_plan, provider_targets = attempt[2], attempt[3]
                elif attempt[1]:
                    reason = reason or attempt[1]
            if graph is not None:
                if decision_source == "ai_skill":
                    # Do NOT reset local_failures here (2026-12-13): the
                    # per-episode marker keys off it; resetting allowed a
                    # second model call in the same episode (test went
                    # 1->2 prompts). Verified progress still resets it via
                    # the _reconcile verified path.
                    pass
            elif starter is not None:
                graph, targets, checks = survival_planner.validate_candidate(starter, goal, evidence, targets, local_probe=True)
                for n in graph:
                    if n["id"] in iron_roles:
                        n["iron_role"] = iron_roles[n["id"]]
                    if underground:
                        n["underground_finish"] = True
                reason = "在服务端确认的安全站位完成熔炼和合成" if underground else (picked[1] if tried_skill else "")
                decision_source = "rule_starter"
            elif local_route and (seek or run.get("surveys", 0) < 3):
                graph, targets, checks = [survival_planner.survey(mark, evidence, seek=seek, baritone=baritone)], {}, []
                reason = reason or (picked[1] if tried_skill else "") or "附近没有铁镐路线所需的可见材料，先由游戏端探索"
                decision_source = "rule_survey"
            else:
                # Original graph-mode tail (mode==off, or AI caps exhausted,
                # or non-local milestones): one model graph, no retry loop.
                prompt = survival_planner.prompt_for(goal, title, evidence, targets, observation, run["reason"],
                                                     knowledge_text=self._knowledge_text(run, evidence, targets, goal, observation=observation))
                text = await asyncio.wait_for(self.generate(adapter, prompt), 75)
                if run["state"] != "running" or run["version"] != version:
                    return
                raw = parse_plan(text)
                graph, bound, checks = survival_planner.validate_candidate(raw, goal, evidence, targets)
                if any(n.get("provider_options") for n in graph):
                    raw_provider_plan, provider_targets = raw, targets
                targets = bound
                reason = ""
                decision_source = "ai_graph" if mode != "off" else "rule_terrain"
            for i in range(0, len(checks), 128):
                validated = await self._query(adapter, run, "validate", checks=checks[i:i + 128])
                if validated.get("invalid") != []:
                    raise PlanError("无效物品或原版配方：" + ", ".join(validated.get("invalid", [])[:8]))
        except (PlanError, TimeoutError) as exc:
            graph, targets = [survival_planner.survey(mark, evidence, seek=seek, baritone=baritone)], {}
            reason = f"模型未给出可执行子图：{exc}"
            decision_source = "rule_survey"
        if run["state"] == "running" and run["version"] == version:
            history = [*run.get("history", []), *[{"id": n["id"], "title": n["title"], "evidence": n.get("evidence", [])}
                       for n in run["nodes"] if n["state"] == "verified"]]
            if run.get("milestone"):
                reason = reason or f"铁镐之后的里程碑：{survival_planner.tables.MILESTONE_GOALS[run['milestone']]['title']}"
            tick = evidence.get("tick") if isinstance(evidence.get("tick"), int) else run.get("tick_ms", 0)
            decisions = [*run.get("ai_decisions", []), {"tick": tick, "source": decision_source, "reason": str(reason)[:200]}][-64:]
            self._update(run, nodes=graph, targets=targets, needs_replan=False, reason=reason, history=history[-128:],
                         provider_plan=raw_provider_plan if any(n.get("provider_options") for n in graph) else None,
                         provider_targets=provider_targets, provider_excluded=[],
                         decision_source=decision_source, ai_decisions=decisions,
                         skill_select_calls=run.get("skill_select_calls", 0),
                         ai_graph_calls=run.get("ai_graph_calls", 0), ai_code_calls=run.get("ai_code_calls", 0),
                         unproductive=run.get("unproductive", 0) + (0 if graph[0].get("survey") else 1))

    # -- knowledge helper shared by skill/graph/code tiers ------------------
    def _knowledge_text(self, run, evidence, targets, goal, observation=None):
        """Static + run-memory knowledge, plus lazy WorldMind snapshot search.

        Never raises: any provider failure degrades to static/run text (or "").
        The runner has no WorldMind handle of its own; the coordinator is
        fetched lazily via worldmind.get_worldmind_coordinator() and its
        ``search`` result is folded in silently.
        """
        try:
            from .world_knowledge import WorldKnowledge
            coordinator = None
            try:
                from .worldmind import get_worldmind_coordinator
                coordinator = get_worldmind_coordinator()
            except Exception:
                coordinator = None
            def _snapshot():
                if coordinator is None:
                    return {}
                # Coordinator exposes snapshots dict + search(); prefer the
                # in-memory snapshot so freshness (synced_at_ms) is carried.
                snaps = getattr(coordinator, "snapshots", None)
                if isinstance(snaps, dict) and snaps:
                    snap = next(iter(snaps.values()))
                    return snap if isinstance(snap, dict) else {}
                return {}
            def _snapshot_search(query, limit):
                # Adapt coordinator.search(server_id, query, limit) when the
                # WorldKnowledge snapshot lane found nothing.
                if coordinator is None or not run.get("server_id"):
                    return []
                try:
                    result = coordinator.search(run["server_id"], query, limit)
                    rows = result.get("results") if isinstance(result, dict) else result
                    return rows or []
                except Exception:
                    return []
            kb = WorldKnowledge(survival_planner.tables, snapshot_getter=_snapshot,
                                run_getter=lambda: run, server_id=run.get("server_id", ""))
            text = kb.context_for(goal, evidence, targets)
            if not text:
                # Lazy search fallback through the coordinator.
                query = ""
                if isinstance(goal, dict) and goal.get("mark"):
                    query = str(goal["mark"])
                rows = _snapshot_search(query, 4) if query else []
                lines = []
                for row in rows[:4]:
                    if isinstance(row, dict):
                        lines.append(f"- [worldmind] {row.get('name') or row.get('node_id') or '节点'}: "
                                     f"{str(row)[:300]}")
                text = "\n".join(lines)
            return text or ""
        except Exception:
            return ""

    async def _choose_graph(self, adapter, run, evidence, targets, observation, goal, title, *, baritone=False):
        """Graph tier: prompt_for -> generate -> parse -> validate, one retry.

        Returns ((graph,targets,checks)|None, reason, raw_plan, raw_targets).
        A PlanError appends a short error summary and retries once.
        """
        run["ai_graph_calls"] = run.get("ai_graph_calls", 0) + 1
        knowledge = self._knowledge_text(run, evidence, targets, goal, observation=observation)
        prompt = survival_planner.prompt_for(goal, title, evidence, targets, observation,
                                             run.get("reason", ""), knowledge_text=knowledge)
        last_reason = ""
        for attempt in range(2):
            try:
                text = await asyncio.wait_for(self.generate(adapter, prompt), AI_GRAPH_TIMEOUT)
                if run["state"] != "running":
                    return None, "", None, None
                raw = parse_plan(text)
                graph, bound, checks = survival_planner.validate_candidate(raw, goal, evidence, targets)
                if baritone and not survival_planner.baritone_supported(graph):
                    bad = sorted({step.get("op") for node in graph for step in node["actions"]
                                  if step.get("op") not in survival_planner.BARITONE_SUPPORTED_OPS})
                    raise PlanError("Baritone 不支持的动作：" + ", ".join(bad)
                                    + "；只允许 goto/survey_terrain/dig_block/collect_items/craft/place_block/furnace_process")
                raw_plan = raw if any(n.get("provider_options") for n in graph) else None
                return (graph, bound, checks), "", raw_plan, targets if raw_plan else None
            except (PlanError, TimeoutError, RuntimeError, ValueError) as exc:
                last_reason = f"模型图规划失败：{exc}"
                prompt = prompt + f"\n上一次输出非法：{exc}。请只返回合法 JSON 图，不要解释。"
                continue
        return None, last_reason, None, None

    async def _choose_code(self, adapter, run, evidence, targets, observation, goal, title):
        """Code tier: code_prompt -> generate -> run_code contract validation.

        Returns ((graph,targets,checks)|None, reason, raw_plan, raw_targets).
        Static guardrails reject leading '/' command text and node/system
        import markers before the single-node graph is validated.
        """
        run["ai_code_calls"] = run.get("ai_code_calls", 0) + 1
        knowledge = self._knowledge_text(run, evidence, targets, goal, observation=observation)
        prompt = survival_planner.code_prompt(goal, title, evidence, targets, observation,
                                              run.get("reason", ""), knowledge_text=knowledge)
        try:
            text = await asyncio.wait_for(self.generate(adapter, prompt), AI_CODE_TIMEOUT)
            if run["state"] != "running":
                return None, "", None, None
            payload = parse_plan(text)
            if not isinstance(payload, dict) or set(payload) - {"language", "code", "timeout_seconds", "expected"}:
                raise PlanError("run_code 载荷字段不合法")
            code = payload.get("code")
            if not isinstance(code, str) or not code.strip():
                raise PlanError("run_code code 不能为空")
            lowered = code.lower()
            if any(line.lstrip().startswith("/") for line in code.splitlines()):
                raise PlanError("run_code 拒绝行首 '/' 命令文本")
            if any(marker in lowered for marker in ("require(", "require (", "from node:", "import node",
                                                    "import os", "import sys", "child_process", "fs.", "__import__")):
                raise PlanError("run_code 拒绝模块/系统导入")
            from .task_graph import action as _action, predicate as _predicate
            step = _action({"op": "run_code", "language": payload.get("language"), "code": code,
                            "timeout_seconds": payload.get("timeout_seconds"),
                            "expected": payload.get("expected")})
            expected = [_predicate(item) for item in step["expected"]]
            # compile_graph's fields() rejects unknown node keys, so the
            # code_origin marker is stamped after validation (below), not here.
            node = {"id": "ai_code", "title": title or "AI 代码动作", "requires": [],
                    "produces": list(expected), "done_when": list(expected),
                    "actions": [step],
                    "budget": {"attempts": 1, "seconds": int(step["timeout_seconds"])}}
            raw = {"schema_version": 1, "objective": expected[0], "nodes": [node]}
            graph, bound, checks = survival_planner.validate_candidate(raw, goal, evidence, targets)
            for compiled in graph:
                compiled["code_origin"] = "ai_code"
            return (graph, bound, checks), "模型生成了受限代码动作", None, None
        except (PlanError, TimeoutError, RuntimeError, ValueError) as exc:
            return None, f"模型代码动作未通过校验：{exc}", None, None

    def _kb_context(self, run, evidence):
        """Read-only kb_context snapshot for the mod sandbox (pure data).

        Shape consumed by the mod: {entries, recipes, sources, known_sites}.
        Built from the static tables + the live run memory; the WorldMind
        snapshot layer is folded in when a coordinator is available.
        Never raises: any failure degrades to a static-only context.
        """
        try:
            from .world_knowledge import WorldKnowledge

            coordinator = None
            try:
                from .worldmind import get_worldmind_coordinator
                coordinator = get_worldmind_coordinator()
            except Exception:
                coordinator = None

            def _snapshot():
                if coordinator is None:
                    return {}
                snaps = getattr(coordinator, "snapshots", None)
                if isinstance(snaps, dict) and snaps:
                    snap = next(iter(snaps.values()))
                    return snap if isinstance(snap, dict) else {}
                return {}

            kb = WorldKnowledge(survival_planner.tables, snapshot_getter=_snapshot,
                                run_getter=lambda: run, server_id=run.get("server_id", ""))
            goal_text = ""
            try:
                goal_text = kb.context_for({"kind": "milestone", "mark": "nether_entered"}, evidence, {})
            except Exception:
                goal_text = ""
            entries = []
            for line in str(goal_text or "").splitlines():
                if line.strip():
                    entries.append({"title": line.strip()[:200], "text": line.strip()[:400]})
            recipes = {name: {"item": name, "materials": row.get("materials"),
                              "output": row.get("output"), "station": row.get("station")}
                       for name, row in (survival_planner.tables.RECIPES or {}).items()}
            sources = {name: {"blocks": list(blocks),
                              "tool": (survival_planner.tables.MINING_TOOL or {}).get(name)}
                       for name, blocks in (survival_planner.tables.BLOCK_SOURCES or {}).items()}
            sites = []
            try:
                known = kb.known_sites(run)
                for entry in known.get("entries", []) if isinstance(known, dict) else []:
                    sites.append({"title": entry.get("title", ""), "text": entry.get("text", "")})
            except Exception:
                sites = []
            return {"entries": entries[:50], "recipes": recipes,
                    "sources": sources, "known_sites": sites}
        except Exception:
            return {"entries": [], "recipes": {}, "sources": {}, "known_sites": []}


    def _capture_live_view(self):
        """Grab the bot client's current frame (called only on vision calls).

        The acceptance/smoke clients run under xvfb-run -a; discover the
        live display by walking this process tree for the newest Xvfb
        sibling, then x11grab one frame. Returns (png_bytes, display) or
        (None, reason). Never raises: vision is an enhancement, text
        observation remains the fallback.
        """
        try:
            import base64 as _b64
            import subprocess as _sp

            def _xvfb_displays():
                out = []
                try:
                    import glob as _glob
                    for sock in sorted(_glob.glob("/tmp/.X11-unix/X*")):
                        try:
                            out.append(int(sock.rsplit("X", 1)[1]))
                        except ValueError:
                            pass
                except Exception:
                    pass
                return out

            # Prefer the display whose window title is the multiplayer bot.
            # xvfb-run displays need their own XAUTHORITY file
            # (/tmp/xvfb-run.<rand>/Xauthority); without it xwininfo/ffmpeg
            # fail with "Authorization required" and vision silently never
            # fires (2026-12-13, map03-ai-vision). Map display -> auth file
            # by matching the Xvfb process cmdline.
            _auth_by_disp = {}
            try:
                import glob as _glob2
                for _cl in _glob2.glob("/proc/[0-9]*/cmdline"):
                    try:
                        _args = open(_cl, "rb").read().decode("utf-8", "replace").split("\x00")
                        _disp_arg = next((a for a in _args if a.startswith(":") and a[1:].isdigit()), None)
                        _auth_arg = next((a for a in _args if a.endswith("/Xauthority")), None)
                        if _disp_arg and _auth_arg:
                            _auth_by_disp[int(_disp_arg[1:])] = _auth_arg
                    except Exception:
                        pass
            except Exception:
                pass
            for disp in sorted(_xvfb_displays(), reverse=True):  # newest first
                env = {**__import__("os").environ, "DISPLAY": f":{disp}"}
                _auth = _auth_by_disp.get(disp)
                if _auth:
                    env["XAUTHORITY"] = _auth
                tree = _sp.run(["xwininfo", "-root", "-tree"], env=env,
                               capture_output=True, text=True, timeout=10)
                if "Multiplayer" not in (tree.stdout or ""):
                    continue
                import tempfile as _tf
                with _tf.NamedTemporaryFile(suffix=".png", delete=False) as tf:
                    tmp = tf.name
                grab = _sp.run(
                    ["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "x11grab",
                     "-video_size", "960x540", "-i", f":{disp}", "-frames:v", "1", tmp],
                    env=env, capture_output=True, timeout=30)
                if grab.returncode != 0:
                    continue
                data = open(tmp, "rb").read()
                try:
                    __import__("os").unlink(tmp)
                except OSError:
                    pass
                if data:
                    return _b64.b64encode(data).decode(), f":{disp}"
            return None, "no bot display found"
        except Exception as exc:  # never break planning for a screenshot
            return None, f"{type(exc).__name__}: {exc}"[:200]

    async def _choose_skill(self, adapter, run, evidence, targets, goal, title, seek, mode=None, *, baritone=False):
        """One opt-in model call that may pick a single atomic skill.

        Entered only when the local rule cannot produce a starter, or after
        repeated local failures. The model returns ``{skill, params}``;
        ``validate_skill_choice`` then enforces catalog membership, parameter
        schema, target binding and the op whitelist, and ``validate_candidate``
        compiles the single node. Any timeout, non-JSON, illegal id/param or
        failed graph validation returns ``(None, reason)`` so the caller falls
        back to the unchanged rule path. The run document is *not* written here:
        bumping its version would make ``_plan`` discard the plan it just built.
        """
        # One choice per failure episode: the marker only resets on verified
        # progress or on adopting a choice, so a stalled site cannot burn one
        # model call per tick. ``None`` marks "not tried in this episode".
        if run.get("skill_select_at") is not None and run.get("skill_select_at") == run.get("local_failures", 0):
            return None, ""
        options = survival_planner.goal_candidates(targets, seek, evidence=evidence, baritone=baritone)
        if not options:
            return None, ""
        run["skill_select_at"] = run.get("local_failures", 0)
        run["skill_select_calls"] = run.get("skill_select_calls", 0) + 1
        knowledge = self._knowledge_text(run, evidence, targets, goal)
        # Vision-on-call (2026-12-13): only when the generator declares a
        # vision model (``generate.vision_model`` truthy) do we capture a
        # frame and switch to the vision prompt; otherwise the text path
        # runs unchanged. Capture failure degrades to text, never blocks.
        _vision_model = getattr(self.generate, "vision_model", None)
        _vision_b64 = None
        if _vision_model:
            _vision_b64, _disp = self._capture_live_view()
            if _vision_b64:
                prompt = survival_planner.skill_choice_prompt_with_vision(
                    goal, title, evidence, targets, options, run.get("reason", ""),
                    knowledge_text=knowledge)
            else:
                prompt = survival_planner.skill_choice_prompt(
                    goal, title, evidence, targets, options, run.get("reason", ""),
                    knowledge_text=knowledge)
        else:
            prompt = survival_planner.skill_choice_prompt(goal, title, evidence, targets, options, run.get("reason", ""),
                                                          knowledge_text=knowledge)
        banner = "模型未给出可执行技能："
        try:
            if _vision_b64:
                text = await asyncio.wait_for(
                    self.generate(adapter, prompt, _image_b64=_vision_b64), AI_SKILL_TIMEOUT)
            else:
                text = await asyncio.wait_for(self.generate(adapter, prompt), AI_SKILL_TIMEOUT)
            if run["state"] != "running":
                return None, ""
            choice = survival_planner.validate_skill_choice(parse_plan(text), options, targets)
            built = survival_planner.choice_plan(choice, evidence, targets)
            if isinstance(built, dict) and built.get("survey"):
                # A survey skill has no inventory predicate; it is dispatched and
                # settled by its receipt, exactly like the local fallback node.
                if run["state"] != "running":
                    return None, ""
                if _vision_b64:
                    run["last_vision_display"] = _disp
                return ([built], {}, []), f"模型选择了技能 {choice['skill']}"
            graph, bound, checks = survival_planner.validate_candidate(built, goal, evidence, targets)
            for i in range(0, len(checks), 128):
                validated = await self._query(adapter, run, "validate", checks=checks[i:i + 128])
                if validated.get("invalid") != []:
                    raise PlanError("无效物品或原版配方：" + ", ".join(validated.get("invalid", [])[:8]))
            if run["state"] != "running":
                return None, ""
            return (graph, bound, []), f"模型选择了技能 {choice['skill']}"
        except (PlanError, TimeoutError, RuntimeError, ValueError) as exc:
            return None, f"{banner}{exc}"

    def _terrain_route(self, run, evidence, starter, seek):
        # Reads self.limits so one run's snapshot drives every terrain budget;
        # the module-level defaults stay for callers that never build a runner.
        inv = evidence.get("inventory", {})
        route = run.get("terrain_route")
        nodes = {n["id"] for n in starter.get("nodes", [])} if starter else set()
        health = evidence.get("health", 20)
        if not route and seek == "stone" and starter is None and "stair_refusal" in run:
            return survival_planner.terrain_plan("survey_terrain", seek="stone")
        # A hazard stop or an exhausted site is stronger than any remaining
        # descent budget: walk the recorded route out before planning anything
        # else. Both are real results handed back by the JS action.
        if (route in {"stair", "mine"}
                and run.get("terrain_stop_reason") in TERRAIN_HAZARD_STOPS | TERRAIN_SITE_STOPS):
            return survival_planner.terrain_plan("stair_exit", active_route="stair_route")
        if route == "stair":
            if run.get("terrain_iron_target") and seek == "iron_ore" and "tools_raw_iron" in nodes:
                # The staircase itself exposed the vein: mine it instead of
                # climbing back out first.
                return None
            if "tools_cobblestone" in nodes and inv.get("minecraft:cobblestone", 0) < 3:
                return None
            # A confirmed pickup from the face this route exposed permits one
            # short side-wall check before abandoning the already-cut stairs.
            if (seek == "stone" and 0 < inv.get("minecraft:cobblestone", 0) < 3
                    and health >= CAVE_STOP_HEALTH and run.get("stair_stone_recheckable")
                    and any(n["id"] == "tools_cobblestone" and n["state"] == "verified"
                            for n in run.get("nodes", []))
                    and any(a.get("target") == "stair_stone" for n in run.get("nodes", [])
                            if n["id"] == "tools_break_cobblestone" and n["state"] == "verified"
                            for a in n["actions"])):
                run.pop("stair_stone_recheckable", None)
                recheck = survival_planner.terrain_plan("soil_staircase")
                recheck[0]["title"] = "在原台阶复查相邻石面"
                return recheck
            return survival_planner.terrain_plan("stair_exit", active_route="stair_route")
        if route == "mine":
            if seek == "iron_ore" and "tools_raw_iron" in nodes:
                return None
            # A hazard stop (low health, water/lava ahead, a steep drop) must end
            # the shaft and walk the recorded route back out. Health is read
            # from the evidence too, so a wounded Bot does not keep descending
            # just because the last receipt had no stop reason.
            if (run.get("terrain_stop_reason") in TERRAIN_HAZARD_STOPS
                    or health < CAVE_STOP_HEALTH):
                return survival_planner.terrain_plan("stair_exit", active_route="stair_route")
            # One descent node already mines the ore it exposes in place.
            if seek == "iron_ore" and run.get("mine_continue"):
                return survival_planner.terrain_plan("mine_descent")
            if run.get("shaft_resume") and run["shaft_resume"] < SHAFT_RESUME_LIMIT:
                # An interrupted descent keeps its recorded treads. Continuing is
                # strictly cheaper than climbing out and re-cutting the same
                # column from the surface: round 72 paid 60.26 s on exactly one
                # canceled descent (20.5% of the run) only to re-descend the same
                # shaft, and it is the single largest block of non-progress in
                # that round. The limit keeps a descent that is cancelled on
                # every attempt from replacing the exit forever.
                return survival_planner.terrain_plan("mine_descent")
            return survival_planner.terrain_plan("stair_exit", active_route="stair_route")
        if route == "cave":
            missing = 3 - inv.get("minecraft:iron_ingot", 0)
            if inv.get("minecraft:raw_iron", 0) < missing:
                if "tools_raw_iron" in nodes:
                    return None
                # Health wins over "keep looking": under the mining floor the
                # cave inspection must not continue into the dark.
                if (health < CAVE_STOP_HEALTH
                        or run.get("terrain_stop_reason") in TERRAIN_HAZARD_STOPS):
                    return survival_planner.terrain_plan("cave_exit", active_route="cave_route")
                if run.get("cave_continue"):
                    return survival_planner.terrain_plan("cave_inspect", active_route="cave_route")
            return survival_planner.terrain_plan("cave_exit", active_route="cave_route")
        # A safe mouth seen while surveying is a stop-and-enter signal, not
        # another reason to keep walking.
        if starter is None and seek == "iron_ore" and run.get("cave_spotted"):
            return survival_planner.terrain_plan("cave_enter", "cave_inspect")
        if starter is None and seek == "iron_ore" and run.get("terrain_surface_ore"):
            # A surface ore face is stronger than any cave: do not walk away
            # from it. Returning `survey_terrain` here (the old behaviour) sent
            # the Bot walking again even though the *reason* it had a target was
            # that it had already seen the face; the survey then had to see it a
            # second time before anything was dug. Returning None lets the
            # already-built dig plan (`terrain_iron`) run instead.
            #
            # The flag is only meaningful while the exact face is still on
            # record: `_plan` drops `terrain_iron_target` when the server no
            # longer confirms that block. A flag without a target must therefore
            # be discarded and the normal cave-first order resumed, otherwise it
            # suppresses every cave attempt for the rest of the run.
            if run.get("terrain_iron_target"):
                return None
            run.pop("terrain_surface_ore", None)
        if (seek == "stone" and starter is None and inv.get("minecraft:wooden_pickaxe")
                and not inv.get("minecraft:stone_pickaxe") and not run.get("terrain_surface_retry")
                and inv.get("minecraft:cobblestone", 0) < 3):
            # Never replace a confirmed stone-mining plan with exploratory digging.
            return survival_planner.terrain_plan("soil_staircase")
        if starter is None and seek == "iron_ore":
            # Cave first, by construction: the shaft is only reachable through
            # `cave_descent_allowed`, which needs several consecutive "no mouth
            # anywhere" results. A mouth that was seen but unsafe or unreachable
            # sends the Bot to another area instead of into a blind shaft.
            #
            # The gate must be asked *before* offering another scan. Round 89
            # offered `cave_enter` unconditionally whenever the relocation flag
            # was clear, so the gate was only consulted on the one plan that
            # followed a failed scan - and the survey that followed reset the
            # flag again. Three bursts of three scans, 365 s, and the shaft
            # budget was never even evaluated.
            if (not run.get("terrain_mine_tried") and inv.get("minecraft:stone_pickaxe")
                    and health > CAVE_STOP_HEALTH
                    and survival_planner.cave_descent_allowed(run, self.limits)):
                # This is a bounded *local* probe after the natural search budget,
                # not a target Y. Its worker first checks exposed ore and walkable
                # downhill terrain, and switches to walking at an open passage.
                # A shaft that just ended on a hazard may not be reopened at the
                # same site: round 95 cut the same wall into the same water four
                # times in a row, 6 s per cycle, because `stair_exit` cleared the
                # stop reason. Only a survey that really relocated clears
                # `terrain_last_stop`, so this gate is "has the Bot moved since
                # the water?".
                if run.get("terrain_last_stop") in TERRAIN_HAZARD_STOPS:
                    return None
                # A usable spare plan already takes priority above this branch.
                # Ingredients alone do not prove a reachable workbench or a
                # place to put one. Try one real terrain survey before falling
                # back to the same bounded descent used without spare materials.
                if (not run.get("shaft_spare_site_surveyed")
                        and inv.get("minecraft:stone_pickaxe", 0) < 2
                        and run.get("spare_tool_failures", 0) < SPARE_TOOL_FAILURE_LIMIT
                        and survival_planner.spare_tool_possible(evidence)):
                    run["shaft_spare_site_surveyed"] = True
                    survey = survival_planner.terrain_plan("survey_terrain", seek=seek)
                    survey[0]["title"] = "换位寻找可用的工作台位置"
                    return survey
                return survival_planner.terrain_plan("mine_descent")
            if health >= CAVE_ENTER_HEALTH and not run.get("terrain_surface_retry"):
                return survival_planner.terrain_plan("cave_enter", "cave_inspect")
            if run.get("terrain_mine_tried") and run.get("relocations", 0) >= self.limits.MAX_RELOCATIONS:
                return None
        if starter is None and seek:
            return survival_planner.terrain_plan("survey_terrain", seek=seek)
        return None

    def _record_terrain_duration(self, run, op, state, reason):
        if op not in {"mine_descent", "stair_exit", "soil_staircase"}:
            return
        sent = (run.get("inflight") or {}).get("sent")
        elapsed = round(max(0, self.clock() - sent), 3) if isinstance(sent, (float, int)) else None
        entry = dict(operation=op, seconds=elapsed, state=state, reason=str(reason or state)[:180])
        run["terrain_history"] = [*run.get("terrain_history", [])[-49:], entry]
        logger.info("MineAstr terrain %s", entry)

    @staticmethod
    def _stair_horizontal(point):
        return isinstance(point, dict) and all(type(point.get(axis)) is int for axis in "xz")

    def _remember_stair_refusal(self, run, origin):
        site = {axis: origin[axis] for axis in "xz"}
        sites = run.get("stair_refused_sites", [])
        if site not in sites:
            run["stair_refused_sites"] = [*sites[-11:], site]

    def _terrain_finished(self, run, node, state, message="", receipt=None):
        op = node["actions"][0]["op"]
        receipt = receipt or {}
        self._record_terrain_duration(run, op, state, receipt.get("stop_reason") or message)
        if (op == "soil_staircase" and not run.get("terrain_route")
                and (state != "completed" or (receipt.get("return_required") is False
                     and receipt.get("depth") == 0 and not receipt.get("target")))):
            # Preserve more than the last failed site. Otherwise A→B→A
            # resets the per-site retry count indefinitely.
            origin = next((point for point in (receipt.get("position"), (run.get("inflight") or {}).get("origin"),
                           run.get("survey_cell")) if self._stair_horizontal(point)), {})
            run["stair_refusal"] = origin
            run["stair_relocations"] = 0
            if origin:
                self._remember_stair_refusal(run, origin)
        if op == "survey_terrain" and state == "failed" and receipt.get("terminal_hazard") in {
            "unsafe_survey_liquid", "unconfirmed_water_landing", "survey_damage_limit",
        }:
            node.update(state="blocked", reason=str(message or "地形观察触及安全上限，停止派发")[:180])
            self._update(run, inflight=None, needs_replan=False, state="blocked", reason=node["reason"],
                         local_failures=run.get("local_failures", 0) + 1)
            return
        if op == "cave_enter":
            # An attempt is charged when it settles, whatever the outcome. The
            # counter is monotonic across the run: round 89 re-armed it from
            # three different places (a completed relocation, a successful
            # entry, the shaft that entry unlocked) and spent 365 s on nine
            # scans of the same three sectors. See
            # `survival_planner.cave_descent_allowed`.
            run["iron_natural_rounds"] = run.get("iron_natural_rounds", 0) + 1
            started = run.pop("cave_search_started", None)
            if isinstance(started, (int, float)):
                run["cave_search_spent"] = round(
                    float(run.get("cave_search_spent", 0) or 0) + max(0.0, self.clock() - started), 3)
        if op == "cave_inspect":
            run["cave_continue"] = state == "completed" and receipt.get("can_continue") is True
            target = receipt.get("target")
            if state == "completed" and isinstance(target, dict) and all(type(target.get(axis)) is int for axis in "xyz"):
                run["cave_wall_target"] = [target[axis] for axis in "xyz"]
            else:
                run.pop("cave_wall_target", None)
        if op == "mine_descent":
            # The attempt counter is deliberately NOT reset here. Round 89 lost
            # 365 s because leaving a shaft re-armed the cave-search budget and
            # sent the Bot back to scan the same area; see
            # `survival_planner.cave_descent_allowed`.
            run["terrain_mine_tried"] = True
            stop = receipt.get("stop_reason") if isinstance(receipt, dict) else None
            if state == "completed" and stop == "no_safe_start":
                # Round 94: the client refused to start the shaft (a spruce
                # canopy, `floor:spruce_leaves` x4) and cut nothing. Recording
                # `terrain_route = "mine"` here made the next plan choose
                # `stair_exit`, which then blocked with "没有可用的原路返回记录"
                # - a return route for a hole that was never dug. A refused
                # START is a site answer: charge the site, clear the route, and
                # let the next plan relocate.
                run["terrain_mine_tried"] = True
                run["site_blocks"] = run.get("site_blocks", 0) + 1
                run["terrain_surface_retry"] = True
                run.pop("terrain_route", None)
                run.pop("shaft_resume", None)
                run.pop("mine_continue", None)
                run.pop("terrain_stop_reason", None)
                node["reason"] = (f"下行起点不合格（{stop}）y={receipt.get('position', {}).get('y', '?')}；"
                                  f"{receipt.get('start_refused') or stop}")[:180]
                if run.get("site_blocks", 0) >= self.limits.MAX_SITE_BLOCKS:
                    run["site_blocks"] = 0
                    run.pop("cave_spotted", None)
                # The node has to settle, or `_advance` re-dispatches the same
                # mine_descent on the next tick: round 97 then logged the
                # identical refusal 500 times in a row. `done` is the terrain
                # equivalent of "settled with a result" (see the completed
                # branch below), and `needs_replan` sends the next plan to the
                # survey that the site charge calls for.
                node.update(state="done", reason=node["reason"])
                self._update(run, inflight=None, needs_replan=True, reason=node["reason"])
                return
            run["mine_continue"] = state == "completed" and receipt.get("can_continue") is True
            if state != "completed":
                # An interrupted shaft is not a spent site. The JS descent
                # persists every tread it cut, so the next plan must continue
                # that shaft instead of walking back to the surface: round 72
                # paid 60.26 s (20.5% of the whole run) on a canceled descent
                # and then re-dispatched the same descent from the top.
                run["terrain_route"] = "mine"
                run["shaft_resume"] = run.get("shaft_resume", 0) + 1
                run.pop("terrain_stop_reason", None)
        if state == "completed":
            # A descent that stopped on iron, or on a hazard, must hand the exact
            # observation to the next plan instead of silently continuing.
            stop = receipt.get("stop_reason")
            if isinstance(stop, str) and stop:
                run["terrain_stop_reason"] = stop[:40]
                # Keep the hazard answer past the return leg. `stair_exit`
                # clears `terrain_stop_reason` on a clean return (the shaft is
                # gone, so the reason has no live consumer), but the *next* plan
                # still has to know it must not reopen the same site: round 95
                # cut the same wall into the same water four times in a row.
                if stop in TERRAIN_HAZARD_STOPS:
                    run["terrain_last_stop"] = stop
                    run.pop("terrain_stop_cell", None)
                    run.pop("terrain_stop_anchor", None)
                    site = receipt.get("position")
                    if isinstance(site, dict) and all(type(site.get(axis)) is int for axis in "xyz"):
                        run["terrain_stop_cell"] = {axis: site[axis] for axis in "xyz"}
                    if op == "mine_descent":
                        anchor = receipt.get("anchor")
                        if isinstance(anchor, dict) and all(type(anchor.get(axis)) is int for axis in "xyz"):
                            run["terrain_stop_anchor"] = {axis: anchor[axis] for axis in "xyz"}
                        elif receipt.get("return_required") is False and "terrain_stop_cell" in run:
                            run["terrain_stop_anchor"] = run["terrain_stop_cell"]
            else:
                run.pop("terrain_stop_reason", None)
            iron = receipt.get("target") if stop == "iron_visible" else None
            ore_name = str(receipt.get("target_name") or receipt.get("iron_block") or "iron_ore").removeprefix("minecraft:")
            if (isinstance(iron, dict) and ore_name in {"iron_ore", "deepslate_iron_ore"}
                    and all(type(iron.get(axis)) is int and abs(iron[axis]) <= 30_000_000 for axis in "xyz")):
                run["terrain_iron_target"] = {**{axis: iron[axis] for axis in "xyz"},
                                              "dimension": "minecraft:overworld", "name": ore_name}
            else:
                run.pop("terrain_iron_target", None)
            if op == "survey_terrain":
                entrance = receipt.get("cave_entrance")
                if (isinstance(entrance, dict)
                        and all(type(entrance.get(axis)) is int and abs(entrance[axis]) <= 30_000_000 for axis in "xyz")):
                    run["cave_spotted"] = {**{axis: entrance[axis] for axis in "xyz"},
                                           "dimension": "minecraft:overworld"}
                else:
                    run.pop("cave_spotted", None)
                # A bare ore face seen during the walk stops the survey right
                # there, but the receipt used to carry only the new position, so
                # the planner walked on and surveyed again. The client now adds
                # `resource_seen`/`target`/`target_name`; handing the exact face
                # to the planner makes the very next plan a verified dig.
                face = receipt.get("target") if receipt.get("resource_seen") is True else None
                ore = str(receipt.get("target_name") or "").removeprefix("minecraft:")
                if (isinstance(face, dict) and ore in {"iron_ore", "deepslate_iron_ore"}
                        and all(type(face.get(axis)) is int and abs(face[axis]) <= 30_000_000 for axis in "xyz")):
                    run["terrain_iron_target"] = {**{axis: face[axis] for axis in "xyz"},
                                                  "dimension": "minecraft:overworld", "name": ore}
                    run["terrain_surface_ore"] = True
                else:
                    run.pop("terrain_surface_ore", None)
                    run.pop("terrain_iron_target", None)
        if state != "completed":
            node.update(state="blocked", reason=str(message or "地形技能未达成")[:180])
            run["local_failures"] = run.get("local_failures", 0) + 1
            run.pop("skill_select_at", None)
            if op in {"stair_exit", "cave_exit"}:
                self._update(run, inflight=None, needs_replan=False, state="blocked", reason=node["reason"])
                return
            if op in {"soil_staircase", "cave_enter", "cave_inspect"}:
                # Two blocked attempts at one target mean relocate; this is the
                # counter both `_terrain_route` and the survey cap read.
                run["site_blocks"] = run.get("site_blocks", 0) + 1
            if op in {"soil_staircase", "cave_enter"}:
                run["terrain_surface_retry"] = True
            if op == "cave_enter":
                # A cave failure is classified, not just counted. `no_mouth`
                # says something about the area and may eventually justify a
                # shaft; `mouth_unsafe`/`entry_failed` say something about one
                # entrance and must send the Bot to another area instead.
                reason = survival_planner.cave_failure_reason(message, receipt)
                run["cave_entry_failures"] = run.get("cave_entry_failures", 0) + 1
                run["cave_last_reason"] = reason
                nearest = survival_planner.cave_nearest(message)
                if nearest is not None:
                    run["cave_nearest"] = nearest
                # How many *distinct* sweep sectors the client searched. A
                # repeated scan from one cell is one observation, so the shaft
                # gate needs this number as well as the streak. It stays 0 when
                # the client does not report a sector (older build), and the
                # planner then falls back to the attempt-based rule.
                sectors = survival_planner.cave_sectors(message)
                if sectors:
                    run["cave_sectors_searched"] = max(int(run.get("cave_sectors_searched", 0) or 0), sectors)
                run["cave_absence_streak"] = (run.get("cave_absence_streak", 0) + 1
                                              if reason in survival_planner.tables.CAVE_ABSENCE_REASONS else 0)
                self._cave_event(run, "failed", reason=reason,
                                 nearest=survival_planner.cave_nearest(message),
                                 sectors=run.get("cave_sectors_searched", 0),
                                 detail=str(message or "")[:120])
                # The spotted mouth was already attempted; do not re-enter the
                # same entrance from the next plan.
                run.pop("cave_spotted", None)
            if op == "survey_terrain":
                # A failed relocation counts against the two-relocation budget
                # that guards the single permitted dry descent.
                run["relocations"] = run.get("relocations", 0) + 1
            if run.get("site_blocks", 0) >= self.limits.MAX_SITE_BLOCKS and op != "survey_terrain":
                run["site_blocks"] = 0
                run["terrain_surface_retry"] = True
                run.pop("cave_spotted", None)
        else:
            node.update(state="done", reason="已执行，资源仍由服务端背包或方块证据核验")
            if op == "soil_staircase":
                result = receipt
                if result.get("return_required") is False and result.get("depth") == 0:
                    # A local stone face or an outdoor downhill walk creates
                    # no shaft to climb out of. Keep the face as a dig hint.
                    run.pop("terrain_route", None)
                    run.pop("terrain_stop_reason", None)
                    if result.get("target") is None:
                        run["terrain_surface_retry"] = True
                else:
                    run["terrain_route"] = "stair"
                run["stair_stone_recheckable"] = result.get("stone_recheckable") is True
                point = result.get("target")
                block = result.get("stone_block")
                if (result.get("stone_exposed") is True and block in ("stone", "cobblestone") and isinstance(point, dict)
                        and all(type(point.get(axis)) is int and abs(point[axis]) <= 30_000_000 for axis in "xyz")):
                    run["stair_stone_target"] = {**{axis: point[axis] for axis in "xyz"},
                                                 "dimension": "minecraft:overworld", "name": block}
                else:
                    run.pop("stair_stone_target", None)
                depth = result.get("depth")
                # The upper bound comes from the mod's own budget, not a
                # hardcoded 6: raising the descent limit must not make a real
                # deep descent report as "no description".
                if type(depth) is int and 0 <= depth <= self.limits.MAX_REPORTED_DEPTH:
                    stop = result.get("stop_reason")
                    if stop == "iron_visible":
                        stone = "前方已露出铁矿"
                    elif stop == "depth_limit":
                        stone = "连续下挖到上限仍未见石，判该点失败并换点"
                        # Four steps without stone is a site failure, so the
                        # next plan must survey instead of reopening here.
                        run["terrain_surface_retry"] = True
                        run["site_blocks"] = run.get("site_blocks", 0) + 1
                    elif stop == "sand_below":
                        stone = "下一格是沙，立即换点"
                        run["terrain_surface_retry"] = True
                        run["site_blocks"] = run.get("site_blocks", 0) + 1
                    elif result.get("stone_exposed") is True:
                        stone = "前方已露出石面"
                    else:
                        stone = "前方未确认石面"
                    node["reason"] = f"实际下行 {depth} 格；{stone}，材料由服务端背包核验"
            if op == "mine_descent":
                # A refused first cut can leave the Bot standing on the original
                # dry anchor without a return route. Relocate from there instead
                # of dispatching an exit for a shaft that was never entered.
                returned_to_anchor = (receipt.get("return_required") is False
                                      and receipt.get("can_continue") is False
                                      and run.get("terrain_stop_reason") in TERRAIN_HAZARD_STOPS | TERRAIN_SITE_STOPS)
                if returned_to_anchor:
                    run.pop("terrain_route", None)
                    run.pop("terrain_stop_reason", None)
                    run.pop("shaft_resume", None)
                    run["terrain_surface_retry"] = True
                else:
                    run["terrain_route"] = "mine"
                # `soil_staircase` reported depth, so every descent looked alike
                # and a shallow shaft could not be diagnosed from the log.
                stop = receipt.get("stop_reason")
                depth = receipt.get("depth")
                # A sighting isn't an inventory check. The next plan reads
                # the live bag and the exact face before dispatching a dig.
                # The mod now reports which candidate cuts it refused and why.
                # Without surfacing them, "no_safe_cut" stays a dead end: the
                # log cannot tell a wet wall from a protected tread.
                refused = receipt.get("cut_refused")
                why = ""
                if isinstance(refused, list) and refused:
                    why = "；拒绝原因 " + ",".join(str(item)[:24] for item in refused[:4])
                if isinstance(stop, str) and stop:
                    node["reason"] = (f"下行到 y={receipt.get('position', {}).get('y', '?')}；"
                                      f"停止原因 {stop}{why}")[:180]
                elif type(depth) is int:
                    node["reason"] = f"下行到 y={receipt.get('position', {}).get('y', '?')}；继续可挖"
            if op == "cave_enter":
                run["terrain_route"] = "cave"
                # `iron_natural_rounds` and `cave_search_spent` stay. Entering a
                # cave is progress on the route, but it is not evidence that the
                # *area* deserves another scan later: round 89 re-armed its
                # search budget exactly here, exited the cave, and scanned the
                # same three sectors again.
                #
                # The absence streak is different - it describes the last area
                # only. Two different entrances failing for safety reasons must
                # not add up to "this area has no cave".
                run.pop("cave_absence_streak", None)
                run.pop("cave_wall_target", None)
                run.pop("cave_spotted", None)
                self._update(run, inflight=None, needs_replan=False)
                return
            if op in {"stair_exit", "cave_exit"}:
                # A clean return to the surface clears the live stop reason;
                # `terrain_last_stop` keeps the hazard answer for the next plan
                # (seeded above when the descent settled). Only a survey that
                # really relocated clears it.
                if (op == "stair_exit" and run.get("terrain_route") == "mine"
                        and run.get("terrain_last_stop") in TERRAIN_HAZARD_STOPS):
                    exit_cell = receipt.get("position")
                    if isinstance(exit_cell, dict) and all(type(exit_cell.get(axis)) is int for axis in "xyz"):
                        run.setdefault("terrain_stop_anchor", {axis: exit_cell[axis] for axis in "xyz"})
                run.pop("terrain_route", None)
                run.pop("stair_stone_target", None)
                run.pop("stair_stone_recheckable", None)
                run.pop("cave_continue", None)
                run.pop("cave_wall_target", None)
                run.pop("mine_continue", None)
                run.pop("terrain_stop_reason", None)
                run.pop("terrain_iron_target", None)
                run.pop("terrain_surface_ore", None)
                run.pop("cave_spotted", None)
                run["terrain_surface_retry"] = True
                # NOTE: `terrain_mine_tried` stays set. Round 95's loop was
                # descent -> exit -> survey -> descent: the exit cleared the
                # route, the survey's cell bookkeeping re-armed the shaft gate,
                # and the next plan cut the same wall into the same water. The
                # gate is only re-opened by a survey that left the hazard cell
                # (see the `terrain_stop_cell` check below).
        if op == "survey_terrain":
            run.pop("terrain_surface_retry", None)
            position = (receipt.get("position") if isinstance(receipt, dict) else None) or {}
            new_cell = survey_counts_as_new_cell(run.get("survey_cell"), position)
            if "stair_refusal" in run:
                origin = run["stair_refusal"]
                sites = [origin, *run.get("stair_refused_sites", [])]
                new_cell = (state == "completed" and self._stair_horizontal(position)
                            and all(self._stair_horizontal(site)
                                    and sum((site[axis] - position[axis]) ** 2 for axis in "xz") >= 16
                                    for site in sites))
                if new_cell:
                    run.pop("stair_refusal")
                    run.pop("stair_relocations", None)
                else:
                    if not self._stair_horizontal(origin) and self._stair_horizontal(position):
                        run["stair_refusal"] = position
                        self._remember_stair_refusal(run, position)
                    run["terrain_surface_retry"] = True
                    run["stair_relocations"] = run.get("stair_relocations", 0) + 1
                    node["reason"] = "未离开被拒的台阶起点，继续换区"
                    if run["stair_relocations"] >= self.limits.MAX_RELOCATIONS:
                        self._update(run, inflight=None, needs_replan=False, state="blocked",
                                     reason="台阶起点被拒，换区达到上限，未确认水平移动至少 4 格")
                        return
            if run.get("terrain_last_stop") in TERRAIN_HAZARD_STOPS:
                # A shaft can run diagonally for many blocks. At round 314 the
                # first survey ended two cells from the opening, inside the old
                # shaft, but far from its wet end. Require separation from both
                # the opening and the hazard without counting vertical travel.
                endpoints = [run.get(key) for key in ("terrain_stop_anchor", "terrain_stop_cell")]
                endpoints = [p for p in endpoints if isinstance(p, dict)
                             and all(type(p.get(axis)) is int for axis in "xz")]
                relocated = (endpoints and all(type(position.get(axis)) is int for axis in "xz")
                             and sum(max(min(p[axis] for p in endpoints) - position[axis],
                                         position[axis] - max(p[axis] for p in endpoints), 0)
                                     for axis in "xz") > 3)
                if state == "completed" and relocated:
                    for key in ("terrain_mine_tried", "terrain_last_stop", "terrain_stop_cell", "terrain_stop_anchor"):
                        run.pop(key, None)
            elif new_cell:
                run.pop("terrain_mine_tried", None)
            # `site_blocks` used to be reset on *every* completed survey. A survey
            # only walks to a new observation point; it does not make a failed
            # staircase site workable. Round 113 showed the consequence: 23
            # `soil_staircase` failures in a row ("附近没有可安全下挖且可回程的
            # 台阶"), each one followed by a survey that cleared the counter, so
            # the two-block relocation threshold never fired and the run ended on
            # the survey cap instead. Only a survey that actually moved into a
            # different cell re-arms the site budget.
            if new_cell:
                run["site_blocks"] = 0
            run["survey_cell"] = {axis: position[axis] for axis in "xyz"
                                  if type(position.get(axis)) is int} or run.get("survey_cell")
            run["surveys"] = 0 if new_cell else run.get("surveys", 0) + 1
            # `surveys` alone cannot bound a run that keeps moving: it resets on
            # every new 4x4x4 cell, so round 62 walked 600+ blocks and issued 237
            # wood surveys in 660 s without ever tripping MAX_SURVEYS. A second,
            # monotonic counter charges every survey that produced no material,
            # however far it walked.
            run["barren_surveys"] = run.get("barren_surveys", 0) + 1
        if run.get("barren_surveys", 0) >= self.limits.MAX_BARREN_SURVEYS:
            self._update(run, inflight=None, needs_replan=False, state="blocked",
                         reason="连续观察未取得任何材料，停止空转并报告")
        elif run.get("surveys", 0) >= self.limits.MAX_SURVEYS:
            self._update(run, inflight=None, needs_replan=False, state="blocked",
                         reason="已用完换区观察次数，未发现可采材料")
        elif (run.get("relocations", 0) >= self.limits.MAX_RELOCATIONS and run.get("terrain_mine_tried")
              and not run.get("terrain_route")):
            # Two failed relocations and one dry descent are the whole budget.
            # Report honestly instead of walking another loop.
            self._update(run, inflight=None, needs_replan=False, state="blocked",
                         reason="换区两次并已干挖一次，仍未找到可采铁矿")
        else:
            self._update(run, inflight=None, needs_replan=True, reason=node["reason"])

    async def _dispatch(self, adapter, run, node, evidence):
        step = node["actions"][node["step"]]
        op = step["op"]
        args = {}
        underground = node.get("underground_finish") is True
        if underground and (evidence.get("dry_worksite") is not True or evidence.get("health", 0) < CAVE_STOP_HEALTH):
            run["underground_finish_failed"] = True
            self._update(run, needs_replan=True, reason="地下站位不再安全，改走原路返回")
            return
        if op in COORDINATE_ACTIONS:
            target = run["targets"].get(step["target"])
            block_name = (target or {}).get("name", "").removeprefix("minecraft:")
            recent_furnace = (op == "furnace_process" and block_name == "furnace"
                              and run.get("iron_stations", {}).get("furnace") == target)
            if underground and target:
                checked = await self._query(adapter, run, "evidence", targets={step["target"]: target})
                kind = "station_pockets" if op == "place_block" else "workstations"
                visible = ((checked.get("world_id"), checked.get("run_id"), checked.get("bot_uuid"))
                           == (run["world_id"], run["run_id"], run["bot_uuid"])
                           and checked.get("blocks", {}).get(step["target"]) == "minecraft:" + block_name
                           and step["target"] in checked.get(kind, []))
                if op == "place_block":
                    args["underground_station"] = True
                observed = {}
            elif recent_furnace or (target and op == "dig_block" and run.get("terrain_route") in {"stair", "mine"}
                    and target == (run.get("terrain_iron_target")
                                   or (run.get("stair_stone_target") if run.get("terrain_route") == "stair" else None))):
                # Recheck a remembered face or furnace against the server's
                # block type and visibility at the same coordinate.
                checked = await self._query(adapter, run, "evidence", targets={step["target"]: target})
                visible = ((checked.get("world_id"), checked.get("run_id"), checked.get("bot_uuid"))
                           == (run["world_id"], run["run_id"], run["bot_uuid"])
                           and checked.get("blocks", {}).get(step["target"]) == "minecraft:" + block_name)
                observed = {}
            else:
                observed = observed_targets(await self._query(adapter, run, "observe", distance=16))
                visible = target and any(all(t[k] == target[k] for k in ("x", "y", "z", "dimension")) for t in observed.values())
            if not visible or target["dimension"] != evidence["dimension"]:
                if underground:
                    run["underground_finish_failed"] = True
                self._update(run, needs_replan=True, reason="目标已离开当前视野或改变")
                return
            if step.get("probe"):
                if target.get("probe") is not True or not any(
                        t.get("probe") is True and all(t[k] == target[k] for k in ("x", "y", "z", "dimension", "name"))
                        for t in observed.values()):
                    self._update(run, needs_replan=True, reason="探挖点的站位或土层已改变")
                    return
                args["probe"] = True
            args.update({k: target[k] for k in ("x", "y", "z", "dimension")})
        if op in {"craft", "place_block"}:
            args["item_id"] = step["item"]
        if op == "craft":
            args["count"] = step["count"]
        if op == "hunt":
            args["mob"] = step["mob"]
        if op == "run_code":
            # Code-mode tier: no coordinate visibility check (not a coordinate
            # action); args travel with the surv- task id like every other op.
            # The mod-side sandbox reads a read-only kb_context snapshot
            # (entries/recipes/sources/known_sites) built from the same
            # WorldKnowledge layers the prompts use; it is pure data.
            args = {"language": step["language"], "code": step["code"],
                    "timeout_seconds": step["timeout_seconds"], "expected": step["expected"],
                    "kb_context": self._kb_context(run, evidence)}
        if op in {"explore", "survey_terrain"} and "seek" in step:
            args["seek"] = step["seek"]
        if op == "collect_items":
            args.update(item_id=step["item"], max_count=step["count"], radius=8)
            if node.get("source_dig") and node["id"] == "tools_raw_iron":
                args["source_dig"] = node["source_dig"]
                if survival_ai_mode() in {"operator", "remote"}:
                    # Adjacent drops merge. The required inventory delta is
                    # still verified against the original graph predicate.
                    args["max_count"] = 16
        if op == "furnace_process":
            args.update(input_item=step["item"], input_count=step["count"], wait_mode="all")
            if "fuel" in step:
                args["fuel_item"] = step["fuel"]
                if step["fuel"].endswith("_planks"):
                    args["fuel_count"] = step["count"]
        async with self.lock:
            if run["state"] != "running" or node["state"] not in {"pending", "active"} or run.get("needs_replan"):
                return
            if step.get("probe"):
                point = [target[k] for k in ("dimension", "x", "y", "z")]
                used = run.get("iron_probe_sites", [])
                if len(used) >= self.limits.MAX_IRON_PROBES or point in used:
                    self._update(run, needs_replan=True, reason="浅层探挖已达到次数限制")
                    return
                run["iron_probe_sites"] = [*used, point]
            if op == "soil_staircase" and "stair_refusal" in run and not run.get("terrain_route"):
                self._update(run, needs_replan=True, reason="先离开被拒的台阶起点")
                return
            task_id = f"surv-{run['run_id']}-{uuid.uuid4().hex[:16]}"
            self._node(run, node, state="active", started=node.get("started") or self.clock())
            if op == "cave_enter":
                # A run where the detector never produced a candidate is
                # indistinguishable from "the area has no cave" unless the
                # attempt itself is logged. The count and the clock are charged
                # at settlement (`_terrain_finished`), not here, so an attempt
                # that is dispatched and then cancelled is not counted twice.
                run["cave_search_started"] = self.clock()
                self._cave_event(run, "attempted", attempts=run.get("iron_natural_rounds", 0) + 1,
                                 absence_streak=run.get("cave_absence_streak", 0),
                                 spotted=bool(run.get("cave_spotted")),
                                 spent=round(float(run.get("cave_search_spent", 0) or 0), 2))
            self._update(run, inflight={"task_id": task_id, "node": node["id"], "sent": self.clock(), "origin": evidence.get("position"), "tick": evidence["tick"], "epoch": evidence["epoch"]})
        # A missing response is ambiguous. Reconcile, never submit it twice.
        try:
            reply = await adapter.submit_survival_action(run["server_id"], run["world_id"], run["run_id"],
                                                        self.tokens[run["run_id"]], task_id, op, args)
        except RuntimeError:
            # Transport failure is ambiguous: keep inflight so reconciliation decides.
            raise
        refusal = reply.get("data", reply) if isinstance(reply, dict) else None
        if isinstance(refusal, dict) and refusal.get("outcome") == "unknown":
            return  # Reconcile the same ID; the server may already have started it.
        if isinstance(refusal, dict) and refusal.get("ok") is False:
            code = refusal.get("code")
            if node.get("baritone_survey") and code in {"survey_exhausted", "no_visible_route", "escape_exhausted",
                    "probe_no_return", "probe_not_needed", "probe_no_site", "probe_no_cut", "probe_at_anchor",
                    "no_cover", "mine_no_site", "mine_not_needed", "mine_ore_exposed", "mine_relocated"}:
                self._settle_baritone_survey(run, node, "failed", refusal.get("error"), code=code)
                return
            if op == "collect_items" and code == "no_visible_drop":
                # A just-broken log/ore is airborne for several ticks. Let it
                # land, or enter the player's own pickup box, before changing sites.
                now = self.clock()
                if now - node.setdefault("pickup_wait_started", now) < 1.5:
                    self._update(run, inflight=None, reason="等刚挖下的掉落物落地，重新核对背包")
                    return .25
            if op in {"craft", "place_block", "furnace_process"} and code in {"unsafe_worksite_stance", "unsafe_worksite"}:
                if code == "unsafe_worksite":
                    self._remember_rejected_site(run, node, step)
                    run["baritone_worksite_move"] = True
                self._update(run, inflight=None, needs_replan=True, baritone_worksite_recovery=True,
                             reason=str(refusal.get("error") or "原站位不适合工作，先找安全干地")[:200])
                return
            if (code == "unsupported_action" and op in ("explore", "survey_terrain")) or (op == "survey_terrain" and code == "survey_exhausted"):
                # Baritone rejects "explore": degrade to a supported survey
                # next plan instead of blocking the whole run (2026-12-13,
                # map03-ai-vision3 died on tick 2 this way).
                if code == "unsupported_action":
                    self._update(run, inflight=None, needs_replan=True,
                                 reason="后端不支持 explore，改用 survey_terrain 重新规划")
                    return
                detail = str(refusal.get("error") or "当前执行后端拒绝此动作")[:200]
                self._node(run, node, state="blocked", reason=detail)
                self._update(run, inflight=None, needs_replan=False, state="blocked", reason=detail)
                return
            if code == "unsupported_action":
                detail = str(refusal.get("error") or "当前执行后端拒绝此动作")[:200]
                self._node(run, node, state="blocked", reason=detail)
                self._update(run, inflight=None, needs_replan=False, state="blocked", reason=detail)
                return
            if refusal.get("retryable") == "self_care":
                self._update(run, inflight=None, reason="Bot 正在避险、进食或捕猎，结束后继续")
                return 1.0
            attempts = node["attempts"] + 1
            exhausted = attempts >= node["budget"]["attempts"]
            detail = str(refusal.get("error") or "Minecraft 拒绝动作")[:200]
            # A veto about the cell itself is final for that cell, not a flaky
            # submission. Round 80 retried the same stone face that supported the
            # staircase tread ("不能挖掉原路台阶的支撑方块"), and each retry bought a
            # full replan through soil_staircase + survey_terrain. Remember the
            # site on the first refusal so the next plan cannot offer it again,
            # and stop the retry right here instead of spending the budget on an
            # answer that cannot change.
            permanent = any(marker in detail for marker in PERMANENT_DIG_VETO)
            if permanent and step.get("op") == "dig_block":
                self._remember_rejected_site(run, node, step)
                self._node(run, node, attempts=attempts, state="blocked", reason=detail)
                self._update(run, inflight=None, needs_replan=True)
                return
            if exhausted and node.get("baritone_survey"):
                self._settle_baritone_survey(run, node, "failed", detail, code=code)
                return
            if (exhausted or op == "soil_staircase") and node.get("terrain"):
                self._terrain_finished(run, node, "failed", detail)
                return
            if exhausted:
                self._remember_rejected_site(run, node, step)
            self._node(run, node, attempts=attempts, state="blocked" if exhausted else "pending", reason=detail)
            self._update(run, inflight=None, needs_replan=exhausted)
            return
        data = response_data(reply)
        task = data.get("task")
        if isinstance(task, dict) and task.get("task_id") == task_id:
            self._update(run, inflight={**run["inflight"], "accepted": True})

    @staticmethod
    def _remember_rejected_site(run, node, step):
        if node.get("underground_finish"):
            run["underground_finish_failed"] = True
        target = run["targets"].get(step.get("target"))
        if target is None:
            return
        if node["id"] in {"tools_place_crafting_table", "tools_place_furnace"} and step["op"] == "place_block":
            key = [target[axis] for axis in ("dimension", "x", "y", "z")]
            run["iron_rejected_sites"] = [*run.get("iron_rejected_sites", []), key][-24:]
        if node["id"] in LOCAL_MINING_NODES and step["op"] == "dig_block":
            key = mining_site(target)
            rejected = run.get("iron_rejected_mining", [])
            if key not in rejected:
                run["iron_rejected_mining"] = [*rejected, key][-24:]
                run["iron_mining_failures"] = run.get("iron_mining_failures", 0) + 1

    @staticmethod
    def _navigation_safety(task, state):
        incident = task.get("navigation_interruption")
        if not isinstance(incident, dict) or incident.get("reason") not in ("dangerous_target", "low_health"):
            return None
        started, resumed = incident.get("suspended_at_ms"), incident.get("resumed_at_ms")
        if type(started) is not int or started < 0:
            return None
        threat = incident.get("threat")
        return {"reason": incident["reason"], "threat": threat[:40] if isinstance(threat, str) else None,
                "state": "resumed" if type(resumed) is int and resumed >= started else
                "interrupted" if state in ("failed", "canceled") else "protecting"}

    async def _shaft_pickup_alternative(self, adapter, run, node, checked):
        """Find a close exposed replacement after a verified shaft break yielded no entity."""
        if (run.get("terrain_route") != "mine" or node["id"] != "tools_raw_iron"
                or run.get("terrain_stop_reason") in TERRAIN_HAZARD_STOPS | TERRAIN_SITE_STOPS
                or checked.get("health", 0) < CAVE_STOP_HEALTH
                or survival_planner.iron_survey_target(checked) != "iron_ore"):
            return None
        source = next((fact["target"] for requirement in node["requires"]
                       if (fact := requirement["fact"])["kind"] == "block_is" and fact["block"] == "minecraft:air"), None)
        old = run["targets"].get(source)
        if old is None or checked.get("blocks", {}).get(source) != "minecraft:air":
            return None
        observation = await self._query(adapter, run, "observe", distance=5)
        origin = observation.get("position")
        if not isinstance(origin, dict) or not all(type(origin.get(k)) in (int, float) for k in "xyz"):
            return None
        rejected = {tuple(key) for key in run.get("iron_rejected_mining", [])}
        candidates = {key: target for key, target in observed_targets(observation, reachable_only=True).items()
                      if target["dimension"] == checked["dimension"]
                      and target["name"].removeprefix("minecraft:") in {"iron_ore", "deepslate_iron_ore"}
                      and any(target[k] != old[k] for k in "xyz")
                      and tuple(mining_site(target)) not in rejected
                      and sum((target[k] + 0.5 - origin[k] - (1.62 if k == "y" else 0)) ** 2
                              for k in "xyz") <= 4 ** 2}
        if not candidates:
            return None
        current = await self._query(adapter, run, "evidence", targets=candidates)
        if ((current.get("world_id"), current.get("run_id"), current.get("bot_uuid"), current.get("epoch"))
                != (run["world_id"], run["run_id"], run["bot_uuid"], checked["epoch"])
                or type(current.get("tick")) is not int or current["tick"] < checked["tick"]
                or current.get("health", 0) < CAVE_STOP_HEALTH
                or survival_planner.iron_survey_target(current) != "iron_ore"
                or any(evaluate(rule, current) for rule in node["done_when"])):
            return None
        return next((target for key, target in candidates.items()
                     if current.get("blocks", {}).get(key) == "minecraft:" + target["name"].removeprefix("minecraft:")), None)

    @staticmethod
    def _resume_furnace(run, node, task, evidence):
        step = node["actions"][node["step"]]
        target = run["targets"].get(step.get("target"))
        result = task.get("work_result") or {}
        if (step["op"] != "furnace_process" or task.get("task_type") != "furnace_process"
                or result.get("operation") != "furnace_process" or result.get("resumable") is not True
                or result.get("input_count") != step["count"] or result.get("collected") != 0
                or node["attempts"] + 1 >= node["budget"]["attempts"] or not target
                or task.get("goal") != {axis: target[axis] for axis in "xyz"}
                or target["dimension"] != evidence["dimension"]
                or evidence.get("blocks", {}).get(step["target"]) != "minecraft:furnace"):
            return False
        run.setdefault("iron_stations", {})["furnace"] = {**{k: target[k] for k in ("dimension", "x", "y", "z")}, "name": "furnace"}
        node.update(state="pending", started=None, resume_furnace=True, attempts=node["attempts"] + 1,
                    reason="沿用原熔炉批次；不重复投料")
        return True

    async def _reconcile(self, adapter, run, evidence, inflight):
        status = await self._query(adapter, run, "status")
        task = adapter._find_agent_task(status.get("agent", status), inflight["task_id"])
        node = next(n for n in run["nodes"] if n["id"] == inflight["node"])
        if run["state"] != "running":
            return
        state = task.get("state") if isinstance(task, dict) else None
        if (isinstance(task, dict) and task.get("task_id") == inflight["task_id"]
                and task.get("task_type") in {"goto", "explore"}):
            safety = self._navigation_safety(task, state)
            if safety is not None:
                self._node(run, node, navigation_safety=safety)
        if state in LIVE_TASK:
            if self.clock() - (node.get("started") or inflight["sent"]) > node["budget"]["seconds"]:
                self._record_terrain_duration(run, node["actions"][0]["op"] if node.get("terrain") else "", "timeout", "动作超过节点运行预算")
                self._update(run, state="recovering", reason="动作超过节点运行预算，等待 Minecraft 确认取消")
            return
        if state not in {"completed", "failed", "canceled"}:
            if self.clock() - inflight["sent"] < 20 and evidence.get("epoch") == inflight.get("epoch"):
                return
            self._update(run, state="recovering", reason="未找到动作回执，等待 Minecraft 隔离未决动作")
            return
        # Status was read after this sample; use a second, independently fresh sample.
        checked = await self._query(adapter, run, "evidence", targets=run["targets"])
        if (checked.get("world_id"), checked.get("run_id"), checked.get("bot_uuid")) != (
            run["world_id"], run["run_id"], run["bot_uuid"]
        ) or type(checked.get("tick")) is not int:
            raise PlanError("动作后的证据不属于当前运行")
        if checked.get("epoch") != evidence.get("epoch") or checked["tick"] < evidence["tick"]:
            return
        if checked.get("epoch") == inflight.get("epoch") and checked["tick"] <= inflight["tick"]:
            return
        proven = not (node.get("survey") or node.get("terrain")) and all(evaluate(p, checked) for p in node["done_when"])
        if run["state"] != "running":
            return
        if node.get("terrain"):
            if state == "completed" and (task.get("terrain_result") or {}).get("operation") != node["actions"][0]["op"]:
                self._update(run, inflight=None, needs_replan=False, state="blocked", reason="缺少地形技能执行回执")
                return
            if node.get("baritone_survey"):
                self._settle_baritone_survey(run, node, state, task.get("message"), task.get("terrain_result"))
                return
            receipt = dict(task.get("terrain_result") or {})
            if checked.get("position"):
                receipt["position"] = checked["position"]
            self._terrain_finished(run, node, state, task.get("message"), receipt)
            return
        if node["id"] == "tools_break_raw_iron" and state == 'completed' and cave_pickup_proof.handoff(run,node,task,inflight,checked):
            # This receipt proves that an ore was broken at this tick, not that the block is still air.
            node.update(state='verified', evidence=[{'kind':'server_ore_break', **node['cave_break']}], reason='')
            self._update(run,inflight=None,needs_replan=False,reason='矿块已挖下，先核验粗铁是否入包')
            return
        if proven:
            step = node["actions"][node["step"]]
            op = step["op"]
            if node["id"] in {"tools_place_crafting_table", "tools_place_furnace", "tools_smelt"} and op in {"place_block", "furnace_process"}:
                key = step["target"]
                site = run["targets"].get(key)
                kind = step["item"].removeprefix("minecraft:") if op == "place_block" else "furnace"
                if site and checked.get("blocks", {}).get(key) == f"minecraft:{kind}":
                    run.setdefault("iron_stations", {})[kind] = {**{k: site[k] for k in ("dimension", "x", "y", "z")}, "name": kind}
            if any(p["kind"] == "inventory_at_least" and p["item"] == "minecraft:stone_pickaxe" for p in node["done_when"]):
                run.pop("terrain_surface_retry", None)
            if any(p["kind"] == "inventory_at_least" and p["item"] == "minecraft:iron_pickaxe" for p in node["done_when"]):
                run["iron_route_finished"] = True
            self._record_iron_priority(run, node)
            node.pop("resume_furnace", None)
            node.update(state="verified", evidence=self._summary(node["done_when"], checked), reason="")
            run["unproductive"] = 0
            run["surveys"] = 0
            run["barren_surveys"] = 0
            for key in ("baritone_stone_observations", "baritone_survey_streak", "baritone_escape_pending",
                        "baritone_escape_attempts", "baritone_worksite_attempts", "baritone_probe_sites",
                        "baritone_probe_relocate"):
                run.pop(key, None)
            run["local_failures"] = 0
            run.pop("skill_select_at", None)
            run.pop("iron_mining_failures", None)
        elif node.get("survey"):
            # Exploration never supplies milestone evidence. Report unsuccessful
            # attempts honestly, and still bound both outcomes before replanning.
            surveys = run.get("surveys", 0) + 1
            run["barren_surveys"] = run.get("barren_surveys", 0) + 1
            # Night 2026-12-13, map04-ai-vision2: generic survey nodes never
            # fed baritone_stone_surveys, so the stone-probe trigger stayed
            # at 0 while surveys/barren hit the cap and blocked the run.
            # Mirror the seek here too (the baritone-settle path already
            # counts it; this covers AI-skill survey nodes).
            _seek = (node.get("actions") or [{}])[0].get("seek")
            if _seek == "stone":
                run["baritone_stone_surveys"] = run.get("baritone_stone_surveys", 0) + 1
            message = task.get("message")
            if state == "completed":
                run.pop("skill_select_at", None)
                node.update(state="done", reason="已完成本轮探索；根据新观察重新规划")
            else:
                detail = message[:160] if isinstance(message, str) and message else state
                node.update(state="blocked", reason=f"本轮探索未完成：{detail}")
                run["local_failures"] = run.get("local_failures", 0) + 1
                run.pop("skill_select_at", None)
            if (surveys >= self.limits.MAX_SURVEYS
                    or run.get("barren_surveys", 0) >= self.limits.MAX_BARREN_SURVEYS):
                self._update(run, surveys=surveys, inflight=None, needs_replan=False, state="blocked",
                             reason="连续探索未发现可执行子任务；请检查背包、路线或模型")
                return
            self._update(run, surveys=surveys, inflight=None, needs_replan=True,
                         reason=node["reason"] if state != "completed" else "")
            return
        elif state in {"canceled", "failed"} and self._resume_furnace(run, node, task, checked):
            self._update(run, inflight=None, needs_replan=False, reason=node["reason"])
            return
        elif state == "canceled" or (state == "failed" and node["actions"][node["step"]]["op"] not in {"goto", "explore"}):
            step = node["actions"][node["step"]]
            if state == "failed" or node.get("underground_finish"):
                self._remember_rejected_site(run, node, step)
            # A canceled or failed TERRAIN action is still a terrain result, and
            # it must settle through the same path as a completed one. This
            # branch used to skip `_terrain_finished` entirely, so a canceled
            # `mine_descent` never charged `shaft_resume` and never kept
            # `terrain_route = "mine"`: the resume logic existed but could only
            # be reached by a *completed* descent that reported `can_continue`.
            # Round 72's 60.26 s canceled descent is exactly the case it was
            # written for, and the cancellation path is what has to feed it.
            if node.get("terrain") and run.get("state") == "running":
                receipt = task.get("terrain_result") if isinstance(task, dict) else None
                detail = task.get("message") if isinstance(task, dict) else ""
                # A canceled action has no operation receipt; classifying it as
                # "interrupted" is what tells the planner to resume rather than
                # walk out. `failed` keeps its real receipt when the client sent
                # one, so a hazard stop is still a hazard stop.
                if state == "canceled":
                    self._update(run, local_failures=run.get("local_failures", 0) + 1)
                    self._terrain_finished(run, node, state, detail, receipt)
                    return
                self._terrain_finished(run, node, state, detail, receipt)
                return
            run["local_failures"] = run.get("local_failures", 0) + 1
            run.pop("skill_select_at", None)
            detail = task.get("message")
            if step["op"] == "collect_items" and state == "failed":
                # A pickup is the second half of a dig. Its failure used to go
                # straight to `blocked`, so the run reported a blocker even
                # though the drop may still be falling (`no_entity`) or merely
                # out of reach for one walk. Classify it first, and only report
                # the reasons where the drop is genuinely gone.
                reason = survival_planner.pickup_failure_reason(detail, task.get("terrain_result"))
                action = survival_planner.pickup_action(reason)
                attempts = node["attempts"] + 1
                item = step.get("item")
                if reason == "no_entity" and item == "minecraft:raw_iron" and attempts < node["budget"]["attempts"]:
                    version = run["version"]
                    try:
                        alternate = await self._shaft_pickup_alternative(adapter, run, node, checked)
                    except (PlanError, RuntimeError, TimeoutError):
                        alternate = None
                    if run["state"] != "running" or run["version"] != version:
                        return
                    if alternate is not None:
                        node.update(state="blocked", attempts=attempts, reason="未观察到原掉落物；已核验另一处近处铁矿")
                        self._update(run, inflight=None, needs_replan=True, terrain_iron_target=alternate,
                                     reason="原铁矿掉落未出现；根据服务端证据改采近处可见铁矿")
                        return
                node.update(attempts=attempts, reason=(f"拾取失败（{reason}）：{str(detail or '')[:140]}"))
                if action == "retry" and attempts < node["budget"]["attempts"]:
                    # Keep the verified dig and its source in the graph. A full
                    # replan can replace the pickup with a dig below the drop.
                    node.update(state="pending")
                    self._update(run, inflight=None, needs_replan=False,
                                 reason=f"尚未确认掉落物，重新观察后再拾取（第 {attempts + 1} 次）")
                    return
                if item:
                    # The drop is gone or lethal. Remember the item so the next
                    # plan does not simply re-mine the same kind of block at the
                    # same site, and let the planner pick a new target.
                    run["lost_pickups"] = [*run.get("lost_pickups", []), str(item)][-16:]
                node.update(state="blocked")
                self._update(run, inflight=None, needs_replan=True,
                             reason=f"拾取 {item or '掉落物'} 失败（{reason}）；改用当前背包证据重新规划")
                return
            node.update(state="blocked", reason=(detail[:200] if isinstance(detail, str) and detail else
                        "动作未结算为成功；使用当前证据重新规划，不直接重放"))
            # A spare-pickaxe node that cannot be crafted is a material gap, not
            # a transient failure. Round 91 retried one for 160 s because
            # nothing counted the attempts, so two blocked spare nodes stop the
            # rule from being offered again this run.
            if str(node.get("id", "")).startswith(("spare_", "tools_spare_")):
                run["spare_tool_failures"] = run.get("spare_tool_failures", 0) + 1
            run["needs_replan"] = True
        elif state == "completed":
            node.update(step=node["step"] + 1)
        else:
            attempts = node["attempts"] + 1
            node.update(attempts=attempts, reason=f"服务端动作状态：{state}")
            if attempts >= node["budget"]["attempts"]:
                node.update(state="blocked")
                run["needs_replan"] = True
        self._update(run, inflight=None)
