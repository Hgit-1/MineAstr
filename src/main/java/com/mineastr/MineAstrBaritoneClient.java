package com.mineastr;

import net.minecraft.client.Minecraft;
import net.minecraft.core.BlockPos;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.network.protocol.game.ServerboundMovePlayerPacket;
import net.minecraft.world.InteractionHand;
import net.minecraft.world.phys.Vec3;
import net.neoforged.neoforge.client.event.ClientTickEvent;
import net.neoforged.neoforge.client.event.ClientPlayerNetworkEvent;
import net.neoforged.neoforge.client.event.MovementInputUpdateEvent;
import net.neoforged.bus.api.SubscribeEvent;
import net.neoforged.neoforge.network.PacketDistributor;

import java.net.InetSocketAddress;
import java.util.List;
import java.util.Optional;
import java.util.function.Predicate;

/** Optional, explicitly opted-in separate Bot client. No command interpreter is exposed. */
public final class MineAstrBaritoneClient {
    private static final String BOT_UUID = System.getenv("MINEASTR_BARITONE_CLIENT_UUID");
    private static Api api;
    private static MineAstrPayloads.BaritoneCommand active;
    private static String stopReason;
    private static long deadline, nextHeartbeat;
    private static boolean unavailable;
    private static boolean digging;
    private static int digSlot = -1;
    private static float pickupYaw, pickupPitch;
    private static BlockPos pickupOpening, surveyLookTarget, stoneStart;
    private static MineAstrBaritoneWater.Step swimStep;
    private static boolean waterControl, jump, descend;
    private static float forward;
    private static long swimProgressAt, ascentUntil;
    private static Vec3 swimProgress;
    private static BlockPos diveSurface;
    private static long diveDescentUntil, diveReturnUntil;
    private static String diveAbort;

    private MineAstrBaritoneClient() {}

    private static boolean eligible(Minecraft mc) {
        if (BOT_UUID == null || mc.player == null || mc.level == null || mc.hasSingleplayerServer()
                || mc.getConnection() == null || !BOT_UUID.equals(mc.player.getUUID().toString())
                || mc.player.isCreative() || mc.player.isSpectator()) return false;
        var address = mc.getConnection().getConnection().getRemoteAddress();
        return address instanceof InetSocketAddress socket && socket.getAddress() != null
                && socket.getAddress().isLoopbackAddress();
    }

