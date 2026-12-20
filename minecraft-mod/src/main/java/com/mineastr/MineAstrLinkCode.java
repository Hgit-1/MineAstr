package com.mineastr;

import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import com.google.gson.JsonParser;
import java.io.ByteArrayOutputStream;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.SecureRandom;
import java.util.Arrays;
import java.util.Base64;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.regex.Pattern;
import java.util.zip.DataFormatException;
import java.util.zip.Deflater;
import java.util.zip.Inflater;
import javax.crypto.Cipher;
import javax.crypto.Mac;
import javax.crypto.spec.GCMParameterSpec;
import javax.crypto.spec.SecretKeySpec;

/**
 * MineAstr 配对码编解码。线格式与插件侧 {@code views/link/link_codec.py} 逐字节一致：
 *
 * <pre>mineastr://link/ base64url( MAGIC | FMT | MODE | FLAGS | SALT(16) | IV(12) | KC(1) | AES-GCM 密文 )</pre>
 *
 * <p>载荷是 zlib 压缩的 UTF-8 规范 JSON，字段顺序固定为
 * {@code v,sid,name,host,port,path,proto,digest,ts}。码里只放 token 的 SHA-256 前 16 位摘要。
 */
public final class MineAstrLinkCode {
    public static final String PREFIX = "mineastr://link/";
    private static final String ALT_PREFIX = "mineastr:link:";
    private static final byte[] MAGIC = {'M', 'L'};
    private static final int CONTAINER_VERSION = 1;
    private static final int FLAG_ZLIB = 0x01;
    public static final int MODE_PASSPHRASE = 1;
    public static final int MODE_QUICK = 2;
    private static final int SALT_BYTES = 16;
    private static final int IV_BYTES = 12;
    private static final int TAG_BITS = 128;
    private static final int HEADER_BYTES = MAGIC.length + 3 + SALT_BYTES + IV_BYTES + 1;
    private static final int PBKDF2_ITERATIONS = 120_000;
    private static final byte[] PBKDF2_SALT_PREFIX = "mineastr-link-kdf-v1\0".getBytes(StandardCharsets.UTF_8);
    private static final byte[] QUICK_KEY_LABEL = "mineastr-link-quick-v1\0".getBytes(StandardCharsets.UTF_8);
    private static final byte[] KEY_CHECK_LABEL = "mineastr-link-keycheck-v1".getBytes(StandardCharsets.UTF_8);
    private static final int MAX_CODE_LENGTH = 4096;
    private static final int MAX_PAYLOAD_BYTES = 4096;
    private static final int MAX_JSON_DEPTH = 8;

    private static final Pattern SERVER_ID = Pattern.compile("[A-Za-z0-9_.-]{1,64}");
    private static final Pattern DIGEST = Pattern.compile("sha256:[0-9a-f]{16}");
    private static final Pattern CONTROL = Pattern.compile("[\\x00-\\x1f\\x7f]");
    private static final List<String> FIELD_ORDER =
            List.of("v", "sid", "name", "host", "port", "path", "proto", "digest", "ts");
    private static final Set<String> V1_FIELDS = Set.of("v", "sid", "name", "host", "port");
    private static final SecureRandom RANDOM = new SecureRandom();

    private MineAstrLinkCode() {
    }

    /** 错误分类。命令层据此返回不同提示，测试据此断言不同返回。 */
    public enum Kind {
        FORMAT("format", "配对码格式不正确：请确认复制完整，且以 mineastr://link/ 开头。"),
        VERSION_UNSUPPORTED("version_unsupported", "配对码版本不受支持：这个码来自更新版本的 MineAstr。"),
        CHECKSUM("checksum", "配对码校验失败：内容被截断或篡改，请重新生成。"),
        KEY_MISMATCH("key_mismatch", "配对口令不匹配：请向生成者确认口令，或重新生成配对码。"),
        PASSPHRASE_REQUIRED("passphrase_required", "这个配对码需要配对口令，请在命令后附上口令。"),
        PAYLOAD_INVALID("payload_invalid", "配对码内容不合法：字段缺失或超出允许范围。"),
        CRYPTO_UNAVAILABLE("crypto_unavailable", "当前 Java 运行环境缺少 AES-GCM，无法处理配对码。");

