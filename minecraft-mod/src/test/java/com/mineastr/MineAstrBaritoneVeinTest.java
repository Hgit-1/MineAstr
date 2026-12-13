package com.mineastr;

import net.minecraft.core.BlockPos;
import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.*;

final class MineAstrBaritoneVeinTest {
    @Test void faceClearingStaysInsideAnActualBreakNeighborhood() {
        var origin = new BlockPos(2, 43, -32);
        int count = 0;
        for (var cell : BlockPos.betweenClosed(origin.offset(-2,-2,-2),origin.offset(2,2,2))) {
            if (MineAstrBaritoneVein.inShell(origin,cell)) count++;
        }
        assertEquals(26,count);
        assertFalse(MineAstrBaritoneVein.inShell(origin,origin));
        assertFalse(MineAstrBaritoneVein.inShell(origin,origin.east(2)));
    }
    @Test void oldBreakIsNotALeadForAnotherRun() {
        assertTrue(MineAstrBaritoneVein.sameRun("surv-abc-1","surv-abc-2"));
        assertFalse(MineAstrBaritoneVein.sameRun("surv-abc-1","surv-abcd-2"));
        assertFalse(MineAstrBaritoneVein.sameRun("surv-abc-1","surv-xyz-2"));
        assertFalse(MineAstrBaritoneVein.sameRun("demo","demo-2"));
    }
    @Test void blindStairHasOnlyAShortAllowanceAtMiningDepth() {
        assertEquals(12,MineAstrBaritoneStoneProbe.blindTreadLimit(16));
        assertEquals(54,MineAstrBaritoneStoneProbe.blindTreadLimit(60));
        assertEquals(58,MineAstrBaritoneStoneProbe.blindTreadLimit(160));
    }
}