    public static void handle(MineAstrPayloads.BaritoneCommand command) {
        Minecraft mc = Minecraft.getInstance();
        if (!eligible(mc) || api == null) return;
        if ("stop".equals(command.action()) || "stop_iron".equals(command.action()) || "stop_survey_look".equals(command.action())) {
            if (active != null && active.taskId().equals(command.taskId())) {
                if ("stop_iron".equals(command.action()) && "collect_iron".equals(active.action()))
                    pickupOpening = new BlockPos(command.x(), command.y(), command.z());
                if ("stop_survey_look".equals(command.action()) && "survey".equals(active.action()))
                    surveyLookTarget = new BlockPos(command.x(), command.y(), command.z());
                stopReason = "";
                forward = 0;
                jump = descend = false;
            } else report(command.taskId(), "stopped", "");
            return;
        }
        boolean ironPickup = "collect_iron".equals(command.action());
        boolean surveyTurn = "survey_turn".equals(command.action());
        boolean stoneWalk = "stone_walk".equals(command.action());
        boolean dive = MineAstrBaritoneWater.DIVE.equals(command.action());
        if (!(MineAstrBaritoneWater.navigates(command.action()) || surveyTurn || stoneWalk || dive || digAction(command.action())
                || "collect".equals(command.action()) || ironPickup)
                || active != null || command.tolerance() < 0 || command.tolerance() > 2
                || command.seconds() < 1 || command.seconds() > 60
                || !mc.level.dimension().location().toString().equals(command.dimension())) {
            report(command.taskId(), "failed", "不支持的 Baritone 任务或已有任务"); return;
        }
        BlockPos target = new BlockPos(command.x(), command.y(), command.z());
        if (mc.player.blockPosition().distSqr(target) > 64 * 64 || !mc.level.hasChunkAt(target)) {
            report(command.taskId(), "failed", "目标未加载或超过短程上限"); return;
        }
        stoneStart = stoneWalk ? mc.player.blockPosition() : null;
        if (stoneWalk && (!MineAstrBaritoneStoneProbe.walkOffset(stoneStart, target) || command.tolerance() != 0)) {
            report(command.taskId(), "failed", "短台阶只允许走到相邻的已记录站位");
            return;
        }
        active = command;
        pickupOpening = null;
        surveyLookTarget = null;
        if (ironPickup) {
            pickupYaw = mc.player.getYRot();
            pickupPitch = mc.player.getXRot();
        }
        stopReason = null;
        deadline = System.currentTimeMillis() + command.seconds() * 1000L + 1000;
        try {
            api.configure();
            if (stoneWalk) api.set("allowSprint", false);
            if (!api.stop()) throw new IllegalStateException("已有不可立即取消的路径");
            if (surveyTurn) {
                float yaw = Float.parseFloat(command.expectedBlock());
                if (mc.screen != null || !mc.player.onGround() || mc.player.isInWater() || mc.player.isInLava()
                        || mc.player.isPassenger() || !target.equals(mc.player.blockPosition())
                        || !MineAstrBaritoneBackend.yawMatches(yaw, mc.player.getYRot() + 90))
                    throw new IllegalStateException("当前无法在原地安全转向观察");
                turn(mc, yaw, 8);
            } else if (dive) {
                diveSurface = MineAstrBaritoneWater.diveSurface(mc.player, target);
                if (mc.screen != null || command.tolerance() != 0 || command.seconds() < 10 || diveSurface == null)
                    throw new IllegalStateException("当前无法安全下潜");
                takeWaterControl(mc.player, System.currentTimeMillis());
                diveDescentUntil = System.currentTimeMillis() + MineAstrBaritoneWater.DIVE_DESCENT_MS;
            } else if (digAction(command.action())) {
                if (mc.screen != null || mc.gameMode == null || digFace(mc, target) == null
                        || !command.expectedBlock().equals(BuiltInRegistries.BLOCK.getKey(mc.level.getBlockState(target).getBlock()).toString()))
                    throw new IllegalStateException("不能安全采掘目标");
                var state = mc.level.getBlockState(target);
                digSlot = "dig_stone_probe".equals(command.action())
                        ? MineAstrBaritoneStoneProbe.cutSlot(mc.player, state)
                        : MineAstrBaritoneInteraction.digSlot(mc.player, state);
                if (digSlot < 0) throw new IllegalStateException("快捷栏没有合适的工具");
                mc.player.getInventory().selected = digSlot;
                digging = false;
            } else if (!stoneWalk && !surfaceTask()
                    && (!MineAstrBaritoneWater.navigates(command.action()) || !mc.player.isInWater())) {
                api.start(target, command.tolerance());
            }
            report(command.taskId(), "running", "");
        } catch (ReflectiveOperationException | RuntimeException error) {
            stopReason = "Baritone 初始化或路径请求失败";
        }
    }

