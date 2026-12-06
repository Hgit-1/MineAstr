#!/usr/bin/env python3
"""Serve an overlay sample over HTTP and report the status code for each file.

The publishing convention for this project is a read-only static server on
127.0.0.1:8939.  Existing links must keep working, so this script never
deletes or rewrites a file: it serves an existing directory as-is and only
adds the new name.  A preflight check refuses to bind a port that is already
in use, so it cannot disturb a server another workstream started.
"""
from __future__ import annotations

import argparse
import http.server
import json
import socket
import threading
import urllib.request
from pathlib import Path


class Handler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, directory=None, **kwargs):
        super().__init__(*args, directory=directory, **kwargs)

    def log_message(self, *args):
        pass


def port_busy(port: int, host: str = '127.0.0.1') -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(0.5)
        return probe.connect_ex((host, port)) == 0


def probe(url: str):
    try:
        with urllib.request.urlopen(url, timeout=10) as response:
            body = response.read()
            return {'url': url, 'status': response.status, 'bytes': len(body),
                    'content_type': response.headers.get('Content-Type')}
    except Exception as error:  # a failure is a result here, not a crash
        return {'url': url, 'status': None, 'error': str(error)}


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--directory', type=Path, required=True, help='Existing static root to serve')
    cli.add_argument('--port', type=int, default=8939)
    cli.add_argument('--check', nargs='*', default=[], help='Relative paths to GET after starting')
    cli.add_argument('--keep-seconds', type=float, default=0,
                     help='Serve this long before exiting (0 = exit after the checks)')
    args = cli.parse_args()
    if not args.directory.is_dir():
        raise SystemExit(f'not a directory: {args.directory}')
    if port_busy(args.port):
        raise SystemExit(json.dumps({'error': 'port already in use; not touching it',
                                     'port': args.port}, ensure_ascii=False))
    handler = lambda *a, **kw: Handler(*a, directory=str(args.directory), **kw)
    server = http.server.ThreadingHTTPServer(('127.0.0.1', args.port), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    results = [probe(f'http://127.0.0.1:{args.port}/{name.lstrip("/")}') for name in args.check]
    print(json.dumps({'root': str(args.directory), 'port': args.port, 'results': results},
                     ensure_ascii=False, indent=2))
    if args.keep_seconds:
        import time
        time.sleep(args.keep_seconds)
    server.shutdown()


if __name__ == '__main__':
    main()
