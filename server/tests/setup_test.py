#!/usr/bin/env python3
"""首次初始化向导自测：全新实例 → 必须走向导 → 完成后才能登录。

覆盖：
  1. 全新实例 setup/status → needed=true
  2. 未初始化时登录后台 → 401（没有凭证）
  3. 未初始化时手机端登录 / 任意管理接口 → 409 SETUP_REQUIRED
  4. setup 缺 CSRF 头 → 403
  5. setup 弱密码 / 非法账号 → 400
  6. setup 成功 → 200 + cookie + 匹配池写入配置
  7. 再查 status → needed=false
  8. 用设好的账号密码登录 → 200
  9. 重复 setup → 409
 10. 初始化后手机端登录恢复为正常鉴权（错误密码 401，不是 409）
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

PASS = 0
FAIL = 0
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/122.0 Safari/537.36")
# 手机端只认木鱼管理 App：必须带这个头，否则 403（与业务逻辑无关）
APP_HEADERS = {"X-Muyu-Client": "admin-android/1.2.9"}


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
        self.cookie = ""

    def call(self, method: str, path: str, body: bytes | None = None,
             headers: dict | None = None, admin: bool = True, ua: str = UA):
        req = urllib.request.Request(self.base + path, data=body, method=method)
        req.add_header("User-Agent", ua)
        # 显式短连接：测试连续打请求，keep-alive 会把同 IP 并发数顶到限流阈值
        req.add_header("Connection", "close")
        for k, v in (headers or {}).items():
            req.add_header(k, v)
        if self.cookie:
            req.add_header("Cookie", self.cookie)
        if admin and method == "POST":
            req.add_header("X-Muyu-Admin", "1")
        kw = {} if self.base.startswith("http://") else {"context": self.ctx}
        try:
            with urllib.request.urlopen(req, timeout=15, **kw) as resp:
                raw = resp.read()
                set_cookie = resp.headers.get("Set-Cookie")
                if set_cookie and set_cookie.startswith("muyu_admin="):
                    self.cookie = set_cookie.split(";")[0]
                return resp.status, raw
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()
        finally:
            time.sleep(0.06)   # 让服务端把上一个连接彻底回收

    def j(self, method: str, path: str, obj=None, **kw):
        body = None if obj is None else json.dumps(obj).encode()
        hdrs = dict(kw.pop("headers", {}) or {})
        if body:
            hdrs["Content-Type"] = "application/json"
        status, raw = self.call(method, path, body, hdrs or None, **kw)
        try:
            return status, json.loads(raw)
        except Exception:
            return status, {"raw": raw[:300]}


def main() -> int:
    tmp = tempfile.mkdtemp(prefix="muyu-setup-test-")
    port, http_port = free_port(), free_port()
    cert, key = os.path.join(tmp, "c.crt"), os.path.join(tmp, "c.key")
    subprocess.run(["openssl", "req", "-x509", "-newkey", "ec",
                    "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes",
                    "-keyout", key, "-out", cert, "-days", "2",
                    "-subj", "/CN=localhost",
                    "-addext", "subjectAltName=DNS:localhost,IP:127.0.0.1"],
                   check=True, capture_output=True)

    cfg_path = os.path.join(tmp, "config.json")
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
                  "max_upload_bytes": 8 << 20,
                  "http_host": "127.0.0.1", "http_port": http_port,
                  "expose_on_public": True},
        "security": {"expected_cn": "yuanjundi", "trusted_fingerprints": [],
                     "block_on_signature_mismatch": False, "block_on_high_risk": False},
        # 初始关闭匹配池，初始化时再打开，验证配置真的被写进去了
        "match_pool": {"uploadEnabled": False, "acceptEnabled": True},
        # 自测在单 IP 上连打请求，放宽并发门限，避免被 Gate 当成洪水攻击 drop
        "rate_limit": {"max_concurrent": 64, "max_concurrent_per_ip": 64},
    }
    with open(cfg_path, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh)

    os.makedirs(os.path.join(tmp, "logs"), exist_ok=True)
    srv_out_path = os.path.join(tmp, "logs", "srv_out.log")
    srv_out = open(srv_out_path, "wb")
    proc = subprocess.Popen([sys.executable, os.path.join(ROOT, "muyu_server.py"),
                             "--config", cfg_path],
                            stdout=srv_out, stderr=subprocess.STDOUT,
                            env=dict(os.environ, PYTHONUNBUFFERED="1"))
    base = f"https://127.0.0.1:{port}"
    admin_base = f"http://127.0.0.1:{http_port}"
    health = Client(base)
    client = Client(admin_base)
    try:
        for _ in range(60):
            try:
                if health.call("GET", "/api/v1/health")[0] == 200:
                    break
            except Exception:
                pass
            time.sleep(0.2)
        else:
            srv_out.flush()
            with open(srv_out_path, "rb") as fh:
                print("服务起不来：\n" + fh.read(3000).decode("utf-8", "replace"))
            return 1

        print("\n[1] 全新实例必须走向导")
        st, body = client.j("GET", "/admin/api/setup/status")
        check("setup/status → 200", st == 200, str(st))
        check("needed = true", body.get("needed") is True, str(body))
        check("返回密码最小长度", int(body.get("minPassword") or 0) >= 8, str(body))

        print("\n[2] 未初始化时的登录与鉴权")
        st, body = client.j("POST", "/admin/api/login",
                            {"username": "admin", "password": "anything1234"})
        check("后台登录 → 401（还没有账号）", st == 401, str(st))
        st, body = client.j("GET", "/admin/api/summary")
        check("后台接口 → 401", st == 401, str(st))
        st, body = client.j("POST", "/mapi/login",
                            {"username": "admin", "password": "anything1234"},
                            headers=APP_HEADERS)
        check("手机端登录 → 409 SETUP_REQUIRED",
              st == 409 and body.get("code") == "SETUP_REQUIRED", f"{st} {body}")
        st, body = client.j("GET", "/mapi/session", headers=APP_HEADERS)
        check("手机端会话接口 → 409 SETUP_REQUIRED",
              st == 409 and body.get("code") == "SETUP_REQUIRED", f"{st} {body}")

        print("\n[3] setup 参数校验")
        st, body = client.j("POST", "/admin/api/setup",
                            {"username": "admin", "password": "longenough123"}, admin=False)
        check("缺 X-Muyu-Admin → 403", st == 403, str(st))
        st, body = client.j("POST", "/admin/api/setup",
                            {"username": "a", "password": "longenough123"})
        check("非法账号 → 400", st == 400, str(st))
        st, body = client.j("POST", "/admin/api/setup",
                            {"username": "admin", "password": "short"})
        check("弱密码 → 400", st == 400, str(st))
        st, body = client.j("GET", "/admin/api/setup/status")
        check("校验失败后仍是 needed=true", body.get("needed") is True, str(body))

        print("\n[4] 完成初始化（加入匹配池）")
        st, body = client.j("POST", "/admin/api/setup",
                            {"username": "mama", "password": "MuyuTest2026",
                             "poolOptIn": True})
        check("setup → 200", st == 200, f"{st} {body}")
        check("下发登录 cookie", bool(client.cookie), client.cookie)
        check("返回 poolOptIn=true", body.get("poolOptIn") is True, str(body))

        st, body = client.j("GET", "/admin/api/setup/status")
        check("初始化后 needed=false", body.get("needed") is False, str(body))

        print("\n[5] 配置真的写进去了")
        with open(cfg_path, encoding="utf-8") as fh:
            saved = json.load(fh)
        check("match_pool.uploadEnabled=true",
              (saved.get("match_pool") or {}).get("uploadEnabled") is True, str(saved.get("match_pool")))
        meta_path = os.path.join(tmp, "state", "admin.json")
        check("admin.json 已生成", os.path.isfile(meta_path))
        if os.path.isfile(meta_path):
            with open(meta_path, encoding="utf-8") as fh:
                meta = json.load(fh)
            check("账号写入正确", meta.get("user") == "mama", str(meta.get("user")))
            check("密码是哈希不是明文", "MuyuTest2026" not in json.dumps(meta))

        print("\n[6] 初始化后正常登录")
        c2 = Client(admin_base)
        st, body = c2.j("POST", "/admin/api/login",
                        {"username": "mama", "password": "MuyuTest2026"})
        check("正确账号密码 → 200", st == 200 and bool(c2.cookie), f"{st} {body}")
        st, body = c2.j("POST", "/admin/api/setup",
                        {"username": "hacker", "password": "HackAttempt2026"})
        check("重复 setup → 409", st == 409 and body.get("code") == "ALREADY_SETUP",
              f"{st} {body}")

        print("\n[7] 手机端恢复正常鉴权")
        st, body = client.j("POST", "/mapi/login",
                            {"username": "mama", "password": "wrong-pass-1234"},
                            headers=APP_HEADERS)
        check("手机端错误密码 → 401（不再是 409）", st == 401, f"{st} {body}")
        st, body = client.j("POST", "/mapi/login",
                            {"username": "mama", "password": "MuyuTest2026"},
                            headers=APP_HEADERS)
        check("手机端正确登录 → 200", st == 200, f"{st} {body}")

    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        srv_out.close()
        # 失败时把服务端日志留在固定位置，方便查（成功就清掉）
        if FAIL:
            try:
                with open(srv_out_path, "rb") as fh:
                    tail = fh.read()[-6000:].decode("utf-8", "replace")
                os.makedirs(r"D:\muyu-video", exist_ok=True)
                with open(r"D:\muyu-video\setup_test_server.log", "w", encoding="utf-8") as fh:
                    fh.write(tail)
                print("\n服务端日志尾部已存到 D:\\muyu-video\\setup_test_server.log")
                print(tail[-1500:])
            except Exception as exc:
                print("dump log failed:", exc)
        shutil.rmtree(tmp, ignore_errors=True)

    print(f"\n结果：\033[32m{PASS} 通过\033[0m" + (f"，\033[31m{FAIL} 失败\033[0m" if FAIL else ""))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