    @SubscribeEvent
    public static void tick(ClientTickEvent.Pre event) {
        Minecraft mc = Minecraft.getInstance();
        long now = System.currentTimeMillis();
        if (!eligible(mc)) {
            if (active != null) abortDisconnected();
            return;
        }
        if (unavailable) return;
        if (api == null) {
            try { api = new Api(); api.configure(); }
            catch (ReflectiveOperationException | LinkageError | RuntimeException error) {
                unavailable = true;
                MineAstr.LOGGER.warn("MineAstr Baritone API unavailable: {}", error.toString());
                return;
            }
        }
        if (active != null) {
            try {
                if (stopReason == null && (now >= deadline || mc.player.getHealth() < 10 || mc.player.isDeadOrDying()
                        || !active.dimension().equals(mc.level.dimension().location().toString())))
                    stopReason = "路径超时或不满足当前安全约束";
                if (stopReason == null && MineAstrBaritoneWater.navigates(active.action())) waterTick(mc, now);
                if (stopReason == null && MineAstrBaritoneWater.DIVE.equals(active.action())) diveTick(mc, now);
                if (stopReason == null && !waterControl && !api.safeDryPath(mc, stoneStart,
                        new BlockPos(active.x(), active.y(), active.z())))
                    stopReason = "路径必须留在已加载的安全干地";
                if (stopReason == null && digAction(active.action())) digTick(mc);
                if (stopReason != null && !recoverBreath(mc, now) && stopAction(mc)) {
                    if (stopReason.isEmpty() && surveyLookTarget != null) {
                        var face = MineAstrBaritoneInteraction.digFace(mc.player, surveyLookTarget);
                        if (face != null) {
                            Vec3 direction = face.getLocation().subtract(mc.player.getEyePosition());
                            turn(mc, (float) Math.toDegrees(Math.atan2(-direction.x, direction.z)),
                                    (float) -Math.toDegrees(Math.atan2(direction.y, Math.hypot(direction.x, direction.z))));
                        }
                    }
                    if (stopReason.isEmpty() && pickupOpening != null) restorePickupView(mc);
                    report(active.taskId(), stopReason.isEmpty() ? "stopped" : "failed", stopReason);
                    active = null; stopReason = null;
                }
            } catch (ReflectiveOperationException | RuntimeException error) {
                stopReason = "Baritone 路径检查异常";
                try { if (stopAction(mc)) { report(active.taskId(), "failed", stopReason); active = null; } }
                catch (ReflectiveOperationException | RuntimeException ignored) { }
            }
        }
        if (now >= nextHeartbeat) {
            nextHeartbeat = now + 1000;
            report(active == null ? "" : active.taskId(), active == null ? "ready" : "running", "");
        }
    }
    private static boolean surfaceTask() {
        return MineAstrBaritoneWater.navigates(active.action()) && MineAstrBaritoneWater.TARGET.equals(active.expectedBlock());
    }

    private static void waterTick(Minecraft mc, long now) throws ReflectiveOperationException {
        var player = mc.player;
        var level = mc.level;
        BlockPos target = new BlockPos(active.x(), active.y(), active.z());
        boolean wetGoal = surfaceTask();
        BlockPos water = MineAstrBaritoneWater.atPlayer(player);
        forward = 0;
        jump = false;
        if (player.isInLava() || player.isPassenger() || (player.isInWater() && water == null)
                || (wetGoal && !MineAstrBaritoneWater.surface(level, target))) {
            stopReason = "水路已失去开放水面或目标已改变";
            return;
        }
        if (water != null && !MineAstrBaritoneWater.breathing(player)) {
            if (!takeWaterControl(player, now)) return;
            if (player.getAirSupply() < player.getMaxAirSupply() / 2 || !updateSwimProgress(player, now, true)) {
                stopReason = "水面呼吸恢复超时";
            } else jump = true;
            return;
        }
        if (!wetGoal && water == null && player.onGround()
                && MineAstrBaritoneBackend.within(player.blockPosition(), target, active.tolerance())) return;
        if (swimStep != null && (swimStep.water() ? !MineAstrBaritoneWater.surface(level, swimStep.cell())
                : !MineAstrBaritoneWater.exit(level, swimStep.cell()))) swimStep = null;
        if (swimStep != null && horizontallyCentered(player.position(), swimStep.cell())
                && (swimStep.water() ? swimStep.cell().equals(water) : water == null && player.onGround())) swimStep = null;
        if (swimStep == null && (water != null || player.onGround())) {
            BlockPos start = water == null ? player.blockPosition() : water;
            Predicate<BlockPos> openWater = p -> MineAstrBaritoneWater.surface(level, p);
            Predicate<BlockPos> dry = p -> MineAstrBaritoneWater.exit(level, p);
            swimStep = MineAstrBaritoneWater.next(start, water != null, target, wetGoal, openWater, dry);
            if (swimStep == null && wetGoal && water == null)
                swimStep = MineAstrBaritoneWater.entry(start, target, openWater, dry);
        }
        if (swimStep == null) {
            if (water != null || (wetGoal && player.onGround())) {
                stopReason = "附近没有可呼吸的水路可继续前进";
            } else if (waterControl && player.onGround()) {
                // Resume ordinary dry pathing only once a dry exit was reached.
                waterControl = false;
                api.start(target, active.tolerance());
            }
            return;
        }
        if (!takeWaterControl(player, now)) return;
        if (wetGoal && target.equals(water) && horizontalDistance(player.position(), target) < 0.10) {
            jump = true;
            return; // Hold at the surface until the server verifies arrival.
        }
        if (!updateSwimProgress(player, now, false)) {
            stopReason = "水面移动未取得进展";
            return;
        }
        Vec3 direction = Vec3.atCenterOf(swimStep.cell()).subtract(player.position());
        player.setYRot((float) Math.toDegrees(Math.atan2(-direction.x, direction.z)));
        player.setXRot(0);
        if (player.isSprinting()) player.setSprinting(false);
        forward = wetGoal && swimStep.cell().equals(target)
                ? (float) Math.clamp(direction.horizontalDistance() * 0.8, 0.17, 1) : 1;
        jump = water != null;
    }

