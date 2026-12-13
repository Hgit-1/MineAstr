"""配对码往返、篡改拒绝、版本兼容、公网提示与旧配置迁移。"""

from __future__ import annotations

import json
from pathlib import Path
import re
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "views" / "link"))

import link_codec as codec  # noqa: E402
import link_page  # noqa: E402

FULL = {
    "v": 2,
    "sid": "survival-1",
    "name": "生存一服",
    "host": "mc.example.com",
    "port": 8765,
    "path": "/ws",
    "proto": 2,
    "digest": codec.token_digest("unit-test-token"),
    "ts": 1767225600,
}
SALT = bytes(range(16))
IV = bytes((0xA0 + index) & 0xFF for index in range(12))


class RoundTripTest(unittest.TestCase):
    def test_round_trip_keeps_every_field(self):
        for passphrase in (None, "open-sesame", "带空格的口令"):
            with self.subTest(passphrase=passphrase):
                payload = dict(FULL)
                code = codec.encode(payload, passphrase, salt=SALT, iv=IV)
                decoded, meta = codec.decode_full(code, passphrase)
                self.assertEqual(decoded, payload)
                self.assertEqual(meta["version"], 2)
                self.assertEqual(meta["payload_version"], 2)
                self.assertEqual(meta["mode"], "passphrase" if passphrase else "quick")

    def test_build_code_uses_token_digest_only(self):
        code = codec.build_code("mc.example.com", 8765, name="生存一服",
                                token="unit-test-token", now=1767225600)
        self.assertTrue(code.startswith(codec.PREFIX))
        self.assertNotIn("unit-test-token", code)
        payload = codec.decode(code)
        self.assertEqual(payload["digest"], codec.token_digest("unit-test-token"))
        self.assertEqual(payload["proto"], 2)

    def test_optional_digest_can_be_absent(self):
        code = codec.encode({"v": 2, "sid": "s", "name": "", "host": "h",
                             "port": 1, "path": "/ws", "proto": 1,
                             "digest": None, "ts": 0})
        self.assertIsNone(codec.decode(code)["digest"])

    def test_whitespace_and_alt_prefix_are_tolerated(self):
        code = codec.encode(FULL)
        wrapped = "  mineastr://link/" + code[len(codec.PREFIX):] + "\n"
        self.assertEqual(codec.decode(wrapped), FULL)
        alternate = "mineastr:link:" + code[len(codec.PREFIX):]
        self.assertEqual(codec.decode(alternate), FULL)


