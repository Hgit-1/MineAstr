package com.mineastr;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNotEquals;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

import com.google.gson.JsonObject;
import com.google.gson.JsonParser;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.nio.charset.StandardCharsets;
import java.util.Map;
import org.junit.jupiter.api.Test;

/** 配对码必须与插件侧 Python 实现逐字节互通；错误分类必须可区分。 */
class MineAstrLinkCodeTest {
    private static JsonObject vectors() throws Exception {
        try (InputStream stream = MineAstrLinkCodeTest.class.getResourceAsStream("/link-vectors.json")) {
            assertNotNull(stream, "缺少 link-vectors.json");
            return JsonParser.parseReader(new InputStreamReader(stream, StandardCharsets.UTF_8))
                    .getAsJsonObject();
        }
    }

    private static String vector(String key) throws Exception {
        return vectors().getAsJsonObject("vectors").get(key).getAsString();
    }

    private static JsonObject payload(String key) throws Exception {
        return vectors().getAsJsonObject("payloads").get(key).getAsJsonObject();
    }

    @Test
    void encodesByteIdenticalToPythonVectors() throws Exception {
        // 同样的 salt/iv 必须产生与插件侧完全相同的码，保证两端能互相读。
        JsonObject v2 = payload("v2");
        String salt = "000102030405060708090a0b0c0d0e0f";
        String iv = "a0a1a2a3a4a5a6a7a8a9aaab";
        String expected = vector("v2_quick");
        String actual = MineAstrLinkCode.encode(v2, null, hexBytes(salt), hexBytes(iv));
        assertEquals(expected, actual);
        String expectedV1 = vector("v1_quick");
        String iv1 = "707172737475767778797a7b";
        String actualV1 = MineAstrLinkCode.encode(payload("v1"), null, hexBytes(salt), hexBytes(iv1));
        assertEquals(expectedV1, actualV1);
    }

    private static byte[] hexBytes(String hex) {
        byte[] out = new byte[hex.length() / 2];
        for (int index = 0; index < out.length; index++) {
            out[index] = (byte) Integer.parseInt(hex.substring(index * 2, index * 2 + 2), 16);
        }
        return out;
    }

    @Test
    void decodesPythonVectorsIncludingAllFields() throws Exception {
        MineAstrLinkCode.Decoded decoded = MineAstrLinkCode.decode(vector("v2_quick"), null);
        assertEquals(payload("v2"), decoded.payload());
        assertEquals(2, decoded.payloadVersion());
        assertEquals(MineAstrLinkCode.MODE_QUICK, decoded.mode());
        assertTrue(MineAstrLinkCode.summarize(decoded.payload()).contains("服务器标识=survival-1"));
        assertTrue(MineAstrLinkCode.summarize(decoded.payload()).contains("端口=8765"));
        assertTrue(MineAstrLinkCode.summarize(decoded.payload()).contains("协议=v2"));
    }

    @Test
    void decodesPassphraseVectors() throws Exception {
        assertEquals(payload("v2"), MineAstrLinkCode.decode(vector("v2_passphrase"), "open-sesame").payload());
        MineAstrLinkCode.Decoded legacy = MineAstrLinkCode.decode(vector("v1_passphrase"), "legacy-pass");
        assertEquals(1, legacy.payloadVersion());
        assertEquals(payload("v1").get("sid").getAsString(), legacy.payload().get("sid").getAsString());
        MineAstrLinkCode.LinkException exc = assertThrows(MineAstrLinkCode.LinkException.class,
                () -> MineAstrLinkCode.decode(vector("v1_passphrase"), "wrong"));
        assertEquals(MineAstrLinkCode.Kind.KEY_MISMATCH, exc.kind);
    }

    @Test
    void readsV1CodeAsV2() throws Exception {
        MineAstrLinkCode.Decoded decoded = MineAstrLinkCode.decode(vector("v1_quick"), null);
        assertEquals(1, decoded.payloadVersion());
        JsonObject normalized = decoded.payload();
        assertEquals(2, normalized.get("v").getAsInt());
        assertEquals(payload("v1").get("sid").getAsString(), normalized.get("sid").getAsString());
        assertEquals(payload("v1").get("host").getAsString(), normalized.get("host").getAsString());
        assertEquals("/ws", normalized.get("path").getAsString());
        assertEquals(1, normalized.get("proto").getAsInt());
        assertTrue(normalized.get("digest").isJsonNull());
    }

