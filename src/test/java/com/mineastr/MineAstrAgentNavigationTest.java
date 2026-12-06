package com.mineastr;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

import net.minecraft.core.BlockPos;
import org.junit.jupiter.api.Test;

final class MineAstrAgentNavigationTest {
    // The Java side and the JS side must agree on what a score *means*. The JS
    // side vetoes at 80; the old test pinned enclosureConfidence(4,4,false) == 85
    // and called that a valid strong structure, i.e. two languages disagreeing
    // about the same number. These tests now assert the shape of the function
    // (monotonic in walls, monotonic in roof height, door raises the score)
    // instead of a literal, and record that the veto band is reachable only
    // through an unambiguously built envelope.
    @Test
    void enclosureScoreIsMonotonicAndBounded() {
        int previous = -1;
        for (int walls = 0; walls <= 6; walls++) {
            int score = MineAstrAgentManager.enclosureConfidence(walls, 4, false);
            assertTrue(score >= previous, "more walls never lower the score (walls=" + walls + ")");
            assertTrue(score >= 0 && score <= 100, "the score is a percentage");
            previous = score;
        }
        int shallowRoof = MineAstrAgentManager.enclosureConfidence(4, 4, false);
        int deepRoof = MineAstrAgentManager.enclosureConfidence(4, 8, false);
        assertTrue(shallowRoof >= deepRoof, "a closer roof is at least as enclosed as a distant one");
        assertTrue(MineAstrAgentManager.enclosureConfidence(4, 4, true)
                > MineAstrAgentManager.enclosureConfidence(4, 4, false),
                "a door within reach raises the score");
    }

    @Test
    void anOpenPocketNeverReachesTheJsVetoThreshold() {
        // `structure_confidence >= 80` is an absolute veto in the agent. Only a
        // fully walled, roofed pocket with a door may cross it; anything weaker
        // must stay strictly below so the Bot can still cut its own shaft.
        for (int walls = 0; walls <= 2; walls++) {
            for (int roof = 0; roof <= 8; roof++) {
                assertTrue(MineAstrAgentManager.enclosureConfidence(walls, roof, false) < 80,
                        "walls=" + walls + " roof=" + roof + " must not veto");
            }
        }
        assertEquals(20, MineAstrAgentManager.enclosureConfidence(4, 0, false),
                "no roof is not an enclosure");
    }

    @Test
    void naturalRockIsNeverTreatedAsConstruction() {
        // The exact materials the diagnostic found scoring >= 80 in rounds
        // 43-48 and 52-53 while the Bot tried to cut its own shaft.
        for (String natural : new String[]{
                "minecraft:stone", "minecraft:deepslate", "minecraft:andesite",
                "minecraft:diorite", "minecraft:granite", "minecraft:tuff",
                "minecraft:dirt", "minecraft:gravel", "minecraft:sand",
                "minecraft:copper_ore", "minecraft:deepslate_iron_ore",
                "minecraft:raw_copper_block", "minecraft:cobblestone"}) {
            assertFalse(MineAstrTools.isLikelyConstructed(natural),
                    natural + " is natural rock, not a built material");
        }
    }

    @Test
    void workedBlocksRemainConstructed() {
        for (String built : new String[]{
                "minecraft:polished_andesite", "minecraft:stone_bricks",
                "minecraft:andesite_stairs", "minecraft:oak_door",
                "minecraft:copper_block", "minecraft:deepslate_tiles"}) {
            assertTrue(MineAstrTools.isLikelyConstructed(built),
                    built + " is a worked material");
        }
    }

    @Test
    void enclosedGeometryScoresHighlyWithoutUsingMaterialNames() {
        assertTrue(MineAstrAgentManager.enclosureConfidence(4, 4, false) > 70);
        assertTrue(MineAstrAgentManager.enclosureConfidence(4, 4, true) > 80);
        assertTrue(MineAstrAgentManager.enclosureConfidence(3, 7, false) > 50);
    }

    @Test
    void openTerrainAndIncompleteCavesRemainLowConfidence() {
        assertEquals(20, MineAstrAgentManager.enclosureConfidence(2, 4, false));
        assertEquals(55, MineAstrAgentManager.enclosureConfidence(2, 4, true));
        assertEquals(20, MineAstrAgentManager.enclosureConfidence(4, 0, false));
    }

    @Test
    void criticalCollisionAndDoorsBeatCoordinateIterationOrder() {
        double ordinaryNear = MineAstrAgentManager.navigationCandidatePriority(1, false, false, false);
        double collidingFar = MineAstrAgentManager.navigationCandidatePriority(100, true, false, false);
        double doorFar = MineAstrAgentManager.navigationCandidatePriority(100, false, true, false);
        assertTrue(collidingFar < ordinaryNear);
        assertTrue(doorFar < ordinaryNear);
    }

    @Test
    void embeddedFloorRecoveryPrefersLiftingOntoTheSameIndoorPlatform() {
        BlockPos origin = new BlockPos(843, 73, -221);
        BlockPos target = new BlockPos(841, 74, -221);
        BlockPos selected = MineAstrAgentManager.nearestSafeUnembedPosition(
                origin, target, candidate -> candidate.equals(origin.above())
                        || candidate.equals(origin.offset(1, -1, 0)));

        assertEquals(origin.above(), selected);
        assertTrue(MineAstrAgentManager.unembedCandidateScore(origin, target, origin.above())
                < MineAstrAgentManager.unembedCandidateScore(origin, target, origin.offset(1, -1, 0)));
    }

    @Test
    void equalHeightRecoveryFavorsTheNavigationTargetDirection() {
        BlockPos origin = new BlockPos(10, 64, 10);
        BlockPos target = new BlockPos(20, 64, 10);
        BlockPos selected = MineAstrAgentManager.nearestSafeUnembedPosition(
                origin, target, candidate -> candidate.equals(origin.east()) || candidate.equals(origin.west()));

        assertEquals(origin.east(), selected);
    }

    @Test
    void directCollisionEscapeIsOnlyAllowedAsABoundedVerticalLift() {
        BlockPos origin = new BlockPos(5, 70, 5);
        assertTrue(MineAstrAgentManager.isDirectVerticalUnembed(origin, origin.above(), true));
        assertTrue(MineAstrAgentManager.isDirectVerticalUnembed(origin, origin.above(2), true));
        assertFalse(MineAstrAgentManager.isDirectVerticalUnembed(origin, origin.above(3), true));
        assertFalse(MineAstrAgentManager.isDirectVerticalUnembed(origin, origin.east().above(), true));
        assertFalse(MineAstrAgentManager.isDirectVerticalUnembed(origin, origin.above(), false));
    }
}
