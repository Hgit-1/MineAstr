package com.mineastr;

import com.mineastr.mixin.ServerConnectionListenerAccessor;
import io.netty.channel.ChannelFuture;
import java.io.IOException;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import net.minecraft.server.MinecraftServer;

/** Opt-in private listener for the integrated-world Agent. */
final class MineAstrLocalAgentServer implements AutoCloseable {
    record Endpoint(String host, int port, String focusPlayer) {}

    private MinecraftServer server;
    private ChannelFuture channel;
    private boolean oldAuthentication;

    synchronized Endpoint start(MinecraftServer current) throws IOException {
        if (server != null || current.isDedicatedServer() || current.isPublished() || current.getSingleplayerProfile() == null) {
            throw new IOException("需要尚未开放到局域网的单人存档");
        }
        var channels = ((ServerConnectionListenerAccessor) current.getConnection()).mineastr$getChannels();
        server = current;
        oldAuthentication = current.usesAuthentication();
        current.setUsesAuthentication(false);
        try {
            synchronized (channels) {
                int previous = channels.size();
                current.getConnection().startTcpServerListener(InetAddress.getByName("127.0.0.1"), 0);
                if (channels.size() != previous + 1) throw new IOException("无法验证临时监听器");
                channel = channels.get(previous);
            }
            if (!(channel.channel().localAddress() instanceof InetSocketAddress address)
                    || address.getAddress() == null || !address.getAddress().isLoopbackAddress()) {
                throw new IOException("拒绝非环回 Agent 入口");
            }
            return new Endpoint(address.getAddress().getHostAddress(), address.getPort(), current.getSingleplayerProfile().getName());
        } catch (IOException | RuntimeException error) {
            close();
            throw error;
        }
    }

    synchronized boolean active() { return channel != null && channel.channel().isActive(); }

    @Override
    public synchronized void close() {
        if (server == null) return;
        server.setUsesAuthentication(oldAuthentication);
        if (channel != null) {
            channel.channel().close().syncUninterruptibly();
            ((ServerConnectionListenerAccessor) server.getConnection()).mineastr$getChannels().remove(channel);
        }
        channel = null;
        server = null;
    }
}
