package com.mineastr;

import com.google.gson.JsonObject;
import net.minecraft.core.BlockPos;
import net.minecraft.core.registries.BuiltInRegistries;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.server.level.ServerPlayer;
import net.minecraft.world.item.Item;
import net.minecraft.world.item.ItemStack;
import net.minecraft.world.item.Items;
import net.minecraft.world.item.crafting.RecipeType;
import net.minecraft.world.item.crafting.SingleRecipeInput;
import net.minecraft.world.level.block.Blocks;
import net.minecraft.world.level.block.entity.FurnaceBlockEntity;

/** One authorized batch in an ordinary furnace. The furnace, not this task, cooks the ore. */
final class MineAstrBaritoneSmelt {
    private final ServerPlayer bot;
    private final FurnaceBlockEntity furnace;
    private final JsonObject args;
    private final String runPrefix;
    private final int count, rawBefore, rawAfter, ingotsBefore, fuelCount;
    private final Item fuel;

    private MineAstrBaritoneSmelt(ServerPlayer bot, FurnaceBlockEntity furnace, JsonObject args, String taskId,
            int count, ItemStack fuel, int fuelCount) {
        this.bot = bot;
        this.furnace = furnace;
        this.args = args.deepCopy();
        this.runPrefix = taskId.substring(0, taskId.lastIndexOf('-') + 1);
        this.count = count;
        this.fuel = fuel.getItem();
        this.fuelCount = fuelCount;
        rawBefore = bot.getInventory().countItem(Items.RAW_IRON);
        ingotsBefore = bot.getInventory().countItem(Items.IRON_INGOT);
        take(bot, new ItemStack(Items.RAW_IRON), count);
        take(bot, fuel, fuelCount);
        rawAfter = bot.getInventory().countItem(Items.RAW_IRON);
        furnace.setItem(0, new ItemStack(Items.RAW_IRON, count));
        furnace.setItem(1, fuel.copyWithCount(fuelCount));
        sync();
    }

    static MineAstrBaritoneSmelt start(ServerPlayer bot, String taskId, BlockPos pos, JsonObject args) {
        int count = MineAstrSurvival.number(args, "input_count", 1, 8);
        if (!"minecraft:raw_iron".equals(args.get("input_item").getAsString()))
            throw new IllegalArgumentException("Baritone 熔炼当前仅支持原版粗铁");
        var level = bot.serverLevel();
        if (!(level.getBlockEntity(pos) instanceof FurnaceBlockEntity furnace)
                || !level.getBlockState(pos).is(Blocks.FURNACE)
                || !furnace.getItem(0).isEmpty() || !furnace.getItem(1).isEmpty() || !furnace.getItem(2).isEmpty())
            throw new IllegalStateException("需要一个空的普通熔炉；不会改动已有的投料或成品");
        var input = new ItemStack(Items.RAW_IRON);
        var recipe = level.getRecipeManager().getRecipeFor(RecipeType.SMELTING, new SingleRecipeInput(input), level);
        if (recipe.isEmpty() || recipe.get().value().getCookingTime() != 200
                || !ItemStack.matches(recipe.get().value().assemble(new SingleRecipeInput(input), level.registryAccess()),
                        new ItemStack(Items.IRON_INGOT)))
            throw new IllegalStateException("粗铁必须使用原版的铁锭产量和熔炼时间");
        var fuel = new ItemStack(args.has("fuel_item")
                ? BuiltInRegistries.ITEM.get(ResourceLocation.parse(args.get("fuel_item").getAsString()))
                : availableCoal(bot));
        int fuelCount = fuelItems(count, fuel.is(Items.COAL) || fuel.is(Items.CHARCOAL));
        if (fuel.isEmpty() || !furnace.canPlaceItem(1, fuel)
                || stock(bot, input) < count || stock(bot, fuel) < fuelCount)
            throw new IllegalStateException("没有足量、可用于该原版熔炉的粗铁或燃料");
        return new MineAstrBaritoneSmelt(bot, furnace, args, taskId, count, fuel, fuelCount);
    }

    static int fuelItems(int count, boolean coal) {
        // Coal burns 1600 ticks; planks burn 300 ticks. One raw iron takes 200 ticks.
        return coal ? 1 : Math.ceilDiv(count * 200, 300);
    }

    private static Item availableCoal(ServerPlayer bot) {
        return stock(bot, new ItemStack(Items.COAL)) > 0 ? Items.COAL : Items.CHARCOAL;
    }

