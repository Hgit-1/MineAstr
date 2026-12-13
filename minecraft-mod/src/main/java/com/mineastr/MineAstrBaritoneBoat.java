package com.mineastr;

import net.minecraft.core.BlockPos;
import net.minecraft.core.Direction;
import net.minecraft.world.entity.player.Player;
import net.minecraft.world.item.BoatItem;
import net.minecraft.world.level.ClipContext;
import net.minecraft.world.phys.HitResult;
import net.minecraft.world.phys.Vec3;
import java.util.function.Predicate;

/** Short crossing from a dry shore to a visible landing, using an actual boat. */
final class MineAstrBaritoneBoat {
    static final String SEEK = "boat_cross";
    static int slot(Player p) {
        for (int i = 0; i < 9; i++)
            if (p.getInventory().getItem(i).getItem() instanceof BoatItem) return i;
        return -1;
    }

    static BlockPos landing(Player p, Predicate<BlockPos> allowed) {
        if (!p.onGround() || p.isInWater() || p.isPassenger() || slot(p) < 0) return null;
        var level = p.level();
        var from = p.blockPosition();
        for (Direction side : Direction.Plane.HORIZONTAL) {
            for (int k = 1; k <= 48; k++) {
                var water = from.relative(side, k).below();
                if (!level.hasChunkAt(water) || !allowed.test(water) || !allowed.test(water.above())) break;
                if (!MineAstrBaritoneWater.surface(level, water)) {
                    if (k < 12 || !MineAstrBaritoneTerrain.walkable(p,water.above())) break;
                    var hit = level.clip(new ClipContext(p.getEyePosition(),Vec3.atCenterOf(water).add(0,.48,0),
                            ClipContext.Block.COLLIDER,ClipContext.Fluid.ANY,p));
                    if (hit.getType()==HitResult.Type.BLOCK && hit.getBlockPos().equals(water)
                            && hit.getDirection()==Direction.UP) return water.above();
                    break;
                }
                if (!MineAstrBaritoneWater.surface(level,water.relative(side.getClockWise()))
                        || !MineAstrBaritoneWater.surface(level,water.relative(side.getCounterClockWise()))) break;
            }
        }
        return null;
    }
}
