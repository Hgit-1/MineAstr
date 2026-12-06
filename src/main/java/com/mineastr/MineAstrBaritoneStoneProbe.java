package com.mineastr;

import net.minecraft.core.BlockPos;
import net.minecraft.core.Direction;
import net.minecraft.server.level.ServerPlayer;
import net.minecraft.world.entity.player.Player;
import net.minecraft.world.level.block.Blocks;
import net.minecraft.world.level.block.FallingBlock;
import net.minecraft.world.level.block.state.BlockState;
import net.minecraft.world.phys.BlockHitResult;
import net.minecraft.world.phys.Vec3;

import java.util.ArrayList;
import java.util.List;
import java.util.function.Predicate;

/** A bounded staircase. Exposed cuts and walking are separate, server-verified tasks. */
final class MineAstrBaritoneStoneProbe {
    static final int MAX_TREADS = 4;
    record Step(BlockPos target, boolean dig, String phase) {}
    record Choice(Step step, String reason) {}

    private final ServerPlayer player;
    private final String dimension;
    private final String runPrefix;
    private Direction heading;
    private final ArrayList<BlockPos> treads = new ArrayList<>();
    private int cuts;
    private boolean returning;

    MineAstrBaritoneStoneProbe(ServerPlayer player, String runPrefix, Direction heading) {
        this.player = player;
        this.dimension = player.level().dimension().location().toString();
        this.runPrefix = runPrefix;
        this.heading = heading;
        treads.add(player.blockPosition());
    }

    boolean matches(ServerPlayer peer, String prefix) {
        return peer == player && runPrefix.equals(prefix) && dimension.equals(peer.level().dimension().location().toString());
    }

    boolean atAnchor() { return player.blockPosition().equals(treads.getFirst()); }
    int depth() { return treads.size() - 1; }

    Choice next(boolean requestReturn, Predicate<BlockPos> allowed) {
        returning |= requestReturn;
        BlockPos here = treads.getLast();
        if (!player.blockPosition().equals(here)) return new Choice(null, "off_recorded_tread");
        if (!player.onGround() || player.isInWater() || player.isInLava() || player.isPassenger())
            return new Choice(null, "not_grounded_dry");
        if (!allSafe(List.of(here, here.above(), here.below()), allowed))
            return new Choice(null, "unsafe_tread_bounds_or_fluid");
        if (!support(player, here.below()))
            return new Choice(null, "unsafe_tread_support:" + blockName(player, here.below()));
        if (!standable(here, allowed))
            return new Choice(null, "unsafe_tread_clearance:" + blockName(player, here) + "/" + blockName(player, here.above()));
        if (returning || depth() >= MAX_TREADS || cuts >= 3 * MAX_TREADS) {
            returning = true;
            if (treads.size() == 1) return new Choice(null, "at_anchor");
            BlockPos previous = treads.get(treads.size() - 2);
            return standable(previous, allowed) && safeMove(previous, true, allowed)
                    ? new Choice(new Step(previous, false, "return"), "") : new Choice(null, "unsafe_return");
        }
        var refused = new ArrayList<String>();
        Direction front = heading;
        for (Direction direction : List.of(front, front.getClockWise(), front.getCounterClockWise(), front.getOpposite())) {
            var choice = descent(here.relative(direction).below(), allowed);
            if (choice.step() != null) {
                heading = direction;
                return choice;
            }
            refused.add(direction.getName() + ":" + choice.reason());
        }
        return new Choice(null, String.join(", ", refused));
    }

    private Choice descent(BlockPos next, Predicate<BlockPos> allowed) {
        var level = player.level();
        // Never cut another tread's floor, its walking space, or its headroom.
        if (recordedColumn(treads, next)) return new Choice(null, "recorded_tread_column");
        // These adjacent checks are only for safe footing and overhead clearance.
        // Never inspect or rank hidden blocks by the material they might yield.
        if (!allSafe(List.of(next, next.above(), next.above(2), next.below()), allowed)
                || !support(player, next.below()) || !safeMove(next, false, allowed))
            return new Choice(null, "unsafe_landing_or_overhead");
        for (BlockPos target : List.of(next.above(2), next.above(), next)) {
            if (level.getBlockState(target).isAir()) continue;
            // This is the exact local excavation face, not a search for hidden stone.
            // The client aims at this first hit before issuing an ordinary attack.
            BlockHitResult hit = MineAstrBaritoneInteraction.firstHitFace(player, target, false);
            if (hit == null) return new Choice(null, "cut_occluded");
            if (cutFace(player, target, false) == null)
                return new Choice(null, "cut_refused:" + net.minecraft.core.registries.BuiltInRegistries.BLOCK
                        .getKey(level.getBlockState(target).getBlock()));
            return new Choice(new Step(target, true, "cut"), "");
        }
        return standable(next, allowed) ? new Choice(new Step(next, false, "descend"), "")
                : new Choice(null, "unsafe_landing");
    }

    /** Rechecked during the walk and before its completion is accepted. */
    boolean safeWalk(Step step, Predicate<BlockPos> allowed) {
        return standable(step.target(), allowed) && safeMove(step.target(), "return".equals(step.phase()), allowed);
    }

    private boolean safeMove(BlockPos cell, boolean up, Predicate<BlockPos> allowed) {
        BlockPos overhead = up ? treads.getLast().above(2) : cell.above(2);
        return allSafe(List.of(overhead), allowed) && (!up || player.level().getBlockState(overhead).isAir());
    }

