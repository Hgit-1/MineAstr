package com.mineastr;

import org.junit.jupiter.api.Test;

import static org.junit.jupiter.api.Assertions.*;

/**
 * Offline behavior tests for dry cave movement damage prediction.
 * Tests core damage calculation logic for safe descents.
 */
final class MineAstrDryCaveMovementTest {
    
    @Test
    void predictNoFallDamageFor3BlockDescent() {
        float damage = MineAstrDamagePrediction.predictFallDamage(3);
        assertEquals(0f, damage, 0.01f, "3-block descent = no damage");
    }
    
    @Test
    void predictOneHalfHeartDamageFor4BlockDescent() {
        float damage = MineAstrDamagePrediction.predictFallDamage(4);
        assertEquals(1.0f, damage, 0.01f, "4-block descent = 1 HP damage");
    }
    
    @Test
    void predictOneHeartDamageFor5BlockDescent() {
        float damage = MineAstrDamagePrediction.predictFallDamage(5);
        assertEquals(2.0f, damage, 0.01f, "5-block descent = 2 HP damage (1 heart)");
    }
    
    @Test
    void predictExcessiveDamageFor6BlockDescent() {
        float damage = MineAstrDamagePrediction.predictFallDamage(6);
        assertEquals(3.0f, damage, 0.01f, "6-block descent = 3 HP damage (exceeds 1-heart tolerance)");
    }
    
    @Test
    void oneHeartToleranceAllowsSpecificDescents() {
        float oneHeartDamage = 2.0f;
        float fiveBlockDamage = MineAstrDamagePrediction.predictFallDamage(5);
        float sixBlockDamage = MineAstrDamagePrediction.predictFallDamage(6);
        
        assertTrue(fiveBlockDamage <= oneHeartDamage,
                "5-block descent within 1-heart tolerance");
        assertTrue(sixBlockDamage > oneHeartDamage,
                "6-block descent exceeds 1-heart tolerance");
    }
    
    @Test
    void damageCalculationFollowsMinecraftFormula() {
        for (int height = 0; height <= 10; height++) {
            float predicted = MineAstrDamagePrediction.predictFallDamage(height);
            float expected = Math.max(0, height - 3);
            assertEquals(expected, predicted, 0.01f,
                    "Damage for " + height + " blocks matches Minecraft formula");
        }
    }
    
    @Test
    void safetyMarginPreventsLowHealthDamage() {
        float lowHealth = 2.5f;
        float safetyMargin = 1.0f;
        
        float damage5Blocks = MineAstrDamagePrediction.predictFallDamage(5);
        float remaining = lowHealth - damage5Blocks;
        
        assertFalse(remaining >= safetyMargin,
                "Low health prevents 5-block descent (would hit safety margin)");
    }
    
    @Test
    void fullHealthCanDoFiveBlockDescent() {
        float fullHealth = 20.0f;
        float safetyMargin = 1.0f;
        
        float damage = MineAstrDamagePrediction.predictFallDamage(5);
        float remaining = fullHealth - damage;
        
        assertTrue(remaining >= safetyMargin,
                "Full health can safely do 5-block descent");
    }
}
