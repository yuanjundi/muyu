#!/usr/bin/env python3
"""后台管理接口自测：起一个临时实例，把 /admin 的每条接口都打一遍。

用法（本机或 NAS 都行）：
    python3 tests/admin_test.py

它会：
  1. 在临时目录生成自签证书 + 独立 config + 空库
  2. 起服务（随机端口），走真实 HTTPS 请求
  3. 登录 → 建账号 → 列用户 → 详情 → 发码 → 归零 → 发布 APK → 推送 → 撤回 → 改密码
  4. 顺带验证：未登录 401、缺 X-Muyu-Admin 403、在线人数、版本上报、presence
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import ec  # noqa: E402

PASS = 0
FAIL = 0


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
             headers: dict | None = None, admin: bool = True):
        req = urllib.request.Request(self.base + path, data=body, method=method)
        # 后台只服务浏览器 UA（脚本爬虫会被 403），测试也报一个正常浏览器的
        req.add_header("User-Agent", "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                                     "AppleWebKit/537.36 (KHTML, like Gecko) "
                                     "Chrome/122.0 Safari/537.36")
        for k, v in (headers or {}).items():
            req.add_header(k, v)
        if self.cookie:
            req.add_header("Cookie", self.cookie)
        if admin and method == "POST":
            req.add_header("X-Muyu-Admin", "1")
        try:
            # 明文管理口不能带 SSLContext（有些 Python 版本会把它误用在 http 上）
            kw = {} if self.base.startswith("http://") else {"context": self.ctx}
            with urllib.request.urlopen(req, timeout=15, **kw) as resp:
                raw = resp.read()
                set_cookie = resp.headers.get("Set-Cookie")
                if set_cookie and set_cookie.startswith("muyu_admin="):
                    self.cookie = set_cookie.split(";")[0]
                return resp.status, raw
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()

    def j(self, method: str, path: str, obj=None, **kw):
        body = None if obj is None else json.dumps(obj).encode()
        status, raw = self.call(method, path, body, {"Content-Type": "application/json"}
                                if body else None, **kw)
        try:
            return status, json.loads(raw)
        except Exception:
            return status, {"raw": raw[:200]}


def signed(client: Client, d: int, point, username: str, method: str, path: str,
           body: bytes, token: str = ""):
    import secrets
    ts = int(time.time())
    nonce = secrets.token_urlsafe(18)
    digest = hashlib.sha256(body).hexdigest()
    canonical = f"MUYU1\n{method}\n{path}\n{ts}\n{nonce}\n{digest}".encode()
    sig = base64.b64encode(ec.sign(d, canonical)).decode()
    headers = {
        "X-Muyu-User": username, "X-Muyu-Ts": str(ts), "X-Muyu-Nonce": nonce,
        "X-Muyu-Sig": sig, "Content-Type": "application/json",
        "X-Muyu-App": "1.8.0/12", "X-Muyu-Device": "a" * 32,
    }
    if token:
        headers["Authorization"] = "Bearer " + token
    status, raw = client.call(method, path, body, headers)
    try:
        return status, json.loads(raw)
    except Exception:
        return status, {"raw": raw[:200]}


def pkcs8_priv(pkcs8: bytes) -> int:
    """从 PKCS#8 里掏出 32 字节私钥标量（测试用，生产路径不需要逆解析）。"""
    body, _ = ec._read_tlv(pkcs8, 0, 0x30)
    pos = 0
    _, pos = ec._read_tlv(body, pos, 0x02)      # version
    _, pos = ec._read_tlv(body, pos, 0x30)      # algorithm
    octet, _ = ec._read_tlv(body, pos, 0x04)    # ECPrivateKey
    inner, _ = ec._read_tlv(octet, 0, 0x30)
    p = 0
    _, p = ec._read_tlv(inner, p, 0x02)         # 1
    key, _ = ec._read_tlv(inner, p, 0x04)
    return int.from_bytes(key, "big")


