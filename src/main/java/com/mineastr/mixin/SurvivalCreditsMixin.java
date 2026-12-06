package com.mineastr.mixin;

import com.mineastr.MineAstr;
import net.minecraft.core.BlockPos;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.server.level.ServerPlayer;
import net.minecraft.world.entity.Entity;
import net.minecraft.world.level.Level;
import net.minecraft.world.level.block.EndPortalBlock;
import net.minecraft.world.level.block.state.BlockState;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfo;

@Mixin(EndPortalBlock.class)
abstract class SurvivalCreditsMixin {
    @Inject(method = "entityInside", at = @At(value = "INVOKE",
            target = "Lnet/minecraft/server/level/ServerPlayer;showEndCredits()V"))
    private void mineastr$recordEndCredits(BlockState state, Level level, BlockPos pos, Entity entity, CallbackInfo callback) {
        if (level instanceof ServerLevel source && entity instanceof ServerPlayer player) {
            MineAstr.bridge().survivalCredits(player, source, pos);
        }
    }
}
