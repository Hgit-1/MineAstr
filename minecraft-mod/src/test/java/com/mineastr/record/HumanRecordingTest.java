package com.mineastr.record;

import static org.junit.jupiter.api.Assertions.*;

import com.google.gson.JsonObject;
import com.google.gson.JsonParser;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.List;
import java.util.concurrent.Executors;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.condition.EnabledIfEnvironmentVariable;
import org.junit.jupiter.api.io.TempDir;

class HumanRecordingTest {
    @TempDir Path temp;

    @Test
    void concurrentClientAndServerRecordsHaveOneOrderedSession() throws Exception {
        RecordSink sink = new RecordSink(temp, RecordSegments.defaults());
        sink.start();
        RecordSession session = new RecordSession("test-world", "Test", "human", RecordLevel.FULL, sink, null);
        session.emit(RecordType.SESSION_START, new JsonObject());
        try (var executor = Executors.newFixedThreadPool(2)) {
            var client = executor.submit(() -> emit(session, RecordType.INPUT_MOVEMENT));
            var server = executor.submit(() -> emit(session, RecordType.PLAYER_STATE));
            client.get();
            server.get();
        } finally {
            session.emit(RecordType.SESSION_STOP, new JsonObject());
            session.markClosed();
            sink.close();
        }
        assertTrue(sink.finished());
        assertEquals(0, sink.dropped());
        assertFalse(session.emit(RecordType.INPUT_MOVEMENT, new JsonObject()));
        List<String> lines = Files.readAllLines(temp.resolve("0001.jsonl"));
        assertEquals(402, lines.size());
        for (int i = 0; i < lines.size(); i++) {
            JsonObject line = JsonParser.parseString(lines.get(i)).getAsJsonObject();
            assertEquals(i + 1, line.get("seq").getAsInt());
            assertEquals(session.id(), line.get("session").getAsString());
        }
        assertEquals("session_start", JsonParser.parseString(lines.getFirst()).getAsJsonObject().get("kind").getAsString());
        assertEquals("session_stop", JsonParser.parseString(lines.getLast()).getAsJsonObject().get("kind").getAsString());
    }

    @Test
    @EnabledIfEnvironmentVariable(named = "MINEASTR_TEST_RERUN", matches = "1")
    void packagedExporterConsumesRecordsWrittenByJava() throws Exception {
        RecordSink sink = new RecordSink(temp, RecordSegments.defaults());
        sink.start();
        RecordSession session = new RecordSession("world", "Test", "human", RecordLevel.FULL, sink, null);
        try {
            session.emit(RecordType.SESSION_START, new JsonObject(), 1);
            JsonObject input = new JsonObject();
            input.addProperty("forward", 1);
            input.addProperty("source", "human");
            session.emit(RecordType.INPUT_MOVEMENT, input, 2);
            session.emit(RecordType.SESSION_STOP, new JsonObject(), 3);
        } finally {
            sink.close();
        }
        Path output = RerunExport.write(temp);
        assertEquals(temp.resolve("session.rrd"), output);
        assertTrue(Files.size(output) > 0);
        var verifier = new ProcessBuilder("rerun", "rrd", "verify", output.toString()).inheritIO().start();
        assertTrue(verifier.waitFor(30, java.util.concurrent.TimeUnit.SECONDS));
        assertEquals(0, verifier.exitValue());
    }

    @Test
    void rapidRestartsHaveSeparateDirectories() {
        assertNotEquals(RecordSession.directoryName("world", "human"), RecordSession.directoryName("world", "human"));
    }

    private static void emit(RecordSession session, RecordType type) {
        for (int i = 0; i < 200; i++) assertTrue(session.emit(type, new JsonObject(), i));
    }
}