    private static int stock(ServerPlayer bot, ItemStack item) {
        return bot.getInventory().items.stream().filter(s -> ItemStack.isSameItemSameComponents(item, s))
                .mapToInt(ItemStack::getCount).sum();
    }

    private static void take(ServerPlayer bot, ItemStack item, int count) {
        for (var stack : bot.getInventory().items) {
            if (!ItemStack.isSameItemSameComponents(item, stack)) continue;
            int moved = Math.min(count, stack.getCount());
            stack.shrink(moved);
            count -= moved;
            if (count == 0) return;
        }
        throw new IllegalStateException("投料前核验的库存已变化");
    }

    boolean sameRun(ServerPlayer player, String taskId) { return bot == player && taskId.startsWith(runPrefix); }
    boolean sameBatch(ServerPlayer player, String taskId, JsonObject requested) {
        return sameRun(player, taskId) && args.equals(requested);
    }
    BlockPos position() { return furnace.getBlockPos(); }
    String dimension() { return args.get("dimension").getAsString(); }
    JsonObject args() { return args.deepCopy(); }

    boolean intact() {
        var level = bot.serverLevel();
        var pos = position();
        if (!dimension().equals(level.dimension().location().toString()) || !level.hasChunkAt(pos)
                || level.getBlockEntity(pos) != furnace || !level.getBlockState(pos).is(Blocks.FURNACE)) return false;
        ItemStack input = furnace.getItem(0), output = furnace.getItem(2), remainingFuel = furnace.getItem(1);
        return (input.isEmpty() || ItemStack.isSameItemSameComponents(input, new ItemStack(Items.RAW_IRON)))
                && (output.isEmpty() || ItemStack.isSameItemSameComponents(output, new ItemStack(Items.IRON_INGOT)))
                && (remainingFuel.isEmpty() || ItemStack.isSameItemSameComponents(remainingFuel, new ItemStack(fuel))
                        && remainingFuel.getCount() <= fuelCount)
                && input.getCount() + output.getCount() == count;
    }

    boolean collectWhenReady() {
        var output = furnace.getItem(2);
        if (output.getCount() != count) return false;
        // Return fuel still in the slot, e.g. when residual heat from this
        // furnace cooked part of the batch. Never leave it in a future batch.
        var remainingFuel = furnace.getItem(1);
        int freeSlots = 0;
        int ingotRoom = 0, fuelRoom = 0;
        for (var stack : bot.getInventory().items) {
            if (stack.isEmpty()) freeSlots++;
            else if (ItemStack.isSameItemSameComponents(stack, output)) ingotRoom += stack.getMaxStackSize() - stack.getCount();
            else if (!remainingFuel.isEmpty() && ItemStack.isSameItemSameComponents(stack, remainingFuel))
                fuelRoom += stack.getMaxStackSize() - stack.getCount();
        }
        int slots = (ingotRoom < count ? 1 : 0) + (fuelRoom < remainingFuel.getCount() ? 1 : 0);
        if (freeSlots < slots) return false;
        transfer(2);
        if (!remainingFuel.isEmpty()) transfer(1);
        sync();
        return true;
    }

    private void transfer(int slot) {
        var moving = furnace.getItem(slot).copy();
        bot.getInventory().add(moving);
        furnace.setItem(slot, moving);
        if (!moving.isEmpty()) throw new IllegalStateException("熔炉取出时背包容量已变化");
    }

    JsonObject receipt(boolean collected, boolean resumable) {
        var result = new JsonObject();
        result.addProperty("operation", "furnace_process");
        result.addProperty("input_count", count);
        result.addProperty("inventory_raw_before", rawBefore);
        result.addProperty("inventory_raw_after_insert", rawAfter);
        result.addProperty("fuel_item", BuiltInRegistries.ITEM.getKey(fuel).toString());
        result.addProperty("fuel_inserted", fuelCount);
        result.addProperty("inventory_ingots_before_insert", ingotsBefore);
        result.addProperty("collected", collected ? count : 0);
        result.addProperty("resumable", resumable);
        if (collected) result.addProperty("inventory_ingots_after", bot.getInventory().countItem(Items.IRON_INGOT));
        return result;
    }

    private void sync() {
        furnace.setChanged();
        bot.getInventory().setChanged();
        bot.inventoryMenu.broadcastChanges();
        bot.containerMenu.broadcastChanges();
    }
}