    private static void diveTick(Minecraft mc, long now) {
        var player = mc.player;
        forward = 0;
        jump = descend = false;
        if (player.isPassenger() || player.isInLava() || !MineAstrBaritoneWater.canAscend(player, diveSurface)) {
            stopReason = "下潜的返回水柱已不可验证";
            return;
        }
        if (player.isSprinting()) player.setSprinting(false);
        BlockPos target = new BlockPos(active.x(), active.y(), active.z());
        if (diveReturnUntil == 0) {
            if (MineAstrBaritoneWater.atDiveDepth(player, target)) {
                diveReturnUntil = now + MineAstrBaritoneWater.DIVE_ASCENT_MS;
            } else if (now >= diveDescentUntil || mc.screen != null
                    || !MineAstrBaritoneWater.diveColumn(diveSurface, target, p -> MineAstrBaritoneWater.source(mc.level, p))
                    || !MineAstrBaritoneWater.descentAir(player.getAirSupply(), player.getMaxAirSupply())) {
                diveAbort = "下潜未到达指定深度或达到空气储备限制";
                diveReturnUntil = now + MineAstrBaritoneWater.DIVE_ASCENT_MS;
            } else {
                descend = player.isInWater();
                if (!descend) stopReason = "下潜已离开水面";
                return;
            }
        }
        if (MineAstrBaritoneWater.atDiveSurface(player, diveSurface)) {
            if (diveAbort != null) stopReason = diveAbort;
        } else if (now >= diveReturnUntil) {
            stopReason = "未能验证已返回可呼吸水面";
        } else {
            jump = true;
        }
    }

    private static boolean horizontallyCentered(Vec3 position, BlockPos cell) {
        return horizontalDistance(position, cell) < 0.24;
    }

    private static double horizontalDistance(Vec3 position, BlockPos cell) {
        return Math.hypot(position.x - cell.getX() - 0.5, position.z - cell.getZ() - 0.5);
    }

    private static boolean takeWaterControl(net.minecraft.client.player.LocalPlayer player, long now)
            throws ReflectiveOperationException {
        if (waterControl) return true;
        if (!api.stop()) {
            stopReason = "无法停止原寻路以切换水路";
            return false;
        }
        waterControl = true;
        swimProgress = player.position();
        swimProgressAt = now;
        return true;
    }

