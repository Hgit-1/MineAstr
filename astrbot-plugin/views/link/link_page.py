"""配对页的本地服务端：既能在浏览器里直接打开，也能挂到 AstrBot 视图。

设计目标：
* 零额外依赖（只用标准库 http.server），`python -m views.link.link_page` 即可起服务；
* 所有业务逻辑放在 :mod:`views.link.link_codec`，本文件只做 HTTP 编排，便于测试；
* 页面生成接口只返回 token 摘要，记录中不保存明文。
"""

from __future__ import annotations

import argparse
import json
import os
import threading
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

try:  # 包内导入（AstrBot 运行期）
    from . import link_codec as codec
except ImportError:  # 直接以脚本/测试导入
    import link_codec as codec  # type: ignore[no-redef]

STATIC_ROOT = Path(__file__).resolve().parent
DEFAULT_PORT = 8940
MAX_BODY_BYTES = 16 * 1024
# 速配模式的两种提示：码里带 token 摘要时最危险（等于公开了「这个服务器用哪个
# token」的指纹）；不带摘要时也不加密，只是内容更少。两句都说清楚「未加密」。
UNENCRYPTED_DIGEST_WARNING = (
    "此码未加密内容：速配模式只做压缩与完整性校验，任何拿到码的人都能读出"
    "服务器地址、端口、显示名和 token 摘要。请勿公开分享；需要抗外传时请设置配对口令。"
)
UNENCRYPTED_GENERIC_WARNING = (
    "此码未加密内容：速配模式只做压缩与完整性校验，任何拿到码的人都能读出"
    "服务器地址、端口和显示名。请勿公开分享；需要抗外传时请设置配对口令。"
)
STATIC_FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
}


