package com.mineastr;

import com.google.gson.JsonObject;
import com.mineastr.record.HumanRecording;
import net.neoforged.fml.loading.FMLPaths;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.time.Duration;
import java.util.HashSet;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.CompletableFuture;
import java.util.function.BooleanSupplier;
import net.minecraft.core.BlockPos;
import net.minecraft.core.HolderLookup;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.nbt.CompoundTag;
import net.minecraft.resources.ResourceKey;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.server.MinecraftServer;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.server.level.ServerPlayer;
import net.minecraft.world.entity.boss.enderdragon.EnderDragon;
import net.minecraft.world.item.Items;
import net.minecraft.world.level.ClipContext;
import net.minecraft.world.level.GameType;
import net.minecraft.world.level.Level;
import net.minecraft.world.level.block.Blocks;
import net.minecraft.world.level.block.EndPortalFrameBlock;
import net.minecraft.world.level.portal.DimensionTransition;
import net.minecraft.world.level.saveddata.SavedData;
import net.minecraft.world.phys.HitResult;
import net.minecraft.world.phys.Vec3;

/** Server-thread lease, vanilla action validation and independently checked evidence. */
final class MineAstrSurvival {
    static final String FLAG = "enableSingleplayerSurvivalPreview"; // keep existing opt-in config key
    static final int PROTOCOL = 2;
    static final Set<String> POINT_ACTIONS = Set.of("goto", "dig_block", "place_block", "furnace_process",
            "build_portal", "ignite_portal", "enter_portal", "insert_eye", "fill_bucket", "pour_water");
    static final Set<String> OTHER_ACTIONS = Set.of("craft", "collect_items", "eat", "equip_best",
            "hunt", "barter", "follow_eye", "dragon_fight", "explore", "survey_terrain", "soil_staircase", "stair_exit",
            "cave_enter", "cave_inspect", "cave_exit", "mine_descent");
    static final Set<String> QUARRY = Set.of("cow", "pig", "chicken", "sheep", "rabbit", "blaze", "enderman", "skeleton", "spider");
    private static final Duration TIMEOUT = Duration.ofSeconds(6);
    private final MineAstrAgentManager agent;
    private final BooleanSupplier privateEndpoint;
    private MinecraftServer epochServer;
    private String epoch = "";
    private String run = "";
    private String token = "";
    private String authorizedType = "";
    private JsonObject authorizedArgs;
    // Only successful placements in this lease may be checked after a
    // subsequent layer obscures them. Never disclose an unrelated block.
    private final java.util.Map<ResourceKey<Level>, java.util.Map<BlockPos, String>> placed = new java.util.HashMap<>();
    private boolean crafted;
    private UUID botId;
    private boolean revoking;
    private CompletableFuture<JsonObject> cancelRequest;
    private MineAstrSurvivalProgress progress;
    private PortalUse pendingPortal;
    private MinecraftServer recordingServer;
    // Immutable server-thread identity for the integrated client's render thread. No lease token is exposed.
    record CaptureBinding(MinecraftServer server, String worldId, String runId, UUID botId) {}
    private volatile CaptureBinding captureBinding;
    CaptureBinding captureBinding() { return captureBinding; }
    private record PortalUse(ResourceKey<Level> from, ResourceKey<Level> to, int tick, boolean end) {}

    MineAstrSurvival(MineAstrAgentManager agent, BooleanSupplier privateEndpoint) {
        this.agent = agent;
        this.privateEndpoint = privateEndpoint;
    }

    static final class WorldId extends SavedData {
        private final UUID id;
        private WorldId() { this(UUID.randomUUID()); setDirty(); }
        private WorldId(UUID id) { this.id = id; }
        private static WorldId load(CompoundTag tag, HolderLookup.Provider lookup) {
            return tag.hasUUID("id") ? new WorldId(tag.getUUID("id")) : new WorldId();
        }
        @Override public CompoundTag save(CompoundTag tag, HolderLookup.Provider lookup) {
            tag.putUUID("id", id);
            return tag;
        }
        static String existing(MinecraftServer server) {
            var saved = server.overworld().getDataStorage().get(
                    new SavedData.Factory<>(WorldId::new, WorldId::load), "mineastr_survival_world");
            return saved == null ? null : saved.id.toString();
        }
        static String get(MinecraftServer server) {
            return server.overworld().getDataStorage().computeIfAbsent(
                    new SavedData.Factory<>(WorldId::new, WorldId::load), "mineastr_survival_world").id.toString();
        }
    }

    JsonObject session(MinecraftServer server) {
        if (epochServer != server) {
            epochServer = server;
            epoch = UUID.randomUUID().toString();
        }
        var data = new JsonObject();
        data.addProperty("protocol", PROTOCOL);
        data.addProperty("available", available(server));
        data.addProperty("owner_online", owner(server) != null);
        data.addProperty("paused", server.isPaused());
        if (!server.isDedicatedServer()) {
            data.addProperty("world_id", WorldId.get(server));
            // The world id is minted on first load, so a driver cannot know it
            // before the round starts. The save's display name can be known in
            // advance, and it is what lets a driver prove that the mod answering
            // its port is the client it just launched - round 85 bound a run to
            // one world and then received evidence from another client that
            // shared the same `server_id`, which the server correctly rejected
            // as 运行授权失效.
            data.addProperty("world_name", server.getWorldData().getLevelName());
        }
        return data;
    }

    private ServerPlayer owner(MinecraftServer server) {
        var profile = server.getSingleplayerProfile();
        return profile == null ? null : server.getPlayerList().getPlayer(profile.getId());
    }

    private ServerPlayer bot(MinecraftServer server) {
        var identity = text(agent.status(), "preferred_username");
        if (identity.isBlank()) return null;
        var player = server.getPlayerList().getPlayer(net.minecraft.core.UUIDUtil.createOfflinePlayerUUID(identity));
        return player != null && player != owner(server) && identity.equals(player.getGameProfile().getName()) ? player : null;
    }

    private boolean available(MinecraftServer server) {
        return !server.isDedicatedServer() && !server.isPublished() && privateEndpoint.getAsBoolean()
                && (MineAstrLocalAccess.mode(server) == MineAstrLocalAccess.Mode.SURVIVAL
                    || (MineAstrLocalAccess.mode(server) == MineAstrLocalAccess.Mode.OFF
                        && MineAstrConfig.ENABLE_SINGLEPLAYER_SURVIVAL.getAsBoolean()
                        && MineAstrConfig.AGENT_FULL_AUTONOMY.getAsBoolean()));
    }