        public final String code;
        public final String message;

        Kind(String code, String message) {
            this.code = code;
            this.message = message;
        }
    }

    public static final class LinkException extends Exception {
        public final Kind kind;

        public LinkException(Kind kind) {
            super(kind.message);
            this.kind = kind;
        }

        public LinkException(Kind kind, String detail) {
            super(kind.message + "（" + detail + "）");
            this.kind = kind;
        }
    }

    /** 解析结果。v1 码读入后 {@link #payload} 已补齐为 v2 视图，{@link #payloadVersion} 记录原始版本。 */
    public record Decoded(JsonObject payload, int payloadVersion, int mode, String fingerprint) {
    }

    public static String tokenDigest(String token) {
        if (token == null || token.isEmpty()) throw new IllegalArgumentException("token 不能为空");
        return "sha256:" + hex(sha256(token.getBytes(StandardCharsets.UTF_8))).substring(0, 16);
    }

    public static Decoded decode(String code, String passphrase) throws LinkException {
        return decode(code, passphrase, 2);
    }

    /** maxVersion 用于模拟旧解析器：v1 解析器读 v2 码必须抛 VERSION_UNSUPPORTED。 */
    public static Decoded decode(String code, String passphrase, int maxVersion) throws LinkException {
        byte[] blob = base64UrlDecode(stripPrefix(code));
        if (blob.length < HEADER_BYTES + TAG_BITS / 8) throw new LinkException(Kind.FORMAT, "码长度不足");
        if (blob[0] != MAGIC[0] || blob[1] != MAGIC[1]) throw new LinkException(Kind.FORMAT, "缺少 ML 标识");
        if ((blob[2] & 0xff) != CONTAINER_VERSION) {
            throw new LinkException(Kind.VERSION_UNSUPPORTED, "容器版本 " + (blob[2] & 0xff));
        }
        int mode = blob[3] & 0xff;
        if (mode != MODE_PASSPHRASE && mode != MODE_QUICK) throw new LinkException(Kind.FORMAT, "未知的密钥模式");
        if ((blob[4] & FLAG_ZLIB) == 0) throw new LinkException(Kind.FORMAT, "缺少压缩标志");
        if (mode == MODE_PASSPHRASE && (passphrase == null || passphrase.isEmpty())) {
            throw new LinkException(Kind.PASSPHRASE_REQUIRED);
        }

        int offset = 5;
        byte[] salt = Arrays.copyOfRange(blob, offset, offset + SALT_BYTES);
        offset += SALT_BYTES;
        byte[] iv = Arrays.copyOfRange(blob, offset, offset + IV_BYTES);
        offset += IV_BYTES;
        int check = blob[offset] & 0xff;
        offset += 1;
        byte[] header = Arrays.copyOfRange(blob, 0, offset);
        byte[] ciphertext = Arrays.copyOfRange(blob, offset, blob.length);

        byte[] key = deriveKey(mode, passphrase, salt);
        if (check != keyCheckByte(key)) throw new LinkException(Kind.KEY_MISMATCH);

        byte[] body;
        try {
            Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
            cipher.init(Cipher.DECRYPT_MODE, new SecretKeySpec(key, "AES"),
                    new GCMParameterSpec(TAG_BITS, iv));
            cipher.updateAAD(Arrays.copyOfRange(header, 0, header.length - 1));
            body = cipher.doFinal(ciphertext);
        } catch (Exception exc) {
            throw new LinkException(Kind.CHECKSUM, "认证标签不匹配");
        }

        byte[] raw = inflate(body);
        if (raw.length > MAX_PAYLOAD_BYTES) throw new LinkException(Kind.FORMAT, "解压后载荷过大");
        JsonObject parsed;
        try {
            JsonElement element = JsonParser.parseString(new String(raw, StandardCharsets.UTF_8));
            if (!element.isJsonObject() || depth(element) > MAX_JSON_DEPTH) {
                throw new LinkException(Kind.FORMAT, "载荷必须是扁平对象");
            }
            parsed = element.getAsJsonObject();
        } catch (LinkException exc) {
            throw exc;
        } catch (RuntimeException exc) {
            throw new LinkException(Kind.FORMAT, "载荷不是合法 JSON");
        }

        JsonElement versionElement = parsed.get("v");
        if (versionElement == null || !versionElement.isJsonPrimitive()
                || !versionElement.getAsJsonPrimitive().isNumber()) {
            throw new LinkException(Kind.VERSION_UNSUPPORTED, "缺少 v 字段");
        }
        int payloadVersion = versionElement.getAsInt();
        if (payloadVersion < 1 || payloadVersion > 2) {
            throw new LinkException(Kind.VERSION_UNSUPPORTED, "载荷版本 v" + payloadVersion);
        }
        if (payloadVersion > maxVersion) {
            throw new LinkException(Kind.VERSION_UNSUPPORTED,
                    "码版本 v" + payloadVersion + " 高于本解析器支持的 v" + maxVersion);
        }
        if (payloadVersion == 2) {
            // 与插件侧一致：v2 的可选字段缺省时按默认值补齐。
            parsed.addProperty("path", parsed.has("path") ? parsed.get("path").getAsString() : "/ws");
            parsed.addProperty("proto", parsed.has("proto") ? parsed.get("proto").getAsInt() : 1);
            if (!parsed.has("digest")) parsed.add("digest", null);
            parsed.addProperty("ts", parsed.has("ts") ? parsed.get("ts").getAsInt() : 0);
        }
        validate(parsed, payloadVersion);
        JsonObject normalized = normalized(payloadVersion, parsed);
        String fingerprint = hex(sha256(canonicalJson(normalized).getBytes(StandardCharsets.UTF_8)))
                .substring(0, 12);
        return new Decoded(normalized, payloadVersion, mode, fingerprint);
    }

