package com.mineastr.record;

import java.util.LinkedHashMap;
import java.util.Map;

/**
 * Duplicate suppression for bursty events, plus gap detection.
 *
 * <p>Two different problems are solved here:</p>
 * <ul>
 *   <li><b>Duplicates.</b> A single break can arrive as both {@code BreakEvent}
 *       and a block-state transition, and an inventory change can be echoed by
 *       the server and the client. {@link #accept} drops a key seen within the
 *       window, which is why record counts match world edits instead of double
 *       counting them.</li>
 *   <li><b>Gaps.</b> Every record carries a monotonic {@code seq}. A consumer can
 *       detect a lost window without trusting wall-clock time, and the recorder
 *       itself emits a {@link RecordType#RECORD_GAP} line when a ring evicted
 *       anything.</li>
 * </ul>
 *
 * <p>This is pure logic so the de-duplication rule (window, key, capacity) is
 * unit-tested without the game.</p>
 */
public final class RecordDedupe {

    private final Map<String, Long> seenAtMs = new LinkedHashMap<>();
    private final long windowMs;
    private final int capacity;
    private long accepted;
    private long rejected;

    public RecordDedupe(long windowMs, int capacity) {
        if (windowMs < 0L) throw new IllegalArgumentException("windowMs must be >= 0");
        if (capacity < 1) throw new IllegalArgumentException("capacity must be positive");
        this.windowMs = windowMs;
        this.capacity = capacity;
    }

    public static RecordDedupe forBlockEvents() {
        // 250 ms covers a break arriving through two event paths in the same tick.
        return new RecordDedupe(250L, 512);
    }

    public static RecordDedupe forInventory() {
        return new RecordDedupe(80L, 256);
    }

    /**
     * @return true when this key has not been seen within the window and should
     *         be recorded.
     */
    public boolean accept(String key, long nowMs) {
        if (key == null || key.isEmpty()) {
            accepted += 1;
            return true;
        }
        Long previous = seenAtMs.get(key);
        if (previous != null && nowMs - previous < windowMs) {
            rejected += 1;
            return false;
        }
        seenAtMs.put(key, nowMs);
        accepted += 1;
        while (seenAtMs.size() > capacity) {
            String oldest = seenAtMs.keySet().iterator().next();
            seenAtMs.remove(oldest);
        }
        return true;
    }

    /** Drops entries older than the window; called periodically to bound memory. */
    public int prune(long nowMs) {
        int before = seenAtMs.size();
        seenAtMs.entrySet().removeIf(entry -> nowMs - entry.getValue() >= windowMs);
        return before - seenAtMs.size();
    }

    public long accepted() {
        return accepted;
    }

    public long rejected() {
        return rejected;
    }

    public int size() {
        return seenAtMs.size();
    }

    public void clear() {
        seenAtMs.clear();
    }

    public long windowMs() {
        return windowMs;
    }
}
