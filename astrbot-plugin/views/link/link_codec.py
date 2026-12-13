"""MineAstr 配对码（link code）编解码与本地端点迁移。

设计说明见 `docs/link-code.md`。本模块是配对码格式的唯一事实来源：
Java 侧 `MineAstrLinkCode.java` 必须产生逐字节相同的码。

码的线格式（v2 容器）：

    mineastr://link/<base64url-nopad(blob)>
    blob = MAGIC(2) | FMT(1) | MODE(1) | FLAGS(1) | SALT(16) | IV(12) | KC(1) | CT+tag

* MAGIC 固定为 b"ML"，用于在解码前就区分「这不是配对码」。
* FMT 是容器版本，目前恒为 1；载荷里的 `v` 才是配置结构版本。
* MODE=1 表示口令模式（PBKDF2-HMAC-SHA256），MODE=2 表示速配模式
  （密钥由码内公开盐派生，只提供完整性与可读性保护，不提供机密性）。
* KC 是密钥校验字节，用来把「口令错了」和「密文被改过」区分成两类错误。
* CT 是 AES-256-GCM 密文，附加认证数据 AAD 覆盖除 KC 外的整个头部。

载荷是 zlib 压缩后的 UTF-8 JSON，字段顺序固定，便于生成稳定向量。
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import ipaddress
import json
import os
import re
import socket
import time
import urllib.error
import urllib.request
import zlib
from pathlib import Path

PREFIX = "mineastr://link/"
MAGIC = b"ML"
CONTAINER_VERSION = 1
FLAG_ZLIB = 0x01
MODE_PASSPHRASE = 1
MODE_QUICK = 2
SALT_BYTES = 16
IV_BYTES = 12
TAG_BYTES = 16
HEADER_BYTES = len(MAGIC) + 3 + SALT_BYTES + IV_BYTES + 1
PBKDF2_ITERATIONS = 120_000
PBKDF2_SALT_PREFIX = b"mineastr-link-kdf-v1\x00"
QUICK_KEY_LABEL = b"mineastr-link-quick-v1\x00"
KEY_CHECK_LABEL = b"mineastr-link-keycheck-v1"

SUPPORTED_VERSIONS = (1, 2)
MAX_CODE_LENGTH = 4096
MAX_PAYLOAD_BYTES = 4096

SERVER_ID = re.compile(r"[A-Za-z0-9_.-]{1,64}\Z")
DIGEST = re.compile(r"sha256:[0-9a-f]{16}\Z")
CONTROL = re.compile(r"[\x00-\x1f\x7f]")

# 载荷字段的规范顺序。v1 只用前五个字段，v2 在后面追加。
FIELD_ORDER = ("v", "sid", "name", "host", "port", "path", "proto", "digest", "ts")
V1_FIELDS = ("v", "sid", "name", "host", "port")

ERROR_MESSAGES = {
    "format": "配对码格式不正确：请确认复制完整，且以 mineastr://link/ 开头。",
    "version_unsupported": "配对码版本不受支持：这个码来自更新版本的 MineAstr。",
    "checksum": "配对码校验失败：内容被截断或篡改，请重新生成。",
    "key_mismatch": "配对口令不匹配：请向生成者确认口令，或重新生成配对码。",
    "passphrase_required": "这个配对码需要配对口令，请在口令一栏填入。",
    "payload_invalid": "配对码内容不合法：字段缺失或超出允许范围。",
    "crypto_unavailable": "缺少加密库 cryptography，无法处理配对码。",
}


class LinkCodeError(ValueError):
    """带分类的配对码错误。`kind` 与 `ERROR_MESSAGES` 的键对应。"""

    def __init__(self, kind: str, detail: str = ""):
        self.kind = kind
        self.detail = detail
        message = ERROR_MESSAGES.get(kind, ERROR_MESSAGES["format"])
        if detail:
            message = f"{message}（{detail}）"
        super().__init__(message)


def _aead():
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    except ImportError as exc:  # pragma: no cover - 运行环境缺库时才触发
        raise LinkCodeError("crypto_unavailable", "pip install cryptography") from exc
    return AESGCM


def b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def b64url_decode(text: str) -> bytes:
    padded = text + "=" * (-len(text) % 4)
    try:
        return base64.urlsafe_b64decode(padded.encode("ascii"))
    except (binascii.Error, UnicodeEncodeError, ValueError) as exc:
        raise LinkCodeError("format", "编码不是合法的 base64url") from exc


def derive_key(mode: int, passphrase: str | None, salt: bytes) -> bytes:
    if mode == MODE_PASSPHRASE:
        if not passphrase:
            raise LinkCodeError("passphrase_required")
        return hashlib.pbkdf2_hmac(
            "sha256", passphrase.encode("utf-8"), PBKDF2_SALT_PREFIX + salt,
            PBKDF2_ITERATIONS, dklen=32)
    if mode == MODE_QUICK:
        return hashlib.sha256(QUICK_KEY_LABEL + salt).digest()
    raise LinkCodeError("format", "未知的密钥模式")


def key_check(key: bytes) -> int:
    return hmac.new(key, KEY_CHECK_LABEL, hashlib.sha256).digest()[0]


def token_digest(token: str) -> str:
    """认证摘要：只保留 SHA-256 前 16 位十六进制，不能反推 token。"""
    if not isinstance(token, str) or not token:
        raise ValueError("token 不能为空")
    return "sha256:" + hashlib.sha256(token.encode("utf-8")).hexdigest()[:16]


def _require(condition: bool, detail: str) -> None:
    if not condition:
        raise LinkCodeError("payload_invalid", detail)


def _clean_text(value, field: str, maximum: int, *, allow_empty: bool = False) -> str:
    _require(isinstance(value, str), f"{field} 必须是字符串")
    if not allow_empty:
        _require(bool(value.strip()), f"{field} 不能为空")
    _require(len(value) <= maximum, f"{field} 超过 {maximum} 字符")
    _require(not CONTROL.search(value), f"{field} 含控制字符")
    return value


def validate_payload(payload: dict) -> tuple[int, dict]:
    """按载荷自带的 `v` 做严格模式校验，未知字段直接拒绝。"""
    _require(isinstance(payload, dict), "载荷必须是对象")
    version = payload.get("v")
    _require(type(version) is int and version in SUPPORTED_VERSIONS, "v 必须是 1 或 2")
    allowed = set(V1_FIELDS if version == 1 else FIELD_ORDER)
    unknown = set(payload) - allowed
    _require(not unknown, f"包含未知字段 {sorted(unknown)}")

    out: dict = {"v": version}
    _require(isinstance(payload.get("sid"), str) and SERVER_ID.match(payload["sid"]) is not None,
             "sid 只允许字母、数字、下划线、点和连字符")
    out["sid"] = payload["sid"]
    out["name"] = _clean_text(payload.get("name", ""), "name", 64, allow_empty=True)
    host = _clean_text(payload.get("host"), "host", 253)
    _require(" " not in host and "/" not in host and ":" not in host, "host 不能包含空格、斜杠或冒号")
    out["host"] = host
    port = payload.get("port")
    _require(type(port) is int and 1 <= port <= 65535, "port 必须是 1–65535")
    out["port"] = port

    if version == 1:
        return version, out

    path = _clean_text(payload.get("path", "/ws"), "path", 128)
    _require(path.startswith("/"), "path 必须以 / 开头")
    out["path"] = path
    proto = payload.get("proto", 1)
    _require(type(proto) is int and 1 <= proto <= 255, "proto 必须是 1–255")
    out["proto"] = proto
    digest = payload.get("digest")
    if digest not in (None, ""):
        _require(isinstance(digest, str) and DIGEST.match(digest) is not None,
                 "digest 必须是 sha256: + 16 位十六进制")
        out["digest"] = digest
    else:
        out["digest"] = None
    ts = payload.get("ts", 0)
    _require(type(ts) is int and 0 <= ts <= 2**31, "ts 必须是 Unix 时间戳")
    out["ts"] = ts
    return version, out


def normalize_payload(payload: dict) -> dict:
    """校验并返回统一的 v2 表示（v1 码读入后补齐默认值）。"""
    version, validated = validate_payload(payload)
    return normalized_from(version, validated)


def normalized_from(version: int, validated: dict) -> dict:
    if version == 2:
        return validated
    return {
        "v": 2,
        "sid": validated["sid"],
        "name": validated["name"],
        "host": validated["host"],
        "port": validated["port"],
        "path": "/ws",
        "proto": 1,
        "digest": None,
        "ts": 0,
    }


def canonical_json(payload: dict) -> str:
    ordered = {key: payload[key] for key in FIELD_ORDER if key in payload}
    return json.dumps(ordered, ensure_ascii=False, separators=(",", ":"), sort_keys=False)


def encode(
    payload: dict,
    passphrase: str | None = None,
    *,
    salt: bytes | None = None,
    iv: bytes | None = None,
) -> str:
    """把结构化配置编码成配对码。载荷版本按 `v` 原样保留。salt/iv 仅供测试生成稳定向量。"""
    _, validated = validate_payload(payload)
    aead = _aead()
    body = zlib.compress(canonical_json(validated).encode("utf-8"), 9)
    mode = MODE_PASSPHRASE if passphrase else MODE_QUICK
    salt = salt if salt is not None else os.urandom(SALT_BYTES)
    iv = iv if iv is not None else os.urandom(IV_BYTES)
    _require(len(salt) == SALT_BYTES and len(iv) == IV_BYTES, "salt/iv 长度不正确")
    key = derive_key(mode, passphrase, bytes(salt))
    header = MAGIC + bytes((CONTAINER_VERSION, mode, FLAG_ZLIB)) + bytes(salt) + bytes(iv)
    header += bytes((key_check(key),))
    ciphertext = aead(key).encrypt(bytes(iv), body, header[:-1])
    return PREFIX + b64url_encode(header + ciphertext)


def strip_prefix(code: str) -> str:
    if not isinstance(code, str):
        raise LinkCodeError("format", "配对码必须是字符串")
    text = "".join(code.split())
    if len(text) > MAX_CODE_LENGTH:
        raise LinkCodeError("format", "码长度超过上限")
    if text.startswith(PREFIX):
        text = text[len(PREFIX):]
    elif text.startswith("mineastr:link:"):
        text = text[len("mineastr:link:"):]
    elif "://" in text:
        raise LinkCodeError("format", "前缀不是 mineastr://link/")
    if not text:
        raise LinkCodeError("format", "缺少码正文")
    return text


def decode_full(
    code: str,
    passphrase: str | None = None,
    *,
    max_version: int = max(SUPPORTED_VERSIONS),
) -> tuple[dict, dict]:
    """解码并返回 (规范化载荷, 元信息)。元信息含实际版本与补齐说明。"""
    aead = _aead()
    blob = b64url_decode(strip_prefix(code))
    if len(blob) < HEADER_BYTES + TAG_BYTES:
        raise LinkCodeError("format", "码长度不足")
    if blob[:2] != MAGIC:
        raise LinkCodeError("format", "缺少 ML 标识")
    container = blob[2]
    if container != CONTAINER_VERSION:
        raise LinkCodeError("version_unsupported", f"容器版本 {container}")
    mode = blob[3]
    if mode not in (MODE_PASSPHRASE, MODE_QUICK):
        raise LinkCodeError("format", "未知的密钥模式")
    if not blob[4] & FLAG_ZLIB:
        raise LinkCodeError("format", "缺少压缩标志")
    if mode == MODE_PASSPHRASE and not passphrase:
        raise LinkCodeError("passphrase_required")

    offset = 5
    salt = blob[offset:offset + SALT_BYTES]
    offset += SALT_BYTES
    iv = blob[offset:offset + IV_BYTES]
    offset += IV_BYTES
    check = blob[offset]
    offset += 1
    header = blob[:offset]
    ciphertext = blob[offset:]

    key = derive_key(mode, passphrase, salt)
    if not hmac.compare_digest(bytes((check,)), bytes((key_check(key),))):
        raise LinkCodeError("key_mismatch")
    try:
        body = aead(key).decrypt(iv, ciphertext, header[:-1])
    except Exception as exc:  # InvalidTag 等
        raise LinkCodeError("checksum", "认证标签不匹配") from exc
    try:
        raw = zlib.decompress(body)
    except zlib.error as exc:
        raise LinkCodeError("format", "压缩流损坏") from exc
    if len(raw) > MAX_PAYLOAD_BYTES:
        raise LinkCodeError("format", "解压后载荷过大")
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise LinkCodeError("format", "载荷不是合法 JSON") from exc

    _require(isinstance(payload, dict), "载荷必须是对象")
    version = payload.get("v")
    if type(version) is not int or version not in SUPPORTED_VERSIONS:
        raise LinkCodeError("version_unsupported", f"载荷版本 {payload.get('v')!r}")
    if version > max_version:
        raise LinkCodeError(
            "version_unsupported",
            f"码版本 v{version} 高于本解析器支持的 v{max_version}")

    validated_version, validated = validate_payload(payload)
    normalized = normalized_from(validated_version, validated)
    meta = {
        "version": normalized["v"],
        "payload_version": validated_version,
        "mode": "passphrase" if mode == MODE_PASSPHRASE else "quick",
        "upgraded_from": validated_version if validated_version != normalized["v"] else None,
        "fingerprint": hashlib.sha256(canonical_json(normalized).encode("utf-8")).hexdigest()[:12],
        "code_length": len(code.strip()) if isinstance(code, str) else 0,
    }
    return normalized, meta


def decode(code: str, passphrase: str | None = None, *,
           max_version: int = max(SUPPORTED_VERSIONS)) -> dict:
    return decode_full(code, passphrase, max_version=max_version)[0]


def build_code(
    host: str,
    port: int,
    *,
    server_id: str = "minecraft",
    name: str = "",
    path: str = "/ws",
    proto: int = 2,
    token: str | None = None,
    passphrase: str | None = None,
    now: int | None = None,
    salt: bytes | None = None,
    iv: bytes | None = None,
) -> str:
    """从本机信息生成 v2 配对码；token 只以摘要形式进入码。"""
    payload = {
        "v": 2,
        "sid": server_id,
        "name": name,
        "host": host,
        "port": int(port),
        "path": path,
        "proto": int(proto),
        "digest": token_digest(token) if token else None,
        "ts": int(now if now is not None else time.time()),
    }
    return encode(payload, passphrase, salt=salt, iv=iv)


def summarize(payload: dict) -> str:
    """给命令/页面返回的一句人话。"""
    text = (f"服务器标识={payload['sid']}，端口={payload['port']}，"
            f"协议=v{payload['proto']}")
    if payload.get("name"):
        text = f"服务器={payload['name']}；" + text
    return text


# ---------------------------------------------------------------------------
# 公网可达性提示
# ---------------------------------------------------------------------------

PUBLIC_IP_ENDPOINTS = (
    "https://api.ipify.org",
    "https://ifconfig.me/ip",
    "https://icanhazip.com",
)
NO_PUBLIC_IP_HINT = "未检测到公网 IP，局域网外可能无法连接。"


def is_private_address(text: str) -> bool:
    try:
        address = ipaddress.ip_address(text)
    except ValueError:
        return False
    return address.is_private or address.is_loopback or address.is_link_local


def _default_probe(endpoint: str, timeout: float) -> str:
    request = urllib.request.Request(endpoint, headers={"User-Agent": "MineAstr-link/1"})
    with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
        return response.read(64).decode("ascii", "replace").strip()


def detect_public_ip(probe=None, *, timeout: float = 2.0,
                     endpoints: tuple[str, ...] = PUBLIC_IP_ENDPOINTS) -> dict:
    """轻量公网 IP 探测。probe(endpoint, timeout) 可注入假实现用于测试。

    返回 {"available": bool, "public_ip": str|None, "reason": str, "address": str}。
    超时、网络错误、返回值不是公网地址都算「未检测到」。
    """
    probe = probe or _default_probe
    last_error = "error"
    for endpoint in endpoints:
        try:
            text = str(probe(endpoint, timeout)).strip()
        except (TimeoutError, socket.timeout):
            last_error = "timeout"
            continue
        except (urllib.error.URLError, OSError, ValueError):
            last_error = "error"
            continue
        if not text or len(text) > 64:
            last_error = "error"
            continue
        if is_private_address(text):
            last_error = "private_address"
            continue
        try:
            ipaddress.ip_address(text)
        except ValueError:
            last_error = "error"
            continue
        return {"available": True, "public_ip": text, "reason": "ok", "address": text}
    return {"available": False, "public_ip": None, "reason": last_error,
            "address": ""}


def reachability_hint(host: str, probe=None) -> dict:
    """根据监听地址和探测结果生成本地页要显示的提示。"""
    host = (host or "").strip()
    if host in ("", "0.0.0.0", "::"):
        bind_note = "监听地址是通配地址，会接受所有来源网卡的连接。"
    elif is_private_address(host) or host in ("localhost",):
        bind_note = f"监听地址 {host} 属于本机/内网地址，局域网外无法直接连接。"
    else:
        bind_note = f"监听地址 {host} 看起来是公网地址。"
    detected = detect_public_ip(probe)
    if detected["available"]:
        message = f"已检测到公网 IP {detected['public_ip']}；{bind_note}"
    else:
        message = f"{NO_PUBLIC_IP_HINT}{bind_note}"
    return {
        "public_ip": detected["public_ip"],
        "available": detected["available"],
        "reason": detected["reason"],
        "message": message,
        "needs_port_forward": not detected["available"],
    }


# ---------------------------------------------------------------------------
# 旧格式（手工填写的 v1 端点）迁移
# ---------------------------------------------------------------------------

LEGACY_FIELDS = {"version", "serverId", "serverName", "url", "token"}
STORE_VERSION = 2


class MigrationError(RuntimeError):
    pass


def _is_payload_shaped_store(data: dict) -> bool:
    """旧版 Java 命令误把配对码载荷当存储写盘（`v/sid/name/...`，无 `version`）。"""
    if "version" in data or "v" not in data or "sid" not in data:
        return False
    return set(data) <= set(FIELD_ORDER)


def _parse_legacy_url(url: str) -> tuple[str, int, str]:
    match = re.fullmatch(r"(wss?)://([^/:]+):(\d{1,5})(/[^?#]*)?", url.strip())
    if not match:
        raise MigrationError("旧配置的 url 不是 ws://host:port/path 形式")
    scheme, host, port, path = match.groups()
    return host, int(port), path or "/ws"


def migrate_legacy_store(path) -> dict:
    """把旧的 v1 手填端点文件迁移成 v2 存储，保留 .v1.bak 备份。

    失败时保证原文件字节不变（写临时文件 + os.replace），并抛 MigrationError。
    返回 {"migrated": bool, "backup": str|None, "store": dict, "token": str|None}。
    """
    path = Path(path)
    if not path.exists():
        return {"migrated": False, "backup": None, "store": None, "token": None}
    original = path.read_bytes()
    try:
        data = json.loads(original.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise MigrationError("旧配置不是合法 JSON，已保留原文件") from exc
    if not isinstance(data, dict):
        raise MigrationError("旧配置必须是 JSON 对象，已保留原文件")
    if data.get("version") == STORE_VERSION:
        return {"migrated": False, "backup": None, "store": data, "token": None}
    if _is_payload_shaped_store(data):
        # 旧版 Java 命令曾把配对码载荷直接写盘（字段是 v/sid/name/...）。
        # 这种文件不是可用的端点配置，也不该当成 v1 手填配置而报「未知字段」，
        # 直接视为空存储让上层用新码覆盖（已保留 .v1.bak）。
        backup = path.with_name(path.name + ".v1.bak")
        backup.write_bytes(original)
        return {"migrated": True, "backup": str(backup), "store": None, "token": None}

    unknown = set(data) - LEGACY_FIELDS
    if unknown:
        raise MigrationError(f"旧配置含未知字段 {sorted(unknown)}，已保留原文件")
    url = data.get("url")
    if not isinstance(url, str):
        raise MigrationError("旧配置缺少 url，已保留原文件")
    host, port, ws_path = _parse_legacy_url(url)
    token = data.get("token")
    if token is not None and not isinstance(token, str):
        raise MigrationError("旧配置的 token 必须是字符串，已保留原文件")

    store = {
        "version": STORE_VERSION,
        "source": "legacy-v1-migration",
        "serverId": str(data.get("serverId") or "minecraft"),
        "serverName": str(data.get("serverName") or "Minecraft 服务器"),
        "host": host,
        "port": port,
        "path": ws_path,
        "protocol": 2,
        "tokenDigest": token_digest(token) if token else None,
        "tokenStored": False,
        "migratedAt": int(time.time()),
    }
    backup = path.with_name(path.name + ".v1.bak")
    backup.write_bytes(original)
    temp = path.with_name(path.name + ".tmp")
    try:
        temp.write_text(json.dumps(store, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.replace(temp, path)
    except OSError as exc:
        try:
            path.write_bytes(original)
        finally:
            temp.unlink(missing_ok=True)
        raise MigrationError(f"写入新配置失败，已回滚：{exc}") from exc
    return {"migrated": True, "backup": str(backup), "store": store, "token": token}


def endpoint_store_path(root) -> Path:
    return Path(root) / "data" / "plugin_data" / "astrbot_plugin_mineastr" / "link" / "endpoint.json"