    private ServerPlayer readyBot(MinecraftServer server) {
        var bot = bot(server);
        if (!available(server) || server.isPaused() || owner(server) == null || bot == null || !bot.isAlive()
                || bot.gameMode.getGameModeForPlayer() != GameType.SURVIVAL) {
            throw new IllegalStateException("需要世界主人在线且 Bot 位于私有单人世界的生存模式");
        }
        return bot;
    }

    JsonObject start(MinecraftServer server, JsonObject input) {
        var bot = readyBot(server);
        String id = text(input, "run_id");
        if (!id.matches("[0-9a-f]{32}") || !WorldId.get(server).equals(text(input, "world_id"))) {
            throw new IllegalArgumentException("无效的运行或存档标识");
        }
        if (revoking || (!run.isEmpty() && (!run.equals(id) || !bot.getUUID().equals(botId)))) {
            throw new IllegalStateException("另一任务仍在运行或停止中");
        }
        if (run.isEmpty()) {
            if (epochServer != server) session(server);
            progress = MineAstrSurvivalProgress.get(server);
            progress.begin(id, bot.getUUID());
            run = id;
            botId = bot.getUUID();
            token = UUID.randomUUID().toString() + UUID.randomUUID();
            captureBinding = new CaptureBinding(server, text(input, "world_id"), id, botId);
        }
        var result = new JsonObject();
        result.addProperty("authorization", token);
        return result;
    }

    private ServerPlayer verify(MinecraftServer server, JsonObject input, String prefix) {
        var bot = readyBot(server);
        if (revoking || run.isEmpty() || !run.equals(text(input, prefix + "run_id"))
                || !WorldId.get(server).equals(text(input, prefix + "world_id"))
                || !bot.getUUID().equals(botId) || !secretMatches(text(input, prefix + "authorization"))) {
            throw new IllegalStateException("运行授权失效");
        }
        return bot;
    }

    JsonObject startRecording(MinecraftServer server, JsonObject input) {
        var player = verify(server, input, "");
        var result = HumanRecording.startAgent(server, player, FMLPaths.GAMEDIR.get().resolve("mineastr/recordings"));
        if (result.get("started").getAsBoolean()) recordingServer = server;
        return result;
    }

    JsonObject stopRecording(MinecraftServer server, JsonObject input) {
        verify(server, input, "");
        return closeRecording();
    }

    private JsonObject closeRecording() {
        var current = recordingServer;
        recordingServer = null;
        return current == null ? new JsonObject() : HumanRecording.stopAgent(current);
    }

    private boolean secretMatches(String candidate) {
        return !token.isBlank() && candidate.length() == token.length() && MessageDigest.isEqual(
                token.getBytes(StandardCharsets.UTF_8), candidate.getBytes(StandardCharsets.UTF_8));
    }

    JsonObject evidence(MinecraftServer server, JsonObject input) {
        var bot = verify(server, input, "");
        updateSupplies(bot);
        var data = new JsonObject();
        data.addProperty("world_id", WorldId.get(server));
        data.addProperty("run_id", run);
        data.addProperty("bot_uuid", botId.toString());
        data.addProperty("epoch", epoch);
        data.addProperty("tick", server.getTickCount());
        data.addProperty("dimension", bot.level().dimension().location().toString());
        bot.serverLevel().getBiome(bot.blockPosition()).unwrapKey().ifPresent(
                biome -> data.addProperty("biome", biome.location().toString()));
        data.addProperty("deaths", progress.deaths());
        data.addProperty("remaining", progress.expired() ? 0 : progress.remaining());
        var position = new JsonObject();
        position.addProperty("x", bot.getBlockX());
        position.addProperty("y", bot.getBlockY());
        position.addProperty("z", bot.getBlockZ());
        data.add("position", position);
        data.addProperty("stable_stance", stationStance(bot, false));
        data.addProperty("health", bot.getHealth());
        data.addProperty("food", bot.getFoodData().getFoodLevel());
        data.add("milestones", progress.marks());
        var items = new JsonObject();
        for (var stack : bot.getInventory().items) {
            if (stack.isEmpty()) continue;
            var id = BuiltInRegistries.ITEM.getKey(stack.getItem()).toString();
            items.addProperty(id, stack.getCount() + (items.has(id) ? items.get(id).getAsInt() : 0));
        }
        data.add("inventory", items);
        var blocks = new JsonObject();
        var supports = new com.google.gson.JsonArray();
        var filledFrames = new com.google.gson.JsonArray();
        var workstations = new com.google.gson.JsonArray();
        var stationPockets = new com.google.gson.JsonArray();
        boolean dryWorksite = dryWorksite(bot);
        if (input.has("targets")) {
            var targets = input.getAsJsonObject("targets");
            if (targets.size() > 48) throw new IllegalArgumentException("方块证据请求超过上限");
            for (var entry : targets.entrySet()) {
                if (!entry.getKey().matches("[a-z][a-z0-9_-]{0,47}")) throw new IllegalArgumentException("无效目标标识");
                var target = entry.getValue().getAsJsonObject();
                var pos = point(target);
                String dim = text(target, "dimension");
                if (!visible(bot, pos, dim) && !visibleResource(bot, pos, dim)) {
                    var level = bot.serverLevel();
                    String expected = placed.getOrDefault(level.dimension(), java.util.Map.of()).get(pos);
                    if (expected != null && dim.equals(level.dimension().location().toString())
                            && pos.closerToCenterThan(bot.position(), 18) && level.hasChunkAt(pos)
                            && !agent.insideForbiddenRegion(dim, pos.getX(), pos.getY(), pos.getZ())
                            && BuiltInRegistries.BLOCK.getKey(level.getBlockState(pos).getBlock()).toString().equals(expected)) {
                        blocks.addProperty(entry.getKey(), expected);
                    }
                    continue;
                }
                var state = bot.serverLevel().getBlockState(pos);
                var name = BuiltInRegistries.BLOCK.getKey(state.getBlock()).toString();
                boolean pocket = dryWorksite && state.isAir() && stationPocket(bot, pos, text(target, "dimension"));
                // Both ordinary and cave air are empty; never report plants or snow as air.
                blocks.addProperty(entry.getKey(), state.isAir() ? "minecraft:air" : name);
                if (stableDrySupport(bot.serverLevel(), pos)) supports.add(entry.getKey());
                if (dryWorksite && bot.canInteractWithBlock(pos, 0.0D)) {
                    if (state.is(Blocks.FURNACE) || state.is(Blocks.CRAFTING_TABLE)) workstations.add(entry.getKey());
                    if (pocket) stationPockets.add(entry.getKey());
                }
                if (state.is(Blocks.END_PORTAL_FRAME) && state.getValue(EndPortalFrameBlock.HAS_EYE)) filledFrames.add(entry.getKey());
            }
        }
        data.add("blocks", blocks);
        data.add("supports", supports);
        data.add("filled_frames", filledFrames);
        data.addProperty("dry_worksite", dryWorksite);
        data.add("workstations", workstations);
        data.add("station_pockets", stationPockets);
        return data;
    }

