#!/usr/bin/env python3
"""电子木鱼 · Web 后台管理

和 APP 接口跑在同一个 HTTPS 端口上（默认 https://<域名>:28443/admin），
不额外开端口、不额外配 nginx，证书也复用同一张，省掉一整圈防火墙与 SNI 的麻烦。

权限模型
--------
* 账号 + 密码登录（1.13.0）：PBKDF2-HMAC-SHA256 存 `state/admin.json`（600）。
* 登录后下发 HMAC 签名 cookie（HttpOnly + Secure + SameSite=Strict，12 小时）。
* 所有写操作额外要求 `X-Muyu-Admin: 1` 头 —— 跨站表单带不上自定义头，等于 CSRF 防护。
* 登录失败按 IP 限流（10 次 / 10 分钟）+ 连续 5 次错锁 15 分钟。
* 只允许浏览器 UA 访问（拦 python-requests / curl / scrapy 这类脚本爬虫）。
* **后台只在管理端口（unix socket / 127.0.0.1:28444）提供**：公网 28443 一律 404，
  所以必须先登录飞牛后台（网关校验通过后才会把请求转发到 app.sock）才能打开木鱼后台。
* 所有 SQL 走参数化（sqlite3 占位符），用户输入只作为参数、绝不上拼接。

能做的事
--------
* 概览：账号数、在线人数（5 / 30 分钟）、今日与累计敲击、14 天曲线、版本分布。
* 用户：新建账号（生成独立密钥对 + 一次性验证码）、发验证码、归零、停用/启用、看设备与敲击明细。
* 发布：浏览器上传 APK，自动算 SHA-256 写 version.json。
* 推送：把新版本推给所有客户端（可勾「强制更新」），客户端 5 分钟内会弹窗。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
from urllib.parse import parse_qs, urlparse

import ec
import apkcheck

ADMIN_COOKIE = "muyu_admin"


def _is_https(h) -> bool:
    """这次请求是不是走的 HTTPS：反代看 X-Forwarded-Proto，直连看 socket。"""
    proto = (h.headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower()
    if proto:
        return proto == "https"
    try:
        import ssl as _ssl
        return isinstance(getattr(h, "connection", None), _ssl.SSLSocket)
    except Exception:
        return False


def _cookie_header(h, token: str, max_age: int) -> str:
    """后台会话 cookie。

    只有 HTTPS 才加 Secure —— 明文 HTTP 下浏览器会把带 Secure 的 cookie 直接丢掉，
    表现是「初始化/登录都提示成功，但页面立刻又回到登录框」。28444 默认就是 HTTP，
    所以这里必须按实际协议决定，不能写死。
    """
    parts = ["%s=%s" % (ADMIN_COOKIE, token), "Path=/", "HttpOnly",
             "SameSite=Strict", "Max-Age=%d" % max_age]
    if _is_https(h):
        parts.append("Secure")
    return "; ".join(parts)
USERNAME_RE = re.compile(r"^[A-Za-z0-9_.\-]{2,32}$")
# 手机号：NFKC 归一化（全角转半角）+ [0-9] 严格匹配（\d 会放过全角/阿拉伯-印度数字）
_PHONE_STRICT = re.compile(r"^1[3-9][0-9]{9}$")


def _norm_phone(raw, app=None) -> str:
    """归一化后台输入的手机号；不合法返回空串。

    和 auth_pwd._phone / register._phone 保持同一口径，避免后台能存进
    一串「看起来像手机号但其实是另一种字符」的值，破坏一号码一账号。
    app 传入时额外放行 config.json `special_login` 里的测试特殊号
    （它们不要求 11 位，登录走 MFA 而不是短信）。
    """
    import unicodedata
    p = unicodedata.normalize("NFKC", str(raw or "")).strip()
    p = re.sub(r"[\s\-+]", "", p)
    if p.startswith("86"):
        p = p[2:]
    if app is not None:
        import auth_pwd
        if p in auth_pwd._special_phones(app):
            return p
    return p if _PHONE_STRICT.match(p) else ""
DEFAULT_SESSION_TTL = 12 * 3600
DEFAULT_MAX_UPLOAD = 32 * 1024 * 1024
OTP_TTL = 72 * 3600          # 后台发的验证码给足 72 小时，用户不常在电脑边
APK_MAGIC = b"PK\x03\x04"
DEFAULT_ADMIN_USER = "admin"
LOGIN_MAX_FAILS = 5          # 连续错 5 次
LOGIN_LOCK_SEC = 15 * 60     # 锁 15 分钟

# 脚本/爬虫特征 UA：后台是给人用的，不是给 python 爬虫用的
_BAD_UA = re.compile(
    r"(python-requests|python-urllib|aiohttp|httpx|urllib3|scrapy|curl/|wget/|"
    r"httpie|okhttp|go-http-client|java/|libwww|node-fetch|axios/|"
    r"postmanruntime|insomnia|headlesschrome|phantomjs|mechanize|bot\b|spider|crawler)",
    re.I)

_login_fails: dict[str, list] = {}     # ip -> [失败次数, 解锁时间]
_login_lock = threading.Lock()


class AdminError(Exception):
    """后台专用错误：由 muyu_server 的 _dispatch 统一转成 JSON。"""

    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


# --------------------------------------------------------------------------
# 密码与会话
# --------------------------------------------------------------------------

def _b64u(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _state_dir(app) -> str:
    return os.path.abspath(app.cfg.get("state_dir") or "state")


def _password_path(app) -> str:
    adm = app.cfg.get("admin") or {}
    return os.path.join(_state_dir(app), adm.get("password_file") or "admin.json")


def _read_meta(app) -> dict | None:
    path = _password_path(app)
    if not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as fh:
            meta = json.load(fh)
        if not isinstance(meta, dict) or "hash" not in meta or "salt" not in meta:
            return None
        meta.setdefault("pwdv", 1)
        # 旧版单密码文件没有 user 字段，按默认账号接管，登录后可在后台改
        meta.setdefault("user", DEFAULT_ADMIN_USER)
        return meta
    except Exception:
        return None


def _write_meta(app, user: str, password: str, pwdv: int) -> None:
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 200_000).hex()
    meta = {"v": 2, "user": user, "salt": salt, "hash": digest, "pwdv": pwdv,
            "updatedAt": int(time.time())}
    path = _password_path(app)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd = os.open(path + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(meta, fh)
    os.replace(path + ".tmp", path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _gen_password() -> str:
    # 去掉 0/O/1/l/I 这些抄下来会认错的字符
    alphabet = "abcdefghjkmnpqrstuvwxyz23456789"
    return "".join(secrets.choice(alphabet) for _ in range(14))


def ensure_credentials(app) -> tuple[str, str] | None:
    """兼容旧调用：不再自动生成密码。通用版改由首次进后台的初始化向导设置。

    返回 None 表示没有"日志密码"这回事了；调用方不要再去日志里找密码。
    """
    return None


def setup_needed(app) -> bool:
    """是否需要初始化向导：还没有后台凭证就是 True。"""
    return _read_meta(app) is None


# 初始化向导允许的账号字符集（和 set_credentials 一致）
SETUP_USER_RE = USERNAME_RE
SETUP_MIN_PASSWORD = 10


def setup_validate(username: str, password: str) -> None:
    if not SETUP_USER_RE.match(username or ""):
        raise AdminError(400, "BAD_USERNAME", "账号只能是 2-32 位字母、数字、下划线、点或横线")
    if len(password) < SETUP_MIN_PASSWORD:
        raise AdminError(400, "WEAK_PASSWORD",
                         "密码至少 %d 位，建议字母+数字混合" % SETUP_MIN_PASSWORD)
    if len(password) > 200:
        raise AdminError(400, "BAD_PASSWORD", "密码过长")


def setup_complete(app, username: str, password: str, pool_opt_in: bool) -> tuple[str, int]:
    """原子完成初始化：写凭证 + 写匹配池选项 + 建会话。

    只在 setup_needed() 为真时允许；已初始化后再调用一律拒绝，防止被人重新设密码。
    """
    if not setup_needed(app):
        raise AdminError(409, "ALREADY_SETUP", "后台已经初始化过了")
    setup_validate(username, password)
    # 先写配置（匹配池），再写凭证；两步都成功后建会话。
    # 匹配池选项写失败就整个失败，不会留下"有账号但没选池"的半吊子状态。
    import auth_mode
    import pool as pool_mod
    new = json.loads(json.dumps(app.cfg))
    p = new.get("match_pool")
    if not isinstance(p, dict):
        p = {}
        new["match_pool"] = p
    p["uploadEnabled"] = bool(pool_opt_in)
    auth_mode._write_config(app, new)
    app.cfg.clear()
    app.cfg.update(new)
    _write_meta(app, username, password, pwdv=1)
    app.store.audit("admin_setup", username, "web",
                    "pool=%s" % ("on" if pool_opt_in else "off"))
    return make_session(app)


def api_setup_status(h, body: bytes) -> None:
    """GET /admin/api/setup/status —— 前端据此决定显示向导还是登录框。"""
    _guard_client(h)
    h._ok(needed=setup_needed(h.app),
          minPassword=SETUP_MIN_PASSWORD,
          serverTime=int(time.time()))


def api_setup(h, body: bytes) -> None:
    """POST /admin/api/setup —— 首次初始化的唯一入口。

    无需登录（此时还没有账号），但：
      * 已初始化后直接 409；
      * 每 IP 限流，防暴力刷接口；
      * 必须带 X-Muyu-Admin: 1，和登录接口一致。
    """
    app = h.app
    ip = h._client_ip()
    _guard_client(h)
    if not setup_needed(app):
        raise AdminError(409, "ALREADY_SETUP", "后台已经初始化过了")
    if (h.headers.get("X-Muyu-Admin") or "") != "1":
        raise AdminError(403, "CSRF", "缺少管理请求标记")
    if not app.admin_window.allow("setup:" + ip):
        raise AdminError(429, "RATE_LIMITED", "操作太频繁，请 10 分钟后再试")
    data = _json_body(h, body)
    username = str(data.get("username") or "").strip()
    password = str(data.get("password") or "")
    pool_opt_in = bool(data.get("poolOptIn", False))
    token, expires = setup_complete(app, username, password, pool_opt_in)
    h._send_json(200, {"ok": True, "user": username, "poolOptIn": pool_opt_in,
                       "serverTime": int(time.time()), "expiresAt": expires},
                 extra_headers=[("Set-Cookie",
                                 _cookie_header(h, token, expires - int(time.time())))])


def current_user(app) -> str:
    meta = _read_meta(app) or {}
    return str(meta.get("user") or DEFAULT_ADMIN_USER)


def set_credentials(app, user: str, password: str) -> None:
    if not USERNAME_RE.match(user or ""):
        raise AdminError(400, "BAD_USERNAME", "账号只能是 2-32 位字母、数字、下划线、点或横线")
    meta = _read_meta(app) or {"pwdv": 1}
    _write_meta(app, user, password, pwdv=int(meta.get("pwdv", 1)) + 1)
    app.store.audit("admin_credentials", user, "web", "changed")


def set_password(app, password: str) -> None:
    """只改密码，账号保持不变（CLI 的 set-password 走这里）。"""
    set_credentials(app, current_user(app), password)


def check_credentials(app, user: str, password: str) -> bool:
    meta = _read_meta(app)
    if meta is None:
        return False
    expected_user = str(meta.get("user") or DEFAULT_ADMIN_USER)
    # 账号比较也用常量时间：别让人从响应时间上试出账号是否存在
    user_ok = hmac.compare_digest((user or "").encode(), expected_user.encode())
    digest = hashlib.pbkdf2_hmac("sha256", (password or "").encode(),
                                 str(meta["salt"]).encode(), 200_000).hex()
    pass_ok = hmac.compare_digest(digest, str(meta["hash"]))
    return user_ok and pass_ok


def check_password(app, password: str) -> bool:
    meta = _read_meta(app)
    if meta is None:
        return False
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(),
                                 str(meta["salt"]).encode(), 200_000).hex()
    return hmac.compare_digest(digest, str(meta["hash"]))


def _session_ttl(app) -> int:
    return int((app.cfg.get("admin") or {}).get("session_ttl") or DEFAULT_SESSION_TTL)


def make_session(app) -> tuple[str, int]:
    meta = _read_meta(app) or {"pwdv": 1}
    ts = int(time.time())
    nonce = secrets.token_urlsafe(9)
    material = f"admin|{ts}|{nonce}|{int(meta.get('pwdv', 1))}".encode()
    sig = hmac.new(app.secret, material, hashlib.sha256).digest()
    return f"v1.{ts}.{nonce}.{_b64u(sig)}", ts + _session_ttl(app)


def read_session(app, token: str) -> bool:
    if not token or not token.startswith("v1."):
        return False
    parts = token.split(".")
    if len(parts) != 4:
        return False
    try:
        ts = int(parts[1])
    except ValueError:
        return False
    if ts > time.time() + 60 or time.time() > ts + _session_ttl(app):
        return False
    meta = _read_meta(app) or {"pwdv": 1}
    material = f"admin|{ts}|{parts[2]}|{int(meta.get('pwdv', 1))}".encode()
    expect = hmac.new(app.secret, material, hashlib.sha256).digest()
    try:
        got = base64.urlsafe_b64decode(parts[3] + "=" * (-len(parts[3]) % 4))
    except Exception:
        return False
    return hmac.compare_digest(expect, got)


def _cookie(h, name: str) -> str:
    raw = h.headers.get("Cookie") or ""
    for chunk in raw.split(";"):
        k, _, v = chunk.strip().partition("=")
        if k == name:
            return v
    return ""


def _guard_client(h) -> None:
    """后台是给人用浏览器开的：脚本 UA（python-requests / curl / scrapy…）一律拒绝。

    这不是身份验证，只是一层降噪：真正的防线是账号密码 + 会话签名 + 飞牛网关。
    """
    ua = (h.headers.get("User-Agent") or "").strip()
    if len(ua) < 12 or len(ua) > 400 or _BAD_UA.search(ua):
        raise AdminError(403, "FORBIDDEN", "拒绝访问")


def _login_locked(ip: str) -> int:
    """返回剩余锁定秒数（0 = 未锁）。"""
    now = time.time()
    with _login_lock:
        item = _login_fails.get(ip)
        if not item:
            return 0
        if item[1] > now:
            return int(item[1] - now)
        if item[1] and item[1] <= now:
            _login_fails.pop(ip, None)
        return 0


def _note_login_fail(ip: str) -> None:
    with _login_lock:
        item = _login_fails.setdefault(ip, [0, 0.0])
        item[0] += 1
        if item[0] >= LOGIN_MAX_FAILS:
            item[1] = time.time() + LOGIN_LOCK_SEC


def _clear_login_fail(ip: str) -> None:
    with _login_lock:
        _login_fails.pop(ip, None)


def _authorize(h) -> None:
    """两套鉴权：浏览器走签名 Cookie，手机端走 30 天 Bearer 令牌（/mapi/*）。"""
    if getattr(h, "mobile", False):
        import mobile_admin          # 延迟导入，避免 admin_web <-> mobile_admin 循环
        mobile_admin.require_token(h)
        return
    _guard_client(h)
    if not read_session(h.app, _cookie(h, ADMIN_COOKIE)):
        raise AdminError(401, "ADMIN_UNAUTHORIZED", "请先登录后台")
    if h.command == "POST" and (h.headers.get("X-Muyu-Admin") or "") != "1":
        raise AdminError(403, "CSRF", "缺少管理请求标记")


# --------------------------------------------------------------------------
# 小工具
# --------------------------------------------------------------------------

def _update_dir(app) -> str:
    cfg = app.cfg.get("update") or {}
    d = cfg.get("dir") or os.path.join(_state_dir(app), "update")
    return os.path.abspath(d)


def _read_release(app) -> dict | None:
    path = os.path.join(_update_dir(app), "version.json")
    if not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as fh:
            meta = json.load(fh)
        return meta if isinstance(meta, dict) else None
    except Exception:
        return None


# ---- 手机端管理 App 的独立更新通道（2.4.0） --------------------------------
# 和游戏客户端分开：同一个 update 目录下开 admin/ 子目录，各带一份版本信息，
# 否则管理端发版会把「电子木鱼有新版本」的弹窗推给全家人的手机。
ADMIN_APP_SUBDIR = "admin"
ADMIN_APP_APK = "muyu-admin.apk"
ADMIN_APP_META = "admin-version.json"


def admin_update_dir(app) -> str:
    return os.path.join(_update_dir(app), ADMIN_APP_SUBDIR)


def read_admin_release(app) -> dict | None:
    """管理 App 的最新版本信息；没发布过就返回 None。"""
    path = os.path.join(admin_update_dir(app), ADMIN_APP_META)
    if not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as fh:
            meta = json.load(fh)
        return meta if isinstance(meta, dict) else None
    except Exception:
        return None


def admin_apk_path(app) -> str:
    return os.path.join(admin_update_dir(app), ADMIN_APP_APK)


def _query(h) -> dict:
    raw = parse_qs(urlparse(h.path).query)
    return {k: v[0] for k, v in raw.items() if v}


def _json_body(h, body: bytes) -> dict:
    if not body:
        return {}
    try:
        data = json.loads(body)
    except Exception:
        raise AdminError(400, "BAD_REQUEST", "JSON 解析失败")
    if not isinstance(data, dict):
        raise AdminError(400, "BAD_REQUEST", "请求体必须是对象")
    return data


def _activation(name: str, d: int, point) -> str:
    pkcs8 = ec.pkcs8_der(d, point)
    pub = ec.pub_to_bytes(point)
    return "MUYU1.%s.%s" % (_b64u(pkcs8), _b64u(pub))


def _online_flag(last_seen: int, now: int, window: int = 300) -> bool:
    return bool(last_seen) and now - int(last_seen) <= window


def _via(h) -> str:
    """审计里写清楚这次操作是电脑后台还是手机 App 来的。"""
    return "mobile" if getattr(h, "mobile", False) else "web"


def _coins_of(app, uid: int) -> int:
    """账号当前金币（= 累计功德//100 - 已花 + 额外送的）。读不到就回 0。"""
    try:
        row = app.store._shop_row(int(uid))
        return int(row["taps"]) // 100 - int(row["spent"]) +             (int(row["bonus"]) if "bonus" in row.keys() else 0)
    except Exception:
        return 0


# --------------------------------------------------------------------------
# 页面
# --------------------------------------------------------------------------

def page(h, body: bytes) -> None:
    """GET /admin —— 单文件后台，HTML/CSS/JS 全内联，不依赖任何 CDN。"""
    _guard_client(h)
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "admin_ui.html")
    try:
        with open(path, "rb") as fh:
            html = fh.read()
    except OSError:
        h._fail(500, "NO_UI", "后台页面文件缺失（admin_ui.html）")
        return
    h.allow_frame = True   # 允许飞牛桌面 iframe 嵌入
    h.send_response(200)
    h.send_header("Content-Type", "text/html; charset=utf-8")
    h.send_header("Content-Length", str(len(html)))
    h.send_header("Content-Security-Policy",
                  "default-src 'none'; img-src 'self' data:; style-src 'unsafe-inline';"
                  " script-src 'unsafe-inline'; connect-src 'self'; form-action 'none';"
                  " base-uri 'none'")
    h._common_headers()
    h.end_headers()
    h.wfile.write(html)


# --------------------------------------------------------------------------
# 认证
# --------------------------------------------------------------------------

def api_login(h, body: bytes) -> None:
    app = h.app
    ip = h._client_ip()
    _guard_client(h)
    if not app.admin_window.allow("ip:" + ip):
        raise AdminError(429, "RATE_LIMITED", "尝试次数过多，请 10 分钟后再试")
    left = _login_locked(ip)
    if left > 0:
        raise AdminError(429, "LOCKED", "连续登录失败，请 %d 分钟后再试" % (left // 60 + 1))
    data = _json_body(h, body)
    username = str(data.get("username") or "").strip()
    password = str(data.get("password") or "")
    if not username or not password:
        raise AdminError(400, "BAD_REQUEST", "请输入账号和密码")
    if len(username) > 64 or len(password) > 200:
        raise AdminError(400, "BAD_REQUEST", "账号或密码过长")
    if not check_credentials(app, username, password):
        _note_login_fail(ip)
        app.store.audit("admin_login_fail", username[:32], ip, "bad credentials")
        time.sleep(0.4)   # 拖慢暴力破解，代价可忽略
        raise AdminError(401, "BAD_CREDENTIALS", "账号或密码不正确")
    _clear_login_fail(ip)
    token, expires = make_session(app)
    app.store.audit("admin_login", username[:32], ip)
    h._send_json(200, {"ok": True, "user": current_user(app),
                       "serverTime": int(time.time()), "expiresAt": expires},
                 extra_headers=[("Set-Cookie",
                                 _cookie_header(h, token, expires - int(time.time())))])


def api_logout(h, body: bytes) -> None:
    _authorize(h)
    h._send_json(200, {"ok": True, "serverTime": int(time.time())},
                 extra_headers=[("Set-Cookie", _cookie_header(h, "", 0))])


def api_password(h, body: bytes) -> None:
    """改账号 / 改密码：必须带旧密码。"""
    _authorize(h)
    data = _json_body(h, body)
    old = str(data.get("old") or "")
    new = str(data.get("new") or "")
    username = str(data.get("username") or "").strip() or current_user(h.app)
    if not check_password(h.app, old):
        raise AdminError(403, "BAD_PASSWORD", "原密码不正确")
    if len(new) < 8:
        raise AdminError(400, "WEAK_PASSWORD", "新密码至少 8 位")
    if not USERNAME_RE.match(username):
        raise AdminError(400, "BAD_USERNAME", "账号只能是 2-32 位字母、数字、下划线、点或横线")
    set_credentials(h.app, username, new)
    h._ok(message="账号密码已更新，请重新登录", user=username)


# --------------------------------------------------------------------------
# 部署设置：登录方式 + 短信 AK（开源部署用）
# --------------------------------------------------------------------------

def api_settings(h, body: bytes) -> None:
    """读/改部署配置。

    GET  返回脱敏状态（AK 只露前几位，Secret 只回「有没有填」）。
    POST 保存：`mode` 切登录方式，`sms` 里只提交要改的字段（空串表示不改）。

    切到 `sms` 模式时必须有可用 AK，否则 400 —— 避免开了验证码登录却发不出短信。
    """
    _authorize(h)
    import auth_mode
    import pool as pool_mod
    if h.command == "GET":
        out = auth_mode.masked_settings(h.app)
        out.update(pool_mod.settings(h.app))
        fb = h.app.cfg.get("feedback") if isinstance(h.app.cfg.get("feedback"), dict) else {}
        out["adminVisible"] = bool(fb.get("adminVisible", True))
        h._ok(**out)
        return
    data = _json_body(h, body)
    try:
        st = auth_mode.save(h.app,
                            mode_value=str(data.get("mode") or "") or None,
                            sms_updates=data.get("sms") if isinstance(data.get("sms"), dict) else None)
        pool_updates = data.get("pool")
        if isinstance(pool_updates, dict):
            st.update(pool_mod.save(h.app, pool_updates))
        else:
            st.update(pool_mod.settings(h.app))
        fb = h.app.cfg.get("feedback") if isinstance(h.app.cfg.get("feedback"), dict) else {}
        st["adminVisible"] = bool(fb.get("adminVisible", True))
    except ValueError as exc:
        raise AdminError(400, "BAD_SETTINGS", str(exc))
    except Exception as exc:
        raise AdminError(500, "SAVE_FAILED", "保存配置失败：%s" % str(exc)[:120])
    h.app.store.audit("auth_settings", "admin", h._client_ip(),
                      "mode=%s smsReady=%s" % (st.get("mode"), st.get("smsReady")))
    h._ok(**st)


def api_settings_test_sms(h, body: bytes) -> None:
    """发一条测试短信，确认 AK / 签名 / 模板都配对了。"""
    _authorize(h)
    app = h.app
    data = _json_body(h, body)
    phone = _norm_phone(str(data.get("phone") or "").strip(), app)
    import auth_mode
    if not phone:
        raise AdminError(400, "BAD_PHONE", "请填写接收测试短信的手机号")
    if not auth_mode.sms_ready(app):
        raise AdminError(400, "SMS_NOT_READY", "还没填好 AccessKeyId / AccessKeySecret")
    import sms as sms_mod
    ok = sms_mod.send_code(app, phone, "")
    if not ok:
        raise AdminError(502, "SMS_FAILED",
                         "发送失败：%s" % (str(sms_mod.LAST_ERROR or "")[:120] or "请检查签名与模板"))
    app.store.audit("auth_settings_test_sms", "admin", h._client_ip(), "ok")
    h._ok(message="短信已发出，请查看手机收件箱")


# --------------------------------------------------------------------------
# 客户端安装包：通用 APK + 当前部署的地址说明，打成 zip 下载
# --------------------------------------------------------------------------

def api_client_info(h, body: bytes) -> None:
    """编译能力 / 模板状态。前端据此决定按钮文案。"""
    _authorize(h)
    import client_pack
    import auth_mode
    import builder_local
    base = str(h.app.cfg.get("public_url") or "").strip()
    state_dir = h.app.cfg["state_dir"]
    h._ok(ready=client_pack.apk_ready(), size=client_pack.apk_size(),
          adminApkReady=client_pack.admin_apk_ready(),
          adminApkSize=client_pack.admin_apk_size(),
          baseUrl=base, authMode=auth_mode.mode(h.app),
          builder=client_pack.builder_status(state_dir),
          module=builder_local.status(state_dir))


def api_client_admin_apk(h, body: bytes) -> None:
    """下载手机端管理后台 APK（通用包，装完在登录页填服务器地址）。"""
    _authorize(h)
    import client_pack
    path = client_pack.ADMIN_APK_PATH
    if not client_pack.admin_apk_ready():
        raise AdminError(404, "NO_ADMIN_APK", "服务端没有手机端后台 APK（server/apk/admin.apk）")
    h._send_file(path, "application/vnd.android.package-archive", "muyu-admin.apk")


def api_client_download(h, body: bytes) -> None:
    """下载安装包。

    `base`：写进说明里的服务器地址（默认取 public_url）
    `lan` ：可选的局域网地址，家里连 WiFi 时用
    `mode`：auto（默认，有编译服务就编译）/ compile / universal
    """
    _authorize(h)
    import client_pack
    from urllib.parse import parse_qs
    q = parse_qs(h.path.partition("?")[2])
    base = (q.get("base") or [""])[0].strip()
    lan = (q.get("lan") or [""])[0].strip()
    mode = (q.get("mode") or ["auto"])[0].strip().lower()
    if mode not in ("auto", "compile", "universal"):
        mode = "auto"
    target = (q.get("target") or ["app"])[0].strip().lower()
    if target not in ("app", "admin"):
        target = "app"
    if not base:
        base = str(h.app.cfg.get("public_url") or "").strip()
    if not base.startswith(("https://", "http://")):
        raise AdminError(400, "BAD_URL", "服务器地址要以 https:// 开头")
    try:
        data, used, note = client_pack.build(base, lan, mode,
                                             state_dir=h.app.cfg["state_dir"],
                                             target=target)
    except FileNotFoundError as exc:
        raise AdminError(500, "NO_TEMPLATE", str(exc))
    except Exception as exc:
        raise AdminError(500, "BUILD_FAILED", str(exc)[:400])
    h.app.store.audit("client_pack", "admin", h._client_ip(),
                      "%s target=%s mode=%s used=%s" % (base, target, mode, used))
    h._send_bytes(data, "application/zip",
                  client_pack.filename(base, used, target),
                  extra_headers=[("X-Muyu-Mode", used),
                                 ("X-Muyu-Target", target),
                                 ("X-Muyu-Warning", note[:200])])


# --------------------------------------------------------------------------
# 安卓编译模块：后台上传 zip，解压后即可现场编译客户端
# --------------------------------------------------------------------------

def api_builder_info(h, body: bytes) -> None:
    _authorize(h)
    import builder_local
    info = builder_local.status(h.app.cfg["state_dir"])
    info["cache"] = builder_local.cache_usage(h.app.cfg["state_dir"])
    info["maxBytes"] = builder_local.MAX_MODULE_BYTES
    h._ok(**info)


def api_builder_remove(h, body: bytes) -> None:
    _authorize(h)
    import builder_local
    builder_local.remove(h.app.cfg["state_dir"])
    h.app.store.audit("builder_remove", "admin", h._client_ip(), "")
    h._ok(installed=False)


def api_builder_inspect(h, zip_path: str) -> None:
    """只看不动：把 zip 的清单、入口、可疑项报回去，不安装。

    zip_path 由 dispatch 流式落盘，这里读完就删。
    """
    _authorize(h)
    import builder_local
    try:
        info = builder_local.inspect_zip(zip_path)
    except builder_local.ModuleError as exc:
        raise AdminError(400, exc.code, str(exc))
    finally:
        try:
            os.remove(zip_path)
        except OSError:
            pass
    h._ok(**info)


def api_builder_upload(h, zip_path: str) -> None:
    """接收已落盘的模块 zip，解压安装。zip_path 由 dispatch 流式写入。"""
    _authorize(h)
    import builder_local
    try:
        info = builder_local.install(h.app.cfg["state_dir"], zip_path)
    except builder_local.ModuleError as exc:
        raise AdminError(400, exc.code, str(exc))
    finally:
        try:
            os.remove(zip_path)
        except OSError:
            pass
    h.app.store.audit("builder_upload", "admin", h._client_ip(),
                      "files=%s" % info.get("fileCount"))
    h._ok(**info)


def api_update_check(h, body: bytes) -> None:
    """问 GitHub Release 有没有新版本（服务端 / 客户端 / 管理端 APK）。"""
    _authorize(h)
    import selfupdate
    info = selfupdate.check(force=True)
    h._ok(current=info.get("current", ""), latest=info.get("latest", ""),
          hasUpdate=bool(info.get("hasUpdate")), tag=info.get("tag", ""),
          notes=info.get("notes", ""), error=info.get("error", ""),
          apk=sorted((info.get("apk") or {}).keys()))


def api_update_apply(h, body: bytes) -> None:
    """拉取并落地更新。服务端包落到 $DATA/server-live，重启后生效。"""
    _authorize(h)
    import selfupdate
    data = _json_body(h, body)
    do_server = bool(data.get("server", True))
    do_apk = bool(data.get("apk", True))
    info = selfupdate.check(force=True)
    out: dict = {}
    if do_apk:
        try:
            out["apk"] = selfupdate.apply_apk(h.app.cfg["state_dir"], info)
        except Exception as exc:
            out["apk"] = {"ok": False, "error": str(exc)[:300]}
    if do_server:
        try:
            out["server"] = selfupdate.apply_server(h.app.cfg["state_dir"], info)
        except Exception as exc:
            out["server"] = {"ok": False, "error": str(exc)[:300]}
        if out["server"].get("ok"):
            ver = str(out["server"].get("version") or "")
            h.app.store.audit("self_update", "admin", h._client_ip(), "server=" + ver)
            h._ok(**out, restarting=True)
            selfupdate.restart_process(1.5)
            return
    h.app.store.audit("self_update_apk", "admin", h._client_ip(), "")
    h._ok(**out, restarting=False)


# --------------------------------------------------------------------------
# 概览
# --------------------------------------------------------------------------

def api_summary(h, body: bytes) -> None:
    _authorize(h)
    app = h.app
    now = int(time.time())
    users = app.store.admin_users()
    release = _read_release(app)
    push = app.store.kv_get("push")
    if isinstance(push, dict) and int(push.get("versionCode") or 0) > 0:
        push = dict(push)
        push.update(app.store.push_stats(int(push.get("at") or 0),
                                         int(push.get("versionCode") or 0)))
    history = app.store.kv_get("push_history") or []
    total_taps = sum(int(u["count"]) for u in users)
    top = sorted(users, key=lambda u: (-int(u["today"]), -int(u["count"])))[:6]
    h._ok(
        serverTime=now,
        uptime=now - app.started_at,
        version=app.version,
        stats=dict(app.stats),
        users={
            "total": len(users),
            "active": sum(1 for u in users if u["status"] == "active"),
            "online5": len(app.store.online_users(300)),
            "online30": len(app.store.online_users(1800)),
            "onlineDevices": app.store.online_devices(300),
        },
        taps={
            "total": total_taps,
            "today": app.store.taps_today(),
            "week": app.store.taps_since(now - 7 * 86400),
            "series": app.store.taps_series(14),
        },
        release=release,
        push=push,
        pushHistory=history,
        publicUrl=_public_url(app),
        versions=app.store.version_share(),
        top=[{"username": u["username"], "today": u["today"], "count": u["count"],
              "online": _online_flag(u["last_seen"], now),
              "version": u["app_version"]} for u in top],
    )


def api_security(h, body: bytes) -> None:
    """最新一次 APK 上传的安全检测报告。"""
    _authorize(h)
    rp = os.path.join(h.app.cfg["state_dir"], "apk_report.json")
    report = None
    if os.path.isfile(rp):
        try:
            with open(rp, "r", encoding="utf-8") as fh:
                report = json.load(fh)
        except Exception:
            report = {"error": "报告文件损坏"}
    h._ok(report=report)


# --------------------------------------------------------------------------
# 用户
# --------------------------------------------------------------------------

def api_pool(h, body: bytes) -> None:
    """本部署的匹配池只读视图。"""
    _authorize(h)
    import pool as pool_mod
    q = _query(h)
    try:
        limit = max(1, min(int(q.get("limit") or 200), 1000))
    except ValueError:
        limit = 200
    try:
        offset = max(0, int(q.get("offset") or 0))
    except ValueError:
        offset = 0
    st = pool_mod.settings(h.app)
    st["memberCount"] = int(st.pop("members", 0))
    members = h.app.store.pool_admin_members(limit, offset)
    for m in members:
        m["source"] = "local"
        m["province"] = "—"
    st["members"] = members
    h._ok(**st)


def api_users(h, body: bytes) -> None:
    _authorize(h)
    now = int(time.time())
    rows = h.app.store.admin_users()
    out = []
    for u in rows:
        out.append({
            "id": u["id"],
            "username": u["username"],
            "userNo": u["user_no"] if "user_no" in u.keys() else "",
            "status": u["status"],
            "count": u["count"],
            "coins": u.get("coins", 0),
            "rev": u["rev"],
            "today": u["today"],
            "week": u["week"],
            "devices": u["devices"],
            "version": u["app_version"],
            "versionCode": u["version_code"],
            "internal": bool(u["internal"]) if "internal" in u.keys() else False,
            "createdAt": u["created_at"],
            "lastSeen": u["last_seen"],
            "deviceLast": u["device_last"],
            "online": _online_flag(u["last_seen"], now),
            "note": u["note"],
            "phone": u["phone"],
            # 3.1.0：连点器封禁状态（bannedUntil > now 表示在封禁中）
            "cheatCount": int(u["cheat_count"] or 0) if "cheat_count" in u.keys() else 0,
            "bannedUntil": int(u["banned_until"] or 0) if "banned_until" in u.keys() else 0,
        })
    h._ok(users=out, serverTime=now)


def api_user_unban(h, body: bytes) -> None:
    """3.1.0：解除连点器封禁（清空封禁到期时间，同时把作弊计数归零）。"""
    _authorize(h)
    data = _json_body(h, body)
    name = str(data.get("username") or "").strip()
    user = _user_or_404(h.app, name)
    ok = h.app.store.user_unban(int(user["id"]))
    if not ok:
        raise AdminError(404, "NOT_FOUND", "账号不存在")
    h.app.store.audit("user_unban", name, h._client_ip(), "cheat ban cleared")
    h._ok(username=name, bannedUntil=0, cheatCount=0)


def api_user_internal(h, body: bytes) -> None:
    """给账号打/取消「内部研发人员」标记（客户端据此显示水印与欢迎框）。"""
    _authorize(h)
    data = _json_body(h, body)
    name = str(data.get("username") or "").strip()
    user = _user_or_404(h.app, name)
    internal = bool(data.get("internal"))
    h.app.store.set_internal(int(user["id"]), internal)
    h.app.store.audit("user_internal", name, h._client_ip(),
                      "internal=%d" % (1 if internal else 0))
    h._ok(username=name, internal=internal)


def api_user_adjust(h, body: bytes) -> None:
    """
    后台加减功德：金币按「100 功德 = 1 金币」同向等额变动。

    语义等价于「这个账号凭空多敲 / 少敲了 delta 下」，所以功德和金币不会错位：
    delta=+500 就是功德 +500、金币 +5；delta=-200 就是功德 -200、金币 -2。
    """
    _authorize(h)
    app = h.app
    data = _json_body(h, body)
    name = str(data.get("username") or "").strip()
    try:
        delta = int(data.get("delta") or 0)
    except (TypeError, ValueError):
        raise AdminError(400, "BAD_REQUEST", "调整数量必须是整数")
    if delta == 0:
        raise AdminError(400, "BAD_REQUEST", "调整数量不能为 0")
    if abs(delta) > 100_000_000:
        raise AdminError(400, "BAD_REQUEST", "单次调整不要超过 1 亿")
    user = _user_or_404(app, name)
    r = app.store.admin_adjust_merit(int(user["id"]), delta)
    app.store.audit("user_adjust", name, h._client_ip(),
                    "delta=%d merit=%d coins=%d" % (delta, r["merit"], r["coins"]))
    h._ok(username=name, **r)


def api_user_coins(h, body: bytes) -> None:
    """
    后台单独加减金币：只动金币，不碰功德。

    加金币走 bonus 通道（不占「100 功德 = 1 金币」的额度），想送多少送多少；
    减金币先扣送出去的 bonus，扣完再回收已花额度，余额不会变成负数。
    和「调整功德」是两条独立的路：那个会连带功德一起动，这个只动金币。
    """
    _authorize(h)
    app = h.app
    data = _json_body(h, body)
    name = str(data.get("username") or "").strip()
    try:
        delta = int(data.get("delta") or 0)
    except (TypeError, ValueError):
        raise AdminError(400, "BAD_REQUEST", "调整数量必须是整数")
    if delta == 0:
        raise AdminError(400, "BAD_REQUEST", "调整数量不能为 0")
    if abs(delta) > 100_000_000:
        raise AdminError(400, "BAD_REQUEST", "单次调整不要超过 1 亿")
    user = _user_or_404(app, name)
    r = app.store.admin_adjust_coins(int(user["id"]), delta)
    app.store.audit("user_coins", name, h._client_ip(),
                    "delta=%d coins=%d bonus=%d" % (delta, r["coins"], r["bonus"]))
    h._ok(username=name, **r)


def api_user_devices_purge(h, body: bytes) -> None:
    """
    清掉某个账号下「N 天没露面」的设备记录（默认 1 天）。

    只影响后台的设备/版本展示，不动会话与功德；真机还在用的话，30 秒内的心跳
    会把它重新插回去，所以不会把人踢下线。换签名 / 卸载重装后会多出一条
    device_id 不同的旧记录，用这个收掉。
    """
    _authorize(h)
    app = h.app
    data = _json_body(h, body)
    name = str(data.get("username") or "").strip()
    try:
        days = int(data.get("days") or 1)
    except (TypeError, ValueError):
        raise AdminError(400, "BAD_REQUEST", "天数必须是整数")
    user = _user_or_404(app, name)
    removed = app.store.purge_devices(int(user["id"]), days)
    app.store.audit("user_devices_purge", name, h._client_ip(),
                    "days=%d removed=%d" % (days, removed))
    h._ok(username=name, removed=removed, days=days)


def _user_or_404(app, name: str):
    if not USERNAME_RE.match(name or ""):
        raise AdminError(400, "BAD_REQUEST", "账号格式不正确")
    user = app.store.user_by_name(name)
    if user is None:
        raise AdminError(404, "NO_USER", "账号不存在")
    return user


FEATURE_KEYS = ("password_login", "register", "legacy_login")


def features_of(app) -> dict:
    """功能开关：默认全开，后台可关。存 app_settings，改完立刻生效。"""
    out = {}
    for k in FEATURE_KEYS:
        out[k] = app.store.setting("feature:" + k, "1") == "1"
    return out


def api_features(h, body: bytes) -> None:
    _authorize(h)
    app = h.app
    if h.command == "POST":
        data = _json_body(h, body)
        for k in FEATURE_KEYS:
            if k in data:
                app.store.set_setting("feature:" + k, "1" if data.get(k) else "0")
        app.store.audit("features", current_user(app), h._client_ip(),
                        str(features_of(app)))
    h._ok(features=features_of(app))


def api_user_create(h, body: bytes) -> None:
    _authorize(h)
    app = h.app
    data = _json_body(h, body)
    name = str(data.get("username") or "").strip()
    note = str(data.get("note") or "").strip()[:200]
    phone_raw = str(data.get("phone") or "").strip()[:40]
    phone = _norm_phone(phone_raw, app) if phone_raw else ""
    if not USERNAME_RE.match(name):
        raise AdminError(400, "BAD_NAME", "账号只能由 2-32 位字母、数字、下划线、点、横线组成")
    if app.store.user_by_name(name):
        raise AdminError(409, "NAME_TAKEN", "账号已存在")
    d, point = ec.keygen()
    pub_b64 = base64.b64encode(ec.pub_to_bytes(point)).decode()
    internal = bool(data.get("internal"))
    pwd = str(data.get("password") or "")
    if pwd:
        import auth_pwd
        good, why = auth_pwd._pwd_ok(pwd, name, phone)
        if not good:
            raise AdminError(400, "BAD_PWD", why)
    if phone_raw:
        if not phone:
            raise AdminError(400, "BAD_PHONE", "手机号格式不正确")
        if app.store.user_by_phone(phone):
            raise AdminError(409, "PHONE_TAKEN", "这个手机号已经绑了别的账号")
    uid = app.store.create_user(name, pub_b64, phone=phone, note=note,
                                internal=1 if internal else 0)
    if pwd:
        import auth_pwd
        app.store.set_password(uid, auth_pwd.hash_password(pwd))
    code = _activation(name, d, point)
    otp = app.store.issue_otp(uid, ttl_seconds=OTP_TTL)
    app.store.audit("create_user", name, h._client_ip(),
                    "uid=%d via=%s" % (uid, _via(h)))
    h._ok(
        user={"id": uid, "username": name, "note": note, "phone": phone,
              "internal": internal, "hasPassword": bool(pwd)},
        activation=code,
        otp=otp,
        otpExpiresAt=int(time.time()) + OTP_TTL,
        fingerprint="sha256:" + ec.fingerprint(ec.pub_to_bytes(point)),
        server=_public_url(app),
    )


def api_user_bind(h, body: bytes) -> None:
    """给已有账号补绑/改绑手机号和登录密码。

    老账号（激活码时代建的）没有手机号和密码，无法用新的手机号/密码体系登录。
    管理员在这里补绑即可，不用删号重建。手机号必须全局唯一；密码同样走
    auth_pwd._pwd_ok 的规则（含最终生效的手机号，避免密码里带手机号）。
    """
    _authorize(h)
    app = h.app
    data = _json_body(h, body)
    user = _user_or_404(app, str(data.get("username") or "").strip())
    uid = int(user["id"])
    phone_raw = str(data.get("phone") or "").strip()[:40]
    phone = _norm_phone(phone_raw, app) if phone_raw else ""
    pwd = str(data.get("password") or "")
    if not phone_raw and not pwd:
        raise AdminError(400, "BAD_REQUEST", "手机号和密码至少填一项")
    changed = []
    if phone_raw:
        if not phone:
            raise AdminError(400, "BAD_PHONE", "手机号格式不正确")
        owner = app.store.user_by_phone(phone)
        if owner is not None and int(owner["id"]) != uid:
            raise AdminError(409, "PHONE_TAKEN", "这个手机号已经绑了别的账号")
        if phone != (user["phone"] or ""):
            changed.append("phone")
    final_phone = phone or str(user["phone"] or "")
    if pwd:
        import auth_pwd
        good, why = auth_pwd._pwd_ok(pwd, user["username"], final_phone)
        if not good:
            raise AdminError(400, "BAD_PWD", why)
        changed.append("password")
    if not changed:
        raise AdminError(400, "NO_CHANGE", "手机号和密码都没有变化")
    if phone:
        app.store.set_phone(uid, phone)
    if pwd:
        import auth_pwd
        app.store.set_password(uid, auth_pwd.hash_password(pwd))
    app.store.audit("user_bind", user["username"], h._client_ip(),
                    "uid=%d changed=%s via=%s" % (uid, ",".join(changed), _via(h)))
    h._ok(user={"id": uid, "username": user["username"], "phone": final_phone,
                "hasPassword": bool(pwd or app.store.pwd_hash(uid))},
          changed=changed)


def api_user_delete(h, body: bytes) -> None:
    """删除账号（连同会话、验证码、增量、设备、房间一起清）。

    为以后开放注册铺路：注册进来的人可以删，删了就是彻底没这个人，
    不是「停用」。所以要求把账号名原样再输一遍，防手滑。
    """
    _authorize(h)
    app = h.app
    data = _json_body(h, body)
    name = str(data.get("username") or "").strip()
    confirm = str(data.get("confirm") or "").strip()
    if not name:
        raise AdminError(400, "BAD_REQUEST", "缺少账号名")
    if confirm != name:
        raise AdminError(400, "CONFIRM_MISMATCH", "请输入完整账号名确认删除")
    user = app.store.user_by_name(name)
    if user is None:
        raise AdminError(404, "NO_USER", "账号不存在")
    uid = int(user["id"])
    app.store.delete_user(uid)
    app.store.audit("user_delete", name, h._client_ip(),
                    "uid=%d count=%d" % (uid, int(user["count"])))
    h._ok(deleted=True, username=name)


def _public_url(app) -> str:
    cfg = app.cfg
    return cfg.get("public_url") or "https://%s:%d" % (
        (cfg.get("public_host") or "localhost"), int(cfg["port"]))


def api_user_otp(h, body: bytes) -> None:
    _authorize(h)
    app = h.app
    data = _json_body(h, body)
    user = _user_or_404(app, str(data.get("username") or ""))
    if user["status"] != "active":
        raise AdminError(403, "FORBIDDEN", "账号已停用")
    code = app.store.issue_otp(int(user["id"]), ttl_seconds=OTP_TTL)
    app.store.audit("issue_otp", user["username"], h._client_ip(), "via=" + _via(h))
    h._ok(otp=code, expiresAt=int(time.time()) + OTP_TTL, username=user["username"])


def api_user_reset(h, body: bytes) -> None:
    _authorize(h)
    app = h.app
    data = _json_body(h, body)
    user = _user_or_404(app, str(data.get("username") or ""))
    before = int(user["count"])
    result = app.store.reset_count(int(user["id"]), int(user["rev"]))
    if result is None:
        raise AdminError(409, "CONFLICT", "计数刚刚变化（有人正在敲），请重试")
    app.store.audit("reset_count_web", user["username"], h._client_ip(), f"from={before}")
    h._ok(count=0, before=before)


def api_user_status(h, body: bytes) -> None:
    _authorize(h)
    app = h.app
    data = _json_body(h, body)
    user = _user_or_404(app, str(data.get("username") or ""))
    status = str(data.get("status") or "")
    if status not in ("active", "disabled"):
        raise AdminError(400, "BAD_REQUEST", "状态只能是 active / disabled")
    app.store.set_status(int(user["id"]), status)
    if status == "disabled":
        app.store.revoke_all_sessions(int(user["id"]))
    app.store.audit("set_status", user["username"], h._client_ip(),
                    status + " via=" + _via(h))
    h._ok(status=status)


def api_user_detail(h, body: bytes) -> None:
    _authorize(h)
    app = h.app
    name = _query(h).get("name", "")
    user = _user_or_404(app, name)
    uid = int(user["id"])
    now = int(time.time())
    internal = bool(user["internal"]) if "internal" in user.keys() else False
    devices = []
    for d in app.store.devices_for_user(uid):
        # 7 天没露面的设备不再展示（定时清理也会删，这里兜住还没轮到的那批）
        if now - int(d["last_seen"]) > 7 * 86400:
            continue
        devices.append({
            "deviceId": d["device_id"],
            "version": d["app_version"],
            "versionCode": d["version_code"],
            "ip": d["ip"],
            "firstSeen": d["first_seen"],
            "lastSeen": d["last_seen"],
            "online": _online_flag(d["last_seen"], now),
            "pushAck": int(d["push_ack"] or 0) if "push_ack" in d.keys() else 0,
        })
    sessions = []
    for s in app.store.sessions_for_user(uid):
        sessions.append({
            "sid": s["sid"][:10] + "…",
            "createdAt": s["created_at"],
            "expiresAt": s["expires_at"],
            "revoked": bool(s["revoked"]),
            "ip": s["ip"],
            "ua": s["ua"],
            "deviceId": s["device_id"][:16],
        })
    h._ok(
        user={"id": uid, "username": user["username"],
              "userNo": user["user_no"] if "user_no" in user.keys() else "",
              "status": user["status"],
              "count": user["count"], "coins": _coins_of(app, uid), "rev": user["rev"],
              "createdAt": user["created_at"], "lastSeen": user["last_seen"],
              "note": user["note"], "phone": user["phone"],
              "hasPassword": bool(app.store.pwd_hash(uid)),
              "online": _online_flag(user["last_seen"], now)},
        devices=devices,
        sessions=sessions,
        series=app.store.user_taps_series(uid, 14),
        hourly=app.store.user_hourly(uid, 24),
        serverTime=now,
    )


def api_audit(h, body: bytes) -> None:
    _authorize(h)
    try:
        limit = int(_query(h).get("limit") or 80)
    except ValueError:
        limit = 80
    limit = max(10, min(limit, 300))
    rows = [dict(r) for r in h.app.store.recent_audit(limit)]
    h._ok(audit=rows)


# --------------------------------------------------------------------------
# PK 房间
# --------------------------------------------------------------------------

PK_STATUS = ("all", "waiting", "active", "finished", "cancelled")


def api_pk_rooms(h, body: bytes) -> None:
    """房间列表 + 统计，供后台「PK 房间」标签页。"""
    _authorize(h)
    q = _query(h)
    status = q.get("status") or "all"
    if status not in PK_STATUS:
        raise AdminError(400, "BAD_REQUEST", "状态过滤值不合法")
    try:
        limit = int(q.get("limit") or 100)
    except ValueError:
        limit = 100
    rooms = h.app.store.pk_admin_rooms(status, limit)
    h._ok(rooms=rooms, stats=h.app.store.pk_admin_stats(),
          serverTime=int(time.time()))


def api_pk_room_detail(h, body: bytes) -> None:
    _authorize(h)
    try:
        rid = int(_query(h).get("id") or 0)
    except ValueError:
        rid = 0
    detail = h.app.store.pk_admin_room_detail(rid)
    if detail is None:
        raise AdminError(404, "NO_ROOM", "房间不存在")
    h._ok(room=detail, serverTime=int(time.time()))


def api_pk_room_close(h, body: bytes) -> None:
    """管理员强制解散房间（waiting / active）。"""
    _authorize(h)
    data = _json_body(h, body)
    try:
        rid = int(data.get("roomId") or 0)
    except (TypeError, ValueError):
        rid = 0
    room = h.app.store.pk_room(rid)
    if room is None:
        raise AdminError(404, "NO_ROOM", "房间不存在")
    if not h.app.store.pk_admin_close(rid):
        raise AdminError(409, "NOT_OPEN", "房间已结束或已解散，无需操作")
    h.app.store.audit("pk_room_close", "admin", h._client_ip(),
                      "room=%s host=%s" % (room["code"],
                                           h.app.store._username(int(room["host_uid"]))))
    h._ok(cancelled=True)


# --------------------------------------------------------------------------
# 合奏房间
# --------------------------------------------------------------------------

def api_jam_rooms(h, body: bytes) -> None:
    """合奏房间实时列表（后台「合奏房间」页）。"""
    _authorize(h)
    import jam
    rooms = jam.admin_rooms(h.app)
    h._ok(rooms=rooms, stats={
        "total": len(rooms),
        "playing": sum(1 for r in rooms if r["state"] == "playing"),
        "idle": sum(1 for r in rooms if r["state"] != "playing"),
        "members": sum(r["memberCount"] for r in rooms),
    }, serverTime=int(time.time()))


def api_jam_room_close(h, body: bytes) -> None:
    _authorize(h)
    import jam
    data = _json_body(h, body)
    try:
        rid = int(data.get("roomId") or 0)
    except (TypeError, ValueError):
        rid = 0
    if rid <= 0:
        raise AdminError(400, "BAD_REQUEST", "缺少房间号")
    if not jam.admin_close(h.app, rid):
        raise AdminError(404, "NO_ROOM", "房间不存在或已解散")
    h.app.store.audit("jam_room_close", "admin", h._client_ip(), "room=%d" % rid)
    h._ok(closed=True)


# --------------------------------------------------------------------------
# 发布与推送
# --------------------------------------------------------------------------

def api_publish(h, body: bytes) -> None:
    """上传 APK：body 就是文件本身（不走 multipart，省一个解析器）。"""
    _authorize(h)
    app = h.app
    q = _query(h)
    try:
        code = int(q.get("code") or 0)
    except ValueError:
        code = 0
    name = (q.get("name") or "").strip()
    notes = (q.get("notes") or "").strip()[:480]   # 太长会把老客户端的弹窗按钮顶出屏幕
    if code <= 0:
        raise AdminError(400, "BAD_REQUEST", "versionCode 必须是正整数")
    if not re.match(r"^[0-9A-Za-z._\-]{1,24}$", name):
        raise AdminError(400, "BAD_REQUEST", "版本名不合法")
    if len(body) < 100 * 1024:
        raise AdminError(400, "BAD_APK", "文件太小，不像是安装包")
    if not body.startswith(APK_MAGIC):
        raise AdminError(400, "BAD_APK", "不是有效的 APK（ZIP 头不对）")

    # ---- 安全检测：签名 / 安全信息 / 代码相似度 / 本地病毒启发式 ----
    sec = app.cfg.get("security") or {}
    expected_cn = sec.get("expected_cn") or apkcheck.EXPECTED_CN
    trusted = set(sec.get("trusted_fingerprints") or [])
    report = {}
    try:
        prev_path = os.path.join(_update_dir(app), (app.cfg.get("update") or {}).get("file")
                                 or "muyu.apk")
        previous = open(prev_path, "rb").read() if os.path.isfile(prev_path) else None
        report = apkcheck.scan(body, expected_cn=expected_cn, trusted=trusted,
                               previous=previous, filename=name + ".apk")
    except Exception as exc:
        app.logger.warning("APK 安全检测异常，拒绝发布：%s", exc)
        raise AdminError(400, "APK_CHECK_FAILED", "APK 安全检测失败：" + str(exc))
    # 签名不符 / 高风险一律拒绝（可用配置关闭，默认开）
    if sec.get("block_on_signature_mismatch", True) and not report["signature"]["ok"]:
        app.store.audit("publish_rejected", "admin", h._client_ip(),
                        " SIGNER=%s FP=%s" % (report["signature"]["cn"],
                                              report["signature"]["sha256"][:16]))
        raise AdminError(403, "BAD_SIGNATURE",
                         "签名核验不通过：CN=%s（要求 %s），指纹 %s"
                         % (report["signature"]["cn"] or "无", expected_cn,
                            report["signature"]["sha256"][:16] or "无"))
    if sec.get("block_on_high_risk", True) and report["verdict"] == "blocked":
        app.store.audit("publish_rejected", "admin", h._client_ip(), " HIGH_RISK")
        raise AdminError(403, "HIGH_RISK", "安全检测判定为高风险，拒绝发布")
    app.store.audit("apk_scanned", "admin", h._client_ip(),
                    "%s verdict=%s risk=%d" % (name, report["verdict"], report["riskScore"]))

    d = _update_dir(app)
    os.makedirs(d, exist_ok=True)
    filename = (app.cfg.get("update") or {}).get("file") or "muyu.apk"
    dst = os.path.join(d, filename)
    tmp = dst + ".upload"
    with open(tmp, "wb") as fh:
        fh.write(body)
    digest = hashlib.sha256(body).hexdigest()
    os.replace(tmp, dst)
    try:
        os.chmod(dst, 0o644)
    except OSError:
        pass
    meta = {
        "versionCode": code,
        "versionName": name,
        "size": len(body),
        "sha256": digest,
        "notes": notes,
        "publishedAt": int(time.time()),
        "signer": report.get("signature", {}).get("cn", ""),
        "signerFingerprint": report.get("signature", {}).get("sha256", ""),
        "securityVerdict": report.get("verdict", "unknown"),
        "riskScore": report.get("riskScore", 0),
    }
    with open(os.path.join(d, "version.json"), "w", encoding="utf-8") as fh:
        json.dump(meta, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    # 完整报告单独存，供后台页面 / MCP 查看（不放进 version.json，避免下发太多信息给客户端）
    report["scannedAt"] = int(time.time())
    report["versionCode"] = code
    report["versionName"] = name
    try:
        rp = os.path.join(app.cfg["state_dir"], "apk_report.json")
        tmp = rp + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(report, fh, ensure_ascii=False, indent=2, default=str)
        os.replace(tmp, rp)
        try:
            os.chmod(rp, 0o600)
        except OSError:
            pass
    except Exception as exc:
        app.logger.warning("保存安全报告失败：%s", exc)
    app.store.audit("publish_update", "admin", h._client_ip(),
                    f"{name}/{code} {len(body)}B {digest[:16]}")
    h._ok(release=meta, security=report)


def api_push(h, body: bytes) -> None:
    """把新版本推给客户端；force=True 时客户端不给「以后再说」。"""
    _authorize(h)
    app = h.app
    data = _json_body(h, body)
    if str(data.get("action") or "") == "clear":
        app.store.kv_del("push")
        app.store.audit("push_clear", "admin", h._client_ip())
        h._ok(push=None)
        return
    release = _read_release(app) or {}
    previous = app.store.kv_get("push") or {}
    history = app.store.kv_get("push_history") or []
    if data.get("reuse") and isinstance(previous, dict) and previous:
        # 「再推一次」：沿用上一次的版本与文案，只换一个时间戳。
        # 客户端的判据是 push.at > 本地已处理时间，所以换个 at 就会重新弹窗。
        code = int(previous.get("versionCode") or 0)
        message = str(previous.get("message") or "")
        force = bool(previous.get("force"))
        version_name = str(previous.get("versionName") or "")
        if code <= 0:
            raise AdminError(400, "NO_RELEASE", "还没有推送过，先推送一次")
        if data.get("message") is not None:
            message = str(data.get("message") or "").strip()[:300]
        if data.get("force") is not None:
            force = bool(data.get("force"))
    else:
        try:
            code = int(data.get("versionCode") or 0)
        except (TypeError, ValueError):
            code = 0
        if code <= 0:
            code = int(release.get("versionCode") or 0)
        if code <= 0:
            raise AdminError(400, "NO_RELEASE", "还没有发布过安装包，先上传一个")
        message = str(data.get("message") or "").strip()[:300]
        force = bool(data.get("force"))
        version_name = str(data.get("versionName") or release.get("versionName") or "")

    push = {
        "versionCode": code,
        "versionName": version_name,
        "message": message,
        "force": force,
        "at": int(time.time()),
        "round": int(previous.get("round") or 0) + 1 if code == int(previous.get("versionCode") or 0) else 1,
    }
    app.store.kv_set("push", push)
    history = [dict(x) for x in history if isinstance(x, dict)][-14:]
    history.append({k: push[k] for k in ("versionCode", "versionName", "message", "force", "at", "round")})
    app.store.kv_set("push_history", history[-15:])
    app.store.audit("push_update", "admin", h._client_ip(),
                    f"code={code} round={push['round']} force={force}"
                    + (" reuse=1" if data.get("reuse") else ""))
    h._ok(push=push)
