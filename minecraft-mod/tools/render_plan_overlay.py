#!/usr/bin/env python3
"""Render a synchronized X/Z navigation inset *and* the plan chain onto a recording.

Two independent overlay layers are produced:

* the navigation inset from ``--trace`` (the opt-in Node recorder's
  ``position``/``route`` records), unchanged from the original tool;
* the plan-chain panel from ``--graph-log`` (``GRAPH`` lines, capture-relative
  seconds) plus ``--flow-state`` (the live snapshot for titles/dependencies).

Both layers are written for every quarter second of the source, so the output
has exactly the source frame count, duration and resolution: the filter only
draws text and polygons and never trims or concatenates.  ``tools/verify_overlay.py``
re-probes both files and fails the run if any of the three disagree.

Timeline honesty: states are replayed from ``GRAPH`` lines.  A node that only
exists in the static snapshot keeps its snapshot state for the whole video, and
``tools/verify_overlay.py`` reports that coverage so a reader can tell a real
replay from a constant panel.
"""
import argparse
import json
from pathlib import Path
import subprocess
import tempfile

from plan_chain import (STATE_LABELS, DONE_STATES, FAILED_STATES, action_label,
                        build_timeline, describe_node, parse_flow_state, parse_graph_log)

HEADER = '''[Script Info]
ScriptType: v4.00+
PlayResX: 854
PlayResY: 480
WrapStyle: 2
ScaledBorderAndShadow: yes
[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Map,Noto Sans CJK SC,12,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,0,0,7,0,0,0,1
Style: Panel,Noto Sans CJK SC,13,&H00E8E8E8,&H00E8E8E8,&H00101010,&H00101010,0,0,0,0,100,100,0,0,1,0,0,7,0,0,0,1
Style: PanelTitle,Noto Sans CJK SC,14,&H00FFFFFF,&H00FFFFFF,&H00101010,&H00101010,1,0,0,0,100,100,0,0,1,0,0,7,0,0,0,1
[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
'''

# Panel geometry: left column for the chain, bottom-right box for the active step.
PANEL = (8, 8, 416, 372)          # x, y, w, h
FOCUS = (430, 300, 416, 172)      # x, y, w, h
ROW = 20
STATE_COLORS = {
    'pending': r'{\c&H00C8C8C8&}', 'active': r'{\c&H55E0FF&}', 'done': r'{\c&H80FF80&}',
    'verified': r'{\c&H80FF80&}', 'blocked': r'{\c&H5050F0&}', 'held': r'{\c&H80C0FF&}',
    'canceled': r'{\c&H909090&}',
}


def stamp(seconds):
    ticks = round(seconds * 100)
    return f'{ticks // 360000}:{ticks // 6000 % 60:02}:{ticks // 100 % 60:02}.{ticks % 100:02}'


def dialogue(start, end, layer, text, style='Map'):
    return f'Dialogue: {layer},{stamp(start)},{stamp(end)},{style},,0,0,0,,{text}\n'


def drawing(color, points, alpha='00'):
    x, y = points[0]
    lines = ' '.join(f'{a} {b}' for a, b in points[1:])
    return r'{\an7\pos(0,0)\1c' + color + r'\1a&H' + alpha + r'&\p1}' + f'm {x} {y} l {lines}'


def box(color, geometry, alpha='00'):
    """ASS polygon for a rectangle; thick strokes are drawn as filled quads."""
    x, y, w, h = geometry
    return drawing(color, [(x, y), (x + w, y), (x + w, y + h), (x, y + h)], alpha)


def stroke(a, b, width=2):
    import math
    dx, dy = b[0] - a[0], b[1] - a[1]
    distance = math.hypot(dx, dy)
    if not distance:
        return None
    ox, oy = -dy * width / distance / 2, dx * width / distance / 2
    return [(round(x + ox * sign), round(y + oy * sign)) for (x, y), sign in
            ((a, 1), (b, 1), (b, -1), (a, -1))]


def esc(text):
    return str(text).replace('\\', '\\\\').replace('{', '\\{').replace('}', '\\}')


