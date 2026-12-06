package com.mineastr.record;

import java.util.LinkedHashMap;
import java.util.Map;

/**
 * The canonical record vocabulary.
 *
 * <p>Every line written to disk has a {@code type} (the coarse class: state,
 * delta, world, input, agent, meta) and a {@code kind} (the specific event, from
 * this enum). The enum also carries the minimum {@link RecordLevel} that emits
 * the kind and a mean serialized size in bytes, which is what the cost model in
 * {@link RecordCost} multiplies by a rate profile.</p>
 *
 * <p>This class is deliberately free of Minecraft imports: the cost model, the
 * tier gates and the tests all reason about it without a game runtime.</p>
 */
public enum RecordType {
    // --- meta -----------------------------------------------------------------
    SESSION_START(Category.META, "session_start", RecordLevel.MINIMAL, 420),
    SESSION_STOP(Category.META, "session_stop", RecordLevel.MINIMAL, 180),
    RECORD_MARKER(Category.META, "record_marker", RecordLevel.MINIMAL, 160),
    RECORD_OVERFLOW(Category.META, "record_overflow", RecordLevel.MINIMAL, 160),
    RECORD_GAP(Category.META, "record_gap", RecordLevel.MINIMAL, 150),
    SEGMENT_ROLL(Category.META, "segment_roll", RecordLevel.MINIMAL, 220),
    SEGMENT_PRUNED(Category.META, "segment_pruned", RecordLevel.MINIMAL, 200),

    // --- player state ---------------------------------------------------------
    PLAYER_STATE(Category.STATE, "player_state", RecordLevel.MINIMAL, 720),
    PLAYER_EFFECTS(Category.STATE, "player_effects", RecordLevel.MINIMAL, 260),
    HELD_ITEMS(Category.STATE, "held_items", RecordLevel.STANDARD, 620),
    CONTROLS_STATE(Category.STATE, "controls_state", RecordLevel.FULL, 240),

    // --- inventory ------------------------------------------------------------
    INVENTORY_SNAPSHOT(Category.DELTA, "inventory_snapshot", RecordLevel.STANDARD, 2600),
    INVENTORY_DELTA(Category.DELTA, "inventory_delta", RecordLevel.STANDARD, 210),
    CONTAINER_OPEN(Category.DELTA, "container_open", RecordLevel.STANDARD, 300),
    CONTAINER_SNAPSHOT(Category.DELTA, "container_snapshot", RecordLevel.STANDARD, 1800),
    CONTAINER_CLOSE(Category.DELTA, "container_close", RecordLevel.STANDARD, 180),

    // --- raw input ------------------------------------------------------------
    INPUT_KEY(Category.INPUT, "input_key", RecordLevel.FULL, 190),
    INPUT_MOUSE_BUTTON(Category.INPUT, "input_mouse_button", RecordLevel.FULL, 170),
    INPUT_MOUSE_MOVE(Category.INPUT, "input_mouse_move", RecordLevel.FULL, 180),
    INPUT_SCROLL(Category.INPUT, "input_scroll", RecordLevel.FULL, 150),
    INPUT_HOTBAR(Category.INPUT, "input_hotbar", RecordLevel.FULL, 140),
    INPUT_MOVEMENT(Category.INPUT, "input_movement", RecordLevel.FULL, 300),
    INPUT_INTERACTION(Category.INPUT, "input_interaction", RecordLevel.FULL, 190),

    // --- world ----------------------------------------------------------------
    BLOCK_BREAK(Category.WORLD, "block_break", RecordLevel.MINIMAL, 380),
    BLOCK_PLACE(Category.WORLD, "block_place", RecordLevel.MINIMAL, 340),
    BLOCK_CHANGE(Category.WORLD, "block_change", RecordLevel.MINIMAL, 300),
    FLUID_CHANGE(Category.WORLD, "fluid_change", RecordLevel.FULL, 240),
    EXPLOSION(Category.WORLD, "explosion", RecordLevel.FULL, 420),
    ENTITY_SNAPSHOT(Category.WORLD, "entity_snapshot", RecordLevel.STANDARD, 2400),
    ENTITY_SPAWN(Category.WORLD, "entity_spawn", RecordLevel.FULL, 300),
    ENTITY_DESPAWN(Category.WORLD, "entity_despawn", RecordLevel.FULL, 180),
    ITEM_DROP(Category.WORLD, "item_drop", RecordLevel.STANDARD, 260),
    ITEM_PICKUP(Category.WORLD, "item_pickup", RecordLevel.STANDARD, 220),
    PROJECTILE_STATE(Category.WORLD, "projectile_state", RecordLevel.FULL, 280),

