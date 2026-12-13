package com.mineastr.record;

import com.google.gson.GsonBuilder;
import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import java.util.LinkedHashMap;
import java.util.Map;

/**
 * Emits {@code record-schema.json} next to the JSONL segments.
 *
 * <p>The schema is derived from {@link RecordField} and {@link RecordType}, so it
 * cannot disagree with the code. The Python exporter reads it to validate that a
 * session was recorded at the tier the pipeline assumes, and the docs generator
 * uses the same table.</p>
 */
public final class RecordSchema {

    private RecordSchema() {
    }

    public static JsonObject build() {
        JsonObject root = new JsonObject();
        root.addProperty("schema", RecordLine.SCHEMA);
        root.addProperty("generator", "MineAstr record mod");
        root.addProperty("line_format", "jsonl");
        root.addProperty("mc_version", "1.21.1");

        JsonObject levels = new JsonObject();
        for (RecordLevel level : RecordLevel.values()) {
            JsonObject entry = new JsonObject();
            entry.addProperty("rank", level.rank());
            entry.addProperty("fields", RecordField.countAt(level));
            entry.addProperty("field_bytes", RecordField.bytesAt(level));
            entry.addProperty("state_interval_ticks", RecordCost.stateIntervalTicks(level));
            entry.addProperty("entity_interval_ticks", RecordCost.entityIntervalTicks(level));
            entry.addProperty("projectile_interval_ticks", RecordCost.projectileIntervalTicks(level));
            levels.add(level.wireName(), entry);
        }
        root.add("levels", levels);

        JsonArray kinds = new JsonArray();
        for (RecordType type : RecordType.values()) {
            JsonObject entry = new JsonObject();
            entry.addProperty("kind", type.wireName());
            entry.addProperty("type", type.category().wireName());
            entry.addProperty("min_level", type.minLevel().wireName());
            entry.addProperty("mean_bytes", type.meanBytes());
            kinds.add(entry);
        }
        root.add("kinds", kinds);

        JsonArray fields = new JsonArray();
        for (RecordField field : RecordField.all()) {
            JsonObject entry = new JsonObject();
            entry.addProperty("group", field.group);
            entry.addProperty("name", field.name);
            entry.addProperty("path", field.path);
            entry.addProperty("kind", field.kind.wireName());
            entry.addProperty("source", field.source.label());
            entry.addProperty("level", field.level.wireName());
            entry.addProperty("bytes", field.bytes);
            entry.addProperty("note", field.note);
            fields.add(entry);
        }
        root.add("fields", fields);

        JsonObject costs = new JsonObject();
        for (String profile : RecordCost.profileNames()) {
            JsonObject row = new JsonObject();
            for (Map.Entry<RecordLevel, RecordCost.Estimate> entry : RecordCost.table(profile).entrySet()) {
                RecordCost.Estimate estimate = entry.getValue();
                JsonObject value = new JsonObject();
                value.addProperty("records_per_second", round(estimate.recordsPerSecond));
                value.addProperty("bytes_per_second", round(estimate.bytesPerSecond));
                value.addProperty("megabytes_per_hour", round(estimate.megabytesPerHour));
                row.add(entry.getKey().wireName(), value);
            }
            costs.add(profile, row);
        }
        root.add("cost_model", costs);

        JsonObject agentMessages = new JsonObject();
        Map<String, String> mapping = new LinkedHashMap<>();
        mapping.put("record_task_graph", RecordType.AGENT_TASK_GRAPH.wireName());
        mapping.put("record_decision", RecordType.AGENT_DECISION.wireName());
        mapping.put("record_evidence", RecordType.AGENT_EVIDENCE.wireName());
        mapping.put("record_navigation", RecordType.AGENT_NAVIGATION.wireName());
        mapping.put("record_patch", RecordType.AGENT_PATCH.wireName());
        mapping.put("record_budget", RecordType.AGENT_BUDGET.wireName());
        mapping.put("record_event", RecordType.AGENT_EVENT.wireName());
        for (Map.Entry<String, String> entry : mapping.entrySet()) {
            agentMessages.addProperty(entry.getKey(), entry.getValue());
        }
        root.add("agent_messages", agentMessages);
        return root;
    }

    public static String toJson() {
        return new GsonBuilder().setPrettyPrinting().disableHtmlEscaping().create().toJson(build()) + "\n";
    }

    private static double round(double value) {
        return Math.round(value * 10.0) / 10.0;
    }
}
