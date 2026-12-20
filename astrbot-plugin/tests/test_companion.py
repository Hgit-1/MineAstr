import importlib.util
from pathlib import Path
import sys
import tempfile
import types
import unittest


api = sys.modules.setdefault("astrbot.api", types.ModuleType("astrbot.api"))
api.logger = types.SimpleNamespace(
    debug=lambda *_a, **_k: None,
    info=lambda *_a, **_k: None,
    warning=lambda *_a, **_k: None,
)
path = Path(__file__).resolve().parents[1] / "companion.py"
spec = importlib.util.spec_from_file_location("mineastr_companion_test", path)
COMPANION = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = COMPANION
spec.loader.exec_module(COMPANION)


class CompanionCoordinatorTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.clock_value = 1000.0
        self.sent = []
        self.queries = []
        self.tasks = []

        class Context:
            async def llm_generate(inner, **kwargs):
                self.queries.append(kwargs)
                return types.SimpleNamespace(completion_text="这条路还挺有意思的，我跟着你。")

        class Adapter:
            bot_display_name = "Aria"
            knowledge_chat_provider_id = "provider-a"

            async def manage_agent_companion(inner, server_id, action, **values):
                return {"ok": True, "data": {"enabled": True, "companion": {
                    "session_id": values.get("session_id"), "focus_player": values.get("focus_player")
                }}}

            async def query_agent_status(inner, _server_id):
                return {"ok": True, "data": {"agent": {
                    "human_player_count": 1, "position": {"x": 1, "y": 64, "z": 2},
                    "active_task": {"task_type": "goto", "state": "running"},
                }}}

            async def query_agent_events(inner, _server_id, _sequence, _limit):
                return {"ok": True, "data": {"last_sequence": 3, "events": [
                    {"sequence": 3, "type": "navigation_route_planned"}
                ]}}

            async def send_server_chat(inner, server_id, content):
                self.sent.append((server_id, content))

            async def observe_agent(inner, _server_id, _distance):
                return {"ok": True, "data": {"position": {"x": 1, "y": 64, "z": 2}}}

            async def submit_agent_task(inner, server_id, task_type, args, *_rest):
                self.tasks.append((server_id, task_type, args, *_rest))
                return {"ok": True, "data": {"completed": True, "task": {"state": "completed"}}}

        self.adapter = Adapter()
        self.coordinator = COMPANION.CompanionCoordinator(
            Context(), lambda: self.adapter,
            {"agent_companion_enabled": True, "agent_companion_autonomous_planning_enabled": False,
             "agent_companion_chat_min_seconds": 20,
             "agent_companion_chat_max_seconds": 60},
            state_path=Path(self.temporary.name) / "sessions.json",
            clock=lambda: self.clock_value,
            random_uniform=lambda low, high: low,
        )

    async def test_planning_does_not_enter_the_conversation_pipeline(self):
        from unittest.mock import AsyncMock, Mock
        provider = Mock(text_chat=AsyncMock(return_value="plan"))
        context = self.coordinator.context
        context.llm_generate = AsyncMock(side_effect=AssertionError("unexpected conversation hook"))
        context.get_provider_by_id = Mock(return_value=provider)
        for _ in range(20):
            await self.coordinator._generate(self.adapter, "plan")
        self.assertEqual(provider.text_chat.await_count, 20)
        self.assertTrue(all(c.kwargs == {"prompt": "plan", "contexts": []}
                            for c in provider.text_chat.await_args_list))
        context.llm_generate.assert_not_called()

    async def test_only_proactive_chat_uses_the_configured_persona(self):
        self.coordinator.config["agent_companion_persona"] = "简短、俏皮"
        await self.coordinator.manage(
            self.adapter, "server-a", "start", focus_player="Alex", goal="一起探索山路"
        )
        session = self.coordinator.sessions["server-a"]
        planning_prompt = self.coordinator._planning_prompt(session, {}, {})
        self.assertIn("一起探索山路", planning_prompt)
        self.assertNotIn("简短、俏皮", planning_prompt)

        self.clock_value = 1020.0
        await self.coordinator.tick()
        self.assertIn("陪伴发言风格：简短、俏皮", self.queries[0]["prompt"])

    def tearDown(self):
        self.temporary.cleanup()

    async def test_manage_persists_session_and_proactive_chat_uses_events(self):
        await self.coordinator.manage(
            self.adapter, "server-a", "start", focus_player="Alex", goal="一起探索山路"
        )
        self.clock_value = 1020.0
        await self.coordinator.tick()

        self.assertEqual([("server-a", "这条路还挺有意思的，我跟着你。")], self.sent)
        self.assertIn("重点陪伴玩家：Alex", self.queries[0]["prompt"])
        self.assertEqual(3, self.coordinator.sessions["server-a"]["event_sequence"])
        restored = COMPANION.CompanionCoordinator(
            types.SimpleNamespace(), lambda: None, {"agent_companion_enabled": True},
            state_path=Path(self.temporary.name) / "sessions.json",
        )
        self.assertEqual("Alex", restored.sessions["server-a"]["focus_player"])

    async def test_no_human_player_means_no_model_call_or_broadcast(self):
        await self.coordinator.manage(self.adapter, "server-a", "start", focus_player="Alex")

        async def no_humans(_server_id):
            return {"ok": True, "data": {"agent": {"human_player_count": 0}}}

        self.adapter.query_agent_status = no_humans
        self.clock_value = 1020.0
        await self.coordinator.tick()
        self.assertEqual([], self.queries)
        self.assertEqual([], self.sent)

    async def test_model_failure_is_silent_and_uses_exponential_backoff(self):
        await self.coordinator.manage(self.adapter, "server-a", "start", focus_player="Alex")

        async def fail(**_kwargs):
            raise RuntimeError("provider down")

        self.coordinator.context.llm_generate = fail
        self.clock_value = 1020.0
        await self.coordinator.tick()
        session = self.coordinator.sessions["server-a"]
        self.assertEqual(1, session["failure_count"])
        self.assertEqual(1080.0, session["next_dialogue_at"])
        self.assertEqual([], self.sent)

    async def test_explicit_enable_is_required(self):
        disabled = COMPANION.CompanionCoordinator(
            types.SimpleNamespace(), lambda: self.adapter, {},
            state_path=Path(self.temporary.name) / "disabled.json",
        )
        with self.assertRaises(RuntimeError):
            await disabled.manage(self.adapter, "server-a", "start", focus_player="Alex")

    async def test_high_level_planner_executes_one_validated_reversible_action(self):
        await self.coordinator.manage(
            self.adapter, "server-a", "start", focus_player="Alex", goal="跟着 Alex 逛逛"
        )

        async def plan(**kwargs):
            self.queries.append(kwargs)
            return '{"action":"follow_player","args":{"seconds":9,"distance":3},"summary":"跟上 Alex"}'

        async def idle_status(_server_id):
            return {"ok": True, "data": {"agent": {
                "human_player_count": 1, "human_players": ["Alex"], "active_task": None,
            }}}

        self.coordinator.context.llm_generate = plan
        self.adapter.query_agent_status = idle_status
        await self.coordinator._action_turn(
            self.adapter, "server-a", self.coordinator.sessions["server-a"]
        )

        self.assertEqual([("server-a", "follow_player", {
            "player_name": "Alex", "seconds": 9, "distance": 3,
        }, "", False, {"requester_name": "Alex", "requester_platform": "minecraft_companion"},
            False)], self.tasks)
        self.assertEqual("跟上 Alex", self.coordinator.sessions["server-a"]["last_action_summary"])

    async def test_an_irreversible_action_is_authorised_before_it_is_queued(self):
        """The merged order: authorise, then yield to a reserved server.

        The two branches that used to share one `return` are both required here:
        a `dig_block` must be charged to the hourly budget and submitted with
        `confirmed_irreversible=True`; a server owned by the survival run must
        still receive nothing.
        """
        await self.coordinator.manage(
            self.adapter, "server-a", "start", focus_player="Alex", goal="挖点石头"
        )

        async def plan(**kwargs):
            self.queries.append(kwargs)
            return ('{"action":"dig_block","args":{"x":2,"y":64,"z":2},'
                    '"summary":"挖一块石头"}')

        async def idle_status(_server_id):
            return {"ok": True, "data": {"agent": {
                "human_player_count": 1, "human_players": ["Alex"], "active_task": None,
            }}}

        self.coordinator.context.llm_generate = plan
        self.adapter.query_agent_status = idle_status
        self.coordinator.config["agent_companion_world_changes_per_hour"] = 5
        # This worktree's companion only *proposes* reversible actions, so the
        # ordering has to be exercised with a world-change action. Patching the
        # validator isolates the merge order from that (separate) policy: the
        # point under test is "authorise, then yield to the survival run".
        self.coordinator._validated_action = lambda proposal, session: ("dig_block", {"x": 2, "y": 64, "z": 2})
        await self.coordinator._action_turn(
            self.adapter, "server-a", self.coordinator.sessions["server-a"]
        )
        session = self.coordinator.sessions["server-a"]
        self.assertEqual(1, session["world_changes"])
        self.assertEqual(["dig_block"], [task[1] for task in self.tasks])
        # submit_agent_task(server, type, args, task_id, approved, requester, confirmed)
        self.assertIs(True, self.tasks[0][6], "不可逆动作必须带确认位")

        # A reserved server is skipped even though the action was authorised:
        # the budget charge stands, but nothing reaches the queue.
        self.tasks.clear()
        session["recent_action_at"] = {}
        self.coordinator.action_reserved = lambda _server_id: True
        await self.coordinator._action_turn(self.adapter, "server-a", session)
        self.assertEqual([], self.tasks)

    def test_authorisation_refuses_a_repeat_inside_the_interval(self):
        session = {"budget_window_started": self.clock_value, "recent_action_at": {}}
        self.assertIs(True, self.coordinator._authorize_action(session, "craft"))
        self.clock_value += 5
        self.assertIsNone(self.coordinator._authorize_action(session, "craft"))
        self.clock_value += 20
        self.assertIs(True, self.coordinator._authorize_action(session, "craft"))

    def test_authorisation_refuses_when_the_hourly_allowance_is_spent(self):
        self.coordinator.config["agent_companion_resource_actions_per_hour"] = 1
        session = {"budget_window_started": self.clock_value, "recent_action_at": {}}
        self.assertIs(True, self.coordinator._authorize_action(session, "craft"))
        self.clock_value += 20
        self.assertIsNone(self.coordinator._authorize_action(session, "furnace_process"))
        self.clock_value += 3700
        self.assertIs(True, self.coordinator._authorize_action(session, "furnace_process"))

    def test_a_reversible_action_is_not_flagged_as_irreversible(self):
        session = {"budget_window_started": self.clock_value, "recent_action_at": {}}
        self.assertIs(False, self.coordinator._authorize_action(session, "goto"))

    def test_planner_rejects_irreversible_or_unstructured_actions(self):
        self.assertEqual(("", {}), self.coordinator._validated_action(
            {"action": "furnace_process", "args": {"x": 1, "y": 2, "z": 3}},
            {"focus_player": "Alex"},
        ))
        self.assertEqual(("", {}), self.coordinator._validated_action(
            {"action": "goto", "args": {"x": "bad"}}, {"focus_player": "Alex"},
        ))


if __name__ == "__main__":
    unittest.main()
