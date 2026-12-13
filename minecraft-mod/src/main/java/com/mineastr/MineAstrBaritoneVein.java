package com.mineastr;

import net.minecraft.core.BlockPos;
import net.minecraft.server.level.ServerPlayer;
import net.minecraft.tags.BlockTags;
import net.minecraft.world.level.ClipContext;
import net.minecraft.world.phys.HitResult;
import net.minecraft.world.phys.Vec3;

import java.util.Comparator;
import java.util.HashSet;
import java.util.LinkedHashSet;
import java.util.Set;
import java.util.function.Predicate;

/** A player can work around a vein they just mined. Never inspect what is behind an intact face. */
final class MineAstrBaritoneVein {
    enum Kind { LOOK_AT_ORE, MOVE, CLEAR_STONE }
    record Step(Kind kind, BlockPos pos) {}
    private static final int CUT_LIMIT = 8, STAND_LIMIT = 4;
    final String digTask;
    final BlockPos opening;
    private final ServerPlayer player;
    private final String dimension;
    private final long expires;
    private final Set<BlockPos> triedStands = new HashSet<>(), triedCuts = new HashSet<>();

    MineAstrBaritoneVein(ServerPlayer player, String dimension, String digTask, BlockPos opening, long now) {
        this.player = player;
        this.dimension = dimension;
        this.digTask = digTask;
        this.opening = opening.immutable();
        expires = now + 55_000;
    }

    static boolean sameRun(String dig, String next) {
        int dash = dig.lastIndexOf('-');
        return dash > 5 && dig.startsWith("surv-") && next.startsWith(dig.substring(0, dash + 1));
    }

    boolean live(ServerPlayer p, String task, long now) {
        return p == player && p.isAlive() && now < expires && sameRun(digTask, task)
                && p.level().dimension().location().toString().equals(dimension) && p.blockPosition().distSqr(opening) <= 81;
    }

    static boolean inShell(BlockPos a, BlockPos p) {
        return !p.equals(a) && Math.abs(p.getX()-a.getX()) <= 1 && Math.abs(p.getY()-a.getY()) <= 1
                && Math.abs(p.getZ()-a.getZ()) <= 1;
    }

    /** Fast path after an attributed break: recheck the exposed ring before another cave-wide survey. */
    Step immediateNeighbor(Predicate<BlockPos> allowed) {
        var eye = player.getEyePosition();
        BlockPos best = null;
        double distance = Double.POSITIVE_INFINITY;
        for (var p : BlockPos.betweenClosed(opening.offset(-1,-1,-1), opening.offset(1,1,1))) {
            double d = eye.distanceToSqr(Vec3.atCenterOf(p));
            if (!inShell(opening,p) || d > 16 || d >= distance || !allowed.test(p)
                    || MineAstrBaritoneInteraction.firstHitFace(player,p,false) == null
                    || !MineAstrBaritoneInteraction.iron(player.level().getBlockState(p))
                    || MineAstrBaritoneInteraction.digFace(player,p) == null) continue;
            best = p.immutable(); distance = d;
        }
        return best == null ? null : new Step(Kind.LOOK_AT_ORE,best);
    }

    /** Only first hits from the real player's current eyes can supply a material. */
    Step next(Predicate<BlockPos> allowed, Predicate<BlockPos> visibleFloor) {
        var eye = player.getEyePosition();
        var here = player.blockPosition();
        var level = player.serverLevel();
        BlockPos bestCut = null, seenIron = null;
        double cutCost = Double.POSITIVE_INFINITY;
        for (var p : BlockPos.betweenClosed(opening.offset(-1,-1,-1), opening.offset(1,1,1))) {
            if (!inShell(opening,p) || !allowed.test(p)) continue;
            if (!MineAstrOpticalResourceDetection.opticallyVisible(player, p)) continue;
            var state = level.getBlockState(p);
            if (MineAstrBaritoneInteraction.iron(state)) {
                // Physical interaction still requires real hit and reach for digging.
                if (MineAstrBaritoneInteraction.digFace(player,p) != null) return new Step(Kind.LOOK_AT_ORE,p.immutable());
                if (seenIron == null || eye.distanceToSqr(Vec3.atCenterOf(p)) < eye.distanceToSqr(Vec3.atCenterOf(seenIron))) seenIron = p.immutable();
            } else if (triedCuts.size() < CUT_LIMIT && !triedCuts.contains(p) && state.is(BlockTags.BASE_STONE_OVERWORLD)
                    && MineAstrBaritoneInteraction.digFace(player,p) != null) {
                // Try the six immediate faces first, then edges and corners. A material behind p never affects this order.
                double cost = p.distManhattan(opening) * 10 + eye.distanceToSqr(Vec3.atCenterOf(p)) * .25;
                if (cost < cutCost) { bestCut = p.immutable(); cutCost = cost; }
            }
        }
        if (bestCut != null && seenIron == null) return new Step(Kind.CLEAR_STONE, bestCut);
        BlockPos stand = lookout(allowed, visibleFloor, seenIron);
        return stand != null ? new Step(Kind.MOVE, stand) : bestCut == null ? null : new Step(Kind.CLEAR_STONE,bestCut);
    }

    /** A different *already visible floor*, not a hidden drop or the location of a buried ore. */
    BlockPos lookout(Predicate<BlockPos> allowed, Predicate<BlockPos> visibleFloor, BlockPos seenIron) {
        if (triedStands.size() >= STAND_LIMIT) return null;
        var here = player.blockPosition();
        var choices = new LinkedHashSet<BlockPos>();
        for (var p : BlockPos.betweenClosed(opening.offset(-2,-2,-2), opening.offset(2,1,2))) {
            if (here.equals(p) || here.distSqr(p) > 64 || triedStands.contains(p) || !allowed.test(p)
                    || !MineAstrBaritoneTerrain.walkable(player,p) || !visibleFloor.test(p)) continue;
            if (seenIron != null && (seenIron.equals(p.below()) || Vec3.atBottomCenterOf(p).add(0,player.getEyeHeight(),0)
                    .distanceToSqr(Vec3.atCenterOf(seenIron)) > 16)) continue;
            choices.add(p.immutable());
        }
        choices.retainAll(MineAstrBaritoneFootpaths.reachable(player,choices));
        return choices.stream().min(Comparator.comparingDouble(p -> {
            // Prefer a view into the remembered hole. Test only collision along this sight line, not material.
            var eye = Vec3.atBottomCenterOf(p).add(0,player.getEyeHeight(),0);
            var target = seenIron != null ? seenIron : opening;
            var hit = player.level().clip(new ClipContext(eye, Vec3.atCenterOf(target), ClipContext.Block.COLLIDER, ClipContext.Fluid.ANY, player));
            double penalty = hit.getType() == HitResult.Type.MISS || hit.getBlockPos().equals(target) ? 0 : 20;
            return penalty + p.distSqr(target) + .15 * here.distSqr(p);
        })).orElse(null);
    }

    void attempt(Step step) {
        if (step.kind() == Kind.MOVE) triedStands.add(step.pos());
        if (step.kind() == Kind.CLEAR_STONE) triedCuts.add(step.pos());
    }
}
