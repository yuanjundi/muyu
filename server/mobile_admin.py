#!/usr/bin/env python3
"""电子木鱼 · 手机端管理后台（/mapi/*）

为什么要单独一条接口线
----------------------
Web 后台只在管理端口（unix socket / 127.0.0.1）裸露，公网 28443 一律 404，
所以手机 App 根本连不上。这里给手机端开一条**只用令牌**的 JSON 接口，
业务逻辑一律复用 admin_web 里已有的 handler，只是把鉴权换成 Bearer Token，
不复制第二套实现 —— 两边功能不会跑偏。

鉴权模型
--------
* `POST /mapi/login` 用后台账号密码换令牌（与 Web 后台同一份密码文件，PBKDF2）。
* 令牌 = 32 字节随机串，库里只存 `sha256(令牌)`，有效期 **30 天**。
* 令牌行带 `pwdv`：后台密码一改，所有旧令牌立刻失效（不用逐个吊销）。
* 每个请求要求 `X-Muyu-Client: admin-android/<ver>` + 签名三件套：
      X-Muyu-Ts / X-Muyu-Nonce / X-Muyu-Sign
      sign = HMAC-SHA256(令牌, "方法\\n路径?查询\\n时间戳\\n随机数\\nbody_sha256")
  - 时间戳允许 ±300 秒（手机时钟会漂）
  - 同一个 nonce 只用一次（重放直接 409）
  这样即使有人抓到一串明文请求，也没法改路径、换参数或用 Python 脚本批量刷。

防护
----
* 每 IP 120 次/分钟（令牌接口）与 10 次/10 分钟（登录），超了 429。
* 连续 5 次密码错锁 15 分钟，按 IP 和账号名两边分别计数（防「撞库」）。
* 账号比较走常量时间；失败统一回同一句「账号或密码不正确」，不暴露账号是否存在。
* 脚本 / 爬虫：没有 App 端的 `X-Muyu-Client` 头一律 403；UA 明显是 python/curl 也拒。
* 所有 SQL 走参数化；本文件里没有任何字符串拼 SQL。
* 全程审计：登录、失败、吊销、改密都进 audit 表。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import threading
import time

import admin_web
import feedback

TOKEN_TTL = 30 * 86400          # 令牌有效期：30 天
SIG_WINDOW = 300                # 允许的时钟偏差（秒）
LOGIN_MAX_FAILS = 5
LOGIN_LOCK_SEC = 15 * 60
CLIENT_PREFIX = "admin-android/"
MAX_BODY = 4 * 1024             # 除发布 APK 外的请求体上限
_DEVICE_RE = None


class _Window:
    """固定窗口限流（小、无依赖；和 muyu_server.FixedWindow 同语义）。"""

    def __init__(self, limit: int, window: int):
        self.limit = limit
        self.window = window
        self._data: dict[str, tuple[int, int]] = {}
        self._lock = threading.Lock()

    def allow(self, key: str) -> bool:
        now = int(time.time())
        slot = now // self.window
        with self._lock:
            stored, count = self._data.get(key, (slot, 0))
            if stored != slot:
                stored, count = slot, 0
            count += 1
            self._data[key] = (stored, count)
            if len(self._data) > 8000:
                self._data = {k: v for k, v in self._data.items() if v[0] >= slot - 1}
            return count <= self.limit


_api_window = _Window(180, 60)        # 普通令牌接口：180 次/分钟/IP
_login_window = _Window(10, 600)      # 登录：10 次/10 分钟/IP

_fail_lock = threading.Lock()
_fail_data: dict[str, list] = {}      # key -> [失败次数, 解锁时间]

_nonce_lock = threading.Lock()
_nonces: dict[str, dict[str, int]] = {}


# --------------------------------------------------------------------------
# 小工具
# --------------------------------------------------------------------------

def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _bearer(h) -> str:
    raw = (h.headers.get("Authorization") or "").strip()
    if raw.lower().startswith("bearer "):
        return raw[7:].strip()
    return (h.headers.get("X-Muyu-Token") or "").strip()


def _client_guard(h) -> None:
    """只认手机端 App：没有这个头就当脚本/爬虫处理。"""
    client = (h.headers.get("X-Muyu-Client") or "").strip()
    if not client.startswith(CLIENT_PREFIX):
        raise admin_web.AdminError(403, "FORBIDDEN", "请使用木鱼管理 App 访问")
    ua = (h.headers.get("User-Agent") or "")
    if admin_web._BAD_UA.search(ua):
        # UA 自称 python-requests/curl 的，即使带了头也不给过
        raise admin_web.AdminError(403, "FORBIDDEN", "拒绝访问")


def _locked(key: str) -> int:
    now = time.time()
    with _fail_lock:
        item = _fail_data.get(key)
        if not item:
            return 0
        if item[1] > now:
            return int(item[1] - now)
        _fail_data.pop(key, None)
        return 0


def _note_fail(*keys: str) -> None:
    with _fail_lock:
        for key in keys:
            item = _fail_data.setdefault(key, [0, 0.0])
            item[0] += 1
            if item[0] >= LOGIN_MAX_FAILS:
                item[1] = time.time() + LOGIN_LOCK_SEC


def _clear_fail(*keys: str) -> None:
    with _fail_lock:
        for key in keys:
            _fail_data.pop(key, None)


def _nonce_once(token_hash: str, nonce: str) -> bool:
    """同一个令牌下 nonce 只能用一次；600 秒后自然过期。"""
    now = int(time.time())
    if len(nonce) < 8 or len(nonce) > 64:
        return False
    with _nonce_lock:
        bucket = _nonces.setdefault(token_hash[:16], {})
        if len(bucket) > 600:
            cut = now - SIG_WINDOW * 2
            _nonces[token_hash[:16]] = {k: v for k, v in bucket.items() if v >= cut}
            bucket = _nonces[token_hash[:16]]
        if nonce in bucket and now - bucket[nonce] < SIG_WINDOW * 2:
            return False
        bucket[nonce] = now
        return True


def _json_body(h, body: bytes) -> dict:
    if len(body) > MAX_BODY:
        raise admin_web.AdminError(413, "TOO_LARGE", "请求体过大")
    return admin_web._json_body(h, body)


def _sign(h, token: str) -> str:
    msg = "%s\n%s\n%s\n%s\n%s" % (
        h.command, h.path, h.headers.get("X-Muyu-Ts"),
        h.headers.get("X-Muyu-Nonce"), getattr(h, "body_sha256", ""))
    return hmac.new(token.encode(), msg.encode(), hashlib.sha256).hexdigest()


# --------------------------------------------------------------------------
# 令牌校验（admin_web._authorize 在 mobile 模式下调这里）
# --------------------------------------------------------------------------

def require_token(h) -> None:
    app = h.app
    ip = h._client_ip()
    if getattr(h, "_mobile_ok", False):
        return          # 同一次请求里被调用多次（例如改密码内部又走 _authorize）
    # 先确认是木鱼管理 App：非 App 请求一律 403，不给它探测服务端状态的机会。
    _client_guard(h)
    # 初始化之前手机端一律不可用：没有账号密码，任何令牌都不可能有效。
    # 给专门的错误码，App 据此提示"请先在电脑网页后台完成初始化"。
    if admin_web.setup_needed(app):
        raise admin_web.AdminError(409, "SETUP_REQUIRED",
                                   "服务端尚未初始化，请先用电脑打开网页后台完成设置")
    if not _api_window.allow("ip:" + ip):
        raise admin_web.AdminError(429, "RATE_LIMITED", "请求过于频繁，请稍后再试")

    token = _bearer(h)
    if not token or len(token) < 20:
        raise admin_web.AdminError(401, "ADMIN_UNAUTHORIZED", "请先登录")
    th = _hash(token)
    row = app.store.admin_token_get(th)
    if row is None:
        raise admin_web.AdminError(401, "ADMIN_UNAUTHORIZED", "登录状态无效，请重新登录")
    if int(row["revoked"]):
        raise admin_web.AdminError(401, "TOKEN_REVOKED", "该登录已被注销，请重新登录")
    now = int(time.time())
    if int(row["expires_at"]) <= now:
        raise admin_web.AdminError(401, "TOKEN_EXPIRED", "登录已过期（30 天），请重新登录")
    meta = admin_web._read_meta(app) or {"pwdv": 1}
    if int(row["pwdv"]) != int(meta.get("pwdv", 1)):
        raise admin_web.AdminError(401, "TOKEN_STALE", "后台账号密码已变更，请重新登录")

    ts_raw = (h.headers.get("X-Muyu-Ts") or "").strip()
    nonce = (h.headers.get("X-Muyu-Nonce") or "").strip()
    sign = (h.headers.get("X-Muyu-Sign") or "").strip().lower()
    if not ts_raw or not nonce or not sign:
        raise admin_web.AdminError(401, "BAD_SIGNATURE", "缺少请求签名")
    try:
        ts = int(ts_raw)
    except ValueError:
        raise admin_web.AdminError(401, "BAD_SIGNATURE", "请求签名格式不正确")
    if abs(now - ts) > SIG_WINDOW:
        raise admin_web.AdminError(401, "SIGN_EXPIRED", "设备时间偏差过大，请校准系统时间")
    expect = _sign(h, token)
    if not hmac.compare_digest(expect, sign):
        raise admin_web.AdminError(403, "BAD_SIGNATURE", "请求签名不匹配")
    if not _nonce_once(th, nonce):
        raise admin_web.AdminError(409, "REPLAY", "重复的请求标识")

    app.store.admin_token_touch(th)
    h.admin_token_hash = th
    h.admin_token_row = row
    h._mobile_ok = True


# --------------------------------------------------------------------------
# 包装现有 handler：打上 mobile 标记，鉴权走 token
# --------------------------------------------------------------------------

def wrap(fn):
    def inner(h, body: bytes) -> None:
        h.mobile = True
        return fn(h, body)
    inner.__name__ = getattr(fn, "__name__", "mobile_view")
    return inner


# --------------------------------------------------------------------------
# 认证接口
# --------------------------------------------------------------------------

def login(h, body: bytes) -> None:
    app = h.app
    ip = h._client_ip()
    # 先确认是木鱼管理 App（非 App 一律 403，不暴露服务端状态）
    _client_guard(h)
    # 再判断是否已初始化：手机端禁止初始化，也接受不了登录。
    if admin_web.setup_needed(app):
        raise admin_web.AdminError(409, "SETUP_REQUIRED",
                                   "服务端尚未初始化，请先用电脑打开网页后台完成设置")
    if not _login_window.allow("ip:" + ip):
        raise admin_web.AdminError(429, "RATE_LIMITED", "尝试次数过多，请 10 分钟后再试")
    left = _locked("ip:" + ip)
    if left > 0:
        raise admin_web.AdminError(429, "LOCKED",
                                   "连续登录失败，请 %d 分钟后再试" % (left // 60 + 1))
    data = _json_body(h, body)
    username = str(data.get("username") or "").strip()
    password = str(data.get("password") or "")
    device = str(data.get("device") or "").strip()[:80]
    if not username or not password:
        raise admin_web.AdminError(400, "BAD_REQUEST", "请输入账号和密码")
    if len(username) > 64 or len(password) > 200:
        raise admin_web.AdminError(400, "BAD_REQUEST", "账号或密码过长")
    left = _locked("u:" + username.lower())
    if left > 0:
        raise admin_web.AdminError(429, "LOCKED",
                                   "该账号连续登录失败，请 %d 分钟后再试" % (left // 60 + 1))
    if not admin_web.check_credentials(app, username, password):
        _note_fail("ip:" + ip, "u:" + username.lower())
        app.store.audit("admin_login_fail", username[:32], ip, "mobile bad credentials")
        time.sleep(0.4)
        raise admin_web.AdminError(401, "BAD_CREDENTIALS", "账号或密码不正确")
    _clear_fail("ip:" + ip, "u:" + username.lower())

    token = secrets.token_urlsafe(32)
    meta = admin_web._read_meta(app) or {}
    pwdv = int(meta.get("pwdv", 1))
    expires = app.store.admin_token_create(_hash(token), admin_web.current_user(app),
                                          pwdv, device, ip, TOKEN_TTL)
    if not device:
        app.store.audit("admin_login", username[:32], ip, "mobile (no device name)")
    else:
        app.store.audit("admin_login", username[:32], ip, "mobile " + device)
    h._send_json(200, {
        "ok": True,
        "user": admin_web.current_user(app),
        "token": token,
        "expiresAt": expires,
        "ttlSeconds": TOKEN_TTL,
        "serverTime": int(time.time()),
        "server": admin_web._public_url(app),
    })


def logout(h, body: bytes) -> None:
    h.mobile = True
    require_token(h)
    n = h.app.store.admin_token_revoke(getattr(h, "admin_token_hash", ""))
    h.app.store.audit("admin_logout", admin_web.current_user(h.app), h._client_ip(),
                      "mobile revoked=%d" % n)
    h._ok(revoked=n)


def session(h, body: bytes) -> None:
    h.mobile = True
    require_token(h)
    row = getattr(h, "admin_token_row", None)
    now = int(time.time())
    h._ok(user=admin_web.current_user(h.app),
          device=(row["device"] if row else ""),
          createdAt=int(row["created_at"]) if row else now,
          expiresAt=int(row["expires_at"]) if row else now,
          serverTime=now)


def tokens_list(h, body: bytes) -> None:
    h.mobile = True
    require_token(h)
    now = int(time.time())
    out = []
    for r in h.app.store.admin_tokens_list(40):
        token_hash = str(r["token_hash"])
        out.append({
            "id": token_hash[:16],
            "device": r["device"],
            "ip": r["ip"],
            "createdAt": int(r["created_at"]),
            "expiresAt": int(r["expires_at"]),
            "lastSeen": int(r["last_seen"]),
            "revoked": bool(r["revoked"]),
            "expired": int(r["expires_at"]) <= now,
            "current": token_hash == getattr(h, "admin_token_hash", ""),
        })
    h._ok(tokens=out, serverTime=now)


def tokens_revoke(h, body: bytes) -> None:
    h.mobile = True
    require_token(h)
    data = _json_body(h, body)
    target = str(data.get("id") or "").strip().lower()
    if not target or len(target) < 8 or any(c not in "0123456789abcdef" for c in target):
        raise admin_web.AdminError(400, "BAD_REQUEST", "令牌标识不正确")
    if target == getattr(h, "admin_token_hash", "")[:len(target)]:
        # 吊销自己 = 退出登录，允许
        pass
    n = h.app.store.admin_token_revoke_prefix(target)
    h.app.store.audit("admin_token_revoke", admin_web.current_user(h.app), h._client_ip(),
                      "id=%s n=%d" % (target[:16], n))
    h._ok(revoked=n)


def password(h, body: bytes) -> None:
    """改账号/改密码：走 Web 后台同一套逻辑，改完把手机端所有令牌一起吊销。"""
    h.mobile = True
    admin_web.api_password(h, body)
    n = h.app.store.admin_token_revoke_all()
    h.app.store.audit("admin_tokens_revoke_all", admin_web.current_user(h.app),
                      h._client_ip(), "after password change n=%d" % n)


# --------------------------------------------------------------------------
# 管理 App 自更新（不需要令牌：登录页也要能升级）
# --------------------------------------------------------------------------

def special_login_list(h, body: bytes) -> None:
    """特殊测试号 + 当前 MFA 码（只在管理端可见）。

    MFA 码不是配置里的明文，而是 `HMAC(state/secret.key, "special-mfa:<号>")`
    派生的固定 6 位；这里现算给管理端看，方便联调时不用去翻服务器。
    鉴权沿用 Bearer 令牌 + 请求签名，和其余 /mapi 业务接口一致。
    """
    require_token(h)
    app = h.app
    import auth_pwd
    items = []
    for phone in auth_pwd._special_phones(app):
        row = app.store.user_by_phone(phone)
        items.append({
            "phone": phone,
            "mfa": auth_pwd._special_mfa(app, phone),
            "username": (row["username"] if row is not None else ""),
            "hasPassword": bool(app.store.pwd_hash(int(row["id"]))) if row is not None else False,
        })
    app.store.audit("special_mfa_view", "admin", h._client_ip(), "n=%d" % len(items))
    h._ok(items=items)


def app_latest(h, body: bytes) -> None:
    """返回管理 App 的最新版本信息。只要 App 专用的 X-Muyu-Client 头，不验令牌。"""
    _client_guard(h)
    meta = admin_web.read_admin_release(h.app)
    if not meta or int(meta.get("versionCode") or 0) <= 0:
        raise admin_web.AdminError(404, "NO_RELEASE", "还没有发布过管理端安装包")
    h._ok(**meta)


def app_download(h, body: bytes) -> None:
    _client_guard(h)
    path = admin_web.admin_apk_path(h.app)
    if not os.path.isfile(path):
        raise admin_web.AdminError(404, "NO_RELEASE", "安装包不存在")
    h._send_file(path, "application/vnd.android.package-archive",
                 admin_web.ADMIN_APP_APK)


# --------------------------------------------------------------------------
# 路由表：muyu_server 直接并进 ROUTES
# --------------------------------------------------------------------------

MOBILE_API = {
    ("POST", "login"): login,
    ("POST", "logout"): logout,
    ("GET", "session"): session,
    ("GET", "tokens"): tokens_list,
    ("POST", "tokens/revoke"): tokens_revoke,
    ("POST", "password"): password,

    # ---- 特殊测试号 + MFA 码（联调查看用，需后台令牌）----
    ("GET", "special"): special_login_list,
    ("GET", "pool"): wrap(admin_web.api_pool),

    # ---- 部署设置：登录方式 + 短信 AK（与电脑后台同一个实现）----
    ("GET", "settings"): wrap(admin_web.api_settings),
    ("POST", "settings"): wrap(admin_web.api_settings),
    ("POST", "settings/test-sms"): wrap(admin_web.api_settings_test_sms),

    # ---- 客户端安装包：状态 + 直接下载（通用 / 编译版）----
    ("GET", "client/info"): wrap(admin_web.api_client_info),
    ("GET", "client/download"): wrap(admin_web.api_client_download),
    ("GET", "client/admin-apk"): wrap(admin_web.api_client_admin_apk),

    # ---- 用户意见反馈（复用 feedback.py 的后台实现）----
    ("GET", "feedback/list"): wrap(feedback.admin_list),
    ("GET", "feedback/detail"): wrap(feedback.admin_detail),
    ("GET", "feedback/file"): wrap(feedback.admin_file),
    ("POST", "feedback/status"): wrap(feedback.admin_status),

    # ---- 管理 App 自己的版本检查（登录前也要能用，所以只要 App 头、不要令牌）----
    ("GET", "app/latest"): app_latest,
    ("GET", "app/download"): app_download,

    # ---- 以下全部复用 Web 后台的业务实现 ----
    ("GET", "summary"): wrap(admin_web.api_summary),
    ("GET", "security"): wrap(admin_web.api_security),
    ("GET", "users"): wrap(admin_web.api_users),
    ("GET", "user/detail"): wrap(admin_web.api_user_detail),
    ("POST", "user/create"): wrap(admin_web.api_user_create),
    ("POST", "user/bind"): wrap(admin_web.api_user_bind),
    ("POST", "user/otp"): wrap(admin_web.api_user_otp),
    ("POST", "user/reset"): wrap(admin_web.api_user_reset),
    ("POST", "user/status"): wrap(admin_web.api_user_status),
    ("POST", "user/delete"): wrap(admin_web.api_user_delete),
    ("POST", "user/internal"): wrap(admin_web.api_user_internal),
    ("POST", "user/adjust"): wrap(admin_web.api_user_adjust),
    ("POST", "user/coins"): wrap(admin_web.api_user_coins),
    ("POST", "user/devices/purge"): wrap(admin_web.api_user_devices_purge),
    ("GET", "audit"): wrap(admin_web.api_audit),
    ("GET", "pk/rooms"): wrap(admin_web.api_pk_rooms),
    ("GET", "pk/room"): wrap(admin_web.api_pk_room_detail),
    ("POST", "pk/room/close"): wrap(admin_web.api_pk_room_close),
    ("GET", "jam/rooms"): wrap(admin_web.api_jam_rooms),
    ("POST", "jam/room/close"): wrap(admin_web.api_jam_room_close),
    ("POST", "publish"): wrap(admin_web.api_publish),
    ("POST", "push"): wrap(admin_web.api_push),
}
