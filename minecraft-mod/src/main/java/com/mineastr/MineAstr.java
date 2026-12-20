package com.mineastr;

import com.mojang.logging.LogUtils;
import net.neoforged.bus.api.IEventBus;
import net.neoforged.bus.api.EventPriority;
import net.neoforged.bus.api.SubscribeEvent;
import net.neoforged.api.distmarker.Dist;
import net.neoforged.fml.ModContainer;
import net.neoforged.fml.common.Mod;
import net.neoforged.fml.config.ModConfig;
import net.neoforged.fml.loading.FMLEnvironment;
import net.neoforged.neoforge.common.NeoForge;
import net.neoforged.neoforge.event.RegisterCommandsEvent;
import net.neoforged.neoforge.event.OnDatapackSyncEvent;
import net.neoforged.neoforge.event.ServerChatEvent;
import net.neoforged.neoforge.event.entity.player.PlayerEvent;
import net.neoforged.neoforge.event.entity.player.PlayerInteractEvent;
import net.neoforged.neoforge.event.entity.player.AdvancementEvent;
import net.neoforged.neoforge.event.entity.living.LivingDeathEvent;
import net.neoforged.neoforge.event.entity.living.LivingDamageEvent;
import net.minecraft.server.level.ServerPlayer;
import net.minecraft.world.entity.boss.enderdragon.EnderDragon;
import net.neoforged.neoforge.event.level.BlockEvent;
import net.neoforged.neoforge.event.server.ServerStartedEvent;
import net.neoforged.neoforge.event.server.ServerStoppingEvent;
import net.neoforged.neoforge.event.tick.ServerTickEvent;
import org.slf4j.Logger;

@Mod(MineAstr.MODID)
public final class MineAstr {
    public static final String MODID = "mineastr";
    public static final String MOD_VERSION = "0.12.1";
    public static final Logger LOGGER = LogUtils.getLogger();

    private static MineAstrBridge activeBridge;

    private final MineAstrBridge bridge;
    private final MineAstrServerEntitySpike entitySpike = new MineAstrServerEntitySpike();

    public MineAstr(IEventBus modEventBus, ModContainer modContainer) {
        this.bridge = new MineAstrBridge();
        activeBridge = this.bridge;
        NeoForge.EVENT_BUS.register(this);
        NeoForge.EVENT_BUS.register(new com.mineastr.record.HumanRecording());
        modEventBus.addListener(MineAstrNetwork::register);
        modContainer.registerConfig(ModConfig.Type.COMMON, MineAstrConfig.SPEC);
        if (FMLEnvironment.dist == Dist.CLIENT) {
            modContainer.registerConfig(ModConfig.Type.CLIENT, MineAstrClientConfig.SPEC);
            initClient(modContainer);
        }
    }

    public static MineAstrBridge bridge() {
        if (activeBridge == null) {
            activeBridge = new MineAstrBridge();
        }
        return activeBridge;
    }

    private static void initClient(ModContainer modContainer) {
        try {
            Class<?> clientClass = Class.forName("com.mineastr.MineAstrClient");
            clientClass.getMethod("init", ModContainer.class).invoke(null, modContainer);
        } catch (ReflectiveOperationException exc) {
            LOGGER.warn("MineAstr 客户端初始化失败：{}", exc.getMessage());
        }
    }

    @SubscribeEvent
    public void onServerStarted(ServerStartedEvent event) {
        entitySpike.start(event.getServer());
        if (FMLEnvironment.dist == Dist.CLIENT && !event.getServer().isDedicatedServer()) {
            MineAstrLocalAccess.load(event.getServer());
        }
        if (!event.getServer().isDedicatedServer()
                && FMLEnvironment.dist == Dist.CLIENT
                && MineAstrLocalAccess.mode(event.getServer()) == MineAstrLocalAccess.Mode.OFF
                && !MineAstrClientConfig.LOCAL_WORLD_SERVER_ENABLED.getAsBoolean()) {
            LOGGER.info("MineAstr 本地世界服务端桥接默认关闭；可在客户端配置界面中启用。");
            return;
        }
        bridge.start(event.getServer());
    }

    @SubscribeEvent
    public void onServerStopping(ServerStoppingEvent event) {
        MineAstrLocalAccess.clear(event.getServer());
        entitySpike.close();
        bridge.stop();
    }

    @SubscribeEvent
    public void onServerChat(ServerChatEvent event) {
        bridge.forwardChat(event.getPlayer(), event.getRawText());
    }

    @SubscribeEvent
    public void onRegisterCommands(RegisterCommandsEvent event) {
        MineAstrCommands.register(event.getDispatcher(), bridge);
        MineAstrEntitySpikeCommands.register(event.getDispatcher(), entitySpike);
    }

    @SubscribeEvent
    public void onDatapackSync(OnDatapackSyncEvent event) {
        if (event.getPlayer() == null) {
            bridge.refreshKnowledgeSnapshot(event.getPlayerList().getServer());
        }
    }

    @SubscribeEvent
    public void onServerTick(ServerTickEvent.Post event) {
        entitySpike.tick();
        bridge.tickActivity(event.getServer());
    }