class TamperTest(unittest.TestCase):
    def test_five_positions_are_rejected(self):
        base = codec.encode(FULL, salt=SALT, iv=IV)
        raw = codec.b64url_decode(base[len(codec.PREFIX):])
        positions = [0, 1, 3, 4, 5, 20, len(raw) // 2, len(raw) - 1]
        self.assertGreaterEqual(len(positions), 5)
        for position in positions:
            with self.subTest(position=position):
                mutated = bytearray(raw)
                mutated[position] ^= 0x01
                code = codec.PREFIX + codec.b64url_encode(bytes(mutated))
                with self.assertRaises(codec.LinkCodeError) as raised:
                    codec.decode(code)
                # 头部字节（含 salt）被改会走口令校验失败，密文被改会走 GCM 认证失败；
                # 两者都必须带分类拒绝，不能静默解析。
                self.assertIn(raised.exception.kind,
                              {"format", "checksum", "version_unsupported", "key_mismatch"})

    def test_ciphertext_flip_reports_checksum(self):
        base = codec.encode(FULL, salt=SALT, iv=IV)
        raw = bytearray(codec.b64url_decode(base[len(codec.PREFIX):]))
        raw[-1] ^= 0x80
        with self.assertRaises(codec.LinkCodeError) as raised:
            codec.decode(codec.PREFIX + codec.b64url_encode(bytes(raw)))
        self.assertEqual(raised.exception.kind, "checksum")
        self.assertIn("篡改", str(raised.exception))

    def test_truncated_and_garbage_codes_get_human_reason(self):
        cases = {
            "garbage": "这不是码",
            "prefix": "https://example.com/link/abc",
            "short": codec.PREFIX + codec.b64url_encode(b"ML"),
            "badmagic": codec.PREFIX + codec.b64url_encode(b"XX" + b"\1" * 60),
        }
        for name, code in cases.items():
            with self.subTest(name=name):
                with self.assertRaises(codec.LinkCodeError) as raised:
                    codec.decode(code)
                self.assertTrue(str(raised.exception).strip())

    def test_wrong_passphrase_is_key_mismatch(self):
        code = codec.encode(FULL, "correct horse")
        with self.assertRaises(codec.LinkCodeError) as raised:
            codec.decode(code, "wrong horse")
        self.assertEqual(raised.exception.kind, "key_mismatch")
        with self.assertRaises(codec.LinkCodeError) as missing:
            codec.decode(code)
        self.assertEqual(missing.exception.kind, "passphrase_required")


class VersionTest(unittest.TestCase):
    V1 = {"v": 1, "sid": "legacy", "name": "旧版服务器",
          "host": "192.168.1.10", "port": 8765}

    def test_v1_code_reads_as_v2(self):
        code = codec.encode(self.V1, salt=SALT, iv=IV)
        payload, meta = codec.decode_full(code)
        self.assertEqual(meta["payload_version"], 1)
        self.assertEqual(meta["upgraded_from"], 1)
        self.assertEqual(payload["v"], 2)
        for key in ("sid", "name", "host", "port"):
            self.assertEqual(payload[key], self.V1[key])
        self.assertEqual(payload["path"], "/ws")
        self.assertEqual(payload["proto"], 1)

    def test_v1_parser_rejects_v2_code(self):
        code = codec.encode(FULL, salt=SALT, iv=IV)
        with self.assertRaises(codec.LinkCodeError) as raised:
            codec.decode_full(code, max_version=1)
        self.assertEqual(raised.exception.kind, "version_unsupported")
        self.assertIn("v2", str(raised.exception))

    def test_v2_and_v1_share_container_version(self):
        v1 = codec.b64url_decode(codec.encode(self.V1)[len(codec.PREFIX):])
        v2 = codec.b64url_decode(codec.encode(FULL)[len(codec.PREFIX):])
        self.assertEqual(v1[2], v2[2], "容器版本应一致，载荷版本才区分")

    def test_unsupported_future_version_is_explicit(self):
        payload = dict(FULL, v=3)
        with self.assertRaises(codec.LinkCodeError) as raised:
            codec.encode(payload)
        self.assertEqual(raised.exception.kind, "payload_invalid")


class ReachabilityTest(unittest.TestCase):
    def test_public_ip_detected(self):
        result = codec.detect_public_ip(lambda endpoint, timeout: "93.184.216.34")
        self.assertTrue(result["available"])
        self.assertEqual(result["public_ip"], "93.184.216.34")

    def test_timeout_and_failure_give_hint(self):
        def boom(endpoint, timeout):
            raise TimeoutError("slow")
        result = codec.detect_public_ip(boom)
        self.assertFalse(result["available"])
        self.assertEqual(result["reason"], "timeout")
        hint = codec.reachability_hint("127.0.0.1", boom)
        self.assertIn(codec.NO_PUBLIC_IP_HINT, hint["message"])
        self.assertTrue(hint["needs_port_forward"])

    def test_private_probe_result_is_not_public(self):
        result = codec.detect_public_ip(lambda endpoint, timeout: "192.168.1.7")
        self.assertFalse(result["available"])
        self.assertEqual(result["reason"], "private_address")

    def test_fallback_across_endpoints(self):
        calls = []

        def probe(endpoint, timeout):
            calls.append(endpoint)
            if len(calls) == 1:
                raise OSError("blocked")
            return "1.1.1.1"

        result = codec.detect_public_ip(probe)
        self.assertTrue(result["available"])
        self.assertEqual(len(calls), 2)

    def test_generate_response_carries_warning(self):
        with tempfile.TemporaryDirectory() as directory:
            service = link_page.LinkPageService(
                Path(directory) / "endpoint.json",
                probe=lambda endpoint, timeout: (_ for _ in ()).throw(TimeoutError()))
            status, data = service.generate({"host": "127.0.0.1", "port": "8765",
                                             "token": "secret"})
            self.assertEqual(status, 200)
            self.assertTrue(data["ok"])
            self.assertEqual(data["warning"], codec.NO_PUBLIC_IP_HINT)
            self.assertFalse(data["reachability"]["available"])
            self.assertNotIn("secret", json.dumps(data))


class MigrationTest(unittest.TestCase):
    LEGACY = {"version": 1, "serverId": "legacy", "serverName": "旧服",
              "url": "ws://10.0.0.5:8765/ws", "token": "old-token"}

    def test_migration_creates_backup_and_drops_plaintext(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "endpoint.json"
            path.write_text(json.dumps(self.LEGACY), encoding="utf-8")
            outcome = codec.migrate_legacy_store(path)
            self.assertTrue(outcome["migrated"])
            self.assertTrue(Path(outcome["backup"]).exists())
            self.assertEqual(json.loads(Path(outcome["backup"]).read_text()),
                             self.LEGACY)
            store = json.loads(path.read_text())
            self.assertEqual(store["version"], 2)
            self.assertEqual(store["host"], "10.0.0.5")
            self.assertEqual(store["port"], 8765)
            self.assertEqual(store["tokenDigest"], codec.token_digest("old-token"))
            self.assertFalse(store["tokenStored"])
            self.assertNotIn("old-token", path.read_text())

    def test_migration_failure_leaves_original_bytes(self):
        broken = {
            "not-json": b"{ broken json",
            "unknown-field": json.dumps({"version": 1, "url": "ws://h:1/ws", "x": 1}).encode(),
            "bad-url": json.dumps({"version": 1, "url": "http://h:1/ws"}).encode(),
            "bad-type": json.dumps({"version": 1, "url": "ws://h:1/ws", "token": 5}).encode(),
        }
        for name, blob in broken.items():
            with self.subTest(name=name), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "endpoint.json"
                path.write_bytes(blob)
                with self.assertRaises(codec.MigrationError):
                    codec.migrate_legacy_store(path)
                self.assertEqual(path.read_bytes(), blob)
                self.assertFalse(Path(str(path) + ".v1.bak").exists())

    def test_already_migrated_store_is_untouched(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "endpoint.json"
            path.write_text(json.dumps({"version": 2, "host": "h"}), encoding="utf-8")
            outcome = codec.migrate_legacy_store(path)
            self.assertFalse(outcome["migrated"])
            self.assertEqual(json.loads(path.read_text()), {"version": 2, "host": "h"})

    def test_service_migrates_on_first_load(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "endpoint.json"
            path.write_text(json.dumps(self.LEGACY), encoding="utf-8")
            service = link_page.LinkPageService(path, probe=lambda e, t: "93.184.216.34")
            state = service.state()
            self.assertIsNone(state["migration_error"])
            self.assertEqual(state["endpoint"]["version"], 2)

    def test_service_reports_migration_error_but_stays_usable(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "endpoint.json"
            path.write_text("{ broken", encoding="utf-8")
            service = link_page.LinkPageService(path, probe=lambda e, t: "93.184.216.34")
            self.assertIn("旧配置", service.state()["migration_error"])
            status, data = service.generate({"host": "mc.example.com", "port": "8765"})
            self.assertEqual(status, 200)
            self.assertTrue(data["ok"])


class PageServiceTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "endpoint.json"
        self.service = link_page.LinkPageService(
            self.path, probe=lambda endpoint, timeout: "93.184.216.34")

    def test_generate_then_import_round_trip(self):
        status, data = self.service.generate({
            "serverId": "survival-2", "serverName": "生存二服",
            "host": "mc.example.com", "port": "25565", "path": "/ws",
            "proto": "2", "token": "abc", "passphrase": "pw"})
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertTrue(data["reachability"]["available"])

        status, imported = self.service.import_code(
            {"code": data["code"], "passphrase": "pw"})
        self.assertEqual(status, 200)
        self.assertTrue(imported["ok"])
        store = json.loads(self.path.read_text())
        self.assertEqual(store["host"], "mc.example.com")
        self.assertEqual(store["port"], 25565)
        self.assertEqual(store["tokenDigest"], codec.token_digest("abc"))
        self.assertEqual(store["version"], 2)

    def test_import_reports_classified_errors(self):
        status, data = self.service.import_code({"code": "nope"})
        self.assertEqual(status, 400)
        self.assertEqual(data["kind"], "format")
        code = codec.encode(FULL, "pw")
        status, data = self.service.import_code({"code": code})
        self.assertEqual(status, 400)
        self.assertEqual(data["kind"], "passphrase_required")
        status, data = self.service.import_code({"code": code, "passphrase": "bad"})
        self.assertEqual(data["kind"], "key_mismatch")

    def test_import_does_not_write_on_error(self):
        self.service.import_code({"code": "nope"})
        self.assertFalse(self.path.exists())

    def test_generate_rejects_bad_port(self):
        status, data = self.service.generate({"host": "h", "port": "99999"})
        self.assertEqual(status, 400)
        self.assertFalse(data["ok"])
        self.assertNotIn("code", data)

    def test_quick_mode_with_a_digest_warns_that_the_code_is_unencrypted(self):
        """The decision the page used to leave in docs only: quick = plaintext.

        A code generated without a passphrase is decryptable by anyone holding
        it (the salt is in the code). When it also carries a token digest, the
        recipient learns which token the server accepts. The warning has to be
        in the response, not only in the documentation.
        """
        status, data = self.service.generate({
            "host": "mc.example.com", "port": "8765", "token": "abc"})
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertIs(True, data["unencrypted"])
        self.assertIs(True, data["unencrypted_warning"] is not None)
        self.assertIn("未加密", data["unencrypted_warning"])
        self.assertIn("token", data["unencrypted_warning"])
        self.assertIn("请勿公开分享", data["unencrypted_warning"])

    def test_quick_mode_without_a_token_still_warns_but_not_about_the_digest(self):
        status, data = self.service.generate({"host": "mc.example.com", "port": "8765"})
        self.assertTrue(data["unencrypted"])
        self.assertIsNotNone(data["unencrypted_warning"])
        self.assertIn("未加密", data["unencrypted_warning"])

    def test_passphrase_mode_reports_no_unencrypted_warning(self):
        status, data = self.service.generate({
            "host": "mc.example.com", "port": "8765", "token": "abc", "passphrase": "pw"})
        self.assertEqual(status, 200)
        self.assertIs(False, data["unencrypted"])
        self.assertIsNone(data["unencrypted_warning"])
        # The generated code really needs the passphrase.
        with self.assertRaises(codec.LinkCodeError) as raised:
            codec.decode(data["code"])
        self.assertEqual(raised.exception.kind, "passphrase_required")

    def test_the_page_renders_the_warning_element(self):
        """The static page must have somewhere to show it, or the field is lost."""
        html = (link_page.STATIC_ROOT / "index.html").read_text(encoding="utf-8")
        self.assertIn('id="unencrypted-warning"', html)
        script = (link_page.STATIC_ROOT / "app.js").read_text(encoding="utf-8")
        self.assertIn("data.unencrypted_warning", script)
        self.assertIn("unencrypted", script)
        style = (link_page.STATIC_ROOT / "style.css").read_text(encoding="utf-8")
        self.assertIn(".warn.unencrypted", style)


class EmbeddedRouteTest(unittest.TestCase):
    """静态锁定 AstrBot 内嵌视图的注册约定，不依赖 AstrBot 运行时。

    AstrBot 4.30 的约定（`astrbot/dashboard/services/plugin_page_service.py`、
    `dashboard/api/plugins.py`、`dashboard/plugin_page_bridge.js`）：

    * 页面根目录是插件根下的 ``views`` 或 ``pages``，入口固定 ``index.html``；
    * 视图内容挂在 ``/api/v1/plugins/<plugin>/views/<view>/_t/<token>/``；
    * 视图里的 ``bridge.apiGet("link/api/state")`` 会被拼成
      ``/api/v1/plugins/extensions/<plugin>/link/api/state``，再按
      ``register_web_api`` 注册的完整路由做正则全匹配。
    """

    MAIN = Path(__file__).resolve().parents[1] / "main.py"
    APP_JS = Path(__file__).resolve().parents[1] / "views" / "link" / "app.js"
    PLUGIN = "astrbot_plugin_mineastr"
    PREFIX = f"/{PLUGIN}/link"

    def setUp(self):
        source = self.MAIN.read_text(encoding="utf-8")
        block = source.split("def _register_link_web", 1)[1].split("\n    def ", 1)[0]
        self.link_block = block
        self.routes = sorted(set(
            re.findall(r'register_api\(\s*prefix(?:\s*\+\s*"([^"]+)")?', block)))
        self.js = self.APP_JS.read_text(encoding="utf-8")

    def test_registered_routes_match_the_documented_prefix(self):
        self.assertIn('prefix = "' + self.PREFIX + '"', self.link_block)
        self.assertEqual(
            sorted(["", "/api/state", "/api/generate", "/api/import"]),
            self.routes,
        )

    def test_every_bridge_endpoint_has_a_registered_route(self):
        # 前端调用的 'link/api/xxx' 必须能落到注册的 "<prefix>/api/xxx"。
        # state 是字面量；generate/import 走 `'link/api' + path` 拼接。
        literal = set(re.findall(r"bridge\.apiGet\('link(/api/[a-z]+)'", self.js))
        dynamic = re.findall(r"bridge\.api(?:Get|Post)\('(link/api)'\s*\+", self.js)
        self.assertEqual({'/api/state'}, literal)
        self.assertEqual(['link/api', 'link/api'], dynamic)
        # 拼接口径下调用方传的是 '/generate'、'/import'；state 走字面量分支。
        paths = set(re.findall(r"api\('(/[a-z]+)'", self.js))
        self.assertEqual({'/generate', '/import'}, paths)
        endpoints = literal | {'/api' + path for path in paths}
        for endpoint in endpoints:
            self.assertIn(endpoint, self.routes)

    def test_routes_have_no_trailing_slash_and_no_angle_brackets(self):
        for suffix in self.routes:
            self.assertFalse(suffix.endswith("/"), suffix)
            self.assertNotIn("<", suffix)
        # AstrBot 的匹配是 re.fullmatch，前缀里出现 `//` 会永远匹配不上。
        self.assertNotIn("//", self.link_block)

    def test_view_entry_exists_where_astrbot_discovers_it(self):
        # discover_plugin_pages 只认 `views/<name>/index.html`。
        self.assertTrue((self.MAIN.parent / "views" / "link" / "index.html").is_file())

    def test_routes_resolve_under_astrbot_extension_matching(self):
        """复刻 AstrBot 4.30 的 `_plugin_api_route_pattern` + re.fullmatch。

        视图里的 endpoint 是相对的（`link/api/state`），bridge 会拼成
        `/api/v1/plugins/extensions/<plugin>/link/api/state`；FastAPI 把
        `/api/v1/plugins/extensions/` 剥掉后，剩下 `<plugin>/link/api/state`
        交给注册表做正则全匹配。这里验证正反两种情况。
        """
        routes = [
            (self.PREFIX, "state", ["GET"]),
            (self.PREFIX + "/api/state", "state", ["GET"]),
            (self.PREFIX + "/api/generate", "generate", ["POST"]),
            (self.PREFIX + "/api/import", "import", ["POST"]),
        ]

        def matches(subpath, method):
            request_path = "/" + subpath.lstrip("/")
            for route, handler, methods in routes:
                if method.upper() not in [item.upper() for item in methods]:
                    continue
                if re.fullmatch(_route_pattern(route), request_path):
                    return handler
            return None

        base = self.PLUGIN + "/link"
        self.assertEqual("state", matches(base + "/api/state", "GET"))
        self.assertEqual("generate", matches(base + "/api/generate", "POST"))
        self.assertEqual("import", matches(base + "/api/import", "POST"))
        # 方法不符或路径未注册都必须落空，否则 bridge 会拿到一份错响应。
        self.assertIsNone(matches(base + "/api/state", "POST"))
        self.assertIsNone(matches(base + "/api/nope", "GET"))
        # 结尾斜杠不会被 fullmatch 命中，这是 `test_routes_have_no_trailing_slash...` 的运行时证据。
        self.assertIsNone(matches(base + "/api/state/", "GET"))


def _route_pattern(route: str) -> str:
    """AstrBot 4.30 `_plugin_api_route_pattern` 的等价实现（无 FastAPI 依赖）。"""
    normalized = route if route.startswith("/") else "/" + route
    chunks, pos = [], 0
    for match in re.finditer(r"<(?:(path):)?([A-Za-z_][A-Za-z0-9_]*)>", normalized):
        chunks.append(re.escape(normalized[pos:match.start()]))
        name = match.group(2)
        chunks.append(f"(?P<{name}>.*)" if match.group(1) else f"(?P<{name}>[^/]+)")
        pos = match.end()
    chunks.append(re.escape(normalized[pos:]))
    return "".join(chunks)


if __name__ == "__main__":
    unittest.main()
