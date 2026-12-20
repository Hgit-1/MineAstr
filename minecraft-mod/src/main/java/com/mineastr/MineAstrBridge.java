package com.mineastr;

import com.google.gson.Gson;
import com.google.gson.GsonBuilder;
import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import com.google.gson.JsonElement;
import com.google.gson.JsonParser;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.WebSocket;
import java.time.Duration;
import java.util.ArrayList;
import java.util.Base64;
import java.util.List;
import java.util.Locale;
import java.util.UUID;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.CompletionStage;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ConcurrentMap;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.ScheduledFuture;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicLong;
import java.util.concurrent.atomic.AtomicReference;
import net.minecraft.advancements.AdvancementHolder;
import net.minecraft.advancements.DisplayInfo;
import net.minecraft.SharedConstants;
import net.minecraft.commands.CommandSource;
import net.minecraft.commands.CommandSourceStack;
import net.minecraft.core.BlockPos;
import net.minecraft.core.registries.Registries;
import net.minecraft.network.chat.Component;
import net.minecraft.nbt.CompoundTag;
import net.minecraft.resources.ResourceKey;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.server.MinecraftServer;
import net.minecraft.server.players.PlayerList;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.server.level.ServerPlayer;
import net.minecraft.world.level.GameRules;
import net.minecraft.world.level.Level;
import net.neoforged.neoforge.network.PacketDistributor;

public final class MineAstrBridge implements WebSocket.Listener {
    private static final Gson GSON = new Gson();
    private static final Gson AGENT_STATUS_GSON = new GsonBuilder().serializeNulls().create();
    private static final int PROTOCOL_VERSION = 1;
    private static final int MAX_INBOUND_WS_CHARS = 2 * 1024 * 1024;
    private static final int MAX_LOG_MESSAGE_CHARS = 200;
    private static final int MAX_BROADCAST_CONTENT_LENGTH = 2000;
    private static final int MAX_BROADCAST_SENDER_LENGTH = 64;
    private static final int SCREENSHOT_TIMEOUT_SECONDS = 30;
    private static final int SCREENSHOT_MAX_CHUNKS = 64;

    private final AtomicReference<WebSocket> webSocket = new AtomicReference<>();
    // Measure upgrade plus the actual application-level configuration reply.
    private record ConnectionSample(WebSocket socket, long startedNanos) {}
    private final AtomicReference<ConnectionSample> connectionSample = new AtomicReference<>();
    private final AtomicBoolean configuredOnce = new AtomicBoolean(false);
    private final AtomicBoolean connecting = new AtomicBoolean(false);
    private final AtomicLong connectionGeneration = new AtomicLong();
    private final HttpClient httpClient = HttpClient.newBuilder()
            .connectTimeout(Duration.ofSeconds(5))
            .build();
    private final StringBuilder inboundBuffer = new StringBuilder();
    private final ConcurrentMap<UUID, ClientCapability> clientCapabilities = new ConcurrentHashMap<>();
    private final ConcurrentMap<String, PendingScreenshot> pendingScreenshots = new ConcurrentHashMap<>();
    private final ConcurrentMap<UUID, String> pendingScreenshotByPlayer = new ConcurrentHashMap<>();
    private final ConcurrentMap<String, ScreenshotAssembly> screenshotAssemblies = new ConcurrentHashMap<>();
    private final java.util.Set<UUID> humanAgentPlayers = ConcurrentHashMap.newKeySet();
    private final MineAstrKnowledgeSnapshot knowledgeSnapshot = new MineAstrKnowledgeSnapshot();
    private final MineAstrAgentManager agentManager = new MineAstrAgentManager();
    private final MineAstrLocalAgentServer localAgent = new MineAstrLocalAgentServer();
    private final MineAstrSurvival survival = new MineAstrSurvival(agentManager, localAgent::active);
    MineAstrSurvival.CaptureBinding captureBinding() { return survival.captureBinding(); }
    {
        agentManager.setSurvivalCraft(survival::craft);
        agentManager.setSurvivalPlace(survival::placeStation);
        agentManager.setSurvivalStations(survival);
    }

    public void survivalPortal(ServerPlayer player, net.minecraft.server.level.ServerLevel source, BlockPos pos,
            net.minecraft.world.level.portal.DimensionTransition result, boolean end) {
        survival.portal(player, source, pos, result, end);
    }

    public void survivalCredits(ServerPlayer player, net.minecraft.server.level.ServerLevel level, BlockPos pos) {
        survival.credits(player, level, pos);
    }
    public void survivalDeath(ServerPlayer player) { survival.died(player); }
    public void survivalRespawn(ServerPlayer player, boolean conqueredEnd) { survival.respawn(player, conqueredEnd); }
    public void survivalDimension(ServerPlayer player, net.minecraft.resources.ResourceKey<net.minecraft.world.level.Level> from,
            net.minecraft.resources.ResourceKey<net.minecraft.world.level.Level> to) { survival.dimension(player, from, to); }
    public void survivalDragonLethal(net.minecraft.world.entity.boss.enderdragon.EnderDragon dragon, ServerPlayer attacker) {
        survival.dragonDamage(dragon, attacker);
    }
    public void survivalDragonKilled(net.minecraft.world.entity.boss.enderdragon.EnderDragon dragon) { survival.dragonKilled(dragon); }
    private final MineAstrRoadNetworkSnapshot roadNetworkSnapshot = new MineAstrRoadNetworkSnapshot();
    private final MineAstrWorldMind worldMind = new MineAstrWorldMind();
    // Batches block/entity state for the Agent's rich observation endpoint. The
    // stream is a no-op unless agentRichObservationEnabled is set.
    private final MineAstrObservationStream observationStream = new MineAstrObservationStream();

    private volatile MineAstrActivityData activityData;
    private volatile long nextActivitySampleMs;
    private volatile long nextEnvironmentSampleMs;
    private volatile int environmentPlayerCursor;

    private volatile MinecraftServer server;
    private volatile ScheduledExecutorService reconnectExecutor = createReconnectExecutor();
    private volatile ScheduledFuture<?> reconnectTask;
    private volatile boolean stopping;
    private volatile long startedAtMs;
    private int reconnectAttempts;

    public void start(MinecraftServer server) {
        this.server = server;
        this.stopping = false;
        this.startedAtMs = System.currentTimeMillis();
        configuredOnce.set(false);
        ensureReconnectExecutor();
        if (!MineAstrConfig.ENABLED.getAsBoolean()) {
            MineAstr.LOGGER.info("MineAstr 已被配置禁用。");
            return;
        }
        knowledgeSnapshot.refresh(server);
        MineAstrConfig.migrateDefaultPrivacyNotice();
        agentManager.updateBotDisplayName(MineAstrConfig.BOT_DISPLAY_NAME.get());
        humanAgentPlayers.clear();
        for (ServerPlayer player : server.getPlayerList().getPlayers()) {
            if (!isAgentPlayer(player)) humanAgentPlayers.add(player.getUUID());
        }
        syncAgentHumanPlayers();
        roadNetworkSnapshot.start(server);
        worldMind.start(server);
        observationStream.reset();
        MineAstrLocalAgentServer.Endpoint endpoint = null;
        if (MineAstrLocalAccess.enabled(server)) {
            try {
                endpoint = localAgent.start(server);
            } catch (java.io.IOException | RuntimeException error) {
                MineAstr.LOGGER.warn("MineAstr 单人生存入口未能启动：{}", safeErrorMessage(error));
            }
        }
        agentManager.start(server, endpoint);
        activityData = MineAstrActivityData.get(server);
        nextActivitySampleMs = 0;
        nextEnvironmentSampleMs = 0;
        if (!MineAstrConfig.ENABLE_PRIVACY_NOTICE.getAsBoolean()) {
            MineAstr.LOGGER.warn("MineAstr 内置玩家数据告知已关闭；服务器提供者仍需自行承担适用的隐私与合规责任。");
        }
        connectNow();
    }

    public void stop() {
        stopping = true;
        connectionGeneration.incrementAndGet();
        connectionSample.set(null);
        connecting.set(false);
        cancelReconnect();
        observationStream.stop();
        clearScreenshotState("Minecraft 服务器正在停止。");
        knowledgeSnapshot.close();
        roadNetworkSnapshot.close();
        worldMind.close();
        agentManager.close();
        localAgent.close();
        survival.clear();
        humanAgentPlayers.clear();
        activityData = null;
        WebSocket socket = webSocket.getAndSet(null);
        if (socket != null) {
            socket.sendClose(WebSocket.NORMAL_CLOSURE, "server stopping");
        }
        server = null;
        ScheduledExecutorService executor = reconnectExecutor;
        if (executor != null) {
            executor.shutdownNow();
        }
        reconnectExecutor = null;
    }

    public boolean isConnected() {
        WebSocket socket = webSocket.get();
        return socket != null && !socket.isInputClosed() && !socket.isOutputClosed();
    }

    public boolean isStarted() {
        return server != null && !stopping;
    }

    public void invalidateAgentNavigationStructure(String dimension, net.minecraft.core.BlockPos position) {
        agentManager.invalidateNavigationStructure(dimension, position);
    }

    public boolean isConnecting() {
        return connecting.get();
    }

    public boolean reconnect() {
        if (server == null || stopping || !MineAstrConfig.ENABLED.getAsBoolean()) {
            return false;
        }
        cancelReconnect();
        connectionGeneration.incrementAndGet();
        connecting.set(false);
        WebSocket socket = webSocket.getAndSet(null);
        if (socket != null) {
            socket.abort();
        }
        connectNow();
        return true;
    }

