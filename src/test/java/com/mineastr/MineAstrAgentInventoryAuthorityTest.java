package com.mineastr;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

import org.junit.jupiter.api.Test;

final class MineAstrAgentInventoryAuthorityTest {
    @Test
    void onlyTheRequestedCropCanBeHarvestedAndReplantingMustKeepTheReserve() {
        assertFalse(MineAstrAgentInventoryAuthority.cropMatches("minecraft:wheat", "minecraft:carrots"));
        assertTrue(MineAstrAgentInventoryAuthority.cropMatches("minecraft:wheat", "minecraft:wheat"));
        assertTrue(MineAstrAgentInventoryAuthority.cropMatches("", "minecraft:carrots"));
        assertFalse(MineAstrAgentInventoryAuthority.canSpendSeed(7, 8));
        assertFalse(MineAstrAgentInventoryAuthority.canSpendSeed(8, 8));
        assertTrue(MineAstrAgentInventoryAuthority.canSpendSeed(9, 8));
    }

    @Test
    void compactFarmRequestKeepsCropReserveAndScopeWithinTheCommandBudget() {
        var wire = com.google.gson.JsonParser.parseString("""
                ["auth-1U7io0cLzNXlu_1e","fh",-29999999,319,29999999,0,"wheat",2304,0,"b8f5f279fea0"]
                """).getAsJsonArray();
        var operation = MineAstrAgentManager.decodeCompactAuthorityOperation(wire);
        var args = operation.getAsJsonObject("args");
        assertEquals("farm_harvest", operation.get("task_type").getAsString());
        assertEquals("minecraft:overworld", args.get("dimension").getAsString());
        assertEquals("wheat", args.get("crop_id").getAsString());
        assertEquals(2304, args.get("keep_count").getAsInt());
        assertEquals("b8f5f279fea0", args.get("farm_scope").getAsString());
        var encoded = java.util.Base64.getUrlEncoder().withoutPadding().encodeToString(
                wire.toString().getBytes(java.nio.charset.StandardCharsets.US_ASCII));
        assertTrue(("mineastr agent-internal " + encoded + " " + "0".repeat(64)).length() <= 256);
    }

    @Test
    void compactIronSmeltUsesOnePlankPerInputAndRejectsOversizedBatches() {
        var wire = com.google.gson.JsonParser.parseString("[\"auth-test\",2,0,64,0,3,4]").getAsJsonArray();
        var args = MineAstrAgentManager.decodeCompactAuthorityOperation(wire).getAsJsonObject("args");
        assertEquals("minecraft:spruce_planks", args.get("fuel_item").getAsString());
        assertEquals(3, args.get("fuel_count").getAsInt());
        wire.set(5, new com.google.gson.JsonPrimitive(4));
        assertThrows(IllegalArgumentException.class, () -> MineAstrAgentManager.decodeCompactAuthorityOperation(wire));
        wire.set(6, new com.google.gson.JsonPrimitive(0));
        assertFalse(MineAstrAgentManager.decodeCompactAuthorityOperation(wire).getAsJsonObject("args").has("fuel_count"));
    }

    @Test
    void serverDispatchAcceptsBoundedPlankSmeltsWithMatchingFuelCounts() {
        var args = com.google.gson.JsonParser.parseString("""
                {"input_item":"minecraft:raw_iron","input_count":3,"wait_mode":"all",
                 "fuel_item":"minecraft:oak_planks","fuel_count":3}
                """).getAsJsonObject();
        assertTrue(MineAstrSurvival.validateFurnaceArgs(args).contains("fuel_count"));
        args.remove("fuel_count");
        assertThrows(IllegalArgumentException.class, () -> MineAstrSurvival.validateFurnaceArgs(args));
        args.addProperty("fuel_count", 2);
        assertThrows(IllegalArgumentException.class, () -> MineAstrSurvival.validateFurnaceArgs(args));
        args.addProperty("fuel_count", 3);
        args.addProperty("input_item", "minecraft:raw_gold");
        assertThrows(IllegalArgumentException.class, () -> MineAstrSurvival.validateFurnaceArgs(args));
        args.addProperty("input_item", "minecraft:raw_iron");
        args.addProperty("input_count", 4);
        args.addProperty("fuel_count", 4);
        assertThrows(IllegalArgumentException.class, () -> MineAstrSurvival.validateFurnaceArgs(args));
        args.remove("fuel_count");
        args.addProperty("input_count", 1);
        assertFalse(MineAstrSurvival.validateFurnaceArgs(args).contains("fuel_count"));
        args.addProperty("fuel_item", "minecraft:coal");
        args.addProperty("input_count", 8);
        assertTrue(MineAstrSurvival.validateFurnaceArgs(args).contains("fuel_item"));
    }

    @Test
    void temporaryServerRegionsAreInclusiveAndRejectMalformedGeometry() {
        var zones = com.google.gson.JsonParser.parseString("[[\"minecraft:overworld\",4,70,2,-2,62,-1]]").getAsJsonArray();
        MineAstrAgentManager.validateTaskRegions(zones);
        assertTrue(MineAstrAgentManager.insideTaskRegions(zones, "minecraft:overworld", -2, 70, 2));
        assertFalse(MineAstrAgentManager.insideTaskRegions(zones, "minecraft:overworld", -3, 70, 2));
        assertFalse(MineAstrAgentManager.insideTaskRegions(zones, "minecraft:the_nether", -2, 70, 2));
        assertThrows(IllegalArgumentException.class, () -> MineAstrAgentManager.validateTaskRegions(
                com.google.gson.JsonParser.parseString("[[\"minecraft:overworld\",4,70,2,-2.5,62,-1]]")));
    }

    @Test
    void onlyMatureCropAgesAreEligibleForAutomaticHarvest() {
        assertFalse(MineAstrAgentInventoryAuthority.isMatureCropAge(true, 0, 7));
        assertFalse(MineAstrAgentInventoryAuthority.isMatureCropAge(true, 6, 7));
        assertTrue(MineAstrAgentInventoryAuthority.isMatureCropAge(true, 7, 7));
        assertFalse(MineAstrAgentInventoryAuthority.isMatureCropAge(false, 7, 7));
    }
}
