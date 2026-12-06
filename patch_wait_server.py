import io

# ---------- store.py：等候桌 ----------
p = "server/store.py"
s = io.open(p, encoding="utf-8").read()
anchor = "CREATE TABLE IF NOT EXISTS jam_members ("
add = """CREATE TABLE IF NOT EXISTS jam_waiting (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    room_id   INTEGER NOT NULL,
    uid       INTEGER NOT NULL,
    joined_at INTEGER NOT NULL,
    last_seen INTEGER NOT NULL,
    UNIQUE(uid)
);
"""
assert anchor in s
s = s.replace(anchor, add + anchor, 1)
io.open(p, "w", encoding="utf-8", newline="").write(s)

# ---------- jam.py ----------
p = "server/jam.py"
s = io.open(p, encoding="utf-8").read()

# 1) 加入：演奏中进等候桌；人满直接拒
old_join = """    used = [int(r["slot"]) for r in conn.execute(
        "SELECT slot FROM jam_members WHERE room_id=?", (room_id,))]
    free = [s for s in range(MAX_MEMBERS) if s not in used]
    if not free:
        raise JamError(409, "ROOM_FULL", "合奏房间已满（最多 %d 人）" % MAX_MEMBERS)"""
new_join = """    used = [int(r["slot"]) for r in conn.execute(
        "SELECT slot FROM jam_members WHERE room_id=?", (room_id,))]
    free = [s for s in range(MAX_MEMBERS) if s not in used]

    # 正在演奏：不打断，进等候桌，等这首放完按先来后到补位
    if room["state"] == "playing":
        inside = len(used)
        waiting = conn.execute("SELECT COUNT(*) n FROM jam_waiting WHERE room_id=?",
                               (room_id,)).fetchone()["n"]
        if inside + int(waiting) >= MAX_MEMBERS:
            raise JamError(409, "ROOM_FULL", "房间人数已满")
        conn.execute("DELETE FROM jam_waiting WHERE uid=?", (int(uid),))
        conn.execute(
            "INSERT INTO jam_waiting(room_id, uid, joined_at, last_seen) VALUES(?,?,?,?)",
            (room_id, int(uid), int(time.time()), int(time.time())))
        conn.commit()
        app.store.audit("jam_wait", user["username"], h._client_ip(), "room=%s" % code)
        h._ok(roomId=room_id, code=code, waiting=True,
              position=_wait_pos(app, room_id, uid))
        return

    if not free:
        raise JamError(409, "ROOM_FULL", "房间人数已满")"""
assert old_join in s
s = s.replace(old_join, new_join, 1)

# 2) 等候桌工具 + 补位
anchor2 = "def _reslot(app, room_id: int) -> bool:"
tools = '''def _wait_rows(app, room_id: int) -> list:
    return app.store._conn().execute(
        "SELECT w.uid, w.joined_at, u.username FROM jam_waiting w "
        "JOIN users u ON u.id=w.uid WHERE w.room_id=? ORDER BY w.joined_at, w.id",
        (int(room_id),)).fetchall()


def _wait_pos(app, room_id: int, uid: int) -> int:
    for i, r in enumerate(_wait_rows(app, room_id), start=1):
        if int(r["uid"]) == int(uid):
            return i
    return 0


def _promote(app, room_id: int) -> bool:
    """按先来后到把等候的人补进空声部；返回是否有人进来了。"""
    conn = app.store._conn()
    changed = False
    room = conn.execute("SELECT * FROM jam_rooms WHERE id=?", (int(room_id),)).fetchone()
    if room is None or room["state"] == "playing":
        return False
    while True:
        used = [int(r["slot"]) for r in conn.execute(
            "SELECT slot FROM jam_members WHERE room_id=?", (int(room_id),))]
        if len(used) >= MAX_MEMBERS:
            break
        row = conn.execute(
            "SELECT * FROM jam_waiting WHERE room_id=? ORDER BY joined_at, id LIMIT 1",
            (int(room_id),)).fetchone()
        if row is None:
            break
        free = [s for s in range(MAX_MEMBERS) if s not in used]
        conn.execute("DELETE FROM jam_waiting WHERE id=?", (int(row["id"]),))
        conn.execute("DELETE FROM jam_members WHERE uid=?", (int(row["uid"]),))
        conn.execute(
            "INSERT INTO jam_members(room_id, uid, slot, joined_at, last_seen) VALUES(?,?,?,?,?)",
            (int(room_id), int(row["uid"]), free[0], int(row["joined_at"]), int(time.time())))
        conn.execute("UPDATE jam_rooms SET epoch=epoch+1 WHERE id=?", (int(room_id),))
        _reslot(app, int(room_id))
        changed = True
    if changed:
        conn.commit()
    return changed


'''
assert anchor2 in s
s = s.replace(anchor2, tools + anchor2, 1)