    /** 生成 v2 码。token 只以摘要进入码，salt/iv 仅供测试固定向量。 */
    public static String encode(JsonObject payload, String passphrase, byte[] salt, byte[] iv)
            throws LinkException {
        JsonElement version = payload.get("v");
        if (version == null || !version.isJsonPrimitive() || !version.getAsJsonPrimitive().isNumber()) {
            throw new LinkException(Kind.VERSION_UNSUPPORTED, "缺少 v 字段");
        }
        validate(payload, version.getAsInt());
        byte[] body = deflate(canonicalJson(payload).getBytes(StandardCharsets.UTF_8));
        int mode = passphrase == null || passphrase.isEmpty() ? MODE_QUICK : MODE_PASSPHRASE;
        if (salt == null) {
            salt = new byte[SALT_BYTES];
            RANDOM.nextBytes(salt);
        }
        if (iv == null) {
            iv = new byte[IV_BYTES];
            RANDOM.nextBytes(iv);
        }
        if (salt.length != SALT_BYTES || iv.length != IV_BYTES) {
            throw new LinkException(Kind.FORMAT, "salt/iv 长度不正确");
        }
        byte[] key = deriveKey(mode, passphrase, salt);

        ByteArrayOutputStream header = new ByteArrayOutputStream();
        header.writeBytes(MAGIC);
        header.write(CONTAINER_VERSION);
        header.write(mode);
        header.write(FLAG_ZLIB);
        header.writeBytes(salt);
        header.writeBytes(iv);
        byte[] headerPrefix = header.toByteArray();
        header.write(keyCheckByte(key));

        byte[] ciphertext;
        try {
            Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
            cipher.init(Cipher.ENCRYPT_MODE, new SecretKeySpec(key, "AES"),
                    new GCMParameterSpec(TAG_BITS, iv));
            cipher.updateAAD(headerPrefix);
            ciphertext = cipher.doFinal(body);
        } catch (Exception exc) {
            throw new LinkException(Kind.CRYPTO_UNAVAILABLE, exc.getClass().getSimpleName());
        }
        return PREFIX + Base64.getUrlEncoder().withoutPadding().encodeToString(
                concat(header.toByteArray(), ciphertext));
    }

