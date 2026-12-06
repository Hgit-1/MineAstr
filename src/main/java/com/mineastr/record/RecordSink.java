package com.mineastr.record;

import com.google.gson.JsonObject;
import java.io.BufferedOutputStream;
import java.io.IOException;
import java.io.OutputStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardOpenOption;
import java.util.ArrayList;
import java.util.List;
import java.util.Locale;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicLong;
import java.util.concurrent.locks.LockSupport;

/**
 * Asynchronous JSONL writer with batch flush and rolling segments.
 *
 * <p>Threading contract:</p>
 * <ul>
 *   <li>Game threads call {@link #submit}; the only shared state touched is a
 *       bounded {@link RecordRing} and one atomic counter.</li>
 *   <li>One daemon writer thread owns the file handles, the
 *       {@link RecordSegments} accounting and the flush timer.</li>
 *   <li>Serialisation runs on the writer thread, so a Gson call never lands in
 *       the tick budget.</li>
 * </ul>
 *
 * <p>Back-pressure is by eviction, not by blocking: an overflowing ring drops
 * the oldest lines and the writer emits a {@link RecordType#RECORD_OVERFLOW}
 * line with the exact count. A stalled disk therefore costs data on disk but
 * never a frozen server tick.</p>
 */
public final class RecordSink implements AutoCloseable {

    /** Flush cadence; also the maximum time an unflushed line can sit in memory. */
    private static final long FLUSH_INTERVAL_MS = 250L;
    /** Bytes accumulated before an early flush, so bursts reach disk quickly. */
    private static final int FLUSH_BYTES = 64 * 1024;
    /** Max lines serialised per writer wake-up, so one wake never starves the loop. */
    private static final int DRAIN_BATCH = 512;
    private static final int RING_LINES = 8192;
    private static final int RING_MEGABYTES = 32;

    private final Path directory;
    private final RecordSegments segments;
    private final RecordRing ring = RecordRing.withMegabyteBudget(RING_LINES, RING_MEGABYTES);
    private final AtomicLong submitted = new AtomicLong();
    private final AtomicLong written = new AtomicLong();
    private final AtomicLong bytesWritten = new AtomicLong();
    private final AtomicLong dropped = new AtomicLong();
    private final AtomicBoolean running = new AtomicBoolean(true);
    private final Thread writer;

    private volatile String lastError;
    private volatile boolean degraded;
    private volatile int currentSegment;
    private OutputStream out;

    public RecordSink(Path directory, RecordSegments segments) {
        this.directory = directory;
        this.segments = segments;
        this.writer = new Thread(this::loop, "MineAstr-RecordWriter");
        this.writer.setDaemon(true);
        this.writer.setPriority(Thread.MIN_PRIORITY);
    }

    public void start() throws IOException {
        Files.createDirectories(directory);
        this.writer.start();
    }

    public Path directory() {
        return directory;
    }

    /** Non-blocking; safe on the server and client tick. */
    public boolean submit(JsonObject line, RecordType type) {
        synchronized (ring) {
            if (!running.get()) return false;
            submitted.incrementAndGet();
            int estimated = RecordLine.estimateBytes(type, line.size());
            RecordRing.Offer offer = ring.offer(line, estimated);
            dropped.addAndGet(offer.droppedNow());
            if (!offer.accepted()) return false;
        }
        LockSupport.unpark(writer);
        return true;
    }

    private void loop() {
        List<JsonObject> batch = new ArrayList<>(DRAIN_BATCH);
        long lastFlush = System.currentTimeMillis();
        int pendingBytes = 0;
        long reportedEvicted = 0;
        while (true) {
            batch.clear();
            long evicted;
            synchronized (ring) {
                if (!running.get() && ring.isEmpty()) break;
                ring.drainTo(batch, DRAIN_BATCH);
                evicted = ring.droppedTotal();
            }
            if (batch.isEmpty()) {
                if (pendingBytes > 0 && System.currentTimeMillis() - lastFlush >= FLUSH_INTERVAL_MS) {
                    flushQuietly();
                    lastFlush = System.currentTimeMillis();
                    pendingBytes = 0;
                }
                LockSupport.parkNanos(50_000_000L);
                continue;
            }
            int persisted = 0;
            for (JsonObject line : batch) {
                int size = writeLine(line);
                if (size < 0) break;
                pendingBytes += size;
                persisted++;
            }
            written.addAndGet(persisted);
            dropped.addAndGet(batch.size() - persisted);
            if (evicted > reportedEvicted) {
                emitOverflow(evicted - reportedEvicted);
                reportedEvicted = evicted;
            }
            if (pendingBytes >= FLUSH_BYTES || System.currentTimeMillis() - lastFlush >= FLUSH_INTERVAL_MS) {
                flushQuietly();
                lastFlush = System.currentTimeMillis();
                pendingBytes = 0;
            }
        }
        flushQuietly();
        closeQuietly();
    }

    private int writeLine(JsonObject line) {
        if (degraded) return -1;
        try {
            ensureSegment();
            byte[] encoded = RecordLine.toBytes(line);
            out.write(encoded);
            RecordSegments.Decision decision = segments.append(encoded.length, 1L);
            bytesWritten.addAndGet(encoded.length);
            if (decision.rotate()) {
                flushQuietly();
                segments.closeCurrent();
                closeCurrent();
            }
            if (!decision.prune().isEmpty()) prune(decision.prune());
            return encoded.length;
        } catch (IOException error) {
            degrade("写盘失败：" + error.getMessage());
            return -1;
        }
    }

