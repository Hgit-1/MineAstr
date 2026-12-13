package com.mineastr.record;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.function.Predicate;
import net.minecraft.server.MinecraftServer;
import net.minecraft.server.level.ServerPlayer;

/**
 * Process-wide recorder.
 *
 * <p>Owns the session lifecycle, the periodic state/entity scans, and the
 * inventory fingerprint cache. Event subscribers call the small {@code record*}
 * methods; the tick hook calls {@link #tickServer}; the client tick calls
 * {@link #tickClient}.</p>
 *
 * <p>Overhead contract: when {@code enabled} is false every entry point is a
 * single boolean read. When it is on, the per-tick work is bounded by the tier's
 * scan interval, and nothing touches the disk on the calling thread.</p>
 */
public final class MineAstrRecorder {

    private static final int MAX_PLAYERS = 8;
    private static final int SHUTDOWN_JOIN_MS = 3000;

    private final RecordRing.Totals totals = new RecordRing.Totals();
    private final Map<String, PlayerTrack> tracks = new LinkedHashMap<>();
    private final RecordDedupe blockDedupe = RecordDedupe.forBlockEvents();
    private final RecordDedupe inventoryDedupe = RecordDedupe.forInventory();

    private volatile boolean enabled;
    private volatile RecordLevel level = RecordLevel.STANDARD;
    private volatile RecordSession session;
    private volatile RecordSink sink;
    private volatile Path root;
    private volatile int stateIntervalTicks = 40;
    private volatile int entityIntervalTicks = 40;
    private volatile int projectileIntervalTicks = 10;
    private volatile double entityRadius = 20.0D;
    private volatile int lastEntityTick;
    private volatile int lastCleanupTick;
    private volatile Predicate<String> isAgentUsername = name -> false;
    private volatile boolean sawHuman;
    private volatile boolean sawAgent;
    private volatile MinecraftServer server;

    /** Per-player recorder state; mutable, owned by the server thread. */
    private static final class PlayerTrack {
        final String uuid;
        String role;
        int lastStateTick = -1;
        int lastEntityTick = -1;
        int lastProjectileTick = -1;
        List<RecordInventory.ItemView> inventory = List.of();
        String inventoryHash = "";
        boolean sawHumanSnapshot;
        boolean sawHuman;
        boolean sawAgent;

        PlayerTrack(String uuid) {
            this.uuid = uuid;
        }
    }

    // ---------------------------------------------------------------------
    // Lifecycle
    // ---------------------------------------------------------------------

    public boolean enabled() {
        return enabled;
    }

    public RecordLevel level() {
        return level;
    }

    public RecordSession session() {
        return session;
    }

    /**
     * Starts a session. Safe to call repeatedly: an active session is stopped
     * first so a config change cannot leave two writers on one directory.
     */
    public synchronized JsonObject start(MinecraftServer current, Path directory, RecordLevel requested,
            String sourceHint, Predicate<String> agentNames) {
        stop();
        this.server = current;
        this.level = requested == null ? RecordLevel.STANDARD : requested;
        this.isAgentUsername = agentNames == null ? name -> false : agentNames;
        applyCadence(this.level);
        JsonObject result = new JsonObject();
        if (!this.level.enabled()) {
            enabled = false;
            result.addProperty("started", false);
            result.addProperty("reason", "level_off");
            return result;
        }
        JsonObject identity = ServerCapture.worldIdentity(current);
        String worldId = identity.get("id").getAsString();
        String worldName = identity.get("name").getAsString();
        String source = sourceHint == null || sourceHint.isBlank()
                ? "mixed" : sourceHint.toLowerCase(Locale.ROOT);
        Path sessionDir = directory.resolve(RecordSession.directoryName(worldId, source));
        RecordSink created = new RecordSink(sessionDir, RecordSegments.defaults());
        try {
            created.start();
        } catch (IOException error) {
            enabled = false;
            result.addProperty("started", false);
            result.addProperty("reason", "io_error");
            result.addProperty("error", error.getMessage());
            return result;
        }
        RecordSession fresh = new RecordSession(worldId, worldName, source, this.level, created, totals);
        created.writeSchema();
        this.sink = created;
        this.session = fresh;
        this.root = sessionDir;
        this.sawHuman = false;
        this.sawAgent = false;
        this.tracks.clear();
        this.blockDedupe.clear();
        this.inventoryDedupe.clear();
        this.lastEntityTick = 0;
        this.lastCleanupTick = 0;
        RecordSession.countSession();

        JsonObject payload = new JsonObject();
        payload.add("world", identity);
        payload.addProperty("level", this.level.wireName());
        payload.addProperty("source", source);
        payload.addProperty("dir", sessionDir.toString());
        payload.addProperty("state_interval_ticks", this.stateIntervalTicks);
        payload.addProperty("entity_interval_ticks", this.entityIntervalTicks);
        payload.addProperty("entity_radius", entityRadius);
        payload.addProperty("max_total_bytes", created.segments().maxTotalBytes());
        payload.addProperty("max_total_records", created.segments().maxTotalRecords());
        payload.add("cost_model", costModelJson(this.level));
        fresh.emit(RecordType.SESSION_START, payload, current == null ? 0 : current.getTickCount());

        this.enabled = true;
        result.addProperty("started", true);
        result.addProperty("session", fresh.id());
        result.addProperty("level", this.level.wireName());
        result.addProperty("dir", sessionDir.toString());
        return result;
    }

