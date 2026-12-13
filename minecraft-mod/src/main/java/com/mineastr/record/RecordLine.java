package com.mineastr.record;

import com.google.gson.Gson;
import com.google.gson.GsonBuilder;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import java.nio.charset.StandardCharsets;

/**
 * Builds and measures one JSONL record line.
 *
 * <p>The line envelope is fixed: {@code v, seq, type, kind, session, world,
 * src, lvl, t_ms, t_ns, tick, dropped} followed by the category payload. The
 * writer never inspects the payload, so adding a field in a collector is a
 * one-line change that needs no schema migration: old readers ignore unknown
 * keys and new readers treat missing keys as absent.</p>
 *
 * <p>Serialisation is the only place a record becomes bytes, and it happens on
 * the writer thread, never on the server tick. The tick only builds the
 * {@link JsonObject}.</p>
 */
public final class RecordLine {

    /** Bump when the envelope changes incompatibly. */
    public static final int SCHEMA = 1;

    private static final Gson COMPACT = new GsonBuilder().disableHtmlEscaping().create();

    private RecordLine() {
    }

    public static JsonObject envelope(String session, String worldId, String source, RecordLevel level,
            long seq, long wallMs, long monoNs, int tick, int dropped) {
        JsonObject line = new JsonObject();
        line.addProperty("v", SCHEMA);
        line.addProperty("seq", seq);
        line.addProperty("session", session);
        line.addProperty("world", worldId);
        line.addProperty("src", source);
        line.addProperty("lvl", level.wireName());
        line.addProperty("t_ms", wallMs);
        line.addProperty("t_ns", monoNs);
        line.addProperty("tick", tick);
        if (dropped > 0) line.addProperty("dropped", dropped);
        return line;
    }

    /**
     * Wraps a payload into a typed line. The caller passes the already built
     * envelope so ordering in the output is stable and diff-friendly.
     */
    public static JsonObject typed(JsonObject envelope, RecordType type, JsonObject payload) {
        JsonObject line = new JsonObject();
        line.addProperty("v", envelope.get("v").getAsInt());
        line.addProperty("seq", envelope.get("seq").getAsLong());
        line.addProperty("type", type.category().wireName());
        line.addProperty("kind", type.wireName());
        line.addProperty("session", envelope.get("session").getAsString());
        if (envelope.has("world")) line.addProperty("world", envelope.get("world").getAsString());
        line.addProperty("src", envelope.get("src").getAsString());
        line.addProperty("lvl", envelope.get("lvl").getAsString());
        line.addProperty("t_ms", envelope.get("t_ms").getAsLong());
        line.addProperty("t_ns", envelope.get("t_ns").getAsLong());
        line.addProperty("tick", envelope.get("tick").getAsInt());
        if (envelope.has("dropped")) line.addProperty("dropped", envelope.get("dropped").getAsInt());
        if (payload != null) {
            for (String key : payload.keySet()) {
                JsonElement value = payload.get(key);
                if (value == null || value.isJsonNull()) continue;
                if (value.isJsonPrimitive() && value.getAsJsonPrimitive().isString()
                        && value.getAsString().isEmpty()) {
                    continue;
                }
                line.add(key, value);
            }
        }
        return line;
    }

    public static byte[] toBytes(JsonObject line) {
        return (COMPACT.toJson(line) + "\n").getBytes(StandardCharsets.UTF_8);
    }

    public static String toText(JsonObject line) {
        return COMPACT.toJson(line);
    }

    /** Cheap lower bound; used only for queue accounting before serialisation. */
    public static int estimateBytes(RecordType type, int payloadFields) {
        return type.meanBytes() + Math.max(0, payloadFields) * 12;
    }
}
