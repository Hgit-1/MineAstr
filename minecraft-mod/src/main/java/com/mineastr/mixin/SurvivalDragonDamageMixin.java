package com.mineastr.mixin;

import com.mineastr.MineAstr;
import net.minecraft.server.level.ServerPlayer;
import net.minecraft.world.damagesource.DamageSource;
import net.minecraft.world.entity.boss.enderdragon.EnderDragon;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfoReturnable;

@Mixin(EnderDragon.class)
abstract class SurvivalDragonDamageMixin {
    @Inject(method = "reallyHurt", at = @At("RETURN"))
    private void mineastr$recordLethalHit(DamageSource damage, float amount, CallbackInfoReturnable<Boolean> callback) {
        var dragon = (EnderDragon) (Object) this;
        if (callback.getReturnValueZ() && dragon.getHealth() <= 0 && damage.getEntity() instanceof ServerPlayer player) {
            MineAstr.bridge().survivalDragonLethal(dragon, player);
        }
    }
}