def main() -> int:
    tmp = tempfile.mkdtemp(prefix="muyu-admin-test-")
    port = free_port()
    http_port = free_port()
    cert, key = os.path.join(tmp, "c.crt"), os.path.join(tmp, "c.key")
    subprocess.run(["openssl", "req", "-x509", "-newkey", "ec",
                    "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes",
                    "-keyout", key, "-out", cert, "-days", "2",
                    "-subj", "/CN=localhost",
                    "-addext", "subjectAltName=DNS:localhost,IP:127.0.0.1"],
                   check=True, capture_output=True)
    apk = os.path.join(tmp, "fake.apk")
    # 有效 ZIP 但无签名：apkcheck 能解析出报告，签名拦截由 config 放行；
    # 真实包必须带 yuanjundi 签名，见 apkcheck_test.py
    import zipfile as _zf
    with _zf.ZipFile(apk, "w", _zf.ZIP_DEFLATED) as z:
        z.writestr("classes.dex", b"dex\n035\x00" + os.urandom(300 * 1024))
        z.writestr("AndroidManifest.xml", b"\x03\x00\x08\x00\x00\x00")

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
                  # 自测时允许公网口直连后台（生产配置不写这个键 = 只走网关）
                  "expose_on_public": True},
        # 本测试上传的是假 APK，放行签名拦截；真实签名检测由 apkcheck_test.py 覆盖
        "security": {"expected_cn": "yuanjundi", "trusted_fingerprints": [],
                     "block_on_signature_mismatch": False, "block_on_high_risk": False},
    }
    cfg_path = os.path.join(tmp, "config.json")
    with open(cfg_path, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh)

    env = dict(os.environ, PYTHONUNBUFFERED="1")
    # 服务端 stdout 必须落到文件：以前用 PIPE 但测试进程从不排空，
    # 日志攒到管道缓冲区上限后服务进程会卡死在 write()（表现为客户端随机读超时）。
    os.makedirs(os.path.join(tmp, "logs"), exist_ok=True)
    srv_out_path = os.path.join(tmp, "logs", "srv_stdout.log")
    srv_out = open(srv_out_path, "wb")
    proc = subprocess.Popen([sys.executable, os.path.join(ROOT, "muyu_server.py"),
                             "--config", cfg_path],
                            stdout=srv_out, stderr=subprocess.STDOUT, env=env)
    base = f"https://127.0.0.1:{port}"
    # 1.13.0 起后台只在管理口（回环明文 / unix socket）提供，公网口 404
    admin_base = f"http://127.0.0.1:{http_port}"
    health = Client(base)
    client = Client(base)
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
                out = fh.read(4000).decode("utf-8", "replace")
            print("服务起不来：\n" + out)
            return 1

        print("\n[1] 未登录与 CSRF")
        st, body = client.j("GET", "/admin/api/summary")
        check("未登录访问 summary → 401", st == 401, str(st))
        st, body = client.j("POST", "/admin/api/user/create", {"username": "x"})
        check("未登录建号 → 401", st == 401, str(st))

        # 从日志里捞自动生成的后台密码（首次启动会打印）
        time.sleep(0.3)
        pwd = None
        admin_user = "admin"
        if os.path.isfile(cfg["log"]["file"]):
            with open(cfg["log"]["file"], encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    if "初始密码：" in line:
                        pwd = line.strip().split("：")[-1]
        if not pwd:
            # WARNING 级别可能被过滤，直接读密码文件反推不现实 —— 用 CLI 重设一个
            subprocess.run([sys.executable, os.path.join(ROOT, "admin.py"),
                            "--config", cfg_path, "set-password", "--user", "tester",
                            "test-pass-1234"],
                           check=True, capture_output=True)
            pwd = "test-pass-1234"
            admin_user = "tester"
        check("拿到后台密码", bool(pwd))

        st, body = client.j("POST", "/admin/api/login",
                            {"username": admin_user, "password": "wrong-password"})
        check("错误密码 → 401", st == 401, str(st))
        st, body = client.j("POST", "/admin/api/login",
                            {"username": admin_user, "password": pwd})
        check("正确密码 → 200 且下发 cookie", st == 200 and bool(client.cookie), str(st))

        if client.cookie:
            # 缺 CSRF 头的写操作必须被拒
            saved = client.cookie
            client.cookie = saved
            status, raw = client.call("POST", "/admin/api/user/create",
                                      json.dumps({"username": "nocsrf"}).encode(),
                                      {"Content-Type": "application/json"}, admin=False)
            check("缺 X-Muyu-Admin → 403", status == 403, str(status))

        print("\n[2] 概览")
        st, s = client.j("GET", "/admin/api/summary")
        check("summary 200", st == 200 and s.get("ok"), str(st))
        check("14 天曲线有 14 个点", len(s["taps"]["series"]) == 14, str(len(s["taps"]["series"])))
        check("初始 0 用户", s["users"]["total"] == 0, str(s["users"]))

        print("\n[3] 建账号 / 发码 / 列表 / 详情")
        st, created = client.j("POST", "/admin/api/user/create",
                               {"username": "test_user", "note": "自测"})
        check("建号 200", st == 200 and created.get("ok"), str(created)[:200])
        act = created.get("activation", "")
        check("激活码 MUYU1.* 两段", act.count(".") == 2 and act.startswith("MUYU1."), act[:20])
        otp = created.get("otp", "")
        check("验证码 6 位", len(otp) == 6 and otp.isdigit(), otp)

        # 激活码里的私钥要能推出同一把公钥，否则用户永远登不上
        parts = act.split(".")
        pkcs8 = base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4))
        d = pkcs8_priv(pkcs8)
        point = ec.derive_pub(d)
        check("激活码可解析出私钥", isinstance(d, int) and d > 0)
        pub_from_act = ec.pub_to_bytes(point)
        import sqlite3
        conn = sqlite3.connect(cfg["db_path"])
        pub_db = base64.b64decode(conn.execute(
            "SELECT pubkey FROM users WHERE username='test_user'").fetchone()[0])
        conn.close()
        check("激活码公钥与库中一致", pub_from_act == pub_db)

        st, users = client.j("GET", "/admin/api/users")
        check("用户列表含 test_user", any(u["username"] == "test_user" for u in users["users"]))

        st, detail = client.j("GET", "/admin/api/user/detail?name=test_user")
        check("详情 200", st == 200 and detail["user"]["username"] == "test_user", str(st))

        # 给已有账号绑定手机号/密码
        print("\n[3b] 绑定手机号/密码")
        st, bind = client.j("POST", "/admin/api/user/bind",
                            {"username": "test_user", "phone": "13900001111",
                             "password": "BindTest2026"})
        check("绑定 200", st == 200 and bind.get("ok"), str(bind)[:200])
        check("返回 changed phone+password",
              set(bind.get("changed", [])) == {"phone", "password"}, str(bind.get("changed")))
        st, d2 = client.j("GET", "/admin/api/user/detail?name=test_user")
        check("详情回读手机号", d2["user"]["phone"] == "13900001111", str(d2["user"].get("phone")))
        check("详情回读 hasPassword", d2["user"].get("hasPassword") is True, str(d2))
        # 空提交 → 400
        st, _ = client.j("POST", "/admin/api/user/bind", {"username": "test_user"})
        check("空绑定 → 400", st == 400, str(st))
        # 手机号被占用 → 409
        client.j("POST", "/admin/api/user/create", {"username": "other", "phone": "13900002222"})
        st, occ = client.j("POST", "/admin/api/user/bind",
                           {"username": "test_user", "phone": "13900002222"})
        check("占用手机号 → 409", st == 409 and occ.get("code") == "PHONE_TAKEN", str(occ)[:160])
        # 弱密码 → 400
        st, _ = client.j("POST", "/admin/api/user/bind",
                         {"username": "test_user", "password": "12345678"})
        check("弱密码 → 400", st == 400, str(st))
        # 只改密码，手机号不变 → changed 仅 password
        st, b3 = client.j("POST", "/admin/api/user/bind",
                          {"username": "test_user", "password": "NewPass2026"})
        check("只改密码 changed=[password]",
              st == 200 and b3.get("changed") == ["password"], str(b3)[:160])

        # 删除账号：二次确认 + 真删 + 再删 404（为以后开放注册铺路）
        client.j("POST", "/admin/api/user/create", {"username": "to_delete"})
        st, _dl = client.j("POST", "/admin/api/user/delete",
                           {"username": "to_delete", "confirm": "wrong"})
        check("删除确认不匹配 → 400", st == 400, str(st))
        st, _dl = client.j("POST", "/admin/api/user/delete",
                           {"username": "to_delete", "confirm": "to_delete"})
        check("删除账号 200", st == 200 and _dl.get("deleted"), str(_dl)[:120])
        st, ul2 = client.j("GET", "/admin/api/users")
        check("删除后列表不含该账号",
              not any(u["username"] == "to_delete" for u in ul2["users"]))
        st, _dl = client.j("POST", "/admin/api/user/delete",
                           {"username": "to_delete", "confirm": "to_delete"})
        check("重复删除 → 404", st == 404, str(st))

        st, otp2 = client.j("POST", "/admin/api/user/otp", {"username": "test_user"})
        check("重发验证码 200", st == 200 and len(otp2.get("otp", "")) == 6, str(otp2)[:120])

        print("\n[3b] 连点器封禁与后台解封（3.1.0）")
        # 直接写库造一个"已封禁"的账号（业务链路在 pk_test 里覆盖）
        import sqlite3 as _sq3
        def _q(stmt, args=()):
            c = _sq3.connect(cfg["db_path"])
            try:
                row = c.execute(stmt, args).fetchone()
                c.commit()
                return row
            finally:
                c.close()
        _q("UPDATE users SET cheat_count=3, banned_until=? WHERE username='test_user'",
           (int(time.time()) + 86400,))
        st, ul = client.j("GET", "/admin/api/users")
        row = next((u for u in ul.get("users", []) if u["username"] == "test_user"), {})
        check("用户列表带封禁字段", int(row.get("bannedUntil") or 0) > int(time.time()), str(row)[:180])
        check("用户列表带作弊次数", int(row.get("cheatCount") or 0) == 3, str(row.get("cheatCount")))
        st, un = client.j("POST", "/admin/api/user/unban", {"username": "test_user"})
        check("解封 → 200 且清零", st == 200 and int(un.get("bannedUntil") or 0) == 0, str(un)[:140])
        left = _q("SELECT cheat_count, banned_until FROM users WHERE username='test_user'")
        check("库里封禁与计数都已归零", tuple(left) == (0, 0), str(left))
        st, un2 = client.j("POST", "/admin/api/user/unban", {"username": "nobody-here"})
        check("解封不存在账号 → 404", st == 404, str(st))

        print("\n[4] 客户端登录 + 心跳 + 敲击上报")
        st, login = client.j("POST", "/admin/api/login",
                             {"username": admin_user, "password": pwd})  # 重登拿 cookie
        body = json.dumps({"username": "test_user", "otp": otp2["otp"],
                           "deviceId": "a" * 32}).encode()
        st, resp = signed(client, d, point, "test_user", "POST", "/api/v1/auth/login", body)
        check("登录成功", st == 200, str(resp)[:160])
        token = resp.get("token", "")

        body = json.dumps({"appVersion": "1.8.0", "versionCode": 12,
                           "deviceId": "a" * 32}).encode()
        st, resp = signed(client, d, point, "test_user", "POST", "/api/v1/presence", body, token)
        check("心跳 200", st == 200, str(resp)[:160])

        ops = {"ops": [{"id": f"op-test-000{i}", "delta": 1, "ts": int(time.time())}
                       for i in range(5)]}
        st, resp = signed(client, d, point, "test_user", "POST", "/api/v1/count/sync",
                          json.dumps(ops).encode(), token)
        check("上报 5 次敲击", st == 200 and resp.get("count") == 5, str(resp)[:160])

        st, s = client.j("GET", "/admin/api/summary")
        check("在线人数 = 1", s["users"]["online5"] == 1, str(s["users"]))
        check("今日敲击 = 5", s["taps"]["today"] == 5, str(s["taps"]))
        check("版本分布有 1.8.0", any(v["app_version"] == "1.8.0" for v in s["versions"]),
              str(s["versions"]))

        st, users = client.j("GET", "/admin/api/users")
        u = next(x for x in users["users"] if x["username"] == "test_user")
        check("用户行在线且版本 1.8.0", u["online"] and u["version"] == "1.8.0", str(u))
        check("用户今日 = 5", u["today"] == 5, str(u["today"]))

        print("\n[5] 发布 / 推送")
        with open(apk, "rb") as fh:
            payload = fh.read()
        status, raw = client.call("POST", "/admin/api/publish?code=12&name=1.8.0&notes=test",
                                  payload, {"Content-Type": "application/octet-stream"})
        pub = json.loads(raw)
        check("发布 200", status == 200 and pub.get("ok"), str(pub)[:160])
        check("sha256 正确", pub["release"]["sha256"] == hashlib.sha256(payload).hexdigest())
        check("大小正确", pub["release"]["size"] == len(payload))

        status, raw = client.call("POST", "/admin/api/publish?code=12&name=1.8.0",
                                  b"MZ not an apk" * 20000, {"Content-Type": "application/octet-stream"})
        check("非 APK → 400", status == 400, str(status))

        st, latest = client.j("GET", "/api/v1/app/latest", admin=False)
        check("latest 可见 1.8.0", latest.get("versionCode") == 12, str(latest)[:160])

        st, push = client.j("POST", "/admin/api/push", {"message": "测试推送", "force": True})
        check("推送 200", st == 200 and push["push"]["force"], str(push)[:160])
        st, latest = client.j("GET", "/api/v1/app/latest", admin=False)
        check("latest 带 push 字段", latest.get("push", {}).get("message") == "测试推送",
              str(latest.get("push")))

        # 客户端心跳带 pushAck 后，后台要能看到回执
        body = json.dumps({"appVersion": "1.8.1", "versionCode": 13, "deviceId": "a" * 32,
                           "pushAck": int(time.time())}).encode()
        st, resp = signed(client, d, point, "test_user", "POST", "/api/v1/presence", body, token)
        check("心跳带推送回执 200", st == 200, str(resp)[:120])
        st, s2 = client.j("GET", "/admin/api/summary")
        check("后台看到 1 台已收到通知", s2["push"]["acked"] == 1, str(s2["push"]))

        st, again = client.j("POST", "/admin/api/push", {"reuse": True})
        check("再推一次 → round=2", st == 200 and again["push"]["round"] == 2, str(again)[:160])
        st, s3 = client.j("GET", "/admin/api/summary")
        check("推送历史累计 2 条", len(s3.get("pushHistory") or []) == 2, str(s3.get("pushHistory")))
        check("publicUrl 有值", bool(s3.get("publicUrl")), str(s3.get("publicUrl")))

        # 飞牛网关走明文回环口：根路径就是后台页，/api/* 等价 /admin/api/*
        plain = Client("http://127.0.0.1:%d" % http_port)
        plain.cookie = client.cookie
        status, html = plain.call("GET", "/", admin=False)
        check("明文口 / 返回后台页", status == 200 and b"<title>" in html, str(status))
        st, s4 = plain.j("GET", "/api/summary")
        check("明文口 /api/summary 走通", st == 200 and s4.get("ok"), str(st))
        st, s5 = plain.j("GET", "/app/muyu-admin/api/summary")
        check("明文口带网关前缀也走通", st == 200 and s5.get("ok"), str(st))

        st, push = client.j("POST", "/admin/api/push", {"action": "clear"})
        check("撤回推送", st == 200 and push.get("push") is None, str(push)[:120])
        st, latest = client.j("GET", "/api/v1/app/latest", admin=False)
        check("latest 不再有 push", "push" not in latest)

        print("\n[6] 归零 / 停用 / 审计 / 改密码")
        st, reset = client.j("POST", "/admin/api/user/reset", {"username": "test_user"})
        check("归零 200", st == 200 and reset.get("count") == 0, str(reset)[:120])
        st, s = client.j("GET", "/admin/api/summary")
        check("归零后累计 0", s["taps"]["total"] == 0, str(s["taps"]["total"]))

        st, dis = client.j("POST", "/admin/api/user/status",
                           {"username": "test_user", "status": "disabled"})
        check("停用 200", st == 200 and dis.get("status") == "disabled", str(dis)[:120])
        body = json.dumps({"appVersion": "1.8.0", "versionCode": 12}).encode()
        st, resp = signed(client, d, point, "test_user", "POST", "/api/v1/presence", body, token)
        check("停用后心跳 403", st == 403, str(st))
        client.j("POST", "/admin/api/user/status", {"username": "test_user", "status": "active"})

        # 后台加减功德：金币按 100:1 同向等额跟随（走完整的登录态 + CSRF + 审计链路）
        st, adj = client.j("POST", "/admin/api/user/adjust",
                           {"username": "test_user", "delta": 1200})
        check("加功德 200 且金币等额", st == 200 and adj.get("merit") == 1200
              and adj.get("coinDelta") == 12 and adj.get("coins") == 12, str(adj)[:160])
        st, adj2 = client.j("POST", "/admin/api/user/adjust",
                            {"username": "test_user", "delta": -300})
        check("减功德同步减金币", st == 200 and adj2.get("merit") == 900
              and adj2.get("coinDelta") == -3 and adj2.get("coins") == 9, str(adj2)[:160])
        st, bad = client.j("POST", "/admin/api/user/adjust",
                           {"username": "test_user", "delta": 0})
        check("调整 0 被拒 400", st == 400, str(st))
        st, noone = client.j("POST", "/admin/api/user/adjust",
                             {"username": "not_exist_user", "delta": 100})
        check("不存在账号 404", st == 404, str(st))

        # 后台单独加金币：功德不动，金币直加（走 bonus 通道，不受 100:1 额度限制）
        st, c1 = client.j("POST", "/admin/api/user/coins",
                          {"username": "test_user", "delta": 30})
        check("单独加金币 200 且功德不变", st == 200 and c1.get("merit") == 900
              and c1.get("coins") == 39 and c1.get("coinDelta") == 30, str(c1)[:160])
        st, c2 = client.j("POST", "/admin/api/user/coins",
                          {"username": "test_user", "delta": -9})
        check("单独减金币", st == 200 and c2.get("coins") == 30 and c2.get("coinDelta") == -9,
              str(c2)[:160])
        st, cbad = client.j("POST", "/admin/api/user/coins",
                            {"username": "test_user", "delta": 0})
        check("金币调整 0 被拒 400", st == 400, str(st))

        st, audit = client.j("GET", "/admin/api/audit?limit=50")
        events = {a["event"] for a in audit["audit"]}
        check("审计含建号/发布/推送", {"create_user", "publish_update", "push_update"} <= events,
              str(sorted(events)))
        check("审计记录加减功德", "user_adjust" in events, str(sorted(events)))
        check("审计记录单独加金币", "user_coins" in events, str(sorted(events)))

        st, pw = client.j("POST", "/admin/api/password",
                          {"old": pwd, "new": "new-pass-5678"})
        check("改密码 200", st == 200, str(pw)[:120])
        st, s = client.j("GET", "/admin/api/summary")
        check("改密码后旧 cookie 失效 401", st == 401, str(st))
        st, login = client.j("POST", "/admin/api/login",
                             {"username": admin_user, "password": "new-pass-5678"})
        check("新密码可登录", st == 200, str(st))

        print("\n[7] PK 房间后台")
        anon = Client(base)
        st, _b = anon.j("GET", "/admin/api/pk/rooms")
        check("未登录看房间 → 401", st == 401, str(st))

        # [6] 停用账号时吊销了全部会话，先给 test_user 重新发码登录
        st, otp3 = client.j("POST", "/admin/api/user/otp", {"username": "test_user"})
        check("重发验证码（token 被吊销后）", st == 200 and len(otp3.get("otp", "")) == 6, str(otp3)[:120])
        body = json.dumps({"username": "test_user", "otp": otp3["otp"],
                           "deviceId": "a" * 32}).encode()
        st, relogin = signed(client, d, point, "test_user", "POST", "/api/v1/auth/login", body)
        check("重新登录拿新 token", st == 200, str(relogin)[:160])
        token = relogin.get("token", "")

        # 第二个账号做挑战者
        st, g = client.j("POST", "/admin/api/user/create", {"username": "pk_guest", "note": "pk"})
        check("建挑战者账号", st == 200, str(g)[:160])
        gp = g["activation"].split(".")
        g_d = pkcs8_priv(base64.urlsafe_b64decode(gp[1] + "=" * (-len(gp[1]) % 4)))
        g_point = ec.derive_pub(g_d)
        body = json.dumps({"username": "pk_guest", "otp": g["otp"],
                           "deviceId": "c" * 32}).encode()
        st, glogin = signed(client, g_d, g_point, "pk_guest", "POST", "/api/v1/auth/login", body)
        check("挑战者登录", st == 200, str(glogin)[:160])
        g_token = glogin.get("token", "")

        # 房主建房 → 后台列表可见
        body = json.dumps({"signal": {"ssids": ["HomeWiFi"]}}).encode()
        st, mk = signed(client, d, point, "test_user", "POST", "/api/v1/pk/create", body, token)
        check("建房成功", st == 200 and mk.get("code"), str(mk)[:160])
        rid1 = mk["roomId"]
        st, rooms = client.j("GET", "/admin/api/pk/rooms")
        r1 = next((r for r in rooms["rooms"] if r["id"] == rid1), None)
        check("后台列表含 waiting 房间", r1 is not None and r1["status"] == "waiting",
              str(rooms)[:240])
        check("统计 waiting=1", rooms["stats"]["waiting"] == 1, str(rooms["stats"]))
        check("列表带房主名", r1 and r1["host"] == "test_user", str(r1))

        st, cls = client.j("POST", "/admin/api/pk/room/close", {"roomId": rid1})
        check("管理员解散 waiting 房间", st == 200 and cls.get("cancelled"), str(cls)[:160])
        st, rooms = client.j("GET", "/admin/api/pk/rooms?status=cancelled")
        check("按状态过滤 cancelled", any(r["id"] == rid1 for r in rooms["rooms"]),
              str(rooms)[:240])

        # 完整对局：建房 → 挑战者加入 → 双方准备 → 各敲几击
        body = json.dumps({"signal": {}}).encode()
        st, mk2 = signed(client, d, point, "test_user", "POST", "/api/v1/pk/create", body, token)
        rid2, code2 = mk2["roomId"], mk2["code"]
        body = json.dumps({"code": code2}).encode()
        st, jn = signed(client, g_d, g_point, "pk_guest", "POST", "/api/v1/pk/join", body, g_token)
        check("挑战者加入 → 待准备", st == 200 and jn["state"]["status"] == "ready", str(jn)[:160])
        body = json.dumps({"roomId": rid2, "ready": True}).encode()
        st, _r = signed(client, g_d, g_point, "pk_guest", "POST", "/api/v1/pk/ready",
                        body, g_token)
        st, _r = signed(client, d, point, "test_user", "POST", "/api/v1/pk/ready",
                        body, token)
        check("双方准备 → 对战中", st == 200 and _r["state"]["status"] == "active",
              str(_r)[:160])
        # 开局倒计时还没走完：把 started_at 拨回过去模拟就绪
        import sqlite3 as _sq
        _c = _sq.connect(cfg["db_path"])
        _c.execute("UPDATE pk_rooms SET started_at=strftime('%s','now')-1, "
                   "ends_at=strftime('%s','now')+59 WHERE id=?", (rid2,))
        _c.commit(); _c.close()

        for k in range(5):
            body = json.dumps({"roomId": rid2, "clientTs": int(time.time() * 1000),
                               "intervalMs": 250 + k}).encode()
            signed(client, d, point, "test_user", "POST", "/api/v1/pk/hit", body, token)
        for k in range(3):
            body = json.dumps({"roomId": rid2, "clientTs": int(time.time() * 1000),
                               "intervalMs": 300}).encode()
            signed(client, g_d, g_point, "pk_guest", "POST", "/api/v1/pk/hit", body, g_token)

        st, rooms = client.j("GET", "/admin/api/pk/rooms?status=active")
        r2 = next((r for r in rooms["rooms"] if r["id"] == rid2), None)
        check("active 房间带双方比分 5:3",
              r2 is not None and r2["hostHits"] == 5 and r2["guestHits"] == 3, str(r2))
        check("双方名字都在", r2 and r2["host"] == "test_user" and r2["guest"] == "pk_guest",
              str(r2))

        st, det = client.j("GET", "/admin/api/pk/room?id=%d" % rid2)
        check("房间详情 200", st == 200 and det.get("ok"), str(det)[:200])
        hs, gs = det["room"]["hostStats"], det["room"]["guestStats"]
        check("详情击数与列表一致", hs["count"] == 5 and gs["count"] == 3, str(hs) + str(gs))
        check("正常节奏不误报连点器", not hs["suspicious"], str(hs))
        check("平均间隔合理(250ms 级)", 200 < hs["avgInterval"] < 400, str(hs["avgInterval"]))

        st, _b = client.j("GET", "/admin/api/pk/room?id=999999")
        check("不存在房间详情 → 404", st == 404, str(st))

        st, cls2 = client.j("POST", "/admin/api/pk/room/close", {"roomId": rid2})
        check("管理员解散 active 房间", st == 200, str(cls2)[:160])
        st, cls3 = client.j("POST", "/admin/api/pk/room/close", {"roomId": rid2})
        check("已解散再解散 → 409", st == 409, str(cls3)[:160])

        st, rooms = client.j("GET", "/admin/api/pk/rooms")
        check("统计累计=2", rooms["stats"]["total"] == 2, str(rooms["stats"]))
        check("统计解散=2", rooms["stats"]["cancelled"] == 2, str(rooms["stats"]))
        st, audit = client.j("GET", "/admin/api/audit?limit=80")
        check("审计含 pk_room_close",
              "pk_room_close" in {a["event"] for a in audit["audit"]},
              str([a["event"] for a in audit["audit"]][:24]))

        print("\n[8] 页面与健康检查")
        status, html = client.call("GET", "/admin", admin=False)
        check("/admin 返回 HTML", status == 200 and b"<title>" in html, str(status))
        check("页面无外链资源", b"http://" not in html and b"https://" not in html.split(b"<script>")[0][:4000])
        status, health = client.call("GET", "/api/v1/health", admin=False)
        check("health 正常", status == 200 and b'"ok":true' in health)
    finally:
        srv_out.close()
        # 排障用：设 MUYU_TEST_LOG=<路径> 可把服务端 stdout 另存一份
        log_copy = os.environ.get("MUYU_TEST_LOG", "")
        if log_copy:
            try:
                import shutil as _sh
                _sh.copyfile(srv_out_path, log_copy)
            except Exception:
                pass
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        shutil.rmtree(tmp, ignore_errors=True)

    print(f"\n结果：\033[32m{PASS} 通过\033[0m" + (f"，\033[31m{FAIL} 失败\033[0m" if FAIL else ""))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
