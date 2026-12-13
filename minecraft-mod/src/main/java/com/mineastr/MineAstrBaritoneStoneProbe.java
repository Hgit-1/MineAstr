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
    static final int MAX_TREADS = 12;
    private BlockPos galleryEntry;
    private int entryDepth;

    void noteGallery() { galleryEntry = player.blockPosition(); entryDepth = depth(); }
    void leftCover() { galleryEntry = null; }
    BlockPos galleryEntry() { return galleryEntry; }
    int treadsFromGallery() { return depth() - entryDepth; }
    boolean inGalleryMine(ServerPlayer peer) {
        return mining && player == peer && galleryEntry != null && atLast() && treadsFromGallery() > 0
                && dimension.equals(peer.level().dimension().location().toString()) && MineAstrBaritoneTerrain.rockRoof(peer);
    }
    record Step(BlockPos target, boolean dig, String phase) {}
    record Choice(Step step, String reason) {}

    private final ServerPlayer player;
    private final String dimension;
    private final String runPrefix;
    private Direction heading;
    private final ArrayList<BlockPos> treads = new ArrayList<>();
    // Only remember columns abandoned by a verified one-step retreat.
    private final ArrayList<BlockPos> deadEnds = new ArrayList<>();
    private int cuts;
    private boolean returning;
    private int retreatTo = -1;

    /** After reaching the iron band, a long straight drift with no gallery is not progress.
     * The budget depends on walked treads, not unobserved terrain or the inventory of a chunk. */
    static int blindTreadLimit(int entryY) { return Math.clamp(entryY - 16 + 10, 12, 58); }

    static int treadLimit(int entryY, boolean drift) {
        int normal = blindTreadLimit(entryY);
        return drift ? Math.min(104, normal + 50) : normal;
    }

    boolean startBarrenReturn(boolean drift) {
        if (!mining || retreatTo >= 0 || !atLast()) return false;
        if (galleryEntry == null ? depth() < (shallow ? 22 : treadLimit(treads.getFirst().getY(), drift)) : treadsFromGallery() < 24) return false;
        retreatTo = galleryEntry == null ? 0 : entryDepth;
        return true;
    }

    boolean retreating() { return retreatTo >= 0; }
    boolean atRetreatGoal() { return retreating() && player.blockPosition().equals(treads.get(retreatTo)); }
    BlockPos retreatGoal() { return treads.get(retreatTo); }
    BlockPos home() { return treads.getFirst(); }

    /** Only return along previously occupied treads that still have safe headroom and support. */
    BlockPos retreatWaypoint(Predicate<BlockPos> allowed) {
        if (!retreating()) return null;
        int i = treads.lastIndexOf(player.blockPosition());
        if (i <= retreatTo) return null;
        int to = Math.max(retreatTo, i - 14);
        for (int k = i; k >= to; k--) if (!standable(treads.get(k), allowed)) return null;
        return treads.get(to);
    }

    private final boolean mining;
    private final int targetY;
    private final boolean shallow;
    MineAstrBaritoneStoneProbe(ServerPlayer player, String runPrefix, Direction heading) {
        this(player, runPrefix, heading, false);
    }

    MineAstrBaritoneStoneProbe(ServerPlayer player, String runPrefix, Direction heading, boolean mining) {
        this(player, runPrefix, heading, mining, false);
    }

    MineAstrBaritoneStoneProbe(ServerPlayer player, String runPrefix, Direction heading, boolean mining, boolean shallow) {
        this.shallow = shallow;
        this.targetY = shallow ? Math.max(16, player.blockPosition().getY() - 6) : 16;
        this.mining = mining;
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
    boolean mining() { return mining; }
    boolean atLast() { return player.blockPosition().equals(treads.getLast()); }
    boolean usedColumn(BlockPos cell) { return recordedColumn(treads, cell); }
    int depth() { return treads.size() - 1; }

    Choice next(boolean requestReturn, Predicate<BlockPos> allowed) {
        return next(requestReturn, allowed, false);
    }

    Choice next(boolean requestReturn, Predicate<BlockPos> allowed, boolean handOffIron) {
        returning |= requestReturn;
        BlockPos here = treads.getLast();
        // Night 2026-12-12, map02 replay5: after a dig step the client can
        // settle one block off the recorded tread (gravity settle onto the
        // cut face), and the exact-equality gate then refused every
        // follow-up with off_recorded_tread, stranding the probe. If the
        // player is exactly one horizontal step from the recorded tread
        // and standing on a verified tread neighbour, snap the record to
        // the real position instead of refusing.
        if (!player.blockPosition().equals(here)) {
            BlockPos actual = player.blockPosition().immutable();
            boolean adjacent = Math.abs(actual.getX() - here.getX()) + Math.abs(actual.getZ() - here.getZ()) == 1
                    && Math.abs(actual.getY() - here.getY()) <= 1;
            if (adjacent && treads.stream().anyMatch(t -> t.equals(actual))) {
                // Player stepped back onto an earlier recorded tread: treat
                // it as a return to that tread (pop later ones).
                while (!treads.getLast().equals(actual)) {
                    if (treads.size() <= 1) break;
                    treads.removeLast();
                }
                here = actual;
            } else if (adjacent && standable(actual, allowed)) {
                treads.set(treads.size() - 1, actual);
                here = actual;
            } else {
                return new Choice(null, "off_recorded_tread");
            }
        }
        if (!player.onGround() || player.isInWater() || player.isInLava() || player.isPassenger())
            return new Choice(null, "not_grounded_dry");
        if (!allSafe(List.of(here, here.above(), here.below()), allowed))
            return new Choice(null, "unsafe_tread_bounds_or_fluid");
        if (!support(player, here.below()))
            return new Choice(null, "unsafe_tread_support:" + blockName(player, here.below()));
        if (!standable(here, allowed))
            return new Choice(null, "unsafe_tread_clearance:" + blockName(player, here) + "/" + blockName(player, here.above()));
        if (mining && depth() >= 112) return new Choice(null, "mine_leg_limit");
        if (returning || !mining && (depth() >= MAX_TREADS || cuts >= 3 * MAX_TREADS)) {
            returning = true;
            if (treads.size() == 1) return new Choice(null, "at_anchor");
            BlockPos previous = treads.get(treads.size() - 2);
            return standable(previous, allowed) && safeMove(previous, true, allowed)
                    ? new Choice(new Step(previous, false, "return"), "") : new Choice(null, "unsafe_return");
        }
        var refused = new ArrayList<String>();
        Direction front = heading;
        for (Direction direction : List.of(front, front.getClockWise(), front.getCounterClockWise(), front.getOpposite())) {
            // Fixed elevation policy, independent of any material behind the wall.
            var choice = descent(here.relative(direction).below(mining && here.getY() <= targetY ? 0 : 1), allowed);
            if (choice.step() != null || handOffIron && choice.reason().equals("iron_face")) {
                heading = direction;
                return choice;
            }
            refused.add(direction.getName() + ":" + choice.reason());
        }
        // No safe cut at this tread. Retrace one real step and exclude the
        // failed branch. Never go behind a gallery entry or improvise a jump.
        if (mining && depth() > (galleryEntry == null ? 0 : entryDepth) && deadEnds.size() < 32) {
            BlockPos previous = treads.get(treads.size() - 2);
            if (walkOffset(here, previous) && standable(previous, allowed) && safeMove(previous, true, allowed))
                return new Choice(new Step(previous, false, "return"), "");
        }
        return new Choice(null, String.join(", ", refused));
    }

    private Choice descent(BlockPos next, Predicate<BlockPos> allowed) {
        var level = player.level();
        // Never cut another tread's floor, its walking space, or its headroom.
        if (recordedColumn(treads, next) || recordedColumn(deadEnds, next)) return new Choice(null, "recorded_tread_column");
        // These adjacent checks are only for safe footing and overhead clearance.
        // Never inspect or rank hidden blocks by the material they might yield.
        // Night 2026-12-12, map02 replay6: on snow-covered ground the
        // landing cell itself is a SNOW block (the layer sits AT feet
        // level), so allSafe's clear() check passed (thin snow is clear)
        // but support() below the layer and the walkable test here kept
        // reading the snow cell as the floor. Accept a thin-snow landing
        // whose block below the snow is sturdy: the snow is brushed/dug
        // as the first cut target by the loop below, same as grass.
        boolean snowLanding = level.getBlockState(next).is(net.minecraft.world.level.block.Blocks.SNOW)
                && level.getBlockState(next).getCollisionShape(level, next).max(net.minecraft.core.Direction.Axis.Y) <= 0.05
                && support(player, next.below());
        // Split the conjunction so the refusal names the failing clause
        // (night 2026-12-12, map02 replay11: all four directions read
        // unsafe_landing_or_overhead with no way to tell which part failed;
        // instrumented replies showed support(next.below()) was the culprit
        // when the floor is a FallingBlock (sand/gravel) whose below() is
        // air - settled sand IS standable after the layer above is dug, so
        // accept it when the block two below is sturdy).
        if (!allSafe(List.of(next, next.above(), next.above(2), next.below()), allowed))
            return new Choice(null, "unsafe_landing_or_overhead:fluid_or_forbidden");
        if (!support(player, next.below())) {
            boolean settledFalling = level.getBlockState(next.below()).getBlock()
                    instanceof net.minecraft.world.level.block.FallingBlock
                    && support(player, next.below(2));
            if (!settledFalling && !snowLanding) {
                // A drop may hide a real cave. Open only the eye-level face
                // from the current solid tread. Never walk into the gap.
                BlockPos window = new BlockPos(next.getX(), player.blockPosition().getY() + 1, next.getZ());
                if (mining && cutFace(player, window, false) != null)
                    return new Choice(new Step(window, true, "cut"), "");
                return new Choice(null, "unsafe_landing_or_overhead:no_support:"
                        + blockName(player, next.below()));
            }
        }
        if (!safeMove(next, false, allowed))
            return new Choice(null, "unsafe_landing_or_overhead:overhead");
        boolean levelWalk = next.getY() == treads.getLast().getY();
        for (BlockPos target : levelWalk ? List.of(next.above(), next) : List.of(next.above(2), next.above(), next)) {
            if (MineAstrBaritoneTerrain.clear(level, target)) continue;
            // This is the exact local excavation face, not a search for hidden stone.
            // The client aims at this first hit before issuing an ordinary attack.
            // The tread target is by construction within cutOffset reach
            // (cutFace below re-verifies it); a first-hit miss here most
            // often means the bot faces away from the target column, not
            // that the face is truly occluded. Treat that as "turn first"
            // by returning a walk step toward the target column instead
            // of refusing all four directions (night 2026-12-12, map02
            // replay10: every direction read cut_occluded).
            BlockHitResult hit = MineAstrBaritoneInteraction.firstHitFace(player, target, false);
            if (hit == null) {
                BlockPos stand = next;
                if (standable(stand, allowed) && safeMove(stand, false, allowed))
                    return new Choice(new Step(stand, false, "descend"), "");
                return new Choice(null, "cut_occluded");
            }
            if (mining && MineAstrBaritoneInteraction.iron(level.getBlockState(target))) return new Choice(null, "iron_face");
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
        if ("return".equals(step.phase())) {
            BlockPos departed = treads.removeLast();
            if (mining) deadEnds.add(departed);
        }
        else treads.add(step.target());
    }

    private boolean standable(BlockPos cell, Predicate<BlockPos> allowed) {
        var level = player.level();
        return allSafe(List.of(cell, cell.above(), cell.below()), allowed)
                && MineAstrBaritoneTerrain.clear(level, cell) && MineAstrBaritoneTerrain.clear(level, cell.above())
                && support(player, cell.below());
    }

    private static String blockName(Player player, BlockPos pos) {
        return net.minecraft.core.registries.BuiltInRegistries.BLOCK.getKey(player.level().getBlockState(pos).getBlock()).toString();
    }

    static boolean support(Player player, BlockPos pos) {
        // Landing safety must give the same answer for buried stone and buried ore.
        var level = player.level();
        var state = level.getBlockState(pos);
        return MineAstrBaritoneTerrain.supportedSurface(level, pos) && !state.is(net.minecraft.tags.BlockTags.LEAVES)
                && state.isFaceSturdy(level, pos, Direction.UP);
    }

    private boolean allSafe(List<BlockPos> positions, Predicate<BlockPos> allowed) {
        var level = player.level();
        for (BlockPos pos : positions) if (!allowed.test(pos) || !level.getFluidState(pos).isEmpty()) return false;
        return true;
    }

    static boolean cuttable(BlockState state) {
        // Ice is a normal diggable block with no drops worth protecting;
        // excluding it made every frozen-lake descent refuse all four
        // directions (night 2026-12-12, map02 snowy plains).
        return state.is(Blocks.ICE) || state.is(Blocks.PACKED_ICE) || state.is(Blocks.BLUE_ICE)
                || state.is(Blocks.DIRT) || state.is(Blocks.GRASS_BLOCK) || state.is(Blocks.COARSE_DIRT)
                || state.is(Blocks.PODZOL) || state.is(Blocks.ROOTED_DIRT) || state.is(Blocks.SNOW)
                || state.is(Blocks.SNOW_BLOCK) // Stable full block, unlike powder snow.
                || state.is(Blocks.STONE) || state.is(Blocks.ANDESITE)
                || state.is(Blocks.DIORITE) || state.is(Blocks.GRANITE) || state.is(Blocks.DEEPSLATE)
                || state.is(Blocks.TUFF) || state.is(Blocks.CALCITE) || state.is(Blocks.DRIPSTONE_BLOCK)
                || state.is(Blocks.COAL_ORE) || state.is(Blocks.COPPER_ORE) || state.is(Blocks.SANDSTONE);
    }

    static boolean recordedColumn(List<BlockPos> route, BlockPos candidate) {
        return route.stream().anyMatch(p -> p.getX() == candidate.getX() && p.getZ() == candidate.getZ());
    }

    static boolean artificialStandingSpace(java.util.Set<BlockPos> confirmedCuts, BlockPos feet) {
        // A legitimate gallery may cross above an old staircase at another depth.
        return confirmedCuts.contains(feet) || confirmedCuts.contains(feet.above());
    }

    static boolean walkOffset(BlockPos from, BlockPos to) {
        return Math.abs(from.getX() - to.getX()) + Math.abs(from.getZ() - to.getZ()) == 1
                && Math.abs(from.getY() - to.getY()) <= 1;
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

    // A settled player may be 0.18 from center. A 0.30 half-width leaves
    // 0.02 clearance. Keep a positive margin without rejecting the forward
    // wall on every small overshoot and forcing a turn on a safe straight stair.
    static boolean clearOfCut(net.minecraft.world.phys.AABB body, BlockPos target) {
        return !body.inflate(.01).intersects(new net.minecraft.world.phys.AABB(target));
    }

    static BlockHitResult cutFace(Player player, BlockPos target, boolean inView) {
        var level = player.level();
        var cell = player.blockPosition();
        if (!cutOffset(target.getX() - cell.getX(), target.getY() - cell.getY(), target.getZ() - cell.getZ())
                || !player.onGround() || player.isInWater() || player.isInLava() || player.isPassenger()
                || !level.hasChunkAt(target) || !level.getWorldBorder().isWithinBounds(target)
                || !player.canInteractWithBlock(target, 0) || player.getEyePosition().distanceToSqr(Vec3.atCenterOf(target)) > 16
                || !clearOfCut(player.getBoundingBox(), target)) return null;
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
