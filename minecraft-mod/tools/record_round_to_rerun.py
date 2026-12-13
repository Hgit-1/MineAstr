#!/usr/bin/env python3
"""Embed original gameplay and replay the same round's plan in a Rerun recording."""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from tempfile import TemporaryDirectory

from plan_chain import FAILED_STATES, STATE_LABELS, parse_graph_log

TIMELINE = 'replay_time'
MILESTONE = re.compile(r'\b(MILESTONE|GOAL) (\S+) count=(\d+) tick=(\d+) t=([\d.]+)s$')
SUMMARY = re.compile(r'\bSUMMARY verified=(True|False) duration=([\d.]+)s')


def md(value):
    return re.sub(r'([\\`*_<>\[\]])', r'\\\1', ' '.join(str(value).split()))


def plan_records(log_path: Path, goal: str):
    """Replay only observed nodes and metadata that existed at the cursor."""
    source = log_path.read_text(encoding='utf-8').splitlines()
    metadata = []
    events = []
    for line in source:
        if line.startswith('PLAN_META '):
            _, time, payload = line.split(' ', 2)
            metadata.append((float(time), json.loads(payload)))
        elif milestone := MILESTONE.search(line):
            kind, item, count, tick, time = milestone.groups()
            label = '目标已由服务器核验' if kind == 'GOAL' else '服务器库存里程碑'
            events.append((float(time), 'INFO', f'{label}：{item} ×{count}（tick {tick}）'))
        elif summary := SUMMARY.search(line):
            verified, time = summary.groups()
            label = '本轮结束：目标已核验' if verified == 'True' else '本轮结束：目标未核验'
            events.append((float(time), 'INFO' if verified == 'True' else 'WARN', label))
    metadata.sort(key=lambda entry: entry[0])
    snapshots = parse_graph_log(log_path)
    if not snapshots:
        raise ValueError(f'no valid GRAPH snapshots in {log_path}')
    plan = [(0.0, f'# {md(goal)}\n\n等待第一条计划记录。')]
    last_nodes = {}
    last_run = None
    descriptions = {}
    meta_index = 0
    for snap in snapshots:
        while meta_index < len(metadata) and metadata[meta_index][0] <= snap.t:
            descriptions.update(metadata[meta_index][1])
            meta_index += 1
        lines = [f'# {md(goal)}']
        if snap.reason:
            lines.append(f'运行说明：{md(snap.reason)}')
        lines.append('## 当前计划')
        for ident, state in snap.states.items():
            description = descriptions.get(ident, {})
            title = description.get('title') or ident
            reason = snap.reasons.get(ident, '')
            label = STATE_LABELS[state]
            if last_nodes.get(ident) != (state, reason):
                events.append((snap.t, 'WARN' if state in FAILED_STATES else 'INFO',
                               f'{title} · {label}' + (f'：{reason}' if reason else '')))
            last_nodes[ident] = (state, reason)
            lines.append(f'- **{label}**　{md(title)}' + (f'：{md(reason)}' if reason else ''))
            deps = description.get('depends_on')
            if deps:
                upstream = [descriptions.get(dep, {}).get('title') or dep for dep in deps]
                lines.append('  - 依赖：' + '、'.join(map(md, upstream)))
        earlier = [(ident, values) for ident, values in last_nodes.items() if ident not in snap.states]
        if earlier:
            lines.append('## 此前记录（最后观测状态）')
            for ident, (state, _) in earlier:
                title = descriptions.get(ident, {}).get('title') or ident
                lines.append(f'- {STATE_LABELS[state]}　{md(title)}')
        if not descriptions:
            lines.append('\n旧日志未记录依赖关系。')
        document = '\n'.join(lines).replace('\n## ', '\n\n## ')
        if document != plan[-1][1]:
            if snap.t == plan[-1][0]:
                plan[-1] = (snap.t, document)
            else:
                plan.append((snap.t, document))
        run = (snap.run_state, snap.reason)
        if run != last_run and snap.reason:
            events.append((snap.t, 'WARN' if any(state in FAILED_STATES for state in snap.states.values())
                           else 'INFO', f'运行说明：{snap.reason}'))
        last_run = run
    return plan, sorted(events, key=lambda entry: entry[0]), len(snapshots)


def _log_telemetry(rr, rec, recording, duration=None):
    from record_to_rerun import RerunWriter, emit_recording_data
    with rec:
        writer = RerunWriter(rr, 'MineAstr', TIMELINE, mod_playback=True)
        writer.initialize_scene()
        emit_recording_data(writer, recording, duration=duration)


