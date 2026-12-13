package com.mineastr;

import net.minecraft.core.BlockPos;
import net.minecraft.core.Direction;
import net.minecraft.tags.FluidTags;
import net.minecraft.world.entity.player.Player;
import net.minecraft.world.level.BlockGetter;
import net.minecraft.world.level.block.Blocks;
import net.minecraft.world.level.block.StainedGlassBlock;
import net.minecraft.world.level.block.StainedGlassPaneBlock;
import net.minecraft.world.level.block.state.BlockState;
import net.minecraft.world.phys.BlockHitResult;
import net.minecraft.world.phys.Vec3;
import net.minecraft.world.phys.shapes.CollisionContext;
import net.minecraft.world.phys.shapes.Shapes;
import net.minecraft.world.phys.shapes.VoxelShape;

import java.util.function.Function;

/**
 * Optical resource visibility: distinguishes seeing from reaching/digging.
 * 
 * Key principles:
 * - Sees through genuinely transparent materials (glass, water, air)
 * - Sees empty parts of partial shapes (stairs, slabs, campfire etc.)
 * - NEVER sees through complete opaque walls or unloaded chunks
 * - Physical interaction (dig) requires separate real hit/reach validation
 */
final class MineAstrOpticalResourceDetection {
    private MineAstrOpticalResourceDetection() {}

    private static final BlockHitResult UNKNOWN = BlockHitResult.miss(Vec3.ZERO, Direction.UP, BlockPos.ZERO);

    // Transparency here means seeing the background, not light propagation, an
    // empty collision shape, or permission to interact through this material.
    static boolean transmitsView(BlockState s) {
        return s.isAir() || s.is(Blocks.GLASS) || s.is(Blocks.GLASS_PANE) || s.is(Blocks.TINTED_GLASS)
                || s.getBlock() instanceof StainedGlassBlock || s.getBlock() instanceof StainedGlassPaneBlock
                || s.is(Blocks.VINE) || s.is(Blocks.GLOW_LICHEN)
                || s.is(Blocks.WATER) || s.is(Blocks.BUBBLE_COLUMN) || s.is(Blocks.ICE) || s.is(Blocks.FROSTED_ICE)
                || s.is(Blocks.SLIME_BLOCK) || s.is(Blocks.HONEY_BLOCK);
    }

    static VoxelShape opticalShape(BlockState s, BlockGetter level, BlockPos pos, CollisionContext context) {
        if (s.is(Blocks.LAVA) || s.is(Blocks.POWDER_SNOW)) return Shapes.block();
        // A waterlogged stair still has an opaque step. Use the actual state
        // outline, including rotations, double slabs and dripstone offsets.
        return transmitsView(s) ? Shapes.empty() : s.getShape(level, pos, context);
    }

    static Function<BlockPos, VoxelShape> shapes(Player player) {
        var level = player.level();
        var context = CollisionContext.of(player);
        return pos -> level.hasChunkAt(pos) && level.getWorldBorder().isWithinBounds(pos)
                ? opticalShape(level.getBlockState(pos), level, pos, context) : null;
    }

    // Vanilla voxel traversal visits every crossed cell, even a thin pane or
    // the corner of a chunk. Stop at missing geometry; do not read past it.
    static BlockHitResult firstHit(Vec3 from, Vec3 to, Function<BlockPos, VoxelShape> shapes) {
        BlockHitResult hit = BlockGetter.traverseBlocks(from, to, shapes, (read, pos) -> {
            var shape = read.apply(pos);
            return shape == null ? UNKNOWN : shape.clip(from, to, pos);
        }, ignored -> null);
        return hit == UNKNOWN ? null : hit;
    }

    // For an item in air, a clear ray is the successful case; an unknown
    // column must not be confused with a clear ray.
    static boolean clearView(Vec3 from, Vec3 to, Function<BlockPos, VoxelShape> shapes) {
        return BlockGetter.traverseBlocks(from, to, shapes, (read, pos) -> {
            var box = read.apply(pos);
            return box == null || box.clip(from, to, pos) != null ? Boolean.FALSE : null;
        }, ignored -> Boolean.TRUE);
    }

    // Vanilla OUTLINE/Fluid.ANY already handles gaps in opaque partial shapes.
    // Only cast a second (optical) ray when the foreground may transmit sight.
    static boolean maySeeBehind(BlockState foreground) {
        return transmitsView(foreground) || foreground.getFluidState().is(FluidTags.WATER);
    }

