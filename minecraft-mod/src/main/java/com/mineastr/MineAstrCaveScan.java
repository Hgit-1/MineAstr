package com.mineastr;

import net.minecraft.core.BlockPos;
import net.minecraft.world.phys.Vec3;
import net.minecraft.world.phys.shapes.VoxelShape;

import java.util.LinkedHashSet;
import java.util.Set;
import java.util.function.Function;
import java.util.function.Predicate;

/** Short optical samples interleaved with an active iron survey; never takes movement or click control. */
final class MineAstrCaveScan {
    private static final int[] PITCHES = {72, 50, 32, 16, 0, -24, -50}; // Minecraft: positive points down
    private long tick;
    private Vec3 last;
    private int section;
    BlockPos lead;

    MineAstrCaveScan(long tick, Vec3 start) { this.tick = tick; last = start; }

    int advance(long now, Vec3 feet) {
        // Polls of /status in the same game tick and stationary waits add no work.
        if (now - tick < 2 || feet.distanceToSqr(last) < .01) return -1;
        tick = now;
        last = feet;
        int result = section;
        section = (section + 1) % 12;
        return result;
    }

    static Set<BlockPos> visibleSlice(int section, Vec3 eye, Function<BlockPos, VoxelShape> shapes,
                                      Predicate<BlockPos> iron) {
        var found = new LinkedHashSet<BlockPos>();
        for (int yaw = section * 30; yaw < (section + 1) * 30; yaw += 15) for (int pitch : PITCHES) {
            Vec3 end = eye.add(Vec3.directionFromRotation(pitch, yaw).scale(8));
            var hit = MineAstrOpticalResourceDetection.firstHit(eye, end, shapes);
            if (hit != null && iron.test(hit.getBlockPos())) found.add(hit.getBlockPos().immutable());
        }
        return found;
    }
}
