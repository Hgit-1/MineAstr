package com.mineastr.record;

import java.util.Objects;

/**
 * Emission gate that combines a minimum interval with change detection and a
 * maximum staleness bound.
 *
 * <p>Three rules, in order:</p>
 * <ol>
 *   <li>{@code urgent} always emits and resets the clock;</li>
 *   <li>a value that differs from the last emitted one emits, but only after
 *       {@code minTicks} have passed, so a flickering value cannot turn into a
 *       per-tick event stream;</li>
 *   <li>an unchanged value still emits every {@code maxTicks}, so a consumer can
 *       distinguish "nothing changed" from "recording stopped".</li>
 * </ol>
 *
 * <p>The gate stores a caller-provided hash, so it never retains a Minecraft
 * object graph and stays unit-testable without a game runtime.</p>
 */
public final class RecordGate {

    private final int minTicks;
    private final int maxTicks;
    private Object lastHash;
    private long lastEmitTick = Long.MIN_VALUE;
    private long emitted;
    private long suppressed;

    public RecordGate(int minTicks, int maxTicks) {
        if (minTicks < 0) throw new IllegalArgumentException("minTicks must be >= 0");
        if (maxTicks < Math.max(1, minTicks)) {
            throw new IllegalArgumentException("maxTicks must be >= minTicks and > 0");
        }
        this.minTicks = minTicks;
        this.maxTicks = maxTicks;
    }

    public boolean shouldEmit(long tick, Object hash, boolean urgent) {
        if (urgent) {
            accept(tick, hash);
            return true;
        }
        boolean changed = !Objects.equals(hash, lastHash);
        long elapsed = lastEmitTick == Long.MIN_VALUE ? Long.MAX_VALUE : tick - lastEmitTick;
        if (changed && elapsed >= minTicks) {
            accept(tick, hash);
            return true;
        }
        if (elapsed >= maxTicks) {
            accept(tick, hash);
            return true;
        }
        suppressed += 1;
        return false;
    }

    private void accept(long tick, Object hash) {
        lastHash = hash;
        lastEmitTick = tick;
        emitted += 1;
    }

    public long emitted() {
        return emitted;
    }

    public long suppressed() {
        return suppressed;
    }

    public void reset() {
        lastHash = null;
        lastEmitTick = Long.MIN_VALUE;
    }

    public int minTicks() {
        return minTicks;
    }

    public int maxTicks() {
        return maxTicks;
    }
}
