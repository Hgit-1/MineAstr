package com.mineastr;

import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

import org.junit.jupiter.api.Test;

/**
 * The in-game build path was blocked at the server: `place_block` only accepted
 * a crafting table or a furnace, so a 3x3 shelter's wall cells were all refused
 * before vanilla interaction could run.
 */
final class MineAstrPlacePolicyTest {
    @Test
    void buildingBlocksUsedByTheShelterTaskArePlaceable() {
        // The 3x3 shelter task's own palette.
        for (String block : new String[]{"minecraft:cobblestone", "minecraft:oak_planks",
                "minecraft:stone", "minecraft:oak_log"}) {
            assertTrue(MineAstrPlacePolicy.allowed(block), block + " must be placeable");
        }
    }

    @Test
    void stationsKeepWorking() {
        assertTrue(MineAstrPlacePolicy.allowed("minecraft:crafting_table"));
        assertTrue(MineAstrPlacePolicy.allowed("minecraft:furnace"));
        assertTrue(MineAstrPlacePolicy.isStation("minecraft:crafting_table"));
        assertTrue(MineAstrPlacePolicy.isStation("minecraft:furnace"));
        assertFalse(MineAstrPlacePolicy.isStation("minecraft:cobblestone"));
    }

    @Test
    void powerAndTeleportBlocksStayRefused() {
        for (String block : new String[]{"minecraft:chest", "minecraft:shulker_box",
                "minecraft:end_portal_frame", "minecraft:tnt", "minecraft:beacon"}) {
            String refusal = MineAstrPlacePolicy.refusal(block);
            assertNotNull(refusal, block + " must stay refused");
            assertTrue(refusal.contains("不允许"), refusal);
        }
    }

    @Test
    void unknownBlocksAndMalformedIdsAreRefusedWithAReason() {
        assertNotNull(MineAstrPlacePolicy.refusal("minecraft:diamond_pickaxe"));
        assertNotNull(MineAstrPlacePolicy.refusal("cobblestone"));
        assertNotNull(MineAstrPlacePolicy.refusal(""));
        assertNotNull(MineAstrPlacePolicy.refusal(null));
        assertNull(MineAstrPlacePolicy.refusal("minecraft:cobblestone"));
    }

    @Test
    void everyMaterialOfEveryBuildTaskIsPlaceable() {
        // The palette has to cover the authored build tasks, or a plan passes its
        // offline validation and is then refused at the placement gate. `oak_fence`
        // was missing, which silently blocked both the bridge and the fence task.
        for (String block : new String[]{
                "minecraft:cobblestone",                 // shelter, cottage
                "minecraft:oak_door", "minecraft:glass_pane", "minecraft:oak_planks",  // cottage
                "minecraft:oak_fence",                   // bridge, fence ring
                "minecraft:oak_stairs",                  // staircase
                "minecraft:oak_slab"}) {                 // roof cap
            assertTrue(MineAstrPlacePolicy.allowed(block), block + " must be placeable");
        }
    }

    @Test
    void fencesFromEveryWoodTypeArePlaceable() {
        for (String wood : new String[]{"oak", "spruce", "birch", "jungle", "acacia",
                "dark_oak", "mangrove", "cherry"}) {
            assertTrue(MineAstrPlacePolicy.allowed("minecraft:" + wood + "_fence"), wood);
        }
    }

    @Test
    void thePaletteIsNotAWhitelistOfEverything() {
        // A guard against the table being widened to a blanket "any item".
        assertTrue(MineAstrPlacePolicy.buildable().size() < 64,
                "the placeable set must stay a curated palette");
        assertFalse(MineAstrPlacePolicy.buildable().contains("minecraft:chest"));
    }
}
