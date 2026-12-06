package com.mineastr;

import com.google.gson.JsonArray;
import com.google.gson.JsonNull;
import com.google.gson.JsonObject;
import net.minecraft.core.BlockPos;
import net.minecraft.server.MinecraftServer;
import net.minecraft.server.level.ServerPlayer;
import net.minecraft.core.Direction;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.world.entity.item.ItemEntity;
import net.minecraft.world.item.Item;
import net.minecraft.world.item.ItemStack;
import net.minecraft.world.level.ClipContext;
import net.minecraft.world.level.block.Blocks;
import net.minecraft.world.level.block.FallingBlock;
import net.minecraft.world.phys.HitResult;
import net.minecraft.world.phys.Vec3;
import net.neoforged.neoforge.network.PacketDistributor;

import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.UUID;

/** First-stage Baritone task adapter. All methods except ready() run on the server thread. */
final class MineAstrBaritoneBackend {
    private final MinecraftServer server;
    private final UUID expected;
    private final String username;
    private final MineAstrSurvival survival;
    private MineAstrBaritoneSmelt smeltBatch;
    private boolean smelting;
    private ServerPlayer peer;
    private volatile boolean ready;
    private long lastHeartbeat;
    private final LinkedHashMap<String, JsonObject> recent = new LinkedHashMap<>();
    private final LinkedHashSet<String> fenced = new LinkedHashSet<>();
    private JsonObject active;
    private BlockPos goal;
    private BlockPos surveyResource;
    private String surveySeek;
    private Float surveyYaw;
    private MineAstrBaritoneStoneProbe stoneProbe;
    private MineAstrBaritoneStoneProbe.Step probeStep;
    private int probeSettledTicks;
    private JsonObject probeArgs;
    private int probeCobbleBefore;
    private String dimension;
    private int tolerance;
    private net.minecraft.world.level.block.state.BlockState digBefore;
    private boolean botBreakObserved;
    private boolean waterGoal, waterTransit;
    private BlockPos diveSurface;
    private int minimumAir;
    private MineAstrBaritoneWater.Arrival waterArrival;
    private record MinedVein(ServerPlayer player, String dimension, BlockPos position, long expires) {}
    private MinedVein minedVein;
    private record SurveyLead(ServerPlayer player, String dimension, BlockPos stand, BlockPos target, String seek, long expires) {}
    private SurveyLead surveyedLead;
    private record TableAnchor(ServerPlayer player, String run, String dimension, BlockPos stand, BlockPos table) {}
    private TableAnchor tableAnchor;
    private record Pickup(ItemEntity entity, Item item, int before, int limit) {}
    private Pickup pickup;
    private int pickedUp;
    private String stoppingDetail;
    private long deadline;
    private String stopping;
    private long stopAt;

    MineAstrBaritoneBackend(MinecraftServer server, UUID expected, String username, MineAstrSurvival survival) {
        this.server = server;
        this.expected = expected;
        this.username = username;
        this.survival = survival;
    }

    boolean ready() { return ready; }
    boolean matches(ServerPlayer player) {
        return player != null && !server.isDedicatedServer() && !server.isPublished()
                && expected.equals(player.getUUID()) && username.equals(player.getGameProfile().getName())
                && server.getSingleplayerProfile() != null
                && !server.getSingleplayerProfile().getName().equalsIgnoreCase(username)
                && server.getPlayerList().getPlayer(expected) == player;
    }

    private boolean safeWorld() {
        return !server.isDedicatedServer() && !server.isPublished()
                && MineAstrConfig.AGENT_FORBIDDEN_REGIONS.get().isEmpty();
    }

    void report(ServerPlayer player, MineAstrPayloads.BaritoneReport report) {
        if (!matches(player)) return;
        if ("ready".equals(report.state())) {
            if (peer != null && peer != player) finish("failed", "Bot 客户端连接已更换");
            peer = player;
            if (active == null || smelting) {
                lastHeartbeat = System.currentTimeMillis();
                ready = safeWorld();
            }
            return;
        }
        if (peer != player || active == null || smelting || !id().equals(report.taskId())) return;
        if ("running".equals(report.state())) lastHeartbeat = System.currentTimeMillis();
        else if ("stopped".equals(report.state())) {
            String outcome = stopping == null ? "failed" : stopping;
            if ("completed".equals(outcome) && !arrived()) outcome = "failed";
            String message = "completed".equals(outcome)
                    ? (pickup != null ? "服务端确认掉落物已入包且客户端已停止"
                       : digBefore != null ? "服务端确认目标方块已移除且客户端已停止" : "服务端确认到达且客户端已停止")
                    : stoppingDetail == null ? "动作已停止" : stoppingDetail;
            finish(outcome, message);
        } else if ("failed".equals(report.state())) finish("failed", report.message());
    }

    /** The ordinary server break event is the source of actor attribution. */
    boolean permitBreak(ServerPlayer player, BlockPos pos, net.minecraft.world.level.block.state.BlockState state) {
        if (!expected.equals(player.getUUID()) || server.getPlayerList().getPlayer(expected) != player) return true;
        if (peer != player || !matches(player) || !ready || !safeWorld() || stopping != null
                || active == null || digBefore == null || !goal.equals(pos) || !digBefore.equals(state)
                || System.currentTimeMillis() >= deadline || player.isCreative() || player.isSpectator()
                || player.getHealth() < 10 || !dimension.equals(player.level().dimension().location().toString())
                || !player.serverLevel().mayInteract(player, pos)
                || (!player.hasCorrectToolForDrops(state)
                    && !(probeStep != null && probeStep.dig() && MineAstrBaritoneStoneProbe.snowClearance(state)))
                || !currentDigAllowed()) return false;
        botBreakObserved = true;
        active.addProperty("mining_tool", BuiltInRegistries.ITEM.getKey(player.getMainHandItem().getItem()).toString());
        active.addProperty("tool_slot", player.getInventory().selected);
        return true;
    }

    boolean permitPickup(ServerPlayer player, ItemEntity entity) {
        // During a scoped pickup, nearby unrelated stacks must not change this Bot's inventory.
        if (peer != player || pickup == null) return true;
        return activePickup(player, entity) && !player.isCreative() && !player.isSpectator()
                && player.getHealth() >= 10 && player.level() == entity.level()
                && goal.equals(entity.blockPosition()) && pickupStand(goal) && entity.getItem().is(pickup.item())
                && entity.getItem().getCount() <= pickup.limit() - pickedUp;
    }

    void recordPickup(ServerPlayer player, ItemEntity entity, ItemStack original, ItemStack remaining) {
        if (!activePickup(player, entity) || !original.is(pickup.item())
                || (!remaining.isEmpty() && !remaining.is(pickup.item()))) return;
        int amount = original.getCount() - remaining.getCount();
        if (amount > 0 && amount <= pickup.limit() - pickedUp) pickedUp += amount;
    }

    private boolean activePickup(ServerPlayer player, ItemEntity entity) {
        return active != null && stopping == null && ready && safeWorld() && matches(player)
                && peer == player && pickup != null && pickup.entity() == entity
                && System.currentTimeMillis() < deadline;
    }

    private boolean probeCell(BlockPos pos) { return survival.baritoneProbeCell(peer, pos); }

    private boolean probeAuthorized() {
        return survival.authorizedBaritoneStation(peer, id(), "survey_terrain", probeArgs);
    }

    private boolean currentDigAllowed() {
        return probeStep == null ? MineAstrBaritoneInteraction.digFace(peer, goal) != null
                : probeAuthorized() && probeCell(goal) && MineAstrBaritoneStoneProbe.cutFace(peer, goal, false) != null;
    }

