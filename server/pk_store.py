"""PK 对战的存储扩展（作为 Store 的 mixin）。

单独文件是为了不把 store.py 撑爆；muyu_server 里把方法挂到 Store 实例上。
所有写操作用 store._conn() 的 thread-local 连接，和现有代码一致。
"""

from __future__ import annotations

import json
import math
import time

PK_DURATION_SEC = 60
# 结算缓冲窗：60 秒到点后仍留 1.8 秒收尾，等最后几击上传完再定死分数。
# 关键点是「先收完再结算」——否则客户端本地多出来的击会被服务端整片丢掉，
# 两边手机与后台三处数字必然对不上。
PK_SETTLE_SEC = 4.0   # 结算缓冲：给网络差的客户端留补传时间
READY_COUNTDOWN_SEC = 8     # 双方就绪后的「开场窗口」兜底值（两人都没天幕时正好用满）
# 客户端在 started_at 之前不能敲（pk_hit 会拒），所以这段是纯动画时间，
# 用户的 60 秒一秒不少；老版本客户端只是多等几秒倒计时，照样能打。


class PKStoreMixin:
    # 这些由 Store 提供：_conn()

    def pk_create(self, uid: int, code: str, signal: dict) -> int:
        now = int(time.time())
        cur = self._conn().execute(
            "INSERT INTO pk_rooms(code, host_uid, signal_json, created_at) VALUES(?,?,?,?)",
            (code[:16], int(uid), json.dumps(signal or {}, ensure_ascii=False), now))
        self._conn().commit()
        return int(cur.lastrowid)

    def pk_room_by_code(self, code: str):
        return self._conn().execute(
            "SELECT * FROM pk_rooms WHERE code=?", (code.strip()[:16],)).fetchone()

    def pk_room(self, room_id: int):
        return self._conn().execute(
            "SELECT * FROM pk_rooms WHERE id=?", (int(room_id),)).fetchone()

    def pk_nearby(self, uid: int, signal: dict, limit: int = 8,
                  any_phase: bool = False):
        """any_phase=False 只返回附近的人；True 随机匹配（全部等待房间，附近排前）。

        2026-12-09 恢复：这段曾被改成「永远返回空列表」，导致附近匹配永远空转 60 秒。
        附近判定 = 同 Wi-Fi（SSID 哈希交集）/ 同蓝牙名 / GPS 距离 ≤ 5km。
        """
        rows = self._conn().execute(
            "SELECT * FROM pk_rooms WHERE status='waiting' AND host_uid<>? "
            "AND created_at>? ORDER BY created_at DESC LIMIT 64",
            (int(uid), int(time.time()) - 300)).fetchall()
        want = set(signal.get("ssids") or [])
        my_bt = str(signal.get("btName") or "")
        out = []
        for r in rows:
            try:
                other = json.loads(r["signal_json"] or "{}")
            except Exception:
                other = {}
            common = len(want & set(other.get("ssids") or []))
            same_bt = bool(my_bt) and my_bt == str(other.get("btName") or "")
            gps, og = signal.get("gps"), other.get("gps")
            dist = None
            if gps and og and len(gps) == 2 and len(og) == 2:
                # 粗略公里数，只用于排序，不对外暴露精确坐标
                try:
                    dist = math.hypot((float(gps[0]) - float(og[0])) * 111,
                                      (float(gps[1]) - float(og[1])) * 78)
                except (TypeError, ValueError):
                    dist = None
            out.append((r, common, same_bt, dist))
        # 排序：同 Wi-Fi 数 > 同蓝牙名 > 距离近 > 新房间靠前
        out.sort(key=lambda x: (-x[1], 0 if x[2] else 1,
                                x[3] if x[3] is not None else 9999))
        items = [{
            "id": int(r["id"]), "code": r["code"],
            "host": self._username(int(r["host_uid"])),
            "sameWifi": common > 0,
            "sameBt": same_bt,
            "isNearby": common > 0 or same_bt or (dist is not None and dist <= 5.0),
            "distanceKm": round(dist, 2) if dist is not None else None,
            "btName": str(other.get("btName") or "")[:32],
            "createdAt": int(r["created_at"]),
        } for r, common, same_bt, dist in out[:limit * 2]]
        if not any_phase:
            items = [x for x in items if x["isNearby"]]
        return items[:limit]

    def _username(self, uid: int) -> str:
        row = self._conn().execute(
            "SELECT username FROM users WHERE id=?", (int(uid),)).fetchone()
        return row["username"] if row else ""

    def pk_join(self, room_id: int, uid: int, signal: dict | None = None) -> bool:
        r = self.pk_room(room_id)
        if r is None or r["status"] != "waiting" or int(r["host_uid"]) == int(uid):
            return False
        # 满员后进入 ready（待准备）：双方各点一次「准备」才真正开局
        cur = self._conn().execute(
            "UPDATE pk_rooms SET guest_uid=?, status='ready', ready_host=0, ready_guest=0, "
            "started_at=0, ends_at=0, guest_signal_json=? WHERE id=? AND status='waiting'",
            (int(uid), json.dumps(signal or {}, ensure_ascii=False), int(room_id)))
        self._conn().commit()
        return cur.rowcount > 0

    def pk_ready(self, room_id: int, uid: int, ready: bool) -> dict | None:
        """玩家在 ready 房间里点/取消「准备」。双方都就绪 → 转 active（含 3 秒倒计时）。"""
        r = self.pk_room(room_id)
        if r is None or r["status"] != "ready":
            return None
        if int(uid) not in (int(r["host_uid"]), int(r["guest_uid"])):
            return None
        col = "ready_host" if int(uid) == int(r["host_uid"]) else "ready_guest"
        flag = 1 if ready else 0
        conn = self._conn()
        conn.execute("UPDATE pk_rooms SET %s=? WHERE id=? AND status='ready'" % col,
                     (flag, int(room_id)))
        conn.commit()
        row = self.pk_room(room_id)
        if flag and int(row["ready_host"]) and int(row["guest_uid"]) and int(row["ready_guest"]):
            now = int(time.time())
            # 有人装备了天幕就把开场窗口拉长到「他的 5 秒入场 + 3 秒倒计时」，
            # 公式与 jam.intro_lead_ms 保持一致（客户端也用同一套）
            import jam as _jam
            flags = [self.shop_cosmetics(int(row["host_uid"])).get("scene", "scene_none")
                     != "scene_none"]
            flags.append(self.shop_cosmetics(int(row["guest_uid"])).get("scene", "scene_none")
                         != "scene_none")
            lead_sec = max(READY_COUNTDOWN_SEC, round(_jam.intro_lead_ms(2, flags) / 1000.0))
            conn.execute(
                "UPDATE pk_rooms SET status='active', started_at=?, ends_at=? "
                "WHERE id=? AND status='ready'",
                (now + lead_sec, now + lead_sec + PK_DURATION_SEC,
                 int(room_id)))
            conn.commit()
            row = self.pk_room(room_id)
        return self.pk_state(room_id, uid)

    def pk_hit(self, room_id: int, uid: int, side: str,
               client_ts: int, interval_ms: int) -> tuple[bool, int]:
        r = self.pk_room(room_id)
        if r is None or r["status"] != "active":
            return False, 0
        # 60 秒到点后的缓冲窗内仍收击（客户端最后一击可能还在路上），窗一关就定死
        if time.time() > int(r["ends_at"]) + PK_SETTLE_SEC:
            return False, 0
        # 开局 3 秒倒计时还没走完（started_at 在未来）→ 不吃敲击
        if int(time.time()) < int(r["started_at"]):
            return False, 0
        expected = "host" if int(uid) == int(r["host_uid"]) else "guest"
        if side != expected:
            return False, 0
        conn = self._conn()
        conn.execute(
            "INSERT INTO pk_hits(room_id, uid, side, client_ts, interval_ms, created_at) "
            "VALUES(?,?,?,?,?,?)",
            (int(room_id), int(uid), side, int(client_ts), int(interval_ms), int(time.time())))
        col = "host_hits" if side == "host" else "guest_hits"
        conn.execute("UPDATE pk_rooms SET %s=%s+1 WHERE id=?" % (col, col), (int(room_id),))
        conn.commit()
        row = conn.execute("SELECT %s n FROM pk_rooms WHERE id=?" % col,
                           (int(room_id),)).fetchone()
        return True, int(row["n"])

    def pk_hits_batch(self, room_id: int, uid: int, side: str,
                      items: list[tuple[int, int]]) -> tuple[int, int]:
        """一次补传多击：单事务写库 + 一次性加计数，返回 (写入数, 这个人的总数)。"""
        if not items:
            return 0, 0
        conn = self._conn()
        now = int(time.time())
        conn.executemany(
            "INSERT INTO pk_hits(room_id, uid, side, client_ts, interval_ms, created_at) "
            "VALUES(?,?,?,?,?,?)",
            [(int(room_id), int(uid), side, int(ts), int(itv), now) for ts, itv in items])
        col = "host_hits" if side == "host" else "guest_hits"
        conn.execute("UPDATE pk_rooms SET %s=%s+? WHERE id=?" % (col, col),
                     (len(items), int(room_id)))
        conn.commit()
        row = conn.execute("SELECT %s n FROM pk_rooms WHERE id=?" % col,
                           (int(room_id),)).fetchone()
        return len(items), int(row["n"]) if row else 0

    def pk_state(self, room_id: int, uid: int) -> dict | None:
        r = self.pk_room(room_id)
        if r is None:
            return None
        now = int(time.time())
        if r["status"] == "active" and time.time() > int(r["ends_at"]) + PK_SETTLE_SEC:
            self.pk_finish(room_id)
            r = self.pk_room(room_id)
        # 60 秒到点但缓冲窗还没关：标记「结算中」，双方客户端据此锁住输入并继续收数
        settling = (r["status"] == "active"
                    and now >= int(r["ends_at"]) > 0)
        settle_left_ms = 0
        if settling:
            settle_left_ms = max(0, int((int(r["ends_at"]) + PK_SETTLE_SEC
                                         - time.time()) * 1000))

        def speed(side: str) -> int:
            row = self._conn().execute(
                "SELECT COUNT(*) n FROM pk_hits WHERE room_id=? AND side=? AND created_at>=?",
                (int(room_id), side, now - 5)).fetchone()
            return int(int(row["n"]) / 5)

        # 隐私硬规则：不再返回对方蓝牙名 / GPS / Wi-Fi 字段

        # 2.0.0：房间内木鱼展示需要双方当前装备（皮肤 / 入场动效）
        host_cos = self.shop_cosmetics(int(r["host_uid"]))
        guest_cos = self.shop_cosmetics(int(r["guest_uid"])) if r["guest_uid"] else {}
        # 开场动画要展示「累计功德 + 段位」，功德直接给（段位目前只有占位文案）
        def merit_of(u: int) -> int:
            if not u:
                return 0
            row = self._conn().execute("SELECT count FROM users WHERE id=?", (int(u),)).fetchone()
            return max(0, int(row["count"])) if row else 0
        return {
            "id": int(r["id"]), "code": r["code"], "status": r["status"],
            "host": self._username(int(r["host_uid"])),
            "hostUid": int(r["host_uid"]),
            "guestUid": int(r["guest_uid"]) if r["guest_uid"] else 0,
            "hostSkin": host_cos.get("skin", "skin_default"),
            "hostPalette": host_cos.get("palette", []),
            "hostAccent": host_cos.get("accent", ""),
            "hostEntry": host_cos.get("entry", ""),
            "hostScene": host_cos.get("scene", "scene_none"),
            "hostSceneKind": host_cos.get("sceneKind", "none"),
            "hostMerit": merit_of(int(r["host_uid"])),
            "guest": self._username(int(r["guest_uid"])) if r["guest_uid"] else "",
            "guestSkin": guest_cos.get("skin", "skin_default"),
            "guestPalette": guest_cos.get("palette", []),
            "guestAccent": guest_cos.get("accent", ""),
            "guestEntry": guest_cos.get("entry", ""),
            "guestScene": guest_cos.get("scene", "scene_none"),
            "guestSceneKind": guest_cos.get("sceneKind", "none"),
            "guestMerit": merit_of(int(r["guest_uid"])) if r["guest_uid"] else 0,
            "hostHits": int(r["host_hits"]), "guestHits": int(r["guest_hits"]),
            "hostSpeed": speed("host"), "guestSpeed": speed("guest"),
            "readyHost": bool(int(r["ready_host"])) if "ready_host" in r.keys() else False,
            "readyGuest": bool(int(r["ready_guest"])) if "ready_guest" in r.keys() else False,
            "startedAt": int(r["started_at"]), "endsAt": int(r["ends_at"]),
            "countdown": max(0, int(r["started_at"]) - now) if r["status"] == "active" else 0,
            "secondsLeft": max(0, int(r["ends_at"]) - now) if r["status"] == "active" else 0,
            "settling": settling, "settleLeftMs": settle_left_ms,
            "isHost": int(uid) == int(r["host_uid"]),
            # 3.1.0：判胜方（连点器踢出时写死对方；0 = 按击打数比大小）
            "winnerUid": int(r["winner_uid"]) if "winner_uid" in r.keys() else 0,
            "kickedUid": int(r["kicked_uid"]) if "kicked_uid" in r.keys() else 0,
        }

    def pk_finish(self, room_id: int) -> None:
        conn = self._conn()
        conn.execute("UPDATE pk_rooms SET status='finished' WHERE id=? AND status='active'",
                     (int(room_id),))
        conn.commit()

    def pk_cancel(self, room_id: int, uid: int) -> bool:
        r = self.pk_room(room_id)
        if r is None or int(r["host_uid"]) != int(uid) \
                or r["status"] not in ("waiting", "ready", "active"):
            return False
        conn = self._conn()
        conn.execute("UPDATE pk_rooms SET status='cancelled' WHERE id=?", (int(room_id),))
        conn.commit()
        return True

    def pk_recent_intervals(self, room_id: int, uid: int, limit: int = 12):
        rows = self._conn().execute(
            "SELECT interval_ms FROM pk_hits WHERE room_id=? AND uid=? "
            "ORDER BY id DESC LIMIT ?", (int(room_id), int(uid), int(limit))).fetchall()
        return [int(x["interval_ms"]) for x in rows]

    # ------------------------------------------------------------------
    # 后台管理：房间列表 / 详情 / 强制解散
    # ------------------------------------------------------------------

    def pk_admin_settle(self) -> None:
        """惰性结算：把已经到点但还挂着 active 的房间标成 finished。
        后台列表每次刷新都调一次，保证管理员看到的状态是准的。"""
        self._conn().execute(
            "UPDATE pk_rooms SET status='finished' "
            "WHERE status='active' AND ends_at>0 AND ends_at<=?",
            (int(time.time() - PK_SETTLE_SEC),))
        self._conn().commit()

    def pk_admin_stats(self) -> dict:
        """后台顶部统计卡：各状态房间数 + 今日新建 + 累计。"""
        conn = self._conn()
        now = int(time.time())
        lt = time.localtime(now)
        day_start = int(time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1)))
        by_status = {"waiting": 0, "ready": 0, "active": 0, "finished": 0, "cancelled": 0}
        for r in conn.execute("SELECT status, COUNT(*) n FROM pk_rooms GROUP BY status"):
            by_status[str(r["status"])] = int(r["n"])
        today = conn.execute(
            "SELECT COUNT(*) n FROM pk_rooms WHERE created_at>=?",
            (day_start,)).fetchone()
        total = conn.execute("SELECT COUNT(*) n FROM pk_rooms").fetchone()
        return {
            "waiting": by_status["waiting"],
            "ready": by_status["ready"],
            "active": by_status["active"],
            "finished": by_status["finished"],
            "cancelled": by_status["cancelled"],
            "today": int(today["n"]),
            "total": int(total["n"]),
        }

    def pk_admin_rooms(self, status: str = "", limit: int = 100) -> list[dict]:
        """后台房间列表。status 为空或 'all' 表示全部，按创建时间倒序。"""
        self.pk_admin_settle()
        conn = self._conn()
        limit = max(1, min(int(limit), 300))
        if status and status != "all":
            rows = conn.execute(
                "SELECT * FROM pk_rooms WHERE status=? ORDER BY id DESC LIMIT ?",
                (status, limit)).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM pk_rooms ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        out = []
        for r in rows:
            try:
                sig = json.loads(r["signal_json"] or "{}")
            except Exception:
                sig = {}
            out.append({
                "id": int(r["id"]),
                "code": r["code"],
                "status": r["status"],
                "host": self._username(int(r["host_uid"])),
                "guest": self._username(int(r["guest_uid"])) if r["guest_uid"] else "",
                "hostHits": int(r["host_hits"]),
                "guestHits": int(r["guest_hits"]),
                "createdAt": int(r["created_at"]),
                "startedAt": int(r["started_at"]),
                "endsAt": int(r["ends_at"]),
                "secondsLeft": max(0, int(r["ends_at"]) - int(time.time()))
                if r["status"] == "active" else 0,
            })
        return out

    def pk_admin_room_detail(self, room_id: int) -> dict | None:
        """后台房间详情：基本信息 + 双方敲击节奏统计（疑似连点器检测）。"""
        r = self.pk_room(room_id)
        if r is None:
            return None
        self.pk_admin_settle()
        r = self.pk_room(room_id)
        now = int(time.time())

        def side_stats(side: str) -> dict:
            rows = self._conn().execute(
                "SELECT interval_ms, created_at FROM pk_hits "
                "WHERE room_id=? AND side=? ORDER BY id ASC",
                (int(room_id), side)).fetchall()
            ivs = [int(x["interval_ms"]) for x in rows]
            n = len(ivs)
            if n == 0:
                return {"count": 0, "avgInterval": 0, "minInterval": 0,
                        "stdInterval": 0.0, "suspicious": False, "firstHit": 0,
                        "lastHit": 0, "paceInterval": 0, "hitsPerSec": 0.0,
                        "activeSec": 0, "totalSec": 0}
            mean = sum(ivs) / n
            var = sum((x - mean) ** 2 for x in ivs) / n
            first = int(rows[0]["created_at"])
            last = int(rows[-1]["created_at"])
            # 「全程均速」用整局时长算，而不是相邻两击之差。
            # 只用 interval_ms 的话，短时间猛敲几十下然后停手的人会显得「间隔很低」，
            # 击数明明少得多 —— 后台看着就像裁判判错了。这里把两种口径都算出来：
            #   avgInterval  = 节奏间隔（连点器判据必须用它）
            #   paceInterval = 整局时长 / 击数（谁敲得快，和界面上的「击/秒」一致）
            started = int(r["started_at"]) or first
            ends = int(r["ends_at"]) or (now if r["status"] == "active" else last)
            end = min(now, ends) if r["status"] == "active" else ends
            total_s = max(1, end - started)
            active_s = max(1, last - first + 1)
            return {
                "count": n,
                "avgInterval": round(mean),
                "minInterval": min(ivs),
                "stdInterval": round(var ** 0.5, 1),
                # 与 pk.py 的判据一致：快且匀 → 疑似连点器
                "suspicious": n >= 8 and mean < 200 and (var ** 0.5) < 4.0,
                "firstHit": first,
                "lastHit": last,
                "paceInterval": round(total_s * 1000 / n),
                "hitsPerSec": round(n / total_s, 2),
                "activeSec": active_s,
                "totalSec": total_s,
            }

        host_u = self._username(int(r["host_uid"]))
        guest_u = self._username(int(r["guest_uid"])) if r["guest_uid"] else ""

        try:
            sig = json.loads(r["signal_json"] or "{}")
        except Exception:
            sig = {}
        return {
            "id": int(r["id"]),
            "code": r["code"],
            "status": r["status"],
            "host": host_u,
            "guest": guest_u,
            "hostHits": int(r["host_hits"]),
            "guestHits": int(r["guest_hits"]),
            "hostStats": side_stats("host"),
            "guestStats": side_stats("guest"),
            "createdAt": int(r["created_at"]),
            "startedAt": int(r["started_at"]),
            "endsAt": int(r["ends_at"]),
            "secondsLeft": max(0, int(r["ends_at"]) - now) if r["status"] == "active" else 0,
        }

    def pk_admin_close(self, room_id: int) -> bool:
        """管理员强制解散房间（waiting / ready / active 均可）。"""
        r = self.pk_room(room_id)
        if r is None or r["status"] not in ("waiting", "ready", "active"):
            return False
        conn = self._conn()
        conn.execute("UPDATE pk_rooms SET status='cancelled' WHERE id=?", (int(room_id),))
        conn.commit()
        return True

    # ------------------------------------------------------------------
    # 3.1.0：连点器处罚（累计 3 次封一天 + 后台解封）
    # ------------------------------------------------------------------

    CHEAT_LIMIT = 3              # 累计多少次判罚触发封禁
    BAN_SECONDS = 86400         # 封禁时长：一天

    def cheat_strike(self, uid: int, room_id: int = 0) -> tuple[int, int]:
        """记一次连点器判定，返回 (累计次数, 封禁到期时间)。

        同一局只记一次：一旦这局已判过，后续每一击不再重复累加
        （否则匀速机器连打十击会瞬间凑满 3 次封号）。
        """
        uid = int(uid)
        now = int(time.time())
        conn = self._conn()
        if room_id:
            r = self.pk_room(room_id)
            if r is not None:
                side = ("host" if uid == int(r["host_uid"])
                        else ("guest" if uid == int(r["guest_uid"]) else ""))
                col = ("cheat_flagged_" + side) if side else ""
                if col and col in r.keys():
                    if int(r[col] or 0):
                        # 本局已经记过：不再累加，直接回当前状态
                        return self.ban_state(uid)
                    conn.execute("UPDATE pk_rooms SET %s=1 WHERE id=?" % col, (int(room_id),))
        conn.execute("UPDATE users SET cheat_count=cheat_count+1 WHERE id=?", (uid,))
        row = conn.execute(
            "SELECT cheat_count, banned_until FROM users WHERE id=?", (uid,)).fetchone()
        count = int(row["cheat_count"]) if row else 0
        banned = int(row["banned_until"] or 0) if row else 0
        if count >= self.CHEAT_LIMIT and banned <= now:
            banned = now + self.BAN_SECONDS
            conn.execute("UPDATE users SET banned_until=? WHERE id=?", (banned, uid))
        conn.commit()
        return count, banned

    def ban_state(self, uid: int) -> tuple[int, int]:
        """返回 (连点器累计次数, 封禁到期时间戳)。"""
        row = self._conn().execute(
            "SELECT cheat_count, banned_until FROM users WHERE id=?", (int(uid),)).fetchone()
        if row is None:
            return 0, 0
        return int(row["cheat_count"] or 0), int(row["banned_until"] or 0)

    def is_banned(self, uid: int) -> tuple[bool, int]:
        """(是否在封禁中, 剩余秒数)。"""
        _, banned = self.ban_state(uid)
        left = banned - int(time.time())
        return (left > 0), max(0, left)

    def user_unban(self, uid: int) -> bool:
        """后台解封：清空封禁到期时间，并把连点器计数归零（重新做人）。"""
        conn = self._conn()
        cur = conn.execute(
            "UPDATE users SET banned_until=0, cheat_count=0 WHERE id=?", (int(uid),))
        conn.commit()
        return cur.rowcount > 0

    def pk_kick(self, room_id: int, uid: int) -> int:
        """把 uid 踢出房间并判负，返回胜者 uid（0 = 没踢成）。

        只有已经配上对手的房间才谈得上「判剩下一人胜」。
        """
        r = self.pk_room(room_id)
        if r is None:
            return 0
        uid = int(uid)
        host, guest = int(r["host_uid"]), int(r["guest_uid"])
        if uid not in (host, guest) or not guest:
            return 0
        winner = guest if uid == host else host
        conn = self._conn()
        conn.execute(
            "UPDATE pk_rooms SET status='finished', winner_uid=?, kicked_uid=? WHERE id=? "
            "AND status IN ('waiting','ready','active')", (winner, uid, int(room_id)))
        conn.commit()
        return winner
