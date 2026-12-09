#!/usr/bin/env python3
"""电子木鱼 · PK 对战接口（服务器中继模式）

实时性方案：双方各自把敲击实时上报服务器（每击一条，走 HTTPS + 签名），
客户端每 1 秒轮询一次房间状态拿对手进度；自己的进度本地即时渲染。
同一个 WiFi（BSSID/SSID 交集）或 GPS 距离近的房间在「附近的人」里排前。

防连点器（服务端为准，客户端只是第一道）：
  * 单击间隔 <60ms → 丢弃这一击；
  * 最近 12 个间隔平均 <200ms 且标准差 <4ms（机器匀速特征）→ 标记作弊，
    之后该房间内它的敲击全部丢弃，状态里带 flagged 让对方看到。

安全：所有接口走既有签名链路（HTTPS + token + ECDSA），未登录拿不到房间。
信号里只保留 SSID 哈希与粗略坐标（精确到 0.01 度），不落原始 BSSID/GPS。
"""

from __future__ import annotations

import hashlib
import re
import secrets
import time
from urllib.parse import parse_qs, urlparse

import store as store_mod

MIN_INTERVAL_MS = 60          # 单击最小间隔：人类极限约 80-100ms，60ms 以下直接丢
CHEAT_MEAN_MS = 200           # 平均间隔低于这个（敲太快）
CHEAT_STD_MS = 4.0            # 且间隔几乎完全均匀（机器特征）
MAX_HITS_PER_SEC = 25         # 每秒上限，超过直接丢弃（洪水）
ROOM_TTL_SEC = 300            # waiting 房间 5 分钟没人进就当作过期（pk_nearby 里过滤）

CODE_ALPHABET = "ACDEFGHJKLMNPQRTUVWXY3456789"   # 去掉易混淆的 B/I/O/0/1/S/2/Z


def _normalize_signal(sig: dict) -> dict:
    """只留匹配需要的信息，且做脱敏：SSID 哈希、GPS 粗化到 0.01 度（约 1km）。
    蓝牙名原样保留（截断 32 字符）—— 蓝牙广播里它本来就对附近设备公开。"""
    out: dict = {}
    ssids = sig.get("ssids") or []
    if isinstance(ssids, list):
        out["ssids"] = sorted({hashlib.sha256(str(s).encode()).hexdigest()[:16]
                               for s in ssids[:40] if s})
    gps = sig.get("gps")
    if isinstance(gps, (list, tuple)) and len(gps) == 2:
        try:
            lat = round(float(gps[0]), 2)
            lng = round(float(gps[1]), 2)
            if -90 <= lat <= 90 and -180 <= lng <= 180:
                out["gps"] = [lat, lng]
        except (TypeError, ValueError):
            pass
    bt = sig.get("btName")
    if isinstance(bt, str) and bt.strip():
        out["btName"] = bt.strip()[:32]
    return out


class PKError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def _anti_cheat(app, room_id: int, uid: int, interval_ms: int) -> tuple[bool, str]:
    """返回 (放行, 原因)。上一击间隔不合法或呈机器特征都拦。"""
    if interval_ms is not None and interval_ms >= 0 and interval_ms < MIN_INTERVAL_MS:
        return False, "TOO_FAST"
    recent = app.store.pk_recent_intervals(room_id, uid, 12)
    if len(recent) >= 8:
        mean = sum(recent) / len(recent)
        var = sum((x - mean) ** 2 for x in recent) / len(recent)
        if mean < CHEAT_MEAN_MS and (var ** 0.5) < CHEAT_STD_MS:
            return False, "AUTOCLICKER"
    return True, ""


def _query(h) -> dict:
    raw = parse_qs(urlparse(h.path).query)
    return {k: v[0] for k, v in raw.items() if v}


