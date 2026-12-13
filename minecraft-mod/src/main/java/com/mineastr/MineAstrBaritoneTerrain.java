package com.mineastr;

import net.minecraft.core.BlockPos;
import net.minecraft.core.Direction;
import net.minecraft.tags.BlockTags;
import net.minecraft.world.entity.player.Player;
import net.minecraft.world.level.ClipContext;
import net.minecraft.world.level.Level;
import net.minecraft.world.level.block.Blocks;
import net.minecraft.world.level.block.FallingBlock;
import net.minecraft.world.level.block.state.BlockState;
import net.minecraft.world.phys.HitResult;
import net.minecraft.world.phys.Vec3;

/** Geometry used by the survival explorer; terrain cues never query ore behind a face. */
final class MineAstrBaritoneTerrain {
    private MineAstrBaritoneTerrain() {}

    // NOTE (night 2026-12-12, map01): the walkable() clause split showed
    // every neighbour failing as "not_walkable" with no sub-clause. The
    // instrumented escape diagnostics (blocked:<id> / bad_footing:<id>)
    // now name the exact block; keep clear() honest: only truly
    // walk-through states count as clear.
    static boolean clear(Level level, BlockPos p) {
        var state = level.getBlockState(p);
        return state.getFluidState().isEmpty() && (state.isAir() || state.is(Blocks.SHORT_GRASS)
                || state.is(Blocks.TALL_GRASS) || state.is(Blocks.FERN) || state.is(Blocks.LARGE_FERN)
                || state.is(Blocks.VINE) || state.is(BlockTags.FLOWERS) || state.is(Blocks.DEAD_BUSH)
                || state.is(Blocks.SNOW) && state.getCollisionShape(level, p).max(net.minecraft.core.Direction.Axis.Y) <= 0.05);
    }

    static boolean footing(Level level, BlockPos p) {
        BlockState state = level.getBlockState(p);
        return state.getFluidState().isEmpty() && !state.is(Blocks.MAGMA_BLOCK) && !state.is(Blocks.CACTUS)
                && !state.is(Blocks.CAMPFIRE) && !state.is(Blocks.SOUL_CAMPFIRE) && !state.is(Blocks.POWDER_SNOW)
                && !state.is(Blocks.POINTED_DRIPSTONE)
                && (state.isFaceSturdy(level, p, Direction.UP) || state.is(BlockTags.LEAVES));
    }

    static boolean supportedSurface(Level level, BlockPos floor) {
        if (!level.hasChunkAt(floor) || !footing(level, floor)) return false;
        // A settled sandy beach is walkable. Do not treat unsupported sand
        // above air or fluid as a stable shore or an excavation tread.
        return !(level.getBlockState(floor).getBlock() instanceof FallingBlock)
                || level.getBlockState(floor.below()).isFaceSturdy(level, floor.below(), Direction.UP)
                && level.getFluidState(floor.below()).isEmpty();
    }

    static boolean walkable(Player player, BlockPos p) {
        var level = player.level();
        return level.hasChunkAt(p) && level.getWorldBorder().isWithinBounds(p)
                && clear(level, p) && clear(level, p.above()) && footing(level, p.below());
    }

    /** Only a first-hit natural ceiling qualifies; a tree canopy is not a mine. */
    static boolean rockRoof(Player player) {
        return rockRoof(player, player.getEyePosition());
    }

    static boolean rockRoof(Player player, Vec3 eyes) {
        var hit = player.level().clip(new ClipContext(eyes, eyes.add(0, 96, 0), ClipContext.Block.COLLIDER,
                ClipContext.Fluid.ANY, player));
        if (hit.getType() != HitResult.Type.BLOCK || hit.getDirection() != Direction.DOWN) return false;
        return ceilingMaterial(player.level().getBlockState(hit.getBlockPos()));
    }

    static boolean ceilingMaterial(BlockState roof) {
        return roof.is(BlockTags.BASE_STONE_OVERWORLD) || roof.is(BlockTags.DIRT) || roof.is(Blocks.GRAVEL)
                || roof.is(Blocks.DRIPSTONE_BLOCK) || roof.is(Blocks.CALCITE) || roof.is(Blocks.SANDSTONE);
    }

    static boolean underFootprint(Player player, BlockPos target) {
        var box = player.getBoundingBox();
        return target.getY() < player.getY() && box.minX < target.getX() + 1 && box.maxX > target.getX()
                && box.minZ < target.getZ() + 1 && box.maxZ > target.getZ();
    }

    static boolean stableAfterCut(Player player, BlockPos target) {
        var level = player.level();
        if (underFootprint(player, target) || player.getBoundingBox().intersects(new net.minecraft.world.phys.AABB(target))) return false;
        for (Direction side : Direction.values()) {
            var adjacent = target.relative(side);
            if (!level.hasChunkAt(adjacent) || !level.getFluidState(adjacent).isEmpty()) return false;
        }
        return !(level.getBlockState(target.above()).getBlock() instanceof FallingBlock);
    }

}
