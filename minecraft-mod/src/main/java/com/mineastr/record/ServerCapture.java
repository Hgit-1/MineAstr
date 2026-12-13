package com.mineastr.record;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import java.util.ArrayList;
import java.util.Collection;
import java.util.Comparator;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.function.Predicate;
import net.minecraft.core.BlockPos;
import net.minecraft.core.Holder;
import net.minecraft.core.component.DataComponents;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.server.level.ServerPlayer;
import net.minecraft.world.effect.MobEffectInstance;
import net.minecraft.world.entity.Entity;
import net.minecraft.world.entity.LivingEntity;
import net.minecraft.world.entity.Mob;
import net.minecraft.world.entity.NeutralMob;
import net.minecraft.world.entity.item.ItemEntity;
import net.minecraft.world.entity.monster.Enemy;
import net.minecraft.world.entity.player.Inventory;
import net.minecraft.world.entity.projectile.Projectile;
import net.minecraft.world.item.ItemStack;
import net.minecraft.world.item.enchantment.ItemEnchantments;
import net.minecraft.world.level.LightLayer;
import net.minecraft.world.level.block.state.BlockState;
import net.minecraft.world.phys.AABB;
import net.minecraft.world.phys.Vec3;

/**
 * Turns live server objects into recorder payloads.
 *
 * <p>Every method here is called on the server thread and stays small on
 * purpose: the recorder's contract is that a tick must not spend milliseconds in
 * JSON. The heavy work (serialising, writing) is on the sink's writer thread.</p>
 *
 * <p>Nothing is captured beyond what a server-side spectator could already see
 * through the existing bridge: no container NBT, no private chat, no other
 * players' inventory contents.</p>
 */
public final class ServerCapture {

    private static final int MAX_EFFECTS = 24;
    private static final int MAX_ENCHANTMENTS = 8;
    private static final int MAX_ENTITIES = 32;
    private static final int MAX_PROJECTILES = 16;
    private static final int MAX_DROPS = 64;
    private static final int MAX_NAME_CHARS = 64;

    private ServerCapture() {
    }

    // ---------------------------------------------------------------------
    // Player state
    // ---------------------------------------------------------------------

