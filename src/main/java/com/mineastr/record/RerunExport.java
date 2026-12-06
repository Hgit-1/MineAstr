package com.mineastr.record;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.util.concurrent.TimeUnit;

/** Runs the bundled Rerun converter only after the local user requests an export. */
final class RerunExport {
    private RerunExport() {}

    static Path write(Path recording) throws IOException, InterruptedException {
        Path script = Files.createTempFile("mineastr-rerun-", ".py");
        Path pending = recording.resolve("session.partial.rrd");
        Path output = recording.resolve("session.rrd");
        Process process = null;
        try {
            try (var source = RerunExport.class.getResourceAsStream("/mineastr-recorder/record_to_rerun.py")) {
                if (source == null) throw new IOException("Bundled Rerun converter is missing");
                Files.copy(source, script, StandardCopyOption.REPLACE_EXISTING);
            }
            String python = System.getenv("MINEASTR_RERUN_PYTHON");
            if (python == null || python.isBlank()) {
                python = System.getProperty("os.name").startsWith("Windows") ? "python" : "python3";
            }
            Files.deleteIfExists(pending);
            process = new ProcessBuilder(python, "-E", "-P", script.toString(), "--source", "mod", recording.toString(),
                    "--out", pending.toString(), "--no-scene")
                    .redirectErrorStream(true).redirectOutput(recording.resolve("rerun-export.log").toFile()).start();
            if (!process.waitFor(5, TimeUnit.MINUTES)) throw new IOException("Rerun export timed out");
            if (process.exitValue() != 0 || !Files.isRegularFile(pending) || Files.size(pending) == 0) {
                throw new IOException("Rerun export failed; see " + recording.resolve("rerun-export.log"));
            }
            Files.move(pending, output, StandardCopyOption.REPLACE_EXISTING);
            return output;
        } finally {
            if (process != null && process.isAlive()) {
                process.destroyForcibly();
                process.waitFor(5, TimeUnit.SECONDS);
            }
            Files.deleteIfExists(script);
            Files.deleteIfExists(pending);
        }
    }
}