    public void forwardChat(ServerPlayer player, String rawText) {
        if (server == null || !MineAstrConfig.ENABLED.getAsBoolean()) {
            return;
        }
        if (agentManager.canUseAuthorityCommand(player)) return;
        agentManager.recordSocialEvent("player_chat", player.getGameProfile().getName());
        WebSocket socket = webSocket.get();
        if (socket == null || socket.isOutputClosed()) {
            MineAstr.LOGGER.debug("MineAstr 未连接，已丢弃本条 Minecraft 聊天。");
            return;
        }
        String content = trimContent(rawText, MineAstrConfig.MAX_MESSAGE_LENGTH.getAsInt());
        if (content.isEmpty()) {
            return;
        }

        JsonObject payload = new JsonObject();
        payload.addProperty("type", "chat");
        payload.addProperty("message_id", UUID.randomUUID().toString());
        payload.addProperty("time_ms", System.currentTimeMillis());
        payload.addProperty("server_id", MineAstrConfig.SERVER_ID.get());
        payload.addProperty("server_name", MineAstrConfig.SERVER_NAME.get());
        payload.addProperty("player_uuid", player.getUUID().toString());
        payload.addProperty("player_name", player.getGameProfile().getName());
        payload.addProperty("content", content);
        sendJson(socket, payload);
    }

    public void forwardPlayerPresence(ServerPlayer player, boolean joined) {
        if (isAgentPlayer(player)) return;
        agentManager.recordSocialEvent(joined ? "player_join" : "player_leave", player.getGameProfile().getName());
        if (!MineAstrConfig.ENABLE_PLAYER_PRESENCE_PUSH.getAsBoolean()) {
            return;
        }
        String playerName = player.getGameProfile().getName();
        JsonObject details = new JsonObject();
        details.addProperty("online", joined);
        forwardServerEvent(
                player,
                joined ? "player_join" : "player_leave",
                playerName + (joined ? " 加入了服务器。" : " 离开了服务器。"),
                details);
    }

    public void updateAgentPlayerPresence(ServerPlayer player, boolean joined) {
        if (isAgentPlayer(player)) return;
        if (joined) humanAgentPlayers.add(player.getUUID());
        else humanAgentPlayers.remove(player.getUUID());
        syncAgentHumanPlayers();
    }

    private void syncAgentHumanPlayers() {
        MinecraftServer currentServer = server;
        if (currentServer == null) {
            agentManager.updateHumanPlayers(List.of());
            return;
        }
        agentManager.updateHumanPlayers(currentServer.getPlayerList().getPlayers().stream()
                .filter(player -> humanAgentPlayers.contains(player.getUUID()))
                .map(player -> player.getGameProfile().getName())
                .toList());
    }

    public boolean isAgentPlayer(ServerPlayer player) {
        return agentManager.isAgentUsername(player.getGameProfile().getName());
    }

    public int executeAgentAuthorityCommand(ServerPlayer player, String payload, String proof) {
        return agentManager.executeAuthorityCommand(player, payload, proof);
    }

    public void forwardPlayerDeath(ServerPlayer player, Component deathMessage) {
        if (!isAgentPlayer(player)) agentManager.recordSocialEvent("player_death", player.getGameProfile().getName());
        if (!MineAstrConfig.ENABLE_PLAYER_DEATH_PUSH.getAsBoolean()
                || !player.level().getGameRules().getBoolean(GameRules.RULE_SHOWDEATHMESSAGES)) {
            return;
        }
        JsonObject details = new JsonObject();
        details.addProperty("death_message", trimFlatContent(deathMessage.getString(), MineAstrConfig.MAX_MESSAGE_LENGTH.getAsInt()));
        forwardServerEvent(player, "player_death", deathMessage.getString(), details);
    }

    public void forwardPlayerAdvancement(ServerPlayer player, AdvancementHolder advancement) {
        if (!isAgentPlayer(player)) agentManager.recordSocialEvent("player_advancement", player.getGameProfile().getName());
        if (!MineAstrConfig.ENABLE_ADVANCEMENT_PUSH.getAsBoolean()) {
            return;
        }
        DisplayInfo display = advancement.value().display().orElse(null);
        if (display == null
                || !display.shouldAnnounceChat()
                || !player.level().getGameRules().getBoolean(GameRules.RULE_ANNOUNCE_ADVANCEMENTS)) {
            return;
        }
        String playerName = player.getGameProfile().getName();
        String title = display.getTitle().getString();
        String advancementType = display.getType().getSerializedName();
        String typeName = switch (advancementType) {
            case "challenge" -> "挑战";
            case "goal" -> "目标";
            default -> "进度";
        };
        JsonObject details = new JsonObject();
        details.addProperty("advancement_id", advancement.id().toString());
        details.addProperty("advancement_title", trimFlatContent(title, 256));
        details.addProperty("advancement_description", trimFlatContent(display.getDescription().getString(), 1000));
        details.addProperty("advancement_type", advancementType);
        forwardServerEvent(player, "player_advancement", playerName + " 达成了" + typeName + "：[" + title + "]", details);
    }

    private void forwardServerEvent(
            ServerPlayer player, String eventType, String rawContent, JsonObject details) {
        if (server == null || !MineAstrConfig.ENABLED.getAsBoolean()) {
            return;
        }
        WebSocket socket = webSocket.get();
        if (socket == null || socket.isOutputClosed()) {
            MineAstr.LOGGER.debug("MineAstr 未连接，已丢弃服务器事件 {}。", eventType);
            return;
        }
        String content = trimFlatContent(rawContent, MineAstrConfig.MAX_MESSAGE_LENGTH.getAsInt());
        if (content.isEmpty()) {
            return;
        }
        JsonObject payload = new JsonObject();
        payload.addProperty("type", "chat");
        payload.addProperty("message_kind", "server_event");
        payload.addProperty("event_type", eventType);
        payload.addProperty("message_id", UUID.randomUUID().toString());
        payload.addProperty("time_ms", System.currentTimeMillis());
        payload.addProperty("server_id", MineAstrConfig.SERVER_ID.get());
        payload.addProperty("server_name", MineAstrConfig.SERVER_NAME.get());
        payload.addProperty("player_uuid", player.getUUID().toString());
        payload.addProperty("player_name", player.getGameProfile().getName());
        payload.addProperty("content", content);
        for (var entry : details.entrySet()) {
            payload.add(entry.getKey(), entry.getValue());
        }
        sendJson(socket, payload);
    }

    boolean permitBaritoneBreak(ServerPlayer player, BlockPos pos, net.minecraft.world.level.block.state.BlockState state) {
        return agentManager.permitBaritoneBreak(player, pos, state);
    }

    boolean permitBaritonePickup(ServerPlayer player, net.minecraft.world.entity.item.ItemEntity entity) {
        return agentManager.permitBaritonePickup(player, entity);
    }

    void recordBaritonePickup(ServerPlayer player, net.minecraft.world.entity.item.ItemEntity entity,
            net.minecraft.world.item.ItemStack original, net.minecraft.world.item.ItemStack remaining) {
        agentManager.recordBaritonePickup(player, entity, original, remaining);
    }

    void baritoneReport(ServerPlayer player, MineAstrPayloads.BaritoneReport report) {
        agentManager.baritoneReport(player, report);
    }

    public void registerClientCapability(ServerPlayer player, boolean screenshotSupported, String clientModVersion) {
        if (!screenshotSupported) {
            clientCapabilities.remove(player.getUUID());
            return;
        }
        clientCapabilities.put(player.getUUID(), new ClientCapability(clientModVersion, System.currentTimeMillis()));
        MineAstr.LOGGER.debug("MineAstr 已记录客户端能力：{} {}", player.getGameProfile().getName(), clientModVersion);
    }

    public void unregisterClientCapability(ServerPlayer player) {
        clientCapabilities.remove(player.getUUID());
        pendingScreenshots.values().removeIf(pending -> {
            if (!pending.playerUuid.equals(player.getUUID())) {
                return false;
            }
            pending.cancelTimeout();
            pendingScreenshotByPlayer.remove(pending.playerUuid, pending.messageId);
            sendQueryError(pending.socket, pending.messageId, "screenshot", "目标玩家已离开服务器。");
            screenshotAssemblies.remove(pending.messageId);
            return true;
        });
    }

    public void onPlayerLogin(ServerPlayer player) {
        if (!MineAstrConfig.ENABLE_PRIVACY_NOTICE.getAsBoolean()) return;
        String version = MineAstrConfig.PRIVACY_NOTICE_VERSION.get().strip();
        String key = "mineastr_privacy_notice_version";
        CompoundTag persistent = player.getPersistentData();
        if (version.equals(persistent.getString(key))) return;
        String notice = MineAstrConfig.renderPrivacyNotice();
        if (!notice.isEmpty()) {
            for (String line : notice.split("\\n")) player.sendSystemMessage(Component.literal("[MineAstr] " + line));
        }
        persistent.putString(key, version);
    }

    synchronized void startPrivateAgent(MinecraftServer current) {
        if (current != server || stopping || localAgent.active() || !MineAstrLocalAccess.enabled(current)) return;
        try {
            agentManager.start(current, localAgent.start(current));
            syncAgentHumanPlayers();
        } catch (java.io.IOException | RuntimeException error) {
            localAgent.close();
            throw new IllegalStateException("无法建立单人 Agent 入口", error);
        }
    }

    public synchronized void closePrivateAgent() {
        if (!localAgent.active()) return;
        localAgent.close();
        agentManager.close();
        var current = server;
        if (current != null) current.execute(survival::clear);
    }