    static boolean dryWorksite(ServerPlayer bot) { return stationStance(bot, false); }

    /** The underground route requires a solid floor; a surface workbench may also use supported leaves. */
    static boolean stationStance(ServerPlayer bot, boolean allowCanopy) {
        return bot.onGround() && bot.isAlive() && !bot.isOnFire() && !bot.isInWater() && !bot.isInLava()
                && !bot.isPassenger() && stationStanceAt(bot, bot.blockPosition(), bot.position(), allowCanopy);
    }

    static boolean stationStanceAt(ServerPlayer bot, BlockPos feet, Vec3 position, boolean allowCanopy) {
        var level = bot.serverLevel();
        var floor = feet.below();
        return (stableDrySupport(level, floor) || allowCanopy && stableCanopySupport(level, floor))
                && MineAstrBaritoneTerrain.clear(level, feet) && MineAstrBaritoneTerrain.clear(level, feet.above())
                && level.getEntitiesOfClass(net.minecraft.world.entity.monster.Monster.class,
                        bot.getBoundingBox().move(position.subtract(bot.position())).inflate(6),
                        mob -> mob.isAlive() && (!(mob instanceof net.minecraft.world.entity.NeutralMob)
                                || mob.getTarget() == bot) && level.clip(new net.minecraft.world.level.ClipContext(
                                position.add(0, bot.getEyeHeight(), 0), mob.getEyePosition(),
                                net.minecraft.world.level.ClipContext.Block.COLLIDER,
                                net.minecraft.world.level.ClipContext.Fluid.NONE, bot)).getType()
                                == net.minecraft.world.phys.HitResult.Type.MISS).isEmpty();
    }

    private static boolean stableDrySupport(ServerLevel level, BlockPos pos) {
        if (!level.hasChunkAt(pos)) return false;
        var state = level.getBlockState(pos);
        return !state.is(net.minecraft.tags.BlockTags.LEAVES) && MineAstrBaritoneTerrain.supportedSurface(level, pos)
                && state.isFaceSturdy(level, pos, net.minecraft.core.Direction.UP);
    }

    private static boolean stableCanopySupport(ServerLevel level, BlockPos pos) {
        if (!level.hasChunkAt(pos)) return false;
        var state = level.getBlockState(pos);
        if (!state.is(net.minecraft.tags.BlockTags.LEAVES)
                || !state.hasProperty(net.minecraft.world.level.block.LeavesBlock.PERSISTENT)
                || !state.hasProperty(net.minecraft.world.level.block.LeavesBlock.DISTANCE)) return false;
        return supportsLeafStation(state.getFluidState().isEmpty(),
                net.minecraft.world.level.block.Block.isShapeFullBlock(state.getCollisionShape(level, pos)),
                state.getValue(net.minecraft.world.level.block.LeavesBlock.PERSISTENT),
                state.getValue(net.minecraft.world.level.block.LeavesBlock.DISTANCE));
    }

    static boolean supportsLeafStation(boolean dry, boolean full, boolean persistent, int logDistance) {
        // Vanilla distance 7 means no supporting log; naturally generated leaves can then decay.
        return dry && full && (persistent || logDistance >= 1 && logDistance <= 6);
    }

    /** A real vanilla click from the supplied stance: either the visible top of the floor,
     * or the replaceable plant/single snow layer itself. Never click through a wall.
     * Supports both dry ground and stable canopy (leaves) footing. */
    static net.minecraft.world.phys.BlockHitResult stationHit(ServerPlayer bot, BlockPos target, Vec3 eye) {
        var level = bot.serverLevel();
        var floor = target.below();
        boolean validFloor = stableDrySupport(level, floor) || stableCanopySupport(level, floor);
        if (!level.hasChunkAt(target) || !level.getWorldBorder().isWithinBounds(target)
                || !validFloor || !MineAstrBaritoneTerrain.clear(level, target)
                || !level.getBlockState(target).canBeReplaced() || !level.getFluidState(target.above()).isEmpty()) return null;
        for (double[] offset : STATION_AIM) {
            var aim = Vec3.atBottomCenterOf(target).add(offset[0], -.015, offset[1]);
            if (aim.distanceToSqr(eye) > bot.blockInteractionRange() * bot.blockInteractionRange()) continue;
            var hit = level.clip(new ClipContext(eye, aim, ClipContext.Block.OUTLINE, ClipContext.Fluid.ANY, bot));
            if (hit.getType() == HitResult.Type.BLOCK && (hit.getBlockPos().equals(target)
                    || hit.getBlockPos().equals(floor) && hit.getDirection() == net.minecraft.core.Direction.UP)) return hit;
        }
        return null;
    }

    private static final double[][] STATION_AIM = {{0, 0}, {-.32, 0}, {.32, 0}, {0, -.32}, {0, .32}};

    private boolean stationPocket(ServerPlayer bot, BlockPos target, String dimension) {
        var level = bot.serverLevel();
        var feet = bot.blockPosition();
        // An alcove with only one block of headroom cannot be a standing tread.
        // Require it next to the verified stance so placing does not need a walk.
        return target.getY() == feet.getY() && target.distManhattan(feet) == 1
                && level.getBlockState(target).isAir() && stableDrySupport(level, target.below())
                && stableDrySupport(level, target.above())
                && level.getBlockState(target.above()).isFaceSturdy(level, target.above(), net.minecraft.core.Direction.DOWN)
                && !agent.insideForbiddenRegion(dimension, target.getX(), target.getY(), target.getZ())
                && bot.canInteractWithBlock(target.below(), 0.0D)
                && level.mayInteract(bot, target) && level.mayInteract(bot, target.below());
    }

