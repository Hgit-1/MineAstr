package com.mineastr;

import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.time.Duration;
import java.time.Instant;
import java.util.concurrent.CompletableFuture;
import net.minecraft.client.gui.GuiGraphics;
import net.minecraft.client.gui.components.Button;
import net.minecraft.client.gui.components.EditBox;
import net.minecraft.client.gui.screens.Screen;
import net.minecraft.network.chat.Component;
import net.minecraft.network.chat.Style;
import net.minecraft.util.FormattedCharSequence;

final class MineAstrLinkScreen extends Screen {
    private final MineAstrLocalServerConfigScreen parent;
    private final String url, id, name, configuredToken;
    private EditBox code, password, token;
    private String status = "在 AstrBot 的 MineAstr 配对页生成。只导入自己生成的码。";
    private boolean busy;

    MineAstrLinkScreen(MineAstrLocalServerConfigScreen parent, String url, String id, String name, String token) {
        super(Component.literal("MineAstr · Link 配对"));
        this.parent = parent;
        this.url = url;
        this.id = id;
        this.name = name;
        this.configuredToken = token;
    }

    @Override protected void init() {
        int w = Math.min(380, width - 32), x = (width - w) / 2, y = height / 2 - 65;
        code = field(x, y, w, "粘贴 AstrBot 生成的配对码");
        password = field(x, y + 26, w, "配对口令（本机速配留空）");
        token = field(x, y + 52, w, "平台 Token（本机速配留空）");
        int quarter = (w - 12) / 4;
        addRenderableWidget(Button.builder(Component.literal("生成并复制"), b -> process(true))
                .bounds(x, y + 80, quarter, 20).build());
        addRenderableWidget(Button.builder(Component.literal("导入并验证"), b -> process(false))
                .bounds(x + quarter + 4, y + 80, quarter, 20).build());
        addRenderableWidget(Button.builder(Component.literal("仅验证原设置"), b -> {
            if (!busy) process(false, "");
        }).bounds(x + 2 * quarter + 8, y + 80, quarter, 20).build());
        addRenderableWidget(Button.builder(Component.literal("返回"), b -> onClose())
                .bounds(x + 3 * quarter + 12, y + 80, quarter, 20).build());
    }

    private EditBox field(int x, int y, int w, String hint) {
        EditBox field = new EditBox(font, x, y, w, 20, Component.literal(hint));
        field.setHint(Component.literal(hint));
        field.setMaxLength(4096);
        field.setFormatter((value, index) -> FormattedCharSequence.forward("•".repeat(value.length()), Style.EMPTY));
        return addRenderableWidget(field);
    }

    private record Result(String message, String code, String url, String token, String id, String name) {
        static Result error(String message) { return new Result(message, null, null, null, null, null); }
        @Override public String toString() { return message; }
    }

    private void process(boolean generate) {
        if (!generate && code.getValue().isBlank()) {
            status = "请粘贴配对码；测试原有设置请点「仅验证原设置」。";
            return;
        }
        process(generate, code.getValue().strip());
    }

    private void process(boolean generate, String raw) {
        if (busy) return;
        busy = true;
        status = "正在检查配对参数和连接…";
        var client = minecraft;
        String pass = password.getValue();
        String secret = !generate && raw.isEmpty() ? "" : token.getValue().strip();
        CompletableFuture.supplyAsync(() -> check(generate, raw, pass, secret)).thenAccept(result ->
                client.execute(() -> {
                    busy = false;
                    if (client.screen != this) return;
                    status = result.message();
                    if (result.code() != null) client.keyboardHandler.setClipboard(result.code());
                    if (result.url() != null) {
                        parent.acceptLink(result.url(), result.token(), result.id(), result.name());
                        onClose();
                    }
                }));
    }

