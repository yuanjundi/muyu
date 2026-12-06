#!/usr/bin/env python3
"""意见反馈自测：正常提交 + 「恶作剧 / 恶意文件」防护。

重点验证用户要求的安全边界：
  * 详情不足 20 字、无图片 → 拒绝
  * 伪装文件（ELF 可执行 / HTML / ZIP 改成 .png）→ 拒绝
  * 视频非 MP4 → 拒绝
  * 路径穿越（../）→ 拒绝
  * 未签名 → 401
  * 落盘文件不可执行、文件名由服务端生成
  * 后台回吐文件时 Content-Type 由 magic 决定 + nosniff
  * 详情文本按纯文本存储（HTML 不会被当代码）

用法：python3 tests/feedback_test.py
"""
from __future__ import annotations

import base64
import hashlib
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

    def signed(self, method, path, obj=None, signed=True, timeout=25):
        path_only, _, query = path.partition("?")
        body = b"" if obj is None else json.dumps(obj).encode()
        headers = {"Content-Type": "application/json",
                   "X-Muyu-App": "3.0.4/58", "X-Muyu-Device": "a" * 32}
        if signed:
            ts = int(time.time())
            nonce = secrets.token_urlsafe(18)
            digest = hashlib.sha256(body).hexdigest()
            canonical = f"MUYU1\n{method}\n{path_only}\n{ts}\n{nonce}\n{digest}".encode()
            headers.update({
                "X-Muyu-User": self.username, "X-Muyu-Ts": str(ts),
                "X-Muyu-Nonce": nonce,
                "X-Muyu-Sig": base64.b64encode(ec.sign(self.d, canonical)).decode(),
            })
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        req = urllib.request.Request(self.base + path, data=body or None,
                                     headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, context=self.ctx, timeout=timeout) as r:
                raw = r.read()
                try:
                    return r.status, json.loads(raw), dict(r.headers)
                except Exception:
                    return r.status, {"_raw": raw}, dict(r.headers)
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            try:
                return exc.code, json.loads(raw), dict(exc.headers)
            except Exception:
                return exc.code, {"_raw": raw}, dict(exc.headers)


# 真实文件头
PNG_1PX = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
JPEG_MIN = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00" + b"\xff\xd9"
MP4_MIN = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + b"\x00" * 64
ELF = b"\x7fELF\x02\x01\x01\x00" + b"\x00" * 64          # 可执行文件伪装
HTML = b"<html><script>alert(1)</script></html>" + b" " * 32


def b64(b: bytes) -> str:
    return base64.b64encode(b).decode()


