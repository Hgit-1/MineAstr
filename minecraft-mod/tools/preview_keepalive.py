#!/usr/bin/env python3
"""Keep the three local preview/publish services alive.

The previous version of this script lived only in ``/tmp`` and died with the
reboot.  This one is in the repository and is what the systemd user units run;
it is also usable on its own:

    python3 tools/preview_keepalive.py --once      # check + restart once
    python3 tools/preview_keepalive.py             # supervise forever

Services (all bound to 127.0.0.1):

    8931  tools/live_view.py         live JPEG of this checkout's client window
    8938  tools/task_graph_server.py plan-graph page + /state from runtime-state
    8939  tools/publish_server.py    read-only video index + files

Every start/stop is appended to ``runtime-state/progress.log`` so a reboot
leaves a trace of what was running.  The script never kills a process it did
not start and never rebinds a port that is already answering.
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import runtime_paths  # noqa: E402

MOD_ROOT = Path(__file__).resolve().parents[1]
TOOLS = MOD_ROOT / 'tools'
HOST = '127.0.0.1'


def port_open(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(0.4)
        return probe.connect_ex((HOST, port)) == 0


def http_status(url: str, timeout: float = 3.0) -> int:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            return response.status
    except urllib.error.HTTPError as error:
        return error.code
    except (urllib.error.URLError, OSError):
        return 0


def services() -> list[dict]:
    return [
        {'name': 'live-view-8931', 'port': 8931, 'check': 'http://127.0.0.1:8931/',
         'argv': [sys.executable, str(TOOLS / 'live_view.py'), '--port', '8931']},
        {'name': 'task-graph-8938', 'port': 8938, 'check': 'http://127.0.0.1:8938/',
         'argv': [sys.executable, str(TOOLS / 'task_graph_server.py'), '--port', '8938',
                  '--state', str(runtime_paths.flow_state_path())]},
        {'name': 'publish-8939', 'port': 8939, 'check': 'http://127.0.0.1:8939/',
         'argv': [sys.executable, str(TOOLS / 'publish_server.py'), '--port', '8939',
                  '--root', str(MOD_ROOT / 'run' / 'publish'),
                  '--root', str(runtime_paths.output_dir())]},
    ]


def log(text: str) -> None:
    print(f'{time.strftime("%H:%M:%S")} {text}', flush=True)
    try:
        import progress_journal
        progress_journal.note(text)
    except Exception:
        pass


def start(service: dict, log_dir: Path) -> subprocess.Popen:
    log_dir.mkdir(parents=True, exist_ok=True)
    stream = (log_dir / f'{service["name"]}.log').open('a', encoding='utf-8')
    stream.write(f'\n=== start {time.strftime("%Y-%m-%dT%H:%M:%S")} ===\n')
    stream.flush()
    process = subprocess.Popen(service['argv'], stdout=stream, stderr=subprocess.STDOUT,
                               stdin=subprocess.DEVNULL, cwd=str(MOD_ROOT),
                               start_new_session=True)
    log(f'started {service["name"]} pid={process.pid}')
    return process


def check_once(children: dict[str, subprocess.Popen], log_dir: Path) -> list[dict]:
    results = []
    for service in services():
        name, port = service['name'], service['port']
        status = http_status(service['check'])
        child = children.get(name)
        healthy = status == 200 and (child is None or child.poll() is None)
        if not healthy:
            if port_open(port) and (child is None or child.poll() is not None):
                # Something we did not start owns the port; report, never kill.
                log(f'{name}: port {port} busy with a foreign process (status={status})')
                results.append({'service': name, 'port': port, 'status': status,
                                'action': 'left alone (foreign listener)'})
                continue
            if child is not None and child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    child.kill()
                log(f'{name}: stopped unhealthy pid={child.pid} (status={status})')
            children[name] = start(service, log_dir)
            for _ in range(24):
                time.sleep(0.5)
                if http_status(service['check']) == 200:
                    break
            status = http_status(service['check'])
            results.append({'service': name, 'port': port, 'status': status, 'action': 'restarted'})
        else:
            results.append({'service': name, 'port': port, 'status': status, 'action': 'ok'})
    return results


def main():
    cli = argparse.ArgumentParser(description=__doc__,
                                  formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.add_argument('--once', action='store_true', help='check and repair once, then exit')
    cli.add_argument('--interval', type=float, default=30.0)
    cli.add_argument('--log-dir', type=Path, default=runtime_paths.runtime_dir() / 'logs')
    args = cli.parse_args()
    runtime_paths.ensure()
    children: dict[str, subprocess.Popen] = {}

    def stop(*_):
        for child in children.values():
            if child.poll() is None:
                child.terminate()
        sys.exit(0)

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    if args.once:
        print(json.dumps(check_once(children, args.log_dir), ensure_ascii=False))
        return
    log('keepalive supervising 8931/8938/8939')
    while True:
        try:
            report = check_once(children, args.log_dir)
            if any(item['action'] != 'ok' for item in report):
                log(json.dumps(report, ensure_ascii=False))
        except Exception as error:  # survive a broken service definition
            log(f'check failed: {error}')
        time.sleep(args.interval)


if __name__ == '__main__':
    main()