    /** Full player snapshot. Field set is gated by the session tier. */
    public static JsonObject playerState(ServerPlayer player, String role, int tick) {
        JsonObject out = new JsonObject();
        ServerLevel level = player.serverLevel();
        Vec3 velocity = player.getDeltaMovement();
        BlockPos feet = player.blockPosition();

        out.addProperty("name", player.getGameProfile().getName());
        out.addProperty("uuid", player.getUUID().toString());
        out.addProperty("role", role);
        out.addProperty("dimension", level.dimension().location().toString());
        out.add("pos", vec(player.getX(), player.getY(), player.getZ()));
        out.add("velocity", vec(velocity.x, velocity.y, velocity.z));
        out.addProperty("yaw", round(player.getYRot()));
        out.addProperty("pitch", round(player.getXRot()));
        out.addProperty("y_head_rot", round(player.getYHeadRot()));
        out.addProperty("on_ground", player.onGround());
        out.addProperty("sneaking", player.isShiftKeyDown());
        out.addProperty("sprinting", player.isSprinting());
        out.addProperty("swimming", player.isSwimming());
        out.addProperty("fall_flying", player.isFallFlying());
        out.addProperty("flying", player.getAbilities().flying);
        out.addProperty("in_water", player.isInWater());
        out.addProperty("in_lava", player.isInLava());
        out.addProperty("eye_height", round(player.getEyeHeight()));
        out.addProperty("health", round(player.getHealth()));
        out.addProperty("max_health", round(player.getMaxHealth()));
        out.addProperty("absorption", round(player.getAbsorptionAmount()));
        out.addProperty("armor", player.getArmorValue());
        out.addProperty("food", player.getFoodData().getFoodLevel());
        out.addProperty("saturation", round(player.getFoodData().getSaturationLevel()));
        out.addProperty("exhaustion", round(player.getFoodData().getExhaustionLevel()));
        out.addProperty("xp_level", player.experienceLevel);
        out.addProperty("xp_progress", round(player.experienceProgress));
        out.addProperty("xp_total", player.totalExperience);
        out.addProperty("air", player.getAirSupply());
        out.addProperty("max_air", player.getMaxAirSupply());
        out.addProperty("fire_ticks", player.getRemainingFireTicks());
        out.addProperty("game_mode", player.gameMode.getGameModeForPlayer().getName());
        out.addProperty("biome", biomeId(level, feet));
        out.addProperty("light_sky", level.getBrightness(LightLayer.SKY, feet));
        out.addProperty("light_block", level.getBrightness(LightLayer.BLOCK, feet));
        out.addProperty("light_raw", level.getMaxLocalRawBrightness(feet));
        out.addProperty("can_see_sky", level.canSeeSky(feet));
        out.addProperty("feet_block", blockId(level.getBlockState(feet.below())));
        out.addProperty("stand_block", blockId(level.getBlockState(feet)));
        out.addProperty("eye_block", blockId(level.getBlockState(
                BlockPos.containing(player.getX(), player.getEyeY(), player.getZ()))));
        JsonObject blockPos = new JsonObject();
        blockPos.addProperty("x", feet.getX());
        blockPos.addProperty("y", feet.getY());
        blockPos.addProperty("z", feet.getZ());
        out.add("block_pos", blockPos);
        out.addProperty("is_sleeping", player.isSleeping());
        Entity vehicle = player.getVehicle();
        if (vehicle != null) out.addProperty("is_vehicle", entityTypeId(vehicle));
        out.addProperty("tick", tick);
        out.addProperty("game_time", level.getGameTime());
        out.addProperty("day_time", level.getDayTime());
        out.addProperty("raining", level.isRaining());
        out.addProperty("thundering", level.isThundering());
        return out;
    }

    public static JsonObject effects(ServerPlayer player) {
        JsonObject out = new JsonObject();
        Collection<MobEffectInstance> active = player.getActiveEffects();
        JsonArray entries = new JsonArray();
        int count = 0;
        for (MobEffectInstance effect : active) {
            if (count >= MAX_EFFECTS) break;
            JsonObject entry = new JsonObject();
            entry.addProperty("id", effectId(effect));
            entry.addProperty("amplifier", effect.getAmplifier());
            entry.addProperty("duration", effect.getDuration());
            entry.addProperty("ambient", effect.isAmbient());
            entry.addProperty("visible", effect.isVisible());
            entries.add(entry);
            count += 1;
        }
        out.addProperty("count", active.size());
        out.add("entries", entries);
        return out;
    }

    /** Hand, off-hand and the four armor slots, plus the selected hotbar slot. */
    public static JsonObject heldItems(ServerPlayer player) {
        Inventory inventory = player.getInventory();
        JsonObject out = new JsonObject();
        out.add("main_hand", item(inventory.getSelected(), inventory.selected));
        out.add("off_hand", item(inventory.offhand.get(0), Inventory.SLOT_OFFHAND));
        out.add("helmet", item(inventory.armor.get(3), 39));
        out.add("chestplate", item(inventory.armor.get(2), 38));
        out.add("leggings", item(inventory.armor.get(1), 37));
        out.add("boots", item(inventory.armor.get(0), 36));
        out.addProperty("selected_slot", inventory.selected);
        return out;
    }

    // ---------------------------------------------------------------------
    // Inventory
    // ---------------------------------------------------------------------

