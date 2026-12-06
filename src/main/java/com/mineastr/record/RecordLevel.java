package com.mineastr.record;

import java.util.Locale;

/**
 * Recording detail tiers.
 *
 * <p>The tiers are inclusive: {@link #FULL} implies everything {@link #STANDARD}
 * records and {@link #STANDARD} implies everything {@link #MINIMAL} records.
 * The gate is evaluated per field group and per event type, so a lower tier
 * neither allocates the JSON objects nor walks the world for the fields it
 * skips.</p>
 */
public enum RecordLevel {
    /** Recording disabled. */
    OFF(0, "off"),
    /** Player state + block events only. Cheapest useful tier. */
    MINIMAL(1, "minimal"),
    /** Adds inventory, entities, interactions, outcomes. The default. */
    STANDARD(2, "standard"),
    /** Adds raw input, projectiles, fluids, explosions, dense snapshots. */
    FULL(3, "full");

    private final int rank;
    private final String wireName;

    RecordLevel(int rank, String wireName) {
        this.rank = rank;
        this.wireName = wireName;
    }

    public int rank() {
        return rank;
    }

    public String wireName() {
        return wireName;
    }

    /** True when this session level is at least {@code required}. */
    public boolean includes(RecordLevel required) {
        return required == null || this.rank >= required.rank;
    }

    public boolean enabled() {
        return this != OFF;
    }

    /**
     * Parses a level name. Anything unknown falls back instead of throwing, so a
     * typo in a config file can never disable recording silently at runtime.
     */
    public static RecordLevel parse(String value, RecordLevel fallback) {
        if (value == null) return fallback;
        String normalized = value.strip().toLowerCase(Locale.ROOT);
        if (normalized.isEmpty()) return fallback;
        for (RecordLevel level : values()) {
            if (level.wireName.equals(normalized) || level.name().equalsIgnoreCase(normalized)) {
                return level;
            }
        }
        return switch (normalized) {
            case "true", "on", "yes", "1", "default" -> STANDARD;
            case "false", "no", "0", "none" -> OFF;
            case "max", "all" -> FULL;
            default -> fallback;
        };
    }
}