    public synchronized JsonObject stop() {
        JsonObject result = new JsonObject();
        RecordSession current = session;
        if (current == null) {
            enabled = false;
            result.addProperty("stopped", false);
            result.addProperty("reason", "not_running");
            return result;
        }
        JsonObject payload = new JsonObject();
        payload.addProperty("records", current.emitted());
        payload.addProperty("written", sink == null ? 0L : sink.written());
        payload.addProperty("dropped", totals.dropped());
        payload.addProperty("uptime_ms", Math.max(0L, System.currentTimeMillis() - current.startedAtMs()));
        payload.addProperty("source", ServerCapture.sessionSource(sawHuman, sawAgent));
        enabled = false;
        synchronized (current) {
            current.emit(RecordType.SESSION_STOP, payload, 0);
            current.markClosed();
        }
        RecordSink closing = sink;
        if (closing != null) {
            closing.close();
            totals.addDropped(closing.dropped());
        }
        result.addProperty("stopped", true);
        result.addProperty("session", current.id());
        result.addProperty("records", current.emitted());
        result.addProperty("dropped", closing == null ? 0 : closing.dropped());
        result.addProperty("complete", closing != null && closing.finished() && !closing.degraded());
        result.addProperty("dir", root == null ? "" : root.toString());
        session = null;
        sink = null;
        enabled = false;
        tracks.clear();
        return result;
    }

    private void applyCadence(RecordLevel tier) {
        this.stateIntervalTicks = Math.max(1, RecordCost.stateIntervalTicks(tier));
        this.entityIntervalTicks = RecordCost.entityIntervalTicks(tier);
        this.projectileIntervalTicks = RecordCost.projectileIntervalTicks(tier);
        this.entityRadius = tier == RecordLevel.FULL ? 32.0D : 20.0D;
    }

    public void setLevel(RecordLevel tier) {
        this.level = tier == null ? RecordLevel.STANDARD : tier;
        applyCadence(this.level);
    }

    // ---------------------------------------------------------------------
    // Server tick
    // ---------------------------------------------------------------------

    /** Called once per server tick. No-op unless a session is running. */
    public void tickServer(MinecraftServer current) {
        if (!enabled) return;
        RecordSession active = session;
        if (active == null) return;
        this.server = current;
        int tick = current.getTickCount();
        List<ServerPlayer> players = current.getPlayerList().getPlayers();
        int scanned = 0;
        for (ServerPlayer player : players) {
            if ("human".equals(active.source()) && !current.isSingleplayerOwner(player.getGameProfile())) continue;
            if ("agent".equals(active.source()) && (current.isSingleplayerOwner(player.getGameProfile())
                    || !isAgentUsername.test(player.getGameProfile().getName()))) continue;
            if (scanned >= MAX_PLAYERS) break;
            scanned += 1;
            tickPlayer(active, player, tick);
        }
        if (tick - lastCleanupTick >= 200) {
            lastCleanupTick = tick;
            blockDedupe.prune(System.currentTimeMillis());
            inventoryDedupe.prune(System.currentTimeMillis());
            tracks.keySet().removeIf(uuid -> players.stream()
                    .noneMatch(player -> player.getUUID().toString().equals(uuid)));
        }
    }

