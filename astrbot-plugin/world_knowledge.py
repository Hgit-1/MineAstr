"""Read-only world knowledge for survival planning prompts.

Three layers, all injected (no imports of live coordinators at module load):
- static: ``survival_tables`` (RECIPES/SMELT/MINING_TOOL/BLOCK_SOURCES/HUNT/SKILL_OP)
- world:  WorldMind snapshot via ``snapshot_getter()`` -> dict with ``nodes``
  and ``synced_at_ms`` (or a coordinator-like object with ``search``)
- run:    current run memory via ``run_getter()`` -> run dict (e.g.
  ``iron_stations``, ``cave_spotted``, ``terrain_iron_target``)

Every query is read-only and never raises: failures degrade to an empty
result with a ``reason`` so prompt building can continue silently.
"""
import json
from typing import Any, Callable

try:
    from . import survival_tables as _tables
except ImportError:  # pragma: no cover
    import survival_tables as _tables  # type: ignore

# Entry shape: {kind, source, title, text, freshness_ms?}
KINDS = ("recipe", "smelt", "mining_tool", "block_source", "hunt", "skill",
         "world_node", "world_skill", "run_site", "run_memory")


def _norm(item: Any) -> str:
    return str(item or "").removeprefix("minecraft:").strip().lower()


def _score_text(text: str, terms: list[str]) -> int:
    low = text.casefold()
    return sum(1 for term in terms if term and term.casefold() in low)


