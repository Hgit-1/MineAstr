import hashlib
import json
import asyncio
import sys
import types
import unittest


try:
    import aiohttp  # noqa: F401
except ImportError:
    aiohttp_module = types.ModuleType("aiohttp")

    class _AbstractResolver:
        pass

    class _DefaultResolver:
        async def resolve(self, *_args, **_kwargs):
            return []

        async def close(self):
            return None

    aiohttp_module.abc = types.SimpleNamespace(AbstractResolver=_AbstractResolver)
    aiohttp_module.resolver = types.SimpleNamespace(DefaultResolver=_DefaultResolver)
    aiohttp_module.ClientSession = object
    aiohttp_module.TCPConnector = object
    aiohttp_module.ClientTimeout = object
    sys.modules["aiohttp"] = aiohttp_module


if "astrbot.api" not in sys.modules:
    astrbot_module = types.ModuleType("astrbot")
    api_module = types.ModuleType("astrbot.api")

    class _Logger:
        def __getattr__(self, _name):
            return lambda *_args, **_kwargs: None

    api_module.logger = _Logger()
    astrbot_module.api = api_module
    sys.modules["astrbot"] = astrbot_module
    sys.modules["astrbot.api"] = api_module

import knowledge


class _FakeAdapter:
    def __init__(self):
        self.pages = {
            0: [{"id": "example:a"}, {"id": "example:b"}],
            2: [{"id": "example:c"}],
        }

    async def query_knowledge_page(self, _server_id, snapshot_id, category, cursor, _page_size):
        page = self.pages[cursor]
        return {
            "ok": True,
            "data": {
                "snapshot_id": snapshot_id,
                "category": category,
                "entries": page,
                "total": 3,
                "next_cursor": 2 if cursor == 0 else -1,
            },
        }


class _RedirectResponse:
    status = 302
    headers = {"Location": "https://other.example/secret"}
    url = "https://example.com/start"

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None


class _RedirectSession:
    def get(self, *_args, **_kwargs):
        return _RedirectResponse()


class KnowledgeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.coordinator = object.__new__(knowledge.KnowledgeCoordinator)
        self.coordinator.context = types.SimpleNamespace(kb_manager=None)
        self.coordinator._snapshots = {
            "server-a": {
                "snapshot_id": "abc",
                "categories": {
                    "mods": [{"id": "example", "name": "Example Machines", "version": "1.0"}],
                    "items": [{"id": "example:copper_gear", "name": "Copper Gear", "tags": []}],
                    "blocks": [{"id": "example:crusher", "name": "Crusher", "tags": []}],
                    "entities": [],
                    "fluids": [],
                    "recipes": [
                        {
                            "id": "example:crusher",
                            "namespace": "example",
                            "type": "minecraft:crafting",
                            "ingredients": [
                                {"alternatives": [{"id": "minecraft:iron_ingot", "name": "Iron Ingot"}]}
                            ],
                            "result": {"id": "example:crusher", "name": "Crusher", "count": 1},
                        }
                    ],
                },
                "enrichment": {},
                "activity_regions": {
                    "snapshot_id": "regions-1",
                    "regions": [{
                        "region_id": "region-demo",
                        "dimension": "minecraft:overworld",
                        "center_x_approx": 64,
                        "center_z_approx": -64,
                        "activity_minutes": 120,
                        "biomes": ["minecraft:plains"],
                        "surface_blocks": ["minecraft:grass_block"],
                        "contributors_private": [{
                            "contributor_key": hashlib.sha256(
                                b"mineastr:server-a:uuid-a"
                            ).hexdigest(),
                        }],
                    }],
                },
            }
        }
        self.coordinator._save_snapshot = lambda *_args: None
        self.coordinator._health = {}
        self.coordinator._server_info = {}
        self.coordinator._rescan_jobs = {}
        self.coordinator._rag_restore_tasks = {}
        self.coordinator._locks = {}
        self.coordinator._tasks = {}
        self.coordinator._warned_missing_embedding = set()

    async def test_list_and_search_structured_content(self):
        mods = await self.coordinator.list_mods(None, "machine", 10)
        self.assertEqual(mods["mods"][0]["id"], "example")

        result = await self.coordinator.search(None, "copper_gear", "all", 10)
        self.assertEqual(result["results"][0]["id"], "example:copper_gear")
        self.assertIsNone(result["rag_context"])

    async def test_recipe_queries_both_directions(self):
        produces = await self.coordinator.recipes(None, "example:crusher", "produces", "", 10)
        self.assertEqual(produces["recipes"][0]["match"], "produces")

        uses = await self.coordinator.recipes(None, "minecraft:iron_ingot", "uses", "crafting", 10)
        self.assertEqual(uses["recipes"][0]["id"], "example:crusher")

    async def test_paginated_pull_requires_complete_snapshot(self):
        result = await self.coordinator._pull_category(
            _FakeAdapter(), "server-a", "abc", "items", 2
        )
        self.assertEqual([item["id"] for item in result], ["example:a", "example:b", "example:c"])

    def test_remote_url_guards_and_github_readme(self):
        with self.assertRaises(ValueError):
            self.coordinator._validate_public_url("http://example.com/wiki")
        with self.assertRaises(ValueError):
            self.coordinator._validate_public_url("https://127.0.0.1/private")
        self.assertEqual(
            self.coordinator._github_readme_url("https://github.com/owner/repository.git"),
            "https://api.github.com/repos/owner/repository/readme",
        )

    def test_rag_documents_are_fine_grained_and_stable(self):
        documents = self.coordinator._rag_documents(self.coordinator._snapshots["server-a"])
        self.assertIn("mod:example:overview", documents)
        self.assertIn("registry:example:items:0", documents)
        self.assertIn("registry:example:blocks:0", documents)
        self.assertIn("registry:example:recipes:0", documents)
        first = json.dumps(documents, sort_keys=True)
        self.coordinator._snapshots["server-a"]["categories"]["items"][0]["updated_at_ms"] = 999
        second = json.dumps(self.coordinator._rag_documents(self.coordinator._snapshots["server-a"]), sort_keys=True)
        self.assertEqual(first, second)

    async def test_worldmind_rag_excludes_raw_traces_contributors_and_exact_coordinates(self):
        adapter = types.SimpleNamespace(knowledge_embedding_provider_id="")
        await self.coordinator.merge_worldmind(adapter, "server-a", {
            "snapshot_id": "wm-1", "synced_at_ms": 5,
            "nodes": [
                {"node_id": "confirmed-device", "node_type": "device", "name": "压缩机",
                 "state": "confirmed", "dimension": "minecraft:overworld", "x": 123, "y": 64, "z": -456},
                {"node_id": "candidate-device", "node_type": "device", "name": "未确认设备",
                 "state": "candidate", "x": 9, "y": 9, "z": 9},
            ],
            "demonstrations": [{"trace_id": "secret-trace", "contributor_key": "private-key", "events": []}],
        }, [{
            "skill_id": "validated-skill", "name": "启动压缩机", "state": "validated",
            "risk_level": 2, "validation_successes": 3, "anchor": {"x": 123, "y": 64, "z": -456},
        }, {"skill_id": "candidate-skill", "state": "candidate"}])

        published = self.coordinator._snapshots["server-a"]["worldmind"]
        rendered = json.dumps(published, ensure_ascii=False)
        self.assertIn("confirmed-device", rendered)
        self.assertIn("validated-skill", rendered)
        self.assertNotIn("candidate-device", rendered)
        self.assertNotIn("candidate-skill", rendered)
        self.assertNotIn("secret-trace", rendered)
        self.assertNotIn("private-key", rendered)
        self.assertNotIn('"x"', rendered)
        self.assertNotIn('"y"', rendered)
        self.assertNotIn('"z"', rendered)

    def test_rag_documents_bound_prechunked_embedding_inputs(self):
        snapshot = self.coordinator._snapshots["server-a"]
        long_marker = "机械动力轨道-唯一尾部标记"
        snapshot["categories"]["items"] = [
            {
                "id": f"example:item_{index}",
                "namespace": "example",
                "description": ("方块与配方说明" * 120) + (long_marker if index == 99 else ""),
            }
            for index in range(100)
        ]

        documents = self.coordinator._rag_documents(snapshot)
        chunks = documents["registry:example:items:0"]

        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(len(chunk) <= knowledge.RAG_EMBEDDING_CHUNK_CHARS for chunk in chunks))
        self.assertIn(long_marker, "".join(chunks))

    def test_rag_documents_keep_registry_records_whole(self):
        snapshot = self.coordinator._snapshots["server-a"]
        snapshot["categories"]["items"] = [
            {
                "id": f"example:item_{index}",
                "namespace": "example",
                "description": "x" * 900,
            }
            for index in range(80)
        ]

        chunks = self.coordinator._rag_documents(snapshot)["registry:example:items:0"]

        self.assertGreater(len(chunks), 1)
        seen = []
        for chunk in chunks:
            self.assertLessEqual(len(chunk), knowledge.RAG_EMBEDDING_CHUNK_CHARS)
            lines = chunk.splitlines()
            self.assertEqual(lines[0], "# example items")
            self.assertTrue(lines[1].startswith("信任规则"))
            for line in lines[2:]:
                seen.append(json.loads(line)["id"])
        self.assertEqual(seen, [f"example:item_{index}" for index in range(80)])

    def test_rag_documents_split_oversized_recipe_into_identified_parts(self):
        snapshot = self.coordinator._snapshots["server-a"]
        snapshot["categories"]["recipes"] = [{
            "id": "example:huge_recipe",
            "namespace": "example",
            "type": "minecraft:crafting",
            "ingredients": [
                {
                    "alternatives": [{
                        "id": f"example:ingredient_{index}",
                        "name": "材料" * 40,
                    }]
                }
                for index in range(60)
            ],
            "result": {"id": "example:output", "name": "Output", "count": 1},
            "tail_marker": "配方尾部唯一标记",
        }]

        chunks = self.coordinator._rag_documents(snapshot)["registry:example:recipes:0"]

        self.assertGreater(len(chunks), 1)
        self.assertTrue(all("example:huge_recipe" in chunk for chunk in chunks))
        self.assertTrue(all("example:output" in chunk for chunk in chunks))
        self.assertTrue(any("第 1/" in chunk for chunk in chunks))
        joined = "\n".join(chunks)
        self.assertIn("example:ingredient_59", joined)
        self.assertIn("配方尾部唯一标记", joined)

    def test_rag_documents_split_single_oversized_ingredient_group(self):
        snapshot = self.coordinator._snapshots["server-a"]
        alternatives = [
            {"id": f"example:ingredient_{i}", "name": f"Ingredient {i}"}
            for i in range(200)
        ]
        recipe = {
            "id": "example:huge_recipe",
            "namespace": "example",
            "type": "minecraft:crafting",
            "ingredients": [{"alternatives": alternatives}],
            "result": {"id": "example:output", "count": 1},
        }
        snapshot["categories"]["recipes"] = [recipe]

        chunks = self.coordinator._rag_documents(snapshot)["registry:example:recipes:0"]

        self.assertGreater(len(chunks), 1)
        recovered = []
        for index, chunk in enumerate(chunks, 1):
            self.assertLessEqual(len(chunk), knowledge.RAG_EMBEDDING_CHUNK_CHARS)
            self.assertIn(recipe["id"], chunk)
            self.assertIn("example:output", chunk)
            self.assertIn(f"第 {index}/{len(chunks)} 部分", chunk)
            for line in chunk.splitlines()[3:]:
                fragment = json.loads(line)
                for group in fragment.get("ingredients", []):
                    self.assertIsInstance(group, dict)
                    recovered.extend(group["alternatives"])
        self.assertEqual(alternatives, recovered)

    def test_rag_nested_dictionary_fragments_preserve_structure(self):
        original = {"data": {"alternatives": [
            {"id": f"example:item_{i}", "name": 'Quoted "item" \\ path'}
            for i in range(200)
        ]}}
        fragments = self.coordinator._rag_field_fragments("serializer_data", original, 512)

        self.assertGreater(len(fragments), 1)
        recovered = []
        for key, text in fragments:
            self.assertEqual("serializer_data", key)
            self.assertLessEqual(len(text), 512)
            recovered.extend(json.loads(text)[key]["data"]["alternatives"])
        self.assertEqual(original["data"]["alternatives"], recovered)

    def test_rag_string_fragments_budget_json_escaping_without_losing_whitespace(self):
        original = ('  "quoted" \\ path\n\t' * 100) + "尾部  "
        fragments = self.coordinator._rag_field_fragments("description", original, 128)

        self.assertGreater(len(fragments), 1)
        self.assertTrue(all(len(text) <= 128 for _, text in fragments))
        self.assertEqual(original, "".join(json.loads(text)[key] for key, text in fragments))

    def test_rag_record_budget_includes_long_identity_label(self):
        recipe_id = "example:" + "generated_recipe_" * 15
        snapshot = self.coordinator._snapshots["server-a"]
        snapshot["categories"]["recipes"] = [{
            "id": recipe_id,
            "namespace": "example",
            "ingredients": [{"alternatives": [
                {"id": f"example:item_{i}", "name": "材料" * 20}
                for i in range(200)
            ]}],
            "result": {"id": "example:output", "count": 1},
        }]

        chunks = self.coordinator._rag_documents(snapshot)["registry:example:recipes:0"]

        self.assertGreater(len(chunks), 1)
        for index, chunk in enumerate(chunks, 1):
            self.assertLessEqual(len(chunk), knowledge.RAG_EMBEDDING_CHUNK_CHARS)
            self.assertIn(recipe_id, chunk)
            self.assertIn("example:output", chunk)
            self.assertIn(f"第 {index}/{len(chunks)} 部分", chunk)
            for line in chunk.splitlines()[3:]:
                json.loads(line)

    def test_rag_registry_page_retains_records_beyond_old_size_limit(self):
        snapshot = self.coordinator._snapshots["server-a"]
        snapshot["categories"]["items"] = [
            {"id": f"example:item_{i}", "namespace": "example", "description": "x" * 5400}
            for i in range(100)
        ]

        chunks = self.coordinator._rag_documents(snapshot)["registry:example:items:0"]

        self.assertGreater(sum(map(len, chunks)), knowledge.MAX_REMOTE_TEXT_BYTES)
        recovered = [json.loads(line)["id"] for chunk in chunks for line in chunk.splitlines()[2:]]
        self.assertEqual([f"example:item_{i}" for i in range(100)], recovered)
        self.assertTrue(all(len(chunk) <= knowledge.RAG_EMBEDDING_CHUNK_CHARS for chunk in chunks))

    def test_rag_oversized_name_is_content_not_unbounded_repeated_identity(self):
        name = "超长名称" * 2000
        snapshot = self.coordinator._snapshots["server-a"]
        snapshot["categories"]["items"] = [{"id": "example:named", "name": name}]

        chunks = self.coordinator._rag_documents(snapshot)["registry:example:items:0"]

        self.assertGreater(len(chunks), 1)
        recovered = []
        for chunk in chunks:
            self.assertLessEqual(len(chunk), knowledge.RAG_EMBEDDING_CHUNK_CHARS)
            self.assertIn("example:named", chunk)
            recovered.extend(json.loads(line).get("name", "") for line in chunk.splitlines()[3:])
        self.assertEqual(name, "".join(recovered))

    def test_rag_registry_keeps_unusually_long_serializer_key_without_aborting(self):
        key = '生成的加工条件 "\\' * 800
        record = {
            "id": "example:custom_recipe",
            "serializer_data": {key: {"condition": "配方尾部"}},
            "result": {"id": "example:output"},
        }
        chunks = self.coordinator._rag_registry_chunks("example", "recipes", [record])

        fragments = []
        for chunk in chunks:
            self.assertLessEqual(len(chunk), knowledge.RAG_EMBEDDING_CHUNK_CHARS)
            self.assertIn(record["id"], chunk)
            self.assertIn(record["result"]["id"], chunk)
            for line in chunk.splitlines()[3:]:
                piece = json.loads(line).get("_mineastr_json_fragment")
                if piece is not None:
                    fragments.append(piece)
        self.assertEqual({"serializer_data": record["serializer_data"]}, json.loads("".join(fragments)))

    def test_rag_mod_overview_does_not_repeat_oversized_context_into_extra_chunks(self):
        snapshot = self.coordinator._snapshots["server-a"]
        name = "模组名称" * 2000
        marker = "README 尾部"
        snapshot["categories"]["mods"] = [{"id": "example", "name": name}]
        snapshot["enrichment"] = {"example": {"body": "文档" * 4000 + marker}}

        chunks = self.coordinator._rag_documents(snapshot)["mod:example:overview"]

        self.assertLessEqual(len(chunks), 8)
        self.assertTrue(all(len(chunk) <= knowledge.RAG_EMBEDDING_CHUNK_CHARS for chunk in chunks))
        self.assertTrue(any(marker in chunk for chunk in chunks))
        continuations = [chunk for chunk in chunks if chunk.startswith("Mod: ")]
        self.assertTrue(continuations)
        self.assertTrue(all("(example)（续）" in chunk for chunk in continuations))

    def test_rag_documents_split_long_site_text_without_truncation(self):
        snapshot = self.coordinator._snapshots["server-a"]
        marker = "官网尾部唯一标记"
        url = "https://example.com/wiki"
        snapshot["server_site"] = {
            "pages": [{
                "url": url,
                "title": "Wiki",
                "text": "a" * knowledge.MAX_REMOTE_TEXT_BYTES + marker,
                "source_trust": "reference",
                "confirmation_status": "unreviewed",
                "sources": [{
                    "source_id": "site:x",
                    "source_type": "server_site",
                    "trust": "reference",
                    "status": "unreviewed",
                }],
            }],
        }

        source_id = "site:" + knowledge._json_hash(url)[:20]
        chunks = self.coordinator._rag_documents(snapshot)[source_id]

        self.assertGreater(len(chunks), 80)
        self.assertIn(marker, "".join(chunks))
        self.assertTrue(all(len(chunk) <= knowledge.RAG_EMBEDDING_CHUNK_CHARS for chunk in chunks))

    def test_site_candidates_are_same_origin_and_drop_assets(self):
        candidates = []
        self.coordinator._add_same_origin_candidate(
            candidates, "https://example.com/", "/wiki", "https://example.com"
        )
        self.coordinator._add_same_origin_candidate(
            candidates, "https://example.com/", "https://evil.example/wiki", "https://example.com"
        )
        self.coordinator._add_same_origin_candidate(
            candidates, "https://example.com/", "/image.png", "https://example.com"
        )
        self.assertEqual(candidates, ["https://example.com/wiki"])

    def test_site_path_rules_run_before_ai_selection(self):
        allowed = self.coordinator._site_path_allowed
        self.assertTrue(allowed("/wiki/start", "/wiki/*", "/admin*"))
        self.assertFalse(allowed("/news", "/wiki/*", "/admin*"))
        self.assertFalse(allowed("/admin/users", "", "/admin*\n/api/*"))

    async def test_site_request_rejects_cross_origin_redirect_before_fetch(self):
        async def session():
            return _RedirectSession()

        self.coordinator._session_for_remote = session
        with self.assertRaisesRegex(RuntimeError, "不同来源"):
            await self.coordinator._request_limited(
                "https://example.com/start", allowed_origin="https://example.com"
            )

    async def test_background_analysis_never_reuses_context_or_falls_back_on_provider_error(self):
        from unittest.mock import AsyncMock
        async def chat(*, prompt, contexts):
            self.assertEqual([], contexts)
            contexts.append("previous analysis")
            return {"text": prompt}

        primary = AsyncMock()
        provider = types.SimpleNamespace(text_chat=chat)
        self.coordinator.context = types.SimpleNamespace(
            get_provider_by_id=lambda key: provider if key == "analysis" else None,
            llm_generate=primary,
        )
        adapter = types.SimpleNamespace(knowledge_chat_provider_id="analysis")
        for _ in range(10):
            self.assertEqual("task", await self.coordinator._llm_text(adapter, "task"))
        adapter.knowledge_chat_provider_id = "missing"
        with self.assertRaisesRegex(RuntimeError, "独立文本请求"):
            await self.coordinator._llm_text(adapter, "task")
        primary.assert_not_called()

    async def test_llm_uses_active_chat_provider_when_not_configured(self):
        calls = []

        class _Provider:
            @staticmethod
            def meta():
                return types.SimpleNamespace(id="active-provider")

        async def llm_generate(**kwargs):
            calls.append(kwargs)
            return types.SimpleNamespace(completion_text="analysis result")

        self.coordinator.context = types.SimpleNamespace(
            kb_manager=None,
            get_using_provider=lambda: _Provider(),
            llm_generate=llm_generate,
        )
        result = await self.coordinator._llm_text(
            types.SimpleNamespace(knowledge_chat_provider_id=""), "prompt"
        )
        self.assertEqual(result, "analysis result")
        self.assertEqual(calls, [{"chat_provider_id": "active-provider", "prompt": "prompt"}])

    async def test_contributor_priority_uses_hash_and_public_region_hides_it(self):
        result = await self.coordinator.submit_region_description(
            "server-a", "region-demo", "这是我们的铁路枢纽", "uuid-a", "Alice", False
        )
        self.assertTrue(result["priority"])
        listed = self.coordinator.list_regions("server-a")
        rendered = json.dumps(listed, ensure_ascii=False)
        self.assertNotIn("uuid-a", rendered)
        self.assertNotIn("contributor_key", rendered)

    async def test_region_without_submission_becomes_marked_ai_draft(self):
        snapshot = self.coordinator._snapshots["server-a"]
        survey = {"status": "open", "submissions": []}
        await self.coordinator._finalize_region(types.SimpleNamespace(), snapshot, "region-demo", survey)
        region = snapshot["activity_regions"]["regions"][0]
        self.assertEqual(region["description"]["status"], "ai_unconfirmed")
        self.assertIn("AI 未确认草稿", region["description"]["text"])

    def test_region_classifier_uses_create_and_transport_signatures(self):
        region = {
            "feature_counts": {
                "create_processing": 16, "create_power": 16, "create_belts": 8,
                "rails": 16, "create_stations_signals": 8, "storage": 4,
            },
            "likely_constructed_ratio": 0.6,
        }
        candidates = self.coordinator._classify_region(region)
        types_found = {item["type"] for item in candidates}
        self.assertIn("create_factory", types_found)
        self.assertIn("station_transport", types_found)
        self.assertTrue(all(item["confidence"] <= 0.95 for item in candidates))

    def test_region_classifier_requires_signature_and_returns_unknown(self):
        candidates = self.coordinator._classify_region({
            "feature_counts": {}, "likely_constructed_ratio": 0.9,
        })
        self.assertEqual("unknown", candidates[0]["type"])

    def test_confirmed_region_description_is_not_replaced_by_ai_draft(self):
        region = self.coordinator._snapshots["server-a"]["activity_regions"]["regions"][0]
        region["description"] = {
            "text": "玩家已确认的车站", "status": "player_confirmed",
            "source_trust": "verified",
        }
        candidates = self.coordinator._classify_region(region)
        if region["description"]["status"] not in {"admin_confirmed", "player_confirmed"}:
            region["description"] = self.coordinator._deterministic_region_draft(region, candidates, "new")
        self.assertEqual("玩家已确认的车站", region["description"]["text"])

    async def test_region_sync_creates_immediate_draft_and_preserves_confirmation(self):
        snapshot = self.coordinator._snapshots["server-a"]
        snapshot["activity_regions"]["regions"][0]["description"] = {
            "text": "玩家确认的主站", "status": "player_confirmed", "source_trust": "verified",
        }

        class Adapter:
            def __init__(self):
                self.messages = []

            async def query_activity_regions_manifest(self, _server_id):
                return {"ok": True, "data": {
                    "snapshot_id": "regions-2", "generated_at_ms": 2,
                }}

            async def query_activity_regions_page(self, _server_id, snapshot_id, _cursor, _limit):
                return {"ok": True, "data": {
                    "snapshot_id": snapshot_id, "done": True, "next_cursor": 2,
                    "items": [
                        {
                            "region_id": "region-demo", "dimension": "minecraft:overworld",
                            "center_x_approx": 64, "center_z_approx": -64,
                            "feature_counts": {"rails": 16}, "likely_constructed_ratio": 0.5,
                        },
                        {
                            "region_id": "region-new", "dimension": "minecraft:overworld",
                            "center_x_approx": 128, "center_z_approx": 128,
                            "feature_counts": {"create_processing": 16, "create_power": 16},
                            "likely_constructed_ratio": 0.7, "environment_sample_count": 3,
                        },
                    ],
                }}

            async def send_server_chat(self, server_id, content):
                self.messages.append((server_id, content))

        adapter = Adapter()
        await self.coordinator._sync_regions(adapter, "server-a", snapshot)
        regions = {
            item["region_id"]: item
            for item in snapshot["activity_regions"]["regions"]
        }
        self.assertEqual("玩家确认的主站", regions["region-demo"]["description"]["text"])
        self.assertEqual("ai_unconfirmed", regions["region-new"]["description"]["status"])
        self.assertEqual("create_factory", regions["region-new"]["probable_types"][0]["type"])
        self.assertIn("region-new", adapter.messages[0][1])
        self.assertNotIn("region-demo", adapter.messages[0][1])

    async def test_region_llm_can_only_reorder_known_candidates(self):
        region = {
            "region_id": "region-safe", "dimension": "minecraft:overworld",
            "center_x_approx": 0, "center_z_approx": 0,
            "probable_types": [
                {"type": "warehouse", "label": "仓库", "evidence": ["storage=16"]},
                {"type": "residence_base", "label": "住宅或基地", "evidence": ["beds=2"]},
            ],
            "description": {"evidence_hash": "evidence"},
        }

        async def llm(_adapter, _prompt):
            return '["invented_palace", "residence_base", "warehouse"]'

        self.coordinator._llm_text = llm
        await self.coordinator._refine_region_draft(types.SimpleNamespace(), region)
        text = region["description"]["text"]
        self.assertIn("住宅或基地、仓库", text)
        self.assertNotIn("invented_palace", text)
        self.assertIn("仍需玩家确认", text)

    def test_rag_includes_site_and_region_without_private_contributors(self):
        snapshot = self.coordinator._snapshots["server-a"]
        snapshot["server_site"] = {"pages": [{"title": "欢迎", "url": "https://example.com/", "text": "这是服务器介绍"}]}
        documents = self.coordinator._rag_documents(snapshot)
        self.assertIn("site:cad6bb88012ec4690af7", documents)
        self.assertIn("region:region-demo", documents)
        rendered = json.dumps(documents, ensure_ascii=False)
        self.assertNotIn("contributor_key", rendered)
        self.assertNotIn("uuid-a", rendered)

    def test_schema_v3_migration_adds_trust_and_sources(self):
        migrated = self.coordinator._migrate_snapshot(self.coordinator._snapshots["server-a"], "server-a")
        item = migrated["categories"]["items"][0]
        self.assertEqual(3, migrated["schema_version"])
        self.assertEqual("authoritative", item["source_trust"])
        self.assertEqual("observed", item["confirmation_status"])
        self.assertEqual("minecraft_runtime", item["sources"][0]["source_id"])

    async def test_search_resolves_conflicts_by_trust(self):
        entries = self.coordinator._snapshots["server-a"]["categories"]["items"]
        entries[:] = [
            {"id": "example:gear", "name": "remote", "source_trust": "reference"},
            {"id": "example:gear", "name": "runtime", "source_trust": "authoritative"},
        ]
        result = await self.coordinator.search("server-a", "example:gear", "items", 10)
        self.assertEqual(1, result["total"])
        self.assertEqual("runtime", result["results"][0]["name"])
        self.assertEqual("remote", result["results"][0]["supplemental_conflicts"][0]["name"])

    def test_source_management_is_atomic_override_data(self):
        snapshot = self.coordinator._migrate_snapshot(self.coordinator._snapshots["server-a"], "server-a")
        self.coordinator._snapshots["server-a"] = snapshot
        override = {"schema_version": 1, "sources": {}, "aliases": {}}
        self.coordinator._load_overrides = lambda _server_id: override
        saved = []
        self.coordinator._save_overrides = lambda server_id, data: saved.append((server_id, data))
        result = self.coordinator.manage_source("server-a", "set_alias", resource_id="example:copper_gear", alias="铜齿轮")
        self.assertTrue(result["ok"])
        self.assertEqual(["铜齿轮"], saved[-1][1]["aliases"]["example:copper_gear"])

    async def test_custom_recipe_codec_finds_multiple_outputs(self):
        recipe = self.coordinator._snapshots["server-a"]["categories"]["recipes"][0]
        recipe["serializer_data"] = {
            "ingredients": [{"item": "create:andesite_alloy"}],
            "results": [{"id": "create:track"}, {"id": "create:shaft"}],
        }
        result = await self.coordinator.recipes("server-a", "create:track", "produces", "", 10)
        self.assertEqual("example:crusher", result["recipes"][0]["id"])

    async def test_topic_context_exposes_current_names_but_no_sensitive_history(self):
        class Adapter:
            async def query_players(self, _server_id):
                return {"ok": True, "data": {"players": [{"name": "Alice", "uuid": "secret", "position": [1, 2, 3]}]}}

        snapshot = self.coordinator._snapshots["server-a"]
        snapshot["topic_events"] = [self.coordinator._event("region_discovered", "region-demo", 123, "new")]
        result = await self.coordinator.topic_context(Adapter(), "server-a", since_minutes=43200, limit=10)
        rendered = json.dumps(result, ensure_ascii=False)
        self.assertEqual(["Alice"], result["online"]["player_names"])
        self.assertNotIn("secret", rendered)
        self.assertNotIn("position", rendered)
        self.assertNotIn("online_history", rendered)

    async def test_server_events_enter_topic_history_without_player_uuid(self):
        accepted = await self.coordinator.receive_server_event({
            "server_id": "server-a",
            "event_type": "player_advancement",
            "time_ms": 123456,
            "player_uuid": "private-player-uuid",
            "player_name": "Alex",
            "advancement_id": "minecraft:story/mine_stone",
            "advancement_title": "Stone Age",
            "advancement_type": "task",
        }, "Alex 达成了进度：[Stone Age]")

        self.assertTrue(accepted)
        event = self.coordinator._snapshots["server-a"]["topic_events"][-1]
        self.assertEqual("player_advancement", event["type"])
        self.assertEqual("Alex", event["player_name"])
        self.assertEqual("minecraft:story/mine_stone", event["advancement_id"])
        self.assertNotIn("player_uuid", event)
        self.assertNotIn("private-player-uuid", json.dumps(event))

    def test_topic_event_id_is_stable(self):
        first = self.coordinator._event("region_discovered", "region-a", 1234, "one")
        second = self.coordinator._event("region_discovered", "region-a", 1234, "two")
        self.assertEqual(first["event_id"], second["event_id"])

    async def test_rescan_rejects_duplicate_job(self):
        gate = asyncio.Event()

        async def sync_server(_adapter, _server_id):
            await gate.wait()

        self.coordinator._sync_server = sync_server
        self.coordinator._server_info["server-a"] = {"capabilities": set()}
        first = await self.coordinator.rescan(types.SimpleNamespace(), "server-a", "rag")
        second = await self.coordinator.rescan(types.SimpleNamespace(), "server-a", "rag")
        self.assertTrue(first["accepted"])
        self.assertFalse(second["accepted"])
        gate.set()
        await self.coordinator._rescan_jobs["server-a"]

    async def test_restores_knowledge_sync_from_connection_after_plugin_reload(self):
        self.coordinator._snapshots = {}
        restored_calls = []
        self.coordinator.server_connected = lambda *args, **kwargs: restored_calls.append((args, kwargs))

        class Adapter:
            async def local_status(self):
                return {
                    "ok": True,
                    "servers": [{
                        "server_id": "minecraft", "mod_version": "0.7.0",
                        "minecraft_version": "1.21.1",
                        "query_capabilities": ["knowledge_manifest", "knowledge_page"],
                        "server_introduction_url": "https://example.com/",
                    }],
                }

        restored = await self.coordinator.restore_connected_servers(Adapter())

        self.assertEqual(["minecraft"], restored)
        self.assertEqual("minecraft", restored_calls[0][0][1])
        self.assertIn("knowledge_manifest", restored_calls[0][0][2])
        self.assertEqual("0.7.0", restored_calls[0][0][4]["mod_version"])

    async def test_lazy_ensure_pulls_snapshot_from_existing_connection(self):
        self.coordinator._snapshots = {}

        class Adapter:
            knowledge_sync_enabled = True
            modrinth_enrichment_enabled = False
            server_site_sync_enabled = False
            activity_region_sync_enabled = False
            knowledge_embedding_provider_id = ""

            async def local_status(self):
                return {
                    "ok": True,
                    "servers": [{
                        "server_id": "minecraft", "mod_version": "0.7.0",
                        "minecraft_version": "1.21.1",
                        "query_capabilities": ["knowledge_manifest", "knowledge_page"],
                    }],
                }

            async def query_knowledge_manifest(self, _server_id):
                return {
                    "ok": True, "server_name": "Test",
                    "data": {"ready": True, "snapshot_id": "live", "page_size": 100, "generated_at_ms": 1},
                }

            async def query_knowledge_page(self, _server_id, snapshot_id, category, _cursor, _page_size):
                entries = [{"id": "create:track", "namespace": "create", "name": "Train Track"}] if category == "items" else []
                return {
                    "ok": True,
                    "data": {
                        "snapshot_id": snapshot_id, "category": category, "entries": entries,
                        "total": len(entries), "next_cursor": -1,
                    },
                }

        await self.coordinator.ensure_snapshot(Adapter(), "minecraft", timeout_seconds=2)

        self.assertEqual("live", self.coordinator._snapshots["minecraft"]["snapshot_id"])
        self.assertEqual("create:track", self.coordinator._snapshots["minecraft"]["categories"]["items"][0]["id"])
        task = self.coordinator._tasks["minecraft"]
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    async def test_cached_snapshot_still_restores_background_sync(self):
        restored = []
        def record_connection(*args, **kwargs):
            server_id = args[1]
            restored.append(server_id)
            self.coordinator._server_info[server_id] = {"capabilities": set(args[2])}
        self.coordinator.server_connected = record_connection

        class Adapter:
            async def local_status(self):
                return {
                    "ok": True,
                    "servers": [{
                        "server_id": "server-a",
                        "query_capabilities": ["knowledge_manifest", "knowledge_page"],
                    }],
                }

        await self.coordinator.ensure_snapshot(Adapter(), "server-a")

        self.assertEqual(["server-a"], restored)

    async def test_cached_snapshot_restores_native_rag_without_live_server(self):
        calls = []
        self.coordinator.context.kb_manager = object()

        async def ensure_rag(_adapter, server_id, snapshot):
            calls.append((server_id, snapshot["snapshot_id"]))

        self.coordinator._ensure_rag = ensure_rag
        adapter = types.SimpleNamespace(knowledge_embedding_provider_id="embedding-provider")

        scheduled = self.coordinator.restore_cached_rag(adapter)
        task = self.coordinator._rag_restore_tasks["server-a"]
        await task

        self.assertEqual(["server-a"], scheduled)
        self.assertEqual([("server-a", "abc")], calls)
        self.assertNotIn("server-a", self.coordinator._rag_restore_tasks)

    async def test_native_rag_creation_upload_and_idempotent_reuse(self):
        class Document:
            def __init__(self, doc_id, doc_name):
                self.doc_id = doc_id
                self.doc_name = doc_name

        class Helper:
            def __init__(self):
                self.kb = types.SimpleNamespace(
                    kb_id="kb-mineastr", embedding_provider_id="embedding-provider"
                )
                self.documents = []
                self.upload_count = 0

            async def list_documents(self, offset=0, limit=10000):
                return self.documents[offset:offset + limit]

            async def upload_document(self, file_name, file_content, file_type, pre_chunked_text):
                self.upload_count += 1
                self.documents.append(Document(f"doc-{self.upload_count}", file_name))
                return True

            async def delete_document(self, doc_id):
                self.documents = [doc for doc in self.documents if doc.doc_id != doc_id]

        class Manager:
            def __init__(self):
                self.helper = None
                self.create_count = 0

            async def get_kb_by_name(self, _name):
                return self.helper

            async def create_kb(self, **_kwargs):
                self.create_count += 1
                self.helper = Helper()
                return self.helper

            async def delete_kb(self, _kb_id):
                self.helper = None

        manager = Manager()
        self.coordinator.context.kb_manager = manager
        adapter = types.SimpleNamespace(knowledge_embedding_provider_id="embedding-provider")
        snapshot = self.coordinator._snapshots["server-a"]

        await self.coordinator._ensure_rag(adapter, "server-a", snapshot)
        first_upload_count = manager.helper.upload_count
        await self.coordinator._ensure_rag(adapter, "server-a", snapshot)

        self.assertEqual(1, manager.create_count)
        self.assertGreater(first_upload_count, 0)
        self.assertEqual(first_upload_count, manager.helper.upload_count)
        self.assertEqual("MineAstr-server-a", snapshot["rag"]["kb_name"])
        self.assertEqual("ok", self.coordinator._health["server-a"]["rag"]["state"])

    async def test_native_rag_rebuilds_owned_kb_after_embedding_dimension_change(self):
        class Helper:
            def __init__(self, kb_id, fail_upload):
                self.kb = types.SimpleNamespace(
                    kb_id=kb_id, embedding_provider_id="embedding-provider"
                )
                self.fail_upload = fail_upload
                self.upload_count = 0

            async def list_documents(self, offset=0, limit=10000):
                return []

            async def upload_document(self, **_kwargs):
                if self.fail_upload:
                    raise ValueError("向量维度不匹配, 期望: 1024, 实际: 3072")
                self.upload_count += 1
                return True

            async def delete_document(self, _doc_id):
                return None

        class Manager:
            def __init__(self):
                self.helper = Helper("kb-old", True)
                self.deleted = []
                self.create_count = 0

            async def get_kb_by_name(self, _name):
                return self.helper

            async def create_kb(self, **_kwargs):
                self.create_count += 1
                self.helper = Helper("kb-new", False)
                return self.helper

            async def delete_kb(self, kb_id):
                self.deleted.append(kb_id)

        manager = Manager()
        self.coordinator.context.kb_manager = manager
        adapter = types.SimpleNamespace(knowledge_embedding_provider_id="embedding-provider")
        snapshot = self.coordinator._snapshots["server-a"]

        await self.coordinator._ensure_rag(adapter, "server-a", snapshot)

        self.assertEqual(["kb-old"], manager.deleted)
        self.assertEqual(1, manager.create_count)
        self.assertGreater(manager.helper.upload_count, 0)
        self.assertEqual("kb-new", snapshot["rag"]["kb_id"])

    async def test_native_rag_rebuilds_persisted_faiss_dimension_before_upload(self):
        class Helper:
            def __init__(self, kb_id, configured_dimension, persisted_dimension):
                self.kb = types.SimpleNamespace(
                    kb_id=kb_id, embedding_provider_id="embedding-provider"
                )
                self.vec_db = types.SimpleNamespace(
                    embedding_storage=types.SimpleNamespace(
                        dimension=configured_dimension,
                        index=types.SimpleNamespace(d=persisted_dimension),
                    )
                )
                self.upload_count = 0

            async def list_documents(self, offset=0, limit=10000):
                return []

            async def upload_document(self, **_kwargs):
                self.upload_count += 1
                return True

            async def delete_document(self, _doc_id):
                return None

        class Manager:
            def __init__(self):
                self.helper = Helper("kb-stale", 3072, 1024)
                self.deleted = []
                self.create_count = 0

            async def get_kb_by_name(self, _name):
                return self.helper

            async def create_kb(self, **_kwargs):
                self.create_count += 1
                self.helper = Helper("kb-fresh", 3072, 3072)
                return self.helper

            async def delete_kb(self, kb_id):
                self.deleted.append(kb_id)

        manager = Manager()
        self.coordinator.context.kb_manager = manager
        adapter = types.SimpleNamespace(knowledge_embedding_provider_id="embedding-provider")
        snapshot = self.coordinator._snapshots["server-a"]

        await self.coordinator._ensure_rag(adapter, "server-a", snapshot)

        self.assertEqual(["kb-stale"], manager.deleted)
        self.assertEqual(1, manager.create_count)
        self.assertGreater(manager.helper.upload_count, 0)
        self.assertEqual("kb-fresh", snapshot["rag"]["kb_id"])

    async def test_legacy_adapter_instance_uses_generic_query_after_hot_upgrade(self):
        self.coordinator._snapshots = {}

        class ConnectionManager:
            async def query(self, query_type, server_id, params=None, timeout=0):
                self.last_call = (query_type, server_id, params, timeout)
                if query_type == "knowledge_manifest":
                    return {
                        "ok": True,
                        "server_name": "Legacy Adapter Test",
                        "data": {
                            "ready": True,
                            "snapshot_id": "legacy-live",
                            "page_size": 100,
                            "generated_at_ms": 1,
                        },
                    }
                if query_type == "knowledge_page":
                    entries = (
                        [{"id": "create:track", "namespace": "create", "name": "Train Track"}]
                        if params["category"] == "items" else []
                    )
                    return {
                        "ok": True,
                        "data": {
                            "snapshot_id": params["snapshot_id"],
                            "category": params["category"],
                            "entries": entries,
                            "total": len(entries),
                            "next_cursor": -1,
                        },
                    }
                raise AssertionError(query_type)

        class LegacyAdapter:
            knowledge_sync_enabled = True
            modrinth_enrichment_enabled = False
            server_site_sync_enabled = False
            activity_region_sync_enabled = False
            knowledge_embedding_provider_id = ""

            def __init__(self):
                self.connection_manager = ConnectionManager()

            async def local_status(self):
                return {
                    "ok": True,
                    "servers": [{
                        "server_id": "minecraft",
                        "mod_version": "0.7.0",
                    }],
                }

        await self.coordinator.ensure_snapshot(LegacyAdapter(), "minecraft", timeout_seconds=2)

        info = self.coordinator._server_info["minecraft"]
        self.assertIn("knowledge_manifest", info["capabilities"])
        self.assertEqual(
            "create:track",
            self.coordinator._snapshots["minecraft"]["categories"]["items"][0]["id"],
        )
        task = self.coordinator._tasks["minecraft"]
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    async def test_status_degrades_and_sanitizes_remote_error(self):
        class Adapter:
            async def local_status(self):
                return {"ok": True, "connected_count": 1, "servers": [{"server_id": "server-a", "last_seen_at": 99}]}

            async def query_knowledge_status(self, _server_id):
                return {"ok": False, "error": "token=abc\nfailed"}

        self.coordinator._server_info["server-a"] = {"capabilities": {"knowledge_status"}, "meta": {"mod_version": "0.7.0"}}
        result = await self.coordinator.knowledge_status(Adapter(), "server-a")
        rendered = json.dumps(result, ensure_ascii=False)
        self.assertEqual("error", result["overall"])
        self.assertNotIn("token=abc", rendered)
        self.assertIn("[redacted]", rendered)

    async def test_status_reports_cached_remote_source_failure_as_degraded(self):
        class Adapter:
            async def local_status(self):
                return {"ok": True, "connected_count": 1, "servers": [{"server_id": "server-a"}]}

        self.coordinator._server_info["server-a"] = {"capabilities": set(), "meta": {}}
        self.coordinator._health["server-a"] = {
            "state": "ok", "remote_sources": {"state": "degraded", "last_error": "timeout"},
            "rag": {"state": "ok"},
        }
        result = await self.coordinator.knowledge_status(Adapter(), "server-a")
        self.assertEqual("degraded", result["overall"])


if __name__ == "__main__":
    unittest.main()
