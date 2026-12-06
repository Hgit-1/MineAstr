package com.mineastr.mixin;

import com.mineastr.MineAstr;
import net.minecraft.core.BlockPos;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.server.level.ServerPlayer;
import net.minecraft.world.entity.Entity;
import net.minecraft.world.level.block.EndPortalBlock;
import net.minecraft.world.level.block.NetherPortalBlock;
import net.minecraft.world.level.portal.DimensionTransition;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfoReturnable;

@Mixin({EndPortalBlock.class, NetherPortalBlock.class})
abstract class SurvivalPortalMixin {
    @Inject(method = "getPortalDestination", at = @At("RETURN"))
    private void mineastr$recordVanillaPortal(ServerLevel source, Entity entity, BlockPos position,
            CallbackInfoReturnable<DimensionTransition> callback) {
        if (entity instanceof ServerPlayer player) {
            MineAstr.bridge().survivalPortal(player, source, position, callback.getReturnValue(),
                    (Object) this instanceof EndPortalBlock);
        }
    }
}
