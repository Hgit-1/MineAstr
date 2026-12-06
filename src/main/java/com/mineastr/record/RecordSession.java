package com.mineastr.record;

import com.google.gson.JsonObject;
import java.time.Instant;
import java.time.ZoneOffset;
import java.time.format.DateTimeFormatter;
import java.util.Locale;
import java.util.UUID;
import java.util.concurrent.atomic.AtomicLong;

/**
 * One recording session: identity, sequence numbering, and the write path.
 *
 * <p>Everything that ends up on disk goes through {@link #emit}. A session owns
 * one {@link RecordSink} and therefore one writer thread, but it is used from
 * both the server tick and the client tick. The shared parts are atomic counters
 * and a bounded ring; nothing is locked on the hot path.</p>
 */
public final class RecordSession {

    private static final DateTimeFormatter FILE_STAMP =
            DateTimeFormatter.ofPattern("yyyyMMdd-HHmmss", Locale.ROOT).withZone(ZoneOffset.UTC);

    private final String id;
    private final String worldId;
    private final String worldName;
    private final String source;
    private final RecordLevel level;
    private final RecordSink sink;
    private final RecordRing.Totals totals;
    private final AtomicLong sequence = new AtomicLong();
    private final long startedAtMs;
    private volatile int lastTick;
    private volatile boolean closed;

    public RecordSession(String worldId, String worldName, String source, RecordLevel level,
            RecordSink sink, RecordRing.Totals totals) {
        this.id = UUID.randomUUID().toString();
        this.worldId = worldId == null ? "unknown" : worldId;
        this.worldName = worldName == null ? "" : worldName;
        this.source = source == null ? "unknown" : source;
        this.level = level;
        this.sink = sink;
        this.totals = totals == null ? new RecordRing.Totals() : totals;
        this.startedAtMs = System.currentTimeMillis();
    }

    public static String shortHash(String value) {
        int hash = value == null ? 0 : value.hashCode();
        return Integer.toHexString(hash & 0x7fffffff);
    }

    /** Session directory name: world, start time and source, as the brief requires. */
    public static String directoryName(String worldId, String source) {
        String safeWorld = (worldId == null ? "unknown" : worldId).replaceAll("[^A-Za-z0-9._-]", "_");
        if (safeWorld.length() > 48) safeWorld = safeWorld.substring(0, 48);
        String safeSource = (source == null ? "unknown" : source).replaceAll("[^A-Za-z0-9._-]", "_");
        return safeWorld + "_" + FILE_STAMP.format(Instant.now()) + "_" + safeSource + "_" + UUID.randomUUID();
    }

    public String id() {
        return id;
    }

    public String worldId() {
        return worldId;
    }

    public String worldName() {
        return worldName;
    }

    public String source() {
        return source;
    }

    public RecordLevel level() {
        return level;
    }

    public RecordSink sink() {
        return sink;
    }

    public long startedAtMs() {
        return startedAtMs;
    }

    public boolean closed() {
        return closed;
    }

    public long nextSequence() {
        return sequence.incrementAndGet();
    }

    public long emitted() {
        return sequence.get();
    }

    /**
     * Builds the envelope for one line. Called on the game thread, so it does no
     * I/O and allocates only the objects the caller already needs.
     */
    public JsonObject envelope(long seq, int tick) {
        if (tick > 0) lastTick = tick;
        return RecordLine.envelope(id, worldId, source, level, seq,
                System.currentTimeMillis(), System.nanoTime(), tick > 0 ? tick : lastTick, 0);
    }

    /** Emits one record. Returns false when the tier filters the kind out. */
    public boolean emit(RecordType type, JsonObject payload) {
        return emit(type, payload, 0);
    }

    public synchronized boolean emit(RecordType type, JsonObject payload, int tick) {
        if (closed || type == null) return false;
        if (!type.enabledAt(level)) return false;
        JsonObject envelope = envelope(nextSequence(), tick);
        JsonObject line = RecordLine.typed(envelope, type, payload);
        sink.submit(line, type);
        totals.addWritten(1);
        return true;
    }

    public boolean isEnabled(RecordType type) {
        return !closed && type != null && type.enabledAt(level);
    }

    public synchronized void markClosed() {
        closed = true;
    }

    public JsonObject status() {
        JsonObject status = sink.status();
        status.addProperty("session", id);
        status.addProperty("world", worldId);
        status.addProperty("world_name", worldName);
        status.addProperty("source", source);
        status.addProperty("level", level.wireName());
        status.addProperty("started_at_ms", startedAtMs);
        status.addProperty("records", sequence.get());
        status.addProperty("uptime_ms", Math.max(0L, System.currentTimeMillis() - startedAtMs));
        return status;
    }

    private static final AtomicLong SESSIONS = new AtomicLong();

    public static long sessionsStarted() {
        return SESSIONS.get();
    }

    static void countSession() {
        SESSIONS.incrementAndGet();
    }
}
