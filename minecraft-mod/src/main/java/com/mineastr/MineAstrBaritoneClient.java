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
    private static BlockPos pickupOpening, surveyLookTarget, stoneStart, caveStart;
    private static MineAstrBaritoneWater.Step swimStep;
    private static java.util.ArrayDeque<BlockPos> shoreRoute;
    private static BlockPos shoreFrom;
    private static boolean waterControl, jump, descend;
    private static BlockPos launchSite;
    private static boolean mounted, disembark;
    private static int boardTicks;
    private static java.util.Set<Integer> existingBoats;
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
                if ("stop_survey_look".equals(command.action()) && ("survey".equals(active.action()) || MineAstrCaveGround.STEP.equals(active.action())))
                    surveyLookTarget = new BlockPos(command.x(), command.y(), command.z());
                stopReason = "";
                forward = 0;
                jump = descend = false;
            } else report(command.taskId(), "stopped", "");
            return;
        }
        boolean sail = MineAstrBaritoneBoat.SEEK.equals(command.action());
        boolean ironPickup = "collect_iron".equals(command.action());
        boolean surveyTurn = "survey_turn".equals(command.action());
        boolean stoneWalk = "stone_walk".equals(command.action());
        boolean caveStep = MineAstrCaveGround.STEP.equals(command.action());
        boolean dive = MineAstrBaritoneWater.DIVE.equals(command.action());
        if (!(sail || MineAstrBaritoneWater.navigates(command.action()) || surveyTurn || stoneWalk || caveStep || dive || digAction(command.action())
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
        caveStart = caveStep ? mc.player.blockPosition().immutable() : null;
        if (caveStep) {
            var ground = MineAstrCaveGround.forPlayer(mc.player, p -> true);
            if (mc.screen != null || command.tolerance() != 0 || mc.player.isPassenger() || mc.player.isInWater()
                    || mc.player.isInLava() || !ground.settled(mc.player,caveStart) || !ground.special(caveStart,target)
                    || !ground.edge(caveStart,target,mc.player.getHealth()) || !ground.visibleStand(mc.player,target)
                    || !ground.canReturn(target,caveStart,mc.player.getHealth())) {
                report(command.taskId(), "failed", "无法核验相邻洞道的落点、净空或回程"); return;
            }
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
            api.configureFor(command.action());
            if (stoneWalk || caveStep) api.set("allowSprint", false);
            if (!api.stop()) throw new IllegalStateException("已有不可立即取消的路径");
            if (sail) {
                if (mc.screen != null || mc.gameMode == null || !target.equals(MineAstrBaritoneBoat.landing(mc.player, p -> true)))
                    throw new IllegalStateException("船或对岸已不可用");
                var dir = Vec3.atBottomCenterOf(target).subtract(mc.player.position()).multiply(1,0,1).normalize();
                var point = mc.player.position().add(dir.scale(2.4)).add(0,-.12,0);
                launchSite = BlockPos.containing(point);
                var diff = point.subtract(mc.player.getEyePosition());
                turn(mc,(float)Math.toDegrees(Math.atan2(-diff.x, diff.z)),
                        (float)-Math.toDegrees(Math.atan2(diff.y, diff.horizontalDistance())));
                existingBoats = new java.util.HashSet<>();
                for (var boat : boats(mc)) existingBoats.add(boat.getId());
                mc.player.getInventory().selected = MineAstrBaritoneBoat.slot(mc.player);
                if (!mc.gameMode.useItem(mc.player, InteractionHand.MAIN_HAND).consumesAction())
                    throw new IllegalStateException("不能在水面放船");
            } else if (surveyTurn) {
                float yaw = Float.parseFloat(command.expectedBlock());
                // Night 2026-12-12, map01 replay15: the "target must equal
                // current block" precheck raced the player's own settling
                // (feet drifted off the goal cell between dispatch and
                // execution), so every turn threw and the backend re-offered
                // it forever. A turn only rotates the camera: it is safe
                // whenever the player is grounded, dry, and screen-free,
                // regardless of which block they stand on. Drop the exact-
                // cell requirement; yaw-match stays as the aim check.
                if (mc.screen != null || !mc.player.onGround() || mc.player.isInWater() || mc.player.isInLava()
                        || mc.player.isPassenger()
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
            } else if (!stoneWalk && !caveStep && !surfaceTask()) {
                boolean travel = MineAstrBaritoneWater.navigates(command.action());
                if (!(travel && startShoreRoute(mc, target, true)) && (!travel || !mc.player.isInWater()))
                    api.start(target, command.tolerance());
            }
            report(command.taskId(), "running", "");
        } catch (ReflectiveOperationException | RuntimeException error) {
            stopReason = "Baritone 初始化或路径请求失败: " + error.getClass().getSimpleName() + ": " + String.valueOf(error.getMessage());
            if (stopReason.length() > 240) stopReason = stopReason.substring(0, 240);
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
                if (stopReason == null && (now >= deadline || mc.player.getHealth() < 10 && !"retreat".equals(active.action()) || mc.player.isDeadOrDying()
                        || !active.dimension().equals(mc.level.dimension().location().toString())))
                    stopReason = "路径超时或不满足当前安全约束";
                if (stopReason == null && MineAstrBaritoneBoat.SEEK.equals(active.action())) sailTick(mc);
                if (stopReason == null && MineAstrBaritoneWater.navigates(active.action())) waterTick(mc, now);
                if (stopReason == null && MineAstrBaritoneWater.DIVE.equals(active.action())) diveTick(mc, now);
                BlockPos destination = new BlockPos(active.x(), active.y(), active.z());
                if (stopReason == null && caveStart != null) {
                    var ground = MineAstrCaveGround.forPlayer(mc.player, p -> true);
                    if (mc.screen != null || mc.player.isInLava() || mc.player.isInWater() || mc.player.isPassenger()
                            || !MineAstrCaveGround.inCorridor(caveStart,destination,mc.player.position())
                            || !(ground.settled(mc.player,destination) || ground.edge(caveStart,destination,mc.player.getHealth())))
                        stopReason = "已核验的落点或净空发生变化";
                }
                if (stopReason == null && launchSite == null && !waterControl && !api.safeDryPath(mc, stoneStart, destination)
                        && !(MineAstrBaritoneWater.navigates(active.action()) && !surfaceTask()
                             && startShoreRoute(mc, destination, false)))
                    stopReason = "没有已加载的安全干路或经核验的水面路线";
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
    private static List<net.minecraft.world.entity.vehicle.Boat> boats(Minecraft mc) {
        return mc.level.getEntitiesOfClass(net.minecraft.world.entity.vehicle.Boat.class,
                new net.minecraft.world.phys.AABB(launchSite).inflate(1.1));
    }

    private static void sailTick(Minecraft mc) {
        var player = mc.player;
        if (mc.screen != null || player.isInLava() || !MineAstrBaritoneWater.breathing(player)) {
            stopReason = "航行状态改变";
            return;
        }
        if (player.getVehicle() instanceof net.minecraft.world.entity.vehicle.Boat boat) {
            if (boat.getControllingPassenger() != player) { stopReason = "未取得船的控制权"; return; }
            mounted = true;
            var delta = Vec3.atBottomCenterOf(new BlockPos(active.x(),active.y(),active.z())).subtract(player.position());
            disembark = delta.horizontalDistance() < 1.85;
        } else if (!mounted && boardTicks++ % 5 == 0) {
            for (var boat : boats(mc)) {
                if (!existingBoats.contains(boat.getId()) && !boat.isVehicle() && player.distanceToSqr(boat) < 9
                        && player.hasLineOfSight(boat)) {
                    mc.gameMode.interact(player, boat, InteractionHand.MAIN_HAND);
                    break;
                }
            }
        }
    }

    private static boolean surfaceTask() {
        return MineAstrBaritoneWater.navigates(active.action()) && MineAstrBaritoneWater.TARGET.equals(active.expectedBlock());
    }

    /** Keep a certified way to the far bank; a dry Baritone path may dip underwater even
     * when a safe surface crossing several blocks to its side exists. Never relax safeDryPath. */
    private static boolean startShoreRoute(Minecraft mc, BlockPos goal, boolean onlyIfWet) throws ReflectiveOperationException {
        var p = mc.player;
        BlockPos water = MineAstrBaritoneWater.atPlayer(p);
        if (p.isPassenger() || p.isInLava() || water == null && (!p.onGround() || p.isInWater())) return false;
        var from = water != null ? water : p.blockPosition();
        var path = MineAstrBaritoneFootpaths.route(p, from, goal);
        if (path.isEmpty() || onlyIfWet && water == null && path.stream().noneMatch(c -> MineAstrBaritoneWater.surface(mc.level, c))) return false;
        if (!takeWaterControl(p, System.currentTimeMillis())) return false;
        shoreFrom = from;
        shoreRoute = new java.util.ArrayDeque<>(path);
        swimStep = null;
        return true;
    }

    private static void shoreTick(Minecraft mc, long now, BlockPos water) {
        var player = mc.player;
        while (!shoreRoute.isEmpty()) {
            var to = shoreRoute.getFirst();
            boolean wet = MineAstrBaritoneWater.surface(mc.level, to);
            if (!MineAstrBaritoneFootpaths.validEdge(player, shoreFrom, to)) { stopReason = "岸边路线的下一步已改变"; return; }
            double distance = horizontalDistance(player.position(), to);
            if (distance <= .30 && (wet ? to.equals(water) : player.onGround() && player.blockPosition().equals(to))) {
                shoreFrom = shoreRoute.removeFirst();
                continue;
            }
            var feet = player.blockPosition();
            if (!(sameColumn(feet, shoreFrom) || sameColumn(feet, to)) || !updateSwimProgress(player, now, false)) {
                stopReason = "未能沿核验的岸边路线站稳：" + shoreFrom.toShortString() + " -> " + to.toShortString(); return;
            }
            var d = Vec3.atBottomCenterOf(to).subtract(player.position());
            player.setYRot((float) Math.toDegrees(Math.atan2(-d.x, d.z)));
            player.setXRot(0);
            if (player.isSprinting()) player.setSprinting(false);
            forward = (float) Math.clamp(distance * 1.6, .25, 1);
            jump = water != null || !wet && to.getY() > feet.getY() && player.onGround();
            return;
        }
        // Final landing still needs the server arrival receipt.
        forward = 0;
        jump = water != null;
    }

    private static boolean sameColumn(BlockPos a, BlockPos b) { return a.getX() == b.getX() && a.getZ() == b.getZ(); }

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
        if (shoreRoute != null) { shoreTick(mc, now, water); return; }
        if (!wetGoal && water == null && !waterControl) return; // Leave dry routes to Baritone.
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
        if (launchSite != null) {
            input.up = input.down = input.left = input.right = input.jumping = input.shiftKeyDown = false;
            input.forwardImpulse = input.leftImpulse = 0;
            if (stopReason != null || mc.screen != null) return;
            if (mc.player.getVehicle() instanceof net.minecraft.world.entity.vehicle.Boat boat) {
                var delta = Vec3.atBottomCenterOf(new BlockPos(active.x(),active.y(),active.z())).subtract(boat.position());
                float yaw = (float)Math.toDegrees(Math.atan2(-delta.x,delta.z));
                float error = net.minecraft.util.Mth.wrapDegrees(yaw - boat.getYRot());
                input.shiftKeyDown = disembark;
                input.left = !disembark && error < -4;
                input.right = !disembark && error > 4;
                input.up = !disembark && Math.abs(error) < 24;
                input.forwardImpulse = input.up ? 1 : 0;
            } else if (mounted && mc.player.isInWater()) {
                input.jumping = input.up = true;
                input.forwardImpulse = 1;
            }
            return;
        }
        if (MineAstrCaveGround.STEP.equals(active.action())) {
            var player = mc.player;
            var target = new BlockPos(active.x(), active.y(), active.z());
            input.up = input.down = input.left = input.right = input.jumping = input.shiftKeyDown = false;
            input.forwardImpulse = input.leftImpulse = 0;
            player.setSprinting(false);
            if (stopReason != null || caveStart == null || mc.screen != null) return;
            var ground = MineAstrCaveGround.forPlayer(player, p -> true);
            var a = ground.stand(caveStart); var b = ground.stand(target);
            if (a == null || b == null || !MineAstrCaveGround.inCorridor(caveStart,target,player.position())) return;
            var delta = Vec3.atBottomCenterOf(target).subtract(player.position());
            double distance = delta.horizontalDistance();
            if (distance > .10) {
                player.setYRot((float) Math.toDegrees(Math.atan2(-delta.x, delta.z)));
                input.up = true;
                input.forwardImpulse = (float) Math.clamp(distance * 1.45, .22, .75);
            }
            input.jumping = MineAstrCaveGround.needsJump(a,b) && ground.settled(player,caveStart);
            return;
        }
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
        caveStart = null;
        swimStep = null;
        shoreRoute = null;
        shoreFrom = null;
        launchSite = null;
        existingBoats = null;
        boardTicks = 0;
        mounted = disembark = false;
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
            // Baseline stays conservative for every task. configureFor()
            // then selectively enables parkour / break / place / inventory
            // only for plain navigation actions (see handle()).
            set("allowBreak", false); set("allowBreakAnyway", List.of()); set("allowPlace", false);
            set("allowInventory", false); set("allowParkour", false); set("allowParkourPlace", false);
            set("allowWaterBucketFall", false); set("allowDownward", false); set("allowSprint", true);
            set("assumeWalkOnWater", false); set("assumeWalkOnLava", false);
            set("maxFallHeightNoWater", 2); set("cutoffAtLoadBoundary", true);
            set("chunkCaching", false); set("pathThroughCachedOnly", false); set("freeLook", false);
            set("legitMine", true); set("allowOnlyExposedOres", true);
        }
        /**
         * Per-task capability profile. Only plain Baritone navigation
         * (goto / survey / collect / retreat) may break/place/parkour;
         * stone-probe walks, cave steps, dig and dive tasks keep the
         * conservative baseline so their recorded-tread and verified-face
         * invariants are never relaxed by this switch.
         * Env opt-outs: MINEASTR_BARITONE_ALLOW_BREAK=0 etc. keep any
         * single capability off without a rebuild.
         */
        void configureFor(String action) throws ReflectiveOperationException {
            boolean navigation = MineAstrBaritoneWater.navigates(action)
                    || "collect".equals(action) || "collect_iron".equals(action);
            java.util.function.Predicate<String> envOn = name -> !"0".equals(System.getenv(name));
            boolean parkour = navigation && envOn.test("MINEASTR_BARITONE_ALLOW_PARKOUR");
            boolean brk = navigation && envOn.test("MINEASTR_BARITONE_ALLOW_BREAK");
            boolean place = navigation && envOn.test("MINEASTR_BARITONE_ALLOW_PLACE");
            boolean inventory = navigation && envOn.test("MINEASTR_BARITONE_ALLOW_INVENTORY");
            set("allowParkour", parkour);
            // Parkour placing stays off even with place on: tower/bridge
            // placement changes world structure and needs its own round.
            set("allowParkourPlace", false);
            set("allowBreak", brk);
            set("allowBreakAnyway", List.of());
            set("allowPlace", place);
            set("allowInventory", inventory);
            if (!navigation) {
                set("allowSprint", true);
            }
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
