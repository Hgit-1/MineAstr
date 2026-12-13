package com.mineastr;

import net.minecraft.core.BlockPos;
import net.minecraft.core.Direction;
import net.minecraft.world.entity.player.Player;
import net.minecraft.world.level.BlockGetter;
import net.minecraft.world.level.block.Blocks;
import net.minecraft.world.level.block.FallingBlock;
import net.minecraft.world.level.block.PointedDripstoneBlock;
import net.minecraft.world.level.block.state.BlockState;
import net.minecraft.world.level.block.state.properties.DripstoneThickness;
import net.minecraft.world.phys.AABB;
import net.minecraft.world.phys.Vec3;
import net.minecraft.world.phys.shapes.CollisionContext;

import java.util.ArrayDeque;
import java.util.HashSet;
import java.util.function.Predicate;

/** Actual feet cells and dry collision surfaces, not Baritone's node above a partial support. */
final class MineAstrCaveGround {
    static final String STEP = "cave_step";
    private static final double HALF_WIDTH = .30, BODY = 1.80, EPS = 1e-6;
    private final BlockGetter level;
    private final Predicate<BlockPos> allowed;
    private final CollisionContext context;

    record Stand(BlockPos support, double y, boolean tip) {}
    MineAstrCaveGround(BlockGetter level, Predicate<BlockPos> allowed, CollisionContext context) {
        this.level = level; this.allowed = allowed; this.context = context;
    }
    static MineAstrCaveGround forPlayer(Player p, Predicate<BlockPos> permitted) {
        var level = p.level();
        return new MineAstrCaveGround(level, q -> !level.isOutsideBuildHeight(q) && level.hasChunkAt(q)
                && level.getWorldBorder().isWithinBounds(q) && permitted.test(q), CollisionContext.of(p));
    }

