#!/usr/bin/env python3
"""密码 / 短信登录与注册（2.4.7，Beta）。

新的账号模型（用户 2026-12-05 指定）：
  * 注册：手机号 → 验证码 → 设密码（字母+数字）→ 建号，账号名默认就是手机号
  * 一个手机号只能有一个账号
  * 登录：默认密码登录
      - 输入 **用户名** + 密码 → 再验证手机号后四位（不发短信）
      - 输入 **手机号** + 密码 → 再校验短信验证码
      - 另有「验证码登录」：手机号 + 验证码，直接登录
  * 改密码：需要短信验证绑定的手机号
  * 改用户名：登录状态下直接改（查重）

⚠️ 客户端所有请求都要用私钥签名，而私钥只在激活信息里。密码登录没法还原私钥，
所以每次密码/短信登录都会**重新生成一对密钥**并把新激活信息发给客户端
（账号是单设备在线，旧密钥本来也会被踢下线，影响可控）。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import time
import unicodedata

import admin_web
import ec
import sms as sms_mod
def b64u_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def b64u_decode(text: str) -> bytes:
    pad = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + pad)

# ⚠️ 必须用 [0-9] 而不是 \d：Python 的 \d 匹配 Unicode 数字（全角 ０-９、
# 阿拉伯-印度数字等），会让「139 + 全角数字」这种写法通过校验，进而绕过
# 「一号码一账号」的唯一性（存进去是另一串字符）。2026-12-06 修。
PHONE_RE = re.compile(r"^1[3-9][0-9]{9}$")
PWD_RE = re.compile(r"^(?=.*[A-Za-z])(?=.*\d)[A-Za-z\d!@#$%^&*._-]{8,32}$")
USERNAME_RE = admin_web.USERNAME_RE
TICKET_TTL = 600
MAX_STEP2_TRIES = 5          # 手机号后四位只允许试 5 次，防 1 万种穷举
LOCK_FAILS = 8               # 同一账号连续失败 8 次锁 15 分钟
LOCK_SECONDS = 900

_ACCOUNT_FAIL: dict[str, list] = {}   # login -> [fails, lock_until]
_TICKET_USED: dict[str, int] = {}     # jti -> exp（一次性票据）
_TICKET_TRIES: dict[str, int] = {}    # jti -> 已试次数
_DUMMY_HASH = None                    # 不存在的账号也跑一次 PBKDF2，抹平响应时间

WEAK = {"12345678", "123456789", "password", "password1", "qwerty123",
        "abc12345", "a1234567", "11111111", "88888888", "admin123",
        "iloveyou", "woaini1314", "aa123456", "123456abc", "qwer1234"}



class PwdError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def _is_lan(ip: str, host: str = "") -> bool:
    from muyu_server import _is_lan_ip
    return _is_lan_ip(ip, host)


def _gate(app, key: str) -> None:
    """按部署的登录方式放行接口。

    * `sms`        模式：手机号 + 验证码登录、自助注册都可用 → 放行
    * `activation` 模式：账号 + 激活码登录；密码/验证码入口与注册一律 403，
      账号只能在后台建（开源部署默认走这条，不需要短信 AK）

    具体是哪种由 `auth_mode` 决定（配置在 config.json 的 auth 段，后台可改）。
    """
    import auth_mode
    if auth_mode.strict(app) and auth_mode.mode(app) != auth_mode.MODE_SMS:
        raise PwdError(403, "MODE_ACTIVATION",
                       "当前是激活码登录模式，请用账号 + 激活码登录")


def _phone(raw) -> str:
    # NFKC：全角数字（１３９…）先转成半角，避免同一号码两种写法各建一个账号
    p = unicodedata.normalize("NFKC", str(raw or ""))
    p = re.sub(r"[\s\-+]", "", p)
    if p.startswith("86"):
        p = p[2:]
    if not PHONE_RE.match(p):
        raise PwdError(400, "BAD_PHONE", "手机号格式不正确")
    return p


def _mask(p: str) -> str:
    """短信场景用：前 3 + 后 4。

    验证因子是短信码，后四位不构成答案，露出来反而方便用户确认短信发到哪。
    """
    return p[:3] + "****" + p[-4:] if len(p) == 11 else p


def _mask_no_tail(p: str) -> str:
    """后四位验证场景专用：**只露前 3 位，后四位必须藏住**。

    用户名登录的第二步就是让用户填手机号后四位，如果这里把后四位也显示出来，
    等于把答案印在题目上，这道验证就完全失效了（2026-12-06 修）。
    """
    return p[:3] + "********" if len(p) == 11 else p


def hash_password(pwd: str) -> str:
    salt = os.urandom(16)
    dk = hashlib.pbkdf2_hmac("sha256", pwd.encode(), salt, 120_000)
    return "pbkdf2$120000$%s$%s" % (
        base64.b64encode(salt).decode(), base64.b64encode(dk).decode())


def check_password(pwd: str, stored: str) -> bool:
    try:
        algo, iters, salt_b64, hash_b64 = stored.split("$")
        if algo != "pbkdf2":
            return False
        dk = hashlib.pbkdf2_hmac("sha256", pwd.encode(),
                                 base64.b64decode(salt_b64), int(iters))
        return hmac.compare_digest(base64.b64encode(dk).decode(), hash_b64)
    except Exception:
        return False


_TICKET_EXTRA: dict[str, tuple[str, int]] = {}


def _ticket(app, uid: int, stage: str, extra: str = "") -> str:
    """一次性票据。

    ⚠️ body 只是 base64，签名只防篡改、**不加密** —— 所以票据里绝不能放手机号
    这类敏感上下文（否则拿到票据 base64 解一下就全知道了）。敏感内容存服务端
    内存 `_TICKET_EXTRA`，票据只带 jti。
    """
    jti = secrets.token_hex(8)
    exp = int(time.time()) + TICKET_TTL
    if extra:
        if len(_TICKET_EXTRA) > 5000:          # 顺手清过期的，别无限涨
            now = int(time.time())
            for k in [k for k, v in _TICKET_EXTRA.items() if v[1] < now]:
                _TICKET_EXTRA.pop(k, None)
        _TICKET_EXTRA[jti] = (extra, exp)
    payload = json.dumps({"uid": uid, "stage": stage, "jti": jti, "exp": exp},
                         separators=(",", ":")).encode()
    body = b64u_encode(payload)
    sig = hmac.new(app.secret, body.encode(), hashlib.sha256).digest()
    return body + "." + b64u_encode(sig)


def _ticket_extra(t: dict) -> str:
    """取票据对应的服务端上下文（注册手机号等），票据里没有明文。"""
    v = _TICKET_EXTRA.get(str(t.get("jti") or ""))
    return v[0] if v else ""


def _read_ticket(app, ticket: str) -> dict:
    try:
        body, sig = str(ticket).split(".", 1)
        want = hmac.new(app.secret, body.encode(), hashlib.sha256).digest()
        if not hmac.compare_digest(b64u_decode(sig), want):
            raise ValueError("sig")
        data = json.loads(b64u_decode(body))
        if int(data.get("exp", 0)) < int(time.time()):
            raise ValueError("exp")
        return data
    except Exception:
        raise PwdError(401, "BAD_TICKET", "校验已过期，请重新登录")


def _consume(t: dict) -> None:
    """票据一次性：用掉的 jti 记到过期为止，重放直接拒。"""
    jti = str(t.get("jti") or "")
    if jti:
        _TICKET_USED[jti] = int(t.get("exp", 0))
        _TICKET_TRIES.pop(jti, None)
        _TICKET_EXTRA.pop(jti, None)


def _check_replay(t: dict) -> None:
    now = int(time.time())
    for k in [k for k, exp in _TICKET_USED.items() if exp < now]:
        _TICKET_USED.pop(k, None)
    jti = str(t.get("jti") or "")
    if jti and jti in _TICKET_USED:
        raise PwdError(401, "BAD_TICKET", "这一步已经用过了，请重新登录")


def _issue(app, h, uid: int) -> dict:
    """发会话 + 换一对新密钥，返回客户端需要的一切。"""
    from muyu_server import make_token
    user = app.store._conn().execute("SELECT * FROM users WHERE id=?", (int(uid),)).fetchone()
    d, point = ec.keygen()
    pub_b64 = base64.b64encode(ec.pub_to_bytes(point)).decode()
    app.store.set_pubkey(uid, pub_b64)
    activation = admin_web._activation(user["username"], d, point)

    sid = secrets.token_urlsafe(24)
    ttl = int(app.cfg["session_ttl_seconds"])
    device_id = ""      # 密码登录不走设备指纹绑定，单设备策略由会话撤销保证
    app.store.revoke_all_sessions(uid)
    expires_at = app.store.create_session(uid, sid, ttl, h._client_ip(),
                                          h.headers.get("User-Agent", "")[:120], device_id)
    token, _ = make_token(app.secret, uid, sid, ttl)
    count, rev = app.store.get_count(uid)
    return dict(token=token, expiresAt=expires_at,
                user={"name": user["username"], "count": count, "rev": rev},
                activation=activation,
                internal=bool(user["internal"]) if "internal" in user.keys() else False,
                clientIp=h._client_ip(),
                homeNet=_is_lan(h._client_ip(), h.headers.get("Host", "")),
                tlsPin=(app.tls_info or {}).get("pinned"))


def _pwd_ok(pwd: str, name: str, phone: str) -> tuple[bool, str]:
    if not PWD_RE.match(pwd):
        return False, "密码需 8-32 位，且同时包含字母和数字"
    if pwd.lower() in WEAK:
        return False, "这个密码太常见了，换一个"
    low = pwd.lower()
    if name and low == name.lower():
        return False, "密码不能和账号名一样"
    if phone and (low == phone or phone[-6:] in low):
        return False, "密码不能包含手机号"
    return True, ""


def _user_by_login(app, login: str):
    if PHONE_RE.match(login) or login in _special_phones(app):
        return app.store.user_by_phone(login)
    # 专属纯数字编号登录：只认 ASCII 0-9，避免 \d / isdigit 把全角数字当编号。
    # 编号与用户名、手机号一样走同一套密码 + 第二步校验，不做任何旁路。
    if re.fullmatch(r"[0-9]+", login):
        by_no = app.store.user_by_no(login)
        if by_no is not None:
            return by_no
    return app.store.user_by_name(login)


def _special_phones(app) -> list:
    """配置里的特殊测试号（不要求 11 位，例如 13900000000）。

    正式用户走「手机号 + 短信验证码」；特殊号走「手机号 + 密码 + MFA 码」，
    不真发短信（联调时不扣费、不依赖运营商）。号码列表在 config.json 的
    `special_login` 段，改完重启即生效。
    """
    raw = app.cfg.get("special_login") or []
    if isinstance(raw, str):
        raw = [raw]
    if isinstance(raw, dict):          # 兼容 {"13900000000": ...} 写法
        raw = list(raw.keys())
    return [str(x).strip() for x in raw if str(x).strip()]


def _special_mfa(app, phone: str) -> str:
    """特殊号对应的 MFA 码；不是特殊号返回空串。

    码由服务端密钥（state/secret.key）派生，**不在配置里存明文**：
    改 secret.key 即让全部特殊号 MFA 失效。固定码本身是第二因子，
    配合「第二步最多 5 次 + 账号锁定 + 审计」使用。
    """
    if not phone or phone not in _special_phones(app):
        return ""
    d = hmac.new(getattr(app, "secret", b"") or b"muyu-special",
                 ("special-mfa:" + phone).encode(), hashlib.sha256).digest()
    return "%06d" % (int.from_bytes(d[:4], "big") % 1000000)


def _mask_special(p: str) -> str:
    """特殊号提示：留前 3 位，其余打码（MFA 场景不需要看到全号）。"""
    return (p[:3] + "****") if len(p) >= 4 else p


def _lock_key(app, login: str) -> str:
    """锁定必须按账号(uid)，不能按用户输入的 login 字符串：
    同一个账号既可用用户名又可用手机号登录，按字符串记数会让攻击者
    两种写法交替，把 8 次限制变成 16 次（且被封 Identify 的是受害者）。
    """
    user = _user_by_login(app, login)
    return ("uid:%d" % user["id"]) if user is not None else ("login:" + login)


def _ip_sms_allow(app, ip: str) -> None:
    """发码类接口的 IP 级频控。只按手机号限流挡不住"换号群发"
    （攻击者每分钟换一个号，每号只发一条，手机号频控永远不触发），
    必须再叠一层按来源 IP 的每小时上限。复用 register 的窗口实现，
    让注册 / 验证码登录 / 改密码三个发码口共享同一份额度。
    """
    import register as reg_mod
    reg_mod._ip_allow(app, ip)


# ---------------------------------------------------------------- 登录

def pwd_login(h, body: bytes) -> None:
    app = h.app
    _gate(app, "password_login")
    ip = h._client_ip()
    if not app.auth_window.allow("ip:" + ip):
        raise PwdError(429, "RATE_LIMITED", "尝试过多，请稍后再试")
    data = h._parse_json(body)
    login = str(data.get("login") or "").strip()
    pwd = str(data.get("password") or "")
    if not login or not pwd:
        raise PwdError(400, "BAD_INPUT", "请填写账号和密码")

    global _DUMMY_HASH
    now = int(time.time())
    key = _lock_key(app, login)          # 按 uid，用户名/手机号两种写法共享计数
    st = _ACCOUNT_FAIL.get(key)
    if st and st[1] > now:
        raise PwdError(429, "LOCKED", "失败次数过多，请 %d 分钟后再试" % ((st[1] - now) // 60 + 1))

    user = _user_by_login(app, login)
    stored = app.store.pwd_hash(int(user["id"])) if user is not None else ""
    if not stored:
        # 账号不存在 / 没设密码：也跑一遍 PBKDF2，响应时间保持一致，防枚举
        if _DUMMY_HASH is None:
            _DUMMY_HASH = hash_password(secrets.token_hex(8))
        check_password(pwd, _DUMMY_HASH)
    ok_pwd = bool(stored) and check_password(pwd, stored)
    if not ok_pwd:
        app.bans.record_failure(ip)
        cnt = (st[0] + 1) if st and st[1] <= now else 1
        _ACCOUNT_FAIL[key] = [cnt, now + LOCK_SECONDS if cnt >= LOCK_FAILS else 0]
        app.store.audit("pwd_fail", login[:32], ip, "fails=%d" % cnt)
        raise PwdError(401, "BAD_PWD", "账号或密码不正确")
    _ACCOUNT_FAIL.pop(key, None)

    uid = int(user["id"])
    phone = str(user["phone"] or "")
    if not phone:
        raise PwdError(409, "NO_PHONE", "该账号还没绑定手机号，请让管理员在后台补上")

    # 特殊测试号（仅测试账号）：不发短信，第二步改用 MFA 码二次确认。
    # 普通账号完全不走这条分支，行为不变。
    if _special_mfa(app, phone):
        h._ok(stage="mfa", ticket=_ticket(app, uid, "mfa"),
              phoneMasked=_mask_special(phone), name=user["username"])
        return

    # ⚠️ 票据里**不放手机号**：body 只是 base64（签名只防篡改、不加密），
    # 带上 extra=phone 等于谁拿到 ticket 都能解出完整手机号。第二步按 uid 查库即可。
    if PHONE_RE.match(login) and login == phone:
        # 手机号登录：下一步校验短信验证码
        h._ok(stage="sms", ticket=_ticket(app, uid, "sms"),
              phoneMasked=_mask(phone), name=user["username"])
        return
    # 用户名登录：下一步只要手机号后四位 —— 掩码必须藏住后四位，否则等于给答案
    h._ok(stage="phone4", ticket=_ticket(app, uid, "phone4"),
          phoneMasked=_mask_no_tail(phone), name=user["username"])


def pwd_login2(h, body: bytes) -> None:
    app = h.app
    _gate(app, "password_login")
    data = h._parse_json(body)
    t = _read_ticket(app, data.get("ticket"))
    _check_replay(t)
    jti = str(t.get("jti") or "")
    tries = _TICKET_TRIES.get(jti, 0)
    if tries >= MAX_STEP2_TRIES:
        raise PwdError(429, "TOO_MANY", "这一步试得太多了，请重新登录")
    _TICKET_TRIES[jti] = tries + 1
    uid = int(t["uid"])
    stage = t["stage"]
    # 手机号从库里取（票据只带 uid，不再夹带明文手机号）
    user = app.store._conn().execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
    phone = str(user["phone"] or "") if user is not None else ""
    if user is None or not phone:
        raise PwdError(401, "BAD_TICKET", "账号信息已变更，请重新登录")

    if stage == "mfa":
        # 仅测试账号的特殊号：第二步是 MFA 码（不发短信），错一次记一次
        want = _special_mfa(app, phone)
        if not want:
            raise PwdError(401, "BAD_TICKET", "账号信息已变更，请重新登录")
        code = str(data.get("mfa") or data.get("code") or "").strip()
        if not re.match(r"^[0-9]{4,8}$", code):
            raise PwdError(400, "BAD_INPUT", "请输入 MFA 码")
        if not hmac.compare_digest(code, want):
            app.bans.record_failure(h._client_ip())
            app.store.audit("special_mfa_fail", user["username"], h._client_ip(),
                            "tries=%d" % (tries + 1))
            raise PwdError(401, "BAD_MFA", "MFA 码不正确")
    elif stage == "phone4":
        last4 = str(data.get("last4") or "").strip()
        if not re.match(r"^[0-9]{4}$", last4):
            raise PwdError(400, "BAD_INPUT", "请输入手机号后四位")
        if last4 != phone[-4:]:
            app.bans.record_failure(h._client_ip())
            raise PwdError(401, "BAD_LAST4", "手机号后四位不对")
    elif stage == "sms":
        code = str(data.get("code") or "").strip()
        ok, why = sms_mod.verify_code(app, phone, code)
        if not ok:
            raise PwdError(401, "BAD_CODE", why or "验证码不正确")
    else:
        raise PwdError(401, "BAD_TICKET", "校验状态不正确")

    app.bans.clear(h._client_ip())
    _consume(t)
    app.store.audit("pwd_login_ok", user["username"], h._client_ip(), "stage=%s" % stage)
    h._ok(**_issue(app, h, uid))


def sms_send(h, body: bytes) -> None:
    """验证码登录 / 改密码共用的发码口。"""
    app = h.app
    _gate(app, "password_login")
    data = h._parse_json(body)
    phone = _phone(data.get("phone"))
    # 短信轰炸很贵：同号 120 秒一条、每小时 5 条（和注册一致）
    ok, why = app.store.sms_rate(phone, 120, 5)
    if not ok:
        raise PwdError(429, "TOO_OFTEN", why)
    # 换号群发能绕过"按手机号"的频控：再叠一层按 IP 的每小时上限
    try:
        _ip_sms_allow(app, h._client_ip())
    except Exception as exc:
        from register import RegError
        if isinstance(exc, RegError):
            raise PwdError(429, "TOO_MANY", exc.message)
        raise
    if not sms_mod.send_code(app, phone, ""):
        if "FREQUENCY" in (sms_mod.LAST_ERROR or "").upper():
            raise PwdError(429, "TOO_OFTEN", "太频繁了，稍后再试")
        raise PwdError(502, "SMS_FAILED", "短信发送失败，请稍后再试")
    app.store.sms_rate_bump(phone)
    h._ok(ttl=300, phoneMasked=_mask(phone))


def sms_login(h, body: bytes) -> None:
    app = h.app
    _gate(app, "password_login")
    data = h._parse_json(body)
    phone = _phone(data.get("phone"))
    code = str(data.get("code") or "").strip()
    ok, why = sms_mod.verify_code(app, phone, code)
    if not ok:
        raise PwdError(401, "BAD_CODE", why or "验证码不正确")
    user = app.store.user_by_phone(phone)
    if user is None:
        raise PwdError(404, "NO_ACCOUNT", "这个手机号还没注册，先去注册")
    app.store.audit("sms_login_ok", user["username"], h._client_ip(), "")
    h._ok(**_issue(app, h, int(user["id"])))


# ---------------------------------------------------------------- 注册

def reg_check(h, body: bytes) -> None:
    """验证码通过后发一张 10 分钟票据，客户端拿它去设密码。"""
    app = h.app
    _gate(app, "register")
    data = h._parse_json(body)
    phone = _phone(data.get("phone"))
    code = str(data.get("code") or "").strip()
    ok, why = sms_mod.verify_code(app, phone, code)
    if not ok:
        raise PwdError(401, "BAD_CODE", why or "验证码不正确")
    if app.store.user_by_phone(phone) is not None:
        raise PwdError(409, "PHONE_TAKEN", "这个手机号已经注册过")
    h._ok(ticket=_ticket(app, 0, "reg", phone), phoneMasked=_mask(phone))


def reg_complete(h, body: bytes) -> None:
    app = h.app
    _gate(app, "register")
    data = h._parse_json(body)
    t = _read_ticket(app, data.get("ticket"))
    _check_replay(t)
    if t.get("stage") != "reg":
        raise PwdError(401, "BAD_TICKET", "请先完成手机号验证")
    phone = _ticket_extra(t)          # 服务端内存里取，票据本身不含手机号
    if not phone:
        raise PwdError(401, "BAD_TICKET", "校验已过期，请重新获取验证码")
    pwd = str(data.get("password") or "")
    good, why = _pwd_ok(pwd, phone, phone)
    if not good:
        raise PwdError(400, "BAD_PWD", why)
    if app.store.user_by_phone(phone) is not None:
        raise PwdError(409, "PHONE_TAKEN", "这个手机号已经注册过")

    name = str(data.get("username") or phone).strip() or phone
    if not USERNAME_RE.match(name):
        raise PwdError(400, "BAD_NAME", "账号名只能用字母、数字、下划线、点、横线")
    if app.store.user_by_name(name):
        raise PwdError(409, "NAME_TAKEN", "账号名已被占用，换一个")

    d, point = ec.keygen()
    pub_b64 = base64.b64encode(ec.pub_to_bytes(point)).decode()
    uid = app.store.create_user(name, pub_b64, phone=phone, note="手机注册")
    app.store.set_password(uid, hash_password(pwd))
    _consume(t)
    app.store.audit("register", name, h._client_ip(), "phone=%s" % _mask(phone))
    h._ok(**_issue(app, h, int(uid)))


# ---------------------------------------------------------------- 个人信息

def user_set_name(h, body: bytes) -> None:
    user, uid = h._signed_auth(body)
    data = h._parse_json(body)
    name = str(data.get("username") or "").strip()
    if not USERNAME_RE.match(name):
        raise PwdError(400, "BAD_NAME", "账号名只能用字母、数字、下划线、点、横线（2-32 位）")
    other = h.app.store.user_by_name(name)
    if other is not None and int(other["id"]) != int(uid):
        raise PwdError(409, "NAME_TAKEN", "这个账号名已经被占用")
    h.app.store.set_username(uid, name)
    h.app.store.audit("rename", name, h._client_ip(), "uid=%d" % uid)
    h._ok(username=name)


def user_pwd_send(h, body: bytes) -> None:
    user, uid = h._signed_auth(body)
    phone = str(user["phone"] or "")
    if not phone:
        raise PwdError(409, "NO_PHONE", "账号还没绑定手机号")
    ok, why = h.app.store.sms_rate(phone, 120, 5)
    if not ok:
        raise PwdError(429, "TOO_OFTEN", why)
    if not sms_mod.send_code(h.app, phone, ""):
        raise PwdError(502, "SMS_FAILED", "短信发送失败，请稍后再试")
    h.app.store.sms_rate_bump(phone)
    h._ok(phoneMasked=_mask(phone), ttl=300)


def user_pwd_change(h, body: bytes) -> None:
    user, uid = h._signed_auth(body)
    data = h._parse_json(body)
    phone = str(user["phone"] or "")
    code = str(data.get("code") or "").strip()
    pwd = str(data.get("password") or "")
    good, bad_why = _pwd_ok(pwd, str(user["username"]), phone)
    if not good:
        raise PwdError(400, "BAD_PWD", bad_why)
    ok, why = sms_mod.verify_code(h.app, phone, code)
    if not ok:
        raise PwdError(401, "BAD_CODE", why or "验证码不正确")
    h.app.store.set_password(uid, hash_password(pwd))
    h.app.store.audit("change_pwd", user["username"], h._client_ip(), "")
    h._ok(changed=True)


ROUTES = {
    ("POST", "/api/v1/auth/pwd"): pwd_login,
    ("POST", "/api/v1/auth/pwd/step2"): pwd_login2,
    ("POST", "/api/v1/auth/sms/send"): sms_send,
    ("POST", "/api/v1/auth/sms/login"): sms_login,
    ("POST", "/api/v1/register/check"): reg_check,
    ("POST", "/api/v1/register/complete"): reg_complete,
    ("POST", "/api/v1/user/name"): user_set_name,
    ("POST", "/api/v1/user/pwd/send"): user_pwd_send,
    ("POST", "/api/v1/user/pwd"): user_pwd_change,
}
