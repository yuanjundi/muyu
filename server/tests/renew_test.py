#!/usr/bin/env python3
"""续期 + 设备绑定测试。

    python3 tests/renew_test.py --base https://localhost:28443 \
        --user mama --key "MUYU1.xxx.yyy" --otp 123456

验证：登录带设备指纹、令牌有效期、同设备续期、换设备续期被拒、续期后的令牌可用。
"""

from __future__ import annotations

import argparse
import base64
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import ec  # noqa: E402
from smoke_test import Client, FAIL, PASS, check, results  # noqa: E402

DEV_A = "a1b2c3d4e5f60718293a4b5c6d7e8f90a1b2c3d4e5f60718"
DEV_B = "f0e1d2c3b4a5968778695a4b3c2d1e0ff0e1d2c3b4a59687"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", required=True)
    ap.add_argument("--user", required=True)
    ap.add_argument("--key", required=True, help="MUYU1.<pkcs8>.<pub>")
    ap.add_argument("--otp", required=True)
    args = ap.parse_args(argv)

    parts = args.key.strip().split(".")
    if len(parts) != 3 or parts[0] != "MUYU1":
        print("激活码格式不对")
        return 2
    pkcs8 = base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4))
    pub = base64.urlsafe_b64decode(parts[2] + "=" * (-len(parts[2]) % 4))
    marker = pkcs8.find(b"\x02\x01\x01\x04\x20")
    if marker < 0:
        print("激活码解析失败")
        return 2
    d = int.from_bytes(pkcs8[marker + 5: marker + 37], "big")

    c = Client(args.base, args.user, d, pub)

    # --- 登录：带设备指纹 ---
    r = c.request("POST", "/api/v1/auth/login",
                  {"username": args.user, "otp": args.otp, "deviceId": DEV_A,
                   "client": "renew-test/1.0"}, token=False)
    check("登录成功", r.get("_status") == 200 and r.get("ok") is True,
          str(r.get("_status")) + " " + str(r.get("code", "")))
    if r.get("_status") != 200:
        c.close()
        return 1

    token = r.get("token", "")
    exp = int(r.get("expiresAt", 0))
    now = int(time.time())
    days = round((exp - now) / 86400)
    check("令牌有效期 ≈ 365 天", 300 <= days <= 400, f"{days} 天")
    check("服务端确认设备已绑定", r.get("deviceBound") is True, str(r.get("deviceBound")))
    c.token = token

    # --- 令牌可用 ---
    r = c.request("GET", "/api/v1/count")
    check("登录后令牌可用", r.get("_status") == 200 and r.get("ok") is True, str(r.get("_status")))

    # --- 同设备续期 ---
    time.sleep(1)
    r = c.request("POST", "/api/v1/auth/renew", {"deviceId": DEV_A})
    ok = r.get("_status") == 200 and r.get("ok") is True
    check("同设备续期成功", ok, str(r.get("_status")) + " " + str(r.get("code", "")))
    new_token = r.get("token", "")
    new_exp = int(r.get("expiresAt", 0))
    check("续期返回新令牌", bool(new_token) and new_token != token, new_token[:16] + "…")
    check("续期后到期时间往后推", new_exp >= exp, f"{new_exp - exp} 秒")

    # --- 新令牌可用 ---
    c.token = new_token
    r = c.request("GET", "/api/v1/count")
    check("续期后的令牌可用", r.get("_status") == 200 and r.get("ok") is True, str(r.get("_status")))

    # --- 换设备续期被拒 ---
    r = c.request("POST", "/api/v1/auth/renew", {"deviceId": DEV_B})
    check("换设备续期被拒", r.get("_status") == 403 and r.get("code") == "DEVICE_MISMATCH",
          f"{r.get('_status')} {r.get('code')}")

    # --- 设备指纹格式校验 ---
    r = c.request("POST", "/api/v1/auth/renew", {"deviceId": "ZZZZ"})
    check("非法设备指纹被拒", r.get("_status") == 400, f"{r.get('_status')} {r.get('code')}")

    # --- 没令牌不能续 ---
    r = c.request("POST", "/api/v1/auth/renew", {"deviceId": DEV_A}, token=False)
    check("无令牌续期被拒", r.get("_status") == 401, f"{r.get('_status')} {r.get('code')}")

    c.close()
    passed = sum(1 for s, _, _ in results if s == PASS)
    failed = sum(1 for s, _, _ in results if s == FAIL)
    print(f"\n{passed} passed, {failed} failed")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