    private String id() { return active.get("task_id").getAsString(); }
    private boolean arrived() {
        if (peer == null || !dimension.equals(peer.level().dimension().location().toString())) return false;
        if (pickup != null) return pickedUp > 0 && peer.getInventory().countItem(pickup.item()) >= pickup.before() + pickedUp;
        if (digBefore != null) return botBreakObserved && peer.level().hasChunkAt(goal) && peer.level().getBlockState(goal).isAir();
        if (probeStep != null && !probeStep.dig())
            return probeSettledTicks >= 3 && MineAstrBaritoneStoneProbe.settledAt(peer, goal)
                    && stoneProbe.safeWalk(probeStep, this::probeCell);
        if (diveSurface != null) return waterArrival.reachedDepth() && waterArrival.stable()
                && MineAstrBaritoneWater.atDiveSurface(peer, diveSurface);
        if (surveyYaw != null) return peer.onGround() && !peer.isInWater() && !peer.isInLava()
                && peer.blockPosition().equals(goal) && yawMatches(peer.getYRot(), surveyYaw);
        if (waterGoal) return waterArrival.stable() && atBreathableGoal();
        if ("escape".equals(surveySeek) || "wood".equals(surveySeek))
            return peer.onGround() && !peer.isInWater() && !peer.isInLava() && !peer.isPassenger()
                    && peer.blockPosition().equals(goal) && (pickupStand(goal) || canopyStand(goal));
        if ("stone_site".equals(surveySeek))
            return peer.onGround() && !peer.isInWater() && !peer.isInLava() && !peer.isPassenger()
                    && peer.blockPosition().equals(goal) && probeFooting(goal);
        if ("table_return".equals(surveySeek))
            return peer.blockPosition().equals(goal) && MineAstrSurvival.dryWorksite(peer)
                    && canUseWorkBlock(tableAnchor.table(), dimension)
                    && peer.level().getBlockState(tableAnchor.table()).is(Blocks.CRAFTING_TABLE);
        return peer.onGround() && !peer.isInWater() && !peer.isInLava() && within(peer.blockPosition(), goal, tolerance);
    }

    static boolean yawMatches(float actual, float expected) {
        return Math.abs(net.minecraft.util.Mth.wrapDegrees(actual - expected)) <= 5;
    }

    private boolean atBreathableGoal() {
        BlockPos surface = MineAstrBaritoneWater.atPlayer(peer);
        return surface != null && surface.getX() == peer.blockPosition().getX()
                && surface.getZ() == peer.blockPosition().getZ() && surface.getY() == goal.getY()
                && within(surface, goal, tolerance) && MineAstrBaritoneWater.surface(peer.level(), goal)
                && MineAstrBaritoneWater.breathing(peer) && !peer.isInLava() && !peer.isPassenger();
    }
    static boolean within(BlockPos actual, BlockPos goal, int tolerance) {
        return actual.distSqr(goal) <= (long) tolerance * tolerance;
    }
    private void stop(String outcome) {
        if (active == null || stopping != null) return;
        if (smelting) {
            finish(outcome, "熔炉操作已停止；已投入的材料留在原炉");
            return;
        }
        stopping = outcome;
        stopAt = System.currentTimeMillis();
        if (peer != null) {
            // Point back along the just-mined opening after the short pickup
            // walk. The command carries only a verified empty block, not ore coordinates.
            BlockPos opening = pickup != null && pickup.item() == net.minecraft.world.item.Items.RAW_IRON
                    && "completed".equals(outcome) ? recentOpening(3) : null;
            // Recheck the originally visible resource from the actual destination
            // before asking the client to look at it. A lead is never a dig receipt.
            boolean faceResource = "completed".equals(outcome) && surveyResource != null
                    && peer.level().hasChunkAt(surveyResource)
                    && matchesSurveyResource(surveySeek, peer.level().getBlockState(surveyResource))
                    && MineAstrBaritoneInteraction.digFace(peer, surveyResource) != null;
            BlockPos point = faceResource ? surveyResource : opening == null ? BlockPos.ZERO : opening;
            String action = faceResource ? "stop_survey_look" : opening == null ? "stop" : "stop_iron";
            PacketDistributor.sendToPlayer(peer, new MineAstrPayloads.BaritoneCommand(id(), action,
                    point.getX(), point.getY(), point.getZ(), 0, "", 0, ""));
        }
    }
    private void finish(String state, String message) {
        if (active == null) return;
        active.addProperty("state", state);
        active.addProperty("message", message);
        active.addProperty("updated_at_ms", System.currentTimeMillis());
        String taskType = active.get("task_type").getAsString();
        if (smelting) {
            boolean completed = "completed".equals(state);
            active.add("work_result", smeltBatch.receipt(completed, !completed && matches(peer) && smeltBatch.intact()));
            if (completed) smeltBatch = null;
            smelting = false;
        }
        boolean survey = "survey_terrain".equals(taskType);
        if ((survey || waterGoal || waterTransit || diveSurface != null) && matches(peer)) {
            JsonObject receipt = new JsonObject();
            receipt.addProperty("operation", taskType);
            receipt.add("position", position(peer.blockPosition()));
            if (survey) {
                receipt.addProperty("seek", surveySeek);
                if ("wood".equals(surveySeek) || "escape".equals(surveySeek))
                    receipt.addProperty("footing", canopyStand(peer.blockPosition()) ? "canopy"
                            : pickupStand(peer.blockPosition()) ? "dry_ground" : "other");
                if (surveyResource != null) receipt.add("visible_lead", position(surveyResource));
                if ("completed".equals(state)) {
                    surveyedLead = surveyResource == null ? null : new SurveyLead(peer, dimension, peer.blockPosition(),
                            surveyResource, surveySeek, System.currentTimeMillis() + 10_000);
                    if (surveyResource != null)
                        receipt.addProperty("lead_reachable_on_arrival", reachableSurveyLead() != null);
                }
            }
            if (probeStep != null) {
                if ("completed".equals(state)) stoneProbe.arrived(probeStep);
                receipt.addProperty("probe_phase", probeStep.phase());
                receipt.addProperty("probe_depth", stoneProbe.depth());
                receipt.addProperty("probe_at_anchor", stoneProbe.atAnchor());
                receipt.addProperty("cobblestone_before", probeCobbleBefore);
                receipt.addProperty("cobblestone_after", cobbleCount());
                if ("completed".equals(state) && "return".equals(probeStep.phase()) && stoneProbe.atAnchor()) stoneProbe = null;
            }
            if (surveyYaw != null) {
                receipt.addProperty("movement", "turn");
                receipt.addProperty("yaw", peer.getYRot());
            } else if (survey && probeStep == null && "completed".equals(state)) {
                receipt.addProperty("movement", "walk");
            }
            if (waterGoal || waterTransit) {
                receipt.addProperty("water_transit_observed", waterTransit);
                receipt.addProperty("surface_target", waterGoal);
                receipt.addProperty("breathable_surface_arrival", waterGoal && "completed".equals(state) && arrived());
                receipt.addProperty("air_supply", peer.getAirSupply());
            }
            if (diveSurface != null) {
                receipt.addProperty("water_mode", "dive");
                receipt.add("return_surface", position(diveSurface));
                receipt.addProperty("dive_depth_observed", waterArrival.reachedDepth());
                receipt.addProperty("breathable_ascent_verified", waterArrival.reachedDepth() && arrived());
                receipt.addProperty("minimum_air_observed", minimumAir);
            }
            active.add("terrain_result", receipt);
        }
        if (digBefore != null && matches(peer) && peer.level().hasChunkAt(goal)) {
            active.addProperty("block_before", BuiltInRegistries.BLOCK.getKey(digBefore.getBlock()).toString());
            active.addProperty("block_after", BuiltInRegistries.BLOCK.getKey(peer.level().getBlockState(goal).getBlock()).toString());
            if ("completed".equals(state) && MineAstrBaritoneInteraction.iron(digBefore) && arrived())
                minedVein = new MinedVein(peer, dimension, goal, System.currentTimeMillis() + 60_000);
        }
        if (pickup != null && matches(peer)) {
            JsonObject receipt = new JsonObject();
            receipt.addProperty("operation", "collect_items");
            receipt.addProperty("item_id", BuiltInRegistries.ITEM.getKey(pickup.item()).toString());
            receipt.addProperty("entity_uuid", pickup.entity().getUUID().toString());
            receipt.addProperty("picked_up", pickedUp);
            receipt.addProperty("inventory_before", pickup.before());
            receipt.addProperty("inventory_after", peer.getInventory().countItem(pickup.item()));
            active.add("terrain_result", receipt);
        }
        pickup = null;
        pickedUp = 0;
        stoppingDetail = null;
        digBefore = null;
        botBreakObserved = false;
        surveyResource = null;
        surveySeek = null;
        surveyYaw = null;
        probeStep = null;
        probeSettledTicks = 0;
        probeArgs = null;
        waterGoal = waterTransit = false;
        diveSurface = null;
        waterArrival = null;
        recent.put(id(), active);
        while (recent.size() > 128) recent.remove(recent.keySet().iterator().next());
        active = null;
        stopping = null;
    }

