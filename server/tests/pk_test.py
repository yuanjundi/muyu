#!/usr/bin/env python3
"""PK 对战接口自测：起临时 HTTPS 实例，两个用户走完整流程。

覆盖：创建房间 / 自邀拒绝 / 邀请码加入 / 敲击上报 / 防连点器（超速+匀速机器）/
状态轮询（速度、倒计时）/ 附近匹配（共同 SSID 排前）/ 非房主解散被拒 / 超时自动结束。
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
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

import ec  # noqa: E402

PASS = FAIL = 0


def check(name, ok, detail=""):
    global PASS, FAIL
    if ok:
        PASS += 1
        print("  \033[32m✓\033[0m " + name)
    else:
        FAIL += 1
        print("  \033[31m✗\033[0m " + name + "  " + str(detail)[:160])


def free_port():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close()
    return p


def _sql(cfg, stmt: str):
    """测试里直接改库（拨时间模拟超时/倒计时结束），比 subprocess 起 Python 快且稳。"""
    import sqlite3
    conn = sqlite3.connect(cfg["db_path"])
    conn.execute(stmt)
    conn.commit()
    conn.close()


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
        self.point = None

    def signed(self, method, path, obj=None):
        # query 不参与签名（服务端验签只用 path），与客户端行为一致
        path_only, _, query = path.partition("?")
        body = b"" if obj is None else json.dumps(obj).encode()
        ts = int(time.time())
        nonce = secrets.token_urlsafe(18)
        digest = hashlib.sha256(body).hexdigest()
        canonical = f"MUYU1\n{method}\n{path_only}\n{ts}\n{nonce}\n{digest}".encode()
        sig = base64.b64encode(ec.sign(self.d, canonical)).decode()
        headers = {
            "X-Muyu-User": self.username, "X-Muyu-Ts": str(ts), "X-Muyu-Nonce": nonce,
            "X-Muyu-Sig": sig, "Content-Type": "application/json",
            "X-Muyu-App": "1.10.0/16", "X-Muyu-Device": "b" * 32,
        }
        if self.token:
            headers["Authorization"] = "Bearer " + self.token
        req = urllib.request.Request(self.base + path, data=body or None,
                                     headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, context=self.ctx, timeout=15) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())


def main() -> int:
    tmp = tempfile.mkdtemp(prefix="muyu-pk-test-")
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
        "log": {"file": os.path.join(tmp, "logs", "s.log"), "level": "WARNING",
                "max_bytes": 1 << 20, "backups": 1},
        "admin": {"session_ttl": 3600, "password_file": "admin.json",
                  "max_upload_bytes": 8 << 20, "http_host": "", "http_port": 0},
        "security": {"expected_cn": "yuanjundi", "trusted_fingerprints": [],
                     "block_on_signature_mismatch": False, "block_on_high_risk": False},
    }
    cfg_path = os.path.join(tmp, "config.json")
    with open(cfg_path, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh)

    proc = subprocess.Popen([sys.executable, os.path.join(ROOT, "muyu_server.py"),
                             "--config", cfg_path],
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            env=dict(os.environ, PYTHONUNBUFFERED="1"))
    base = f"https://127.0.0.1:{port}"
    server_out = None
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
            print("服务起不来：\n" + (proc.stdout.read(2000).decode("utf-8", "replace") or ""))
            return 1

        # 两个用户：admin CLI 建号 + OTP 登录
        clients = []
        for i, name in enumerate(("pkhost", "pkguest")):
            out = subprocess.run([sys.executable, os.path.join(ROOT, "admin.py"),
                                  "--config", cfg_path, "create-user", name],
                                 check=True, capture_output=True, text=True).stdout
            act = [l for l in out.splitlines() if l.startswith("MUYU1.")][0]
            otp = [l for l in out.splitlines() if "验证码:" in l][-1].split(":")[-1].strip().split()[0]
            c = Client(base)
            parts = act.split(".")
            pkcs8 = base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4))
            c.d = pkcs8_priv(pkcs8)
            c.point = ec.derive_pub(c.d)
            c.username = name
            st, resp = c.signed("POST", "/api/v1/auth/login",
                                {"username": name, "otp": otp,
                                 "deviceId": "b" * 32, "client": "test"})
            check("%s 登录" % name, st == 200, str(resp)[:120])
            c.token = resp.get("token", "")
            clients.append(c)
        host, guest = clients

        print("\n[1] 创建与加入")
        st, d = host.signed("POST", "/api/v1/pk/create",
                            {"signal": {"ssids": ["home-wifi"], "gps": [31.13, 121.37]}})
        check("创建房间", st == 200 and d.get("code"), str(d)[:120])
        code = d["code"]
        rid = d["roomId"]
        check("时长 60 秒", d.get("durationSec") == 60, d.get("durationSec"))
        check("create 返回 createdAt", d.get("createdAt", 0) > 0, d.get("createdAt"))
        st, d = host.signed("POST", "/api/v1/pk/join", {"code": code})
        check("房主自邀被拒", st == 409, str(st))
        st, d = guest.signed("POST", "/api/v1/pk/join", {"code": code.upper()})
        check("邀请码加入进入待准备", st == 200 and d["state"]["status"] == "ready", str(d)[:160])
        check("双方名字正确", d["state"]["host"] == "pkhost" and d["state"]["guest"] == "pkguest",
              str(d["state"])[:120])
        check("ready 标记初始为 0",
              not d["state"]["readyHost"] and not d["state"]["readyGuest"], str(d["state"])[:160])

        print("\n[1.5] 准备流程（双方都准备才开局 + 3 秒倒计时）")
        st, d = guest.signed("POST", "/api/v1/pk/ready", {"roomId": rid, "ready": True})
        check("挑战者点准备", st == 200 and d["state"]["status"] == "ready"
              and d["state"]["readyGuest"], str(d)[:160])
        st, d = guest.signed("POST", "/api/v1/pk/ready", {"roomId": rid, "ready": False})
        check("可以取消准备", st == 200 and not d["state"]["readyGuest"], str(d)[:160])
        st, d = guest.signed("POST", "/api/v1/pk/ready", {"roomId": rid, "ready": True})
        st, d = host.signed("POST", "/api/v1/pk/ready", {"roomId": rid, "ready": True})
        check("双方准备 → 转对战中", st == 200 and d["state"]["status"] == "active", str(d)[:160])
        check("开局倒计时 = 开场窗口", d["state"]["countdown"] in (7, 8), str(d["state"])[:160])

        # 倒计时未走完时敲击应被拒：把 started_at 拨到未来，确定性测试
        _sql(cfg, f"UPDATE pk_rooms SET started_at=strftime('%s','now')+30 WHERE id={rid}")
        st, d = host.signed("POST", "/api/v1/pk/hit",
                            {"roomId": rid, "clientTs": int(time.time() * 1000),
                             "intervalMs": 150})
        check("倒计时内敲击无效", st == 200 and not d["accepted"], str(d)[:120])
        # 倒计时结束（把 started_at 拨回过去）
        _sql(cfg, f"UPDATE pk_rooms SET started_at=strftime('%s','now')-1, "
                  f"ends_at=strftime('%s','now')+59 WHERE id={rid}")

        print("\n[2] 敲击与防连点器")
        st, d = host.signed("POST", "/api/v1/pk/hit",
                            {"roomId": rid, "clientTs": int(time.time() * 1000),
                             "intervalMs": 150})
        check("正常敲击计入", st == 200 and d["accepted"] and d["count"] == 1, str(d)[:120])
        st, d = host.signed("POST", "/api/v1/pk/hit",
                            {"roomId": rid, "clientTs": int(time.time() * 1000),
                             "intervalMs": 10})
        check("60ms 以下丢弃", st == 200 and not d["accepted"] and d["reason"] == "TOO_FAST",
              str(d)[:120])
        # 匀速机器：连续 10 击，间隔 180ms 且几乎均匀
        for i in range(10):
            st, d = guest.signed("POST", "/api/v1/pk/hit",
                                 {"roomId": rid, "clientTs": int(time.time() * 1000),
                                  "intervalMs": 180})
        st, d = guest.signed("POST", "/api/v1/pk/hit",
                             {"roomId": rid, "clientTs": int(time.time() * 1000),
                              "intervalMs": 180})
        check("匀速机器被判 AUTOCLICKER", not d["accepted"] and d.get("flagged"), str(d)[:160])
        st, d = host.signed("GET", "/api/v1/pk/state?roomId=%d" % rid)
        # 匀速机器从第 8 击开始被拦：10 击里只有前 8 击入账
        check("state 双方计数正确", d["state"]["hostHits"] == 1 and d["state"]["guestHits"] == 8,
              str(d["state"])[:200])
        check("guest 的机器击被丢弃", d["state"]["guestHits"] < 10, d["state"]["guestHits"])

        print("\n[3] 附近匹配")
        st, w1 = host.signed("POST", "/api/v1/pk/create",
                             {"signal": {"ssids": ["home-wifi"], "btName": "MI-13-测试机"}})
        st, w2 = host.signed("POST", "/api/v1/pk/create", {"signal": {"ssids": ["other-net"]}})
        # 3.1.0：信号重新参与匹配（之前被 _normalize_signal({}) 掏空，附近永远为空）
        st, d = guest.signed("GET", "/api/v1/pk/nearby?ssids=home-wifi&lat=31.13&lng=121.37")
        check("同 WiFi 出现在附近匹配", st == 200 and any(r.get("sameWifi") for r in d["rooms"]),
              str(d)[:200])
        st, d = guest.signed("GET", "/api/v1/pk/nearby?ssids=nobody-here")
        check("不同 WiFi 不进附近匹配", st == 200 and not d["rooms"], str(d)[:200])
        st, d = guest.signed("GET", "/api/v1/pk/nearby?phase=any")
        check("随机模式仍能匹配房间", st == 200 and len(d["rooms"]) >= 2, str(d)[:200])
        import sqlite3 as _sq3
        _c = _sq3.connect(cfg["db_path"])
        row = _c.execute("SELECT signal_json FROM pk_rooms WHERE code=?", (w1["code"],)).fetchone()
        _c.close()
        check("建房信号已入库且 SSID 是哈希",
              bool(row) and "home-wifi" not in str(row), str(row)[:120])

        print("\n[4] 权限与解散")
        st, d = guest.signed("POST", "/api/v1/pk/cancel", {"roomId": rid})
        check("非房主解散被拒", st == 403, str(st))
        st, d = host.signed("POST", "/api/v1/pk/cancel", {"roomId": rid})
        check("房主解散", st == 200 and d.get("cancelled"), str(d)[:120])
        st, d = host.signed("GET", "/api/v1/pk/state?roomId=%d" % rid)
        check("解散后状态 cancelled", d["state"]["status"] == "cancelled", str(d)[:120])

        print("\n[5] 超时自动结束")
        st, d = host.signed("POST", "/api/v1/pk/create", {"signal": {}})
        code2 = d["code"]; rid2 = d["roomId"]
        st, d = guest.signed("POST", "/api/v1/pk/join", {"code": code2})
        st, d = guest.signed("POST", "/api/v1/pk/ready", {"roomId": rid2, "ready": True})
        st, d = host.signed("POST", "/api/v1/pk/ready", {"roomId": rid2, "ready": True})
        check("第二局进入对战中", st == 200 and d["state"]["status"] == "active", str(d)[:120])
        # 直接把 ends_at 拨回过去，模拟对局超时
        _sql(cfg, f"UPDATE pk_rooms SET ends_at=strftime('%s','now')-5 WHERE id={rid2}")
        st, d = host.signed("GET", "/api/v1/pk/state?roomId=%d" % rid2)
        check("超时自动 finished", d["state"]["status"] == "finished", str(d)[:120])
        check("secondsLeft 归 0", d["state"]["secondsLeft"] == 0, d["state"]["secondsLeft"])

        print("\n[5a] 结算缓冲窗（最后一击不丢）")
        st, d = host.signed("POST", "/api/v1/pk/create", {"signal": {}})
        code_s = d["code"]; rid_s = d["roomId"]
        st, d = guest.signed("POST", "/api/v1/pk/join", {"code": code_s})
        st, d = guest.signed("POST", "/api/v1/pk/ready", {"roomId": rid_s, "ready": True})
        st, d = host.signed("POST", "/api/v1/pk/ready", {"roomId": rid_s, "ready": True})
        # 拨到「刚过 60 秒」：还在 4 秒结算缓冲窗内
        _sql(cfg, f"UPDATE pk_rooms SET started_at=strftime('%s','now')-60, "
                  f"ends_at=strftime('%s','now')-1 WHERE id={rid_s}")
        st, d = host.signed("GET", "/api/v1/pk/state?roomId=%d" % rid_s)
        check("到点后进入结算缓冲", st == 200 and d["state"]["status"] == "active"
              and d["state"].get("settling") is True and d["state"]["secondsLeft"] == 0,
              str(d["state"])[:180])
        st, d = guest.signed("POST", "/api/v1/pk/hit",
                             {"roomId": rid_s, "clientTs": int(time.time() * 1000),
                              "intervalMs": 180})
        check("缓冲窗内最后一击被收下", st == 200 and d.get("accepted") is True, str(d)[:140])
        check("服务端计数已累加", int(d.get("count") or 0) >= 1, str(d.get("count")))
        now_ms = int(time.time() * 1000)
        st, d = guest.signed("POST", "/api/v1/pk/hits", {"roomId": rid_s, "hits": [
            {"clientTs": now_ms - 600, "intervalMs": 180},
            {"clientTs": now_ms - 400, "intervalMs": 200},
            {"clientTs": now_ms - 200, "intervalMs": 190},
        ]})
        check("批量补传 3 击", st == 200 and d.get("accepted") == 3, str(d)[:140])
        time.sleep(4.4)
        st, dh = host.signed("GET", "/api/v1/pk/state?roomId=%d" % rid_s)
        st, dg = guest.signed("GET", "/api/v1/pk/state?roomId=%d" % rid_s)
        check("缓冲窗关闭后 finished", dh["state"]["status"] == "finished",
              str(dh["state"])[:140])
        check("双方最终计数完全一致",
              dh["state"]["hostHits"] == dg["state"]["hostHits"]
              and dh["state"]["guestHits"] == dg["state"]["guestHits"],
              "host %s:%s vs guest %s:%s" % (dh["state"]["hostHits"], dh["state"]["guestHits"],
                                             dg["state"]["hostHits"], dg["state"]["guestHits"]))

        print("\n[6] 待准备房间可解散")
        st, d = host.signed("POST", "/api/v1/pk/create", {"signal": {}})
        code3 = d["code"]; rid3 = d["roomId"]
        st, d = guest.signed("POST", "/api/v1/pk/join", {"code": code3})
        check("加入后处于待准备", st == 200 and d["state"]["status"] == "ready", str(d)[:120])
        st, d = host.signed("POST", "/api/v1/pk/cancel", {"roomId": rid3})
        check("待准备房间房主可解散", st == 200 and d.get("cancelled"), str(d)[:120])

        print("\n[7] 连点器处罚：弹窗 → 踢出判负 → 累计封禁 → 解封恢复")
        import sqlite3 as _sq3

        def _q(stmt, args=()):
            c = _sq3.connect(cfg["db_path"])
            try:
                row = c.execute(stmt, args).fetchone()
                c.commit()
                return row
            finally:
                c.close()

        def new_game():
            st, d = host.signed("POST", "/api/v1/pk/create", {"signal": {}})
            rid = d["roomId"]
            guest.signed("POST", "/api/v1/pk/join", {"code": d["code"]})
            guest.signed("POST", "/api/v1/pk/ready", {"roomId": rid, "ready": True})
            host.signed("POST", "/api/v1/pk/ready", {"roomId": rid, "ready": True})
            # 开局倒计时是动态的（有人装备天幕会拉到 5 秒以上），
            # 必须按 startedAt 等，不能写死 sleep
            st, s = host.signed("GET", "/api/v1/pk/state?roomId=%d" % rid)
            started = int((s.get("state") or {}).get("startedAt") or 0)
            while int(time.time()) <= started:
                time.sleep(0.4)
            return rid

        def machine_hits(rid, n=11):
            last = None
            for _ in range(n):
                last = guest.signed("POST", "/api/v1/pk/hit",
                                    {"roomId": rid, "clientTs": int(time.time() * 1000),
                                     "intervalMs": 180})
            return last[1]

        # 前面的防连点测试已经记过一次，这里清零，从 0 开始验证累计逻辑
        _q("UPDATE users SET cheat_count=0, banned_until=0 WHERE username='pkguest'")
        rid7 = new_game()
        _dbg = _q("SELECT status, started_at, ends_at FROM pk_rooms WHERE id=?", (rid7,))
        import time as _t
        print("   [debug] room=%s now=%d started_at=%s ends_at=%s" % (rid7, int(_t.time()), _dbg[1], _dbg[2]))
        d = machine_hits(rid7)
        check("判定为连点器并回传计数",
              d.get("flagged") is True and int(d.get("cheatCount") or 0) == 1, str(d)[:160])
        check("回传判定上限 3", int(d.get("cheatLimit") or 0) == 3, str(d.get("cheatLimit")))
        check("第一次还不封", int(d.get("bannedUntil") or 0) == 0, str(d.get("bannedUntil")))
        d = machine_hits(rid7, 6)
        check("同一局不重复记账", int(d.get("cheatCount") or 0) == 1, str(d.get("cheatCount")))

        print("\n[7a] 踢出并判对方胜")
        st, dk = guest.signed("POST", "/api/v1/pk/kick", {"roomId": rid7})
        check("被判定方可主动退出", st == 200 and dk.get("kicked") is True, str(dk)[:140])
        host_uid = int(_q("SELECT host_uid FROM pk_rooms WHERE id=?", (rid7,))[0])
        check("胜者是房主", int(dk.get("winnerUid") or 0) == host_uid, str(dk)[:140])
        st, ds = host.signed("GET", "/api/v1/pk/state?roomId=%d" % rid7)
        check("房间已结束", ds["state"]["status"] == "finished", str(ds["state"])[:120])
        check("winnerUid 已落库", int(ds["state"].get("winnerUid") or 0) == host_uid,
              str(ds["state"].get("winnerUid")))

        print("\n[7b] 累计到 3 次自动封一天")
        for i in (2, 3):
            ridx = new_game()
            d = machine_hits(ridx)
            check("第 %d 次判定计数=%d" % (i, i), int(d.get("cheatCount") or 0) == i,
                  str(d.get("cheatCount")))
        check("满 3 次后写入封禁", int(d.get("bannedUntil") or 0) > int(time.time()),
              str(d.get("bannedUntil")))
        ban_left = int(d.get("bannedUntil") or 0) - int(time.time())
        check("封禁时长约一天", abs(ban_left - 86400) < 120, "left=%d" % ban_left)

        print("\n[7c] 封禁期间禁止参与匹配与房间")
        st, d = guest.signed("POST", "/api/v1/pk/create", {"signal": {}})
        check("封禁后建房 → 403 BANNED", st == 403 and d.get("code") == "BANNED", str(d)[:140])
        st, d = guest.signed("POST", "/api/v1/pk/join", {"code": "AAAAAA"})
        check("封禁后加入 → 403 BANNED", st == 403 and d.get("code") == "BANNED", str(d)[:140])
        st, d = guest.signed("GET", "/api/v1/pk/nearby?phase=any")
        check("封禁后查匹配 → 403 BANNED", st == 403 and d.get("code") == "BANNED", str(d)[:140])
        st, d = host.signed("POST", "/api/v1/pk/create", {"signal": {}})
        check("未被封的账号照常建房", st == 200, str(d)[:100])

        print("\n[7d] 解封后恢复（后台接口口径在 admin_test 覆盖）")
        guest_uid = int(_q("SELECT id FROM users WHERE username='pkguest'")[0])
        _q("UPDATE users SET banned_until=0, cheat_count=0 WHERE id=?", (guest_uid,))
        st, d = guest.signed("POST", "/api/v1/pk/create", {"signal": {}})
        check("解封后可以建房", st == 200, str(d)[:140])

        print("\n结果：%d 通过 / %d 失败" % (PASS, FAIL))
        return 0 if FAIL == 0 else 1
    finally:
        try:
            proc.terminate()
            proc.wait(timeout=5)
        except Exception:
            proc.kill()


if __name__ == "__main__":
    sys.exit(main())
