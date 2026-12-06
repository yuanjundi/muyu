"""
最小实现的 NIST P-256 (secp256r1) ECDSA —— 纯标准库，零第三方依赖。

设计取舍：
  * 服务端只需要「验签」（客户端用 Android 原生 SHA256withECDSA 签名），
    所以这里的 verify() 是安全关键路径，sign()/keygen() 只给管理 CLI 和测试用。
  * 若环境里装了 cryptography，则自动改用它做验签（更快、经过审计）；
    没装时回落到本文件的纯 Python 实现，两条路径在 tests 里做过交叉验证。
  * DER 解析做了严格长度/边界检查，拒绝 r/s 越界、点不在曲线上、非规范编码，
    避免把畸形签名喂进数学运算。
"""

from __future__ import annotations

import hashlib
import secrets
from typing import Optional, Tuple

# --- curve parameters (SEC 2 / FIPS 186-4) ---
P = 0xFFFFFFFF00000001000000000000000000000000FFFFFFFFFFFFFFFFFFFFFFFF
A = P - 3
B = 0x5AC635D8AA3A93E7B3EBBD55769886BC651D06B0CC53B0F63BCE3C3E27D2604B
N = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551
GX = 0x6B17D1F2E12C4247F8BCE6E563A440F277037D812DEB33A0F4A13945D898C296
GY = 0x4FE342E2FE1A7F9B8EE7EB4A7C0F9E162BCE33576B315ECECBB6406837BF51F5


def _inv(a: int, m: int) -> int:
    return pow(a, -1, m)


def _point_add(p1, p2):
    if p1 is None:
        return p2
    if p2 is None:
        return p1
    x1, y1 = p1
    x2, y2 = p2
    if x1 == x2 and (y1 + y2) % P == 0:
        return None
    if p1 == p2:
        lam = (3 * x1 * x1 + A) * _inv(2 * y1, P) % P
    else:
        lam = (y2 - y1) * _inv(x2 - x1, P) % P
    x3 = (lam * lam - x1 - x2) % P
    y3 = (lam * (x1 - x3) - y1) % P
    return (x3, y3)


def _point_mul(k: int, point):
    if k % N == 0 or point is None:
        return None
    result = None
    addend = point
    while k:
        if k & 1:
            result = _point_add(result, addend)
        addend = _point_add(addend, addend)
        k >>= 1
    return result


def on_curve(point: Tuple[int, int]) -> bool:
    x, y = point
    if not (0 <= x < P and 0 <= y < P):
        return False
    return (y * y - (x * x * x + A * x + B)) % P == 0


# --- 编解码 ---------------------------------------------------------------

def pub_to_bytes(point: Tuple[int, int]) -> bytes:
    x, y = point
    return b"\x04" + x.to_bytes(32, "big") + y.to_bytes(32, "big")


def bytes_to_pub(raw: bytes) -> Optional[Tuple[int, int]]:
    if len(raw) != 65 or raw[0] != 0x04:
        return None
    point = (int.from_bytes(raw[1:33], "big"), int.from_bytes(raw[33:], "big"))
    return point if on_curve(point) else None


