package com.mineastr.record;

import com.google.gson.JsonObject;
import java.nio.file.Path;
import net.minecraft.server.MinecraftServer;
import net.minecraft.server.level.ServerPlayer;
import net.minecraft.world.item.ItemStack;
import net.minecraft.world.level.block.Blocks;
import net.neoforged.bus.api.EventPriority;
import net.neoforged.bus.api.SubscribeEvent;
import net.neoforged.neoforge.event.entity.player.PlayerEvent;
import net.neoforged.neoforge.event.level.BlockEvent;
import net.neoforged.neoforge.event.server.ServerStoppingEvent;
import net.neoforged.neoforge.event.tick.ServerTickEvent;

/** Opt-in recorder for the owner of a private singleplayer world. Runs independently of the bridge. */
public final class HumanRecording {
    private static final MineAstrRecorder RECORDER = new MineAstrRecorder();
    private static final MineAstrRecorder AGENT_RECORDER = new MineAstrRecorder();
    private static volatile MinecraftServer recordingServer;
    private record AgentTarget(MinecraftServer server, java.util.UUID player) {}
    private static volatile AgentTarget agentTarget;

    /** Read by the integrated client when rendering an unattended recording. */
    static boolean agentRecording(MinecraftServer server) {
        AgentTarget target = agentTarget;
        return target != null && target.server() == server && isPrivate(server);
    }

    /** Called on the server thread for a verified survival participant. */
    public static JsonObject startAgent(MinecraftServer server, ServerPlayer player, Path directory) {
        if (!isPrivate(server) || agentTarget != null || player.getServer() != server
                || server.isSingleplayerOwner(player.getGameProfile())) {
            throw new IllegalStateException("无法启动机器人录制");
        }
        String name = player.getGameProfile().getName();
        JsonObject result = AGENT_RECORDER.start(server, directory, RecordLevel.FULL, "agent", name::equals);
        if (result.get("started").getAsBoolean()) agentTarget = new AgentTarget(server, player.getUUID());
        return result;
    }

    public static JsonObject stopAgent(MinecraftServer server) {
        if (agentTarget == null || agentTarget.server() != server) return new JsonObject();
        agentTarget = null;
        return AGENT_RECORDER.stop();
    }

    private static MineAstrRecorder recorderFor(ServerPlayer player) {
        if (accepts(player)) return RECORDER;
        if (agentTarget != null && agentTarget.server() == player.getServer()
                && agentTarget.player().equals(player.getUUID()) && isPrivate(player.getServer())) {
            return AGENT_RECORDER;
        }
        return null;
    }

    public static boolean isPrivate(MinecraftServer server) {
        return server != null && !server.isDedicatedServer() && !server.isPublished();
    }

    public static JsonObject start(MinecraftServer server, Path directory) {
        if (!isPrivate(server) || recordingServer != null) return null;
        JsonObject result = RECORDER.start(server, directory, RecordLevel.FULL, "human", null);
        if (result.get("started").getAsBoolean()) recordingServer = server;
        return result;
    }

    public static JsonObject stop(MinecraftServer server) {
        if (server == null || recordingServer != server) return null;
        recordingServer = null;
        return RECORDER.stop();
    }

    public static boolean active(MinecraftServer server) {
        return server != null && recordingServer == server && isPrivate(server);
    }

    public static void input(MinecraftServer server, RecordType type, JsonObject payload) {
        if (active(server)) RECORDER.recordInput(type, payload, "human", server.getTickCount());
    }

    private static boolean accepts(ServerPlayer player) {
        MinecraftServer server = player.getServer();
        return active(server) && server.isSingleplayerOwner(player.getGameProfile());
    }

    @SubscribeEvent
    public void onTick(ServerTickEvent.Post event) {
        MinecraftServer server = event.getServer();
        if (recordingServer == server) {
            if (!isPrivate(server)) stop(server);
            else RECORDER.tickServer(server);
        }
        if (agentTarget != null && agentTarget.server() == server) {
            if (!isPrivate(server)) stopAgent(server);
            else AGENT_RECORDER.tickServer(server);
        }
    }

    @SubscribeEvent
    public void onStop(ServerStoppingEvent event) {
        stop(event.getServer());
        stopAgent(event.getServer());
    }

    @SubscribeEvent(priority = EventPriority.LOWEST)
    public void onBlockBreak(BlockEvent.BreakEvent event) {
        if (!event.isCanceled() && event.getPlayer() instanceof ServerPlayer player) {
            var recorder = recorderFor(player);
            if (recorder != null) recorder.recordBlockChange(player.serverLevel(), event.getPos(), event.getState(),
                    Blocks.AIR.defaultBlockState(), "block_break", player, RecordType.BLOCK_BREAK);
        }
    }

    @SubscribeEvent(priority = EventPriority.LOWEST)
    public void onBlockPlace(BlockEvent.EntityPlaceEvent event) {
        if (!event.isCanceled() && event.getEntity() instanceof ServerPlayer player) {
            var recorder = recorderFor(player);
            if (recorder != null) recorder.recordBlockChange(player.serverLevel(), event.getPos(), event.getBlockSnapshot().getState(),
                    event.getPlacedBlock(), "block_place", player, RecordType.BLOCK_PLACE);
        }
    }

    @SubscribeEvent
    public void onCraft(PlayerEvent.ItemCraftedEvent event) {
        if (event.getEntity() instanceof ServerPlayer player) {
            itemEvent(player, event.getCrafting(), RecordType.CRAFT);
        }
    }

    @SubscribeEvent
    public void onSmelt(PlayerEvent.ItemSmeltedEvent event) {
        if (event.getEntity() instanceof ServerPlayer player) {
            itemEvent(player, event.getSmelting(), RecordType.SMELT);
        }
    }

    public static boolean mark(ServerPlayer player, String label) {
        if (!accepts(player)) return false;
        JsonObject payload = playerContext(player);
        payload.addProperty("label", label);
        return RECORDER.emit(RecordType.RECORD_MARKER, payload);
    }

    private static void itemEvent(ServerPlayer player, ItemStack item, RecordType type) {
        var recorder = recorderFor(player);
        if (recorder != null) itemEvent(recorder, player, ServerCapture.itemId(item), item.getCount(), type);
    }

    /** Server-authority survival crafting bypasses the vanilla result slot event. */
    public static void agentCraft(ServerPlayer player, String item, int count) {
        if (recorderFor(player) == AGENT_RECORDER) itemEvent(AGENT_RECORDER, player, item, count, RecordType.CRAFT);
    }

    private static void itemEvent(MineAstrRecorder recorder, ServerPlayer player, String item, int count, RecordType type) {
        JsonObject payload = playerContext(player);
        payload.addProperty("source", recorder == AGENT_RECORDER ? "agent" : "human");
        payload.addProperty("item", item);
        payload.addProperty("count", count);
        recorder.emit(type, payload);
    }

    private static JsonObject playerContext(ServerPlayer player) {
        JsonObject payload = new JsonObject();
        payload.add("pos", ServerCapture.vec(player.getX(), player.getY(), player.getZ()));
        payload.addProperty("dimension", player.level().dimension().location().toString());
        return payload;
    }
}
