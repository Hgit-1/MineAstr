package com.mineastr;

import net.minecraft.core.BlockPos;
import net.minecraft.core.Direction;
import net.minecraft.tags.FluidTags;
import net.minecraft.world.entity.player.Player;
import net.minecraft.world.level.Level;
import net.minecraft.world.level.block.Blocks;
import net.minecraft.world.level.block.FallingBlock;

import java.util.ArrayDeque;
import java.util.HashSet;
import java.util.function.Predicate;

/** Local, block-preserving navigation over open, loaded source water. */
final class MineAstrBaritoneWater {
    static final String TARGET = "minecraft:water";
    static final String DIVE = "surface_dive";
    static final int MIN_DIVE_DEPTH = 2;
    static final int MAX_DIVE_DEPTH = 3;
    static final long DIVE_DESCENT_MS = 3500;
    static final long DIVE_ASCENT_MS = 3500;
    private static final int LOOKAHEAD = 6;
    private static final int TRANSIENT_AIR = 20;

    private MineAstrBaritoneWater() {}

    static boolean navigates(String action) {
        return "goto".equals(action) || "survey".equals(action);
    }

    static boolean surface(Level level, BlockPos pos) {
        return source(level, pos) && !level.isOutsideBuildHeight(pos.above(2))
                && level.getBlockState(pos.above()).isAir() && level.getBlockState(pos.above(2)).isAir();
    }

    static boolean source(Level level, BlockPos pos) {
        return inside(level, pos) && level.getBlockState(pos).is(Blocks.WATER) && level.getFluidState(pos).isSource();
    }

    static BlockPos diveSurface(Player player, BlockPos target) {
        BlockPos top = atPlayer(player);
        return top != null && centered(player, top) && breathing(player) && !player.isPassenger()
                && !player.isInLava() && diveColumn(top, target, p -> source(player.level(), p)) ? top : null;
    }

    static boolean diveColumn(BlockPos top, BlockPos target, Predicate<BlockPos> source) {
        int depth = top.getY() - target.getY();
        if (top.getX() != target.getX() || top.getZ() != target.getZ()
                || depth < MIN_DIVE_DEPTH || depth > MAX_DIVE_DEPTH) return false;
        for (int step = 0; step <= depth; step++) {
            if (!source.test(top.below(step))) return false;
        }
        return true;
    }

    static boolean canAscend(Player player, BlockPos top) {
        if (top == null || !centered(player, top) || !surface(player.level(), top)) return false;
        BlockPos feet = player.blockPosition();
        int depth = top.getY() - feet.getY();
        if (depth > MAX_DIVE_DEPTH + 1) return false;
        for (int step = 1; step <= depth; step++) {
            if (!source(player.level(), top.below(step))) return false;
        }
        return true;
    }

    static boolean centered(Player player, BlockPos cell) {
        return Math.abs(player.getX() - cell.getX() - 0.5) <= 0.28
                && Math.abs(player.getZ() - cell.getZ() - 0.5) <= 0.28;
    }

    static boolean atDiveDepth(Player player, BlockPos target) {
        return centered(player, target) && player.blockPosition().getY() == target.getY()
                && player.isEyeInFluid(FluidTags.WATER) && player.isInWater() && !player.isPassenger();
    }

    static boolean atDiveSurface(Player player, BlockPos top) {
        return centered(player, top) && top.equals(atPlayer(player)) && breathing(player) && !player.isPassenger();
    }

    static boolean descentAir(int air, int maxAir) {
        // Start the return with at least three quarters of vanilla breath left.
        return air > 0 && (long) air * 4 > (long) maxAir * 3;
    }

    /** Evidence advances only on distinct server ticks, never from client reports or repeated status polls. */
    static final class Arrival {
        private long tick = Long.MIN_VALUE;
        private int consecutive;
        private boolean depth;

        void observe(long now, boolean atDepth, boolean breathable) {
            if (now == tick) return;
            consecutive = breathable ? (now == tick + 1 ? Math.min(3, consecutive + 1) : 1) : 0;
            tick = now;
            depth |= atDepth;
        }

        boolean reachedDepth() { return depth; }
        boolean stable() { return consecutive >= 3; }
    }

    private static boolean inside(Level level, BlockPos pos) {
        return !level.isOutsideBuildHeight(pos) && level.hasChunkAt(pos) && level.getWorldBorder().isWithinBounds(pos);
    }

    static boolean exit(Level level, BlockPos pos) {
        if (!inside(level, pos) || level.isOutsideBuildHeight(pos.above()) || level.isOutsideBuildHeight(pos.below())
                || !level.getBlockState(pos).isAir() || !level.getBlockState(pos.above()).isAir()) return false;
        BlockPos floor = pos.below();
        var support = level.getBlockState(floor);
        return support.isFaceSturdy(level, floor, Direction.UP) && support.getFluidState().isEmpty()
                && !(support.getBlock() instanceof FallingBlock) && !support.is(Blocks.MAGMA_BLOCK);
    }

