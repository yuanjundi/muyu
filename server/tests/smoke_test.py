#!/usr/bin/env python3
"""端到端冒烟测试：可以打本机实例，也可以直接打 NAS。

    python3 tests/smoke_test.py --base https://127.0.0.1:28443 \
        --user mama --key "MUYU1.xxx.yyy" --otp 123456

覆盖：健康检查、证书指纹、登录、计数同步、幂等重放、签名错误、
      时间戳偏移、nonce 重放、归零乐观锁、限流不误伤正常敲击。
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import http.client
import json
import os
import secrets
import ssl
import sys
import time
import urllib.parse

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import ec  # noqa: E402

PASS, FAIL = "PASS", "FAIL"
results = []


def check(name, condition, detail=""):
    results.append((PASS if condition else FAIL, name, detail))
    print(f"[{PASS if condition else FAIL}] {name}" + (f"  ({detail})" if detail else ""))
    return condition


class Client:
    def __init__(self, base: str, username: str, private_d: int, pub: bytes, pin: str = ""):
        u = urllib.parse.urlparse(base)
        self.host = u.hostname
        self.port = u.port or 443
        self.username = username
        self.d = private_d
        self.pub = pub
        self.token = ""
        self.ctx = ssl.create_default_context()
        self.ctx.check_hostname = False
        self.ctx.verify_mode = ssl.CERT_NONE  # 自签证书：测试里靠指纹比对
        self.pin = pin
        self.conn = None

    def _connect(self):
        if self.conn is None:
            self.conn = http.client.HTTPSConnection(self.host, self.port, context=self.ctx, timeout=15)
        return self.conn

    def close(self):
        if self.conn:
            self.conn.close()
            self.conn = None

    def request(self, method, path, payload=None, *, sign=True, ts=None, nonce=None,
                token=True, raw_body=None):
        body = raw_body if raw_body is not None else (
            json.dumps(payload, separators=(",", ":")).encode() if payload is not None else b"")
        ts = int(time.time()) if ts is None else ts
        nonce = nonce or secrets.token_urlsafe(18)
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if sign:
            canonical = "\n".join(["MUYU1", method, path, str(ts), nonce,
                                   hashlib.sha256(body).hexdigest()]).encode()
            sig = base64.b64encode(ec.sign(self.d, canonical)).decode()
            headers.update({
                "X-Muyu-User": self.username,
                "X-Muyu-Ts": str(ts),
                "X-Muyu-Nonce": nonce,
                "X-Muyu-Sig": sig,
            })
        if token and self.token:
            headers["Authorization"] = "Bearer " + self.token
        conn = self._connect()
        try:
            conn.request(method, path, body=body, headers=headers)
            resp = conn.getresponse()
            data = resp.read()
        except Exception:
            self.conn = None
            raise
        try:
            parsed = json.loads(data)
        except Exception:
            parsed = {"_raw": data[:200].decode("utf-8", "replace")}
        parsed["_status"] = resp.status
        parsed["_headers"] = dict(resp.getheaders())
        if resp.status >= 400:
            self.close()
        return parsed


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", required=True)
    ap.add_argument("--user", required=True)
    ap.add_argument("--key", required=True, help="MUYU1.<pkcs8>.<pub>")
    ap.add_argument("--otp", required=True)
    ap.add_argument("--expect-pin", default="")
    args = ap.parse_args(argv)

    parts = args.key.strip().split(".")
    if len(parts) != 3 or parts[0] != "MUYU1":
        print("激活码格式不对，应为 MUYU1.<pkcs8>.<pub>")
        return 2
    pkcs8 = base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4))
    pub = base64.urlsafe_b64decode(parts[2] + "=" * (-len(parts[2]) % 4))

    # 从 PKCS#8 里抠私钥标量 d：ECPrivateKey = SEQUENCE{ INTEGER 1, OCTET STRING d(32), ... }
    marker = pkcs8.find(b"\x02\x01\x01\x04\x20")
    if marker < 0:
        print("激活码解析失败")
        return 2
    d = int.from_bytes(pkcs8[marker + 5: marker + 37], "big")
    if ec.pub_to_bytes(ec.derive_pub(d)) != pub:
        print("激活码自校验失败：私钥与公钥不匹配")
        return 2

    c = Client(args.base, args.user, d, pub, args.expect_pin)

    # 1. 健康检查 + 证书指纹
    r = c.request("GET", "/api/v1/health", sign=False, token=False)
    check("health 200", r.get("_status") == 200 and r.get("ok") is True, str(r.get("_status")))
    r = c.request("GET", "/api/v1/tls", sign=False, token=False)
    pin = r.get("sha256", "")
    check("tls 指纹可读", bool(pin), pin[:16] + "…")
    if args.expect_pin:
        check("证书指纹与预期一致", pin.replace(":", "").lower() == args.expect_pin.replace(":", "").lower(),
              pin[:16] + "…")
    cert = c._connect().sock.getpeercert(binary_form=True)
    local_pin = hashlib.sha256(cert).hexdigest()
    check("本地计算指纹 == 服务端自报", local_pin == pin, local_pin[:16] + "…")

    # 2. 登录
    r = c.request("POST", "/api/v1/auth/login", {"username": args.user, "otp": args.otp})
    ok = r.get("_status") == 200 and r.get("ok") is True
    check("一次性验证码登录成功", ok, str(r.get("message") or ""))
    if not ok:
        return 1
    c.token = r["token"]
    base_count = int(r["user"]["count"])
    base_rev = int(r["user"]["rev"])

    # 3. 同一验证码不能二次使用
    r2 = c.request("POST", "/api/v1/auth/login", {"username": args.user, "otp": args.otp})
    check("验证码不可复用", r2.get("code") in ("BAD_OTP", "RATE_LIMITED"), str(r2.get("code")))

    # 4. 拉取计数
    r = c.request("GET", "/api/v1/count")
    check("拉取计数", r.get("_status") == 200 and int(r["count"]) == base_count,
          f"count={r.get('count')}")

    # 5. 单次敲击
    op1 = secrets.token_urlsafe(12)
    r = c.request("POST", "/api/v1/count/sync", {"ops": [{"id": op1, "delta": 1, "ts": int(time.time())}]})
    check("上传 1 次敲击", r.get("_status") == 200 and int(r["count"]) == base_count + 1,
          f"count={r.get('count')}")

    # 6. 同一 op 重放：幂等
    r = c.request("POST", "/api/v1/count/sync", {"ops": [{"id": op1, "delta": 1, "ts": int(time.time())}]})
    check("重传同一 op 不重复计数", int(r["count"]) == base_count + 1, f"count={r.get('count')}")

    # 7. 批量 20 次
    ops = [{"id": secrets.token_urlsafe(12), "delta": 1, "ts": int(time.time())} for _ in range(20)]
    r = c.request("POST", "/api/v1/count/sync", {"ops": ops})
    check("批量 20 次敲击", int(r["count"]) == base_count + 21 and r.get("accepted") == 20,
          f"count={r.get('count')} accepted={r.get('accepted')}")
    check("服务端回执列出全部 op", set(r.get("acked", [])) == {o["id"] for o in ops})

    # 8. 非法 delta
    r = c.request("POST", "/api/v1/count/sync",
                  {"ops": [{"id": secrets.token_urlsafe(12), "delta": 999, "ts": int(time.time())}]})
    check("拒绝 delta != 1", r.get("_status") == 400, str(r.get("code")))

    # 9. 缺签名头
    r = c.request("POST", "/api/v1/count/sync", {"ops": []}, sign=False)
    check("拒绝未签名请求", r.get("_status") == 401, str(r.get("code")))

    # 10. 错误签名
    good = c.d
    c.d = (good + 1) % ec.N
    r = c.request("POST", "/api/v1/count/sync", {"ops": []})
    c.d = good
    check("拒绝错误签名", r.get("_status") == 401 and r.get("code") == "BAD_SIGNATURE",
          str(r.get("code")))

    # 11. 时间戳偏移
    r = c.request("GET", "/api/v1/count", ts=int(time.time()) - 3600)
    check("拒绝过期时间戳", r.get("_status") == 401 and r.get("code") == "CLOCK_SKEW",
          str(r.get("code")))

    # 12. nonce 重放
    fixed = secrets.token_urlsafe(18)
    r1 = c.request("GET", "/api/v1/count", nonce=fixed)
    r2 = c.request("GET", "/api/v1/count", nonce=fixed)
    check("拒绝 nonce 重放", r2.get("_status") == 401 and r2.get("code") == "REPLAY",
          str(r2.get("code")))

    # 13. 坏 token
    saved = c.token
    c.token = "AAAA.BBBB"
    r = c.request("GET", "/api/v1/count")
    check("拒绝伪造 token", r.get("_status") == 401, str(r.get("code")))
    c.token = saved

    # 14. 触发 CSRF 类跨路径签名（用别的 path 的签名打当前 path）
    ts = int(time.time())
    nonce = secrets.token_urlsafe(18)
    canonical = "\n".join(["MUYU1", "GET", "/api/v1/other", str(ts), nonce,
                           hashlib.sha256(b"").hexdigest()]).encode()
    sig = base64.b64encode(ec.sign(c.d, canonical)).decode()
    conn = c._connect()
    conn.request("GET", "/api/v1/count", headers={
        "X-Muyu-User": args.user, "X-Muyu-Ts": str(ts), "X-Muyu-Nonce": nonce,
        "X-Muyu-Sig": sig, "Authorization": "Bearer " + c.token})
    resp = conn.getresponse()
    body = json.loads(resp.read())
    check("签名与路径绑定", resp.status == 401 and body.get("code") == "BAD_SIGNATURE",
          str(body.get("code")))

    # 15. 归零乐观锁：错误 rev 冲突
    r = c.request("POST", "/api/v1/count/reset", {"expectedRev": 1})
    check("归零需要正确 rev", r.get("_status") == 409 and "count" in r, str(r.get("code")))

    r = c.request("GET", "/api/v1/count")
    cur_rev = int(r["rev"])
    r = c.request("POST", "/api/v1/count/reset", {"expectedRev": cur_rev})
    check("归零成功", r.get("_status") == 200 and int(r["count"]) == 0, f"count={r.get('count')}")

    # 16. 归零后旧 op 重放不会复活计数
    r = c.request("POST", "/api/v1/count/sync", {"ops": [{"id": op1, "delta": 1, "ts": int(time.time())}]})
    check("归零后旧 op 不复活", int(r["count"]) == 0, f"count={r.get('count')}")

    # 17. 正常连击速率不被限流（30 次自由节奏）
    ok_count = 0
    for _ in range(30):
        r = c.request("POST", "/api/v1/count/sync",
                      {"ops": [{"id": secrets.token_urlsafe(12), "delta": 1, "ts": int(time.time())}]})
        if r.get("_status") == 200:
            ok_count += 1
            c.close()
    check("30 次连击全部成功", ok_count == 30, f"{ok_count}/30")

    # 18. 超大 body
    big = {"ops": [], "pad": "x" * 9000}
    r = c.request("POST", "/api/v1/count/sync", big)
    check("拒绝超大请求体", r.get("_status") in (400, 413), str(r.get("_status")))

    # 19. 退登后 token 作废
    r = c.request("POST", "/api/v1/auth/logout", {})
    check("登出成功", r.get("_status") == 200, str(r.get("code")))
    r = c.request("GET", "/api/v1/count")
    check("登出后 token 失效", r.get("_status") == 401, str(r.get("code")))

    c.close()
    passed = sum(1 for r in results if r[0] == PASS)
    print(f"\n===== {passed}/{len(results)} 通过 =====")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
