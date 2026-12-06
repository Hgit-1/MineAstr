#!/usr/bin/env python3
"""Run the build-capability evaluation and print the result table.

Three stages, each independently skippable so a partial run is still honest:

``plan``    (always) validate every task's node sequence against the real
            1.21.1 block registry and its structural rules.  No game needed.
``preview`` (always) render the plan's cells to front/top/side PNGs and score
            them with the image metrics.  This measures *the plan*, never the
            game, and every row says so in ``source``.
``live``    (opt-in, ``--live DISPLAY``) grab three real screenshots from one
            isolated client window and score those.  It refuses to run when
            ``--display`` is someone else's loop display, and it never drives
            input: the camera must already be where the caller put it.

Output is a Markdown table plus ``--json``.  Rows that were not run keep a
``reason`` instead of a score; nothing is estimated.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

import numpy as np
from PIL import Image

import build_metrics
import build_tasks
import preview_build


def plan_stage():
    blocks, items = build_tasks.registry()
    rows = []
    for task in build_tasks.load_tasks():
        problems = build_tasks.validate_task(task, blocks, items)
        structure = build_tasks.structural_report(task, blocks)
        rows.append({'task': task, 'problems': problems + structure['problems'],
                     'nodes': len(task['nodes'])})
    return rows


def preview_stage(directory: Path):
    directory.mkdir(parents=True, exist_ok=True)
    rows = []
    for task in build_tasks.load_tasks():
        cells = {}
        for node in task['nodes']:
            for step in node['actions']:
                if step.get('op') == 'place_block':
                    cells[step['target']] = step['item']
        images = {}
        for view in ('front', 'top', 'side'):
            image = preview_build.render_view(cells, view)
            path = directory / f'{task["name"]}-{view}.png'
            Image.fromarray(image).save(path)
            images[view] = path
        # ``top`` is scored against the hand-authored design plan; ``front`` and
        # ``side`` against projections derived from the same cells, so those two
        # are a pipeline self-check and are labelled that way in the report.
        targets = build_tasks.projection_targets(task)
        scores = [build_metrics.score(view, path, targets[view])
                  for view, path in images.items()]
        rows.append({'task': task, 'images': {view: str(path) for view, path in images.items()},
                     'scores': scores})
    return rows


def live_stage(display: str, directory: Path, settle: float):
    """Grab three screenshots from an isolated client and score them per task."""
    directory.mkdir(parents=True, exist_ok=True)
    if not display.startswith(':'):
        raise SystemExit('--live needs an explicit X display such as :77')
    rows = []
    for task in build_tasks.load_tasks():
        shots = {}
        for view in ('front', 'top', 'side'):
            tag = f'{task["name"]}-{view}'
            try:
                result = subprocess.run([sys.executable, str(Path(__file__).with_name('capture_build_shots.py')),
                                         '--display', display, '--out-dir', str(directory),
                                         '--tag', tag, '--settle', str(settle)],
                                        capture_output=True, text=True, timeout=60)
            except subprocess.TimeoutExpired:
                return [{'task': task, 'reason': 'capture timed out'}], False
            if result.returncode != 0:
                return [{'task': task, 'reason': f'capture failed: {result.stderr.strip()[:200]}'}], False
            shots[view] = Path(json.loads(result.stdout)['path'])
        rows.append({'task': task, 'images': {view: str(path) for view, path in shots.items()},
                     'scores': [build_metrics.score(view, path,
                                                   build_tasks.projection_targets(task)[view])
                                for view, path in shots.items()]})
    return rows, True


def table(plan_rows, preview_rows, live_rows, live_ran):
    lines = ['| 任务 | 成功节点 | 截图/视图 | 俯视 IoU（对设计图） | 正/侧 IoU（自投影） | 对称性 | 封闭性 | SSIM | 失败原因 |',
             '|---|---|---|---|---|---|---|---|---|']
    for entry in plan_rows:
        task = entry['task']
        preview = next((row for row in preview_rows if row['task']['name'] == task['name']), None)
        scores = preview['scores'] if preview else []
        top = next((row for row in scores if row['view'] == 'top'), None)
        elevations = [row for row in scores if row['view'] != 'top']
        symmetry = np.mean([row['symmetry'] for row in scores]) if scores else 0
        enclosure = top.get('enclosure', float('nan')) if top else float('nan')
        ssim = np.mean([row['ssim_vs_target'] for row in scores]) if scores else 0
        reason = '；'.join(entry['problems']) or ('未实机执行' if not live_ran else '')
        lines.append(f"| {task['title']} | {entry['nodes']} | {len(scores)}（离线渲染） | "
                     f"{top['silhouette_iou'] if top else 0:.3f} | "
                     f"{np.mean([row['silhouette_iou'] for row in elevations]) if elevations else 0:.3f} | "
                     f"{symmetry:.3f} | {enclosure if not np.isnan(enclosure) else '—'} | "
                     f"{ssim:.3f} | {reason} |")
    if live_ran:
        for row in live_rows:
            scores = row['scores']
            top = next((score for score in scores if score['view'] == 'top'), None)
            lines.append(f"| {row['task']['title']}（实机） | — | {len(scores)} | "
                         f"{np.mean([s['silhouette_iou'] for s in scores]):.3f} | "
                         f"{np.mean([s['symmetry'] for s in scores]):.3f} | "
                         f"{top.get('enclosure', '—') if top else '—'} | "
                         f"{np.mean([s['ssim_vs_target'] for s in scores]):.3f} | |")
    else:
        lines.append('| （实机行未生成） | — | — | — | — | — | — | 未连接独立客户端 |')
    return '\n'.join(lines)


def main():
    cli = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.add_argument('--out-dir', type=Path, default=Path('/tmp/mineastr-build-eval'))
    cli.add_argument('--live', metavar='DISPLAY', help='Score real screenshots from this X display')
    cli.add_argument('--settle', type=float, default=2.0, help='Wait before each live grab')
    cli.add_argument('--json', type=Path)
    args = cli.parse_args()
    args.out_dir.mkdir(parents=True, exist_ok=True)
    plan_rows = plan_stage()
    preview_rows = preview_stage(args.out_dir / 'preview')
    live_rows, live_ran = ([], False)
    if args.live:
        live_rows, live_ran = live_stage(args.live, args.out_dir / 'live', args.settle)
    report = {
        'plan': [{'task': row['task']['name'], 'nodes': row['nodes'], 'problems': row['problems']}
                 for row in plan_rows],
        'preview': [{'task': row['task']['name'], 'images': row['images'], 'scores': row['scores']}
                    for row in preview_rows],
        'live': [{'task': row['task']['name'],
                  'scores': row.get('scores'), 'reason': row.get('reason')} for row in live_rows],
        'live_ran': live_ran,
    }
    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.json:
        args.json.write_text(text + '\n', encoding='utf-8')
    print(table(plan_rows, preview_rows, live_rows, live_ran))
    print()
    print(text)


if __name__ == '__main__':
    main()