    void tick() {
        long now = System.currentTimeMillis();
        if (!matches(peer) || now - lastHeartbeat > 4000) {
            ready = false;
            if (active != null) {
                if (matches(peer)) stop("failed");
                else finish("failed", "Bot 已离线");
            }
        }
        if (active == null) return;
        if (smelting) {
            tickSmelt(now);
            return;
        }
        if (probeStep != null && !probeStep.dig())
            probeSettledTicks = MineAstrBaritoneStoneProbe.settledAt(peer, goal) ? Math.min(3, probeSettledTicks + 1) : 0;
        if (digBefore == null && pickup == null && dimension.equals(peer.level().dimension().location().toString())) {
            waterTransit |= peer.isInWater();
            if (diveSurface != null) {
                minimumAir = Math.min(minimumAir, peer.getAirSupply());
                boolean atDepth = MineAstrBaritoneWater.atDiveDepth(peer, goal)
                        && MineAstrBaritoneWater.canAscend(peer, diveSurface);
                waterArrival.observe(peer.level().getGameTime(), atDepth,
                        waterArrival.reachedDepth() && MineAstrBaritoneWater.atDiveSurface(peer, diveSurface));
            } else if (waterGoal) {
                waterArrival.observe(peer.level().getGameTime(), false, atBreathableGoal());
            }
        }
        if (!safeWorld() || !ready || peer.isDeadOrDying() || peer.isCreative() || peer.isSpectator()
                || peer.getHealth() < 10 || !dimension.equals(peer.level().dimension().location().toString())) stop("failed");
        else if (probeStep != null && (!probeAuthorized()
                || (!probeStep.dig() && !stoneProbe.safeWalk(probeStep, this::probeCell)))) {
            if (stopping == null) stoppingDetail = "[stone_probe:unsafe] 台阶或动作授权已变化";
            stop("failed");
        }
        else if (now >= deadline) {
            if (stopping == null && "survey_terrain".equals(active.get("task_type").getAsString()))
                stoppingDetail = "[survey:timeout] 未在探索时限内到达选定站位，停止本次路线";
            stop("failed");
        } else if (arrived()) stop("completed");
        else if (pickup != null && (!pickup.entity().isAlive() || !goal.equals(pickup.entity().blockPosition())
                || !pickupStand(goal) || !pickup.entity().getItem().is(pickup.item())
                || pickup.entity().getItem().getCount() > pickup.limit() - pickedUp)) {
            if (stopping == null) stoppingDetail = "[pickup:no_entity] 掉落物已离开选定站位或不再满足拾取条件";
            stop("failed");
        } else if (digBefore != null && (!peer.level().hasChunkAt(goal)
                || !digBefore.equals(peer.level().getBlockState(goal))
                || !peer.serverLevel().mayInteract(peer, goal)
                || !currentDigAllowed())) stop("failed");
        // Never accept a second task until the client acknowledges the stop or disconnects.
        if (stopping != null && now - stopAt > 5000) ready = false;
    }

    void close() {
        if (active != null && matches(peer)) stop("canceled");
        ready = false;
    }

    JsonObject request(String endpoint, JsonObject body) {
        tick();
        return switch (endpoint) {
            case "/status" -> status();
            case "/observe" -> observe(body);
            case "/task" -> submit(body);
            case "/cancel" -> cancel(body);
            default -> throw new IllegalArgumentException("Baritone 首阶段尚未迁移接口 " + endpoint);
        };
    }

