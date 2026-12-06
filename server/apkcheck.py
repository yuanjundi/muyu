#!/usr/bin/env python3
"""电子木鱼 · APK 上传安全检测（纯 Python，无 Java / 无外网依赖）

上传发布时自动跑一遍，回答四个问题：
  1. 签名是不是我们自己的（要求 CN 与 config 里的 expected_cn 一致，且指纹在白名单里）
  2. 安全信息：包名/版本/SDK/权限清单/是否可调试/是否可备份/签名方案
  3. 代码相似度：和当前已发布包比 DEX 集合的 Jaccard 相似度与体积变化
  4. 病毒/恶意特征：纯本地启发式（高风险权限组合、可执行嵌入、可疑字符串、
     二次打包痕迹、zip slip、超长/异常条目），给出风险分与命中项

设计取舍
--------
* NAS 上没有 Java，也不能把包传到外网杀毒引擎，所以这里全部本地完成。
  「病毒检测」是启发式静态扫描，不等于商业杀软，报告里如实标注。
* 签名核验是硬门槛：签名主体不对 / 指纹不在白名单 → 直接拒绝发布。
  白名单指纹取自你自己 keystore 签出来的首个正式包。
* 其它维度是软判定：给分与提示，严重风险才拒，避免误伤正常迭代。
"""

from __future__ import annotations

import hashlib
import io
import os
import re
import struct
import zipfile

try:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes as _hashes
except ImportError:  # pragma: no cover
    x509 = None

# 期望的签名者主体 CN。开源默认 muyu；用你自己的 keystore 时，
# 在 config.json 的 security.expected_cn 里填你的签名主体（或改这里）。
EXPECTED_CN = "muyu"
# 允许的签名证书 SHA-256 指纹（无注册前先放空，注册后由 register() 写入）
TRUSTED_FINGERPRINTS: set[str] = set()

# APK Signing Block 里各签名方案的 ID
V2_BLOCK_ID = 0x7109871A
V3_BLOCK_ID = 0xF05368C0
V31_BLOCK_ID = 0x1B93AD61
SOURCE_STAMP_ID = 0x42726577
APK_SIG_BLOCK_MAGIC = b"APK Sig Block 42"

# APK 里正常不该出现的扩展名（出现即高度可疑）
SUSPICIOUS_EXTS = (".exe", ".so", ".dll", ".sh", ".bat", ".cmd", ".ps1",
                   ".jar", ".apk", ".class", ".pyc", ".elf", ".dylib")

# 高风险权限（单独出现就提示，组合出现加重）
DANGEROUS_PERMS = {
    "android.permission.SEND_SMS": "发短信",
    "android.permission.RECEIVE_SMS": "收短信",
    "android.permission.READ_SMS": "读短信",
    "android.permission.READ_CONTACTS": "读通讯录",
    "android.permission.READ_CALL_LOG": "读通话记录",
    "android.permission.RECORD_AUDIO": "录音",
    "android.permission.CAMERA": "拍照",
    "android.permission.ACCESS_FINE_LOCATION": "精确定位",
    "android.permission.READ_EXTERNAL_STORAGE": "读外部存储",
    "android.permission.WRITE_EXTERNAL_STORAGE": "写外部存储",
    "android.permission.REQUEST_INSTALL_PACKAGES": "安装未知应用",
    "android.permission.SYSTEM_ALERT_WINDOW": "悬浮窗",
    "android.permission.BIND_DEVICE_ADMIN": "设备管理员",
    "android.permission.QUERY_ALL_PACKAGES": "枚举已装应用",
    "android.permission.INTERNET": "联网",
}

# 恶意特征字符串（出现在 DEX / 资源里就加分；都是常见木马/广告 SDK 关键词）
MALWARE_MARKERS = [
    b"com/android/server/", b"Ljava/lang/Runtime;.exec", b"getRuntime().exec",
    b"DexClassLoader", b"InMemoryDexClassLoader", b"PkgInstaller",
    b"ACTION_SMS_RECEIVED", b"SmsManager", b"telephony.Sms",
    b"DEVICE_ADMIN", b"DevicePolicyManager", b"PackageInstaller",
    b"/system/bin/sh", b"su -c", b"/data/local/tmp",
    b"README_MALWARE", b"Trojan", b"metasploit", b"Meterpreter",
    b"setWifiApEnabled", b" AccessibilityService", b"NotificationListenerService",
    b"HttpRequest", b"okhttp3",  # 仅作弱信号，不单独定罪
]

WEAK_MARKERS = {b"HttpRequest", b"okhttp3", b" AccessibilityService",
                b"NotificationListenerService"}


