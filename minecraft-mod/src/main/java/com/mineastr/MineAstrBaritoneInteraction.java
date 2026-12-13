package com.mineastr;

import net.minecraft.core.BlockPos;
import net.minecraft.core.Direction;
import net.minecraft.tags.BlockTags;
import net.minecraft.world.entity.player.Player;
import net.minecraft.world.level.ClipContext;
import net.minecraft.world.level.block.Blocks;
import net.minecraft.world.level.block.state.BlockState;
import net.minecraft.world.phys.BlockHitResult;
import net.minecraft.world.phys.HitResult;
import net.minecraft.world.phys.Vec3;

/** Shared conservative policy for one explicitly addressed ordinary block interaction. */
final class MineAstrBaritoneInteraction {
    private MineAstrBaritoneInteraction() {}

    static boolean supported(BlockState state) {
        return state.is(BlockTags.LOGS) || state.is(Blocks.CRAFTING_TABLE) || state.is(BlockTags.LEAVES) || state.is(Blocks.DIRT) || state.is(Blocks.GRASS_BLOCK)
                || state.is(BlockTags.BASE_STONE_OVERWORLD) || state.is(Blocks.COBBLESTONE)
                || state.is(Blocks.COBBLED_DEEPSLATE) || state.is(Blocks.BLACKSTONE)
                || state.is(Blocks.COAL_ORE) || state.is(Blocks.DEEPSLATE_COAL_ORE)
                || state.is(Blocks.IRON_ORE) || state.is(Blocks.DEEPSLATE_IRON_ORE);
    }

    static boolean iron(BlockState state) {
        return state.is(Blocks.IRON_ORE) || state.is(Blocks.DEEPSLATE_IRON_ORE);
    }

    /** Only ordinary hotbar selection; never move, replace or repair a stack. */
    static int digSlot(Player player, BlockState state) {
        var inventory = player.getInventory();
        int best = -1;
        float speed = 0;
        for (int i = 0; i < 9; i++) {
            int slot = (inventory.selected + i) % 9;
            var stack = inventory.getItem(slot);
            if (state.requiresCorrectToolForDrops() && !stack.isCorrectToolForDrops(state)) continue;
            float candidate = stack.getDestroySpeed(state);
            if (candidate > speed) { best = slot; speed = candidate; }
        }
        return best;
    }

    static BlockHitResult digFace(Player player, BlockPos target) {
        var level = player.level();
        if (!level.hasChunkAt(target) || !level.getWorldBorder().isWithinBounds(target)) return reject("unloaded/border");
        if (!player.onGround() || player.isInWater() || player.isEyeInFluid(net.minecraft.tags.FluidTags.WATER)
                || player.isInLava() || player.isPassenger()) return reject("not grounded/dry");
        if (!player.canInteractWithBlock(target, 0) || player.getEyePosition().distanceToSqr(Vec3.atCenterOf(target)) > 16)
            return reject("out of reach");
        if (!MineAstrBaritoneTerrain.stableAfterCut(player, target)) return reject("support/fluid/gravity");
        BlockState state = level.getBlockState(target);
        if (!supported(state) || state.getDestroySpeed(level, target) < 0
                || digSlot(player, state) < 0 || level.getBlockEntity(target) != null) return reject("block/tool");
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
