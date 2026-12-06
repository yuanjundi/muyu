#!/usr/bin/env python3
"""过期令牌「宽限期续期」测试。

必须在 NAS 上以服务账号身份运行（要读 state/secret.key、要改库）：

    sudo -u muyu python3 grace_test.py --base https://127.0.0.1:28443 \
        --user tmpdev --key "MUYU1.xxx" --otp 123456 \
        --state ./state --db ./state/muyu.db

验证两件事：
  1. 令牌已经过期 10 天，但会话还在宽限期（30 天）内 → 凭私钥可以续上
  2. 会话过期超过宽限期 → 必须重新找管理员要验证码
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import os
import sqlite3
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, os.path.join(HERE, "..", "server"))

import ec  # noqa: E402
from smoke_test import Client, FAIL, PASS, check, results  # noqa: E402

DEV_A = "a1b2c3d4e5f60718293a4b5c6d7e8f90a1b2c3d4e5f60718"


def b64u(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def b64u_dec(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def make_token(secret: bytes, uid: int, sid: str, exp: int) -> str:
    payload = json.dumps({"uid": uid, "sid": sid, "iat": exp - 60, "exp": exp},
                         separators=(",", ":")).encode()
    body = b64u(payload)
    sig = hmac.new(secret, body.encode(), hashlib.sha256).digest()
    return body + "." + b64u(sig)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", required=True)
    ap.add_argument("--user", required=True)
    ap.add_argument("--key", required=True)
    ap.add_argument("--otp", required=True)
    ap.add_argument("--state", required=True)
    ap.add_argument("--db", required=True)
    args = ap.parse_args(argv)

    parts = args.key.strip().split(".")
    pkcs8 = base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4))
    pub = base64.urlsafe_b64decode(parts[2] + "=" * (-len(parts[2]) % 4))
    marker = pkcs8.find(b"\x02\x01\x01\x04\x20")
    d = int.from_bytes(pkcs8[marker + 5: marker + 37], "big")

    c = Client(args.base, args.user, d, pub)
    r = c.request("POST", "/api/v1/auth/login",
                  {"username": args.user, "otp": args.otp, "deviceId": DEV_A},
                  token=False)
    check("登录成功", r.get("_status") == 200, str(r.get("_status")))
    if r.get("_status") != 200:
        return 1

    token = r.get("token", "")
    payload = json.loads(b64u_dec(token.split(".")[0]))
    sid, uid = payload["sid"], int(payload["uid"])
    c.close()

    with open(os.path.join(args.state, "secret.key"), "r") as fh:
        secret = bytes.fromhex(fh.read().strip())

    # --- 1) 令牌过期 10 天，会话仍在宽限期内 ---
    expired_token = make_token(secret, uid, sid, int(time.time()) - 10 * 86400)
    c2 = Client(args.base, args.user, d, pub)
    c2.token = expired_token
    r = c2.request("GET", "/api/v1/count")
    check("过期令牌不能直接访问业务接口", r.get("_status") == 401 and r.get("code") == "TOKEN_EXPIRED",
          f"{r.get('_status')} {r.get('code')}")

    r = c2.request("POST", "/api/v1/auth/renew", {"deviceId": DEV_A})
    check("过期 10 天仍可在宽限期内续期", r.get("_status") == 200 and r.get("ok") is True,
          f"{r.get('_status')} {r.get('code', '')}")
    if r.get("_status") == 200:
        c2.token = r.get("token", "")
        rr = c2.request("GET", "/api/v1/count")
        check("续期后立刻能正常访问", rr.get("_status") == 200, str(rr.get("_status")))

    # --- 2) 会话过期超过宽限期 ---
    conn = sqlite3.connect(args.db, timeout=10)
    conn.execute("UPDATE sessions SET expires_at=? WHERE sid=?",
                 (int(time.time()) - 40 * 86400, sid))
    conn.commit()
    conn.close()

    r = c2.request("POST", "/api/v1/auth/renew", {"deviceId": DEV_A})
    check("超过宽限期必须重新登录", r.get("_status") == 401 and r.get("code") == "TOKEN_REVOKED",
          f"{r.get('_status')} {r.get('code')}")

    c2.close()
    passed = sum(1 for s, _, _ in results if s == PASS)
    failed = sum(1 for s, _, _ in results if s == FAIL)
    print(f"\n{passed} passed, {failed} failed")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