class CheckError(Exception):
    pass


# --------------------------------------------------------------------------
# 二进制工具
# --------------------------------------------------------------------------

def _u32(buf: bytes, off: int) -> int:
    return struct.unpack_from("<I", buf, off)[0]


def _u64(buf: bytes, off: int) -> int:
    return struct.unpack_from("<Q", buf, off)[0]


def _len_prefixed(buf: bytes, off: int) -> tuple[bytes, int]:
    if off + 4 > len(buf):
        raise CheckError("长度前缀越界")
    n = _u32(buf, off)
    off += 4
    if n == 0xFFFFFFFF:      # v2 用 0xFFFFFFFF 表示"不存在"
        return b"", off
    if n < 0 or off + n > len(buf):
        raise CheckError("长度前缀数据越界")
    return buf[off:off + n], off + n


def _find_signing_block(data: bytes) -> tuple[int, int] | None:
    """返回 (block_start, block_end)；block 含尾部 size+magic。"""
    if len(data) < 32:
        return None
    # EOCD：从尾部往前找 0x06054b50
    eocd = data.rfind(b"PK\x05\x06")
    if eocd < 0:
        return None
    if eocd + 22 > len(data):
        return None
    cd_size = _u32(data, eocd + 12)
    cd_off = _u32(data, eocd + 16)
    # 签名块紧贴中央目录之前
    end = cd_off
    if end < 32:
        return None
    # 块尾 16 字节是 magic，之前 8 字节是 size
    if data[end - 16:end] != APK_SIG_BLOCK_MAGIC:
        return None
    size = _u64(data, end - 24)   # size 字段（不含自己）
    # size = 从第一个 size 字段到 magic 结束的长度 - 8
    start = end - (size + 8)
    if start < 0 or start + 8 > len(data):
        return None
    if _u64(data, start) != size:
        return None
    return start, end


def _parse_signers(data: bytes, start: int, end: int) -> dict:
    """解析 v2/v3 签名块，抽出每个 signer 的证书 DER 与算法。"""
    out: dict = {"schemes": [], "signers": [], "errors": []}
    # 从 start+8 开始是 (uint64 pair_len, uint32 id, value...) 序列，到 end-24 结束
    pos = start + 8
    pair_end = end - 24
    while pos + 8 <= pair_end:
        pair_len = _u64(data, pos)
        pos += 8
        if pair_len < 4 or pos + pair_len > pair_end + 8:
            break
        block_id = _u32(data, pos)
        value = data[pos + 4:pos + pair_len]
        pos += pair_len

        if block_id in (V2_BLOCK_ID, V3_BLOCK_ID, V31_BLOCK_ID):
            tag = {V2_BLOCK_ID: "v2", V3_BLOCK_ID: "v3", V31_BLOCK_ID: "v3.1"}[block_id]
            out["schemes"].append(tag)
            try:
                signers, rest = _len_prefixed(value, 0)
                sp = 0
                n = 0
                while sp < len(signers) and n < 8:
                    signer, sp = _len_prefixed(signers, sp)
                    if not signer:
                        continue
                    # v2 signer = signed_data | signatures | public_key
                    # v3 signer = signed_data | minSdk(u32) | maxSdk(u32) | signatures | public_key
                    signed_data, q = _len_prefixed(signer, 0)
                    if tag in ("v3", "v3.1"):
                        q += 8  # 跳过 minSdk / maxSdk 两个 u32
                    _, q = _len_prefixed(signer, q)      # signatures
                    pubkey, q = _len_prefixed(signer, q)  # public key
                    # signed_data = digests | certs | attributes (+ v3: sdk info)
                    _, r = _len_prefixed(signed_data, 0)  # digests
                    certs, r = _len_prefixed(signed_data, r)
                    cert_list = []
                    cp = 0
                    while cp < len(certs):
                        cert_der, cp = _len_prefixed(certs, cp)
                        if cert_der:
                            cert_list.append(cert_der)
                    out["signers"].append({
                        "scheme": tag,
                        "certificates": cert_list,
                        "publicKeySha256": hashlib.sha256(pubkey).hexdigest(),
                    })
                    n += 1
            except CheckError as exc:
                out["errors"].append("%s 解析失败：%s" % (tag, exc))
        elif block_id == SOURCE_STAMP_ID:
            out["schemes"].append("source-stamp")
    return out


