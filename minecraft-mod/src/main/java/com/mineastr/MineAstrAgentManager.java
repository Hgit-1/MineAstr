package com.mineastr;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import com.google.gson.JsonParser;
import io.netty.buffer.Unpooled;
import java.io.BufferedInputStream;
import java.io.BufferedReader;
import java.io.IOException;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.lang.management.ManagementFactory;
import java.lang.reflect.Field;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.security.MessageDigest;
import java.security.GeneralSecurityException;
import java.time.Duration;
import java.util.ArrayList;
import java.util.ArrayDeque;
import java.util.Comparator;
import java.util.Base64;
import java.util.HashSet;
import java.util.HashMap;
import java.util.HexFormat;
import java.util.IdentityHashMap;
import java.util.Locale;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicReference;
import java.util.function.Predicate;
import java.util.zip.GZIPInputStream;
import java.util.zip.ZipEntry;
import java.util.zip.ZipInputStream;
import javax.crypto.Mac;
import javax.crypto.spec.SecretKeySpec;
import net.minecraft.SharedConstants;
import net.minecraft.core.BlockPos;
import net.minecraft.core.Direction;
import net.minecraft.core.component.DataComponents;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.tags.BlockTags;
import net.minecraft.network.ConnectionProtocol;
import net.minecraft.network.FriendlyByteBuf;
import net.minecraft.network.protocol.PacketFlow;
import net.minecraft.server.MinecraftServer;
import net.minecraft.server.level.ServerPlayer;
import net.minecraft.world.entity.animal.Animal;
import net.minecraft.world.entity.TamableAnimal;
import net.minecraft.world.effect.MobEffectCategory;
import net.minecraft.world.food.FoodProperties;
import net.minecraft.world.item.ItemStack;
import net.minecraft.world.level.block.DoorBlock;
import net.minecraft.world.level.block.Block;
import net.minecraft.world.level.block.FenceGateBlock;
import net.minecraft.world.level.block.TrapDoorBlock;
import net.minecraft.world.level.block.state.BlockState;
import net.minecraft.world.level.block.state.properties.BlockStateProperties;
import net.minecraft.world.phys.AABB;
import net.minecraft.world.phys.Vec3;
import net.neoforged.fml.loading.FMLPaths;
import net.neoforged.neoforge.network.payload.ModdedNetworkQueryComponent;
import net.neoforged.neoforge.network.payload.ModdedNetworkQueryPayload;
import net.neoforged.neoforge.network.registration.NetworkRegistry;
import net.neoforged.neoforge.network.registration.PayloadRegistration;

/** Owns the isolated Node/Mineflayer process. The control API is loopback-only and token authenticated. */
public final class MineAstrAgentManager implements AutoCloseable {
    private static final String RUNTIME_RESOURCE = "/mineastr-agent/runtime.zip";
    private static final String NODE_VERSION = "22.19.0";
    private static final int MIN_NODE_MAJOR = 22;
    private static final int MAX_CONTROL_BODY_CHARS = 512 * 1024;
    private static final Set<String> NEOFORGE_CONFIGURATION_CHANNELS = Set.of(
            "neoforge:extensible_enum_data", "neoforge:extensible_enum_ack",
            "neoforge:feature_flags", "neoforge:feature_flags_ack");
    private static final Map<String, NodeArtifact> NODE_ARTIFACTS = Map.of(
            "linux-x86_64", new NodeArtifact(
                    "https://nodejs.org/dist/v" + NODE_VERSION + "/node-v" + NODE_VERSION + "-linux-x64.tar.gz",
                    "d36e56998220085782c0ca965f9d51b7726335aed2f5fc7321c6c0ad233aa96d", "tar.gz", "bin/node"),
            "linux-aarch64", new NodeArtifact(
                    "https://nodejs.org/dist/v" + NODE_VERSION + "/node-v" + NODE_VERSION + "-linux-arm64.tar.gz",
                    "d32817b937219b8f131a28546035183d79e7fd17a86e38ccb8772901a7cd9009", "tar.gz", "bin/node"),
            "windows-x86_64", new NodeArtifact(
                    "https://nodejs.org/dist/v" + NODE_VERSION + "/node-v" + NODE_VERSION + "-win-x64.zip",
                    "ea3fad0e67a991d8477d8c01344b56e69c676ccb733f065b22436994b1253f86", "zip", "node.exe"));