    public static JsonObject payload(String sid, String name, String host, int port, String path,
                                     int proto, String token, long timestamp) {
        JsonObject payload = new JsonObject();
        payload.addProperty("v", 2);
        payload.addProperty("sid", sid);
        payload.addProperty("name", name);
        payload.addProperty("host", host);
        payload.addProperty("port", port);
        payload.addProperty("path", path);
        payload.addProperty("proto", proto);
        if (token == null || token.isEmpty()) payload.add("digest", null);
        else payload.addProperty("digest", tokenDigest(token));
        payload.addProperty("ts", timestamp);
        return payload;
    }

    public static String stripPrefix(String code) throws LinkException {
        if (code == null) throw new LinkException(Kind.FORMAT, "配对码必须是字符串");
        String text = code.replaceAll("\\s+", "");
        if (text.length() > MAX_CODE_LENGTH) throw new LinkException(Kind.FORMAT, "码长度超过上限");
        if (text.startsWith(PREFIX)) text = text.substring(PREFIX.length());
        else if (text.startsWith(ALT_PREFIX)) text = text.substring(ALT_PREFIX.length());
        else if (text.contains("://")) throw new LinkException(Kind.FORMAT, "前缀不是 mineastr://link/");
        if (text.isEmpty()) throw new LinkException(Kind.FORMAT, "缺少码正文");
        return text;
    }

    // ------------------------------------------------------------------
    // 内部工具
    // ------------------------------------------------------------------

    private static void validate(JsonObject payload, int version) throws LinkException {
        if (version != 1 && version != 2) throw new LinkException(Kind.VERSION_UNSUPPORTED, "v 必须是 1 或 2");
        Set<String> allowed = version == 1 ? V1_FIELDS : Set.copyOf(FIELD_ORDER);
        for (String key : payload.keySet()) {
            if (!allowed.contains(key)) throw new LinkException(Kind.PAYLOAD_INVALID, "未知字段 " + key);
        }
        String sid = text(payload, "sid", 64, false);
        if (!SERVER_ID.matcher(sid).matches()) {
            throw new LinkException(Kind.PAYLOAD_INVALID, "sid 只允许字母、数字、下划线、点和连字符");
        }
        text(payload, "name", 64, true);
        String host = text(payload, "host", 253, false);
        if (host.contains(" ") || host.contains("/") || host.contains(":")) {
            throw new LinkException(Kind.PAYLOAD_INVALID, "host 不能包含空格、斜杠或冒号");
        }
        int port = integer(payload, "port", 1, 65535);
        if (version == 1) return;
        String path = text(payload, "path", 128, false);
        if (!path.startsWith("/")) throw new LinkException(Kind.PAYLOAD_INVALID, "path 必须以 / 开头");
        integer(payload, "proto", 1, 255);
        JsonElement digest = payload.get("digest");
        if (digest != null && !digest.isJsonNull()) {
            if (!digest.isJsonPrimitive() || !DIGEST.matcher(digest.getAsString()).matches()) {
                throw new LinkException(Kind.PAYLOAD_INVALID, "digest 必须是 sha256: + 16 位十六进制");
            }
        }
        integer(payload, "ts", 0, Integer.MAX_VALUE);
        // 端口变量仅用于校验，保留局部名避免未使用警告。
        if (port == 0) throw new LinkException(Kind.PAYLOAD_INVALID, "port 非法");
    }

    private static JsonObject normalized(int version, JsonObject payload) {
        JsonObject out = new JsonObject();
        out.addProperty("v", 2);
        out.addProperty("sid", payload.get("sid").getAsString());
        out.addProperty("name", payload.get("name").getAsString());
        out.addProperty("host", payload.get("host").getAsString());
        out.addProperty("port", payload.get("port").getAsInt());
        out.addProperty("path", version == 1 ? "/ws" : payload.get("path").getAsString());
        out.addProperty("proto", version == 1 ? 1 : payload.get("proto").getAsInt());
        out.add("digest", version == 1 || payload.get("digest").isJsonNull()
                ? null : payload.get("digest"));
        out.addProperty("ts", version == 1 ? 0 : payload.get("ts").getAsInt());
        return out;
    }

