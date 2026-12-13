package com.mineastr;

import net.minecraft.core.BlockPos;
import net.minecraft.core.Direction;
import net.minecraft.world.entity.player.Player;

import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Collections;
import java.util.Comparator;
import java.util.HashMap;
import java.util.HashSet;
import java.util.List;
import java.util.PriorityQueue;
import java.util.Set;
import java.util.function.BiPredicate;
import java.util.function.Consumer;

/** Loaded collision, footing and open water only. Never use the material or contents of a wall as a path cue. */
final class MineAstrBaritoneFootpaths {
    private static final int[] HEIGHTS = {0, 1, -1, -2};
    private static final int LIMIT = 2400;

    private static boolean edge(Player player, BlockPos from, BlockPos to, boolean fromWet, boolean wet) {
        var level = player.level();
        int dy = to.getY() - from.getY();
        if (wet || fromWet) {
            if (wet ? fromWet ? dy != 0 : dy != 0 && dy != -1
                    : dy < 0 || dy > 1 || !MineAstrBaritoneWater.exit(level, to)) return false;
        } else if (!MineAstrBaritoneTerrain.walkable(player, to)
                || !MineAstrBaritoneTerrain.supportedSurface(level, to.below())) return false;
        if (dy > 0 && !MineAstrBaritoneTerrain.clear(level, from.above(2))) return false;
        return dy >= 0 || MineAstrBaritoneTerrain.clear(level, to.above(2))
                && (dy != -2 || MineAstrBaritoneTerrain.clear(level, to.above(3)));
    }

    /** The manual shore walker must recheck the same edge just before using the movement keys. */
    static boolean validEdge(Player player, BlockPos from, BlockPos to) {
        int dy = to.getY() - from.getY();
        return Math.abs(to.getX()-from.getX()) + Math.abs(to.getZ()-from.getZ()) == 1 && dy >= -2 && dy <= 1
                && edge(player, from, to, MineAstrBaritoneWater.surface(player.level(), from),
                    MineAstrBaritoneWater.surface(player.level(), to));
    }

    private static final class Geometry {
        final Player player;
        final HashMap<BlockPos, Boolean> water = new HashMap<>();
        Geometry(Player p) { player = p; }
        boolean wet(BlockPos p) { return water.computeIfAbsent(p, k -> MineAstrBaritoneWater.surface(player.level(), k)); }
        boolean connects(BlockPos a, BlockPos b) { return edge(player, a, b, wet(a), wet(b)); }
    }

    private static void neighbors(BlockPos from, BiPredicate<BlockPos,BlockPos> pass, Consumer<BlockPos> visit) {
        for (Direction dir : Direction.Plane.HORIZONTAL) for (int dy : HEIGHTS) {
            var to = from.relative(dir).above(dy);
            if (pass.test(from, to)) { visit.accept(to); break; }
        }
    }

    static Set<BlockPos> reachable(Player player, Set<BlockPos> candidates) {
        return reachable(player, candidates, false);
    }

    static Set<BlockPos> reachable(Player player, Set<BlockPos> candidates, boolean dry) {
        var origin = player.blockPosition();
        var reached = new HashSet<BlockPos>();
        var queue = new ArrayDeque<BlockPos>();
        var left = new HashSet<>(candidates);
        var geometry = new Geometry(player);
        queue.add(origin); reached.add(origin); left.remove(origin);
        while (!left.isEmpty() && !queue.isEmpty() && reached.size() < (dry ? 2 * LIMIT : LIMIT)) {
            neighbors(queue.removeFirst(), (a,b) -> (!dry || !geometry.wet(b)) && geometry.connects(a,b), to -> {
                if (origin.distSqr(to) <= (dry ? 48*48 : 36*36) && reached.add(to)) { queue.addLast(to); left.remove(to); }
            });
        }
        return reached;
    }

    /** One bounded route for the client, excluding the start. A dry destination across a pond
     * can require initially swimming *away* from it to climb a safe bank. Greedy swimming loses this information. */
    static List<BlockPos> route(Player p, BlockPos start, BlockPos goal) {
        var geometry = new Geometry(p);
        if (!geometry.wet(start) && !geometry.wet(goal)) {
            var land = route(start, goal, (a, b) -> !geometry.wet(b) && geometry.connects(a, b));
            if (!land.isEmpty()) return land;
        }
        return route(start, goal, geometry::connects);
    }

    private record Node(BlockPos pos, int length, int estimate) {}
    static List<BlockPos> route(BlockPos start, BlockPos goal, BiPredicate<BlockPos,BlockPos> pass) {
        var queue = new PriorityQueue<Node>(Comparator.comparingInt(Node::estimate).thenComparingInt(n -> -n.length()));
        var previous = new HashMap<BlockPos,BlockPos>();
        var length = new HashMap<BlockPos,Integer>();
        queue.add(new Node(start, 0, 0)); length.put(start, 0);
        while (!queue.isEmpty() && length.size() <= LIMIT) {
            var node = queue.poll();
            if (node.length() != length.get(node.pos())) continue;
            if (goal.equals(node.pos())) {
                var path = new ArrayList<BlockPos>();
                for (var at = goal; !at.equals(start); at = previous.get(at)) path.add(at);
                Collections.reverse(path); return path;
            }
            neighbors(node.pos(), pass, to -> {
                int n = node.length()+1;
                if (n > 96 || start.distSqr(to) > 64*64 || n >= length.getOrDefault(to, Integer.MAX_VALUE)) return;
                int horizontal = Math.abs(to.getX()-goal.getX()) + Math.abs(to.getZ()-goal.getZ());
                length.put(to, n); previous.put(to, node.pos());
                queue.add(new Node(to, n, n + horizontal));
            });
        }
        return List.of();
    }
}
