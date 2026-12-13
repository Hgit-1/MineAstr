package com.mineastr;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.List;
import java.util.function.Predicate;
import net.minecraft.core.BlockPos;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.server.MinecraftServer;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.server.level.ServerPlayer;
import net.minecraft.world.entity.Entity;
import net.minecraft.world.entity.LivingEntity;
import net.minecraft.world.entity.item.ItemEntity;
import net.minecraft.world.entity.monster.Enemy;
import net.minecraft.world.phys.AABB;
import net.minecraft.world.level.block.state.BlockState;

/**
 * Server-side half of the rich observation channel.
 *
 * <p>The Mineflayer client can only observe what the vanilla protocol happens to
 * encode, and on a modded NeoForge server that means the block/entity stream is
 * incomplete and inventory data is degraded. This class batches the events the
 * server already knows about (block break/place plus a periodic nearby-entity
 * scan) and posts them to the Agent's {@code /observation} endpoint, so the Agent
 * can stop polling for them.</p>
 *
 * <p>It is strictly opt-in: when {@code agentRichObservationEnabled} is false the
 * only cost is one boolean check per hook. Nothing is persisted, nothing is
 * mutated in the world, and no new authority is granted to the Agent.</p>
 */
final class MineAstrObservationStream {
    /** Block changes are cheap to accumulate; 128 is several seconds of digging. */
    private static final int MAX_PENDING_BLOCK_CHANGES = 128;
    private static final int MAX_ENTITIES = 64;
    /** Wall-clock flush cadence. 200 ms keeps drop-item latency under one tick budget. */
    private static final long FLUSH_INTERVAL_MS = 200L;
    private static final double ENTITY_RADIUS = 16.0D;
    private static final int MAX_NAME_CHARS = 96;

    private final ArrayDeque<JsonObject> pendingBlockChanges = new ArrayDeque<>();
    private volatile long nextFlushAtMs;
    private volatile boolean stopped;
    private volatile int droppedBatches;
    private volatile int sentBatches;

    /** Cheap guard so a disabled feature never allocates on the server tick. */
    boolean enabled() {
        return MineAstrConfig.AGENT_RICH_OBSERVATION_ENABLED.getAsBoolean();
    }

    void reset() {
        synchronized (pendingBlockChanges) {
            pendingBlockChanges.clear();
        }
        nextFlushAtMs = 0L;
        stopped = false;
        droppedBatches = 0;
        sentBatches = 0;
    }

    void stop() {
        stopped = true;
        reset();
    }

    /**
     * Records one block transition. Coordinates are absolute; the Agent decides
     * whether the cell is inside its 16x16x16 census window.
     */
    void recordBlockChange(ServerLevel level, BlockPos position, BlockState previous, BlockState current,
            String change) {
        if (!enabled() || stopped || level == null || position == null) return;
        JsonObject entry = new JsonObject();
        entry.addProperty("x", position.getX());
        entry.addProperty("y", position.getY());
        entry.addProperty("z", position.getZ());
        entry.addProperty("name", blockId(current));
        entry.addProperty("previous_name", previous == null ? null : blockId(previous));
        entry.addProperty("change", change == null ? "server_update" : change);
        entry.addProperty("dimension", level.dimension().location().toString());
        synchronized (pendingBlockChanges) {
            pendingBlockChanges.addLast(entry);
            while (pendingBlockChanges.size() > MAX_PENDING_BLOCK_CHANGES) {
                pendingBlockChanges.removeFirst();
                droppedBatches += 1;
            }
        }
    }