    /** Slot views in the recorder's canonical order: hotbar 0-8, main 9-35, armor 36-39, offhand 40. */
    public static List<RecordInventory.ItemView> inventoryViews(ServerPlayer player) {
        Inventory inventory = player.getInventory();
        List<RecordInventory.ItemView> views = new ArrayList<>(41);
        for (int slot = 0; slot < 36; slot++) views.add(view(inventory.items.get(slot)));
        // Armor is stored boots..helmet in the Inventory list; the wire order is
        // helmet, chest, legs, boots so slot 36 is the helmet, matching vanilla ids.
        views.add(view(inventory.armor.get(3)));
        views.add(view(inventory.armor.get(2)));
        views.add(view(inventory.armor.get(1)));
        views.add(view(inventory.armor.get(0)));
        views.add(view(inventory.offhand.get(0)));
        return views;
    }

    public static JsonObject inventorySnapshot(ServerPlayer player, String cause) {
        Inventory inventory = player.getInventory();
        List<RecordInventory.ItemView> views = inventoryViews(player);
        JsonObject out = new JsonObject();
        JsonArray slots = new JsonArray();
        int empty = 0;
        for (int slot = 0; slot < 36; slot++) {
            ItemStack stack = inventory.items.get(slot);
            if (stack.isEmpty()) {
                empty += 1;
                continue;
            }
            slots.add(item(stack, slot));
        }
        JsonArray armor = new JsonArray();
        int[] armorIds = {39, 38, 37, 36};
        for (int index = 0; index < 4; index++) {
            ItemStack stack = inventory.armor.get(3 - index);
            if (stack.isEmpty()) continue;
            armor.add(item(stack, armorIds[index]));
        }
        JsonArray offhand = new JsonArray();
        if (!inventory.offhand.get(0).isEmpty()) offhand.add(item(inventory.offhand.get(0), Inventory.SLOT_OFFHAND));
        out.add("slots", slots);
        out.add("armor", armor);
        out.add("off_hand", offhand);
        out.addProperty("selected", inventory.selected);
        out.addProperty("empty_slots", empty);
        out.addProperty("hash", RecordInventory.fingerprint(views));
        if (cause != null) out.addProperty("cause", cause);
        return out;
    }

    public static JsonObject inventoryDelta(RecordInventory.Delta delta, String cause) {
        JsonObject out = new JsonObject();
        JsonObject nested = new JsonObject();
        nested.addProperty("kind", delta.kind());
        nested.addProperty("slot", delta.slot());
        if (delta.before() != null) nested.add("before", viewJson(delta.before()));
        if (delta.after() != null) nested.add("after", viewJson(delta.after()));
        if (cause != null) nested.addProperty("cause", cause);
        out.add("delta", nested);
        return out;
    }

    public static JsonArray deltaArray(List<RecordInventory.Delta> deltas) {
        JsonArray array = new JsonArray();
        for (RecordInventory.Delta delta : deltas) {
            JsonObject entry = new JsonObject();
            entry.addProperty("kind", delta.kind());
            entry.addProperty("slot", delta.slot());
            if (delta.before() != null) entry.add("before", viewJson(delta.before()));
            if (delta.after() != null) entry.add("after", viewJson(delta.after()));
            array.add(entry);
        }
        return array;
    }

    public static JsonObject containerSnapshot(ServerPlayer player, net.minecraft.world.inventory.AbstractContainerMenu menu,
            String phase) {
        JsonObject out = new JsonObject();
        out.addProperty("menu_type", menuTypeId(menu));
        out.addProperty("container_id", menu.containerId);
        out.addProperty("size", menu.slots.size());
        JsonArray items = new JsonArray();
        for (int index = 0; index < menu.slots.size() && index < 128; index++) {
            net.minecraft.world.inventory.Slot slot = menu.slots.get(index);
            ItemStack stack = slot.getItem();
            if (stack.isEmpty()) continue;
            JsonObject entry = item(stack, slot.getContainerSlot());
            entry.addProperty("menu_slot", index);
            items.add(entry);
        }
        out.add("items", items);
        out.addProperty("phase", phase);
        return out;
    }

    // ---------------------------------------------------------------------
    // World
    // ---------------------------------------------------------------------

