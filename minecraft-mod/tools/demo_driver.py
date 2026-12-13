#!/usr/bin/env python3
"""Unattended round driver: one real Minecraft round, one honest record.

This replaces the old ``/tmp/mineastr-demo.py`` (lost with tmpfs).  It does the
same job minus the ephemeral state:

* it is the AstrBot side of the bridge, so the plugin's own ``SurvivalRunner``
  schedules the run - no separate planning logic lives here;
* every node state it prints comes from the plugin's run document, and every
  completion claim comes from a server-issued ``survival_evidence`` payload;
* it writes the round log, the flow snapshot, the navigation-trace copy and a
  ``progress.log`` line into ``astrbot-plugin/runtime-state/`` instead of
  ``/tmp``, so a reboot cannot orphan the audit trail;
* it uses ``ffmpeg -f x11grab -window_id`` only for an independently identified
  client window. The unedited MP4 stays under ``diagnostics/`` until render
  evidence covers the entire capture. A Dev camera, menu, pause, third-person
  frame or evidence gap makes the primary RRD server telemetry only.

Acceptance semantics are unchanged: the world must be a fresh default world
with a blank seed, no commands, no bonus chest and no gifts; the run starts
from an empty backpack (proved by the first server evidence) and the goal is
declared by inventory evidence only.

For an owned run, use ``tools/client_broker.py run`` (as in ``tools/run_round.sh``).
The broker passes the launch ID, PID, display, X11 window ID, world and real game
folder to its child driver. The driver cross-checks server evidence and each
rendered camera frame; it does not focus the window or take over the player.
Run directly without this binding to collect telemetry without capturing a window::

    python3 tools/demo_driver.py --round 77 --display :99 --no-video --max-seconds 900

``--dry-run`` connects, prints the server session and exits without starting a
run, which is the safe way to check the bridge after a reboot.
"""
from __future__ import annotations

import argparse
import asyncio
import importlib
import json
import os
import signal
import subprocess
import sys
import time
import traceback
import types
import uuid
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))

import runtime_paths  # noqa: E402
from capture_proof import CaptureIdentity, VerifiedClip, verify_clip, wait_for_window  # noqa: E402

from aiohttp import web  # noqa: E402

PLUGIN = Path(__file__).resolve().parents[2] / 'astrbot-plugin'
MOD_ROOT = Path(__file__).resolve().parents[1]

package = types.ModuleType('mineastr_driver')
package.__path__ = [str(PLUGIN)]
sys.modules[package.__name__] = package
runner_module = importlib.import_module('mineastr_driver.task_runner')

GOAL_ITEMS = {
    'iron_pickaxe': 'minecraft:iron_pickaxe',
    'stone_pickaxe': 'minecraft:stone_pickaxe',
    'wooden_pickaxe': 'minecraft:wooden_pickaxe',
    'iron_ingot': 'minecraft:iron_ingot',
    'raw_iron': 'minecraft:raw_iron',
}


def inventory_goal_met(inventory, item, required, elapsed, time_limit):
    """Count a timely, authoritative inventory observation, not a dig or a sighting."""
    count = inventory.get(item)
    return type(count) is int and count >= required >= 1 and 0 <= elapsed <= time_limit


# Items worth a timestamp in progress.log: they are the rungs of the chain.
WATCHED = ('minecraft:oak_log', 'minecraft:spruce_log', 'minecraft:birch_log',
           'minecraft:dark_oak_log', 'minecraft:acacia_log', 'minecraft:jungle_log',
           'minecraft:oak_planks', 'minecraft:spruce_planks', 'minecraft:birch_planks',
           'minecraft:crafting_table', 'minecraft:stick', 'minecraft:wooden_pickaxe',
           'minecraft:cobblestone', 'minecraft:stone_pickaxe', 'minecraft:coal',
           'minecraft:raw_iron', 'minecraft:furnace', 'minecraft:iron_ingot',
           'minecraft:iron_pickaxe', 'minecraft:torch', 'minecraft:bread',
           'minecraft:cooked_porkchop', 'minecraft:cooked_beef', 'minecraft:apple')

connections: dict[str, web.WebSocketResponse] = {}
# Metadata per live bridge socket, keyed by the same unique id as ``connections``.
# Round 85 showed why the key cannot be ``server_id``: a stale client from an
# earlier round kept answering on the same port, both mods announced
# ``server_id=minecraft``, and the second ``hello`` silently replaced the first
# socket. The driver then asked the *old* world for evidence, the new world's
# server rejected the run id as 运行授权失效, and the round logged 591 identical
# warnings while never touching the world it had started.
connection_meta: dict[str, dict] = {}
pending: dict[str, asyncio.Future] = {}


def _connections_for(server_id: str) -> list[str]:
    """Live connection ids that announce ``server_id``."""
    return [key for key, meta in connection_meta.items()
            if meta.get('server_id') == server_id and key in connections
            and not connections[key].closed]