def export_telemetry_only(telemetry_path: Path, output: Path, *, capture_start_ms: float) -> dict:
    """Keep the server recording when no game video/plan can be verified."""
    import rerun as rr
    from record_to_rerun import parse_mod_jsonl, playback_blueprint

    recording = parse_mod_jsonl(telemetry_path, capture_start_ms=capture_start_ms, want_player_video=False)
    if not recording.trail():
        raise ValueError(f'no recorded MineAstrRecord positions in {telemetry_path}')
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as staging:
        temp = Path(staging) / output.name
        rec = rr.RecordingStream('MineAstr Server Telemetry Only')
        rec.save(temp, default_blueprint=playback_blueprint(TIMELINE))
        try:
            _log_telemetry(rr, rec, recording)
        finally:
            rec.flush()
            rec.disconnect()
        temp.replace(output)
    return {'telemetry_samples': len(recording.samples), 'telemetry_events': len(recording.events),
            'telemetry_warnings': recording.warnings}


def export(video_path: Path, log_path: Path, output: Path, goal: str = '获得铁镐', *,
           telemetry_path: Path | None = None, capture_start_ms: float | None = None,
           window_label: str = '游戏实录') -> dict:
    """Only embed frames from the game window, never a rendered trajectory."""
    import rerun as rr
    import rerun.blueprint as bp

    plan, events, snapshots = plan_records(log_path, goal)
    asset = rr.AssetVideo(path=video_path)
    frame_ns = asset.read_frame_timestamps_nanos()
    if not len(frame_ns):
        raise ValueError(f'no video frames in {video_path}')
    duration = frame_ns[-1].item() / 1e9
    telemetry = None
    if telemetry_path is not None:
        from record_to_rerun import parse_mod_jsonl
        if capture_start_ms is None:
            raise ValueError('capture_start_ms is required to synchronize MineAstrRecord')
        telemetry = parse_mod_jsonl(telemetry_path, capture_start_ms=capture_start_ms,
                                    capture_duration=duration)
        if not telemetry.trail():
            raise ValueError(f'no synchronized MineAstrRecord positions in {telemetry_path}')
    status = bp.TextLogView(origin='/events', name='状态变化与核验')
    rows = [bp.Horizontal(bp.Spatial2DView(origin='/gameplay', name=window_label),
                          bp.TextDocumentView(origin='/plan', name='计划链'), column_shares=[3, 2])]
    if telemetry is None:
        rows.append(status)
        shares = [3, 1]
    else:
        from record_to_rerun import playback_views
        analysis, actions = playback_views(TIMELINE)
        rows.extend([analysis, bp.Tabs(actions, status, active_tab=0)])
        shares = [5, 3, 2]
    blueprint = bp.Blueprint(
        bp.Vertical(*rows, row_shares=shares),
        bp.BlueprintPanel(state='collapsed'),
        bp.SelectionPanel(state='collapsed'),
        bp.TimePanel(timeline=TIMELINE, state='expanded'),
    )
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as staging:
        temp = Path(staging) / output.name
        rec = rr.RecordingStream('MineAstr Gameplay')
        rec.save(temp, default_blueprint=blueprint)
        try:
            rec.log('/gameplay', asset, static=True, strict=True)
            rec.send_columns('/gameplay',
                             indexes=[rr.TimeColumn(TIMELINE, duration=1e-9 * frame_ns)],
                             columns=rr.VideoFrameReference.columns_nanos(frame_ns), strict=True)
            for time, document in plan:
                rec.set_time(TIMELINE, duration=time)
                rec.log('/plan', rr.TextDocument(document, media_type='text/markdown'), strict=True)
            for time, level, message in events:
                rec.set_time(TIMELINE, duration=time)
                rec.log('/events', rr.TextLog(message, level=level), strict=True)
            if telemetry is not None:
                _log_telemetry(rr, rec, telemetry, duration)
        finally:
            rec.flush()
            rec.disconnect()
        temp.replace(output)
    return {'output': str(output), 'video_frames': len(frame_ns), 'graph_samples': snapshots,
            'plan_updates': len(plan), 'events': len(events), 'last_frame_s': duration,
            'telemetry_samples': len(telemetry.samples) if telemetry else 0,
            'telemetry_events': len(telemetry.events) if telemetry else 0,
            'telemetry_warnings': telemetry.warnings if telemetry else []}


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('video', type=Path, help='original MP4 from the benchmark')
    cli.add_argument('log', type=Path, help='same-round driver log with GRAPH lines')
    cli.add_argument('output', type=Path, help='output RRD file')
    cli.add_argument('--goal', default='获得铁镐')
    cli.add_argument('--telemetry', type=Path, help='same-round MineAstrRecord directory')
    cli.add_argument('--capture-start-ms', type=float, help='capture epoch in milliseconds from the driver log')
    cli.add_argument('--window-label', default='游戏实录', help='label for the actual recorded window perspective')
    args = cli.parse_args()
    print(json.dumps(export(args.video, args.log, args.output, args.goal,
                            telemetry_path=args.telemetry, capture_start_ms=args.capture_start_ms,
                            window_label=args.window_label), ensure_ascii=False))


if __name__ == '__main__':
    main()
