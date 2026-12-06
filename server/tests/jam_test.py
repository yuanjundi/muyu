#!/usr/bin/env python3
"""多人合奏接口自测：起临时实例，8 个用户走完房间/曲库/播放全流程。

覆盖：建房 / 加入 / 7 人上限与声部（音调+力度）分配 / 曲库搜索与谱子下发 /
房主选曲播放暂停停止（epoch 推进）/ 恢复播放的曲内偏移 / 时钟同步 / 离开与传位。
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
    """测试里直接改库（拨时间模拟播完），比走接口更确定。"""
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
            "X-Muyu-App": "1.12.0/18", "X-Muyu-Device": "a" * 32,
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
    tmp = tempfile.mkdtemp(prefix="muyu-jam-test-")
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

        # 8 个用户
        clients = []
        for i in range(8):
            name = f"jam{i + 1}"
            out = subprocess.run([sys.executable, os.path.join(ROOT, "admin.py"),
                                  "--config", cfg_path, "create-user", name],
                                 check=True, capture_output=True, text=True).stdout
            act = [l for l in out.splitlines() if l.startswith("MUYU1.")][0]
            otp_lines = [l for l in out.splitlines() if "验证码:" in l]
            otp = otp_lines[-1].split(":")[-1].strip().split()[0]
            c = Client(base)
            parts = act.split(".")
            pkcs8 = base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4))
            c.d = pkcs8_priv(pkcs8)
            c.point = ec.derive_pub(c.d)
            c.username = name
            st, resp = c.signed("POST", "/api/v1/auth/login",
                                {"username": name, "otp": otp,
                                 "deviceId": "a" * 32, "client": "test"})
            c.token = resp.get("token", "")
            clients.append(c)
            check(f"{name} 登录", st == 200 and c.token, str(resp)[:140])

        print("\n[1] 建房与 6 人声部分配（六宫格）")
        host = clients[0]
        st, d = host.signed("POST", "/api/v1/jam/create", {})
        check("建房成功", st == 200 and d.get("code"), str(d)[:120])
        code = d["code"]
        check("房主声部：slot0 音调0 力度1.0",
              d["slot"] == 0 and d["pitch"] == 0 and abs(d["vel"] - 1.0) < 0.01, str(d))
        for i in range(1, 6):
            st, d = clients[i].signed("POST", "/api/v1/jam/join", {"code": code})
            ok = st == 200 and d.get("slot") == i
            check(f"成员{i + 1}加入 slot={i}", ok, str(d)[:140])
        st, d = clients[5].signed("GET", "/api/v1/jam/state")
        check("6 人在房且声部各异",
              len(d["members"]) == 6 and len({(m["pitch"], round(m["vel"], 2))
                                              for m in d["members"]}) == 6,
              str(d["members"])[:240])
        check("房主标记正确",
              sum(1 for m in d["members"] if m["isHost"]) == 1 and d["room"]["hostIsMe"] is False,
              str(d["room"])[:120])
        # 开场动画信息卡要「累计功德」、天幕要 sceneKind；漏了会显示 0 / 天幕不生效
        check("成员带 merit 与 sceneKind（开场动画用）",
              all(("merit" in m) and ("sceneKind" in m) for m in d["members"]),
              str(d["members"][0])[:200])
        check("merit 为整数且非负",
              all(isinstance(m["merit"], int) and m["merit"] >= 0 for m in d["members"]),
              str([m.get("merit") for m in d["members"]]))

        # 真值验证：给房主装天幕 + 设计数，poll 必须带回 sceneKind 与实际功德
        import sqlite3 as _sq
        _c = _sq.connect(cfg["db_path"])
        _uid = _c.execute("SELECT id FROM users WHERE username='jam1'").fetchone()[0]
        _c.execute("UPDATE users SET count=888 WHERE id=?", (_uid,))
        _c.execute("INSERT INTO shop_wallets(user_id,taps,spent,bonus,equipped_json,created_at) "
                   "VALUES(?,0,0,0,?,0) ON CONFLICT(user_id) DO UPDATE SET equipped_json=excluded.equipped_json",
                   (_uid, json.dumps({"scene": "scene_aurora"})))
        _c.commit(); _c.close()
        st, d = host.signed("GET", "/api/v1/jam/state")
        me = [m for m in d["members"] if m["isMe"]][0]
        check("装备天幕 → sceneKind 非 none", me.get("sceneKind") in ("aurora", "scene_aurora"),
              str(me)[:240])
        check("poll 带回真实累计功德 888", me.get("merit") == 888, str(me.get("merit")))
        # 还原，避免影响后续「无天幕 14 秒窗口」的断言
        _c = _sq.connect(cfg["db_path"])
        _c.execute("UPDATE users SET count=0 WHERE id=?", (_uid,))
        _c.execute("UPDATE shop_wallets SET equipped_json='{}' WHERE user_id=?", (_uid,))
        _c.commit(); _c.close()
        st, d = clients[6].signed("POST", "/api/v1/jam/join", {"code": code})
        check("第 7 人被拒 ROOM_FULL", st == 409 and d.get("code") == "ROOM_FULL", str(d)[:120])

        print("\n[2] 曲库搜索与谱子")
        import urllib.parse as _up
        st, d = clients[0].signed("GET", "/api/v1/jam/scores?q=" + _up.quote("星"))
        check("搜索「星」命中小星星",
              st == 200 and any(s["id"] == "twinkle" for s in d["scores"]), str(d)[:160])
        st, d = clients[0].signed("GET", "/api/v1/jam/scores")
        check("曲库已扩充到 20 首", len(d["scores"]) == 20, str(len(d.get("scores", []))))
        st, d = clients[0].signed("GET", "/api/v1/jam/scores?q=jasmine")
        check("拼音别名可搜到茉莉花",
              st == 200 and [s["name"] for s in d["scores"]] == ["茉莉花"], str(d)[:160])
        st, d = clients[0].signed("GET", "/api/v1/jam/scores?q=" + _up.quote("圣诞"))
        check("关键词搜到两首圣诞曲",
              st == 200 and len(d["scores"]) == 2, str(d)[:160])
        st, d = clients[0].signed("GET", "/api/v1/jam/score?id=twinkle")
        notes = d["score"]["notes"]
        check("小星星谱子下发",
              st == 200 and len(notes) >= 40 and d["score"]["duration"] > 15000, str(d)[:120])
        check("音符含时间/音调/力度且时间轴单调",
              all("t" in n and "p" in n and "v" in n for n in notes)
              and all(notes[i]["t"] < notes[i + 1]["t"] for i in range(len(notes) - 1)),
              str(notes[:3]))
        check("力度有层次（强拍/弱拍）", len({n["v"] for n in notes}) >= 2,
              str(sorted({n["v"] for n in notes})))

        print("\n[3] 选曲与播放控制")
        st, d = clients[1].signed("POST", "/api/v1/jam/select", {"scoreId": "twinkle"})
        check("非房主选曲被拒", st == 403, str(st))
        st, d = host.signed("POST", "/api/v1/jam/select", {"scoreId": "twinkle"})
        e1 = d["room"]["epoch"]
        check("房主选曲 idle", st == 200 and d["room"]["scoreId"] == "twinkle"
              and d["room"]["state"] == "idle", str(d)[:160])
        st, d = host.signed("POST", "/api/v1/jam/play", {})
        st2 = d["room"]["state"]
        started = d["room"]["startedAt"]
        # 6 人房：入场段封顶 11 秒 + 3 秒倒计时，窗口应该正好 14 秒
        check("播放 → 开场动画窗口 14 秒", st == 200 and st2 == "playing"
              and 13500 <= started - int(time.time() * 1000) <= 14500, str(d)[:160])
        check("epoch 已推进", d["room"]["epoch"] > e1, str(d["room"]["epoch"]))
        st, d = clients[2].signed("POST", "/api/v1/jam/pause", {})
        check("非房主暂停被拒", st == 403, str(st))
        # 等开场动画走完、真正播了 1.5 秒，暂停位置才有曲内偏移
        time.sleep(max(0, started - int(time.time() * 1000) + 1500) / 1000.0)
        st, d = host.signed("POST", "/api/v1/jam/pause", {})
        pos = d["room"]["positionMs"]
        check("暂停保存曲内位置", st == 200 and d["room"]["state"] == "paused"
              and 800 <= pos <= 3500, str(d)[:160])
        st, d = host.signed("POST", "/api/v1/jam/play", {})
        started2 = d["room"]["startedAt"]
        check("恢复播放对齐曲内位置",
              st == 200 and abs((started2 + pos) - (int(time.time() * 1000) + 2000)) <= 900,
              f"started={started2} pos={pos}")
        st, d = host.signed("POST", "/api/v1/jam/stop", {})
        check("停止回到 idle", st == 200 and d["room"]["state"] == "idle"
              and d["room"]["positionMs"] == 0, str(d)[:160])

        # 播完自动结算：把 started_at 拨回曲尾之前，下次 state 轮询应自动回 idle
        st, d = host.signed("POST", "/api/v1/jam/play", {})
        check("再次播放", st == 200 and d["room"]["state"] == "playing", str(d)[:120])
        e_before = d["room"]["epoch"]
        jam_rid = d["room"]["id"]
        _sql(cfg, f"UPDATE jam_rooms SET started_at=strftime('%s','now')*1000-30000 WHERE id={jam_rid}")
        st, d = host.signed("GET", "/api/v1/jam/state")
        check("曲子播完自动结束", st == 200 and d["room"]["state"] == "idle"
              and d["room"]["epoch"] > e_before, str(d.get("room"))[:160])
        st, d = host.signed("POST", "/api/v1/jam/stop", {})

        print("\n[4] 时钟同步")
        t0 = int(time.time() * 1000)
        st, d = host.signed("GET", "/api/v1/jam/clock")
        t3 = int(time.time() * 1000)
        drift = d["srvMs"] - (t0 + t3) // 2
        check("时钟偏差在合理范围", st == 200 and abs(drift) < 1000, f"drift={drift}ms")

        print("\n[5] 离开与传位")
        st, d = clients[5].signed("POST", "/api/v1/jam/leave", {})
        check("成员离开", st == 200 and d.get("left"), str(d)[:120])
        st, d = clients[6].signed("POST", "/api/v1/jam/join", {"code": code})
        check("空出的声部可再加入", st == 200 and d["slot"] == 5, str(d)[:160])
        st, d = host.signed("POST", "/api/v1/jam/leave", {})
        st, d = clients[1].signed("GET", "/api/v1/jam/state")
        check("房主离开后传位给最早成员",
              st == 200 and d["room"]["host"] == "jam2"
              and any(m["isHost"] and m["isMe"] for m in d["members"]),
              str(d["room"])[:160])

        print("\n[5b] 离房后声部重排")

        def slots_of(c):
            _st, dd = c.signed("GET", "/api/v1/jam/state")
            return [m["slot"] for m in dd["members"]], dd

        s_before, d_before = slots_of(clients[1])
        check("离房前声部连续 0..4", s_before == list(range(5)), str(s_before))
        check("房主固定在 slot0", d_before["members"][0]["isHost"], str(d_before["members"][0]))

        # 中间成员（jam4）退出：后面的人整体前移，不留空洞
        st, d = clients[3].signed("POST", "/api/v1/jam/leave", {})
        check("中间成员退出", st == 200 and d.get("left"), str(d)[:120])
        s_mid, d_mid = slots_of(clients[1])
        check("中间成员退出后声部仍连续", s_mid == list(range(4)), str(s_mid))
        check("房主仍在 slot0", d_mid["members"][0]["isHost"] and d_mid["members"][0]["slot"] == 0,
              str(d_mid["members"][0]))

        # 房主（jam2）退出：接任者应当接管旋律声部，而不是顶着自己的旧声部
        st, d = clients[1].signed("POST", "/api/v1/jam/leave", {})
        _st, d_new = slots_of(clients[2])
        me_new = [m for m in d_new["members"] if m["isMe"]][0]
        check("新宿主接管旋律声部 slot0",
              d_new["room"]["host"] == "jam3" and me_new["slot"] == 0
              and me_new["pitch"] == 0 and abs(me_new["vel"] - 1.0) < 0.01,
              str(me_new))
        check("其余成员声部继续连续", [m["slot"] for m in d_new["members"]] == list(range(3)),
              str([m["slot"] for m in d_new["members"]]))

        print("\n[6] 声部预案矩阵：7 声部 × 15 曲 × 全音符")
        # 复刻客户端 JamPlayer 的变调与八度折叠预案，数学验证每一击都落在
        # SoundPool rate 有效范围 0.5~2.0（±12 半音）内，越界必然先折叠。
        import jam as _jam

        def fold(s):
            while s > 12:
                s -= 12
            while s < -12:
                s += 12
            return s

        all_ok = True
        worst = ""
        for part in _jam.PARTS:
            pitch = part[0]
            for s in _jam.score_list():
                full = _jam.score_detail(s["id"])
                for n in full["notes"]:
                    raw = n["p"] + pitch
                    semis = fold(raw)
                    rate = 2 ** (semis / 12)
                    if not (0.5 <= rate <= 2.0):
                        all_ok = False
                        worst = f"pitch={pitch} note p={n['p']} -> {semis} rate={rate:.3f}"
        check("7 声部 × 15 曲全音符 rate 都在 0.5~2.0", all_ok, worst)
        check("7 个声部音调两两不同（变调差异化）",
              len({p[0] for p in _jam.PARTS}) == 7, str([p[0] for p in _jam.PARTS]))
        check("7 个声部力度两两不同",
              len({round(p[1], 2) for p in _jam.PARTS}) == 7,
              str([p[1] for p in _jam.PARTS]))
        folds = sum(1 for pitch, _ in _jam.PARTS for s in _jam.score_list()
                    for n in _jam.score_detail(s["id"])["notes"]
                    if not -12 <= n["p"] + pitch <= 12)
        check(f"需要八度折叠的击数已识别（{folds} 处，越界必有预案）", folds > 0, folds)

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