    /** Nearby entities sorted by distance, capped, with hostility and targeting. */
    public static JsonObject entitySnapshot(ServerPlayer player, double radius, int tick) {
        ServerLevel level = player.serverLevel();
        AABB range = player.getBoundingBox().inflate(radius);
        List<Entity> nearby = new ArrayList<>(level.getEntities(player, range, candidate -> candidate != player));
        nearby.sort(Comparator.comparingDouble(entity -> entity.distanceToSqr(player)));
        JsonArray entities = new JsonArray();
        JsonArray projectiles = new JsonArray();
        JsonArray drops = new JsonArray();
        int count = 0;
        int projectileCount = 0;
        for (Entity entity : nearby) {
            if (entity instanceof ItemEntity drop) {
                if (drops.size() < MAX_DROPS) drops.add(dropEntry(drop, player));
                continue;
            }
            if (entity instanceof Projectile projectile) {
                if (projectileCount < MAX_PROJECTILES) {
                    projectiles.add(projectileEntry(projectile, player, tick));
                    projectileCount += 1;
                }
                continue;
            }
            if (count >= MAX_ENTITIES) continue;
            entities.add(entityEntry(entity, player, tick));
            count += 1;
        }
        JsonObject out = new JsonObject();
        out.addProperty("radius", radius);
        out.addProperty("total", nearby.size());
        out.add("entities", entities);
        out.add("projectiles", projectiles);
        out.add("drops", drops);
        out.addProperty("tick", tick);
        return out;
    }

    private static JsonObject entityEntry(Entity entity, ServerPlayer player, int tick) {
        JsonObject entry = new JsonObject();
        entry.addProperty("id", entity.getId());
        entry.addProperty("uuid", entity.getUUID().toString());
        entry.addProperty("type", entityTypeId(entity));
        if (entity.hasCustomName()) entry.addProperty("name", trim(entity.getCustomName().getString()));
        entry.add("pos", vec(entity.getX(), entity.getY(), entity.getZ()));
        Vec3 velocity = entity.getDeltaMovement();
        entry.add("velocity", vec(velocity.x, velocity.y, velocity.z));
        entry.addProperty("distance", round(Math.sqrt(entity.distanceToSqr(player))));
        entry.addProperty("hostile", entity instanceof Enemy);
        entry.addProperty("on_fire", entity.getRemainingFireTicks() > 0);
        entry.addProperty("is_baby", entity instanceof LivingEntity living && living.isBaby());
        if (entity instanceof LivingEntity living) {
            entry.addProperty("health", round(living.getHealth()));
            LivingEntity target = living instanceof Mob mob ? mob.getTarget() : null;
            boolean targetingPlayer = target != null && target.getUUID().equals(player.getUUID());
            entry.addProperty("targeting_player", targetingPlayer);
            boolean chasing = targetingPlayer && velocity.dot(new Vec3(
                    player.getX() - entity.getX(), 0.0D, player.getZ() - entity.getZ())) > 0.0D;
            entry.addProperty("chasing", chasing);
            if (living instanceof NeutralMob neutral) {
                entry.addProperty("angry", neutral.isAngry());
            }
        }
        entry.addProperty("tick", tick);
        return entry;
    }

    private static JsonObject dropEntry(ItemEntity drop, ServerPlayer player) {
        ItemStack stack = drop.getItem();
        JsonObject entry = new JsonObject();
        entry.addProperty("id", drop.getId());
        entry.addProperty("uuid", drop.getUUID().toString());
        entry.addProperty("type", entityTypeId(drop));
        entry.add("pos", vec(drop.getX(), drop.getY(), drop.getZ()));
        entry.addProperty("distance", round(Math.sqrt(drop.distanceToSqr(player))));
        entry.addProperty("item_id", itemId(stack));
        entry.addProperty("item_count", stack.getCount());
        entry.addProperty("age_ticks", drop.getAge());
        return entry;
    }