    JsonObject validatePlan(MinecraftServer server, JsonObject input) {
        var bot = verify(server, input, "");
        if (input.has("diagnose")) {
            return MineAstrSurvivalCraft.diagnose(bot.serverLevel(), text(input, "diagnose"));
        }
        var invalid = new com.google.gson.JsonArray();
        var checks = input.getAsJsonArray("checks");
        if (checks == null || checks.size() > 128) throw new IllegalArgumentException("注册表查询超过上限");
        for (var value : checks) {
            var entry = value.getAsJsonObject();
            String id = text(entry, "id");
            if (!registered(bot, text(entry, "kind"), id)) invalid.add(id);
        }
        var result = new JsonObject();
        result.add("invalid", invalid);
        return result;
    }

    private static boolean registered(ServerPlayer bot, String kind, String raw) {
        var id = ResourceLocation.tryParse(raw);
        if (id == null || !id.getNamespace().equals("minecraft")) return false;
        return switch (kind) {
            case "item" -> BuiltInRegistries.ITEM.containsKey(id);
            case "block" -> BuiltInRegistries.BLOCK.containsKey(id);
            case "place" -> BuiltInRegistries.ITEM.get(id) instanceof net.minecraft.world.item.BlockItem;
            case "craft" -> MineAstrSurvivalCraft.hasRecipe(bot, raw);
            case "smelt" -> MineAstrSurvivalCraft.hasSmeltingRecipe(bot, raw);
            default -> false;
        };
    }

    boolean owns() { return !run.isEmpty(); }

    void authorize(MinecraftServer server, JsonObject body) {
        var bot = verify(server, body, "survival_");
        var type = text(body, "task_type");
        var task = text(body, "task_id");
        if ((!POINT_ACTIONS.contains(type) && !OTHER_ACTIONS.contains(type))
                || !task.matches("surv-" + run + "-[0-9a-f]{16}")) {
            throw new IllegalArgumentException("动作不属于本次有界生存运行");
        }
        var args = body.getAsJsonObject("args");
        validateArgs(bot, type, args);
        progress.charge(task);
        authorizedType = type;
        authorizedArgs = args.deepCopy();
        crafted = false;
        body.remove("survival_authorization");
        body.remove("survival_world_id");
        body.remove("survival_run_id");
        body.addProperty("survival_task", true);
        body.addProperty("confirmed_irreversible", true);
        body.addProperty("approved_by_admin", false);
        body.addProperty("requester_name", "survival-run");
    }

    boolean revokingBaritoneWork(ServerPlayer bot, String task) {
        return participant(bot) && revoking && progress.lastTask().equals(task);
    }

    boolean authorizedBaritoneStation(ServerPlayer bot, String task, String type, JsonObject args) {
        return participant(bot) && !revoking && !progress.expired() && !bot.getServer().isPaused()
                && owner(bot.getServer()) != null && progress.lastTask().equals(task)
                && authorizedType.equals(type) && args.equals(authorizedArgs) && bot.isAlive()
                && (bot.getHealth() >= 10 || "survey_terrain".equals(type) && args.has("seek") && "cover".equals(args.get("seek").getAsString()))
                && !bot.isSleeping() && bot.containerMenu == bot.inventoryMenu;
    }

    boolean baritoneProbeCell(ServerPlayer bot, BlockPos cell) {
        String dimension = bot.level().dimension().location().toString();
        return bot.level().hasChunkAt(cell) && !bot.level().isOutsideBuildHeight(cell)
                && bot.level().getWorldBorder().isWithinBounds(cell) && bot.serverLevel().mayInteract(bot, cell)
                && !agent.insideForbiddenRegion(dimension, cell.getX(), cell.getY(), cell.getZ());
    }

    boolean mayUseBaritoneStation(ServerPlayer bot, String task, String type, JsonObject args) {
        return authorizedBaritoneStation(bot, task, type, args) && stationStance(bot, true);
    }

    JsonObject craft(ServerPlayer bot, JsonObject args) {
        if (!participant(bot) || revoking || progress.expired() || !"craft".equals(authorizedType) || crafted
                || !progress.lastTask().equals(text(args, "task_id"))) throw new IllegalStateException("合成未获得本次动作授权");
        var clean = args.deepCopy();
        clean.remove("task_id");
        if (!clean.equals(authorizedArgs)) throw new IllegalArgumentException("合成参数与已授权动作不同");
        crafted = true;
        var result = MineAstrSurvivalCraft.craft(bot, clean);
        if (result.has("crafted_count") && result.get("crafted_count").getAsInt() > 0) {
            HumanRecording.agentCraft(bot, result.get("item_id").getAsString(), result.get("crafted_count").getAsInt());
        }
        return result;
    }