class Adapter:
    """The calls ``SurvivalRunner`` makes, over the real bridge.

    ``_find_agent_task`` is not optional: ``_reconcile`` uses it to decide
    whether an in-flight action finished, and without it every action raises
    ``AttributeError``, ``_tick`` swallows it and the run stalls for ever at
    "证据暂不可用". The plugin's adapter cannot be imported here (it needs the
    AstrBot host), so this mirrors its lookup exactly; ``tools/test_demo_driver``
    checks the two agree.
    """

    @staticmethod
    def _find_agent_task(agent, task_id):
        if not isinstance(agent, dict):
            return None
        active = agent.get('active_task')
        if isinstance(active, dict) and str(active.get('task_id') or '') == task_id:
            return active
        recent = agent.get('recent_tasks')
        if isinstance(recent, list):
            for task in reversed(recent):
                if isinstance(task, dict) and str(task.get('task_id') or '') == task_id:
                    return task
        return None

    async def survival_server_ids(self):
        seen, unique = set(), []
        for key, meta in connection_meta.items():
            server_id = meta.get('server_id')
            if server_id and key in connections and server_id not in seen:
                seen.add(server_id)
                unique.append(server_id)
        return unique

    async def query_survival(self, server, op, params=None):
        query = {'status': 'agent_status', 'observe': 'agent_observe'}.get(op, 'survival_' + op)
        return await self.send(server, dict(query=query, **(params or {})))

    async def submit_survival_action(self, server, world, run, auth, tid, op, args):
        return await self.send(server, dict(query='agent_task', task_id=tid, task_type=op, args=args,
                                            survival_run_id=run, survival_authorization=auth,
                                            survival_world_id=world))

    async def send(self, server, data):
        """Send to *exactly one* live socket for ``server``.

        Ambiguity is an error, never a guess. Picking one of two sockets at
        random is how a round ends up interrogating a world it never started,
        and the symptom is indistinguishable from a server-side rejection.
        """
        matches = _connections_for(server)
        if len(matches) != 1:
            raise RuntimeError(f'服务器 {server} 的连接数为 {len(matches)}，不是唯一连接')
        ident = uuid.uuid4().hex
        future = asyncio.get_running_loop().create_future()
        pending[ident] = future
        try:
            await connections[matches[0]].send_json(dict(type='query', message_id=ident, **data))
            return await asyncio.wait_for(future, 30)
        finally:
            pending.pop(ident, None)


async def handler(request):
    ws = web.WebSocketResponse(heartbeat=30, max_msg_size=8 * 1024 * 1024)
    await ws.prepare(request)
    key = None
    try:
        async for msg in ws:
            if msg.type != web.WSMsgType.TEXT:
                continue
            try:
                data = json.loads(msg.data)
            except ValueError:
                continue
            kind = data.get('type')
            if kind == 'hello':
                server_id = str(data.get('server_id') or '')
                if not server_id:
                    continue
                if key is not None:
                    # A second hello on the same socket is a duplicate, not a
                    # new connection; keep the id so the finally block matches.
                    connection_meta[key]['server_id'] = server_id
                else:
                    # Key every socket by a value it alone owns. Using the
                    # advertised server_id as the key let a stale client and the
                    # round's own client overwrite each other, so "which world
                    # am I talking to" became unanswerable.
                    key = uuid.uuid4().hex
                    connections[key] = ws
                    connection_meta[key] = {'server_id': server_id,
                                            'mod_version': data.get('mod_version'),
                                            'minecraft_version': data.get('minecraft_version')}
                await ws.send_json(dict(type='configuration', protocol=2, bot_display_name='AstrBot'))
                print(f'hello server={server_id} mod={data.get("mod_version")} '
                      f'mc={data.get("minecraft_version")} connections={len(connections)}',
                      flush=True)
            elif kind == 'query_result':
                future = pending.get(data.get('message_id'))
                if future and not future.done():
                    future.set_result(data)
    finally:
        if key is not None:
            connections.pop(key, None)
            connection_meta.pop(key, None)
    return ws


def response_data(response):
    if not isinstance(response, dict) or response.get('ok') is False:
        raise RuntimeError(f'Minecraft 拒绝请求：{str(response)[:200]}')
    data = response.get('data', response)
    if not isinstance(data, dict) or data.get('ok') is False:
        raise RuntimeError(f'Minecraft 未确认操作：{str(data)[:200]}')
    return data