    private void tickPlayer(RecordSession active, ServerPlayer player, int tick) {
        PlayerTrack track = tracks.computeIfAbsent(player.getUUID().toString(), PlayerTrack::new);
        String role = ServerCapture.roleOf(player, isAgentUsername);
        track.role = role;
        if ("agent".equals(role)) {
            track.sawAgent = true;
            sawAgent = true;
        } else {
            track.sawHuman = true;
            sawHuman = true;
        }

        boolean stateDue = track.lastStateTick < 0 || tick - track.lastStateTick >= stateIntervalTicks;
        if (stateDue && active.isEnabled(RecordType.PLAYER_STATE)) {
            track.lastStateTick = tick;
            JsonObject state = ServerCapture.playerState(player, role, tick);
            state.addProperty("source", role);
            active.emit(RecordType.PLAYER_STATE, state, tick);
            active.emit(RecordType.PLAYER_EFFECTS, ServerCapture.effects(player), tick);
            if (active.level().includes(RecordLevel.STANDARD)) {
                active.emit(RecordType.HELD_ITEMS, ServerCapture.heldItems(player), tick);
            }
            sampleInventory(active, player, track, tick, "periodic", false);
        }

        if (entityIntervalTicks > 0 && (track.lastEntityTick < 0 || tick - track.lastEntityTick >= entityIntervalTicks)) {
            track.lastEntityTick = tick;
            active.emit(RecordType.ENTITY_SNAPSHOT,
                    ServerCapture.entitySnapshot(player, entityRadius, tick), tick);
        }
    }

    // ---------------------------------------------------------------------
    // Inventory
    // ---------------------------------------------------------------------

    /**
     * Compares the live inventory against the cached fingerprint and emits a
     * snapshot on change plus per-slot deltas. The snapshot is throttled (a full
     * 41-slot dump every tick would dominate the budget) but deltas are not: a
     * single item move is always recorded.
     */
    private void sampleInventory(RecordSession active, ServerPlayer player, PlayerTrack track, int tick,
            String cause, boolean forceSnapshot) {
        if (!active.isEnabled(RecordType.INVENTORY_DELTA)) return;
        List<RecordInventory.ItemView> views = ServerCapture.inventoryViews(player);
        String hash = RecordInventory.fingerprint(views);
        if (hash.equals(track.inventoryHash)) return;
        List<RecordInventory.Delta> deltas = RecordInventory.diff(track.inventory, views);
        track.inventory = views;
        boolean first = track.inventoryHash.isEmpty();
        track.inventoryHash = hash;
        if (!"human".equals(active.source()) && !inventoryDedupe.accept(track.uuid + "|" + hash + "|" + cause,
                System.currentTimeMillis())) return;
        if (first || forceSnapshot || active.level() == RecordLevel.FULL
                || (!track.sawHumanSnapshot && deltas.size() > 8)) {
            track.sawHumanSnapshot = true;
            active.emit(RecordType.INVENTORY_SNAPSHOT, ServerCapture.inventorySnapshot(player, cause), tick);
        }
        if (deltas.isEmpty()) return;
        JsonObject payload = new JsonObject();
        payload.add("deltas", ServerCapture.deltaArray(deltas));
        payload.addProperty("cause", cause);
        payload.addProperty("hash", hash);
        active.emit(RecordType.INVENTORY_DELTA, payload, tick);
    }