    /** Resolve the surface cell as feet move just above or just under its block Y. */
    static BlockPos atPlayer(Player player) {
        if (!player.isInWater()) return null;
        var level = player.level();
        BlockPos feet = player.blockPosition();
        BlockPos own = nearSurface(level, feet);
        if (own != null) return own;
        // The collision box still touches the preceding water cell during a
        // normal shore climb, even after the center has crossed onto land.
        var box = player.getBoundingBox();
        for (double x : new double[]{box.minX + 0.001, box.maxX - 0.001}) {
            for (double z : new double[]{box.minZ + 0.001, box.maxZ - 0.001}) {
                BlockPos touch = nearSurface(level, BlockPos.containing(x, feet.getY(), z));
                if (touch != null) return touch;
            }
        }
        return null;
    }

    private static BlockPos nearSurface(Level level, BlockPos feet) {
        if (surface(level, feet)) return feet;
        if (surface(level, feet.below())) return feet.below();
        if (inside(level, feet) && level.getBlockState(feet).is(Blocks.WATER) && level.getFluidState(feet).isSource()
                && surface(level, feet.above())) return feet.above();
        return null;
    }

    static boolean breathing(Player player) {
        return !player.isEyeInFluid(FluidTags.WATER) && player.getAirSupply() >= player.getMaxAirSupply() - TRANSIENT_AIR;
    }

    record Step(BlockPos cell, boolean water) {}
    private record Node(BlockPos cell, Step first, int distance) {}

    /** A bounded, cardinal route. No probing beyond nearby passable water, no requirement for a far shore. */
    static Step next(BlockPos start, boolean wet, BlockPos goal, boolean wetGoal,
                     Predicate<BlockPos> water, Predicate<BlockPos> dryExit) {
        var pending = new ArrayDeque<Node>();
        var visited = new HashSet<BlockPos>();
        if (wet) {
            if (!water.test(start)) return null;
            if (wetGoal && start.equals(goal)) return new Step(start, true);
            visited.add(start);
            pending.add(new Node(start, null, 0));
        } else {
            for (Direction direction : Direction.Plane.HORIZONTAL) {
                BlockPos edge = start.relative(direction);
                for (BlockPos cell : new BlockPos[]{edge, edge.below()}) {
                    if (water.test(cell) && visited.add(cell)) pending.add(new Node(cell, new Step(cell, true), 1));
                }
            }
        }
        long bestScore = score(start, goal);
        Step best = null;
        while (!pending.isEmpty()) {
            Node node = pending.removeFirst();
            BlockPos cell = node.cell();
            if (wetGoal && cell.equals(goal)) return node.first();
            long progress = score(cell, goal);
            if (progress < bestScore) {
                bestScore = progress;
                best = node.first();
            }
            for (Direction direction : Direction.Plane.HORIZONTAL) {
                BlockPos edge = cell.relative(direction);
                if (!wetGoal) {
                    // The exit is either at the water block Y or one block higher.
                    for (BlockPos shore : new BlockPos[]{edge.above(), edge}) {
                        long exitScore = score(shore, goal);
                        if (exitScore < bestScore && dryExit.test(shore)) {
                            bestScore = exitScore;
                            best = node.first() == null ? new Step(shore, false) : node.first();
                        }
                    }
                }
                if (node.distance() < LOOKAHEAD && water.test(edge) && visited.add(edge)) {
                    pending.addLast(new Node(edge, node.first() == null ? new Step(edge, true) : node.first(), node.distance() + 1));
                }
            }
        }
        return best;
    }

    /** Only for a water target: bounded dry approach to a nearby, useful entry. */
    static Step entry(BlockPos start, BlockPos goal, Predicate<BlockPos> water, Predicate<BlockPos> dry) {
        var pending = new ArrayDeque<Node>();
        var visited = new HashSet<BlockPos>();
        visited.add(start);
        pending.add(new Node(start, null, 0));
        while (!pending.isEmpty()) {
            Node node = pending.removeFirst();
            if (node.first() != null && next(node.cell(), false, goal, true, water, dry) != null) return node.first();
            if (node.distance() == LOOKAHEAD) continue;
            for (Direction direction : Direction.Plane.HORIZONTAL) {
                BlockPos cell = node.cell().relative(direction);
                if (visited.add(cell) && dry.test(cell)) {
                    Step first = node.first() == null ? new Step(cell, false) : node.first();
                    pending.addLast(new Node(cell, first, node.distance() + 1));
                }
            }
        }
        return null;
    }

    private static long score(BlockPos actual, BlockPos goal) {
        long dx = (long) actual.getX() - goal.getX(), dz = (long) actual.getZ() - goal.getZ();
        long dy = (long) actual.getY() - goal.getY();
        return dx * dx + dz * dz + dy * dy;
    }
}
