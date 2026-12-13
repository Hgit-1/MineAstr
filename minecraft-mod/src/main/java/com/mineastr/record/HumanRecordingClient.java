package com.mineastr.record;

import com.google.gson.JsonObject;
import com.mojang.brigadier.arguments.StringArgumentType;
import com.mineastr.MineAstr;
import java.nio.file.Path;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import net.minecraft.client.Minecraft;
import net.minecraft.client.Screenshot;
import net.minecraft.commands.Commands;
import net.minecraft.network.chat.Component;
import net.neoforged.bus.api.SubscribeEvent;
import net.neoforged.neoforge.client.event.ClientPlayerNetworkEvent;
import net.neoforged.neoforge.client.event.ClientTickEvent;
import net.neoforged.neoforge.client.event.InputEvent;
import net.neoforged.neoforge.client.event.RegisterClientCommandsEvent;
import net.neoforged.neoforge.client.event.RenderFrameEvent;

/** Records Minecraft controls only; never hooks text entry or operating system input. */
public final class HumanRecordingClient {
    private static final AtomicBoolean EXPORTING = new AtomicBoolean();
    private static Path lastRecording;
    private static PlayerVideoCapture video;
    private static CompletableFuture<Void> lastFrames = CompletableFuture.completedFuture(null);

    @SubscribeEvent
    public static void commands(RegisterClientCommandsEvent event) {
        event.getDispatcher().register(Commands.literal("mineastrrecord")
                .then(Commands.literal("start").executes(context -> toggle(true, false))
                        .then(Commands.literal("video").executes(context -> toggle(true, true))))
                .then(Commands.literal("stop").executes(context -> toggle(false, false)))
                .then(Commands.literal("status").executes(context -> status()))
                .then(Commands.literal("mark").then(Commands.argument("label", StringArgumentType.greedyString())
                        .executes(context -> mark(StringArgumentType.getString(context, "label")))))
                .then(Commands.literal("export").executes(context -> export())));
    }

    private static int toggle(boolean start, boolean captureVideo) {
        Minecraft game = Minecraft.getInstance();
        var server = game.getSingleplayerServer();
        if (!HumanRecording.isPrivate(server) || game.player == null) {
            message("录制仅支持未开放局域网的单人世界。");
            return 0;
        }
        var profile = game.player.getGameProfile();
        Path directory = game.gameDirectory.toPath().resolve("mineastr").resolve("recordings").toAbsolutePath();
        server.execute(() -> {
            if (!server.isSingleplayerOwner(profile)) return;
            JsonObject result = start ? HumanRecording.start(server, directory) : HumanRecording.stop(server);
            game.execute(() -> {
                if (result == null) {
                    message(start ? "已有录制会话，或当前世界不支持录制。" : "没有正在运行的录制会话。");
                } else if (start) {
                    if (result.get("started").getAsBoolean()) {
                        if (captureVideo && game.getSingleplayerServer() == server && HumanRecording.active(server)) {
                            video = new PlayerVideoCapture(Path.of(result.get("dir").getAsString()),
                                    com.mineastr.MineAstrClientConfig.RECORDING_VIDEO_GAMMA.get());
                        }
                        message(captureVideo ? "玩家画面与事件录制已开始。使用 /mineastrrecord stop 停止。"
                                : "真人事件录制已开始。使用 /mineastrrecord stop 停止。");
                    } else message("录制启动失败：" + result.get("reason").getAsString());
                } else {
                    String path = result.get("dir").getAsString();
                    boolean complete = result.get("complete").getAsBoolean();
                    if (complete) {
                        lastRecording = Path.of(path);
                        lastFrames = video == null ? CompletableFuture.completedFuture(null) : video.completion();
                    }
                    if (video != null && video.issue() != null) message(video.issue());
                    video = null;
                    message("录制已停止：" + path + "。丢失记录：" + result.get("dropped").getAsLong()
                            + (complete ? "。可用 /mineastrrecord export 导出。" : "。写盘未正常完成。"));
                }
            });
        });
        return 1;
    }

    static boolean recordingPlayerVideo() {
        return video != null && video.issue() == null;
    }

    private static int status() {
        boolean active = HumanRecording.active(Minecraft.getInstance().getSingleplayerServer());
        message(active ? "真人录制中。" : "真人录制未启动。");
        return 1;
    }

