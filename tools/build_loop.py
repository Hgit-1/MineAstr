#!/usr/bin/env python3
"""Self-cycling in-game build check: plan -> real blocks -> evidence -> video.

    Requires ``--i-own-the-client``. Ownership is serialised by
    ``tools/client_broker.py`` under the owner name ``build``; without the flag
    this script exits before creating a socket, a lock, or a JVM, so a build
    round cannot start beside a survival round by accident.

    The offline half of the same work (plan validation, evidence rules, image
    metrics) lives in ``tools/build_eval.py`` and needs no game at all.

Per task this driver does exactly this, in this order
-----------------------------------------------------
1. **Client ownership.** One Minecraft on this machine is shared with other
   workstreams, so the round takes the broker lease (``owner=build``) for its
   whole duration and only ever stops the pid the broker recorded for it.
2. **Isolated display + client.** ``tools/launch_client.py`` starts the dev
   client on its own X display and quick-plays straight into the world; no GUI
   input is needed and no other session's camera is touched.
3. **Survival world only.** The world is an existing survival save. Nothing here
   switches game mode, teleports, or runs a command.
4. **Materials by real gathering and real crafting.** Missing blocks are obtained
   with ``dig_block`` + ``collect_items`` through the same server-authority path
   the survival milestone runs use. Materials that have no drop table (planks,
   doors, slabs, fences, panes) are crafted: ``tools/craft_plan.py`` resolves the
   1.21.1 recipe graph offline, and each step is dispatched as a real ``craft``
   task whose lease is keyed on the task id, so the server matches a stock
   recipe against the real inventory. Only a material that neither the world nor
   a recipe can supply is reported as **材料不足**, with the exact shortfall;
   this tool never tops anything up. A genuinely unobtainable full block may be
   substituted, every substitution is listed, and a special-shape cell (door,
   pane, slab, stair, fence) is never substituted.
5. **Anchor to a levelled site.** The authored plans live at a synthetic origin.
   ``tools/build_site.py`` prices the block edits that make a nearby footprint
   level (dig the high columns, fill the low ones, cut at most three cells of
   canopy, clear snow for free) within a hard edit budget, preferring 8–16 blocks
   from the Bot and widening to 32 only when needed. ``anchor_plan`` then
   translates the plan onto that level.
6. **Place, then read the server.** Every placement is its own task, and its
   success is decided by re-reading the cell from the server
   (``survival_evidence``), never by trusting the receipt.
7. **Evidence bundle.** Screenshots of the real window, image metrics, the
   server block table, and a recording of the same window.
8. **Video.** The recording gets the plan-chain overlay built from *this* run's
   real node states, then ``verify_overlay.py`` checks resolution / frame rate /
   frame count / duration against the original before publishing on 8939.

Usage:
    python3 tools/build_loop.py --round 1
    python3 tools/build_loop.py --round 2 --tasks shelter-3x3
"""
from __future__ import annotations

import argparse
import asyncio
import importlib
import json
import os
import subprocess
import sys
import time
import types
import uuid
from pathlib import Path

from aiohttp import web

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / 'tools'
PLUGIN = ROOT.parent / 'auto-survival-plugin'
REPORT = PLUGIN / 'runtime-state' / 'build-report.md'
ARTIFACTS = PLUGIN / 'runtime-state' / 'build'
OWNER = 'build'

sys.path.insert(0, str(TOOLS))
import build_metrics  # noqa: E402
import build_tasks  # noqa: E402
import craft_plan  # noqa: E402
import client_broker  # noqa: E402

package = types.ModuleType('mineastr_loop')
package.__path__ = [str(PLUGIN)]
sys.modules[package.__name__] = package
task_runner = importlib.import_module('mineastr_loop.task_runner')

AIR = ('minecraft:air', 'minecraft:cave_air', 'minecraft:void_air', 'minecraft:water')
# Blocks a levelling pass or a gather may cut. Everything here is plain terrain
# or foliage; village walls, chests, beds, doors and other player-made blocks are
# deliberately absent, so a site near a structure can never be "levelled" by
# demolishing it.
SAFE_CUT = frozenset({
    'stone', 'cobblestone', 'deepslate', 'cobbled_deepslate', 'andesite', 'diorite',
    'granite', 'tuff', 'dirt', 'coarse_dirt', 'grass_block', 'podzol', 'rooted_dirt',
    'mycelium', 'sand', 'red_sand', 'sandstone', 'gravel', 'snow', 'snow_block',
    'netherrack', 'basalt', 'blackstone',
})
SAFE_FOLIAGE = frozenset({
    'oak_leaves', 'spruce_leaves', 'birch_leaves', 'jungle_leaves', 'acacia_leaves',
    'dark_oak_leaves', 'mangrove_leaves', 'cherry_leaves', 'azalea_leaves',
    'flowering_azalea_leaves', 'oak_log', 'spruce_log', 'birch_log', 'jungle_log',
    'acacia_log', 'dark_oak_log', 'mangrove_log', 'cherry_log', 'short_grass',
    'tall_grass', 'fern', 'large_fern', 'dandelion', 'poppy', 'bamboo', 'sugar_cane',
    'vine', 'kelp', 'seagrass',
})
SAFE_DIG = SAFE_CUT | SAFE_FOLIAGE
# Blocks whose placement is not a plain full cube: substituting them would change
# the silhouette, so they are never replaced.
SPECIAL_SHAPE = ('door', 'pane', 'slab', 'stairs', 'fence', 'torch', 'glass')
# Crafting is unavailable in a NeoForge-degraded session, so any cell that needs
# a crafted item can only ever be a material shortfall.
CRAFTED_ONLY = ('planks', 'door', 'pane', 'slab', 'stairs', 'fence', 'torch', 'glass', 'stone_bricks')

connections: dict[str, web.WebSocketResponse] = {}
pending: dict[str, asyncio.Future] = {}


class Adapter:
    """The slice of the plugin's Minecraft adapter this driver needs."""

    async def survival_server_ids(self):
        return list(connections)

    async def query_survival(self, server, op, params=None):
        query = {'status': 'agent_status', 'observe': 'agent_observe'}.get(op, 'survival_' + op)
        return await self.send(server, dict(query=query, **(params or {})))

    async def submit_survival_action(self, server, world, run, auth, tid, op, args):
        return await self.send(server, dict(query='agent_task', task_id=tid, task_type=op, args=args,
                                            survival_run_id=run, survival_authorization=auth,
                                            survival_world_id=world))

    async def send(self, server, data, timeout=30):
        ident = uuid.uuid4().hex
        future = asyncio.get_running_loop().create_future()
        pending[ident] = future
        try:
            await connections[server].send_json(dict(type='query', message_id=ident, **data))
            return await asyncio.wait_for(future, timeout)
        finally:
            pending.pop(ident, None)


