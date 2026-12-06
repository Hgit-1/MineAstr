package com.mineastr.mixin.client;

import com.mineastr.MineAstr;
import net.minecraft.client.server.IntegratedServer;
import net.minecraft.world.level.GameType;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Inject;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfoReturnable;

@Mixin(IntegratedServer.class)
abstract class IntegratedServerMixin {
    @Inject(method = "publishServer", at = @At("HEAD"))
    private void mineastr$closePrivateAgent(GameType gameType, boolean allowCommands, int port,
            CallbackInfoReturnable<Boolean> callback) {
        MineAstr.bridge().closePrivateAgent();
    }
}
