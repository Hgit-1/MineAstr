package com.mineastr;

import com.google.gson.JsonObject;
import java.util.UUID;
import net.minecraft.core.HolderLookup;
import net.minecraft.nbt.CompoundTag;
import net.minecraft.server.MinecraftServer;
import net.minecraft.world.level.saveddata.SavedData;

/** Current run's server-side journal. Tokens are deliberately not persisted. */
final class MineAstrSurvivalProgress extends SavedData {
    static final int ACTION_LIMIT = 1200;
    static final long RUN_LIMIT_MS = 8 * 60 * 60 * 1000L;
    private final CompoundTag root;

    private MineAstrSurvivalProgress() { this(new CompoundTag()); }
    private MineAstrSurvivalProgress(CompoundTag tag) { root = tag; }

    static MineAstrSurvivalProgress get(MinecraftServer server) {
        return server.overworld().getDataStorage().computeIfAbsent(new SavedData.Factory<>(
                MineAstrSurvivalProgress::new, (tag, lookup) -> new MineAstrSurvivalProgress(tag)),
                "mineastr_survival_progress");
    }

    @Override public CompoundTag save(CompoundTag tag, HolderLookup.Provider registries) { return root.copy(); }

    void begin(String run, UUID bot) {
        if (run.equals(root.getString("run"))) {
            if (!root.hasUUID("bot") || !root.getUUID("bot").equals(bot)) {
                throw new IllegalStateException("存档记录绑定的是另一 Bot");
            }
            return;
        }
        root.putString("run", run);
        root.putUUID("bot", bot);
        root.putLong("deadline", System.currentTimeMillis() + RUN_LIMIT_MS);
        root.putInt("remaining", ACTION_LIMIT);
        root.putInt("deaths", 0);
        root.put("marks", new CompoundTag());
        root.remove("lethal_dragon");
        root.remove("last_task");
        root.remove("credits_pending");
        setDirty();
    }

    boolean current(String id) { return id.equals(root.getString("run")); }
    String lastTask() { return root.getString("last_task"); }
    boolean expired() { return System.currentTimeMillis() >= root.getLong("deadline"); }
    int remaining() { return root.getInt("remaining"); }

    void charge(String task) {
        if (expired() || remaining() <= 0) throw new IllegalStateException("服务端生存运行预算已耗尽");
        if (lastTask().equals(task)) throw new IllegalStateException("动作 ID 已提交；请先核对结果");
        root.putInt("remaining", remaining() - 1);
        root.putString("last_task", task);
        setDirty();
    }

    void fenced() { root.remove("last_task"); setDirty(); }
    boolean has(String mark) { return root.getCompound("marks").contains(mark); }
    void mark(String mark, long gameTime) {
        if (has(mark)) return;
        root.getCompound("marks").putLong(mark, gameTime);
        setDirty();
    }
    JsonObject marks() {
        var result = new JsonObject();
        var marks = root.getCompound("marks");
        for (var key : marks.getAllKeys()) result.addProperty(key, marks.getLong(key));
        return result;
    }
    int deaths() { return root.getInt("deaths"); }
    void died() {
        root.putInt("deaths", deaths() + 1);
        setCreditsPending(false);
        setDirty();
    }
    void lethal(UUID dragon) { root.putUUID("lethal_dragon", dragon); setDirty(); }
    boolean lethalByBot(UUID dragon) { return root.hasUUID("lethal_dragon") && dragon.equals(root.getUUID("lethal_dragon")); }
    boolean creditsPending() { return root.getBoolean("credits_pending"); }
    void setCreditsPending(boolean pending) { root.putBoolean("credits_pending", pending); setDirty(); }
}
