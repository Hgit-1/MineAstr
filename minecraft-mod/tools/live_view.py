"""Local browser preview of this checkout's Minecraft Gradle runClient window (Linux/X11)."""

import argparse
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
FRAME_INTERVAL = 0.25
WINDOW = re.compile(r'^\s*(0x[0-9a-f]+)\s+"[^\n]*":\s+\("Minecraft[^"\n]*"', re.MULTILINE)
WINDOW_PID = re.compile(r'^_NET_WM_PID\(CARDINAL\) = (\d+)$', re.MULTILINE)

PAGE = """<!doctype html>
<html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>MineAstr 实时画面</title>
<style>
body { margin: 0; background: #111; color: #ddd; font: 14px system-ui; }
#status { margin: 0; padding: 10px; }
img { width: 100%; max-height: calc(100vh - 44px); object-fit: contain; }
</style>
<p id="status" role="status">正在连接 Minecraft…</p>
<div id="view"></div>
<script>
const status = document.querySelector('#status');
const view = document.querySelector('#view');
let currentUrl;
async function showNextFrame() {
  let nextUrl;
  let delay = 250;
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 7000);
  try {
    const response = await fetch('./frame', {cache: 'no-store', signal: controller.signal});
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    nextUrl = URL.createObjectURL(await response.blob());
    const next = new Image();
    next.alt = 'Minecraft 客户端实时画面';
    await new Promise((resolve, reject) => {
      next.onload = resolve;
      next.onerror = reject;
      next.src = nextUrl;
    });
    view.replaceChildren(next);
    if (currentUrl) URL.revokeObjectURL(currentUrl);
    currentUrl = nextUrl;
    nextUrl = undefined;
    if (status.textContent !== 'MineAstr 实时画面 · 已连接') {
      status.textContent = 'MineAstr 实时画面 · 已连接';
    }
  } catch (_) {
    status.textContent = currentUrl ? '连接中断，正在重试（显示最后一帧）…'
      : '暂时无法获取 Minecraft 画面，正在重试…';
    delay = 1000;
  } finally {
    clearTimeout(timeout);
    if (nextUrl) URL.revokeObjectURL(nextUrl);
    setTimeout(showNextFrame, delay);
  }
}
showNextFrame();
</script></html>
""".encode()


def broker_displays():
    """Displays the client broker has recorded for a live owner.

    This is the primary path: the owner that started the client wrote down its
    display, so the preview does not have to guess from another process's
    ``environ``. It is a *read* of the broker's record, not an attempt to take
    the display over - the preview never drives the game.
    """
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    try:
        import client_broker
    except Exception:  # noqa: BLE001 - the preview must work without the broker
        return []
    found = []
    for record in client_broker.status().get('owners', []):
        display = record.get('display')
        if not record.get('alive') or not display:
            continue
        env = os.environ.copy()
        env.pop('XAUTHORITY', None)
        env['DISPLAY'] = display
        if record.get('xauthority'):
            env['XAUTHORITY'] = record['xauthority']
        found.append((int(record.get('spawn_pid') or 0), env))
    return found


def client_displays(root=ROOT, proc=Path('/proc')):
    """Find our current Gradle clients, reading the X11 credentials from each process.

    Fallback only: a client started by hand (or by an older launcher) has no
    broker record, and the preview should still show something. Nothing here is
    ever signalled or driven.
    """
    recorded = broker_displays()
    if recorded:
        yield from recorded
        return
    prefix = os.fsencode(f'mineastr%%{root / "build"}/')
    processes = sorted((p for p in proc.iterdir() if p.name.isdecimal()),
                       key=lambda p: int(p.name), reverse=True)
    for process in processes:
        try:
            args = (process / 'cmdline').read_bytes().split(b'\0')
            if b'net.neoforged.devlaunch.Main' not in args:
                continue
            if not any(part.startswith(prefix) for arg in args if arg.startswith(b'-Dfml.modFolders=')
                       for part in arg.partition(b'=')[2].split(os.fsencode(os.pathsep))):
                continue
            variables = dict(entry.split(b'=', 1) for entry in
                             (process / 'environ').read_bytes().split(b'\0') if b'=' in entry)
        except OSError:
            continue  # Exited or owned by another user.
        display = variables.get(b'DISPLAY')
        if display:
            env = os.environ.copy()
            env.pop('XAUTHORITY', None)
            env['DISPLAY'] = os.fsdecode(display)
            if authority := variables.get(b'XAUTHORITY'):
                env['XAUTHORITY'] = os.fsdecode(authority)
            yield int(process.name), env