    public void tickActivity(MinecraftServer currentServer) {
        survival.tick(currentServer, isConnected());
        agentManager.tickServerAwareness(currentServer);
        observationStream.tick(currentServer, playerName -> agentManager.isAgentUsername(playerName));
        roadNetworkSnapshot.tick(currentServer);
        worldMind.tick(currentServer);
        MineAstrActivityData data = activityData;
        if (data == null || !MineAstrConfig.ENABLE_ACTIVITY_TRACKING.getAsBoolean()) return;
        long now = System.currentTimeMillis();
        if (now >= nextActivitySampleMs) {
            for (ServerPlayer player : currentServer.getPlayerList().getPlayers()) data.sample(player, now);
            data.prune(now, MineAstrConfig.ACTIVITY_RETENTION_DAYS.getAsInt());
            nextActivitySampleMs = now + MineAstrConfig.ACTIVITY_SAMPLE_SECONDS.getAsInt() * 1000L;
        }
        List<ServerPlayer> players = currentServer.getPlayerList().getPlayers();
        if (MineAstrConfig.ENABLE_AUTOMATIC_REGION_FEATURE_SCAN.getAsBoolean()
                && now >= nextEnvironmentSampleMs && !players.isEmpty()) {
            data.sampleEnvironment(
                    players.get(Math.floorMod(environmentPlayerCursor++, players.size())), now,
                    MineAstrConfig.AUTOMATIC_REGION_SCAN_HORIZONTAL_RADIUS.getAsInt(),
                    MineAstrConfig.AUTOMATIC_REGION_SCAN_VERTICAL_RADIUS.getAsInt());
            nextEnvironmentSampleMs = now + MineAstrConfig.ENVIRONMENT_SAMPLE_MINUTES.getAsInt() * 60_000L;
        }
        if (data.analysisDue(now, MineAstrConfig.ACTIVITY_ANALYSIS_DAYS.getAsInt())) analyzeActivityNow();
    }

    public void analyzeActivityNow() {
        MineAstrActivityData data = activityData;
        if (data == null) return;
        data.analyze(System.currentTimeMillis(), MineAstrConfig.ACTIVITY_ANALYSIS_DAYS.getAsInt(),
                MineAstrConfig.ACTIVITY_SAMPLE_SECONDS.getAsInt(),
                MineAstrConfig.MINIMUM_REGION_CHUNK_MINUTES.getAsInt(),
                MineAstrConfig.MINIMUM_REGION_MINUTES.getAsInt());
    }

    public boolean isActivityOptedOut(UUID playerUuid) {
        MineAstrActivityData data = activityData;
        return data != null && data.isOptedOut(playerUuid);
    }

    public void setActivityOptedOut(UUID playerUuid, boolean optedOut) {
        MineAstrActivityData data = activityData;
        if (data != null) data.setOptedOut(playerUuid, optedOut);
    }

    public boolean isLearningOptedOut(UUID playerUuid) {
        MineAstrActivityData data = activityData;
        return data != null && data.isLearningOptedOut(playerUuid);
    }

    public void setLearningOptedOut(UUID playerUuid, boolean optedOut) {
        MineAstrActivityData data = activityData;
        if (data != null) data.setLearningOptedOut(playerUuid, optedOut);
        if (optedOut && server != null) {
            ServerPlayer player = server.getPlayerList().getPlayer(playerUuid);
            if (player != null) worldMind.removeContributor(player);
        }
    }

    public JsonObject startSkillRecording(ServerPlayer player, String name) {
        return worldMind.startRecording(player, name);
    }

    public JsonObject stopSkillRecording(ServerPlayer player) {
        return worldMind.stopRecording(player);
    }

    public JsonObject worldMindStatus() {
        return worldMind.status();
    }

    public boolean isSkillRecording(UUID playerUuid) {
        return worldMind.isRecording(playerUuid);
    }

    public void recordLearningInteraction(ServerPlayer player, BlockPos position,
                                          net.minecraft.world.level.block.state.BlockState state,
                                          net.minecraft.world.item.ItemStack heldItem) {
        if (!isAgentPlayer(player)) worldMind.recordInteraction(player, position, state, heldItem);
    }

    public void recordLearningBlockChange(ServerPlayer player, String eventType, ServerLevel level,
                                          BlockPos position,
                                          net.minecraft.world.level.block.state.BlockState state) {
        if (!isAgentPlayer(player)) worldMind.recordBlockChange(player, eventType, level, position, state);
    }

    /**
     * Records a block transition for the Agent's rich observation stream. This
     * runs for every player's edits, not just the Agent's, because the Agent has
     * to see a drop appear or a wall vanish regardless of who caused it.
     */
    public void recordObservationBlockChange(ServerLevel level, BlockPos position,
                                             net.minecraft.world.level.block.state.BlockState previous,
                                             net.minecraft.world.level.block.state.BlockState current,
                                             String change) {
        observationStream.recordBlockChange(level, position, previous, current, change);
    }

    public JsonObject observationStreamStatus() {
        return observationStream.status();
    }

    /** Flushes the batched observation stream to the Agent control plane. */
    void pushObservation(JsonObject payload) {
        agentManager.pushObservation(payload);
    }

    private void connectNow() {
        if (server == null || stopping || !MineAstrConfig.ENABLED.getAsBoolean() || isConnected() || !connecting.compareAndSet(false, true)) {
            return;
        }

        URI uri;
        try {
            uri = URI.create(MineAstrConfig.WEBSOCKET_URL.get());
        } catch (IllegalArgumentException exc) {
            connecting.set(false);
            MineAstr.LOGGER.error("MineAstr websocketUrl 无效：{}", MineAstrConfig.WEBSOCKET_URL.get(), exc);
            scheduleReconnect();
            return;
        }

        long generation = connectionGeneration.get();
        long started = System.nanoTime();
        httpClient
                .newWebSocketBuilder()
                .header("Authorization", "Bearer " + MineAstrConfig.TOKEN.get())
                .buildAsync(uri, this)
                .whenComplete((socket, throwable) -> {
                    if (stopping || generation != connectionGeneration.get()) {
                        if (socket != null) {
                            socket.abort();
                        }
                        return;
                    }
                    connecting.set(false);
                    if (throwable != null) {
                        MineAstr.LOGGER.warn("MineAstr 连接 AstrBot 失败：{}", throwable.getMessage());
                        scheduleReconnect();
                    } else if (socket.isInputClosed() || socket.isOutputClosed()) {
                        socket.abort();
                        MineAstr.LOGGER.warn("MineAstr 与 AstrBot 的 WebSocket 在连接完成前已关闭。");
                        scheduleReconnect();
                    } else {
                        WebSocket previous = webSocket.getAndSet(socket);
                        if (previous != null && previous != socket) {
                            previous.abort();
                        }
                        MineAstr.LOGGER.debug("MineAstr connect_ms={} retries={}", (System.nanoTime() - started) / 1_000_000, reconnectAttempts);
                        reconnectAttempts = 0;
                        connectionSample.set(new ConnectionSample(socket, started));
                        sendHello(socket);
                        MineAstr.LOGGER.info("MineAstr 已连接到 AstrBot：{}", uri);
                    }
                });
    }

    private void sendHello(WebSocket socket) {
        JsonObject payload = new JsonObject();
        payload.addProperty("type", "hello");
        payload.addProperty("protocol", PROTOCOL_VERSION);
        payload.addProperty("protocol_min", 1);
        payload.addProperty("protocol_max", 2);
        payload.addProperty("server_id", MineAstrConfig.SERVER_ID.get());
        payload.addProperty("server_name", MineAstrConfig.SERVER_NAME.get());
        payload.addProperty("mod_version", MineAstr.MOD_VERSION);
        payload.addProperty("minecraft_version", SharedConstants.getCurrentVersion().getName());
        String introductionUrl = server != null && server.isDedicatedServer()
                ? trimFlatContent(MineAstrConfig.SERVER_INTRODUCTION_URL.get(), 2048) : "";
        payload.addProperty("server_introduction_url", introductionUrl);
        JsonArray capabilities = new JsonArray();
        capabilities.add("status");
        capabilities.add("players");
        capabilities.add("player_state");
        capabilities.add("inventory");
        capabilities.add("nearby_entities");
        capabilities.add("region_features");
        capabilities.add("command");
        capabilities.add("screenshot");
        capabilities.add("server_events");
        capabilities.add("agent_status");
        if (!server.isDedicatedServer()) capabilities.add("survival_session");
        if (agentManager.enabled()) {
            capabilities.add("agent_task");
            capabilities.add("agent_cancel");
            capabilities.add("agent_observe");
            capabilities.add("agent_events");
            if (MineAstrConfig.AGENT_COMPANION_ENABLED.getAsBoolean()) {
                capabilities.add("agent_companion");
            }
            capabilities.add("agent_waypoints");
            capabilities.add("transport_graph");
        }
        if (MineAstrConfig.ENABLE_KNOWLEDGE_SCAN.getAsBoolean()) {
            capabilities.add("knowledge_manifest");
            capabilities.add("knowledge_page");
            capabilities.add("knowledge_status");
            capabilities.add("knowledge_rescan");
        }
        if (MineAstrConfig.ENABLE_ACTIVITY_TRACKING.getAsBoolean()) {
            capabilities.add("activity_regions_manifest");
            capabilities.add("activity_regions_page");
        }
        capabilities.add("worldmind_status");
        capabilities.add("worldmind_manifest");
        capabilities.add("worldmind_page");
        capabilities.add("skill_trace_start");
        capabilities.add("skill_trace_stop");
        payload.add("query_capabilities", capabilities);
        sendJson(socket, payload);
    }

    private void scheduleReconnect() {
        if (stopping || !MineAstrConfig.ENABLED.getAsBoolean()) {
            return;
        }
        cancelReconnect();
        ScheduledExecutorService executor = reconnectExecutor;
        if (executor == null || executor.isShutdown()) {
            return;
        }
        int seconds = Math.min(MineAstrConfig.RECONNECT_SECONDS.getAsInt(), 1 << Math.min(10, reconnectAttempts++));
        reconnectTask = executor.schedule(this::connectNow, seconds, TimeUnit.SECONDS);
    }

    private void cancelReconnect() {
        ScheduledFuture<?> task = reconnectTask;
        if (task != null) {
            task.cancel(false);
            reconnectTask = null;
        }
    }

    @Override
    public void onOpen(WebSocket webSocket) {
        WebSocket.Listener.super.onOpen(webSocket);
        webSocket.request(1);
    }

