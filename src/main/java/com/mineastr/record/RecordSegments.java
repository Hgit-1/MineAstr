package com.mineastr.record;

import java.util.ArrayList;
import java.util.Comparator;
import java.util.List;

/**
 * Pure segment accounting for the on-disk rolling log.
 *
 * <p>A session writes numbered segments ({@code 0001.jsonl}, {@code 0002.jsonl},
 * ...). Two budgets apply across the whole session: total bytes and total
 * records. When a new segment would exceed either, the oldest closed segment is
 * retired. Retirement is reported by the caller as a
 * {@link RecordType#SEGMENT_PRUNED} line, so the loss is explicit and countable
 * rather than invisible.</p>
 *
 * <p>No file I/O happens here, which is what makes the policy unit-testable:
 * the sink asks "may I open segment N?" and the answer depends only on numbers.</p>
 */
public final class RecordSegments {

    /** One segment's accounting. */
    public record Segment(int index, long bytes, long records, boolean closed) {}

    /** What the caller should do before appending {@code incomingBytes}. */
    public record Decision(boolean rotate, List<Segment> prune) {}

    private final long maxTotalBytes;
    private final long maxTotalRecords;
    private final long maxSegmentBytes;
    private final List<Segment> segments = new ArrayList<>();
    private int nextIndex = 1;

    public RecordSegments(long maxTotalBytes, long maxTotalRecords, long maxSegmentBytes) {
        if (maxTotalBytes < 1024L) throw new IllegalArgumentException("maxTotalBytes too small");
        if (maxTotalRecords < 1L) throw new IllegalArgumentException("maxTotalRecords must be positive");
        if (maxSegmentBytes < 1024L) throw new IllegalArgumentException("maxSegmentBytes too small");
        this.maxTotalBytes = maxTotalBytes;
        this.maxTotalRecords = maxTotalRecords;
        this.maxSegmentBytes = Math.min(maxSegmentBytes, maxTotalBytes);
    }

    public static RecordSegments defaults() {
        return new RecordSegments(2L * 1024 * 1024 * 1024, 5_000_000L, 256L * 1024 * 1024);
    }

    /**
     * Registers a new open segment and returns its index. Callers open the file
     * of that index; the accounting starts at zero bytes.
     */
    public int open() {
        int index = nextIndex++;
        segments.add(new Segment(index, 0L, 0L, false));
        return index;
    }

    /** Every segment is closed by an explicit close, so a crash leaves the last one open. */
    public void closeCurrent() {
        int last = segments.size() - 1;
        if (last < 0) return;
        Segment segment = segments.get(last);
        segments.set(last, new Segment(segment.index(), segment.bytes(), segment.records(), true));
    }

    /**
     * Accounts one appended line and answers whether the next append must go to
     * a fresh segment and which closed segments are now over budget.
     */
    public Decision append(long bytes, long records) {
        int last = segments.size() - 1;
        if (last < 0) {
            return new Decision(true, List.of());
        }
        Segment current = segments.get(last);
        Segment updated = new Segment(current.index(), current.bytes() + Math.max(0L, bytes),
                current.records() + Math.max(0L, records), current.closed());
        segments.set(last, updated);

        boolean rotate = !updated.closed() && updated.bytes() >= maxSegmentBytes;
        List<Segment> prune = planPrune(updated.index());
        return new Decision(rotate, prune);
    }

    /** Oldest-first closed segments whose retirement would bring totals under budget. */
    private List<Segment> planPrune(int keepIndex) {
        long totalBytes = 0L;
        long totalRecords = 0L;
        for (Segment segment : segments) {
            totalBytes += segment.bytes();
            totalRecords += segment.records();
        }
        List<Segment> candidates = new ArrayList<>();
        for (Segment segment : segments) {
            if (segment.closed() && segment.index() != keepIndex) candidates.add(segment);
        }
        candidates.sort(Comparator.comparingInt(Segment::index));
        List<Segment> prune = new ArrayList<>();
        for (Segment segment : candidates) {
            if (totalBytes <= maxTotalBytes && totalRecords <= maxTotalRecords) break;
            prune.add(segment);
            totalBytes -= segment.bytes();
            totalRecords -= segment.records();
        }
        return prune;
    }

    /** Removes segments the caller has finished pruning. */
    public void forget(List<Segment> pruned) {
        if (pruned == null || pruned.isEmpty()) return;
        List<Integer> indexes = new ArrayList<>();
        for (Segment segment : pruned) indexes.add(segment.index());
        segments.removeIf(segment -> indexes.contains(segment.index()));
    }

    public long totalBytes() {
        long total = 0L;
        for (Segment segment : segments) total += segment.bytes();
        return total;
    }

    public long totalRecords() {
        long total = 0L;
        for (Segment segment : segments) total += segment.records();
        return total;
    }

    public int segmentCount() {
        return segments.size();
    }

    public int currentIndex() {
        return segments.isEmpty() ? 0 : segments.get(segments.size() - 1).index();
    }

    public long maxTotalBytes() {
        return maxTotalBytes;
    }

    public long maxTotalRecords() {
        return maxTotalRecords;
    }

    public List<Segment> segments() {
        return List.copyOf(segments);
    }
}
