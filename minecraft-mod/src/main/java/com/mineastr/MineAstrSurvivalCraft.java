package com.mineastr;

import com.google.gson.JsonNull;
import com.google.gson.JsonObject;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Comparator;
import java.util.List;
import java.util.Objects;
import java.util.Set;
import java.util.function.Predicate;
import java.util.stream.Stream;
import net.minecraft.core.BlockPos;
import net.minecraft.core.Direction;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.server.level.ServerLevel;
import net.minecraft.server.level.ServerPlayer;
import net.minecraft.world.entity.player.Inventory;
import net.minecraft.world.entity.player.Player;
import net.minecraft.world.item.ItemStack;
import net.minecraft.world.item.Items;
import net.minecraft.world.item.crafting.CraftingInput;
import net.minecraft.world.item.crafting.CraftingRecipe;
import net.minecraft.world.item.crafting.Ingredient;
import net.minecraft.world.item.crafting.RecipeHolder;
import net.minecraft.world.item.crafting.RecipeSerializer;
import net.minecraft.world.item.crafting.RecipeType;
import net.minecraft.world.item.crafting.ShapedRecipe;
import net.minecraft.world.item.crafting.ShapelessRecipe;
import net.minecraft.world.item.crafting.SingleRecipeInput;
import net.minecraft.world.item.crafting.SmeltingRecipe;
import net.minecraft.world.level.ClipContext;
import net.minecraft.world.level.GameRules;
import net.minecraft.world.level.GameType;
import net.minecraft.world.level.block.Blocks;
import net.minecraft.world.phys.HitResult;
import net.minecraft.world.phys.Vec3;

/** Bounded, server-thread crafting for the degraded inventory path. */
final class MineAstrSurvivalCraft {
    private static final int MAX_CRAFTS = 16;
    private static final int TABLE_SEARCH_RADIUS = 5;

    private MineAstrSurvivalCraft() {
    }

    static JsonObject craft(ServerPlayer player, JsonObject args) {
        // Callers with configured regions must supply their server-side table policy.
        return craft(player, args, pos -> !MineAstrConfig.AGENT_FORBIDDEN_REGIONS.get().isEmpty());
    }

    /** The predicate returns true for a forbidden table in the player's current dimension. */
    static JsonObject craft(ServerPlayer player, JsonObject args, Predicate<BlockPos> isForbiddenTable) {
        ServerLevel level = player.serverLevel();
        if (!level.getServer().isSameThread() || !player.isAlive() || player.isSleeping()
                || player.gameMode.getGameModeForPlayer() != GameType.SURVIVAL) {
            throw new IllegalStateException("只能在服务端线程为处于生存模式的活跃玩家合成");
        }
        Objects.requireNonNull(isForbiddenTable);
        var item = args == null ? null : args.get("item_id");
        var id = vanillaItemId(item != null && item.isJsonPrimitive() && item.getAsJsonPrimitive().isString()
                ? item.getAsString() : null);
        if (id == null) throw new IllegalArgumentException("合成目标必须是已注册的原版物品 ID");
        // Like Mineflayer, count counts recipe executions, not individual output items.
        int count = args.has("count") ? MineAstrSurvival.number(args, "count", 1, MAX_CRAFTS) : 1;
        var recipes = craftingRecipes(level, id)
                .sorted(Comparator.<RecipeHolder<CraftingRecipe>, Boolean>comparing(
                        holder -> !holder.value().canCraftInDimensions(2, 2)).thenComparing(RecipeHolder::id))
                .toList();
        if (recipes.isEmpty()) throw new IllegalStateException("没有启用的原版合成配方：" + id);

        boolean limited = level.getGameRules().getBoolean(GameRules.RULE_LIMITED_CRAFTING);
        boolean searchedForTable = false;
        boolean missingTable = false;
        BlockPos table = null;
        for (var holder : recipes) {
            if (limited && !player.getRecipeBook().contains(holder)) continue;
            boolean needsTable = !holder.value().canCraftInDimensions(2, 2);
            var simulation = simulate(player.getInventory(), level, holder.value(), id, count);
            if (simulation == null) continue;
            if (needsTable) {
                if (!searchedForTable) {
                    table = findTable(player, isForbiddenTable);
                    searchedForTable = true;
                }
                if (table == null) {
                    missingTable = true;
                    continue;
                }
            }
            commit(player, simulation.items());
            JsonObject result = new JsonObject();
            result.addProperty("operation", "craft");
            result.addProperty("authority", "minecraft_server");
            result.addProperty("item_id", id.toString());
            result.addProperty("recipe_id", holder.id().toString());
            result.addProperty("count", count);
            result.addProperty("crafted_count", simulation.craftedCount());
            result.add("crafting_table", needsTable ? position(table) : JsonNull.INSTANCE);
            return result;
        }
        if (missingTable) throw new IllegalStateException("配方需要附近可见、可交互且不在禁区内的工作台");
        throw new IllegalStateException("没有可用配方，或背包材料或空间不足：" + id);
    }