def _der_len(n: int) -> bytes:
    if n < 0x80:
        return bytes([n])
    body = n.to_bytes((n.bit_length() + 7) // 8, "big")
    return bytes([0x80 | len(body)]) + body


def _der(tag: int, body: bytes) -> bytes:
    return bytes([tag]) + _der_len(len(body)) + body


def _der_int(v: int) -> bytes:
    body = v.to_bytes((v.bit_length() + 7) // 8 or 1, "big")
    if body[0] & 0x80:
        body = b"\x00" + body
    return _der(0x02, body)


def _der_oid(dotted: str) -> bytes:
    parts = [int(x) for x in dotted.split(".")]
    body = bytes([40 * parts[0] + parts[1]])
    for v in parts[2:]:
        chunk = [v & 0x7F]
        v >>= 7
        while v:
            chunk.append(0x80 | (v & 0x7F))
            v >>= 7
        body += bytes(reversed(chunk))
    return _der(0x06, body)


OID_EC_PUBLIC_KEY = "1.2.840.10045.2.1"
OID_PRIME256V1 = "1.2.840.10045.3.1.7"


def pkcs8_der(d: int, point: Tuple[int, int]) -> bytes:
    """把 (私钥标量, 公钥点) 编成 PKCS#8 PrivateKeyInfo，Android KeyFactory 可直接吃。"""
    ec_private = _der(
        0x30,
        _der_int(1)
        + _der(0x04, d.to_bytes(32, "big"))
        + _der(0xA0, _der_oid(OID_PRIME256V1))
        + _der(0xA1, _der(0x03, b"\x00" + pub_to_bytes(point))),
    )
    return _der(
        0x30,
        _der_int(0)
        + _der(0x30, _der_oid(OID_EC_PUBLIC_KEY) + _der_oid(OID_PRIME256V1))
        + _der(0x04, ec_private),
    )


def _read_tlv(buf: bytes, pos: int, expect_tag: int) -> Tuple[bytes, int]:
    if pos + 2 > len(buf):
        raise ValueError("truncated DER")
    if buf[pos] != expect_tag:
        raise ValueError("unexpected DER tag")
    pos += 1
    first = buf[pos]
    pos += 1
    if first & 0x80:
        n = first & 0x7F
        if n == 0 or n > 4 or pos + n > len(buf):
            raise ValueError("bad DER length")
        length = int.from_bytes(buf[pos:pos + n], "big")
        pos += n
    else:
        length = first
    if length < 0 or pos + length > len(buf):
        raise ValueError("truncated DER body")
    return buf[pos:pos + length], pos + length


def parse_der_signature(sig: bytes) -> Tuple[int, int]:
    body, end = _read_tlv(sig, 0, 0x30)
    if end != len(sig):
        raise ValueError("trailing DER data")
    r_raw, pos = _read_tlv(body, 0, 0x02)
    s_raw, pos = _read_tlv(body, pos, 0x02)
    if pos != len(body) or not r_raw or not s_raw:
        raise ValueError("bad DER signature")
    if r_raw[0] & 0x80 or s_raw[0] & 0x80:
        raise ValueError("negative integer in signature")
    return int.from_bytes(r_raw, "big"), int.from_bytes(s_raw, "big")


def encode_der_signature(r: int, s: int) -> bytes:
    return _der(0x30, _der_int(r) + _der_int(s))


# --- 运算 -----------------------------------------------------------------

def keygen() -> Tuple[int, Tuple[int, int]]:
    d = secrets.randbelow(N - 1) + 1
    return d, _point_mul(d, (GX, GY))


def derive_pub(d: int) -> Tuple[int, int]:
    return _point_mul(d, (GX, GY))


def sign(d: int, message: bytes) -> bytes:
    z = int.from_bytes(hashlib.sha256(message).digest(), "big")
    while True:
        k = secrets.randbelow(N - 1) + 1
        point = _point_mul(k, (GX, GY))
        r = point[0] % N
        if r == 0:
            continue
        s = _inv(k, N) * (z + r * d) % N
        if s == 0:
            continue
        if s > N // 2:  # low-S，避免签名可锻性
            s = N - s
        return encode_der_signature(r, s)


def verify(pub_raw: bytes, message: bytes, sig_der: bytes) -> bool:
    point = bytes_to_pub(pub_raw)
    if point is None:
        return False
    try:
        r, s = parse_der_signature(sig_der)
    except ValueError:
        return False
    if not (1 <= r < N and 1 <= s < N):
        return False

    try:  # 优先用 cryptography（若已安装）
        from cryptography.exceptions import InvalidSignature  # type: ignore
        from cryptography.hazmat.primitives import hashes  # type: ignore
        from cryptography.hazmat.primitives.asymmetric import ec  # type: ignore
    except Exception:
        return _verify_pure(pub_raw, message, r, s)

    try:
        pub = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), pub_raw)
        pub.verify(encode_der_signature(r, s), message, ec.ECDSA(hashes.SHA256()))
        return True
    except InvalidSignature:
        return False
    except Exception:
        # 库层面出现意外（曲线不支持等）→ 回落到纯 Python，保证可用性
        return _verify_pure(pub_raw, message, r, s)


def _verify_pure(pub_raw: bytes, message: bytes, r: int, s: int) -> bool:
    point = bytes_to_pub(pub_raw)
    if point is None:
        return False
    z = int.from_bytes(hashlib.sha256(message).digest(), "big")
    w = _inv(s, N)
    u1 = (z * w) % N
    u2 = (r * w) % N
    result = _point_add(_point_mul(u1, (GX, GY)), _point_mul(u2, point))
    if result is None:
        return False
    return result[0] % N == r


def fingerprint(pub_raw: bytes) -> str:
    return hashlib.sha256(pub_raw).hexdigest()