    private static JsonObject projectileEntry(Projectile projectile, ServerPlayer player, int tick) {
        JsonObject entry = new JsonObject();
        entry.addProperty("id", projectile.getId());
        entry.addProperty("uuid", projectile.getUUID().toString());
        entry.addProperty("type", entityTypeId(projectile));
        entry.add("pos", vec(projectile.getX(), projectile.getY(), projectile.getZ()));
        Vec3 velocity = projectile.getDeltaMovement();
        entry.add("velocity", vec(velocity.x, velocity.y, velocity.z));
        entry.addProperty("distance", round(Math.sqrt(projectile.distanceToSqr(player))));
        Entity owner = projectile.getOwner();
        if (owner != null) entry.addProperty("projectile_owner", entityTypeId(owner));
        entry.addProperty("on_fire", projectile.getRemainingFireTicks() > 0);
        entry.addProperty("tick", tick);
        return entry;
    }

    // ---------------------------------------------------------------------
    // Item stack helpers
    // ---------------------------------------------------------------------

    public static JsonObject item(ItemStack stack, int slot) {
        JsonObject entry = new JsonObject();
        if (stack == null || stack.isEmpty()) {
            entry.addProperty("id", "");
            entry.addProperty("count", 0);
            return entry;
        }
        entry.addProperty("id", itemId(stack));
        entry.addProperty("count", stack.getCount());
        if (stack.isDamageableItem()) {
            entry.addProperty("damage", stack.getDamageValue());
            entry.addProperty("max_damage", stack.getMaxDamage());
        }
        JsonArray enchantments = enchantments(stack);
        if (!enchantments.isEmpty()) entry.add("enchantments", enchantments);
        var customName = stack.get(DataComponents.CUSTOM_NAME);
        if (customName != null) entry.addProperty("custom_name", trim(customName.getString()));
        entry.addProperty("slot", slot);
        return entry;
    }

    private static JsonArray enchantments(ItemStack stack) {
        JsonArray array = new JsonArray();
        ItemEnchantments enchantments = stack.getEnchantments();
        if (enchantments == null || enchantments.isEmpty()) return array;
        int count = 0;
        for (var entry : enchantments.entrySet()) {
            if (count >= MAX_ENCHANTMENTS) break;
            ResourceLocationKey key = enchantmentKey(entry.getKey());
            if (key == null) continue;
            array.add(key.id + ":" + entry.getIntValue());
            count += 1;
        }
        return array;
    }

    private record ResourceLocationKey(String id) {}

    private static ResourceLocationKey enchantmentKey(Holder<net.minecraft.world.item.enchantment.Enchantment> holder) {
        return holder.unwrapKey().map(key -> new ResourceLocationKey(key.location().toString())).orElse(null);
    }

    private static RecordInventory.ItemView view(ItemStack stack) {
        if (stack == null || stack.isEmpty()) {
            return new RecordInventory.ItemView("", 0, 0, 0, "", "");
        }
        StringBuilder enchants = new StringBuilder();
        ItemEnchantments enchantments = stack.getEnchantments();
        if (enchantments != null && !enchantments.isEmpty()) {
            int count = 0;
            for (var entry : enchantments.entrySet()) {
                if (count >= MAX_ENCHANTMENTS) break;
                ResourceLocationKey key = enchantmentKey(entry.getKey());
                if (key == null) continue;
                enchants.append(key.id).append(':').append(entry.getIntValue()).append(',');
                count += 1;
            }
        }
        var customName = stack.get(DataComponents.CUSTOM_NAME);
        return new RecordInventory.ItemView(
                itemId(stack),
                stack.getCount(),
                stack.isDamageableItem() ? stack.getDamageValue() : 0,
                stack.isDamageableItem() ? stack.getMaxDamage() : 0,
                enchants.toString(),
                customName == null ? "" : trim(customName.getString()));
    }

    private static JsonObject viewJson(RecordInventory.ItemView view) {
        JsonObject entry = new JsonObject();
        entry.addProperty("id", view.id());
        entry.addProperty("count", view.count());
        return entry;
    }

    // ---------------------------------------------------------------------
    // Small helpers
    // ---------------------------------------------------------------------

