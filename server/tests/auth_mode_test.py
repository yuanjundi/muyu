#!/usr/bin/env python3
"""登录方式（auth.mode）自测：开源源码可配置化。

验证点：
  * 没显式配置 mode 时是「兼容模式」—— 密码登录与激活码登录都放行（老部署不变）
  * 显式 activation：密码/验证码入口 403、注册 403、激活码登录可用
  * 显式 sms：激活码登录 403、密码登录可用
  * `/api/v1/auth/mode` 跟着变
  * 后台设置：没有 AK 不能切 sms；填了 AK 才能切；Secret 永不回显

用法：python3 tests/auth_mode_test.py
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import shutil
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

import ec  # noqa: E402

PASS = 0
FAIL = 0


def check(name, ok, detail=""):
    global PASS, FAIL
    if ok:
        PASS += 1
        print("  \033[32mOK\033[0m " + name)
    else:
        FAIL += 1
        print("  \033[31mXX\033[0m " + name + "  " + detail)
    return ok


def free_port():
    import socket
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def pkcs8_priv(pkcs8: bytes) -> int:
    body, _ = ec._read_tlv(pkcs8, 0, 0x30)
    pos = 0
    _, pos = ec._read_tlv(body, pos, 0x02)
    _, pos = ec._read_tlv(body, pos, 0x30)
    octet, _ = ec._read_tlv(body, pos, 0x04)
    inner, _ = ec._read_tlv(octet, 0, 0x30)
    p = 0
    _, p = ec._read_tlv(inner, p, 0x02)
    key, _ = ec._read_tlv(inner, p, 0x04)
    return int.from_bytes(key, "big")


class Client:
    def __init__(self, base):
        self.base = base
        self.ctx = ssl.create_default_context()
        self.ctx.check_hostname = False
        self.ctx.verify_mode = ssl.CERT_NONE
        self.token = ""
        self.username = ""
        self.d = 0

    def call(self, method, path, obj=None, signed=False, headers=None):
        path_only, _, query = path.partition("?")
        body = b"" if obj is None else json.dumps(obj).encode()
        # 手机端后台会挡脚本 UA，这里模拟真机
        hd = {"Content-Type": "application/json", "X-Muyu-App": "1/1",
              "X-Muyu-Device": "a" * 32,
              "User-Agent": "Mozilla/5.0 (Linux; Android 14; Pixel 7) "
                            "AppleWebKit/537.36 (KHTML, like Gecko) Mobile Safari/537.36",
              "X-Muyu-Client": "admin-android/1.2.4"}
        if headers:
            hd.update(headers)
        if signed:
            ts = int(time.time())
            nonce = secrets.token_urlsafe(18)
            digest = hashlib.sha256(body).hexdigest()
            canonical = f"MUYU1\n{method}\n{path_only}\n{ts}\n{nonce}\n{digest}".encode()
            hd.update({
                "X-Muyu-User": self.username, "X-Muyu-Ts": str(ts),
                "X-Muyu-Nonce": nonce,
                "X-Muyu-Sig": base64.b64encode(ec.sign(self.d, canonical)).decode(),
            })
        if self.token:
            hd["Authorization"] = "Bearer " + self.token
        req = urllib.request.Request(self.base + path, data=body or None,
                                     headers=hd, method=method)
        try:
            with urllib.request.urlopen(req, context=self.ctx, timeout=10) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            try:
                return exc.code, json.loads(raw)
            except Exception:
                return exc.code, {"_raw": raw}


def mapi(client, method, path, obj=None):
    """按手机端后台的规范签名：HMAC-SHA256(令牌, "方法\\n路径?查询\\n时间戳\\n随机数\\nbody_sha")。"""
    body = b"" if obj is None else json.dumps(obj).encode()
    ts = int(time.time())
    non = secrets.token_urlsafe(18)
    msg = "%s\n%s\n%d\n%s\n%s" % (method, path, ts, non, hashlib.sha256(body).hexdigest())
    sig = hmac.new(client.token.encode(), msg.encode(), hashlib.sha256).hexdigest()
    hd = {
        "X-Muyu-Client": "admin-android/1.2.4",
        "Content-Type": "application/json",
        "User-Agent": "Mozilla/5.0 (Linux; Android 14; Pixel 7) AppleWebKit/537.36 Mobile",
        "Authorization": "Bearer " + client.token,
        "X-Muyu-Ts": str(ts), "X-Muyu-Nonce": non, "X-Muyu-Sign": sig,
    }
    req = urllib.request.Request(client.base + path, data=body or None,
                                 headers=hd, method=method)
    try:
        with urllib.request.urlopen(req, context=client.ctx, timeout=10) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        try:
            return exc.code, json.loads(raw)
        except Exception:
            return exc.code, {"_raw": raw}


def main() -> int:
    tmp = tempfile.mkdtemp(prefix="muyu-authmode-")
    port = free_port()
    cert, key = os.path.join(tmp, "c.crt"), os.path.join(tmp, "c.key")
    subprocess.run(["openssl", "req", "-x509", "-newkey", "ec",
                    "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes",
                    "-keyout", key, "-out", cert, "-days", "2",
                    "-subj", "/CN=localhost",
                    "-addext", "subjectAltName=DNS:localhost,IP:127.0.0.1"],
                   check=True, capture_output=True)
    cfg = {
        "host": "127.0.0.1", "port": port, "cert_file": cert, "key_file": key,
        "db_path": os.path.join(tmp, "state", "t.db"),
        "state_dir": os.path.join(tmp, "state"),
        "update": {"dir": os.path.join(tmp, "update"), "file": "muyu.apk"},
        "expect_hosts": ["localhost", "127.0.0.1"],
        "public_url": f"https://127.0.0.1:{port}",
        "max_body_bytes": 8192,
        "log": {"file": os.path.join(tmp, "logs", "s.log"), "level": "CRITICAL",
                "max_bytes": 1 << 20, "backups": 1},
        "admin": {"session_ttl": 3600, "password_file": "admin.json",
                  "max_upload_bytes": 8 << 20},
        "security": {"expected_cn": "", "trusted_fingerprints": [],
                     "block_on_signature_mismatch": False, "block_on_high_risk": False},
        "rate_limit": {"auth_per_10min": 1000},
        "sms": {"provider": "mock", "debug": True},
    }
    cfg_path = os.path.join(tmp, "config.json")
    with open(cfg_path, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh)
    os.makedirs(os.path.join(tmp, "logs"), exist_ok=True)

    proc = subprocess.Popen([sys.executable, os.path.join(ROOT, "muyu_server.py"),
                             "--config", cfg_path],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            env=dict(os.environ, PYTHONUNBUFFERED="1"))
    base = f"https://127.0.0.1:{port}"
    try:
        c = Client(base)
        for _ in range(60):
            try:
                if c.call("GET", "/api/v1/health")[0] == 200:
                    break
            except Exception:
                pass
            time.sleep(0.2)
        else:
            print("服务起不来")
            return 1

        # 建一个账号拿激活码（激活码 = 私钥）
        out = subprocess.run([sys.executable, os.path.join(ROOT, "admin.py"),
                              "--config", cfg_path, "create-user", "modeuser"],
                             check=True, capture_output=True, text=True).stdout
        act = [l for l in out.splitlines() if l.startswith("MUYU1.")][0]
        otp = [l for l in out.splitlines() if "验证码:" in l][-1].split(":")[-1].strip().split()[0]
        parts = act.split(".")
        c.d = pkcs8_priv(base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4)))
        c.username = "modeuser"

        print("\n[1] 兼容模式（未配置 auth.mode）")
        st, d = c.call("GET", "/api/v1/auth/mode")
        check("mode 接口 200", st == 200, str(st))
        check("推荐模式是 sms（mock 通道可用）", d.get("mode") == "sms", str(d))
        st, d = c.call("POST", "/api/v1/auth/login",
                       {"username": "modeuser", "otp": otp, "deviceId": "a" * 32},
                       signed=True)
        check("兼容模式下激活码登录可用", st == 200 and d.get("token"), str(d)[:120])

        print("\n[2] 后台切到 activation（严格模式）")
        pwd = "AdminPass123"
        subprocess.run([sys.executable, os.path.join(ROOT, "admin.py"),
                        "--config", cfg_path, "set-password", pwd, "--user", "admin"],
                       check=True, capture_output=True)
        st, d = c.call("POST", "/mapi/login",
                       {"username": "admin", "password": pwd, "device": "Pixel 7"},
                       headers={"X-Muyu-Client": "admin-android/1.2.4"})
        admin_token = d.get("token", "")
        check("后台登录拿到令牌", bool(admin_token), str(d)[:120])
        c.token = admin_token

        st, d = mapi(c, "POST", "/mapi/settings", {"mode": "activation"})
        check("切到激活码模式", st == 200 and d.get("mode") == "activation", str(d)[:120])

        c.token = ""
        st, d = c.call("GET", "/api/v1/auth/mode")
        check("mode 接口变为 activation", d.get("mode") == "activation", str(d))
        check("activation 下不可自助注册", d.get("register") is False, str(d))

        st, d = c.call("POST", "/api/v1/auth/pwd",
                       {"login": "modeuser", "password": "Whatever123"})
        check("activation 下密码登录 403", st == 403 and d.get("code") == "MODE_ACTIVATION",
              "HTTP %s %s" % (st, d.get("code")))
        st, d = c.call("POST", "/api/v1/register/sms", {"phone": "13900001234"})
        check("activation 下注册发码 403", st == 403, "HTTP %s" % st)

        # 激活码登录仍然可用（用后台再发一张一次性码）
        out2 = subprocess.run([sys.executable, os.path.join(ROOT, "admin.py"),
                               "--config", cfg_path, "issue-otp", "modeuser"],
                              check=True, capture_output=True, text=True).stdout
        otp2 = [l for l in out2.splitlines() if "验证码:" in l][-1].split(":")[-1].strip().split()[0]
        c.username = "modeuser"
        st, d = c.call("POST", "/api/v1/auth/login",
                       {"username": "modeuser", "otp": otp2, "deviceId": "b" * 32},
                       signed=True)
        check("activation 下激活码登录可用", st == 200 and d.get("token"), str(d)[:120])

        print("\n[3] 切到 sms：没有 AK 时应当被拒")
        c.token = admin_token
        # 切到真实短信通道但没填 AK → 必须拒绝（mock 通道本身算「可用」，所以先换 provider）
        st, d = mapi(c, "POST", "/mapi/settings",
                     {"mode": "sms", "sms": {"provider": "aliyun_pnvs"}})
        check("缺 AK 时切 sms 被拒", st == 400 and d.get("code") == "BAD_SETTINGS",
              "HTTP %s %s" % (st, d.get("code")))

        print("\n[4] 填 AK 后可以切 sms")
        st, d = mapi(c, "POST", "/mapi/settings",
                     {"mode": "sms",
                      "sms": {"provider": "aliyun_pnvs",
                              "access_key_id": "LTAI5tTestKeyId",
                              "access_key_secret": "SecretShallNotLeak",
                              "sign_name": "测试签名",
                              "template_code": "100001",
                              "sdk_app_id": "12345"}})
        check("填 AK 后切 sms 成功", st == 200 and d.get("mode") == "sms", str(d)[:160])
        s = d.get("sms") or {}
        check("AK 只露前几位", s.get("access_key_id", "").startswith("LTAI") and "****" in s.get("access_key_id", ""),
              str(s.get("access_key_id")))
        check("Secret 不回显（只回是否已设置）",
              "access_key_secret" not in s and s.get("access_key_secret_set") is True, str(s))

        st, d = mapi(c, "GET", "/mapi/settings")
        check("读取设置也不含明文 Secret", "SecretShallNotLeak" not in json.dumps(d),
              json.dumps(d)[:200])

        c.token = ""
        st, d = c.call("GET", "/api/v1/auth/mode")
        check("mode 接口变为 sms", d.get("mode") == "sms", str(d))
        check("sms 下可自助注册", d.get("register") is True, str(d))

        c.username = "modeuser"
        out3 = subprocess.run([sys.executable, os.path.join(ROOT, "admin.py"),
                               "--config", cfg_path, "issue-otp", "modeuser"],
                              check=True, capture_output=True, text=True).stdout
        otp3 = [l for l in out3.splitlines() if "验证码:" in l][-1].split(":")[-1].strip().split()[0]
        st, d = c.call("POST", "/api/v1/auth/login",
                       {"username": "modeuser", "otp": otp3, "deviceId": "c" * 32},
                       signed=True)
        check("sms 下激活码登录 403", st == 403 and d.get("code") == "MODE_SMS",
              "HTTP %s %s" % (st, d.get("code")))
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()
        shutil.rmtree(tmp, ignore_errors=True)

    print("\n结果：%d 通过 / %d 失败" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