    JsonObject placeStation(ServerPlayer bot, JsonObject args) {
        String suffix = text(args, "task_suffix");
        if (!suffix.matches("[0-9a-f]{16}") || !participant(bot) || revoking || progress.expired()
                || !"place_block".equals(authorizedType) || crafted || !progress.lastTask().equals("surv-" + run + "-" + suffix)) {
            throw new IllegalStateException("工作站放置未获得本次动作授权");
        }
        String requested = text(authorizedArgs, "item_id");
        // A station is the two blocks the iron chain places; anything else is a
        // build-task cell and goes through the curated palette. Before this the
        // dispatch only knew the two stations, so every wall cell of a shelter
        // was refused and in-game building could never run at all.
        var block = switch (number(args, "station", 0, 2)) {
            case 0 -> Blocks.CRAFTING_TABLE;
            case 1 -> Blocks.FURNACE;
            default -> null;
        };
        if (block == null) {
            String refusal = MineAstrPlacePolicy.refusal(requested);
            if (refusal != null) throw new IllegalArgumentException(refusal);
            var buildBlock = BuiltInRegistries.BLOCK.getOptional(ResourceLocation.parse(requested)).orElse(null);
            if (buildBlock == null) throw new IllegalArgumentException("放置物品不在原版方块注册表中");
            return placeBuildBlock(bot, args, requested, buildBlock);
        }
        if (!BuiltInRegistries.BLOCK.getKey(block).toString().equals(requested)) {
            throw new IllegalArgumentException("工作站与原动作不一致");
        }
        var level = bot.serverLevel();
        var target = point(authorizedArgs);
        var floor = target.below();
        var dimension = text(authorizedArgs, "dimension");
        var hit = stationHit(bot, target, bot.getEyePosition());
        if (hit == null || bot.getBoundingBox().intersects(new net.minecraft.world.phys.AABB(target))
                || bot.gameMode.getGameModeForPlayer() != GameType.SURVIVAL || !bot.isAlive() || bot.isSleeping()
                || !visible(bot, target, dimension) || agent.insideForbiddenRegion(dimension, target.getX(), target.getY(), target.getZ())
                || agent.insideForbiddenRegion(dimension, floor.getX(), floor.getY(), floor.getZ())
                || (authorizedArgs.has("underground_station") && authorizedArgs.get("underground_station").getAsBoolean()
                    && (!dryWorksite(bot) || !stationPocket(bot, target, dimension)))) {
            throw new IllegalStateException("没有可见且可以安全放置的工作站位置");
        }
        if (!bot.canInteractWithBlock(floor, 0.0D) || !level.mayInteract(bot, floor) || !level.mayInteract(bot, target)) {
            throw new IllegalStateException("工作站放置位置不在原版交互范围内");
        }
        for (var stack : bot.getInventory().items) {
            if (!stack.is(block.asItem())) continue;
            crafted = true;
            int before = stack.getCount();
            var context = new net.minecraft.world.item.context.UseOnContext(level, bot,
                    net.minecraft.world.InteractionHand.MAIN_HAND, stack, hit) {};
            stack.useOn(context);
            if (!level.getBlockState(target).is(block) || stack.getCount() >= before) {
                throw new IllegalStateException("原版交互未成功放置工作站");
            }
            bot.getInventory().setChanged();
            bot.containerMenu.broadcastChanges();
            var result = new JsonObject();
            result.addProperty("operation", "place_block");
            result.addProperty("item_id", requested);
            return result;
        }
        throw new IllegalStateException("背包中没有已授权的工作站");
    }

    private net.minecraft.world.phys.BlockHitResult buildHit(ServerPlayer bot, BlockPos target, String dimension) {
        var level = bot.serverLevel();
        var eye = bot.getEyePosition();
        for (var side : net.minecraft.core.Direction.values()) {
            var support = target.relative(side);
            var face = side.getOpposite();
            if (!level.hasChunkAt(support) || !bot.canInteractWithBlock(support, 0)
                    || !level.mayInteract(bot, support) || !level.getWorldBorder().isWithinBounds(support)
                    || agent.insideForbiddenRegion(dimension, support.getX(), support.getY(), support.getZ())
                    || !level.getBlockState(support).isFaceSturdy(level, support, face)) continue;
            var centre = Vec3.atCenterOf(support).add(Vec3.atLowerCornerOf(face.getNormal()).scale(.485));
            for (double[] offset : STATION_AIM) {
                var aim = switch (face.getAxis()) {
                    case X -> centre.add(0, offset[0], offset[1]);
                    case Y -> centre.add(offset[0], 0, offset[1]);
                    case Z -> centre.add(offset[0], offset[1], 0);
                };
                if (aim.distanceTo(eye) > bot.blockInteractionRange()) continue;
                var hit = level.clip(new ClipContext(eye, aim, ClipContext.Block.OUTLINE, ClipContext.Fluid.ANY, bot));
                if (hit.getType() == HitResult.Type.BLOCK && hit.getBlockPos().equals(support)
                        && hit.getDirection() == face) return hit;
            }
        }
        return null;
    }

    /**
     * Place one build-palette block on an observed air cell.
     *
     * <p>Same independent checks as a station - survival mode, visible target,
     * non-forbidden cell and floor, real vanilla interaction and a re-read of
     * the placed block - but no station identity requirement, so a shelter's
     * wall cell is legal. The item comes from the authorised copy of the args,
     * never from the mutable request, so the block cannot be swapped between
     * authorisation and placement.
     */
    private JsonObject placeBuildBlock(ServerPlayer bot, JsonObject args, String requested, net.minecraft.world.level.block.Block block) {
        var level = bot.serverLevel();
        var target = point(authorizedArgs);
        var dimension = text(authorizedArgs, "dimension");
        if (bot.gameMode.getGameModeForPlayer() != GameType.SURVIVAL || !stationStance(bot, false)
                || bot.isSleeping() || !visible(bot, target, dimension)
                || agent.insideForbiddenRegion(dimension, target.getX(), target.getY(), target.getZ())
                || !level.getBlockState(target).isAir() || !level.mayInteract(bot, target)) {
            throw new IllegalStateException("没有可见且可以安全放置该方块的位置");
        }
        var hit = buildHit(bot, target, dimension);
        if (hit == null) throw new IllegalStateException("没有可见且可交互的坚固支撑面");
        for (var stack : bot.getInventory().items) {
            if (!stack.is(block.asItem())) continue;
            crafted = true;
            int before = stack.getCount();
            var context = new net.minecraft.world.item.context.UseOnContext(level, bot,
                    net.minecraft.world.InteractionHand.MAIN_HAND, stack, hit) {};
            var interaction = stack.useOn(context);
            if (!level.getBlockState(target).is(block) || stack.getCount() >= before) {
                MineAstr.LOGGER.info("Build refused target={} hit={} face={} result={} bot={} entities={}", target,
                        hit.getBlockPos(), hit.getDirection(), interaction, bot.position(),
                        level.getEntities(bot, new net.minecraft.world.phys.AABB(target)).stream()
                                .map(e -> e.getType().toString()).toList());
                throw new IllegalStateException("原版交互未成功放置该方块");
            }
            bot.getInventory().setChanged();
            bot.containerMenu.broadcastChanges();
            var result = new JsonObject();
            result.addProperty("operation", "place_block");
            result.addProperty("item_id", requested);
            placed.computeIfAbsent(level.dimension(), ignored -> new java.util.HashMap<>()).put(target, requested);
            result.addProperty("position", target.toShortString());
            return result;
        }
        throw new IllegalStateException("背包中没有已授权的放置物品");
    }

