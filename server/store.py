"""SQLite 存储层：用户、OTP、会话、计数操作日志、审计。

设计要点：
  * 每个线程独立连接（sqlite3 连接不可跨线程共享），WAL 模式 + busy_timeout，
    避免快速连击时多个同步请求互相 database is locked。
  * 计数采用「增量操作日志」模型：每次敲击是 (user_id, op_id, delta) 一行，
    op_id 唯一约束保证重传幂等 —— 这是离线补传与多端冲突处理的基础。
  * 用户计数 count/rev 由操作日志推导并冗余存储，rev 用于乐观并发（归零）。
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import threading
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    username    TEXT NOT NULL UNIQUE,
    phone       TEXT NOT NULL DEFAULT '',
    note        TEXT NOT NULL DEFAULT '',
    pubkey      TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'active',
    internal    INTEGER NOT NULL DEFAULT 0,        -- 内部研发账号：客户端显示水印/欢迎框
    count       INTEGER NOT NULL DEFAULT 0,
    rev         INTEGER NOT NULL DEFAULT 0,
    created_at  INTEGER NOT NULL,
    last_seen   INTEGER NOT NULL DEFAULT 0,
    user_no     TEXT NOT NULL DEFAULT '',   -- 专属纯数字编号（100000+id）；搜索/展示用
    cheat_count INTEGER NOT NULL DEFAULT 0, -- 连点器累计被判定次数（≥3 自动封禁一天）
    banned_until INTEGER NOT NULL DEFAULT 0 -- 封禁到期时间戳（0 = 未封禁）
);
CREATE TABLE IF NOT EXISTS sms_limit (
    phone      TEXT PRIMARY KEY,
    last_sent  INTEGER NOT NULL DEFAULT 0,
    hour_key   TEXT NOT NULL DEFAULT '',
    hour_count INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS schema_pwd (
    k INTEGER PRIMARY KEY
);
CREATE TABLE IF NOT EXISTS app_settings (
    k TEXT PRIMARY KEY,
    v TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sms_codes (
    phone      TEXT PRIMARY KEY,
    code_hash  TEXT NOT NULL,
    expires_at INTEGER NOT NULL,
    attempts   INTEGER NOT NULL DEFAULT 0,
    sent_at    INTEGER NOT NULL,
    day_key    TEXT NOT NULL DEFAULT '',
    day_count  INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS otps (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL,
    code_hash   TEXT NOT NULL,
    salt        TEXT NOT NULL,
    created_at  INTEGER NOT NULL,
    expires_at  INTEGER NOT NULL,
    attempts    INTEGER NOT NULL DEFAULT 0,
    used        INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_otps_user ON otps(user_id, used);
CREATE TABLE IF NOT EXISTS sessions (
    sid         TEXT PRIMARY KEY,
    user_id     INTEGER NOT NULL,
    created_at  INTEGER NOT NULL,
    expires_at  INTEGER NOT NULL,
    revoked     INTEGER NOT NULL DEFAULT 0,
    ip          TEXT NOT NULL DEFAULT '',
    ua          TEXT NOT NULL DEFAULT '',
    device_id   TEXT NOT NULL DEFAULT '',
    renewed_at  INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id);
CREATE TABLE IF NOT EXISTS ops (
    user_id     INTEGER NOT NULL,
    op_id       TEXT NOT NULL,
    delta       INTEGER NOT NULL,
    client_ts   INTEGER NOT NULL,
    created_at  INTEGER NOT NULL,
    PRIMARY KEY (user_id, op_id)
);
CREATE TABLE IF NOT EXISTS audit (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    ts          INTEGER NOT NULL,
    event       TEXT NOT NULL,
    username    TEXT NOT NULL DEFAULT '',
    ip          TEXT NOT NULL DEFAULT '',
    detail      TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_audit_ts ON audit(ts);
-- 全网匹配池：只存用户名与历史功德，绝不存手机号/IP/设备信息
CREATE TABLE IF NOT EXISTS match_pool (
    username   TEXT PRIMARY KEY,
    merit      INTEGER NOT NULL DEFAULT 0,
    live_taps  INTEGER NOT NULL DEFAULT 0,
    updated_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS devices (
    user_id      INTEGER NOT NULL,
    device_id    TEXT NOT NULL,
    platform     TEXT NOT NULL DEFAULT 'android',
    app_version  TEXT NOT NULL DEFAULT '',
    version_code INTEGER NOT NULL DEFAULT 0,
    ip           TEXT NOT NULL DEFAULT '',
    first_seen   INTEGER NOT NULL,
    last_seen    INTEGER NOT NULL,
    push_ack     INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (user_id, device_id)
);
CREATE INDEX IF NOT EXISTS idx_devices_seen ON devices(last_seen);
CREATE TABLE IF NOT EXISTS kv (
    k          TEXT PRIMARY KEY,
    v          TEXT NOT NULL,
    updated_at INTEGER NOT NULL
);
-- PK 对战：房间 + 每条敲击（防连点器用）
CREATE TABLE IF NOT EXISTS pk_rooms (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    code        TEXT NOT NULL UNIQUE,
    host_uid    INTEGER NOT NULL,
    guest_uid   INTEGER NOT NULL DEFAULT 0,
    status      TEXT NOT NULL DEFAULT 'waiting',  -- waiting / ready / active / finished / cancelled
    signal_json TEXT NOT NULL DEFAULT '{}',       -- 房主匹配信号（GPS / Wi-Fi / 蓝牙名）
    guest_signal_json TEXT NOT NULL DEFAULT '{}', -- 挑战者加入时的匹配信号
    host_hits   INTEGER NOT NULL DEFAULT 0,
    guest_hits  INTEGER NOT NULL DEFAULT 0,
    ready_host  INTEGER NOT NULL DEFAULT 0,       -- 双方都点了「准备」才开局
    ready_guest INTEGER NOT NULL DEFAULT 0,
    created_at  INTEGER NOT NULL,
    started_at  INTEGER NOT NULL DEFAULT 0,       -- active 时 = 双方就绪时刻 +3（开局倒计时）
    ends_at     INTEGER NOT NULL DEFAULT 0,
    winner_uid  INTEGER NOT NULL DEFAULT 0,       -- 3.1.0：判胜方（连点器踢出时写对方；0=按击打数比）
    kicked_uid  INTEGER NOT NULL DEFAULT 0,       -- 3.1.0：被踢出的作弊方（0=无）
    cheat_flagged_host INTEGER NOT NULL DEFAULT 0, -- 3.1.0：本局房主已被判连点器（一局只记一次）
    cheat_flagged_guest INTEGER NOT NULL DEFAULT 0 -- 3.1.0：本局挑战者已被判连点器
);
CREATE INDEX IF NOT EXISTS idx_pk_room_status ON pk_rooms(status, created_at);
CREATE TABLE IF NOT EXISTS pk_hits (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    room_id     INTEGER NOT NULL,
    uid         INTEGER NOT NULL,
    side        TEXT NOT NULL,      -- host / guest
    client_ts   INTEGER NOT NULL,
    interval_ms INTEGER NOT NULL DEFAULT 0,
    created_at  INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_pk_hits_room ON pk_hits(room_id, id);

-- 多人合奏：房间 + 成员声部（≤7 人，slot 分配音调/力度）
CREATE TABLE IF NOT EXISTS jam_rooms (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    code        TEXT NOT NULL UNIQUE,
    host_uid    INTEGER NOT NULL,
    score_id    TEXT NOT NULL DEFAULT '',
    state       TEXT NOT NULL DEFAULT 'idle',      -- idle / playing / paused
    position_ms INTEGER NOT NULL DEFAULT 0,
    started_at  INTEGER NOT NULL DEFAULT 0,        -- 服务端绝对毫秒（曲首锚点）
    epoch       INTEGER NOT NULL DEFAULT 1,        -- 控制变更纪元，客户端据此重排调度
    audio_id    TEXT NOT NULL DEFAULT '',          -- 云端曲库音源（空 = 内置木鱼谱）
    audio_name  TEXT NOT NULL DEFAULT '',
    audio_size  INTEGER NOT NULL DEFAULT 0,
    audio_duration INTEGER NOT NULL DEFAULT 0,     -- 毫秒，ffprobe 读出
    audio_bpm   REAL NOT NULL DEFAULT 0,           -- 节拍标签，生成木鱼节拍用
    created_at  INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS jam_waiting (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    room_id   INTEGER NOT NULL,
    uid       INTEGER NOT NULL,
    joined_at INTEGER NOT NULL,
    last_seen INTEGER NOT NULL,
    UNIQUE(uid)
);
CREATE TABLE IF NOT EXISTS jam_members (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    room_id   INTEGER NOT NULL,
    uid       INTEGER NOT NULL,
    slot      INTEGER NOT NULL,                    -- 0..6，决定音调/力度声部
    joined_at INTEGER NOT NULL,
    last_seen INTEGER NOT NULL,
    UNIQUE(room_id, uid)
);
CREATE INDEX IF NOT EXISTS idx_jam_member_uid ON jam_members(uid);

-- 2.0.0 装扮商店：taps = 累计功德（100 功德 = 1 金币），归零不清
-- 2.3.0：bonus = 后台单独增减的金币（不占功德额度，直加直减）
CREATE TABLE IF NOT EXISTS shop_wallets (
    user_id       INTEGER PRIMARY KEY,
    taps          INTEGER NOT NULL DEFAULT 0,
    spent         INTEGER NOT NULL DEFAULT 0,
    bonus         INTEGER NOT NULL DEFAULT 0,
    equipped_json TEXT NOT NULL DEFAULT '{}',
    created_at    INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS shop_inventory (
    user_id   INTEGER NOT NULL,
    item_id   TEXT NOT NULL,
    bought_at INTEGER NOT NULL,
    PRIMARY KEY (user_id, item_id)
);
-- 房间入场/敲击事件流（PK + 合奏共用，seq 单调递增供客户端增量拉取）
CREATE TABLE IF NOT EXISTS room_events (
    seq       INTEGER PRIMARY KEY AUTOINCREMENT,
    kind      TEXT NOT NULL,          -- pk / jam
    room_id   INTEGER NOT NULL,
    uid       INTEGER NOT NULL,
    type      TEXT NOT NULL,          -- enter / tap / leave
    skin      TEXT NOT NULL DEFAULT '',
    effect    TEXT NOT NULL DEFAULT '',
    name      TEXT NOT NULL DEFAULT '',
    extra     TEXT NOT NULL DEFAULT '',
    ts        INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_room_events_room ON room_events(kind, room_id, seq);

-- 2.4.0 手机端管理后台：登录令牌（30 天）
-- 只存 sha256(令牌)，库被读走也拿不到能用的令牌；
-- pwdv 跟着 admin.json 的密码版本走 —— 改密码即让全部旧令牌失效。
CREATE TABLE IF NOT EXISTS admin_tokens (
    token_hash TEXT PRIMARY KEY,
    user       TEXT    NOT NULL,
    pwdv       INTEGER NOT NULL DEFAULT 0,
    device     TEXT    NOT NULL DEFAULT '',
    ip         TEXT    NOT NULL DEFAULT '',
    created_at INTEGER NOT NULL,
    expires_at INTEGER NOT NULL,
    last_seen  INTEGER NOT NULL,
    revoked    INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_admin_tokens_exp ON admin_tokens(expires_at);

-- 意见反馈：用户提交的问题描述 + 附件（文件落盘，库里只存元数据）
-- text 一律按纯文本存/展示，绝不当 HTML/代码执行；附件名由服务端生成。
CREATE TABLE IF NOT EXISTS feedback (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    INTEGER NOT NULL,
    username   TEXT    NOT NULL DEFAULT '',
    text       TEXT    NOT NULL,
    images     TEXT    NOT NULL DEFAULT '',   -- JSON: [{"f":"0.jpg","t":"image/jpeg","n":1234}]
    videos     TEXT    NOT NULL DEFAULT '',   -- JSON: [{"f":"v0.mp4","t":"video/mp4","n":1234}]
    status     TEXT    NOT NULL DEFAULT 'new',-- new / read / done
    created_at INTEGER NOT NULL,
    ip         TEXT    NOT NULL DEFAULT '',
    app_ver    TEXT    NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_feedback_created ON feedback(created_at DESC);
"""