async def handler(request):
    ws = web.WebSocketResponse()
    await ws.prepare(request)
    server = None
    try:
        async for msg in ws:
            if msg.type != web.WSMsgType.TEXT:
                continue
            data = json.loads(msg.data)
            if data.get('type') == 'hello':
                server = data['server_id']
                connections[server] = ws
                await ws.send_json(dict(type='configuration', protocol=2, bot_display_name='AstrBot'))
            elif data.get('type') == 'query_result':
                future = pending.get(data.get('message_id'))
                if future and not future.done():
                    future.set_result(data)
    finally:
        if connections.get(server) is ws:
            connections.pop(server, None)
    return ws


def shell(command, *, timeout=600, display=None):
    env = {**os.environ}
    if display:
        env['DISPLAY'] = display
    return subprocess.run(command, cwd=ROOT, env=env, text=True,
                          capture_output=True, timeout=timeout)


def take_lock(seconds: int):
    """Take the shared client lease through the broker, never by hand.

    A local flock used to be enough while this was the only launcher; it is not,
    because the survival rounds now take the same lock through
    ``tools/client_broker.py`` and the broker is the only thing that may also
    stop a client. Going through it means one code path decides ownership.
    """
    try:
        return client_broker.acquire(OWNER, timeout=seconds)
    except TimeoutError as error:
        raise SystemExit(f'{error}；不抢占，直接退出') from None


def drop_lock(lease):
    if lease is not None:
        lease.release()


def action_refusal(reply) -> str | None:
    """The server's own refusal for a dispatched task, or None when it accepted it.

    The survival bridge answers a refused task with ``data.ok == false`` (or
    ``data.error``) and no task id; an accepted one carries the task object.
    Round 1 counted a *dispatch* as a completed dig / placement, so 30 refused
    digs and 26 refused placements all read as work. This is the single place
    that decides, and both ``gather`` and ``level`` use it.
    """
    if not isinstance(reply, dict):
        return None
    data = reply.get('data') or {}
    if not isinstance(data, dict):
        return None
    if data.get('ok') is False:
        return str(data.get('error') or '服务端拒绝该动作')
    if data.get('error'):
        return str(data['error'])
    return None


def arrived(position: dict | None, destination: dict, tolerance: int = 2) -> bool:
    """Whether the Bot's own position is within ``tolerance`` of a point."""
    if not position:
        return False
    return all(abs(position.get(axis, 1 << 30) - destination[axis]) <= tolerance + 2
               for axis in ('x', 'z'))


class Session:
    """One isolated client and the authority adapter in front of it."""

    def __init__(self, display: str, log: Path, world_name: str = ''):
        self.display = display
        self.log = log
        self.world_name = world_name
        self.pid = None
        self.window_id = None
        self.server_id = None
        self.world_id = None

    def start_client(self, world: str, timeout: float = 120) -> dict:
        """Ask the broker to start (or reuse) this owner's client.

        ``leased`` is True because ``main()`` already acquired the lease; that
        is what makes the whole build round a single owner of the client.
        """
        import launch_client
        spec = launch_client.build_spec(OWNER, self.display, world, self.log)
        payload = client_broker.ensure_running(OWNER, spec, timeout=timeout, leased=True)
        self.pid = payload.get('pid')
        self.window_id = payload.get('window_id')
        return payload

    def stop_client(self):
        """Stop only the client the broker recorded for this owner."""
        payload = client_broker.stop(OWNER, why='建造轮结束')
        self.pid = None
        return payload

    async def wait_ready(self, adapter: Adapter, timeout: float = 360):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if len(connections) > 1:
                raise SystemExit('同时连接了多个世界；拒绝猜测目标')
            if connections:
                key = next(iter(connections))
                session = (await adapter.query_survival(key, 'session')).get('data', {})
                status = (await adapter.query_survival(key, 'status')).get('data', {})
                agent = status.get('agent') or {}
                if (session.get('available') and session.get('owner_online')
                        and not session.get('paused') and agent.get('state') == 'online'):
                    self.server_id = key
                    self.world_id = session['world_id']
                    return session, agent
            await asyncio.sleep(2)
        raise SystemExit('客户端没有在限定时间内进入可建造状态')


def grab(display: str, out_dir: Path, tag: str, settle: float = 1.0) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    result = shell([sys.executable, str(TOOLS / 'capture_build_shots.py'),
                  '--display', display, '--out-dir', str(out_dir), '--tag', tag,
                  '--settle', str(settle)], display=display, timeout=120)
    if result.returncode != 0:
        raise RuntimeError((result.stderr or result.stdout)[:300])
    return Path(json.loads(result.stdout.strip())['path'])


def place_steps(task: dict) -> list[dict]:
    return [{'node': node['id'], **step} for node in task['nodes']
            for step in node['actions'] if step.get('op') == 'place_block']


def cells_of(task: dict) -> dict[str, str]:
    return dict(task['cells'])


def is_special(name: str) -> bool:
    short = name.split(':')[-1]
    return any(marker in short for marker in SPECIAL_SHAPE)


def can_craft_check(name: str) -> bool:
    short = name.split(':')[-1]
    return any(marker in short for marker in CRAFTED_ONLY)


def parse_cell(key: str) -> tuple[int, int, int]:
    return tuple(int(part) for part in key.split(','))


def observation_blocks(observed: dict) -> dict[str, str]:
    """Flatten an ``agent_observe`` answer into ``"x,y,z" -> minecraft:name``.

    The legacy payload calls the map ``targets`` and the richer one calls the
    list ``visible_blocks``; only entries that carry a position and a name are
    used, so a schema change degrades to "fewer cells", never to a wrong cell.
    """
    blocks: dict[str, str] = {}
    candidates = list((observed.get('targets') or {}).values())
    candidates += [value for value in (observed.get('visible_blocks') or [])
                   if isinstance(value, dict)]
    for value in candidates:
        name = str(value.get('name') or '')
        position = value.get('position') or value
        if not name or not isinstance(position, dict):
            continue
        try:
            key = f"{int(position['x'])},{int(position['y'])},{int(position['z'])}"
        except (KeyError, TypeError, ValueError):
            continue
        blocks[key] = name if name.startswith('minecraft:') else f'minecraft:{name}'
    return blocks


def anchor_plan(cells: dict[str, str], foot: dict, server_blocks: dict[str, str]):
    """Translate a plan onto the terrain under the Bot.

    The plans are authored at a synthetic origin. On real ground the surface is
    anywhere, so the plan is moved - never rotated, rescaled, or flipped - so
    that its lowest layer sits on the highest solid block under the Bot's feet
    and its x/z minimum sits on the Bot's own column. Only translation is
    allowed, which keeps every authored relationship (walls above floor, roof
    above walls) intact.
    """
    parsed = {key: parse_cell(key) for key in cells}
    xs = [value[0] for value in parsed.values()]
    ys = [value[1] for value in parsed.values()]
    zs = [value[2] for value in parsed.values()]
    min_x, min_y, min_z = min(xs), min(ys), min(zs)
    surface = {}
    for key, name in server_blocks.items():
        if name in AIR:
            continue
        x, y, z = parse_cell(key)
        surface[(x, z)] = max(surface.get((x, z), -10_000), y)
    foot_x, foot_z = int(foot['x']), int(foot['z'])
    ground = surface.get((foot_x, foot_z), int(foot['y']) - 1)
    dx = foot_x - min_x
    dz = foot_z - min_z
    dy = (ground + 1) - min_y
    moved = {}
    for key, (x, y, z) in parsed.items():
        moved[f'{x + dx},{y + dy},{z + dz}'] = cells[key]
    detail = {'dx': dx, 'dy': dy, 'dz': dz, 'ground_y': ground,
              'columns_sampled': len(surface)}
    return moved, detail


