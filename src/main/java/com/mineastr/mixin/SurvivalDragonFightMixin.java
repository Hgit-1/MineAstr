package com.mineastr.mixin;

import com.mineastr.MineAstr;
import net.minecraft.world.entity.boss.enderdragon.EnderDragon;
import net.minecraft.world.level.dimension.end.EndDragonFight;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfo;

@Mixin(EndDragonFight.class)
abstract class SurvivalDragonFightMixin {
    @Inject(method = "setDragonKilled", at = @At("TAIL"))
    private void mineastr$recordActiveExit(EnderDragon dragon, CallbackInfo callback) {
        MineAstr.bridge().survivalDragonKilled(dragon);
    }
}
