package com.mineastr;

import net.minecraft.client.gui.GuiGraphics;
import net.minecraft.client.gui.components.Button;
import net.minecraft.client.gui.screens.Screen;
import net.minecraft.network.chat.Component;

final class MineAstrLocalAgentScreen extends Screen {
    private final Screen parent;
    private long nextRefresh;
    private boolean online;
    private boolean startupError;
    private Button companionButton, survivalButton, revokeButton;
    private String note = "仅授权当前存档自主操作，可能改变背包和地形。请先备份。";

    MineAstrLocalAgentScreen(Screen parent) {
        super(Component.literal("启用单人 Agent"));
        this.parent = parent;
    }

    @Override protected void init() {
        int w = Math.min(360, width - 24), x = (width - w) / 2, y = height / 2 + 17;
        companionButton = button(x, y, w, "允许陪玩", () -> select(MineAstrLocalAccess.Mode.COMPANION));
        survivalButton = button(x, y + 23, w, "允许实验性自动生存", () -> select(MineAstrLocalAccess.Mode.SURVIVAL));
        revokeButton = button(x, y + 46, w / 2 - 2, "撤销本存档授权", () -> select(MineAstrLocalAccess.Mode.OFF));
        button(x + w / 2 + 2, y + 46, w / 2 - 2, "配置连接", () ->
                minecraft.setScreen(new MineAstrLocalServerConfigScreen(this)));
        button(x, y + 69, w, "返回", this::onClose);
        updateButtons();
    }

    private Button button(int x, int y, int w, String label, Runnable action) {
        return addRenderableWidget(Button.builder(Component.literal(label), b -> action.run()).bounds(x, y, w, 20).build());
    }

    private void updateButtons() {
        var server = minecraft.getSingleplayerServer();
        boolean privateWorld = server != null && !server.isPublished();
        boolean canEnable = privateWorld && !server.isPaused() && configured();
        companionButton.active = canEnable;
        survivalButton.active = canEnable;
        revokeButton.active = privateWorld && !server.isPaused() && MineAstrLocalAccess.enabled(server);
    }

    private static boolean configured() {
        return MineAstrConfig.ENABLED.getAsBoolean()
                && !MineAstrConfig.TOKEN.get().isBlank() && !MineAstrConfig.TOKEN.get().equals("change-me");
    }

    @Override public void tick() {
        super.tick();
        updateButtons();
    }

    private void select(MineAstrLocalAccess.Mode mode) {
        var client = minecraft;
        var server = client.getSingleplayerServer();
        if (server == null || server.isPublished()) {
            note = "请进入未开放局域网的单人存档。";
            return;
        }
        if (mode != MineAstrLocalAccess.Mode.OFF && !configured()) {
            note = "请先在本地服务端启用连接，使用 Link 配对并保存。";
            return;
        }
        server.execute(() -> {
            try {
                MineAstrLocalAccess.select(server, mode);
                client.execute(() -> note = mode == MineAstrLocalAccess.Mode.OFF ? "已撤销本存档授权。"
                        : "已保存当前存档授权，正在检查运行状态。");
            } catch (RuntimeException error) {
                client.execute(() -> note = "请检查存档状态及配置文件写入权限。");
            }
        });
    }

    @Override public boolean isPauseScreen() { return false; }
    @Override public void onClose() { minecraft.setScreen(parent); }

    @Override public void render(GuiGraphics graphics, int mouseX, int mouseY, float delta) {
        super.render(graphics, mouseX, mouseY, delta);
        var server = minecraft.getSingleplayerServer();
        var bridge = MineAstr.bridge();
        int x = (width - Math.min(360, width - 24)) / 2, y = height / 2 - 91;
        graphics.drawCenteredString(font, title, width / 2, y, 0xFF72E6C1);
        String world = server == null ? "请进入单人存档" : server.getWorldData().getLevelName();
        graphics.drawString(font, font.plainSubstrByWidth(world, width - 2 * x), x, y + 16, 0xFFFFFFFF);
        var mode = MineAstrLocalAccess.mode(server);
        String grant = switch (mode) {
            case OFF -> MineAstrLocalAccess.enabled(server) ? "全局预览开启" : "未授权";
            case COMPANION -> "陪玩";
            case SURVIVAL -> "实验性自动生存";
        };
        graphics.drawString(font, "存档授权 " + grant + " · 桥接 " + (bridge.isStarted() ? "开" : "关")
                + " · AstrBot " + (bridge.isConnected() ? "已连接" : "未连接"), x, y + 31, 0xFFFFFFFF);
        String detail;
        if (server == null || server.isPublished()) detail = "仅支持私有单人世界，请关闭局域网并重进存档。";
        else if (server.isPaused()) detail = "当前已暂停，请恢复游戏。";
        else if (!configured()) detail = "尚未配置连接。点击下方「配置连接」完成 Link 配对。";
        else if (!MineAstrLocalAccess.enabled(server)) detail = "请选择允许陪玩或实验性自动生存。";
        else if (!bridge.isConnected()) detail = "先检查本地服务端的 Link 配对和 AstrBot 监听。";
        else {
            long now = net.minecraft.Util.getMillis();
            if (now >= nextRefresh) {
                nextRefresh = now + 500;
                var status = bridge.agentStatus();
                var awareness = status.getAsJsonObject("server_side_awareness");
                online = status.has("control_ready") && status.get("control_ready").getAsBoolean()
                        && status.has("singleplayer_companion") && status.get("singleplayer_companion").getAsBoolean()
                        && awareness != null && awareness.has("online") && awareness.get("online").getAsBoolean();
                startupError = status.has("state") && "error".equals(status.get("state").getAsString());
            }
            detail = startupError ? "Agent 启动失败，请检查 Node.js 22+ 及游戏日志。"
                    : !online ? "连接已就绪，等待 Agent 加入当前存档。"
                    : mode == MineAstrLocalAccess.Mode.SURVIVAL || mode == MineAstrLocalAccess.Mode.OFF
                            ? "Agent 已上线，可在生存任务图启动。"
                    : "可以陪玩。试试 @AstrBot 蹲下打招呼";
        }
        graphics.drawWordWrap(font, Component.literal(detail), x, y + 46, width - x * 2, 0xFF72E6C1);
        graphics.drawWordWrap(font, Component.literal(note), x, y + 74, width - x * 2, 0xFFFFDDAA);
    }
}
