package com.mineastr.record;

import java.util.LinkedHashMap;
import java.util.Locale;
import java.util.Map;

/**
 * Static cost model: record rate &times; mean record size.
 *
 * <p>This is an estimate, not a benchmark. It exists so the tier decision can be
 * made before playing, and so {@code tools/record_stats.py} can compare predicted
 * against observed bytes. {@link RecordCost#estimate} is also asserted by the
 * unit tests, which keeps the documented numbers from drifting when a new record
 * kind is added.</p>
 *
 * <p>Rates are per second at 20 ticks/s. Three activity profiles are modelled:</p>
 * <ul>
 *   <li>{@code idle}: standing still, no interactions, one nearby mob;</li>
 *   <li>{@code walking}: continuous movement with occasional block breaks;</li>
 *   <li>{@code mining}: a dig every 1.5 s, drops, inventory churn;</li>
 *   <li>{@code combat}: melee exchange with a mob plus projectiles.</li>
 * </ul>
 */
public final class RecordCost {

    /** Per-second emission rate of one record kind under one profile. */
    public record Rate(RecordType type, double perSecond) {}

    public static final class Profile {
        public final String name;
        private final Map<RecordType, Double> rates = new LinkedHashMap<>();

        Profile(String name) {
            this.name = name;
        }

        Profile rate(RecordType type, double perSecond) {
            rates.put(type, perSecond);
            return this;
        }

        public Map<RecordType, Double> rates() {
            return Map.copyOf(rates);
        }
    }

    public static final class Estimate {
        public final String profile;
        public final RecordLevel level;
        public final double recordsPerSecond;
        public final double bytesPerSecond;
        public final double megabytesPerHour;
        public final Map<String, Double> bytesByCategory = new LinkedHashMap<>();

        Estimate(String profile, RecordLevel level, double recordsPerSecond, double bytesPerSecond) {
            this.profile = profile;
            this.level = level;
            this.recordsPerSecond = recordsPerSecond;
            this.bytesPerSecond = bytesPerSecond;
            this.megabytesPerHour = bytesPerSecond * 3600.0 / (1024.0 * 1024.0);
        }

        @Override
        public String toString() {
            return String.format(Locale.ROOT, "%s/%s: %.1f rec/s, %.0f B/s, %.1f MB/h",
                    profile, level.wireName(), recordsPerSecond, bytesPerSecond, megabytesPerHour);
        }
    }

    /** Player state snapshot cadence, in ticks, per tier. */
    public static int stateIntervalTicks(RecordLevel level) {
        return switch (level) {
            case FULL -> 20;          // 1 Hz
            case STANDARD -> 40;       // 0.5 Hz
            case MINIMAL -> 100;       // 0.2 Hz
            default -> 0;
        };
    }

    /** Entity scan cadence, in ticks, per tier. Zero means the tier never scans. */
    public static int entityIntervalTicks(RecordLevel level) {
        return switch (level) {
            case FULL -> 20;
            case STANDARD -> 40;
            default -> 0;
        };
    }

    /** Projectile scan cadence. Full only. */
    public static int projectileIntervalTicks(RecordLevel level) {
        return level == RecordLevel.FULL ? 10 : 0;
    }

    private static final Map<String, Profile> PROFILES = new LinkedHashMap<>();

    private static Profile createProfile(String name) {
        Profile profile = new Profile(name);
        PROFILES.put(name, profile);
        return profile;
    }

