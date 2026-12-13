package com.mineastr;

import net.minecraft.core.BlockPos;
import org.junit.jupiter.api.Test;

import java.util.List;

import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

final class MineAstrBaritoneStoneProbeTest {
    @Test
    void aTurnCannotReuseAnyRecordedColumnAtAnotherDepth() {
        var route = List.of(new BlockPos(0, 67, 0), new BlockPos(1, 66, 0), new BlockPos(1, 65, 1));
        assertTrue(MineAstrBaritoneStoneProbe.recordedColumn(route, new BlockPos(1, 64, 0)));
        assertFalse(MineAstrBaritoneStoneProbe.recordedColumn(route, new BlockPos(0, 64, 1)));
    }

    @Test
    void confirmedCutsSurviveToolChangesWithoutHidingCavesOnOtherLevels() {
        var feet = new BlockPos(5, 22, -1);
        var oldCuts = java.util.Set.of(feet.above());
        assertTrue(MineAstrBaritoneStoneProbe.artificialStandingSpace(oldCuts, feet));
        assertTrue(MineAstrBaritoneStoneProbe.artificialStandingSpace(oldCuts, feet.above()));
        assertFalse(MineAstrBaritoneStoneProbe.artificialStandingSpace(oldCuts, feet.above(4)));
        assertFalse(MineAstrBaritoneStoneProbe.artificialStandingSpace(oldCuts, feet.east()));
    }

    @Test
    void treadArrivalRejectsItsEdgeAndAdjacentSnow() {
        var tread = new BlockPos(7, 98, -9);
        assertTrue(MineAstrBaritoneStoneProbe.centered(7.53, -8.44, tread));
        assertFalse(MineAstrBaritoneStoneProbe.centered(7.93, -8.515, tread));
        assertFalse(MineAstrBaritoneStoneProbe.centered(8.2107, -8.515, tread));
    }

    @Test
    void driftRemainsBoundedAndRequiresExplicitRequest() {
        assertTrue(MineAstrBaritoneStoneProbe.treadLimit(60, false) == 54);
        assertTrue(MineAstrBaritoneStoneProbe.treadLimit(60, true) == 104);
        assertTrue(MineAstrBaritoneStoneProbe.treadLimit(16, true) == 62);
    }

    @Test
    void forwardFaceRemainsSafeAtAllowedTreadOvershoot() {
        BlockPos next = new BlockPos(1, 65, 0);
        var body = new net.minecraft.world.phys.AABB(.38, 65, .2, .98, 66.8, .8);
        assertTrue(MineAstrBaritoneStoneProbe.clearOfCut(body, next));
        assertTrue(MineAstrBaritoneStoneProbe.clearOfCut(body, next.above()));
        assertFalse(MineAstrBaritoneStoneProbe.clearOfCut(body.move(.03, 0, 0), next));
        assertFalse(MineAstrBaritoneStoneProbe.clearOfCut(body.move(.02, 0, 0), next.below()));
    }

    @Test
    void individualTreadWalkCannotGoDiagonalOrSkipALevel() {
        var from = new BlockPos(1, 65, 1);
        var turn = new BlockPos(0, 64, 1);
        assertTrue(MineAstrBaritoneStoneProbe.walkOffset(from, turn));
        assertTrue(MineAstrBaritoneStoneProbe.walkOffset(from, from.east()));
        assertFalse(MineAstrBaritoneStoneProbe.walkOffset(from, from.below()));
        assertTrue(MineAstrBaritoneStoneProbe.walkOffset(turn, from));
        assertFalse(MineAstrBaritoneStoneProbe.walkOffset(from, new BlockPos(0, 64, 0)));
        assertFalse(MineAstrBaritoneStoneProbe.walkOffset(from, new BlockPos(0, 63, 1)));
        assertFalse(MineAstrBaritoneStoneProbe.walkColumn(from, turn, new BlockPos(1, 65, 0)));
    }
}