async def wait_ready(adapter: Adapter, rounds: int, world: str | None = None):
    """Wait for one world whose survival session is usable and whose bot is online.

    ``world`` pins the *save name* of the client this round launched. The server
    mints ``world_id`` when a save first loads, so the driver cannot know it in
    advance; the save name is what it does know, and requiring it here is what
    stops the round from adopting whatever client happens to answer the port.

    Returns ``(server_id, session, status)``. ``server_id`` is the value the mod
    advertises; every subsequent query resolves it to exactly one live socket
    and raises if that is not true.
    """
    for _ in range(rounds):
        if len(connections) > 1:
            raise SystemExit('多个世界同时连接；请先隔离本轮客户端')
        if connections:
            server_id = next(iter(connection_meta.values())).get('server_id')
            if not server_id:
                await asyncio.sleep(1)
                continue
            try:
                session = response_data(await adapter.query_survival(server_id, 'session'))
                status = response_data(await adapter.query_survival(server_id, 'status'))
            except RuntimeError as error:
                print(f'等待会话：{error}', flush=True)
            else:
                agent = status.get('agent') or {}
                named = session.get('world_name')
                if world and named is not None and named != world:
                    raise SystemExit(f'端口上应答的是另一个存档：期望 {world!r}，实际 {named!r}；'
                                     '拒绝把本轮授权绑到别人的世界上')
                ready = (session.get('available') and session.get('owner_online')
                         and not session.get('paused') and agent.get('state') == 'online')
                if ready:
                    return server_id, session, status
                print('等待世界主人/Bot 就绪：' + json.dumps(
                    {'available': session.get('available'), 'owner': session.get('owner_online'),
                     'paused': session.get('paused'), 'agent': agent.get('state'),
                     'world_name': named}, ensure_ascii=False),
                    flush=True)
        await asyncio.sleep(1)
    raise SystemExit('等待超时：没有可用的单人世界（需要世界主人在线且 Bot 已登录）')


def runtime_identity() -> dict:
    """Which agent runtime the client is actually running.

    The game directory is a parameter, not a constant. `run_round.sh` runs the
    client from `run-main` (so two rounds can never share a world or a config),
    while the build output lands in `run`. Reading only `run` therefore reported
    the *old* runtime for a round that was actually running the new one - round
    90 logged `runtime=0.12.0-dev.3-a0f82138f6b2, sources_match: false` while
    the client had already unpacked `a108122e5c0a` into `run-main`. Any
    "is the deployed runtime the one I built" claim has to read the tree the
    client uses.
    """
    root = game_dir() / 'config' / 'mineastr' / 'agent-runtime'
    info = {'runtime_dir': None, 'runtime_sha256': None, 'sources_match': None,
            'runtime_root': str(root)}
    if not root.is_dir():
        return info
    dirs = sorted((p for p in root.iterdir() if (p / '.complete').is_file()),
                  key=lambda p: p.stat().st_mtime)
    if not dirs:
        return info
    newest = dirs[-1]
    marker = newest / '.complete'
    info['runtime_dir'] = newest.name
    if marker.is_file():
        info['runtime_sha256'] = marker.read_text(encoding='utf-8').strip()
    source = MOD_ROOT / 'src' / 'agent'
    if source.is_dir() and newest.is_dir():
        names = sorted(p.name for p in source.glob('*.js'))
        same = all((newest / name).is_file()
                   and (newest / name).read_bytes() == (source / name).read_bytes() for name in names)
        info['sources_match'] = bool(names) and same
        info['source_files'] = len(names)
    return info


def game_dir() -> Path:
    """The game directory this driver's client runs in.

    Mirrors `round_client.prepare_game_dir`: the broker starts the client with
    `--game-dir`, defaulting to `run-main`. Kept as one function so the runtime
    check, the trace and the recording window cannot disagree about which tree
    they are describing.
    """
    override = os.environ.get('MINEASTR_GAME_DIR')
    return Path(override).resolve() if override else (MOD_ROOT / 'run-main')


def write_flow_state(run_public: dict, goal: str) -> None:
    nodes = []
    for node in run_public.get('nodes') or []:
        nodes.append({
            'id': node.get('id'),
            'title': node.get('title') or node.get('id'),
            'state': node.get('state') or 'pending',
            'depends_on': node.get('depends_on') or [],
            'actions': node.get('actions') or node.get('implementation') or [],
        })
    payload = {'goal': goal, 'servers': [], 'runs': [{
        'run_id': run_public.get('run_id'), 'state': run_public.get('state'),
        'goal': goal, 'nodes': nodes, 'stage': run_public.get('stage'),
        'progress': run_public.get('progress'), 'reason': run_public.get('reason'),
    }]}
    path = runtime_paths.flow_state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding='utf-8')
    temporary.replace(path)


def require_backend(status: dict, expected: str | None = None) -> str:
    selected = status.get('execution_backend')
    reported = (status.get('agent') or {}).get('backend')
    if ((selected and reported and selected != reported)
            or ('baritone' in (selected, reported) and selected != reported)):
        raise SystemExit(f'执行后端未核实：服务端 {selected}，Bot {reported}；未启动测试')
    backend = selected or reported or 'unknown'
    if expected is not None and backend != expected:
        raise SystemExit(f'执行后端不符：期望 {expected}，实际 {backend}；未启动测试')
    return backend


def round_time_limit(initial: dict, override: float | None = None) -> float:
    # An explicit override (e.g. --max-seconds 1000) always wins, for every
    # dimension/biome; the desert default only applies when none was given.
    if override is not None:
        return override
    return 600.0 if (initial.get('dimension'), initial.get('biome')) == (
        'minecraft:overworld', 'minecraft:desert') else 420.0