    public static JsonObject vec(double x, double y, double z) {
        JsonObject out = new JsonObject();
        out.addProperty("x", round(x));
        out.addProperty("y", round(y));
        out.addProperty("z", round(z));
        return out;
    }

    public static JsonObject blockPos(BlockPos pos) {
        JsonObject out = new JsonObject();
        out.addProperty("x", pos.getX());
        out.addProperty("y", pos.getY());
        out.addProperty("z", pos.getZ());
        return out;
    }

    public static String blockId(BlockState state) {
        if (state == null) return "minecraft:air";
        return BuiltInRegistries.BLOCK.getKey(state.getBlock()).toString();
    }

    public static String itemId(ItemStack stack) {
        if (stack == null || stack.isEmpty()) return "";
        return BuiltInRegistries.ITEM.getKey(stack.getItem()).toString();
    }

    public static String entityTypeId(Entity entity) {
        return BuiltInRegistries.ENTITY_TYPE.getKey(entity.getType()).toString();
    }

    public static String biomeId(ServerLevel level, BlockPos pos) {
        Holder<net.minecraft.world.level.biome.Biome> biome = level.getBiome(pos);
        return biome.unwrapKey().map(key -> key.location().toString()).orElse("unknown");
    }

    public static String effectId(MobEffectInstance effect) {
        return effect.getEffect().unwrapKey().map(key -> key.location().toString()).orElse("unknown");
    }

    public static String menuTypeId(net.minecraft.world.inventory.AbstractContainerMenu menu) {
        return BuiltInRegistries.MENU.getKey(menu.getType()) == null ? "unknown"
                : BuiltInRegistries.MENU.getKey(menu.getType()).toString();
    }

    public static String deathCause(net.minecraft.world.damagesource.DamageSource source) {
        return source == null ? "unknown" : source.getMsgId();
    }

    public static String damageEntityLabel(Entity entity) {
        if (entity == null) return "";
        if (entity instanceof ServerPlayer player) return player.getGameProfile().getName();
        return entityTypeId(entity);
    }

    public static String trim(String value) {
        if (value == null) return "";
        String stripped = value.strip();
        return stripped.length() > MAX_NAME_CHARS ? stripped.substring(0, MAX_NAME_CHARS) : stripped;
    }

    public static double round(double value) {
        if (!Double.isFinite(value)) return 0.0D;
        return Math.round(value * 10_000.0D) / 10_000.0D;
    }

    /** Role label for a player: the Agent name is authoritative on the server. */
    public static String roleOf(ServerPlayer player, Predicate<String> isAgent) {
        return isAgent != null && isAgent.test(player.getGameProfile().getName()) ? "agent" : "human";
    }

    /** Stable-ish world identity: level name + seed. */
    public static JsonObject worldIdentity(net.minecraft.server.MinecraftServer server) {
        JsonObject out = new JsonObject();
        String name = "unknown";
        try {
            name = server.getWorldData().getLevelName();
        } catch (RuntimeException ignored) {
            // A dedicated server without level data still gets a usable id.
        }
        long seed = 0L;
        try {
            seed = server.overworld().getSeed();
        } catch (RuntimeException ignored) {
            // Absent worlds must not break session start.
        }
        out.addProperty("name", name);
        out.addProperty("seed", seed);
        out.addProperty("id", Integer.toHexString((name + ":" + seed).hashCode()));
        out.addProperty("hardcore", server.getWorldData().isHardcore());
        out.addProperty("difficulty", server.getWorldData().getDifficulty().getKey());
        out.addProperty("tick", server.getTickCount());
        return out;
    }

    /** Source label for a whole session from the set of players that produced records. */
    public static String sessionSource(boolean sawHuman, boolean sawAgent) {
        if (sawHuman && sawAgent) return "mixed";
        if (sawAgent) return "agent";
        return "human";
    }

    /** Light-weight memo slot for future per-tick caching; kept small on purpose. */
    public static Map<Integer, Integer> emptyMemo() {
        return new HashMap<>(0);
    }
}