    /** Called from the server tick hook; flushes at most five times per second. */
    void tick(MinecraftServer server, Predicate<String> isAgentUsername) {
        if (!enabled() || stopped || server == null) return;
        long now = System.currentTimeMillis();
        if (now < nextFlushAtMs) return;
        nextFlushAtMs = now + FLUSH_INTERVAL_MS;
        ServerPlayer player = findAgent(server, isAgentUsername);
        if (player == null) {
            // Without a live Agent session there is nobody to consume the data;
            // dropping it is correct and prevents unbounded growth.
            synchronized (pendingBlockChanges) {
                pendingBlockChanges.clear();
            }
            return;
        }
        JsonObject payload = new JsonObject();
        payload.addProperty("tick", server.getTickCount());
        payload.addProperty("dimension", player.serverLevel().dimension().location().toString());
        JsonArray changes = new JsonArray();
        synchronized (pendingBlockChanges) {
            while (!pendingBlockChanges.isEmpty()) changes.add(pendingBlockChanges.removeFirst());
        }
        payload.add("block_changes", changes);
        payload.add("entities", entitySnapshot(player));
        MineAstr.bridge().pushObservation(payload);
        sentBatches += 1;
    }

    JsonObject status() {
        JsonObject result = new JsonObject();
        result.addProperty("enabled", enabled());
        // ArrayDeque is not thread-safe; the server tick and the status query can
        // race, so read the size under the same lock the writer uses.
        synchronized (pendingBlockChanges) {
            result.addProperty("pending_block_changes", pendingBlockChanges.size());
        }
        result.addProperty("sent_batches", sentBatches);
        result.addProperty("dropped_entries", droppedBatches);
        result.addProperty("flush_interval_ms", FLUSH_INTERVAL_MS);
        return result;
    }

    private static ServerPlayer findAgent(MinecraftServer server, Predicate<String> isAgentUsername) {
        List<ServerPlayer> players = server.getPlayerList().getPlayers();
        for (ServerPlayer player : players) {
            if (isAgentUsername.test(player.getGameProfile().getName())) return player;
        }
        return null;
    }

    /**
     * Nearby entities with the fields the protocol client cannot decode reliably:
     * real entity type ids, vanilla health, and whether the mob is hostile.
     */
    private static JsonArray entitySnapshot(ServerPlayer player) {
        JsonArray result = new JsonArray();
        ServerLevel level = player.serverLevel();
        AABB range = player.getBoundingBox().inflate(ENTITY_RADIUS);
        List<Entity> nearby = new ArrayList<>(level.getEntities(player, range, candidate -> candidate != player));
        nearby.sort((left, right) -> Double.compare(
                left.distanceToSqr(player), right.distanceToSqr(player)));
        for (int index = 0; index < Math.min(MAX_ENTITIES, nearby.size()); index++) {
            Entity entity = nearby.get(index);
            JsonObject entry = new JsonObject();
            entry.addProperty("id", entity.getId());
            entry.addProperty("type", BuiltInRegistries.ENTITY_TYPE.getKey(entity.getType()).toString());
            String name = entity.hasCustomName() ? entity.getCustomName().getString() : null;
            entry.addProperty("name", name == null ? null : trim(name));
            entry.addProperty("x", round(entity.getX()));
            entry.addProperty("y", round(entity.getY()));
            entry.addProperty("z", round(entity.getZ()));
            entry.addProperty("hostile", entity instanceof Enemy);
            entry.addProperty("player", entity instanceof ServerPlayer);
            if (entity instanceof LivingEntity living) {
                entry.addProperty("health", round(living.getHealth()));
            }
            if (entity instanceof ItemEntity item) {
                entry.addProperty("item_id", BuiltInRegistries.ITEM.getKey(item.getItem().getItem()).toString());
                entry.addProperty("item_count", item.getItem().getCount());
            }
            result.add(entry);
        }
        return result;
    }

    private static String blockId(BlockState state) {
        if (state == null) return "air";
        return BuiltInRegistries.BLOCK.getKey(state.getBlock()).toString();
    }

    private static double round(double value) {
        return Math.round(value * 10_000.0D) / 10_000.0D;
    }

    private static String trim(String value) {
        String stripped = value == null ? "" : value.strip();
        return stripped.length() > MAX_NAME_CHARS ? stripped.substring(0, MAX_NAME_CHARS) : stripped;
    }
}