def _ensure_not_banned(h, uid: int) -> None:
    """3.1.0：连点器累计 3 次封一天，封禁期间禁止建房 / 加入 / 参与匹配。"""
    banned, left = h.app.store.is_banned(uid)
    if not banned:
        return
    hours = max(1, int(left // 3600) + (1 if left % 3600 else 0))
    raise PKError(403, "BANNED",
                  "检测到连点器，账号已被限制匹配，约 %d 小时后解除（可在后台提前解封）" % hours)


def api_pk_create(h, body: bytes) -> None:
    user, uid = h._signed_auth(body)
    _ensure_not_banned(h, uid)
    data = h._parse_json(body)
    # 隐私边界（2026-12-09 修正）：GPS 粗化坐标 / Wi-Fi SSID 哈希 / 蓝牙名只留在本服务器，
    # 用于「匹配附近的人」排序；不会随全网匹配池同步到总服务器（池只带四项）。
    # 之前这里被改成 _normalize_signal({})，导致所有房间 signal 为空、附近匹配永远空转。
    signal = _normalize_signal(data.get("signal") or {})
    code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(6))
    rid = h.app.store.pk_create(uid, code, signal)
    h.app.store.audit("pk_create", user["username"], h._client_ip(), "room=%s" % code)
    room = h.app.store.pk_room(rid)
    _cos = h.app.store.shop_cosmetics(int(uid))
    h.app.store.room_post("pk", int(rid), int(uid), "enter", skin=_cos["skin"],
                          effect=_cos["entry"], name=user["username"])
    # createdAt 供「匹配附近的人」做长辈优先排序：只加入比自己房间更早创建的房间，
    # 双方互相发现时不会互加入导致双开。
    h._ok(roomId=rid, code=code, durationSec=store_mod.PK_DURATION_SEC,
          createdAt=int(room["created_at"]) if room else 0)


def api_pk_join(h, body: bytes) -> None:
    user, uid = h._signed_auth(body)
    _ensure_not_banned(h, uid)
    data = h._parse_json(body)
    code = str(data.get("code") or "").strip().upper()
    if not re.match(r"^[A-Z0-9]{4,16}$", code):
        raise PKError(400, "BAD_CODE", "邀请码格式不正确")
    room = h.app.store.pk_room_by_code(code)
    if room is None:
        raise PKError(404, "NO_ROOM", "房间不存在或已解散")
    if room["status"] == "active" and uid not in (room["host_uid"], room["guest_uid"]):
        raise PKError(409, "ROOM_BUSY", "对局已经开始")
    if room["status"] != "waiting":
        raise PKError(409, "ROOM_CLOSED", "房间已结束或已解散")
    # 隐私硬规则：加入房间也不保存任何位置/网络信号
    guest_signal = _normalize_signal({})
    if not h.app.store.pk_join(int(room["id"]), uid, guest_signal):
        raise PKError(409, "JOIN_FAILED", "加入失败（房间可能刚被占用）")
    _cos = h.app.store.shop_cosmetics(int(uid))
    h.app.store.room_post("pk", int(room["id"]), int(uid), "enter", skin=_cos["skin"],
                          effect=_cos["entry"], name=user["username"])
    h.app.store.audit("pk_join", user["username"], h._client_ip(), "room=%s" % code)
    st = h.app.store.pk_state(int(room["id"]), uid)
    h._ok(state=st, durationSec=store_mod.PK_DURATION_SEC)


def api_pk_nearby(h, body: bytes) -> None:
    """匹配两级策略：phase=nearby 只返回附近的人（同WiFi/同蓝牙/GPS≤5km）；
    phase=any 随机匹配 —— 返回全部等待中的房间（附近排前）。"""
    user, uid = h._signed_auth(body)
    _ensure_not_banned(h, uid)
    q = _query(h)
    # 2026-12-09 恢复：这里曾被改成 _normalize_signal({})，附近匹配永远空转。
    # 三样信号只在本服务器内用于「附近的人」排序，不随匹配池同步到总服务器。
    sig = {"ssids": [s for s in (q.get("ssids") or "").split(",") if s][:40]}
    if q.get("lat") and q.get("lng"):
        sig["gps"] = [q.get("lat"), q.get("lng")]
    if q.get("bt"):
        sig["btName"] = q.get("bt")
    rooms = h.app.store.pk_nearby(uid, _normalize_signal(sig),
                                  any_phase=(q.get("phase") == "any"))
    h._ok(rooms=rooms)


def api_pk_hit(h, body: bytes) -> None:
    user, uid = h._signed_auth(body)
    data = h._parse_json(body)
    try:
        rid = int(data.get("roomId") or 0)
    except (TypeError, ValueError):
        rid = 0
    client_ts = int(data.get("clientTs") or 0)
    interval_ms = int(data.get("intervalMs") or -1)
    room = h.app.store.pk_room(rid)
    if room is None:
        raise PKError(404, "NO_ROOM", "房间不存在")
    side = "host" if uid == int(room["host_uid"]) else ("guest" if uid == int(room["guest_uid"]) else "")
    if not side:
        raise PKError(403, "NOT_IN_ROOM", "你不在这个房间里")
    if room["status"] != "active":
        raise PKError(409, "NOT_ACTIVE", "对局不在进行中")

    ok, reason = _anti_cheat(h.app, rid, uid, interval_ms)
    if not ok:
        if reason == "AUTOCLICKER":
            # 3.1.0：连点器判定要记账。累计满 3 次封一天，
            # 客户端拿到 flagged=True 就弹窗，用户点确定后调 /pk/kick 主动退出。
            cheat_count, banned_until = h.app.store.cheat_strike(uid, rid)
            app_store = h.app.store
            app_store.audit("pk_autoclicker", user["username"], h._client_ip(),
                            "room=%s count=%s banned=%s" % (rid, cheat_count, banned_until))
            h._ok(accepted=False, reason=reason, count=0, flagged=True,
                  cheatCount=cheat_count,
                  cheatLimit=app_store.CHEAT_LIMIT,
                  bannedUntil=banned_until)
            return
        h._ok(accepted=False, reason=reason, count=0, flagged=False)
        return
    accepted, count = h.app.store.pk_hit(rid, uid, side, client_ts, max(interval_ms, 0))
    if accepted:
        _cos = h.app.store.shop_cosmetics(int(uid))
        h.app.store.room_post("pk", int(rid), int(uid), "tap", skin=_cos["skin"],
                              name=user["username"],
                              extra=str(int(time.time() * 1000)))
    h._ok(accepted=accepted, count=count, flagged=False)


def api_pk_hits(h, body: bytes) -> None:
    """网络恢复后补传一批击打（客户端本地队列）。

    校验口径和单发一致：每击都过 TOO_FAST；AUTOCLICKER 看的是最近 12 次间隔，
    补传按原顺序写入，所以机器节奏照样会被抓。整批上限 200 击，防止有人伪造大包。
    """
    user, uid = h._signed_auth(body)
    data = h._parse_json(body)
    try:
        rid = int(data.get("roomId") or 0)
    except (TypeError, ValueError):
        rid = 0
    raw = data.get("hits")
    if not isinstance(raw, list) or not raw:
        raise PKError(400, "BAD_REQUEST", "hits 不能为空")
    if len(raw) > 200:
        raw = raw[:200]
    room = h.app.store.pk_room(rid)
    if room is None:
        raise PKError(404, "NO_ROOM", "房间不存在")
    side = "host" if uid == int(room["host_uid"]) else (
        "guest" if uid == int(room["guest_uid"]) else "")
    if not side:
        raise PKError(403, "NOT_IN_ROOM", "你不在这个房间里")
    if room["status"] != "active":
        raise PKError(409, "NOT_ACTIVE", "对局不在进行中")

    ok_items: list[tuple[int, int]] = []
    rejected = 0
    cheated = False
    for it in raw:
        if not isinstance(it, dict):
            rejected += 1
            continue
        try:
            ts = int(it.get("clientTs") or 0)
            itv = int(it.get("intervalMs") or -1)
        except (TypeError, ValueError):
            rejected += 1
            continue
        ok, reason = _anti_cheat(h.app, rid, uid, itv)
        if not ok:
            rejected += 1
            if reason == "AUTOCLICKER":
                cheated = True
            continue
        ok_items.append((ts, max(itv, 0)))

    # 3.1.0：批量里被判定连点器，同样回传 flagged，让客户端弹窗
    if cheated:
        cheat_count, banned_until = h.app.store.cheat_strike(uid, rid)
        h.app.store.audit("pk_autoclicker", user["username"], h._client_ip(),
                          "room=%s batch count=%s" % (rid, cheat_count))
        row = h.app.store.pk_room(rid)
        cur = int(row["host_hits" if side == "host" else "guest_hits"]) if row else 0
        h._ok(accepted=0, rejected=rejected, count=cur,
              flagged=True, reason="AUTOCLICKER",
              cheatCount=cheat_count, cheatLimit=h.app.store.CHEAT_LIMIT,
              bannedUntil=banned_until)
        return

    if not ok_items:
        h._ok(accepted=0, rejected=rejected, count=0, flagged=False)
        return
    n, count = h.app.store.pk_hits_batch(rid, uid, side, ok_items)
    _cos = h.app.store.shop_cosmetics(int(uid))
    h.app.store.room_post("pk", int(rid), int(uid), "tap", skin=_cos["skin"],
                          name=user["username"],
                          extra=str(int(time.time() * 1000)))
    h._ok(accepted=n, rejected=rejected, count=count, flagged=False)


def api_pk_state(h, body: bytes) -> None:
    user, uid = h._signed_auth(body)
    q = _query(h)
    try:
        rid = int(q.get("roomId") or 0)
    except (TypeError, ValueError):
        rid = 0
    st = h.app.store.pk_state(rid, uid)
    if st is None:
        raise PKError(404, "NO_ROOM", "房间不存在")
    h._ok(state=st)


def api_pk_ready(h, body: bytes) -> None:
    """玩家点/取消「准备」。双方都就绪 → 房间转 active（服务端给 3 秒开局倒计时）。"""
    user, uid = h._signed_auth(body)
    data = h._parse_json(body)
    try:
        rid = int(data.get("roomId") or 0)
    except (TypeError, ValueError):
        rid = 0
    ready = bool(data.get("ready"))
    st = h.app.store.pk_ready(rid, uid, ready)
    if st is None:
        raise PKError(404, "NO_ROOM", "房间不存在或不在准备阶段")
    h._ok(state=st)


def api_pk_cancel(h, body: bytes) -> None:
    user, uid = h._signed_auth(body)
    data = h._parse_json(body)
    try:
        rid = int(data.get("roomId") or 0)
    except (TypeError, ValueError):
        rid = 0
    if not h.app.store.pk_cancel(rid, uid):
        raise PKError(403, "FORBIDDEN", "只有房主能解散房间")
    h.app.store.audit("pk_cancel", user["username"], h._client_ip(), "room_id=%d" % rid)
    h._ok(cancelled=True)


def api_pk_kick(h, body: bytes) -> None:
    """3.1.0：连点器弹窗里点「确定」后，把自己移出房间并判对方胜。

    只允许把自己踢出去（不能踢别人），避免被当成攻击接口。
    """
    user, uid = h._signed_auth(body)
    data = h._parse_json(body)
    try:
        rid = int(data.get("roomId") or 0)
    except (TypeError, ValueError):
        rid = 0
    if rid <= 0:
        raise PKError(400, "BAD_ROOM", "缺少房间号")
    winner = h.app.store.pk_kick(rid, uid)
    if not winner:
        raise PKError(409, "KICK_FAILED", "房间已结束或不满足踢出条件")
    h.app.store.audit("pk_kick_autoclicker", user["username"], h._client_ip(),
                      "room=%s winner=%s" % (rid, winner))
    h._ok(kicked=True, roomId=rid, winnerUid=winner)


ROUTES = {
    ("POST", "/api/v1/pk/create"): api_pk_create,
    ("POST", "/api/v1/pk/join"): api_pk_join,
    ("GET", "/api/v1/pk/nearby"): api_pk_nearby,
    ("POST", "/api/v1/pk/hit"): api_pk_hit,
    ("POST", "/api/v1/pk/kick"): api_pk_kick,
    ("GET", "/api/v1/pk/state"): api_pk_state,
    ("POST", "/api/v1/pk/ready"): api_pk_ready,
    ("POST", "/api/v1/pk/cancel"): api_pk_cancel,
}