def graph_line(seconds: float, run_public: dict) -> str:
    nodes = [(node.get('id'), node.get('state') or 'pending',
              (node.get('reason') or None), node.get('evidence') or [])
             for node in run_public.get('nodes') or []]
    head = (run_public.get('state') or 'running', run_public.get('reason') or '')
    return f'GRAPH {seconds:.2f} ({head[0]!r}, {head[1]!r}, {nodes!r})\n'


async def stop_window_capture(recorder, identity):
    # Bracket the actual x11grab lifetime, not just the goal/evidence interval.
    clean = False
    if recorder.poll() is None:
        recorder.send_signal(signal.SIGINT)
        try:
            clean = await asyncio.to_thread(recorder.wait, timeout=30) in (0, 255)
        except subprocess.TimeoutExpired:
            recorder.kill()
            await asyncio.to_thread(recorder.wait)
    end_ms = time.time_ns() / 1_000_000
    if clean:
        clean = await wait_for_window(identity, after_ms=end_ms)
    return end_ms, clean


def ffprobe(path: Path) -> dict:
    out = subprocess.run(['ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries',
                          'stream=width,height,r_frame_rate,nb_frames,duration',
                          '-show_entries', 'format=duration,size', '-of', 'json', str(path)],
                         text=True, capture_output=True, check=False)
    if out.returncode != 0:
        return {}
    payload = json.loads(out.stdout)
    stream = (payload.get('streams') or [{}])[0]
    return {'width': stream.get('width'), 'height': stream.get('height'),
            'r_frame_rate': stream.get('r_frame_rate'),
            'nb_frames': stream.get('nb_frames'),
            'duration': float(stream.get('duration') or payload.get('format', {}).get('duration') or 0),
            'bytes': int(payload.get('format', {}).get('size') or path.stat().st_size)}


def close_stale_runs(path: Path, emit) -> None:
    if not path.is_file():
        return
    try:
        runs = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return
    changed = False
    for run in runs if isinstance(runs, list) else []:
        if isinstance(run, dict) and run.get('state') not in ('stopped', 'completed'):
            run['state'] = 'stopped'
            run['reason'] = '客户端已结束；驱动在开新轮前闭合此记录'
            run['inflight'] = None
            changed = True
            emit(f'closed stale run {run.get("run_id")} (world {(run.get("world_id") or "")[:8]})')
    if changed:
        path.write_text(json.dumps(runs, ensure_ascii=False), encoding='utf-8')


def find_window(display: str):
    # Use the same game-window checks as the broker; a desktop launcher can
    # contain “Minecraft” in its title and be larger than the actual game.
    from client_broker import window_of
    authority = os.environ.get('XAUTHORITY') if display == os.environ.get('DISPLAY') else None
    return window_of(display, xauthority=authority, require_unique=True)


def export_round_replay(clip, round_log, output, goal, telemetry_path, capture_start_ms, emit):
    from record_round_to_rerun import export, export_telemetry_only

    # A raw path, a successful ffprobe, and the camera *setting* are not proof.
    if isinstance(clip, VerifiedClip) and clip.start_ms == capture_start_ms and clip.unchanged():
        try:
            result = export(clip.path, round_log, output, goal, telemetry_path=telemetry_path,
                            capture_start_ms=capture_start_ms, window_label='Bot 第一人称游戏窗口实录')
        except Exception as error:
            if telemetry_path is None:
                raise
            emit(f'合并回放失败，原始 MP4 保留，仅导出服务器遥测：{error}', 'WARN')
        else:
            emit(f'Rerun 回放 -> {output}（{result["video_frames"]} 帧实拍，'
                 f'{result["telemetry_samples"]} 个服务器样本）')
            for warning in result['telemetry_warnings']:
                emit(warning, 'WARN')
            return
    if telemetry_path is not None:
        result = export_telemetry_only(telemetry_path, output, capture_start_ms=capture_start_ms)
        emit(f'Rerun 仅服务器遥测（无游戏画面或计划）：{output}（{result["telemetry_samples"]} 样本）')
        for warning in result['telemetry_warnings']:
            emit(warning, 'WARN')