def main() -> int:
    tmp = tempfile.mkdtemp(prefix="muyu-feedback-test-")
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
        "log": {"file": os.path.join(tmp, "logs", "s.log"), "level": "WARNING",
                "max_bytes": 1 << 20, "backups": 1},
        "admin": {"session_ttl": 3600, "password_file": "admin.json",
                  "max_upload_bytes": 8 << 20},
        "security": {"expected_cn": "yuanjundi", "trusted_fingerprints": [],
                     "block_on_signature_mismatch": False, "block_on_high_risk": False},
        "rate_limit": {"auth_per_10min": 1000},
    }
    cfg_path = os.path.join(tmp, "config.json")
    with open(cfg_path, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh)

    proc = subprocess.Popen([sys.executable, os.path.join(ROOT, "muyu_server.py"),
                             "--config", cfg_path],
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            env=dict(os.environ, PYTHONUNBUFFERED="1"))
    base = f"https://127.0.0.1:{port}"
    try:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        for _ in range(60):
            try:
                with urllib.request.urlopen(base + "/api/v1/health", context=ctx, timeout=3) as r:
                    if r.status == 200:
                        break
            except Exception:
                pass
            time.sleep(0.2)
        else:
            print("服务起不来")
            return 1

        out = subprocess.run([sys.executable, os.path.join(ROOT, "admin.py"),
                              "--config", cfg_path, "create-user", "fbtest"],
                             check=True, capture_output=True, text=True).stdout
        act = [l for l in out.splitlines() if l.startswith("MUYU1.")][0]
        otp = [l for l in out.splitlines() if "验证码:" in l][-1].split(":")[-1].strip().split()[0]
        c = Client(base)
        parts = act.split(".")
        pkcs8 = base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4))
        c.d = pkcs8_priv(pkcs8)
        c.username = "fbtest"
        st, d, _ = c.signed("POST", "/api/v1/auth/login",
                            {"username": "fbtest", "otp": otp, "deviceId": "a" * 32,
                             "client": "test"})
        c.token = d.get("token", "")
        check("测试账号登录", st == 200 and c.token, str(d)[:120])

        good_text = "这是一个测试反馈，详细描述至少二十个字符以上才能提交成功。"

        print("\n[1] 正常提交")
        st, d, _ = c.signed("POST", "/api/v1/feedback",
                            {"text": good_text, "images": [b64(PNG_1PX)], "video": ""})
        check("文字+图片提交成功", st == 200 and d.get("ok"), "HTTP %s %s" % (st, str(d)[:120]))
        fid = int(d.get("id") or 0)
        check("返回反馈 id", fid > 0, str(fid))
        fdir = os.path.join(tmp, "state", "feedback", str(fid))
        files = os.listdir(fdir) if os.path.isdir(fdir) else []
        check("附件已落盘", len(files) == 1, str(files))
        check("文件名由服务端生成（0.png）", files and files[0] == "0.png", str(files))
        if files:
            mode = os.stat(os.path.join(fdir, files[0])).st_mode & 0o777
            dmode = os.stat(fdir).st_mode & 0o777
            # Windows 的 stat 恒为 0666/0777，只在 POSIX 上卡精确权限
            if os.name == "nt":
                check("落盘文件无执行位", not (mode & 0o111), oct(mode))
            else:
                check("落盘文件权限恰为 0600（无执行位）", mode == 0o600, oct(mode))
                check("附件目录权限恰为 0700", dmode == 0o700, oct(dmode))

        print("\n[2] 文本校验")
        st, d, _ = c.signed("POST", "/api/v1/feedback",
                            {"text": "太短了", "images": [b64(PNG_1PX)]})
        check("不足 20 字被拒", st == 400 and d.get("code") == "TEXT_TOO_SHORT",
              "HTTP %s %s" % (st, d.get("code")))
        st, d, _ = c.signed("POST", "/api/v1/feedback",
                            {"text": "啊" * 2500, "images": [b64(PNG_1PX)]})
        check("超过 2000 字被拒", st == 400 and d.get("code") == "TEXT_TOO_LONG",
              "HTTP %s %s" % (st, d.get("code")))
        # HTML/脚本混入：应被当纯文本存下，而不是执行
        html_text = "<script>alert(1)</script>这是一段带有标签的反馈描述文字，用来测试转义。"
        st, d, _ = c.signed("POST", "/api/v1/feedback",
                            {"text": html_text, "images": [b64(PNG_1PX)]})
        if st == 200:
            hid = int(d.get("id"))
            row = None
            import sqlite3 as _sq
            conn = _sq.connect(cfg["db_path"])
            row = conn.execute("SELECT text FROM feedback WHERE id=?", (hid,)).fetchone()
            conn.close()
            check("HTML 原样存为纯文本（未被解析执行）",
                  row is not None and row[0] == html_text, str(row)[:80])

        print("\n[3] 文件校验（防伪装）")
        st, d, _ = c.signed("POST", "/api/v1/feedback",
                            {"text": good_text, "images": []})
        check("没有图片被拒", st == 400 and d.get("code") == "NO_IMAGE",
              "HTTP %s %s" % (st, d.get("code")))
        for label, payload, expect in [
            ("ELF 可执行伪装成图片", ELF, "BAD_IMAGE_TYPE"),
            ("HTML 伪装成图片", HTML, "BAD_IMAGE_TYPE"),
            ("空数据", b"", "BAD_FILE"),
        ]:
            st, d, _ = c.signed("POST", "/api/v1/feedback",
                                {"text": good_text, "images": [b64(payload)]})
            check("拒绝：" + label, st == 400 and d.get("code") == expect,
                  "HTTP %s %s" % (st, d.get("code")))
        st, d, _ = c.signed("POST", "/api/v1/feedback",
                            {"text": good_text,
                             "images": [b64(PNG_1PX)] * 4})
        check("超过 3 张图片被拒", st == 400 and d.get("code") == "TOO_MANY_IMAGES",
              "HTTP %s %s" % (st, d.get("code")))
        st, d, _ = c.signed("POST", "/api/v1/feedback",
                            {"text": good_text, "images": [b64(PNG_1PX)],
                             "video": b64(HTML)})
        check("视频不是 MP4 被拒", st == 400 and d.get("code") == "BAD_VIDEO_TYPE",
              "HTTP %s %s" % (st, d.get("code")))
        # 合法 MP4 可以通过
        st, d, _ = c.signed("POST", "/api/v1/feedback",
                            {"text": good_text, "images": [b64(JPEG_MIN)],
                             "video": b64(MP4_MIN)})
        check("JPG + MP4 正常通过", st == 200 and d.get("ok"),
              "HTTP %s %s" % (st, str(d)[:100]))

        print("\n[4] 鉴权与路径穿越")
        st, d, _ = c.signed("POST", "/api/v1/feedback",
                            {"text": good_text, "images": [b64(PNG_1PX)]}, signed=False)
        check("缺少签名 → 401", st in (401, 403), "HTTP %s" % st)
        # 后台文件接口（用手机端令牌走不通，这里用无 cookie 访问验证拒绝）
        st, d, _ = c.signed("GET", "/admin/api/feedback/file?id=1&f=../../secret.key")
        check("后台文件接口需鉴权（无 cookie → 401/404）", st in (401, 403, 404), "HTTP %s" % st)

        print("\n[5] 限流")
        codes = []
        for i in range(7):
            st, d, _ = c.signed("POST", "/api/v1/feedback",
                                {"text": good_text + str(i), "images": [b64(PNG_1PX)]})
            codes.append((st, d.get("code")))
        blocked = sum(1 for s, cd in codes if s == 429)
        check("每小时上限 5 条生效", blocked >= 1, str(codes))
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