    private void ensureSegment() throws IOException {
        if (out != null) return;
        Files.createDirectories(directory);
        if (segments.segmentCount() == 0 || segments.segments().get(segments.segmentCount() - 1).closed()) {
            currentSegment = segments.open();
            Path file = directory.resolve(fileName(currentSegment));
            out = new BufferedOutputStream(Files.newOutputStream(file, StandardOpenOption.CREATE,
                    StandardOpenOption.APPEND), 16 * 1024);
        }
    }

    static String fileName(int index) {
        return String.format(Locale.ROOT, "%04d.jsonl", index);
    }

    private void prune(List<RecordSegments.Segment> doomed) {
        segments.forget(doomed);
        for (RecordSegments.Segment segment : doomed) {
            Path file = directory.resolve(fileName(segment.index()));
            try {
                long freed = Files.deleteIfExists(file) ? segment.bytes() : 0L;
                emitPruned(segment, freed);
            } catch (IOException error) {
                lastError = "删除旧分片失败：" + error.getMessage();
            }
        }
    }

    private void emitOverflow(long evicted) {
        JsonObject payload = new JsonObject();
        payload.addProperty("dropped", evicted);
        payload.addProperty("reason", "in_memory_ring_full");
        payload.addProperty("ring_lines", ring.maxLines());
        payload.addProperty("ring_bytes", ring.maxBytes());
        JsonObject envelope = new JsonObject();
        envelope.addProperty("v", RecordLine.SCHEMA);
        envelope.addProperty("seq", written.get());
        envelope.addProperty("session", "overflow");
        envelope.addProperty("src", "recorder");
        envelope.addProperty("lvl", "minimal");
        envelope.addProperty("t_ms", System.currentTimeMillis());
        envelope.addProperty("t_ns", System.nanoTime());
        envelope.addProperty("tick", 0);
        writeLine(RecordLine.typed(envelope, RecordType.RECORD_OVERFLOW, payload));
    }

    private void emitPruned(RecordSegments.Segment segment, long freedBytes) {
        JsonObject payload = new JsonObject();
        payload.addProperty("segment", segment.index());
        payload.addProperty("records", segment.records());
        payload.addProperty("bytes", freedBytes);
        payload.addProperty("reason", "retention_budget");
        payload.addProperty("max_total_bytes", segments.maxTotalBytes());
        payload.addProperty("max_total_records", segments.maxTotalRecords());
        JsonObject envelope = new JsonObject();
        envelope.addProperty("v", RecordLine.SCHEMA);
        envelope.addProperty("seq", written.get());
        envelope.addProperty("session", "retention");
        envelope.addProperty("src", "recorder");
        envelope.addProperty("lvl", "minimal");
        envelope.addProperty("t_ms", System.currentTimeMillis());
        envelope.addProperty("t_ns", System.nanoTime());
        envelope.addProperty("tick", 0);
        writeLine(RecordLine.typed(envelope, RecordType.SEGMENT_PRUNED, payload));
    }

    private void flushQuietly() {
        if (out == null) return;
        try {
            out.flush();
        } catch (IOException error) {
            degrade("刷新失败：" + error.getMessage());
        }
    }

    private void closeCurrent() {
        if (out == null) return;
        try {
            out.close();
        } catch (IOException ignored) {
            // A close failure after a successful flush cannot lose flushed lines.
        }
        out = null;
    }

    private void closeQuietly() {
        closeCurrent();
    }

    private void degrade(String message) {
        if (degraded) return;
        degraded = true;
        lastError = message;
        closeCurrent();
    }

    /** Writes the schema file beside the segments. */
    public void writeSchema() {
        try {
            Files.createDirectories(directory);
            Files.writeString(directory.resolve("record-schema.json"), RecordSchema.toJson(),
                    StandardCharsets.UTF_8, StandardOpenOption.CREATE, StandardOpenOption.TRUNCATE_EXISTING);
        } catch (IOException error) {
            lastError = "写入 schema 失败：" + error.getMessage();
        }
    }

    @Override
    public void close() {
        if (!running.compareAndSet(true, false)) return;
        LockSupport.unpark(writer);
        try {
            writer.join(2000L);
        } catch (InterruptedException interrupted) {
            Thread.currentThread().interrupt();
        }
        // Anything still queued after the join is counted, never silently lost.
        synchronized (ring) {
            dropped.addAndGet(ring.size());
            ring.clear();
        }
    }

    public boolean finished() {
        return !writer.isAlive();
    }

    public long submitted() {
        return submitted.get();
    }

    public long written() {
        return written.get();
    }

    public long bytesWritten() {
        return bytesWritten.get();
    }

    public long dropped() {
        return dropped.get();
    }

    public String lastError() {
        return lastError;
    }

    public boolean degraded() {
        return degraded;
    }

    public RecordSegments segments() {
        return segments;
    }

    public JsonObject status() {
        JsonObject status = new JsonObject();
        status.addProperty("dir", directory.toString());
        status.addProperty("running", running.get());
        status.addProperty("degraded", degraded);
        status.addProperty("submitted", submitted.get());
        status.addProperty("written", written.get());
        status.addProperty("bytes_written", bytesWritten.get());
        status.addProperty("dropped", dropped.get());
        synchronized (ring) {
            status.addProperty("queued", ring.size());
            status.addProperty("queued_bytes", ring.bytes());
        }
        status.addProperty("segments", segments.segmentCount());
        status.addProperty("segment_bytes", segments.totalBytes());
        status.addProperty("segment_records", segments.totalRecords());
        status.addProperty("max_total_bytes", segments.maxTotalBytes());
        status.addProperty("max_total_records", segments.maxTotalRecords());
        if (lastError != null) status.addProperty("last_error", lastError);
        return status;
    }
}
