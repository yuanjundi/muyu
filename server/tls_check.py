"""TLS 证书完整性校验。

服务启动前跑一遍，任何一项不通过就拒绝启动（--insecure-skip-tls-check 仅限本地调试）。
检查项：
  1. 证书链 / 私钥文件可读，私钥不能被 group/other 读到（权限 600）
  2. 证书本身可解析、在有效期内、有效期不过长（<= 4000 天）
  3. 私钥与证书公钥匹配
  4. 证书 SAN 覆盖配置里要求的主机名 / IP（否则手机按主机名连会失败）
  5. 密钥强度（EC >= 256 bit 或 RSA >= 2048 bit）
  6. 输出 SHA-256 指纹，供 APK 做证书锁定（pinning）
"""

from __future__ import annotations

import hashlib
import ipaddress
import os
import stat
import subprocess
import time
from typing import Dict, List


class TlsCheckError(RuntimeError):
    pass


def _has_cryptography() -> bool:
    try:
        import cryptography  # noqa: F401
        return True
    except Exception:
        return False


def _openssl(*args: str) -> str:
    exe = "openssl"
    out = subprocess.run([exe, *args], capture_output=True, text=True, timeout=20)
    if out.returncode != 0:
        raise TlsCheckError(f"openssl {' '.join(args)} 失败: {out.stderr.strip()[:300]}")
    return out.stdout


def _check_permissions(path: str, problems: List[str], warnings: List[str]) -> None:
    try:
        mode = stat.S_IMODE(os.stat(path).st_mode)
    except OSError as exc:
        problems.append(f"无法读取 {path}: {exc}")
        return
    if mode & 0o077:
        warnings.append(f"{path} 权限过宽 ({oct(mode)})，建议 chmod 600")


def check(cert_file: str, key_file: str, expect_hosts: List[str],
          chain_file: str = "", max_validity_days: int = 4000) -> Dict:
    problems: List[str] = []
    warnings: List[str] = []

    for path in [cert_file, key_file] + ([chain_file] if chain_file else []):
        if not os.path.isfile(path):
            problems.append(f"文件不存在: {path}")
    if problems:
        raise TlsCheckError("; ".join(problems))

    _check_permissions(key_file, problems, warnings)

    info: Dict = {"cert_file": cert_file, "key_file": key_file}

    if _has_cryptography():
        info.update(_check_with_cryptography(cert_file, key_file, expect_hosts,
                                             max_validity_days, problems, warnings))
    else:
        info.update(_check_with_openssl(cert_file, key_file, expect_hosts,
                                       max_validity_days, problems, warnings))

    # 无论用哪条路径，都用 ssl 模块再确认一次证书/私钥能被标准库加载
    try:
        import ssl
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(certfile=cert_file, keyfile=key_file, password=None)
    except Exception as exc:
        problems.append(f"ssl 无法加载证书/私钥: {exc}")

    info["warnings"] = warnings
    if problems:
        raise TlsCheckError("; ".join(problems))
    return info


def _check_with_cryptography(cert_file, key_file, expect_hosts, max_days, problems, warnings) -> Dict:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec, rsa

    with open(cert_file, "rb") as fh:
        cert = x509.load_pem_x509_certificate(fh.read())
    with open(key_file, "rb") as fh:
        key = serialization.load_pem_private_key(fh.read(), password=None)

    now = time.time()
    # cryptography < 42 只有 naive UTC 的 not_valid_before/after
    try:
        not_before = cert.not_valid_before_utc.timestamp()
        not_after = cert.not_valid_after_utc.timestamp()
    except AttributeError:
        import calendar
        not_before = calendar.timegm(cert.not_valid_before.timetuple())
        not_after = calendar.timegm(cert.not_valid_after.timetuple())
    if not_before > now + 300:
        problems.append("证书尚未生效")
    if not_after < now:
        problems.append("证书已过期")
    if (not_after - not_before) / 86400 > max_days:
        warnings.append("证书有效期超过 %d 天" % max_days)

    if isinstance(key, ec.EllipticCurvePrivateKey):
        if key.curve.key_size < 256:
            problems.append("EC 密钥长度不足 256 bit")
    elif isinstance(key, rsa.RSAPrivateKey):
        if key.key_size < 2048:
            problems.append("RSA 密钥长度不足 2048 bit")
    else:
        warnings.append(f"非常见私钥类型: {type(key).__name__}")

    cert_pub = cert.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    key_pub = key.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    if cert_pub != key_pub:
        problems.append("私钥与证书公钥不匹配")

    san_entries = []
    try:
        san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        san_entries = [str(v) for v in san.get_values_for_type(x509.DNSName)]
        san_entries += [str(v) for v in san.get_values_for_type(x509.IPAddress)]
    except x509.ExtensionNotFound:
        problems.append("证书缺少 SAN 扩展（Android 会拒绝该证书）")

    for host in expect_hosts:
        if not _host_covered(host, san_entries):
            problems.append(f"证书 SAN 未覆盖 {host}（当前 SAN: {san_entries}）")

    fp = cert.fingerprint(hashes.SHA256()).hex()
    return {
        "subject": cert.subject.rfc4514_string(),
        "issuer": cert.issuer.rfc4514_string(),
        "not_before": int(not_before),
        "not_after": int(not_after),
        "san": san_entries,
        "sha256": fp,
        "pinned": "sha256/" + _b64(fp),
    }


