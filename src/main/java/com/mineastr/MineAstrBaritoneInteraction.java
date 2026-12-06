package com.mineastr;

import net.minecraft.core.BlockPos;
import net.minecraft.core.Direction;
import net.minecraft.tags.BlockTags;
import net.minecraft.world.entity.player.Player;
import net.minecraft.world.level.ClipContext;
import net.minecraft.world.level.block.Blocks;
import net.minecraft.world.level.block.FallingBlock;
import net.minecraft.world.level.block.state.BlockState;
import net.minecraft.world.phys.BlockHitResult;
import net.minecraft.world.phys.HitResult;
import net.minecraft.world.phys.Vec3;

/** Shared conservative policy for one explicitly addressed ordinary block interaction. */
final class MineAstrBaritoneInteraction {
    private MineAstrBaritoneInteraction() {}

    static boolean supported(BlockState state) {
        return state.is(BlockTags.LOGS) || state.is(Blocks.DIRT) || state.is(Blocks.GRASS_BLOCK)
                || state.is(Blocks.STONE) || state.is(Blocks.COBBLESTONE)
                || state.is(Blocks.COAL_ORE) || state.is(Blocks.DEEPSLATE_COAL_ORE)
                || state.is(Blocks.IRON_ORE) || state.is(Blocks.DEEPSLATE_IRON_ORE);
    }

    static boolean iron(BlockState state) {
        return state.is(Blocks.IRON_ORE) || state.is(Blocks.DEEPSLATE_IRON_ORE);
    }

    /** Only ordinary hotbar selection; never move, replace or repair a stack. */
    static int digSlot(Player player, BlockState state) {
        var inventory = player.getInventory();
        if (!state.requiresCorrectToolForDrops() || player.hasCorrectToolForDrops(state)) return inventory.selected;
        for (int slot = 0; slot < 9; slot++) {
            if (inventory.getItem(slot).isCorrectToolForDrops(state)) return slot;
        }
        return -1;
    }

    static BlockHitResult digFace(Player player, BlockPos target) {
        var level = player.level();
        if (!level.hasChunkAt(target) || !level.getWorldBorder().isWithinBounds(target)) return reject("unloaded/border");
        if (!player.onGround() || player.isInWater() || player.isEyeInFluid(net.minecraft.tags.FluidTags.WATER)
                || player.isInLava() || player.isPassenger()) return reject("not grounded/dry");
        if (!player.canInteractWithBlock(target, 0) || player.getEyePosition().distanceToSqr(Vec3.atCenterOf(target)) > 16)
            return reject("out of reach");
        if (player.getBoundingBox().inflate(0.1, 0.1, 0.1).intersects(new net.minecraft.world.phys.AABB(target))
                || (target.getY() < player.blockPosition().getY()
                    && Math.abs(target.getX() - player.blockPosition().getX()) <= 1
                    && Math.abs(target.getZ() - player.blockPosition().getZ()) <= 1)) return reject("support");
        BlockState state = level.getBlockState(target);
        if (!supported(state) || state.getDestroySpeed(level, target) < 0
                || digSlot(player, state) < 0 || level.getBlockEntity(target) != null) return reject("block/tool");
        for (Direction side : Direction.values()) {
            BlockPos neighbor = target.relative(side);
            if (!level.hasChunkAt(neighbor) || !level.getFluidState(neighbor).isEmpty()) return null;
        }
        if (level.getBlockState(target.above()).getBlock() instanceof FallingBlock) return null;
        var hit = firstHitFace(player, target, false);
        return hit != null ? hit : reject("occluded");
    }

    static BlockHitResult firstHitFace(Player player, BlockPos target, boolean inView) {
        return firstHitFace(player, target, player.getEyePosition(), inView);
    }

    static BlockHitResult firstHitFace(Player player, BlockPos target, Vec3 eyes, boolean inView) {
        var level = player.level();
        if (!level.hasChunkAt(target) || !level.getWorldBorder().isWithinBounds(target)) return null;
        Vec3 center = Vec3.atCenterOf(target);
        // Ray to the center alone can hit the previous ground block even when
        // the target's top is clearly reachable. Test the centers of its faces.
        for (Direction side : Direction.values()) {
            Vec3 point = center.relative(side, 0.499);
            if (inView && (eyes.distanceToSqr(point) > 16
                    || player.getLookAngle().dot(point.subtract(eyes).normalize()) < 0.68)) continue;
            BlockHitResult hit = level.clip(new ClipContext(eyes, point,
                    ClipContext.Block.OUTLINE, ClipContext.Fluid.ANY, player));
            if (hit.getType() == HitResult.Type.BLOCK && target.equals(hit.getBlockPos())) return hit;
        }
        return null;
    }

    private static BlockHitResult reject(String reason) {
        MineAstr.LOGGER.debug("MineAstr Baritone dig refused: {}", reason);
        return null;
    }
}