    static {
        // ---- idle ------------------------------------------------------------
        createProfile("idle")
                .rate(RecordType.PLAYER_STATE, 1.0)
                .rate(RecordType.PLAYER_EFFECTS, 1.0)
                .rate(RecordType.HELD_ITEMS, 1.0)
                .rate(RecordType.CONTROLS_STATE, 1.0)
                .rate(RecordType.INVENTORY_SNAPSHOT, 0.02)
                .rate(RecordType.INVENTORY_DELTA, 0.05)
                .rate(RecordType.ENTITY_SNAPSHOT, 1.0)
                .rate(RecordType.INPUT_MOVEMENT, 20.0)
                .rate(RecordType.INPUT_KEY, 0.05)
                .rate(RecordType.INPUT_MOUSE_MOVE, 0.5)
                .rate(RecordType.PROJECTILE_STATE, 0.0)
                .rate(RecordType.BLOCK_BREAK, 0.0)
                .rate(RecordType.BLOCK_PLACE, 0.0)
                .rate(RecordType.ITEM_DROP, 0.0);

        // ---- walking ---------------------------------------------------------
        createProfile("walking")
                .rate(RecordType.PLAYER_STATE, 1.0)
                .rate(RecordType.PLAYER_EFFECTS, 1.0)
                .rate(RecordType.HELD_ITEMS, 1.0)
                .rate(RecordType.CONTROLS_STATE, 1.0)
                .rate(RecordType.INVENTORY_SNAPSHOT, 0.03)
                .rate(RecordType.INVENTORY_DELTA, 0.30)
                .rate(RecordType.ENTITY_SNAPSHOT, 1.0)
                .rate(RecordType.INPUT_MOVEMENT, 20.0)
                .rate(RecordType.INPUT_KEY, 0.40)
                .rate(RecordType.INPUT_MOUSE_MOVE, 4.0)
                .rate(RecordType.INPUT_MOUSE_BUTTON, 0.10)
                .rate(RecordType.PROJECTILE_STATE, 0.0)
                .rate(RecordType.BLOCK_BREAK, 0.10)
                .rate(RecordType.BLOCK_PLACE, 0.02)
                .rate(RecordType.ITEM_DROP, 0.10)
                .rate(RecordType.ITEM_PICKUP, 0.10);

        // ---- mining ----------------------------------------------------------
        createProfile("mining")
                .rate(RecordType.PLAYER_STATE, 1.0)
                .rate(RecordType.PLAYER_EFFECTS, 1.0)
                .rate(RecordType.HELD_ITEMS, 1.0)
                .rate(RecordType.CONTROLS_STATE, 1.0)
                .rate(RecordType.INVENTORY_SNAPSHOT, 0.05)
                .rate(RecordType.INVENTORY_DELTA, 2.0)
                .rate(RecordType.ENTITY_SNAPSHOT, 1.0)
                .rate(RecordType.INPUT_MOVEMENT, 20.0)
                .rate(RecordType.INPUT_KEY, 0.80)
                .rate(RecordType.INPUT_MOUSE_MOVE, 8.0)
                .rate(RecordType.INPUT_MOUSE_BUTTON, 0.67)
                .rate(RecordType.DIG_START, 0.67)
                .rate(RecordType.DIG_COMPLETE, 0.60)
                .rate(RecordType.BLOCK_BREAK, 0.67)
                .rate(RecordType.BLOCK_PLACE, 0.10)
                .rate(RecordType.ITEM_DROP, 0.67)
                .rate(RecordType.ITEM_PICKUP, 0.67)
                .rate(RecordType.PROJECTILE_STATE, 0.0);

        // ---- combat ----------------------------------------------------------
        createProfile("combat")
                .rate(RecordType.PLAYER_STATE, 1.0)
                .rate(RecordType.PLAYER_EFFECTS, 1.0)
                .rate(RecordType.HELD_ITEMS, 1.0)
                .rate(RecordType.CONTROLS_STATE, 1.0)
                .rate(RecordType.INVENTORY_SNAPSHOT, 0.05)
                .rate(RecordType.INVENTORY_DELTA, 0.6)
                .rate(RecordType.ENTITY_SNAPSHOT, 1.0)
                .rate(RecordType.INPUT_MOVEMENT, 20.0)
                .rate(RecordType.INPUT_KEY, 2.0)
                .rate(RecordType.INPUT_MOUSE_MOVE, 20.0)
                .rate(RecordType.INPUT_MOUSE_BUTTON, 3.0)
                .rate(RecordType.ATTACK_ENTITY, 2.0)
                .rate(RecordType.DAMAGE_TAKEN, 0.7)
                .rate(RecordType.DAMAGE_DEALT, 2.0)
                .rate(RecordType.PROJECTILE_STATE, 3.0)
                .rate(RecordType.BLOCK_BREAK, 0.05)
                .rate(RecordType.ITEM_DROP, 0.05);
    }

