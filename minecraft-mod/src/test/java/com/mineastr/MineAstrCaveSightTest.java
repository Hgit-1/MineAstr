package com.mineastr;

import net.minecraft.SharedConstants;
import net.minecraft.core.BlockPos;
import net.minecraft.server.Bootstrap;
import net.minecraft.world.level.EmptyBlockGetter;
import net.minecraft.world.level.block.Blocks;
import net.minecraft.world.level.block.SlabBlock;
import net.minecraft.world.level.block.state.BlockState;
import net.minecraft.world.level.block.state.properties.SlabType;
import net.minecraft.world.phys.Vec3;
import net.minecraft.world.phys.shapes.CollisionContext;
import net.minecraft.world.phys.shapes.Shapes;
import net.minecraft.world.phys.shapes.VoxelShape;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;

import java.util.HashSet;
import java.util.function.Function;

import static org.junit.jupiter.api.Assertions.*;

final class MineAstrCaveSightTest {
    private static final BlockPos BARRIER = new BlockPos(1, 64, 0), ORE = BARRIER.east();
    private static final Vec3 EYE = new Vec3(.5, 64.45, .5);

    @BeforeAll static void registries() { MineAstrBlockTestWorld.registries(); }

    private static Function<BlockPos, VoxelShape> foreground(BlockState state, boolean optical) {
        return p -> {
            if (p.equals(ORE)) return Shapes.block();
            if (!p.equals(BARRIER)) return Shapes.empty();
            return optical ? MineAstrOpticalResourceDetection.opticalShape(state, EmptyBlockGetter.INSTANCE, p, CollisionContext.empty())
                    : state.getShape(EmptyBlockGetter.INSTANCE, p);
        };
    }

    @Test void aTransparentForegroundTransmitsSightButKeepsItsOwnPhysicalShape() {
        for (var block : java.util.List.of(Blocks.GLASS, Blocks.TINTED_GLASS, Blocks.RED_STAINED_GLASS,
                Blocks.ICE, Blocks.SLIME_BLOCK, Blocks.HONEY_BLOCK)) {
            var state = block.defaultBlockState();
            assertEquals(ORE, MineAstrOpticalResourceDetection.firstHit(EYE, Vec3.atCenterOf(ORE), foreground(state, true)).getBlockPos());
            assertEquals(BARRIER, MineAstrOpticalResourceDetection.firstHit(EYE, Vec3.atCenterOf(ORE), foreground(state, false)).getBlockPos());
        }
        for (var block : java.util.List.of(Blocks.RED_STAINED_GLASS_PANE, Blocks.WATER))
            assertTrue(MineAstrOpticalResourceDetection.visibleTarget(EYE, ORE, null, 5, foreground(block.defaultBlockState(), true)));
    }

    @Test void aWaterloggedSlabRevealsOnlyItsGapAndADoubleSlabIsAWall() {
        var slab = Blocks.STONE_SLAB.defaultBlockState().setValue(SlabBlock.TYPE, SlabType.BOTTOM).setValue(SlabBlock.WATERLOGGED, true);
        var gap = foreground(slab, true);
        assertEquals(BARRIER, MineAstrOpticalResourceDetection.firstHit(EYE, Vec3.atCenterOf(ORE), gap).getBlockPos());
        assertTrue(MineAstrOpticalResourceDetection.visibleTarget(EYE, ORE, new Vec3(1,0,0), 4, gap));
        assertFalse(MineAstrOpticalResourceDetection.visibleTarget(EYE, ORE, new Vec3(-1,0,0), 4, gap));
        assertFalse(MineAstrOpticalResourceDetection.visibleTarget(EYE, ORE, null, 1, gap));
        for (var state : java.util.List.of(slab.setValue(SlabBlock.TYPE, SlabType.DOUBLE), Blocks.STONE.defaultBlockState(), Blocks.LAVA.defaultBlockState()))
            assertFalse(MineAstrOpticalResourceDetection.visibleTarget(EYE, ORE, null, 4, foreground(state, true)));
    }

    @Test void missingIntermediateChunkStopsTheRayButMissingGeometryBeyondTheHitDoesNot() {
        var far = new BlockPos(32, 64, 0);
        var reads = new HashSet<Integer>();
        Function<BlockPos,VoxelShape> withGap = p -> { reads.add(p.getX() >> 4); return p.getX() >> 4 == 1 ? null
                : p.equals(far) ? Shapes.block() : Shapes.empty(); };
        assertNull(MineAstrOpticalResourceDetection.firstHit(EYE, Vec3.atCenterOf(far), withGap));
        assertFalse(reads.contains(2), "don't inspect ids across the gap");
        assertEquals(ORE, MineAstrOpticalResourceDetection.firstHit(EYE, Vec3.atCenterOf(far),
                p -> p.equals(ORE) ? Shapes.block() : withGap.apply(p)).getBlockPos());
    }

    @Test void whileWalkingTheScanCoversFootLevelOreButNeverQueriesIronBehindAWall() {
        var feet = new Vec3(.5, 64, .5);
        var scan = new MineAstrCaveScan(0, feet);
        assertEquals(-1, scan.advance(2, feet));
        var lowFace = new BlockPos(0,64,2);
        var eye = feet.add(0,1.62,0);
        var hits = new HashSet<BlockPos>();
        for (int i = 0; i < 12; i++) {
            int slice = scan.advance(2L * i + 2, feet.add(0,0,.25 * (i+1)));
            assertEquals(i, slice);
            assertEquals(-1, scan.advance(2L * i + 2, feet.add(0,0,.25 * (i+2))));
            hits.addAll(MineAstrCaveScan.visibleSlice(slice, eye, p -> p.equals(lowFace) ? Shapes.block() : Shapes.empty(), lowFace::equals));
            assertTrue(MineAstrCaveScan.visibleSlice(slice, eye, p -> p.getZ() == 1 || p.equals(lowFace) ? Shapes.block() : Shapes.empty(),
                    p -> { assertNotEquals(lowFace, p); return false; }).isEmpty());
        }
        assertEquals(java.util.Set.of(lowFace), hits);
    }
}
