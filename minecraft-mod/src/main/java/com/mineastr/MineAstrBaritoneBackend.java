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
    private MineAstrCaveScan walkingScan;
    private BlockPos caveStepFrom;
    private String surveySeek;
    private Float surveyYaw;
    private MineAstrBaritoneStoneProbe stoneProbe;
    // Independent of the current tool/leg. Only server-confirmed cuts are recorded.
    private record Excavation(ServerPlayer player, String run, String dimension, java.util.Set<BlockPos> cuts) {}
    private Excavation excavation;
    private record AbandonedStair(ServerPlayer player, String run, BlockPos entrance) {}
    private AbandonedStair abandonedStair;
    private boolean returnStair;
    private boolean mineLeg;
    private int legSteps;
    private String legStop;
    private BlockPos legStart, legOre;
    private MineAstrBaritoneStoneProbe.Step probeStep;
    private int probeSettledTicks;
    private long probeTick = Long.MIN_VALUE;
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
    private MineAstrBaritoneVein veinSearch;
    private record SurveyLead(ServerPlayer player, String dimension, BlockPos stand, BlockPos target, String seek, long expires) {}
    private SurveyLead surveyedLead;
    private record TableAnchor(ServerPlayer player, String run, String dimension, BlockPos stand, BlockPos table) {}
    private TableAnchor tableAnchor;
    private record Pickup(ItemEntity entity, Item item, int before, int limit, BlockPos landing, BlockPos stand) {}
    private BlockPos lastBreak;
    private long lastBreakAt;
    private Pickup pickup;
    private boolean pickupLookout;
    private int lookoutBefore, lookoutLimit, lookoutTicks;
    private UUID lookoutEntity;
    private long lookoutTick;
    private int pickedUp;
    private String stoppingDetail;
    private long deadline;
    private String stopping;
    private long stopAt;
    // Segmented goto (side worktree, 2026-12-13): only plain goto tasks are
    // split into <=48-block legs. Each leg is verified with arrived()
    // against its own segment goal; the client task id stays the same, so
    // checkpoints never look like new planner tasks. Non-goto tasks leave
    // these fields null/empty and keep the original single-shot behaviour.
    private BlockPos segmentFinalGoal;
    private BlockPos segmentGoal;
    private int segmentIndex;
    private int segmentCount;
    private BlockPos segmentOrigin;
    private int segmentTolerance;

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
        if (peer != player || active == null || smelting || !wireId().equals(report.taskId())) return;
        if ("running".equals(report.state())) lastHeartbeat = System.currentTimeMillis();
        else if ("stopped".equals(report.state())) {
            if (stopping == null) return; // Not an acknowledgement of a stop for this command.
            String outcome = stopping;
            if ("completed".equals(outcome) && !arrived()) {
                stoppingDetail = "[arrival:changed] " + commandContext();
                outcome = "failed";
            }
            if (mineLeg && "completed".equals(outcome) && continueMineLeg()) return;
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
        if (MineAstrBaritoneInteraction.iron(state)) {
            boolean gallery = mineGallery();
            boolean connected = stoneProbe != null && id().contains("-")
                    && stoneProbe.matches(peer, id().substring(0, id().lastIndexOf('-'))) && stoneProbe.inGalleryMine(peer);
            if (active.has("cave_required") && !gallery && !connected) return false;
            if (connected) {
                active.add("gallery_entry", position(stoneProbe.galleryEntry()));
                active.addProperty("treads_from_gallery", stoneProbe.treadsFromGallery());
            }
            active.addProperty("mine_gallery", gallery);
            active.addProperty("under_rock_roof", MineAstrBaritoneTerrain.rockRoof(peer));
            active.add("mining_stance", position(peer.blockPosition()));
            active.addProperty("break_actor", player.getUUID().toString());
            active.addProperty("break_dimension", dimension);
        }
        botBreakObserved = true;
        active.addProperty("mining_tool", BuiltInRegistries.ITEM.getKey(player.getMainHandItem().getItem()).toString());
        active.addProperty("tool_slot", player.getInventory().selected);
        return true;
    }

    boolean permitPickup(ServerPlayer player, ItemEntity entity) {
        // During a scoped pickup, nearby unrelated stacks must not change this Bot's inventory.
        if (peer == player && pickupLookout) {
            return active != null && stopping == null && ready && safeWorld() && matches(player) && !player.isCreative()
                    && !player.isSpectator() && player.getHealth() >= 10 && System.currentTimeMillis() < deadline
                    && dimension.equals(player.level().dimension().location().toString()) && veinSearch != null
                    && veinSearch.live(peer,id(),System.currentTimeMillis()) && entity.level() == player.level()
                    && entity.blockPosition().distSqr(veinSearch.opening) <= 9
                    && entity.getItem().is(net.minecraft.world.item.Items.RAW_IRON)
                    && entity.getItem().getCount() <= lookoutLimit - pickedUp;
        }
        if (peer != player || pickup == null) return true;
        return activePickup(player, entity) && !player.isCreative() && !player.isSpectator()
                && player.getHealth() >= 10 && player.level() == entity.level()
                && pickup.landing().equals(entity.blockPosition()) && MineAstrBaritoneTerrain.walkable(player, goal) && entity.getItem().is(pickup.item())
                && entity.getItem().getCount() <= pickup.limit() - pickedUp;
    }

    void recordPickup(ServerPlayer player, ItemEntity entity, ItemStack original, ItemStack remaining) {
        if (pickupLookout && peer == player && matches(player) && active != null && stopping == null
                && veinSearch != null && veinSearch.live(peer,id(),System.currentTimeMillis())
                && entity.blockPosition().distSqr(veinSearch.opening) <= 9 && original.is(net.minecraft.world.item.Items.RAW_IRON)
                && (remaining.isEmpty() || remaining.is(original.getItem()))) {
            int amount = original.getCount() - remaining.getCount();
            if (amount > 0 && amount <= lookoutLimit - pickedUp) { pickedUp += amount; lookoutEntity = entity.getUUID(); }
            return;
        }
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
        if ((active.has("brush_cut") || active.has("vein_cut")) && (!probeAuthorized() || !probeCell(goal))) return false;
        if (active.has("vein_cut") && (veinSearch == null || !veinSearch.live(peer,id(),System.currentTimeMillis())
                || !MineAstrBaritoneVein.inShell(veinSearch.opening,goal) || !canWorkVein()
                || !digBefore.is(net.minecraft.tags.BlockTags.BASE_STONE_OVERWORLD))) return false;
        return probeStep == null ? MineAstrBaritoneInteraction.digFace(peer, goal) != null
                : probeAuthorized() && probeCell(goal) && MineAstrBaritoneStoneProbe.cutFace(peer, goal, false) != null;
    }

    private String id() { return active.get("task_id").getAsString(); }
    static String commandId(String parent, boolean leg, int step) { return leg ? parent + "." + step : parent; }
    private String wireId() { return commandId(id(), mineLeg, legSteps); }
    private String commandContext() {
        return (probeStep != null ? probeStep.phase() : active.get("task_type").getAsString())
                + " feet=" + peer.blockPosition().toShortString() + " goal=" + goal.toShortString()
                + " grounded=" + peer.onGround() + " break_seen=" + botBreakObserved;
    }
    private boolean arrived() {
        if (peer == null || !dimension.equals(peer.level().dimension().location().toString())) return false;
        if (pickupLookout) return pickedUp > 0 && lookoutEntity != null
                && peer.getInventory().countItem(net.minecraft.world.item.Items.RAW_IRON) >= lookoutBefore + pickedUp;
        if (pickup != null) return pickedUp > 0 && peer.getInventory().countItem(pickup.item()) >= pickup.before() + pickedUp;
        if (digBefore != null) return botBreakObserved && peer.level().hasChunkAt(goal) && peer.level().getBlockState(goal).isAir();
        if (probeStep != null && !probeStep.dig())
            return probeSettledTicks >= 3 && MineAstrBaritoneStoneProbe.settledAt(peer, goal)
                    && stoneProbe.safeWalk(probeStep, this::probeCell);
        if (MineAstrBaritoneBoat.SEEK.equals(surveySeek)) return active.has("rode_boat") && !peer.isPassenger()
                && peer.onGround() && !peer.isInWater() && peer.blockPosition().distSqr(goal) <= 4;
        if (diveSurface != null) return waterArrival.reachedDepth() && waterArrival.stable()
                && MineAstrBaritoneWater.atDiveSurface(peer, diveSurface);
        if (surveyYaw != null) return peer.onGround() && !peer.isInWater() && !peer.isInLava()
                && peer.blockPosition().equals(goal) && yawMatches(peer.getYRot(), surveyYaw);
        if (waterGoal) return waterArrival.stable() && atBreathableGoal();
        if (active.has("interrupted_iron_walk")) return peer.onGround() && peer.blockPosition().equals(goal)
                && surveyResource != null && MineAstrBaritoneInteraction.digFace(peer, surveyResource) != null
                && MineAstrBaritoneInteraction.iron(peer.level().getBlockState(surveyResource));
        if (caveStepFrom != null) return MineAstrCaveGround.forPlayer(peer, this::probeCell).settled(peer, goal)
                && peer.position().subtract(Vec3.atBottomCenterOf(goal)).horizontalDistance() <= .30;
        if ("escape".equals(surveySeek) || "wood".equals(surveySeek))
            return peer.onGround() && !peer.isInWater() && !peer.isInLava() && !peer.isPassenger()
                    && peer.blockPosition().equals(goal) && MineAstrBaritoneTerrain.walkable(peer, goal);
        if ("stone_site".equals(surveySeek))
            return peer.onGround() && !peer.isInWater() && !peer.isInLava() && !peer.isPassenger()
                    && peer.blockPosition().equals(goal) && probeFooting(goal);
        if ("table_return".equals(surveySeek))
            return peer.blockPosition().equals(goal) && MineAstrSurvival.stationStance(peer, true)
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
        if (active == null) return;
        if (stopping != null) {
            // A cancel while waiting for the success ack must not start a new leg step.
            if ("canceled".equals(outcome)) stopping = outcome;
            return;
        }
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
            if ("completed".equals(outcome) && surveyResource == null && walkingScan != null && walkingScan.lead != null) {
                BlockPos lead = walkingScan.lead;
                if (MineAstrOpticalResourceDetection.opticallyVisible(peer, lead)
                        && MineAstrBaritoneInteraction.iron(peer.level().getBlockState(lead))) surveyResource = lead;
            }
            boolean faceResource = "completed".equals(outcome) && surveyResource != null
                    && peer.level().hasChunkAt(surveyResource)
                    && matchesSurveyResource(surveySeek, peer.level().getBlockState(surveyResource))
                    && MineAstrBaritoneInteraction.digFace(peer, surveyResource) != null;
            BlockPos point = faceResource ? surveyResource : opening == null ? BlockPos.ZERO : opening;
            String action = faceResource ? "stop_survey_look" : opening == null ? "stop" : "stop_iron";
            PacketDistributor.sendToPlayer(peer, new MineAstrPayloads.BaritoneCommand(wireId(), action,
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
                if ("iron_ore".equals(surveySeek) || mineLeg) {
                    receipt.addProperty("mine_gallery", mineGallery());
                    receipt.addProperty("under_rock_roof", MineAstrBaritoneTerrain.rockRoof(peer));
                }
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
                if (mineLeg) {
                    receipt.addProperty("mine_steps", legSteps);
                    receipt.addProperty("mine_stop", legStop == null ? state : legStop);
                    receipt.add("mine_from", position(legStart));
                    if (legOre != null) receipt.add("first_hit_ore", position(legOre));
                } else if ("completed".equals(state)) recordStep();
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
                receipt.addProperty("movement", active.has("vein_cut") ? "clear_vein_face" : active.has("brush_cut") ? "clear_leaf" : "walk");
            }
            if (active.has("vein_step")) receipt.add("vein_step",active.get("vein_step"));
            if (returnStair) {
                boolean home = "completed".equals(state) && stoneProbe != null && stoneProbe.atRetreatGoal();
                receipt.addProperty("mine_stop",home ? "mine_relocated" : "returning_barren");
                receipt.addProperty("mine_steps",0); // Returning over old ground is not mining progress.
                if (home) stoneProbe = null;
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
            if ("completed".equals(state) && arrived()) {
                lastBreak = goal;
                lastBreakAt = System.currentTimeMillis();
                if (active.has("vein_cut")) rememberCut(goal);
                if (MineAstrBaritoneInteraction.iron(digBefore)) {
                    minedVein = new MinedVein(peer, dimension, goal, lastBreakAt + 60_000);
                    if ((active.has("cave_required") || active.has("visible_iron")) && active.has("break_actor") && active.has("mining_tool")
                            && "minecraft:stone_pickaxe".equals(active.get("mining_tool").getAsString())) {
                        veinSearch = new MineAstrBaritoneVein(peer, dimension, id(), goal, lastBreakAt);
                        // Do not count a room we enlarged ourselves as natural open floor.
                        rememberCut(goal);
                    }
                }
            }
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
        if (pickupLookout && matches(peer)) {
            JsonObject receipt = new JsonObject();
            receipt.addProperty("operation","collect_items");
            receipt.addProperty("item_id","minecraft:raw_iron");
            if (lookoutEntity != null) receipt.addProperty("entity_uuid",lookoutEntity.toString());
            receipt.addProperty("picked_up",pickedUp);
            receipt.addProperty("inventory_before",lookoutBefore);
            receipt.addProperty("inventory_after",peer.getInventory().countItem(net.minecraft.world.item.Items.RAW_IRON));
            receipt.add("observation_stand",position(goal));
            if (veinSearch != null) receipt.addProperty("source_dig",veinSearch.digTask);
            active.add("terrain_result",receipt);
        }
        pickupLookout = false;
        lookoutEntity = null;
        pickup = null;
        pickedUp = 0;
        stoppingDetail = null;
        digBefore = null;
        botBreakObserved = false;
        surveyResource = null;
        walkingScan = null;
        caveStepFrom = null;
        surveySeek = null;
        surveyYaw = null;
        probeStep = null;
        mineLeg = false;
        returnStair = false;
        legOre = null;
        legStop = null;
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
                if (matches(peer)) {
                    if (stopping == null) stoppingDetail = "[client:heartbeat_timeout] " + (now - lastHeartbeat) + "ms";
                    stop("failed");
                } else finish("failed", "Bot 已离线");
            }
        }
        if (active == null) return;
        if (smelting) {
            tickSmelt(now);
            return;
        }
        if (probeStep != null && !probeStep.dig() && probeTick != peer.level().getGameTime()) {
            probeTick = peer.level().getGameTime(); // Polling status is not an extra physics tick.
            probeSettledTicks = MineAstrBaritoneStoneProbe.settledAt(peer, goal) ? Math.min(3, probeSettledTicks + 1) : 0;
        }
        if (digBefore == null && pickup == null && dimension.equals(peer.level().dimension().location().toString())) {
            if (MineAstrBaritoneBoat.SEEK.equals(surveySeek)
                    && peer.getVehicle() instanceof net.minecraft.world.entity.vehicle.Boat)
                active.addProperty("rode_boat", true);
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
        if (pickupLookout && stopping == null && !arrived()) {
            if (!survival.authorizedBaritoneStation(peer,id(),"collect_items",probeArgs) || veinSearch == null
                    || !veinSearch.live(peer,id(),now) || !MineAstrBaritoneTerrain.walkable(peer,goal)) {
                stoppingDetail = "[pickup:unsafe] 原矿位附近的观察点已失效";
                stop("failed");
            } else if (peer.onGround() && peer.blockPosition().equals(goal) && lookoutTick != peer.level().getGameTime()) {
                lookoutTick = peer.level().getGameTime();
                if (++lookoutTicks >= 14) {
                    stoppingDetail = "[pickup:no_entity] 已到原矿位附近，重新观察掉落物";
                    stop("failed");
                }
            }
        }
        if (!safeWorld() || !ready || peer.isDeadOrDying() || peer.isCreative() || peer.isSpectator()
                || peer.getHealth() < 10 && !"cover".equals(surveySeek) || !dimension.equals(peer.level().dimension().location().toString())) {
            if (stopping == null) stoppingDetail = "[client:unsafe] health=" + peer.getHealth() + " ready=" + ready;
            stop("failed");
        }
        else if (peer.hurtTime > 0 && stopping == null && (mineLeg || "iron_ore".equals(surveySeek) || digBefore != null)
                && !visibleThreats().isEmpty()) {
            stoppingDetail = "受到可见怪物攻击，停止采掘以寻找掩体";
            stop("failed");
        }
        else if (caveStepFrom != null && stopping == null && !safeCaveStep()) {
            stoppingDetail = "洞道落差动作的授权、净空或落脚点已改变";
            stop("failed");
        }
        else if (MineAstrBaritoneBoat.SEEK.equals(surveySeek) && (!probeAuthorized() || !probeCell(goal))) {
            stoppingDetail = "航行授权或落点已变化";
            stop("failed");
        }
        else if (returnStair && (!probeAuthorized() || stoneProbe == null || !stoneProbe.retreating()
                || !probeCell(goal) || !MineAstrBaritoneTerrain.walkable(peer,goal))) {
            stoppingDetail = "原路撤回的站位或授权已改变";
            stop("failed");
        }
        else if (probeStep != null && (!probeAuthorized()
                || (!probeStep.dig() && !stoneProbe.safeWalk(probeStep, this::probeCell)))) {
            if (stopping == null) stoppingDetail = "[stone_probe:unsafe] 台阶或动作授权已变化";
            stop("failed");
        }
        else if (now >= deadline) {
            if (stopping == null && "survey_terrain".equals(active.get("task_type").getAsString()))
                stoppingDetail = "[survey:timeout] 未在探索时限内到达选定站位，停止本次路线";
            stop("failed");
        } else if (arrived() || interceptWalkingIron()) {
            // Segmented goto: an intermediate leg completion is not task
            // completion. Issue the next leg under the same task id.
            if (segmentFinalGoal != null && segmentIndex < segmentCount - 1
                    && !active.has("interrupted_iron_walk")) {
                if (!advanceSegment()) stop("failed");
            } else stop("completed");
        }
        else if (pickup != null && (!pickup.entity().isAlive() || !pickup.landing().equals(pickup.entity().blockPosition())
                || !MineAstrBaritoneTerrain.walkable(peer, goal) || !pickup.entity().getItem().is(pickup.item())
                || pickup.entity().getItem().getCount() > pickup.limit() - pickedUp)) {
            if (stopping == null) stoppingDetail = "[pickup:no_entity] 掉落物已离开选定站位或不再满足拾取条件";
            stop("failed");
        } else if (digBefore != null && (!peer.level().hasChunkAt(goal)
                // Bytecode-level state equality also flips when only the
                // SNOW layer count changes on the target (night 2026-12-12,
                // map02 replay7: dig:changed with same=false while the
                // block is unchanged). Compare block identity here; the
                // permitBreak() gate above still requires exact state
                // equality before any break is actually permitted.
                || !digBefore.getBlock().equals(peer.level().getBlockState(goal).getBlock())
                || !peer.serverLevel().mayInteract(peer, goal)
                || !currentDigAllowed())) {
            if (stopping == null) stoppingDetail = "[dig:changed] " + commandContext()
                    + " loaded=" + peer.level().hasChunkAt(goal)
                    + " same=" + (peer.level().hasChunkAt(goal) && digBefore.equals(peer.level().getBlockState(goal)))
                    + " before=" + (digBefore == null ? "null" : digBefore.getBlock().builtInRegistryHolder().key().location())
                    + " now=" + (peer.level().hasChunkAt(goal) ? peer.level().getBlockState(goal).getBlock().builtInRegistryHolder().key().location() : "unloaded")
                    + " visible=" + (MineAstrBaritoneInteraction.firstHitFace(peer, goal, false) != null);
            stop("failed");
        }
        // Never accept a second task until the client acknowledges the stop or disconnects.
        if (stopping != null && now - stopAt > 5000) ready = false;
    }

    // --- Segmented goto helpers (side worktree) ---------------------------
    // Legs are <= SEGMENT_BLOCKS apart along the straight origin->final
    // line, clamped toward loaded chunks near the current position. The
    // client only ever sees one leg at a time (<=60s command budget);
    // the server stitches legs together under the original task id.
    private static final int SEGMENT_BLOCKS = 48;

    static int segmentCountFor(BlockPos from, BlockPos to) {
        double dx = to.getX() - from.getX(), dy = to.getY() - from.getY(), dz = to.getZ() - from.getZ();
        double dist = Math.sqrt(dx * dx + dy * dy + dz * dz);
        return Math.max(1, (int) Math.ceil(dist / SEGMENT_BLOCKS));
    }

    private BlockPos segmentTarget(BlockPos from, BlockPos to, int index) {
        int count = segmentCountFor(from, to);
        if (index >= count - 1) return to.immutable();
        double dx = to.getX() - from.getX(), dy = to.getY() - from.getY(), dz = to.getZ() - from.getZ();
        double ratio = (double) (index + 1) / count;
        BlockPos seg = new BlockPos(
                (int) Math.round(from.getX() + dx * ratio),
                (int) Math.round(from.getY() + dy * ratio),
                (int) Math.round(from.getZ() + dz * ratio));
        for (int shrink = 0; shrink < 8 && !peer.level().hasChunkAt(seg); shrink++) {
            double r = ratio * (1.0 - 0.15 * (shrink + 1));
            seg = new BlockPos(
                    (int) Math.round(from.getX() + dx * r),
                    (int) Math.round(from.getY() + dy * r),
                    (int) Math.round(from.getZ() + dz * r));
        }
        return seg;
    }

    static int segmentSeconds(double distSqr) {
        double dist = Math.sqrt(Math.max(0, distSqr));
        return (int) Math.clamp(6 + Math.ceil(dist * 0.45), 8, 60);
    }

    /** Advance to the next leg under the same task id, or false when done. */
    private boolean advanceSegment() {
        if (segmentFinalGoal == null || segmentIndex >= segmentCount - 1) return false;
        segmentIndex++;
        segmentOrigin = peer.blockPosition().immutable();
        segmentGoal = segmentTarget(segmentOrigin, segmentFinalGoal, segmentIndex);
        goal = segmentGoal;
        tolerance = segmentIndex < segmentCount - 1 ? 1 : segmentTolerance;
        boolean lastLeg = segmentIndex >= segmentCount - 1;
        waterGoal = lastLeg && MineAstrBaritoneWater.surface(peer.level(), segmentFinalGoal);
        waterArrival = waterGoal ? new MineAstrBaritoneWater.Arrival() : null;
        long now = System.currentTimeMillis();
        int seconds = segmentSeconds(peer.blockPosition().distSqr(goal));
        deadline = now + seconds * 1000L;
        active.add("segment_goal", position(goal));
        active.addProperty("segment_index", segmentIndex);
        active.addProperty("updated_at_ms", now);
        try {
            PacketDistributor.sendToPlayer(peer, new MineAstrPayloads.BaritoneCommand(id(), "goto",
                    goal.getX(), goal.getY(), goal.getZ(), tolerance, dimension, seconds,
                    waterGoal ? MineAstrBaritoneWater.TARGET : ""));
        } catch (RuntimeException error) {
            stoppingDetail = "无法发送下一段 Baritone 任务";
            return false;
        }
        return true;
    }

    private boolean safeCaveStep() {
        boolean authorized = pickup != null ? survival != null &&
                survival.authorizedBaritoneStation(peer,id(),"collect_items",probeArgs) : probeAuthorized();
        if (!authorized || !MineAstrCaveGround.inCorridor(caveStepFrom, goal, peer.position())
                || peer.isInWater() || peer.isInLava() || peer.isPassenger()) return false;
        var ground = MineAstrCaveGround.forPlayer(peer, this::probeCell);
        // The fall cost has already been paid on the verified lower surface.
        return ground.settled(peer, goal) || ground.edge(caveStepFrom, goal, peer.getHealth());
    }

    private boolean interceptWalkingIron() {
        if (walkingScan == null || stopping != null || peer.isInWater() || peer.isInLava() || peer.isPassenger()) return false;
        int section = walkingScan.advance(peer.level().getGameTime(), peer.position());
        if (section < 0) return false;
        var faces = MineAstrCaveScan.visibleSlice(section, peer.getEyePosition(), MineAstrOpticalResourceDetection.shapes(peer),
                p -> MineAstrBaritoneInteraction.iron(peer.level().getBlockState(p)));
        for (BlockPos p : faces) {
            walkingScan.lead = p;
            if (!peer.onGround() || MineAstrBaritoneInteraction.digFace(peer, p) == null || !canWorkVein()) continue;
            // The original destination was not reached. Record the interruption
            // explicitly and require this actual stance and face again at stop ack.
            active.add("interrupted_iron_walk", position(goal));
            goal = peer.blockPosition().immutable();
            active.add("goal", position(goal));
            surveyResource = p;
            return true;
        }
        return false;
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
        BlockPos brush = null;
        MineAstrBaritoneVein.Step vein = null;
        String seek = null;
        Float yawToSurvey = null;
        dimension = peer.level().dimension().location().toString();
        boolean lookout = false;
        if (collect) {
            selected = selectPickup(args);
            if (selected == null) {
                if (!"minecraft:raw_iron".equals(args.get("item_id").getAsString()) || survival == null
                        || !survival.authorizedBaritoneStation(peer, id, type, args) || veinSearch == null
                        || !args.has("source_dig") || !veinSearch.digTask.equals(args.get("source_dig").getAsString())
                        || !veinSearch.live(peer, id, System.currentTimeMillis()))
                    return refusal("no_visible_drop", "没有可见且可安全接近的匹配掉落物");
                var floor = veinSearch.lookout(this::probeCell,p -> visibleSurveyStep(p,peer.getEyePosition()),null);
                if (floor == null) return refusal("no_visible_drop", "当前原矿位旁没有新的可达观察点");
                goal = floor;
                lookout = true;
                command = "survey"; // Move to visible footing, never toward a hidden entity.
            } else {
                goal = selected.stand();
                command = selected.item() == net.minecraft.world.item.Items.RAW_IRON ? "collect_iron" : "collect";
                if (VISIBLE_IRON && "collect_iron".equals(command) && survival != null
                        && survival.authorizedBaritoneStation(peer,id,type,args)) {
                    var ground = MineAstrCaveGround.forPlayer(peer,this::probeCell);
                    BlockPos here = peer.blockPosition();
                    if (ground.special(here,goal) && here.getY()-goal.getY() <= 3
                            && ground.settled(peer,here) && ground.visibleStand(peer,goal)
                            && ground.edge(here,goal,peer.getHealth()) && ground.canReturn(goal,here,peer.getHealth()))
                        command = MineAstrCaveGround.STEP;
                }
            }
            tolerance = 0;
        } else if ("survey_terrain".equals(type)) {
            seek = args.has("seek") ? args.get("seek").getAsString() : "";
            if ("mine_shallow".equals(seek) || "mine_leg".equals(seek) || "mine_drift".equals(seek) || "stone_probe".equals(seek) || "stone_return".equals(seek)) return submitStoneProbe(id, args, seek);
            boolean sail = MineAstrBaritoneBoat.SEEK.equals(seek);
            BlockPos landing = null;
            if (sail) {
                if (survival == null || !survival.authorizedBaritoneStation(peer,id,type,args)
                        || (landing = MineAstrBaritoneBoat.landing(peer,this::probeCell)) == null)
                    return refusal("no_boat_route", "需要快捷栏中的船、可见对岸和开阔水路");
            }
            Direction bearing = seek.startsWith("land_") ? Direction.byName(seek.substring(5)) : null;
            if (bearing != null) seek = "iron_ore";
            boolean returningToTable = "table_return".equals(seek);
            if ((returningToTable || "cover".equals(seek) || "stone_site".equals(seek) || "worksite".equals(seek) || "escape".equals(seek)) && (survival == null
                    || !survival.authorizedBaritoneStation(peer, id, type, args)))
                return refusal("survival_authorization_required", "寻找安全站位需要本次生存运行的授权");
            MineAstrCaveGround caveGround = "iron_ore".equals(seek) && survival != null
                    && survival.authorizedBaritoneStation(peer, id, type, args) && peer.onGround() && !peer.isInWater()
                    && !peer.isInLava() && MineAstrBaritoneTerrain.rockRoof(peer)
                    ? MineAstrCaveGround.forPlayer(peer, this::probeCell) : null;
            boolean checkVein = (caveGround != null || VISIBLE_IRON && "iron_ore".equals(seek)
                    && survival != null && survival.authorizedBaritoneStation(peer, id, type, args)
                    && peer.onGround() && !peer.isInWater() && !peer.isInLava()) && veinSearch != null && veinSearch.live(peer,id,System.currentTimeMillis())
                    && needsMine() && canWorkVein() && peer.level().getBlockState(veinSearch.opening).isAir();
            if (checkVein) vein = veinSearch.immediateNeighbor(this::probeCell);
            var escapeRejections = new java.util.ArrayList<String>();
            SurveyStand stand = sail ? new SurveyStand(landing,null,0) : vein != null ? new SurveyStand(peer.blockPosition(), vein.pos(), 0)
                    : returningToTable ? tableReturnStand(id) : "cover".equals(seek) ? coverStand()
                    : "escape".equals(seek) ? escapeStand(id, escapeRejections) : surveyGoal(seek, caveGround, bearing);
            if (vein == null && checkVein && (stand == null || stand.resource() == null || peer.blockPosition().distSqr(stand.resource()) > 36)) {
                vein = veinSearch.next(this::probeCell, p -> visibleSurveyStep(p,peer.getEyePosition()));
                if (vein != null) {
                    switch (vein.kind()) {
                        case LOOK_AT_ORE -> stand = new SurveyStand(peer.blockPosition(),vein.pos(),0);
                        case MOVE -> stand = new SurveyStand(vein.pos(),null,0);
                        case CLEAR_STONE -> brush = vein.pos();
                    }
                }
            }
            if (stand == null && "cover".equals(seek))
                return refusal("no_cover", "当前视野中没有可安全到达且能拉开距离的掩体");
            if (stand == null && returningToTable)
                return refusal("table_return_unavailable", "本次放置工作台的站位未记录、过远或已不安全");
            if (stand == null && "escape".equals(seek))
                return refusal("escape_exhausted", "短距离退路均被拒绝：" + String.join("；", escapeRejections));
            if ("wood".equals(seek) && (stand == null || (stand.resource() == null && canopyStand(peer.blockPosition()))
                    || stand.resource() != null && peer.level().getBlockState(stand.resource()).is(net.minecraft.tags.BlockTags.LEAVES)
                    && peer.blockPosition().distSqr(stand.resource()) <= 16)
                    && survival != null && survival.authorizedBaritoneStation(peer, id, type, args)) {
                // Clear a handful of *visible leaves*, whether or not there is a
                // trunk behind them. Never query a trunk through the canopy.
                var from = position(peer.blockPosition());
                long cleared = recent.values().stream().filter(t -> t.has("brush_cut") && from.equals(t.get("survey_from"))).count();
                if (cleared < 6) brush = visibleHits(4, true).stream().filter(p -> probeCell(p)
                        && peer.level().getBlockState(p).is(net.minecraft.tags.BlockTags.LEAVES)
                        && MineAstrBaritoneInteraction.digFace(peer, p) != null)
                        .min(java.util.Comparator.comparingDouble(p -> peer.blockPosition().distSqr(p) + Math.max(0, p.getY() - peer.getBlockY()))).orElse(null);
            }
            if (brush != null) {
                goal = brush;
                command = "dig";
            } else if (stand == null) {
                goal = peer.blockPosition();
                if (!peer.onGround() || peer.isInWater() || peer.isInLava() || peer.isPassenger())
                    return refusal("no_visible_route", "当前没有可用于换向观察的安全干地站位");
                if (recent.values().stream().filter(task -> task.has("survey_turn")
                        && ("completed".equals(task.get("state").getAsString())
                            || "failed".equals(task.get("state").getAsString()))
                        && position(goal).equals(task.get("goal"))).count() >= 1) {
                    // Night 2026-12-12, map01: turns at one stand must not read
                    // as "explored". Before refusing, try ONE backward escape
                    // step (the sector-blind sampler cannot help here because
                    // surveyGoal already returned null): reuse escapeStand,
                    // which only considers visible footing around the bot.
                    var back = escapeStand(id, new java.util.ArrayList<>());
                    if (back != null && back.position().equals(goal)) back = null;
                    if (back != null) {
                        goal = back.position();
                        command = "survey";
                        yawToSurvey = null;
                    } else {
                        return refusal("survey_exhausted", "当前站位四个方向都没有未尝试的安全探索站位");
                    }
                }
                // Turn the actual client and observe again on the next plan.
                // This fallback never samples behind the Bot or requests a path.
                yawToSurvey = net.minecraft.util.Mth.wrapDegrees(peer.getYRot() + 90);
                command = "survey_turn";
            } else {
                goal = stand.position();
                resourceToApproach = stand.resource();
                if (caveGround != null && caveGround.special(peer.blockPosition(), goal)) {
                    if (!caveGround.settled(peer, peer.blockPosition()) || !caveGround.visibleStand(peer, goal)
                            || !caveGround.edge(peer.blockPosition(), goal, peer.getHealth())
                            || !caveGround.canReturn(goal, peer.blockPosition(), peer.getHealth()))
                        return refusal("unsafe_cave_step", "洞道落点、净空或返程未能确认");
                    command = MineAstrCaveGround.STEP;
                } else command = sail ? MineAstrBaritoneBoat.SEEK : "cover".equals(seek) ? "retreat" : "survey";
            }
            tolerance = 0;
        } else {
            goal = new BlockPos(args.get("x").getAsInt(), args.get("y").getAsInt(), args.get("z").getAsInt());
            dimension = args.has("dimension") ? args.get("dimension").getAsString() : "minecraft:overworld";
            tolerance = args.has("tolerance") ? args.get("tolerance").getAsInt() : 0;
        }
        // Segmented goto lifts the 64-block gate for plain goto only:
        // intermediate legs stay within one BaritoneCommand, the final
        // goal just needs to be in the same dimension. All other task
        // types keep the original short-range gate.
        boolean segmentedGoto = "goto".equals(type);
        BlockPos finalGoal = goal;
        int finalTolerance = tolerance;
        BlockPos originPos = peer.blockPosition().immutable();
        if (segmentedGoto) {
            segmentFinalGoal = finalGoal;
            segmentTolerance = tolerance;
            segmentOrigin = originPos;
            segmentIndex = 0;
            segmentCount = segmentCountFor(originPos, finalGoal);
            segmentGoal = segmentTarget(originPos, finalGoal, segmentIndex);
            goal = segmentGoal;
            tolerance = segmentIndex < segmentCount - 1 ? 1 : finalTolerance;
        } else {
            segmentFinalGoal = null;
            segmentGoal = null;
            segmentOrigin = null;
            segmentIndex = 0;
            segmentCount = 0;
            segmentTolerance = 0;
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
        boolean ownTable = dig && tableAnchor != null && tableAnchor.player() == peer && goal.equals(tableAnchor.table())
                && dimension.equals(tableAnchor.dimension()) && id.startsWith(tableAnchor.run() + "-")
                && survival != null && survival.authorizedBaritoneStation(peer, id, type, args);
        if (dig && !ownTable && !goal.equals(reachableSurveyLead()) && !visibleHits(16).contains(goal) && !exposedVein().contains(goal)
                && !currentViewDigFace(goal))
            return refusal("unsafe_or_unreachable_block", "目标不在当前可见采样范围内");
        if (dig && peer.level().getBlockState(goal).is(Blocks.CRAFTING_TABLE) && !ownTable)
            return refusal("not_own_table", "仅能收回本次运行自己放置的工作台");
        if (dig && MineAstrBaritoneInteraction.digSlot(peer, peer.level().getBlockState(goal)) < 0)
            return refusal("no_correct_hotbar_tool", "快捷栏没有能采下这块矿的工具");
        if (dig && (tolerance != 0 || MineAstrBaritoneInteraction.digFace(peer, goal) == null))
            return refusal("unsafe_or_unreachable_block", "目标距离或站位不安全");
        if (dive && args.has("timeout_seconds") && args.get("timeout_seconds").getAsInt() < 10)
            return refusal("unsafe_dive_timeout", "下潜与返回水面至少需要 10 秒任务预算");
        digBefore = dig || brush != null ? peer.level().getBlockState(goal) : null;
        int seconds = args.has("timeout_seconds") ? args.get("timeout_seconds").getAsInt() : collect ? 12 : dive ? 12 : 45;
        if (segmentFinalGoal != null && segmentCount > 1)
            seconds = segmentSeconds(peer.blockPosition().distSqr(goal));
        else
            seconds = Math.clamp(seconds, 1, collect ? 15 : 60);
        if ("survey_terrain".equals(type))
            seconds = Math.min(seconds, "table_return".equals(seek) ? 24
                    : surveyTimeoutSeconds(yawToSurvey != null, peer.blockPosition().distSqr(goal)));
        long now = System.currentTimeMillis();
        pickup = selected;
        pickupLookout = lookout;
        if (lookout) {
            probeArgs = args.deepCopy();
            lookoutLimit = args.get("max_count").getAsInt();
            lookoutBefore = peer.getInventory().countItem(net.minecraft.world.item.Items.RAW_IRON);
            lookoutEntity = null;
            lookoutTicks = 0;
            lookoutTick = Long.MIN_VALUE;
            veinSearch.attempt(new MineAstrBaritoneVein.Step(MineAstrBaritoneVein.Kind.MOVE,goal));
        }
        waterGoal = selectedWaterGoal;
        diveSurface = selectedDiveSurface;
        waterArrival = waterGoal || dive ? new MineAstrBaritoneWater.Arrival() : null;
        minimumAir = peer.getAirSupply();
        caveStepFrom = MineAstrCaveGround.STEP.equals(command) ? peer.blockPosition().immutable() : null;
        if (caveStepFrom != null) probeArgs = args.deepCopy();
        walkingScan = ("survey".equals(command) || caveStepFrom != null) && "iron_ore".equals(seek) && !selectedWaterGoal && brush == null
                ? new MineAstrCaveScan(peer.level().getGameTime(), peer.position()) : null;
        surveyResource = resourceToApproach;
        surveySeek = seek;
        surveyYaw = yawToSurvey;
        active = new JsonObject();
        if (vein != null) {
            veinSearch.attempt(vein);
            active.addProperty("vein_step",vein.kind().name());
            active.add("vein_origin",position(veinSearch.opening));
        }
        if (brush != null) {
            active.addProperty(vein != null ? "vein_cut" : "brush_cut", true);
            probeArgs = args.deepCopy();
        }
        if (dig && MineAstrBaritoneInteraction.iron(digBefore) && body.has("survival_task") && body.get("survival_task").getAsBoolean()) {
            if (!canWorkVein()) {
                active = null;
                digBefore = null;
                return refusal("outside_mine_gallery", "需要从有岩顶、可见开阔洞道的站位采铁");
            }
            if (VISIBLE_IRON) active.addProperty("visible_iron", true);
            else active.addProperty("cave_required", true);
        }
        if (MineAstrBaritoneBoat.SEEK.equals(seek)) {
            probeArgs = args.deepCopy();
            seconds = 30;
        }
        if (surveyYaw != null) active.addProperty("survey_turn", true);
        if ("wood".equals(seek) || "iron_ore".equals(seek) || "escape".equals(seek))
            active.add("survey_from", position(peer.blockPosition()));
        active.addProperty("task_id", id);
        active.addProperty("task_type", type);
        active.add("goal", position(segmentFinalGoal != null ? segmentFinalGoal : goal));
        if (segmentFinalGoal != null) {
            active.add("segment_goal", position(goal));
            active.addProperty("segment_index", segmentIndex);
            active.addProperty("segment_count", segmentCount);
            active.add("segment_origin", position(segmentOrigin));
        }
        active.addProperty("state", "running");
        active.addProperty("created_at_ms", now);
        active.addProperty("updated_at_ms", now);
        deadline = now + seconds * 1000L;
        try {
            PacketDistributor.sendToPlayer(peer, new MineAstrPayloads.BaritoneCommand(id,
                    dig ? "dig" : dive ? MineAstrBaritoneWater.DIVE : command,
                    goal.getX(), goal.getY(), goal.getZ(), tolerance, dimension, seconds,
                    digBefore != null ? BuiltInRegistries.BLOCK.getKey(digBefore.getBlock()).toString()
                            : surveyYaw != null ? Float.toString(surveyYaw) : waterGoal ? MineAstrBaritoneWater.TARGET : ""));
        } catch (RuntimeException error) {
            finish("failed", "无法发送 Baritone 任务");
            throw error;
        }
        return accepted(id);
    }
    /** First-hit sweep. The block ID is inspected only after a ray stopped on it. */
    private LinkedHashSet<BlockPos> sweep(int radius) { return sweep(radius, null); }

    private LinkedHashSet<BlockPos> sweep(int radius, java.util.Set<BlockPos> roofEdges) {
        var seen = new LinkedHashSet<BlockPos>();
        var level = peer.serverLevel();
        var eye = peer.getEyePosition();
        var opticalShapes = MineAstrOpticalResourceDetection.shapes(peer);
        int yawStep = radius >= 36 ? 4 : 8, pitchStep = radius >= 36 ? 5 : 10;
        for (int yaw = 0; yaw < 360; yaw += yawStep) for (int pitch = -80; pitch <= 80; pitch += pitchStep) {
            var end = eye.add(Vec3.directionFromRotation(pitch, yaw).scale(radius));
            if (!loadedRayChunks(eye, end, level::hasChunk)) continue;
            var ray = level.clip(new ClipContext(eye, end, ClipContext.Block.OUTLINE, ClipContext.Fluid.ANY, peer));
            if (ray.getType() != HitResult.Type.BLOCK) continue;
            BlockPos hit = ray.getBlockPos();
            seen.add(hit);
            // Only the resource sighting can come from behind glass or water.
            // Footing, cave mouths and digging retain their physical ray checks.
            if (roofEdges != null) addOpticalResource(seen, hit, eye, end, opticalShapes);
            if (roofEdges != null && MineAstrBaritoneTerrain.ceilingMaterial(level.getBlockState(hit))
                    && eye.distanceToSqr(Vec3.atCenterOf(hit)) >= 25) {
                // Looking down into a cave often shows its inner wall or floor, not the underside of its roof.
                // Only use the air on the near (visible) side of this exact first hit as a directional clue.
                BlockPos front = hit.relative(ray.getDirection());
                if (!artificialFloor(front) && (ray.getDirection() == Direction.DOWN
                        || level.getBrightness(net.minecraft.world.level.LightLayer.SKY,front) <= 9)) roofEdges.add(front);
            }
        }
        return seen;
    }

    /** A roof alone is not a cave: a one-wide cut or a tree is not evidence of
     * an open gallery. Look for two distinct, spread-out, covered floor columns
     * visible from this stance, excluding our recorded excavation. */
    private boolean mineGallery() {
        if (!MineAstrBaritoneTerrain.rockRoof(peer)) return false;
        var level = peer.serverLevel();
        var origin = peer.blockPosition();
        var eye = peer.getEyePosition();
        var floors = new LinkedHashSet<BlockPos>();
        for (int yaw = 0; yaw < 360; yaw += 15) for (int pitch : new int[]{18, 35, 53}) {
            Vec3 end = eye.add(Vec3.directionFromRotation(pitch, yaw).scale(11));
            if (!loadedRayChunks(eye, end, level::hasChunk)) continue;
            var hit = level.clip(new ClipContext(eye, end, ClipContext.Block.COLLIDER, ClipContext.Fluid.ANY, peer));
            if (hit.getType() != HitResult.Type.BLOCK || hit.getDirection() != Direction.UP) continue;
            var p = hit.getBlockPos().above();
            if (floors.contains(p) || artificialFloor(p)
                    || !MineAstrBaritoneTerrain.walkable(peer, p) || !visibleSurveyStep(p, eye)
                    || !MineAstrBaritoneTerrain.rockRoof(peer, Vec3.atCenterOf(p.above()))) continue;
            if (floors.stream().anyMatch(q -> gallerySpread(origin, q, p))) return true;
            floors.add(p);
        }
        return false;
    }

    static boolean gallerySpread(BlockPos origin, BlockPos a, BlockPos b) {
        int x = a.getX() - origin.getX(), z = a.getZ() - origin.getZ();
        int u = b.getX() - origin.getX(), v = b.getZ() - origin.getZ();
        return x*x + z*z >= 4 && u*u + v*v >= 4 && Math.abs(x*v - z*u) >= 4;
    }

    private boolean artificialFloor(BlockPos feet) {
        return excavation != null && excavation.player() == peer && excavation.dimension().equals(peer.level().dimension().location().toString())
                && MineAstrBaritoneStoneProbe.artificialStandingSpace(excavation.cuts(), feet);
    }

    private void recordStep() {
        stoneProbe.arrived(probeStep);
        if (probeStep.dig() && botBreakObserved && peer.level().getBlockState(probeStep.target()).isAir())
            rememberCut(probeStep.target());
    }

    private void rememberCut(BlockPos cut) {
        String prefix = id().substring(0,id().lastIndexOf('-'));
        if (excavation == null || excavation.player() != peer || !excavation.run().equals(prefix) || !excavation.dimension().equals(dimension))
            excavation = new Excavation(peer, prefix, dimension, new java.util.HashSet<>());
        excavation.cuts().add(cut.immutable());
    }

    // Opt in only for pickaxe trials. Gallery certification remains independent.
    private static final boolean VISIBLE_IRON = "1".equals(System.getenv("MINEASTR_SURVIVAL_VISIBLE_IRON"));
    private boolean canWorkVein() { return VISIBLE_IRON || inMine(); }

    private boolean inMine() { return (stoneProbe != null && stoneProbe.inGalleryMine(peer)) || mineGallery(); }

    private BlockPos exposedIron() {
        if (!canWorkVein()) return null;
        return sweep(5).stream().filter(p -> MineAstrBaritoneInteraction.iron(peer.level().getBlockState(p))
                && MineAstrBaritoneInteraction.digFace(peer, p) != null).findFirst().orElse(null);
    }

    private int cobbleCount() { return peer.getInventory().countItem(net.minecraft.world.item.Items.COBBLESTONE); }

    private JsonObject submitStoneProbe(String id, JsonObject args, String seek) {
        if (survival == null || !survival.authorizedBaritoneStation(peer, id, "survey_terrain", args)
                || peer.level().dimension() != net.minecraft.world.level.Level.OVERWORLD)
            return refusal("survival_authorization_required", "短台阶只允许本次主世界生存运行");
        boolean returning = "stone_return".equals(seek);
        boolean mine = "mine_shallow".equals(seek) || "mine_leg".equals(seek) || "mine_drift".equals(seek);
        String prefix = id.substring(0, id.lastIndexOf('-'));
        if (excavation == null || excavation.player() != peer || !excavation.run().equals(prefix) || !excavation.dimension().equals(dimension))
            excavation = new Excavation(peer, prefix, dimension, new java.util.HashSet<>());
        MineAstrBaritoneStoneProbe.Choice choice;
        if (mine) {
            if (!needsMine()) return refusal("mine_not_needed", "下矿需要石镐及未完成的采铁目标");
            if (stoneProbe != null && stoneProbe.matches(peer,prefix) && stoneProbe.retreating()) {
                if (stoneProbe.atRetreatGoal()) { stoneProbe = null; return refusal("mine_relocated", "已沿原路走出无进展的台阶，改换观察区域"); }
                var waypoint = stoneProbe.retreatWaypoint(this::probeCell);
                if (waypoint == null) { stoneProbe = null; return refusal("mine_relocated", "原返程已改变，停止盲挖并重新观察"); }
                return submitReturnWalk(id,args,waypoint);
            }
            if (stoneProbe == null || !stoneProbe.mining() || !stoneProbe.matches(peer, prefix) || !stoneProbe.atLast()) {
                boolean gallery = mineGallery();
                if (!gallery && abandonedStair != null && abandonedStair.player() == peer && abandonedStair.run().equals(prefix)
                        && abandonedStair.entrance().distSqr(peer.blockPosition()) < 24*24)
                    return refusal("mine_relocated", "距上一次无进展的台阶太近，先换到新区找洞");
                stoneProbe = new MineAstrBaritoneStoneProbe(peer, prefix, peer.getDirection(), true, "mine_shallow".equals(seek));
                if (gallery) stoneProbe.noteGallery();
            }
            if (exposedIron() != null) return refusal("mine_ore_exposed", "站位旁有首命中矿面，转向复核");
            choice = stoneProbe.next(false, this::probeCell, canWorkVein());
            if (choice.step() == null) return refusal("mine_no_site", choice.reason());
        } else if (stoneProbe == null || !stoneProbe.matches(peer, prefix) || stoneProbe.mining()) {
            if (returning) return refusal("probe_no_return", "没有本次运行的台阶回程记录");
            if (peer.getInventory().countItem(net.minecraft.world.item.Items.WOODEN_PICKAXE) == 0
                    || peer.getInventory().countItem(net.minecraft.world.item.Items.STONE_PICKAXE) > 0 || cobbleCount() >= 3)
                return refusal("probe_not_needed", "仅在已有木镐、未满三块圆石时探挖");
            var candidate = new MineAstrBaritoneStoneProbe(peer, prefix, peer.getDirection());
            choice = candidate.next(false, this::probeCell);
            if (choice.step() == null) return refusal("probe_no_site", choice.reason());
            stoneProbe = candidate;
        } else choice = stoneProbe.next(returning || cobbleCount() >= 14, this::probeCell);
        if (choice.step() == null) {
            if ("at_anchor".equals(choice.reason())) {
                stoneProbe = null;
                return refusal("probe_at_anchor", "已回到短台阶起点");
            }
            return refusal(returning ? "probe_no_return" : "probe_no_cut", choice.reason());
        }
        long now = System.currentTimeMillis();
        mineLeg = mine;
        legSteps = 0;
        legStart = peer.blockPosition();
        surveySeek = seek;
        tolerance = 0;
        probeArgs = args.deepCopy();
        probeCobbleBefore = cobbleCount();
        active = new JsonObject();
        active.addProperty("task_id", id);
        active.addProperty("task_type", "survey_terrain");
        active.addProperty("state", "running");
        active.addProperty("created_at_ms", now);
        active.addProperty("updated_at_ms", now);
        sendProbeStep(choice.step());
        return accepted(id);
    }

    private JsonObject submitReturnWalk(String id, JsonObject args, BlockPos waypoint) {
        long now = System.currentTimeMillis();
        goal = waypoint;
        surveySeek = "mine_leg";
        probeArgs = args.deepCopy();
        returnStair = true;
        tolerance = 0;
        active = new JsonObject();
        active.addProperty("task_id",id);
        active.addProperty("task_type","survey_terrain");
        active.addProperty("state","running");
        active.addProperty("created_at_ms",now);
        active.addProperty("updated_at_ms",now);
        active.add("goal",position(goal));
        deadline = now + 18_000;
        try {
            PacketDistributor.sendToPlayer(peer,new MineAstrPayloads.BaritoneCommand(id,"survey",goal.getX(),goal.getY(),goal.getZ(),0,dimension,18,""));
        } catch (RuntimeException error) {
            finish("failed","无法发送原路撤回动作");
            throw error;
        }
        return accepted(id);
    }

    private void sendProbeStep(MineAstrBaritoneStoneProbe.Step step) {
        probeStep = step;
        goal = step.target();
        probeSettledTicks = 0;
        probeTick = Long.MIN_VALUE;
        botBreakObserved = false;
        stopping = null;
        stoppingDetail = null;
        digBefore = step.dig() ? peer.level().getBlockState(goal) : null;
        active.add("goal", position(goal));
        deadline = System.currentTimeMillis() + 6000;
        try {
            PacketDistributor.sendToPlayer(peer, new MineAstrPayloads.BaritoneCommand(wireId(),
                    step.dig() ? "dig_stone_probe" : "stone_walk", goal.getX(), goal.getY(), goal.getZ(), 0, dimension, 6,
                    step.dig() ? BuiltInRegistries.BLOCK.getKey(digBefore.getBlock()).toString() : ""));
        } catch (RuntimeException error) {
            finish("failed", "无法发送下矿动作");
            throw error;
        }
    }

    private boolean needsMine() {
        var inv = peer.getInventory();
        return inv.countItem(net.minecraft.world.item.Items.STONE_PICKAXE) > 0
                && inv.countItem(net.minecraft.world.item.Items.IRON_INGOT) + inv.countItem(net.minecraft.world.item.Items.RAW_IRON) < 3;
    }

    /** Chain ordinary one-face attacks / one-tread walks only after the previous
     * client stop and server verification. Yield regularly to the planner. */
    private boolean continueMineLeg() {
        recordStep();
        legSteps++;
        if (!probeStep.dig() && !MineAstrBaritoneTerrain.rockRoof(peer)) stoneProbe.leftCover();
        if (!probeAuthorized() || !needsMine()) { legStop = "replan"; return false; }
        if ((legOre = exposedIron()) != null) { legStop = "exposed_iron"; return false; }
        if (stoneProbe.depth() > 0 && stoneProbe.galleryEntry() == null && (mineGallery() || caveFrontier())) {
            if (mineGallery()) stoneProbe.noteGallery();
            legStop = "cave_open"; return false;
        }
        if (!probeStep.dig() && stoneProbe.startBarrenReturn("mine_drift".equals(surveySeek))) {
            // A replacement pick can start a short new leg deep underground.
            // Its return waypoint is not a surface entrance. Blacklisting
            // the whole tunnel would leave no legal direction to resume.
            if (!artificialFloor(stoneProbe.retreatGoal()))
                abandonedStair = new AbandonedStair(peer,id().substring(0,id().lastIndexOf('-')),stoneProbe.retreatGoal());
            legStop = "returning_barren";
            return false;
        }
        if (legSteps >= 32 || System.currentTimeMillis() - active.get("created_at_ms").getAsLong() > 30_000) {
            legStop = "leg_limit"; return false;
        }
        var next = stoneProbe.next(false, this::probeCell, canWorkVein());
        if (next.step() == null) { legStop = next.reason(); return false; }
        sendProbeStep(next.step());
        return true;
    }

    private boolean caveFrontier() {
        // A newly opened natural gallery has visible floor beyond the cut stair.
        // Ignore our own open tread columns when looking out of the tunnel.
        // A foreseen cave floor is a reason to leave the stair, even when the
        // last tread itself is still outside the gallery.
        if (!MineAstrBaritoneTerrain.rockRoof(peer)) return false;
        var origin = peer.blockPosition();
        var eyes = peer.getEyePosition();
        for (BlockPos floor : sweep(24)) {
            BlockPos p = floor.above();
            if (p.getY() <= origin.getY() + 2 && origin.distSqr(p) >= 25 && !artificialFloor(p)
                    && MineAstrBaritoneTerrain.walkable(peer, p) && visibleSurveyStep(p, eyes)
                    && MineAstrBaritoneTerrain.rockRoof(peer, Vec3.atCenterOf(p.above()))) return true;
        }
        return false;
    }

    private JsonObject submitWork(String id, String type, JsonObject args) {
        if (survival == null || !survival.authorizedBaritoneStation(peer, id, type, args))
            return refusal("work_refused", "工作站操作需要同一 Bot、有效授权、足够生命值和关闭界面");
        if (!MineAstrSurvival.stationStance(peer, true))
            return refusal("unsafe_worksite_stance", "当前站位不适合工作，需在干地或稳定树冠上操作");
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
            if (!stationSite(goal, peer.getEyePosition(), peer.getBoundingBox()))
                return refusal("unsafe_worksite", "工作站没有可直接点击的干燥支撑面，或将挡住 Bot");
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
                || !MineAstrSurvival.stationStanceAt(peer, stand, Vec3.atBottomCenterOf(stand), true)) return null;
        return new SurveyStand(stand, null, 0);
    }

    private boolean stationSite(BlockPos p, Vec3 eye, net.minecraft.world.phys.AABB body) {
        return survival != null && !body.intersects(new net.minecraft.world.phys.AABB(p))
                && probeCell(p) && probeCell(p.below()) && MineAstrSurvival.stationHit(peer, p, eye) != null;
    }

    private boolean stationNearStand(BlockPos stand) {
        var point = Vec3.atBottomCenterOf(stand);
        var body = peer.getBoundingBox().move(point.subtract(peer.position()));
        var eye = point.add(0, peer.getEyeHeight(), 0);
        for (BlockPos p : BlockPos.betweenClosed(stand.offset(-2, -1, -2), stand.offset(2, 1, 2))) {
            if (stand.distSqr(p) > 5) continue;
            if (stationSite(p, eye, body)) return true;
        }
        return false;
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
        for (ItemEntity entity : level.getEntitiesOfClass(ItemEntity.class, peer.getBoundingBox().inflate(radius), e ->
                e.isAlive() && e.onGround() && e.getItem().is(item) && e.getItem().getCount() <= limit
                        && peer.distanceToSqr(e) <= radius * radius).stream()
                .sorted(java.util.Comparator.comparingDouble(peer::distanceToSqr)).limit(32).toList()) {
            Vec3 point = entity.position().add(0, entity.getBbHeight() / 2, 0);
            boolean atBreak = lastBreak != null && System.currentTimeMillis() - lastBreakAt < 30_000
                    && entity.blockPosition().distSqr(lastBreak) <= 25;
            if ((!atBreak && forward.dot(point.subtract(eyes).normalize()) < .42)
                    || level.clip(new ClipContext(eyes, point, ClipContext.Block.COLLIDER,
                    ClipContext.Fluid.ANY, peer)).getType() != HitResult.Type.MISS) continue;
            // A drop can rest on the stump underneath the next log. Walk beside
            // it rather than requiring a two-block-tall player to fit inside it.
            BlockPos drop = entity.blockPosition(), best = null;
            double score = Double.POSITIVE_INFINITY;
            for (BlockPos p : BlockPos.betweenClosed(drop.offset(-1, -1, -1), drop.offset(1, 0, 1))) {
                if (!MineAstrBaritoneTerrain.walkable(peer, p)) continue;
                var body = p.equals(peer.blockPosition()) ? peer.getBoundingBox()
                        : peer.getBoundingBox().move(Vec3.atBottomCenterOf(p).subtract(peer.position()));
                if (!body.inflate(.9, .45, .9).intersects(entity.getBoundingBox())) continue;
                double distance = p.distSqr(peer.blockPosition()) * .25 + p.distSqr(drop);
                if (distance < score) { score = distance; best = p.immutable(); }
            }
            if (best != null) return new Pickup(entity, item, peer.getInventory().countItem(item), limit, drop, best);
        }
        return null;
    }

    private boolean pickupStand(BlockPos cell) {
        var level = peer.serverLevel();
        var floor = cell.below();
        if (!level.hasChunkAt(cell) || !level.getWorldBorder().isWithinBounds(cell)
                || !level.getBlockState(cell).isAir() || !level.getBlockState(cell.above()).isAir()) return false;
        var support = level.getBlockState(floor);
        return support.isFaceSturdy(level, floor, Direction.UP) && MineAstrBaritoneTerrain.supportedSurface(level, floor);
    }

    private static BlockPos receiptPos(JsonObject position) {
        return new BlockPos(position.get("x").getAsInt(), position.get("y").getAsInt(), position.get("z").getAsInt());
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

    private void addOpticalResource(java.util.Set<BlockPos> hits, BlockPos foreground, Vec3 eye, Vec3 end,
                                    java.util.function.Function<BlockPos, net.minecraft.world.phys.shapes.VoxelShape> opticalShapes) {
        var level = peer.serverLevel();
        if (!MineAstrOpticalResourceDetection.maySeeBehind(level.getBlockState(foreground))) return;
        var behind = MineAstrOpticalResourceDetection.firstHit(eye, end, opticalShapes);
        if (behind != null && MineAstrOpticalResourceDetection.isOpticalTarget(level.getBlockState(behind.getBlockPos())))
            hits.add(behind.getBlockPos().immutable());
    }

    private LinkedHashSet<BlockPos> visibleHits(int distance, boolean survey) {
        var level = peer.serverLevel();
        Vec3 eyes = peer.getEyePosition();
        var opticalShapes = MineAstrOpticalResourceDetection.shapes(peer);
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
                if (level.hasChunkAt(p) && level.getWorldBorder().isWithinBounds(p)) {
                    hits.add(p);
                    addOpticalResource(hits, p, eyes, end, opticalShapes);
                }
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
        Vec3 look = peer.getLookAngle();
        var opticalShapes = MineAstrOpticalResourceDetection.shapes(peer);
        for (BlockPos cursor : BlockPos.betweenClosed(base.offset(-4, -4, -4), base.offset(4, 4, 4))) {
            // Aim at the same nearby cells regardless of their material. Report
            // an ore only after a first hit; a corner sighting isn't a dig receipt.
            if (eyes.distanceToSqr(Vec3.atCenterOf(cursor)) > 16 || hits.contains(cursor) || !level.hasChunkAt(cursor)) continue;
            boolean clickableFace = MineAstrBaritoneInteraction.firstHitFace(peer, cursor, true) != null;
            if (!clickableFace && !MineAstrOpticalResourceDetection.visibleTarget(eyes, cursor, look, 4, opticalShapes)) continue;
            if (isSurveyResource(level.getBlockState(cursor))) hits.add(cursor.immutable());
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

    // Panoramic first hits only. Distant landmarks never become interaction targets.
    private JsonObject horizon(java.util.Set<BlockPos> oreHits) {
        var out = new JsonObject();
        var level = peer.serverLevel();
        var eye = peer.getEyePosition();
        for (Direction side : Direction.Plane.HORIZONTAL) {
            int dry = 0, water = 0, shade = 0, ore = 0, far = 0;
            var seen = new java.util.HashSet<BlockPos>();
            for (int offset = -44; offset <= 44; offset += 2) {
                for (int pitch : new int[]{-18,-12,-8,-5,-3,-1,0,1,2,3,5,7,10,14,18,24,30,40,50,65}) {
                    var ray = Vec3.directionFromRotation(pitch, side.toYRot() + offset);
                    var end = eye.add(ray.scale(80));
                    if (!loadedRayChunks(eye,end,level::hasChunk)) end = eye.add(ray.scale(32));
                    if (!loadedRayChunks(eye,end,level::hasChunk)) continue;
                    var hit = level.clip(new ClipContext(eye,end,ClipContext.Block.OUTLINE,ClipContext.Fluid.ANY,peer));
                    if (hit.getType() != HitResult.Type.BLOCK || !seen.add(hit.getBlockPos())) continue;
                    var p = hit.getBlockPos();
                    if (!level.getFluidState(p).isEmpty()) { water++; continue; }
                    if (MineAstrBaritoneInteraction.iron(level.getBlockState(p))) {
                        ore++;
                        if (oreHits != null) oreHits.add(p.immutable());
                    }
                    if (MineAstrBaritoneTerrain.ceilingMaterial(level.getBlockState(p))
                            && level.getBrightness(net.minecraft.world.level.LightLayer.SKY, p.relative(hit.getDirection())) < 10) shade++;
                    if (hit.getDirection() == Direction.UP && MineAstrBaritoneTerrain.walkable(peer, p.above())
                            && !artificialFloor(p.above())) {
                        dry++;
                        far = Math.max(far, (int)eye.distanceTo(hit.getLocation()));
                    }
                }
            }
            var data = new JsonObject();
            data.addProperty("dry",dry);
            data.addProperty("farthest",far);
            data.addProperty("water",water);
            data.addProperty("shaded_rock",shade);
            data.addProperty("iron",ore);
            out.add(side.getName(),data);
        }
        return out;
    }

    private JsonObject observe(JsonObject body) {
        if (!ready || !matches(peer) || !safeWorld()) throw new IllegalStateException("Baritone Bot 尚未就绪");
        int distance = body.has("distance") ? Math.clamp(body.get("distance").getAsInt(), 1, 16) : 16;
        JsonObject result = new JsonObject();
        result.addProperty("ok", true);
        result.addProperty("dimension", peer.level().dimension().location().toString());
        result.addProperty("backend", "baritone");
        result.addProperty("mine_gallery", mineGallery());
        if (VISIBLE_IRON) result.addProperty("visible_iron_allowed", true);
        if (survival != null && MineAstrBaritoneBoat.slot(peer) >= 0) {
            BlockPos landing = MineAstrBaritoneBoat.landing(peer, this::probeCell);
            if (landing != null) result.add("boat_landing", position(landing));
        }
        if (VISIBLE_IRON && distance == 16 && needsMine()) {
            JsonObject request = new JsonObject();
            request.addProperty("item_id","minecraft:raw_iron");
            var loose = selectPickup(request);
            if (loose != null) result.addProperty("loose_iron", loose.entity().getItem().getCount());
        }
        if (distance == 16 && needsMine()) {
            result.add("horizon", horizon(null));
            if (VISIBLE_IRON && exposedIron() != null) result.addProperty("iron_in_reach", true);
        }
        result.addProperty("gallery_mine", stoneProbe != null && stoneProbe.inGalleryMine(peer));
        result.addProperty("hostile_pressure", !visibleThreats().isEmpty());
        result.add("position", position(peer.blockPosition()));
        JsonArray blocks = new JsonArray();
        var hits = distance >= 4 ? exposedVein() : new LinkedHashSet<BlockPos>();
        if (tableAnchor != null && tableAnchor.player() == peer && tableAnchor.dimension().equals(peer.level().dimension().location().toString())
                && MineAstrBaritoneInteraction.digFace(peer, tableAnchor.table()) != null
                && peer.level().getBlockState(tableAnchor.table()).is(Blocks.CRAFTING_TABLE)) {
            result.add("own_table_in_reach", position(tableAnchor.table()));
            if (distance >= 4) hits.add(tableAnchor.table()); // Use the same evidence at planning AND dispatch.
        }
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
        // Keep the true observed block name (including plants and snow), and
        // mark only cells with an actual reachable vanilla placement click.
        var stationSites = new LinkedHashSet<BlockPos>();
        if (distance >= 4 && peer.onGround() && !peer.isInWater() && !peer.isInLava()) {
            BlockPos feet = peer.blockPosition();
            String currentDimension = peer.level().dimension().location().toString();
            var nearby = new java.util.ArrayList<BlockPos>();
            for (BlockPos cursor : BlockPos.betweenClosed(feet.offset(-3, -1, -3), feet.offset(3, 1, 3))) {
                if (cursor.distSqr(feet) > 9 || !peer.level().hasChunkAt(cursor)) continue;
                var state = peer.level().getBlockState(cursor);
                if ((state.is(Blocks.CRAFTING_TABLE) || state.is(Blocks.FURNACE))
                        && canUseWorkBlock(cursor, currentDimension)) hits.add(cursor.immutable());
                else if (stationSite(cursor, peer.getEyePosition(), peer.getBoundingBox()) && canUseWorkBlock(cursor, currentDimension)) {
                    nearby.add(cursor.immutable());
                }
            }
            nearby.stream().sorted(java.util.Comparator.comparingDouble(p -> feet.distSqr(p)))
                    .limit(6).forEach(stationSites::add);
            hits.addAll(stationSites);
        }
        // Keep a visible-but-occluded ore in the bounded report as an approach
        // cue. Its separate dig_reachable field still requires a vanilla hit.
        reachability.keySet().stream().filter(p -> MineAstrBaritoneInteraction.iron(peer.level().getBlockState(p)))
                .sorted(java.util.Comparator.comparingDouble(p -> peer.getEyePosition().distanceToSqr(Vec3.atCenterOf(p))))
                .forEach(hits::add);
        hits.addAll(sampled);
        hits.stream().limit(48).forEach(p -> {
            var state = peer.level().getBlockState(p);
            JsonObject block = new JsonObject();
            block.addProperty("name", stationSites.contains(p) && state.isAir() ? "minecraft:air"
                    : BuiltInRegistries.BLOCK.getKey(state.getBlock()).toString());
            if (stationSites.contains(p)) block.addProperty("station_site", true);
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
        // Night 2026-12-12, map01 replay19: the 12s ceiling made every far
        // stand time out (13 failed vs 8 completed) because the client
        // could not traverse 30+ blocks of badlands in 12s. Scale with
        // distance (walk speed ~4.3 m/s + pathing slack), capped at 45s;
        // retries are still bounded by the survey budgets in the runner.
        return turn ? 3 : Math.clamp(6 + (int) Math.ceil(Math.sqrt(distanceSquared) * 0.45), 8, 45);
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
            case "stone" -> state.is(Blocks.STONE) || state.is(Blocks.COBBLESTONE) || state.is(Blocks.DEEPSLATE)
                    || state.is(Blocks.COBBLED_DEEPSLATE) || state.is(Blocks.BLACKSTONE);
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
        // Grass, vines and ferns do not hide solid footing or obstruct a walk.
        // This collision ray is only for navigation, never for finding resources.
        var support = level.clip(new ClipContext(eyes, Vec3.atBottomCenterOf(cell).add(0, -.05, 0),
                ClipContext.Block.COLLIDER, ClipContext.Fluid.ANY, peer));
        if (support.getType() != HitResult.Type.BLOCK || !support.getBlockPos().equals(floor)
                || support.getDirection() != Direction.UP) return false;
        return level.clip(new ClipContext(eyes, Vec3.atCenterOf(cell),
                ClipContext.Block.COLLIDER, ClipContext.Fluid.ANY, peer)).getType() == HitResult.Type.MISS
                && level.clip(new ClipContext(eyes, Vec3.atCenterOf(cell.above()),
                ClipContext.Block.COLLIDER, ClipContext.Fluid.ANY, peer)).getType() == HitResult.Type.MISS;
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

    static double caveStandScore(double distanceSquared, int dy, int skylight, boolean exposedOverhang) {
        return Math.min(distanceSquared, 256) - 26 * dy + (15 - skylight) * 18
                + (exposedOverhang ? 480 : 0);
    }

    private java.util.List<net.minecraft.world.entity.monster.Monster> visibleThreats() {
        return peer.serverLevel().getEntitiesOfClass(net.minecraft.world.entity.monster.Monster.class,
                peer.getBoundingBox().inflate(22), mob -> mob.isAlive() && peer.hasLineOfSight(mob)
                && (!(mob instanceof net.minecraft.world.entity.NeutralMob) || mob.getTarget() == peer)
                && peer.distanceToSqr(mob) <= (mob instanceof net.minecraft.world.entity.monster.RangedAttackMob ? 22*22 : 10*10));
    }

    /** Cover is evaluated against already visible mobs only. Do not infer enemies through walls. */
    private double safeDistance(BlockPos stand, java.util.List<net.minecraft.world.entity.monster.Monster> threats) {
        var eye = Vec3.atBottomCenterOf(stand).add(0, peer.getEyeHeight(), 0);
        double nearest = Double.POSITIVE_INFINITY;
        for (var mob : threats) {
            var from = mob.getEyePosition();
            var hit = peer.level().clip(new ClipContext(from, eye, ClipContext.Block.COLLIDER, ClipContext.Fluid.NONE, peer));
            nearest = Math.min(nearest, Math.min(32, eye.distanceTo(from)) + (hit.getType() == HitResult.Type.BLOCK ? 20 : 0));
        }
        return nearest;
    }

    private SurveyStand coverStand() {
        var threats = visibleThreats();
        var origin = peer.blockPosition();
        if (threats.isEmpty()) return new SurveyStand(origin, null, 0);
        var stands = new LinkedHashSet<BlockPos>();
        // Night 2026-12-12, map01 replay8: cover exhausted at a pond bank
        // even after the least-bad fallback, because the reachable set was
        // empty (every sweep candidate failed walkable/visible and the
        // retainAll(reachable) only kept the origin). Count each clause so
        // the next refusal can name it; fall back to adjacent visible
        // footing (the escape sampler) before giving up.
        int cProbe = 0, cWalk = 0, cVis = 0;
        for (var floor : sweep(22)) {
            var p = MineAstrBaritoneTerrain.clear(peer.level(), floor) ? floor : floor.above();
            if (origin.distSqr(p) < 1 || origin.distSqr(p) > 22*22) continue;
            if (!probeCell(p)) { cProbe++; continue; }
            // Night 2026-12-13, map03-ai-skill3: at a lake edge every sweep
            // candidate sits in water (walkable() false), so cover read
            // empty and blocked the run while a swim exit 3 cells away was
            // legal. Accept verified water exits as cover stands too: the
            // swim controller re-verifies breathing/exit per step.
            boolean waterCover = MineAstrBaritoneWater.surface(peer.level(), p)
                    || MineAstrBaritoneWater.exit(peer.level(), p);
            if (!waterCover && !MineAstrBaritoneTerrain.walkable(peer, p)) { cWalk++; continue; }
            if (!visibleSurveyStep(p, peer.getEyePosition())) { cVis++; continue; }
            stands.add(p);
        }
        if (stands.isEmpty()) {
            var nearby = escapeStand("cover-fallback", new java.util.ArrayList<>());
            if (nearby != null) return nearby;
            // Last resort at low health (night 2026-12-12, map01 replay13:
            // health 8.8 after a mob hit, every sweep stand failed a clause
            // and escapeStand found no dry step either). Climbing one step
            // onto any visible solid footing beats standing still to be hit
            // again: accept the best visibleSurveyStep cell whose floor is
            // face-sturdy, regardless of walkable()'s greeting clauses.
            var climb = new BlockPos(0, 0, 0);
            boolean foundClimb = false;
            for (Direction dir : Direction.Plane.HORIZONTAL) {
                BlockPos probe = origin.relative(dir).above();
                if (probeCell(probe) && probeCell(probe.above()) && probeCell(probe.below())
                        && MineAstrBaritoneTerrain.footing(peer.level(), probe.below())
                        && visibleSurveyStep(probe, peer.getEyePosition())) {
                    climb = probe.immutable();
                    foundClimb = true;
                    break;
                }
            }
            if (foundClimb) return new SurveyStand(climb, null, 0);
        }
        if (!peer.isInWater()) {
            var land = MineAstrBaritoneFootpaths.reachable(peer, stands, true);
            if (stands.stream().anyMatch(land::contains)) stands.retainAll(land);
        }
        stands.retainAll(MineAstrBaritoneFootpaths.reachable(peer, stands));
        double current = safeDistance(origin, threats);
        var best = stands.stream().map(p -> new SurveyStand(p, null, safeDistance(p, threats) - Math.sqrt(origin.distSqr(p)) * .10))
                .filter(s -> s.score() > current + .3).max(java.util.Comparator.comparingDouble(SurveyStand::score)).orElse(null);
        if (best != null) return best;
        // Night 2026-12-12, map01 replay6: the previous filter required a
        // strictly-safer score than standing still. At a pond bank with a
        // merely nearby (not engaged) monster every reachable stand scored
        // at/below current+0.3, so cover exhausted and blocked the whole
        // run even though threats.isEmpty() was false only because a mob
        // was visible, not attacking. Fall back to the best reachable stand
        // that merely does not worsen safety (any reachable stand beats no
        // move), and to a verified swim exit when no dry stand exists.
        var leastBad = stands.stream().map(p -> new SurveyStand(p, null, safeDistance(p, threats) - Math.sqrt(origin.distSqr(p)) * .10))
                .filter(s -> s.score() >= current - 2.0).max(java.util.Comparator.comparingDouble(SurveyStand::score)).orElse(null);
        if (leastBad != null) return leastBad;
        if (peer.isInWater() || MineAstrBaritoneWater.surface(peer.level(), origin)) {
            return sweep(22).stream().map(BlockPos::above)
                    .filter(p -> MineAstrBaritoneWater.exit(peer.level(), p) && visibleSurveyStep(p, peer.getEyePosition()))
                    .min(java.util.Comparator.comparingDouble(origin::distSqr))
                    .map(p -> new SurveyStand(p, null, 0)).orElse(null);
        }
        return null;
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
            // Per-cell diagnostics (night 2026-12-12, map01): the old single
            // "no_dry_support" default masked the real clause. Each dy now
            // reports the first failing clause so a refusal names the actual
            // gate (chunk / clearance / walkable / support / occlusion /
            // already-tried), and the cell-level reason is the best dy's.
            String reason = "no_dry_support";
            boolean found = false;
            for (int dy : new int[]{0, 1, -1, -2}) {
                boolean adjacent = Math.abs(dx) + Math.abs(dz) == 1;
                if (dy == -2 && !(onCanopy && adjacent)) continue;
                BlockPos cell = from.offset(dx, dy, dz);
                boolean canopyStep = onCanopy && adjacent && canopyStand(cell);
                if (!probeCell(cell) || !probeCell(cell.above()) || !probeCell(cell.below())) {
                    reason = "unprobed";
                    continue;
                }
                // Night 2026-12-12, map01 replay4: a dry survey stand can end
                // at a pond edge (timeout en route), where every neighbour is
                // a water cell and dry escape reads empty. Swimming is a
                // legal escape only towards a verified bank exit: offer the
                // water cell itself as the stand goal (the client controller
                // still verifies breathing/exit cell-by-cell), never a dry
                // cell across water.
                // Any water contact (feet in water, or the candidate cell /
                // its floor is a water surface) makes the swim branch
                // eligible; the exit() check below still gates the actual
                // stand, so a dry cell next to water is never offered as a
                // swim target. The old all-three-OR gate required the
                // candidate ITSELF to be a surface cell, which missed the
                // common case: bot on a dry bank, every neighbour a surface
                // water cell -> exit(cell.above()) is the bank cell above
                // the water, surface(cell) is true, but surface(cell.below())
                // and isInWater() are both false, so the branch never fired.
                // The swim target is the water cell itself, not the bank
                // above it: exit() semantics expect the standing cell whose
                // floor is the bank. For a water neighbour at the bot's feet
                // level that is cell.above() only when the water is one
                // below eye level; when the bot stands waist-deep at the
                // edge (cell at feet level is already water), exit(cell)
                // is the right check. Try both, and name the failing one
                // so the refusal stops reading "blocked:water/water" for a
                // branch that never legally fired.
                boolean waterEscape = peer.isInWater()
                        || MineAstrBaritoneWater.surface(peer.level(), cell)
                        || MineAstrBaritoneWater.source(peer.level(), cell)
                        || MineAstrBaritoneWater.source(peer.level(), cell.below());
                // exit(cell) requires cell.above() to also be clear and the
                // floor below cell to be sturdy; at a pond edge the bot's
                // own cell is the water surface, so neither cell nor
                // cell.above() qualifies even though swimming one step to
                // the adjacent surface cell is legal. Accept any adjacent
                // surface/source cell as the swim stand (the client swim
                // controller still verifies breathing and exits per step);
                // the dry-bank exit check moves to the NEXT plan from water.
                boolean waterStand = MineAstrBaritoneWater.surface(peer.level(), cell)
                        || MineAstrBaritoneWater.source(peer.level(), cell)
                        || MineAstrBaritoneWater.exit(peer.level(), cell.above())
                        || MineAstrBaritoneWater.exit(peer.level(), cell);
                // Shore-hug (night 2026-12-12, map01 replay16): at a pond
                // edge every +/-2 neighbour is water with no verified dry
                // exit within two cells, yet a one-step swim along the
                // bank reaches dry ground around the corner. Accept the
                // water cell when an exit exists within a short BFS of
                // swim steps (still fully verified cell-by-cell by the
                // client swim controller as it goes).
                if (!waterStand && waterEscape) {
                    BlockPos shoreExit = null;
                    int bestDepth = Integer.MAX_VALUE;
                    var queue = new java.util.ArrayDeque<BlockPos>();
                    var seenCells = new java.util.HashSet<BlockPos>();
                    queue.add(cell);
                    seenCells.add(cell);
                    int depth = 0;
                    while (!queue.isEmpty() && depth < 6 && shoreExit == null) {
                        depth++;
                        for (int qi = queue.size(); qi > 0; qi--) {
                            BlockPos cur = queue.pollFirst();
                            for (Direction dir : Direction.Plane.HORIZONTAL) {
                                BlockPos nxt = cur.relative(dir);
                                if (!seenCells.add(nxt)) continue;
                                if (MineAstrBaritoneWater.exit(peer.level(), nxt)) { shoreExit = nxt; bestDepth = depth; break; }
                                if (MineAstrBaritoneWater.surface(peer.level(), nxt)
                                        || MineAstrBaritoneWater.source(peer.level(), nxt)) queue.addLast(nxt);
                            }
                            if (shoreExit != null) break;
                        }
                    }
                    if (shoreExit != null) {
                        var standCell = cell;
                        if (seen.contains(position(standCell))) { reason = "already_tried"; continue; }
                        if (!visibleSurveyStep(standCell, peer.getEyePosition())) { reason = "occluded"; continue; }
                        double score = escapeStandScore(from.distSqr(standCell), false) - 32 - bestDepth;
                        if (best == null || score > best.score()) best = new SurveyStand(standCell, null, score);
                        found = true;
                        continue;
                    }
                }
                if (waterEscape && waterStand) {
                    if (seen.contains(position(cell))) { reason = "already_tried"; continue; }
                    if (!visibleSurveyStep(cell, peer.getEyePosition())) { reason = "occluded"; continue; }
                    double score = escapeStandScore(from.distSqr(cell), false) - 32;
                    if (best == null || score > best.score()) best = new SurveyStand(cell, null, score);
                    found = true;
                    continue;
                }
                if (waterEscape && !waterStand) {
                    reason = "water_no_exit";
                    continue;
                }
                if (!(MineAstrBaritoneTerrain.walkable(peer, cell)
                        && MineAstrBaritoneTerrain.supportedSurface(peer.level(), cell.below()) || canopyStep)) {
                    // Split walkable into its clauses so the refusal names the
                    // real gate (chunk/clearance/footing) instead of a generic
                    // "not_walkable" (night 2026-12-12, map01 replay: every
                    // neighbour read not_walkable with no way to tell which
                    // clause failed).
                    var lvl = peer.level();
                    boolean chunkOk = lvl.hasChunkAt(cell) && lvl.hasChunkAt(cell.above()) && lvl.hasChunkAt(cell.below());
                    boolean clearOk = MineAstrBaritoneTerrain.clear(lvl, cell) && MineAstrBaritoneTerrain.clear(lvl, cell.above());
                    boolean footingOk = MineAstrBaritoneTerrain.footing(lvl, cell.below());
                    String cellId = lvl.getBlockState(cell).getBlock().builtInRegistryHolder().key().location().toString();
                    String aboveId = lvl.getBlockState(cell.above()).getBlock().builtInRegistryHolder().key().location().toString();
                    String belowId = lvl.getBlockState(cell.below()).getBlock().builtInRegistryHolder().key().location().toString();
                    reason = !chunkOk ? "unloaded_chunk"
                            : !clearOk ? "blocked:" + cellId + "/" + aboveId
                            : !footingOk ? "bad_footing:" + belowId
                            : "not_walkable:" + cellId + "/" + belowId;
                    continue;
                }
                // A taller step down is only legal with a visible, clear shaft
                // immediately beside the Bot. Baritone must still find a path.
                if (dy == -2 && (!probeCell(cell.above(2)) || !peer.level().getBlockState(cell.above(2)).isAir())) {
                    reason = "blocked_step_down";
                    continue;
                }
                if (seen.contains(position(cell))) { reason = "already_tried"; continue; }
                // Night 2026-12-12, map01 replay20: after a survey timeout
                // mid-route the bot stands in a spot where its own eyes
                // cannot see any neighbour floor (every cell "occluded"),
                // yet it arrived there legitimately and can backtrack.
                // When ALL neighbours are occluded, fall back to the
                // origin-adjacent cell it provably came from (always
                // walkable, since the bot just traversed it), instead of
                // declaring escape exhausted.
                if (!visibleSurveyStep(cell, peer.getEyePosition())) {
                    reason = "occluded";
                    continue;
                }
                double score = escapeStandScore(from.distSqr(cell), canopyStep);
                if (best == null || score > best.score()) best = new SurveyStand(cell, null, score);
                found = true;
            }
            if (!found) rejections.add(dx + "," + dz + ":" + reason);
        }
        if (best == null) {
            // All-occluded fallback: backtrack to the adjacent cell toward
            // the most recent completed survey goal (provably traversed).
            var lastGoal = recent.values().stream()
                    .filter(t -> t.has("goal") && t.has("state")
                            && "completed".equals(t.get("state").getAsString()))
                    .map(t -> t.get("goal")).reduce((a, b) -> b).orElse(null);
            if (lastGoal != null) {
                int gx = lastGoal.getAsJsonObject().get("x").getAsInt();
                int gz = lastGoal.getAsJsonObject().get("z").getAsInt();
                int bx = from.getX() + (gx > from.getX() ? 1 : gx < from.getX() ? -1 : 0);
                int bz = from.getZ() + (gz > from.getZ() ? 1 : gz < from.getZ() ? -1 : 0);
                for (int dy : new int[]{0, 1, -1}) {
                    BlockPos backCell = new BlockPos(bx, from.getY() + dy, bz);
                    if (MineAstrBaritoneTerrain.walkable(peer, backCell)
                            && MineAstrBaritoneTerrain.supportedSurface(peer.level(), backCell.below())) {
                        return new SurveyStand(backCell, null, -1);
                    }
                }
            }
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
    private SurveyStand surveyGoal(String seek, MineAstrCaveGround caveGround, Direction bearing) {
        var level = peer.serverLevel();
        BlockPos origin = peer.blockPosition();
        Vec3 eyes = peer.getEyePosition();
        boolean wood = "wood".equals(seek), iron = "iron_ore".equals(seek);
        var roofEdges = new LinkedHashSet<BlockPos>();
        var hits = iron ? sweep(80, roofEdges) : (wood || "stone".equals(seek) || "worksite".equals(seek)) ? sweep(wood ? 96 : 16) : visibleHits(16, true);
        // The actual underside must have been a first hit from HERE, not a roof
        // inferred behind a hill. Only the directly visible, shaded gap below it is a lead.
        var mouths = roofEdges.stream().filter(p -> level.clip(new ClipContext(eyes, Vec3.atCenterOf(p),
                        ClipContext.Block.COLLIDER, ClipContext.Fluid.ANY, peer)).getType() == HitResult.Type.MISS
                        && level.getBrightness(net.minecraft.world.level.LightLayer.SKY, p) <= 13)
                .sorted(java.util.Comparator.comparingDouble(origin::distSqr)).limit(12).toList();
        if (peer.isInWater()) {
            // Only commit to a visible exit. The surface controller must still
            // verify breathing and each swimmable cell as the Bot approaches.
            return hits.stream().map(BlockPos::above).filter(p -> MineAstrBaritoneWater.exit(level, p)
                    && visibleSurveyStep(p, eyes)).min(java.util.Comparator.comparingDouble(origin::distSqr))
                    .map(p -> new SurveyStand(p, null, 0)).orElse(null);
        }
        if (wood) addNearbyVisibleResources(hits, 16);
        if (iron && VISIBLE_IRON) {
            // Reacquire exact distant sightings at the current pose. Never
            // target a block remembered from an earlier world or occluded now.
            horizon(hits);
            hits.addAll(sweep(5));
        }
        // A sweep may spot a log or wall behind the current camera. Actually
        // turn the client toward it before offering it to the dig planner.
        boolean gallery = iron && inMine();
        BlockPos near = hits.stream().filter(p -> (!iron || VISIBLE_IRON || gallery) && matchesSurveyResource(seek, level.getBlockState(p))
                && MineAstrBaritoneInteraction.digFace(peer, p) != null && !currentViewDigFace(p))
                .min(java.util.Comparator.comparingDouble(p -> eyes.distanceToSqr(Vec3.atCenterOf(p)))).orElse(null);
        if (near != null) return new SurveyStand(origin, near, 0);
        var leads = hits.stream()
                .filter(p -> matchesSurveyResource(seek, level.getBlockState(p)))
                .filter(p -> !peer.canInteractWithBlock(p, 0)
                        || eyes.distanceToSqr(Vec3.atCenterOf(p)) > 16
                        || MineAstrBaritoneInteraction.digFace(peer, p) == null)
                .filter(p -> MineAstrBaritoneInteraction.digSlot(peer, level.getBlockState(p)) >= 0)
                .toList();
        var history = recent.values().stream().filter(t -> t.has("terrain_result") && "completed".equals(t.get("state").getAsString()))
                .map(t -> t.getAsJsonObject("terrain_result")).filter(r -> r.has("movement") && "walk".equals(r.get("movement").getAsString())
                        && r.has("seek") && seek.equals(r.get("seek").getAsString())).map(r -> receiptPos(r.getAsJsonObject("position"))).toList();
        if (wood && leads.isEmpty()) {
            var harvested = recent.values().stream().filter(t -> t.has("block_before") && t.get("block_before").getAsString().endsWith("_log")
                    && "completed".equals(t.get("state").getAsString())).map(t -> receiptPos(t.getAsJsonObject("goal"))).toList();
            // A canopy is a landmark, not knowledge that there is a log behind it.
            // Do not spend the rest of the morning walking around a felled tree.
            leads = hits.stream().filter(p -> level.getBlockState(p).is(net.minecraft.tags.BlockTags.LEAVES)
                            && harvested.stream().noneMatch(h -> h.distSqr(p) <= 36))
                    .sorted(java.util.Comparator.comparingDouble(origin::distSqr)).limit(6).toList();
        }
        var routed = new java.util.HashSet<com.google.gson.JsonElement>();
        // Include survey_turn tasks too (night 2026-12-12, map01): excluding
        // them let the planner re-offer the zero-move turn goal from the same
        // stand four times, after which the turn budget read as exhausted
        // while plain survey stands elsewhere were never tried. A turn's goal
        // is the current block, so recording it keeps the origin from being
        // re-offered as a "new" stand.
        recent.values().stream().filter(task -> "survey_terrain".equals(task.get("task_type").getAsString()))
                .forEach(task -> {
                    if (task.has("goal")) routed.add(task.get("goal"));
                    if (task.has("survey_from")) routed.add(task.get("survey_from"));
                });
        boolean fromCanopy = wood && canopyStand(origin);
        var stands = new LinkedHashSet<BlockPos>();
        for (BlockPos hit : hits) {
            BlockPos p = MineAstrBaritoneTerrain.clear(level, hit) ? hit : hit.above();
            double d = origin.distSqr(p);
            int dy = p.getY() - origin.getY();
            boolean elevation = iron ? dy >= -16 && dy <= 4 : wood ? dy >= -6 && dy <= 3 : surveyElevation(seek, dy);
            if (d < 1 || d > (iron || wood ? 48 * 48 : 144) || !elevation || !MineAstrBaritoneTerrain.walkable(peer, p)
                    // Dry survey endpoints must not sit IN water (night
                    // 2026-12-12, map01 replay4: a dry-labelled stand at a
                    // pond edge timed out en route and left every escape
                    // neighbour a water cell).
                    || MineAstrBaritoneWater.surface(level, p) || MineAstrBaritoneWater.surface(level, p.below())
                    || (!(iron || wood) && !inSurveySector(peer.getYRot(), Vec3.atBottomCenterOf(p).subtract(eyes)))
                    || !visibleSurveyStep(p, eyes) || routed.contains(position(p))) continue;
            stands.add(p);
        }
        // Coarse rays can skip a small patch of ground under the current view.
        // Sample only short forward steps, with exact floor/body/head sight.
        for (BlockPos cursor : BlockPos.betweenClosed(origin.offset(-3, -1, -3), origin.offset(3, 1, 3))) {
            if (origin.getX() == cursor.getX() && origin.getZ() == cursor.getZ()) continue;
            if (origin.distSqr(cursor) > 10 || (!(wood || iron) && !inSurveySector(peer.getYRot(), Vec3.atBottomCenterOf(cursor).subtract(eyes)))
                    || routed.contains(position(cursor)) || !MineAstrBaritoneTerrain.walkable(peer, cursor) || !visibleSurveyStep(cursor, eyes)) continue;
            stands.add(cursor.immutable());
        }
        // Night 2026-12-12, map01 replay3: at a terracotta corner every
        // in-sector stand was a wall cell, so the candidate set emptied and
        // the bot fell into survey_turn -> escape -> blocked on the spot.
        // Before giving up, resample the same short steps without the view
        // sector (walkable + visibleSurveyStep + unrouted still required):
        // a visible side/back footing is still "seen", it is just outside
        // the forward cone; never sample through walls.
        if (stands.isEmpty()) {
            for (BlockPos cursor : BlockPos.betweenClosed(origin.offset(-3, -1, -3), origin.offset(3, 1, 3))) {
                if (origin.getX() == cursor.getX() && origin.getZ() == cursor.getZ()) continue;
                if (origin.distSqr(cursor) > 10
                        || routed.contains(position(cursor)) || !MineAstrBaritoneTerrain.walkable(peer, cursor)
                        || !visibleSurveyStep(cursor, eyes)) continue;
                stands.add(cursor.immutable());
            }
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
        // Keep ordinary long walks on their normal pathfinder. Add only an
        // explicitly checked adjacent edge for a drop or a partial collision
        // surface; the client executes that edge, not a globally relaxed A*.
        if (caveGround != null && caveGround.partial(origin)) stands.clear();
        else {
            // Night 2026-12-12, map01 replay10: routed now contains every
            // past goal+from, so after ~20 legs the reachable retained set
            // can empty even though walkable steps exist (they are all
            // "routed" because the bot came from there). When retention
            // empties the set, fall back to the unretained candidates
            // (still walkable+visible, just previously visited): revisiting
            // a known stand beats declaring the area exhausted on the spot.
            var beforeRetain = new LinkedHashSet<>(stands);
            if (iron || wood) stands.retainAll(MineAstrBaritoneFootpaths.reachable(peer, stands, true));
            if (!(iron || wood) || stands.isEmpty()) {
                stands.addAll(beforeRetain);
                stands.retainAll(MineAstrBaritoneFootpaths.reachable(peer, stands));
                if (stands.isEmpty() && !beforeRetain.isEmpty()) stands.addAll(beforeRetain);
            }
        }
        if (caveGround != null) for (Direction side : Direction.Plane.HORIZONTAL) for (int dy = 1; dy >= -5; dy--) {
            BlockPos p = origin.relative(side).above(dy);
            if (!caveGround.special(origin, p) || routed.contains(position(p))
                    || !caveGround.edge(origin, p, peer.getHealth()) || !caveGround.visibleStand(peer, p)
                    || !caveGround.canReturn(p, origin, peer.getHealth())) continue;
            stands.add(p);
        }
        // Dead-pocket filter (night 2026-12-12, map01): a stand whose every
        // dry neighbour is a wall cell or already routed strands the bot on
        // arrival (survey_exhausted + escape_exhausted). Drop stands with
        // no dry exit neighbour besides the origin itself; the origin
        // neighbour is allowed (backtrack is always legal), but at least
        // one other dry step or the origin must be walkable from the stand.
        if (!stands.isEmpty()) {
            var filtered = new LinkedHashSet<BlockPos>();
            for (BlockPos p : stands) {
                boolean hasExit = false;
                for (Direction dir : Direction.Plane.HORIZONTAL) {
                    for (int dy2 : new int[]{0, 1, -1}) {
                        BlockPos n = p.relative(dir).offset(0, dy2, 0);
                        if (n.equals(origin)) { hasExit = true; break; }
                        if (MineAstrBaritoneTerrain.walkable(peer, n)
                                && MineAstrBaritoneTerrain.supportedSurface(level, n.below())
                                && !MineAstrBaritoneWater.surface(level, n)
                                && visibleSurveyStep(n, Vec3.atBottomCenterOf(p).add(0, peer.getEyeHeight(), 0))) {
                            hasExit = true; break;
                        }
                    }
                    if (hasExit) break;
                }
                if (hasExit) filtered.add(p);
            }
            // Apply the filter unconditionally: if every candidate is a dead
            // pocket, keeping them all (the old fallback) just delays the
            // same stranding by one leg. An empty set falls through to the
            // turn/escape paths below, which is the honest outcome.
            stands.clear();
            stands.addAll(filtered);
        }
        SurveyStand best = null, approach = null;
        boolean worksite = "worksite".equals(seek);
        boolean stoneSite = "stone_site".equals(seek);
        boolean preparingProbe = (stoneSite || "stone".equals(seek)) && cobbleCount() < 3
                && peer.getInventory().countItem(net.minecraft.world.item.Items.WOODEN_PICKAXE) > 0
                && peer.getInventory().countItem(net.minecraft.world.item.Items.STONE_PICKAXE) == 0;
        if (stoneSite && !preparingProbe) return null;
        for (BlockPos p : stands) {
            if (worksite && (!MineAstrSurvival.stationStanceAt(peer, p, Vec3.atBottomCenterOf(p), true) || !stationNearStand(p))) continue;
            double d = origin.distSqr(p);
            double priority = surveyStandScore(stoneSite ? "stone" : seek, p.getY() - origin.getY(), d);
            // Select only a visible, permitted anchor. Do not look for the
            // materials or geometry below this floor until after arrival.
            boolean probeFooting = preparingProbe && probeFooting(p);
            if (stoneSite && !probeFooting) continue;
            if (probeFooting) priority += 256;
            boolean covered = iron && MineAstrBaritoneTerrain.rockRoof(peer, Vec3.atCenterOf(p.above()));
            if (iron) {
                // A tall wall beside a sunny stand isn't a cave entrance. Test
                // the underside directly above the visible open head space.
                int sky = level.getBrightness(net.minecraft.world.level.LightLayer.SKY, p);
                priority = caveStandScore(d, p.getY() - origin.getY(), sky, covered && !artificialFloor(p));
                if (artificialFloor(p)) priority -= 480;
                if (bearing != null && !gallery) {
                    // Beyond the first few turns on a shore, a short dry hill
                    // climb opens more new ground than revisiting the beach.
                    if (!covered && mouths.isEmpty()) priority += 56 * (p.getY()-origin.getY());
                    int forward = (p.getX()-origin.getX()) * bearing.getStepX()
                            + (p.getZ()-origin.getZ()) * bearing.getStepZ();
                    priority += 32 * forward;
                }
                if (!gallery && !mouths.isEmpty()) {
                    double gain = mouths.stream().mapToDouble(m -> Math.sqrt(origin.distSqr(m)) - Math.sqrt(p.distSqr(m))).max().orElse(0);
                    if (gain >= 2) priority += 500 + 12 * gain;
                }
            } else if (wood && fromCanopy) {
                priority = canopySurveyScore(d, p.getY() - origin.getY(), canopyStand(p));
            }
            if (wood || iron) {
                double nearestPast = history.stream().mapToDouble(p::distSqr).min().orElse(d);
                // Night 2026-12-12, map01: distanceSquared dominates, so the
                // bot kept picking the nearest visible stand and milled
                // around the spawn (goal range stuck at ~20 blocks for
                // 200s). Prefer stands FAR from every past position instead:
                // reward capped distance from history, penalise proximity.
                priority += (wood ? 2 : .8) * Math.min(324, Math.min(d, nearestPast));
                priority += iron ? Math.min(650, 2.5 * nearestPast) : 3.0 * Math.min(1024, nearestPast);
                if (iron && covered && !artificialFloor(p)) priority += 720;
            }
            if (iron && !gallery && abandonedStair != null && abandonedStair.player() == peer && !mouths.isEmpty()) {
                // An observed cave entrance still takes priority over finding a different surface district.
                if (artificialFloor(p)) priority -= 400;
            } else if (iron && !gallery && abandonedStair != null && abandonedStair.player() == peer) {
                priority += 20 * (Math.min(32,Math.sqrt(p.distSqr(abandonedStair.entrance())))
                        - Math.min(32,Math.sqrt(origin.distSqr(abandonedStair.entrance()))));
                if (artificialFloor(p)) priority -= 500;
            }
            if (best == null || priority > best.score()) best = new SurveyStand(p, null, priority);
            for (BlockPos lead : leads) {
                if (iron && !covered && !VISIBLE_IRON) continue;
                Vec3 eye = Vec3.atBottomCenterOf(p).add(0, peer.getEyeHeight(), 0);
                double distance = eye.distanceToSqr(Vec3.atCenterOf(lead));
                if (lead.equals(p.below())) continue;
                boolean close = distance <= 15 && MineAstrBaritoneInteraction.firstHitFace(peer, lead, eye, false) != null;
                // A distant trunk or cave wall is useful even if the first walk
                // cannot finish at arm's length. Re-observe it after the walk.
                if (!close && (distance >= eyes.distanceToSqr(Vec3.atCenterOf(lead)) + 8 || !(wood || iron))) continue;
                double score = close ? d + distance : 2048 + distance + d * .05;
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