    @Override
    public CompletionStage<?> onText(WebSocket socket, CharSequence data, boolean last) {
        if (inboundBuffer.length() + data.length() > MAX_INBOUND_WS_CHARS) {
            inboundBuffer.setLength(0);
            MineAstr.LOGGER.warn("MineAstr 已关闭过大的 AstrBot WebSocket 消息：{} chars", data.length());
            abortActiveSocket(socket, "AstrBot WebSocket 消息超过大小上限。", true);
            return CompletableFuture.completedFuture(null);
        }
        inboundBuffer.append(data);
        if (last) {
            String message = inboundBuffer.toString();
            inboundBuffer.setLength(0);
            handleIncoming(socket, message);
        }
        socket.request(1);
        return CompletableFuture.completedFuture(null);
    }

    @Override
    public CompletionStage<?> onClose(WebSocket socket, int statusCode, String reason) {
        boolean activeSocketClosed = webSocket.compareAndSet(socket, null);
        MineAstr.LOGGER.info("MineAstr WebSocket 已关闭：{} {}", statusCode, reason);
        if (activeSocketClosed) {
            inboundBuffer.setLength(0);
            clearPendingScreenshots("AstrBot WebSocket 已断开。");
            scheduleReconnect();
        }
        return CompletableFuture.completedFuture(null);
    }

    @Override
    public void onError(WebSocket socket, Throwable error) {
        boolean activeSocketFailed = webSocket.compareAndSet(socket, null);
        MineAstr.LOGGER.warn("MineAstr WebSocket 出错：{}", error.getMessage());
        if (activeSocketFailed) {
            inboundBuffer.setLength(0);
            clearPendingScreenshots("AstrBot WebSocket 出错。");
            scheduleReconnect();
        }
    }

    private void handleIncoming(WebSocket socket, String message) {
        JsonObject payload;
        try {
            JsonElement element = JsonParser.parseString(message);
            if (!element.isJsonObject()) {
                MineAstr.LOGGER.warn("MineAstr 已忽略来自 AstrBot 的非对象 JSON：{}", shortenForLog(message));
                return;
            }
            payload = element.getAsJsonObject();
        } catch (RuntimeException exc) {
            MineAstr.LOGGER.warn("MineAstr 已忽略来自 AstrBot 的无效 JSON：{}", shortenForLog(message));
            return;
        }

        String type = getString(payload, "type", "");
        if ("chat".equals(type)) {
            handleChat(payload);
        } else if ("configuration".equals(type)) {
            if (webSocket.get() != socket) return;
            ConnectionSample sample = connectionSample.get();
            if (sample != null && sample.socket() == socket && connectionSample.compareAndSet(sample, null)) {
                String kind = configuredOnce.getAndSet(true) ? "reconnect" : "initial";
                MineAstr.LOGGER.debug("MineAstr timing stage=client_configured kind={} elapsed_ms={}",
                        kind, (System.nanoTime() - sample.startedNanos()) / 1_000_000.0);
            }
            String displayName = trimFlatContent(
                    getString(payload, "bot_display_name", MineAstrConfig.BOT_DISPLAY_NAME.get()), 64);
            if (!displayName.isBlank()) agentManager.updateBotDisplayName(displayName);
        } else if ("query".equals(type)) {
            handleQuery(socket, payload);
        } else if ("pong".equals(type)) {
            MineAstr.LOGGER.debug("MineAstr 已收到 AstrBot 的 pong。");
        } else if ("error".equals(type)) {
            String error = getString(payload, "message", "unknown");
            MineAstr.LOGGER.warn("MineAstr 收到 AstrBot 错误：{}", error);
        } else {
            MineAstr.LOGGER.debug("MineAstr 已忽略不支持的 AstrBot 消息类型：{}", type);
        }
    }

    private static ScheduledExecutorService createReconnectExecutor() {
        return Executors.newSingleThreadScheduledExecutor(r -> {
            Thread thread = new Thread(r, "MineAstr-Reconnect");
            thread.setDaemon(true);
            return thread;
        });
    }

    private void ensureReconnectExecutor() {
        ScheduledExecutorService executor = reconnectExecutor;
        if (executor == null || executor.isShutdown() || executor.isTerminated()) {
            reconnectExecutor = createReconnectExecutor();
        }
    }

    private void handleChat(JsonObject payload) {
        String senderName = trimFlatContent(getString(payload, "sender_name", MineAstrConfig.BOT_DISPLAY_NAME.get()), MAX_BROADCAST_SENDER_LENGTH);
        String content = trimFlatContent(getString(payload, "content", ""), MAX_BROADCAST_CONTENT_LENGTH);
        if (senderName.isEmpty()) {
            senderName = trimFlatContent(MineAstrConfig.BOT_DISPLAY_NAME.get(), MAX_BROADCAST_SENDER_LENGTH);
        }
        if (content.isBlank()) {
            return;
        }
        MinecraftServer currentServer = server;
        if (currentServer == null) {
            return;
        }
        String rendered = "[" + senderName + "] " + content;
        currentServer.execute(() -> currentServer.getPlayerList().broadcastSystemMessage(Component.literal(rendered), false));
    }

    private void handleQuery(WebSocket socket, JsonObject payload) {
        String query = trimFlatContent(getString(payload, "query", ""), 64).toLowerCase(Locale.ROOT);
        String messageId = trimFlatContent(getString(payload, "message_id", UUID.randomUUID().toString()), 64);
        MinecraftServer currentServer = server;
        if (currentServer == null) {
            sendQueryError(socket, messageId, query, "Minecraft 服务器尚未启动。");
            return;
        }
        currentServer.execute(() -> {
            try {
                switch (query) {
                    case "survival_session", "survival_start", "survival_stop", "survival_evidence", "survival_validate",
                            "survival_record_start", "survival_record_stop" -> handleSurvivalQuery(socket, messageId, query, payload, currentServer);
                    case "status" -> sendQueryResult(socket, messageId, query, buildStatusData(currentServer));
                    case "players" -> sendQueryResult(socket, messageId, query, buildPlayersData(currentServer));
                    case "player_state" -> handlePlayerStateQuery(socket, messageId, payload, currentServer);
                    case "inventory" -> handleInventoryQuery(socket, messageId, payload, currentServer);
                    case "nearby_entities" -> handleNearbyEntitiesQuery(socket, messageId, payload, currentServer);
                    case "region_features" -> handleRegionQuery(socket, messageId, payload, currentServer);
                    case "command" -> handleCommandQuery(socket, messageId, payload, currentServer);
                    case "screenshot" -> handleScreenshotQuery(socket, messageId, payload, currentServer);
                    case "knowledge_manifest" -> handleKnowledgeManifestQuery(socket, messageId);
                    case "knowledge_page" -> handleKnowledgePageQuery(socket, messageId, payload);
                    case "knowledge_status" -> sendQueryResult(socket, messageId, query, knowledgeSnapshot.status());
                    case "knowledge_rescan" -> handleKnowledgeRescanQuery(socket, messageId, payload, currentServer);
                    case "activity_regions_manifest" -> handleActivityRegionsManifest(socket, messageId);
                    case "activity_regions_page" -> handleActivityRegionsPage(socket, messageId, payload);
                    case "worldmind_status" -> sendQueryResult(socket, messageId, query, worldMind.status());
                    case "worldmind_manifest" -> sendQueryResult(socket, messageId, query, worldMind.manifest());
                    case "worldmind_page" -> handleWorldMindPage(socket, messageId, payload);
                    case "skill_trace_start" -> handleSkillTrace(socket, messageId, payload, currentServer, true);
                    case "skill_trace_stop" -> handleSkillTrace(socket, messageId, payload, currentServer, false);
                    case "agent_status" -> handleAgentQuery(socket, messageId, query, "/status", payload, Duration.ofSeconds(5));
                    case "agent_task" -> handleAgentQuery(socket, messageId, query, "/task", payload, Duration.ofSeconds(10));
                    case "agent_cancel" -> handleAgentQuery(socket, messageId, query, "/cancel", payload, Duration.ofSeconds(5));
                    case "agent_observe" -> handleAgentQuery(socket, messageId, query, "/observe", payload, Duration.ofSeconds(10));
                    case "agent_companion" -> handleAgentQuery(socket, messageId, query, "/companion", payload, Duration.ofSeconds(10));
                    case "agent_events" -> handleAgentQuery(socket, messageId, query, "/events", payload, Duration.ofSeconds(10));
                    case "agent_waypoints", "transport_graph" -> handleAgentQuery(socket, messageId, query, "/waypoints", payload, Duration.ofSeconds(10));
                    default -> sendQueryError(socket, messageId, query, "不支持的查询类型：" + query);
                }
            } catch (RuntimeException exc) {
                MineAstr.LOGGER.warn("MineAstr 查询 {} 处理失败：{}", query, exc.getMessage());
                sendQueryError(socket, messageId, query, "查询处理失败：" + safeErrorMessage(exc));
            }
        });
    }

    public void refreshKnowledgeSnapshot(MinecraftServer currentServer) {
        knowledgeSnapshot.refresh(currentServer);
    }

    public JsonObject knowledgeStatus() {
        return knowledgeSnapshot.status();
    }

    public String rescanKnowledge(MinecraftServer currentServer) {
        return knowledgeSnapshot.refresh(currentServer);
    }

    public JsonObject agentStatus() {
        return agentManager.status();
    }

    private void handleSurvivalQuery(WebSocket socket, String messageId, String query, JsonObject body, MinecraftServer current) {
        if (socket != webSocket.get() || current != server || stopping) {
            throw new IllegalStateException("生存任务连接已更换");
        }
        JsonObject result = switch (query) {
            case "survival_session" -> survival.session(current);
            case "survival_start" -> survival.start(current, body);
            case "survival_stop" -> survival.stop(current, body);
            case "survival_evidence" -> survival.evidence(current, body);
            case "survival_record_start" -> survival.startRecording(current, body);
            case "survival_record_stop" -> survival.stopRecording(current, body);
            case "survival_validate" -> survival.validatePlan(current, body);
            default -> throw new IllegalArgumentException("未知生存任务请求");
        };
        sendQueryResult(socket, messageId, query, result);
    }