    private JsonObject submit(JsonObject body) {
        String id = body.get("task_id").getAsString();
        if (!id.matches("[A-Za-z0-9_-]{1,96}")) throw new IllegalArgumentException("无效任务 ID");
        String type = body.get("task_type").getAsString();
        boolean collect = "collect_items".equals(type);
        boolean work = switch (type) { case "craft", "place_block", "furnace_process" -> true; default -> false; };
        if (work && !(body.has("survival_task") && body.get("survival_task").getAsBoolean()))
            return refusal("survival_authorization_required", "合成、工作站放置和熔炼需要本次生存运行的授权");
        if (!"goto".equals(type) && !"survey_terrain".equals(type) && !"dig_block".equals(type) && !collect && !work)
            return refusal("unsupported_action", "Baritone 尚未迁移动作 " + type);
        if (recent.containsKey(id) || active != null && id().equals(id)) return accepted(id);
        if (fenced.contains(id)) throw new IllegalStateException("已取消的任务 ID 不可重放");
        if (!ready || active != null || !matches(peer) || !safeWorld() || peer.isCreative() || peer.isSpectator())
            throw new IllegalStateException("Baritone Bot 尚未就绪或仍有任务");
        JsonObject args = body.getAsJsonObject("args");
        if (args.has("protected_regions") && !args.getAsJsonArray("protected_regions").isEmpty())
            throw new IllegalArgumentException("Baritone 暂不支持临时禁区路径约束");
        if (work) return submitWork(id, type, args);
        Pickup selected = null;
        String command = "goto";
        BlockPos resourceToApproach = null;
        String seek = null;
        Float yawToSurvey = null;
        dimension = peer.level().dimension().location().toString();
        if (collect) {
            selected = selectPickup(args);
            if (selected == null) return refusal("no_visible_drop", "没有可见且可安全接近的匹配掉落物");
            goal = selected.entity().blockPosition();
            tolerance = 0;
            command = selected.item() == net.minecraft.world.item.Items.RAW_IRON ? "collect_iron" : "collect";
        } else if ("survey_terrain".equals(type)) {
            seek = args.has("seek") ? args.get("seek").getAsString() : "";
            if ("stone_probe".equals(seek) || "stone_return".equals(seek)) return submitStoneProbe(id, args, seek);
            boolean returningToTable = "table_return".equals(seek);
            if ((returningToTable || "stone_site".equals(seek) || "worksite".equals(seek) || "escape".equals(seek)) && (survival == null
                    || !survival.authorizedBaritoneStation(peer, id, type, args)))
                return refusal("survival_authorization_required", "寻找安全站位需要本次生存运行的授权");
            var escapeRejections = new java.util.ArrayList<String>();
            SurveyStand stand = returningToTable ? tableReturnStand(id)
                    : "escape".equals(seek) ? escapeStand(id, escapeRejections) : surveyGoal(seek);
            if (stand == null && returningToTable)
                return refusal("table_return_unavailable", "本次放置工作台的站位未记录、过远或已不安全");
            if (stand == null && "escape".equals(seek))
                return refusal("escape_exhausted", "短距离退路均被拒绝：" + String.join("；", escapeRejections));
            if (stand == null) {
                goal = peer.blockPosition();
                if (!peer.onGround() || peer.isInWater() || peer.isInLava() || peer.isPassenger())
                    return refusal("no_visible_route", "当前没有可用于换向观察的安全干地站位");
                if (recent.values().stream().filter(task -> task.has("survey_turn")
                        && "completed".equals(task.get("state").getAsString())
                        && position(goal).equals(task.get("goal"))).count() >= 3)
                    return refusal("survey_exhausted", "当前站位四个方向都没有未尝试的安全探索站位");
                // Turn the actual client and observe again on the next plan.
                // This fallback never samples behind the Bot or requests a path.
                yawToSurvey = net.minecraft.util.Mth.wrapDegrees(peer.getYRot() + 90);
                command = "survey_turn";
            } else {
                goal = stand.position();
                resourceToApproach = stand.resource();
                command = "survey";
            }
            tolerance = 0;
        } else {
            goal = new BlockPos(args.get("x").getAsInt(), args.get("y").getAsInt(), args.get("z").getAsInt());
            dimension = args.has("dimension") ? args.get("dimension").getAsString() : "minecraft:overworld";
            tolerance = args.has("tolerance") ? args.get("tolerance").getAsInt() : 0;
        }
        if (tolerance < 0 || tolerance > 2 || !dimension.equals(peer.level().dimension().location().toString())
                || peer.blockPosition().distSqr(goal) > 64 * 64 || !peer.level().hasChunkAt(goal))
            throw new IllegalArgumentException("仅支持同维度已加载的 64 格内目标与 0–2 格容差");
        boolean dig = "dig_block".equals(type);
        boolean navigation = "goto".equals(type) || "survey_terrain".equals(type);
        String waterMode = args.has("water_mode") ? args.get("water_mode").getAsString() : "surface";
        boolean dive = "dive".equals(waterMode) && "goto".equals(type);
        if (!"surface".equals(waterMode) && !dive)
            return refusal("unsupported_water_mode", "仅支持水面通行或明确指定的短距离垂直下潜");
        boolean selectedWaterGoal = navigation && MineAstrBaritoneWater.surface(peer.level(), goal);
        BlockPos selectedDiveSurface = dive && tolerance == 0 ? MineAstrBaritoneWater.diveSurface(peer, goal) : null;
        if (dive && selectedDiveSurface == null)
            return refusal("unsafe_dive", "下潜需要零容差，并从有充足空气的开放水面沿同一源水柱下潜两至三格");
        if (navigation && !dive && !peer.level().getFluidState(goal).isEmpty() && !selectedWaterGoal)
            return refusal("unsafe_water_goal", "水中目标必须是上方有呼吸空间的已加载源水表面");
        if (dig && !peer.serverLevel().mayInteract(peer, goal))
            return refusal("unsafe_or_unreachable_block", "服务端不允许在该位置交互");
        if (dig && !goal.equals(reachableSurveyLead()) && !visibleHits(16).contains(goal) && !exposedVein().contains(goal)
                && !(isSurveyResource(peer.level().getBlockState(goal)) && currentViewDigFace(goal)))
            return refusal("unsafe_or_unreachable_block", "目标不在当前可见采样范围内");
        if (dig && MineAstrBaritoneInteraction.digSlot(peer, peer.level().getBlockState(goal)) < 0)
            return refusal("no_correct_hotbar_tool", "快捷栏没有能采下这块矿的工具");
        if (dig && (tolerance != 0 || MineAstrBaritoneInteraction.digFace(peer, goal) == null))
            return refusal("unsafe_or_unreachable_block", "目标距离或站位不安全");
        if (dive && args.has("timeout_seconds") && args.get("timeout_seconds").getAsInt() < 10)
            return refusal("unsafe_dive_timeout", "下潜与返回水面至少需要 10 秒任务预算");
        digBefore = dig ? peer.level().getBlockState(goal) : null;
        int seconds = args.has("timeout_seconds") ? args.get("timeout_seconds").getAsInt() : collect ? 12 : dive ? 12 : 45;
        seconds = Math.clamp(seconds, 1, collect ? 15 : 60);
        if ("survey_terrain".equals(type))
            seconds = Math.min(seconds, "table_return".equals(seek) ? 24
                    : surveyTimeoutSeconds(yawToSurvey != null, peer.blockPosition().distSqr(goal)));
        long now = System.currentTimeMillis();
        pickup = selected;
        waterGoal = selectedWaterGoal;
        diveSurface = selectedDiveSurface;
        waterArrival = waterGoal || dive ? new MineAstrBaritoneWater.Arrival() : null;
        minimumAir = peer.getAirSupply();
        surveyResource = resourceToApproach;
        surveySeek = seek;
        surveyYaw = yawToSurvey;
        active = new JsonObject();
        if (surveyYaw != null) active.addProperty("survey_turn", true);
        if ("wood".equals(seek) || "escape".equals(seek))
            active.add("survey_from", position(peer.blockPosition()));
        active.addProperty("task_id", id);
        active.addProperty("task_type", type);
        active.add("goal", position(goal));
        active.addProperty("state", "running");
        active.addProperty("created_at_ms", now);
        active.addProperty("updated_at_ms", now);
        deadline = now + seconds * 1000L;
        try {
            PacketDistributor.sendToPlayer(peer, new MineAstrPayloads.BaritoneCommand(id,
                    dig ? "dig" : dive ? MineAstrBaritoneWater.DIVE : command,
                    goal.getX(), goal.getY(), goal.getZ(), tolerance, dimension, seconds,
                    dig ? BuiltInRegistries.BLOCK.getKey(digBefore.getBlock()).toString()
                            : surveyYaw != null ? Float.toString(surveyYaw) : waterGoal ? MineAstrBaritoneWater.TARGET : ""));
        } catch (RuntimeException error) {
            finish("failed", "无法发送 Baritone 任务");
            throw error;
        }
        return accepted(id);
    }
    private int cobbleCount() { return peer.getInventory().countItem(net.minecraft.world.item.Items.COBBLESTONE); }

    private JsonObject submitStoneProbe(String id, JsonObject args, String seek) {
        if (survival == null || !survival.authorizedBaritoneStation(peer, id, "survey_terrain", args)
                || peer.level().dimension() != net.minecraft.world.level.Level.OVERWORLD)
            return refusal("survival_authorization_required", "短台阶只允许本次主世界生存运行");
        boolean returning = "stone_return".equals(seek);
        String prefix = id.substring(0, id.lastIndexOf('-'));
        MineAstrBaritoneStoneProbe.Choice choice = null;
        if (stoneProbe == null || !stoneProbe.matches(peer, prefix)) {
            if (returning) return refusal("probe_no_return", "没有本次运行的台阶回程记录");
            if (peer.getInventory().countItem(net.minecraft.world.item.Items.WOODEN_PICKAXE) == 0
                    || peer.getInventory().countItem(net.minecraft.world.item.Items.STONE_PICKAXE) > 0 || cobbleCount() >= 3)
                return refusal("probe_not_needed", "仅在已有木镐、未满三块圆石时探挖");
            var candidate = new MineAstrBaritoneStoneProbe(peer, prefix, peer.getDirection());
            choice = candidate.next(false, this::probeCell);
            if (choice.step() == null) return refusal("probe_no_site", choice.reason());
            stoneProbe = candidate;
        } else choice = stoneProbe.next(returning || cobbleCount() >= 3, this::probeCell);
        if (choice.step() == null) {
            if ("at_anchor".equals(choice.reason())) {
                stoneProbe = null;
                return refusal("probe_at_anchor", "已回到短台阶起点");
            }
            return refusal(returning ? "probe_no_return" : "probe_no_cut", choice.reason());
        }
        var step = choice.step();
        long now = System.currentTimeMillis();
        goal = step.target();
        surveySeek = seek;
        tolerance = 0;
        probeStep = step;
        probeArgs = args.deepCopy();
        probeCobbleBefore = cobbleCount();
        digBefore = step.dig() ? peer.level().getBlockState(goal) : null;
        active = new JsonObject();
        active.addProperty("task_id", id);
        active.addProperty("task_type", "survey_terrain");
        active.add("goal", position(goal));
        active.addProperty("state", "running");
        active.addProperty("created_at_ms", now);
        active.addProperty("updated_at_ms", now);
        deadline = now + 6000;
        try {
            PacketDistributor.sendToPlayer(peer, new MineAstrPayloads.BaritoneCommand(id,
                    step.dig() ? "dig_stone_probe" : "stone_walk", goal.getX(), goal.getY(), goal.getZ(), 0, dimension, 6,
                    step.dig() ? BuiltInRegistries.BLOCK.getKey(digBefore.getBlock()).toString() : ""));
        } catch (RuntimeException error) {
            finish("failed", "无法发送短台阶动作");
            throw error;
        }
        return accepted(id);
    }

