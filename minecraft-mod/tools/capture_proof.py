"""Prove the origin and camera of a broker-owned x11grab clip; never generate pixels."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
import json
import math
from pathlib import Path
import re
import time
from uuid import UUID

MAX_GAP_MS = 250  # Longer render stalls are not proof of what X11 displayed.


@dataclass(frozen=True)
class CaptureIdentity:
    launch_id: str
    client_pid: int
    display: str
    window_id: int
    game_dir: Path
    run_id: str
    world_id: str
    world_name: str
    bot_uuid: str

    @classmethod
    def match(cls, env, window, display, game_dir, session, run_id, evidence):
        """Independently match the broker launch, uniquely selected XID and server lease."""
        try:
            launch = env['MINEASTR_CAPTURE_LAUNCH_ID']
            pid = int(env['MINEASTR_CAPTURE_CLIENT_PID'])
            xid = int(env['MINEASTR_CAPTURE_WINDOW_ID'], 16)
            world = session['world_name']
            world_id = session['world_id']
            bot = evidence['bot_uuid']
            if (not window or int(window[0], 16) != xid or pid <= 1 or xid <= 1
                    or display != env['DISPLAY'] or not display
                    or not world or world != env['MINEASTR_CAPTURE_WORLD']
                    or not Path(env['MINEASTR_GAME_DIR']).is_absolute()
                    or Path(env['MINEASTR_GAME_DIR']).resolve() != game_dir.resolve()
                    or not re.fullmatch('[a-f0-9]{32}', launch) or not re.fullmatch('[a-f0-9]{32}', run_id)
                    or evidence['run_id'] != run_id or evidence['world_id'] != world_id
                    or str(UUID(world_id)) != world_id or str(UUID(bot)) != bot):
                return None
            return cls(launch, pid, display, xid, game_dir.resolve(), run_id, world_id, world, bot)
        except (AttributeError, IndexError, KeyError, OSError, TypeError, ValueError):
            return None

    @property
    def journal(self):
        return self.game_dir / 'mineastr' / 'camera-proof' / f'{self.launch_id}-{self.run_id}.jsonl'

    def owns(self, row):
        return (isinstance(row, dict) and type(row.get('client_pid')) is int
                and type(row.get('window_id')) is int and row['client_pid'] == self.client_pid
                and row['window_id'] == self.window_id and row.get('display') == self.display
                and row.get('launch_id') == self.launch_id and row.get('game_dir') == str(self.game_dir)
                and row.get('run_id') == self.run_id and row.get('world_id') == self.world_id
                and row.get('world_name') == self.world_name)

    def is_pov(self, row):
        return (self.owns(row) and row.get('camera_uuid') == self.bot_uuid
                and all(row.get(k) is True for k in ('subject', 'first_person', 'in_game', 'private_world')))


def latest_witness(identity):
    """Read only the last complete line of *this* launch/run, even during a concurrent append."""
    try:
        with identity.journal.open('rb') as stream:
            size = stream.seek(0, 2)
            stream.seek(max(0, size - 16384))
            lines = stream.read(16384).rsplit(b'\n', 2)
            if len(lines) >= 2:
                return json.loads(lines[-2])
    except (OSError, ValueError):
        pass
    return None


async def wait_for_window(identity, *, after_ms=None, require_pov=False):
    """Bounded wait for the native XID, the first usable subject view, or a closing witness."""
    if identity is None:
        return False
    deadline = time.monotonic() + (5.0 if require_pov else 0.75)
    while time.monotonic() < deadline:
        row = latest_witness(identity)
        if identity.owns(row) and (not require_pov or identity.is_pov(row)):
            ts = row.get('timestamp_ms')
            if (type(ts) is int and 0 <= time.time_ns() // 1_000_000 - ts <= MAX_GAP_MS
                    and (after_ms is None or ts > after_ms)):
                return True
        await asyncio.sleep(0.025)
    return False


def require_full_interval(identity, start_ms, end_ms):
    """Require the preceding display frame, every intervening render and a closing frame.

    Both boundary witnesses are deliberately outside the rounded-out FFmpeg lifetime:
    a lone good frame, a return from Dev camera, or evidence only up to the goal is insufficient.
    """
    if end_ms <= start_ms:
        raise ValueError('录制时段无效')
    prev = None
    with identity.journal.open('rb') as stream:
        for line in stream:
            if not line.endswith(b'\n'):
                break
            row = json.loads(line)
            if not isinstance(row, dict) or type(row.get('timestamp_ms')) is not int or type(row.get('seq')) is not int:
                raise ValueError('渲染帧记录不完整')
            ts = row['timestamp_ms']
            if prev is not None and ts < prev['timestamp_ms']:
                raise ValueError('渲染帧时钟回退')
            if ts >= start_ms:
                if prev is None or (prev['timestamp_ms'] < start_ms and not identity.is_pov(prev)):
                    raise ValueError('缺少录制开始前的正确视角')
                if row['seq'] != prev['seq'] + 1 or ts - prev['timestamp_ms'] > MAX_GAP_MS:
                    raise ValueError('录制时段内缺帧或渲染停顿')
                if not identity.is_pov(row):
                    raise ValueError('窗口、世界、角色、第一人称或游戏界面不符')
                if ts > end_ms:
                    return
            prev = row
    raise ValueError('缺少覆盖录像结尾的渲染证据')


@dataclass(frozen=True)
class VerifiedClip:
    path: Path
    start_ms: float
    file_id: tuple

    @staticmethod
    def signature(path):
        st = path.stat()
        return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns

    def publish_alias(self, target):
        # Diagnostic-only clips never enter the filename search used by older exporters.
        if not self.unchanged():
            raise ValueError('已核验的录像文件被替换')
        try:
            target.hardlink_to(self.path)  # no re-encoding and no clobbering older recordings
        except FileExistsError:
            return self
        return VerifiedClip(target, self.start_ms, self.file_id)

    def unchanged(self):
        try:
            return self.file_id == self.signature(self.path)
        except OSError:
            return False


def verify_clip(path, identity, *, start_ms, end_ms, probe, clean_stop):
    if not clean_stop or identity is None or path is None or not probe.get('width') or not probe.get('height'):
        raise ValueError('没有正常结束且可识别的本轮窗口录像')
    duration = float(probe.get('duration') or 0)
    if (int(probe.get('nb_frames') or 0) <= 0 or not math.isfinite(duration) or duration <= 0
            or abs(duration - (end_ms - start_ms) / 1000) > 1.0):
        raise ValueError('视频帧数或时长与本轮录制不符')
    signature = VerifiedClip.signature(path)
    require_full_interval(identity, math.floor(start_ms), math.ceil(end_ms))
    return VerifiedClip(path, start_ms, signature)