class LinkPageService:
    """页面业务层。probe 可注入假探测结果，测试不访问网络。"""

    def __init__(self, store_path: Path, probe=None, defaults: dict | None = None, *, protocol: int | None = None):
        self.protocol = protocol
        self.store_path = Path(store_path)
        self.probe = probe
        self.defaults = dict(defaults or {})
        self.migration_error: str | None = None
        self._ensure_store()

    def _ensure_store(self) -> None:
        try:
            outcome = codec.migrate_legacy_store(self.store_path)
        except codec.MigrationError as exc:
            # 迁移失败只影响提示，页面仍可用；原文件已由 codec 保证不被破坏。
            self.migration_error = str(exc)
            return
        self.migration_error = None
        if outcome["migrated"]:
            self.last_migration = {"backup": outcome["backup"], "from": "v1"}

    # ------------------------------------------------------------------
    def state(self) -> dict:
        endpoint = None
        if self.store_path.exists():
            try:
                candidate = json.loads(self.store_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                candidate = None
            if isinstance(candidate, dict) and not codec._is_payload_shaped_store(candidate):
                endpoint = candidate
        return {
            "endpoint": endpoint,
            "migration_error": self.migration_error,
            "defaults": self.defaults,
            "hint": codec.NO_PUBLIC_IP_HINT,
            "versions": {"container": codec.CONTAINER_VERSION,
                         "payload": max(codec.SUPPORTED_VERSIONS)},
        }

    def generate(self, body: dict) -> tuple[int, dict]:
        try:
            host = str(body.get("host", "")).strip()
            port = int(body.get("port", 0))
            server_id = str(body.get("serverId") or "minecraft")
            name = str(body.get("serverName") or "")
            path = str(body.get("path") or "/ws")
            proto = int(body.get("proto") or 1)
            if self.protocol is not None and proto != self.protocol:
                return HTTPStatus.BAD_REQUEST, {"ok": False, "kind": "protocol", "message": "当前桥接只支持协议 1"}
            token = body.get("token") or None
            passphrase = body.get("passphrase") or None
            if (token and not isinstance(token, str)) or (passphrase and not isinstance(passphrase, str)):
                raise ValueError("口令和 Token 应为文本")
            if isinstance(token, str) and not token.strip():
                token = None
            if isinstance(passphrase, str) and not passphrase.strip():
                passphrase = None
            code = codec.build_code(
                host, port, server_id=server_id, name=name, path=path,
                proto=proto, token=token, passphrase=passphrase)
        except (TypeError, ValueError) as exc:
            kind = getattr(exc, "kind", "format")
            message = getattr(exc, "args", [str(exc)])[0]
            return HTTPStatus.BAD_REQUEST, {"ok": False, "kind": kind, "message": str(message)}
        if host in ("127.0.0.1", "localhost") and self.probe is None:
            reach = {"available": True, "message": "本机模式，未探测公网。请在游戏中验证连接。"}
        else:
            reach = codec.reachability_hint(host, self.probe)
        digest = codec.token_digest(token) if token else None
        # 速配模式（无口令）用码内公开盐派生密钥，等于不加密内容：token 摘要、
        # 主机名、端口、显示名都能被任何拿到码的人读出来。这条提示必须跟着
        # *响应* 走，让页面在生成的当下就能看见，而不是只写在文档里。
        unencrypted = passphrase is None
        warning = None if reach["available"] else codec.NO_PUBLIC_IP_HINT
        if unencrypted and digest:
            unencrypted_warning = UNENCRYPTED_DIGEST_WARNING
        elif unencrypted:
            unencrypted_warning = UNENCRYPTED_GENERIC_WARNING
        else:
            unencrypted_warning = None
        return HTTPStatus.OK, {
            "ok": True,
            "code": code,
            "length": len(code),
            "summary": codec.summarize(codec.decode(code, passphrase)),
            "digest": digest,
            "reachability": reach,
            "warning": warning,
            "unencrypted": unencrypted,
            "unencrypted_warning": unencrypted_warning,
            "note": "码内只有 token 摘要；请把 token 原文通过安全渠道交给另一端。"
                    if token else "未填写 token，另一端需要自行确认认证信息。",
        }

    def import_code(self, body: dict) -> tuple[int, dict]:
        raw = body.get("code")
        passphrase = body.get("passphrase") or None
        if isinstance(passphrase, str) and not passphrase.strip():
            passphrase = None
        try:
            payload, meta = codec.decode_full(raw, passphrase)
            if self.protocol is not None and payload["proto"] != self.protocol:
                return HTTPStatus.BAD_REQUEST, {"ok": False, "kind": "protocol", "message": "桥接协议不兼容，请使用协议 1"}
        except (codec.LinkCodeError, TypeError, ValueError) as exc:
            kind = getattr(exc, "kind", "format")
            return HTTPStatus.BAD_REQUEST, {
                "ok": False, "kind": kind, "message": str(exc)}
        try:
            outcome = codec.migrate_legacy_store(self.store_path)
        except codec.MigrationError as exc:
            return HTTPStatus.CONFLICT, {
                "ok": False, "kind": "migration", "message": str(exc)}
        store = {
            "version": codec.STORE_VERSION,
            "source": "link-code",
            "serverId": payload["sid"],
            "serverName": payload["name"],
            "host": payload["host"],
            "port": payload["port"],
            "path": payload["path"],
            "protocol": payload["proto"],
            "tokenDigest": payload["digest"],
            "tokenStored": False,
            "importedAt": payload["ts"],
        }
        self.store_path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.store_path.with_name(self.store_path.name + ".tmp")
        temp.write_text(json.dumps(store, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(temp, self.store_path)
        return HTTPStatus.OK, {
            "ok": True,
            "summary": codec.summarize(payload),
            "payload": payload,
            "meta": meta,
            "backup": outcome["backup"] if outcome["migrated"] else None,
            "migrated": outcome["migrated"],
            "saved": str(self.store_path),
        }


def make_handler(service: LinkPageService) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        server_version = "MineAstrLinkPage/1"

        def log_message(self, fmt: str, *args: Any) -> None:  # 不打印 token 等请求体
            print(f"[link-page] {self.address_string()} {fmt % args}")

        def _send(self, status: int, body: bytes, content_type: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status: int, payload: dict) -> None:
            self._send(status, json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                       "application/json; charset=utf-8")

        def _body(self) -> dict:
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0:
                return {}
            if length > MAX_BODY_BYTES:
                raise ValueError("请求体过大")
            return json.loads(self.rfile.read(length).decode("utf-8"))

        def do_GET(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0]
            if path == "/api/state":
                self._json(HTTPStatus.OK, service.state())
                return
            if path == "/healthz":
                self._json(HTTPStatus.OK, {"ok": True})
                return
            entry = STATIC_FILES.get(path)
            if entry is None:
                self._json(HTTPStatus.NOT_FOUND, {"ok": False, "message": "页面不存在"})
                return
            file_name, content_type = entry
            try:
                body = (STATIC_ROOT / file_name).read_bytes()
            except OSError:
                self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"ok": False, "message": "页面文件缺失"})
                return
            self._send(HTTPStatus.OK, body, content_type)

        def do_POST(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0]
            try:
                body = self._body()
            except (ValueError, json.JSONDecodeError):
                self._json(HTTPStatus.BAD_REQUEST, {"ok": False, "kind": "format",
                                                    "message": "请求体不是合法 JSON"})
                return
            if not isinstance(body, dict):
                self._json(HTTPStatus.BAD_REQUEST, {"ok": False, "kind": "format",
                                                    "message": "请求体必须是 JSON 对象"})
                return
            if path == "/api/generate":
                self._json(*service.generate(body))
                return
            if path == "/api/import":
                self._json(*service.import_code(body))
                return
            self._json(HTTPStatus.NOT_FOUND, {"ok": False, "message": "接口不存在"})

    return Handler


def serve(port: int = DEFAULT_PORT, host: str = "127.0.0.1",
          store_path: Path | None = None, open_browser: bool = False,
          probe=None, ready: threading.Event | None = None) -> ThreadingHTTPServer:
    path = Path(store_path) if store_path else codec.endpoint_store_path(Path.cwd())
    service = LinkPageService(path, probe=probe)
    server = ThreadingHTTPServer((host, port), make_handler(service))
    if ready is not None:
        ready.set()
    if open_browser:
        url = f"http://{host}:{server.server_address[1]}/"
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()
    return server


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="MineAstr 配对码页面")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--store", default=None, help="端点配置路径，默认 data/plugin_data/astrbot_plugin_mineastr/link/endpoint.json")
    parser.add_argument("--open", action="store_true", help="启动后用默认浏览器打开")
    parser.add_argument("--probe-ip", default=None,
                        help="演示用：假定公网 IP 探测返回该地址，不访问网络")
    args = parser.parse_args(argv)
    probe = None
    if args.probe_ip:
        probe = lambda _endpoint, _timeout, value=args.probe_ip: value  # noqa: E731
    server = serve(args.port, args.host,
                   Path(args.store) if args.store else None, args.open, probe)
    print(f"MineAstr 配对页：http://{args.host}:{server.server_address[1]}/")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