    private void handleAgentQuery(
            WebSocket socket,
            String messageId,
            String query,
            String endpoint,
            JsonObject payload,
            Duration timeout) {
        if ("agent_status".equals(query)) {
            JsonObject local = agentManager.status();
            if (!local.has("control_ready") || !local.get("control_ready").getAsBoolean()) {
                sendQueryResult(socket, messageId, query, local);
                return;
            }
            agentManager.request("/status", new JsonObject(), timeout).whenComplete((runtime, throwable) -> {
                if (throwable != null) {
                    Throwable cause = throwable.getCause() == null ? throwable : throwable.getCause();
                    local.addProperty("runtime_error", safeErrorMessage(cause));
                } else {
                    local.add("agent", runtime);
                }
                sendQueryResult(socket, messageId, query, local);
            });
            return;
        } else if (!agentManager.enabled()) {
            sendQueryError(socket, messageId, query, "服务端 Agent 已禁用。");
            return;
        }
        JsonObject body = payload.deepCopy();
        body.remove("survival_task");
        if ("/task".equals(endpoint) && body.has("survival_run_id")) {
            var current = server;
            if (current == null || socket != webSocket.get()) throw new IllegalStateException("运行连接不可用");
            survival.authorize(current, body);
        } else if (survival.owns() && ("/task".equals(endpoint) || "/cancel".equals(endpoint))) {
            throw new IllegalStateException("生存运行正在独占 Agent，请在运行面板控制");
        }
        body.remove("type");
        body.remove("query");
        body.remove("message_id");
        body.remove("time_ms");
        agentManager.request(endpoint, body, timeout).whenComplete((result, throwable) -> {
            if (throwable != null) {
                Throwable cause = throwable.getCause() == null ? throwable : throwable.getCause();
                if ("/task".equals(endpoint) && body.has("survival_task")) {
                    // The runtime request can time out after accepting an action. The
                    // scheduler must reconcile this ID before issuing another action.
                    var unknown = new JsonObject();
                    unknown.addProperty("outcome", "unknown");
                    sendQueryResult(socket, messageId, query, unknown);
                } else {
                    sendQueryError(socket, messageId, query, safeErrorMessage(cause));
                }
            } else {
                sendQueryResult(socket, messageId, query, result);
            }
        });
    }

    private void handleKnowledgeRescanQuery(
            WebSocket socket, String messageId, JsonObject payload, MinecraftServer currentServer) {
        if (!MineAstrConfig.ENABLE_KNOWLEDGE_SCAN.getAsBoolean()) {
            sendQueryError(socket, messageId, "knowledge_rescan", "服务端已禁用 Mod 知识扫描。");
            return;
        }
        String scope = trimFlatContent(getString(payload, "scope", "local"), 16).toLowerCase(Locale.ROOT);
        if (!scope.equals("local") && !scope.equals("all")) {
            sendQueryError(socket, messageId, "knowledge_rescan", "Minecraft 端仅支持 local 扫描。");
            return;
        }
        boolean alreadyRunning = knowledgeSnapshot.isScanning();
        String taskId = knowledgeSnapshot.refresh(currentServer);
        JsonObject result = knowledgeSnapshot.status();
        result.addProperty("task_id", taskId);
        result.addProperty("accepted", !alreadyRunning && !"disabled".equals(taskId));
        if (alreadyRunning) result.addProperty("reason", "already_running");
        sendQueryResult(socket, messageId, "knowledge_rescan", result);
    }

    private void handleKnowledgeManifestQuery(WebSocket socket, String messageId) {
        if (!MineAstrConfig.ENABLE_KNOWLEDGE_SCAN.getAsBoolean()) {
            sendQueryError(socket, messageId, "knowledge_manifest", "服务端已禁用 Mod 知识扫描。");
            return;
        }
        sendQueryResult(socket, messageId, "knowledge_manifest", knowledgeSnapshot.manifest());
    }

    private void handleKnowledgePageQuery(WebSocket socket, String messageId, JsonObject payload) {
        if (!MineAstrConfig.ENABLE_KNOWLEDGE_SCAN.getAsBoolean()) {
            sendQueryError(socket, messageId, "knowledge_page", "服务端已禁用 Mod 知识扫描。");
            return;
        }
        String snapshotId = trimFlatContent(getString(payload, "snapshot_id", ""), 128);
        String category = trimFlatContent(getString(payload, "category", ""), 32).toLowerCase(Locale.ROOT);
        int cursor = getInt(payload, "cursor", 0, 0, Integer.MAX_VALUE);
        int pageSize = getInt(
                payload,
                "page_size",
                MineAstrKnowledgeSnapshot.DEFAULT_PAGE_SIZE,
                1,
                MineAstrKnowledgeSnapshot.MAX_PAGE_SIZE);
        try {
            sendQueryResult(
                    socket,
                    messageId,
                    "knowledge_page",
                    knowledgeSnapshot.page(snapshotId, category, cursor, pageSize));
        } catch (IllegalArgumentException | IllegalStateException exc) {
            sendQueryError(socket, messageId, "knowledge_page", exc.getMessage());
        }
    }

    private void handleActivityRegionsManifest(WebSocket socket, String messageId) {
        MineAstrActivityData data = activityData;
        if (!MineAstrConfig.ENABLE_ACTIVITY_TRACKING.getAsBoolean() || data == null) {
            sendQueryError(socket, messageId, "activity_regions_manifest", "服务端已禁用玩家活动地区分析。");
            return;
        }
        sendQueryResult(socket, messageId, "activity_regions_manifest", data.manifest());
    }

    private void handleActivityRegionsPage(WebSocket socket, String messageId, JsonObject payload) {
        MineAstrActivityData data = activityData;
        if (!MineAstrConfig.ENABLE_ACTIVITY_TRACKING.getAsBoolean() || data == null) {
            sendQueryError(socket, messageId, "activity_regions_page", "服务端已禁用玩家活动地区分析。");
            return;
        }
        String snapshot = trimFlatContent(getString(payload, "snapshot_id", ""), 128);
        int cursor = getInt(payload, "cursor", 0, 0, Integer.MAX_VALUE);
        int pageSize = getInt(payload, "page_size", 50, 1, 100);
        try {
            sendQueryResult(socket, messageId, "activity_regions_page", data.page(snapshot, cursor, pageSize));
        } catch (IllegalStateException exc) {
            sendQueryError(socket, messageId, "activity_regions_page", exc.getMessage());
        }
    }

    private void handleWorldMindPage(WebSocket socket, String messageId, JsonObject payload) {
        String snapshot = trimFlatContent(getString(payload, "snapshot_id", ""), 128);
        String category = trimFlatContent(getString(payload, "category", ""), 32).toLowerCase(Locale.ROOT);
        int cursor = getInt(payload, "cursor", 0, 0, Integer.MAX_VALUE);
        int pageSize = getInt(payload, "page_size", 50, 1, 100);
        try {
            sendQueryResult(socket, messageId, "worldmind_page", worldMind.page(snapshot, category, cursor, pageSize));
        } catch (IllegalArgumentException | IllegalStateException exc) {
            sendQueryError(socket, messageId, "worldmind_page", exc.getMessage());
        }
    }

    private void handleSkillTrace(WebSocket socket, String messageId, JsonObject payload,
                                  MinecraftServer currentServer, boolean start) {
        ServerPlayer player = findTargetPlayer(currentServer, payload);
        if (player == null || isAgentPlayer(player)) {
            sendQueryError(socket, messageId, start ? "skill_trace_start" : "skill_trace_stop",
                    "未找到要录制示范的在线真人玩家。");
            return;
        }
        try {
            JsonObject result = start
                    ? worldMind.startRecording(player, trimFlatContent(getString(payload, "name", "未命名示范"), 80))
                    : worldMind.stopRecording(player);
            player.sendSystemMessage(Component.literal(start
                    ? "MineAstr 已开始记录设备示范；不会记录聊天、NBT、告示牌文字或连续移动轨迹。"
                    : "MineAstr 设备示范记录已停止。"));
            sendQueryResult(socket, messageId, start ? "skill_trace_start" : "skill_trace_stop", result);
        } catch (IllegalStateException exc) {
            sendQueryError(socket, messageId, start ? "skill_trace_start" : "skill_trace_stop", exc.getMessage());
        }
    }

    private void handlePlayerStateQuery(WebSocket socket, String messageId, JsonObject payload, MinecraftServer currentServer) {
        if (!MineAstrConfig.ENABLE_PLAYER_STATE_TOOL.getAsBoolean()) {
            sendQueryError(socket, messageId, "player_state", "服务端已禁用玩家状态工具。");
            return;
        }
        ServerPlayer player = findTargetPlayer(currentServer, payload);
        if (player == null) {
            sendQueryError(socket, messageId, "player_state", "未找到目标在线玩家。");
            return;
        }
        sendQueryResult(socket, messageId, "player_state", MineAstrTools.buildPlayerState(player));
    }

    private void handleInventoryQuery(WebSocket socket, String messageId, JsonObject payload, MinecraftServer currentServer) {
        if (!MineAstrConfig.ENABLE_INVENTORY_TOOL.getAsBoolean()) {
            sendQueryError(socket, messageId, "inventory", "服务端已禁用背包查询工具。");
            return;
        }
        ServerPlayer player = findTargetPlayer(currentServer, payload);
        if (player == null) {
            sendQueryError(socket, messageId, "inventory", "未找到目标在线玩家。");
            return;
        }
        boolean includeEnderChest = getBoolean(payload, "include_ender_chest", false);
        sendQueryResult(socket, messageId, "inventory", MineAstrTools.buildInventory(player, includeEnderChest));
    }

