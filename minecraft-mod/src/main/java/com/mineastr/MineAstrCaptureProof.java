package com.mineastr;

import com.google.gson.JsonObject;
import java.io.BufferedWriter;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardOpenOption;
import net.minecraft.client.Minecraft;
import net.minecraft.world.entity.player.Player;
import net.neoforged.bus.api.SubscribeEvent;
import net.neoforged.neoforge.client.event.RenderFrameEvent;
import org.lwjgl.glfw.GLFW;
import org.lwjgl.glfw.GLFWNativeX11;
import org.lwjgl.system.Platform;

/** Render-thread witnesses for an owned x11grab window, not images or a substitute for them. */
public final class MineAstrCaptureProof {
    private static final String LAUNCH = System.getenv("MINEASTR_CAPTURE_LAUNCH_ID");
    private static final String SUBJECT = System.getenv("MINEASTR_LOCAL_RECORDING_CAMERA");
    private static final String DISPLAY = System.getenv("DISPLAY");
    private static final boolean ENABLED = LAUNCH != null && LAUNCH.matches("[0-9a-f]{32}")
            && SUBJECT != null && !SUBJECT.isBlank() && DISPLAY != null && Platform.get() == Platform.LINUX;
    private static final long PID = ProcessHandle.current().pid();
    private static MineAstrSurvival.CaptureBinding active;
    private static Path gameDir;
    private static BufferedWriter writer;
    private static long sequence;
    private static boolean beganInGame;

    private MineAstrCaptureProof() {}

    private static boolean inGame(Minecraft game) {
        return game.level != null && game.player != null && !game.noRender && !game.isPaused()
                && game.screen == null && game.getOverlay() == null;
    }

    @SubscribeEvent
    public static void beforeRender(RenderFrameEvent.Pre event) {
        if (!ENABLED) return;
        sequence++; // A missing Post, even when only one frame is missing, leaves a detectable gap.
        beganInGame = inGame(Minecraft.getInstance());
    }

    @SubscribeEvent
    public static void afterRender(RenderFrameEvent.Post event) {
        if (!ENABLED) return;
        var game = Minecraft.getInstance();
        var binding = MineAstr.bridge().captureBinding();
        try {
            if (binding != active) {
                closeWriter();
                active = binding;
                if (binding != null) {
                    gameDir = game.gameDirectory.toPath().toRealPath();
                    var dir = gameDir.resolve("mineastr/camera-proof");
                    Files.createDirectories(dir);
                    var path = dir.resolve(LAUNCH + "-" + binding.runId() + ".jsonl");
                    writer = Files.newBufferedWriter(path, StandardCharsets.UTF_8,
                            StandardOpenOption.CREATE_NEW, StandardOpenOption.WRITE);
                }
            }
            if (writer == null || binding == null) return;
            var server = game.getSingleplayerServer();
            boolean sameWorld = server != null && server == binding.server();
            var camera = game.gameRenderer.getMainCamera();
            var entity = camera.getEntity(); // the renderer's camera, not merely the entity requested on a tick
            boolean subject = entity instanceof Player p && entity == game.getCameraEntity() && p != game.player
                    && p.level() == game.level && p.isAlive() && !p.isRemoved() && !p.isSleeping()
                    && SUBJECT.equals(p.getGameProfile().getName()) && binding.botId().equals(p.getUUID());
            var row = new JsonObject();
            row.addProperty("seq", sequence);
            row.addProperty("timestamp_ms", System.currentTimeMillis());
            row.addProperty("launch_id", LAUNCH);
            row.addProperty("client_pid", PID);
            row.addProperty("display", DISPLAY);
            long handle = game.getWindow().getWindow();
            row.addProperty("window_id", GLFWNativeX11.glfwGetX11Window(handle));
            row.addProperty("game_dir", gameDir.toString());
            row.addProperty("run_id", binding.runId());
            row.addProperty("world_id", sameWorld ? binding.worldId() : "");
            row.addProperty("world_name", sameWorld ? server.getWorldData().getLevelName() : "");
            row.addProperty("camera_uuid", entity == null ? "" : entity.getUUID().toString());
            row.addProperty("subject", subject);
            row.addProperty("first_person", camera.isInitialized() && !camera.isDetached()
                    && game.options.getCameraType().isFirstPerson());
            row.addProperty("in_game", beganInGame && inGame(game)
                    && GLFW.glfwGetWindowAttrib(handle, GLFW.GLFW_VISIBLE) == GLFW.GLFW_TRUE
                    && GLFW.glfwGetWindowAttrib(handle, GLFW.GLFW_ICONIFIED) == GLFW.GLFW_FALSE);
            row.addProperty("private_world", sameWorld && !server.isPublished() && !server.isPaused());
            writer.write(row.toString());
            writer.newLine();
            writer.flush(); // the driver can see the closing frame while the server lease is still active
        } catch (IOException | RuntimeException | LinkageError unavailable) {
            closeWriter(); // never reopen/append to a partial run; it will fail closed at export
            MineAstr.LOGGER.warn("Cannot attest recording window for this run: {}", unavailable.toString());
        } finally {
            beganInGame = false;
        }
    }

    private static void closeWriter() {
        if (writer != null) {
            try { writer.close(); } catch (IOException ignored) { /* Incomplete proof cannot be published. */ }
            writer = null;
        }
    }
}
