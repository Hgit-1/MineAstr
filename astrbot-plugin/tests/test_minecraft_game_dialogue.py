import asyncio
import importlib
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from test_main_helpers import MAIN

import test_minecraft_adapter as adapter_tests

ADAPTER = adapter_tests.ADAPTER


package = ADAPTER.__package__
sys.modules[package].__path__ = [str(Path(__file__).resolve().parents[1])]
Lane = importlib.import_module(f"{package}.game_dialogue").GameDialogueLane


class GameDialogueTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.now = 1000
        self.provider = SimpleNamespace(text_chat=AsyncMock(return_value="等等我就来。"))
        self.context = SimpleNamespace(
            get_provider_by_id=Mock(return_value=self.provider),
            llm_generate=AsyncMock(side_effect=AssertionError("entered main model")),
        )
        self.lane = Lane(self.context, {
            "game_dialogue_provider_id": "light-game",
            "game_dialogue_players": "world:alice,world:bob,elsewhere:alice",
        }, clock=lambda: self.now)

    async def asyncTearDown(self):
        ADAPTER.bind_game_dialogue(self.lane, clear=True)
        await self.lane.close()

    async def drain(self):
        for task in list(self.lane.pending.values()):
            await task

    async def test_provider_and_history_are_isolated_by_player_and_server(self):
        reply = AsyncMock(return_value=True)
        self.lane.submit("world", "alice", "SECRET-A", reply)
        self.lane.submit("world", "unknown", "not authorized", reply)
        self.lane.submit("world", "alice", "busy", reply)
        await self.drain()
        self.now += 4
        self.lane.submit("world", "alice", "again", reply)
        self.lane.submit("world", "bob", "other player", reply)
        self.lane.submit("elsewhere", "alice", "other server", reply)
        await self.drain()
        self.assertEqual(4, reply.await_count)
        prompts = [call.kwargs["prompt"] for call in self.provider.text_chat.await_args_list]
        self.assertIn("SECRET-A", next(p for p in prompts if '"again"' in p))
        self.assertNotIn("SECRET-A", next(p for p in prompts if '"other player"' in p))
        self.assertNotIn("SECRET-A", next(p for p in prompts if '"other server"' in p))
        self.assertTrue(all(call.kwargs["contexts"] == [] and "tools" not in call.kwargs
                            for call in self.provider.text_chat.await_args_list))
        self.assertTrue(all(call.args == ("light-game",) for call in self.context.get_provider_by_id.call_args_list))
        self.context.llm_generate.assert_not_called()

    async def test_failures_do_not_fall_back_or_create_history(self):
        reply = AsyncMock(return_value=True)
        self.provider.text_chat.side_effect = RuntimeError("example")
        self.lane.submit("world", "alice", "failed", reply)
        await self.drain()
        self.assertEqual((), self.lane.recent[("world", "alice")][1])
        self.context.llm_generate.assert_not_called()
        reply.assert_not_called()

    async def test_adapter_routing_does_not_commit_dedicated_chat_and_replies_to_origin(self):
        fixture = adapter_tests.MinecraftAdapterEventTests()
        fixture.setUp()
        adapter = fixture.adapter
        manager = ADAPTER.MinecraftConnectionManager("AstrBot", 1000)
        adapter.connection_manager = manager
        origin = SimpleNamespace(closed=False, send_str=AsyncMock())
        neighbor = SimpleNamespace(closed=False, send_str=AsyncMock())
        # Plain instances are hashable like aiohttp sockets.
        class Socket:
            def __init__(self, data):
                self.__dict__.update(vars(data))
        origin, neighbor = Socket(origin), Socket(neighbor)
        await manager.register(origin, {"server_id": "world"})
        await manager.register(neighbor, {"server_id": "elsewhere"})
        ADAPTER.bind_game_dialogue(self.lane)
        payload = {"server_id": "world", "player_uuid": "alice", "player_name": "Alice"}
        await adapter._handle_chat({**payload, "content": "@AstrBot 聊 你在哪"}, socket=origin)
        await self.drain()
        self.assertEqual([], fixture.events)
        self.assertEqual("等等我就来。", json.loads(origin.send_str.await_args.args[0])["content"])
        neighbor.send_str.assert_not_called()
        await adapter._handle_chat({**payload, "content": "@AstrBot 聊 不可串服"}, socket=neighbor)
        await adapter._handle_chat({**payload, "player_uuid": "unknown", "content": "@AstrBot 聊 禁止回退"},
                                   socket=origin)
        await adapter._handle_chat({**payload, "content": "@AstrBot ST 来洞口"}, socket=origin)
        await self.drain()
        self.assertEqual(1, self.provider.text_chat.await_count)
        self.assertEqual(1, len(fixture.events))

    async def test_duplicate_server_id_never_gets_a_game_dialogue_reply(self):
        manager = ADAPTER.MinecraftConnectionManager("AstrBot", 1000)

        class Socket:
            closed = False
            send_str = AsyncMock()

        a, b = Socket(), Socket()
        await manager.register(a, {"server_id": "world"})
        await manager.register(b, {"server_id": "world"})
        self.assertFalse(await manager.send_game_dialogue(a, "world", "example"))
        a.send_str.assert_not_called()

    async def chat_fixture(self):
        fixture = adapter_tests.MinecraftAdapterEventTests()
        fixture.setUp()
        adapter = fixture.adapter
        manager = ADAPTER.MinecraftConnectionManager("AstrBot", 1000)
        adapter.connection_manager = manager
        adapter.submit_agent_task = AsyncMock()
        manager.query = AsyncMock()
        socket = Mock(closed=False, send_str=AsyncMock())
        await manager.register(socket, {"server_id": "world"})
        ADAPTER.bind_game_dialogue(self.lane)

        async def receive(content, player="alice"):
            await adapter._handle_text(socket, json.dumps({
                "type": "chat", "server_id": "world", "player_uuid": player,
                "player_name": player, "content": content,
            }))

        return fixture, socket, receive

    async def test_missing_game_provider_or_binding_never_commits_a_main_event(self):
        fixture, socket, receive = await self.chat_fixture()
        self.context.get_provider_by_id.return_value = None
        await receive("@AstrBot talk hello")
        await self.drain()
        self.lane.provider_id = ""
        await receive("@AstrBot 聊 你好")
        ADAPTER.bind_game_dialogue(self.lane, clear=True)
        await receive("@AstrBot talk hello")
        self.assertEqual([], fixture.events)
        self.assertEqual([], adapter_tests.COORDINATOR.region_chats)
        self.context.llm_generate.assert_not_called()
        socket.send_str.assert_not_called()
        await receive("@AstrBot normal")
        self.assertEqual(1, len(fixture.events))

    async def test_game_reply_and_internal_steps_are_independent_of_blocked_primary(self):
        fixture, socket, receive = await self.chat_fixture()
        adapter = fixture.adapter
        # Exercise MineAstr's actual search tool and RAG lookup. Only the host
        # KB manager and the providers are doubles. No cache or network reads.
        with patch.object(sys.modules["aiohttp"], "abc", SimpleNamespace(AbstractResolver=object), create=True), \
                patch.object(sys.modules["aiohttp"], "ClientSession", object, create=True):
            spec = importlib.util.spec_from_file_location(
                "dialogue_knowledge", Path(__file__).resolve().parents[1] / "knowledge.py")
            knowledge = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(knowledge)
        embed = AsyncMock(return_value=[1.0])

        async def retrieve(*, query, **kwargs):
            await embed(query)
            return {"context_text": "primary-memory"}

        self.context.kb_manager = SimpleNamespace(retrieve=retrieve)
        plugin = object.__new__(MAIN.MineAstrPlugin)
        plugin.context = self.context
        plugin._minecraft_adapter = lambda: adapter
        plugin._knowledge = object.__new__(knowledge.KnowledgeCoordinator)
        plugin._knowledge.context = self.context
        plugin._knowledge._snapshots = {"world": {"rag": {"kb_name": "world-kb"}}}
        plugin._knowledge.ensure_snapshot = AsyncMock()
        companion = importlib.import_module(f"{package}.companion")
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        plugin._companion = companion.CompanionCoordinator(
            self.context, lambda: adapter, {"agent_companion_chat_provider_id": "planner"},
            state_path=Path(temp.name) / "sessions.json")
        planner = SimpleNamespace(text_chat=AsyncMock(return_value="wait"))
        providers = {"light-game": self.provider, "planner": planner}
        self.context.get_provider_by_id.side_effect = providers.get
        started, release = asyncio.Event(), asyncio.Event()

        async def primary_chat(*, prompt, contexts):
            started.set()
            await release.wait()
            return "main reply"

        primary = AsyncMock(side_effect=primary_chat)

        async def main_turn(event):
            event.get_platform_id = lambda: "minecraft"
            request = SimpleNamespace(system_prompt="main-only")
            with patch.object(MAIN, "logger", Mock()):
                await plugin.mineastr_on_llm_request(event, request)
            memory = await plugin.mineastr_search_server_content(event, "stone")
            return await primary(prompt=request.system_prompt + event.message_str, contexts=[memory])

        await receive("@AstrBot main question")
        main = asyncio.create_task(main_turn(fixture.events[0]))
        try:
            async with asyncio.timeout(3):
                await started.wait()
                embed.assert_awaited_once_with("stone")
                self.assertIn("primary-memory", primary.await_args.kwargs["contexts"][0])
                await receive("@AstrBot 聊 ST 跟我", player="guest")
                await receive("@AstrBot talk game-only")
                await self.drain()
                self.assertFalse(main.done())
                socket.send_str.assert_awaited_once()
                frame = json.loads(socket.send_str.await_args.args[0])
                self.assertEqual(("chat", "等等我就来。"), (frame["type"], frame["content"]))
                self.provider.text_chat.assert_awaited_once()
                game = self.provider.text_chat.await_args.kwargs
                self.assertEqual({"prompt", "contexts"}, set(game))
                self.assertEqual([], game["contexts"])
                self.assertIn("game-only", game["prompt"])
                self.assertNotIn("main-only", game["prompt"])
                self.assertNotIn("primary-memory", game["prompt"])
                self.assertNotIn("game-only", str(primary.await_args))
                self.assertEqual(1, len(adapter_tests.COORDINATOR.region_chats))
                self.assertEqual(1, len(fixture.events))
                adapter.submit_agent_task.assert_not_called()
                adapter.connection_manager.query.assert_not_called()

                with patch.dict(sys.modules, {f"{MAIN.__package__}.companion": companion}):
                    for _ in range(10):
                        self.assertEqual("wait", await plugin._generate_survival_plan(adapter, "plan"))
                self.assertEqual(10, planner.text_chat.await_count)
                self.assertTrue(all(c.kwargs == {"prompt": "plan", "contexts": []}
                                    for c in planner.text_chat.await_args_list))
                embed.assert_awaited_once_with("stone")
                primary.assert_awaited_once()
                self.context.llm_generate.assert_not_called()
        finally:
            release.set()
            await asyncio.wait_for(main, timeout=1)