    private static boolean updateSwimProgress(net.minecraft.client.player.LocalPlayer player, long now, boolean vertical) {
        Vec3 delta = player.position().subtract(swimProgress);
        double progress = vertical ? Math.abs(delta.y) : delta.horizontalDistance();
        if (progress >= 0.25) {
            swimProgress = player.position();
            swimProgressAt = now;
        }
        return now - swimProgressAt < 2300;
    }

    /** Stop horizontal movement immediately; finish a short, local ascent before acknowledging stop. */
    private static boolean recoverBreath(Minecraft mc, long now) throws ReflectiveOperationException {
        forward = 0;
        jump = descend = false;
        var player = mc.player;
        boolean dive = MineAstrBaritoneWater.DIVE.equals(active.action());
        if ((!dive && !MineAstrBaritoneWater.navigates(active.action())) || player.isDeadOrDying()
                || player.isInLava() || player.isPassenger()
                || !active.dimension().equals(mc.level.dimension().location().toString())
                || !player.isEyeInFluid(net.minecraft.tags.FluidTags.WATER)
                || (dive ? !MineAstrBaritoneWater.canAscend(player, diveSurface) : MineAstrBaritoneWater.atPlayer(player) == null)
                || !takeWaterControl(player, now)) return false;
        if (ascentUntil == 0) ascentUntil = dive && diveReturnUntil != 0 ? diveReturnUntil
                : now + (dive ? MineAstrBaritoneWater.DIVE_ASCENT_MS : 1500);
        jump = now < ascentUntil;
        return jump;
    }

    @SubscribeEvent
    public static void movement(MovementInputUpdateEvent event) {
        Minecraft mc = Minecraft.getInstance();
        if (active == null || event.getEntity() != mc.player || !eligible(mc)
                || !active.dimension().equals(mc.level.dimension().location().toString())) return;
        var input = event.getInput();
        if ("stone_walk".equals(active.action())) {
            var player = mc.player;
            var target = new BlockPos(active.x(), active.y(), active.z());
            input.up = input.down = input.left = input.right = input.jumping = input.shiftKeyDown = false;
            input.forwardImpulse = input.leftImpulse = 0;
            if (stopReason != null || mc.screen != null || player.isPassenger()
                    || player.isInWater() || player.isInLava()
                    || !MineAstrBaritoneStoneProbe.walkColumn(stoneStart, target, player.blockPosition())) return;
            var delta = Vec3.atBottomCenterOf(target).subtract(player.position());
            double distance = Math.hypot(delta.x, delta.z);
            // Aim for the tread center, not first contact at its edge. Wait for
            // horizontal drift to settle before the server accepts arrival.
            if (distance > .10) {
                turn(mc, (float) Math.toDegrees(Math.atan2(-delta.x, delta.z)), player.getXRot());
                input.up = true;
                input.forwardImpulse = (float) Math.min(.55, Math.max(.25, distance * 1.45));
            }
            input.jumping = target.getY() > stoneStart.getY() && player.onGround()
                    && player.blockPosition().equals(stoneStart);
            return;
        }
        if (!waterControl) return;
        input.left = input.right = input.down = false;
        input.shiftKeyDown = descend && stopReason == null;
        input.leftImpulse = 0;
        input.up = forward > 0 && stopReason == null;
        input.forwardImpulse = input.up ? forward : 0;
        input.jumping = jump;
    }

    @SubscribeEvent
    public static void disconnected(ClientPlayerNetworkEvent.LoggingOut event) {
        abortDisconnected();
        api = null;
        unavailable = false;
        nextHeartbeat = 0;
    }
    private static boolean digAction(String action) {
        return "dig".equals(action) || "dig_stone_probe".equals(action);
    }

    private static net.minecraft.world.phys.BlockHitResult digFace(Minecraft mc, BlockPos target) {
        return "dig_stone_probe".equals(active.action())
                ? MineAstrBaritoneStoneProbe.cutFace(mc.player, target, false)
                : MineAstrBaritoneInteraction.digFace(mc.player, target);
    }

