package com.mineastr.record;

import static org.junit.jupiter.api.Assertions.assertEquals;
import org.junit.jupiter.api.Test;

class RecordingGammaTest {
    @Test
    void recordingRaisesOnlyTheRenderedFrameAndRestoresThePlayersSetting() {
        var gamma = new RecordingGamma.FrameOverride();
        assertEquals(0.5, gamma.end(0.5));
        for (int frame = 0; frame < 3; frame++) {
            assertEquals(1.0, gamma.begin(0.5, 1.0));
            assertEquals(0.5, gamma.end(1.0));
        }
        assertEquals(0.3, gamma.end(0.3));
    }

    @Test
    void aBrighterPreferenceOrAnOptOutIsLeftAlone() {
        var gamma = new RecordingGamma.FrameOverride();
        assertEquals(0.9, gamma.begin(0.9, 0.7));
        assertEquals(0.9, gamma.end(0.9));
        assertEquals(0.25, gamma.begin(0.25, 0.0));
        assertEquals(0.25, gamma.end(0.25));
    }

    @Test
    void recordedPixelsLiftShadowsButPreserveBlackWhiteAndNeutralSetting() {
        int[] neutral = PlayerVideoCapture.gammaTable(1.0), brighter = PlayerVideoCapture.gammaTable(1.5);
        assertEquals(0, brighter[0]);
        assertEquals(255, brighter[255]);
        for (int i = 0; i < 256; i++) assertEquals(i, neutral[i]);
        org.junit.jupiter.api.Assertions.assertTrue(brighter[24] > 24 && brighter[64] > 64);
    }

    @Test
    void restoreDoesNotOverwriteAnIndependentAdjustment() {
        var gamma = new RecordingGamma.FrameOverride();
        assertEquals(1.0, gamma.begin(0.5, 1.0));
        assertEquals(0.8, gamma.end(0.8));
    }
}
