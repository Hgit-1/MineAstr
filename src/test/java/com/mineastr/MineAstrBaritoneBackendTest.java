package com.mineastr;

import net.minecraft.world.phys.Vec3;
import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

final class MineAstrBaritoneBackendTest {
    @Test
    void verifiesSurveyTurnAcrossYawWrap() {
        assertTrue(MineAstrBaritoneBackend.yawMatches(-179, 181));
        assertTrue(MineAstrBaritoneBackend.yawMatches(178, -179));
        assertFalse(MineAstrBaritoneBackend.yawMatches(90, 180));
        assertFalse(MineAstrBaritoneBackend.yawMatches(Float.NaN, 0));
    }

    @Test
    void mineralSurveyCanFollowVisibleSlopesWithoutChangingWorksiteRange() {
        assertTrue(MineAstrBaritoneBackend.surveyElevation("stone", -6));
        assertTrue(MineAstrBaritoneBackend.surveyElevation("iron_ore", 2));
        assertFalse(MineAstrBaritoneBackend.surveyElevation("iron_ore", -7));
        assertFalse(MineAstrBaritoneBackend.surveyElevation("coal_ore", 3));
        assertFalse(MineAstrBaritoneBackend.surveyElevation("wood", -2));
        assertTrue(MineAstrBaritoneBackend.surveyElevation("worksite", -1));
        assertFalse(MineAstrBaritoneBackend.surveyElevation("worksite", -2));
    }

    @Test
    void surveyRejectsAnUnloadedIntermediateChunkEvenWithLoadedEndpoints() {
        Vec3 from = new Vec3(-0.1, 100, 15.5);
        Vec3 to = new Vec3(32.5, 90, 16.5);
        assertFalse(MineAstrBaritoneBackend.loadedRayChunks(from, to, (x, z) -> x != 0 || z != 1));
        assertFalse(MineAstrBaritoneBackend.loadedRayChunks(to, from, (x, z) -> x != -1));
        assertTrue(MineAstrBaritoneBackend.loadedRayChunks(from, to, (x, z) -> x >= -1 && x <= 2 && z >= 0 && z <= 1));
    }

    @Test
    void onlyMineralFallbackPrefersLowerVisibleTerrainAtEqualDistance() {
        assertTrue(MineAstrBaritoneBackend.surveyStandScore("stone", -2, 81)
                > MineAstrBaritoneBackend.surveyStandScore("stone", 1, 81));
        assertEquals(81.0, MineAstrBaritoneBackend.surveyStandScore("wood", -1, 81));
        assertEquals(-81.0, MineAstrBaritoneBackend.surveyStandScore("worksite", -1, 81));
    }

    @Test
    void escapePrefersVisibleDryGroundOverAnAdjacentCanopyStep() {
        assertTrue(MineAstrBaritoneBackend.escapeStandScore(9, false)
                > MineAstrBaritoneBackend.escapeStandScore(1, true));
        assertTrue(MineAstrBaritoneBackend.escapeStandScore(1, true)
                > MineAstrBaritoneBackend.escapeStandScore(5, true));
    }

    @Test
    void canopySurveyPrefersDryExitAndLowerFartherViewpoints() {
        assertTrue(MineAstrBaritoneBackend.canopySurveyScore(2, 1, false)
                > MineAstrBaritoneBackend.canopySurveyScore(36, -4, true));
        assertTrue(MineAstrBaritoneBackend.canopySurveyScore(16, -2, true)
                > MineAstrBaritoneBackend.canopySurveyScore(16, 0, true));
        assertTrue(MineAstrBaritoneBackend.canopySurveyScore(16, 0, true)
                > MineAstrBaritoneBackend.canopySurveyScore(1, 0, true));
    }

    @Test
    void boundsTimeoutForTurnsAndShortSurveyWalks() {
        assertEquals(3, MineAstrBaritoneBackend.surveyTimeoutSeconds(true, 0));
        assertEquals(6, MineAstrBaritoneBackend.surveyTimeoutSeconds(false, 4));
        assertEquals(11, MineAstrBaritoneBackend.surveyTimeoutSeconds(false, 144));
        assertEquals(12, MineAstrBaritoneBackend.surveyTimeoutSeconds(false, 4096));
    }

    @Test
    void localSurveyOnlySamplesForwardHorizontalSector() {
        assertTrue(MineAstrBaritoneBackend.inSurveySector(0, new Vec3(1, -1, 2)));
        assertFalse(MineAstrBaritoneBackend.inSurveySector(0, new Vec3(2, -1, 1)));
        assertFalse(MineAstrBaritoneBackend.inSurveySector(0, new Vec3(0, 0, -1)));
        assertFalse(MineAstrBaritoneBackend.inSurveySector(0, new Vec3(0, -1, 0)));
        assertTrue(MineAstrBaritoneBackend.inSurveySector(180, new Vec3(0, 1, -1)));
    }
}