    private static String text(JsonObject payload, String key, int max, boolean allowEmpty)
            throws LinkException {
        JsonElement element = payload.get(key);
        if (element == null || !element.isJsonPrimitive() || !element.getAsJsonPrimitive().isString()) {
            throw new LinkException(Kind.PAYLOAD_INVALID, key + " 必须是字符串");
        }
        String value = element.getAsString();
        if (!allowEmpty && value.trim().isEmpty()) {
            throw new LinkException(Kind.PAYLOAD_INVALID, key + " 不能为空");
        }
        if (value.length() > max) throw new LinkException(Kind.PAYLOAD_INVALID, key + " 超过 " + max + " 字符");
        if (CONTROL.matcher(value).find()) {
            throw new LinkException(Kind.PAYLOAD_INVALID, key + " 含控制字符");
        }
        return value;
    }

    private static int integer(JsonObject payload, String key, int low, int high) throws LinkException {
        JsonElement element = payload.get(key);
        if (element == null || !element.isJsonPrimitive() || !element.getAsJsonPrimitive().isNumber()) {
            throw new LinkException(Kind.PAYLOAD_INVALID, key + " 必须是整数");
        }
        long value;
        try {
            value = Long.parseLong(element.getAsString());
        } catch (NumberFormatException exc) {
            throw new LinkException(Kind.PAYLOAD_INVALID, key + " 必须是整数");
        }
        if (value < low || value > high) {
            throw new LinkException(Kind.PAYLOAD_INVALID, key + " 必须是 " + low + "–" + high);
        }
        return (int) value;
    }

    /** 与 Python json.dumps(..., ensure_ascii=False, separators=(',', ':')) 对齐的序列化。 */
    static String canonicalJson(JsonObject payload) {
        StringBuilder out = new StringBuilder("{");
        boolean first = true;
        for (String key : FIELD_ORDER) {
            JsonElement value = payload.get(key);
            if (value == null) continue;
            if (!first) out.append(',');
            first = false;
            appendString(out, key);
            out.append(':');
            if (value.isJsonNull()) {
                out.append("null");
            } else if (value.getAsJsonPrimitive().isBoolean()) {
                out.append(value.getAsBoolean() ? "true" : "false");
            } else if (value.getAsJsonPrimitive().isNumber()) {
                out.append(value.getAsBigDecimal().toPlainString());
            } else {
                appendString(out, value.getAsString());
            }
        }
        return out.append('}').toString();
    }

    private static void appendString(StringBuilder out, String value) {
        out.append('"');
        for (int index = 0; index < value.length(); index++) {
            char ch = value.charAt(index);
            switch (ch) {
                case '"' -> out.append("\\\"");
                case '\\' -> out.append("\\\\");
                case '\n' -> out.append("\\n");
                case '\r' -> out.append("\\r");
                case '\t' -> out.append("\\t");
                case '\b' -> out.append("\\b");
                case '\f' -> out.append("\\f");
                default -> {
                    if (ch < 0x20) out.append(String.format(Locale.ROOT, "\\u%04x", (int) ch));
                    else out.append(ch);
                }
            }
        }
        out.append('"');
    }

    private static int depth(JsonElement element) {
        if (element.isJsonObject()) {
            int deepest = 0;
            for (Map.Entry<String, JsonElement> entry : element.getAsJsonObject().entrySet()) {
                deepest = Math.max(deepest, depth(entry.getValue()));
            }
            return deepest + 1;
        }
        if (element.isJsonArray()) {
            int deepest = 0;
            for (JsonElement child : element.getAsJsonArray()) deepest = Math.max(deepest, depth(child));
            return deepest + 1;
        }
        return 0;
    }

    private static byte[] deriveKey(int mode, String passphrase, byte[] salt) throws LinkException {
        try {
            if (mode == MODE_PASSPHRASE) {
                if (passphrase == null || passphrase.isEmpty()) throw new LinkException(Kind.PASSPHRASE_REQUIRED);
                var spec = new javax.crypto.spec.PBEKeySpec(
                        passphrase.toCharArray(), concat(PBKDF2_SALT_PREFIX, salt), PBKDF2_ITERATIONS, 256);
                return javax.crypto.SecretKeyFactory.getInstance("PBKDF2WithHmacSHA256")
                        .generateSecret(spec).getEncoded();
            }
            if (mode == MODE_QUICK) return sha256(concat(QUICK_KEY_LABEL, salt));
        } catch (LinkException exc) {
            throw exc;
        } catch (Exception exc) {
            throw new LinkException(Kind.CRYPTO_UNAVAILABLE, exc.getClass().getSimpleName());
        }
        throw new LinkException(Kind.FORMAT, "未知的密钥模式");
    }