    private JsonObject submitWork(String id, String type, JsonObject args) {
        if (survival == null || !survival.authorizedBaritoneStation(peer, id, type, args))
            return refusal("work_refused", "工作站操作需要同一 Bot、有效授权、足够生命值和关闭界面");
        if (!MineAstrSurvival.dryWorksite(peer))
            return refusal("unsafe_worksite_stance", "当前站位不适合工作，需先找到附近安全干地");
        boolean craft = "craft".equals(type);
        boolean place = "place_block".equals(type);
        int station = -1;
        dimension = peer.level().dimension().location().toString();
        goal = peer.blockPosition();
        if (!craft) {
            goal = new BlockPos(args.get("x").getAsInt(), args.get("y").getAsInt(), args.get("z").getAsInt());
            if (!canUseWorkBlock(goal, args.get("dimension").getAsString()))
                return refusal("unsafe_worksite", "工作站必须可见且在原版交互范围内");
        }
        if (place) {
            station = switch (args.get("item_id").getAsString()) {
                case "minecraft:crafting_table" -> 0;
                case "minecraft:furnace" -> 1;
                default -> -1;
            };
            if (station < 0) return refusal("unsupported_action", "Baritone 放置当前仅支持工作台和熔炉");
            boolean underground = args.has("underground_station") && args.get("underground_station").getAsBoolean();
            if (peer.getBoundingBox().intersects(new net.minecraft.world.phys.AABB(goal))
                    || (!underground && !pickupStand(goal)))
                return refusal("unsafe_worksite", "放置位置不是安全空格，或将挡住 Bot");
        }
        try {
            if (!craft && !place) {
                if (smeltBatch != null && smeltBatch.sameRun(peer, id)) {
                    if (!smeltBatch.sameBatch(peer, id, args))
                        return refusal("pending_furnace_batch", "本次运行已有未取出的熔炼批次");
                    if (!smeltBatch.intact())
                        return refusal("furnace_batch_changed", "原熔炉或炉内物品已变化；不会重复投入材料");
                } else smeltBatch = MineAstrBaritoneSmelt.start(peer, id, goal, args);
            }
            long now = System.currentTimeMillis();
            active = new JsonObject();
            active.addProperty("task_id", id);
            active.addProperty("task_type", type);
            active.add("goal", position(goal));
            active.addProperty("state", "running");
            active.addProperty("created_at_ms", now);
            active.addProperty("updated_at_ms", now);
            if (!craft && !place) {
                smelting = true;
                deadline = now + 85_000;
                active.add("work_result", smeltBatch.receipt(false, true));
            } else {
                var payload = args.deepCopy();
                payload.addProperty("task_id", id);
                payload.addProperty("task_suffix", id.substring(id.lastIndexOf('-') + 1));
                payload.addProperty("station", station);
                if (craft) {
                    payload.remove("task_suffix");
                    payload.remove("station");
                }
                active.add("work_result", craft ? survival.craft(peer, payload) : survival.placeStation(peer, payload));
                if (place && station == 0)
                    tableAnchor = new TableAnchor(peer, id.substring(0, id.lastIndexOf('-')), dimension,
                            peer.blockPosition(), goal);
                finish("completed", "Minecraft 服务端已确认同一 Bot 的工作站动作");
            }
        } catch (IllegalArgumentException | IllegalStateException error) {
            if (active == null) return refusal("work_refused", error.getMessage());
            finish("failed", error.getMessage());
        }
        return accepted(id);
    }

    private SurveyStand tableReturnStand(String task) {
        int suffix = task.lastIndexOf('-');
        if (tableAnchor == null || suffix < 0 || peer != tableAnchor.player()
                || !tableAnchor.run().equals(task.substring(0, suffix)) || !dimension.equals(tableAnchor.dimension())) return null;
        var stand = tableAnchor.stand();
        if (peer.blockPosition().distSqr(stand) > 64 * 64 || !probeCell(stand) || !probeCell(stand.above())
                || !MineAstrSurvival.dryWorksiteAt(peer, stand, Vec3.atBottomCenterOf(stand))) return null;
        return new SurveyStand(stand, null, 0);
    }

    private boolean canUseWorkBlock(BlockPos pos, String wantedDimension) {
        return peer.canInteractWithBlock(pos, 0) && peer.serverLevel().mayInteract(peer, pos)
                && MineAstrSurvival.visible(peer, pos, wantedDimension);
    }

    private void tickSmelt(long now) {
        if (survival.revokingBaritoneWork(peer, id())) {
            stop("canceled");
            return;
        }
        if (!ready || !safeWorld() || now >= deadline || !smeltBatch.intact()
                || !survival.mayUseBaritoneStation(peer, id(), "furnace_process", smeltBatch.args())
                || !canUseWorkBlock(goal, dimension)) {
            finish("failed", "熔炼等待已停止；不会重复投入材料");
            return;
        }
        try {
            if (smeltBatch.collectWhenReady()) finish("completed", "Minecraft 服务端已确认炉内铁锭进入同一 Bot 背包");
        } catch (IllegalStateException error) {
            finish("failed", error.getMessage());
        }
    }

    private Pickup selectPickup(JsonObject args) {
        String name = args.has("item_id") ? args.get("item_id").getAsString() : "";
        int radius = args.has("radius") ? args.get("radius").getAsInt() : 8;
        int limit = args.has("max_count") ? args.get("max_count").getAsInt() : 16;
        var id = ResourceLocation.tryParse(name);
        if (id == null || !"minecraft".equals(id.getNamespace()) || !BuiltInRegistries.ITEM.containsKey(id)
                || radius < 1 || radius > 8 || limit < 1 || limit > 16)
            throw new IllegalArgumentException("拾取需要原版物品 ID、1–8 格半径和 1–16 的最大数量");
        if (!peer.onGround() || peer.isInWater() || peer.isInLava()) return null;
        Item item = BuiltInRegistries.ITEM.get(id);
        Vec3 eyes = peer.getEyePosition();
        Vec3 forward = peer.getLookAngle();
        var level = peer.serverLevel();
        ItemEntity target = level.getEntitiesOfClass(ItemEntity.class, peer.getBoundingBox().inflate(radius), entity ->
                entity.isAlive() && entity.onGround() && entity.getItem().is(item)
                        && entity.getItem().getCount() <= limit && peer.distanceToSqr(entity) <= radius * radius)
                .stream().sorted(java.util.Comparator.comparingDouble(peer::distanceToSqr)).limit(32)
                .filter(entity -> pickupStand(entity.blockPosition()))
                .filter(entity -> {
                    Vec3 point = entity.position().add(0, entity.getBbHeight() / 2, 0);
                    Vec3 delta = point.subtract(eyes);
                    boolean inView = forward.dot(delta.normalize()) >= 0.42;
                    // A drop can land below the cone used to aim at the ore.
                    // Allow looking down at the dry floor of the last verified
                    // opening, never through a wall or behind the Bot.
                    boolean atOpening = item == net.minecraft.world.item.Items.RAW_IRON
                            && recentOpening(3) != null && entity.blockPosition().distSqr(minedVein.position()) <= 4
                            && forward.x * delta.x + forward.z * delta.z >= 0;
                    return (inView || atOpening) && level.clip(new ClipContext(eyes, point,
                            ClipContext.Block.OUTLINE, ClipContext.Fluid.ANY, peer)).getType() == HitResult.Type.MISS;
                }).findFirst().orElse(null);
        return target == null ? null : new Pickup(target, item, peer.getInventory().countItem(item), limit);
    }

    private boolean pickupStand(BlockPos cell) {
        var level = peer.serverLevel();
        var floor = cell.below();
        if (!level.hasChunkAt(cell) || !level.getWorldBorder().isWithinBounds(cell)
                || !level.getBlockState(cell).isAir() || !level.getBlockState(cell.above()).isAir()) return false;
        var support = level.getBlockState(floor);
        return support.isFaceSturdy(level, floor, Direction.UP) && level.getFluidState(floor).isEmpty()
                && !support.is(Blocks.MAGMA_BLOCK) && !(support.getBlock() instanceof FallingBlock);
    }

    private static JsonObject position(BlockPos p) {
        JsonObject pos = new JsonObject();
        pos.addProperty("x", p.getX()); pos.addProperty("y", p.getY()); pos.addProperty("z", p.getZ());
        return pos;
    }

    private static JsonObject refusal(String code, String message) {
        JsonObject result = new JsonObject();
        result.addProperty("ok", false);
        result.addProperty("code", code);
        result.addProperty("error", message);
        return result;
    }

    /** Sample only the first hit of bounded rays in the current viewing direction. */
    private LinkedHashSet<BlockPos> visibleHits(int distance) {
        return visibleHits(distance, false);
    }