    private final HttpClient client = HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(3)).build();
    private volatile ExecutorService ioExecutor = newIoExecutor();
    private final AtomicReference<State> state = new AtomicReference<>(State.DISABLED);
    private final AtomicInteger controlPort = new AtomicInteger();
    private final AtomicInteger restartCount = new AtomicInteger();
    private final AtomicInteger humanPlayerCount = new AtomicInteger();
    private volatile List<String> humanPlayerNames = List.of();
    private final ArrayDeque<JsonObject> socialEvents = new ArrayDeque<>();
    private final ArrayDeque<JsonObject> authorityOperations = new ArrayDeque<>();
    private record FarmScope(JsonArray regions, long expiresAt) {}
    private final Map<String, FarmScope> farmScopes = new HashMap<>();
    private long socialEventSequence;

    private volatile MinecraftServer server;
    private volatile MineAstrBaritoneBackend baritoneBackend;
    private volatile boolean baritoneSelected;
    private volatile Process process;
    private volatile String token = "";
    private volatile String nodeVersion = "";
    private volatile String lastError = "";
    private volatile String preferredAgentUsername = "MineAstrBot";
    private volatile String previousAgentUsername = "";
    private volatile long startedAtMs;
    private volatile JsonObject lastAgentStatus = new JsonObject();
    private volatile JsonObject serverAwareness = new JsonObject();
    private volatile long nextServerAwarenessAtMs;
    private volatile long lastServerFoodUseAtMs;
    private final Map<String, StructureScoreCache> navigationStructureCache = new HashMap<>();
    private volatile String lastServerFoodItem = "";
    private volatile long lastServerUnembedAtMs;
    private volatile boolean stopping;
    private volatile int neoForgeComponentCount;
    private volatile boolean localCompanionMode;
    private final java.util.concurrent.atomic.AtomicBoolean observationInFlight =
            new java.util.concurrent.atomic.AtomicBoolean();
    private volatile String minecraftHost = "127.0.0.1";
    private volatile int minecraftPort = 25565;
    private volatile String localFocusPlayer = "";

    private static ExecutorService newIoExecutor() {
        return Executors.newCachedThreadPool(runnable -> {
            Thread thread = new Thread(runnable, "MineAstr-Agent-IO");
            thread.setDaemon(true);
            return thread;
        });
    }

    public synchronized void start(MinecraftServer currentServer) {
        start(currentServer, null);
    }

    public synchronized void start(
            MinecraftServer currentServer,
            MineAstrLocalAgentServer.Endpoint localEndpoint) {
        this.server = currentServer;
        this.stopping = false;
        this.lastError = "";
        this.lastAgentStatus = new JsonObject();
        this.serverAwareness = new JsonObject();
        this.nextServerAwarenessAtMs = 0L;
        this.lastServerUnembedAtMs = 0L;
        synchronized (this) {
            socialEvents.clear();
            authorityOperations.clear();
            farmScopes.clear();
            socialEventSequence = 0L;
        }
        this.controlPort.set(0);
        this.previousAgentUsername = this.preferredAgentUsername;
        this.preferredAgentUsername = resolveAgentUsername(MineAstrConfig.BOT_DISPLAY_NAME.get());
        this.localCompanionMode = !currentServer.isDedicatedServer() && localEndpoint != null;
        this.minecraftHost = localCompanionMode ? localEndpoint.host() : MineAstrConfig.AGENT_SERVER_HOST.get();
        this.minecraftPort = localCompanionMode ? localEndpoint.port() : MineAstrConfig.AGENT_SERVER_PORT.getAsInt();
        this.localFocusPlayer = localCompanionMode ? localEndpoint.focusPlayer() : "";
        if (!currentServer.isDedicatedServer() && !localCompanionMode) {
            disable("单人世界未创建安全的环回 Agent 入口。");
            return;
        }
        if (!enabled()) {
            state.set(State.DISABLED);
            return;
        }
        baritoneSelected = "baritone".equals(System.getenv("MINEASTR_EXECUTION_BACKEND"));
        if (baritoneSelected) {
            try {
                if (!localCompanionMode || currentServer.isPublished())
                    throw new IllegalStateException("Baritone 当前仅支持授权的私有单人测试入口");
                UUID uuid = UUID.fromString(System.getenv("MINEASTR_BARITONE_BOT_UUID"));
                if (currentServer.getSingleplayerProfile().getName().equalsIgnoreCase(preferredAgentUsername))
                    throw new IllegalStateException("Baritone 不得接管存档主人");
                baritoneBackend = new MineAstrBaritoneBackend(currentServer, uuid, preferredAgentUsername, survivalStations);
                state.set(State.STARTING);
                startedAtMs = System.currentTimeMillis();
                MineAstr.LOGGER.info("MineAstr Baritone backend awaiting configured Bot client: {} at {}:{}", preferredAgentUsername, minecraftHost, minecraftPort);
            } catch (RuntimeException exc) { fail(safeMessage(exc)); }
            return;
        }
        if (process != null && process.isAlive()) return;
        if (ioExecutor == null || ioExecutor.isShutdown()) ioExecutor = newIoExecutor();
        restartCount.set(0);
        state.set(State.STARTING);
        CompletableFuture.runAsync(this::startProcess, ioExecutor);
    }

    private void startProcess() {
        try {
            MinecraftServer activeServer = server;
            ExecutorService executor = ioExecutor;
            if (stopping || activeServer == null || executor == null || executor.isShutdown()) return;
            Path runtime = prepareRuntime();
            Path executable = resolveNodeExecutable();
            nodeVersion = validateNode(executable);
            token = UUID.randomUUID().toString() + UUID.randomUUID();
            Path dataDir = activeServer.getWorldPath(net.minecraft.world.level.storage.LevelResource.ROOT)
                    .resolve("data").resolve("mineastr").resolve("agent").toAbsolutePath().normalize();
            Files.createDirectories(dataDir);
            ProcessBuilder builder = new ProcessBuilder(executable.toString(), runtime.resolve("index.js").toString());
            builder.directory(runtime.toFile());
            builder.redirectErrorStream(true);
            Map<String, String> environment = builder.environment();
            environment.put("MINEASTR_AGENT_TOKEN", token);
            environment.put("MINEASTR_SERVER_AUTHORITY", "true");
            // The two switches must agree or nothing happens: the mod config
            // decides whether pushes are sent, this variable decides whether the
            // Agent builds and exposes the rich snapshot at all.
            environment.put("MINEASTR_RICH_OBSERVATION",
                    MineAstrConfig.AGENT_RICH_OBSERVATION_ENABLED.getAsBoolean() ? "1" : "0");
            environment.put("MINEASTR_AGENT_DATA_DIR", dataDir.toString());
            environment.put("MINEASTR_MC_HOST", minecraftHost);
            environment.put("MINEASTR_MC_PORT", Integer.toString(minecraftPort));
            environment.put("MINEASTR_MC_VERSION", SharedConstants.getCurrentVersion().getName());
            environment.put("MINEASTR_AGENT_USERNAME", preferredAgentUsername);
            environment.put("MINEASTR_AGENT_AUTH", localCompanionMode
                    ? "offline" : MineAstrConfig.AGENT_ACCOUNT_MODE.get().toLowerCase(Locale.ROOT));
            environment.put("MINEASTR_AGENT_SESSION_POLICY", localCompanionMode
                    ? "players_online" : MineAstrConfig.AGENT_SESSION_POLICY.get().toLowerCase(Locale.ROOT));
            environment.put("MINEASTR_AGENT_IDLE_DISCONNECT_SECONDS",
                    Integer.toString(MineAstrConfig.AGENT_IDLE_DISCONNECT_SECONDS.getAsInt()));
            environment.put("MINEASTR_COMPANION_ENABLED", Boolean.toString(companionEnabled()));
            environment.put("MINEASTR_LOCAL_COMPANION", Boolean.toString(localCompanionMode));
            if (localCompanionMode && !localFocusPlayer.isBlank()) {
                environment.put("MINEASTR_LOCAL_FOCUS_PLAYER", localFocusPlayer);
            }
            environment.put("MINEASTR_COMPANION_LINGER_SECONDS",
                    Integer.toString(MineAstrConfig.AGENT_COMPANION_LINGER_SECONDS.getAsInt()));
            environment.put("MINEASTR_HUMAN_BEHAVIOR_ENABLED",
                    Boolean.toString(MineAstrConfig.AGENT_HUMAN_BEHAVIOR_ENABLED.getAsBoolean()));
            environment.put("MINEASTR_HUMAN_BEHAVIOR_INTENSITY",
                    Integer.toString(MineAstrConfig.AGENT_HUMAN_BEHAVIOR_INTENSITY.getAsInt()));
            environment.put("MINEASTR_SOCIAL_DISTANCE",
                    Integer.toString(MineAstrConfig.AGENT_SOCIAL_DISTANCE.getAsInt()));
            environment.put("MINEASTR_NAV_ALLOW_DIGGING",
                    Boolean.toString(MineAstrConfig.AGENT_NAVIGATION_ALLOW_DIGGING.getAsBoolean()));
            environment.put("MINEASTR_NAV_ALLOW_PLACING",
                    Boolean.toString(MineAstrConfig.AGENT_NAVIGATION_ALLOW_PLACING.getAsBoolean()));
            environment.put("MINEASTR_NAV_DIG_COST",
                    Integer.toString(MineAstrConfig.AGENT_NAVIGATION_DIG_COST.getAsInt()));
            environment.put("MINEASTR_NAV_STRUCTURE_BREAK_COST",
                    Integer.toString(MineAstrConfig.AGENT_NAVIGATION_STRUCTURE_BREAK_COST.getAsInt()));
            environment.put("MINEASTR_NAV_PLACE_COST",
                    Integer.toString(MineAstrConfig.AGENT_NAVIGATION_PLACE_COST.getAsInt()));
            environment.put("MINEASTR_NAV_LIQUID_COST",
                    Integer.toString(MineAstrConfig.AGENT_NAVIGATION_LIQUID_COST.getAsInt()));
            environment.put("MINEASTR_COMBAT_ENABLED",
                    Boolean.toString(MineAstrConfig.AGENT_COMBAT_ENABLED.getAsBoolean()));
            environment.put("MINEASTR_COMBAT_RADIUS",
                    Integer.toString(MineAstrConfig.AGENT_COMBAT_RADIUS.getAsInt()));
            environment.put("MINEASTR_COMBAT_MIN_HEALTH",
                    Integer.toString(MineAstrConfig.AGENT_COMBAT_MIN_HEALTH.getAsInt()));
            environment.put("MINEASTR_COMBAT_ATTACK_COOLDOWN_MS",
                    Integer.toString(MineAstrConfig.AGENT_COMBAT_ATTACK_COOLDOWN_MS.getAsInt()));
            environment.put("MINEASTR_NAV_CACHE_MAX_CHUNKS",
                    Integer.toString(MineAstrConfig.AGENT_NAVIGATION_CACHE_MAX_CHUNKS.getAsInt()));
            environment.put("MINEASTR_ROADWEAVER_ROUTING_ENABLED",
                    Boolean.toString(MineAstrConfig.AGENT_ROADWEAVER_ROUTING_ENABLED.getAsBoolean()));
            environment.put("MINEASTR_RESUME_INTERRUPTED_NAVIGATION",
                    Boolean.toString(MineAstrConfig.AGENT_RESUME_INTERRUPTED_NAVIGATION.getAsBoolean()));
            if (localCompanionMode) environment.remove("MINEASTR_AGENT_JOIN_COMMANDS");
            if (!localCompanionMode && !MineAstrConfig.AGENT_JOIN_COMMANDS.get().isEmpty()) {
                environment.put("MINEASTR_AGENT_JOIN_COMMANDS", String.join(
                        "\n", MineAstrConfig.AGENT_JOIN_COMMANDS.get().stream().limit(5).toList()));
            }
            environment.put("MINEASTR_AGENT_JOIN_COMMAND_DELAY_MS",
                    Integer.toString(MineAstrConfig.AGENT_JOIN_COMMAND_DELAY_MS.getAsInt()));
            environment.put("MINEASTR_AGENT_JOIN_COMMAND_SETTLE_MS",
                    Integer.toString(MineAstrConfig.AGENT_JOIN_COMMAND_SETTLE_MS.getAsInt()));
            environment.put("MINEASTR_FORBIDDEN_REGIONS", String.join("\n", MineAstrConfig.AGENT_FORBIDDEN_REGIONS.get()));
            if (!localCompanionMode && MineAstrConfig.AGENT_PROXY_PROTOCOL.getAsBoolean()
                    && isLoopbackHost(minecraftHost)) {
                environment.put("MINEASTR_PROXY_PROTOCOL", "true");
            }
            if (MineAstrConfig.AGENT_NEOFORGE_COMPATIBILITY.getAsBoolean()
                    && isLoopbackHost(minecraftHost)) {
                NeoForgeManifest manifest = buildNeoForgeManifest();
                environment.put("MINEASTR_NEOFORGE_QUERY_B64", manifest.encodedQuery());
                environment.put("MINEASTR_NEOFORGE_COMPONENT_COUNT", Integer.toString(manifest.componentCount()));
                neoForgeComponentCount = manifest.componentCount();
            } else {
                neoForgeComponentCount = 0;
            }
            if (stopping || server != activeServer) return;
            Process started = builder.start();
            synchronized (this) {
                if (stopping || server != activeServer) {
                    started.destroyForcibly();
                    return;
                }
                process = started;
                startedAtMs = System.currentTimeMillis();
                state.set(State.WAITING_FOR_CONTROL);
                executor.execute(() -> readOutput(started));
                started.onExit().thenAcceptAsync(this::onProcessExit, executor);
            }
        } catch (Exception exc) {
            if (!stopping) fail("Agent 启动失败：" + safeMessage(exc));
        }
    }

    private Path prepareRuntime() throws IOException {
        String resourceHash;
        try (InputStream raw = MineAstrAgentManager.class.getResourceAsStream(RUNTIME_RESOURCE)) {
            if (raw == null) throw new IOException("JAR 中缺少内嵌 Agent runtime.zip");
            resourceHash = sha256(raw);
        }
        Path root = FMLPaths.GAMEDIR.get().resolve("config").resolve("mineastr")
                .resolve("agent-runtime").resolve(MineAstr.MOD_VERSION + "-" + resourceHash.substring(0, 12))
                .toAbsolutePath().normalize();
        Path marker = root.resolve(".complete");
        if (Files.isRegularFile(marker) && Files.isRegularFile(root.resolve("index.js"))) return root;
        Path temporary = root.resolveSibling(root.getFileName() + ".tmp-" + UUID.randomUUID());
        Files.createDirectories(temporary);
        try (InputStream raw = MineAstrAgentManager.class.getResourceAsStream(RUNTIME_RESOURCE)) {
            if (raw == null) throw new IOException("JAR 中缺少内嵌 Agent runtime.zip");
            unzip(raw, temporary);
        } catch (Exception exc) {
            deleteTree(temporary);
            throw exc;
        }
        Files.writeString(temporary.resolve(".complete"), resourceHash, StandardCharsets.UTF_8);
        Files.createDirectories(root.getParent());
        if (!Files.exists(root)) {
            Files.move(temporary, root, StandardCopyOption.ATOMIC_MOVE);
        } else {
            deleteTree(temporary);
        }
        return root;
    }

    private Path resolveNodeExecutable() throws Exception {
        String configured = MineAstrConfig.AGENT_NODE_EXECUTABLE.get().strip();
        Path candidate = Path.of(configured);
        try {
            validateNode(candidate);
            return candidate;
        } catch (Exception configuredFailure) {
            if (!MineAstrConfig.AGENT_AUTO_DOWNLOAD_NODE.getAsBoolean()) {
                throw new IOException("未找到 Node.js 22+：" + configured
                        + "。请安装 Node、设置 agentNodeExecutable，或显式启用 agentAutoDownloadNode。", configuredFailure);
            }
        }
        return downloadNode();
    }

    private String validateNode(Path executable) throws Exception {
        Process validation = new ProcessBuilder(executable.toString(), "--version").redirectErrorStream(true).start();
        String output;
        try (InputStream stream = validation.getInputStream()) {
            output = new String(stream.readNBytes(128), StandardCharsets.UTF_8).strip();
        }
        if (!validation.waitFor(5, TimeUnit.SECONDS)) {
            validation.destroyForcibly();
            throw new IOException("Node 版本检查超时");
        }
        if (validation.exitValue() != 0 || !output.matches("v\\d+(?:\\.\\d+){1,2}.*")) {
            throw new IOException("无法识别 Node 版本：" + output);
        }
        int major = Integer.parseInt(output.substring(1, output.indexOf('.')));
        if (major < MIN_NODE_MAJOR) throw new IOException("MineAstr Agent 要求 Node.js 22+，当前为 " + output);
        return output;
    }

    private Path downloadNode() throws Exception {
        String platform = platformKey();
        NodeArtifact artifact = NODE_ARTIFACTS.get(platform);
        if (artifact == null) throw new IOException("自动下载不支持当前平台：" + platform);
        Path nodeRoot = FMLPaths.GAMEDIR.get().resolve("config").resolve("mineastr")
                .resolve("node").resolve(NODE_VERSION + "-" + platform).toAbsolutePath().normalize();
        Path executable = nodeRoot.resolve(artifact.executablePath);
        if (Files.isRegularFile(executable)) {
            validateNode(executable);
            return executable;
        }
        Files.createDirectories(nodeRoot.getParent());
        Path archive = Files.createTempFile(nodeRoot.getParent(), "node-", ".download");
        try {
            HttpRequest request = HttpRequest.newBuilder(URI.create(artifact.url))
                    .timeout(Duration.ofMinutes(3)).GET().build();
            HttpResponse<Path> response = client.send(request, HttpResponse.BodyHandlers.ofFile(archive));
            if (response.statusCode() != 200) throw new IOException("Node 下载返回 HTTP " + response.statusCode());
            String actualHash = sha256(archive);
            if (!artifact.sha256.equals(actualHash)) throw new IOException("Node 下载文件 SHA-256 不匹配");
            Path temporary = nodeRoot.resolveSibling(nodeRoot.getFileName() + ".tmp-" + UUID.randomUUID());
            Files.createDirectories(temporary);
            if ("zip".equals(artifact.format)) {
                try (InputStream input = Files.newInputStream(archive)) {
                    unzipStrippingFirstDirectory(input, temporary);
                }
            } else {
                try (InputStream input = new GZIPInputStream(new BufferedInputStream(Files.newInputStream(archive)))) {
                    untarStrippingFirstDirectory(input, temporary);
                }
            }
            if (!Files.exists(nodeRoot)) Files.move(temporary, nodeRoot, StandardCopyOption.ATOMIC_MOVE);
            else deleteTree(temporary);
            executable.toFile().setExecutable(true, true);
            validateNode(executable);
            return executable;
        } finally {
            Files.deleteIfExists(archive);
        }
    }

    private void readOutput(Process activeProcess) {
        try (BufferedReader reader = new BufferedReader(new InputStreamReader(activeProcess.getInputStream(), StandardCharsets.UTF_8))) {
            String line;
            while ((line = reader.readLine()) != null) {
                String safeLine = line.length() > 2000 ? line.substring(0, 2000) : line;
                try {
                    if (line.length() > 65_536) {
                        MineAstr.LOGGER.warn("MineAstr Agent 输出事件超过 64KiB，已拒绝解析。前缀={}", safeLogText(safeLine));
                        continue;
                    }
                    JsonObject payload = JsonParser.parseString(line).getAsJsonObject();
                    String type = payload.has("type") ? payload.get("type").getAsString() : "";
                    if ("ready".equals(type) && payload.has("port")) {
                        controlPort.set(payload.get("port").getAsInt());
                        state.set(State.RUNNING);
                        MineAstr.LOGGER.info("MineAstr Agent 控制端已就绪：127.0.0.1:{}", controlPort.get());
                        syncSessionPresence();
                    } else if ("bot_error".equals(type) || "bot_incompatible".equals(type)
                            || "uncaught_exception".equals(type)) {
                        lastError = payload.has("error") ? payload.get("error").getAsString() : type;
                        MineAstr.LOGGER.warn("MineAstr Agent：{}", lastError);
                    } else if ("bot_offline".equals(type) && payload.has("session_exit")
                            && payload.get("session_exit").isJsonObject()) {
                        JsonObject exit = payload.getAsJsonObject("session_exit");
                        String code = exit.has("code") ? exit.get("code").getAsString() : "unknown";
                        boolean expected = exit.has("expected") && exit.get("expected").getAsBoolean();
                        String detail = exit.has("detail") ? safeLogText(exit.get("detail").getAsString()) : "";
                        MineAstr.LOGGER.info("MineAstr Agent 游戏会话结束：code={} expected={} detail={}",
                                code, expected, detail);
                    } else if ("bot_death".equals(type)) {
                        MineAstr.LOGGER.warn("MineAstr Agent 在游戏中死亡；寻路任务将由生命保护安全中止。");
                    } else if ("navigation_watchdog_triggered".equals(type)) {
                        JsonObject diagnostics = payload.has("diagnostics")
                                && payload.get("diagnostics").isJsonObject()
                                ? payload.getAsJsonObject("diagnostics") : null;
                        String pathUpdate = diagnostics != null && diagnostics.has("last_path_update")
                                && diagnostics.get("last_path_update").isJsonObject()
                                ? safeLogText(diagnostics.getAsJsonObject("last_path_update").toString()) : "none";
                        String serverAuthority = diagnostics != null && diagnostics.has("server_authority")
                                && diagnostics.get("server_authority").isJsonObject()
                                ? safeLogText(diagnostics.getAsJsonObject("server_authority").toString()) : "none";
                        MineAstr.LOGGER.warn(
                                "MineAstr Agent 寻路看门狗触发：attempt={} code={} position={} moving={} mining={} building={} interacting={} reset={} path={} server={}",
                                sanitizeAudit(jsonString(payload, "attempt", "?")),
                                sanitizeAudit(jsonString(payload, "code", "unknown")),
                                safeLogText(payload.has("position") ? payload.get("position").toString() : "unknown"),
                                jsonString(diagnostics, "moving", "false"),
                                jsonString(diagnostics, "mining", "false"),
                                jsonString(diagnostics, "building", "false"),
                                jsonString(diagnostics, "interacting", "false"),
                                safeLogText(jsonString(diagnostics, "last_path_reset", "none")),
                                pathUpdate,
                                serverAuthority);
                    } else if ("navigation_pathfinder_early_resolve".equals(type)) {
                        String pathUpdate = payload.has("path_update")
                                && payload.get("path_update").isJsonObject()
                                ? safeLogText(payload.getAsJsonObject("path_update").toString()) : "none";
                        MineAstr.LOGGER.info(
                                "MineAstr Agent 局部寻路提前返回但尚未到达，继续等待区块与路径更新：attempt={} elapsed_ms={} position={} path={}",
                                sanitizeAudit(jsonString(payload, "attempt", "?")),
                                sanitizeAudit(jsonString(payload, "elapsed_ms", "?")),
                                safeLogText(payload.has("position") ? payload.get("position").toString() : "unknown"),
                                pathUpdate);
                    } else if ("navigation_pathfinder_incomplete_plan".equals(type)) {
                        String pathUpdate = payload.has("path_update")
                                && payload.get("path_update").isJsonObject()
                                ? safeLogText(payload.getAsJsonObject("path_update").toString()) : "none";
                        MineAstr.LOGGER.info(
                                "MineAstr Agent 局部规划尚不完整，保留最佳路径等待区块更新：attempt={} reason={} elapsed_ms={} position={} path={}",
                                sanitizeAudit(jsonString(payload, "attempt", "?")),
                                sanitizeAudit(jsonString(payload, "reason", "unknown")),
                                sanitizeAudit(jsonString(payload, "elapsed_ms", "?")),
                                safeLogText(payload.has("position") ? payload.get("position").toString() : "unknown"),
                                pathUpdate);
                    } else if ("navigation_physical_unstuck".equals(type)) {
                        MineAstr.LOGGER.info(
                                "MineAstr Agent 物理脱困：attempt={} strategy={} moved={} target={} position={}",
                                sanitizeAudit(jsonString(payload, "attempt", "?")),
                                sanitizeAudit(jsonString(payload, "strategy", "unknown")),
                                sanitizeAudit(jsonString(payload, "moved_distance", "0")),
                                safeLogText(payload.has("target") ? payload.get("target").toString() : "unknown"),
                                safeLogText(payload.has("position") ? payload.get("position").toString() : "unknown"));
                    } else if ("navigation_openable_activated".equals(type)) {
                        MineAstr.LOGGER.info("MineAstr Agent 已主动打开通路方块：block={} position={}",
                                sanitizeAudit(jsonString(payload, "block", "unknown")),
                                safeLogText(payload.has("position") ? payload.get("position").toString() : "unknown"));
                    } else if ("navigation_openable_unchanged".equals(type)) {
                        MineAstr.LOGGER.warn("MineAstr Agent 无法确认通路方块已打开：block={} position={}",
                                sanitizeAudit(jsonString(payload, "block", "unknown")),
                                safeLogText(payload.has("position") ? payload.get("position").toString() : "unknown"));
                    } else if ("navigation_server_unembed_requested".equals(type)) {
                        scheduleServerUnembed(payload.deepCopy());
                    } else if ("navigation_route_planned".equals(type)
                            || "navigation_global_replanned".equals(type)) {
                        MineAstr.LOGGER.info("MineAstr Agent 全局路线：backend={} points={} reroutes={}",
                                sanitizeAudit(jsonString(payload, "backend", "unknown")),
                                sanitizeAudit(jsonString(payload, "route_points", "0")),
                                sanitizeAudit(jsonString(payload, "global_reroutes", "0")));
                    } else if ("navigation_road_segment_invalid".equals(type)) {
                        MineAstr.LOGGER.warn("MineAstr Agent RoadWeaver 路段不可通：point={} fallback={} reroutes={}",
                                safeLogText(payload.has("point") ? payload.get("point").toString() : "unknown"),
                                sanitizeAudit(jsonString(payload, "fallback_backend", "unknown")),
                                sanitizeAudit(jsonString(payload, "global_reroutes", "0")));
                    } else if ("combat_started".equals(type) && payload.has("target")
                            && payload.get("target").isJsonObject()) {
                        JsonObject target = payload.getAsJsonObject("target");
                        MineAstr.LOGGER.info("MineAstr Agent 开始自主防卫：target={} id={} distance={}",
                                sanitizeAudit(jsonString(target, "name", "unknown")),
                                sanitizeAudit(jsonString(target, "id", "?")),
                                sanitizeAudit(jsonString(payload, "distance", "?")));
                    } else if ("combat_error".equals(type)) {
                        MineAstr.LOGGER.warn("MineAstr Agent 自主防卫失败：{}",
                                safeLogText(jsonString(payload, "error", "unknown")));
                    } else if ("autonomous_retreat".equals(type)) {
                        MineAstr.LOGGER.warn("MineAstr Agent 自主撤退：threat={} reason={} target={}",
                                sanitizeAudit(jsonString(payload, "threat", "unknown")),
                                sanitizeAudit(jsonString(payload, "reason", "threat")),
                                safeLogText(payload.has("target") ? payload.get("target").toString() : "unknown"));
                    } else if ("task_started".equals(type) && payload.has("task")
                            && payload.get("task").isJsonObject()) {
                        JsonObject task = payload.getAsJsonObject("task");
                        MineAstr.LOGGER.info("MineAstr Agent 任务开始：id={} type={}",
                                sanitizeAudit(jsonString(task, "task_id", "unknown")),
                                sanitizeAudit(jsonString(task, "task_type", "unknown")));
                    } else if ("task_finished".equals(type) && payload.has("task")
                            && payload.get("task").isJsonObject()) {
                        JsonObject task = payload.getAsJsonObject("task");
                        MineAstr.LOGGER.info("MineAstr Agent 任务结束：id={} type={} state={} detail={}",
                                sanitizeAudit(jsonString(task, "task_id", "unknown")),
                                sanitizeAudit(jsonString(task, "task_type", "unknown")),
                                sanitizeAudit(jsonString(task, "state", "unknown")),
                                safeLogText(jsonString(task, "message", "")));
                    } else if (("task_resumed".equals(type) || "task_suspended".equals(type))
                            && payload.has("task") && payload.get("task").isJsonObject()) {
                        JsonObject task = payload.getAsJsonObject("task");
                        MineAstr.LOGGER.info("MineAstr Agent 任务{}: id={} type={} checkpoint={}",
                                "task_resumed".equals(type) ? "已恢复" : "已挂起",
                                sanitizeAudit(jsonString(task, "task_id", "unknown")),
                                sanitizeAudit(jsonString(task, "task_type", "unknown")),
                                safeLogText(payload.has("checkpoint") ? payload.get("checkpoint").toString() : "none"));
                    } else if ("bot_idle_disconnect".equals(type)) {
                        String lastTask = "none";
                        if (payload.has("last_task") && payload.get("last_task").isJsonObject()) {
                            JsonObject task = payload.getAsJsonObject("last_task");
                            lastTask = sanitizeAudit(jsonString(task, "task_id", "unknown")) + "/"
                                    + sanitizeAudit(jsonString(task, "state", "unknown"));
                        }
                        MineAstr.LOGGER.info("MineAstr Agent 闲置断开已触发：idle_seconds={} last_task={}",
                                payload.has("idle_seconds") ? payload.get("idle_seconds").getAsInt() : -1,
                                lastTask);
                    } else if ("survival_sight_recheck".equals(type)) {
                        MineAstr.LOGGER.info("MineAstr survival_sight_recheck seen={} elapsed_ms={} position={}",
                                payload.get("seen"), payload.get("elapsed_ms"), payload.get("position"));
                    } else if (type.startsWith("survival_exit_") || type.startsWith("survival_tread_")
                            || type.startsWith("survival_route_")
                            || "survival_descent_turned".equals(type)
                            || "survival_descent_abandoned".equals(type)
                            || "survival_descent_tread_repair".equals(type)
                            || "survival_mine_step".equals(type)) {
                        // Round 61 spent 6 s inside the return walker and then
                        // reported a bare "来路已改变"; every survival_* event
                        // was dropped into debug logging, so the log could not
                        // say which tread failed or why. Return failures are
                        // now visible at INFO with the tread and the clause.
                        MineAstr.LOGGER.warn(
                                "MineAstr Agent 回程台阶事件：event={} route={} tread={} clause={} remaining={} position={}",
                                sanitizeAudit(type),
                                sanitizeAudit(jsonString(payload, "route", "stair_exit")),
                                safeLogText(payload.has("tread") && !payload.get("tread").isJsonNull()
                                        ? payload.get("tread").toString() : "none"),
                                sanitizeAudit(jsonString(payload, "clause", "none")),
                                sanitizeAudit(jsonString(payload, "remaining", "?")),
                                safeLogText(payload.has("position") ? payload.get("position").toString() : "unknown"));
                    } else {
                        MineAstr.LOGGER.debug("MineAstr Agent：{}", safeLine);
                    }
                } catch (RuntimeException ignored) {
                    if (state.get() == State.STARTING || state.get() == State.WAITING_FOR_CONTROL) {
                        MineAstr.LOGGER.warn("MineAstr Agent 启动输出：{}", safeLogText(safeLine));
                    } else {
                        MineAstr.LOGGER.debug("MineAstr Agent 输出：{}", safeLine.replaceAll("[\\r\\n]", " "));
                    }
                }
            }
        } catch (IOException exc) {
            if (!stopping) MineAstr.LOGGER.debug("MineAstr Agent 输出流已关闭：{}", safeMessage(exc));
        }
    }

    private void onProcessExit(Process exited) {
        if (process != exited) return;
        process = null;
        controlPort.set(0);
        if (stopping) {
            state.set(State.STOPPED);
            return;
        }
        int exitCode = exited.exitValue();
        fail("Agent 进程意外退出，代码 " + exitCode);
        if (System.currentTimeMillis() - startedAtMs >= 60_000L) restartCount.set(0);
        if (restartCount.incrementAndGet() <= 3 && server != null && enabled()) {
            try {
                TimeUnit.SECONDS.sleep(5L * restartCount.get());
            } catch (InterruptedException interrupted) {
                Thread.currentThread().interrupt();
                return;
            }
            if (!stopping) startProcess();
        } else if (restartCount.get() > 3) {
            lastError += "；连续重启超过上限，已熔断至下次服务端重启。";
        }
    }

    public JsonObject status() {
        JsonObject result = new JsonObject();
        result.addProperty("ok", true);
        result.addProperty("enabled", enabled());
        result.addProperty("singleplayer_companion", localCompanionMode);
        result.addProperty("state", state.get().name().toLowerCase(Locale.ROOT));
        result.addProperty("node_version", nodeVersion);
        result.addProperty("control_ready", baritoneSelected ? baritoneBackend != null && baritoneBackend.ready() : controlPort.get() > 0);
        result.addProperty("execution_backend", baritoneSelected ? "baritone" : "mineflayer");
        result.addProperty("started_at_ms", startedAtMs);
        result.addProperty("restart_count", restartCount.get());
        result.addProperty("neoforge_compatibility_enabled", MineAstrConfig.AGENT_NEOFORGE_COMPATIBILITY.getAsBoolean());
        result.addProperty("neoforge_manifest_components", neoForgeComponentCount);
        result.addProperty("proxy_protocol_enabled", !localCompanionMode
                && MineAstrConfig.AGENT_PROXY_PROTOCOL.getAsBoolean() && isLoopbackHost(minecraftHost));
        result.addProperty("session_policy", localCompanionMode ? "players_online" : MineAstrConfig.AGENT_SESSION_POLICY.get());
        result.addProperty("human_player_count", humanPlayerCount.get());
        result.addProperty("idle_disconnect_seconds", MineAstrConfig.AGENT_IDLE_DISCONNECT_SECONDS.getAsInt());
        result.addProperty("companion_enabled", companionEnabled());
        result.addProperty("companion_linger_seconds", MineAstrConfig.AGENT_COMPANION_LINGER_SECONDS.getAsInt());
        result.addProperty("preferred_username", preferredAgentUsername);
        result.add("server_side_awareness", serverAwareness.deepCopy());
        JsonObject joinCommands = new JsonObject();
        joinCommands.addProperty("configured_count", Math.min(5, MineAstrConfig.AGENT_JOIN_COMMANDS.get().size()));
        joinCommands.addProperty("command_delay_ms", MineAstrConfig.AGENT_JOIN_COMMAND_DELAY_MS.getAsInt());
        joinCommands.addProperty("settle_delay_ms", MineAstrConfig.AGENT_JOIN_COMMAND_SETTLE_MS.getAsInt());
        result.add("join_command_config", joinCommands);
        JsonObject navigation = new JsonObject();
        navigation.addProperty("allow_digging", MineAstrConfig.AGENT_NAVIGATION_ALLOW_DIGGING.getAsBoolean());
        navigation.addProperty("allow_placing", MineAstrConfig.AGENT_NAVIGATION_ALLOW_PLACING.getAsBoolean());
        navigation.addProperty("dig_cost", MineAstrConfig.AGENT_NAVIGATION_DIG_COST.getAsInt());
        navigation.addProperty("structure_break_cost",
                MineAstrConfig.AGENT_NAVIGATION_STRUCTURE_BREAK_COST.getAsInt());
        navigation.addProperty("place_cost", MineAstrConfig.AGENT_NAVIGATION_PLACE_COST.getAsInt());
        navigation.addProperty("liquid_cost", MineAstrConfig.AGENT_NAVIGATION_LIQUID_COST.getAsInt());
        navigation.addProperty("cache_max_chunks", MineAstrConfig.AGENT_NAVIGATION_CACHE_MAX_CHUNKS.getAsInt());
        navigation.addProperty("roadweaver_routing_enabled",
                MineAstrConfig.AGENT_ROADWEAVER_ROUTING_ENABLED.getAsBoolean());
        navigation.addProperty("resume_interrupted_navigation",
                MineAstrConfig.AGENT_RESUME_INTERRUPTED_NAVIGATION.getAsBoolean());
        result.add("navigation_config", navigation);
        JsonObject combat = new JsonObject();
        combat.addProperty("enabled", MineAstrConfig.AGENT_COMBAT_ENABLED.getAsBoolean());
        combat.addProperty("radius", MineAstrConfig.AGENT_COMBAT_RADIUS.getAsInt());
        combat.addProperty("minimum_health", MineAstrConfig.AGENT_COMBAT_MIN_HEALTH.getAsInt());
        combat.addProperty("attack_cooldown_ms", MineAstrConfig.AGENT_COMBAT_ATTACK_COOLDOWN_MS.getAsInt());
        result.add("combat_config", combat);
        JsonObject survival = new JsonObject();
        survival.addProperty("server_side_enabled", MineAstrConfig.AGENT_SERVER_SIDE_SURVIVAL_ENABLED.getAsBoolean());
        survival.addProperty("auto_eat_food_threshold", MineAstrConfig.AGENT_AUTO_EAT_FOOD_THRESHOLD.getAsInt());
        survival.addProperty("emergency_hunting_enabled", MineAstrConfig.AGENT_EMERGENCY_HUNTING_ENABLED.getAsBoolean());
        survival.addProperty("hunting_food_threshold", MineAstrConfig.AGENT_HUNTING_FOOD_THRESHOLD.getAsInt());
        result.add("survival_config", survival);
        Process current = process;
        if (current != null) result.addProperty("pid", current.pid());
        if (!lastError.isBlank()) result.addProperty("last_error", lastError);
        if (lastAgentStatus != null && !lastAgentStatus.isEmpty()) result.add("agent", lastAgentStatus.deepCopy());
        result.addProperty("renderer_configured", !MineAstrConfig.AGENT_CLIENT_INSTANCE_PATH.get().isBlank());
        result.addProperty("renderer_min_free_memory_mb", MineAstrConfig.AGENT_RENDERER_MIN_FREE_MEMORY_MB.getAsInt());
        JsonObject rendererGate = new JsonObject();
        long freeMemoryMb = freePhysicalMemoryMb();
        double averageMspt = averageMspt();
        boolean pathReady = rendererInstanceReady();
        boolean memoryReady = freeMemoryMb < 0
                || freeMemoryMb >= MineAstrConfig.AGENT_RENDERER_MIN_FREE_MEMORY_MB.getAsInt();
        boolean tickReady = averageMspt < 0 || averageMspt < 47.5;
        rendererGate.addProperty("eligible", pathReady && memoryReady && tickReady);
        rendererGate.addProperty("instance_ready", pathReady);
        rendererGate.addProperty("free_physical_memory_mb", freeMemoryMb);
        rendererGate.addProperty("average_mspt", averageMspt);
        rendererGate.addProperty("memory_ready", memoryReady);
        rendererGate.addProperty("tick_ready", tickReady);
        rendererGate.addProperty("max_session_minutes", MineAstrConfig.AGENT_RENDERER_MAX_MINUTES.getAsInt());
        if (!pathReady) rendererGate.addProperty("reason", "未配置有效的独立客户端实例目录");
        else if (!memoryReady) rendererGate.addProperty("reason", "可用内存低于渲染熔断阈值");
        else if (!tickReady) rendererGate.addProperty("reason", "服务端 MSPT 接近过载阈值");
        result.add("renderer_gate", rendererGate);
        return result;
    }

    private boolean rendererInstanceReady() {
        String configured = MineAstrConfig.AGENT_CLIENT_INSTANCE_PATH.get().strip();
        if (configured.isBlank()) return false;
        try {
            Path path = Path.of(configured).toAbsolutePath().normalize();
            return Files.isDirectory(path) && Files.isDirectory(path.resolve("mods"));
        } catch (RuntimeException exc) {
            return false;
        }
    }

    private long freePhysicalMemoryMb() {
        try {
            if (ManagementFactory.getOperatingSystemMXBean() instanceof com.sun.management.OperatingSystemMXBean bean) {
                return bean.getFreeMemorySize() / (1024L * 1024L);
            }
        } catch (RuntimeException ignored) {
        }
        return -1;
    }

    private double averageMspt() {
        MinecraftServer current = server;
        if (current == null) return -1;
        try {
            return Math.round((current.getAverageTickTimeNanos() / 1_000_000.0) * 100.0) / 100.0;
        } catch (RuntimeException ignored) {
            return -1;
        }
    }

    public CompletableFuture<JsonObject> request(String endpoint, JsonObject body, Duration timeout) {
        if (!endpoint.matches("/(?:status|observe|task|cancel|waypoints|session|companion|events|observation)")) {
            return CompletableFuture.failedFuture(new IllegalArgumentException("不支持的 Agent 端点"));
        }
        if (baritoneSelected) {
            MineAstrBaritoneBackend backend = baritoneBackend;
            MinecraftServer current = server;
            if (backend == null || current == null)
                return CompletableFuture.failedFuture(new IllegalStateException("Baritone 未配置或未就绪"));
            JsonObject args = body == null ? new JsonObject() : body.deepCopy();
            try { validateRequest(endpoint, args); }
            catch (RuntimeException exc) { return CompletableFuture.failedFuture(exc); }
            CompletableFuture<JsonObject> answer = new CompletableFuture<>();
            current.execute(() -> {
                try {
                    if (baritoneBackend != backend || stopping) throw new IllegalStateException("Baritone 会话已结束");
                    JsonObject result = backend.request(endpoint, args);
                    if ("/status".equals(endpoint) || "/observe".equals(endpoint)) lastAgentStatus = result.deepCopy();
                    answer.complete(result);
                } catch (RuntimeException exc) { answer.completeExceptionally(exc); }
            });
            return answer.orTimeout(timeout.toMillis(), TimeUnit.MILLISECONDS);
        }
        int port = controlPort.get();
        if (state.get() != State.RUNNING || port <= 0) {
            return CompletableFuture.failedFuture(new IllegalStateException(lastError.isBlank() ? "Agent 尚未就绪" : lastError));
        }
        try {
            validateRequest(endpoint, body == null ? new JsonObject() : body);
        } catch (RuntimeException exc) {
            return CompletableFuture.failedFuture(exc);
        }
        if ("/task".equals(endpoint)) {
            String taskId = jsonString(body, "task_id", "auto");
            String taskType = jsonString(body, "task_type", "unknown");
            String requester = jsonString(body, "requester_name", jsonString(body, "requester_id", "unknown"));
            MineAstr.LOGGER.info("MineAstr Agent 任务审计：id={} type={} requester={}",
                    sanitizeAudit(taskId), sanitizeAudit(taskType), sanitizeAudit(requester));
        }
        // Task-scoped farm zones must also filter the server's scan before its
        // result cap. Carry a short server-issued reference over the vanilla
        // command channel, not the potentially large list of cuboids.
        JsonObject requestBody = body;
        String farmScope = null;
        if ("/task".equals(endpoint) && "farm_tend".equalsIgnoreCase(jsonString(body, "task_type", ""))
                && body.has("args") && body.get("args").isJsonObject()) {
            JsonObject args = body.getAsJsonObject("args");
            if (args.has("protected_regions") && !args.getAsJsonArray("protected_regions").isEmpty()) {
                requestBody = body.deepCopy();
                try {
                    farmScope = registerFarmScope(args.getAsJsonArray("protected_regions"));
                    requestBody.getAsJsonObject("args").addProperty("farm_scope", farmScope);
                } catch (IllegalStateException exc) {
                    return CompletableFuture.failedFuture(exc);
                }
            }
        }
        HttpRequest request = HttpRequest.newBuilder(URI.create("http://127.0.0.1:" + port + endpoint))
                .header("Authorization", "Bearer " + token)
                .header("Content-Type", "application/json")
                .timeout(timeout)
                .POST(HttpRequest.BodyPublishers.ofString(requestBody == null ? "{}" : requestBody.toString(), StandardCharsets.UTF_8))
                .build();
        final String issuedScope = farmScope;
        return client.sendAsync(request, HttpResponse.BodyHandlers.ofString(StandardCharsets.UTF_8))
                .thenApply(response -> {
                    if (response.body().length() > MAX_CONTROL_BODY_CHARS) throw new IllegalStateException("Agent 响应过大");
                    JsonObject parsed = JsonParser.parseString(response.body()).getAsJsonObject();
                    if (response.statusCode() >= 400) {
                        if (issuedScope != null) removeFarmScope(issuedScope);
                        String error = parsed.has("error") ? parsed.get("error").getAsString() : "HTTP " + response.statusCode();
                        throw new IllegalStateException(error);
                    }
                    if ("/status".equals(endpoint) || "/observe".equals(endpoint)) lastAgentStatus = parsed.deepCopy();
                    if (issuedScope != null && parsed.has("accepted") && !parsed.get("accepted").getAsBoolean()) {
                        removeFarmScope(issuedScope);
                    }
                    return parsed;
                });
    }

    private synchronized String registerFarmScope(JsonArray regions) {
        long now = System.currentTimeMillis();
        farmScopes.values().removeIf(scope -> scope.expiresAt() <= now);
        if (farmScopes.size() >= 128) throw new IllegalStateException("临时农务区域过多，请稍后重试");
        String key;
        do { key = UUID.randomUUID().toString().replace("-", "").substring(0, 12); }
        while (farmScopes.containsKey(key));
        farmScopes.put(key, new FarmScope(regions.deepCopy(), now + Duration.ofMinutes(30).toMillis()));
        return key;
    }

    private synchronized void removeFarmScope(String key) {
        farmScopes.remove(key);
    }

    private synchronized JsonArray scopedFarmRegions(JsonObject args) {
        if (!args.has("farm_scope")) return new JsonArray();
        String key = args.get("farm_scope").getAsString();
        FarmScope scope = farmScopes.get(key);
        if (scope == null || scope.expiresAt() <= System.currentTimeMillis()) {
            throw new IllegalStateException("农务任务临时禁区已失效，请重新提交任务");
        }
        return scope.regions();
    }

    /**
     * Fire-and-forget delivery of a rich-observation batch to the Agent.
     *
     * <p>The Agent owns the interpretation: this method only guarantees that a
     * malformed or oversized batch cannot block the server tick, and that a
     * failed delivery is logged at debug level rather than spamming the console
     * at 5 Hz.</p>
     */
    public void pushObservation(JsonObject payload) {
        if (payload == null || !MineAstrConfig.AGENT_RICH_OBSERVATION_ENABLED.getAsBoolean()) return;
        // At 5 Hz a slow or paused Agent would otherwise queue requests without
        // bound. Skipping a batch is always safe: the next one carries absolute
        // state plus the events that accumulated in between.
        if (!observationInFlight.compareAndSet(false, true)) return;
        request("/observation", payload, Duration.ofSeconds(2)).whenComplete((ignored, throwable) -> {
            observationInFlight.set(false);
            if (throwable != null && !stopping) {
                Throwable cause = throwable.getCause() == null ? throwable : throwable.getCause();
                MineAstr.LOGGER.debug("MineAstr Agent 观察推送失败：{}", safeMessage(cause));
            }
        });
    }

    public void updateHumanPlayers(List<String> names) {        humanPlayerNames = names == null ? List.of() : names.stream()
                .filter(name -> name != null && name.matches("[A-Za-z0-9_]{3,16}"))
                .filter(name -> !isAgentUsername(name))
                .distinct()
                .limit(100)
                .toList();
        humanPlayerCount.set(humanPlayerNames.size());
        syncSessionPresence();
    }

    public void recordSocialEvent(String type, String playerName) {
        if (!MineAstrConfig.AGENT_HUMAN_BEHAVIOR_ENABLED.getAsBoolean()) return;
        String actor = playerName == null ? "" : playerName.strip();
        if (!actor.matches("[A-Za-z0-9_]{3,16}") || isAgentUsername(actor)) return;
        String eventType = type == null ? "" : type.strip().toLowerCase(Locale.ROOT);
        if (!Set.of("player_chat", "player_join", "player_leave", "player_death", "player_advancement",
                "player_interact", "player_hurt").contains(eventType)) return;
        synchronized (this) {
            JsonObject event = new JsonObject();
            event.addProperty("sequence", ++socialEventSequence);
            event.addProperty("type", eventType);
            event.addProperty("actor", actor);
            event.addProperty("time_ms", System.currentTimeMillis());
            socialEvents.addLast(event);
            while (socialEvents.size() > 32) socialEvents.removeFirst();
        }
        syncSessionPresence();
    }

    public void updateBotDisplayName(String displayName) {
        String resolved = resolveAgentUsername(displayName);
        if (!resolved.equals(preferredAgentUsername)) {
            previousAgentUsername = preferredAgentUsername;
            preferredAgentUsername = resolved;
            MineAstr.LOGGER.info("MineAstr Agent 玩家名已同步为 {}，下次登录生效。", resolved);
        }
        syncSessionPresence();
    }

    public boolean isAgentUsername(String playerName) {
        return playerName != null && (playerName.equalsIgnoreCase(preferredAgentUsername)
                || (!previousAgentUsername.isBlank() && playerName.equalsIgnoreCase(previousAgentUsername)));
    }

    /**
     * Uses the authoritative server registry and inventory for data that a
     * protocol-only client cannot decode safely on a heavily modded server.
     */
    boolean permitBaritoneBreak(ServerPlayer player, BlockPos pos, BlockState state) {
        MineAstrBaritoneBackend backend = baritoneBackend;
        return backend == null || backend.permitBreak(player, pos, state);
    }

    boolean permitBaritonePickup(ServerPlayer player, net.minecraft.world.entity.item.ItemEntity entity) {
        MineAstrBaritoneBackend backend = baritoneBackend;
        return backend == null || backend.permitPickup(player, entity);
    }

    void recordBaritonePickup(ServerPlayer player, net.minecraft.world.entity.item.ItemEntity entity,
            net.minecraft.world.item.ItemStack original, net.minecraft.world.item.ItemStack remaining) {
        MineAstrBaritoneBackend backend = baritoneBackend;
        if (backend != null) backend.recordPickup(player, entity, original, remaining);
    }

    void baritoneReport(ServerPlayer player, MineAstrPayloads.BaritoneReport report) {
        MineAstrBaritoneBackend backend = baritoneBackend;
        if (backend != null) backend.report(player, report);
    }

    public void tickServerAwareness(MinecraftServer currentServer) {
        if (!enabled()) return;
        if (baritoneSelected) {
            MineAstrBaritoneBackend backend = baritoneBackend;
            if (backend != null) {
                backend.tick();
                state.set(backend.ready() ? State.RUNNING : State.STARTING);
                lastAgentStatus = backend.request("/status", new JsonObject());
            }
            return;
        }
        long now = System.currentTimeMillis();
        if (now < nextServerAwarenessAtMs) return;
        nextServerAwarenessAtMs = now + 1_000L;
        ServerPlayer player = currentServer.getPlayerList().getPlayers().stream()
                .filter(candidate -> isAgentUsername(candidate.getGameProfile().getName()))
                .findFirst().orElse(null);
        if (player == null) {
            JsonObject offline = new JsonObject();
            offline.addProperty("online", false);
            offline.addProperty("updated_at_ms", now);
            serverAwareness = offline;
            return;
        }

        JsonObject awareness = new JsonObject();
        awareness.addProperty("online", true);
        awareness.addProperty("updated_at_ms", now);
        // The Agent's command budget decays only by real server ticks. Without
        // this field it has to assume a wall-clock rate, which is what let a
        // lagging integrated server accumulate hidden spam debt and kick.
        awareness.addProperty("tick", currentServer.getTickCount());
        awareness.addProperty("health", player.getHealth());
        awareness.addProperty("food", player.getFoodData().getFoodLevel());
        awareness.add("agent_inventory", MineAstrTools.buildInventory(player, false));
        awareness.add("visible_drops", MineAstrAgentInventoryAuthority.visibleDrops(player, null));
        awareness.add("server_physics", serverPhysicsDiagnostic(player));
        awareness.addProperty("server_side_survival_enabled",
                MineAstrConfig.AGENT_SERVER_SIDE_SURVIVAL_ENABLED.getAsBoolean());
        int edibleCount = 0;
        int bestSlot = -1;
        double bestScore = Double.NEGATIVE_INFINITY;
        for (int slot = 0; slot < player.getInventory().getContainerSize(); slot++) {
            ItemStack stack = player.getInventory().getItem(slot);
            FoodProperties food = stack.get(DataComponents.FOOD);
            if (stack.isEmpty() || food == null) continue;
            edibleCount += stack.getCount();
            boolean safe = !hasHarmfulFoodEffect(food);
            double score = food.nutrition() * 4.0 + food.saturation() * 2.0 + (safe ? 100.0 : 0.0);
            if (score > bestScore) {
                bestScore = score;
                bestSlot = slot;
            }
        }
        awareness.addProperty("edible_count", edibleCount);
        int foodLevel = player.getFoodData().getFoodLevel();
        boolean hungry = foodLevel <= MineAstrConfig.AGENT_AUTO_EAT_FOOD_THRESHOLD.getAsInt()
                || player.getHealth() <= MineAstrConfig.AGENT_COMBAT_MIN_HEALTH.getAsInt();
        if (MineAstrConfig.AGENT_SERVER_SIDE_SURVIVAL_ENABLED.getAsBoolean() && hungry && bestSlot >= 0
                && now - lastServerFoodUseAtMs >= 2_000L && !player.isDeadOrDying()
                && !player.isCreative() && !player.isSpectator()) {
            ItemStack source = player.getInventory().getItem(bestSlot);
            FoodProperties food = source.get(DataComponents.FOOD);
            if (food != null && player.canEat(food.canAlwaysEat()) && (!hasHarmfulFoodEffect(food)
                    || foodLevel <= MineAstrConfig.AGENT_HUNTING_FOOD_THRESHOLD.getAsInt())) {
                String itemId = BuiltInRegistries.ITEM.getKey(source.getItem()).toString();
                ItemStack result = player.eat(player.serverLevel(), source, food);
                player.getInventory().setItem(bestSlot, result);
                player.getInventory().setChanged();
                player.containerMenu.broadcastChanges();
                lastServerFoodUseAtMs = now;
                lastServerFoodItem = itemId;
                awareness.addProperty("last_consumed_item", itemId);
                awareness.addProperty("last_consumed_at_ms", now);
                MineAstr.LOGGER.info("MineAstr Agent 服务端自主进食：item={} food_before={} health={}",
                        itemId, foodLevel, player.getHealth());
            }
        }
        if (!lastServerFoodItem.isBlank() && !awareness.has("last_consumed_item")) {
            awareness.addProperty("last_consumed_item", lastServerFoodItem);
            awareness.addProperty("last_consumed_at_ms", lastServerFoodUseAtMs);
        }

        boolean huntingNeeded = MineAstrConfig.AGENT_EMERGENCY_HUNTING_ENABLED.getAsBoolean()
                && foodLevel <= MineAstrConfig.AGENT_HUNTING_FOOD_THRESHOLD.getAsInt() && edibleCount == 0;
        awareness.addProperty("hunting_needed", huntingNeeded);
        JsonArray prey = new JsonArray();
        if (huntingNeeded) {
            AABB range = player.getBoundingBox().inflate(24.0);
            for (Animal animal : player.serverLevel().getEntitiesOfClass(Animal.class, range, candidate ->
                    !candidate.isBaby() && !(candidate instanceof TamableAnimal)
                            && !candidate.hasCustomName() && isPermittedFoodAnimal(candidate))) {
                JsonObject entry = new JsonObject();
                entry.addProperty("entity_id", animal.getId());
                entry.addProperty("type", BuiltInRegistries.ENTITY_TYPE.getKey(animal.getType()).toString());
                entry.addProperty("x", animal.getX());
                entry.addProperty("y", animal.getY());
                entry.addProperty("z", animal.getZ());
                prey.add(entry);
                if (prey.size() >= 8) break;
            }
        }
        awareness.add("permitted_prey", prey);
        awareness.add("nearby_blocks", scanNearbyBlocks(player));
        awareness.add("agent_operations", recentAuthorityOperations(now));
        serverAwareness = awareness;
        syncSessionPresence();
    }

    private MineAstrSurvival survivalStations;

    void setSurvivalStations(MineAstrSurvival survival) {
        survivalStations = survival;
    }

    private java.util.function.BiFunction<ServerPlayer, JsonObject, JsonObject> survivalCraft;

    private java.util.function.BiFunction<ServerPlayer, JsonObject, JsonObject> survivalPlace;

    void setSurvivalCraft(java.util.function.BiFunction<ServerPlayer, JsonObject, JsonObject> handler) {
        survivalCraft = handler;
    }

    void setSurvivalPlace(java.util.function.BiFunction<ServerPlayer, JsonObject, JsonObject> handler) {
        survivalPlace = handler;
    }

    public boolean canUseAuthorityCommand(ServerPlayer player) {
        return player != null && !token.isBlank() && isAgentUsername(player.getGameProfile().getName());
    }

    public int executeAuthorityCommand(ServerPlayer player, String encodedPayload, String proof) {
        if (!canUseAuthorityCommand(player)) return 0;
        if (encodedPayload == null || encodedPayload.length() > 16_384
                || proof == null || !proof.matches("[0-9a-f]{64}")) return 0;
        JsonObject operation = null;
        String operationId = "unknown";
        String taskType = "unknown";
        try {
            String expected = authorityProof(encodedPayload);
            if (!MessageDigest.isEqual(expected.getBytes(StandardCharsets.US_ASCII),
                    proof.getBytes(StandardCharsets.US_ASCII))) return 0;
            byte[] decoded = Base64.getUrlDecoder().decode(encodedPayload);
            if (decoded.length > 12_288) throw new IllegalArgumentException("服务端物品操作请求过大");
            var payload = JsonParser.parseString(new String(decoded, StandardCharsets.UTF_8));
            operation = payload.isJsonArray() ? decodeCompactAuthorityOperation(payload.getAsJsonArray()) : payload.getAsJsonObject();
            operationId = operation.has("operation_id") ? operation.get("operation_id").getAsString() : "";
            taskType = operation.has("task_type") ? operation.get("task_type").getAsString().toLowerCase(Locale.ROOT) : "";
            if (!operationId.matches("[A-Za-z0-9_.-]{8,80}")) throw new IllegalArgumentException("物品操作 ID 无效");
            if (!Set.of("container_inspect", "container_transfer", "container_deposit", "furnace_inspect",
                    "furnace_process", "furnace_collect", "inventory_inspect", "inventory_select", "item_drops",
                    "inventory_eat", "inventory_equip_best", "inventory_select_weapon",
                    "inventory_select_tool", "farm_scan", "farm_harvest", "survival_craft", "survival_place").contains(taskType)) {
                throw new IllegalArgumentException("不支持的服务端物品操作：" + taskType);
            }
            JsonObject args = operation.has("args") && operation.get("args").isJsonObject()
                    ? operation.getAsJsonObject("args") : new JsonObject();
            if (Set.of("container_inspect", "container_transfer", "container_deposit", "furnace_inspect",
                    "furnace_process", "furnace_collect", "inventory_select_tool", "farm_scan",
                    "farm_harvest").contains(taskType)) {
                int x = requiredCoordinate(args, "x");
                int y = requiredCoordinate(args, "y");
                int z = requiredCoordinate(args, "z");
                String dimension = args.has("dimension")
                        ? args.get("dimension").getAsString() : "minecraft:overworld";
                if (!dimension.equals(player.serverLevel().dimension().location().toString())) {
                    throw new IllegalStateException("目标方块与 Agent 不在同一维度");
                }
                if (insideForbiddenRegion(dimension, x, y, z)) {
                    throw new IllegalStateException("目标坐标位于 Agent 禁区内");
                }
                Vec3 center = Vec3.atCenterOf(new BlockPos(x, y, z));
                if (player.position().distanceToSqr(center) > 36.0D) {
                    throw new IllegalStateException("Agent 距离目标方块超过 6 格");
                }
            }
            JsonObject result;
            if ("survival_craft".equals(taskType)) {
                if (survivalCraft == null) throw new IllegalStateException("生存合成不可用");
                result = survivalCraft.apply(player, args);
            } else if ("survival_place".equals(taskType)) {
                if (survivalPlace == null) throw new IllegalStateException("生存放置不可用");
                result = survivalPlace.apply(player, args);
            } else {
                final String dimension = player.serverLevel().dimension().location().toString();
                final JsonArray taskRegions = Set.of("farm_scan", "farm_harvest").contains(taskType)
                        ? scopedFarmRegions(args) : new JsonArray();
                result = MineAstrAgentInventoryAuthority.execute(player, taskType, args,
                        pos -> insideForbiddenRegion(dimension, pos.getX(), pos.getY(), pos.getZ())
                                || insideTaskRegions(taskRegions, dimension, pos.getX(), pos.getY(), pos.getZ()));
            }
            recordAuthorityOperation(operationId, taskType, true, result, "");
            return 1;
        } catch (RuntimeException | GeneralSecurityException exc) {
            recordAuthorityOperation(operationId, taskType, false, null,
                    exc.getMessage() == null ? exc.getClass().getSimpleName() : exc.getMessage());
            return 0;
        }
    }

    static JsonObject decodeCompactAuthorityOperation(JsonArray wire) {
        if (wire.size() == 4 && wire.get(1).isJsonPrimitive() && wire.get(1).getAsJsonPrimitive().isString()
                && "station".equals(wire.get(1).getAsString())) {
            var args = new JsonObject();
            args.add("task_suffix", wire.get(2));
            args.add("station", wire.get(3));
            var op = new JsonObject();
            op.add("operation_id", wire.get(0));
            op.addProperty("task_type", "survival_place");
            op.add("args", args);
            return op;
        }
        if ((wire.size() == 9 || wire.size() == 10) && wire.get(1).isJsonPrimitive() && wire.get(1).getAsJsonPrimitive().isString()
                && Set.of("fs", "fh").contains(wire.get(1).getAsString())) {
            boolean scan = "fs".equals(wire.get(1).getAsString());
            var args = new JsonObject();
            args.add("x", wire.get(2)); args.add("y", wire.get(3)); args.add("z", wire.get(4));
            var dimension = wire.get(5).getAsJsonPrimitive();
            if (dimension.isNumber()) {
                args.add("dimension_code", dimension);
                args.addProperty("dimension", List.of("minecraft:overworld", "minecraft:the_nether", "minecraft:the_end")
                        .get(MineAstrSurvival.number(args, "dimension_code", 0, 2)));
                args.remove("dimension_code");
            } else args.add("dimension", dimension);
            args.add("crop_id", wire.get(6));
            args.add(scan ? "radius" : "keep_count", wire.get(7));
            if (scan) args.add("max_count", wire.get(8));
            if (wire.size() == 10) {
                var scope = wire.get(9);
                if (!scope.isJsonPrimitive() || !scope.getAsJsonPrimitive().isString() || !scope.getAsString().matches("[a-f0-9]{12}")) {
                    throw new IllegalArgumentException("农务任务临时禁区引用无效");
                }
                args.add("farm_scope", scope);
            }
            var op = new JsonObject();
            op.add("operation_id", wire.get(0));
            op.addProperty("task_type", scan ? "farm_scan" : "farm_harvest");
            op.add("args", args);
            return op;
        }
        if (wire.size() != 7 || !wire.get(0).isJsonPrimitive() || !wire.get(0).getAsJsonPrimitive().isString()) {
            throw new IllegalArgumentException("无效熔炉请求");
        }
        var args = new JsonObject();
        String[] keys = {"opcode", "x", "y", "z", "input_count", "fuel"};
        for (int i = 0; i < keys.length; i++) args.add(keys[i], wire.get(i + 1));
        int opcode = MineAstrSurvival.number(args, "opcode", 0, 2);
        var fuels = List.of("coal", "charcoal", "oak_planks", "birch_planks", "spruce_planks",
                "dark_oak_planks", "acacia_planks", "jungle_planks", "mangrove_planks", "cherry_planks");
        int fuel = MineAstrSurvival.number(args, "fuel", 0, fuels.size() - 1);
        int inputCount = MineAstrSurvival.number(args, "input_count", 1, fuel < 2 ? 8 : 3);
        if (fuel >= 2) args.addProperty("fuel_count", inputCount);
        args.remove("opcode");
        args.remove("fuel");
        args.addProperty("dimension", "minecraft:overworld");
        args.addProperty("input_item", "minecraft:raw_iron");
        args.addProperty("fuel_item", "minecraft:" + fuels.get(fuel));
        var operation = new JsonObject();
        operation.add("operation_id", wire.get(0));
        operation.addProperty("task_type", List.of("furnace_inspect", "furnace_collect", "furnace_process").get(opcode));
        operation.add("args", args);
        return operation;
    }

    private String authorityProof(String payload) throws GeneralSecurityException {
        Mac mac = Mac.getInstance("HmacSHA256");
        mac.init(new SecretKeySpec(token.getBytes(StandardCharsets.UTF_8), "HmacSHA256"));
        return HexFormat.of().formatHex(mac.doFinal(payload.getBytes(StandardCharsets.US_ASCII)));
    }

    private synchronized void recordAuthorityOperation(
            String operationId, String taskType, boolean ok, JsonObject result, String error) {
        JsonObject record = new JsonObject();
        record.addProperty("operation_id", operationId == null ? "unknown" : operationId);
        record.addProperty("task_type", taskType == null ? "unknown" : taskType);
        record.addProperty("ok", ok);
        record.addProperty("completed_at_ms", System.currentTimeMillis());
        if (result != null) record.add("result", result);
        if (!ok) record.addProperty("error", error == null ? "服务端物品操作失败" : error.strip().substring(0, Math.min(300, error.strip().length())));
        authorityOperations.addLast(record);
        while (authorityOperations.size() > 16) authorityOperations.removeFirst();
        nextServerAwarenessAtMs = 0L;
    }

    private synchronized JsonArray recentAuthorityOperations(long now) {
        while (!authorityOperations.isEmpty()
                && now - authorityOperations.peekFirst().get("completed_at_ms").getAsLong() > 30_000L) {
            authorityOperations.removeFirst();
        }
        JsonArray result = new JsonArray();
        authorityOperations.forEach(record -> result.add(record.deepCopy()));
        return result;
    }

    private static JsonObject serverPhysicsDiagnostic(ServerPlayer player) {
        JsonObject result = new JsonObject();
        result.add("position", vector(player.position()));
        result.add("delta_movement", vector(player.getDeltaMovement()));
        result.addProperty("pose", player.getPose().name().toLowerCase(Locale.ROOT));
        result.addProperty("on_ground", player.onGround());
        result.addProperty("passenger", player.isPassenger());
        result.addProperty("sleeping", player.isSleeping());
        result.addProperty("swimming", player.isSwimming());
        result.addProperty("fall_flying", player.isFallFlying());
        result.addProperty("using_item", player.isUsingItem());
        result.addProperty("in_water", player.isInWater());
        result.addProperty("in_lava", player.isInLava());
        result.addProperty("collision_free", player.serverLevel().noCollision(player, player.getBoundingBox()));
        result.addProperty("vehicle", player.getVehicle() == null ? "" :
                BuiltInRegistries.ENTITY_TYPE.getKey(player.getVehicle().getType()).toString());
        BlockPos feet = player.blockPosition();
        result.add("support_block", blockDiagnostic(player, feet.below()));
        result.add("feet_block", blockDiagnostic(player, feet));
        result.add("head_block", blockDiagnostic(player, feet.above()));
        JsonArray colliding = new JsonArray();
        AABB box = player.getBoundingBox().deflate(1.0E-7D);
        for (BlockPos position : BlockPos.betweenClosed(
                BlockPos.containing(box.minX, box.minY, box.minZ),
                BlockPos.containing(box.maxX, box.maxY, box.maxZ))) {
            BlockState state = player.serverLevel().getBlockState(position);
            if (state.isAir()) continue;
            boolean intersects = state.getCollisionShape(player.serverLevel(), position).toAabbs().stream()
                    .map(shape -> shape.move(position))
                    .anyMatch(shape -> shape.intersects(box));
            if (intersects) colliding.add(blockDiagnostic(player, position));
            if (colliding.size() >= 16) break;
        }
        result.add("colliding_blocks", colliding);
        return result;
    }

    private static JsonObject blockDiagnostic(ServerPlayer player, BlockPos position) {
        BlockState state = player.serverLevel().getBlockState(position);
        JsonObject result = new JsonObject();
        result.addProperty("id", BuiltInRegistries.BLOCK.getKey(state.getBlock()).toString());
        result.addProperty("x", position.getX());
        result.addProperty("y", position.getY());
        result.addProperty("z", position.getZ());
        result.addProperty("collision", !state.getCollisionShape(player.serverLevel(), position).isEmpty());
        result.addProperty("fluid", state.getFluidState().isEmpty() ? "" :
                BuiltInRegistries.FLUID.getKey(state.getFluidState().getType()).toString());
        return result;
    }

    private static JsonObject vector(Vec3 value) {
        JsonObject result = new JsonObject();
        result.addProperty("x", value.x);
        result.addProperty("y", value.y);
        result.addProperty("z", value.z);
        return result;
    }

    private void scheduleServerUnembed(JsonObject payload) {
        MinecraftServer current = server;
        if (current == null || stopping) return;
        current.execute(() -> attemptServerUnembed(current, payload));
    }

    private void attemptServerUnembed(MinecraftServer current, JsonObject payload) {
        long now = System.currentTimeMillis();
        if (now - lastServerUnembedAtMs < 10_000L) return;
        ServerPlayer player = current.getPlayerList().getPlayers().stream()
                .filter(candidate -> isAgentUsername(candidate.getGameProfile().getName()))
                .findFirst().orElse(null);
        if (player == null || player.isDeadOrDying()) return;
        JsonObject reported = payload.has("position") && payload.get("position").isJsonObject()
                ? payload.getAsJsonObject("position") : null;
        if (reported == null) return;
        double reportedX = jsonDouble(reported, "x", Double.NaN);
        double reportedY = jsonDouble(reported, "y", Double.NaN);
        double reportedZ = jsonDouble(reported, "z", Double.NaN);
        if (!Double.isFinite(reportedX) || !Double.isFinite(reportedY) || !Double.isFinite(reportedZ)
                || player.distanceToSqr(reportedX, reportedY, reportedZ) > 2.25D) return;
        lastServerUnembedAtMs = now;

        boolean postureReset = false;
        if (player.isPassenger()) {
            player.stopRiding();
            postureReset = true;
        }
        if (player.isSleeping()) {
            player.stopSleeping();
            postureReset = true;
        }
        player.stopUsingItem();
        player.setDeltaMovement(Vec3.ZERO);
        player.fallDistance = 0.0F;

        Vec3 navigationTarget = null;
        if (payload.has("target") && payload.get("target").isJsonObject()) {
            JsonObject target = payload.getAsJsonObject("target");
            double targetX = jsonDouble(target, "x", Double.NaN);
            double targetY = jsonDouble(target, "y", Double.NaN);
            double targetZ = jsonDouble(target, "z", Double.NaN);
            if (Double.isFinite(targetX) && Double.isFinite(targetY) && Double.isFinite(targetZ)
                    && Math.abs(targetX) <= 30_000_000D && Math.abs(targetZ) <= 30_000_000D) {
                navigationTarget = new Vec3(targetX, targetY, targetZ);
            }
        }

        BlockPos safe = nearestSafeUnembedPosition(player, navigationTarget);
        if (safe == null) {
            MineAstr.LOGGER.warn(
                    "MineAstr Agent 受限脱嵌未找到邻近安全位置：position={} posture_reset={} physics={}",
                    player.position(), postureReset, safeLogText(serverPhysicsDiagnostic(player).toString()));
            return;
        }
        Vec3 before = player.position();
        player.teleportTo(player.serverLevel(), safe.getX() + 0.5D, safe.getY(), safe.getZ() + 0.5D,
                player.getYRot(), player.getXRot());
        MineAstr.LOGGER.warn(
                "MineAstr Agent 已执行受限服务端脱嵌：from={} to={} distance={} posture_reset={} target={}",
                before, player.position(), Math.round(before.distanceTo(player.position()) * 100.0D) / 100.0D,
                postureReset, navigationTarget == null ? "unknown" : navigationTarget);
    }

    private static BlockPos nearestSafeUnembedPosition(ServerPlayer player, Vec3 target) {
        BlockPos origin = player.blockPosition();
        BlockPos targetBlock = target == null ? null : BlockPos.containing(target);
        return nearestSafeUnembedPosition(origin, targetBlock,
                candidate -> isSafeUnembedPosition(player, candidate));
    }

    static BlockPos nearestSafeUnembedPosition(BlockPos origin, Predicate<BlockPos> isSafe) {
        return nearestSafeUnembedPosition(origin, null, isSafe);
    }

    static BlockPos nearestSafeUnembedPosition(BlockPos origin, BlockPos target, Predicate<BlockPos> isSafe) {
        ArrayList<BlockPos> candidates = new ArrayList<>();
        // A player embedded in a floor should first be lifted onto that same
        // floor. Older ordering only considered horizontal rings, so physical
        // recovery could push the Agent off an indoor platform before the
        // server rescue was ever attempted.
        candidates.add(origin.above());
        candidates.add(origin.above(2));
        for (int dy : new int[]{0, 1, -1, 2}) {
            for (int radius = 1; radius <= 2; radius++) {
                for (int dx = -radius; dx <= radius; dx++) {
                    for (int dz = -radius; dz <= radius; dz++) {
                        if (Math.max(Math.abs(dx), Math.abs(dz)) != radius) continue;
                        candidates.add(origin.offset(dx, dy, dz));
                    }
                }
            }
        }
        candidates.sort(Comparator.comparingDouble(candidate ->
                unembedCandidateScore(origin, target, candidate)));
        for (BlockPos candidate : candidates) if (isSafe.test(candidate)) return candidate;
        return null;
    }

    static double unembedCandidateScore(BlockPos origin, BlockPos target, BlockPos candidate) {
        int dx = candidate.getX() - origin.getX();
        int dy = candidate.getY() - origin.getY();
        int dz = candidate.getZ() - origin.getZ();
        double score = (dx * dx + dz * dz) * 4.0D + Math.abs(dy) * 3.0D;
        if (dy < 0) score += 50.0D;
        if (dx == 0 && dz == 0 && dy > 0) score -= 25.0D;
        if (target != null) {
            double gain = origin.distSqr(target) - candidate.distSqr(target);
            score -= Math.max(-20.0D, Math.min(20.0D, gain)) * 0.25D;
        }
        return score;
    }

    static boolean isDirectVerticalUnembed(BlockPos origin, BlockPos candidate, boolean startsColliding) {
        int dy = candidate.getY() - origin.getY();
        return startsColliding && candidate.getX() == origin.getX() && candidate.getZ() == origin.getZ()
                && dy >= 1 && dy <= 2;
    }

    private static boolean isSafeUnembedPosition(ServerPlayer player, BlockPos candidate) {
        var level = player.serverLevel();
        String dimension = level.dimension().location().toString();
        if (!level.hasChunkAt(candidate) || !level.getWorldBorder().isWithinBounds(candidate)
                || insideForbiddenRegion(dimension, candidate.getX(), candidate.getY(), candidate.getZ())) return false;
        if (!Block.canSupportCenter(level, candidate.below(), Direction.UP)) return false;
        BlockState support = level.getBlockState(candidate.below());
        BlockState feet = level.getBlockState(candidate);
        BlockState head = level.getBlockState(candidate.above());
        if (!feet.getFluidState().isEmpty() || !head.getFluidState().isEmpty()
                || isUnsuitableRescueSupport(support)
                || isHazardousBlock(feet) || isHazardousBlock(head)) return false;
        double x = candidate.getX() + 0.5D;
        double y = candidate.getY();
        double z = candidate.getZ() + 0.5D;
        double dx = x - player.getX();
        double dy = y - player.getY();
        double dz = z - player.getZ();
        AABB start = player.getBoundingBox();
        if (!level.noCollision(player, start.move(dx, dy, dz))) return false;
        boolean startsColliding = !level.noCollision(player, start);
        if (isDirectVerticalUnembed(player.blockPosition(), candidate, startsColliding)) return true;
        for (int step = 1; step <= 4; step++) {
            if (startsColliding && step == 1) continue;
            double ratio = step / 4.0D;
            if (!level.noCollision(player, start.move(dx * ratio, dy * ratio, dz * ratio))) return false;
        }
        return true;
    }

    private static boolean isHazardousBlock(BlockState state) {
        String id = BuiltInRegistries.BLOCK.getKey(state.getBlock()).toString();
        return id.matches(".*(?:lava|fire|magma|cactus|acid|poison|blade|saw|drill|berry_bush).*?");
    }

    private static boolean isUnsuitableRescueSupport(BlockState state) {
        String id = BuiltInRegistries.BLOCK.getKey(state.getBlock()).toString();
        return isHazardousBlock(state) || id.matches(".*(?:leaves|leaf|foliage).*?");
    }

    private static boolean isPermittedFoodAnimal(Animal animal) {
        String id = BuiltInRegistries.ENTITY_TYPE.getKey(animal.getType()).toString();
        return Set.of("minecraft:cow", "minecraft:pig", "minecraft:sheep", "minecraft:chicken",
                "minecraft:rabbit", "minecraft:mooshroom").contains(id);
    }

    private static boolean hasHarmfulFoodEffect(FoodProperties food) {
        return food.effects().stream().anyMatch(possible ->
                possible.effect().getEffect().value().getCategory() == MobEffectCategory.HARMFUL);
    }

    private JsonArray scanNearbyBlocks(ServerPlayer player) {
        BlockPos origin = player.blockPosition();
        AABB playerBox = player.getBoundingBox().inflate(1.0E-6D);
        ArrayList<NavigationBlockCandidate> candidates = new ArrayList<>();
        for (int y = -3; y <= 3; y++) {
            for (int x = -6; x <= 6; x++) {
                for (int z = -6; z <= 6; z++) {
                    BlockPos position = origin.offset(x, y, z);
                    BlockState state = player.serverLevel().getBlockState(position);
                    if (state.isAir()) continue;
                    String id = BuiltInRegistries.BLOCK.getKey(state.getBlock()).toString();
                    boolean modded = !id.startsWith("minecraft:");
                    boolean openable = isOpenable(state);
                    boolean leaf = state.is(BlockTags.LEAVES)
                            || id.matches(".*(?:leaves|leaf|foliage).*?");
                    boolean hazard = id.matches(".*(?:lava|fire|magma|cactus|acid|poison|blade|saw|drill).*?");
                    boolean protectedBlock = openable || state.hasBlockEntity()
                            || id.matches(".*(?:machine|controller|storage|drive|terminal|interface|chest|tank).*?");
                    boolean colliding = intersects(state, player, position, playerBox);
                    boolean critical = colliding || position.equals(origin) || position.equals(origin.above())
                            || position.equals(origin.below());
                    int structureConfidence = structureConfidence(player, position, state);
                    boolean climbable = state.is(BlockTags.CLIMBABLE);
                    if (!critical && !modded && !openable && !leaf && !hazard && !climbable && structureConfidence < 45) continue;

                    JsonObject entry = blockNavigationDiagnostic(player, position, state);
                    entry.addProperty("climbable", climbable);
                    entry.addProperty("modded", modded);
                    entry.addProperty("openable", openable);
                    entry.addProperty("open", openable && state.hasProperty(BlockStateProperties.OPEN)
                            && state.getValue(BlockStateProperties.OPEN));
                    entry.addProperty("hand_openable", handOpenable(state));
                    entry.addProperty("leaf", leaf);
                    entry.addProperty("hazard", hazard);
                    entry.addProperty("protected", protectedBlock);
                    entry.addProperty("structure_confidence", structureConfidence);
                    double priority = navigationCandidatePriority(
                            position.distSqr(origin), critical, openable, hazard);
                    candidates.add(new NavigationBlockCandidate(entry, priority));
                }
            }
        }
        candidates.sort(Comparator.comparingDouble(NavigationBlockCandidate::priority));
        JsonArray result = new JsonArray();
        for (int index = 0; index < Math.min(192, candidates.size()); index++) {
            result.add(candidates.get(index).entry());
        }
        return result;
    }

    private static JsonObject blockNavigationDiagnostic(ServerPlayer player, BlockPos position, BlockState state) {
        JsonObject result = blockDiagnostic(player, position);
        var boxes = state.getCollisionShape(player.serverLevel(), position).toAabbs();
        JsonArray collisionBoxes = new JsonArray();
        for (int index = 0; index < Math.min(6, boxes.size()); index++) {
            AABB box = boxes.get(index);
            JsonArray values = new JsonArray();
            values.add(box.minX); values.add(box.minY); values.add(box.minZ);
            values.add(box.maxX); values.add(box.maxY); values.add(box.maxZ);
            collisionBoxes.add(values);
        }
        result.add("collision_boxes", collisionBoxes);
        AABB center = new AABB(0.2D, 0.0D, 0.2D, 0.8D, 1.0D, 0.8D);
        result.addProperty("center_passable", boxes.stream().noneMatch(box -> box.intersects(center)));
        return result;
    }

    static double navigationCandidatePriority(double distanceSquared, boolean critical,
            boolean openable, boolean hazard) {
        return distanceSquared - (critical ? 10_000.0D : 0.0D)
                - (openable ? 5_000.0D : 0.0D) - (hazard ? 2_000.0D : 0.0D);
    }

    private int structureConfidence(ServerPlayer player, BlockPos position, BlockState state) {
        String dimension = player.serverLevel().dimension().location().toString();
        String key = dimension + ":" + position.asLong();
        int fingerprint = navigationFingerprint(player, position, state);
        long now = System.currentTimeMillis();
        StructureScoreCache cached = navigationStructureCache.get(key);
        if (cached != null && cached.fingerprint() == fingerprint && now - cached.updatedAtMs() < 300_000L) {
            return cached.score();
        }
        int score = computeStructureConfidence(player, position, state);
        navigationStructureCache.put(key, new StructureScoreCache(score, fingerprint, now));
        if (navigationStructureCache.size() > 4096) {
            navigationStructureCache.entrySet().removeIf(entry -> now - entry.getValue().updatedAtMs() >= 300_000L);
            while (navigationStructureCache.size() > 4096) {
                String oldest = navigationStructureCache.entrySet().stream()
                        .min(Comparator.comparingLong(entry -> entry.getValue().updatedAtMs()))
                        .map(Map.Entry::getKey).orElse(null);
                if (oldest == null) break;
                navigationStructureCache.remove(oldest);
            }
        }
        return score;
    }

    private static int navigationFingerprint(ServerPlayer player, BlockPos position, BlockState state) {
        int fingerprint = state.hashCode();
        for (Direction direction : Direction.values()) {
            fingerprint = 31 * fingerprint + player.serverLevel().getBlockState(position.relative(direction)).hashCode();
        }
        return fingerprint;
    }

    private static int computeStructureConfidence(ServerPlayer player, BlockPos position, BlockState state) {
        if (isOpenable(state)) return 100;
        // The block itself must be a built material before any geometry can add
        // to its score. A natural rock face always has neighbours on several
        // sides, so shape-only scoring made every buried stone block look like
        // a wall and the Bot could not cut its own shaft (rounds 43-48, 52-53).
        String ownId = BuiltInRegistries.BLOCK.getKey(state.getBlock()).toString();
        boolean builtMaterial = MineAstrTools.isLikelyConstructed(ownId);
        int score = state.hasBlockEntity() ? 55 : 0;
        var level = player.serverLevel();
        if (builtMaterial) {
            boolean vertical = hasCollision(level.getBlockState(position.above()), level, position.above())
                    && hasCollision(level.getBlockState(position.below()), level, position.below());
            boolean lineX = hasCollision(level.getBlockState(position.east()), level, position.east())
                    && hasCollision(level.getBlockState(position.west()), level, position.west());
            boolean lineZ = hasCollision(level.getBlockState(position.north()), level, position.north())
                    && hasCollision(level.getBlockState(position.south()), level, position.south());
            // Embedment is a weak hint even for a built block: a player wall is
            // usually buried too. Keep 12+15 well under the 80 veto by itself so
            // one wall segment never freezes a whole face.
            if (vertical) score += 8;
            if (lineX || lineZ) score += 9;
            score += 5;
        }
        for (Direction direction : Direction.Plane.HORIZONTAL) {
            BlockPos inside = position.relative(direction);
            if (!isNavigableColumn(player, inside)) continue;
            // A roofed pocket in natural rock is a cave, not a built room. Only
            // a pocket whose walls are actually constructed, or that holds a
            // door, counts as a structure.
            if (!enclosureIsBuilt(player, inside)) continue;
            score = Math.max(score, enclosureConfidence(player, inside));
        }
        return Math.min(100, score);
    }

    // True when the pocket is enclosed by something a player built, or has a
    // door within reach. Natural stone/dirt/deepslate walls do not qualify.
    private static boolean enclosureIsBuilt(ServerPlayer player, BlockPos inside) {
        var level = player.serverLevel();
        for (Direction direction : Direction.Plane.HORIZONTAL) {
            for (int distance = 1; distance <= 8; distance++) {
                BlockPos cursor = inside.relative(direction, distance);
                BlockState state = level.getBlockState(cursor);
                if (isOpenable(state) && distance <= 4) return true;
                if (hasCollision(state, level, cursor)
                        || hasCollision(level.getBlockState(cursor.above()), level, cursor.above())) {
                    String id = BuiltInRegistries.BLOCK.getKey(state.getBlock()).toString();
                    if (MineAstrTools.isLikelyConstructed(id)) return true;
                    break;
                }
            }
        }
        return false;
    }

    // Walls that the pocket actually presents to the room, counted only when the
    // material is constructed (or is a door within reach). A rock pocket in a
    // natural cave therefore reports 0 walls and never reaches the veto.
    private static int enclosureConfidence(ServerPlayer player, BlockPos inside) {
        var level = player.serverLevel();
        int walls = 0;
        boolean nearbyDoor = false;
        for (Direction direction : Direction.Plane.HORIZONTAL) {
            for (int distance = 1; distance <= 8; distance++) {
                BlockPos cursor = inside.relative(direction, distance);
                BlockState state = level.getBlockState(cursor);
                if (isOpenable(state) && distance <= 4) nearbyDoor = true;
                if (hasCollision(state, level, cursor)
                        || hasCollision(level.getBlockState(cursor.above()), level, cursor.above())) {
                    if (isOpenable(state) || MineAstrTools.isLikelyConstructed(
                            BuiltInRegistries.BLOCK.getKey(state.getBlock()).toString())) {
                        walls++;
                    }                    break;
                }
            }
        }
        int roofDistance = 0;
        boolean builtRoof = false;
        for (int distance = 2; distance <= 8; distance++) {
            BlockPos roof = inside.above(distance);
            BlockState state = level.getBlockState(roof);
            if (hasCollision(state, level, roof)) {
                roofDistance = distance;
                builtRoof = MineAstrTools.isLikelyConstructed(
                        BuiltInRegistries.BLOCK.getKey(state.getBlock()).toString());
                break;
            }
        }
        // A constructed roof is what makes a pocket look man-made; a stone
        // ceiling over a natural hole must not.
        if (!builtRoof && !nearbyDoor) return 20;
        return enclosureConfidence(walls, roofDistance, nearbyDoor);
    }

    static int enclosureConfidence(int walls, int roofDistance, boolean nearbyDoor) {
        if (walls < 3 || roofDistance <= 0) return nearbyDoor ? 55 : 20;
        int score = 35 + Math.min(4, walls) * 10 + (roofDistance <= 5 ? 10 : 5);
        if (nearbyDoor) score += 15;
        return Math.min(100, score);
    }

    private static boolean isNavigableColumn(ServerPlayer player, BlockPos position) {
        var level = player.serverLevel();
        return !hasCollision(level.getBlockState(position), level, position)
                && !hasCollision(level.getBlockState(position.above()), level, position.above())
                && hasCollision(level.getBlockState(position.below()), level, position.below());
    }

    private static boolean hasCollision(BlockState state, net.minecraft.world.level.LevelReader level, BlockPos position) {
        return !state.getCollisionShape(level, position).isEmpty();
    }

    private static boolean intersects(BlockState state, ServerPlayer player, BlockPos position, AABB box) {
        return state.getCollisionShape(player.serverLevel(), position).toAabbs().stream()
                .map(shape -> shape.move(position))
                .anyMatch(shape -> shape.intersects(box));
    }

    private static boolean isOpenable(BlockState state) {
        return state.getBlock() instanceof DoorBlock || state.getBlock() instanceof TrapDoorBlock
                || state.getBlock() instanceof FenceGateBlock;
    }

    private static boolean handOpenable(BlockState state) {
        if (state.getBlock() instanceof DoorBlock door) return door.type().canOpenByHand();
        if (state.getBlock() instanceof TrapDoorBlock) {
            String id = BuiltInRegistries.BLOCK.getKey(state.getBlock()).toString();
            return !id.matches(".*[:_]iron_(?:trapdoor|door)$");
        }
        return state.getBlock() instanceof FenceGateBlock;
    }

    public void invalidateNavigationStructure(String dimension, BlockPos changed) {
        if (dimension == null || changed == null || navigationStructureCache.isEmpty()) return;
        String prefix = dimension + ":";
        navigationStructureCache.entrySet().removeIf(entry -> {
            if (!entry.getKey().startsWith(prefix)) return false;
            try {
                long packed = Long.parseLong(entry.getKey().substring(prefix.length()));
                return BlockPos.of(packed).distSqr(changed) <= 100.0D;
            } catch (NumberFormatException ignored) {
                return true;
            }
        });
    }

    private record NavigationBlockCandidate(JsonObject entry, double priority) {
    }

    private record StructureScoreCache(int score, int fingerprint, long updatedAtMs) {
    }

    private static String resolveAgentUsername(String displayName) {
        return MineAstrAgentIdentity.resolve(
                MineAstrConfig.AGENT_USE_BOT_DISPLAY_NAME_AS_USERNAME.getAsBoolean(),
                displayName,
                MineAstrConfig.SERVER_NAME.get(),
                MineAstrConfig.AGENT_USERNAME.get());
    }

    private void syncSessionPresence() {
        if (state.get() != State.RUNNING || controlPort.get() <= 0 || stopping) return;
        JsonObject body = new JsonObject();
        body.addProperty("human_player_count", humanPlayerCount.get());
        JsonArray humanPlayers = new JsonArray();
        humanPlayerNames.forEach(humanPlayers::add);
        body.add("human_players", humanPlayers);
        body.addProperty("preferred_username", preferredAgentUsername);
        body.add("server_awareness", serverAwareness.deepCopy());
        body.add("social_events", socialEventsSnapshot());
        request("/session", body, Duration.ofSeconds(3)).whenComplete((ignored, throwable) -> {
            if (throwable != null && !stopping) {
                Throwable cause = throwable.getCause() == null ? throwable : throwable.getCause();
                MineAstr.LOGGER.debug("MineAstr Agent 玩家会话状态同步失败：{}", safeMessage(cause));
            }
        });
    }

    private synchronized JsonArray socialEventsSnapshot() {
        JsonArray result = new JsonArray();
        socialEvents.forEach(item -> result.add(item.deepCopy()));
        return result;
    }

    private void validateRequest(String endpoint, JsonObject body) {
        if ("/companion".equals(endpoint)) {
            String action = jsonString(body, "action", "status").toLowerCase(Locale.ROOT);
            if (!Set.of("start", "update", "stop", "status").contains(action)) {
                throw new IllegalArgumentException("不支持的陪伴操作：" + action);
            }
            if (!"status".equals(action) && !companionEnabled()) {
                throw new IllegalStateException("服务端未开启 Agent 陪伴模式");
            }
            if (Set.of("start", "update").contains(action) && body.has("focus_player")
                    && !body.get("focus_player").getAsString().matches("[A-Za-z0-9_]{3,16}")) {
                throw new IllegalArgumentException("陪伴关注玩家名无效");
            }
            return;
        }
        if (!"/task".equals(endpoint)) return;
        if (!MineAstrConfig.AGENT_FULL_AUTONOMY.getAsBoolean()
                && !(localCompanionMode && MineAstrLocalAccess.mode(server) != MineAstrLocalAccess.Mode.OFF)
                && (!body.has("approved_by_admin") || !body.get("approved_by_admin").getAsBoolean())) {
            throw new IllegalStateException("服务端已关闭 Agent 完全自主模式；任务需要管理员审批。");
        }
        String type = body.has("task_type") ? body.get("task_type").getAsString().toLowerCase(Locale.ROOT) : "";
        if (!Set.of("chat", "crouch_greet", "goto", "goto_waypoint", "follow_player", "look_at",
                "wait", "eat", "interact_block", "interact_entity", "use_item", "container_inspect",
                "container_transfer", "container_deposit", "farm_tend", "collect_items",
                "furnace_inspect", "furnace_process", "equip_best", "sleep", "inspect_entity",
                "pickup_item", "craft", "place_block", "dig_block").contains(type)
                && !(body.has("survival_task") && body.get("survival_task").getAsBoolean()
                    && (MineAstrSurvival.POINT_ACTIONS.contains(type) || MineAstrSurvival.OTHER_ACTIONS.contains(type)))) {
            throw new IllegalArgumentException("服务端不允许任务类型：" + type);
        }
        if (Set.of("container_transfer", "container_deposit", "farm_tend", "collect_items", "interact_entity",
                "furnace_process", "pickup_item", "craft", "place_block", "dig_block")
                .contains(type)
                && (!body.has("confirmed_irreversible") || !body.get("confirmed_irreversible").getAsBoolean())) {
            throw new IllegalStateException("该任务会改变物品或世界状态，需要绑定本次请求的明确确认");
        }
        JsonObject args = body.has("args") && body.get("args").isJsonObject()
                ? body.getAsJsonObject("args") : new JsonObject();
        if (args.has("farm_scope")) throw new IllegalArgumentException("farm_scope 由服务端生成");
        var temporaryRegions = args.has("protected_regions") ? args.get("protected_regions") : new JsonArray();
        validateTaskRegions(temporaryRegions);
        if (!temporaryRegions.getAsJsonArray().isEmpty() && "use_item".equals(type)) {
            throw new IllegalArgumentException("无明确方块目标的物品使用不能搭配临时禁区");
        }
        if ("chat".equals(type) && args.has("message") && args.get("message").getAsString().length() > 256) {
            throw new IllegalArgumentException("Agent 聊天内容超过 256 字符");
        }
        if (Set.of("goto", "look_at", "interact_block", "container_inspect", "container_transfer",
                "container_deposit", "farm_tend", "furnace_inspect", "furnace_process", "place_block",
                "dig_block").contains(type)) {
            int x = requiredCoordinate(args, "x");
            int y = requiredCoordinate(args, "y");
            int z = requiredCoordinate(args, "z");
            String dimension = args.has("dimension") ? args.get("dimension").getAsString() : "minecraft:overworld";
            if (insideForbiddenRegion(dimension, x, y, z) || insideTaskRegions(temporaryRegions.getAsJsonArray(), dimension, x, y, z)) {
                throw new IllegalStateException("目标坐标位于 Agent 禁区内");
            }
        }
    }

    static void validateTaskRegions(com.google.gson.JsonElement input) {
        if (!input.isJsonArray() || input.getAsJsonArray().size() > 8) {
            throw new IllegalArgumentException("临时禁区必须是最多八个区域的数组");
        }
        for (var region : input.getAsJsonArray()) {
            if (!region.isJsonArray() || region.getAsJsonArray().size() != 7) {
                throw new IllegalArgumentException("临时禁区需要维度和两个角的坐标");
            }
            var fields = region.getAsJsonArray();
            var dimension = fields.get(0);
            if (!dimension.isJsonPrimitive() || !dimension.getAsJsonPrimitive().isString()
                    || dimension.getAsString().length() > 80 || !dimension.getAsString().matches("[a-z0-9_.-]+:[a-z0-9_./-]+")) {
                throw new IllegalArgumentException("临时禁区需要完整维度 ID");
            }
            for (int i = 1; i <= 6; i++) {
                var c = fields.get(i);
                if (!c.isJsonPrimitive() || !c.getAsJsonPrimitive().isNumber()) {
                    throw new IllegalArgumentException("临时禁区坐标必须是整数");
                }
                double coordinate = c.getAsDouble();
                if (!Double.isFinite(coordinate) || Math.abs(coordinate) > 30_000_000 || coordinate != Math.floor(coordinate)) {
                    throw new IllegalArgumentException("临时禁区坐标无效");
                }
            }
        }
    }

    static boolean insideTaskRegions(JsonArray regions, String dimension, int x, int y, int z) {
        for (var region : regions) {
            var fields = region.getAsJsonArray();
            if (!dimension.equals(fields.get(0).getAsString())) continue;
            int[] position = {x, y, z};
            boolean inside = true;
            for (int i = 0; i < 3; i++) {
                int a = fields.get(i + 1).getAsInt(), b = fields.get(i + 4).getAsInt();
                if (position[i] < Math.min(a, b) || position[i] > Math.max(a, b)) { inside = false; break; }
            }
            if (inside) return true;
        }
        return false;
    }

    private static int requiredCoordinate(JsonObject args, String name) {
        if (!args.has(name)) throw new IllegalArgumentException("任务缺少坐标 " + name);
        int value = args.get(name).getAsInt();
        if (Math.abs((long) value) > 30_000_000L) throw new IllegalArgumentException("坐标超出世界边界：" + name);
        return value;
    }

    static boolean insideForbiddenRegion(String dimension, int x, int y, int z) {
        for (String configured : MineAstrConfig.AGENT_FORBIDDEN_REGIONS.get()) {
            String[] fields = configured.split(",");
            if (fields.length != 7) continue;
            try {
                if (!fields[0].strip().equals(dimension)) continue;
                int minX = Math.min(Integer.parseInt(fields[1].strip()), Integer.parseInt(fields[4].strip()));
                int minY = Math.min(Integer.parseInt(fields[2].strip()), Integer.parseInt(fields[5].strip()));
                int minZ = Math.min(Integer.parseInt(fields[3].strip()), Integer.parseInt(fields[6].strip()));
                int maxX = Math.max(Integer.parseInt(fields[1].strip()), Integer.parseInt(fields[4].strip()));
                int maxY = Math.max(Integer.parseInt(fields[2].strip()), Integer.parseInt(fields[5].strip()));
                int maxZ = Math.max(Integer.parseInt(fields[3].strip()), Integer.parseInt(fields[6].strip()));
                if (x >= minX && x <= maxX && y >= minY && y <= maxY && z >= minZ && z <= maxZ) return true;
            } catch (NumberFormatException ignored) {
                // Invalid administrator entries are reported in status by the configuration UI; they never grant access.
            }
        }
        return false;
    }

    private void disable(String error) {
        lastError = error;
        state.set(State.DISABLED);
        MineAstr.LOGGER.info("MineAstr Agent 已禁用：{}", error);
    }

    public boolean enabled() {
        return localCompanionMode || MineAstrConfig.ENABLE_AGENT.getAsBoolean();
    }

    public boolean companionEnabled() {
        return localCompanionMode || MineAstrConfig.AGENT_COMPANION_ENABLED.getAsBoolean();
    }

    private void fail(String error) {
        lastError = error;
        state.set(State.ERROR);
        MineAstr.LOGGER.warn("{}", error);
    }

    @Override
    public synchronized void close() {
        stopping = true;
        MineAstrBaritoneBackend backend = baritoneBackend;
        baritoneBackend = null;
        MinecraftServer currentServer = server;
        if (backend != null && currentServer != null) currentServer.execute(backend::close);
        state.set(State.STOPPING);
        Process active = process;
        process = null;
        controlPort.set(0);
        if (active != null && active.isAlive()) {
            active.destroy();
            try {
                if (!active.waitFor(3, TimeUnit.SECONDS)) active.destroyForcibly();
            } catch (InterruptedException exc) {
                Thread.currentThread().interrupt();
                active.destroyForcibly();
            }
        }
        state.set(State.STOPPED);
        server = null;
        localCompanionMode = false;
        localFocusPlayer = "";
        synchronized (this) {
            socialEvents.clear();
        }
        ExecutorService executor = ioExecutor;
        ioExecutor = null;
        if (executor != null) executor.shutdownNow();
    }

    private static boolean isLoopbackHost(String value) {
        String host = value.strip().toLowerCase(Locale.ROOT);
        return "127.0.0.1".equals(host) || "localhost".equals(host) || "::1".equals(host)
                || "[::1]".equals(host);
    }

    @SuppressWarnings("unchecked")
    private static NeoForgeManifest buildNeoForgeManifest() throws Exception {
        Field registrationsField = NetworkRegistry.class.getDeclaredField("PAYLOAD_REGISTRATIONS");
        registrationsField.setAccessible(true);
        Map<ConnectionProtocol, Map<?, PayloadRegistration<?>>> registrations =
                (Map<ConnectionProtocol, Map<?, PayloadRegistration<?>>>) registrationsField.get(null);
        Map<ConnectionProtocol, Set<ModdedNetworkQueryComponent>> selected = new IdentityHashMap<>();
        int count = 0;
        for (Map.Entry<ConnectionProtocol, Map<?, PayloadRegistration<?>>> protocol : registrations.entrySet()) {
            Set<ModdedNetworkQueryComponent> components = new HashSet<>();
            for (PayloadRegistration<?> registration : protocol.getValue().values()) {
                // Some mods register a payload as optional but still send it
                // unconditionally when a player joins. NeoForge rejects that
                // send unless the peer advertised the optional channel. Only
                // advertise optional PLAY clientbound channels: optional
                // CONFIGURATION channels can start mod-specific configuration
                // tasks that Mineflayer cannot acknowledge and would stall login.
                boolean supportedConfigurationChannel = NEOFORGE_CONFIGURATION_CHANNELS.contains(
                        registration.id().toString());
                boolean optionalPlayToClient = protocol.getKey() == ConnectionProtocol.PLAY
                        && registration.matchesFlow(PacketFlow.CLIENTBOUND);
                if (registration.optional() && !supportedConfigurationChannel && !optionalPlayToClient) {
                    continue;
                }
                components.add(new ModdedNetworkQueryComponent(registration));
                count++;
            }
            selected.put(protocol.getKey(), components);
        }
        FriendlyByteBuf buffer = new FriendlyByteBuf(Unpooled.buffer());
        try {
            ModdedNetworkQueryPayload.STREAM_CODEC.encode(buffer, new ModdedNetworkQueryPayload(selected));
            byte[] bytes = new byte[buffer.readableBytes()];
            buffer.getBytes(buffer.readerIndex(), bytes);
            return new NeoForgeManifest(Base64.getEncoder().encodeToString(bytes), count);
        } finally {
            buffer.release();
        }
    }

    private static String jsonString(JsonObject body, String name, String fallback) {
        try {
            return body != null && body.has(name) ? body.get(name).getAsString() : fallback;
        } catch (RuntimeException ignored) {
            return fallback;
        }
    }

    private static double jsonDouble(JsonObject body, String name, double fallback) {
        try {
            return body != null && body.has(name) ? body.get(name).getAsDouble() : fallback;
        } catch (RuntimeException ignored) {
            return fallback;
        }
    }

    private static String sanitizeAudit(String value) {
        String sanitized = value == null ? "unknown" : value.replaceAll("[\\r\\n\\t]", " ");
        return sanitized.substring(0, Math.min(100, sanitized.length()));
    }

    private static void unzip(InputStream input, Path target) throws IOException {
        try (ZipInputStream zip = new ZipInputStream(new BufferedInputStream(input))) {
            ZipEntry entry;
            while ((entry = zip.getNextEntry()) != null) {
                Path resolved = safeResolve(target, entry.getName());
                if (entry.isDirectory()) Files.createDirectories(resolved);
                else {
                    Files.createDirectories(resolved.getParent());
                    Files.copy(zip, resolved, StandardCopyOption.REPLACE_EXISTING);
                }
            }
        }
    }

    private static void unzipStrippingFirstDirectory(InputStream input, Path target) throws IOException {
        try (ZipInputStream zip = new ZipInputStream(new BufferedInputStream(input))) {
            ZipEntry entry;
            while ((entry = zip.getNextEntry()) != null) {
                String name = stripFirstDirectory(entry.getName());
                if (name.isBlank()) continue;
                Path resolved = safeResolve(target, name);
                if (entry.isDirectory()) Files.createDirectories(resolved);
                else {
                    Files.createDirectories(resolved.getParent());
                    Files.copy(zip, resolved, StandardCopyOption.REPLACE_EXISTING);
                }
            }
        }
    }

    private static void untarStrippingFirstDirectory(InputStream input, Path target) throws IOException {
        byte[] header = new byte[512];
        String pendingLongName = null;
        while (true) {
            int read = input.readNBytes(header, 0, header.length);
            if (read == 0) return;
            if (read != header.length) throw new IOException("Node tar 文件被截断");
            boolean empty = true;
            for (byte value : header) if (value != 0) { empty = false; break; }
            if (empty) return;
            String entryName = tarString(header, 0, 100);
            String prefix = tarString(header, 345, 155);
            long size = parseTarOctal(header, 124, 12);
            int type = header[156] & 0xff;
            if (type == 'L' || type == 'x') {
                if (size < 0 || size > 1024 * 1024) throw new IOException("tar 长路径元数据过大");
                byte[] metadata = input.readNBytes((int) size);
                if (metadata.length != size) throw new IOException("tar 长路径元数据被截断");
                String decoded = type == 'L'
                        ? new String(metadata, StandardCharsets.UTF_8).replace("\0", "").strip()
                        : paxPath(metadata);
                if (!decoded.isBlank()) pendingLongName = decoded;
                long metadataPadding = (512 - (size % 512)) % 512;
                if (metadataPadding > 0) input.skipNBytes(metadataPadding);
                continue;
            }
            String originalName = pendingLongName != null
                    ? pendingLongName
                    : prefix.isBlank() ? entryName : prefix + "/" + entryName;
            pendingLongName = null;
            String name = stripFirstDirectory(originalName);
            if (!name.isBlank()) {
                Path resolved = safeResolve(target, name);
                if (type == '5') Files.createDirectories(resolved);
                else if (type == 0 || type == '0') {
                    Files.createDirectories(resolved.getParent());
                    try (var output = Files.newOutputStream(resolved)) {
                        copyExactly(input, output, size);
                    }
                } else {
                    input.skipNBytes(size);
                }
            } else input.skipNBytes(size);
            long padding = (512 - (size % 512)) % 512;
            if (padding > 0) input.skipNBytes(padding);
        }
    }

    private static String paxPath(byte[] metadata) throws IOException {
        int offset = 0;
        while (offset < metadata.length) {
            int space = offset;
            while (space < metadata.length && metadata[space] != ' ') space++;
            if (space >= metadata.length) throw new IOException("无效的 PAX tar 元数据");
            int recordLength;
            try {
                recordLength = Integer.parseInt(
                        new String(metadata, offset, space - offset, StandardCharsets.US_ASCII));
            } catch (NumberFormatException exc) {
                throw new IOException("无效的 PAX tar 记录长度", exc);
            }
            if (recordLength <= 0 || offset + recordLength > metadata.length) {
                throw new IOException("PAX tar 记录被截断");
            }
            String record = new String(
                    metadata,
                    space + 1,
                    recordLength - (space + 1 - offset),
                    StandardCharsets.UTF_8).strip();
            int equals = record.indexOf('=');
            if (equals > 0 && "path".equals(record.substring(0, equals))) {
                return record.substring(equals + 1);
            }
            offset += recordLength;
        }
        return "";
    }

    private static Path safeResolve(Path root, String entryName) throws IOException {
        Path resolved = root.resolve(entryName.replace('\\', '/')).normalize();
        if (!resolved.startsWith(root)) throw new IOException("压缩包包含不安全路径");
        return resolved;
    }

    private static String stripFirstDirectory(String value) {
        String normalized = value.replace('\\', '/');
        int slash = normalized.indexOf('/');
        return slash < 0 ? "" : normalized.substring(slash + 1);
    }

    private static String tarString(byte[] header, int offset, int length) {
        int end = offset;
        while (end < offset + length && header[end] != 0) end++;
        return new String(header, offset, end - offset, StandardCharsets.US_ASCII);
    }

    private static long parseTarOctal(byte[] header, int offset, int length) {
        String value = tarString(header, offset, length).strip();
        return value.isEmpty() ? 0 : Long.parseLong(value, 8);
    }

    private static String sha256(Path path) throws Exception {
        MessageDigest digest = MessageDigest.getInstance("SHA-256");
        try (InputStream input = Files.newInputStream(path)) {
            updateDigest(digest, input);
        }
        return HexFormat.of().formatHex(digest.digest());
    }

    private static String sha256(InputStream input) throws IOException {
        try {
            MessageDigest digest = MessageDigest.getInstance("SHA-256");
            updateDigest(digest, input);
            return HexFormat.of().formatHex(digest.digest());
        } catch (java.security.NoSuchAlgorithmException impossible) {
            throw new IOException("当前 Java 运行时缺少 SHA-256", impossible);
        }
    }

    private static void updateDigest(MessageDigest digest, InputStream input) throws IOException {
        byte[] buffer = new byte[64 * 1024];
        int read;
        while ((read = input.read(buffer)) >= 0) if (read > 0) digest.update(buffer, 0, read);
    }

    private static String platformKey() {
        String os = System.getProperty("os.name", "").toLowerCase(Locale.ROOT);
        String arch = System.getProperty("os.arch", "").toLowerCase(Locale.ROOT);
        String osPart = os.contains("win") ? "windows" : os.contains("linux") ? "linux" : os.replaceAll("[^a-z0-9]", "");
        String archPart = switch (arch) {
            case "amd64", "x86_64" -> "x86_64";
            case "aarch64", "arm64" -> "aarch64";
            default -> arch;
        };
        return osPart + "-" + archPart;
    }

    private static void deleteTree(Path root) throws IOException {
        if (!Files.exists(root)) return;
        try (var paths = Files.walk(root)) {
            for (Path path : paths.sorted(Comparator.reverseOrder()).toList()) Files.deleteIfExists(path);
        }
    }

    private static String safeMessage(Throwable throwable) {
        String value = throwable.getMessage();
        if (value == null || value.isBlank()) value = throwable.getClass().getSimpleName();
        return safeLogText(value);
    }

    private static String safeLogText(String value) {
        if (value == null) return "";
        String sanitized = value.replaceAll("[\\r\\n\\t]+", " ")
                .replaceAll("(?i)(token|password|secret)\\s*[:=]\\s*\\S+", "$1=[redacted]");
        return sanitized.substring(0, Math.min(300, sanitized.length()));
    }

    private static void copyExactly(InputStream input, java.io.OutputStream output, long length) throws IOException {
        byte[] buffer = new byte[64 * 1024];
        long remaining = length;
        while (remaining > 0) {
            int read = input.read(buffer, 0, (int) Math.min(buffer.length, remaining));
            if (read < 0) throw new IOException("tar 条目被截断");
            output.write(buffer, 0, read);
            remaining -= read;
        }
    }

    private enum State { DISABLED, STARTING, WAITING_FOR_CONTROL, RUNNING, ERROR, STOPPING, STOPPED }

    private record NodeArtifact(String url, String sha256, String format, String executablePath) {}

    private record NeoForgeManifest(String encodedQuery, int componentCount) {}

}