def run_command(args, env, timeout=2):
    try:
        result = subprocess.run(args, env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                timeout=timeout, check=True)
    except (OSError, subprocess.SubprocessError):
        return b''
    return result.stdout


def capture(display=None):
    for pid, env in client_displays():
        if display is not None and env['DISPLAY'] != display:
            continue
        tree = run_command(['xwininfo', '-root', '-tree'], env).decode(errors='replace')
        for window in WINDOW.findall(tree):
            prop = run_command(['xprop', '-id', window, '_NET_WM_PID'], env).decode(errors='replace')
            owner = WINDOW_PID.search(prop)
            if not owner or int(owner[1]) != pid:
                continue
            frame = run_command([
                'ffmpeg', '-nostdin', '-loglevel', 'error', '-f', 'x11grab', '-draw_mouse', '0',
                '-window_id', str(int(window, 16)), '-i', env['DISPLAY'], '-frames:v', '1',
                '-c:v', 'mjpeg', '-threads', '1', '-q:v', '4', '-f', 'image2pipe', '-',
            ], env, timeout=4)
            if frame.startswith(b'\xff\xd8') and frame.endswith(b'\xff\xd9'):
                return frame
    return b''


class Frames:
    def __init__(self, display=None):
        self.display = display
        self.lock = threading.Lock()
        self.sampled = float('-inf')
        self.data = b''

    def get(self):
        with self.lock:
            if time.monotonic() - self.sampled >= FRAME_INTERVAL:
                self.data = capture(self.display)
                self.sampled = time.monotonic()
            return self.data


class Handler(BaseHTTPRequestHandler):
    frames = Frames()

    def log_message(self, *args):
        pass

    def send_headers(self, status, content_type, length=None):
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Cache-Control', 'no-store')
        if length is not None:
            self.send_header('Content-Length', str(length))
        self.end_headers()

    def send_body(self, status, content_type, data):
        self.send_headers(status, content_type, len(data))
        self.wfile.write(data)

    def do_GET(self):
        try:
            path = urlsplit(self.path).path
            if path == '/':
                self.send_body(200, 'text/html; charset=utf-8', PAGE)
            elif path in ('/frame', '/stream'):
                frame = self.frames.get()
                if not frame:
                    self.send_body(503, 'text/plain; charset=utf-8', b'Minecraft window unavailable\n')
                elif path == '/frame':
                    self.send_body(200, 'image/jpeg', frame)
                else:
                    self.send_headers(200, 'multipart/x-mixed-replace; boundary=frame')
                    while frame:
                        self.wfile.write(b'--frame\r\nContent-Type: image/jpeg\r\nContent-Length: '
                                         + str(len(frame)).encode() + b'\r\n\r\n' + frame + b'\r\n')
                        time.sleep(FRAME_INTERVAL)
                        frame = self.frames.get()
                    self.wfile.write(b'--frame--\r\n')
            else:
                self.send_error(404)
        except (BrokenPipeError, ConnectionResetError):
            pass


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=8931)
    parser.add_argument('--display', help='Pin capture to one local X11 display, e.g. :99')
    args = parser.parse_args()
    Handler.frames = Frames(args.display)
    with ThreadingHTTPServer(('127.0.0.1', args.port), Handler) as server:
        print(f'http://127.0.0.1:{server.server_port}/', flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == '__main__':
    main()