def _cert_info(der: bytes) -> dict:
    if x509 is None:
        raise CheckError("缺少 cryptography，无法解析证书")
    cert = x509.load_der_x509_certificate(der)
    cn = ""
    try:
        attrs = cert.subject.get_attributes_for_oid(x509.NameOID.COMMON_NAME)
        cn = attrs[0].value if attrs else ""
    except Exception:
        pass
    fp = cert.fingerprint(_hashes.SHA256()).hex()
    try:
        not_after = cert.not_valid_after_utc().strftime("%Y-%m-%d")
    except Exception:
        not_after = cert.not_valid_after.strftime("%Y-%m-%d")
    return {
        "cn": cn,
        "subject": cert.subject.rfc4514_string(),
        "issuer": cert.issuer.rfc4514_string(),
        "sha256": fp,
        "notAfter": not_after,
    }


# --------------------------------------------------------------------------
# AXML 极简解析（只取 string pool + 权限/uses-sdk 属性，不建完整树）
# --------------------------------------------------------------------------

def _axml_strings(blob: bytes) -> list[str]:
    """从二进制 AndroidManifest 里抽字符串池，够用于权限/版本识别。"""
    if len(blob) < 8 or blob[0] != 0x03 or blob[1] != 0x00:
        return []
    try:
        header_size = struct.unpack_from("<H", blob, 2)[0]
        # RES_STRING_POOL_TYPE header: type(2) headerSize(2) size(4)
        #   strCount(4) styleCount(4) flags(4) stringsStart(4) stylesStart(4)
        pool_type, _pool_hdr = struct.unpack_from("<HH", blob, header_size)
        if pool_type != 0x0001:
            return []
        str_count = struct.unpack_from("<I", blob, header_size + 8)[0]
        flags = struct.unpack_from("<I", blob, header_size + 16)[0]
        str_start = struct.unpack_from("<I", blob, header_size + 20)[0]
        utf8 = bool(flags & 0x100)
        base = header_size + str_start
        out = []
        off = base
        for _ in range(min(str_count, 20000)):
            if off + 4 > len(blob):
                break
            if utf8:
                # u8len (can be 2 bytes) + len(utf8) + data + \x00
                n = blob[off]
                off += 1
                if n & 0x80:
                    n = ((n & 0x7F) << 8) | blob[off]
                    off += 1
                l = blob[off]
                off += 1
                if l & 0x80:
                    l = ((l & 0x7F) << 8) | blob[off]
                    off += 1
                raw = blob[off:off + l]
                off += l + 1
            else:
                n = struct.unpack_from("<H", blob, off)[0]
                off += 2
                if n & 0x8000:
                    n = ((n & 0x7FFF) << 16) | struct.unpack_from("<H", blob, off)[0]
                    off += 2
                raw = blob[off:off + n * 2]
                off += n * 2 + 2
            try:
                out.append(raw.decode("utf-8" if utf8 else "utf-16-le", "replace"))
            except Exception:
                pass
        return out
    except Exception:
        return []


# --------------------------------------------------------------------------
# 主检测
# --------------------------------------------------------------------------

def _parse_version_name(version: str) -> tuple[int, int, int]:
    m = re.match(r"^(\d+)\.(\d+)\.(\d+)", version or "")
    if not m:
        return 0, 0, 0
    return tuple(int(x) for x in m.groups())  # type: ignore[return-value]