    @SubscribeEvent
    public void onPlayerLoggedIn(PlayerEvent.PlayerLoggedInEvent event) {
        if (event.getEntity() instanceof net.minecraft.server.level.ServerPlayer player) {
            entitySpike.announceTo(player);
            bridge.updateAgentPlayerPresence(player, true);
            bridge.forwardPlayerPresence(player, true);
            bridge.onPlayerLogin(player);
        }
    }

    @SubscribeEvent
    public void onPlayerLoggedOut(PlayerEvent.PlayerLoggedOutEvent event) {
        if (event.getEntity() instanceof net.minecraft.server.level.ServerPlayer player) {
            bridge.updateAgentPlayerPresence(player, false);
            bridge.forwardPlayerPresence(player, false);
            bridge.unregisterClientCapability(player);
        }
    }

    @SubscribeEvent
    public void onSurvivalDimension(PlayerEvent.PlayerChangedDimensionEvent event) {
        if (event.getEntity() instanceof ServerPlayer player) bridge.survivalDimension(player, event.getFrom(), event.getTo());
    }

    @SubscribeEvent
    public void onSurvivalRespawn(PlayerEvent.PlayerRespawnEvent event) {
        if (event.getEntity() instanceof ServerPlayer player) bridge.survivalRespawn(player, event.isEndConquered());
    }

    @SubscribeEvent(priority = EventPriority.LOWEST)
    public void onPlayerDeath(LivingDeathEvent event) {
        if (!event.isCanceled()
                && event.getEntity() instanceof net.minecraft.server.level.ServerPlayer player) {
            bridge.survivalDeath(player);
            bridge.forwardPlayerDeath(player, event.getSource().getLocalizedDeathMessage(player));
        }
    }

    @SubscribeEvent
    public void onAdvancementEarned(AdvancementEvent.AdvancementEarnEvent event) {
        if (event.getEntity() instanceof net.minecraft.server.level.ServerPlayer player) {
            bridge.forwardPlayerAdvancement(player, event.getAdvancement());
        }
    }

    @SubscribeEvent(priority = EventPriority.LOWEST)
    public void onPickupAttempt(net.neoforged.neoforge.event.entity.player.ItemEntityPickupEvent.Pre event) {
        if (event.getPlayer() instanceof ServerPlayer player && !bridge.permitBaritonePickup(player, event.getItemEntity()))
            event.setCanPickup(net.neoforged.neoforge.common.util.TriState.FALSE);
    }

    @SubscribeEvent
    public void onPickupCompleted(net.neoforged.neoforge.event.entity.player.ItemEntityPickupEvent.Post event) {
        if (event.getPlayer() instanceof ServerPlayer player)
            bridge.recordBaritonePickup(player, event.getItemEntity(), event.getOriginalStack(), event.getCurrentStack());
    }

    @SubscribeEvent(priority = EventPriority.LOWEST)
    public void onBlockBroken(BlockEvent.BreakEvent event) {
        if (event.isCanceled()) return;
        if (event.getPlayer() instanceof ServerPlayer player
                && !bridge.permitBaritoneBreak(player, event.getPos(), event.getState())) {
            event.setCanceled(true);
            return;
        }
        if (event.getLevel() instanceof net.minecraft.server.level.ServerLevel level) {
            bridge.invalidateAgentNavigationStructure(level.dimension().location().toString(), event.getPos());
            // The post-break state is known here: the block is about to become air.
            // Recording it now is what lets the Agent see a mined ore immediately
            // instead of waiting for its next raycast sweep.
            bridge.recordObservationBlockChange(level, event.getPos(), event.getState(),
                    net.minecraft.world.level.block.Blocks.AIR.defaultBlockState(), "block_break");
            if (event.getPlayer() instanceof net.minecraft.server.level.ServerPlayer player) {
                bridge.recordLearningBlockChange(player, "block_break", level, event.getPos(), event.getState());
            }
        }
    }

    @SubscribeEvent
    public void onBlockPlaced(BlockEvent.EntityPlaceEvent event) {
        if (event.getLevel() instanceof net.minecraft.server.level.ServerLevel level) {
            bridge.invalidateAgentNavigationStructure(level.dimension().location().toString(), event.getPos());
            bridge.recordObservationBlockChange(level, event.getPos(),
                    level.getBlockState(event.getPos()), event.getPlacedBlock(), "block_place");
            if (event.getEntity() instanceof net.minecraft.server.level.ServerPlayer player) {
                bridge.recordLearningBlockChange(player, "block_place", level, event.getPos(), event.getPlacedBlock());
            }
        }
    }

    @SubscribeEvent
    public void onRightClickBlock(PlayerInteractEvent.RightClickBlock event) {
        if (event.getEntity() instanceof net.minecraft.server.level.ServerPlayer player
                && event.getLevel() instanceof net.minecraft.server.level.ServerLevel level) {
            bridge.recordLearningInteraction(
                    player, event.getPos(), level.getBlockState(event.getPos()), event.getItemStack());
        }
    }
}
