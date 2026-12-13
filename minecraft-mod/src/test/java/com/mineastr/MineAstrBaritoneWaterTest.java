package com.mineastr;

import net.minecraft.core.BlockPos;
import org.junit.jupiter.api.Test;

import java.util.HashSet;
import java.util.Set;

import static org.junit.jupiter.api.Assertions.*;

final class MineAstrBaritoneWaterTest {
    private static final BlockPos START = new BlockPos(0, 63, 0);

    @Test
    void routesToSurfaceWithoutAnOppositeShore() {
        Set<BlockPos> water = Set.of(START.east(), START.east(2), START.east(3));
        var step = MineAstrBaritoneWater.next(START.above(), false, START.east(3), true, water::contains,
                p -> { throw new AssertionError("A surface goal must not require a shore"); });
        assertEquals(new MineAstrBaritoneWater.Step(START.east(), true), step);
        assertEquals(new MineAstrBaritoneWater.Step(START.east(3), true),
                MineAstrBaritoneWater.next(START.east(3), true, START.east(3), true, water::contains, p -> false));
    }

    @Test
    void continuesLocallyWithoutProbingDistantWater() {
        var queried = new HashSet<BlockPos>();
        var step = MineAstrBaritoneWater.next(START, true, START.east(40), true, p -> {
            queried.add(p);
            return p.getZ() == START.getZ() && p.getX() >= START.getX();
        }, p -> false);
        assertEquals(new MineAstrBaritoneWater.Step(START.east(), true), step);
        assertTrue(queried.stream().allMatch(p -> p.getX() <= 6));
    }

    @Test
    void pathsCannotJumpAFlowingOrUnloadedCellOrACorner() {
        assertNull(MineAstrBaritoneWater.next(START, true, START.east(2), true,
                Set.of(START, START.east(2))::contains, p -> false));
        assertNull(MineAstrBaritoneWater.next(START, true, START.east().south(), true,
                Set.of(START, START.east().south())::contains, p -> false));
    }

    @Test
    void detoursThroughConnectedCardinalCells() {
        BlockPos target = START.east(2);
        Set<BlockPos> water = Set.of(START, START.south(), START.south().east(), target.south(), target);
        assertEquals(new MineAstrBaritoneWater.Step(START.south(), true),
                MineAstrBaritoneWater.next(START, true, target, true, water::contains, p -> false));
    }

    @Test
    void walksToANearbyDryEntryAndCanLeaveThroughAOneBlockBank() {
        Set<BlockPos> water = Set.of(START.east(2), START.east(3));
        assertEquals(new MineAstrBaritoneWater.Step(START.east().above(), false),
                MineAstrBaritoneWater.entry(START.above(), START.east(3), water::contains, START.east().above()::equals));
        BlockPos bank = START.east(4).above();
        assertEquals(new MineAstrBaritoneWater.Step(bank, false),
                MineAstrBaritoneWater.next(START.east(3), true, bank, false, water::contains, bank::equals));
        assertNull(MineAstrBaritoneWater.next(START.east(3), true, bank.above(), false,
                water::contains, bank.above()::equals));
    }

    @Test
    void shorePathCanUseAnEntryAndExitThatAreNotInADirectLine() {
        BlockPos target = START.east(3).above();
        var reachable = Set.of(START, START.south(), START.south().east(), START.south().east(2),
                START.south().east(3), target);
        var path = MineAstrBaritoneFootpaths.route(START, target, (a, b) -> reachable.contains(b));
        assertEquals(START.south(), path.getFirst());
        assertEquals(target, path.getLast());
        assertTrue(MineAstrBaritoneFootpaths.route(START, target, (a, b) -> reachable.contains(b)
                && !b.equals(START.south().east(2))).isEmpty());
    }

    @Test
    void diveRequiresEveryCellOfTheSameShortSourceColumn() {
        assertTrue(MineAstrBaritoneWater.diveColumn(START, START.below(2), p -> true));
        assertTrue(MineAstrBaritoneWater.diveColumn(START, START.below(3), p -> true));
        assertFalse(MineAstrBaritoneWater.diveColumn(START, START.below(), p -> true));
        assertFalse(MineAstrBaritoneWater.diveColumn(START, START.below(4), p -> true));
        assertFalse(MineAstrBaritoneWater.diveColumn(START, START.below(2).east(), p -> true));
        assertFalse(MineAstrBaritoneWater.diveColumn(START, START.below(2), p -> !p.equals(START.below())));
    }

    @Test
    void descentCutsOffAtTheAirReserve() {
        assertTrue(MineAstrBaritoneWater.descentAir(226, 300));
        assertFalse(MineAstrBaritoneWater.descentAir(225, 300));
        assertFalse(MineAstrBaritoneWater.descentAir(0, 300));
    }

    @Test
    void observationsRequireDistinctConsecutiveServerTicks() {
        var arrival = new MineAstrBaritoneWater.Arrival();
        arrival.observe(10, true, false);
        assertTrue(arrival.reachedDepth());
        arrival.observe(11, false, true);
        arrival.observe(11, false, true);
        arrival.observe(11, false, true);
        assertFalse(arrival.stable());
        arrival.observe(12, false, true);
        arrival.observe(13, false, false);
        arrival.observe(14, false, true);
        arrival.observe(16, false, true);
        arrival.observe(17, false, true);
        assertFalse(arrival.stable());
        arrival.observe(18, false, true);
        assertTrue(arrival.stable());
    }

    @Test
    void travelSurveyAndRetreatCanSwitchToSurfaceMovementButNotResourceActions() {
        assertTrue(MineAstrBaritoneWater.navigates("retreat"));
        assertTrue(MineAstrBaritoneWater.navigates("goto"));
        assertTrue(MineAstrBaritoneWater.navigates("survey"));
        assertFalse(MineAstrBaritoneWater.navigates("dig"));
        assertFalse(MineAstrBaritoneWater.navigates("collect"));
        assertFalse(MineAstrBaritoneWater.navigates("collect_iron"));
    }
}