    private LinkedHashSet<BlockPos> visibleHits(int distance, boolean survey) {
        var level = peer.serverLevel();
        Vec3 eyes = peer.getEyePosition();
        var hits = new LinkedHashSet<BlockPos>();
        for (int row = 0; row < (survey ? 13 : 10); row++) {
            int pitch = switch (row) { case 9 -> 0; case 10 -> 45; case 11 -> 55; case 12 -> 65; default -> -35 + row * 10; };
            for (int yaw = -40; yaw <= 40; yaw += 8) {
                Vec3 end = eyes.add(Vec3.directionFromRotation(
                        Math.clamp(peer.getXRot() + pitch, -89, 89), peer.getYRot() + yaw).scale(distance));
                if (!loadedRayChunks(eyes, end, level::hasChunk)) continue;
                var hit = level.clip(new ClipContext(eyes, end, ClipContext.Block.OUTLINE, ClipContext.Fluid.ANY, peer));
                if (hit.getType() != HitResult.Type.BLOCK) continue;
                BlockPos p = hit.getBlockPos();
                if (level.hasChunkAt(p) && level.getWorldBorder().isWithinBounds(p)) hits.add(p);
            }
        }
        return hits;
    }

    private BlockPos recentOpening(int radius) {
        if (minedVein == null || minedVein.player() != peer || System.currentTimeMillis() >= minedVein.expires()
                || !minedVein.dimension().equals(peer.level().dimension().location().toString())) return null;
        BlockPos anchor = minedVein.position();
        return peer.blockPosition().distSqr(anchor) <= radius * radius && peer.level().hasChunkAt(anchor)
                && peer.level().getBlockState(anchor).isAir() ? anchor : null;
    }

    /** Recheck only the 26 neighbors of the latest verified iron break.
     *  A candidate must be the first hit of a current, short in-view ray. */
    private LinkedHashSet<BlockPos> exposedVein() {
        var visible = new LinkedHashSet<BlockPos>();
        BlockPos anchor = recentOpening(5);
        if (anchor == null) return visible;
        var level = peer.serverLevel();
        for (BlockPos candidate : BlockPos.betweenClosed(anchor.offset(-1, -1, -1), anchor.offset(1, 1, 1))) {
            if (!candidate.equals(anchor) && MineAstrBaritoneInteraction.firstHitFace(peer, candidate, true) != null
                    && MineAstrBaritoneInteraction.iron(level.getBlockState(candidate))) visible.add(candidate.immutable());
        }
        return visible;
    }

    private boolean currentViewDigFace(BlockPos target) {
        return loadedRayChunks(peer.getEyePosition(), Vec3.atCenterOf(target), peer.serverLevel()::hasChunk)
                && MineAstrBaritoneInteraction.firstHitFace(peer, target, true) != null
                && MineAstrBaritoneInteraction.digFace(peer, target) != null;
    }

    private void addNearbyVisibleResources(LinkedHashSet<BlockPos> hits, int distance) {
        if (distance < 4 || !peer.onGround() || peer.isInWater() || peer.isInLava()) return;
        var level = peer.serverLevel();
        Vec3 eyes = peer.getEyePosition();
        BlockPos base = BlockPos.containing(eyes);
        for (BlockPos cursor : BlockPos.betweenClosed(base.offset(-4, -4, -4), base.offset(4, 4, 4))) {
            if (eyes.distanceToSqr(Vec3.atCenterOf(cursor)) > 16 || hits.contains(cursor) || !level.hasChunkAt(cursor)
                    || !isSurveyResource(level.getBlockState(cursor)) || !currentViewDigFace(cursor)) continue;
            hits.add(cursor.immutable());
        }
    }

    private BlockPos reachableSurveyLead() {
        SurveyLead lead = surveyedLead;
        if (lead == null || lead.player() != peer || System.currentTimeMillis() >= lead.expires()
                || !lead.dimension().equals(peer.level().dimension().location().toString())
                || !lead.stand().equals(peer.blockPosition()) || !peer.level().hasChunkAt(lead.target())) return null;
        // A remembered first hit can miss the coarse observation grid after
        // arrival. Admit only that exact block and recheck current view and reach.
        return matchesSurveyResource(lead.seek(), peer.level().getBlockState(lead.target()))
                && currentViewDigFace(lead.target()) ? lead.target() : null;
    }

    private JsonObject observe(JsonObject body) {
        if (!ready || !matches(peer) || !safeWorld()) throw new IllegalStateException("Baritone Bot 尚未就绪");
        int distance = body.has("distance") ? Math.clamp(body.get("distance").getAsInt(), 1, 16) : 16;
        JsonObject result = new JsonObject();
        result.addProperty("ok", true);
        result.addProperty("dimension", peer.level().dimension().location().toString());
        result.addProperty("backend", "baritone");
        result.add("position", position(peer.blockPosition()));
        JsonArray blocks = new JsonArray();
        var hits = distance >= 4 ? exposedVein() : new LinkedHashSet<BlockPos>();
        BlockPos handoff = distance >= 4 ? reachableSurveyLead() : null;
        if (handoff != null) hits.add(handoff);
        var sampled = visibleHits(distance);
        // The coarse rays can pass either side of a close trunk or stone face.
        // Add only blocks reached by an exact first-hit ray in the current view.
        addNearbyVisibleResources(sampled, distance);
        var reachability = new java.util.HashMap<BlockPos, Boolean>();
        sampled.stream().filter(p -> isSurveyResource(peer.level().getBlockState(p)))
                .sorted(java.util.Comparator.comparingDouble(p -> peer.getEyePosition().distanceToSqr(Vec3.atCenterOf(p))))
                .forEach(p -> {
                    boolean reachable = MineAstrBaritoneInteraction.digFace(peer, p) != null;
                    reachability.put(p, reachable);
                    if (reachable) hits.add(p);
                });
        // Report only hand-reachable, server-visible stations and dry air
        // placements near the current stance, before the wider terrain sample.
        if (distance >= 4 && peer.onGround() && !peer.isInWater() && !peer.isInLava()) {
            BlockPos feet = peer.blockPosition();
            String currentDimension = peer.level().dimension().location().toString();
            var nearby = new java.util.ArrayList<BlockPos>();
            for (BlockPos cursor : BlockPos.betweenClosed(feet.offset(-3, -1, -3), feet.offset(3, 1, 3))) {
                if (cursor.distSqr(feet) > 9 || !peer.level().hasChunkAt(cursor)) continue;
                var state = peer.level().getBlockState(cursor);
                if ((state.is(Blocks.CRAFTING_TABLE) || state.is(Blocks.FURNACE))
                        && canUseWorkBlock(cursor, currentDimension)) hits.add(cursor.immutable());
                else if (cursor.getY() == feet.getY() && cursor.distManhattan(feet) > 0
                        && pickupStand(cursor) && canUseWorkBlock(cursor, currentDimension)
                        && !peer.getBoundingBox().intersects(new net.minecraft.world.phys.AABB(cursor))) {
                    nearby.add(cursor.immutable());
                }
            }
            nearby.stream().sorted(java.util.Comparator.comparingDouble(p -> feet.distSqr(p)))
                    .limit(4).forEach(hits::add);
        }
        hits.addAll(sampled);
        hits.stream().limit(48).forEach(p -> {
            var state = peer.level().getBlockState(p);
            JsonObject block = new JsonObject();
            block.addProperty("name", BuiltInRegistries.BLOCK.getKey(state.getBlock()).toString());
            block.add("position", position(p));
            if (isSurveyResource(state)) block.addProperty("dig_reachable", reachability.computeIfAbsent(p,
                    key -> MineAstrBaritoneInteraction.digFace(peer, key) != null));
            blocks.add(block);
        });
        result.add("visible_blocks", blocks);
        return result;
    }

    private record SurveyStand(BlockPos position, BlockPos resource, double score) {}

    static int surveyTimeoutSeconds(boolean turn, double distanceSquared) {
        // Scans should replan quickly when a visible stand has no short safe route.
        return turn ? 3 : Math.clamp(5 + (int) Math.ceil(Math.sqrt(distanceSquared) / 2), 6, 12);
    }

    private static boolean isSurveyResource(net.minecraft.world.level.block.state.BlockState state) {
        return matchesSurveyResource("wood", state) || matchesSurveyResource("stone", state)
                || matchesSurveyResource("iron_ore", state) || matchesSurveyResource("coal_ore", state);
    }