    // --- interaction and outcome ----------------------------------------------
    DIG_START(Category.WORLD, "dig_start", RecordLevel.STANDARD, 240),
    DIG_ABORT(Category.WORLD, "dig_abort", RecordLevel.STANDARD, 200),
    DIG_COMPLETE(Category.WORLD, "dig_complete", RecordLevel.STANDARD, 300),
    USE_ITEM(Category.WORLD, "use_item", RecordLevel.STANDARD, 300),
    INTERACT_BLOCK(Category.WORLD, "interact_block", RecordLevel.STANDARD, 260),
    INTERACT_ENTITY(Category.WORLD, "interact_entity", RecordLevel.STANDARD, 260),
    ATTACK_ENTITY(Category.WORLD, "attack_entity", RecordLevel.STANDARD, 260),
    DAMAGE_TAKEN(Category.WORLD, "damage_taken", RecordLevel.STANDARD, 400),
    DAMAGE_DEALT(Category.WORLD, "damage_dealt", RecordLevel.STANDARD, 320),
    SHIELD_BLOCK(Category.WORLD, "shield_block", RecordLevel.STANDARD, 260),
    DEATH(Category.WORLD, "death", RecordLevel.STANDARD, 700),
    RESPAWN(Category.WORLD, "respawn", RecordLevel.STANDARD, 300),
    ADVANCEMENT(Category.WORLD, "advancement", RecordLevel.STANDARD, 380),
    CRAFT(Category.WORLD, "craft", RecordLevel.STANDARD, 260),
    SMELT(Category.WORLD, "smelt", RecordLevel.STANDARD, 260),
    TRADE(Category.WORLD, "trade", RecordLevel.STANDARD, 340),
    TAME(Category.WORLD, "tame", RecordLevel.STANDARD, 240),
    BREED(Category.WORLD, "breed", RecordLevel.STANDARD, 260),
    SHEAR(Category.WORLD, "shear", RecordLevel.STANDARD, 220),
    SLEEP(Category.WORLD, "sleep", RecordLevel.STANDARD, 200),
    XP_PICKUP(Category.WORLD, "xp_pickup", RecordLevel.STANDARD, 200),
    DIMENSION_CHANGE(Category.WORLD, "dimension_change", RecordLevel.STANDARD, 280),

    // --- agent-supplied data (future MineAstr outputs) ------------------------
    AGENT_TASK_GRAPH(Category.AGENT, "agent_task_graph", RecordLevel.STANDARD, 900),
    AGENT_DECISION(Category.AGENT, "agent_decision", RecordLevel.STANDARD, 1100),
    AGENT_EVIDENCE(Category.AGENT, "agent_evidence", RecordLevel.STANDARD, 320),
    AGENT_NAVIGATION(Category.AGENT, "agent_navigation", RecordLevel.STANDARD, 700),
    AGENT_PATCH(Category.AGENT, "agent_patch", RecordLevel.STANDARD, 520),
    AGENT_BUDGET(Category.AGENT, "agent_budget", RecordLevel.STANDARD, 300),
    AGENT_EVENT(Category.AGENT, "agent_event", RecordLevel.STANDARD, 380);

    /** The coarse `type` field written on every line. */
    public enum Category {
        STATE("state"),
        DELTA("delta"),
        WORLD("world"),
        INPUT("input"),
        AGENT("agent"),
        META("meta");

        private final String wireName;

        Category(String wireName) {
            this.wireName = wireName;
        }

        public String wireName() {
            return wireName;
        }
    }

    private final Category category;
    private final String wireName;
    private final RecordLevel minLevel;
    private final int meanBytes;

    RecordType(Category category, String wireName, RecordLevel minLevel, int meanBytes) {
        this.category = category;
        this.wireName = wireName;
        this.minLevel = minLevel;
        this.meanBytes = meanBytes;
    }

    public Category category() {
        return category;
    }

    public String wireName() {
        return wireName;
    }

    public RecordLevel minLevel() {
        return minLevel;
    }

    /** Mean serialized JSON bytes of one record, including the trailing newline. */
    public int meanBytes() {
        return meanBytes;
    }

    public boolean enabledAt(RecordLevel level) {
        return level != null && level.includes(minLevel);
    }

    private static final Map<String, RecordType> BY_WIRE_NAME = new LinkedHashMap<>();

    static {
        for (RecordType type : values()) BY_WIRE_NAME.put(type.wireName, type);
    }

    public static RecordType byWireName(String name) {
        return name == null ? null : BY_WIRE_NAME.get(name);
    }

    /** Map an incoming `record_*` agent message type onto a record kind. */
    public static RecordType fromAgentMessage(String messageType) {
        if (messageType == null) return AGENT_EVENT;
        return switch (messageType.strip().toLowerCase(java.util.Locale.ROOT)) {
            case "record_task_graph", "record_tasks", "record_plan" -> AGENT_TASK_GRAPH;
            case "record_decision", "record_candidates" -> AGENT_DECISION;
            case "record_evidence", "record_receipt" -> AGENT_EVIDENCE;
            case "record_navigation", "record_path" -> AGENT_NAVIGATION;
            case "record_patch", "record_strategy" -> AGENT_PATCH;
            case "record_budget", "record_limits" -> AGENT_BUDGET;
            default -> AGENT_EVENT;
        };
    }
}