    /** Looks up a craft result without requiring inventory, a recipe-book unlock, or a table. */
    static boolean hasRecipe(ServerPlayer player, String id) {
        var itemId = vanillaItemId(id);
        return itemId != null && craftingRecipes(player.serverLevel(), itemId).findAny().isPresent();
    }

    /** Looks up whether a stock, active ordinary-furnace recipe accepts this item. */
    static boolean hasSmeltingRecipe(ServerPlayer player, String id) {
        var itemId = vanillaItemId(id);
        if (itemId == null) return false;
        ServerLevel level = player.serverLevel();
        var input = new SingleRecipeInput(new ItemStack(BuiltInRegistries.ITEM.get(itemId)));
        if (!isVanillaEnabled(level, input.item())) return false;
        return level.getRecipeManager().getAllRecipesFor(RecipeType.SMELTING).stream().anyMatch(holder -> {
            var recipe = holder.value();
            return recipe.getClass() == SmeltingRecipe.class && recipe.getSerializer() == RecipeSerializer.SMELTING_RECIPE
                    && !recipe.isSpecial() && hasVanillaDefinition(level, holder.id())
                    && recipe.getIngredients().stream().noneMatch(Ingredient::isCustom) && recipe.matches(input, level)
                    && isVanillaEnabled(level, recipe.getResultItem(level.registryAccess()));
        });
    }

    private static Stream<RecipeHolder<CraftingRecipe>> craftingRecipes(ServerLevel level, ResourceLocation resultId) {
        // RecipeManager has already decoded the 1.21.1 JSON, including the shaped grid and tag ingredients.
        return level.getRecipeManager().getAllRecipesFor(RecipeType.CRAFTING).stream()
                .filter(holder -> rejection(level, holder, resultId) == null);
    }

    /** Returns the first reason a candidate vanilla recipe was rejected, or null when it is usable. */
    private static String rejection(ServerLevel level, RecipeHolder<CraftingRecipe> holder, ResourceLocation resultId) {
        CraftingRecipe recipe = holder.value();
        boolean stockType = (recipe.getClass() == ShapedRecipe.class && recipe.getSerializer() == RecipeSerializer.SHAPED_RECIPE)
                || (recipe.getClass() == ShapelessRecipe.class && recipe.getSerializer() == RecipeSerializer.SHAPELESS_RECIPE);
        if (!stockType) return "type:" + recipe.getClass().getSimpleName();
        if (recipe.isSpecial()) return "special";
        if (!recipe.canCraftInDimensions(3, 3)) return "too_large";
        ItemStack result = recipe.getResultItem(level.registryAccess());
        if (!isVanillaEnabled(level, result)) return "result_disabled";
        if (!resultId.equals(BuiltInRegistries.ITEM.getKey(result.getItem()))) return "other_result";
        if (!hasVanillaDefinition(level, holder.id())) {
            var resource = level.getServer().getResourceManager()
                    .getResource(holder.id().withPrefix("recipe/").withSuffix(".json"));
            return "not_vanilla_resource:" + holder.id()
                    + ":" + (resource.isPresent() ? resource.get().sourcePackId() : "missing");
        }
        if (recipe.getIngredients().stream().anyMatch(ingredient -> !isStockIngredient(level, ingredient))) return "custom_ingredient";
        if (recipe.isIncomplete()) return "incomplete";
        return null;
    }

    /** Read-only diagnostics for one craft target; used by the operator-only validation query. */
    static JsonObject diagnose(ServerLevel level, String id) {
        var result = new JsonObject();
        var itemId = vanillaItemId(id);
        if (itemId == null) {
            result.addProperty("error", "unknown_item");
            return result;
        }
        var rejected = new com.google.gson.JsonArray();
        int total = 0;
        for (var holder : level.getRecipeManager().getAllRecipesFor(RecipeType.CRAFTING)) {
            if (!holder.value().getResultItem(level.registryAccess()).is(BuiltInRegistries.ITEM.get(itemId))) continue;
            total++;
            String reason = rejection(level, holder, itemId);
            if (reason == null) {
                result.addProperty("usable", holder.id().toString());
                break;
            }
            var entry = new JsonObject();
            entry.addProperty("id", holder.id().toString());
            entry.addProperty("reason", reason);
            rejected.add(entry);
        }
        result.addProperty("candidates", total);
        result.add("rejected", rejected);
        return result;
    }

    private static final Set<String> TRUSTED_RECIPE_PACKS = Set.of("vanilla", "mod/neoforge");