    private static int mark(String rawLabel) {
        Minecraft game = Minecraft.getInstance();
        var server = game.getSingleplayerServer();
        if (!HumanRecording.active(server) || game.player == null) {
            message("请先开始真人录制，再添加时间标记。");
            return 0;
        }
        String label = rawLabel.strip();
        if (label.isEmpty() || label.codePointCount(0, label.length()) > 120) {
            message("标记需要 1 至 120 个字符。");
            return 0;
        }
        var id = game.player.getUUID();
        server.execute(() -> {
            var player = server.getPlayerList().getPlayer(id);
            boolean marked = player != null && HumanRecording.mark(player, label);
            game.execute(() -> message(marked ? "已添加时间标记：" + label : "时间标记未写入。"));
        });
        return 1;
    }

    private static int export() {
        Path recording = lastRecording;
        if (recording == null) {
            message("请先启动并停止一段录制，再导出 Rerun 文件。");
            return 0;
        }
        if (!EXPORTING.compareAndSet(false, true)) {
            message("已有 Rerun 导出正在运行。");
            return 0;
        }
        Minecraft game = Minecraft.getInstance();
        CompletableFuture<Void> frames = lastFrames;
        Thread.ofVirtual().name("MineAstr-RerunExport").start(() -> {
            try {
                frames.get(15, TimeUnit.SECONDS);
                Path output = RerunExport.write(recording);
                game.execute(() -> message("Rerun 导出完成：" + output));
            } catch (Exception error) {
                MineAstr.LOGGER.warn("MineAstr Rerun export failed", error);
                game.execute(() -> message("Rerun 导出失败。请检查 Python、rerun-sdk 和客户端日志。JSONL 已保留。"));
            } finally {
                EXPORTING.set(false);
            }
        });
        message("正在后台导出 Rerun 文件。");
        return 1;
    }

    @SubscribeEvent
    public static void captureFrame(RenderFrameEvent.Post event) {
        Minecraft game = Minecraft.getInstance();
        PlayerVideoCapture capture = video;
        if (capture == null || !canSample(game)) return;
        long now = System.nanoTime();
        if (!capture.ready(now)) return;
        long timestamp = System.currentTimeMillis();
        try (var image = Screenshot.takeScreenshot(game.getMainRenderTarget())) {
            capture.submit(now, timestamp, image.getWidth(), image.getHeight(), image.getPixelsRGBA());
        } catch (RuntimeException failure) {
            capture.fail(failure);
        }
    }

    @SubscribeEvent
    public static void disconnected(ClientPlayerNetworkEvent.LoggingOut event) {
        video = null;
    }

    @SubscribeEvent
    public static void sample(ClientTickEvent.Post event) {
        Minecraft game = Minecraft.getInstance();
        var server = game.getSingleplayerServer();
        if (!canSample(game)) return;
        var player = game.player;
        JsonObject input = new JsonObject();
        input.addProperty("forward", player.input.forwardImpulse);
        input.addProperty("strafe", player.input.leftImpulse);
        input.addProperty("jumping", player.input.jumping);
        input.addProperty("sneak_key", game.options.keyShift.isDown());
        input.addProperty("sprint_key", game.options.keySprint.isDown());
        input.addProperty("attack", game.options.keyAttack.isDown());
        input.addProperty("use", game.options.keyUse.isDown());
        input.addProperty("hotbar", player.getInventory().selected);
        input.addProperty("yaw", player.getYRot());
        input.addProperty("pitch", player.getXRot());
        input.addProperty("dimension", player.level().dimension().location().toString());
        input.add("pos", ServerCapture.vec(player.getX(), player.getY(), player.getZ()));
        HumanRecording.input(server, RecordType.INPUT_MOVEMENT, input);
    }

    @SubscribeEvent
    public static void interaction(InputEvent.InteractionKeyMappingTriggered event) {
        Minecraft game = Minecraft.getInstance();
        if (!canSample(game) || !event.getHand().equals(net.minecraft.world.InteractionHand.MAIN_HAND)) return;
        JsonObject input = new JsonObject();
        input.addProperty("action", event.isAttack() ? "attack" : event.isUseItem() ? "use" : "pick_block");
        input.add("pos", ServerCapture.vec(game.player.getX(), game.player.getY(), game.player.getZ()));
        HumanRecording.input(game.getSingleplayerServer(), RecordType.INPUT_INTERACTION, input);
    }

    private static boolean canSample(Minecraft game) {
        return HumanRecording.active(game.getSingleplayerServer()) && game.player != null && !game.isPaused()
                && game.isWindowActive() && game.screen == null && game.getCameraEntity() == game.player;
    }

    private static void message(String text) {
        Minecraft.getInstance().gui.getChat().addMessage(Component.literal(text));
    }
}
