import importlib.util
from pathlib import Path
import sys
import types
import unittest


def _load_adapter_module():
    package_name = "mineastr_adapter_testpkg"
    package = types.ModuleType(package_name)
    package.__path__ = []
    sys.modules[package_name] = package

    api = sys.modules.setdefault("astrbot.api", types.ModuleType("astrbot.api"))
    api.logger = types.SimpleNamespace(
        debug=lambda *_a, **_k: None,
        info=lambda *_a, **_k: None,
        warning=lambda *_a, **_k: None,
    )

    event_module = types.ModuleType("astrbot.api.event")

    class AstrMessageEvent:
        def __init__(self, message_str, message_obj, platform_meta, session_id):
            self.message_str = message_str
            self.message_obj = message_obj

        async def send(self, _message):
            return None

    event_module.AstrMessageEvent = AstrMessageEvent
    event_module.MessageChain = list
    sys.modules["astrbot.api.event"] = event_module

    components = types.ModuleType("astrbot.api.message_components")

    class Plain:
        def __init__(self, text):
            self.text = text

    components.Plain = Plain
    sys.modules["astrbot.api.message_components"] = components

    platform_module = types.ModuleType("astrbot.api.platform")

    class AstrBotMessage:
        def __init__(self):
            self.group = types.SimpleNamespace(group_name="")

    class MessageMember:
        def __init__(self, user_id, nickname):
            self.user_id = user_id
            self.nickname = nickname

    class MessageType:
        GROUP_MESSAGE = "group"

    class Platform:
        def __init__(self, *_args):
            pass

    class PlatformMetadata:
        def __init__(self, **kwargs):
            self.__dict__.update(kwargs)

    platform_module.AstrBotMessage = AstrBotMessage
    platform_module.MessageMember = MessageMember
    platform_module.MessageType = MessageType
    platform_module.Platform = Platform
    platform_module.PlatformMetadata = PlatformMetadata
    platform_module.register_platform_adapter = lambda *_a, **_k: lambda value: value
    sys.modules["astrbot.api.platform"] = platform_module

    session_module = types.ModuleType("astrbot.core.platform.message_session")
    session_module.MessageSesion = object
    sys.modules["astrbot.core.platform.message_session"] = session_module

    coordinator = types.SimpleNamespace(server_events=[], region_chats=[])

    async def receive_server_event(payload, content):
        coordinator.server_events.append((payload, content))

    async def receive_region_chat(*args):
        coordinator.region_chats.append(args)

    coordinator.receive_server_event = receive_server_event
    coordinator.receive_region_chat = receive_region_chat
    knowledge_module = types.ModuleType(f"{package_name}.knowledge")
    knowledge_module.get_knowledge_coordinator = lambda: coordinator
    sys.modules[f"{package_name}.knowledge"] = knowledge_module

    path = Path(__file__).resolve().parents[1] / "minecraft_adapter.py"
    spec = importlib.util.spec_from_file_location(f"{package_name}.minecraft_adapter", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module, coordinator


ADAPTER, COORDINATOR = _load_adapter_module()


class MinecraftAdapterEventTests(unittest.IsolatedAsyncioTestCase):
    async def test_agent_commands_require_a_unique_target(self):
        from unittest.mock import AsyncMock
        manager = ADAPTER.MinecraftConnectionManager("bot", 100)
        class Socket:
            closed = False
        first, second, duplicate = Socket(), Socket(), Socket()
        await manager.register(first, {"server_id": "managed"})
        await manager.register(second, {"server_id": "outside"})
        manager._query_ws = AsyncMock(return_value={"ok": True})
        for operation in ("agent_task", "agent_status", "agent_cancel"):
            with self.assertRaisesRegex(RuntimeError, "指定"):
                await manager.query(operation)
        manager._query_ws.assert_not_awaited()
        await manager.query("agent_cancel", "outside", {"approved_by_admin": True})
        self.assertIs(second, manager._query_ws.await_args.args[0])
        await manager.register(duplicate, {"server_id": "outside"})
        with self.assertRaisesRegex(RuntimeError, "多个连接"):
            await manager.query("agent_task", "outside")
        self.assertEqual(1, manager._query_ws.await_count)

    def setUp(self):
        COORDINATOR.server_events.clear()
        COORDINATOR.region_chats.clear()
        self.adapter = object.__new__(ADAPTER.MinecraftPlatformAdapter)
        self.adapter.max_message_length = 1000
        self.adapter.server_event_push_enabled = True
        self.adapter.group_id = "minecraft"
        self.adapter.group_name = "Minecraft"
        self.adapter.bot_id = "astrbot"
        self.adapter.bot_display_name = "AstrBot"
        self.adapter.mention_aliases = set()
        self.adapter.connection_manager = object()
        self.events = []
        self.adapter.commit_event = self.events.append

    async def test_local_pairing_is_loopback_only_single_use_and_expires(self):
        from unittest.mock import patch
        self.adapter.host = "0.0.0.0"
        self.adapter.token = "example"
        with self.assertRaises(ValueError):
            self.adapter.issue_local_link("code")
        self.adapter.host = "127.0.0.1"
        self.adapter.issue_local_link("code")
        self.assertFalse(self.adapter.consume_local_link("code", "192.168.1.2"))
        self.assertFalse(self.adapter.consume_local_link("wrong", "127.0.0.1"))
        self.assertTrue(self.adapter.consume_local_link("code", "127.0.0.1"))
        self.assertFalse(self.adapter.consume_local_link("code", "127.0.0.1"))
        with patch.object(ADAPTER.time, "monotonic", return_value=0):
            self.adapter.issue_local_link("another")
        with patch.object(ADAPTER.time, "monotonic", return_value=121):
            self.assertFalse(self.adapter.consume_local_link("another", "127.0.0.1"))

    async def test_loopback_pairing_probe_chat_and_reconnect(self):
        import asyncio
        import tempfile
        from aiohttp.test_utils import TestClient, TestServer
        from views.link.link_page import LinkPageService

        adapter = self.adapter
        adapter.host = "127.0.0.1"
        adapter.token = "local-test-credential"
        adapter.websocket_max_message_bytes = 65536
        adapter.connection_manager = ADAPTER.MinecraftConnectionManager("bot", 100)
        app = ADAPTER.web.Application()
        app.router.add_get("/ws", adapter._handle_websocket)
        async with TestClient(TestServer(app, host=adapter.host)) as client:
            with tempfile.TemporaryDirectory() as tmp:
                service = LinkPageService(Path(tmp) / "links.json", protocol=1)
                status, data = await asyncio.to_thread(service.generate, dict(
                    host=adapter.host, port=client.port, token=adapter.token, serverName="Loopback"))
            self.assertEqual(200, status)
            self.assertNotIn(adapter.token, str(data))
            adapter.issue_local_link(data["code"])
            ticket = {"X-MineAstr-Link": data["code"]}
            async with client.get("/ws", headers=ticket) as response:
                self.assertEqual(200, response.status)
                self.assertEqual("no-store", response.headers["Cache-Control"])
                credential = await response.text()
                self.assertEqual(adapter.token, credential)
            async with client.get("/ws", headers=ticket) as replay:
                self.assertEqual(401, replay.status)
            auth = {"Authorization": "Bearer " + credential}
            probe = {"X-MineAstr-Probe": "1"}
            async with client.get("/ws", headers=probe) as denied:
                self.assertEqual(401, denied.status)
            async with client.get("/ws", headers={**auth, **probe}) as version:
                self.assertEqual("1", await version.text())
                self.assertEqual("no-store", version.headers["Cache-Control"])
            self.assertEqual(0, adapter.connection_manager.connected_count)
            for n in (1, 2):
                async with client.ws_connect("/ws", headers=auth) as ws:
                    await ws.send_json({"type": "hello", "protocol": 1, "server_id": "local"})
                    self.assertEqual("configuration", (await ws.receive_json(timeout=2))["type"])
                    self.assertEqual(1, adapter.connection_manager.connected_count)
                    await ws.send_json({"type": "chat", "content": f"hello {n}", "player_name": "Alex",
                                        "player_uuid": "alex", "server_id": "local"})
                    # Pong is a barrier for processing the preceding chat frame.
                    await ws.send_json({"type": "ping", "time_ms": n})
                    self.assertEqual({"type": "pong", "time_ms": n}, await ws.receive_json(timeout=2))
                self.assertEqual(n, len(self.events))
                self.assertIn(f"hello {n}", self.events[-1].message_str)

    async def test_agent_chat_echo_does_not_become_user_event(self):
        await self.adapter._handle_chat({"content": "internal", "source": "mineastr_agent"})
        self.assertEqual(self.events, [])

    def test_plugin_operational_config_reaches_adapter_created_later(self):
        ADAPTER.configure_plugin_operational_settings({
            "knowledge_embedding_provider_id": "embedding-provider",
            "agent_require_admin_approval": True,
        })
        try:
            adapter = ADAPTER.MinecraftPlatformAdapter({}, {}, None)
            self.assertEqual("embedding-provider", adapter.knowledge_embedding_provider_id)
            self.assertTrue(adapter.agent_require_admin_approval)
        finally:
            ADAPTER.configure_plugin_operational_settings({})

    async def test_hello_sends_runtime_bot_display_name_to_server(self):
        sent = []

        class ConnectionManager:
            async def register(self, _ws, _payload):
                return None

            async def send_error(self, _ws, message):
                sent.append({"type": "error", "message": message})

        class WebSocket:
            async def send_json(self, payload):
                sent.append(payload)

        self.adapter.connection_manager = ConnectionManager()
        self.adapter.bot_display_name = "Aria"

        await self.adapter._handle_hello(WebSocket(), {
            "protocol": ADAPTER.PROTOCOL_VERSION,
            "server_id": "minecraft",
            "server_name": "MFMC",
        })

        self.assertEqual("configuration", sent[0]["type"])
        self.assertEqual("Aria", sent[0]["bot_display_name"])

    async def test_server_event_uses_server_identity_and_skips_region_chat(self):
        payload = {
            "type": "chat",
            "message_kind": "server_event",
            "event_type": "player_death",
            "message_id": "event-1",
            "server_id": "minecraft",
            "server_name": "MFMC",
            "player_uuid": "private-uuid",
            "player_name": "Alex",
            "content": "Alex fell from a high place",
        }

        await self.adapter._handle_chat(payload)

        self.assertEqual(1, len(COORDINATOR.server_events))
        self.assertEqual([], COORDINATOR.region_chats)
        message = self.events[0].message_obj
        self.assertEqual("mineastr-server:minecraft", message.sender.user_id)
        self.assertEqual("MFMC", message.sender.nickname)
        self.assertEqual("Alex", message.raw_message["player_name"])

    async def test_server_event_master_switch_drops_event(self):
        self.adapter.server_event_push_enabled = False

        await self.adapter._handle_chat({
            "message_kind": "server_event",
            "event_type": "player_join",
            "content": "Alex 加入了服务器。",
        })

        self.assertEqual([], COORDINATOR.server_events)
        self.assertEqual([], self.events)

    async def test_agent_task_is_typed_and_carries_admin_approval(self):
        calls = []

        class Manager:
            async def query(self, query, server_id, params=None, timeout=0):
                calls.append((query, server_id, params, timeout))
                return {"ok": True}

        self.adapter.connection_manager = Manager()
        self.adapter.agent_actions_enabled = True

        result = await self.adapter.submit_agent_task(
            "server-a", "goto", {"x": 1, "y": 64, "z": 2}, "task-1", True,
            {"requester_id": "player-1", "requester_name": "Alex"},
        )

        self.assertTrue(result["ok"])
        self.assertEqual("agent_task", calls[0][0])
        self.assertEqual("task-1", calls[0][2]["task_id"])
        self.assertTrue(calls[0][2]["approved_by_admin"])
        self.assertEqual("player-1", calls[0][2]["requester_id"])
        self.assertEqual("Alex", calls[0][2]["requester_name"])

    async def test_worldmind_queries_are_typed_and_irreversible_confirmation_is_forwarded(self):
        calls = []

        class Manager:
            async def query(self, query, server_id, params=None, timeout=0):
                calls.append((query, server_id, params, timeout))
                return {"ok": True}

        self.adapter.connection_manager = Manager()
        self.adapter.agent_actions_enabled = True
        await self.adapter.query_worldmind_manifest("server-a")
        await self.adapter.query_worldmind_page("server-a", "snap-1", "nodes", 0, 25)
        await self.adapter.manage_skill_trace("server-a", "start", "Alex", "开机器")
        await self.adapter.submit_agent_task(
            "server-a", "dig_block", {"x": 1, "y": 64, "z": 2},
            confirmed_irreversible=True,
        )

        self.assertEqual(["worldmind_manifest", "worldmind_page", "skill_trace_start", "agent_task"],
                         [call[0] for call in calls])
        self.assertEqual("snap-1", calls[1][2]["snapshot_id"])
        self.assertTrue(calls[3][2]["confirmed_irreversible"])

    async def test_agent_master_switch_blocks_mutation_but_not_observation(self):
        calls = []

        class Manager:
            async def query(self, query, server_id, params=None, timeout=0):
                calls.append(query)
                return {"ok": True}

        self.adapter.connection_manager = Manager()
        self.adapter.agent_actions_enabled = False
        self.adapter.agent_observation_distance = 8

        with self.assertRaises(RuntimeError):
            await self.adapter.submit_agent_task(None, "eat", {})
        observed = await self.adapter.observe_agent(None, 99)
        self.assertTrue(observed["ok"])
        self.assertEqual(["agent_observe"], calls)

    async def test_agent_status_poll_cannot_outlive_completion_budget(self):
        import asyncio
        from unittest.mock import AsyncMock

        cancelled = asyncio.Event()

        async def slow_status(_server_id):
            try:
                await asyncio.sleep(10)
            finally:
                cancelled.set()

        self.adapter.query_agent_status = AsyncMock(side_effect=slow_status)
        reply = await asyncio.wait_for(
            self.adapter._wait_for_agent_task("server", {"ok": True, "data": {}}, "id", 0.025),
            timeout=0.5,
        )
        self.assertTrue(cancelled.is_set())
        self.assertTrue(reply["data"]["pending"])
        self.assertIn("可能仍在执行", reply["data"]["error"])
        self.adapter.query_agent_status.assert_awaited_once_with("server")

    async def test_query_timing_separates_dispatch_receipt_and_timeout(self):
        import asyncio
        import json
        from unittest.mock import patch

        manager = ADAPTER.MinecraftConnectionManager("AstrBot", 1000)

        class Socket:
            closed = False
            respond = True

            async def send_str(self, text):
                if self.respond:
                    data = json.loads(text)
                    await manager.resolve_query({"message_id": data["message_id"], "ok": True})

        ws = Socket()
        with patch.object(ADAPTER.logger, "debug") as debug:
            self.assertTrue((await manager._query_ws(ws, "agent_status", timeout=0.1))["ok"])
            ws.respond = False
            with self.assertRaises(asyncio.TimeoutError):
                await manager._query_ws(ws, "agent_status", timeout=0.001)
        records = [entry.args[0] % entry.args[1:] for entry in debug.call_args_list]
        self.assertEqual(2, sum("stage=query_dispatch" in row for row in records))
        self.assertEqual(1, sum("stage=query_receipt" in row for row in records))
        self.assertEqual(1, sum("stage=query_total" in row and "outcome=timeout" in row for row in records))
        self.assertFalse(manager._pending_queries)

    async def test_companion_and_event_queries_use_typed_protocol(self):
        calls = []

        class Manager:
            async def query(self, query, server_id, params=None, timeout=0):
                calls.append((query, server_id, params, timeout))
                return {"ok": True}

        self.adapter.connection_manager = Manager()
        self.adapter.agent_companion_linger_seconds = 600
        await self.adapter.manage_agent_companion(
            "server-a", "start", focus_player="Alex", goal="explore"
        )
        await self.adapter.query_agent_events("server-a", 7, 24)

        self.assertEqual("agent_companion", calls[0][0])
        self.assertEqual(600, calls[0][2]["linger_seconds"])
        self.assertEqual("agent_events", calls[1][0])
        self.assertEqual(7, calls[1][2]["since_sequence"])

    def test_furnace_process_wait_budget_includes_requested_timeout(self):
        self.assertEqual(
            230.0,
            self.adapter._agent_task_wait_seconds("furnace_process", {"timeout_seconds": 200}),
        )

    def test_farm_tend_wait_budget_scales_with_bounded_crop_count(self):
        self.assertEqual(
            464.0,
            self.adapter._agent_task_wait_seconds(
                "farm_tend", {"max_count": 32, "pickup_timeout_seconds": 20}
            ),
        )
        self.assertEqual(
            948.0,
            self.adapter._agent_task_wait_seconds(
                "farm_tend", {"max_count": 99, "pickup_timeout_seconds": 120}
            ),
        )

    def test_collect_items_wait_budget_is_bounded(self):
        self.assertEqual(
            180.0,
            self.adapter._agent_task_wait_seconds(
                "collect_items", {"timeout_seconds": 999}
            ),
        )

    async def test_agent_task_waits_for_terminal_state_instead_of_treating_acceptance_as_completion(self):
        calls = []
        status_calls = 0

        class Manager:
            async def query(self, query, server_id, params=None, timeout=0):
                nonlocal status_calls
                calls.append((query, server_id, params, timeout))
                if query == "agent_task":
                    return {
                        "ok": True,
                        "data": {
                            "ok": True,
                            "accepted": True,
                            "task": {"task_id": "move-1", "state": "waiting_for_connection"},
                        },
                    }
                status_calls += 1
                return {
                    "ok": True,
                    "data": {
                        "agent": {
                            "active_task": {
                                "task_id": "move-1" if status_calls == 1 else "newer-task",
                                "state": "running",
                            },
                            "recent_tasks": [] if status_calls == 1 else [{
                                "task_id": "move-1",
                                "state": "completed",
                                "message": "任务完成",
                                "data": {"position": {"x": 10, "y": 64, "z": 20}},
                            }],
                        }
                    },
                }

        self.adapter.connection_manager = Manager()
        self.adapter.agent_actions_enabled = True

        original_poll_seconds = ADAPTER.AGENT_TASK_POLL_SECONDS
        ADAPTER.AGENT_TASK_POLL_SECONDS = 0
        try:
            result = await self.adapter.submit_agent_task(
                "server-a", "goto", {"x": 10, "y": 64, "z": 20}, "move-1"
            )
        finally:
            ADAPTER.AGENT_TASK_POLL_SECONDS = original_poll_seconds

        self.assertTrue(result["ok"])
        self.assertTrue(result["data"]["completed"])
        self.assertTrue(result["data"]["waited_for_completion"])
        self.assertEqual("single_agent_action", result["data"]["completion_scope"])
        self.assertEqual("completed", result["data"]["task"]["state"])
        self.assertEqual(["agent_task", "agent_status", "agent_status"], [call[0] for call in calls])

    async def test_agent_task_returns_terminal_failure_to_the_model(self):
        class Manager:
            async def query(self, query, _server_id, params=None, timeout=0):
                if query == "agent_task":
                    return {"ok": True, "accepted": True,
                            "task": {"task_id": "move-2", "state": "running"}}
                return {"ok": True, "agent": {"active_task": {
                    "task_id": "move-2", "state": "failed", "message": "目标不可达"
                }}}

        self.adapter.connection_manager = Manager()
        self.adapter.agent_actions_enabled = True

        result = await self.adapter.submit_agent_task(
            None, "goto", {"x": 1, "y": 2, "z": 3}, "move-2"
        )

        self.assertFalse(result["ok"])
        self.assertFalse(result["completed"])
        self.assertEqual("目标不可达", result["error"])

    async def test_agent_task_keeps_waiting_while_survival_navigation_is_suspended(self):
        status_calls = 0

        class Manager:
            async def query(self, query, _server_id, params=None, timeout=0):
                nonlocal status_calls
                if query == "agent_task":
                    return {"ok": True, "task": {
                        "task_id": "move-survival", "state": "running"
                    }}
                status_calls += 1
                state = "suspended" if status_calls == 1 else "completed"
                task = {"task_id": "move-survival", "state": state}
                return {"ok": True, "agent": {
                    "active_task": task if state == "suspended" else None,
                    "recent_tasks": [] if state == "suspended" else [task],
                }}

        self.adapter.connection_manager = Manager()
        self.adapter.agent_actions_enabled = True
        original_poll_seconds = ADAPTER.AGENT_TASK_POLL_SECONDS
        ADAPTER.AGENT_TASK_POLL_SECONDS = 0
        try:
            result = await self.adapter.submit_agent_task(
                None, "goto", {"x": 4, "y": 5, "z": 6}, "move-survival"
            )
        finally:
            ADAPTER.AGENT_TASK_POLL_SECONDS = original_poll_seconds

        self.assertTrue(result["ok"])
        self.assertTrue(result["completed"])
        self.assertEqual(2, status_calls)

    async def test_agent_task_never_reports_success_when_status_becomes_unavailable(self):
        class Manager:
            async def query(self, query, _server_id, params=None, timeout=0):
                if query == "agent_task":
                    return {"ok": True, "accepted": True,
                            "task": {"task_id": "move-3", "state": "running"}}
                raise RuntimeError("status link unavailable")

        self.adapter.connection_manager = Manager()
        self.adapter.agent_actions_enabled = True
        original_poll_seconds = ADAPTER.AGENT_TASK_POLL_SECONDS
        ADAPTER.AGENT_TASK_POLL_SECONDS = 0
        try:
            result = await self.adapter.submit_agent_task(
                None, "goto", {"x": 4, "y": 5, "z": 6}, "move-3"
            )
        finally:
            ADAPTER.AGENT_TASK_POLL_SECONDS = original_poll_seconds

        self.assertFalse(result["ok"])
        self.assertTrue(result["pending"])
        self.assertTrue(result["status_unavailable"])
        self.assertIn("status link unavailable", result["error"])

    async def test_hot_reload_adopts_pre_shared_live_connection_manager(self):
        managers = ADAPTER._runtime_connection_managers()
        managers.clear()
        original = ADAPTER.MinecraftPlatformAdapter({}, {}, None)
        websocket = object()
        await original.connection_manager.register(websocket, {
            "server_id": "minecraft",
            "server_name": "MFMC",
            "mod_version": "0.9.0",
            "minecraft_version": "1.21.1",
            "query_capabilities": ["knowledge_manifest", "knowledge_page"],
        })

        # Simulate upgrading from 0.9.0, which had no process-wide registry.
        managers.clear()
        replacement = ADAPTER.MinecraftPlatformAdapter({}, {}, None)

        self.assertIs(original.connection_manager, replacement.connection_manager)
        status = await replacement.local_status()
        self.assertEqual(1, status["connected_count"])
        self.assertEqual("minecraft", status["servers"][0]["server_id"])
        self.assertTrue(status["shared_connection_state"])

        await replacement.connection_manager.unregister(websocket)
        ADAPTER._runtime_connection_managers().clear()

    async def test_plugin_reload_selects_adapter_with_live_connection(self):
        ADAPTER._runtime_connection_managers().clear()
        active = ADAPTER.MinecraftPlatformAdapter({}, {}, None)
        websocket = object()
        await active.connection_manager.register(websocket, {
            "server_id": "minecraft",
            "query_capabilities": ["knowledge_manifest", "knowledge_page"],
        })
        preferred = object.__new__(ADAPTER.MinecraftPlatformAdapter)
        preferred.host, preferred.port, preferred.path = active.host, active.port, active.path
        preferred.connection_manager = ADAPTER.MinecraftConnectionManager("AstrBot", 2000)

        selected = ADAPTER.select_live_platform_adapter(preferred)

        self.assertIs(active, selected)
        await active.connection_manager.unregister(websocket)
        ADAPTER._runtime_connection_managers().clear()


if __name__ == "__main__":
    unittest.main()