    static boolean matchesSurveyResource(String seek, net.minecraft.world.level.block.state.BlockState state) {
        return switch (seek) {
            case "wood" -> state.is(Blocks.OAK_LOG) || state.is(Blocks.BIRCH_LOG) || state.is(Blocks.SPRUCE_LOG)
                    || state.is(Blocks.DARK_OAK_LOG) || state.is(Blocks.ACACIA_LOG) || state.is(Blocks.JUNGLE_LOG)
                    || state.is(Blocks.MANGROVE_LOG) || state.is(Blocks.CHERRY_LOG);
            case "stone" -> state.is(Blocks.STONE) || state.is(Blocks.COBBLESTONE);
            case "iron_ore" -> MineAstrBaritoneInteraction.iron(state);
            case "coal_ore" -> state.is(Blocks.COAL_ORE) || state.is(Blocks.DEEPSLATE_COAL_ORE);
            default -> false;
        };
    }

    static boolean inSurveySector(float yaw, Vec3 delta) {
        Vec3 forward = Vec3.directionFromRotation(0, yaw);
        double length = Math.hypot(delta.x, delta.z);
        return length > 0 && forward.dot(new Vec3(delta.x, 0, delta.z)) >= length * Math.cos(Math.toRadians(45));
    }

    /** Conservatively reject a ray when any chunk in its horizontal bounds is missing. */
    static boolean loadedRayChunks(Vec3 origin, Vec3 end, java.util.function.BiPredicate<Integer, Integer> loaded) {
        BlockPos a = BlockPos.containing(origin), b = BlockPos.containing(end);
        int minX = Math.min(a.getX(), b.getX()) >> 4, maxX = Math.max(a.getX(), b.getX()) >> 4;
        int minZ = Math.min(a.getZ(), b.getZ()) >> 4, maxZ = Math.max(a.getZ(), b.getZ()) >> 4;
        for (int x = minX; x <= maxX; x++) {
            for (int z = minZ; z <= maxZ; z++) {
                if (!loaded.test(x, z)) return false;
            }
        }
        return true;
    }

    private boolean visibleSurveyStep(BlockPos cell, Vec3 eyes) {
        var level = peer.serverLevel();
        if (!loadedRayChunks(eyes, Vec3.atBottomCenterOf(cell), level::hasChunk)) return false;
        var floor = cell.below();
        // The support must be a first hit; an air cell visible above a ridge
        // does not prove that there is a usable floor behind it.
        var support = level.clip(new ClipContext(eyes, Vec3.atBottomCenterOf(cell).add(0, -.05, 0),
                ClipContext.Block.OUTLINE, ClipContext.Fluid.ANY, peer));
        if (support.getType() != HitResult.Type.BLOCK || !support.getBlockPos().equals(floor)
                || support.getDirection() != Direction.UP) return false;
        return level.clip(new ClipContext(eyes, Vec3.atCenterOf(cell),
                ClipContext.Block.OUTLINE, ClipContext.Fluid.ANY, peer)).getType() == HitResult.Type.MISS
                && level.clip(new ClipContext(eyes, Vec3.atCenterOf(cell.above()),
                ClipContext.Block.OUTLINE, ClipContext.Fluid.ANY, peer)).getType() == HitResult.Type.MISS;
    }

    private static boolean seeksMineral(String seek) {
        return "stone".equals(seek) || "iron_ore".equals(seek) || "coal_ore".equals(seek);
    }

    /** Stone and ore surveys may follow visible banks and natural cave approaches. */
    static boolean surveyElevation(String seek, int deltaY) {
        return seeksMineral(seek) ? deltaY >= -6 && deltaY <= 2 : Math.abs(deltaY) <= 1;
    }

    static double surveyStandScore(String seek, int deltaY, double distanceSquared) {
        if ("worksite".equals(seek)) return -distanceSquared;
        // When no exposed resource leads are in reach, favor visible lower
        // ground over equal-length ridge travel. This does not inspect the
        // blocks underneath the stand or relax Baritone's path safety.
        return seeksMineral(seek) ? distanceSquared - 16 * deltaY : distanceSquared;
    }

    /** Local escape considers only visible footing, not resources around the player. */
    private SurveyStand escapeStand(String taskId, java.util.List<String> rejections) {
        BlockPos from = peer.blockPosition();
        var seen = new java.util.HashSet<com.google.gson.JsonElement>();
        String prefix = taskId.substring(0, taskId.lastIndexOf('-') + 1);
        recent.forEach((id, task) -> {
            if (!id.startsWith(prefix) || !task.has("terrain_result")) return;
            var receipt = task.getAsJsonObject("terrain_result");
            if (receipt.has("seek") && "escape".equals(receipt.get("seek").getAsString())) seen.add(task.get("goal"));
        });
        SurveyStand best = null;
        boolean onCanopy = canopyStand(from);
        for (int dx = -2; dx <= 2; dx++) for (int dz = -2; dz <= 2; dz++) {
            if (dx == 0 && dz == 0) continue;
            String reason = "no_dry_support";
            boolean found = false;
            for (int dy : new int[]{0, 1, -1, -2}) {
                boolean adjacent = Math.abs(dx) + Math.abs(dz) == 1;
                if (dy == -2 && !(onCanopy && adjacent)) continue;
                BlockPos cell = from.offset(dx, dy, dz);
                boolean canopyStep = onCanopy && adjacent && canopyStand(cell);
                if (!probeCell(cell) || !probeCell(cell.above()) || !probeCell(cell.below())
                        || !(pickupStand(cell) || canopyStep)) continue;
                // A taller step down is only legal with a visible, clear shaft
                // immediately beside the Bot. Baritone must still find a path.
                if (dy == -2 && (!probeCell(cell.above(2)) || !peer.level().getBlockState(cell.above(2)).isAir())) {
                    reason = "blocked_step_down";
                    continue;
                }
                if (seen.contains(position(cell))) { reason = "already_tried"; continue; }
                if (!visibleSurveyStep(cell, peer.getEyePosition())) { reason = "occluded"; continue; }
                double score = escapeStandScore(from.distSqr(cell), canopyStep);
                if (best == null || score > best.score()) best = new SurveyStand(cell, null, score);
                found = true;
            }
            if (!found) rejections.add(dx + "," + dz + ":" + reason);
        }
        return best;
    }

    static double escapeStandScore(double distanceSquared, boolean canopy) {
        // All escapes are within two cells horizontally; always prefer a
        // visible dry ground exit over a similarly short walk on more leaves.
        return -distanceSquared - (canopy ? 16 : 0);
    }

    private boolean canopyStand(BlockPos cell) {
        var level = peer.serverLevel();
        BlockPos floor = cell.below();
        if (!probeCell(cell) || !probeCell(cell.above()) || !probeCell(floor)
                || !level.getBlockState(cell).isAir() || !level.getBlockState(cell.above()).isAir()
                || !level.getFluidState(floor).isEmpty()) return false;
        var leaves = level.getBlockState(floor);
        return leaves.is(net.minecraft.tags.BlockTags.LEAVES)
                && net.minecraft.world.level.block.Block.isShapeFullBlock(leaves.getCollisionShape(level, floor));
    }

    private boolean probeFooting(BlockPos p) {
        return probeCell(p) && probeCell(p.above()) && probeCell(p.below()) && pickupStand(p)
                && MineAstrBaritoneStoneProbe.support(peer, p.below());
    }

