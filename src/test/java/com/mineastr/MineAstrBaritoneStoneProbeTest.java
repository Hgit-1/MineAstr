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
    void treadArrivalRejectsItsEdgeAndAdjacentSnow() {
        var tread = new BlockPos(7, 98, -9);
        assertTrue(MineAstrBaritoneStoneProbe.centered(7.53, -8.44, tread));
        assertFalse(MineAstrBaritoneStoneProbe.centered(7.93, -8.515, tread));
        assertFalse(MineAstrBaritoneStoneProbe.centered(8.2107, -8.515, tread));
    }

    @Test
    void individualTreadWalkCannotGoDiagonalOrSkipALevel() {
        var from = new BlockPos(1, 65, 1);
        var turn = new BlockPos(0, 64, 1);
        assertTrue(MineAstrBaritoneStoneProbe.walkOffset(from, turn));
        assertTrue(MineAstrBaritoneStoneProbe.walkOffset(turn, from));
        assertFalse(MineAstrBaritoneStoneProbe.walkOffset(from, new BlockPos(0, 64, 0)));
        assertFalse(MineAstrBaritoneStoneProbe.walkOffset(from, new BlockPos(0, 63, 1)));
        assertFalse(MineAstrBaritoneStoneProbe.walkColumn(from, turn, new BlockPos(1, 65, 0)));
    }
}
