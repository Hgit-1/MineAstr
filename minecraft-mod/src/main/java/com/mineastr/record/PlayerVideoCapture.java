package com.mineastr.record;

import java.awt.Graphics2D;
import java.awt.RenderingHints;
import java.awt.image.BufferedImage;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.TimeUnit;
import javax.imageio.ImageIO;

/** One outstanding frame at a time. File timestamps share MineAstrRecorder's wall clock. */
final class PlayerVideoCapture {
    static final String DIRECTORY = "player-video";
    private static final long INTERVAL_NS = TimeUnit.MILLISECONDS.toNanos(100);
    private static final long MAX_DURATION_NS = TimeUnit.MINUTES.toNanos(30);
    private static final long MAX_BYTES = 512L * 1024 * 1024;
    private static final int MAX_WIDTH = 854;
    private static final int MAX_HEIGHT = 480;

    private final Path directory;
    private final int[] transfer;
    private final long started = System.nanoTime();
    private CompletableFuture<Void> pending = CompletableFuture.completedFuture(null);
    private long lastSample = started - INTERVAL_NS;
    private long lastMillis = Long.MIN_VALUE;
    private long bytes;
    private volatile String issue;

    PlayerVideoCapture(Path recording, double gamma) {
        directory = recording.resolve(DIRECTORY);
        transfer = gammaTable(gamma);
    }

    static int[] gammaTable(double gamma) {
        if (!Double.isFinite(gamma) || gamma < 1.0 || gamma > 2.0) throw new IllegalArgumentException("video gamma");
        int[] table = new int[256];
        for (int i = 0; i < table.length; i++) table[i] = (int) Math.round(255 * Math.pow(i / 255.0, 1.0 / gamma));
        return table;
    }

    boolean ready(long now) {
        if (issue != null) return false;
        if (now - started >= MAX_DURATION_NS) {
            issue = "已达到 30 分钟画面上限，事件继续录制。";
            return false;
        }
        return now - lastSample >= INTERVAL_NS && pending.isDone();
    }

    void submit(long now, long timestamp, int width, int height, int[] abgr) {
        lastSample = now;
        // Skip duplicate/backwards epoch times instead of replacing earlier frames.
        if (timestamp <= lastMillis) return;
        lastMillis = timestamp;
        CompletableFuture<Void> task = new CompletableFuture<>();
        pending = task;
        Thread.ofVirtual().name("MineAstr-PlayerVideo").start(() -> {
            try {
                byte[] jpg = encode(width, height, abgr, transfer);
                if (bytes + jpg.length > MAX_BYTES) {
                    issue = "已达到 512 MiB 画面上限，事件继续录制。";
                    return;
                }
                Files.createDirectories(directory);
                Path temporary = directory.resolve("frame.partial");
                try {
                    Files.write(temporary, jpg);
                    Files.move(temporary, directory.resolve(timestamp + ".jpg"), StandardCopyOption.REPLACE_EXISTING);
                } finally {
                    Files.deleteIfExists(temporary);
                }
                bytes += jpg.length;
            } catch (IOException | RuntimeException failure) {
                fail(failure);
            } finally {
                task.complete(null);
            }
        });
    }

    static byte[] encode(int width, int height, int[] abgr, int[] transfer) throws IOException {
        if (width <= 0 || height <= 0 || (long) width * height != abgr.length) {
            throw new IOException("Invalid framebuffer pixels");
        }
        BufferedImage source = new BufferedImage(width, height, BufferedImage.TYPE_INT_RGB);
        for (int i = 0; i < abgr.length; i++) {
            int color = abgr[i];
            abgr[i] = (transfer[color & 0xff] << 16) | (transfer[(color >>> 8) & 0xff] << 8)
                    | transfer[(color >>> 16) & 0xff];
        }
        source.setRGB(0, 0, width, height, abgr, 0, width);
        double scale = Math.min(1, Math.min((double) MAX_WIDTH / width, (double) MAX_HEIGHT / height));
        BufferedImage frame = source;
        if (scale < 1) {
            frame = new BufferedImage(Math.max(1, (int) (width * scale)), Math.max(1, (int) (height * scale)),
                    BufferedImage.TYPE_INT_RGB);
            Graphics2D graphics = frame.createGraphics();
            try {
                graphics.setRenderingHint(RenderingHints.KEY_INTERPOLATION, RenderingHints.VALUE_INTERPOLATION_BILINEAR);
                graphics.drawImage(source, 0, 0, frame.getWidth(), frame.getHeight(), null);
            } finally {
                graphics.dispose();
            }
        }
        ByteArrayOutputStream output = new ByteArrayOutputStream();
        if (!ImageIO.write(frame, "jpeg", output)) throw new IOException("JPEG encoder unavailable");
        return output.toByteArray();
    }

    String issue() { return issue; }
    CompletableFuture<Void> completion() { return pending; }

    void fail(Exception failure) {
        issue = "画面录制已停止，事件继续录制。请查看客户端日志。";
        com.mineastr.MineAstr.LOGGER.warn("MineAstr player video capture failed", failure);
    }
}
