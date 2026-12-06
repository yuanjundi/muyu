#!/usr/bin/env python3
"""手机端管理后台（/mapi/*）自测：令牌、签名、限流、锁账号、越权、过期、发布。

用法：
    python3 tests/mobile_admin_test.py

覆盖：
  1. 公网口 /admin 仍是 404，但 /mapi 能用（expose_on_public 关闭）
  2. 缺 X-Muyu-Client → 403；UA 是 python-urllib → 403
  3. 未带令牌 → 401；错密码 → 401；连错 5 次 → 429 锁定
  4. 登录成功：令牌 43 字符、expiresAt ≈ 30 天
  5. 签名：缺失 401 / 错误 403 / 时间戳过期 401 / nonce 重放 409
  6. 带签名的业务接口：summary / users / 建号 / 加减功德 / 详情 / 审计
  7. 令牌管理：列表、撤销；改密码后旧令牌 401 TOKEN_STALE
  8. 30 天到期：直接改库里 expires_at 过去 → 401 TOKEN_EXPIRED
  9. SQL 注入式输入只被当参数（账号校验拦下），服务不崩
 10. 手机端发布 APK + 推送（大 body 走 /mapi/publish）
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

PASS = 0
FAIL = 0

CLIENT = "admin-android/1.0.0 (android; sdk 34)"
UA = ("Mozilla/5.0 (Linux; Android 13; Pixel 7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/122.0 Mobile Safari/537.36")


def check(name: str, ok: bool, detail: str = "") -> None:
    global PASS, FAIL
    if ok:
        PASS += 1
        print(f"  \033[32m✓\033[0m {name}")
    else:
        FAIL += 1
        print(f"  \033[31m✗\033[0m {name}  {detail}")


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class Client:
    def __init__(self, base: str):
        self.base = base
        self.ctx = ssl.create_default_context()
        self.ctx.check_hostname = False
        self.ctx.verify_mode = ssl.CERT_NONE
        self.token = ""

    def raw(self, method: str, path: str, body: bytes | None = None,
            headers: dict | None = None):
        req = urllib.request.Request(self.base + path, data=body, method=method)
        req.add_header("User-Agent", UA)
        for k, v in (headers or {}).items():
            req.add_header(k, v)
        try:
            with urllib.request.urlopen(req, timeout=20, context=self.ctx) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()

    def sign_headers(self, method: str, path: str, body: bytes,
                     token: str = "", ts: int | None = None,
                     nonce: str | None = None) -> dict:
        tok = token or self.token
        stamp = int(time.time()) if ts is None else ts
        non = nonce or secrets.token_urlsafe(18)
        msg = "%s\n%s\n%d\n%s\n%s" % (method, path, stamp, non,
                                      hashlib.sha256(body).hexdigest())
        sig = hmac.new(tok.encode(), msg.encode(), hashlib.sha256).hexdigest()
        return {
            "X-Muyu-Client": CLIENT,
            "Authorization": "Bearer " + tok,
            "X-Muyu-Ts": str(stamp),
            "X-Muyu-Nonce": non,
            "X-Muyu-Sign": sig,
            "Content-Type": "application/json",
        }

    def call(self, method: str, path: str, obj=None, signed: bool = True,
             headers: dict | None = None, raw_body: bytes | None = None):
        body = raw_body
        if obj is not None:
            body = json.dumps(obj, ensure_ascii=False).encode()
        hd = {"X-Muyu-Client": CLIENT, "Content-Type": "application/json"}
        if raw_body is not None:
            hd = {"X-Muyu-Client": CLIENT,
                  "Content-Type": "application/vnd.android.package-archive"}
        if signed:
            hd.update(self.sign_headers(method, path, body or b""))
        hd.update(headers or {})
        status, raw = self.raw(method, path, body, hd)
        try:
            return status, json.loads(raw)
        except Exception:
            return status, {"raw": raw[:300].decode("utf-8", "replace")}


def main() -> int:
    tmp = tempfile.mkdtemp(prefix="muyu-mapi-test-")
    port = free_port()
    cert, key = os.path.join(tmp, "c.crt"), os.path.join(tmp, "c.key")
    subprocess.run(["openssl", "req", "-x509", "-newkey", "ec",
                    "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes",
                    "-keyout", key, "-out", cert, "-days", "2",
                    "-subj", "/CN=localhost",
                    "-addext", "subjectAltName=DNS:localhost,IP:127.0.0.1"],
                   check=True, capture_output=True)

    cfg = {
        "host": "127.0.0.1", "port": port,
        "cert_file": cert, "key_file": key,
        "db_path": os.path.join(tmp, "state", "t.db"),
        "state_dir": os.path.join(tmp, "state"),
        "update": {"dir": os.path.join(tmp, "update"), "file": "muyu.apk"},
        "expect_hosts": ["localhost", "127.0.0.1"],
        "public_url": f"https://127.0.0.1:{port}",
        "max_body_bytes": 8192,
        "log": {"file": os.path.join(tmp, "logs", "s.log"), "level": "DEBUG",
                "max_bytes": 1 << 20, "backups": 1},
        "admin": {"session_ttl": 3600, "password_file": "admin.json",
                  "max_upload_bytes": 8 << 20},
        "security": {"expected_cn": "yuanjundi", "trusted_fingerprints": [],
                     "block_on_signature_mismatch": False, "block_on_high_risk": False},
        "special_login": ["3498542"],
    }
    cfg_path = os.path.join(tmp, "config.json")
    with open(cfg_path, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh)

    os.makedirs(os.path.join(tmp, "logs"), exist_ok=True)
    srv_out = open(os.path.join(tmp, "logs", "srv_stdout.log"), "wb")
    proc = subprocess.Popen([sys.executable, os.path.join(ROOT, "muyu_server.py"),
                             "--config", cfg_path],
                            stdout=srv_out, stderr=subprocess.STDOUT,
                            env=dict(os.environ, PYTHONUNBUFFERED="1"))
    base = f"https://127.0.0.1:{port}"
    c = Client(base)
    try:
        for _ in range(60):
            try:
                if c.raw("GET", "/api/v1/health")[0] == 200:
                    break
            except Exception:
                pass
            time.sleep(0.2)
        else:
            srv_out.flush()
            print("服务起不来")
            return 1

        print("\n[1] 公网口只开放 /mapi")
        st, _ = c.raw("GET", "/admin")
        check("GET /admin 仍 404", st == 404, str(st))
        st, _ = c.raw("GET", "/admin/api/summary")
        check("GET /admin/api/summary 仍 404", st == 404, str(st))

        print("\n[2] 客户端指纹（挡脚本爬虫）")
        st, d = c.call("POST", "/mapi/login", {"username": "a", "password": "b"},
                       signed=False, headers={"X-Muyu-Client": ""})
        check("缺 X-Muyu-Client → 403", st == 403, str(st))
        st, d = c.call("POST", "/mapi/login", {"username": "a", "password": "b"},
                       signed=False, headers={"User-Agent": "python-urllib/3.13"})
        check("UA=python-urllib → 403", st == 403, str(st))

        print("\n[3] 登录")
        # 首次启动会自动生成账号密码，日志里有
        time.sleep(0.3)
        pwd, user = None, "admin"
        log_path = cfg["log"]["file"]
        if os.path.isfile(log_path):
            for line in open(log_path, encoding="utf-8", errors="replace"):
                if "初始密码：" in line:
                    pwd = line.strip().split("：")[-1]
        if not pwd:
            subprocess.run([sys.executable, os.path.join(ROOT, "admin.py"),
                            "--config", cfg_path, "set-password",
                            "--user", "tester", "test-pass-1234"],
                           check=True, capture_output=True)
            pwd, user = "test-pass-1234", "tester"
        check("拿到后台密码", bool(pwd))

        st, d = c.call("POST", "/mapi/login",
                       {"username": user, "password": "wrong", "device": "Pixel 7"},
                       signed=False)
        check("错密码 → 401", st == 401, str(st))
        check("错误信息不透露账号是否存在", "不正确" in str(d.get("message")), str(d)[:120])

        st, d = c.call("POST", "/mapi/login",
                       {"username": user, "password": pwd, "device": "Pixel 7"},
                       signed=False)
        check("正确密码 → 200 下发令牌", st == 200 and bool(d.get("token")), str(d)[:160])
        c.token = d.get("token", "")
        ttl = int(d.get("expiresAt") or 0) - int(time.time())
        check("令牌有效期约 30 天", 29 * 86400 < ttl <= 30 * 86400 + 60, str(ttl))
        check("令牌长度 ≥ 40", len(c.token) >= 40, str(len(c.token)))

        print("\n[3b] 特殊测试号 · MFA 展示")
        import sqlite3 as _sq
        import base64 as _b64
        import ec as _ec
        _conn = _sq.connect(cfg["db_path"])
        _d, _pt = _ec.keygen()
        _pub = _b64.b64encode(_ec.pub_to_bytes(_pt)).decode()
        _conn.execute("INSERT INTO users(username, phone, note, pubkey, created_at) "
                      "VALUES('mfauser', '3498542', 'mfa', ?, 0)", (_pub,))
        _conn.commit()
        _conn.close()
        st, d = c.call("GET", "/mapi/special")
        items = d.get("items") or []
        check("GET /mapi/special 200", st == 200, str(st))
        check("返回特殊号 3498542",
              any(str(it.get("phone")) == "3498542" for it in items), str(items)[:200])
        mfa = next((str(it.get("mfa")) for it in items
                    if str(it.get("phone")) == "3498542"), "")
        check("MFA 为 6 位数字", len(mfa) == 6 and mfa.isdigit(), mfa)
        check("带上绑定的账号名", any(it.get("username") == "mfauser" for it in items),
              str(items)[:200])
        st, _ = c.raw("GET", "/mapi/special")
        check("不带令牌/签名访问被拒", st in (401, 403), str(st))

        # 反馈：电脑端有，手机端必须同步（用户要求）
        st, d = c.call("GET", "/mapi/feedback/list")
        check("GET /mapi/feedback/list 200", st == 200, str(st))
        check("返回 items 列表", isinstance(d.get("items"), list), str(d)[:100])
        st, d = c.call("GET", "/mapi/feedback/detail?id=99999")
        check("不存在的反馈 → 404", st == 404, str(st))
        st, d = c.call("GET", "/mapi/feedback/file?id=1&f=../x")
        check("附件名含路径穿越被拒", st in (400, 404), str(st))
        st, d = c.call("POST", "/mapi/feedback/status", {"id": 1, "status": "done"})
        check("标记状态接口需鉴权且不崩", st in (200, 404), str(st))

        print("\n[4] 请求签名")
        st, d = c.call("GET", "/mapi/session", signed=False)
        check("不带签名 → 401", st == 401, str(st))
        bad = c.sign_headers("GET", "/mapi/session", b"")
        bad["X-Muyu-Sign"] = "0" * 64
        st, d = c.raw("GET", "/mapi/session", None, bad)
        check("签名错误 → 403", st == 403, str(st))
        old = c.sign_headers("GET", "/mapi/session", b"", ts=int(time.time()) - 3600)
        st, _ = c.raw("GET", "/mapi/session", None, old)
        check("时间戳过期 → 401", st == 401, str(st))
        non = secrets.token_urlsafe(18)
        h1 = c.sign_headers("GET", "/mapi/session", b"", nonce=non)
        h2 = c.sign_headers("GET", "/mapi/session", b"", nonce=non)
        st1, _ = c.raw("GET", "/mapi/session", None, h1)
        st2, _ = c.raw("GET", "/mapi/session", None, h2)
        check("首次签名通过 + 同 nonce 重放 → 409", st1 == 200 and st2 == 409,
              f"{st1}/{st2}")
        st, d = c.raw("GET", "/mapi/session", None,
                      {"X-Muyu-Client": CLIENT, "Authorization": "Bearer " + "x" * 43,
                       "X-Muyu-Ts": str(int(time.time())), "X-Muyu-Nonce": "abcdefgh",
                       "X-Muyu-Sign": "0" * 64})
        check("伪造令牌 → 401", st == 401, str(st))

        print("\n[5] 业务接口（复用 Web 后台实现）")
        st, d = c.call("GET", "/mapi/summary")
        check("summary 200", st == 200 and d.get("ok"), str(d)[:120])
        st, d = c.call("POST", "/mapi/user/create",
                       {"username": "mtest", "note": "手机端建的"})
        check("建号 200", st == 200 and d.get("ok"), str(d)[:160])
        st, d2 = c.call("GET", "/mapi/users")
        names = [u["username"] for u in d2.get("users", [])]
        check("列表里能看到新账号", "mtest" in names, str(names))

        st, d = c.call("POST", "/mapi/user/adjust",
                       {"username": "mtest", "delta": 500})
        check("加功德 500", st == 200 and d.get("merit") == 500, str(d)[:160])
        st, d = c.call("POST", "/mapi/user/coins",
                       {"username": "mtest", "delta": 7})
        check("单独加金币 7", st == 200 and d.get("coins") == 12, str(d)[:160])

        st, d = c.call("GET", "/mapi/user/detail?name=mtest")
        check("用户详情 200", st == 200 and d.get("user", {}).get("username") == "mtest",
              str(d)[:160])
        st, d = c.call("GET", "/mapi/audit?limit=20")
        events = [x["event"] for x in d.get("audit", [])]
        check("审计里有 admin_login", "admin_login" in events, str(events[:6]))

        print("\n[6] 注入与越权")
        st, d = c.call("POST", "/mapi/user/adjust",
                       {"username": "mtest' OR '1'='1", "delta": 1})
        check("注入式账号被格式校验拦下", st == 400, str(d)[:120])
        st, d = c.call("GET", "/mapi/user/detail?name=" + urllib.parse.quote("x' OR 1=1--"))
        check("注入式查询参数 → 400/404 且服务正常",
              st in (400, 404), str(st))
        st, d = c.call("GET", "/mapi/summary")
        check("注入尝试后服务仍正常", st == 200, str(st))
        # 未带令牌访问任何业务接口都必须是 401
        st, _ = c.raw("GET", "/mapi/users",
                      None, {"X-Muyu-Client": CLIENT, "X-Muyu-Ts": "1",
                             "X-Muyu-Nonce": "x", "X-Muyu-Sign": "y"})
        check("无令牌访问 users → 401", st == 401, str(st))

        print("\n[7] 令牌管理")
        st, d = c.call("GET", "/mapi/tokens")
        toks = d.get("tokens", [])
        check("能列出令牌且标出当前", st == 200 and any(t.get("current") for t in toks),
              str(toks)[:200])
        st, d = c.call("POST", "/mapi/tokens/revoke",
                       {"id": [t for t in toks if not t.get("current")][0]["id"]
                        if len(toks) > 1 else "deadbeefdeadbeef"})
        check("吊销接口可用", st == 200, str(d)[:120])
        st, _ = c.call("GET", "/mapi/session")
        check("自己的令牌没被误吊销", st == 200, str(st))

        print("\n[8] 改密码 → 旧令牌立即失效")
        st, d = c.call("POST", "/mapi/password",
                       {"old": pwd, "new": "new-pass-9527", "username": user})
        check("改密码 200", st == 200, str(d)[:160])
        st, d = c.call("GET", "/mapi/summary")
        # 改密码会先 bump pwdv（TOKEN_STALE），再把手机端令牌统一吊销（TOKEN_REVOKED），
        # 两种都是「必须重新登录」，这里都认。
        check("旧令牌立即失效（STALE / REVOKED）",
              st == 401 and d.get("code") in ("TOKEN_STALE", "TOKEN_REVOKED"),
              str(d)[:160])
        st, d = c.call("POST", "/mapi/login",
                       {"username": user, "password": "new-pass-9527",
                        "device": "Pixel 7"}, signed=False)
        check("新密码可登录", st == 200 and bool(d.get("token")), str(d)[:120])
        c.token = d.get("token", "")

        print("\n[9] 30 天到期")
        import sqlite3
        conn = sqlite3.connect(cfg["db_path"])
        conn.execute("UPDATE admin_tokens SET expires_at=?", (int(time.time()) - 1,))
        conn.commit()
        conn.close()
        st, d = c.call("GET", "/mapi/summary")
        check("过期令牌 → 401 TOKEN_EXPIRED",
              st == 401 and d.get("code") == "TOKEN_EXPIRED", str(d)[:160])
        st, d = c.call("POST", "/mapi/login",
                       {"username": user, "password": "new-pass-9527",
                        "device": "Pixel 7"}, signed=False)
        c.token = d.get("token", "")
        check("重新登录成功", st == 200 and bool(c.token), str(d)[:100])

        print("\n[10] 手机端发布 APK + 推送")
        import zipfile
        apk_path = os.path.join(tmp, "m.apk")
        with zipfile.ZipFile(apk_path, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("classes.dex", b"dex\n035\x00" + os.urandom(200 * 1024))
            z.writestr("AndroidManifest.xml", b"\x03\x00\x08\x00\x00\x00")
        apk_bytes = open(apk_path, "rb").read()
        q = "?code=99&name=9.9.9&notes=" + urllib.parse.quote("手机端发布测试")
        st, d = c.call("POST", "/mapi/publish" + q, signed=True, raw_body=apk_bytes)
        check("上传 APK 200", st == 200 and d.get("release", {}).get("versionCode") == 99,
              str(d)[:200])
        st, d = c.call("POST", "/mapi/push",
                       {"message": "手机端推送", "force": False})
        check("推送 200", st == 200 and d.get("push", {}).get("versionCode") == 99,
              str(d)[:160])
        st, d = c.call("GET", "/api/v1/app/latest")
        check("客户端能看到新版本", d.get("versionCode") == 99, str(d)[:120])

        print("\n[11] 连续错密码锁账号")
        c2 = Client(base)
        codes = []
        for i in range(7):
            st, _ = c2.call("POST", "/mapi/login",
                            {"username": user, "password": "wrong%d" % i,
                             "device": "hammer"}, signed=False)
            codes.append(st)
        check("5 次后开始 429", codes.count(429) >= 1, str(codes))
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()
        srv_out.close()
        shutil.rmtree(tmp, ignore_errors=True)

    print("\n结果：%d 通过，%d 失败" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
