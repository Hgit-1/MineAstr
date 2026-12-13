"""Evidence gates for a real-time, fresh-world survival mining benchmark."""

LIMIT = 600.0
ORE = {'minecraft:iron_ore', 'minecraft:deepslate_iron_ore'}


def certified_mine(r):
    if r.get('under_rock_roof') is not True:
        return False
    if r.get('mine_gallery') is True:
        return True
    anchor, stand = r.get('gallery_entry') or {}, r.get('mining_stance') or {}
    n = r.get('treads_from_gallery')
    return (type(n) is int and 0 < n <= 112 and all(type(p.get(k)) is int for p in (anchor, stand) for k in 'xyz')
            and 0 < abs(stand['x']-anchor['x']) + abs(stand['z']-anchor['z']) <= n
            and 0 <= anchor['y']-stand['y'] <= n)


def cave_breaks(result, bot):
    return ore_breaks(result, bot, gallery_only=True)


def ore_breaks(result, bot, *, gallery_only=False):
    positions = set()
    prefix = 'surv-' + result.get('run_id', '') + '-'
    for uid, r in result.get('task_receipts', {}).items():
        pos = r.get('goal') or {}
        if (uid.startswith(prefix) and uid == r.get('task_id') and r.get('task_type') == 'dig_block'
                and r.get('state') == 'completed' and r.get('break_actor') == bot
                and r.get('break_dimension') == 'minecraft:overworld' and r.get('block_before') in ORE
                and r.get('block_after') == 'minecraft:air' and r.get('mining_tool') == 'minecraft:stone_pickaxe'
                and (certified_mine(r) or not gallery_only and r.get("visible_iron") is True)
                and all(type(pos.get(k)) is int for k in 'xyz')):
            positions.add(tuple(pos[k] for k in 'xyz'))
    return sorted(positions)


def verdict(report, bot):
    """Fail closed. A replay, surface ore, inventory alone or a late pick cannot pass.

    The cap is read from the report's own ``time_limit_seconds`` (written by
    the run that produced it), so a 1000 s run is judged against 1000 s and a
    pre-parameterised 600 s report keeps its 600 s meaning. Reports without a
    usable cap fall back to ``LIMIT``.
    """
    s = report.get('scheduler_iron') or {}
    w = report.get('world_settings') or {}
    initial, final = s.get('initial') or {}, s.get('evidence') or {}
    end, start = s.get('recording_end') or {}, s.get('recording') or {}
    marks = s.get('milestones', {})
    stages = [marks.get(k) for k in ('first_log', 'wooden_pickaxe', 'stone_pickaxe', 'three_raw_iron',
                                      'three_iron_ingots', 'iron_pickaxe')]
    limit = s.get('time_limit_seconds')
    limit = limit if type(limit) in (int, float) and limit > 0 else LIMIT
    checks = {
        'fresh_survival_world': w.get('random_seed') is True and not w.get('replay_spawn')
            and w.get('game_type') == 0 and w.get('allow_commands') == 0 and w.get('difficulty', 0) > 0
            and all((w.get('game_rules') or {}).get(k) == 'true' for k in ('doDaylightCycle', 'doWeatherCycle')),
        'same_bot_from_empty_spawn': s.get('clock_origin') == 'server_login' and initial.get('inventory') == {}
            and initial.get('bot_uuid') == final.get('bot_uuid') == bot and initial.get('deaths') == final.get('deaths') == 0
            and bool(s.get('run_id')) and initial.get('run_id') == final.get('run_id') == s['run_id']
            and bool(initial.get('world_id')) and initial['world_id'] == final.get('world_id'),
        'three_distinct_gallery_breaks': len(cave_breaks(s, bot)) >= 3,
        f'ordered_inventory_milestones_within_{limit:g}s': all(
            type(t) in (int, float) and 0 <= t <= limit for t in stages)
            and stages == sorted(stages) and s.get('goal') == 'iron_pickaxe'
            and final.get('inventory', {}).get('minecraft:iron_pickaxe', 0) >= 1,
        'complete_recording': not s.get('run_error') and not s.get('cleanup_error') and bool(start.get('started') and start.get('session') and start['session'] == end.get('session')
            and end.get('complete') and end.get('records', 0) > 0 and end.get('dropped') == 0),
        'unchanged_runtime': report.get('runtime_sources_match') is True,
    }
    return checks


def mining_verdict(report, bot):
    """Count natural, exposed ore while retaining the original cave score separately."""
    checks = verdict(report, bot)
    del checks['three_distinct_gallery_breaks']
    checks['three_distinct_ore_breaks'] = len(ore_breaks(report.get('scheduler_iron') or {}, bot)) >= 3
    return checks


def pickaxe_verdict(report, bot):
    """An iron pickaxe in the same survival bot's inventory counts whatever its legitimate source."""
    s = report.get('scheduler_iron') or {}
    checks = {k: v for k, v in verdict(report, bot).items()
              if k not in ('three_distinct_gallery_breaks',) and not k.startswith('ordered_inventory_milestones_')}
    t = s.get('milestones', {}).get('iron_pickaxe')
    limit = s.get('time_limit_seconds', LIMIT)
    checks['timely_iron_pickaxe'] = (s.get('goal') == 'iron_pickaxe'
                                     and type(limit) in (int, float) and 0 < limit <= 1000
                                     and type(t) in (int, float) and 0 <= t <= limit
                                     and (s.get('evidence') or {}).get('inventory', {}).get('minecraft:iron_pickaxe', 0) >= 1)
    return checks