    private void validateArgs(ServerPlayer bot, String type, JsonObject args) {
        if (args == null) throw new IllegalArgumentException("缺少参数");
        var keys = new HashSet<String>();
        if (POINT_ACTIONS.contains(type)) {
            keys.addAll(Set.of("x", "y", "z", "dimension"));
            var pos = point(args);
            var dimension = text(args, "dimension");
            // A dig task can approach another side of a visible resource or
            // clear an intervening vine. Dispatch is not a right to break
            // through glass; the action rechecks the physical hit at the stance.
            boolean seen = visible(bot, pos, dimension) || (type.equals("dig_block") && visibleResource(bot, pos, dimension));
            if (!seen || agent.insideForbiddenRegion(dimension, pos.getX(), pos.getY(), pos.getZ())) {
                throw new IllegalArgumentException("动作目标不在 Bot 附近的可见非禁区范围");
            }
            var state = bot.serverLevel().getBlockState(pos);
            if (type.equals("dig_block") && supportsBot(bot, pos)) {
                throw new IllegalArgumentException("生存采集不能破坏 Bot 脚下的支撑方块");
            }
            if (type.equals("dig_block") && args.has("probe")) {
                keys.add("probe");
                if (!args.get("probe").isJsonPrimitive() || !args.getAsJsonPrimitive("probe").isBoolean()
                        || !args.get("probe").getAsBoolean() || !canProbeSoil(bot, pos, dimension)) {
                    throw new IllegalArgumentException("只能原地探挖脚边可见且未承重的浅层土");
                }
            }
            if (type.equals("enter_portal") && !state.is(Blocks.END_PORTAL) && !state.is(Blocks.NETHER_PORTAL)) {
                throw new IllegalArgumentException("只能进入已经激活的可见原版传送门");
            }
            if (type.equals("insert_eye") && (!state.is(Blocks.END_PORTAL_FRAME) || state.getValue(EndPortalFrameBlock.HAS_EYE))) {
                throw new IllegalArgumentException("目标不是尚未装入眼的末地门框");
            }
        }
        if (Set.of("craft", "place_block", "collect_items", "furnace_process").contains(type)) {
            var key = type.equals("furnace_process") ? "input_item" : "item_id";
            keys.add(key);
            var kind = switch (type) { case "craft" -> "craft"; case "furnace_process" -> "smelt"; case "place_block" -> "place"; default -> "item"; };
            if (!registered(bot, kind, text(args, key))) throw new IllegalArgumentException("物品或配方不在原版注册表中");
        }
        switch (type) {
            case "goto" -> {
                if (args.has("tolerance")) {
                    number(args, "tolerance", 0, 2);
                    keys.add("tolerance");
                }
                if (args.has("timeout_seconds")) {
                    number(args, "timeout_seconds", 1, 260);
                    keys.add("timeout_seconds");
                }
            }
            case "craft" -> { keys.add("count"); number(args, "count", 1, 16); }
            case "hunt" -> { keys.add("mob"); if (!QUARRY.contains(text(args, "mob"))) throw new IllegalArgumentException("不能主动攻击该生物"); }
            case "dragon_fight" -> {
                if (!progress.has("end_entered") || bot.level().dimension() != Level.END || progress.has("dragon_defeated")) {
                    throw new IllegalArgumentException("只允许在本次运行实际进入末地后与龙交战");
                }
            }
            case "follow_eye" -> {
                if (bot.level().dimension() != Level.OVERWORLD || !progress.has("nether_returned")) {
                    throw new IllegalArgumentException("需要携材料从下界返回后再寻路");
                }
            }
            case "soil_staircase" -> {
                if (bot.level().dimension() != Level.OVERWORLD || !bot.onGround()
                        || bot.getInventory().countItem(Items.WOODEN_PICKAXE) + bot.getInventory().countItem(Items.STONE_PICKAXE) == 0) {
                    throw new IllegalArgumentException("需要主世界干地站位及原版镐才能下挖台阶");
                }
            }
            case "mine_descent" -> {
                if (bot.level().dimension() != Level.OVERWORLD || !bot.onGround()
                        || bot.getInventory().countItem(Items.STONE_PICKAXE) == 0) {
                    throw new IllegalArgumentException("需要在主世界落脚并持有石镐才能下挖通道");
                }
            }
            case "explore", "survey_terrain" -> {
                if (args.has("seek")) {
                    keys.add("seek");
                    String seek = text(args, "seek");
                    if (!Set.of("wood", "stone", "iron_ore", "coal_ore").contains(seek)
                            && !("survey_terrain".equals(type) && Set.of("worksite", "table_return", "stone_probe", "stone_return", "stone_site", "escape", "mine_leg", "mine_drift", "mine_shallow", "land_north", "land_south", "land_east", "land_west", "boat_cross", "cover").contains(seek))) {
                        throw new IllegalArgumentException("未知探索材料");
                    }
                }
            }
            case "collect_items" -> {
                keys.addAll(Set.of("max_count", "radius"));
                number(args, "max_count", 1, 16);
                number(args, "radius", 1, 8);
                if (args.has("source_dig")) {
                    if (!"minecraft:raw_iron".equals(text(args, "item_id"))
                            || !text(args, "source_dig").matches("surv-" + run + "-[0-9a-f]{16}"))
                        throw new IllegalArgumentException("只有当前运行采铁后的粗铁拾取可以引用挖掘回执");
                    keys.add("source_dig");
                }
            }
            case "furnace_process" -> keys.addAll(validateFurnaceArgs(args));
            default -> { }
        }
        if (!args.keySet().equals(keys)) throw new IllegalArgumentException("动作包含不允许的参数");
    }

    static Set<String> validateFurnaceArgs(JsonObject args) {
        int count = number(args, "input_count", 1, 16);
        if (!"all".equals(text(args, "wait_mode"))) throw new IllegalArgumentException("缺少熔炼核对方式");
        if (!args.has("fuel_item")) return Set.of("input_count", "wait_mode");

        String fuel = text(args, "fuel_item");
        boolean coal = Set.of("minecraft:coal", "minecraft:charcoal").contains(fuel);
        boolean plank = fuel.matches("minecraft:(oak|birch|spruce|dark_oak|acacia|jungle|mangrove|cherry)_planks");
        if (!(coal && count <= 8 || plank && (count == 1
                || count <= 3 && "minecraft:raw_iron".equals(text(args, "input_item"))))) {
            throw new IllegalArgumentException("指定燃料只允许煤炭、木炭或原版木板；木板只可熔炼单件物品或最多三块粗铁");
        }
        if (plank && (count > 1 || args.has("fuel_count"))) {
            number(args, "fuel_count", count, count);
            return Set.of("input_count", "wait_mode", "fuel_item", "fuel_count");
        }
        return Set.of("input_count", "wait_mode", "fuel_item");
    }