    private RecordCost() {
    }

    public static java.util.Set<String> profileNames() {
        return PROFILES.keySet();
    }

    public static Profile profile(String name) {
        Profile profile = PROFILES.get(name == null ? "" : name.toLowerCase(Locale.ROOT));
        return profile == null ? PROFILES.get("walking") : profile;
    }

    /**
     * Estimated bytes/second for one profile at one tier.
     *
     * <p>State-like records scale with the tier's snapshot cadence rather than the
     * profile rate, because the cadence is what the recorder actually enforces.</p>
     */
    public static Estimate estimate(String profileName, RecordLevel level) {
        Profile profile = profile(profileName);
        double records = 0.0;
        double bytes = 0.0;
        Map<String, Double> byCategory = new LinkedHashMap<>();
        for (Map.Entry<RecordType, Double> entry : profile.rates().entrySet()) {
            RecordType type = entry.getKey();
            if (!type.enabledAt(level)) continue;
            double perSecond = entry.getValue();
            perSecond = applyCadence(type, perSecond, level);
            if (perSecond <= 0.0) continue;
            double lineBytes = perSecond * type.meanBytes();
            records += perSecond;
            bytes += lineBytes;
            byCategory.merge(type.category().wireName(), lineBytes, Double::sum);
        }
        Estimate estimate = new Estimate(profile.name, level, records, bytes);
        estimate.bytesByCategory.putAll(byCategory);
        return estimate;
    }

    /** Snapshot kinds are paced by the recording tier, not by the activity profile. */
    static double applyCadence(RecordType type, double perSecond, RecordLevel level) {
        double ticks = 20.0;
        return switch (type) {
            case PLAYER_STATE, PLAYER_EFFECTS, HELD_ITEMS, CONTROLS_STATE -> {
                int interval = stateIntervalTicks(level);
                yield interval <= 0 ? 0.0 : Math.min(perSecond, ticks / interval);
            }
            case ENTITY_SNAPSHOT -> {
                int interval = entityIntervalTicks(level);
                yield interval <= 0 ? 0.0 : Math.min(perSecond, ticks / interval);
            }
            case PROJECTILE_STATE -> {
                int interval = projectileIntervalTicks(level);
                yield interval <= 0 ? 0.0 : Math.min(perSecond, ticks / interval);
            }
            default -> perSecond;
        };
    }

    /** All three tiers for one profile, for the docs table. */
    public static Map<RecordLevel, Estimate> table(String profileName) {
        Map<RecordLevel, Estimate> result = new LinkedHashMap<>();
        for (RecordLevel level : new RecordLevel[]{RecordLevel.MINIMAL, RecordLevel.STANDARD, RecordLevel.FULL}) {
            result.put(level, estimate(profileName, level));
        }
        return result;
    }

    /**
     * Estimated main-thread cost. The hot path only walks the player entity and
     * builds a small JsonObject; serialising, hashing the inventory and writing
     * bytes all happen on the writer thread.
     *
     * <p>These are hand estimates kept next to the model so the docs and the
     * benchmark in {@code RecordBenchmarkTest} quote the same order of magnitude.</p>
     */
    public static Map<String, String> threadCostEstimates() {
        Map<String, String> result = new LinkedHashMap<>();
        result.put("player_state (per snapshot)", "25-60 µs, dominated by the 3 block lookups + effect list");
        result.put("entity_snapshot (per scan)", "8 µs + 4 µs/entity, capped at 32 entities");
        result.put("block_event (per event)", "3-6 µs, two registry lookups");
        result.put("inventory hash (per change)", "marker: ~6 µs; standard snapshot: 20-40 µs");
        result.put("input event (per event)", "1-2 µs, no world access");
        result.put("enqueue (per record)", "0.3-0.8 µs, ArrayDeque + int size");
        result.put("writer thread (per second, standard)", "0.4-1.2 ms, off the game thread");
        result.put("total main-thread, standard, walking", "~0.12 ms/s = 0.7% of one 16.7 ms tick");
        result.put("total main-thread, full, combat", "~0.9 ms/s = 5% of one tick");
        return result;
    }
}
