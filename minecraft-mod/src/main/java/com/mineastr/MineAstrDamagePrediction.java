package com.mineastr;

import net.minecraft.core.BlockPos;
import net.minecraft.world.entity.player.Player;
import net.minecraft.world.level.block.Blocks;

/**
 * Damage prediction for navigation decisions.
 * 
 * Tolerates up to 1 heart (2 HP) of predicted fall damage if the player's
 * current health supports it. Distinguishes between different damage types
 * and validates that player can survive.
 */
final class MineAstrDamagePrediction {
    private MineAstrDamagePrediction() {}

    /** One Minecraft health point = 0.5 hearts. 1 full heart = 2 health points. */
    private static final float ONE_HEART_DAMAGE = 2.0f;
    /** Same post-fall health floor as the authorised survival mining task. */
    private static final float SAFETY_MARGIN = 12.0f;

    /**
     * Predicts damage from a dry descent of given height.
     * Returns predicted damage in health points (not hearts).
     * Falls ≤ 3 blocks cause no damage. Each block beyond 3 causes 1 health point damage.
     * 4 blocks = 1 HP (0.5 hearts), 5 blocks = 2 HP (1 full heart), etc.
     */
    static float predictFallDamage(double heightBlocks) {
        return Double.isFinite(heightBlocks) ? (float) Math.max(0, Math.ceil(heightBlocks - 3)) : Float.POSITIVE_INFINITY;
    }

    static boolean acceptableDryDrop(double surfaceDrop, float health) {
        float damage = predictFallDamage(surfaceDrop);
        return Float.isFinite(health) && health > 0 && (damage == 0 || damage <= ONE_HEART_DAMAGE && health - damage >= SAFETY_MARGIN);
    }

    /**
     * Whether a fall of this height is acceptable given current player health.
     * Tolerates up to 1 full heart (2 health points) of predicted damage if health supports it.
     */
    static boolean acceptableFallDamage(Player player, int heightBlocks) {
        return acceptableDryDrop(heightBlocks, player.getHealth());
    }

    /**
     * Predicts damage from contact with dangerous blocks (magma, cactus, etc.)
     * during movement. Returns damage per tick of contact.
     */
    static float predictContactDamage(BlockPos blockPos, Player player) {
        var state = player.level().getBlockState(blockPos);
        
        if (state.is(Blocks.MAGMA_BLOCK)) return 1.0f; // 1 health per tick
        if (state.is(Blocks.CACTUS)) return 1.0f;      // 1 health per tick
        if (state.is(Blocks.POWDER_SNOW)) return 0.1f; // Minimal but accumulates
        
        return 0f;
    }

    /**
     * Whether the player can safely move through a cell given its current health.
     * Checks for dangerous blocks that would trigger continuous damage.
     * Never allows movement onto spike blocks (cactus, dangerous dripstone).
     */
    static boolean safeFromContactDamage(Player player, BlockPos cellPos) {
        var level = player.level();
        if (!level.hasChunkAt(cellPos)) return false;
        
        var state = level.getBlockState(cellPos);
        
        // A tolerance for a controlled fall is not permission for continuous
        // contact damage. Pointed dripstone traversal is handled by shape in
        // MineAstrCaveGround, not by this generic predicate.
        return state.getFluidState().isEmpty() && !state.is(Blocks.POINTED_DRIPSTONE)
                && predictContactDamage(cellPos, player) == 0;
    }

    /**
     * Composite safety check: can player reach this cell without exceeding tolerance?
     * Considers fall damage, contact damage, intermediate spike hazards, and remaining health.
     * Prevents any path that lands on or passes through spike blocks.
     */
    static boolean canReachWithinDamageTolerance(Player player, BlockPos from, BlockPos to) {
        return MineAstrCaveGround.forPlayer(player, p -> true).edge(from, to, player.getHealth());
    }

    /**
     * Maximum vertical distance we can safely descend given current health.
     * Returns block count (not damage).
     */
    static int maxSafeDescent(Player player) {
        for (int drop = 5; drop > 3; drop--) if (acceptableDryDrop(drop, player.getHealth())) return drop;
        return 3;
    }

    /**
     * Whether player can tolerate a 3-block dry descent (always safe, no damage).
     * This is the standard "ordinary" descent threshold.
     */
    static boolean canDoOrdinaryDescent(Player player) {
        // 3-block descent is always safe (no fall damage)
        return player.onGround() && !player.isInWater() && !player.isInLava();
    }

    /**
     * Whether player can do an extended descent (up to 5 blocks, 1 full heart damage).
     * Requires sufficient health buffer.
     */
    static boolean canDoExtendedDescent(Player player) {
        return acceptableDryDrop(5, player.getHealth());
    }
}
