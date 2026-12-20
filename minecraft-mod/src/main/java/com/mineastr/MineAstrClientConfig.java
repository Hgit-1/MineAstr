package com.mineastr;

import net.neoforged.neoforge.common.ModConfigSpec;

public final class MineAstrClientConfig {
    public enum ScreenshotMode {
        ASK,
        AUTO,
        DISABLED
    }

    private static final ModConfigSpec.Builder BUILDER = new ModConfigSpec.Builder();

    public static final ModConfigSpec.BooleanValue LOCAL_WORLD_SERVER_ENABLED = BUILDER
            .comment(
                    "是否在本地单人世界中启动 MineAstr 集成服务器桥接。",
                    "默认关闭；独立服务器不受此客户端选项影响。")
            .define("localWorldServerEnabled", false);

    public static final ModConfigSpec.EnumValue<ScreenshotMode> SCREENSHOT_MODE = BUILDER
            .comment(
                    "AstrBot 请求截图时客户端如何处理。",
                    "ASK：弹出确认界面，玩家同意后发送；AUTO：自动发送；DISABLED：始终拒绝发送。")
            .defineEnum("screenshotMode", ScreenshotMode.ASK);

    public static final ModConfigSpec.IntValue SCREENSHOT_MAX_WIDTH = BUILDER
            .comment(
                    "发送给 AstrBot 的截图最大宽度。",
                    "数值越大越清晰，但会占用更多网络和模型上下文。")
            .defineInRange("screenshotMaxWidth", 1280, 64, 3840);

    public static final ModConfigSpec.IntValue SCREENSHOT_MAX_HEIGHT = BUILDER
            .comment(
                    "发送给 AstrBot 的截图最大高度。",
                    "建议保持较低数值，避免暴露过多画面细节。")
            .defineInRange("screenshotMaxHeight", 720, 36, 2160);

    /** Minimum vanilla client brightness for actual recorded game frames (not an export filter). */
    public static final ModConfigSpec.DoubleValue RECORDING_GAMMA = BUILDER
            .comment("画面录制时 Minecraft 原生亮度的下限。1.0 为明亮，0.0 保持玩家亮度。",
                    "仅用于录制画面的渲染，不改变存档光照、服务器状态或普通游戏亮度。")
            .defineInRange("recordingGamma", 1.0, 0.0, 1.0);

    public static final ModConfigSpec.DoubleValue RECORDING_VIDEO_GAMMA = BUILDER
            .comment("真实录制画面的伽马校正，默认 1.5 使洞穴暗部更易看清。设为 1.0 保持原始像素亮度。",
                    "仅用于保存的视频帧，不改变游戏亮度或方块光照。")
            .defineInRange("recordingVideoGamma", 1.5, 1.0, 2.0);

    public static final ModConfigSpec.DoubleValue SCREENSHOT_JPEG_QUALITY = BUILDER
            .comment(
                    "截图 JPEG 质量，范围 0.10 到 0.95。",
                    "数值越高越清晰，文件也越大；默认 0.75 适合方块和机器识别。")
            .defineInRange("screenshotJpegQuality", 0.75, 0.10, 0.95);

    public static final ModConfigSpec.IntValue SCREENSHOT_MAX_BYTES = BUILDER
            .comment(
                    "单张截图编码后的最大字节数。",
                    "超过限制时客户端会自动降低质量和尺寸后再发送。")
            .defineInRange("screenshotMaxBytes", 1048576, 8192, 1572864);

    static final ModConfigSpec.ConfigValue<java.util.List<? extends String>> LOCAL_AGENT_WORLDS = BUILDER
            .defineListAllowEmpty("localAgentWorlds", java.util.List.of(),
                    value -> value instanceof String text && text.matches("[a-f0-9-]{36}:(OFF|COMPANION|SURVIVAL)"));

    static final ModConfigSpec SPEC = BUILDER.build();

    private MineAstrClientConfig() {
    }
}
