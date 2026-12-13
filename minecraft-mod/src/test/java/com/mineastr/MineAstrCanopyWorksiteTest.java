package com.mineastr;

import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.*;

final class MineAstrCanopyWorksiteTest {
    @Test void supportedNaturalLeavesAreUsableButDecayingLeavesAreNot() {
        assertTrue(MineAstrSurvival.supportsLeafStation(true, true, false, 1));
        assertTrue(MineAstrSurvival.supportsLeafStation(true, true, false, 6));
        assertFalse(MineAstrSurvival.supportsLeafStation(true, true, false, 7));
        assertTrue(MineAstrSurvival.supportsLeafStation(true, true, true, 7));
    }

    @Test void neitherPersistentNorSupportedLeavesMayBeWetOrHaveHoles() {
        for (boolean persistent : new boolean[]{false, true}) {
            assertFalse(MineAstrSurvival.supportsLeafStation(false, true, persistent, 1));
            assertFalse(MineAstrSurvival.supportsLeafStation(true, false, persistent, 1));
        }
    }
}