# 3) cleanup：清理等候桌 + 曲子结束时补位
s = s.replace('''    conn.execute("DELETE FROM jam_members WHERE last_seen<?", (now - MEMBER_TTL_SEC,))''',
              '''    conn.execute("DELETE FROM jam_members WHERE last_seen<?", (now - MEMBER_TTL_SEC,))
    conn.execute("DELETE FROM jam_waiting WHERE last_seen<?", (now - MEMBER_TTL_SEC,))''', 1)

old_finish = '''            conn.execute(
                "UPDATE jam_rooms SET state='idle', position_ms=0, started_at=0, "
                "epoch=epoch+1 WHERE id=?", (int(room["id"]),))'''
new_finish = '''            conn.execute(
                "UPDATE jam_rooms SET state='idle', position_ms=0, started_at=0, "
                "epoch=epoch+1 WHERE id=?", (int(room["id"]),))
            conn.commit()
            _promote(app, int(room["id"]))     # 曲子放完：等候的人按顺序补进来'''
assert old_finish in s
s = s.replace(old_finish, new_finish, 1)

# 4) 等候者的状态
old_state = '''    mine = conn.execute("SELECT room_id FROM jam_members WHERE uid=?",
                        (int(uid),)).fetchone()
    if mine is None:
        h._ok(inRoom=False, srvMs=int(time.time() * 1000))
        return'''
new_state = '''    mine = conn.execute("SELECT room_id FROM jam_members WHERE uid=?",
                        (int(uid),)).fetchone()
    if mine is None:
        # 在等候桌里：给客户端足够的上下文，让它能显示「还差多久 / 房间里都有谁」
        wait = conn.execute("SELECT * FROM jam_waiting WHERE uid=?", (int(uid),)).fetchone()
        if wait is None:
            h._ok(inRoom=False, srvMs=int(time.time() * 1000))
            return
        rid = int(wait["room_id"])
        conn.execute("UPDATE jam_waiting SET last_seen=? WHERE uid=?",
                     (int(time.time()), int(uid)))
        conn.commit()
        room = _room_brief(app, rid, uid)
        members = _members(app, rid)
        duration = 0
        if room.get("audioId"):
            duration = int(room.get("audioDuration") or 0)
        if not duration:
            duration = int(room.get("scoreDuration") or 0)
        started = int(room.get("startedAt") or 0)
        remain = 0
        if room.get("state") == "playing" and started > 0 and duration:
            remain = max(0, started + duration * 1000 - int(time.time() * 1000))
        waits = []
        for i, r in enumerate(_wait_rows(app, rid), start=1):
            waits.append({"username": r["username"], "position": i,
                          "isMe": int(r["uid"]) == int(uid)})
        h._ok(inRoom=False, waiting=True, room=room, position=_wait_pos(app, rid, uid),
              waiters=waits, remainMs=remain,
              members=[{"username": m["username"], "slot": m["slot"],
                        "isHost": m["uid"] == int(room.get("hostUid") or 0),
                        "isMe": m["uid"] == int(uid)} for m in members],
              srvMs=int(time.time() * 1000))
        return'''
assert old_state in s
s = s.replace(old_state, new_state, 1)

# 5) 离开：等候者也能走
old_leave = '''    mine = app.store._conn().execute(
        "SELECT room_id FROM jam_members WHERE uid=?", (int(uid),)).fetchone()
    if mine is None:
        raise JamError(404, "NO_ROOM", "你不在合奏房间里")
    room_id = int(mine["room_id"])
    _require_host(h, room_id, uid)'''
# 只在 api_jam_leave 里替换（它是第一个匹配）
idx = s.find("def api_jam_leave")
assert idx > 0
head, tail = s[:idx], s[idx:]
assert old_leave in tail
tail = tail.replace(old_leave, '''    mine = app.store._conn().execute(
        "SELECT room_id FROM jam_members WHERE uid=?", (int(uid),)).fetchone()
    if mine is None:
        wait = app.store._conn().execute(
            "SELECT room_id FROM jam_waiting WHERE uid=?", (int(uid),)).fetchone()
        if wait is not None:
            app.store._conn().execute("DELETE FROM jam_waiting WHERE uid=?", (int(uid),))
            app.store._conn().commit()
            h._ok(left=True, wasWaiting=True)
            return
        raise JamError(404, "NO_ROOM", "你不在合奏房间里")
    room_id = int(mine["room_id"])
    _require_host(h, room_id, uid)''', 1)
s = head + tail
io.open(p, "w", encoding="utf-8", newline="").write(s)
print("jam waiting room server done")
