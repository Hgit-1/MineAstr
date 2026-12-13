package com.mineastr;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

import com.google.gson.JsonObject;
import com.google.gson.JsonParser;
import org.junit.jupiter.api.Test;

final class MineAstrBridgeStatusJsonTest {
    private static JsonObject wireData(String query, String data) {
        var envelope = new JsonObject();
        envelope.addProperty("type", "query_result");
        envelope.addProperty("query", query);
        envelope.addProperty("ok", true);
        envelope.add("data", JsonParser.parseString(data));
        return JsonParser.parseString(MineAstrBridge.outboundJson(envelope)).getAsJsonObject().getAsJsonObject("data");
    }

    @Test
    void idleIsExplicitlyNullOnTheStatusWire() {
        var agent = wireData("agent_status", """
                {"control_ready":true,"execution_backend":"mineflayer",
                 "agent":{"state":"online","dimension":"minecraft:overworld","active_task":null}}
                """).getAsJsonObject("agent");
        assertTrue(agent.has("active_task"));
        assertTrue(agent.get("active_task").isJsonNull());
    }

    @Test
    void missingTaskOrMissingRuntimeIsNeverFilledInAsIdle() {
        assertFalse(wireData("agent_status", "{\"agent\":{\"state\":\"online\"}}")
                .getAsJsonObject("agent").has("active_task"));
        assertFalse(wireData("agent_status", "{\"control_ready\":false}").has("agent"));
    }

    @Test
    void runningTaskRetainsItsIdAndState() {
        var task = wireData("agent_status", """
                {"agent":{"active_task":{"task_id":"climb","state":"running"}}}
                """).getAsJsonObject("agent").getAsJsonObject("active_task");
        assertEquals("climb", task.get("task_id").getAsString());
        assertEquals("running", task.get("state").getAsString());
    }

    @Test
    void otherQueryResultsKeepTheirPreviousWireFormat() {
        assertFalse(wireData("agent_observe", "{\"agent\":{\"active_task\":null}}")
                .getAsJsonObject("agent").has("active_task"));
    }
}
