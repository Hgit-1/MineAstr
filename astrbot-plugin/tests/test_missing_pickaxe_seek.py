"""What to survey for when the backpack has no pickaxe at all.

Round 90 lost 245 s (405 `survey_terrain` dispatches between t=544 and t=789)
walking toward trees that this seed does not have within reach. The backpack at
that moment held 7 planks, 4 sticks and a crafting table; the only missing input
for a replacement pickaxe was three cobblestone. `iron_survey_target` answered
"wood" because "no pickaxe" fell through to the default, so the Bot scanned for
the one material it did not need.

The rule this pins: the survey target is derived from the recipe the run is
actually blocked on, not from the absence of a tool.
"""
from __future__ import annotations

import importlib
import sys
import types
import unittest
from pathlib import Path

package = types.ModuleType("mineastr_seek_test")
package.__path__ = [str(Path(__file__).resolve().parents[1])]
sys.modules[package.__name__] = package
planner = importlib.import_module(f"{package.__name__}.survival_planner")
tables = importlib.import_module(f"{package.__name__}.survival_tables")


def evidence_for(**inventory):
    return {"dimension": "minecraft:overworld",
            "inventory": {f"minecraft:{k}": v for k, v in inventory.items()}}


class MissingPickaxeSeekTests(unittest.TestCase):
    def setUp(self):
        self.recipe = dict(tables.recipe("stone_pickaxe")["materials"])

    def test_the_recipe_names_the_missing_input(self):
        # Nothing may hard-code "3 cobblestone" here; the table is the source.
        self.assertIn("cobblestone", self.recipe)
        self.assertIn("stick", self.recipe)

    def test_wood_is_only_asked_for_when_wood_is_actually_missing(self):
        # Round 90's exact state: every ingredient except cobblestone is on
        # hand. Asking for wood there is 405 wasted surveys.
        evidence = evidence_for(oak_planks=7, stick=4, crafting_table=1)
        self.assertEqual(planner.iron_survey_target(evidence), tables.SURVEY_SEEK["cobblestone"],
                         "the missing input is cobblestone, not wood")

    def test_wood_is_still_asked_for_when_the_crafting_chain_is_empty(self):
        # With no planks, no sticks and no table, wood really is the next step.
        evidence = evidence_for()
        self.assertEqual(planner.iron_survey_target(evidence), "wood")

    def test_a_craftable_pickaxe_needs_no_survey_at_all(self):
        # Three cobblestone plus a table and sticks means the pickaxe can be
        # crafted now; a survey would only delay it.
        evidence = evidence_for(cobblestone=3, stick=2, crafting_table=1)
        self.assertIsNone(planner.iron_survey_target(evidence))

    def test_a_working_wooden_pickaxe_still_seeks_stone(self):
        evidence = evidence_for(wooden_pickaxe=1)
        self.assertEqual(planner.iron_survey_target(evidence), tables.SURVEY_SEEK["cobblestone"])

    def test_the_iron_stage_outranks_the_replacement_chain(self):
        # A stone pickaxe in hand means the route is at the ore, whatever the
        # cobblestone count says about spare tools.
        evidence = evidence_for(stone_pickaxe=1, cobblestone=0)
        self.assertEqual(planner.iron_survey_target(evidence), tables.SURVEY_SEEK["raw_iron"])