    private void handleNearbyEntitiesQuery(WebSocket socket, String messageId, JsonObject payload, MinecraftServer currentServer) {
        if (!MineAstrConfig.ENABLE_NEARBY_ENTITIES_TOOL.getAsBoolean()) {
            sendQueryError(socket, messageId, "nearby_entities", "服务端已禁用附近实体工具。");
            return;
        }
        ServerPlayer player = findTargetPlayer(currentServer, payload);
        if (player == null) {
            sendQueryError(socket, messageId, "nearby_entities", "未找到目标在线玩家。");
            return;
        }
        double radius = getDouble(payload, "radius", 12.0, 1.0, 32.0);
        sendQueryResult(socket, messageId, "nearby_entities", MineAstrTools.buildNearbyEntities(player, radius));
    }

    private void handleRegionQuery(WebSocket socket, String messageId, JsonObject payload, MinecraftServer currentServer) {
        if (!MineAstrConfig.ENABLE_REGION_TOOL.getAsBoolean()) {
            sendQueryError(socket, messageId, "region_features", "服务端已禁用区域特征工具。");
            return;
        }
        boolean coordinateMode = hasCoordinates(payload);
        ServerPlayer player = coordinateMode ? null : findTargetPlayer(currentServer, payload);
        ServerLevel level;
        BlockPos fallbackCenter;
        if (player != null) {
            level = player.serverLevel();
            fallbackCenter = player.blockPosition();
        } else {
            level = findTargetLevel(currentServer, payload);
            if (level == null || !coordinateMode) {
                sendQueryError(socket, messageId, "region_features", "请指定在线玩家，或提供有效的 dimension、x、y、z。");
                return;
            }
            fallbackCenter = new BlockPos(0, level.getSeaLevel(), 0);
        }

        int x = getInt(payload, "x", fallbackCenter.getX(), -30_000_000, 30_000_000);
        int y = getInt(payload, "y", fallbackCenter.getY(), level.getMinBuildHeight(), level.getMaxBuildHeight() - 1);
        int z = getInt(payload, "z", fallbackCenter.getZ(), -30_000_000, 30_000_000);
        int horizontalRadius = getInt(payload, "horizontal_radius", 8, 1, 24);
        int verticalRadius = getInt(payload, "vertical_radius", 6, 1, 16);
        long volume = (horizontalRadius * 2L + 1L) * (verticalRadius * 2L + 1L) * (horizontalRadius * 2L + 1L);
        int maxBlocks = MineAstrConfig.REGION_MAX_BLOCKS.getAsInt();
        if (volume > maxBlocks) {
            sendQueryError(socket, messageId, "region_features", "请求区域过大：" + volume + " 方块，服务端上限为 " + maxBlocks + "。");
            return;
        }
        BlockPos center = new BlockPos(x, y, z);
        if (!level.hasChunk(x >> 4, z >> 4)) {
            sendQueryError(socket, messageId, "region_features", "目标中心所在区块尚未加载；为避免卡服，MineAstr 不会强制加载新区块。");
            return;
        }
        sendQueryResult(socket, messageId, "region_features", MineAstrTools.analyzeRegion(level, center, horizontalRadius, verticalRadius));
    }

    private void handleCommandQuery(WebSocket socket, String messageId, JsonObject payload, MinecraftServer currentServer) {
        if (!MineAstrConfig.ENABLE_COMMAND_TOOL.getAsBoolean()) {
            sendQueryError(socket, messageId, "command", "服务端命令工具默认关闭；请由服务器管理员在配置中显式启用。");
            return;
        }
        String bridgeToken = MineAstrConfig.TOKEN.get().strip();
        if (bridgeToken.isEmpty() || "change-me".equalsIgnoreCase(bridgeToken)) {
            sendQueryError(socket, messageId, "command", "命令工具要求先把默认 token 改为安全随机字符串。");
            return;
        }
        Requester requester = Requester.from(payload);
        if (!isTrustedRequester(requester)) {
            MineAstr.LOGGER.warn("MineAstr 已拒绝不可信命令请求：requester={} command={}", requester.auditName(), shortenForLog(getString(payload, "command", "")));
            sendQueryError(socket, messageId, "command", "当前请求者不在 trustedCommandUsers 可信名单中。");
            return;
        }
        String command = normalizeCommand(getString(payload, "command", ""));
        if (command.isEmpty()) {
            sendQueryError(socket, messageId, "command", "命令不能为空。");
            return;
        }
        if (command.length() > MineAstrConfig.COMMAND_MAX_LENGTH.getAsInt()) {
            sendQueryError(socket, messageId, "command", "命令长度超过服务端限制。");
            return;
        }
        if (!isAllowedCommand(command)) {
            MineAstr.LOGGER.warn("MineAstr 已拒绝白名单外命令：requester={} command={}", requester.auditName(), command);
            sendQueryError(socket, messageId, "command", "命令未命中 allowedCommandRules 白名单。");
            return;
        }

        CommandCapture capture = new CommandCapture();
        CommandSourceStack source = currentServer.createCommandSourceStack()
                .withSource(capture)
                .withPermission(MineAstrConfig.COMMAND_PERMISSION_LEVEL.getAsInt())
                .withCallback(capture::onResult);
        MineAstr.LOGGER.warn("MineAstr 正在执行受控 LLM 命令：requester={} command={}", requester.auditName(), command);
        currentServer.getCommands().performPrefixedCommand(source, command);

        JsonObject data = new JsonObject();
        data.addProperty("command", command);
        data.addProperty("requester", requester.auditName());
        data.addProperty("success", capture.success);
        data.addProperty("result", capture.result);
        JsonArray output = new JsonArray();
        capture.messages.forEach(output::add);
        data.add("output", output);
        sendQueryResult(socket, messageId, "command", data);
    }

    private void handleScreenshotQuery(WebSocket socket, String messageId, JsonObject payload, MinecraftServer currentServer) {
        ServerPlayer player = findTargetPlayer(currentServer, payload);
        if (player == null) {
            sendQueryError(socket, messageId, "screenshot", "未找到要截图的在线玩家。");
            return;
        }
        if (!clientCapabilities.containsKey(player.getUUID())) {
            sendQueryError(socket, messageId, "screenshot", "目标玩家未安装 MineAstr 客户端 Mod，或客户端尚未声明支持截图。");
            return;
        }
        String existingRequestId = pendingScreenshotByPlayer.putIfAbsent(player.getUUID(), messageId);
        if (existingRequestId != null) {
            sendQueryError(socket, messageId, "screenshot", "目标玩家已有一个截图请求正在处理中。");
            return;
        }
        if (pendingScreenshots.containsKey(messageId)) {
            pendingScreenshotByPlayer.remove(player.getUUID(), messageId);
            sendQueryError(socket, messageId, "screenshot", "同一个截图请求正在处理中。");
            return;
        }

        String reason = trimContent(getString(payload, "reason", "AstrBot 请求查看当前 Minecraft 画面。"), MineAstrPayloads.MAX_REASON_LENGTH);
        int maxWidth = getInt(payload, "max_width", 1280, 64, 3840);
        int maxHeight = getInt(payload, "max_height", 720, 36, 2160);
        int maxBytes = getInt(payload, "max_bytes", 1048576, 8192, 1572864);
        String format = getString(payload, "format", "jpeg");
        if (!"jpeg".equalsIgnoreCase(format) && !"jpg".equalsIgnoreCase(format)) {
            format = "jpeg";
        }

        PendingScreenshot pending = new PendingScreenshot(socket, messageId, player.getUUID(), player.getGameProfile().getName(), maxBytes);
        PendingScreenshot previous = pendingScreenshots.putIfAbsent(messageId, pending);
        if (previous != null) {
            pendingScreenshotByPlayer.remove(player.getUUID(), messageId);
            sendQueryError(socket, messageId, "screenshot", "同一个截图请求正在处理中。");
            return;
        }
        pending.timeout = scheduleScreenshotTimeout(messageId);
        try {
            PacketDistributor.sendToPlayer(player, new MineAstrPayloads.ScreenshotRequest(
                    messageId,
                    reason,
                    maxWidth,
                    maxHeight,
                    maxBytes,
                    format));
        } catch (RuntimeException exc) {
            failScreenshot(messageId, "向玩家客户端发送截图请求失败：" + exc.getMessage());
        }
    }

    private JsonObject buildStatusData(MinecraftServer currentServer) {
        PlayerList playerList = currentServer.getPlayerList();
        JsonObject data = new JsonObject();
        data.addProperty("server_id", MineAstrConfig.SERVER_ID.get());
        data.addProperty("server_name", MineAstrConfig.SERVER_NAME.get());
        data.addProperty("mod_version", MineAstr.MOD_VERSION);
        data.addProperty("minecraft_version", SharedConstants.getCurrentVersion().getName());
        data.addProperty("dedicated", currentServer.isDedicatedServer());
        data.addProperty("player_count", playerList.getPlayerCount());
        data.addProperty("max_players", playerList.getMaxPlayers());
        data.addProperty("uptime_ms", Math.max(0L, System.currentTimeMillis() - startedAtMs));
        data.add("agent", agentManager.status());
        data.add("rich_observation", observationStreamStatus());
        data.add("roadweaver_navigation", roadNetworkSnapshot.status());
        BlockPos spawn = currentServer.overworld().getSharedSpawnPos();
        JsonObject spawnData = new JsonObject();
        spawnData.addProperty("dimension", Level.OVERWORLD.location().toString());
        spawnData.addProperty("x", spawn.getX());
        spawnData.addProperty("y", spawn.getY());
        spawnData.addProperty("z", spawn.getZ());
        data.add("world_spawn", spawnData);
        JsonArray names = new JsonArray();
        JsonArray screenshotCapableNames = new JsonArray();
        for (ServerPlayer player : playerList.getPlayers()) {
            names.add(player.getGameProfile().getName());
            if (clientCapabilities.containsKey(player.getUUID())) {
                screenshotCapableNames.add(player.getGameProfile().getName());
            }
        }
        data.add("online_player_names", names);
        data.add("screenshot_capable_player_names", screenshotCapableNames);
        return data;
    }

