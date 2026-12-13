"""Server-only layout and scoring for one blind dead-end / second branch / exit probe."""
import math

BOUNDS = (-4, -3, 109, 26)
FORK = (44, 64, 0)
TIP = (108, 64, 0)
BEND = (44, 64, 24)
ORE = (64, 65, 25)

# A solid prism with exactly one entrance. The iron is on the side wall *after*
# the 90-degree bend, out of sight from the intersection and from the dead end.
COMMANDS = [
    'fill -4 63 -3 2 63 3 stone', 'fill 3 63 -1 109 66 26 stone',
    'fill 3 64 0 108 65 0 air', 'fill 44 64 1 44 65 24 air',
    'fill 45 64 24 66 65 24 air', 'setblock 64 65 25 iron_ore',
    'execute if block 3 64 0 air if block 3 66 0 stone if block 108 64 0 air '
    'if block 109 64 0 stone if block 44 64 0 air if block 44 64 16 air '
    'if block 44 64 24 air if block 55 64 24 air if block 60 64 14 stone '
    'if block 64 65 25 iron_ore if block 0 63 0 stone run say CAVE_BUILT',
]


def cell(row):
    return tuple(math.floor(row['position'][k]) for k in 'xyz')


def score(rows, seen, rounds):
    samples = [r for r in rows if r['type'] == 'server_position' and r['phase'] == 'inspect']
    def after(prev, match):
        if not prev: return None
        return next((r for r in samples if r['t'] > prev['t'] and match(cell(r))), None)
    junction = after({'t': -1}, lambda p: p == FORK)
    tip = after(junction, lambda p: p == TIP)
    revisit = after(tip, lambda p: p == FORK)
    side = after(revisit, lambda p: p[0] == FORK[0] and p[1] == 64 and p[2] >= 2)
    bend = after(side, lambda p: p == BEND)
    at_ore = after(bend, lambda p: p[1:] == (64, BEND[2]) and abs(p[0] - ORE[0]) <= 3)
    exit_end = next((r for r in rows if r['type'] == 'exit_end'), None)
    terminal = next((r for r in rows if r['type'] == 'server_position' and r.get('final')), None)
    health = next((r['health'] for r in rows if r['type'] == 'server_final_health'), None)
    ground = any(r['type'] == 'server_final_dry_stance' for r in rows)
    outdoor = False
    if terminal:
        x, y, z = cell(terminal)
        outdoor = -4 <= x <= 2 and y == 64 and -3 <= z <= 3
    checks = {
        'server_observed_outbound_junction_and_dead_end': bool(tip),
        'server_observed_backtrack_and_turn_at_the_same_junction': bool(side),
        'server_observed_second_branch_bend_and_ore_stance': bool(at_ore),
        'iron_first_seen_in_second_branch': bool(side and seen and seen['t'] >= side['t'] and seen['position']['z'] >= 2),
        'confirmed_backtrack_in_action_receipt': any(r['receipt'].get('backtrack_steps', 0) > 0 for r in rounds),
        'exit_action_returned': bool(exit_end and exit_end['receipt'].get('operation') == 'cave_exit'),
        'server_confirmed_outside_on_dry_ground': outdoor and ground,
        'no_health_loss': health == 20 and all(r.get('health') == 20 for r in rows if r['type'] == 'pose'),
    }
    milestones = dict(outbound_junction=junction, dead_end=tip, junction_on_return=revisit,
                      second_branch=side, bend=bend, near_ore=at_ore, exit_end=exit_end, final_server_position=terminal)
    return checks, {'milestones': milestones, 'final_server_health': health, 'final_server_dry_stance': ground}
