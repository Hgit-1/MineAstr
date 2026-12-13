package com.mineastr;

import java.util.Set;

/**
 * Which blocks a survival run is allowed to place, and why.
 *
 * <p>The server used to accept `place_block` only for a crafting table or a
 * furnace ({@link com.mineastr.MineAstrSurvival#placeStation}). That is exactly
 * what made in-game building impossible: every wall, floor and roof cell was
 * rejected before vanilla interaction could be attempted, so the offline build
 * evaluation never had a real counterpart. A build task's target cells are
 * ordinary building blocks, so the allow-list has to cover them - but only
 * them, and never a block that would hand the run a tool, a container of loot
 * or a teleport.
 *
 * <p>The rule is deliberately a table, not a branch per block: a deployment can
 * extend it without touching the dispatch code.
 */
final class MineAstrPlacePolicy {
    private MineAstrPlacePolicy() {}

    /** Stations the iron chain places on purpose, plus the building palette. */
    private static final Set<String> BUILDABLE = Set.of(
            "minecraft:crafting_table", "minecraft:furnace",
            "minecraft:cobblestone", "minecraft:stone", "minecraft:smooth_stone",
            "minecraft:stone_bricks", "minecraft:oak_planks", "minecraft:spruce_planks",
            "minecraft:birch_planks", "minecraft:jungle_planks", "minecraft:acacia_planks",
            "minecraft:dark_oak_planks", "minecraft:mangrove_planks", "minecraft:cherry_planks",
            "minecraft:oak_log", "minecraft:spruce_log", "minecraft:birch_log",
            "minecraft:dirt", "minecraft:coarse_dirt", "minecraft:sand", "minecraft:gravel",
            "minecraft:oak_door", "minecraft:spruce_door", "minecraft:glass",
            "minecraft:glass_pane", "minecraft:oak_slab", "minecraft:spruce_slab",
            "minecraft:cobblestone_slab", "minecraft:cobblestone_stairs",
            "minecraft:oak_stairs", "minecraft:spruce_stairs", "minecraft:torch",
            // Fences close a bridge's rails and a yard's perimeter. Without them
            // the bridge and fence tasks were rejected at the placement gate even
            // when the Bot had crafted the blocks, so the failure looked like a
            // placement bug rather than the missing palette entry it was.
            "minecraft:oak_fence", "minecraft:spruce_fence", "minecraft:birch_fence",
            "minecraft:jungle_fence", "minecraft:acacia_fence", "minecraft:dark_oak_fence",
            "minecraft:mangrove_fence", "minecraft:cherry_fence");

    /**
     * Blocks that must never be placed by the agent, whatever the inventory
     * says: they either grant power (a tool or armour stand's contents), move
     * the Bot (a portal), or destroy the run's evidence (a container it could
     * then "find" items in).
     */
    private static final Set<String> NEVER = Set.of(
            "minecraft:end_portal_frame", "minecraft:nether_portal", "minecraft:end_portal",
            "minecraft:chest", "minecraft:barrel", "minecraft:shulker_box",
            "minecraft:trapped_chest", "minecraft:ender_chest", "minecraft:hopper",
            "minecraft:dispenser", "minecraft:dropper", "minecraft:beacon",
            "minecraft:tnt", "minecraft:respawn_anchor", "minecraft:bed",
            "minecraft:anvil", "minecraft:enchanting_table");

    /** A one-line reason a placement is refused, or null when it is allowed. */
    static String refusal(String itemId) {
        if (itemId == null || itemId.isBlank()) return "放置方块需要背包物品 ID";
        if (!itemId.contains(":")) return "物品 ID 必须带命名空间";
        if (NEVER.contains(itemId)) return "该方块不允许由 Agent 放置：" + itemId;
        if (!BUILDABLE.contains(itemId)) return "该方块不在可放置清单内：" + itemId;
        return null;
    }

    static boolean allowed(String itemId) {
        return refusal(itemId) == null;
    }

    /** True for the two station blocks the iron chain depends on. */
    static boolean isStation(String itemId) {
        return "minecraft:crafting_table".equals(itemId) || "minecraft:furnace".equals(itemId);
    }

    static Set<String> buildable() {
        return BUILDABLE;
    }
}