    private static void digTick(Minecraft mc) {
        BlockPos target = new BlockPos(active.x(), active.y(), active.z());
        if (!mc.level.hasChunkAt(target) || mc.gameMode == null || mc.screen != null) {
            stopReason = "采掘环境已改变"; return;
        }
        var state = mc.level.getBlockState(target);
        if (state.isAir()) return; // Wait for authoritative server completion, not client prediction.
        var hit = digFace(mc, target);
        if (hit == null || mc.player.getInventory().selected != digSlot
                || (!mc.player.hasCorrectToolForDrops(state)
                    && !("dig_stone_probe".equals(active.action()) && MineAstrBaritoneStoneProbe.snowClearance(state)))
                || !active.expectedBlock().equals(BuiltInRegistries.BLOCK.getKey(state.getBlock()).toString())) {
            stopReason = "采掘目标或站位已改变"; return;
        }
        Vec3 delta = hit.getLocation().subtract(mc.player.getEyePosition());
        mc.player.setYRot((float) Math.toDegrees(Math.atan2(-delta.x, delta.z)));
        mc.player.setXRot((float) -Math.toDegrees(Math.atan2(delta.y, Math.hypot(delta.x, delta.z))));
        if (!digging) {
            digging = mc.gameMode.startDestroyBlock(target, hit.getDirection());
        } else {
            mc.gameMode.continueDestroyBlock(target, hit.getDirection());
        }
        mc.player.swing(InteractionHand.MAIN_HAND);
    }
    private static void restorePickupView(Minecraft mc) {
        // Recheck the previous opening from where the pickup actually ended.
        // No ore coordinate is sent; the server will recast first-hit rays from here.
        float yaw = pickupYaw, pitch = pickupPitch;
        if (mc.level.hasChunkAt(pickupOpening) && mc.level.getBlockState(pickupOpening).isAir()
                && mc.player.blockPosition().distSqr(pickupOpening) <= 9) {
            Vec3 ahead = Vec3.directionFromRotation(0, pickupYaw);
            Vec3 delta = Vec3.atCenterOf(pickupOpening).add(ahead.scale(1.5)).subtract(mc.player.getEyePosition());
            if (delta.dot(ahead) > 0.35) {
                yaw = (float) Math.toDegrees(Math.atan2(-delta.x, delta.z));
                pitch = (float) -Math.toDegrees(Math.atan2(delta.y, Math.hypot(delta.x, delta.z)));
            }
        }
        turn(mc, yaw, pitch);
    }

    private static void turn(Minecraft mc, float yaw, float pitch) {
        mc.player.setYRot(yaw);
        mc.player.setXRot(pitch);
        mc.getConnection().send(new ServerboundMovePlayerPacket.Rot(yaw, pitch, mc.player.onGround()));
    }
    private static boolean stopAction(Minecraft mc) throws ReflectiveOperationException {
        if (digging && mc.gameMode != null) mc.gameMode.stopDestroyBlock();
        digging = false;
        digSlot = -1;
        swimStep = null;
        waterControl = jump = descend = false;
        forward = 0;
        swimProgress = null;
        swimProgressAt = ascentUntil = 0;
        diveSurface = null;
        diveDescentUntil = diveReturnUntil = 0;
        diveAbort = null;
        return api.stop();
    }
    private static void abortDisconnected() {
        if (api != null && active != null) {
            try { stopAction(Minecraft.getInstance()); } catch (ReflectiveOperationException | RuntimeException ignored) { }
        }
        active = null; stopReason = null; digging = false;
    }
    private static void report(String task, String state, String message) {
        try { PacketDistributor.sendToServer(new MineAstrPayloads.BaritoneReport(task, state, message)); }
        catch (RuntimeException ignored) { /* No corresponding server channel: no task can start. */ }
    }