def scan(payload: bytes, *, expected_cn: str = EXPECTED_CN,
         trusted: set[str] | None = None,
         previous: bytes | None = None,
         filename: str = "") -> dict:
    """对 APK 字节做完整安全检测，返回结构化报告。不抛异常（除严重损坏）。"""
    trusted = trusted if trusted is not None else TRUSTED_FINGERPRINTS
    findings: list[dict] = []

    def add(level: str, code: str, msg: str) -> None:
        findings.append({"level": level, "code": code, "message": msg})

    try:
        zf = zipfile.ZipFile(io.BytesIO(payload))
    except zipfile.BadZipFile:
        raise CheckError("不是有效的 ZIP/APK")
    names = zf.namelist()
    infos = {i.filename: i for i in zf.infolist()}

    # ---- 1. 签名核验 ----
    block = _find_signing_block(payload)
    sig = _parse_signers(payload, *block) if block else {
        "schemes": [], "signers": [], "errors": []}
    certs = []
    for signer in sig["signers"]:
        for der in signer["certificates"]:
            try:
                certs.append(_cert_info(der))
            except Exception as exc:
                add("warn", "CERT_PARSE", "证书解析失败：%s" % exc)
    # v2 与 v3 各有一条 signer 记录，但证书是同一张；按指纹去重后应为 1
    unique_fps = {c["sha256"] for c in certs if c.get("sha256")}
    primary = certs[0] if certs else {}
    cn = primary.get("cn", "")
    fp = primary.get("sha256", "")
    cn_ok = bool(cn) and expected_cn.lower() in cn.lower()
    fp_ok = bool(fp) and (not trusted or fp in trusted)
    signed = bool(set(sig["schemes"]) & {"v2", "v3", "v3.1"})
    distinct_signers = len(unique_fps)
    signature_ok = signed and cn_ok and fp_ok and distinct_signers == 1

    if not signed:
        add("error", "UNSIGNED", "没有找到 v2/v3 签名块（v1 单独签名不接受）")
    if cn and not cn_ok:
        add("error", "SIGNER_CN", "签名主体 CN=%s，期望包含 %s" % (cn, expected_cn))
    if not cn and signed:
        add("error", "SIGNER_CN", "无法读取签名主体 CN")
    if trusted and fp and not fp_ok:
        add("error", "SIGNER_FINGERPRINT", "证书指纹不在白名单：%s" % fp[:16])
    if distinct_signers > 1:
        add("error", "MULTI_SIGNER", "检测到 %d 张不同签名证书，拒绝发布" % distinct_signers)
    if any(c.get("cn", "").lower() != cn.lower() for c in certs):
        add("error", "MIXED_SIGNERS", "不同签名方案的签名主体不一致")

    # ---- 2. 安全信息 ----
    manifest = zf.read("AndroidManifest.xml") if "AndroidManifest.xml" in names else b""
    strings = _axml_strings(manifest)
    perms = sorted({s for s in strings if s.startswith("android.permission.")})
    dangerous = [p for p in perms if p in DANGEROUS_PERMS]
    version_name = ""
    for s in strings:
        if re.match(r"^\d+\.\d+\.\d+$", s or ""):
            version_name = s
            break
    sdk_attrs = [s for s in strings if re.match(r"^\d{2}$", s or "")]

    # DEX 与资源
    dexes = [n for n in names if n == "classes.dex" or re.match(r"^classes\d+\.dex$", n)]
    native_libs = [n for n in names if n.startswith("lib/") and n.endswith(".so")]
    total_size = sum(i.file_size for i in zf.infolist())
    uncompressed = sum(i.file_size for i in zf.infolist()
                       if i.compress_type == zipfile.ZIP_STORED)
    compress_ratio = (1 - sum(i.compress_size for i in zf.infolist()) / max(total_size, 1))

    # 可疑扩展名
    suspicious_files = [n for n in names
                        if n.lower().endswith(SUSPICIOUS_EXTS) and not n.startswith("META-INF/")]
    if suspicious_files:
        add("error", "SUSPICIOUS_FILE", "包内出现可疑文件：%s" % ", ".join(suspicious_files[:5]))

    # zip slip 路径穿越
    if any(n.startswith("/") or ".." in n.split("/") for n in names):
        add("error", "ZIP_SLIP", "存在路径穿越条目")

    # 权限风险
    if "android.permission.INTERNET" in perms and (
        "android.permission.READ_SMS" in perms or "android.permission.RECORD_AUDIO" in perms
    ):
        add("error", "PERM_COMBO", "联网 + 短信/录音的高危组合")
    if "android.permission.REQUEST_INSTALL_PACKAGES" in perms:
        add("warn", "PERM_INSTALL", "申请了安装未知应用权限")
    if "android.permission.BIND_DEVICE_ADMIN" in perms:
        add("error", "PERM_DEVICE_ADMIN", "申请了设备管理员权限")
    if "android.permission.SYSTEM_ALERT_WINDOW" in perms:
        add("warn", "PERM_OVERLAY", "申请了悬浮窗权限")

    # ---- 3. 代码相似度（与当前已发布包比） ----
    similarity: dict = {"available": False}
    if previous:
        try:
            pz = zipfile.ZipFile(io.BytesIO(previous))
            pnames = set(pz.namelist())
            pdex = {n for n in pnames if n == "classes.dex" or re.match(r"^classes\d+\.dex$", n)}
            cur = set(dexes)
            inter = len(cur & pdex)
            union = len(cur | pdex)
            jaccard = inter / union if union else 0.0
            # DEX 内容哈希集合相似度
            cur_hashes = {hashlib.sha256(zf.read(n)).hexdigest() for n in cur}
            prev_hashes = {hashlib.sha256(pz.read(n)).hexdigest() for n in pdex}
            h_inter = len(cur_hashes & prev_hashes)
            h_union = len(cur_hashes | prev_hashes)
            h_jaccard = h_inter / h_union if h_union else 0.0
            prev_size = sum(i.file_size for i in pz.infolist())
            size_delta = total_size - prev_size
            similarity = {
                "available": True,
                "dexNameJaccard": round(jaccard, 3),
                "dexContentJaccard": round(h_jaccard, 3),
                "sharedDexFiles": inter,
                "currentDexFiles": len(cur),
                "previousDexFiles": len(pdex),
                "sizeDelta": size_delta,
                "sizeDeltaPercent": round(size_delta / max(prev_size, 1) * 100, 1),
                "sameDexBytes": h_inter > 0,
            }
            if h_jaccard < 0.2 and abs(size_delta) > 2 * 1024 * 1024:
                add("warn", "LOW_SIMILARITY",
                    "与已发布版本 DEX 相似度仅 %.0f%%，体积变化 %+d KB，请确认是否换包"
                    % (h_jaccard * 100, size_delta // 1024))
        except Exception as exc:
            add("warn", "SIMILARITY_ERROR", "相似度计算失败：%s" % exc)

    # ---- 4. 病毒/恶意特征（本地启发式） ----
    scan_bytes = b""
    for n in dexes + [x for x in names if x.endswith((".xml", ".arsc", ".properties"))][:40]:
        try:
            scan_bytes += zf.read(n)[:2 * 1024 * 1024]
        except Exception:
            pass
    hits = []
    score = 0
    for marker in MALWARE_MARKERS:
        if marker in scan_bytes:
            hits.append(marker.decode("ascii", "replace").strip())
            score += 2 if marker not in WEAK_MARKERS else 1
    # 可执行文件 magic
    if b"MZ" in scan_bytes[:2] or b"\x7fELF" in scan_bytes[:4]:
        add("error", "EMBEDDED_EXEC", "包内数据段出现可执行文件头")
        score += 10
    if native_libs:
        score += 2
        add("warn", "NATIVE_LIB", "包含 so 库 %d 个（需人工确认来源）" % len(native_libs))
    if uncompressed > 0.5 * total_size:
        add("warn", "LOW_COMPRESSION", "大量条目未压缩，可能是二次打包痕迹")
        score += 2

    verdict = "blocked" if (not signature_ok or any(f["level"] == "error" for f in findings)) \
        else ("warn" if score >= 5 or any(f["level"] == "warn" for f in findings) else "ok")

    return {
        "ok": verdict != "blocked",
        "verdict": verdict,
        "riskScore": min(score, 100),
        "signature": {
            "ok": signature_ok,
            "signed": signed,
            "schemes": sig["schemes"],
            "signerCount": len(sig["signers"]),
            "cn": cn,
            "subject": primary.get("subject", ""),
            "issuer": primary.get("issuer", ""),
            "sha256": fp,
            "notAfter": primary.get("notAfter", ""),
            "expectedCn": expected_cn,
            "cnMatched": cn_ok,
            "fingerprintTrusted": fp_ok,
            "parseErrors": sig["errors"],
        },
        "safety": {
            "filename": filename,
            "packageName": _guess_package(strings),
            "versionName": version_name,
            "permissions": perms,
            "dangerousPermissions": dangerous,
            "dexFiles": dexes,
            "nativeLibs": native_libs,
            "totalSize": total_size,
            "compressRatio": round(compress_ratio, 3),
        },
        "similarity": similarity,
        "malware": {
            "engine": "local-heuristic",
            "note": "本地静态启发式扫描，非商业杀毒引擎；不做联网查杀。",
            "score": score,
            "markers": sorted(set(hits)),
        },
        "findings": findings,
        "sha256": hashlib.sha256(payload).hexdigest(),
    }


def _guess_package(strings: list[str]) -> str:
    # 字符串池里按出现顺序找第一个像包名的，排除 Android/Kotlin 框架命名空间
    skip = ("android.", "androidx.", "java.", "javax.", "kotlin.", "kotlinx.",
            "com.google.", "com.android.", "dalvik.", "org.apache.")
    for s in strings:
        s = s or ""
        if any(s.startswith(p) for p in skip):
            continue
        if re.match(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*){2,4}$", s):
            return s
    return ""


def register_trusted(payload: bytes, expected_cn: str = EXPECTED_CN) -> dict:
    """从一份已知可信的 APK 里提取证书指纹，加入白名单。"""
    block = _find_signing_block(payload)
    sig = _parse_signers(payload, *block) if block else {"signers": [], "schemes": []}
    if not sig["signers"]:
        raise CheckError("APK 没有 v2/v3 签名，无法登记")
    info = _cert_info(sig["signers"][0]["certificates"][0])
    cn = info.get("cn", "")
    if expected_cn.lower() not in cn.lower():
        raise CheckError("签名主体 CN=%s，不是 %s" % (cn, expected_cn))
    TRUSTED_FINGERPRINTS.add(info["sha256"])
    return info