class WorldKnowledge:
    """Facade over static tables + injected snapshot/run providers."""

    def __init__(self, tables=None, *, snapshot_getter: Callable[[], Any] | None = None,
                 run_getter: Callable[[], Any] | None = None,
                 server_id: str = ""):
        self.tables = tables if tables is not None else _tables
        self._snapshot_getter = snapshot_getter
        self._run_getter = run_getter
        self.server_id = server_id

    # -- internal helpers ---------------------------------------------------
    def _snapshot(self) -> dict:
        try:
            if self._snapshot_getter is None:
                return {}
            snap = self._snapshot_getter()
            return snap if isinstance(snap, dict) else {}
        except Exception:
            return {}

    def _run(self) -> dict:
        try:
            if self._run_getter is None:
                return {}
            run = self._run_getter()
            return run if isinstance(run, dict) else {}
        except Exception:
            return {}

    def _search_coordinator(self, query: str, limit: int) -> list[dict]:
        """Lazy WorldMind coordinator search (injected via snapshot_getter).

        snapshot_getter may return a coordinator-like object exposing
        ``search(server_id, query, limit)`` or ``snapshots``; handled by caller.
        """
        try:
            if self._snapshot_getter is None:
                return []
            obj = self._snapshot_getter()
            search = getattr(obj, "search", None)
            if not callable(search):
                return []
            result = search(self.server_id, query, limit) if self.server_id else search(query, limit)
            rows = result.get("results") if isinstance(result, dict) else result
            out: list[dict] = []
            for row in (rows or [])[:limit]:
                if isinstance(row, dict):
                    out.append({"kind": f"world_{row.get('kind') or 'node'}",
                                "source": "worldmind",
                                "title": str(row.get("name") or row.get("node_id") or "世界节点")[:120],
                                "text": json.dumps(row, ensure_ascii=False)[:800]})
            return out
        except Exception:
            return []

    # -- public API ---------------------------------------------------------
    def lookup(self, query: str, kinds: tuple[str, ...] | list[str] | None = None,
               limit: int = 8) -> dict:
        """Search all layers. Returns {ok, entries:[...], reason?}."""
        try:
            limit = max(1, min(50, int(limit or 8)))
        except Exception:
            limit = 8
        want = set(kinds) if kinds else None
        q = str(query or "").strip()
        terms = [t for t in q.replace(",", " ").split() if t] or ([q] if q else [])
        entries: list[dict] = []
        reason = ""

        def add(kind, source, title, text, freshness_ms=None):
            if want and kind not in want and source not in want:
                return
            entry = {"kind": kind, "source": source, "title": str(title)[:120],
                     "text": str(text)[:1200]}
            if freshness_ms is not None:
                entry["freshness_ms"] = freshness_ms
            entries.append(entry)

        try:
            t = self.tables
            qn = _norm(q)
            # recipes / smelt
            for item, row in (getattr(t, "RECIPES", {}) or {}).items():
                if qn and qn in (_norm(item), _norm(row.get("title")), ) or (terms and _score_text(
                        f"{item} {row.get('title','')} {row.get('materials')}", terms)):
                    if qn == _norm(item) or not qn or _score_text(f"{item} {row.get('title','')}", terms):
                        add("recipe", "static", f"配方 {t.label(item) if hasattr(t,'label') else item}",
                            f"{item}: 材料={row.get('materials')} 产出={row.get('output')} "
                            f"站点={row.get('station')} 标题={row.get('title')}")
            for item, row in (getattr(t, "SMELT", {}) or {}).items():
                if not qn or qn in (_norm(item), _norm(row.get("input"))) or _score_text(f"{item} {row.get('input')}", terms):
                    if qn == _norm(item) or qn == _norm(row.get("input")) or _score_text(item, terms):
                        add("smelt", "static", f"熔炼 {item}",
                            f"{item}: 输入={row.get('input')} 燃料={row.get('solid_fuels')} "
                            f"木板燃料={row.get('plank_fuel')} 每件木板={row.get('planks_per_item')}")
            for item, blocks in (getattr(t, "BLOCK_SOURCES", {}) or {}).items():
                if not qn or qn == _norm(item) or qn in [_norm(b) for b in blocks] or _score_text(item, terms):
                    add("block_source", "static", f"来源 {item}",
                        f"{item} 可由方块 {', '.join(blocks)} 产出；最低镐="
                        f"{(getattr(t,'MINING_TOOL',{}) or {}).get(item,'?')}")
            for item, tool in (getattr(t, "MINING_TOOL", {}) or {}).items():
                if qn and qn == _norm(item):
                    add("mining_tool", "static", f"工具 {item}", f"采 {item} 最低镐 {tool}")
            for food, mobs in (getattr(t, "HUNT", {}) or {}).items():
                if not qn or qn in (_norm(food), _norm(str(mobs))):
                    add("hunt", "static", f"狩猎 {food}", f"{food} 来自 {', '.join(mobs)}（经熔炼为熟食）")
            for skill, op in (getattr(t, "SKILL_OP", {}) or {}).items():
                if not qn or qn in (_norm(skill), _norm(op)):
                    schema = (getattr(t, "PARAM_SCHEMA", {}) or {}).get(op, {})
                    add("skill", "static", f"技能 {skill}",
                        f"{skill} -> {op}; 必需={schema.get('required')} 可选={schema.get('optional')}")
            # world layer: snapshot nodes keyword scoring
            snap = self._snapshot()
            synced = snap.get("synced_at_ms") if isinstance(snap.get("synced_at_ms"), (int, float)) else None
            nodes = snap.get("nodes") if isinstance(snap.get("nodes"), list) else []
            scored = []
            for node in nodes:
                if not isinstance(node, dict):
                    continue
                text = json.dumps(node, ensure_ascii=False)
                score = _score_text(text, terms) if terms else 1
                if score:
                    scored.append((score, node))
            scored.sort(key=lambda kv: -kv[0])
            for _score, node in scored[:limit]:
                title = str(node.get("name") or node.get("node_id") or node.get("node_type") or "世界节点")
                body = ", ".join(f"{k}={node[k]}" for k in ("node_type", "dimension", "state", "confidence")
                                 if node.get(k) is not None)
                add("world_node", "worldmind", title, body or json.dumps(node, ensure_ascii=False)[:600],
                    freshness_ms=int(synced) if synced is not None else None)
            if not scored:
                entries.extend(self._search_coordinator(q, limit))
            # run layer
            run = self._run()
            if run:
                sites = run.get("iron_stations") or {}
                if isinstance(sites, dict):
                    for name, site in sites.items():
                        if not q or terms and _score_text(f"{name} {site}", terms):
                            add("run_site", "run", f"站点 {name}",
                                f"{name}@{site.get('dimension','')} ({site.get('x')},{site.get('y')},{site.get('z')})"
                                if isinstance(site, dict) else str(site)[:200])
                for key in ("cave_spotted", "terrain_iron_target", "stair_stone_target"):
                    val = run.get(key)
                    if val:
                        add("run_memory", "run", f"本轮记忆 {key}", f"{key}={json.dumps(val, ensure_ascii=False, default=str)[:400]}")
        except Exception as exc:  # never raise to planner
            reason = f"知识检索失败: {exc}"[:200]
            return {"ok": False, "entries": entries[:limit], "reason": reason}
        return {"ok": True, "entries": entries[:limit]} if not reason else {"ok": True, "entries": entries[:limit], "reason": reason}

    def recipe_of(self, item: str) -> dict:
        try:
            row = (getattr(self.tables, "RECIPES", {}) or {}).get(_norm(item))
            if row is None:
                return {"ok": False, "entries": [], "reason": f"配方表未登记 {_norm(item)}"}
            return {"ok": True, "entries": [{"kind": "recipe", "source": "static",
                    "title": f"配方 {_norm(item)}",
                    "text": f"材料={row.get('materials')} 产出={row.get('output')} 站点={row.get('station')}"}]}
        except Exception as exc:
            return {"ok": False, "entries": [], "reason": str(exc)[:200]}

    def source_of(self, item: str) -> dict:
        try:
            name = _norm(item)
            src = (getattr(self.tables, "BLOCK_SOURCES", {}) or {}).get(name)
            smelt = (getattr(self.tables, "SMELT", {}) or {}).get(name)
            hunt = (getattr(self.tables, "HUNT", {}) or {}).get(name)
            entries = []
            if src:
                entries.append({"kind": "block_source", "source": "static", "title": f"来源 {name}",
                                "text": f"由 {', '.join(src)} 产出；最低镐={(getattr(self.tables,'MINING_TOOL',{}) or {}).get(name)}"})
            if smelt:
                entries.append({"kind": "smelt", "source": "static", "title": f"熔炼 {name}",
                                "text": f"输入={smelt.get('input')} 燃料={smelt.get('solid_fuels')}"})
            if hunt:
                entries.append({"kind": "hunt", "source": "static", "title": f"狩猎 {name}",
                                "text": f"{name} 可猎 {', '.join(hunt)}"})
            return {"ok": bool(entries), "entries": entries,
                    **({} if entries else {"reason": f"未登记来源 {name}"})}
        except Exception as exc:
            return {"ok": False, "entries": [], "reason": str(exc)[:200]}

    def known_sites(self, run: dict | None = None) -> dict:
        try:
            source = run if isinstance(run, dict) else self._run()
            sites = (source.get("iron_stations") or {}) if isinstance(source, dict) else {}
            entries = []
            if isinstance(sites, dict):
                for name, site in sites.items():
                    if isinstance(site, dict):
                        entries.append({"kind": "run_site", "source": "run", "title": f"站点 {name}",
                                        "text": f"{name}@({site.get('x')},{site.get('y')},{site.get('z')}) "
                                                f"{site.get('dimension','')}"})
                    else:
                        entries.append({"kind": "run_site", "source": "run", "title": f"站点 {name}",
                                        "text": str(site)[:200]})
            for key in ("cave_spotted", "terrain_iron_target"):
                val = source.get(key) if isinstance(source, dict) else None
                if val:
                    entries.append({"kind": "run_memory", "source": "run", "title": f"本轮记忆 {key}",
                                    "text": json.dumps(val, ensure_ascii=False, default=str)[:400]})
            return {"ok": True, "entries": entries}
        except Exception as exc:
            return {"ok": False, "entries": [], "reason": str(exc)[:200]}

    def context_for(self, goal: Any = None, evidence: dict | None = None,
                    targets: dict | None = None, *, limit: int = 8) -> str:
        """Prompt-ready knowledge block for the current goal/state."""
        try:
            evidence = evidence if isinstance(evidence, dict) else {}
            targets = targets if isinstance(targets, dict) else {}
            queries: list[str] = []
            if isinstance(goal, dict):
                if goal.get("mark"):
                    queries.append(str(goal["mark"]))
                if goal.get("item"):
                    queries.append(_norm(goal["item"]))
            inv = evidence.get("inventory") if isinstance(evidence.get("inventory"), dict) else {}
            for key in inv:
                queries.append(_norm(key))
            for block in targets.values():
                if isinstance(block, dict) and block.get("name"):
                    queries.append(_norm(block["name"]))
            seen: set[str] = set()
            lines: list[str] = []
            for query in queries:
                if not query or query in seen:
                    continue
                seen.add(query)
                result = self.lookup(query, limit=3)
                for entry in result.get("entries", [])[:2]:
                    line = f"- [{entry.get('source')}/{entry.get('kind')}] {entry.get('title')}: {entry.get('text')}"
                    if entry.get("freshness_ms") is not None:
                        line += f" (synced_at_ms={entry['freshness_ms']})"
                    if line not in lines:
                        lines.append(line)
                if len(lines) >= limit:
                    break
            sites = self.known_sites()
            for entry in sites.get("entries", [])[:4]:
                line = f"- [run] {entry.get('title')}: {entry.get('text')}"
                if line not in lines:
                    lines.append(line)
            return "\n".join(lines[:limit])
        except Exception:
            return ""
