package com.mineastr;

import net.minecraft.core.BlockPos;
import net.minecraft.core.Direction;
import net.minecraft.world.level.block.Block;
import net.minecraft.world.level.block.Blocks;
import net.minecraft.world.level.block.PointedDripstoneBlock;
import net.minecraft.world.level.block.SlabBlock;
import net.minecraft.world.level.block.state.BlockState;
import net.minecraft.world.level.block.state.properties.DripstoneThickness;
import net.minecraft.world.level.block.state.properties.SlabType;
import net.minecraft.world.phys.Vec3;
import net.minecraft.world.phys.shapes.CollisionContext;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.*;

final class MineAstrCaveGroundTest {
    private static final BlockPos LIP = new BlockPos(0,64,0);
    @BeforeAll static void registries() { MineAstrBlockTestWorld.registries(); }
    private static BlockState slab() { return Blocks.STONE_SLAB.defaultBlockState().setValue(SlabBlock.TYPE, SlabType.BOTTOM); }
    private static BlockState tip() {
        return Blocks.POINTED_DRIPSTONE.defaultBlockState().setValue(PointedDripstoneBlock.TIP_DIRECTION, Direction.UP)
                .setValue(PointedDripstoneBlock.THICKNESS, DripstoneThickness.TIP);
    }
    private static MineAstrBlockTestWorld ledge(int depth) {
        return new MineAstrBlockTestWorld(p -> (p.getY() < (p.getX() <= 0 ? 64 : 64-depth) ? Blocks.STONE : Blocks.AIR).defaultBlockState());
    }
    private static MineAstrCaveGround ground(MineAstrBlockTestWorld w) { return new MineAstrCaveGround(w, p -> true, CollisionContext.empty()); }

    @Test void damageIsBudgetedFromTheSurfacesNotIntegerFeetCells() {
        for (int d : new int[]{3,4,5,6}) {
            var ground = ground(ledge(d)); var landing = LIP.east().below(d);
            assertEquals(d<=5, ground.edge(LIP,landing,20));
            assertEquals(d<=3, ground.edge(LIP,landing,12));
            assertEquals(d<=4, ground.edge(LIP,landing,13));
            assertFalse(MineAstrCaveGround.needsJump(ground.stand(LIP),ground.stand(landing)));
        }
        var w = ledge(5); w.set(LIP,slab()); var landing = LIP.east().below(5);
        assertFalse(ground(w).edge(LIP,landing,20), "5.5 true blocks exceed the one-heart budget");
        w.set(landing,slab()); assertTrue(ground(w).edge(LIP,landing,14), "actual difference is back to five");
    }

    @Test void checksTheDestinationShaftAndNotTheAirAtAnImaginaryFloor() {
        var w = ledge(3); var bottom = LIP.east().below(3); var middle = bottom.above(2);
        assertTrue(ground(w).edge(LIP,bottom,12));
        for (Block bad : new Block[]{Blocks.LAVA,Blocks.WATER,Blocks.CACTUS,Blocks.POWDER_SNOW,Blocks.STONE}) {
            w.set(middle,bad.defaultBlockState()); assertFalse(ground(w).edge(LIP,bottom,20),bad::toString);
        }
        w.set(middle,Blocks.AIR.defaultBlockState());
        assertFalse(new MineAstrCaveGround(w, p -> !p.equals(middle), CollisionContext.empty()).edge(LIP,bottom,20));
        w.set(bottom.below(),Blocks.MAGMA_BLOCK.defaultBlockState()); assertFalse(ground(w).edge(LIP,bottom,20));
    }

    @Test void walkAcrossSmallGroundedTipButNeverUseItAsALedgeLanding() {
        var w = ledge(0); var p = LIP.east(); var g = ground(w);
        w.set(p,tip());
        assertEquals(p,g.stand(p).support()); assertEquals(64+11/16.,g.stand(p).y(),1e-6);
        assertTrue(g.edge(LIP,p,12)); assertTrue(g.edge(p,LIP,12)); assertTrue(g.special(LIP,p));
        assertTrue(MineAstrCaveGround.needsJump(g.stand(LIP),g.stand(p)));
        w.set(LIP,Blocks.STONE.defaultBlockState()); assertTrue(g.edge(LIP.above(),p,12));
        w.set(p.above(2),Blocks.STONE.defaultBlockState()); assertNull(g.stand(p));
        w.set(p.above(2),Blocks.AIR.defaultBlockState());
        for (var bad : java.util.List.of(tip().setValue(PointedDripstoneBlock.TIP_DIRECTION,Direction.DOWN),
                tip().setValue(PointedDripstoneBlock.THICKNESS,DripstoneThickness.FRUSTUM),tip().setValue(PointedDripstoneBlock.WATERLOGGED,true))) {
            w.set(p,bad); assertNull(g.stand(p));
        }
        w.set(p,tip()); w.set(p.below(),tip()); assertNull(g.stand(p));
        var cliff = ledge(3); cliff.set(p.below(3),tip()); assertFalse(ground(cliff).edge(LIP,p.below(3),20));
    }

    @Test void reversibleDescentRequiresActualRampAndThePlayerStaysInTheTwoVerifiedColumns() {
        var w = ledge(3); var low = LIP.east().below(3); var g = ground(w);
        assertTrue(g.special(LIP,low)); assertTrue(g.edge(LIP,low,20)); assertFalse(g.canReturn(low,LIP,20));
        for (int z=1;z<=3;z++) for (int dy=0;dy<z;dy++) w.set(low.south(z).above(dy), Blocks.STONE.defaultBlockState());
        assertTrue(g.canReturn(low,LIP,20));
        w.set(low.south().above(),Blocks.LAVA.defaultBlockState()); assertFalse(g.canReturn(low,LIP,20));
        assertTrue(MineAstrCaveGround.inCorridor(LIP,low,Vec3.atCenterOf(low.above())));
        assertFalse(MineAstrCaveGround.inCorridor(LIP,low,Vec3.atCenterOf(low.south())));
    }
}