    // Use only the documented public API of the optional NeoForge 1.11.2 jar.
    // Reflection preserves the ordinary MineAstr build without a Baritone dependency.
    private static final class Api {
        private final Object settings, baritone, behavior, process, input;
        private final Class<?> behaviorType, processType, goalType, inputType, pathType;
        Api() throws ReflectiveOperationException {
            Class<?> apiType = Class.forName("baritone.api.BaritoneAPI");
            settings = apiType.getMethod("getSettings").invoke(null);
            Object provider = apiType.getMethod("getProvider").invoke(null);
            baritone = Class.forName("baritone.api.IBaritoneProvider").getMethod("getPrimaryBaritone").invoke(provider);
            Class<?> baritoneType = Class.forName("baritone.api.IBaritone");
            behavior = baritoneType.getMethod("getPathingBehavior").invoke(baritone);
            process = baritoneType.getMethod("getCustomGoalProcess").invoke(baritone);
            input = baritoneType.getMethod("getInputOverrideHandler").invoke(baritone);
            behaviorType = Class.forName("baritone.api.behavior.IPathingBehavior");
            processType = Class.forName("baritone.api.process.ICustomGoalProcess");
            goalType = Class.forName("baritone.api.pathing.goals.Goal");
            inputType = Class.forName("baritone.api.utils.IInputOverrideHandler");
            pathType = Class.forName("baritone.api.pathing.calc.IPath");
        }
        private void set(String name, Object value) throws ReflectiveOperationException {
            Object setting = settings.getClass().getField(name).get(settings);
            setting.getClass().getField("value").set(setting, value);
        }
        void configure() throws ReflectiveOperationException {
            set("allowBreak", false); set("allowBreakAnyway", List.of()); set("allowPlace", false);
            set("allowInventory", false); set("allowParkour", false); set("allowParkourPlace", false);
            set("allowWaterBucketFall", false); set("allowDownward", false); set("allowSprint", true);
            set("assumeWalkOnWater", false); set("assumeWalkOnLava", false);
            set("maxFallHeightNoWater", 2); set("cutoffAtLoadBoundary", true);
            set("chunkCaching", false); set("pathThroughCachedOnly", false); set("freeLook", false);
            set("legitMine", true); set("allowOnlyExposedOres", true);
        }
        boolean stop() throws ReflectiveOperationException {
            boolean canceled = (Boolean) behaviorType.getMethod("cancelEverything").invoke(behavior);
            inputType.getMethod("clearAllKeys").invoke(input);
            return canceled && !(Boolean) behaviorType.getMethod("hasPath").invoke(behavior);
        }
        void start(BlockPos target, int tolerance) throws ReflectiveOperationException {
            Object goal = tolerance == 0
                    ? Class.forName("baritone.api.pathing.goals.GoalBlock").getConstructor(BlockPos.class).newInstance(target)
                    : Class.forName("baritone.api.pathing.goals.GoalNear").getConstructor(BlockPos.class, int.class).newInstance(target, tolerance);
            processType.getMethod("setGoalAndPath", goalType).invoke(process, goal);
        }
        boolean safeDryPath(Minecraft mc, BlockPos from, BlockPos to) throws ReflectiveOperationException {
            var player = mc.player;
            if (player.isInLava() || player.isInWater()) return false;
            if (from != null && !MineAstrBaritoneStoneProbe.walkColumn(from, to, player.blockPosition())) return false;
            Optional<?> path = (Optional<?>) behaviorType.getMethod("getPath").invoke(behavior);
            if (path.isEmpty()) return true;
            for (Object cell : (List<?>) pathType.getMethod("positions").invoke(path.get())) {
                if (!(cell instanceof BlockPos p) || (from != null && !from.equals(p) && !to.equals(p))
                        || !mc.level.hasChunkAt(p)
                        || !mc.level.getWorldBorder().isWithinBounds(p) || !mc.level.getFluidState(p.above()).isEmpty()
                        || !mc.level.getFluidState(p).isEmpty()) return false;
            }
            return true;
        }
    }
}