    @Test
    void v1ParserRejectsV2CodeWithVersionError() throws Exception {
        String v2 = vector("v2_quick");
        MineAstrLinkCode.LinkException exc = assertThrows(MineAstrLinkCode.LinkException.class,
                () -> MineAstrLinkCode.decode(v2, null, 1));
        assertEquals(MineAstrLinkCode.Kind.VERSION_UNSUPPORTED, exc.kind);
        assertTrue(exc.getMessage().contains("v2"));
    }

    @Test
    void roundTripKeepsEveryField() throws Exception {
        JsonObject source = MineAstrLinkCode.payload(
                "survival-2", "测试服", "mc.example.com", 8765, "/ws", 2, "round-trip-token", 1767225600L);
        String code = MineAstrLinkCode.encode(source, null, null, null);
        MineAstrLinkCode.Decoded decoded = MineAstrLinkCode.decode(code, null);
        assertEquals(source, decoded.payload());
    }

    @Test
    void roundTripWithPassphraseKeepsEveryField() throws Exception {
        JsonObject source = MineAstrLinkCode.payload(
                "survival-2", "测试服", "mc.example.com", 8765, "/ws", 2, "round-trip-token", 1767225600L);
        String code = MineAstrLinkCode.encode(source, "correct horse", null, null);
        assertEquals(source, MineAstrLinkCode.decode(code, "correct horse").payload());
        MineAstrLinkCode.LinkException exc = assertThrows(MineAstrLinkCode.LinkException.class,
                () -> MineAstrLinkCode.decode(code, "wrong horse"));
        assertEquals(MineAstrLinkCode.Kind.KEY_MISMATCH, exc.kind);
    }

    @Test
    void anySingleByteTamperIsRejected() throws Exception {
        String body = MineAstrLinkCode.stripPrefix(vector("v2_quick"));
        byte[] raw = java.util.Base64.getUrlDecoder().decode(body);
        int[] positions = {0, 2, 3, 4, 5, 22, 40, raw.length - 1, raw.length / 2};
        for (int position : positions) {
            byte[] mutated = raw.clone();
            mutated[position] ^= 0x01;
            String code = MineAstrLinkCode.PREFIX
                    + java.util.Base64.getUrlEncoder().withoutPadding().encodeToString(mutated);
            MineAstrLinkCode.LinkException exc = assertThrows(MineAstrLinkCode.LinkException.class,
                    () -> MineAstrLinkCode.decode(code, null), "字节 " + position + " 篡改未被拒绝");
            // 头部字节被改会命中格式/版本检查，正文被改会命中 GCM 认证失败；
            // 两类都属于「拒绝」，但都必须给出分类而不是静默解析。
            assertTrue(exc.kind != MineAstrLinkCode.Kind.PAYLOAD_INVALID,
                    "字节 " + position + " 的错误分类是 " + exc.kind);
        }
    }

    @Test
    void canonicalJsonRejectsUnknownFields() throws Exception {
        JsonObject bad = MineAstrLinkCode.decode(vector("v2_quick"), null).payload();
        bad.addProperty("secret", "leak");
        assertThrows(MineAstrLinkCode.LinkException.class,
                () -> MineAstrLinkCode.encode(bad, null, null, null));
    }

    @Test
    void tokenDigestNeverContainsToken() throws Exception {
        String digest = MineAstrLinkCode.tokenDigest("super-secret-token");
        assertTrue(digest.startsWith("sha256:"));
        assertEquals(23, digest.length());
        assertFalse(digest.contains("super-secret-token"));
        Map<String, String> messages = MineAstrLinkCode.errorMessages();
        assertEquals(7, messages.size());
    }

    private static String tamper(String code) throws Exception {
        byte[] raw = java.util.Base64.getUrlDecoder().decode(MineAstrLinkCode.stripPrefix(code));
        raw[raw.length - 1] ^= 0x01;
        return MineAstrLinkCode.PREFIX
                + java.util.Base64.getUrlEncoder().withoutPadding().encodeToString(raw);
    }
}