# PK 对战的存储扩展与单局时长（60 秒）定义在 pk_store.py
from pk_store import PK_DURATION_SEC, PKStoreMixin  # noqa: E402,F401
# 2.0.0 装扮商店与房间事件流
from shop import ShopStoreMixin  # noqa: E402,F401


def local_midnight(now: int | None = None) -> int:
    """本地时区当天 0 点的时间戳。统计「今日敲击」用，别用 UTC 否则早上八点才翻篇。"""
    t = time.localtime(now if now is not None else time.time())
    return int(time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 0, 0, 0, 0, 0, -1)))


class Store(PKStoreMixin, ShopStoreMixin):
    def __init__(self, path: str):
        self.path = path
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self._local = threading.local()
        self._init_lock = threading.Lock()
        with self._init_lock:
            conn = self._conn()
            conn.executescript(SCHEMA)
            # 老库没有 pwd_hash：SQLite 没有 IF NOT EXISTS，只能试着加一次
            try:
                conn.execute("ALTER TABLE users ADD COLUMN pwd_hash TEXT NOT NULL DEFAULT ''")
            except Exception:
                pass
            try:
                conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_users_phone "
                             "ON users(phone) WHERE phone<>''")
            except Exception:
                pass
            conn.commit()
            self._migrate(conn)
            conn.commit()

    def _migrate(self, conn) -> None:
        """老库补字段：只加不删，升级不需要清数据。"""
        cols = {row["name"] for row in conn.execute("PRAGMA table_info(sessions)")}
        if "device_id" not in cols:
            conn.execute("ALTER TABLE sessions ADD COLUMN device_id TEXT NOT NULL DEFAULT ''")
        if "renewed_at" not in cols:
            conn.execute("ALTER TABLE sessions ADD COLUMN renewed_at INTEGER NOT NULL DEFAULT 0")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_sessions_device ON sessions(user_id, device_id)")
        dcols = {row["name"] for row in conn.execute("PRAGMA table_info(devices)")}
        if dcols and "push_ack" not in dcols:
            conn.execute("ALTER TABLE devices ADD COLUMN push_ack INTEGER NOT NULL DEFAULT 0")
        ucols = {row["name"] for row in conn.execute("PRAGMA table_info(users)")}
        if ucols and "internal" not in ucols:
            # 1.15.5：内部研发账号标记（服务端下发，客户端据此显示水印与欢迎框）
            conn.execute("ALTER TABLE users ADD COLUMN internal INTEGER NOT NULL DEFAULT 0")
        pcols_pool = {row["name"] for row in conn.execute("PRAGMA table_info(match_pool)")}
        if pcols_pool and "live_taps" not in pcols_pool:
            conn.execute("ALTER TABLE match_pool ADD COLUMN live_taps INTEGER NOT NULL DEFAULT 0")
        if ucols and "user_no" not in ucols:
            # 专属纯数字编号：老库按 id 顺序补号，新号在 create_user 里分配
            conn.execute("ALTER TABLE users ADD COLUMN user_no TEXT NOT NULL DEFAULT ''")
            conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_users_no ON users(user_no) WHERE user_no<>''")
            for r in conn.execute("SELECT id FROM users ORDER BY id").fetchall():
                conn.execute("UPDATE users SET user_no=? WHERE id=?",
                             (self._make_user_no(int(r["id"])), int(r["id"])))
        pcols = {row["name"] for row in conn.execute("PRAGMA table_info(pk_rooms)")}
        if pcols and "ready_host" not in pcols:
            conn.execute("ALTER TABLE pk_rooms ADD COLUMN ready_host INTEGER NOT NULL DEFAULT 0")
        if pcols and "ready_guest" not in pcols:
            conn.execute("ALTER TABLE pk_rooms ADD COLUMN ready_guest INTEGER NOT NULL DEFAULT 0")
        if pcols and "guest_signal_json" not in pcols:
            conn.execute("ALTER TABLE pk_rooms ADD COLUMN guest_signal_json TEXT NOT NULL DEFAULT '{}'")
        # 3.1.0：连点器累计次数与封禁到期时间（0 = 未封禁）
        if ucols and "cheat_count" not in ucols:
            conn.execute("ALTER TABLE users ADD COLUMN cheat_count INTEGER NOT NULL DEFAULT 0")
        if ucols and "banned_until" not in ucols:
            conn.execute("ALTER TABLE users ADD COLUMN banned_until INTEGER NOT NULL DEFAULT 0")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_users_banned ON users(banned_until)")
        if pcols and "winner_uid" not in pcols:
            conn.execute("ALTER TABLE pk_rooms ADD COLUMN winner_uid INTEGER NOT NULL DEFAULT 0")
        if pcols and "kicked_uid" not in pcols:
            conn.execute("ALTER TABLE pk_rooms ADD COLUMN kicked_uid INTEGER NOT NULL DEFAULT 0")
        if pcols and "cheat_flagged_host" not in pcols:
            conn.execute("ALTER TABLE pk_rooms ADD COLUMN cheat_flagged_host INTEGER NOT NULL DEFAULT 0")
        if pcols and "cheat_flagged_guest" not in pcols:
            conn.execute("ALTER TABLE pk_rooms ADD COLUMN cheat_flagged_guest INTEGER NOT NULL DEFAULT 0")
        jcols = {row["name"] for row in conn.execute("PRAGMA table_info(jam_rooms)")}
        if jcols and "audio_id" not in jcols:
            # 云端曲库音源：合并曲库选中的音频（空 = 用内置木鱼谱）
            conn.execute("ALTER TABLE jam_rooms ADD COLUMN audio_id TEXT NOT NULL DEFAULT ''")
            conn.execute("ALTER TABLE jam_rooms ADD COLUMN audio_name TEXT NOT NULL DEFAULT ''")
            conn.execute("ALTER TABLE jam_rooms ADD COLUMN audio_size INTEGER NOT NULL DEFAULT 0")
            conn.execute("ALTER TABLE jam_rooms ADD COLUMN audio_duration INTEGER NOT NULL DEFAULT 0")
            conn.execute("ALTER TABLE jam_rooms ADD COLUMN audio_bpm REAL NOT NULL DEFAULT 0")
        wcols = {row["name"] for row in conn.execute("PRAGMA table_info(shop_wallets)")}
        if wcols and "bonus" not in wcols:
            # 2.3.0：后台可单独增减金币（不动功德），这份余额不占「功德换算」的额度
            conn.execute("ALTER TABLE shop_wallets ADD COLUMN bonus INTEGER NOT NULL DEFAULT 0")

    def _conn(self) -> sqlite3.Connection:
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(self.path, timeout=10.0)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA busy_timeout=8000")
            conn.execute("PRAGMA foreign_keys=ON")
            self._local.conn = conn
        return conn

    # --- users ---------------------------------------------------------

    USER_NO_BASE = 100000

    @classmethod
    def _make_user_no(cls, uid: int) -> str:
        """专属纯数字编号：100000 + uid。稳定、唯一、与用户名/手机号无关。"""
        return str(cls.USER_NO_BASE + int(uid))

    # ---- 全网匹配池（只收用户名 + 历史功德） ----
    def pool_upsert(self, username: str, merit: int, live_taps: int = 0) -> None:
        """同名覆盖：只留最新值，不累积、不留存任何历史记录。"""
        name = str(username or "").strip()
        if not name:
            return
        with self._conn() as conn:
            conn.execute(
                "INSERT INTO match_pool(username, merit, live_taps, updated_at) VALUES(?,?,?,?) "
                "ON CONFLICT(username) DO UPDATE SET merit=excluded.merit, "
                "live_taps=excluded.live_taps, updated_at=excluded.updated_at",
                (name[:64], max(0, int(merit)), max(0, int(live_taps)), int(time.time())))

    def pool_remove(self, username: str) -> None:
        """用户撤销同意：把自己的记录从池里彻底删掉。"""
        with self._conn() as conn:
            conn.execute("DELETE FROM match_pool WHERE username=?", (str(username or "").strip(),))

    def pool_recent_taps(self, uid: int, seconds: int = 300) -> int:
        """实时敲击次数：服务端按 op 日志统计最近 5 分钟，客户端报不了假数。"""
        row = self._conn().execute(
            "SELECT COUNT(*) AS n FROM ops WHERE user_id=? AND created_at>=?",
            (int(uid), int(time.time()) - max(1, int(seconds)))).fetchone()
        return int(row["n"])

    def pool_stats(self) -> tuple[int, int, int]:
        row = self._conn().execute(
            "SELECT COUNT(*) AS n, COALESCE(SUM(merit),0) AS total, "
            "COALESCE(SUM(live_taps),0) AS live FROM match_pool"
        ).fetchone()
        return int(row["n"]), int(row["total"]), int(row["live"])

    def pool_admin_members(self, limit: int = 200, offset: int = 0) -> list[dict]:
        rows = self._conn().execute(
            "SELECT username, merit, live_taps, updated_at FROM match_pool "
            "ORDER BY live_taps DESC, merit DESC LIMIT ? OFFSET ?",
            (max(1, min(int(limit), 1000)), max(0, int(offset)))).fetchall()
        return [{"username": r["username"], "merit": int(r["merit"]),
                 "liveTaps": int(r["live_taps"]),
                 "updatedAt": int(r["updated_at"])} for r in rows]

    def pool_members(self, limit: int = 200) -> list[dict]:
        """给匹配用：只回用户名 + 历史功德 + 实时敲击次数。"""
        rows = self._conn().execute(
            "SELECT username, merit, live_taps FROM match_pool "
            "ORDER BY live_taps DESC, merit DESC LIMIT ?",
            (max(1, min(int(limit), 1000)),)).fetchall()
        return [{"username": r["username"], "merit": int(r["merit"]),
                 "liveTaps": int(r["live_taps"])} for r in rows]

    def user_by_no(self, no: str):
        """按专属编号找账号（后台可用编号搜索/定位）。"""
        return self._conn().execute(
            "SELECT * FROM users WHERE user_no=?", (str(no).strip(),)).fetchone()

    def create_user(self, username: str, pubkey_b64: str, phone: str = "",
                    note: str = "", internal: int = 0) -> int:
        now = int(time.time())
        with self._conn() as conn:
            cur = conn.execute(
                "INSERT INTO users(username, phone, note, pubkey, created_at, internal)"
                " VALUES(?,?,?,?,?,?)",
                (username, phone, note, pubkey_b64, now, 1 if internal else 0),
            )
            uid = int(cur.lastrowid)
            conn.execute("UPDATE users SET user_no=? WHERE id=?",
                         (self._make_user_no(uid), uid))
        return uid

    def set_internal(self, uid: int, internal: bool) -> None:
        self._conn().execute("UPDATE users SET internal=? WHERE id=?",
                             (1 if internal else 0, int(uid)))
        self._conn().commit()

    # ---- 注册验证码 ----

    def sms_rate(self, phone: str, interval_sec: int, hourly_limit: int) -> tuple[bool, str]:
        """发码频控：同号 interval_sec 内一条、每小时 hourly_limit 条。"""
        row = self._conn().execute(
            "SELECT * FROM sms_limit WHERE phone=?", (phone,)).fetchone()
        now = int(time.time())
        if row is not None:
            wait = int(row["last_sent"]) + interval_sec - now
            if wait > 0:
                return False, "太频繁了，%d 秒后再试" % wait
            hk = time.strftime("%Y-%m-%d %H")
            count = int(row["hour_count"]) if row["hour_key"] == hk else 0
            if count >= hourly_limit:
                return False, "本小时验证码次数已用完（%d 条）" % hourly_limit
        return True, ""

    def sms_rate_bump(self, phone: str) -> None:
        conn = self._conn()
        now = int(time.time())
        hk = time.strftime("%Y-%m-%d %H")
        row = conn.execute("SELECT * FROM sms_limit WHERE phone=?", (phone,)).fetchone()
        if row is None:
            conn.execute("INSERT INTO sms_limit(phone,last_sent,hour_key,hour_count) "
                         "VALUES(?,?,?,1)", (phone, now, hk))
        else:
            count = int(row["hour_count"]) if row["hour_key"] == hk else 0
            conn.execute("UPDATE sms_limit SET last_sent=?, hour_key=?, hour_count=? "
                         "WHERE phone=?", (now, hk, count + 1, phone))
        conn.commit()

    def sms_status(self, phone: str) -> dict:
        row = self._conn().execute(
            "SELECT * FROM sms_codes WHERE phone=?", (phone,)).fetchone()
        return dict(row) if row else {}

    def sms_save(self, phone: str, code_hash: str, ttl: int,
                 day_key: str, interval_sec: int, daily_limit: int) -> tuple[bool, str]:
        """写码；同一手机号 interval 秒内、每天超限都拒绝。返回 (ok, reason)。"""
        conn = self._conn()
        now = int(time.time())
        row = conn.execute("SELECT * FROM sms_codes WHERE phone=?", (phone,)).fetchone()
        if row is not None and now - int(row["sent_at"]) < interval_sec:
            wait = interval_sec - (now - int(row["sent_at"]))
            return False, "太频繁了，%d 秒后再试" % max(1, wait)
        count = int(row["day_count"]) if row is not None and row["day_key"] == day_key else 0
        if count >= daily_limit:
            return False, "今天验证码次数用完了"
        if row is None:
            conn.execute(
                "INSERT INTO sms_codes(phone, code_hash, expires_at, attempts, sent_at, day_key, day_count)"
                " VALUES(?,?,?,0,?,?,1)",
                (phone, code_hash, now + ttl, now, day_key))
        else:
            conn.execute(
                "UPDATE sms_codes SET code_hash=?, expires_at=?, attempts=0, sent_at=?, "
                "day_key=?, day_count=? WHERE phone=?",
                (code_hash, now + ttl, now, day_key, count + 1, phone))
        conn.commit()
        return True, ""

    def sms_verify(self, phone: str, code_hash: str) -> tuple[bool, str]:
        """校验并消费验证码；错一次记一次，5 次作废。"""
        conn = self._conn()
        now = int(time.time())
        row = conn.execute("SELECT * FROM sms_codes WHERE phone=?", (phone,)).fetchone()
        if row is None:
            return False, "请先获取验证码"
        if now > int(row["expires_at"]):
            conn.execute("DELETE FROM sms_codes WHERE phone=?", (phone,))
            conn.commit()
            return False, "验证码已过期"
        if int(row["attempts"]) >= 5:
            conn.execute("DELETE FROM sms_codes WHERE phone=?", (phone,))
            conn.commit()
            return False, "错误次数太多，请重新获取"
        if not hmac.compare_digest(str(row["code_hash"]), code_hash):
            conn.execute("UPDATE sms_codes SET attempts=attempts+1 WHERE phone=?", (phone,))
            conn.commit()
            return False, "验证码不正确"
        conn.execute("DELETE FROM sms_codes WHERE phone=?", (phone,))
        conn.commit()
        return True, ""

    def setting(self, key: str, default: str = "") -> str:
        row = self._conn().execute("SELECT v FROM app_settings WHERE k=?",
                                   (key,)).fetchone()
        return str(row["v"]) if row else default

    def set_setting(self, key: str, value: str) -> None:
        self._conn().execute(
            "INSERT INTO app_settings(k,v) VALUES(?,?) "
            "ON CONFLICT(k) DO UPDATE SET v=excluded.v", (key, value))
        self._conn().commit()

    def user_by_phone(self, phone: str):
        return self._conn().execute(
            "SELECT * FROM users WHERE phone=? AND phone<>''", (phone,)).fetchone()

    def set_password(self, uid: int, pwd_hash: str) -> None:
        self._conn().execute("UPDATE users SET pwd_hash=? WHERE id=?",
                             (pwd_hash, int(uid)))
        self._conn().commit()

    def pwd_hash(self, uid: int) -> str:
        row = self._conn().execute("SELECT pwd_hash FROM users WHERE id=?",
                                   (int(uid),)).fetchone()
        return str(row["pwd_hash"] or "") if row else ""

    def set_phone(self, uid: int, phone: str) -> None:
        self._conn().execute("UPDATE users SET phone=? WHERE id=?",
                             (phone, int(uid)))
        self._conn().commit()

    def set_username(self, uid: int, name: str) -> None:
        self._conn().execute("UPDATE users SET username=? WHERE id=?",
                             (name, int(uid)))
        self._conn().commit()

    def set_pubkey(self, uid: int, pub_b64: str) -> None:
        self._conn().execute("UPDATE users SET pubkey=? WHERE id=?",
                             (pub_b64, int(uid)))
        self._conn().commit()

    def user_by_name(self, username: str):
        return self._conn().execute(
            "SELECT * FROM users WHERE username=?", (username,)
        ).fetchone()

    def user_by_id(self, uid: int):
        return self._conn().execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()

    def set_pubkey(self, uid: int, pubkey_b64: str) -> None:
        self._conn().execute("UPDATE users SET pubkey=? WHERE id=?", (pubkey_b64, uid))
        self._conn().commit()

    def set_status(self, uid: int, status: str) -> None:
        self._conn().execute("UPDATE users SET status=? WHERE id=?", (status, uid))
        self._conn().commit()

    def touch(self, uid: int) -> None:
        self._conn().execute("UPDATE users SET last_seen=? WHERE id=?", (int(time.time()), uid))
        self._conn().commit()

    def delete_user(self, uid: int) -> None:
        conn = self._conn()
        with conn:
            conn.execute("DELETE FROM sessions WHERE user_id=?", (uid,))
            conn.execute("DELETE FROM otps WHERE user_id=?", (uid,))
            conn.execute("DELETE FROM ops WHERE user_id=?", (uid,))
            conn.execute("DELETE FROM devices WHERE user_id=?", (uid,))
            # 合奏/PK 里挂着的成员与房间一起清，别留下没房主的空房
            conn.execute("DELETE FROM jam_members WHERE uid=?", (uid,))
            conn.execute("DELETE FROM jam_rooms WHERE host_uid=?", (uid,))
            conn.execute("DELETE FROM pk_rooms WHERE host_uid=? OR guest_uid=?", (uid, uid))
            conn.execute("DELETE FROM users WHERE id=?", (uid,))

    def list_users(self):
        return self._conn().execute(
            "SELECT id, username, phone, note, status, internal, count, rev, created_at, last_seen FROM users ORDER BY id"
        ).fetchall()

    # --- devices（在线状态 / 版本分布） ---------------------------------

    def note_device(self, uid: int, device_id: str, app_version: str = "",
                    version_code: int = 0, ip: str = "") -> None:
        """记录一台设备的心跳与版本。

        每个签名请求都会调到这里，所以必须在 SQL 里就地节流：同一台设备
        30 秒内只落一次盘，否则连击时每秒都在写库。
        """
        device_id = (device_id or "").strip()[:64]
        if not device_id:
            return
        now = int(time.time())
        conn = self._conn()
        conn.execute(
            "INSERT INTO devices(user_id, device_id, app_version, version_code, ip,"
            " first_seen, last_seen) VALUES(?,?,?,?,?,?,?)"
            " ON CONFLICT(user_id, device_id) DO UPDATE SET"
            "  last_seen=excluded.last_seen,"
            "  ip=excluded.ip,"
            "  app_version=CASE WHEN excluded.app_version<>'' THEN excluded.app_version"
            "                   ELSE devices.app_version END,"
            "  version_code=CASE WHEN excluded.version_code>0 THEN excluded.version_code"
            "                    ELSE devices.version_code END"
            " WHERE devices.last_seen < excluded.last_seen - 30",
            (uid, device_id, app_version[:24], int(version_code), ip[:64], now, now),
        )
        conn.commit()

    def ack_push(self, uid: int, device_id: str, at: int) -> None:
        """客户端收到推送后回执：记下它看到的是哪一轮（推送时间戳）。"""
        device_id = (device_id or "").strip()[:64]
        if not device_id or at <= 0:
            return
        self._conn().execute(
            "UPDATE devices SET push_ack=? WHERE user_id=? AND device_id=? AND push_ack<?",
            (int(at), uid, device_id, int(at)),
        )
        self._conn().commit()

    def push_stats(self, at: int, target_code: int) -> dict:
        """一轮推送的覆盖情况：收到回执的设备、需要升级的设备、已经升上去的设备。"""
        row = self._conn().execute(
            "SELECT COUNT(*) total,"
            " COALESCE(SUM(CASE WHEN push_ack>=? THEN 1 ELSE 0 END),0) acked,"
            " COALESCE(SUM(CASE WHEN version_code>0 AND version_code<? THEN 1 ELSE 0 END),0) pending,"
            " COALESCE(SUM(CASE WHEN version_code>=? AND version_code>0 THEN 1 ELSE 0 END),0) upgraded"
            " FROM devices", (int(at), int(target_code), int(target_code))
        ).fetchone()
        return {"total": int(row["total"]), "acked": int(row["acked"]),
                "pending": int(row["pending"]), "upgraded": int(row["upgraded"])}

    def devices_for_user(self, uid: int):
        return self._conn().execute(
            "SELECT * FROM devices WHERE user_id=? ORDER BY last_seen DESC", (uid,)
        ).fetchall()

    def online_users(self, window: int = 300) -> set:
        cut = int(time.time()) - window
        rows = self._conn().execute(
            "SELECT DISTINCT user_id AS uid FROM devices WHERE last_seen>=?"
            " UNION SELECT id AS uid FROM users WHERE last_seen>=?", (cut, cut)
        ).fetchall()
        return {int(r["uid"]) for r in rows}

    def online_devices(self, window: int = 300) -> int:
        cut = int(time.time()) - window
        row = self._conn().execute(
            "SELECT COUNT(*) c FROM devices WHERE last_seen>=?", (cut,)
        ).fetchone()
        return int(row["c"])

    def version_share(self) -> list:
        """在线设备（7 天内）的版本分布，给后台看升级覆盖率。"""
        cut = int(time.time()) - 7 * 86400
        rows = self._conn().execute(
            "SELECT app_version, version_code, COUNT(*) c FROM devices"
            " WHERE last_seen>=? GROUP BY app_version, version_code ORDER BY c DESC", (cut,)
        ).fetchall()
        return [dict(r) for r in rows]

    # --- 统计 ----------------------------------------------------------

    def taps_since(self, since: int, uid: int | None = None) -> int:
        sql = "SELECT COALESCE(SUM(delta),0) s FROM ops WHERE created_at>=?"
        args = [since]
        if uid is not None:
            sql += " AND user_id=?"
            args.append(uid)
        return int(self._conn().execute(sql, args).fetchone()["s"])

    def taps_today(self) -> int:
        return self.taps_since(local_midnight())

    def taps_series(self, days: int = 14) -> list:
        """按本地日期分桶的近 N 天敲击量，缺的日期补 0。"""
        today = local_midnight()
        cut = today - (days - 1) * 86400
        rows = self._conn().execute(
            "SELECT date(created_at,'unixepoch','localtime') d, SUM(delta) s"
            " FROM ops WHERE created_at>=? GROUP BY d", (cut,)
        ).fetchall()
        got = {r["d"]: int(r["s"]) for r in rows}
        out = []
        for i in range(days):
            ts = cut + i * 86400
            key = time.strftime("%Y-%m-%d", time.localtime(ts))
            out.append({"date": key, "taps": got.get(key, 0)})
        return out

    def user_taps_series(self, uid: int, days: int = 14) -> list:
        today = local_midnight()
        cut = today - (days - 1) * 86400
        rows = self._conn().execute(
            "SELECT date(created_at,'unixepoch','localtime') d, SUM(delta) s"
            " FROM ops WHERE user_id=? AND created_at>=? GROUP BY d", (uid, cut)
        ).fetchall()
        got = {r["d"]: int(r["s"]) for r in rows}
        out = []
        for i in range(days):
            ts = cut + i * 86400
            key = time.strftime("%Y-%m-%d", time.localtime(ts))
            out.append({"date": key, "taps": got.get(key, 0)})
        return out

    def user_hourly(self, uid: int, hours: int = 24) -> list:
        """最近 N 小时逐小时敲击量（看作息用）。"""
        now = int(time.time())
        start = now - (hours - 1) * 3600
        base = now - now % 3600
        rows = self._conn().execute(
            "SELECT (created_at/3600)*3600 h, SUM(delta) s FROM ops"
            " WHERE user_id=? AND created_at>=? GROUP BY h", (uid, start)
        ).fetchall()
        got = {int(r["h"]): int(r["s"]) for r in rows}
        return [{"hour": base - (hours - 1 - i) * 3600,
                 "taps": got.get(base - (hours - 1 - i) * 3600, 0)} for i in range(hours)]

    def admin_users(self) -> list:
        """后台用户列表：一次算齐每人今日/本周敲击、设备数、最新版本。"""
        conn = self._conn()
        today = local_midnight()
        users = conn.execute(
            "SELECT id, username, phone, note, status, internal, count, rev, created_at, "
            "last_seen, user_no, cheat_count, banned_until"
            " FROM users ORDER BY id"
        ).fetchall()
        today_rows = conn.execute(
            "SELECT user_id, SUM(delta) s FROM ops WHERE created_at>=? GROUP BY user_id",
            (today,)
        ).fetchall()
        week_rows = conn.execute(
            "SELECT user_id, SUM(delta) s FROM ops WHERE created_at>=? GROUP BY user_id",
            (today - 6 * 86400,)
        ).fetchall()
        dev_rows = conn.execute(
            "SELECT user_id, COUNT(*) c, MAX(last_seen) last,"
            " MAX(app_version) app_version, MAX(version_code) version_code"
            " FROM devices GROUP BY user_id"
        ).fetchall()
        today_map = {int(r["user_id"]): int(r["s"]) for r in today_rows}
        week_map = {int(r["user_id"]): int(r["s"]) for r in week_rows}
        dev_map = {int(r["user_id"]): dict(r) for r in dev_rows}
        # 金币余额：后台列表与「加减功德」弹窗都要显示，避免两边各算一次算不齐
        wallet_rows = conn.execute(
            "SELECT user_id, taps, spent, bonus FROM shop_wallets").fetchall()
        coin_map = {
            int(r["user_id"]): int(r["taps"]) // 100 - int(r["spent"]) + int(r["bonus"])
            for r in wallet_rows
        }
        out = []
        for u in users:
            d = dict(u)
            uid = int(u["id"])
            d["today"] = today_map.get(uid, 0)
            d["week"] = week_map.get(uid, 0)
            d["coins"] = coin_map.get(uid, 0)
            dev = dev_map.get(uid) or {}
            d["devices"] = int(dev.get("c") or 0)
            d["device_last"] = int(dev.get("last") or 0)
            d["app_version"] = dev.get("app_version") or ""
            d["version_code"] = int(dev.get("version_code") or 0)
            out.append(d)
        return out

    def sessions_for_user(self, uid: int):
        return self._conn().execute(
            "SELECT sid, created_at, expires_at, revoked, ip, ua, device_id, renewed_at"
            " FROM sessions WHERE user_id=? ORDER BY created_at DESC LIMIT 20", (uid,)
        ).fetchall()

    # --- kv（推送状态等小配置） ----------------------------------------

    def kv_get(self, key: str):
        row = self._conn().execute("SELECT v FROM kv WHERE k=?", (key,)).fetchone()
        if row is None:
            return None
        try:
            return json.loads(row["v"])
        except Exception:
            return None

    def kv_set(self, key: str, value) -> None:
        self._conn().execute(
            "INSERT INTO kv(k, v, updated_at) VALUES(?,?,?)"
            " ON CONFLICT(k) DO UPDATE SET v=excluded.v, updated_at=excluded.updated_at",
            (key, json.dumps(value, ensure_ascii=False), int(time.time())),
        )
        self._conn().commit()

    def kv_del(self, key: str) -> None:
        self._conn().execute("DELETE FROM kv WHERE k=?", (key,))
        self._conn().commit()

    # --- otp -----------------------------------------------------------

    @staticmethod
    def _hash_code(code: str, salt: str) -> str:
        return hashlib.pbkdf2_hmac("sha256", code.encode(), salt.encode(), 120_000).hex()

    def issue_otp(self, uid: int, ttl_seconds: int = 300) -> str:
        code = f"{secrets.randbelow(1_000_000):06d}"
        salt = secrets.token_hex(16)
        now = int(time.time())
        conn = self._conn()
        conn.execute("UPDATE otps SET used=1 WHERE user_id=? AND used=0", (uid,))
        conn.execute(
            "INSERT INTO otps(user_id, code_hash, salt, created_at, expires_at) VALUES(?,?,?,?,?)",
            (uid, self._hash_code(code, salt), salt, now, now + ttl_seconds),
        )
        conn.commit()
        return code

    def verify_otp(self, uid: int, code: str):
        """返回 (ok, reason)。失败也会累计 attempts，超过 5 次即作废。"""
        conn = self._conn()
        row = conn.execute(
            "SELECT * FROM otps WHERE user_id=? AND used=0 ORDER BY id DESC LIMIT 1", (uid,)
        ).fetchone()
        if row is None:
            return False, "no_otp"
        now = int(time.time())
        if int(row["expires_at"]) < now:
            conn.execute("UPDATE otps SET used=1 WHERE id=?", (row["id"],))
            conn.commit()
            return False, "expired"
        if int(row["attempts"]) >= 5:
            conn.execute("UPDATE otps SET used=1 WHERE id=?", (row["id"],))
            conn.commit()
            return False, "too_many_attempts"
        candidate = self._hash_code(code, row["salt"])
        if not hmac.compare_digest(candidate, row["code_hash"]):
            conn.execute("UPDATE otps SET attempts=attempts+1 WHERE id=?", (row["id"],))
            conn.commit()
            return False, "bad_code"
        conn.execute("UPDATE otps SET used=1 WHERE id=?", (row["id"],))
        conn.commit()
        return True, "ok"

    # --- sessions ------------------------------------------------------

    def create_session(self, uid: int, sid: str, ttl: int, ip: str, ua: str,
                       device_id: str = "") -> int:
        now = int(time.time())
        conn = self._conn()
        if device_id:
            # 同一台设备重复登录：把旧会话作废，免得会话表越堆越多
            conn.execute(
                "UPDATE sessions SET revoked=1 WHERE user_id=? AND device_id=? AND revoked=0",
                (uid, device_id),
            )
        conn.execute(
            "INSERT INTO sessions(sid, user_id, created_at, expires_at, ip, ua, device_id, renewed_at)"
            " VALUES(?,?,?,?,?,?,?,?)",
            (sid, uid, now, now + ttl, ip, ua[:120], device_id[:64], now),
        )
        # 只清理「已经吊销且放了 7 天」的僵尸会话。
        # 以前是「保留最近 8 条」，账号在多台设备 / 联调脚本上登几次，
        # 正在使用的那条就可能被挤出前 8 名直接删掉 —— 表现同样是「莫名其妙要重新登录」。
        conn.execute(
            "DELETE FROM sessions WHERE user_id=? AND revoked=1 AND created_at<?",
            (uid, now - 7 * 86400),
        )
        conn.commit()
        return now + ttl

    def renew_session(self, sid: str, uid: int, ttl: int, device_id: str = "",
                      grace: int = 0):
        """滑动续期。

        返回：新的 expires_at / "DEVICE_MISMATCH" / None（会话不存在、被撤销、过期太久）。
        grace > 0 时允许「已经过期但还在宽限期内」的会话复活 —— 这是长期免登录的关键：
        只要私钥还在同一台设备上，即使半年没开 APP 也能凭签名把令牌续上。
        """
        now = int(time.time())
        row = self._conn().execute(
            "SELECT revoked, expires_at, device_id FROM sessions WHERE sid=? AND user_id=?",
            (sid, uid),
        ).fetchone()
        if row is None or int(row["revoked"]) != 0:
            return None
        if int(row["expires_at"]) + int(grace) < now:
            return None
        stored = row["device_id"] or ""
        if stored and device_id and stored != device_id:
            return "DEVICE_MISMATCH"
        new_exp = now + ttl
        conn = self._conn()
        conn.execute("UPDATE sessions SET expires_at=?, renewed_at=? WHERE sid=?",
                     (new_exp, now, sid))
        # 顺手续上设备绑定：老会话没记过设备，第一次续期时补上
        if device_id and not stored:
            conn.execute("UPDATE sessions SET device_id=? WHERE sid=?", (device_id[:64], sid))
        conn.commit()
        return new_exp

    def session_valid(self, sid: str, uid: int) -> bool:
        row = self._conn().execute(
            "SELECT revoked, expires_at FROM sessions WHERE sid=? AND user_id=?", (sid, uid)
        ).fetchone()
        if row is None:
            return False
        return int(row["revoked"]) == 0 and int(row["expires_at"]) > int(time.time())

    def revoke_session(self, sid: str) -> None:
        self._conn().execute("UPDATE sessions SET revoked=1 WHERE sid=?", (sid,))
        self._conn().commit()

    def revoke_all_sessions(self, uid: int) -> None:
        self._conn().execute("UPDATE sessions SET revoked=1 WHERE user_id=?", (uid,))
        self._conn().commit()

    # --- 计数 ----------------------------------------------------------

    def apply_ops(self, uid: int, ops):
        """幂等应用一批增量。返回 (count, rev, accepted_new)。

        同一 op_id 重复到达只会计一次 —— 客户端断线重传、超时重试都安全。
        """
        conn = self._conn()
        now = int(time.time())
        with conn:  # 事务
            row = conn.execute("SELECT count, rev FROM users WHERE id=?", (uid,)).fetchone()
            count = int(row["count"])
            rev = int(row["rev"])
            accepted = 0
            for op in ops:
                cur = conn.execute(
                    "INSERT OR IGNORE INTO ops(user_id, op_id, delta, client_ts, created_at)"
                    " VALUES(?,?,?,?,?)",
                    (uid, op["id"], int(op["delta"]), int(op.get("ts") or now), now),
                )
                if cur.rowcount:
                    count += int(op["delta"])
                    rev += 1
                    accepted += 1
            conn.execute("UPDATE users SET count=?, rev=?, last_seen=? WHERE id=?",
                         (count, rev, now, uid))
            # 2.0.0：每敲一下累计 1 功德点，100 点兑 1 金币（归零不影响）。
            # ⚠️ 必须写在这个事务块里：python sqlite3 对 INSERT 会隐式开事务，
            # 放到块外又不 commit 的话，这个连接会一直占着写锁，
            # 别的线程写库要干等 busy_timeout（实测后台发布会卡 8 秒）。
            if accepted:
                conn.execute(
                    "INSERT INTO shop_wallets(user_id,taps,spent,equipped_json,created_at) "
                    "VALUES(?,?,0,'{}',?) ON CONFLICT(user_id) DO UPDATE SET taps=taps+excluded.taps",
                    (int(uid), int(accepted), now))
        return count, rev, accepted

    def get_count(self, uid: int, touch: bool = True):
        row = self._conn().execute("SELECT count, rev FROM users WHERE id=?", (uid,)).fetchone()
        if touch:
            self.touch(uid)
        return int(row["count"]), int(row["rev"])

    def reset_count(self, uid: int, expected_rev: int):
        """乐观并发归零：rev 不匹配返回 None（调用方回 409 并给出服务端真值）。"""
        conn = self._conn()
        with conn:
            row = conn.execute("SELECT rev FROM users WHERE id=?", (uid,)).fetchone()
            if int(row["rev"]) != expected_rev:
                return None
            new_rev = expected_rev + 1
            conn.execute("UPDATE users SET count=0, rev=? WHERE id=?", (new_rev, uid))
        return 0, new_rev

    def prune(self, ops_days: int = 30, audit_days: int = 180,
              device_days: int = 7) -> None:
        now = int(time.time())
        conn = self._conn()
        with conn:
            conn.execute("DELETE FROM ops WHERE created_at < ?", (now - ops_days * 86400,))
            conn.execute("DELETE FROM otps WHERE expires_at < ?", (now - 86400,))
            conn.execute("DELETE FROM audit WHERE ts < ?", (now - audit_days * 86400,))
            # 设备记录只是「在线/版本分布」用的，7 天没露面就没意义了；
            # 会话和计数不受影响，人回来重新登录又是一条新记录。
            conn.execute("DELETE FROM devices WHERE last_seen < ?",
                         (now - device_days * 86400,))

    def drop_shadow_devices(self, uid: int, device_id: str, ip: str,
                            version_code: int) -> int:
        """升级后清掉同一台设备的旧身影。

        device_id 正常不会变，但重装、换签名、部分 ROM 恢复后 ANDROID_ID 会变，
        后台就会看到同一台手机挂着两个版本。升级首启时客户端会带
        `X-Muyu-Upgrade: 1`，这里把「同账号 + 同 IP + 版本更低 + 一天内还活着」
        的旧记录删掉——只在升级那一刻做，平时不猜。

        窗口给到一天（原先 10 分钟）：换签名必须卸载重装，装机 + 首次登录
        往往隔了几个小时，窗口太窄就漏掉了。
        """
        if not ip or version_code <= 0:
            return 0
        now = int(time.time())
        conn = self._conn()
        cur = conn.execute(
            "DELETE FROM devices WHERE user_id=? AND device_id<>? AND ip=?"
            " AND version_code<? AND last_seen>?",
            (int(uid), (device_id or "").strip()[:64], ip[:64], int(version_code),
             now - 86400))
        conn.commit()
        return int(cur.rowcount or 0)

    def purge_devices(self, uid: int, days: int = 1) -> int:
        """手工清掉某个账号下「N 天没露面」的设备记录。

        设备表只用来展示在线/版本分布，删了不影响会话与功德；真机还在用的话
        下一次心跳（30 秒内）会重新插一条回来，所以误删也不会把人踢下线。
        换签名 / 卸载重装会换出一个新的 device_id，旧的那条就靠这里收掉。
        """
        days = max(0, min(int(days), 365))
        cut = int(time.time()) - days * 86400
        conn = self._conn()
        cur = conn.execute("DELETE FROM devices WHERE user_id=? AND last_seen<?",
                           (int(uid), cut))
        conn.commit()
        return int(cur.rowcount or 0)

    # ---- 意见反馈 ----
    def feedback_count_since(self, seconds: int) -> int:
        row = self._conn().execute(
            "SELECT COUNT(*) AS n FROM feedback WHERE created_at>=?",
            (int(time.time()) - max(1, int(seconds)),)).fetchone()
        return int(row["n"])

    def add_feedback(self, uid: int, username: str, text: str, images: str = "",
                     videos: str = "", ip: str = "", app_ver: str = "") -> int:
        conn = self._conn()
        cur = conn.execute(
            "INSERT INTO feedback(user_id, username, text, images, videos, "
            "created_at, ip, app_ver) VALUES(?,?,?,?,?,?,?,?)",
            (int(uid), str(username)[:32], str(text), str(images), str(videos),
             int(time.time()), str(ip)[:64], str(app_ver)[:32]))
        conn.commit()
        return int(cur.lastrowid)

    def conn_delete_feedback(self, fid: int) -> None:
        conn = self._conn()
        conn.execute("DELETE FROM feedback WHERE id=?", (int(fid),))
        conn.commit()

    def list_feedback(self, limit: int = 50) -> list:
        return self._conn().execute(
            "SELECT * FROM feedback ORDER BY id DESC LIMIT ?", (int(limit),)).fetchall()

    def get_feedback(self, fid: int):
        return self._conn().execute(
            "SELECT * FROM feedback WHERE id=?", (int(fid),)).fetchone()

    def set_feedback_status(self, fid: int, status: str) -> bool:
        conn = self._conn()
        cur = conn.execute("UPDATE feedback SET status=? WHERE id=?",
                           (str(status), int(fid)))
        conn.commit()
        return cur.rowcount > 0

    def audit(self, event: str, username: str = "", ip: str = "", detail: str = "") -> None:
        try:
            self._conn().execute(
                "INSERT INTO audit(ts, event, username, ip, detail) VALUES(?,?,?,?,?)",
                (int(time.time()), event, username[:64], ip[:64], detail[:400]),
            )
            self._conn().commit()
        except Exception:
            pass

    def recent_audit(self, limit: int = 50):
        return self._conn().execute(
            "SELECT ts, event, username, ip, detail FROM audit ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()

    # --- 手机端后台令牌（2.4.0）-------------------------------------------
    # 令牌本身是 32 字节随机串，库里只留 sha256；查询全部走占位符。

    def admin_token_create(self, token_hash: str, user: str, pwdv: int,
                           device: str, ip: str, ttl: int) -> int:
        now = int(time.time())
        expires = now + int(ttl)
        conn = self._conn()
        conn.execute("BEGIN IMMEDIATE")
        try:
            # 顺手清掉过期超过 7 天的，表不会无限长
            conn.execute("DELETE FROM admin_tokens WHERE expires_at < ?", (now - 7 * 86400,))
            conn.execute(
                "INSERT INTO admin_tokens(token_hash, user, pwdv, device, ip, created_at,"
                " expires_at, last_seen, revoked) VALUES(?,?,?,?,?,?,?,?,0)",
                (token_hash, user[:64], int(pwdv), device[:80], ip[:64], now, expires, now),
            )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        return expires

    def admin_token_get(self, token_hash: str):
        return self._conn().execute(
            "SELECT token_hash, user, pwdv, device, ip, created_at, expires_at,"
            " last_seen, revoked FROM admin_tokens WHERE token_hash=?",
            (token_hash,),
        ).fetchone()

    def admin_token_touch(self, token_hash: str) -> None:
        try:
            self._conn().execute("UPDATE admin_tokens SET last_seen=? WHERE token_hash=?",
                                 (int(time.time()), token_hash))
            self._conn().commit()
        except Exception:
            pass

    def admin_token_revoke(self, token_hash: str) -> int:
        conn = self._conn()
        cur = conn.execute("UPDATE admin_tokens SET revoked=1 WHERE token_hash=? AND revoked=0",
                           (token_hash,))
        conn.commit()
        return int(cur.rowcount or 0)

    def admin_token_revoke_all(self) -> int:
        conn = self._conn()
        cur = conn.execute("UPDATE admin_tokens SET revoked=1 WHERE revoked=0")
        conn.commit()
        return int(cur.rowcount or 0)

    def admin_token_revoke_prefix(self, prefix: str) -> int:
        """按 token_hash 前缀吊销（列表里只展示前 16 位，够用且不暴露整串哈希）。"""
        p = (prefix or "").strip().lower()
        if not p or len(p) < 8 or any(c not in "0123456789abcdef" for c in p):
            return 0
        conn = self._conn()
        cur = conn.execute(
            "UPDATE admin_tokens SET revoked=1 WHERE revoked=0 AND substr(token_hash,1,?) = ?",
            (len(p), p))
        conn.commit()
        return int(cur.rowcount or 0)

    def admin_tokens_list(self, limit: int = 30):
        return self._conn().execute(
            "SELECT token_hash, user, device, ip, created_at, expires_at, last_seen, revoked"
            " FROM admin_tokens ORDER BY created_at DESC LIMIT ?", (int(limit),)
        ).fetchall()