    /** A compound (multi-option) ingredient is fine as long as every expanded option is a stock vanilla item. */
    private static boolean isStockIngredient(ServerLevel level, Ingredient ingredient) {
        if (!ingredient.isCustom()) return true;
        return ingredient.getItems().length > 0
                && Arrays.stream(ingredient.getItems()).allMatch(stack -> isVanillaEnabled(level, stack));
    }

    private static boolean hasVanillaDefinition(ServerLevel level, ResourceLocation id) {
        // NeoForge re-publishes some vanilla recipes with tag ingredients for mod compatibility,
        // so the effective definition may come from its built-in pack. Requiring that a vanilla
        // definition also exists still rejects an unrelated data pack that invents the same id.
        var path = id.withPrefix("recipe/").withSuffix(".json");
        var manager = level.getServer().getResourceManager();
        if (manager.getResource(path).isEmpty()) return false;
        var effective = manager.getResourceStack(path);
        return effective.stream().anyMatch(resource -> resource.sourcePackId().equals("vanilla"))
                && TRUSTED_RECIPE_PACKS.contains(manager.getResource(path).get().sourcePackId());
    }

    private static ResourceLocation vanillaItemId(String id) {
        if (id == null || id.isEmpty() || id.length() > 128) return null;
        ResourceLocation key = ResourceLocation.tryParse(id);
        return key != null && key.getNamespace().equals("minecraft") && BuiltInRegistries.ITEM.containsKey(key)
                && BuiltInRegistries.ITEM.get(key) != Items.AIR ? key : null;
    }

    private static boolean isVanillaEnabled(ServerLevel level, ItemStack stack) {
        return !stack.isEmpty() && stack.isItemEnabled(level.enabledFeatures())
                && BuiltInRegistries.ITEM.getKey(stack.getItem()).getNamespace().equals("minecraft");
    }

    private static Simulation simulate(Inventory inventory, ServerLevel level, CraftingRecipe recipe,
                                       ResourceLocation id, int repetitions) {
        List<Ingredient> ingredients = recipe.getIngredients();
        int size = ingredients.size();
        if (size < 1 || size > 9) return null;
        int width = Math.min(recipe.canCraftInDimensions(2, 2) ? 2 : 3, size);
        int height = (size + width - 1) / width;
        if (recipe instanceof ShapedRecipe shaped) {
            width = shaped.getWidth();
            height = shaped.getHeight();
            if (width * height != size) return null;
        }

        var original = inventory.items;
        List<Integer> sources = new ArrayList<>();
        int[] spare = new int[original.size()];
        for (int slot = 0; slot < original.size(); slot++) {
            ItemStack stack = original.get(slot);
            if (!isVanillaEnabled(level, stack)) continue;
            spare[slot] = stack.getCount();
            sources.add(slot);
        }
        // Prefer to empty small stacks, leaving room for outputs and remainders.
        sources.sort(Comparator.comparingInt(slot -> spare[slot]));
        int[][] eligible = new int[size][];
        boolean[] occupied = new boolean[size];
        for (int i = 0; i < size; i++) {
            Ingredient ingredient = ingredients.get(i);
            if (ingredient.isEmpty()) continue;
            occupied[i] = true;
            eligible[i] = sources.stream().filter(slot -> ingredient.test(original.get(slot)))
                    .mapToInt(Integer::intValue).toArray();
        }
        // Match every occupied grid slot in the entire batch against the original inventory.
        // Augmenting paths can move a broad tag match to make room for a narrower ingredient.
        int[] assigned = new int[size * repetitions];
        Arrays.fill(assigned, -1);
        for (int demand = 0; demand < assigned.length; demand++) {
            if (occupied[demand % size] && !claim(demand, eligible, spare, assigned, new boolean[spare.length])) {
                return null;
            }
        }

        List<ItemStack> items = new ArrayList<>(original.size());
        original.forEach(stack -> items.add(stack.copy()));
        List<ItemStack> additions = new ArrayList<>();
        int craftedCount = 0;
        for (int repeat = 0; repeat < repetitions; repeat++) {
            List<ItemStack> grid = new ArrayList<>(width * height);
            for (int i = 0; i < width * height; i++) {
                int slot = i < size ? assigned[repeat * size + i] : -1;
                grid.add(slot < 0 ? ItemStack.EMPTY : original.get(slot).copyWithCount(1));
                if (slot >= 0) items.get(slot).shrink(1);
            }
            var input = CraftingInput.of(width, height, grid);
            if (input.isEmpty() || !recipe.matches(input, level)) return null;
            ItemStack output = recipe.assemble(input, level.registryAccess());
            if (!isVanillaEnabled(level, output) || output.getCount() > output.getMaxStackSize()
                    || !id.equals(BuiltInRegistries.ITEM.getKey(output.getItem()))) return null;
            craftedCount += output.getCount();
            additions.add(output);
            for (ItemStack remainder : recipe.getRemainingItems(input)) {
                if (remainder.isEmpty()) continue;
                if (!isVanillaEnabled(level, remainder) || remainder.getCount() > remainder.getMaxStackSize()) return null;
                additions.add(remainder);
            }
        }
        for (ItemStack stack : additions) {
            if (!insert(inventory, items, stack)) return null;
        }
        return new Simulation(items, craftedCount);
    }