    /** Explicit inventory checkpoint, used on join, death and container close. */
    public void forceInventory(ServerPlayer player, String cause) {
        RecordSession active = session;
        if (!enabled || active == null || player == null) return;
        PlayerTrack track = tracks.computeIfAbsent(player.getUUID().toString(), PlayerTrack::new);
        int tick = server == null ? 0 : server.getTickCount();
        track.inventoryHash = "";
        sampleInventory(active, player, track, tick, cause, true);
    }

    // ---------------------------------------------------------------------
    // Block events
    // ---------------------------------------------------------------------

    public void recordBlockChange(net.minecraft.server.level.ServerLevel level, net.minecraft.core.BlockPos pos,
            net.minecraft.world.level.block.state.BlockState previous,
            net.minecraft.world.level.block.state.BlockState current, String cause,
            net.minecraft.world.entity.Entity actor, RecordType type) {
        if (!enabled) return;
        RecordSession active = session;
        if (active == null || !active.isEnabled(type)) return;
        String key = level.dimension().location() + "|" + pos.asLong() + "|" + type.wireName();
        if (!blockDedupe.accept(key, System.currentTimeMillis())) return;
        JsonObject payload = new JsonObject();
        payload.add("pos", ServerCapture.blockPos(pos));
        payload.addProperty("previous", ServerCapture.blockId(previous));
        payload.addProperty("current", ServerCapture.blockId(current));
        payload.addProperty("cause", cause);
        payload.addProperty("dimension", level.dimension().location().toString());
        if (actor != null) {
            payload.addProperty("actor_uuid", actor.getUUID().toString());
            payload.addProperty("actor_type", ServerCapture.entityTypeId(actor));
            if (actor instanceof ServerPlayer player) {
                String role = ServerCapture.roleOf(player, isAgentUsername);
                payload.addProperty("actor_role", role);
                payload.addProperty("actor_name", player.getGameProfile().getName());
                if ("human".equals(active.source()) || "agent".equals(active.source())) {
                    payload.add("player_pos", ServerCapture.vec(player.getX(), player.getY(), player.getZ()));
                }
            }
        }
        active.emit(type, payload, server == null ? 0 : server.getTickCount());
    }

    // ---------------------------------------------------------------------
    // Arbitrary events
    // ---------------------------------------------------------------------

    /** Emits a payload for a kind, respecting the tier and the session. */
    public boolean emit(RecordType type, JsonObject payload) {
        RecordSession active = session;
        if (!enabled || active == null) return false;
        return active.emit(type, payload, server == null ? 0 : server.getTickCount());
    }

    /**
     * Agent ingress: one {@code record_*} message from the Agent becomes one
     * record. The payload is stored under {@code agent} with an explicit
     * {@code message_type}, so a future Agent field needs no schema change.
     */
    public boolean recordAgentMessage(String messageType, JsonObject payload) {
        RecordSession active = session;
        if (!enabled || active == null) return false;
        RecordType type = RecordType.fromAgentMessage(messageType);
        if (!active.isEnabled(type)) return false;
        JsonObject body = new JsonObject();
        JsonObject agent = new JsonObject();
        agent.addProperty("message_type", messageType == null ? "" : messageType);
        agent.addProperty("received_at_ms", System.currentTimeMillis());
        if (payload != null) {
            for (String key : payload.keySet()) {
                if ("type".equals(key) || "message_id".equals(key) || "time_ms".equals(key)) continue;
                agent.add(key, payload.get(key));
            }
        }
        body.add("agent", agent);
        return active.emit(type, body, server == null ? 0 : server.getTickCount());
    }

    public void markLabel(String label, JsonObject details) {
        RecordSession active = session;
        if (!enabled || active == null) return;
        JsonObject payload = new JsonObject();
        payload.addProperty("label", ServerCapture.trim(label));
        if (details != null) payload.add("details", details);
        active.emit(RecordType.RECORD_MARKER, payload, server == null ? 0 : server.getTickCount());
    }

    // ---------------------------------------------------------------------
    // Client input
    // ---------------------------------------------------------------------