    private JsonObject buildPlayersData(MinecraftServer currentServer) {
        PlayerList playerList = currentServer.getPlayerList();
        JsonObject data = new JsonObject();
        data.addProperty("server_id", MineAstrConfig.SERVER_ID.get());
        data.addProperty("server_name", MineAstrConfig.SERVER_NAME.get());
        data.addProperty("player_count", playerList.getPlayerCount());
        data.addProperty("max_players", playerList.getMaxPlayers());
        JsonArray players = new JsonArray();
        for (ServerPlayer player : playerList.getPlayers()) {
            JsonObject playerData = new JsonObject();
            playerData.addProperty("uuid", player.getUUID().toString());
            playerData.addProperty("name", player.getGameProfile().getName());
            playerData.addProperty("display_name", player.getDisplayName().getString());
            playerData.addProperty("screenshot_supported", clientCapabilities.containsKey(player.getUUID()));
            players.add(playerData);
        }
        data.add("players", players);
        return data;
    }

    public void receiveScreenshotChunk(ServerPlayer player, MineAstrPayloads.ScreenshotChunk chunk) {
        PendingScreenshot pending = pendingScreenshots.get(chunk.requestId());
        if (pending == null || !pending.playerUuid.equals(player.getUUID())) {
            MineAstr.LOGGER.debug("MineAstr 已忽略未知截图分片：{}", chunk.requestId());
            return;
        }
        if (chunk.totalChunks() <= 0 || chunk.totalChunks() > SCREENSHOT_MAX_CHUNKS) {
            failScreenshot(chunk.requestId(), "截图分片数量无效。");
            return;
        }
        if (chunk.totalBytes() <= 0 || chunk.totalBytes() > pending.maxBytes) {
            failScreenshot(chunk.requestId(), "截图大小超过服务端允许的限制。");
            return;
        }
        if (chunk.width() <= 0 || chunk.height() <= 0) {
            failScreenshot(chunk.requestId(), "截图尺寸无效。");
            return;
        }
        if (!"image/jpeg".equalsIgnoreCase(chunk.mimeType())) {
            failScreenshot(chunk.requestId(), "截图 MIME 类型无效。");
            return;
        }
        if (chunk.bytes() == null || chunk.bytes().length == 0 || chunk.bytes().length > MineAstrPayloads.MAX_CHUNK_BYTES) {
            failScreenshot(chunk.requestId(), "截图分片内容无效。");
            return;
        }
        if (chunk.index() < 0 || chunk.index() >= chunk.totalChunks()) {
            failScreenshot(chunk.requestId(), "截图分片序号无效。");
            return;
        }

        ScreenshotAssembly assembly = screenshotAssemblies.computeIfAbsent(
                chunk.requestId(),
                id -> new ScreenshotAssembly(chunk.totalChunks(), chunk.totalBytes(), chunk.width(), chunk.height(), chunk.mimeType(), chunk.capturedAtMs()));
        byte[] imageBytes;
        synchronized (assembly) {
            if (!assembly.accept(chunk)) {
                failScreenshot(chunk.requestId(), "截图分片元数据不一致。");
                return;
            }
            if (!assembly.isComplete()) {
                return;
            }
            try {
                imageBytes = assembly.join();
            } catch (RuntimeException exc) {
                failScreenshot(chunk.requestId(), "截图分片重组失败。");
                return;
            }
        }
        if (!looksLikeJpeg(imageBytes)) {
            failScreenshot(chunk.requestId(), "截图数据不是有效的 JPEG 图片。");
            return;
        }

        PendingScreenshot completed = pendingScreenshots.remove(chunk.requestId());
        pendingScreenshotByPlayer.remove(player.getUUID(), chunk.requestId());
        screenshotAssemblies.remove(chunk.requestId());
        if (completed == null) {
            return;
        }
        completed.cancelTimeout();

        JsonObject data = new JsonObject();
        data.addProperty("player_uuid", player.getUUID().toString());
        data.addProperty("player_name", player.getGameProfile().getName());
        data.addProperty("status", "ok");
        data.addProperty("mime_type", assembly.mimeType);
        data.addProperty("width", assembly.width);
        data.addProperty("height", assembly.height);
        data.addProperty("bytes", imageBytes.length);
        data.addProperty("image_base64", Base64.getEncoder().encodeToString(imageBytes));
        data.addProperty("captured_at_ms", assembly.capturedAtMs);
        sendQueryResult(completed.socket, completed.messageId, "screenshot", data);
    }

    public void receiveScreenshotError(ServerPlayer player, String code, String message, String requestId) {
        PendingScreenshot pending = pendingScreenshots.get(requestId);
        if (pending == null || !pending.playerUuid.equals(player.getUUID())) {
            return;
        }
        PendingScreenshot removed = pendingScreenshots.remove(requestId);
        pendingScreenshotByPlayer.remove(player.getUUID(), requestId);
        screenshotAssemblies.remove(requestId);
        if (removed != null) {
            removed.cancelTimeout();
            sendQueryError(removed.socket, removed.messageId, "screenshot", screenshotErrorMessage(code, message));
        }
    }

    private void sendQueryResult(WebSocket socket, String messageId, String query, JsonObject data) {
        JsonObject payload = queryEnvelope(messageId, query, true);
        payload.add("data", data);
        sendJson(socket, payload);
    }

    private void sendQueryError(WebSocket socket, String messageId, String query, String error) {
        JsonObject payload = queryEnvelope(messageId, query, false);
        payload.addProperty("error", error);
        sendJson(socket, payload);
    }

    private JsonObject queryEnvelope(String messageId, String query, boolean ok) {
        JsonObject payload = new JsonObject();
        payload.addProperty("type", "query_result");
        payload.addProperty("message_id", messageId);
        payload.addProperty("query", query);
        payload.addProperty("ok", ok);
        payload.addProperty("time_ms", System.currentTimeMillis());
        payload.addProperty("server_id", MineAstrConfig.SERVER_ID.get());
        payload.addProperty("server_name", MineAstrConfig.SERVER_NAME.get());
        return payload;
    }

    private final Object outboundLock = new Object();
    private WebSocket outboundSocket;
    private CompletableFuture<WebSocket> outboundTail;

    static String outboundJson(JsonObject payload) {
        // Only /status promises a distinction between an idle runtime (active_task:null)
        // and a runtime that did not report the field. Don't invent it for partial replies.
        if ("query_result".equals(getString(payload, "type", "")) && "agent_status".equals(getString(payload, "query", ""))) {
            return AGENT_STATUS_GSON.toJson(payload);
        }
        return GSON.toJson(payload);
    }

    private void sendJson(WebSocket socket, JsonObject payload) {
        if (socket == null || socket.isOutputClosed()) return;
        String text = outboundJson(payload);
        CompletableFuture<WebSocket> sent;
        synchronized (outboundLock) {
            if (webSocket.get() != socket) return;
            boolean newQueue = outboundSocket != socket || outboundTail == null;
            CompletableFuture<WebSocket> previous = newQueue ? CompletableFuture.completedFuture(socket) : outboundTail;
            outboundSocket = socket;
            sent = previous.thenCompose(ignored -> socket.sendText(text, true));
            outboundTail = sent;
        }
        sent.whenComplete((ignored, failure) -> {
            synchronized (outboundLock) {
                if (outboundTail != sent) return;
                if (failure == null) outboundTail = null;
            }
            if (failure != null && webSocket.get() == socket) handleSendFailure(socket, failure);
        });
    }

    private ScheduledFuture<?> scheduleScreenshotTimeout(String requestId) {
        ScheduledExecutorService executor = reconnectExecutor;
        if (executor == null || executor.isShutdown()) {
            return null;
        }
        return executor.schedule(() -> failScreenshot(requestId, "等待玩家客户端截图超时。"), SCREENSHOT_TIMEOUT_SECONDS, TimeUnit.SECONDS);
    }

    private void failScreenshot(String requestId, String error) {
        PendingScreenshot pending = pendingScreenshots.remove(requestId);
        screenshotAssemblies.remove(requestId);
        if (pending == null) {
            return;
        }
        pendingScreenshotByPlayer.remove(pending.playerUuid, requestId);
        pending.cancelTimeout();
        sendQueryError(pending.socket, pending.messageId, "screenshot", error);
    }

    private void clearScreenshotState(String error) {
        clearPendingScreenshots(error);
        clientCapabilities.clear();
    }

    private void clearPendingScreenshots(String error) {
        for (PendingScreenshot pending : pendingScreenshots.values()) {
            pending.cancelTimeout();
            sendQueryError(pending.socket, pending.messageId, "screenshot", error);
        }
        pendingScreenshots.clear();
        pendingScreenshotByPlayer.clear();
        screenshotAssemblies.clear();
    }

    private ServerPlayer findTargetPlayer(MinecraftServer currentServer, JsonObject payload) {
        String playerUuid = getString(payload, "player_uuid", "").strip();
        String playerName = getString(payload, "player_name", "").strip();
        PlayerList playerList = currentServer.getPlayerList();
        if (!playerUuid.isEmpty()) {
            try {
                ServerPlayer player = playerList.getPlayer(UUID.fromString(playerUuid));
                if (player != null) {
                    return player;
                }
            } catch (IllegalArgumentException ignored) {
            }
        }
        if (!playerName.isEmpty()) {
            for (ServerPlayer player : playerList.getPlayers()) {
                if (player.getGameProfile().getName().equalsIgnoreCase(playerName)) {
                    return player;
                }
            }
        }
        if (playerUuid.isEmpty() && playerName.isEmpty() && playerList.getPlayerCount() == 1) {
            return playerList.getPlayers().getFirst();
        }
        return null;
    }

    private static ServerLevel findTargetLevel(MinecraftServer currentServer, JsonObject payload) {
        String dimensionText = trimFlatContent(getString(payload, "dimension", "minecraft:overworld"), 128);
        ResourceLocation location = ResourceLocation.tryParse(dimensionText);
        if (location == null) {
            return null;
        }
        ResourceKey<Level> key = ResourceKey.create(Registries.DIMENSION, location);
        return currentServer.getLevel(key);
    }