    private static boolean claim(int demand, int[][] eligible, int[] spare, int[] assigned, boolean[] visited) {
        for (int slot : eligible[demand % eligible.length]) {
            if (visited[slot]) continue;
            visited[slot] = true;
            if (spare[slot] > 0) {
                spare[slot]--;
                assigned[demand] = slot;
                return true;
            }
            for (int other = 0; other < assigned.length; other++) {
                if (assigned[other] == slot && claim(other, eligible, spare, assigned, visited)) {
                    assigned[demand] = slot;
                    return true;
                }
            }
        }
        return false;
    }

    private static boolean insert(Inventory inventory, List<ItemStack> items, ItemStack addition) {
        int left = addition.getCount();
        int limit = inventory.getMaxStackSize(addition);
        for (ItemStack existing : items) {
            if (existing.isEmpty() || !ItemStack.isSameItemSameComponents(existing, addition)) continue;
            int move = Math.min(left, Math.max(0, limit - existing.getCount()));
            existing.grow(move);
            left -= move;
            if (left == 0) return true;
        }
        for (int slot = 0; slot < items.size() && left > 0; slot++) {
            if (!items.get(slot).isEmpty()) continue;
            int move = Math.min(left, limit);
            items.set(slot, addition.copyWithCount(move));
            left -= move;
        }
        return left == 0;
    }

    private static void commit(ServerPlayer player, List<ItemStack> items) {
        Inventory inventory = player.getInventory();
        for (int slot = 0; slot < items.size(); slot++) {
            ItemStack after = items.get(slot);
            if (!ItemStack.matches(inventory.items.get(slot), after)) {
                inventory.items.set(slot, after.isEmpty() ? ItemStack.EMPTY : after);
            }
        }
        inventory.setChanged();
        player.inventoryMenu.broadcastChanges();
        if (player.containerMenu != player.inventoryMenu) player.containerMenu.broadcastChanges();
    }

    private static BlockPos findTable(ServerPlayer player, Predicate<BlockPos> forbidden) {
        ServerLevel level = player.serverLevel();
        Vec3 eyes = player.getEyePosition();
        BlockPos origin = BlockPos.containing(eyes);
        int radius = TABLE_SEARCH_RADIUS;
        double reach = Math.min(Player.DEFAULT_BLOCK_INTERACTION_RANGE, player.blockInteractionRange());
        if (!(reach > 0)) return null;
        for (BlockPos pos : BlockPos.betweenClosedStream(origin.offset(-radius, -radius, -radius),
                origin.offset(radius, radius, radius))
                .filter(p -> level.hasChunkAt(p) && level.getBlockState(p).is(Blocks.CRAFTING_TABLE))
                .map(BlockPos::immutable)
                .sorted(Comparator.comparingDouble(p -> eyes.distanceToSqr(Vec3.atCenterOf(p))))
                .toList()) {
            if (!player.canInteractWithBlock(pos, 0) || !level.getWorldBorder().isWithinBounds(pos)
                    || !player.mayInteract(level, pos) || forbidden.test(pos)) continue;
            // Require all chunks that a ray could cross to be loaded before clipping.
            if (!level.hasChunksAt(Math.min(origin.getX(), pos.getX()), Math.min(origin.getZ(), pos.getZ()),
                    Math.max(origin.getX(), pos.getX()), Math.max(origin.getZ(), pos.getZ()))) continue;
            Vec3 center = Vec3.atCenterOf(pos);
            if (hitsTable(player, eyes, center, pos, reach)) return pos;
            for (Direction face : Direction.values()) {
                if (hitsTable(player, eyes, center.relative(face, 0.49), pos, reach)) return pos;
            }
        }
        return null;
    }

    private static boolean hitsTable(ServerPlayer player, Vec3 eyes, Vec3 target, BlockPos table, double reach) {
        var hit = player.serverLevel().clip(new ClipContext(eyes, target, ClipContext.Block.OUTLINE,
                ClipContext.Fluid.NONE, player));
        return hit.getType() == HitResult.Type.BLOCK && hit.getBlockPos().equals(table)
                && eyes.distanceToSqr(hit.getLocation()) <= reach * reach;
    }

    private static JsonObject position(BlockPos pos) {
        JsonObject result = new JsonObject();
        result.addProperty("x", pos.getX());
        result.addProperty("y", pos.getY());
        result.addProperty("z", pos.getZ());
        return result;
    }

    private record Simulation(List<ItemStack> items, int craftedCount) {
    }
}