    // OUTLINE, not collision: a vine you can walk through can still be the
    // first selectable block. Aim at exposed corners and the centres of the
    // actual outline boxes (an attached vine need not intersect its cell centre).
    static BlockHitResult interactionFace(Player player, BlockPos target) {
        var level = player.level();
        if (!level.hasChunkAt(target) || !level.getWorldBorder().isWithinBounds(target)
                || !player.canInteractWithBlock(target, 0)) return null;
        var eye = player.getEyePosition();
        var center = Vec3.atCenterOf(target);
        var points = new java.util.ArrayList<Vec3>(12);
        points.add(center);
        var state = level.getBlockState(target);
        if (state.is(Blocks.VINE) || state.is(Blocks.GLOW_LICHEN)) {
            for (var box : state.getShape(level, target, CollisionContext.of(player)).toAabbs())
                points.add(Vec3.atLowerCornerOf(target).add(box.getCenter()));
        }
        for (int x : new int[]{-1, 1}) for (int y : new int[]{-1, 1}) for (int z : new int[]{-1, 1})
            points.add(center.add(.4*x, .4*y, .4*z));
        for (var point : points) {
            var hit = level.clip(new net.minecraft.world.level.ClipContext(eye, point,
                    net.minecraft.world.level.ClipContext.Block.OUTLINE, net.minecraft.world.level.ClipContext.Fluid.NONE, player));
            if (hit.getType() == net.minecraft.world.phys.HitResult.Type.BLOCK && target.equals(hit.getBlockPos())
                    && eye.distanceToSqr(hit.getLocation()) <= 4.25 * 4.25) return hit;
        }
        return null;
    }

    static boolean opticallyVisible(Player player, BlockPos target) {
        return visibleTarget(player.getEyePosition(), target, null, 16, shapes(player));
    }

    static boolean visibleTarget(Vec3 eyes, BlockPos target, Vec3 look, double range, Function<BlockPos, VoxelShape> shapes) {
        Vec3 center = Vec3.atCenterOf(target);
        if (eyes.distanceTo(center) > range + 1) return false;
        if (hitsTarget(eyes, center, target, look, range, shapes)) return true;
        // A low wall face can be visible beside a slab even when its centre is hidden.
        for (int x = -1; x <= 1; x += 2) for (int y = -1; y <= 1; y += 2) for (int z = -1; z <= 1; z += 2)
            if (hitsTarget(eyes, center.add(x * .4, y * .4, z * .4), target, look, range, shapes)) return true;
        return false;
    }

    private static boolean hitsTarget(Vec3 from, Vec3 to, BlockPos target, Vec3 look, double range,
                                      Function<BlockPos, VoxelShape> shapes) {
        Vec3 line = to.subtract(from);
        if (line.lengthSqr() > range * range || (look != null && look.dot(line.normalize()) < .68)) return false;
        var hit = firstHit(from, to, shapes);
        return hit != null && target.equals(hit.getBlockPos());
    }

    /**
     * Whether a resource block is optically valuable (ore, valuable drops).
     * This is independent of sight — just identifies what's worth seeing.
     */
    static boolean isOpticalTarget(BlockState state) {
        return state.is(Blocks.COAL_ORE) || state.is(Blocks.DEEPSLATE_COAL_ORE)
                || state.is(Blocks.IRON_ORE) || state.is(Blocks.DEEPSLATE_IRON_ORE)
                || state.is(Blocks.COPPER_ORE) || state.is(Blocks.DEEPSLATE_COPPER_ORE)
                || state.is(Blocks.GOLD_ORE) || state.is(Blocks.DEEPSLATE_GOLD_ORE)
                || state.is(Blocks.DIAMOND_ORE) || state.is(Blocks.DEEPSLATE_DIAMOND_ORE)
                || state.is(Blocks.LAPIS_ORE) || state.is(Blocks.DEEPSLATE_LAPIS_ORE)
                || state.is(Blocks.REDSTONE_ORE) || state.is(Blocks.DEEPSLATE_REDSTONE_ORE)
                || state.is(Blocks.EMERALD_ORE) || state.is(Blocks.DEEPSLATE_EMERALD_ORE)
                || state.is(Blocks.AMETHYST_BLOCK)
                || state.is(Blocks.RAW_IRON_BLOCK) || state.is(Blocks.RAW_COPPER_BLOCK) || state.is(Blocks.RAW_GOLD_BLOCK);
    }
}
