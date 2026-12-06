import unittest

from task_graph import MAX_NODES, PlanError, action, compile_graph


def inventory(item, count=1):
    return {"kind": "inventory_at_least", "item": f"minecraft:{item}", "count": count}


IRON = inventory("iron_ingot", 3)
GOAL = inventory("iron_pickaxe")


def node(name, output, *requirements):
    return {
        "id": name,
        "title": name,
        "requires": list(requirements),
        "produces": [output],
        "done_when": [output],
        "actions": [{"op": "survey_terrain"}],
        "budget": {"attempts": 1, "seconds": 20},
    }


def plan(*nodes):
    return {"schema_version": 1, "nodes": list(nodes)}


class GraphConnectionTests(unittest.TestCase):
    def test_ordered_providers_switch_and_emit_only_selected_edge(self):
        options = ["z_first", "a_backup"]
        raw = plan(node("a_backup", inventory("iron_ingot", 5)),
                   node("tool", GOAL, {"fact": IRON, "from_any": options}),
                   node("z_first", IRON))
        for unavailable, selected in ((None, "z_first"), ({"z_first", "old_plan_node"}, "a_backup")):
            with self.subTest(unavailable=unavailable):
                compiled = compile_graph(raw, {}, GOAL, unavailable=unavailable)
                self.assertEqual([item["id"] for item in compiled], [selected, "tool"])
                self.assertEqual(compiled[-1]["depends_on"], [selected])
                self.assertEqual(compiled[-1]["requires"], [{"fact": IRON, "from_any": options}])
                self.assertEqual(compiled[-1]["provider_options"], [
                    {"requirement_index": 0, "options": options, "selected": selected},
                ])
                self.assertEqual(compiled[-1]["done_when"], [GOAL])
        with self.assertRaises(PlanError):
            compile_graph(raw, {}, GOAL, unavailable=options)

    def test_provider_switch_prunes_unshared_dependencies(self):
        fuel = inventory("coal")
        initial = {"inventory": {"minecraft:stick": 1}}
        raw = plan(node("fuel", fuel), node("primary", IRON, {"fact": fuel, "from": "fuel"}),
                   node("backup", IRON), node("tool", GOAL, {"fact": inventory("stick")},
                                             {"fact": IRON, "from_any": ["primary", "backup"]}))
        self.assertEqual([item["id"] for item in compile_graph(raw, initial, GOAL)], ["fuel", "primary", "tool"])
        switched = compile_graph(raw, initial, GOAL, unavailable={"fuel"})
        self.assertEqual([item["id"] for item in switched], ["backup", "tool"])
        self.assertEqual(switched[-1]["provider_options"][0]["requirement_index"], 1)

    def test_references_in_unused_options_are_validated(self):
        candidates = [("missing", None), ("tool", None), ("other_item", inventory("raw_iron", 3)),
                      ("too_little", inventory("iron_ingot", 2))]
        for name, output in candidates:
            with self.subTest(option=name):
                # The consumer itself produces IRON too, so self-dependency must be rejected explicitly.
                tool = node("tool", GOAL, {"fact": IRON, "from_any": ["primary", name]})
                tool["produces"].append(IRON)
                tool["done_when"].append(IRON)
                others = [node(name, output)] if output is not None else []
                with self.assertRaises(PlanError):
                    compile_graph(plan(tool, node("primary", IRON), *others), {}, GOAL, unavailable={name})

    def test_from_any_requires_a_bounded_distinct_list_and_excludes_from(self):
        requirements = [
            {"from_any": []}, {"from_any": "smelt"}, {"from_any": ["smelt", "smelt"]},
            {"from_any": ["Bad id"]}, {"from_any": ["smelt"], "from": "smelt"},
            {"from_any": [f"source_{index}" for index in range(MAX_NODES)]},
        ]
        for requirement in requirements:
            with self.subTest(requirement=requirement), self.assertRaises(PlanError):
                compile_graph(plan(node("tool", GOAL, {"fact": IRON, **requirement}), node("smelt", IRON)), {}, GOAL)

    def test_selected_edges_are_checked_for_cycles(self):
        for options in (["independent", "cyclic"], ["cyclic", "independent"]):
            with self.subTest(options=options):
                raw = plan(node("tool", GOAL, {"fact": IRON, "from_any": options}),
                           node("independent", IRON), node("cyclic", IRON, {"fact": GOAL, "from": "tool"}))
                if options[0] == "independent":
                    self.assertEqual([item["id"] for item in compile_graph(raw, {}, GOAL)], ["independent", "tool"])
                    with self.assertRaisesRegex(PlanError, "循环"):
                        compile_graph(raw, {}, GOAL, unavailable={"independent"})
                else:
                    with self.assertRaisesRegex(PlanError, "循环"):
                        compile_graph(raw, {}, GOAL)
                    self.assertEqual([item["id"] for item in compile_graph(raw, {}, GOAL, unavailable={"cyclic"})],
                                     ["independent", "tool"])

    def test_implicit_uniqueness_and_strict_from_are_preserved(self):
        providers = (node("primary", IRON), node("backup", IRON))
        initial = {"inventory": {"minecraft:iron_ingot": 3}}
        implicit = plan(node("tool", GOAL, {"fact": IRON}), *providers)
        with self.assertRaises(PlanError):
            compile_graph(implicit, {}, GOAL, unavailable={"primary"})
        self.assertEqual(compile_graph(implicit, initial, GOAL)[0]["depends_on"], [])
        for selector in ({"from": "primary"}, {"from_any": ["primary"]}):
            with self.subTest(selector=selector):
                explicit = plan(node("tool", GOAL, {"fact": IRON, **selector}), *providers)
                self.assertEqual(compile_graph(explicit, initial, GOAL)[-1]["depends_on"], ["primary"])
                with self.assertRaises(PlanError):
                    compile_graph(explicit, initial, GOAL, unavailable={"primary"})

    def test_excluding_provider_does_not_waive_output_proof(self):
        primary = node("primary", IRON)
        primary["done_when"] = [inventory("iron_ingot", 2)]
        tool = node("tool", GOAL, {"fact": IRON, "from_any": ["primary", "backup"]})
        with self.assertRaises(PlanError):
            compile_graph(plan(tool, primary, node("backup", IRON)), {}, GOAL, unavailable={"primary"})
        with self.assertRaises(PlanError):
            compile_graph(plan(node("source", IRON)), {}, GOAL)
        with self.assertRaises(PlanError):
            compile_graph(plan(node("tool", GOAL)), {}, GOAL, unavailable={"tool"})

    def test_local_action_parameters_are_whitelisted(self):
        for op in ("soil_staircase", "cave_enter", "cave_inspect", "cave_exit"):
            with self.subTest(op=op):
                self.assertEqual(action({"op": op}), {"op": op})
                for key in ("target", "seek"):
                    with self.assertRaises(PlanError):
                        action({"op": op, key: "stone"})
        for op in ("survey_terrain", "explore"):
            with self.subTest(op=op):
                self.assertEqual(action({"op": op}), {"op": op})
                for seek in ("wood", "stone", "iron_ore", "coal_ore"):
                    self.assertEqual(action({"op": op, "seek": seek}), {"op": op, "seek": seek})
                with self.assertRaises(PlanError):
                    action({"op": op, "seek": "diamond_ore"})
