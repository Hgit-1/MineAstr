package com.mineastr.record;

import com.google.gson.JsonObject;
import java.util.ArrayDeque;
import java.util.Deque;
import java.util.Iterator;
import java.util.concurrent.atomic.AtomicLong;

/**
 * Bounded queue in front of the writer.
 *
 * <p>Two independent limits apply: a hard line count and a byte budget. When
 * either is exceeded the oldest line is evicted and counted, and the very next
 * emitted line carries {@code dropped>0}. Eviction is never silent: the writer
 * also emits an explicit {@link RecordType#RECORD_OVERFLOW} marker with the
 * number of evicted lines and the reason, so an offline consumer can tell a
 * dropped window from an idle one.</p>
 *
 * <p>Not thread-safe by design: the server tick and the client tick each own a
 * queue, and the sink serialises on its own lock. Keeping the queue unsynchronised
 * removes the last shared cache line from the hot path.</p>
 */
public final class RecordRing {

    /** Result of an offer, so callers can log a gap exactly once. */
    public record Offer(boolean accepted, int droppedNow, long droppedTotal) {}

    private final int maxLines;
    private final long maxBytes;
    private final Deque<JsonObject> lines = new ArrayDeque<>();
    private final Deque<Integer> sizes = new ArrayDeque<>();
    private long bytes;
    private long droppedTotal;

    public RecordRing(int maxLines, long maxBytes) {
        if (maxLines < 1) throw new IllegalArgumentException("maxLines must be positive");
        if (maxBytes < 1L) throw new IllegalArgumentException("maxBytes must be positive");
        this.maxLines = maxLines;
        this.maxBytes = maxBytes;
    }

    public static RecordRing withMegabyteBudget(int maxLines, int maxMegabytes) {
        return new RecordRing(maxLines, Math.max(1, maxMegabytes) * 1024L * 1024L);
    }

    public Offer offer(JsonObject line, int estimatedBytes) {
        int size = Math.max(1, estimatedBytes);
        if (size > maxBytes) {
            // A single line larger than the whole budget can never be buffered;
            // dropping it keeps the queue usable instead of wedging on one item.
            droppedTotal += 1;
            return new Offer(false, 1, droppedTotal);
        }
        lines.addLast(line);
        sizes.addLast(size);
        bytes += size;
        int droppedNow = 0;
        while (lines.size() > maxLines || bytes > maxBytes) {
            lines.removeFirst();
            Integer removed = sizes.removeFirst();
            bytes -= removed == null ? 0 : removed;
            droppedNow += 1;
        }
        droppedTotal += droppedNow;
        return new Offer(true, droppedNow, droppedTotal);
    }

    /** Removes up to {@code limit} lines, oldest first, into {@code into}. */
    public int drainTo(java.util.List<JsonObject> into, int limit) {
        int moved = 0;
        while (!lines.isEmpty() && moved < limit) {
            into.add(lines.removeFirst());
            Integer removed = sizes.removeFirst();
            bytes -= removed == null ? 0 : removed;
            moved += 1;
        }
        return moved;
    }

    public int size() {
        return lines.size();
    }

    public long bytes() {
        return bytes;
    }

    public long droppedTotal() {
        return droppedTotal;
    }

    public boolean isEmpty() {
        return lines.isEmpty();
    }

    public void clear() {
        lines.clear();
        sizes.clear();
        bytes = 0L;
    }

    public int maxLines() {
        return maxLines;
    }

    public long maxBytes() {
        return maxBytes;
    }

    /**
     * A per-process total across client and server rings, so the status command
     * can report one number.
     */
    public static final class Totals {
        private final AtomicLong dropped = new AtomicLong();
        private final AtomicLong written = new AtomicLong();

        public void addDropped(long count) {
            if (count > 0) dropped.addAndGet(count);
        }

        public void addWritten(long count) {
            if (count > 0) written.addAndGet(count);
        }

        public long dropped() {
            return dropped.get();
        }

        public long written() {
            return written.get();
        }
    }

    /** Iterates oldest-first without removing; used only by tests and status. */
    Iterator<JsonObject> peekIterator() {
        return lines.iterator();
    }
}