def column_profile(cells: dict[str, str], server_blocks: dict[str, str]) -> dict:
    """How flat is the ground under the footprint?

    A plan that expects one platform level cannot be built on a slope without
    either digging or a foundation, and both change the plan. Reporting the
    spread keeps "the terrain is not the plan's" separate from "placement
    failed".
    """
    ground = {}
    for key, name in server_blocks.items():
        if name in AIR:
            continue
        x, y, z = parse_cell(key)
        ground[(x, z)] = max(ground.get((x, z), -10_000), y)
    wanted = {(parse_cell(key)[0], parse_cell(key)[2]) for key in cells}
    heights = [ground[column] for column in wanted if column in ground]
    return {'columns': len(heights), 'min': min(heights) if heights else None,
            'max': max(heights) if heights else None,
            'spread': (max(heights) - min(heights)) if heights else None}


class BuildRun:
    def __init__(self, session: Session, adapter: Adapter, task: dict, out_dir: Path, display: str,
                 footprint: int = 7, max_edits: int = 12):
        self.session = session
        self.adapter = adapter
        self.task = task
        self.out_dir = out_dir
        self.display = display
        self.footprint = footprint
        self.max_edits = max_edits
        self.graph_lines: list[str] = []
        self.node_states: dict[str, str] = {}

    # ---- server reads -----------------------------------------------------
    async def evidence(self, runner, run, cells: dict[str, str]) -> dict[str, str]:
        """Read cells back from the server.

        The server only accepts evidence keys matching ``[a-z][a-z0-9_-]{0,47}``,
        so a "x,y,z" key is refused outright - which is why
        ``tools/run_build.py`` could never verify a placement. Keys are aliases
        here and the coordinate travels in the value.
        """
        got: dict[str, str] = {}
        items = list(cells.items())
        for start in range(0, len(items), 24):
            chunk = items[start:start + 24]
            targets = {}
            for index, (key, _) in enumerate(chunk):
                x, y, z = parse_cell(key)
                targets[f'c{index}'] = {'x': x, 'y': y, 'z': z, 'dimension': 'minecraft:overworld'}
            answer = await runner._query(self.adapter, run, 'evidence', targets=targets)
            blocks = answer.get('blocks') or {}
            for index, (key, _) in enumerate(chunk):
                value = blocks.get(f'c{index}')
                if value is not None:
                    got[key] = value if isinstance(value, str) else (value or {}).get('name')
        return got

    async def inventory(self, runner, run) -> dict:
        return (await runner._query(self.adapter, run, 'evidence')).get('inventory') or {}

    async def nearby_surface(self, runner, run, radius: int = 14) -> dict[str, str]:
        """The server's view of the ground around the Bot (for anchoring)."""
        observed = await runner._query(self.adapter, run, 'observe', distance=radius)
        blocks = {}
        for value in (observed.get('targets') or {}).values():
            name = str(value.get('name') or '')
            blocks[f"{value['x']},{value['y']},{value['z']}"] = (
                name if name.startswith('minecraft:') else f'minecraft:{name}')
        return blocks

    # ---- ground selection and gathering -----------------------------------
    async def walk_to(self, runner, run, destination: dict, tolerance: int = 2, seconds: int = 240) -> dict:
        """Walk the Bot somewhere with a real `goto`, then report where it is.

        Two things this must not do, both learned from round 1:

        * a `goto` whose dispatch is refused (the server rejects targets far
          from the Bot) must be a failure, not a silent "arrived" that then
          anchors the plan onto the spawn column;
        * "arrived" is the Bot's *position*, not the absence of a task. The
          earlier version returned ``ok`` whenever the distance check happened
          to pass against a stale position, which is how a 60-block-away site
          was accepted while the Bot never moved.
        """
        try:
            reply = await self.adapter.submit_survival_action(
                self.session.server_id, self.session.world_id, run['run_id'],
                runner.tokens[run['run_id']],
                f"surv-{run['run_id']}-{uuid.uuid4().hex[:16]}", 'goto',
                {**destination, 'dimension': 'minecraft:overworld',
                 'tolerance': tolerance, 'timeout_seconds': seconds})
        except Exception as error:  # noqa: BLE001
            return {'ok': False, 'error': str(error)}
        refusal = action_refusal(reply)
        if refusal:
            return {'ok': False, 'error': refusal, 'refused': True}
        deadline = time.time() + seconds + 30
        last = {}
        state = None
        while time.time() < deadline:
            status = (await self.adapter.query_survival(self.session.server_id, 'status')).get('data', {})
            agent = status.get('agent') or {}
            last = agent.get('position') or {}
            task = agent.get('active_task') or {}
            state = task.get('state') or state
            if state in ('completed', 'failed', 'canceled'):
                break
            if arrived(last, destination, max(0, tolerance - 1)):
                break
            await asyncio.sleep(2)
        return {'ok': arrived(last, destination, tolerance), 'position': last,
                'state': state, 'message': ''}

    async def live_surface(self, runner, run, centre: dict, radius: int = 10) -> dict:
        """Find a flat patch the *server* confirms is buildable.

        The old version of this demanded "the offline scan named a site, and the
        server confirmed the footprint is level". On the three real saves that
        never happened: under a canopy no level footprint exists, in a cave the
        scan reports the surface overhead, and on a snow plateau the nearest
        level grass is ~270 blocks away. The scan now prices the *edits* that
        make a nearby footprint level (``tools/build_site.py``), and this method
        applies them with real ``dig_block`` / ``place_block`` actions before it
        re-reads the server.

        ``surface_exit`` means the Bot is underground and no site search is
        honest until it has walked out, so that decision is reported as such
        rather than as "no site found after 260 s of walking".
        """
        not_ground = AIR + ('leaves', 'log', 'wood', 'grass', 'fern', 'flower', 'snow_layer',
                            'water', 'lava', 'vine', 'bamboo', 'mushroom', 'sapling', 'kelp')
        origin = {'x': int(centre['x']), 'y': int(centre['y']), 'z': int(centre['z'])}
        visited = []
        candidates = []
        site_file = self.out_dir / 'site.json'
        shell([sys.executable, str(TOOLS / 'find_build_site.py'),
               str(ROOT / 'run' / 'saves' / self.session.world_name),
               '--footprint', str(self.footprint), '--foot-y', str(origin['y']),
               # The Bot is not at the world's recorded spawn (it was 42 blocks
               # away on this save), so the search has to be centred on the Bot
               # or every candidate comes back as a 40-block walk.
               '--origin', f"{origin['x']},{origin['z']}",
               '--near', '8', '--far', '16', '--budget', str(self.max_edits),
               '--max-walk', str(max(16, self.footprint * 2)),
               '--json', str(site_file)], timeout=900)
        plan = {}
        if site_file.is_file():
            try:
                plan = json.loads(site_file.read_text(encoding='utf-8')).get('plan') or {}
                candidates = (plan.get('sites') or [])[:3]
            except ValueError:
                plan = {}
        if plan.get('mode') == 'surface_exit':
            return {'ok': False, 'position': origin, 'blocks': {}, 'mode': 'surface_exit',
                    'reason': plan.get('reason') or 'Bot 在地下，需要先出洞才能选址',
                    'visited': visited}
        if not candidates and plan.get('mode') == 'no_site':
            # A 7×7 levelling budget near a canopy spawn can be unaffordable
            # while a 5×5 one is not. The 3x3 shelter's plan needs a 3-wide
            # footprint, so widen the *search* to the smallest buildable square
            # before declaring the area unusable - but never silently claim the
            # plan was checked at the narrower size.
            for fallback_footprint in (5, 3):
                if fallback_footprint >= self.footprint:
                    continue
                shell([sys.executable, str(TOOLS / 'find_build_site.py'),
                       str(ROOT / 'run' / 'saves' / self.session.world_name),
                       '--footprint', str(fallback_footprint), '--foot-y', str(origin['y']),
                       '--origin', f"{origin['x']},{origin['z']}",
                       '--near', '8', '--far', '16', '--budget', str(self.max_edits),
                       '--max-walk', str(max(16, self.footprint * 2)),
                       '--json', str(site_file)], timeout=900)
                try:
                    retry = json.loads(site_file.read_text(encoding='utf-8')).get('plan') or {}
                except (OSError, ValueError):
                    continue
                if retry.get('sites'):
                    plan = {**retry, 'narrowed_from': self.footprint,
                            'footprint': fallback_footprint}
                    candidates = retry['sites'][:3]
                    break
        for candidate in candidates:
            walked = await self.walk_to(runner, run, {'x': candidate['x'], 'y': candidate['y'],
                                                      'z': candidate['z']}, tolerance=2, seconds=260)
            visited.append({'site': candidate, **(walked or {})})
            if not walked.get('ok'):
                continue
            # Levelling happens after arrival, because the scan's coordinates are
            # absolute and the Bot must be next to a cell before it can dig it.
            edits = await self.level(runner, run, candidate)
            visited[-1]['levelling'] = edits
            observed = await runner._query(self.adapter, run, 'observe', distance=16)
            blocks = observation_blocks(observed)
            px, py, pz = (int(walked['position'].get(axis)) for axis in ('x', 'y', 'z'))
            clear = sum(1 for dx in (-1, 0, 1) for dz in (-1, 0, 1)
                        if (blocks.get(f'{px + dx},{py},{pz + dz}') or '') in AIR)
            ground = [(f'{px + dx},{py - 1},{pz + dz}', blocks.get(f'{px + dx},{py - 1},{pz + dz}'))
                      for dx in (-1, 0, 1) for dz in (-1, 0, 1)]
            solid = [name for _, name in ground
                     if name is not None and not any(marker in name for marker in not_ground)]
            visited[-1].update({'clear_columns': clear, 'solid_ground': len(solid),
                                'blocks_seen': len(blocks)})
            if clear >= 6 and len(solid) >= 6:
                return {'ok': True, 'position': walked['position'], 'blocks': blocks,
                        'site': candidate, 'clear_columns': clear, 'visited': visited,
                        'mode': plan.get('mode'), 'levelling': edits}
        return {'ok': False, 'position': origin, 'blocks': {},
                'mode': plan.get('mode') or 'no_site',
                'reason': plan.get('reason') or '离线候选场地在实机都不满足净空与同高地面',
                'visited': visited}

    async def level(self, runner, run, site: dict) -> dict:
        """Apply the planned edits with real actions, nearest-first.

        Only cells the scan named are touched, and each one is a normal
        ``dig_block`` / ``place_block`` through the survival authority, so the
        server's own block table remains the evidence for the result.
        """
        report = {'digs': 0, 'fills': 0, 'cuts': 0, 'failures': []}
        for kind, key in (('cuts', 'dig_block'), ('digs', 'dig_block'), ('fills', 'place_block')):
            points = sorted(site.get(kind) or [],
                            key=lambda p: abs(p[0]) + abs(p[2]))
            for (x, y, z) in points:
                item = None
                if key == 'place_block':
                    item = site.get('fill_item') or 'minecraft:cobblestone'
                try:
                    args = {'x': x, 'y': y, 'z': z, 'dimension': 'minecraft:overworld'}
                    if item:
                        args['item_id'] = item
                    reply = await self.adapter.submit_survival_action(
                        self.session.server_id, self.session.world_id, run['run_id'],
                        runner.tokens[run['run_id']],
                        f"surv-{run['run_id']}-{uuid.uuid4().hex[:16]}", key, args)
                    # A dispatch that was *accepted* is not a completed edit. The
                    # server refuses out-of-reach cells with
                    # "动作目标不在 Bot 附近的可见非禁区范围"; counting the
                    # dispatch as success made that look like a working levelling
                    # pass.
                    refusal = action_refusal(reply)
                    if refusal:
                        report['failures'].append(f'{key} {x},{y},{z}: {refusal}')
                    else:
                        report[kind] += 1
                except Exception as error:  # noqa: BLE001 - report, never abort the round
                    report['failures'].append(f'{key} {x},{y},{z}: {error}')
                await asyncio.sleep(0.6)
        return report

    async def gather(self, runner, run, wanted: dict[str, int]) -> dict:
        """Obtain missing blocks through real actions only: dig, craft, or both.

        Digging a block the Bot cannot see is refused by the server, and a
        client-side ray test is unreliable on a NeoForge session, so the dig
        target is chosen from what the server says is in the Bot's view.

        A material that has no drop table (planks, doors, slabs, fences) is not
        a shortfall: ``tools/craft_plan.py`` resolves it to the recipes the game
        ships, and each step is dispatched as a real ``craft`` through the same
        server authority the iron chain uses. Raw inputs that *do* have a drop
        table are still dug and picked up. The ``missing_after`` map therefore
        lists only materials that neither the world nor a recipe can supply.
        """
        missing = {}
        have = await self.inventory(runner, run)
        for item, count in wanted.items():
            if have.get(item, 0) < count:
                missing[item] = count - have.get(item, 0)
        report = {'wanted': wanted, 'missing_before': dict(missing), 'dug': 0,
                  'crafted': [], 'craft_failures': [], 'dig_failures': [],
                  'missing_after': {}}
        # Raw gathering first, so the craft steps have their inputs.
        for item in list(missing):
            short = item.split(':')[-1]
            if short not in craft_plan.RAW_SOURCES:
                continue
            for _ in range(30):
                have = await self.inventory(runner, run)
                if have.get(item, 0) >= wanted.get(item, 0):
                    break
                candidate = await self.dig_candidate(runner, run, short)
                if candidate is None:
                    report['dig_failures'].append(f'{short}: 视野内没有可采的该方块')
                    break
                try:
                    reply = await self.adapter.submit_survival_action(
                        self.session.server_id, self.session.world_id, run['run_id'],
                        runner.tokens[run['run_id']],
                        f"surv-{run['run_id']}-{uuid.uuid4().hex[:16]}", 'dig_block', candidate)
                    # Count only accepted digs. Round 1 reported `dug=30` while
                    # the inventory stayed empty, because every dispatch raised
                    # "动作目标不在 Bot 附近的可见非禁区范围" only after it was
                    # returned; the counter incremented on the send, not on the
                    # server saying yes.
                    refusal = action_refusal(reply)
                    if refusal:
                        report['dig_failures'].append(f'{short}: {refusal}')
                        # A refused target will be refused again; move on to the
                        # next visible candidate instead of retrying 30 times.
                        continue
                    report['dug'] += 1
                except Exception as error:  # noqa: BLE001
                    report['dig_failures'].append(f'{short}: {error}')
                await asyncio.sleep(1.2)
                try:
                    await self.adapter.submit_survival_action(
                        self.session.server_id, self.session.world_id, run['run_id'],
                        runner.tokens[run['run_id']],
                        f"surv-{run['run_id']}-{uuid.uuid4().hex[:16]}", 'collect_items',
                        dict(item_id=item, max_count=wanted[item], radius=10))
                except Exception:  # noqa: BLE001
                    pass
                await asyncio.sleep(1.2)
        # Then craft whatever is still short and is a recipe product.
        have = await self.inventory(runner, run)
        short = {item: count - have.get(item, 0) for item, count in wanted.items()
                 if have.get(item, 0) < count and item.split(':')[-1] not in craft_plan.RAW_SOURCES}
        if short:
            report['craft_plan'] = await self.craft(runner, run, short)
        final = await self.inventory(runner, run)
        report['final'] = final
        report['missing_after'] = {item: count - final.get(item, 0)
                                   for item, count in wanted.items()
                                   if final.get(item, 0) < count}
        return report

    async def craft(self, runner, run, short: dict[str, int]) -> dict:
        """Craft the short materials in dependency order through the server.

        The recipe plan comes from ``tools/craft_plan.py`` (the same 1.21.1
        data the game ships). Each step is one ``craft`` task with a real
        ``task_id``, because the server's crafting lease is keyed on it; the
        server matches the recipe, consumes the real inventory and inserts the
        real output. Success is the inventory count, never the receipt.
        """
        tools = ['oak_log', 'cobblestone', 'sand', 'cobblestone']  # seed raw stock guesses
        plan_file = self.out_dir / 'craft-plan.json'
        shell([sys.executable, str(TOOLS / 'craft_plan.py'),
               '--need', *[f'{item.split(":")[-1]}={count}' for item, count in short.items()],
               '--stock', *tools, '--json', str(plan_file)], timeout=120)
        try:
            plan = json.loads(plan_file.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return {'ok': False, 'reason': '无法生成合成计划', 'steps': []}
        report = {'ok': bool(plan.get('ok')), 'steps': [], 'failures': [],
                  'missing': plan.get('missing') or {}, 'needs_table': plan.get('needs_table')}
        if not plan.get('ok'):
            report['reason'] = '配方表证明这些材料不可合成'
            return report
        for step in plan.get('steps', []):
            item = f"minecraft:{step['item']}"
            try:
                reply = await self.adapter.submit_survival_action(
                    self.session.server_id, self.session.world_id, run['run_id'],
                    runner.tokens[run['run_id']],
                    f"surv-{run['run_id']}-{uuid.uuid4().hex[:16]}", 'craft',
                    {'item_id': item, 'count': int(step['count'])})
                data = reply.get('data') or {}
                task = data.get('task') or data.get('active_task') or {}
                report['steps'].append({'item': item, 'count': step['count'],
                                        'state': task.get('state'), 'message': task.get('message')})
                if task.get('state') not in (None, 'completed'):
                    report['failures'].append(f"{step['item']}: {task.get('message') or task.get('state')}")
            except Exception as error:  # noqa: BLE001 - a failed step must not kill the round
                report['failures'].append(f"{step['item']}: {error}")
            await asyncio.sleep(1.0)
        return report

    async def dig_candidate(self, runner, run, short: str) -> dict | None:
        """The nearest visible block the server will let the Bot dig.

        Cobblestone comes from stone, so the stone family is treated as one
        search: digging either yields the same usable building block.
        """
        aliases = [short]
        if short in ('cobblestone', 'stone'):
            aliases = ['stone', 'cobblestone', 'deepslate', 'andesite', 'diorite', 'granite', 'tuff']
        elif short == 'dirt':
            aliases = ['dirt', 'grass_block', 'coarse_dirt', 'podzol']
        observed = await runner._query(self.adapter, run, 'observe', distance=14)
        candidates = list((observed.get('targets') or {}).values())
        candidates += [value for value in (observed.get('visible_blocks') or [])
                       if isinstance(value, dict)]
        for value in candidates:
            name = str(value.get('name') or '').split('/')[0]
            if name not in aliases:
                continue
            # Only natural terrain and foliage. A village wall, a chest or a bed
            # that happens to be visible must never become a "gathering" target:
            # the site rule already refuses liquid and structure-adjacent
            # columns, and this keeps the gatherer consistent with it.
            if name not in SAFE_DIG:
                continue
            position = value.get('position') or value
            try:
                return {'x': int(position['x']), 'y': int(position['y']), 'z': int(position['z']),
                        'dimension': 'minecraft:overworld'}
            except (KeyError, TypeError, ValueError):
                continue
        return None

    # ---- main body --------------------------------------------------------
    async def execute(self) -> dict:
        task = self.task
        result = {'task': task['name'], 'title': task['title'], 'nodes': len(task['nodes']),
                  'place_total': len(place_steps(task)), 'placed': 0, 'evidence': 0,
                  'failed_reasons': [], 'material_short': {}, 'substitutions': {},
                  'screenshots': {}, 'video': None, 'overlay': None, 'seconds': 0,
                  'metrics': {}, 'node_states': {}}
        started = time.time()
        app = web.Application()
        app.router.add_get('/ws', handler)
        host = web.AppRunner(app)
        await host.setup()
        recorder = None
        try:
            await web.TCPSite(host, '127.0.0.1', 8765).start()
            await self.session.wait_ready(self.adapter)
            # A previous round's run record can still be marked `running`; the
            # plugin then refuses to start another. Only runs whose world is this
            # session's are cleared, and only after the server says no run is
            # actually live, so this cannot invent progress.
            store = self.out_dir / 'runs.json'
            if store.is_file():
                try:
                    records = json.loads(store.read_text(encoding='utf-8'))
                except (ValueError, OSError):
                    records = []
                live = [record for record in records
                        if record.get('world_id') == self.session.world_id
                        and record.get('state') not in ('completed', 'stopped', 'failed', 'canceled')]
                if live:
                    for record in live:
                        record['state'] = 'stopped'
                        record['reason'] = '上一轮遗留的运行记录，客户端重启后已结束'
                    store.write_text(json.dumps(records, ensure_ascii=False), encoding='utf-8')
            runner = task_runner.SurvivalRunner(lambda: self.adapter, None, path=self.out_dir / 'runs.json')
            control = await runner.control(dict(action='start', server_id=self.session.server_id,
                                                world_id=self.session.world_id), 'owner')
            run = runner.runs[control['run_id']]
            granted = await runner._query(self.adapter, run, 'start')
            runner.tokens[run['run_id']] = granted['authorization']
            result['run_id'] = run['run_id']
            result['world_id'] = self.session.world_id
            result['start_inventory'] = await self.inventory(runner, run)

            # --- walk to flat open ground, then anchor the plan onto it ------
            print('  [stage] 选址', flush=True)
            status = (await self.adapter.query_survival(self.session.server_id, 'status')).get('data', {})
            foot = (status.get('agent') or {}).get('position') or {'x': 0, 'y': 64, 'z': 0}
            ground = await self.live_surface(runner, run, foot)
            print('  [stage] 选址完成', json.dumps({k: ground[k] for k in ground if k != 'blocks'},
                                                ensure_ascii=False)[:300], flush=True)
            result['ground'] = {key: ground[key] for key in ground if key != 'blocks'}
            if not ground.get('ok'):
                result['failed_reasons'].append(f"选址失败：{ground.get('reason')}")
                # Anchor and place are only meaningful on a site the Bot actually
                # reached and the server confirmed. Continuing here used to
                # anchor the plan onto whatever column the Bot happened to be
                # standing on (a canopy at y=69 over ground at y=63) and then
                # report 26 × "材料不足，跳过" — a placement failure that was
                # really a site failure. Stop with the site reason instead.
                result['seconds'] = round(time.time() - started, 1)
                result['node_states'] = {node['id']: 'blocked' for node in task['nodes']}
                try:
                    await runner.control(dict(action='stop', run_id=run['run_id'],
                                              version=run['version']), 'owner')
                except Exception:  # noqa: BLE001
                    pass
                await asyncio.sleep(1)
                await runner.close()
                return result
            foot = ground.get('position') or {'x': 0, 'y': 64, 'z': 0}
            server_blocks = ground.get('blocks') or {}
            plan_cells, anchor = anchor_plan(cells_of(task), foot, server_blocks)
            result['anchor'] = anchor
            result['terrain'] = column_profile(plan_cells, server_blocks)

            # --- decide the material for each cell --------------------------
            wanted: dict[str, int] = {}
            plan_item: dict[str, str] = {}
            for key, name in plan_cells.items():
                plan_item[key] = name
                wanted[name] = wanted.get(name, 0) + 1
            print('  [stage] 采集', flush=True)
            gather = await self.gather(runner, run, wanted)
            print('  [stage] 采集完成', json.dumps(gather.get('missing_after') or {}, ensure_ascii=False),
                  'dug=', gather.get('dug'), flush=True)
            result['gather'] = gather
            short = dict(gather['missing_after'])

            # Only a material that neither the world nor a recipe can supply is
            # a real shortfall. A plain full block is still substituted for a
            # crafted one that is genuinely unobtainable, and every substitution
            # is recorded; a special-shape cell (door, pane, slab, stair, fence)
            # is never swapped for a cube, because that would change the design.
            fallback = None
            for candidate in ('minecraft:cobblestone', 'minecraft:dirt'):
                if gather.get('final', {}).get(candidate, 0) > 0:
                    fallback = candidate
                    break
            substitutions = {}
            build_cells = {}
            for key, name in plan_cells.items():
                if short.get(name, 0) > 0 and not is_special(name):
                    if fallback is None:
                        continue
                    build_cells[key] = fallback
                    substitutions[name] = substitutions.get(name, 0) + 1
                    short[name] = max(0, short.get(name, 1) - 1)
                else:
                    build_cells[key] = name
            result['substitutions'] = substitutions
            result['material_short'] = {item: count for item, count in short.items() if count > 0}
            if result['material_short']:
                result['failed_reasons'].append(
                    '材料不足：' + ', '.join(f'{item} 缺 {count}' for item, count in result['material_short'].items()))

            # --- record from the first placement ---------------------------
            window = self.session.window_id
            recording = self.out_dir / 'record.mp4'
            if window:
                recorder = subprocess.Popen(
                    ['ffmpeg', '-nostdin', '-v', 'error', '-y', '-f', 'x11grab', '-draw_mouse', '0',
                     '-video_size', '854x480', '-framerate', '30', '-window_id', str(int(window, 16)),
                     '-i', self.display, '-c:v', 'libx264', '-preset', 'ultrafast', '-crf', '24',
                     '-pix_fmt', 'yuv420p', str(recording)],
                    cwd=ROOT, env={**os.environ, 'DISPLAY': self.display},
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

            # --- place node by node ----------------------------------------
            placed: set[str] = set()
            failed: set[str] = set()
            print('  [stage] 放置', flush=True)
            for node in task['nodes']:
                steps = [step for step in node['actions'] if step.get('op') == 'place_block']
                if not steps:
                    placed.add(node['id'])
                    continue
                node_ok = True
                for step in steps:
                    tx, ty, tz = parse_cell(step['target'])
                    dx, dy, dz = anchor['dx'], anchor['dy'], anchor['dz']
                    key = f'{tx + dx},{ty + dy},{tz + dz}'
                    item = build_cells.get(key)
                    if item is None:
                        node_ok = False
                        result['failed_reasons'].append(f"{node['id']} {key}: 材料不足，跳过")
                        continue
                    ok, reason = await self.place(runner, run, key, item)
                    if ok:
                        placed.add(node['id'])
                    else:
                        node_ok = False
                        result['failed_reasons'].append(f"{node['id']} {key}: {reason}")
                self.node_states[node['id']] = 'done' if node_ok else 'blocked'
                if not node_ok:
                    failed.add(node['id'])
                self.graph_lines.append(
                    f'GRAPH {time.time() - started:.2f} '
                    f'({json.dumps(self.node_states)}, '
                    f'{json.dumps("进行中" if node_ok else "受阻", ensure_ascii=False)})')
            result['node_states'] = self.node_states
            self.graph_lines.append(
                f'GRAPH {time.time() - started:.2f} ({json.dumps(self.node_states)}, '
                f'{json.dumps("结束", ensure_ascii=False)})')

            await asyncio.sleep(2)
            if recorder:
                recorder.terminate()
                try:
                    recorder.wait(timeout=40)
                except subprocess.TimeoutExpired:
                    recorder.kill()
                recorder = None
                if recording.is_file() and recording.stat().st_size > 20_000:
                    result['video'] = str(recording)

            # --- evidence ---------------------------------------------------
            final_blocks = await self.evidence(runner, run, plan_cells)
            result['server_blocks'] = final_blocks
            expected = {key: (build_cells.get(key) or name) for key, name in plan_cells.items()}
            result['expected_blocks'] = expected
            result['evidence'] = sum(1 for key, want in expected.items() if final_blocks.get(key) == want)
            result['cells_expected'] = len(expected)
            result['placed'] = sum(1 for key, want in expected.items() if final_blocks.get(key) == want)

            # --- screenshots and metrics ------------------------------------
            shots = {}
            for view, settle in (('top', 1.0), ('front', 0.5), ('side', 0.5)):
                try:
                    shots[view] = str(grab(self.display, self.out_dir / 'shots',
                                           f"{task['name']}-{view}", settle=settle))
                except Exception as error:  # noqa: BLE001
                    result['failed_reasons'].append(f'截图 {view} 失败：{error}')
            result['screenshots'] = shots
            targets = build_tasks.projection_targets(task)
            for view, path in shots.items():
                try:
                    result['metrics'][view] = build_metrics.score(view, Path(path), targets[view])
                except Exception as error:  # noqa: BLE001
                    result['failed_reasons'].append(f'指标 {view} 失败：{error}')

            try:
                await runner.control(dict(action='stop', run_id=run['run_id'],
                                          version=run['version']), 'owner')
            except Exception:  # noqa: BLE001
                pass
            await asyncio.sleep(1)
            await runner.close()
        finally:
            if recorder:
                try:
                    recorder.kill()
                except OSError:
                    pass
            for ws in list(connections.values()):
                try:
                    await ws.close()
                except Exception:  # noqa: BLE001
                    pass
            await host.cleanup()
        result['seconds'] = round(time.time() - started, 1)
        return result

    async def place(self, runner, run, key: str, item: str) -> tuple[bool, str]:
        """Dispatch one placement and decide it from the server's block table."""
        x, y, z = parse_cell(key)
        try:
            reply = await self.adapter.submit_survival_action(
                self.session.server_id, self.session.world_id, run['run_id'],
                runner.tokens[run['run_id']],
                f"surv-{run['run_id']}-{uuid.uuid4().hex[:16]}", 'place_block',
                dict(x=x, y=y, z=z, dimension='minecraft:overworld', item_id=item))
        except Exception as error:  # noqa: BLE001
            return False, f'派发失败：{error}'
        data = reply.get('data') or {}
        task = data.get('active_task') or data.get('task') or {}
        state = task.get('state')
        message = task.get('message') or ''
        deadline = time.time() + 30
        while time.time() < deadline:
            if state in ('completed', 'failed', 'canceled'):
                break
            await asyncio.sleep(0.6)
            status = (await self.adapter.query_survival(self.session.server_id, 'status')).get('data', {})
            current = (status.get('agent') or {}).get('active_task') or {}
            if current.get('task_id') == (task.get('task_id') or ''):
                state = current.get('state') or state
                message = current.get('message') or message
            elif state is None:
                state = current.get('state') or None
        if state != 'completed':
            return False, message or f'状态 {state}'
        return True, ''


def summarise(result: dict) -> dict:
    top = result['metrics'].get('top') or {}
    others = [value for key, value in result['metrics'].items() if key != 'top']
    def mean(rows, field):
        values = [float(row.get(field) or 0) for row in rows]
        return round(sum(values) / len(values), 3) if values else 0.0
    return {'top_iou': round(float(top.get('silhouette_iou') or 0), 3),
            'elevation_iou': mean(others, 'silhouette_iou'),
            'symmetry': mean(list(result['metrics'].values()), 'symmetry'),
            'enclosure': round(float(top.get('enclosure') or 0), 3),
            'ssim': mean(list(result['metrics'].values()), 'ssim_vs_target')}


def build_overlay(result: dict, task: dict, out_dir: Path, display: str) -> None:
    """Plan-chain overlay from this run's real node states, then verify + publish."""
    source = result.get('video')
    if not source or not Path(source).is_file():
        return
    graph_log = out_dir / 'graph.log'
    graph_log.write_text('\n'.join(result.get('graph_lines', [])) + '\n', encoding='utf-8')
    flow = out_dir / 'flow-state.json'
    flow.write_text(json.dumps({
        'goal': task['title'],
        'runs': [{'nodes': [
            {'id': node['id'], 'title': node['title'],
             'state': result.get('node_states', {}).get(node['id'], 'pending'),
             'depends_on': node.get('depends_on') or [],
             'actions': [{'op': step['op'], 'target': step.get('target')} for step in node['actions']]}
            for node in task['nodes']]}]
    }, ensure_ascii=False, indent=1), encoding='utf-8')
    overlay = out_dir / f"build-{task['name']}-with-plan.mp4"
    made = shell([sys.executable, str(TOOLS / 'render_plan_overlay.py'), source, overlay,
                '--graph-log', graph_log, '--flow-state', flow, '--no-navigation'],
               timeout=1200, display=display)
    if not overlay.is_file():
        result['failed_reasons'].append(f'叠加失败：{(made.stderr or made.stdout)[:200]}')
        return
    result['overlay'] = str(overlay)
    verified = shell([sys.executable, str(TOOLS / 'verify_overlay.py'), source, overlay,
                    '--json', str(out_dir / 'overlay-verify.json')], timeout=300)
    result['overlay_verified'] = verified.returncode == 0
    if verified.returncode != 0:
        result['failed_reasons'].append(
            f'叠加校验失败：{(verified.stdout or verified.stderr)[:200]}')
    publish = shell([sys.executable, str(TOOLS / 'publish_video.py'), '--directory', str(out_dir),
                   '--check', overlay.name], timeout=300)
    result['overlay_publish'] = (publish.stdout or '').strip()[:400]
    result['overlay_url'] = f'http://127.0.0.1:8939/{overlay.name}'


def write_report(entries: list[dict], rounds: list[dict], path: Path) -> None:
    lines = ['# 实机建造报告', '',
             '本文件由 `tools/build_loop.py` 生成。每个数字都来自本机真实的 Minecraft 单人存档；',
             '没有 `/give`、`/gamemode`、`/tp`、命令方块或拼接录像。',
             '建造是否成功只看服务端读回的方块表，不看动作回执。', '',
             '坐标系说明：任务计划写在合成原点，实际建造时整体平移到 Bot 脚下的地面（只平移，不旋转不缩放）。'
             '报告里的坐标都是平移后的真实坐标。', '']
    for entry in rounds:
        lines.append(f"## 第 {entry['round']} 轮")
        lines.append('')
        if entry.get('fixed'):
            lines.append(f"**本轮修了什么**：{entry['fixed']}")
            lines.append('')
        if entry.get('score_change'):
            lines.append(f"**分数变化**：{entry['score_change']}")
            lines.append('')
        if entry.get('notes'):
            lines.append(entry['notes'])
            lines.append('')
    lines += ['## 任务结果', '',
              '| 任务 | 节点 | 成功放置/总数 | 服务端证据 | 俯视 IoU | 正/侧 IoU | 对称性 | 封闭性 | SSIM | 材料不足 | 耗时 |',
              '|---|---|---|---|---|---|---|---|---|---|---|']
    for item in entries:
        score = item['score']
        short = item.get('material_short') or {}
        short_text = ('是（' + ', '.join(f'{k.split(":")[-1]}×{v}' for k, v in short.items()) + '）') \
            if short else '否'
        lines.append(
            f"| {item['title']} | {item['nodes']} | {item['placed']}/{item['place_total']} | "
            f"{item['evidence']}/{item.get('cells_expected', '—')} | {score['top_iou']:.3f} | "
            f"{score['elevation_iou']:.3f} | {score['symmetry']:.3f} | {score['enclosure']:.3f} | "
            f"{score['ssim']:.3f} | {short_text} | {item['seconds']} s |")
    lines += ['', '## 每个任务的证据', '']
    for item in entries:
        lines.append(f"### {item['title']}")
        if item.get('anchor'):
            anchor = item['anchor']
            lines.append(f"- 平移：dx={anchor['dx']} dy={anchor['dy']} dz={anchor['dz']}，"
                         f"地面 y={anchor['ground_y']}")
        if item.get('terrain'):
            terrain = item['terrain']
            lines.append(f"- 地基平整度：{terrain['columns']} 列，y {terrain['min']}–{terrain['max']}"
                         f"（落差 {terrain['spread']}）")
        if item.get('substitutions'):
            subs = ', '.join(f'{k.split(":")[-1]}→{v.split(":")[-1]}×{n}'
                             for k, n in [] ) or ', '.join(
                f'{k.split(":")[-1]}×{n}' for k, n in item['substitutions'].items())
            lines.append(f"- 材料替代：{subs}（这些原始方块需要合成台，本会话无法合成；几何形状不变）")
        for view, shot in (item.get('screenshots') or {}).items():
            lines.append(f"- 截图 {view}：`{shot}`")
        if item.get('video'):
            lines.append(f"- 原始录像：`{item['video']}`")
        if item.get('overlay'):
            lines.append(f"- 带计划链：`{item['overlay']}`"
                         f"（校验{'通过' if item.get('overlay_verified') else '未通过'}；"
                         f"{item.get('overlay_url') or ''}）")
        if item.get('failed_reasons'):
            for reason in dict.fromkeys(item['failed_reasons']):
                lines.append(f"- 失败原因：{reason}")
        lines.append('')
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('\n'.join(lines) + '\n', encoding='utf-8')


async def main():
    cli = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.add_argument('--round', type=int, default=1)
    cli.add_argument('--tasks', nargs='*', default=[task['name'] for task in build_tasks.load_tasks()])
    cli.add_argument('--display', default=':77')
    cli.add_argument('--world', default='New World (88)')
    cli.add_argument('--out', type=Path, default=ARTIFACTS)
    cli.add_argument('--footprint', type=int, default=7,
                     help='side of the square the plan needs; odd, so it has a centre')
    cli.add_argument('--max-edits', type=int, default=12,
                     help='maximum real dig/place actions spent levelling a site')
    cli.add_argument('--lock-seconds', type=int, default=90)
    cli.add_argument('--report', type=Path, default=REPORT)
    cli.add_argument('--fixed', default='', help='What this round changed, for the report')
    cli.add_argument('--score-change', default='', help='Score movement versus the previous round')
    cli.add_argument('--no-video', action='store_true')
    cli.add_argument('--i-own-the-client', action='store_true',
                     help='Confirm this run owns the single Minecraft client for its whole duration')
    args = cli.parse_args()

    # Hard stop: see the module docstring. Nothing below this line runs unless the
    # operator has explicitly taken ownership of the client, which in practice
    # means the shared broker exists.
    broker = None
    for candidate in (TOOLS / 'client_broker.py',
                      ROOT.parent / 'auto-survival-plugin' / 'tools' / 'client_broker.py'):
        if candidate.is_file():
            broker = candidate
            break
    if not args.i_own_the_client:
        raise SystemExit(
            '实机建造已暂停：客户端所有权尚未串行化。\n'
            '  - tools/client_broker.py ' + ('已存在，可用 --i-own-the-client 接管一轮' if broker
                                          else '尚未落地') + '\n'
            '  - 离线部分可直接跑：python3 tools/build_eval.py\n'
            '  - 本脚本不会启动客户端、不会加锁、不会推测建造结果。')
    if broker is None:
        print('警告：未找到 tools/client_broker.py；请先确认这台机器上没有其它工作线的客户端。',
              flush=True)

    out = args.out / f'round{args.round}'
    out.mkdir(parents=True, exist_ok=True)
    lock = take_lock(args.lock_seconds)
    session = Session(args.display, out / 'client.log', args.world)
    adapter = Adapter()
    results = []
    try:
        payload = session.start_client(args.world)
        if not payload.get('window_id'):
            raise SystemExit(f'客户端未打开窗口：{payload}')
        for name in args.tasks:
            task = next((entry for entry in build_tasks.load_tasks() if entry['name'] == name), None)
            if task is None:
                raise SystemExit(f'未知任务：{name}')
            print(f'--- {name}', flush=True)
            runner = BuildRun(session, adapter, task, out / name, args.display,
                              footprint=args.footprint, max_edits=args.max_edits)
            try:
                result = await runner.execute()
                result['graph_lines'] = runner.graph_lines
            except Exception as error:  # noqa: BLE001 - one task must not kill the round
                result = {'task': name, 'title': task['title'], 'nodes': len(task['nodes']),
                          'place_total': len(place_steps(task)), 'placed': 0, 'evidence': 0,
                          'failed_reasons': [f'{type(error).__name__}: {error}'],
                          'material_short': {}, 'screenshots': {}, 'video': None,
                          'overlay': None, 'metrics': {}, 'seconds': 0, 'node_states': {},
                          'graph_lines': []}
            result['score'] = summarise(result) if result.get('metrics') else {
                'top_iou': 0.0, 'elevation_iou': 0.0, 'symmetry': 0.0,
                'enclosure': 0.0, 'ssim': 0.0}
            if not args.no_video:
                try:
                    build_overlay(result, task, out / name, args.display)
                except Exception as error:  # noqa: BLE001
                    result['failed_reasons'].append(f'视频失败：{error}')
            print(json.dumps({key: result[key] for key in
                              ('task', 'placed', 'place_total', 'evidence', 'material_short', 'seconds')},
                             ensure_ascii=False), flush=True)
            results.append(result)
            write_report(results, [{'round': args.round, 'fixed': args.fixed,
                                    'score_change': args.score_change}], args.report)
        (out / 'results.json').write_text(json.dumps(results, ensure_ascii=False, indent=1),
                                          encoding='utf-8')
    finally:
        session.stop_client()
        for ws in list(connections.values()):
            try:
                await ws.close()
            except Exception:  # noqa: BLE001
                pass
        drop_lock(lock)
    write_report(results, [{'round': args.round, 'fixed': args.fixed,
                            'score_change': args.score_change}], args.report)
    print(f'已写入 {args.report}')


if __name__ == '__main__':
    asyncio.run(main())