    private static boolean overlapsBotFootprint(ServerPlayer bot, BlockPos target) {
        return bot.getBoundingBox().maxX > target.getX() && bot.getBoundingBox().minX < target.getX() + 1
                && bot.getBoundingBox().maxZ > target.getZ() && bot.getBoundingBox().minZ < target.getZ() + 1;
    }

    private static boolean supportsBot(ServerPlayer bot, BlockPos target) {
        return target.getY() == (int) Math.floor(bot.getY() - .01) && overlapsBotFootprint(bot, target);
    }

    private boolean canProbeSoil(ServerPlayer bot, BlockPos target, String dimension) {
        var feet = bot.blockPosition();
        int dx = Math.abs(target.getX() - feet.getX());
        int dz = Math.abs(target.getZ() - feet.getZ());
        int depth = feet.getY() - target.getY();
        var level = bot.serverLevel();
        if (level.dimension() != Level.OVERWORLD || !bot.onGround() || overlapsBotFootprint(bot, target) || dx + dz == 0 || dx > 1 || dz > 1
                || depth < 1 || depth > 3 || !bot.canInteractWithBlock(target, 0.0D)
                || !level.mayInteract(bot, target)) return false;
        if (bot.getInventory().countItem(Items.WOODEN_PICKAXE) == 0
                && bot.getInventory().countItem(Items.STONE_PICKAXE) == 0) return false;
        var above = target.above();
        var state = level.getBlockState(target);
        if ((!state.is(Blocks.GRASS_BLOCK) && !state.is(Blocks.DIRT)) || !level.getBlockState(above).isAir()
                || agent.insideForbiddenRegion(dimension, above.getX(), above.getY(), above.getZ())) return false;
        var vicinity = new net.minecraft.world.phys.AABB(target).expandTowards(0, 3, 0).inflate(.35, 0, .35);
        return level.getEntities(bot, vicinity, net.minecraft.world.entity.LivingEntity.class::isInstance).isEmpty();
    }

    private static BlockPos point(JsonObject args) {
        return new BlockPos(number(args, "x", -30_000_000, 30_000_000), number(args, "y", -2048, 2048), number(args, "z", -30_000_000, 30_000_000));
    }

    private static boolean visibleResource(ServerPlayer bot, BlockPos pos, String dimension) {
        var level = bot.serverLevel();
        if (!level.dimension().location().toString().equals(dimension) || !level.hasChunkAt(pos)
                || !level.getWorldBorder().isWithinBounds(pos) || !pos.closerToCenterThan(bot.position(), 18)) return false;
        var state = level.getBlockState(pos);
        return (state.is(net.minecraft.tags.BlockTags.LOGS) || state.is(Blocks.STONE) || state.is(Blocks.COBBLESTONE)
                || MineAstrOpticalResourceDetection.isOpticalTarget(state)) && MineAstrOpticalResourceDetection.opticallyVisible(bot, pos);
    }

    static boolean visible(ServerPlayer bot, BlockPos pos, String dimension) {
        var level = bot.serverLevel();
        if (!level.dimension().location().toString().equals(dimension) || !level.hasChunkAt(pos)
                || !level.getWorldBorder().isWithinBounds(pos) || !pos.closerToCenterThan(bot.position(), 18)) return false;
        var hit = level.clip(new ClipContext(bot.getEyePosition(), Vec3.atCenterOf(pos), ClipContext.Block.OUTLINE, ClipContext.Fluid.NONE, bot));
        if (hit.getType() == HitResult.Type.MISS || hit.getBlockPos().equals(pos)) return true;
        // A neighbouring floor or wall can hide the centre of a mineable block
        // while leaving its top or side visible to the player.
        if (bot.canInteractWithBlock(pos, 0) && MineAstrBaritoneInteraction.firstHitFace(bot, pos, false) != null) return true;
        var state = level.getBlockState(pos);
        // A low alcove can screen the center without screening the floor or lower face.
        if (!(state.isAir() || state.is(Blocks.CRAFTING_TABLE) || state.is(Blocks.FURNACE))
                || pos.getY() != bot.getBlockY() || pos.distManhattan(bot.blockPosition()) != 1) return false;
        var lowHit = level.clip(new ClipContext(bot.getEyePosition(), Vec3.atBottomCenterOf(pos).add(0, .05, 0),
                ClipContext.Block.OUTLINE, ClipContext.Fluid.NONE, bot));
        return lowHit.getType() == HitResult.Type.MISS || lowHit.getBlockPos().equals(pos);
    }

    static int number(JsonObject input, String key, int low, int high) {
        var value = input.get(key);
        if (value == null || !value.isJsonPrimitive() || !value.getAsJsonPrimitive().isNumber()
                || !value.getAsString().matches("-?[0-9]{1,9}")) throw new IllegalArgumentException("参数必须为整数");
        int number = value.getAsInt();
        if (number < low || number > high) throw new IllegalArgumentException("参数超出范围");
        return number;
    }

    private static String text(JsonObject input, String key) {
        var value = input.get(key);
        return value != null && value.isJsonPrimitive() && value.getAsJsonPrimitive().isString() ? value.getAsString() : "";
    }

    JsonObject stop(MinecraftServer server, JsonObject input) {
        if (server.isDedicatedServer() || !WorldId.get(server).equals(text(input, "world_id"))) {
            throw new IllegalArgumentException("不是本次运行的存档");
        }
        String requested = text(input, "run_id");
        if (!requested.matches("[0-9a-f]{32}")) throw new IllegalArgumentException("无效运行 ID");
        var saved = MineAstrSurvivalProgress.get(server);
        if (run.isEmpty() && saved.current(requested) && !saved.lastTask().isEmpty()) {
            throw new IllegalStateException("须恢复本次运行授权后核对未决动作");
        }
        if (!run.isEmpty()) {
            if (!run.equals(requested) || !secretMatches(text(input, "authorization"))) {
                throw new IllegalStateException("无权停止另一个运行");
            }
            revoke();
        }
        var result = new JsonObject();
        result.addProperty("stopped", run.isEmpty() && (!saved.current(requested) || saved.lastTask().isEmpty()));
        return result;
    }