    private static boolean hasCoordinates(JsonObject payload) {
        return payload.has("x") && payload.has("y") && payload.has("z");
    }

    private static boolean isTrustedRequester(Requester requester) {
        if (requester.identities().isEmpty()) {
            return false;
        }
        for (String configured : MineAstrConfig.TRUSTED_COMMAND_USERS.get()) {
            String trusted = configured.strip().toLowerCase(Locale.ROOT);
            if (!trusted.isEmpty() && requester.identities().contains(trusted)) {
                return true;
            }
        }
        return false;
    }

    private static boolean isAllowedCommand(String command) {
        String normalized = command.toLowerCase(Locale.ROOT);
        for (String configured : MineAstrConfig.ALLOWED_COMMAND_RULES.get()) {
            String rule = normalizeCommand(configured).toLowerCase(Locale.ROOT);
            if (rule.equals("*")) {
                return true;
            }
            if (rule.endsWith(" *")) {
                String prefix = rule.substring(0, rule.length() - 2).strip();
                if (!prefix.isEmpty() && (normalized.equals(prefix) || normalized.startsWith(prefix + " "))) {
                    return true;
                }
            } else if (normalized.equals(rule)) {
                return true;
            }
        }
        return false;
    }

    private static String normalizeCommand(String rawCommand) {
        if (rawCommand == null) {
            return "";
        }
        String command = rawCommand.strip();
        while (command.startsWith("/")) {
            command = command.substring(1).stripLeading();
        }
        for (int index = 0; index < command.length(); index++) {
            if (Character.isISOControl(command.charAt(index))) {
                return "";
            }
        }
        return command;
    }

    private static String screenshotErrorMessage(String code, String message) {
        String detail = message == null || message.isBlank() ? "客户端未提供详细原因。" : message;
        if ("denied".equals(code)) {
            return "玩家拒绝发送截图。";
        }
        if ("disabled".equals(code)) {
            return "客户端已在 MineAstr 配置中禁用截图发送。";
        }
        if ("not_in_game".equals(code)) {
            return "客户端尚未进入游戏，无法截图。";
        }
        return detail;
    }

    private static String getString(JsonObject payload, String key, String defaultValue) {
        if (!payload.has(key) || payload.get(key).isJsonNull()) {
            return defaultValue;
        }
        try {
            return payload.get(key).getAsString();
        } catch (RuntimeException exc) {
            return defaultValue;
        }
    }

    private static int getInt(JsonObject payload, String key, int defaultValue, int min, int max) {
        int value = defaultValue;
        if (payload.has(key) && !payload.get(key).isJsonNull()) {
            try {
                value = payload.get(key).getAsInt();
            } catch (RuntimeException ignored) {
                value = defaultValue;
            }
        }
        return Math.max(min, Math.min(max, value));
    }

    private static double getDouble(JsonObject payload, String key, double defaultValue, double min, double max) {
        double value = defaultValue;
        if (payload.has(key) && !payload.get(key).isJsonNull()) {
            try {
                value = payload.get(key).getAsDouble();
            } catch (RuntimeException ignored) {
                value = defaultValue;
            }
        }
        if (!Double.isFinite(value)) {
            value = defaultValue;
        }
        return Math.max(min, Math.min(max, value));
    }

    private static boolean getBoolean(JsonObject payload, String key, boolean defaultValue) {
        if (!payload.has(key) || payload.get(key).isJsonNull()) {
            return defaultValue;
        }
        try {
            return payload.get(key).getAsBoolean();
        } catch (RuntimeException ignored) {
            return defaultValue;
        }
    }

    private static String trimContent(String text, int maxLength) {
        if (text == null) {
            return "";
        }
        String trimmed = text.replace("\r", "").strip();
        if (trimmed.length() > maxLength) {
            return trimmed.substring(0, maxLength);
        }
        return trimmed;
    }

    private static String trimFlatContent(String text, int maxLength) {
        String trimmed = trimContent(text, maxLength).replace('\n', ' ').strip();
        if (trimmed.length() > maxLength) {
            return trimmed.substring(0, maxLength);
        }
        return trimmed;
    }

    private void handleSendFailure(WebSocket socket, Throwable throwable) {
        MineAstr.LOGGER.warn("MineAstr 发送 WebSocket 数据失败：{}", throwable.getMessage());
        abortActiveSocket(socket, "WebSocket 发送失败。", true);
    }

    private void abortActiveSocket(WebSocket socket, String error, boolean reconnect) {
        boolean activeSocketFailed = webSocket.compareAndSet(socket, null);
        try {
            socket.abort();
        } catch (RuntimeException ignored) {
        }
        if (activeSocketFailed) {
            clearPendingScreenshots(error);
            if (reconnect) {
                scheduleReconnect();
            }
        }
    }

    private static String shortenForLog(String message) {
        if (message == null) {
            return "";
        }
        String flattened = message.replace('\r', ' ').replace('\n', ' ');
        if (flattened.length() <= MAX_LOG_MESSAGE_CHARS) {
            return flattened;
        }
        return flattened.substring(0, MAX_LOG_MESSAGE_CHARS) + "...";
    }

    private static boolean looksLikeJpeg(byte[] imageBytes) {
        return imageBytes != null
                && imageBytes.length >= 4
                && (imageBytes[0] & 0xFF) == 0xFF
                && (imageBytes[1] & 0xFF) == 0xD8
                && (imageBytes[imageBytes.length - 2] & 0xFF) == 0xFF
                && (imageBytes[imageBytes.length - 1] & 0xFF) == 0xD9;
    }

    private static String safeErrorMessage(Throwable throwable) {
        String message = throwable == null ? "未知错误" : throwable.getMessage();
        if (message == null || message.isBlank()) {
            message = throwable == null ? "未知错误" : throwable.getClass().getSimpleName();
        }
        return trimFlatContent(message, 256);
    }

    private record Requester(List<String> identities, String auditName) {
        private static Requester from(JsonObject payload) {
            List<String> identities = new ArrayList<>();
            addIdentity(identities, getString(payload, "requester_uuid", ""));
            addIdentity(identities, getString(payload, "requester_id", ""));
            addIdentity(identities, getString(payload, "requester_name", ""));
            String platform = trimFlatContent(getString(payload, "requester_platform", "unknown"), 64);
            String best = identities.isEmpty() ? "unknown@" + platform : identities.getFirst() + "@" + platform;
            return new Requester(List.copyOf(identities), best);
        }

        private static void addIdentity(List<String> identities, String value) {
            String normalized = trimFlatContent(value, 128).toLowerCase(Locale.ROOT);
            if (!normalized.isEmpty() && !identities.contains(normalized)) {
                identities.add(normalized);
            }
        }
    }

    private static final class CommandCapture implements CommandSource {
        private static final int MAX_MESSAGES = 20;
        private final List<String> messages = new ArrayList<>();
        private boolean success;
        private int result;

        @Override
        public void sendSystemMessage(Component component) {
            if (messages.size() < MAX_MESSAGES) {
                messages.add(trimFlatContent(component.getString(), 512));
            }
        }

        @Override
        public boolean acceptsSuccess() {
            return true;
        }

        @Override
        public boolean acceptsFailure() {
            return true;
        }

        @Override
        public boolean shouldInformAdmins() {
            return false;
        }

        private void onResult(boolean success, int result) {
            this.success = success;
            this.result = result;
        }
    }

    private record ClientCapability(String modVersion, long seenAtMs) {
    }

    private static final class PendingScreenshot {
        private final WebSocket socket;
        private final String messageId;
        private final UUID playerUuid;
        private final String playerName;
        private final int maxBytes;
        private volatile ScheduledFuture<?> timeout;

        private PendingScreenshot(WebSocket socket, String messageId, UUID playerUuid, String playerName, int maxBytes) {
            this.socket = socket;
            this.messageId = messageId;
            this.playerUuid = playerUuid;
            this.playerName = playerName;
            this.maxBytes = maxBytes;
        }

        private void cancelTimeout() {
            ScheduledFuture<?> task = timeout;
            if (task != null) {
                task.cancel(false);
                timeout = null;
            }
        }
    }

    private static final class ScreenshotAssembly {
        private final int totalChunks;
        private final int totalBytes;
        private final int width;
        private final int height;
        private final String mimeType;
        private final long capturedAtMs;
        private final byte[][] chunks;
        private int received;
        private int receivedBytes;

        private ScreenshotAssembly(int totalChunks, int totalBytes, int width, int height, String mimeType, long capturedAtMs) {
            this.totalChunks = totalChunks;
            this.totalBytes = totalBytes;
            this.width = width;
            this.height = height;
            this.mimeType = mimeType == null || mimeType.isBlank() ? "image/jpeg" : mimeType;
            this.capturedAtMs = capturedAtMs;
            this.chunks = new byte[totalChunks][];
        }

        private boolean accept(MineAstrPayloads.ScreenshotChunk chunk) {
            if (chunk.totalChunks() != totalChunks || chunk.totalBytes() != totalBytes || chunk.width() != width || chunk.height() != height) {
                return false;
            }
            if (!mimeType.equalsIgnoreCase(chunk.mimeType())) {
                return false;
            }
            if (chunk.bytes().length == 0 || chunk.bytes().length > MineAstrPayloads.MAX_CHUNK_BYTES) {
                return false;
            }
            if (chunks[chunk.index()] == null) {
                if (receivedBytes + chunk.bytes().length > totalBytes) {
                    return false;
                }
                chunks[chunk.index()] = chunk.bytes();
                received++;
                receivedBytes += chunk.bytes().length;
            }
            return true;
        }

        private boolean isComplete() {
            return received == totalChunks && receivedBytes == totalBytes;
        }

        private byte[] join() {
            byte[] output = new byte[totalBytes];
            int offset = 0;
            for (byte[] chunk : chunks) {
                if (chunk == null) {
                    throw new IllegalStateException("截图分片缺失。");
                }
                System.arraycopy(chunk, 0, output, offset, chunk.length);
                offset += chunk.length;
            }
            return output;
        }
    }
}
