#!/usr/bin/env python3
"""电子木鱼 · 多人合奏（Jam Session，1.12.0）

最多 6 台设备连接同一虚拟房间，按同一份曲谱同步敲击木鱼。

同步模型（服务端为唯一时钟权威）：
  * 房主点播放 → 服务端记 started_at = server_now + LEAD_IN_MS（给全员 2 秒缓冲）；
  * 每个音符的「服务端绝对播放时刻」= started_at + note.t；
  * 客户端用 NTP 四时间戳法估算与服务器时钟的偏差（/jam/clock），
    把绝对时刻换算成本地触发时刻 —— 所有设备锚定同一条时间轴，
    播放进度、节奏与敲击时机天然一致；敲击动画由本地调度触发，
    无需逐击转发，动画与声音在同一台设备上也不可能有偏差。
  * 任何控制变更（选曲 / 播放 / 暂停 / 停止 / 成员变动）都推进 epoch，
    客户端收到新 epoch 即丢弃未触发的调度并按新状态重排。

声部差异化：成员按加入顺序分配 slot（0-6），各带半音偏移与力度系数，
客户端用 SoundPool 的 rate 变调（2^(semitone/12)）+ 音量分层；
混响在客户端做「异步混响」——每声木鱼挂三条按声部错开的延时回声。

曲库分两层：
  * 内置谱：15 首公有领域旋律，服务端展开成毫秒时间轴，客户端直接敲木鱼；
  * 云端曲库（1.13.0）：NAS 自有音乐目录的索引（music_lib.py）。房主选一首，
    各端把音频下载到手机本地（带进度条），下完才能点「开始合奏」，
    播放时在手机端挂各自的混响参数。服务端只发音频流，不内置任何第三方内容。

注意：**在版权保护期内的流行歌曲不能内置进 APK**（复制与分发都需要授权）。
云端曲库读的是用户自己 NAS 上的文件，服务端只对已入房账号签发短时效下载令牌。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
import secrets
import threading
import time

from urllib.parse import parse_qs, quote, urlparse

MAX_MEMBERS = 6           # 六宫格：一格一人
LEAD_IN_MS = 2000            # 恢复播放（曲内偏移）时的起手缓冲
# 开场动画窗口 —— 与客户端 ui/RoomIntroView.kt 的时间轴一一对应：
#   空席位 0.6s + 每人 2.2s（入场 0.7 / 信息卡 1.0 / 滑入 0.5）+ 大数字倒计时 3s
# 两人时正好 5 + 3 = 8 秒，和 PK 开场完全同节奏。
INTRO_EMPTY_MS = 600
INTRO_PER_MEMBER_MS = 2200
INTRO_SCENE_MS = 5000        # 装备了天幕的人：入场段给 5 秒，够看完一轮背景
INTRO_ENTRY_MAX_MS = 22000   # 有天幕时的入场段上限
INTRO_PLAIN_MAX_MS = 11000   # 全员没天幕时仍按老规矩压到 11 秒，别让大家干等
INTRO_COUNTDOWN_MS = 3000


def intro_lead_ms(n: int, scenes: list | None = None) -> int:
    """开局前留给开场动画的毫秒数。

    `scenes[i]` 表示第 i 个人有没有装备天幕 —— 有的话他这一段会拉长到 5 秒，
    没有还是 2.2 秒。客户端 RoomIntroView 用同一套规则，两边才不会对不上。
    """
    n = max(1, min(int(n), MAX_MEMBERS))
    flags = [bool(x) for x in (scenes or [])][:n]
    flags += [False] * (n - len(flags))
    entry = sum(INTRO_SCENE_MS if f else INTRO_PER_MEMBER_MS for f in flags)
    cap = INTRO_ENTRY_MAX_MS if any(flags) else INTRO_PLAIN_MAX_MS
    return min(cap, INTRO_EMPTY_MS + entry) + INTRO_COUNTDOWN_MS

AUDIO_TOKEN_TTL = 600        # 音频下载令牌 10 分钟有效（够下完一首）
MEMBER_TTL_SEC = 30          # 30 秒没有心跳才视为掉线：
# 开场动画最长 14 秒（六宫格封顶 11 秒入场 + 3 秒倒计时），
# TTL 若仍是 15 秒，演到一半有人网络抖一下就会被踢出声部。
SCORE_CACHE: dict[str, dict] = {}


class JamError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


# ---------------------------------------------------------------------------
# 内置曲库：melody 用（半音, 拍数）序列，None 表示休止。半音以 C4 为 0。
# 每小节强拍（第 0、4、8…拍）自动加重音，弱拍放轻，形成力度层次。
# ---------------------------------------------------------------------------

def _expand(melody: list[tuple[int | None, float]], bpm: float) -> dict:
    beat_ms = 60000.0 / bpm
    beat_pos = 0.0
    t = 0.0
    notes = []
    for semitone, beats in melody:
        dur = beats * beat_ms
        if semitone is not None:
            strong = (round(beat_pos) % 4) == 0
            notes.append({
                "t": round(t),
                "p": int(semitone),
                "v": 112 if strong else 76,
            })
        beat_pos += beats
        t += dur
    return {"duration": round(t), "notes": notes}


_STAR_A = [(0, 1), (0, 1), (7, 1), (7, 1), (9, 1), (9, 1), (7, 2),
           (5, 1), (5, 1), (4, 1), (4, 1), (2, 1), (2, 1), (0, 2)]
_STAR_B = [(7, 1), (7, 1), (5, 1), (5, 1), (4, 1), (4, 1), (2, 2)]

_ODL_A = [(4, 1), (4, 1), (5, 1), (7, 1), (7, 1), (5, 1), (4, 1), (2, 1),
          (0, 1), (0, 1), (2, 1), (4, 1), (4, 1), (2, 2)]
_ODL_B = [(4, 1), (4, 1), (5, 1), (7, 1), (7, 1), (5, 1), (4, 1), (2, 1),
          (0, 1), (0, 1), (2, 1), (4, 1), (2, 1), (0, 2)]

_TIGER = [(0, 1), (2, 1), (4, 1), (0, 1)] * 2 + \
         [(4, 1), (5, 1), (7, 2)] * 2 + \
         [(7, 1), (9, 1), (7, 1), (5, 1), (4, 1), (0, 1), (2, 1)] * 2 + \
         [(0, 1), (-5, 1), (0, 2)]

_BIRTH = [(-5, 0.75), (-5, 0.25), (-3, 1), (-5, 1), (0, 1), (-1, 2),
          (-5, 0.75), (-5, 0.25), (-3, 1), (-5, 1), (2, 1), (0, 2),
          (-5, 0.75), (-5, 0.25), (7, 1), (4, 1), (0, 1), (-1, 1), (-3, 2),
          (5, 0.75), (5, 0.25), (4, 1), (0, 1), (2, 1), (0, 2)]

_PAINTER = [(7, 1), (4, 1), (7, 1), (4, 1), (7, 1), (4, 1), (0, 2),
            (2, 1), (5, 1), (4, 1), (2, 1), (7, 2),
            (7, 1), (4, 1), (7, 1), (4, 1), (7, 1), (4, 1), (0, 2),
            (2, 1), (5, 1), (4, 1), (2, 1), (0, 2)]

# ---- 1.12.2 扩充曲目（公有领域）----

# 送别（Dreaming of Home and Mother，1851 / 李叔同填词 1915）
_FAREWELL = [
    (7, 1), (4, 1), (7, 1), (12, 1), (11, 1), (9, 1), (7, 2),
    (7, 1), (0, 1), (2, 1), (4, 1), (2, 4),
    (7, 1), (4, 1), (7, 1), (12, 1), (11, 1), (9, 1), (7, 2),
    (7, 1), (2, 1), (4, 1), (5, 1), (-1, 4),
    (9, 1), (12, 1), (9, 1), (7, 1), (4, 1), (0, 1), (2, 2),
    (7, 1), (4, 1), (7, 1), (12, 1), (11, 1), (9, 1), (7, 2),
    (7, 1), (0, 1), (2, 1), (4, 1), (2, 4),
    (7, 1), (2, 1), (4, 1), (5, 1), (0, 4),
]

# 茉莉花（江苏民歌）
_JASMINE = [
    (4, 1), (4, 1), (7, 1), (9, 1), (12, 1), (12, 1), (9, 1), (7, 1), (7, 1), (9, 1), (7, 2),
    (7, 1), (7, 1), (9, 1), (7, 1), (4, 1), (2, 1), (4, 2),
    (4, 1), (4, 1), (7, 1), (9, 1), (12, 1), (12, 1), (9, 1), (7, 1), (7, 1), (9, 1), (7, 2),
    (7, 1), (9, 1), (12, 1), (12, 1), (9, 1), (7, 1), (7, 1), (9, 1), (7, 2),
]

# 康定情歌（四川民歌）
_KANGDING = [
    (9, 1), (9, 1), (7, 1), (9, 1), (12, 1), (14, 1), (12, 2), (9, 1), (9, 1),
    (7, 1), (9, 1), (7, 1), (4, 1), (2, 2),
    (9, 1), (9, 1), (7, 1), (9, 1), (12, 1), (14, 1), (12, 2), (9, 1), (9, 1),
    (7, 1), (9, 1), (7, 1), (4, 1), (2, 2),
    (2, 1), (4, 1), (7, 1), (4, 1), (2, 2),
    (7, 1), (9, 1), (7, 1), (4, 1), (2, 4),
]

# 友谊地久天长（Auld Lang Syne，苏格兰民歌）
_AULD = [
    (7, 1), (0, 1), (0, 1), (0, 1), (4, 1), (2, 1), (0, 1), (2, 1), (4, 2),
    (0, 1), (0, 1), (-3, 1), (-5, 1), (-3, 2),
    (7, 1), (0, 1), (0, 1), (0, 1), (4, 1), (2, 1), (0, 1), (2, 1), (4, 2),
    (0, 1), (-3, 1), (-5, 1), (-3, 1), (0, 4),
]

# 铃儿响叮当（Jingle Bells，1857）
_JINGLE = [
    (4, 1), (4, 1), (4, 2), (4, 1), (4, 1), (4, 2),
    (4, 1), (7, 1), (0, 1), (2, 2), (4, 4),
    (5, 1), (5, 1), (5, 2), (5, 1), (5, 1), (5, 2),
    (5, 1), (4, 1), (4, 1), (4, 1), (2, 1), (2, 1), (4, 1), (2, 1), (7, 4),
]

# 平安夜（Silent Night，1818）
_SILENT = [
    (7, 1), (9, 1), (7, 2), (4, 1), (7, 1), (9, 1), (7, 2), (4, 1),
    (12, 1), (11, 1), (7, 1), (4, 1), (2, 1), (0, 2),
    (5, 1), (5, 1), (4, 1), (2, 1), (4, 1), (7, 2),
    (9, 1), (7, 1), (4, 1), (2, 1), (0, 4),
]

# 摇篮曲（勃拉姆斯，1868）
_LULLABY = [
    (4, 1), (4, 1), (7, 2), (4, 1), (4, 1), (7, 2),
    (4, 1), (7, 1), (12, 1), (11, 1), (9, 2), (7, 1), (4, 1),
    (2, 1), (2, 1), (4, 2), (2, 1), (2, 1), (4, 2),
    (4, 1), (7, 1), (12, 1), (11, 1), (9, 2), (7, 1), (4, 1), (2, 1), (0, 4),
]

# 致爱丽丝（Für Elise，贝多芬，1810）
_ELISE = [
    (4, 0.5), (3, 0.5), (4, 0.5), (3, 0.5), (4, 0.5), (11, 0.5), (2, 0.5), (0, 0.5),
    (-3, 1.0), (0, 0.5), (4, 0.5), (7, 1.0),
    (4, 0.5), (3, 0.5), (4, 0.5), (3, 0.5), (4, 0.5), (11, 0.5), (2, 0.5), (0, 0.5),
    (-3, 1.0), (0, 0.5), (4, 0.5), (7, 1.0),
]

# 红河谷（Red River Valley，1890s 北美民歌）
_REDRIVER = [
    (0, 1), (4, 1), (4, 1), (4, 2), (2, 1), (0, 1), (2, 2),
    (4, 1), (5, 1), (7, 1), (7, 2), (5, 1), (4, 1), (2, 4),
    (0, 1), (4, 1), (4, 1), (4, 2), (2, 1), (0, 1), (2, 2),
    (4, 1), (5, 1), (7, 1), (7, 2), (5, 1), (4, 1), (0, 4),
]

# 小步舞曲（巴赫 G 大调 BWV Anh.114；公有领域）
_MINUET = [
    (-5, 1), (0, 1), (2, 1), (4, 1), (5, 1), (7, 1), (0, 2),
    (9, 1), (5, 1), (7, 1), (9, 1), (11, 1), (0, 1), (0, 2),
    (-5, 1), (0, 1), (2, 1), (4, 1), (5, 1), (7, 1), (0, 2),
    (9, 1), (5, 1), (7, 1), (9, 1), (11, 1), (0, 1), (0, 2),
]

# 樱花（日本传统民谣；公有领域）
_SAKURA = [
    (0, 1), (0, 1), (2, 2), (0, 1), (0, 1), (2, 2),
    (0, 1), (2, 1), (3, 1), (2, 1), (0, 3),
    (0, 1), (0, 1), (2, 2), (0, 1), (0, 1), (2, 2),
    (0, 1), (2, 1), (3, 1), (2, 1), (0, 3),
]

# 阿里郎（朝鲜半岛传统民谣；公有领域）
_ARIRANG = [
    (-5, 1), (-3, 1), (0, 1), (-3, 1), (-5, 1), (0, 2),
    (-5, 1), (-3, 1), (0, 1), (-3, 1), (-5, 1), (0, 2),
    (0, 1), (2, 1), (4, 1), (2, 1), (0, 1), (-3, 2),
    (-5, 1), (-3, 1), (0, 1), (-3, 1), (-5, 1), (0, 2),
]

# 苏珊娜（Oh! Susanna，Stephen Foster 1848；公有领域）
_SUSANNA = [
    (0, 1), (0, 1), (4, 1), (7, 1), (7, 1), (4, 1), (0, 1), (4, 1), (2, 2),
    (0, 1), (0, 1), (4, 1), (7, 1), (7, 1), (9, 1), (7, 1), (4, 1), (0, 2),
    (0, 1), (0, 1), (4, 1), (7, 1), (7, 1), (4, 1), (0, 1), (4, 1), (2, 2),
    (2, 1), (4, 1), (2, 1), (0, 1), (0, 4),
]

# 小蜜蜂（德国民谣；公有领域）
_BEES = [
    (0, 1), (0, 1), (2, 1), (2, 1), (4, 1), (4, 1), (2, 2),
    (0, 1), (0, 1), (2, 1), (2, 1), (4, 1), (4, 1), (2, 2),
    (2, 1), (2, 1), (0, 1), (0, 1), (2, 1), (2, 1), (4, 2),
    (2, 1), (0, 1), (0, 1), (2, 1), (2, 1), (4, 1), (4, 1), (2, 2),
]

# 卖报歌（聂耳，1933；作者 1935 年去世，中国保护期已届满）
_MAIBAO = [
    (7, 1), (7, 1), (7, 1), (4, 1), (7, 1), (9, 1), (7, 1), (4, 1), (2, 1), (0, 1), (2, 2),
    (4, 1), (4, 1), (4, 1), (2, 1), (4, 1), (5, 1), (4, 1), (2, 1), (0, 1), (0, 1), (2, 2),
    (7, 1), (7, 1), (4, 1), (4, 1), (7, 1), (9, 1), (7, 1), (4, 1), (2, 2), (4, 2),
]

_SCORES = [
    {"id": "twinkle", "name": "小星星", "bpm": 120,
     "keywords": "twinkle star xiaoxingxing 一闪一闪亮晶晶",
     "melody": _STAR_A + _STAR_B + _STAR_B + _STAR_A},
    {"id": "ode", "name": "欢乐颂", "bpm": 140,
     "keywords": "ode to joy huanlesong 贝多芬",
     "melody": _ODL_A + _ODL_B},
    {"id": "tiger", "name": "两只老虎", "bpm": 110,
     "keywords": "two tigers liangzhilaohu frere jacques",
     "melody": _TIGER},
    {"id": "birthday", "name": "生日快乐", "bpm": 100,
     "keywords": "happy birthday shengrikuaile",
     "melody": _BIRTH},
    {"id": "painter", "name": "粉刷匠", "bpm": 108,
     "keywords": "painter fenshuajiang",
     "melody": _PAINTER},
    # ---- 以下为 1.12.2 扩充：全部为传统民歌 / 古典名曲（公有领域） ----
    {"id": "farewell", "name": "送别", "bpm": 72,
     "keywords": "farewell songbie 长亭外古道边 李叔同",
     "melody": _FAREWELL},
    {"id": "jasmine", "name": "茉莉花", "bpm": 96,
     "keywords": "jasmine molihua 江苏民歌",
     "melody": _JASMINE},
    {"id": "kangding", "name": "康定情歌", "bpm": 92,
     "keywords": "kangding love song 跑马溜溜的山上 四川民歌",
     "melody": _KANGDING},
    {"id": "auld", "name": "友谊地久天长", "bpm": 84,
     "keywords": "auld lang syne youyi dijiu tianchang 苏格兰民歌",
     "melody": _AULD},
    {"id": "jingle", "name": "铃儿响叮当", "bpm": 132,
     "keywords": "jingle bells linger xiang dingdang 圣诞",
     "melody": _JINGLE},
    {"id": "silent", "name": "平安夜", "bpm": 76,
     "keywords": "silent night pinganye 圣诞",
     "melody": _SILENT},
    {"id": "lullaby", "name": "摇篮曲", "bpm": 72,
     "keywords": "lullaby yaolanqu brahms 勃拉姆斯",
     "melody": _LULLABY},
    {"id": "elise", "name": "致爱丽丝", "bpm": 144,
     "keywords": "fur elise zhi aili si beethoven 贝多芬",
     "melody": _ELISE},
    {"id": "redriver", "name": "红河谷", "bpm": 88,
     "keywords": "red river valley honghegu 民歌",
     "melody": _REDRIVER},
    {"id": "maibao", "name": "卖报歌", "bpm": 120,
     "keywords": "maibao ge 聂耳 啦啦啦",
     "melody": _MAIBAO},
    # ---- 以下为 2026-12-06 扩充：全部公有领域（古典 / 传统民谣） ----
    {"id": "minuet", "name": "小步舞曲", "bpm": 120,
     "keywords": "minuet xiaobuwuqu bach 巴赫 古典",
     "melody": _MINUET},
    {"id": "sakura", "name": "樱花", "bpm": 84,
     "keywords": "sakura yinghua さくら 日本民谣",
     "melody": _SAKURA},
    {"id": "arirang", "name": "阿里郎", "bpm": 96,
     "keywords": "arirang alilang 阿里郎 朝鲜民谣",
     "melody": _ARIRANG},
    {"id": "susanna", "name": "苏珊娜", "bpm": 120,
     "keywords": "oh susanna sushanna 苏珊娜 foster 美国民谣",
     "melody": _SUSANNA},
    {"id": "bees", "name": "小蜜蜂", "bpm": 112,
     "keywords": "bees xiaomifeng 蜜蜂 童谣",
     "melody": _BEES},
]

# 声部表：slot → (半音偏移, 力度系数)。房主=旋律主声部，其余形成高低声部。
PARTS = [
    (0, 1.00),    # 0 房主：旋律主声部
    (-12, 0.85),  # 1 低八度低音
    (12, 0.80),   # 2 高八度点缀
    (-3, 0.62),   # 3 小三度和声（弱）
    (7, 0.70),    # 4 五度和声
    (-7, 0.74),   # 5 五度低声
    (4, 0.66),    # 6 三度和声
]

CODE_ALPHABET = "ACDEFGHJKLMNPQRTUVWXY3456789"


def score_list(q: str = "") -> list[dict]:
    q = (q or "").strip().lower()
    out = []
    for s in _SCORES:
        if q:
            hay = " ".join((s["name"], s["id"], s.get("keywords") or "")).lower()
            if q not in hay:
                continue
        meta = SCORE_CACHE.get(s["id"])
        if meta is None:
            meta = _expand(s["melody"], s["bpm"])
            meta = {"duration": meta["duration"], "noteCount": len(meta["notes"])}
            SCORE_CACHE[s["id"]] = meta
        out.append({"id": s["id"], "name": s["name"], "bpm": s["bpm"],
                    "duration": meta["duration"], "noteCount": meta["noteCount"]})
    return out


def score_detail(score_id: str) -> dict | None:
    for s in _SCORES:
        if s["id"] == score_id:
            full = _expand(s["melody"], s["bpm"])
            return {"id": s["id"], "name": s["name"], "bpm": s["bpm"],
                    "duration": full["duration"], "notes": full["notes"]}
    return None


# ---------------------------------------------------------------------------
# 存储助手（app.store 提供 _conn()）
# ---------------------------------------------------------------------------

def _wait_rows(app, room_id: int) -> list:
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


def _reslot(app, room_id: int) -> bool:
    """成员变动后重排声部：房主固定 slot 0（旋律主声部），其余按加入先后补 1..n-1。

    不重排的话，谁退出就永远空着一个槽，留下的人会一直挂在自己原来的声部上
    ——典型现象：房主走了，接任的人顶着「房主」头衔却还是 +12 半音的声部。
    返回是否发生了重排（调用方负责 commit）。
    """
    conn = app.store._conn()
    room = conn.execute("SELECT host_uid FROM jam_rooms WHERE id=?",
                        (int(room_id),)).fetchone()
    if room is None:
        return False
    host_uid = int(room["host_uid"])
    rows = conn.execute(
        "SELECT uid, slot FROM jam_members WHERE room_id=? ORDER BY joined_at, id",
        (int(room_id),)).fetchall()
    if not rows:
        return False
    ordered = [r for r in rows if int(r["uid"]) == host_uid]
    ordered += [r for r in rows if int(r["uid"]) != host_uid]
    if all(int(r["slot"]) == i for i, r in enumerate(ordered)):
        return False
    for i, r in enumerate(ordered):
        conn.execute("UPDATE jam_members SET slot=? WHERE room_id=? AND uid=?",
                     (i, int(room_id), int(r["uid"])))
    conn.execute("UPDATE jam_rooms SET epoch=epoch+1 WHERE id=?", (int(room_id),))
    return True


def _cleanup(app) -> None:
    """踢掉心跳超时的成员；房间没人了就解散；房主没了传位给最早加入的成员。"""
    conn = app.store._conn()
    now = int(time.time())
    now_ms = int(time.time() * 1000)
    conn.execute("DELETE FROM jam_members WHERE last_seen<?", (now - MEMBER_TTL_SEC,))
    conn.execute("DELETE FROM jam_waiting WHERE last_seen<?", (now - MEMBER_TTL_SEC,))
    # 曲子播完自动回到待命，避免房间永远卡在「演奏中」
    for room in conn.execute(
            "SELECT * FROM jam_rooms WHERE state='playing' AND started_at>0").fetchall():
        duration = 0
        if room["audio_id"]:
            duration = int(room["audio_duration"] or 0)
        if not duration:
            score = score_detail(room["score_id"])
            duration = score["duration"] if score else 0
        if duration and now_ms > int(room["started_at"]) + duration + 1500:
            conn.execute(
                "UPDATE jam_rooms SET state='idle', position_ms=0, started_at=0, "
                "epoch=epoch+1 WHERE id=?", (int(room["id"]),))
            conn.commit()
            _promote(app, int(room["id"]))     # 曲子放完：等候的人按顺序补进来
    for row in conn.execute(
            "SELECT room_id, COUNT(*) n FROM jam_members GROUP BY room_id").fetchall():
        if int(row["n"]) == 0:
            conn.execute("DELETE FROM jam_rooms WHERE id=?", (int(row["room_id"]),))
    for room in conn.execute("SELECT * FROM jam_rooms").fetchall():
        host_here = conn.execute(
            "SELECT 1 FROM jam_members WHERE room_id=? AND uid=?",
            (int(room["id"]), int(room["host_uid"]))).fetchone()
        if not host_here:
            nxt = conn.execute(
                "SELECT uid, slot FROM jam_members WHERE room_id=? ORDER BY slot LIMIT 1",
                (int(room["id"]),)).fetchone()
            if nxt is None:
                conn.execute("DELETE FROM jam_rooms WHERE id=?", (int(room["id"]),))
            else:
                conn.execute("UPDATE jam_rooms SET host_uid=?, epoch=epoch+1 WHERE id=?",
                             (int(nxt["uid"]), int(room["id"])))
    # 成员增删之后统一重排声部，别让退出的人留下空洞
    for room in conn.execute("SELECT id FROM jam_rooms").fetchall():
        _reslot(app, int(room["id"]))
    conn.commit()


def _members(app, room_id: int) -> list[dict]:
    rows = app.store._conn().execute(
        "SELECT m.slot, m.uid, u.username, COALESCE(u.count, 0) AS merit "
        "FROM jam_members m JOIN users u ON u.id=m.uid "
        "WHERE m.room_id=? ORDER BY m.slot",
        (int(room_id),)).fetchall()
    out = []
    for r in rows:
        cos = app.store.shop_cosmetics(int(r["uid"]))
        out.append({"slot": int(r["slot"]), "uid": int(r["uid"]),
                    "username": r["username"] if "username" in r.keys() else "",
                    # 开场信息卡要显示「累计功德」，为后面的段位铺垫
                    "merit": int(r["merit"] or 0),
                    "skin": cos["skin"], "palette": cos["palette"],
                    "accent": cos["accent"], "motif": cos["motif"],
                    "entry": cos["entry"],
                    "scene": cos.get("scene", "scene_none"),
                    "sceneKind": cos.get("sceneKind", "none")})
    return out


def _room_brief(app, room_id: int, uid: int = 0) -> dict:
    r = app.store._conn().execute(
        "SELECT * FROM jam_rooms WHERE id=?", (int(room_id),)).fetchone()
    if r is None:
        raise JamError(404, "NO_ROOM", "合奏房间不存在或已解散")
    score = next((s for s in score_list() if s["id"] == r["score_id"]), None)
    host = app.store._conn().execute(
        "SELECT username FROM users WHERE id=?", (int(r["host_uid"]),)).fetchone()
    return {
        "id": int(r["id"]), "code": r["code"], "state": r["state"],
        "scoreId": r["score_id"], "scoreName": score["name"] if score else "",
        "scoreDuration": score["duration"] if score else 0,
        "positionMs": int(r["position_ms"]),
        "startedAt": int(r["started_at"]),
        "epoch": int(r["epoch"]),
        "host": host["username"] if host else "",
        # 云端曲库音源（空 audioId 表示用的是内置谱）
        "audioId": r["audio_id"] or "",
        "audioName": r["audio_name"] or "",
        "audioSize": int(r["audio_size"] or 0),
        "audioDuration": int(r["audio_duration"] or 0),
        "audioBpm": float(r["audio_bpm"] or 0),
        "audioUrl": _audio_url(app, r["audio_id"], int(uid)),
    }


def _audio_token(app, uid: int, song_id: str, exp: int) -> str:
    msg = "jam-audio\n%d\n%s\n%d" % (int(uid), song_id, int(exp))
    raw = hmac.new(app.secret, msg.encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")[:43]


def _audio_url(app, song_id: str, uid: int) -> str:
    """给当前用户签一条短时效的音频下载地址（客户端 MediaPlayer 只能吃 URL，
    没法带签名头，所以鉴权放在查询串里）。"""
    song_id = (song_id or "").strip()
    if not song_id or uid <= 0:
        return ""
    exp = int(time.time()) + AUDIO_TOKEN_TTL
    sig = _audio_token(app, uid, song_id, exp)
    return "/api/v1/jam/audio?song=%s&uid=%d&exp=%d&sig=%s" % (
        quote(song_id, safe=""), int(uid), exp, sig)


# ---------------------------------------------------------------------------
# 接口
# ---------------------------------------------------------------------------

def _me(app, uid: int, room_id: int):
    return app.store._conn().execute(
        "SELECT * FROM jam_members WHERE room_id=? AND uid=?",
        (int(room_id), int(uid))).fetchone()


def _touch(app, room_id: int, uid: int) -> None:
    app.store._conn().execute(
        "UPDATE jam_members SET last_seen=? WHERE room_id=? AND uid=?",
        (int(time.time()), int(room_id), int(uid)))
    app.store._conn().commit()


def api_jam_create(h, body: bytes) -> None:
    user, uid = h._signed_auth(body)
    app = h.app
    _cleanup(app)
    conn = app.store._conn()
    # 一个人同时只能在一个合奏房间里
    conn.execute("DELETE FROM jam_members WHERE uid=?", (int(uid),))
    conn.execute("DELETE FROM jam_rooms WHERE id IN "
                 "(SELECT room_id FROM jam_members GROUP BY room_id HAVING COUNT(*)=0)")
    code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(5))
    cur = conn.execute(
        "INSERT INTO jam_rooms(code, host_uid, score_id, state, position_ms, "
        "started_at, epoch, created_at) VALUES(?,?,'','idle',0,0,1,?)",
        (code, int(uid), int(time.time())))
    room_id = int(cur.lastrowid)
    pitch, vel = PARTS[0]
    conn.execute(
        "INSERT INTO jam_members(room_id, uid, slot, joined_at, last_seen) VALUES(?,?,?,?,?)",
        (room_id, int(uid), 0, int(time.time()), int(time.time())))
    conn.commit()
    cos = app.store.shop_cosmetics(int(uid))
    app.store.room_post("jam", room_id, int(uid), "enter", skin=cos["skin"],
                        effect=cos["entry"], name=user["username"])
    app.store.audit("jam_create", user["username"], h._client_ip(), "room=%s" % code)
    h._ok(roomId=room_id, code=code, slot=0, pitch=pitch, vel=vel)


def api_jam_join(h, body: bytes) -> None:
    user, uid = h._signed_auth(body)
    app = h.app
    _cleanup(app)
    data = h._parse_json(body)
    code = str(data.get("code") or "").strip().upper()
    if not re.match(r"^[A-Z0-9]{4,8}$", code):
        raise JamError(400, "BAD_CODE", "邀请码格式不正确")
    conn = app.store._conn()
    room = conn.execute("SELECT * FROM jam_rooms WHERE code=?", (code,)).fetchone()
    if room is None:
        raise JamError(404, "NO_ROOM", "合奏房间不存在或已解散")
    room_id = int(room["id"])
    me = _me(app, uid, room_id)
    if me is not None:
        pitch, vel = PARTS[min(int(me["slot"]), len(PARTS) - 1)]
        h._ok(roomId=room_id, code=code, slot=int(me["slot"]),
              pitch=pitch, vel=vel, rejoined=True)
        return
    used = [int(r["slot"]) for r in conn.execute(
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
        raise JamError(409, "ROOM_FULL", "房间人数已满")
    slot = free[0]
    conn.execute("DELETE FROM jam_members WHERE uid=?", (int(uid),))  # 换房
    conn.execute(
        "INSERT INTO jam_members(room_id, uid, slot, joined_at, last_seen) VALUES(?,?,?,?,?)",
        (room_id, int(uid), slot, int(time.time()), int(time.time())))
    conn.execute("UPDATE jam_rooms SET epoch=epoch+1 WHERE id=?", (room_id,))
    _reslot(app, room_id)          # 有人补进来后重排一次，声部序号保持连续
    conn.commit()
    me = _me(app, uid, room_id)
    if me is not None:
        slot = int(me["slot"])
    pitch, vel = PARTS[min(slot, len(PARTS) - 1)]
    cos = app.store.shop_cosmetics(int(uid))
    app.store.room_post("jam", room_id, int(uid), "enter", skin=cos["skin"],
                        effect=cos["entry"], name=user["username"])
    app.store.audit("jam_join", user["username"], h._client_ip(), "room=%s slot=%d" % (code, slot))
    h._ok(roomId=room_id, code=code, slot=slot, pitch=pitch, vel=vel)


def api_jam_state(h, body: bytes) -> None:
    user, uid = h._signed_auth(body)
    app = h.app
    _cleanup(app)
    conn = app.store._conn()
    mine = conn.execute("SELECT room_id FROM jam_members WHERE uid=?",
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
            # duration 本身就是毫秒（和 _cleanup 里的判定同一口径），别再乘 1000
            remain = max(0, started + duration - int(time.time() * 1000))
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
        return
    room_id = int(mine["room_id"])
    _touch(app, room_id, uid)
    host_uid_row = conn.execute("SELECT host_uid FROM jam_rooms WHERE id=?",
                                (room_id,)).fetchone()
    members = _members(app, room_id)
    host_uid = int(host_uid_row["host_uid"]) if host_uid_row else 0
    out = []
    for m in members:
        pitch, vel = PARTS[min(m["slot"], len(PARTS) - 1)]
        out.append({"username": m["username"], "slot": m["slot"],
                    "pitch": pitch, "vel": vel,
                    # 2.0.0：房间内木鱼席要用到皮肤与入场动效
                    "uid": m["uid"], "skin": m["skin"], "entry": m["entry"],
                    # 开场动画信息卡要的「累计功德」与天幕：漏了这两项会出现
                    # 功德恒为 0、天幕不铺满（sceneKind 永远是 none）
                    "merit": int(m.get("merit") or 0),
                    "scene": m.get("scene", "scene_none"),
                    "sceneKind": m.get("sceneKind", "none"),
                    "isHost": m["uid"] == host_uid, "isMe": m["uid"] == int(uid)})
    room = _room_brief(app, room_id, uid)
    room["hostIsMe"] = host_uid == int(uid)
    h._ok(inRoom=True, room=room, members=out,
          srvMs=int(time.time() * 1000))


def _music_lib(app):
    """云端曲库索引（懒加载，进程内单例）。"""
    lib = getattr(app, "music_lib", None)
    if lib is None:
        from music_lib import MusicLib
        roots = (app.cfg.get("music") or {}).get("roots")
        lib = MusicLib(app.cfg.get("state_dir", "state"), roots, app.logger)
        app.music_lib = lib
        lib.start()
    return lib


def api_jam_library(h, body: bytes) -> None:
    """搜索云端曲库（NAS 自有音乐）。房主选歌用。"""
    h._signed_auth(body)
    q = parse_qs(urlparse(h.path).query)
    keyword = q.get("q", [""])[0]
    try:
        offset = int(q.get("offset", ["0"])[0])
        limit = int(q.get("limit", ["40"])[0])
    except ValueError:
        offset, limit = 0, 40
    lib = _music_lib(h.app)
    lib.ensure_loaded()
    total, songs = lib.search(keyword, offset, limit)
    h._ok(total=total, songs=songs, libCount=lib.count(), offset=offset, limit=limit)


def api_jam_scores(h, body: bytes) -> None:
    h._signed_auth(body)
    q = parse_qs(urlparse(h.path).query)
    h._ok(scores=score_list(q.get("q", [""])[0]))


def _beats_dir(app) -> str:
    return os.path.join(app.cfg.get("state_dir", "state"), "beats")


def audio_score(app, audio_id: str) -> dict | None:
    """云端曲目 → 木鱼节奏谱（onset 检测，像鼓一样跟着歌走）。"""
    import beats
    lib = _music_lib(app)
    song = lib.get(audio_id)
    if song is None:
        return None
    info = lib.probe(song)
    data = beats.analyze_cached(song["p"], _beats_dir(app), audio_id)
    notes = data.get("notes") or []
    return {
        "id": "audio:" + audio_id,
        "name": song["t"],
        "bpm": data.get("bpm") or info.get("bpm") or 100,
        "duration": data.get("duration") or info.get("duration") or 0,
        "notes": notes,
        "source": "onset",
    }


def api_jam_score(h, body: bytes) -> None:
    h._signed_auth(body)
    q = parse_qs(urlparse(h.path).query)
    aid = (q.get("audioId", [""])[0]).strip()
    if aid:
        detail = audio_score(h.app, aid)
        if detail is None:
            raise JamError(404, "NO_SONG", "云端曲目不存在")
        h._ok(score=detail)
        return
    sid = q.get("id", [""])[0]
    detail = score_detail(sid)
    if detail is None:
        raise JamError(404, "NO_SCORE", "曲目不存在")
    h._ok(score=detail)


def _require_host(h, room_id: int, uid: int) -> None:
    row = h.app.store._conn().execute(
        "SELECT host_uid FROM jam_rooms WHERE id=?", (int(room_id),)).fetchone()
    if row is None:
        raise JamError(404, "NO_ROOM", "合奏房间不存在或已解散")
    if int(row["host_uid"]) != int(uid):
        raise JamError(403, "NOT_HOST", "只有房主能控制播放")


def api_jam_select(h, body: bytes) -> None:
    user, uid = h._signed_auth(body)
    app = h.app
    data = h._parse_json(body)
    mine = app.store._conn().execute(
        "SELECT room_id FROM jam_members WHERE uid=?", (int(uid),)).fetchone()
    if mine is None:
        raise JamError(404, "NO_ROOM", "你不在合奏房间里")
    room_id = int(mine["room_id"])
    _require_host(h, room_id, uid)
    conn = app.store._conn()

    audio_id = str(data.get("audioId") or "").strip()
    if audio_id:
        # 云端曲库：服务端只记元数据与时长/BPM，音频文件由客户端下载到本地
        lib = _music_lib(app)
        song = lib.get(audio_id)
        if song is None:
            raise JamError(404, "NO_SONG", "云端曲库里没有这首歌")
        info = lib.probe(song)
        conn.execute(
            "UPDATE jam_rooms SET score_id='', audio_id=?, audio_name=?, audio_size=?, "
            "audio_duration=?, audio_bpm=?, state='idle', position_ms=0, started_at=0, "
            "epoch=epoch+1 WHERE id=?",
            (audio_id, " - ".join(x for x in (song["a"], song["t"]) if x) or song["t"],
             int(song["s"]), int(info["duration"]), float(info["bpm"]), room_id))
        conn.commit()
        # 后台先把节奏谱算出来：等各端把音频下完，谱子通常已经好了
        threading.Thread(target=audio_score, args=(app, audio_id), daemon=True).start()
        app.store.audit("jam_select_audio", user["username"], h._client_ip(),
                        "room=%s song=%s" % (app.store._conn().execute(
                            "SELECT code FROM jam_rooms WHERE id=?", (room_id,)).fetchone()["code"],
                            audio_id))
        h._ok(room=_room_brief(app, room_id, uid))
        return

    sid = str(data.get("scoreId") or "")
    if score_detail(sid) is None:
        raise JamError(404, "NO_SCORE", "曲目不存在")
    conn.execute(
        "UPDATE jam_rooms SET score_id=?, audio_id='', audio_name='', audio_size=0, "
        "audio_duration=0, audio_bpm=0, state='idle', position_ms=0, started_at=0, "
        "epoch=epoch+1 WHERE id=?", (sid, room_id))
    conn.commit()
    h._ok(room=_room_brief(app, room_id, uid))


def api_jam_play(h, body: bytes) -> None:
    user, uid = h._signed_auth(body)
    app = h.app
    mine = app.store._conn().execute(
        "SELECT room_id FROM jam_members WHERE uid=?", (int(uid),)).fetchone()
    if mine is None:
        raise JamError(404, "NO_ROOM", "你不在合奏房间里")
    room_id = int(mine["room_id"])
    _require_host(h, room_id, uid)
    conn = app.store._conn()
    room = conn.execute("SELECT * FROM jam_rooms WHERE id=?", (room_id,)).fetchone()
    if not room["score_id"] and not room["audio_id"]:
        raise JamError(409, "NO_SCORE", "先选一首曲子再开始演奏")
    from_pos = int(room["position_ms"]) if room["state"] == "paused" else 0
    now_ms = int(time.time() * 1000)
    # 曲首锚点：给全员开场动画的缓冲（人越多越长）；暂停恢复时只留 2 秒起手，
    # 曲内偏移保持不变，所以「从中间接着放」不会重播入场。
    if from_pos > 0:
        lead = LEAD_IN_MS
    else:
        rows = conn.execute("SELECT uid FROM jam_members WHERE room_id=? ORDER BY slot",
                            (room_id,)).fetchall()
        scenes = [app.store.shop_cosmetics(int(r["uid"])).get("scene", "scene_none")
                  != "scene_none" for r in rows]
        lead = intro_lead_ms(max(1, len(rows)), scenes)
    started_at = now_ms + lead - from_pos
    conn.execute(
        "UPDATE jam_rooms SET state='playing', started_at=?, epoch=epoch+1 WHERE id=?",
        (started_at, room_id))
    conn.commit()
    app.store.audit("jam_play", user["username"], h._client_ip(),
                    "room=%s from=%d" % (room["code"], from_pos))
    h._ok(room=_room_brief(app, room_id, uid))


def api_jam_pause(h, body: bytes) -> None:
    user, uid = h._signed_auth(body)
    app = h.app
    mine = app.store._conn().execute(
        "SELECT room_id FROM jam_members WHERE uid=?", (int(uid),)).fetchone()
    if mine is None:
        raise JamError(404, "NO_ROOM", "你不在合奏房间里")
    room_id = int(mine["room_id"])
    _require_host(h, room_id, uid)
    conn = app.store._conn()
    room = conn.execute("SELECT * FROM jam_rooms WHERE id=?", (room_id,)).fetchone()
    pos = int(room["position_ms"])
    if room["state"] == "playing" and int(room["started_at"]) > 0:
        pos = max(0, int(time.time() * 1000) - int(room["started_at"]))
        duration = 0
        if room["audio_id"]:
            duration = int(room["audio_duration"] or 0)
        else:
            score = score_detail(room["score_id"])
            duration = score["duration"] if score else 0
        if duration and pos >= duration:
            pos = 0
    conn.execute(
        "UPDATE jam_rooms SET state='paused', position_ms=?, started_at=0, "
        "epoch=epoch+1 WHERE id=?", (pos, room_id))
    conn.commit()
    h._ok(room=_room_brief(app, room_id, uid))


def api_jam_stop(h, body: bytes) -> None:
    user, uid = h._signed_auth(body)
    app = h.app
    mine = app.store._conn().execute(
        "SELECT room_id FROM jam_members WHERE uid=?", (int(uid),)).fetchone()
    if mine is None:
        raise JamError(404, "NO_ROOM", "你不在合奏房间里")
    room_id = int(mine["room_id"])
    _require_host(h, room_id, uid)
    conn = app.store._conn()
    conn.execute(
        "UPDATE jam_rooms SET state='idle', position_ms=0, started_at=0, "
        "epoch=epoch+1 WHERE id=?", (room_id,))
    conn.commit()
    h._ok(room=_room_brief(app, room_id, uid))


def _send_audio_range(h, path: str, mime: str, size: int) -> None:
    """发音频文件，支持 Range（客户端断点续传/拖动进度都用得上）。"""
    start, end = 0, size - 1
    status = 200
    rng = (h.headers.get("Range") or "").strip()
    if rng.startswith("bytes="):
        spec = rng[6:].split(",")[0].strip()
        parts = spec.split("-", 1)
        try:
            if parts[0]:
                start = int(parts[0])
                end = int(parts[1]) if len(parts) > 1 and parts[1] else size - 1
            else:                                  # bytes=-N：最后 N 字节
                n = int(parts[1] or 0)
                start = max(0, size - n)
                end = size - 1
        except ValueError:
            start, end = 0, size - 1
    start = max(0, start)
    end = min(end, size - 1)
    if start > end:
        h.send_response(416)
        h.send_header("Content-Range", "bytes */%d" % size)
        h.send_header("Content-Length", "0")
        h.end_headers()
        return
    length = end - start + 1
    if start != 0 or end != size - 1:
        status = 206
    h.send_response(status)
    h.send_header("Content-Type", mime)
    h.send_header("Content-Length", str(length))
    h.send_header("Accept-Ranges", "bytes")
    if status == 206:
        h.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
    h.send_header("Cache-Control", "private, max-age=600")
    h.send_header("X-Content-Type-Options", "nosniff")
    h.end_headers()
    remaining = length
    try:
        with open(path, "rb") as fh:
            fh.seek(start)
            while remaining > 0:
                chunk = fh.read(min(262144, remaining))
                if not chunk:
                    break
                h.wfile.write(chunk)
                remaining -= len(chunk)
    except (BrokenPipeError, ConnectionResetError):
        h.close_connection = True


def api_jam_audio(h, body: bytes) -> None:
    """云端曲库的音频流。

    鉴权放在查询串（短时效 HMAC）而不是签名头：Android 的 MediaPlayer /
    下载器拿的是一条 URL，塞不进自定义头。令牌 10 分钟过期，只对
    指定用户 + 指定曲目有效。
    """
    app = h.app
    q = parse_qs(urlparse(h.path).query)
    song_id = (q.get("song", [""])[0]).strip()
    try:
        uid = int(q.get("uid", ["0"])[0])
        exp = int(q.get("exp", ["0"])[0])
    except ValueError:
        raise JamError(400, "BAD_TOKEN", "下载令牌无效")
    sig = q.get("sig", [""])[0]
    if not song_id or uid <= 0 or exp <= 0 or not sig:
        raise JamError(400, "BAD_TOKEN", "下载令牌无效")
    if exp < int(time.time()):
        raise JamError(403, "TOKEN_EXPIRED", "下载令牌已过期，请重新选曲")
    if not hmac.compare_digest(_audio_token(app, uid, song_id, exp), sig):
        raise JamError(403, "BAD_TOKEN", "下载令牌校验失败")
    lib = _music_lib(app)
    song = lib.get(song_id)
    if song is None:
        raise JamError(404, "NO_SONG", "曲目不存在")
    _send_audio_range(h, song["p"], lib.mime_for(song["e"]), int(song["s"]))


def api_jam_leave(h, body: bytes) -> None:
    user, uid = h._signed_auth(body)
    app = h.app
    _cleanup(app)
    conn = app.store._conn()
    mine = conn.execute("SELECT room_id FROM jam_members WHERE uid=?",
                        (int(uid),)).fetchone()
    if mine is None:
        if conn.execute("DELETE FROM jam_waiting WHERE uid=?", (int(uid),)).rowcount:
            conn.commit()
            h._ok(left=True, wasWaiting=True)
            return
        h._ok(left=True)
        return
    room_id = int(mine["room_id"])
    conn.execute("DELETE FROM jam_members WHERE room_id=? AND uid=?", (room_id, int(uid)))
    conn.commit()
    app.store.room_post("jam", room_id, int(uid), "leave", name=user["username"])
    _cleanup(app)
    app.store.audit("jam_leave", user["username"], h._client_ip(), "room_id=%d" % room_id)
    h._ok(left=True)


def api_jam_clock(h, body: bytes) -> None:
    """时钟同步：客户端记录发送/接收时刻，用 srvMs 估算偏差。
    多次采样取 RTT 最小的那次，偏差 = srvMs - (t0+t3)/2。
    注意 _ok 会把 serverTime 覆写为秒级约定值，时钟同步必须用毫秒，走专用字段 srvMs。"""
    h._signed_auth(body)
    h._ok(srvMs=int(time.time() * 1000))


def admin_rooms(app) -> list[dict]:
    """后台「合奏房间」列表：成员、声部、当前音源、播放进度。"""
    _cleanup(app)
    conn = app.store._conn()
    rows = conn.execute(
        "SELECT r.*, u.username AS host_name FROM jam_rooms r "
        "LEFT JOIN users u ON u.id=r.host_uid ORDER BY r.id DESC LIMIT 200").fetchall()
    out = []
    for r in rows:
        members = conn.execute(
            "SELECT m.slot, m.uid, u.username FROM jam_members m "
            "LEFT JOIN users u ON u.id=m.uid WHERE m.room_id=? ORDER BY m.slot",
            (int(r["id"]),)).fetchall()
        source = r["audio_name"] or ""
        if not source and r["score_id"]:
            sc = score_detail(r["score_id"])
            source = sc["name"] if sc else ""
        out.append({
            "id": int(r["id"]), "code": r["code"],
            "host": r["host_name"] or "", "state": r["state"],
            "memberCount": len(members),
            "members": [{"username": m["username"] or "?", "slot": int(m["slot"])}
                        for m in members],
            "source": source, "isAudio": bool(r["audio_id"]),
            "positionMs": int(r["position_ms"]),
            "createdAt": int(r["created_at"]),
        })
    return out


def admin_close(app, room_id: int) -> bool:
    """管理员强制解散合奏房间（成员一起踢掉，客户端下一轮轮询就回大厅）。"""
    conn = app.store._conn()
    row = conn.execute("SELECT id FROM jam_rooms WHERE id=?", (int(room_id),)).fetchone()
    if row is None:
        return False
    conn.execute("DELETE FROM jam_members WHERE room_id=?", (int(room_id),))
    conn.execute("DELETE FROM jam_rooms WHERE id=?", (int(room_id),))
    conn.commit()
    return True


ROUTES = {
    ("POST", "/api/v1/jam/create"): api_jam_create,
    ("POST", "/api/v1/jam/join"): api_jam_join,
    ("GET", "/api/v1/jam/state"): api_jam_state,
    ("GET", "/api/v1/jam/scores"): api_jam_scores,
    ("GET", "/api/v1/jam/score"): api_jam_score,
    ("GET", "/api/v1/jam/library"): api_jam_library,
    ("GET", "/api/v1/jam/audio"): api_jam_audio,
    ("POST", "/api/v1/jam/select"): api_jam_select,
    ("POST", "/api/v1/jam/play"): api_jam_play,
    ("POST", "/api/v1/jam/pause"): api_jam_pause,
    ("POST", "/api/v1/jam/stop"): api_jam_stop,
    ("POST", "/api/v1/jam/leave"): api_jam_leave,
    ("GET", "/api/v1/jam/clock"): api_jam_clock,
}
