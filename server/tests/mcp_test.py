#!/usr/bin/env python3
"""MCP 管理通道自测：起临时 HTTPS 实例，用 JSON-RPC 把每个工具打一遍。

用法：python3 tests/mcp_test.py
覆盖：initialize、tools/list、鉴权、概览、建号/发码/归零/启停、
      发布（从本机路径）、推送/再推/撤回、审计、轮换 token。
"""

from __future__ import annotations

import json
import os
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
    p = s.getsockname()[1]
    s.close()
    return p


def rpc(base: str, token: str, method: str, params: dict | None = None,
        rid: int = 1, ctx=None):
    body = json.dumps({"jsonrpc": "2.0", "id": rid, "method": method,
                       "params": params or {}}).encode()
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(base + "/mcp", data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, context=ctx, timeout=20) as resp:
            raw = resp.read()
            return resp.status, json.loads(raw), dict(resp.headers)
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, json.loads(exc.read()), dict(exc.headers)
        except Exception:
            return exc.code, {}, dict(exc.headers)


def main() -> int:
    tmp = tempfile.mkdtemp(prefix="muyu-mcp-test-")
    port = free_port()
    mcp_port = free_port()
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
        "mcp": {"http_host": "127.0.0.1", "http_port": mcp_port},
        "max_body_bytes": 8192,
        "log": {"file": os.path.join(tmp, "logs", "s.log"), "level": "WARNING",
                "max_bytes": 1 << 20, "backups": 1},
        "admin": {"session_ttl": 3600, "password_file": "admin.json",
                  "max_upload_bytes": 8 << 20, "http_host": "", "http_port": 0},
        # 假 APK 无签名，放行检测；真实签名检测由 apkcheck_test.py 覆盖
        "security": {"expected_cn": "yuanjundi", "trusted_fingerprints": [],
                     "block_on_signature_mismatch": False, "block_on_high_risk": False},
    }
    # 假 APK 要放在服务端允许的白名单目录里（update 目录 / /tmp）
    os.makedirs(cfg["update"]["dir"], exist_ok=True)
    apk = os.path.join(cfg["update"]["dir"], "fake.apk")
    import zipfile as _zf
    with _zf.ZipFile(apk, "w", _zf.ZIP_DEFLATED) as z:
        z.writestr("classes.dex", b"dex\n035\x00" + os.urandom(300 * 1024))
        z.writestr("AndroidManifest.xml", b"\x03\x00\x08\x00\x00\x00")

    cfg_path = os.path.join(tmp, "config.json")
    with open(cfg_path, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh)

    proc = subprocess.Popen([sys.executable, os.path.join(ROOT, "muyu_server.py"),
                             "--config", cfg_path],
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            env=dict(os.environ, PYTHONUNBUFFERED="1"))
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    base = f"https://127.0.0.1:{port}"
    token = ""
    try:
        for _ in range(60):
            try:
                req = urllib.request.Request(base + "/api/v1/health")
                with urllib.request.urlopen(req, context=ctx, timeout=3) as r:
                    if r.status == 200:
                        break
            except Exception:
                pass
            time.sleep(0.2)
        else:
            out = proc.stdout.read(2000).decode("utf-8", "replace") if proc.stdout else ""
            print("服务起不来：\n" + out)
            return 1

        # 从 state/mcp.json 读 token（与真实部署一致的读取方式）
        mcp_path = os.path.join(tmp, "state", "mcp.json")
        for _ in range(30):
            if os.path.isfile(mcp_path):
                token = json.load(open(mcp_path, encoding="utf-8"))["token"]
                break
            time.sleep(0.2)
        check("首次启动生成 MCP token", bool(token), mcp_path)

        print("\n[1] 鉴权与握手")
        st, d, _ = rpc(base, "", "initialize", {"protocolVersion": "2025-03-26"}, ctx=ctx)
        check("无 token → 401", st == 401, str(st))
        st, d, h = rpc(base, "wrong-token", "initialize", {}, ctx=ctx)
        check("错误 token → 401", st == 401, str(st))
        st, d, h = rpc(base, token, "initialize", {"protocolVersion": "2025-03-26"}, ctx=ctx)
        check("initialize 200", st == 200 and d["result"]["serverInfo"]["name"] ==
              "muyu-woodfish-admin", str(d)[:160])
        check("返回 Mcp-Session-Id", bool(h.get("Mcp-Session-Id")))
        st, d, _ = rpc(base, token, "ping", ctx=ctx)
        check("ping", st == 200 and "result" in d, str(d)[:120])

        print("\n[2] 工具清单")
        st, d, _ = rpc(base, token, "tools/list", ctx=ctx)
        tools = d.get("result", {}).get("tools", [])
        check("tools/list 返回 15 个工具", len(tools) == 15, str(len(tools)))
        names = {t["name"] for t in tools}
        check("关键工具齐全", {"create_user", "issue_otp", "push_update",
                              "publish_apk_from_path"} <= names, str(names))

        def call(name, args, rid=1):
            st, d, _ = rpc(base, token, "tools/call",
                           {"name": name, "arguments": args}, rid=rid, ctx=ctx)
            r = d.get("result", {})
            txt = (r.get("content") or [{}])[0].get("text", "")
            return r.get("isError"), txt

        print("\n[3] 概览 / 建号 / 用户管理")
        err, txt = call("get_overview", {})
        ov = json.loads(txt)
        check("概览可读", not err and ov["users"]["total"] == 0, str(ov)[:120])

        err, txt = call("create_user", {"username": "alice", "note": "MCP 建的"})
        created = json.loads(txt)
        check("建号成功", not err and created["uid"] > 0, str(created)[:120])
        check("激活码格式正确", created["activation"].startswith("MUYU1."), txt[:40])
        check("验证码 6 位", len(created["otp"]) == 6, created.get("otp", ""))
        err, txt = call("list_users", {})
        check("用户列表含 alice", not err and "alice" in txt, txt[:120])
        err, txt = call("get_user_detail", {"username": "alice"})
        check("用户详情", not err and json.loads(txt)["user"]["username"] == "alice")
        err, txt = call("issue_otp", {"username": "alice"})
        check("重发验证码", not err and len(json.loads(txt)["otp"]) == 6, txt[:120])
        err, txt = call("set_user_status", {"username": "alice", "status": "disabled"})
        check("停用账号", not err and json.loads(txt)["status"] == "disabled")
        err, txt = call("set_user_status", {"username": "alice", "status": "active"})
        check("启用账号", not err and json.loads(txt)["status"] == "active")
        err, txt = call("reset_counter", {"username": "alice"})
        check("归零", not err and json.loads(txt)["count"] == 0, txt[:120])

        print("\n[4] 发布与推送")
        err, txt = call("publish_apk_from_path", {
            "path": apk, "versionCode": 99, "versionName": "9.9.9", "notes": "mcp test"})
        check("本机路径发布", not err and json.loads(txt)["release"]["versionCode"] == 99, txt[:160])
        outside = os.path.join(tmp, "outside.apk")
        with open(outside, "wb") as fh:
            fh.write(b"PK\x03\x04" + os.urandom(200 * 1024))
        err, txt = call("publish_apk_from_path", {
            "path": outside, "versionCode": 100, "versionName": "9.9.10"})
        check("路径白名单拦截", err and "只允许" in txt, txt[:120])
        err, txt = call("get_release", {})
        check("查看当前版本", not err and json.loads(txt)["versionCode"] == 99, txt[:120])
        err, txt = call("push_update", {"message": "mcp 推送测试", "force": True})
        pushed = json.loads(txt)["push"]
        check("推送", not err and pushed["force"], txt[:120])
        err, txt = call("push_update", {"reuse": True})
        check("再推一次 → round=2", not err and json.loads(txt)["push"]["round"] == 2, txt[:120])
        err, txt = call("clear_push", {})
        check("撤回推送", not err, txt[:120])

        print("\n[5] 审计 / 轮换 token")
        err, txt = call("get_audit", {"limit": 20})
        audit = json.loads(txt)
        check("审计含 MCP 操作", not err and any("mcp" in (x.get("detail") or "")
                                             for x in audit), txt[:200])
        old = token
        rotated = subprocess.run([sys.executable, os.path.join(ROOT, "admin.py"),
                                  "--config", cfg_path, "mcp-token", "--rotate"],
                                 check=True, capture_output=True, text=True).stdout
        new_token = [l.strip() for l in rotated.splitlines() if l.strip().startswith("muyu_")][0]
        check("轮换生成新 token", new_token != old, new_token[:20])
        st, d, _ = rpc(base, old, "tools/list", ctx=ctx)
        check("旧 token 立即失效", st == 401, str(st))
        st, d, _ = rpc(base, new_token, "tools/list", ctx=ctx)
        check("新 token 可用", st == 200, str(st))

        print("\n[6] 内网明文 MCP 口")
        plain = f"http://127.0.0.1:{mcp_port}"
        st, d, _ = rpc(plain, new_token, "initialize", {}, rid=99)
        check("明文口握手 200", st == 200 and "result" in d, str(d)[:120])
        st, d, _ = rpc(plain, new_token, "tools/list", rid=100)
        check("明文口 tools/list", st == 200 and len(d["result"]["tools"]) == 15, str(st))
        st, d, _ = rpc(plain, "bad", "tools/list", rid=101)
        check("明文口也要 token", st == 401, str(st))

        print(f"\n结果：{PASS} 通过 / {FAIL} 失败")
        return 0 if FAIL == 0 else 1
    finally:
        try:
            proc.terminate()
            proc.wait(timeout=5)
        except Exception:
            proc.kill()


if __name__ == "__main__":
    sys.exit(main())