    private Result check(boolean generate, String raw, String pass, String secret) {
        try {
            URI uri = generate || raw.isEmpty() ? URI.create(url) : null;
            String sid = id, display = name;
            String credential = secret.isEmpty() ? configuredToken : secret;
            String digest = null;
            if (generate) {
                if (pass.isBlank() && !"127.0.0.1".equals(uri.getHost()) && !"localhost".equals(uri.getHost()))
                    return Result.error("远程配对需要口令");
                if (!"ws".equals(uri.getScheme())) return Result.error("当前配对码不保存 TLS 设置，请手动配置 wss");
                var payload = MineAstrLinkCode.payload(id, name, uri.getHost(), uri.getPort(), uri.getPath(),
                        1, credential, Instant.now().getEpochSecond());
                return new Result("已复制地址和认证摘要，不含 Token 原文",
                        MineAstrLinkCode.encode(payload, pass, null, null), null, null, null, null);
            }
            if (!raw.isEmpty()) {
                var decoded = MineAstrLinkCode.decode(raw, pass);
                var p = decoded.payload();
                if (p.get("proto").getAsInt() != 1) return Result.error("桥接协议不兼容，需协议 1");
                String host = p.get("host").getAsString();
                if (!"127.0.0.1".equals(host) && !"localhost".equals(host)
                        && decoded.mode() == MineAstrLinkCode.MODE_QUICK) return Result.error("远程配对需要口令模式");
                uri = new URI("ws", null, host, p.get("port").getAsInt(), p.get("path").getAsString(), null, null);
                sid = p.get("sid").getAsString();
                display = p.get("name").getAsString();
                if (!p.get("digest").isJsonNull()) digest = p.get("digest").getAsString();
                // Never forward an existing credential to an imported endpoint.
                credential = secret;
            }
            if (uri.getUserInfo() != null || uri.getRawQuery() != null || uri.getRawFragment() != null
                    || uri.getHost() == null || !java.util.Set.of("ws", "wss").contains(uri.getScheme()))
                return Result.error("地址无效，请核对地址与路径");
            var http = new URI("wss".equals(uri.getScheme()) ? "https" : "http", null, uri.getHost(),
                    uri.getPort(), uri.getPath(), null, null);
            try (var client = HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(4)).build()) {
                if (!raw.isEmpty() && secret.isEmpty() && "127.0.0.1".equals(uri.getHost())) {
                    var exchange = client.send(HttpRequest.newBuilder(http).timeout(Duration.ofSeconds(5))
                            .header("X-MineAstr-Link", raw).build(), HttpResponse.BodyHandlers.ofString());
                    if (exchange.statusCode() != 200) return Result.error("速配码无效或已过期，请重新生成或填写 Token");
                    credential = exchange.body();
                }
                if (credential.isBlank() || credential.equals("change-me")) return Result.error("缺少有效的消息平台 Token");
                if (digest != null && !MineAstrLinkCode.tokenDigest(credential).equals(digest))
                    return Result.error("鉴权失败，Token 与配对码不一致");
                var response = client.send(HttpRequest.newBuilder(http).timeout(Duration.ofSeconds(5))
                        .header("Authorization", "Bearer " + credential).header("X-MineAstr-Probe", "1").build(),
                        HttpResponse.BodyHandlers.ofString());
                if (response.statusCode() == 401 || response.statusCode() == 403) return Result.error("鉴权失败，请核对 Token");
                if (response.statusCode() != 200) return Result.error("检查路径和插件版本，HTTP " + response.statusCode());
                if (!"1".equals(response.body())) return Result.error("桥接协议不兼容");
            }
            if (raw.isEmpty()) return Result.error("原设置的端口、Token 和协议已通过探测。设置未改动；实际往返请进游戏确认。");
            return new Result("已验证", null, uri.toString(), credential, sid, display);
        } catch (MineAstrLinkCode.LinkException error) {
            return Result.error(error.kind.message);
        } catch (java.io.IOException error) {
            return Result.error("连接不可达，请检查监听、端口映射及网络");
        } catch (Exception error) {
            return Result.error("配对参数无效，请核对地址和配对码");
        }
    }

    @Override public void onClose() { minecraft.setScreen(parent); }

    @Override public void render(GuiGraphics graphics, int mouseX, int mouseY, float delta) {
        super.render(graphics, mouseX, mouseY, delta);
        graphics.drawCenteredString(font, title, width / 2, height / 2 - 87, 0xFF72E6C1);
        graphics.drawWordWrap(font, Component.literal(status), 16, height / 2 + 46, width - 32, 0xFFFFFFFF);
    }
}
