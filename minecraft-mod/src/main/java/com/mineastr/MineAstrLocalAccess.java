package com.mineastr;

import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.UUID;
import net.minecraft.server.MinecraftServer;
import net.minecraft.world.level.storage.LevelResource;

/** Local permissions live in client configuration, never in a downloaded save. */
final class MineAstrLocalAccess {
    enum Mode { OFF, COMPANION, SURVIVAL }
    private record Grant(MinecraftServer server, String key, Mode mode) {}
    private static volatile Grant current;

    private static String key(MinecraftServer server, String id) {
        String identity = server.getWorldPath(LevelResource.ROOT).toAbsolutePath().normalize() + "/" + id;
        return UUID.nameUUIDFromBytes(identity.getBytes(StandardCharsets.UTF_8)).toString();
    }

    static void load(MinecraftServer server) {
        if (server.isDedicatedServer() || server.isPublished()) return;
        var entries = MineAstrClientConfig.LOCAL_AGENT_WORLDS.get();
        String id = entries.isEmpty() ? null : MineAstrSurvival.WorldId.existing(server);
        String key = id == null ? "" : key(server, id);
        Mode mode = entries.contains(key + ":SURVIVAL") ? Mode.SURVIVAL
                : entries.contains(key + ":COMPANION") ? Mode.COMPANION : Mode.OFF;
        current = new Grant(server, key, mode);
    }

    static Mode mode(MinecraftServer server) {
        var grant = current;
        return grant != null && server == grant.server && !server.isDedicatedServer() && !server.isPublished()
                ? grant.mode : Mode.OFF;
    }

    static boolean enabled(MinecraftServer server) {
        var grant = current;
        if (server == null || server.isDedicatedServer() || server.isPublished()) return false;
        if (mode(server) != Mode.OFF) return true;
        return MineAstrConfig.ENABLE_SINGLEPLAYER_SURVIVAL.getAsBoolean()
                && !(grant != null && grant.server == server
                && MineAstrClientConfig.LOCAL_AGENT_WORLDS.get().contains(grant.key + ":OFF"));
    }

    static void clear(MinecraftServer server) {
        if (current != null && current.server == server) current = null;
    }

    static void select(MinecraftServer server, Mode mode) {
        var grant = current;
        if (grant == null || server != grant.server || server.isPublished() || server.isDedicatedServer()) {
            throw new IllegalStateException("请在未开放局域网的单人存档中设置");
        }
        var entries = new ArrayList<String>(MineAstrClientConfig.LOCAL_AGENT_WORLDS.get());
        String key = grant.key.isEmpty() ? key(server, MineAstrSurvival.WorldId.get(server)) : grant.key;
        entries.removeIf(entry -> entry.startsWith(key + ":"));
        entries.add(key + ":" + mode);
        MineAstrClientConfig.LOCAL_AGENT_WORLDS.set(entries);
        MineAstrClientConfig.SPEC.save();
        current = new Grant(server, key, mode);
        var bridge = MineAstr.bridge();
        if (mode == Mode.OFF) {
            bridge.closePrivateAgent();
            if (!MineAstrClientConfig.LOCAL_WORLD_SERVER_ENABLED.getAsBoolean()) bridge.stop();
        } else if (!bridge.isStarted()) {
            bridge.start(server);
        } else {
            bridge.startPrivateAgent(server);
        }
    }
}