    /** Choose only first-hit ore and stands on first-hit terrain in the current view. */
    private SurveyStand surveyGoal(String seek) {
        var level = peer.serverLevel();
        BlockPos origin = peer.blockPosition();
        Vec3 eyes = peer.getEyePosition();
        var hits = visibleHits(16, true);
        boolean wood = "wood".equals(seek);
        if (wood) addNearbyVisibleResources(hits, 16);
        var leads = hits.stream()
                .filter(p -> matchesSurveyResource(seek, level.getBlockState(p)))
                .filter(p -> !peer.canInteractWithBlock(p, 0)
                        || eyes.distanceToSqr(Vec3.atCenterOf(p)) > 16
                        || MineAstrBaritoneInteraction.digFace(peer, p) == null)
                .filter(p -> MineAstrBaritoneInteraction.digSlot(peer, level.getBlockState(p)) >= 0)
                .toList();
        var routed = new java.util.HashSet<com.google.gson.JsonElement>();
        recent.values().stream().filter(task -> "survey_terrain".equals(task.get("task_type").getAsString())
                && !task.has("survey_turn")).forEach(task -> {
                    routed.add(task.get("goal"));
                    if (wood && task.has("survey_from")) routed.add(task.get("survey_from"));
                });
        boolean fromCanopy = wood && canopyStand(origin);
        var stands = new LinkedHashSet<BlockPos>();
        for (BlockPos floor : hits) {
            BlockPos p = floor.above();
            double d = origin.distSqr(p);
            if (d < 4 || d > 144 || !surveyElevation(seek, p.getY() - origin.getY()) || !pickupStand(p)
                    || !inSurveySector(peer.getYRot(), Vec3.atBottomCenterOf(p).subtract(eyes))
                    || !visibleSurveyStep(p, eyes) || routed.contains(position(p))) continue;
            stands.add(p);
        }
        // Coarse rays can skip a small patch of ground under the current view.
        // Sample only short forward steps, with exact floor/body/head sight.
        for (BlockPos cursor : BlockPos.betweenClosed(origin.offset(-3, -1, -3), origin.offset(3, 1, 3))) {
            if (origin.getX() == cursor.getX() && origin.getZ() == cursor.getZ()) continue;
            if (origin.distSqr(cursor) > 10 || !inSurveySector(peer.getYRot(), Vec3.atBottomCenterOf(cursor).subtract(eyes))
                    || routed.contains(position(cursor)) || !pickupStand(cursor) || !visibleSurveyStep(cursor, eyes)) continue;
            stands.add(cursor.immutable());
        }
        // Only an adjacent, actually visible canopy stand may be a wood
        // approach, and only if it exposes a log already seen from here.
        if (wood && !leads.isEmpty() && canopyStand(origin)) {
            for (Direction side : Direction.Plane.HORIZONTAL) for (int dy : new int[]{0, 1, -1}) {
                BlockPos p = origin.relative(side).offset(0, dy, 0);
                if (canopyStand(p) && inSurveySector(peer.getYRot(), Vec3.atBottomCenterOf(p).subtract(eyes))
                        && visibleSurveyStep(p, eyes) && !routed.contains(position(p))) stands.add(p);
            }
        }
        SurveyStand best = null, approach = null;
        boolean worksite = "worksite".equals(seek);
        boolean stoneSite = "stone_site".equals(seek);
        boolean preparingProbe = (stoneSite || "stone".equals(seek)) && cobbleCount() < 3
                && peer.getInventory().countItem(net.minecraft.world.item.Items.WOODEN_PICKAXE) > 0
                && peer.getInventory().countItem(net.minecraft.world.item.Items.STONE_PICKAXE) == 0;
        if (stoneSite && !preparingProbe) return null;
        for (BlockPos p : stands) {
            if (worksite && !MineAstrSurvival.dryWorksiteAt(peer, p, Vec3.atBottomCenterOf(p))) continue;
            double d = origin.distSqr(p);
            double priority = surveyStandScore(stoneSite ? "stone" : seek, p.getY() - origin.getY(), d);
            // Select only a visible, permitted anchor. Do not look for the
            // materials or geometry below this floor until after arrival.
            boolean probeFooting = preparingProbe && probeFooting(p);
            if (stoneSite && !probeFooting) continue;
            if (probeFooting) priority += 256;
            if ((!wood || pickupStand(p)) && (best == null || priority > best.score()))
                best = new SurveyStand(p, null, priority);
            for (BlockPos lead : leads) {
                // Do not choose a stand the dig would undermine. Check the
                // prospective eye position now and the actual stand after arrival.
                Vec3 eye = Vec3.atBottomCenterOf(p).add(0, peer.getEyeHeight(), 0);
                double distance = eye.distanceToSqr(Vec3.atCenterOf(lead));
                if (distance > 12.25 || (lead.getY() < p.getY()
                        && Math.abs(lead.getX() - p.getX()) <= 1 && Math.abs(lead.getZ() - p.getZ()) <= 1)
                        || MineAstrBaritoneInteraction.firstHitFace(peer, lead, eye, false) == null) continue;
                double score = d + distance;
                if (approach == null || score < approach.score()) approach = new SurveyStand(p, lead, score);
            }
        }
        return approach != null ? approach : best != null ? best : fromCanopy ? canopySurveyStand(origin, eyes, routed) : null;
    }

    /** Find a fresh visible stand along the canopy or a dry exit below it. */
    private SurveyStand canopySurveyStand(BlockPos origin, Vec3 eyes, java.util.Set<com.google.gson.JsonElement> routed) {
        SurveyStand best = null;
        for (BlockPos p : BlockPos.betweenClosed(origin.offset(-6, -4, -6), origin.offset(6, 1, 6))) {
            if (p.getX() == origin.getX() && p.getZ() == origin.getZ()) continue;
            double distance = origin.distSqr(p);
            if (distance > 36 || !inSurveySector(peer.getYRot(), Vec3.atBottomCenterOf(p).subtract(eyes))
                    || routed.contains(position(p))) continue;
            boolean canopy = canopyStand(p);
            if (!canopy && (!probeCell(p) || !probeCell(p.above()) || !probeCell(p.below()) || !pickupStand(p))) continue;
            if (!visibleSurveyStep(p, eyes)) continue;
            double score = canopySurveyScore(distance, p.getY() - origin.getY(), canopy);
            if (best == null || score > best.score()) best = new SurveyStand(p.immutable(), null, score);
        }
        return best;
    }

    static double canopySurveyScore(double distanceSquared, int deltaY, boolean canopy) {
        // Prefer ground, then lower viewpoints and longer legs instead of
        // repeating the one-cell walks used for short escape.
        return distanceSquared - 8 * deltaY + (canopy ? 0 : 80);
    }

    private JsonObject accepted(String id) {
        JsonObject result = new JsonObject();
        result.addProperty("ok", true);
        result.addProperty("accepted", true);
        result.addProperty("task_id", id);
        result.add("task", (active != null && id().equals(id) ? active : recent.get(id)).deepCopy());
        return result;
    }
    private JsonObject cancel(JsonObject body) {
        String requested = body.has("task_id") ? body.get("task_id").getAsString() : "";
        if (!requested.isEmpty()) {
            if (!requested.matches("[A-Za-z0-9_-]{1,96}")) throw new IllegalArgumentException("无效任务 ID");
            fenced.add(requested);
            while (fenced.size() > 256) fenced.remove(fenced.iterator().next());
        }
        boolean cancel = active != null && (requested.isEmpty() || id().equals(requested));
        if (cancel) stop("canceled");
        JsonObject result = new JsonObject();
        result.addProperty("ok", true);
        result.addProperty("canceled", cancel);
        // Survival authorization is released only after the exact task is
        // no longer active and its ID cannot be accepted again.
        result.addProperty("fenced", !requested.isEmpty() && fenced.contains(requested)
                && (active == null || !id().equals(requested)));
        return result;
    }
    private JsonObject status() {
        JsonObject result = new JsonObject();
        result.addProperty("ok", true);
        result.addProperty("state", ready ? "online" : "standby");
        result.addProperty("username", username);
        result.addProperty("backend", "baritone");
        result.addProperty("maintenance_state", "idle");
        result.add("active_task", active == null ? JsonNull.INSTANCE : active.deepCopy());
        JsonArray tasks = new JsonArray();
        recent.values().stream().skip(Math.max(0, recent.size() - 10)).forEach(t -> tasks.add(t.deepCopy()));
        result.add("recent_tasks", tasks);
        if (matches(peer)) {
            JsonObject pos = new JsonObject();
            pos.addProperty("x", peer.getX()); pos.addProperty("y", peer.getY()); pos.addProperty("z", peer.getZ());
            result.add("position", pos);
            result.addProperty("dimension", peer.level().dimension().location().toString());
            result.addProperty("health", peer.getHealth());
            result.addProperty("food", peer.getFoodData().getFoodLevel());
        }
        return result;
    }
}
