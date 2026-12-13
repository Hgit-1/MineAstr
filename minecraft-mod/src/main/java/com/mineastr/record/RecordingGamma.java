package com.mineastr.record;

import com.mineastr.MineAstrClientConfig;
import net.minecraft.client.Minecraft;
import net.neoforged.bus.api.EventPriority;
import net.neoforged.bus.api.SubscribeEvent;
import net.neoforged.neoforge.client.event.ClientPlayerNetworkEvent;
import net.neoforged.neoforge.client.event.RenderFrameEvent;

/** Apply the vanilla brightness setting only while the game renders a recorded frame. */
public final class RecordingGamma {
    private static final String FOLLOW_SUBJECT = System.getenv("MINEASTR_LOCAL_RECORDING_CAMERA");
    private static final FrameOverride FRAME = new FrameOverride();

    private RecordingGamma() {}

    @SubscribeEvent(priority = EventPriority.HIGHEST)
    public static void beforeRender(RenderFrameEvent.Pre event) {
        Minecraft game = Minecraft.getInstance();
        restore(game); // Also recover if a previous frame did not complete.
        var server = game.getSingleplayerServer();
        if (game.level == null || game.screen != null || server == null) return;
        boolean playerVideo = HumanRecordingClient.recordingPlayerVideo() && HumanRecording.active(server);
        boolean agentVideo = FOLLOW_SUBJECT != null && !FOLLOW_SUBJECT.isBlank() && HumanRecording.agentRecording(server);
        if (!playerVideo && !agentVideo) return;
        var gamma = game.options.gamma();
        double current = gamma.get();
        double next = FRAME.begin(current, MineAstrClientConfig.RECORDING_GAMMA.get());
        if (current != next) gamma.set(next);
    }

    @SubscribeEvent(priority = EventPriority.LOWEST)
    public static void afterRender(RenderFrameEvent.Post event) {
        restore(Minecraft.getInstance());
    }

    @SubscribeEvent
    public static void onLogout(ClientPlayerNetworkEvent.LoggingOut event) {
        restore(Minecraft.getInstance());
    }

    private static void restore(Minecraft game) {
        if (!FRAME.pending) return;
        var gamma = game.options.gamma();
        double current = gamma.get();
        double next = FRAME.end(current);
        if (current != next) gamma.set(next);
    }

    // Render-thread only. Don't save the temporary value, lower a brighter user
    // setting, or undo an independent change when restoring it after the frame.
    static final class FrameOverride {
        private boolean pending;
        private double original, applied;

        double begin(double current, double floor) {
            if (current >= floor) return current;
            pending = true;
            original = current;
            applied = floor;
            return floor;
        }

        double end(double current) {
            double result = pending && current == applied ? original : current;
            pending = false;
            return result;
        }
    }
}