    /** PBKDF2 的 salt 是字节串；PBEKeySpec 直接接受 byte[]，两端字节完全一致。 */
    private static byte[] keyCheck(byte[] key) throws LinkException {
        try {
            Mac mac = Mac.getInstance("HmacSHA256");
            mac.init(new SecretKeySpec(key, "HmacSHA256"));
            return mac.doFinal(KEY_CHECK_LABEL);
        } catch (Exception exc) {
            throw new LinkException(Kind.CRYPTO_UNAVAILABLE, exc.getClass().getSimpleName());
        }
    }

    /** 取 HMAC 的第一个字节作为口令校验字节，零成本区分「口令错」与「密文被改」。 */
    private static int keyCheckByte(byte[] key) throws LinkException {
        return keyCheck(key)[0] & 0xff;
    }

    private static byte[] sha256(byte[] input) {
        try {
            return MessageDigest.getInstance("SHA-256").digest(input);
        } catch (Exception exc) {
            throw new IllegalStateException("SHA-256 不可用", exc);
        }
    }

    private static byte[] deflate(byte[] input) {
        Deflater deflater = new Deflater(Deflater.BEST_COMPRESSION);
        try {
            deflater.setInput(input);
            deflater.finish();
            ByteArrayOutputStream out = new ByteArrayOutputStream();
            byte[] buffer = new byte[512];
            while (!deflater.finished()) {
                int count = deflater.deflate(buffer);
                out.write(buffer, 0, count);
            }
            return out.toByteArray();
        } finally {
            deflater.end();
        }
    }

    private static byte[] inflate(byte[] input) throws LinkException {
        Inflater inflater = new Inflater();
        try {
            inflater.setInput(input);
            ByteArrayOutputStream out = new ByteArrayOutputStream();
            byte[] buffer = new byte[512];
            while (!inflater.finished()) {
                int count = inflater.inflate(buffer);
                if (count == 0) {
                    if (inflater.needsInput() || inflater.needsDictionary()) break;
                    throw new LinkException(Kind.FORMAT, "压缩流损坏");
                }
                out.write(buffer, 0, count);
                if (out.size() > MAX_PAYLOAD_BYTES) throw new LinkException(Kind.FORMAT, "解压后载荷过大");
            }
            return out.toByteArray();
        } catch (DataFormatException exc) {
            throw new LinkException(Kind.FORMAT, "压缩流损坏");
        } finally {
            inflater.end();
        }
    }

    private static byte[] base64UrlDecode(String text) throws LinkException {
        try {
            return Base64.getUrlDecoder().decode(text);
        } catch (IllegalArgumentException exc) {
            throw new LinkException(Kind.FORMAT, "编码不是合法的 base64url");
        }
    }

    private static byte[] concat(byte[] first, byte[] second) {
        byte[] out = Arrays.copyOf(first, first.length + second.length);
        System.arraycopy(second, 0, out, first.length, second.length);
        return out;
    }

    private static String hex(byte[] bytes) {
        StringBuilder out = new StringBuilder(bytes.length * 2);
        for (byte value : bytes) out.append(String.format(Locale.ROOT, "%02x", value & 0xff));
        return out.toString();
    }

    /** 供命令与测试使用的字段读取。 */
    public static String summarize(JsonObject payload) {
        String name = payload.get("name").getAsString();
        String prefix = name.isEmpty() ? "" : "服务器=" + name + "；";
        return prefix + "服务器标识=" + payload.get("sid").getAsString()
                + "，端口=" + payload.get("port").getAsInt()
                + "，协议=v" + payload.get("proto").getAsInt();
    }

    static Map<String, String> errorMessages() {
        Map<String, String> out = new LinkedHashMap<>();
        for (Kind kind : Kind.values()) out.put(kind.code, kind.message);
        return out;
    }
}
