"""Bind a historical cave-ore break to its pickup, without inventing a current block or item."""

ORE = {"minecraft:iron_ore", "minecraft:deepslate_iron_ore"}
PICK = "minecraft:stone_pickaxe"
RAW = "minecraft:raw_iron"
SOURCE = "tools_break_raw_iron"
PICKUP = "tools_raw_iron"
MAX_AGE_TICKS = 400


def _scope(run, evidence):
    keys = ("world_id", "run_id", "bot_uuid")
    return (all(isinstance(run.get(k), str) and run[k] and evidence.get(k) == run[k] for k in keys)
            and isinstance(evidence.get("epoch"), str) and bool(evidence["epoch"])
            and type(evidence.get("tick")) is int and evidence.get("dimension") == "minecraft:overworld")


def _pair(run, source, key):
    if (not isinstance(key, str) or source.get("id") != SOURCE
            or source.get("actions") != [{"op": "dig_block", "target": key}]):
        return None
    end = next((n for n in run.get("nodes", ()) if n.get("id") == PICKUP), None)
    if (not end or SOURCE not in end.get("depends_on", ()) or end.get("state") not in ("pending", "active")
            or end.get("actions") != [{"op": "collect_items", "item": RAW, "count": 1}]):
        return None
    air = {"kind": "block_is", "target": key, "block": "minecraft:air"}
    if air not in source.get("done_when", ()) or not any(req.get("fact") == air for req in end.get("requires", ())):
        return None
    rules = end.get("done_when") or []
    if (len(rules) != 1 or rules[0].get("kind") != "inventory_at_least" or rules[0].get("item") != RAW
            or type(rules[0].get("count")) is not int or rules[0]["count"] <= 0):
        return None
    return end


def _cave(task):
    if task.get("under_rock_roof") is not True or task.get("cave_required") is not True:
        return False
    if task.get("mine_gallery") is True:
        return True
    anchor = task.get("gallery_entry") or {}
    stance = task.get("mining_stance") or {}
    steps = task.get("treads_from_gallery")
    return (type(steps) is int and 0 < steps <= 112
            and all(isinstance(p, dict) and type(p.get(k)) is int for p in (anchor, stance) for k in "xyz")
            and 0 < abs(stance["x"] - anchor["x"]) + abs(stance["z"] - anchor["z"]) <= steps
            and 0 <= anchor["y"] - stance["y"] <= steps)


def handoff(run, source, task, inflight, evidence):
    """Accept only the current dispatch's completed break in the same world, session and location."""
    uid = inflight.get("task_id")
    if (not _scope(run, evidence) or inflight.get("node") != SOURCE or source.get("id") != SOURCE
            or not isinstance(uid, str) or not uid.startswith("surv-" + run["run_id"] + "-")
            or task.get("task_id") != uid or task.get("state") != "completed" or task.get("task_type") != "dig_block"
            or task.get("break_actor") != run["bot_uuid"] or task.get("break_dimension") != evidence["dimension"]
            or task.get("block_after") != "minecraft:air" or task.get("block_before") not in ORE
            or task.get("mining_tool") != PICK or not (_cave(task) or task.get("visible_iron") is True and "cave_required" not in task)
            or evidence["epoch"] != inflight.get("epoch")
            or type(inflight.get("tick")) is not int or evidence["tick"] <= inflight["tick"]):
        return False
    actions = source.get("actions") or []
    key = actions[0].get("target") if len(actions) == 1 else None
    end = _pair(run, source, key)
    target = run.get("targets", {}).get(key, {})
    if (end is None or "cave_break" in source or "source_dig" in end or target.get("dimension") != evidence["dimension"]
            or str(target.get("name")).removeprefix("minecraft:") != task["block_before"].removeprefix("minecraft:")
            or any(type(target.get(k)) is not int for k in "xyz") or task.get("goal") != {k: target[k] for k in "xyz"}):
        return False
    source["cave_break"] = {**{k: evidence[k] for k in ("world_id", "run_id", "bot_uuid", "dimension", "epoch", "tick")},
                            **{k: task[k] for k in ("task_id", "block_before", "block_after", "mining_tool")},
                            "key": key, "goal": dict(task["goal"]), "required_raw": end["done_when"][0]["count"]}
    end["source_dig"] = uid
    return True


def allows(run, end, rule, evidence):
    """Satisfy only this pickup's air prerequisite. All inventory conditions remain live."""
    if not end.get("source_dig") or end.get("id") != PICKUP or not _scope(run, evidence):
        return False
    source = next((n for n in run["nodes"] if n["id"] == SOURCE), None)
    if source is None or source.get("state") != "verified":
        return False
    ticket = source.get("cave_break") or {}
    key = ticket.get("key")
    target = run.get("targets", {}).get(key, {})
    return (rule == {"kind": "block_is", "block": "minecraft:air", "target": key} and _pair(run, source, key) is end
            and ticket.get("task_id") == end["source_dig"] and end["source_dig"].startswith("surv-" + run["run_id"] + "-")
            and all(evidence.get(k) == ticket.get(k) for k in ("world_id", "run_id", "bot_uuid", "dimension", "epoch"))
            and type(ticket.get("tick")) is int and 0 <= evidence["tick"] - ticket["tick"] <= MAX_AGE_TICKS
            and target.get("dimension") == evidence["dimension"] and ticket.get("goal") == {k: target.get(k) for k in "xyz"}
            and ticket.get("required_raw") == end["done_when"][0]["count"]
            and evidence.get("blocks", {}).get(key) in (None, "minecraft:air"))