async def round_main(args) -> int:
    runtime_paths.ensure()
    round_log = runtime_paths.round_log(args.round)
    round_log.parent.mkdir(parents=True, exist_ok=True)
    trace = runtime_paths.trace_path(args.round)
    trace.parent.mkdir(parents=True, exist_ok=True)
    live_trace = Path(os.environ.get('MINEASTR_RECORD_NAV_TRACE') or '')
    if not live_trace.is_absolute():
        live_trace = None
    log = round_log.open('w', encoding='utf-8')

    def emit(text: str, kind: str = 'INFO') -> None:
        stamp = time.strftime('%H:%M:%S')
        log.write(f'{stamp} {kind} {text}\n')
        log.flush()
        print(f'{stamp} {kind} {text}', flush=True)

    identity = runtime_identity()
    emit(f'runtime={json.dumps(identity, ensure_ascii=False)}')
    # The client unpacks the runtime *after* it starts, and the first sample is
    # taken as soon as the driver has a socket - a few seconds before the
    # unpacked tree appears. Round 108 recorded the previous runtime's hash
    # while the client was already running the new one, which makes the
    # "runtime hash matches src/agent" method check unanswerable after the fact.
    # Re-sample once the round's world is ready and the agent is online, and use
    # that answer for the progress line.
    def confirmed_identity() -> dict:
        for _ in range(40):
            current = runtime_identity()
            if current.get('runtime_dir') and current.get('sources_match') is not None:
                return current
            time.sleep(0.5)
        return runtime_identity()
    emit(f'paths={json.dumps(runtime_paths.describe(), ensure_ascii=False)}')

    app = web.Application()
    app.router.add_get('/ws', handler)
    host = web.AppRunner(app)
    await host.setup()
    try:
        await web.TCPSite(host, '127.0.0.1', args.port).start()
    except OSError as error:
        log.close()
        raise SystemExit(f'端口 {args.port} 被占用（可能有另一轮 demo 在跑）：{error}')
    adapter = Adapter()
    recorder = None
    telemetry_path = None
    telemetry_pending = False

    async def finish_telemetry():
        nonlocal telemetry_pending
        if not telemetry_pending:
            return
        telemetry_pending = False
        try:
            result = await asyncio.wait_for(runner._query(adapter, run, 'record_stop'), timeout=8)
            if not result.get('complete') or result.get('dropped'):
                emit(f'MineAstrRecord 可能不完整：{result}', 'WARN')
        except Exception as error:
            emit(f'MineAstrRecord 停止请求失败：{error}', 'WARN')

    try:
        key, session, status = await wait_ready(adapter, args.ready_seconds, args.world)
        world_id = session.get('world_id')
        backend = require_backend(status, args.require_backend)
        # This fingerprint belongs to Node, not to the Baritone Java runtime.
        if backend in {'mineflayer', 'unknown'}:
            identity = confirmed_identity()
        else:
            identity = {'runtime_sha256': None, 'sources_match': None, 'backend': backend}
        emit(f'runtime_confirmed={json.dumps(identity, ensure_ascii=False)}')
        emit(f'world={world_id} server={key} backend={backend} agent={json.dumps(status.get("agent", {}).get("state"))}')
        emit(f'world_spawn={json.dumps(status.get("world_spawn"), ensure_ascii=False)}')
        if args.dry_run:
            emit('dry-run：只检查桥接与存活，不启动运行')
            return 0

        async def _no_model(_adapter, _prompt):
            # No model in an unattended round; the rule planner must stand alone.
            raise runner_module.PlanError('本轮不使用模型')

        checkpoint = runtime_paths.runs_checkpoint()
        # A checkpoint is meant to survive a restart so an interrupted run can be
        # reconciled. It also survives a *finished* one: rounds that ended when
        # their client was killed leave `state=running` behind, and `owns()` then
        # refuses every later round with "已有运行". Close those records here -
        # no server is holding that lease any more, which the session check above
        # has just confirmed.
        close_stale_runs(checkpoint, emit)
        runner = runner_module.SurvivalRunner(lambda: adapter, _no_model, path=checkpoint)
        # The plugin's scheduler deliberately swallows one exception per tick and
        # keeps the checkpoint (right for an unattended run, useless for a
        # diagnosis). Log the traceback once per distinct message so a stalled
        # round names its cause instead of only reporting the generic reason.
        _original_advance = runner._advance
        _seen = set()

        async def advance_with_traceback(adapter, run):
            try:
                return await _original_advance(adapter, run)
            except BaseException as error:  # noqa: BLE001 - re-raised unchanged
                # `_tick` catches this and keeps the checkpoint, which is right
                # for an unattended run but hides the cause. Name it once.
                text = f'{type(error).__name__}: {error}'
                if text not in _seen:
                    _seen.add(text)
                    emit('调度异常 ' + text, 'TRACE')
                    traceback.print_exc(file=log)
                    log.flush()
                raise

        runner._advance = advance_with_traceback
        _original_tick = runner._tick
        _seen = set()

        async def tick_with_traceback(run):
            try:
                return await _original_tick(run)
            except BaseException as error:  # noqa: BLE001 - re-raised unchanged
                text = f'{type(error).__name__}: {error}'
                if text not in _seen:
                    _seen.add(text)
                    emit('调度异常 ' + text, 'TRACE')
                    traceback.print_exc(file=log)
                    log.flush()
                raise

        runner._tick = tick_with_traceback
        result = await runner.control(dict(action='start', server_id=key, world_id=world_id), 'owner')
        run_id = result['run_id']
        run = runner.runs[run_id]
        granted = await runner._query(adapter, run, 'start')
        runner.tokens[run_id] = granted['authorization']
        emit(f'run_id={run_id} world={world_id} version={run["version"]}')
        progress_journal = importlib.import_module('progress_journal')
        progress_journal.record(kind='start', round=args.round, run_id=run_id, world_id=world_id,
                                runtime_hash=identity.get('runtime_sha256'), backend=backend,
                                notes=f'round {args.round} 开始')

        # ---- recording -------------------------------------------------
        initial = await runner._query(adapter, run, 'evidence')  # authoritative run, world and bot UUID
        capture_start = time.time()
        trace_offset = live_trace.stat().st_size if live_trace and live_trace.exists() else 0
        video = camera = None
        clean_stop = False
        capture_end_ms = None
        video_gamma = args.video_gamma
        if args.video:
            window = find_window(args.display)
            camera = CaptureIdentity.match(os.environ, window, args.display, game_dir(), session, run_id, initial)
            if not await wait_for_window(camera):
                capture_start = time.time()
                emit('无法核实本轮客户端进程和窗口，不录制其他窗口', 'WARN')
            else:
                # Let the just-joined bot bind before x11grab begins. Never trim off a bad frame later.
                if not await wait_for_window(camera, require_pov=True):
                    emit('已核实本轮窗口，但尚无第一人称证据，录像仅供诊断直至全段通过校验', 'WARN')
                # Unchecked/aborted captures are never under a name auto-discovered as gameplay.
                video = runtime_paths.output_dir() / 'diagnostics' / f'round-{args.round:03d}-{run_id}-window.mp4'
                video.parent.mkdir(parents=True, exist_ok=True)
                argv = ['ffmpeg', '-nostdin', '-v', 'error', '-n', '-f', 'x11grab',
                        '-draw_mouse', '0', '-framerate', str(args.fps),
                        '-window_id', str(camera.window_id), '-i', camera.display,
                        *(['-vf', f'eq=gamma={video_gamma:g}'] if video_gamma != 1.0 else []),
                        '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '20',
                        '-pix_fmt', 'yuv420p', '-movflags', '+faststart', str(video)]
                capture_start = time.time()
                try:
                    recorder = subprocess.Popen(argv, env={**os.environ, 'DISPLAY': camera.display},
                                                stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
                    emit(f'recording launch={camera.launch_id} pid={camera.client_pid} '
                         f'window={window[0]} bot={camera.bot_uuid} video_gamma={video_gamma:g} -> {video}')
                except OSError as error:
                    emit(f'无法启动窗口录像，继续服务器遥测：{error}', 'WARN')
                    video = None
        emit(f'capture_start_ms={capture_start * 1000:.3f}')
        if args.rrd:
            try:
                telemetry_pending = True
                recording = await asyncio.wait_for(runner._query(adapter, run, 'record_start'), timeout=8)
                telemetry_pending = bool(recording.get('started'))
                if telemetry_pending:
                    telemetry_path = Path(recording['dir']).resolve()
                    if not telemetry_path.is_relative_to((game_dir() / 'mineastr/recordings').resolve()):
                        telemetry_path = None
                        raise ValueError('录制目录不在本轮游戏目录内')
                    emit(f'MineAstrRecord 原始记录 -> {telemetry_path}')
                else:
                    emit(f'MineAstrRecord 未启动：{recording}', 'WARN')
            except Exception as error:
                emit(f'MineAstrRecord 启动请求失败：{error}', 'WARN')

        # ---- main loop -------------------------------------------------
        first_inventory = initial.get('inventory') or {}
        first_tick = initial.get('tick')
        time_limit = round_time_limit(initial, args.max_seconds)
        emit(f'initial tick={first_tick} deaths={initial.get("deaths")} '
             f'biome={initial.get("biome")} max_seconds={time_limit:g} '
             f'inventory={json.dumps(first_inventory, ensure_ascii=False)}')
        milestones: dict[str, int] = {}
        for item in WATCHED:
            if first_inventory.get(item):
                milestones[item] = first_tick
        goal_item = GOAL_ITEMS[args.goal]
        runner.start()
        verified = False
        goal_tick = None
        blocked_since = None
        last_graph = 0.0
        last_plan_metadata = {}
        last_emit_state = None
        states = {}
        timed_out = False
        # Stopping the plugin revokes the lease. Preserve the latest in-budget
        # server snapshot instead of querying an already unauthorised world and
        # silently replacing a real backpack with {} in the journal.
        final, final_elapsed = initial, 0.0
        while True:
            elapsed = time.time() - capture_start
            if elapsed >= time_limit:
                timed_out = True
                emit(f'达到时长上限 {time_limit:g}s，停止', 'STOP')
                break
            try:
                evidence = await runner._query(adapter, run, 'evidence')
            except Exception as error:  # a dropped bridge is retried, not fatal
                emit(f'证据查询失败：{error}', 'WARN')
                await asyncio.sleep(1)
                continue
            # A request sent before the deadline may return after it. Stamp
            # the observation at receipt, not at the start of the request.
            elapsed = time.time() - capture_start
            if elapsed > time_limit:
                timed_out = True
                emit(f'背包查询返回时已超过 {time_limit:g}s，保留截止前的样本', 'STOP')
                break
            if (evidence.get('run_id') != run_id or evidence.get('world_id') != world_id
                    or evidence.get('bot_uuid') != initial.get('bot_uuid')
                    or type(evidence.get('tick')) is not int or not isinstance(evidence.get('inventory'), dict)):
                emit('忽略无法绑定到本轮玩家的背包样本', 'WARN')
                await asyncio.sleep(args.poll)
                continue
            final, final_elapsed = evidence, elapsed
            inventory = evidence['inventory']
            tick = evidence['tick']
            goal_met = inventory_goal_met(inventory, goal_item, args.goal_count, elapsed, time_limit)
            for item in WATCHED:
                if inventory.get(item) and item not in milestones:
                    milestones[item] = tick
                    emit(f'MILESTONE {item} count={inventory[item]} tick={tick} '
                         f't={elapsed:.2f}s', 'EVIDENCE')
            public = runner._public(run)
            current = public.get('state')
            reason = public.get('reason') or ''
            changed = (current, reason) != last_emit_state
            if changed:
                emit(f'run state={current} reason={reason} nodes={len(public.get("nodes") or [])}')
                last_emit_state = (current, reason)
            if time.time() - last_graph >= args.graph_interval or goal_met:
                log.write(graph_line(elapsed, public))
                if video and args.rrd:
                    nodes = {node['id']: {'title': node.get('title') or node['id'],
                                         'depends_on': node.get('depends_on') or []}
                             for node in public.get('nodes') or [] if node.get('id')}
                    changes = {ident: fields for ident, fields in nodes.items()
                               if fields != last_plan_metadata.get(ident)}
                    if changes:
                        log.write(f'PLAN_META {elapsed:.2f} {json.dumps(changes, ensure_ascii=False)}\n')
                        last_plan_metadata.update(changes)
                log.flush()
                write_flow_state(public, args.goal_cn)
                last_graph = time.time()
            for node in public.get('nodes') or []:
                ident, state = node.get('id'), node.get('state')
                if ident and state and states.get(ident) != state:
                    states[ident] = state
                    log.write(f'STATE {elapsed:.2f} {ident} {state} {str(node.get("reason") or "")[:80]}\n')
                    log.flush()
            if goal_met:
                verified = True
                goal_tick = tick
                emit(f'GOAL {goal_item} count={inventory[goal_item]} required={args.goal_count} tick={tick} '
                     f't={elapsed:.2f}s', 'VERIFIED')
                break
            if current in ('blocked', 'stopped', 'completed'):
                if blocked_since is None:
                    blocked_since = elapsed
                if elapsed - blocked_since > args.blocked_grace:
                    emit(f'运行在 {elapsed:.2f}s 于状态 {current} 停留超过 '
                         f'{args.blocked_grace}s：{reason}', 'BLOCKED')
                    break
            else:
                blocked_since = None
            await asyncio.sleep(args.poll)

        duration = time.time() - capture_start
        # Save the gameplay outcome before cleanup replaces the run's reason.
        public = runner._public(run)
        blocked_reason = ''
        if not verified:
            blocked_reason = public.get('reason') or f'state={public.get("state")}'
            if timed_out and public.get('state') not in ('blocked', 'stopped', 'completed'):
                blocked_reason = f'达到时长上限 {time_limit:g}s；{blocked_reason}'
        # Stop the actual capture and obtain its closing witness *before* releasing the world lease.
        if recorder is not None:
            capture_end_ms, clean_stop = await stop_window_capture(recorder, camera)
            recorder = None
            emit('录像结束')
        # Flush the raw recording while the server lease still authorizes it.
        await finish_telemetry()
        # Stop the run through the plugin so the server releases the lease.
        try:
            await runner.control(dict(action='stop', run_id=run_id, version=run['version']), 'owner')
            for _ in range(20):
                if run.get('state') == 'stopped':
                    break
                await asyncio.sleep(0.5)
        except Exception as error:
            emit(f'停止运行失败：{error}', 'WARN')
        await runner.close()

        # Copy only this round's slice of the (continuously appended) trace.
        if live_trace and trace and live_trace.exists():
            with live_trace.open('rb') as source:
                source.seek(trace_offset)
                data = source.read()
            if data:
                trace.write_bytes(data)
                emit(f'trace {len(data)} bytes -> {trace}')

        probe, clip = {}, None
        if video and video.is_file():
            try:
                probe = ffprobe(video)
                clip = verify_clip(video, camera, start_ms=capture_start * 1000, end_ms=capture_end_ms,
                                   probe=probe, clean_stop=clean_stop)
                try:
                    clip = clip.publish_alias(runtime_paths.output_dir() / f'round-{args.round:03d}-original.mp4')
                except OSError as error:  # e.g. no hard links on the target filesystem; use the verified source
                    emit(f'保留已核验的原始路径：{error}', 'WARN')
                emit('已核实录制全时段均为本轮 Bot 的第一人称游戏画面')
            except (OSError, ValueError, TypeError) as error:
                clip = None
                emit(f'录像仅供诊断，不嵌入 Rerun：{error}；原始文件 {video}', 'WARN')
        progress_journal.record(
            kind='round', round=args.round, run_id=run_id, world_id=world_id,
            duration_s=round(duration, 2), verified=verified,
            milestones={key: ticks for key, ticks in milestones.items()},
            blocked_reason=blocked_reason,
            runtime_hash=identity.get('runtime_sha256'), backend=backend,
            video=str(clip.path) if clip else '',
            diagnostic_video=str(video) if video and video.is_file() and not clip else '',
            video_probe=probe, round_log=str(round_log),
            trace=str(trace) if trace.exists() else '',
            initial_inventory=first_inventory, initial_tick=first_tick,
            initial_biome=initial.get('biome'), time_limit_s=time_limit,
            final_inventory=final.get('inventory'), final_sample_s=round(final_elapsed, 3),
            final_tick=final.get('tick'),
            deaths=final.get('deaths'),
            goal=goal_item, goal_count=args.goal_count, goal_tick=goal_tick,
        )
        emit(f'SUMMARY verified={verified} duration={duration:.2f}s '
             f'blocked={blocked_reason!r} video={probe}')
        if args.rrd and (clip or telemetry_path):
            log.flush()
            output = runtime_paths.output_dir() / f'round-{args.round:03d}.rrd'
            if output.exists():
                output = output.with_name(f'{output.stem}-{run_id}.rrd')
            try:
                if output.exists():
                    raise FileExistsError(f'本轮同名回放已存在，不覆盖：{output}')
                export_round_replay(clip, round_log, output, args.goal_cn, telemetry_path,
                                    capture_start * 1000, emit)
            except Exception as error:
                emit(f'Rerun 导出失败，原始记录及日志保留：{error}', 'WARN')
        log.close()
        if verified:
            print(f'VERIFIED round={args.round} run={run_id} duration={duration:.2f}s '
                  f'tick={goal_tick}', flush=True)
            return 0
        print(f'BLOCKED round={args.round} run={run_id} duration={duration:.2f}s '
              f'reason={blocked_reason}', flush=True)
        return 2
    finally:
        await finish_telemetry()
        if recorder is not None:
            recorder.kill()
        for ws in list(connections.values()):
            await ws.close()
        connections.clear()
        connection_meta.clear()
        await host.cleanup()
        if not log.closed:
            log.close()


def main():
    cli = argparse.ArgumentParser(description=__doc__,
                                  formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.add_argument('--round', type=int, required=True, help='round number (names the log/trace)')
    cli.add_argument('--goal', default='iron_pickaxe', choices=sorted(GOAL_ITEMS))
    cli.add_argument('--goal-cn', default='获得铁镐')
    cli.add_argument('--goal-count', type=int, default=1, help='minimum server inventory count for the selected goal')
    cli.add_argument('--display', default=os.environ.get('DISPLAY', ':99'))
    cli.add_argument('--port', type=int, default=8765)
    cli.add_argument('--world', default=None,
                     help='this round\'s save name; refuses a port answered by another world')
    cli.add_argument('--require-backend', choices=('mineflayer', 'baritone'),
                     help='stop before authorization if the connected backend does not match')
    cli.add_argument('--max-seconds', type=float,
                     help='override the round cap (any value, e.g. 1000; default: 420 s, '
                          '600 s for a desert start)')
    cli.add_argument('--blocked-grace', type=float, default=25)
    cli.add_argument('--poll', type=float, default=0.5)
    cli.add_argument('--graph-interval', type=float, default=0.5)
    cli.add_argument('--fps', type=int, default=30)
    cli.add_argument('--video-gamma', type=float, default=1.5,
                     help='gamma on real video pixels only (1.0 disables, default 1.5 brightens shadows)')
    cli.add_argument('--ready-seconds', type=int, default=180)
    cli.add_argument('--video', dest='video', action='store_true', default=True)
    cli.add_argument('--no-video', dest='video', action='store_false')
    cli.add_argument('--no-rrd', dest='rrd', action='store_false',
                     help='skip Rerun export, including the telemetry-only fallback')
    cli.add_argument('--dry-run', action='store_true')
    args = cli.parse_args()
    if not 1.0 <= args.video_gamma <= 2.0:
        cli.error('--video-gamma must be between 1.0 and 2.0')
    if args.goal_count < 1:
        cli.error('--goal-count must be positive')
    if args.max_seconds is not None and args.max_seconds <= 0:
        cli.error('--max-seconds must be positive')
    raise SystemExit(asyncio.run(round_main(args)))


if __name__ == '__main__':
    main()