    private static boolean tip(BlockState s) {
        return s.is(Blocks.POINTED_DRIPSTONE) && s.getValue(PointedDripstoneBlock.TIP_DIRECTION) == Direction.UP
                && s.getValue(PointedDripstoneBlock.THICKNESS) == DripstoneThickness.TIP;
    }
    private BlockState dry(BlockPos p) {
        if (!allowed.test(p)) return null;
        var s = level.getBlockState(p);
        return s.getFluidState().isEmpty() && !s.is(Blocks.CACTUS) && !s.is(Blocks.MAGMA_BLOCK)
                && !s.is(Blocks.POWDER_SNOW) && !s.is(Blocks.FIRE) && !s.is(Blocks.SOUL_FIRE)
                && !s.is(Blocks.CAMPFIRE) && !s.is(Blocks.SOUL_CAMPFIRE) && !s.is(Blocks.SWEET_BERRY_BUSH)
                && !s.is(Blocks.WITHER_ROSE) && !s.is(Blocks.COBWEB) && (!s.is(Blocks.POINTED_DRIPSTONE) || tip(s)) ? s : null;
    }
    private double top(BlockState s, BlockPos p) {
        double highest = 0;
        for (var box : s.getCollisionShape(level, p, context).toAabbs()) {
            if (box.minX < .5+HALF_WIDTH && box.maxX > .5-HALF_WIDTH && box.minZ < .5+HALF_WIDTH && box.maxZ > .5-HALF_WIDTH)
                highest = Math.max(highest, box.maxY);
        }
        return highest;
    }
    // Stable support for a loose floor or an isolated tip. Never count the next
    // segment of a tall stalagmite as the ground under a nominal "tip".
    private boolean bearing(BlockPos p) {
        for (int n = 0; n < 8; n++, p = p.below()) {
            var s = dry(p);
            if (s == null || s.is(Blocks.POINTED_DRIPSTONE) || !s.isFaceSturdy(level, p, Direction.UP)) return false;
            if (!(s.getBlock() instanceof FallingBlock)) return true;
        }
        return false;
    }
    private boolean clear(BlockPos a, BlockPos b, double bottom, double ceiling) {
        AABB space = new AABB(Math.min(a.getX(),b.getX())+.5-HALF_WIDTH, bottom+EPS, Math.min(a.getZ(),b.getZ())+.5-HALF_WIDTH,
                Math.max(a.getX(),b.getX())+.5+HALF_WIDTH, ceiling-EPS, Math.max(a.getZ(),b.getZ())+.5+HALF_WIDTH);
        for (BlockPos p : BlockPos.betweenClosed(BlockPos.containing(space.minX, space.minY, space.minZ),
                BlockPos.containing(space.maxX, space.maxY, space.maxZ))) {
            var s = dry(p);
            if (s == null) return false;
            for (var box : s.getCollisionShape(level, p, context).toAabbs()) if (space.intersects(box.move(p))) return false;
        }
        return true;
    }
    Stand stand(BlockPos feet) {
        var support = feet;
        var state = dry(support);
        if (state == null) return null;
        double top = top(state, support);
        if (top >= 1) return null; // the feet cell would actually be above this block
        if (top <= 0) {
            support = feet.below(); state = dry(support);
            if (state == null || (top = top(state, support)) != 1) return null;
        }
        if ((tip(state) || state.getBlock() instanceof FallingBlock) && !bearing(support.below())) return null;
        double y = support.getY() + top;
        return clear(feet, feet, y, y + BODY) ? new Stand(support, y, tip(state)) : null;
    }
    boolean edge(BlockPos from, BlockPos to, float health) {
        if (Math.abs(from.getX()-to.getX()) + Math.abs(from.getZ()-to.getZ()) != 1) return false;
        Stand a = stand(from), b = stand(to);
        if (a == null || b == null) return false;
        double drop = a.y - b.y;
        if (drop < -1.2 || (b.tip && drop > .6 + EPS) || !MineAstrDamagePrediction.acceptableDryDrop(drop, health)) return false;
        double higher = Math.max(a.y, b.y), peak = -drop > .6 ? a.y+1.25 : higher;
        return clear(from, to, higher, peak+BODY) && clear(from, from, a.y, peak+BODY) && clear(to, to, b.y, peak+BODY);
    }
    boolean special(BlockPos from, BlockPos to) {
        return Math.abs(from.getX()-to.getX()) + Math.abs(from.getZ()-to.getZ()) == 1
                && (from.getY()-to.getY() > 2 || partial(from) || partial(to));
    }
    boolean partial(BlockPos p) { var s = stand(p); return s != null && s.support.equals(p); }
    static boolean inCorridor(BlockPos from, BlockPos to, Vec3 feet) {
        BlockPos at = BlockPos.containing(feet);
        return ((at.getX()==from.getX() && at.getZ()==from.getZ()) || (at.getX()==to.getX() && at.getZ()==to.getZ()))
                && feet.y >= Math.min(from.getY(),to.getY())-.05 && feet.y <= Math.max(from.getY(),to.getY())+2.25;
    }
    static boolean needsJump(Stand a, Stand b) { return b.y-a.y > .6 + EPS; }
    boolean settled(Player p, BlockPos feet) {
        var s = stand(feet);
        return s != null && p.onGround() && p.blockPosition().equals(feet) && Math.abs(p.getY()-s.y) <= .08;
    }
    boolean canReturn(BlockPos low, BlockPos lip, float hp) {
        if (edge(low, lip, hp)) return true;
        record Hop(BlockPos p, int depth) {}
        var seen = new HashSet<BlockPos>(); var queue = new ArrayDeque<Hop>();
        seen.add(low); queue.add(new Hop(low,0));
        while (!queue.isEmpty() && seen.size() <= 160) {
            var h = queue.removeFirst();
            if (h.depth >= 16) continue;
            for (Direction dir : Direction.Plane.HORIZONTAL) for (int dy = 1; dy >= -1; dy--) {
                var next = h.p.relative(dir).above(dy);
                if (seen.contains(next) || next.getY() < low.getY()-1 || next.getY() > lip.getY()+1
                        || Math.abs(next.getX()-low.getX())+Math.abs(next.getZ()-low.getZ()) > 6 || !edge(h.p,next,hp)) continue;
                if (next.equals(lip)) return true;
                seen.add(next); queue.addLast(new Hop(next,h.depth+1));
            }
        }
        return false;
    }
    // The support itself must be in sight, not just air above an unseen ledge.
    boolean visibleStand(Player player, BlockPos feet) {
        var s = stand(feet);
        if (s == null) return false;
        var eyes = player.getEyePosition();
        for (double x : new double[]{.5,.06,.94}) for (double z : new double[]{.5,.06,.94}) {
            var end = new Vec3(feet.getX()+x, s.y-.02, feet.getZ()+z);
            // These physically adjacent steps may straddle a chunk boundary.
            if (!MineAstrBaritoneBackend.loadedRayChunks(eyes, end, player.level()::hasChunk)) continue;
            var hit = player.level().clip(new net.minecraft.world.level.ClipContext(eyes, end,
                    net.minecraft.world.level.ClipContext.Block.COLLIDER, net.minecraft.world.level.ClipContext.Fluid.ANY, player));
            if (hit.getType() == net.minecraft.world.phys.HitResult.Type.BLOCK && hit.getDirection() == Direction.UP
                    && hit.getBlockPos().equals(s.support) && Math.abs(hit.getLocation().y-s.y) <= .03) return true;
        }
        return false;
    }
}