def trim(text, limit):
    characters = list(str(text))
    return ''.join(characters[:limit - 1]) + '…' if len(characters) > limit else ''.join(characters)


def wrap(text, limit, max_lines=2):
    characters = list(str(text))
    lines = [''.join(characters[i:i + limit]) for i in range(0, len(characters), limit)]
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        lines[-1] = trim(lines[-1] + '…', limit)
    return lines


def panel_events(start, end, timeline, nodes, clock, run_state):
    """Left panel: goal, whole chain with per-node state, and the run state."""
    x, y, w, h = PANEL
    events = [dialogue(start, end, 0, box('101010', PANEL, '30'), 'Panel')]
    by_id = {node.id: node for node in nodes}
    counts = {state: sum(1 for node in nodes if node.state == state or
                         (state == 'done' and node.state in DONE_STATES)) for state in
              ('done', 'active', 'blocked', 'pending')}
    header = f'工作计划链  {counts["done"]}/{len(nodes)} 完成'
    if counts['blocked']:
        header += f'  {counts["blocked"]} 阻塞'
    events.append(dialogue(start, end, 2, r'{\an7\pos(%d,%d)}' % (x + 8, y + 5) + esc(header), 'PanelTitle'))
    if timeline.goal:
        events.append(dialogue(start, end, 2, r'{\an7\pos(%d,%d)}' % (x + 8, y + 24) +
                               r'{\fs11}' + esc(trim('目标：' + timeline.goal + (' · ' + run_state if run_state else ''), 46)),
                               'Panel'))
    top = y + 44
    capacity = max(1, (h - 52) // ROW)
    for index, node in enumerate(nodes[:capacity]):
        row_y = top + index * ROW
        marker = {'done': '☑', 'verified': '☑', 'active': '▶', 'blocked': '✖',
                  'held': 'Ⅱ', 'canceled': '✖'}.get(node.state, '☐')
        color = STATE_COLORS.get(node.state, '&H00E8E8E8&')
        strike = r'\s1' if False else ''
        label = trim(node.title, 22 if node.state == 'active' else 24)
        text = r'{\an7\pos(%d,%d)}' % (x + 8, row_y) + color + esc(f'{marker} {label}')
        if node.state in FAILED_STATES:
            text += r'{\c&H005050F0&}' + esc(' ' + STATE_LABELS.get(node.state, node.state))
        events.append(dialogue(start, end, 2, text, 'Panel'))
        if node.state == 'active':
            events.append(dialogue(start, end, 1, box('55E0FF', (x + 2, row_y - 2, w - 4, ROW - 2), 'C0')))
    if len(nodes) > capacity:
        events.append(dialogue(start, end, 2, r'{\an7\pos(%d,%d)}{\fs11}' % (x + 8, y + h - 16) +
                               esc(f'… 另有 {len(nodes) - capacity} 个节点'), 'Panel'))
    return events


def focus_events(start, end, nodes, clock):
    """Bottom-right box: the active node plus the upstream nodes it depends on."""
    x, y, w, h = FOCUS
    by_id = {node.id: node for node in nodes}
    active = next((node for node in nodes if node.state == 'active'), None)
    if active is None:
        active = next((node for node in nodes if node.state in FAILED_STATES), None)
    events = [dialogue(start, end, 0, box('101010', FOCUS, '30'), 'Panel')]
    if active is None:
        done = [node for node in nodes if node.state in DONE_STATES]
        events.append(dialogue(start, end, 2, r'{\an7\pos(%d,%d)}' % (x + 8, y + 6) + esc('当前无执行节点'), 'PanelTitle'))
        if done:
            events.append(dialogue(start, end, 2, r'{\an7\pos(%d,%d)}{\fs11}' % (x + 8, y + 26) +
                                   esc('最近完成：' + trim(done[-1].title, 26)), 'Panel'))
            events.append(dialogue(start, end, 2, r'{\an7\pos(%d,%d)}{\fs11}' % (x + 8, y + 44) +
                                   esc('依赖：' + trim(describe_node(done[-1], by_id), 30)), 'Panel'))
        events.append(dialogue(start, end, 2, r'{\an7\pos(%d,%d)}{\fs11}' % (x + 8, y + h - 18) +
                               esc(f'录像第 {clock:.1f} s'), 'Panel'))
        return events
    state = STATE_LABELS.get(active.state, active.state)
    events.append(dialogue(start, end, 2, r'{\an7\pos(%d,%d)}' % (x + 8, y + 5) +
                           esc(f'当前节点 · {state}'), 'PanelTitle'))
    line_y = y + 26
    for line in wrap(active.title, 34, 2):
        events.append(dialogue(start, end, 2, r'{\an7\pos(%d,%d)}' % (x + 8, line_y) + esc(line), 'Panel'))
        line_y += 17
    upstream = [by_id[dep] for dep in active.depends_on if dep in by_id]
    events.append(dialogue(start, end, 2, r'{\an7\pos(%d,%d)}{\fs11}' % (x + 8, line_y) +
                           r'{\c&H00FFFFA0&}' + esc('为什么做这一步：'), 'Panel'))
    if upstream:
        for node in upstream[:2]:
            line_y += 16
            mark = '☑' if node.state in DONE_STATES else ('▶' if node.state == 'active' else '☐')
            events.append(dialogue(start, end, 2, r'{\an7\pos(%d,%d)}{\fs11}' % (x + 8, line_y) +
                                   esc(f'↑ {mark} ' + trim(node.title, 26)), 'Panel'))
    else:
        line_y += 16
        events.append(dialogue(start, end, 2, r'{\an7\pos(%d,%d)}{\fs11}' % (x + 8, line_y) +
                               esc('↑ 无上游依赖（起始节点）'), 'Panel'))
    if active.actions:
        line_y += 16
        actions = ' / '.join(action_label(step) for step in active.actions[:2])
        events.append(dialogue(start, end, 2, r'{\an7\pos(%d,%d)}{\fs11}' % (x + 8, line_y) +
                               esc('动作：' + trim(actions, 30)), 'Panel'))
    if active.reason and active.state in FAILED_STATES:
        line_y += 16
        events.append(dialogue(start, end, 2, r'{\an7\pos(%d,%d)}{\fs11}' % (x + 8, line_y) +
                               r'{\c&H005050F0&}' + esc('失败：' + trim(active.reason, 28)), 'Panel'))
    events.append(dialogue(start, end, 2, r'{\an7\pos(%d,%d)}{\fs11}' % (x + 8, y + h - 18) +
                           esc(f'录像第 {clock:.1f} s'), 'Panel'))
    return events


def navigation_events(start, end, current, route, trail):
    if current is None:
        return []
    _, (x, y, z) = current

    def map_point(point):
        px, _, pz = point
        return (round(748 + (px - x) * 4), round(109 + (pz - z) * 4))

    events = [dialogue(start, end, 0, box('231A12', (649, 14, 194, 173), '30')),
              dialogue(start, end, 2, r'{\an7\pos(658,20)}寻路俯视图 · X/Z'),
              dialogue(start, end, 2, r'{\an7\pos(818,20)}N ↑'),
              dialogue(start, end, 2, r'{\an7\pos(658,166)}{\1c&H7FEBFF&}规划路线 {\1c&H90FF9F&}实际轨迹' +
                       f'   Y {y:.1f}')]
    for coords, color in ((route, '7FEBFF'), (trail, '90FF9F')):
        points = [map_point(p) for p in coords]
        for a, b in zip(points, points[1:]):
            if not all(651 <= u <= 840 and 40 <= v <= 161 for u, v in (a, b)):
                continue
            if polygon := stroke(a, b):
                events.append(dialogue(start, end, 1, drawing(color, polygon)))
    events.append(dialogue(start, end, 2, drawing('FFFFFF', [(748, 105), (752, 109), (748, 113), (744, 109)])))
    return events


def render(records, timeline, start_ms, duration, step=0.25, with_navigation=True):
    """Yield ASS dialogue lines for the whole clip; one sample per ``step`` seconds."""
    from collections import deque
    yield HEADER
    current = None
    route = []
    trail = deque(maxlen=64)
    changes = sorted((event for event in records if event['time_ms'] >= start_ms),
                     key=lambda event: event['time_ms'])
    route_time = -1
    index = 0
    for tick in range(int(round(duration / step)) + 1):
        start = tick * step
        end = min(duration, start + step)
        if end <= start:
            break
        clock = start_ms + start * 1000
        while index < len(changes) and changes[index]['time_ms'] <= clock:
            event = changes[index]
            index += 1
            if event['type'] == 'route':
                route = event['points']
                route_time = event['time_ms']
            elif event['type'] == 'position':
                point = tuple(event['point'])
                if current and (event['time_ms'] - current[0] > 1500 or
                                sum((p - q) ** 2 for p, q in zip(point, current[1])) ** .5 > 8):
                    trail.clear()
                    if route_time <= current[0]:
                        route = []
                if not trail or trail[-1] != point:
                    trail.append(point)
                current = event['time_ms'], point
        nodes = timeline.nodes_at(start)
        snapshot = timeline.run_state_at(start)
        run_state = (snapshot.run_state if snapshot else '') or 'running'
        yield from panel_events(start, end, timeline, nodes, start, run_state)
        yield from focus_events(start, end, nodes, start)
        if with_navigation and current is not None and clock - current[0] <= 1500:
            yield from navigation_events(start, end, current, route, trail)


def ffprobe_json(path):
    return json.loads(subprocess.run(
        ['ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries',
         'stream=width,height,r_frame_rate,nb_frames,duration', '-show_entries', 'format=duration',
         '-of', 'json', str(path)], text=True, capture_output=True, check=True).stdout)


def main():
    cli = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.add_argument('input', type=Path)
    cli.add_argument('output', type=Path)
    cli.add_argument('--trace', type=Path, help='Node navigation trace (position/route JSONL)')
    cli.add_argument('--start-ms', type=int, help='Epoch milliseconds of the first captured frame')
    cli.add_argument('--graph-log', type=Path, help='Loop log with GRAPH lines (capture-relative seconds)')
    cli.add_argument('--flow-state', type=Path, help='Live snapshot for node titles and dependencies')
    cli.add_argument('--no-navigation', action='store_true', help='Only draw the plan chain')
    args = cli.parse_args()
    if args.input.resolve() == args.output.resolve():
        cli.error('Use a separate output to preserve the original recording.')
    if args.trace and args.start_ms is None:
        cli.error('--trace needs --start-ms (epoch ms of the first recorded frame).')
    source = ffprobe_json(args.input)
    duration = float(source['streams'][0].get('duration') or source['format']['duration'])
    records = []
    if args.trace:
        records = [json.loads(line) for line in args.trace.read_text().splitlines() if line.strip()]
        if not any(r['type'] == 'position' and args.start_ms <= r['time_ms'] <= args.start_ms + duration * 1000
                   for r in records):
            cli.error('No recorded positions overlap this recording.')
    timeline = build_timeline(parse_flow_state(args.flow_state) if args.flow_state
                              else {'goal': '', 'nodes': []},
                              parse_graph_log(args.graph_log) if args.graph_log else [])
    if not timeline.nodes:
        cli.error('No plan nodes: supply --flow-state and/or --graph-log.')
    with tempfile.TemporaryDirectory() as directory:
        ass = Path(directory) / 'plan.ass'
        ass.write_text(''.join(render(records, timeline, args.start_ms or 0, duration,
                                      with_navigation=not args.no_navigation)), encoding='utf-8')
        subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-n', '-i', str(args.input.resolve()),
                        '-vf', 'ass=plan.ass', '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '19',
                        '-pix_fmt', 'yuv420p', '-c:a', 'copy', '-movflags', '+faststart',
                        str(args.output.resolve())], cwd=directory, check=True)
    print(json.dumps({'output': str(args.output), 'duration': duration,
                      'coverage': timeline.coverage, 'nodes': len(timeline.nodes)}, ensure_ascii=False))


if __name__ == '__main__':
    main()