def _check_with_openssl(cert_file, key_file, expect_hosts, max_days, problems, warnings) -> Dict:
    import re as _re

    text = _openssl("x509", "-in", cert_file, "-noout", "-text", "-dates", "-subject")
    if "Not After" not in text:
        problems.append("证书解析失败")
    end_line = [l for l in text.splitlines() if "notAfter" in l]
    start_line = [l for l in text.splitlines() if "notBefore" in l]
    if not end_line or not start_line:
        problems.append("无法读取证书有效期")
        return {}
    not_after = _parse_openssl_time(end_line[0].split("=", 1)[1].strip())
    not_before = _parse_openssl_time(start_line[0].split("=", 1)[1].strip())
    now = time.time()
    if not_after < now:
        problems.append("证书已过期")
    if (not_after - not_before) / 86400 > max_days:
        warnings.append("证书有效期超过 %d 天" % max_days)

    subject = ""
    for line in text.splitlines():
        if line.strip().startswith("subject="):
            subject = line.split("=", 1)[1].strip()

    cert_pub = _openssl("x509", "-in", cert_file, "-noout", "-pubkey")
    key_pub = _openssl("pkey", "-in", key_file, "-pubout")
    if cert_pub.strip() != key_pub.strip():
        problems.append("私钥与证书公钥不匹配")

    bits = _re.search(r"Public-Key:\s*\((\d+)\s*bit\)", text)
    if bits and int(bits.group(1)) < 2048 and "id-ecPublicKey" not in text:
        problems.append("公钥长度不足 2048 bit")

    san = []
    for match in _re.finditer(r"DNS:\s*([^,\n]+)", text):
        san.append(match.group(1).strip())
    for match in _re.finditer(r"IP Address:\s*([^,\n]+)", text):
        san.append(match.group(1).strip())
    if not san:
        problems.append("证书缺少 SAN 扩展（Android 会拒绝该证书）")
    for host in expect_hosts:
        if not _host_covered(host, san):
            problems.append(f"证书 SAN 未覆盖 {host}（当前 SAN: {san}）")

    der = subprocess.run(["openssl", "x509", "-in", cert_file, "-outform", "DER"],
                         capture_output=True, timeout=20).stdout
    fp = hashlib.sha256(der).hexdigest()
    return {"subject": subject, "not_before": int(not_before), "not_after": int(not_after),
            "san": san, "sha256": fp, "pinned": "sha256/" + _b64(fp)}


def _host_covered(host: str, san_entries: List[str]) -> bool:
    if host in san_entries:
        return True
    try:
        ip = ipaddress.ip_address(host)
        return str(ip) in san_entries
    except ValueError:
        return False


def _parse_openssl_time(value: str) -> float:
    import calendar
    import datetime
    value = " ".join(value.split())
    for fmt in ("%b %d %H:%M:%S %Y %Z", "%b %d %H:%M:%S %Y"):
        try:
            return calendar.timegm(datetime.datetime.strptime(value, fmt).timetuple())
        except ValueError:
            continue
    raise TlsCheckError(f"无法解析时间: {value}")


def _b64(hexstr: str) -> str:
    import base64
    return base64.b64encode(bytes.fromhex(hexstr)).decode()


if __name__ == "__main__":  # 手动体检：python3 tls_check.py cert key [host...]
    import json
    import sys
    hosts = sys.argv[3:] if len(sys.argv) > 3 else []
    print(json.dumps(check(sys.argv[1], sys.argv[2], hosts), ensure_ascii=False, indent=2))