    void arrived(Step step) {
        if (step.dig()) { cuts++; return; }
        if (!step.target().equals(player.blockPosition())) return;
        if ("return".equals(step.phase())) treads.removeLast();
        else treads.add(step.target());
    }

    private boolean standable(BlockPos cell, Predicate<BlockPos> allowed) {
        var level = player.level();
        return allSafe(List.of(cell, cell.above(), cell.below()), allowed)
                && (level.getBlockState(cell).isAir() || cell.equals(treads.getFirst()) && thinSnow(player, cell))
                && level.getBlockState(cell.above()).isAir() && support(player, cell.below());
    }

    private static String blockName(Player player, BlockPos pos) {
        return net.minecraft.core.registries.BuiltInRegistries.BLOCK.getKey(player.level().getBlockState(pos).getBlock()).toString();
    }

    private static boolean thinSnow(Player player, BlockPos pos) {
        var level = player.level();
        var state = level.getBlockState(pos);
        return state.is(Blocks.SNOW) && state.getCollisionShape(level, pos).isEmpty();
    }

    static boolean support(Player player, BlockPos pos) {
        var level = player.level();
        var state = level.getBlockState(pos);
        return (cuttable(state) || state.is(Blocks.COBBLESTONE) || state.is(Blocks.PACKED_ICE)
                || state.is(Blocks.BLUE_ICE)) && state.isFaceSturdy(level, pos, Direction.UP);
    }

    private boolean allSafe(List<BlockPos> positions, Predicate<BlockPos> allowed) {
        var level = player.level();
        for (BlockPos pos : positions) if (!allowed.test(pos) || !level.getFluidState(pos).isEmpty()) return false;
        return true;
    }

    static boolean cuttable(BlockState state) {
        return state.is(Blocks.DIRT) || state.is(Blocks.GRASS_BLOCK) || state.is(Blocks.COARSE_DIRT)
                || state.is(Blocks.PODZOL) || state.is(Blocks.ROOTED_DIRT) || state.is(Blocks.SNOW)
                || state.is(Blocks.SNOW_BLOCK) // Stable full block, unlike powder snow.
                || state.is(Blocks.STONE) || state.is(Blocks.ANDESITE)
                || state.is(Blocks.DIORITE) || state.is(Blocks.GRANITE);
    }

    static boolean recordedColumn(List<BlockPos> route, BlockPos candidate) {
        return route.stream().anyMatch(p -> p.getX() == candidate.getX() && p.getZ() == candidate.getZ());
    }

    static boolean walkOffset(BlockPos from, BlockPos to) {
        return Math.abs(from.getX() - to.getX()) + Math.abs(from.getZ() - to.getZ()) == 1
                && Math.abs(from.getY() - to.getY()) == 1;
    }

    static boolean settledAt(Player player, BlockPos cell) {
        return player.onGround() && !player.isInWater() && !player.isInLava() && !player.isPassenger()
                && player.blockPosition().equals(cell)
                && centered(player.getX(), player.getZ(), cell)
                && player.getDeltaMovement().horizontalDistanceSqr() <= .0025;
    }

    static boolean centered(double x, double z, BlockPos cell) {
        return Math.abs(x - (cell.getX() + .5)) <= .18 && Math.abs(z - (cell.getZ() + .5)) <= .18;
    }

    static boolean walkColumn(BlockPos from, BlockPos to, BlockPos cell) {
        return (cell.getX() == from.getX() && cell.getZ() == from.getZ()
                || cell.getX() == to.getX() && cell.getZ() == to.getZ())
                && cell.getY() >= Math.min(from.getY(), to.getY())
                && cell.getY() <= Math.max(from.getY(), to.getY()) + 1;
    }

    static boolean cutOffset(int dx, int dy, int dz) {
        return Math.abs(dx) + Math.abs(dz) == 1 && dy >= -1 && dy <= 1;
    }

    // These two blocks can be cleared by ordinary survival attacks without a
    // shovel, but yield no snow. This exception never applies to mining stone.
    static boolean snowClearance(BlockState state) {
        return state.is(Blocks.SNOW) || state.is(Blocks.SNOW_BLOCK);
    }

    static int cutSlot(Player player, BlockState state) {
        int slot = MineAstrBaritoneInteraction.digSlot(player, state);
        return slot < 0 && snowClearance(state) ? player.getInventory().selected : slot;
    }

    static BlockHitResult cutFace(Player player, BlockPos target, boolean inView) {
        var level = player.level();
        var cell = player.blockPosition();
        if (!cutOffset(target.getX() - cell.getX(), target.getY() - cell.getY(), target.getZ() - cell.getZ())
                || !player.onGround() || player.isInWater() || player.isInLava() || player.isPassenger()
                || !level.hasChunkAt(target) || !level.getWorldBorder().isWithinBounds(target)
                || !player.canInteractWithBlock(target, 0) || player.getEyePosition().distanceToSqr(Vec3.atCenterOf(target)) > 16
                || player.getBoundingBox().inflate(.1).intersects(new net.minecraft.world.phys.AABB(target))) return null;
        var state = level.getBlockState(target);
        if (!cuttable(state) || cutSlot(player, state) < 0 || level.getBlockEntity(target) != null
                || !support(player, cell.below())) return null;
        for (Direction side : Direction.values()) {
            BlockPos p = target.relative(side);
            if (!level.hasChunkAt(p) || !level.getFluidState(p).isEmpty()
                    || level.getBlockState(p).is(Blocks.POWDER_SNOW)) return null;
        }
        if (level.getBlockState(target.above()).getBlock() instanceof FallingBlock) return null;
        return MineAstrBaritoneInteraction.firstHitFace(player, target, inView);
    }
}