    void tick(MinecraftServer server, boolean connected) {
        if (!owns()) return;
        if (revoking || !connected || !available(server) || owner(server) == null || progress.expired()) {
            revoke();
            return;
        }
        var bot = bot(server);
        if (bot != null && participant(bot)) updateSupplies(bot);
    }

    private boolean participant(ServerPlayer player) {
        return owns() && player.getUUID().equals(botId) && player.getServer() == epochServer
                && available(epochServer) && player.gameMode.getGameModeForPlayer() == GameType.SURVIVAL;
    }

    private void updateSupplies(ServerPlayer bot) {
        if (bot.level().dimension() == Level.NETHER && progress.has("nether_entered")
                && bot.getInventory().countItem(Items.BLAZE_ROD) >= 7 && bot.getInventory().countItem(Items.ENDER_PEARL) >= 12) {
            progress.mark("nether_supplies", bot.serverLevel().getGameTime());
        }
    }

    void portal(ServerPlayer player, ServerLevel level, BlockPos pos, DimensionTransition result, boolean end) {
        if (!participant(player) || revoking || result == null || !"enter_portal".equals(authorizedType)) return;
        var from = level.dimension();
        var to = result.newLevel().dimension();
        if (from == to) return;
        if (end) {
            if (from == Level.END) {
                var fight = level.getDragonFight();
                if (!progress.has("dragon_defeated") || fight == null || !fight.saveData().dragonKilled()
                        || fight.saveData().exitPortalLocation().filter(center -> center.distSqr(pos) <= 25).isEmpty()) return;
            } else if (!progress.has("nether_returned")) return;
        }
        pendingPortal = new PortalUse(from, to, epochServer.getTickCount(), end);
    }

    void dimension(ServerPlayer bot, ResourceKey<Level> from, ResourceKey<Level> to) {
        if (!participant(bot) || pendingPortal == null || pendingPortal.from() != from || pendingPortal.to() != to
                || epochServer.getTickCount() - pendingPortal.tick() > 1) return;
        var use = pendingPortal;
        pendingPortal = null;
        long tick = bot.serverLevel().getGameTime();
        if (use.end()) {
            if (from == Level.END && to == Level.OVERWORLD && progress.has("dragon_defeated")) progress.mark("returned_home", tick);
            if (from == Level.OVERWORLD && to == Level.END && progress.has("nether_returned")) progress.mark("end_entered", tick);
        } else {
            if (from == Level.OVERWORLD && to == Level.NETHER) progress.mark("nether_entered", tick);
            if (from == Level.NETHER && to == Level.OVERWORLD && progress.has("nether_supplies")
                    && bot.getInventory().countItem(Items.BLAZE_ROD) >= 7 && bot.getInventory().countItem(Items.ENDER_PEARL) >= 12) {
                progress.mark("nether_returned", tick);
            }
        }
    }

    void credits(ServerPlayer bot, ServerLevel level, BlockPos pos) {
        if (!participant(bot) || revoking || !"enter_portal".equals(authorizedType) || level.dimension() != Level.END
                || !progress.has("dragon_defeated")) return;
        var fight = level.getDragonFight();
        if (fight != null && fight.saveData().dragonKilled()
                && fight.saveData().exitPortalLocation().filter(center -> center.distSqr(pos) <= 25).isPresent()) {
            progress.setCreditsPending(true);
        }
    }

    void respawn(ServerPlayer bot, boolean conqueredEnd) {
        if (!participant(bot) || !progress.creditsPending()) return;
        progress.setCreditsPending(false);
        if (conqueredEnd && bot.serverLevel().dimension() == Level.OVERWORLD && progress.has("dragon_defeated")) {
            progress.mark("returned_home", bot.serverLevel().getGameTime());
        }
    }

    void died(ServerPlayer bot) {
        if (participant(bot)) {
            progress.died();
            pendingPortal = null;
        }
    }

    void dragonDamage(EnderDragon dragon, ServerPlayer attacker) {
        if (participant(attacker) && !revoking && "dragon_fight".equals(authorizedType) && progress.has("end_entered")
                && dragon.level().dimension() == Level.END && dragon.getDragonFight() != null
                && dragon.getDragonFight().saveData().dragonUUID().filter(dragon.getUUID()::equals).isPresent()) {
            progress.lethal(dragon.getUUID());
        }
    }

    void dragonKilled(EnderDragon dragon) {
        if (!owns() || dragon.getDragonFight() == null || !progress.lethalByBot(dragon.getUUID())
                || !(dragon.level() instanceof ServerLevel level) || level.getServer() != epochServer) return;
        var fight = dragon.getDragonFight().saveData();
        if (!fight.dragonKilled() || fight.dragonUUID().filter(dragon.getUUID()::equals).isEmpty()) return;
        fight.exitPortalLocation().ifPresent(center -> {
            if (BlockPos.betweenClosedStream(center.offset(-3, -2, -3), center.offset(3, 2, 3))
                    .anyMatch(pos -> level.getBlockState(pos).is(Blocks.END_PORTAL))) {
                progress.mark("dragon_defeated", level.getGameTime());
            }
        });
    }

    private void revoke() {
        captureBinding = null;
        if (!revoking) closeRecording();
        revoking = true;
        var task = progress.lastTask();
        if (task.isEmpty()) { clear(); return; }
        if (cancelRequest != null) {
            if (!cancelRequest.isDone()) return;
            var previous = cancelRequest;
            cancelRequest = null;
            if (!previous.isCompletedExceptionally() && !previous.isCancelled()
                    && previous.join().has("fenced") && previous.join().get("fenced").getAsBoolean()) {
                progress.fenced();
                clear();
                return;
            }
        }
        var body = new JsonObject();
        body.addProperty("task_id", task);
        cancelRequest = agent.request("/cancel", body, TIMEOUT);
    }

    void clear() {
        captureBinding = null;
        closeRecording();
        run = token = authorizedType = "";
        placed.clear();
        authorizedArgs = null;
        botId = null;
        progress = null;
        revoking = false;
        cancelRequest = null;
        pendingPortal = null;
    }
}