    /**
     * Client-side input event. Recorded with an explicit {@code source} so a
     * consumer can tell a human keypress from an Agent-driven action.
     */
    public void recordInput(RecordType type, JsonObject payload, String source, int tick) {
        RecordSession active = session;
        if (!enabled || active == null || !active.isEnabled(type)) return;
        if (payload == null) payload = new JsonObject();
        payload.addProperty("source", source == null ? "human" : source);
        active.emit(type, payload, tick);
    }

    /** Called from the client tick when a session is running on an integrated server. */
    public void tickClient(int tick) {
        if (!enabled) return;
        // Client-side periodic work is intentionally empty: per-tick input is
        // pushed by the input hooks, and duplicating it here would double-count.
        lastEntityTick = Math.max(lastEntityTick, 0);
    }

    // ---------------------------------------------------------------------
    // Status and diagnostics
    // ---------------------------------------------------------------------

    public JsonObject status() {
        JsonObject result = new JsonObject();
        result.addProperty("enabled", enabled);
        result.addProperty("level", level.wireName());
        result.addProperty("state_interval_ticks", stateIntervalTicks);
        result.addProperty("entity_interval_ticks", entityIntervalTicks);
        result.addProperty("entity_radius", entityRadius);
        result.addProperty("tracked_players", tracks.size());
        result.addProperty("dropped_total", totals.dropped());
        result.addProperty("written_total", totals.written());
        RecordSession active = session;
        if (active != null) result.add("session", active.status());
        RecordSink writer = sink;
        if (writer != null) result.add("writer", writer.status());
        result.add("block_dedupe", dedupeJson(blockDedupe));
        result.add("inventory_dedupe", dedupeJson(inventoryDedupe));
        return result;
    }

    public JsonObject costTable() {
        JsonObject result = new JsonObject();
        for (String profile : RecordCost.profileNames()) {
            JsonObject row = new JsonObject();
            for (Map.Entry<RecordLevel, RecordCost.Estimate> entry : RecordCost.table(profile).entrySet()) {
                JsonObject value = new JsonObject();
                value.addProperty("records_per_second", entry.getValue().recordsPerSecond);
                value.addProperty("bytes_per_second", entry.getValue().bytesPerSecond);
                value.addProperty("megabytes_per_hour", entry.getValue().megabytesPerHour);
                row.add(entry.getKey().wireName(), value);
            }
            result.add(profile, row);
        }
        return result;
    }

    private static JsonObject costModelJson(RecordLevel tier) {
        JsonObject row = new JsonObject();
        for (String profile : RecordCost.profileNames()) {
            RecordCost.Estimate estimate = RecordCost.estimate(profile, tier);
            JsonObject value = new JsonObject();
            value.addProperty("bytes_per_second", Math.round(estimate.bytesPerSecond));
            value.addProperty("records_per_second", Math.round(estimate.recordsPerSecond * 10.0) / 10.0);
            row.add(profile, value);
        }
        return row;
    }

    private static JsonObject dedupeJson(RecordDedupe dedupe) {
        JsonObject out = new JsonObject();
        out.addProperty("accepted", dedupe.accepted());
        out.addProperty("rejected", dedupe.rejected());
        out.addProperty("window_ms", dedupe.windowMs());
        return out;
    }

    /** A compact summary used by the command output and by tests. */
    public JsonObject summary() {
        JsonObject out = new JsonObject();
        out.addProperty("enabled", enabled);
        out.addProperty("level", level.wireName());
        out.addProperty("records", session == null ? 0L : session.emitted());
        out.addProperty("dropped", totals.dropped());
        out.addProperty("bytes", sink == null ? 0L : sink.bytesWritten());
        return out;
    }

    /** Root directory that a caller should create sessions under. */
    public Path root() {
        return root;
    }

    /** Only used by tests: lets a fake clock drive the tick loop. */
    public List<String> debugTracks() {
        List<String> result = new ArrayList<>();
        for (PlayerTrack track : tracks.values()) {
            result.add(track.uuid + ":" + track.role + ":" + track.inventoryHash);
        }
        return result;
    }

    /** Test hook: expose the block dedupe counters. */
    public long blockDedupeAccepted() {
        return blockDedupe.accepted();
    }
}
