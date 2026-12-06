#!/usr/bin/env python3
"""注册（2.4.6）：手机号 + 短信验证码 + 用户名 → 建号并返回激活信息。

只在**测试版**客户端里露出入口（`BuildConfig.BETA`），正式版不显示。
身份模型沿用现有的一套：服务端生成 P-256 密钥对，返回 MUYU1.… 激活信息，
客户端存下来当私钥用，之后所有请求照旧签名，不引入第二套账号体系。

防刷：
  * 同手机号 60 秒一条、每天 5 条（store.sms_save）
  * 同 IP 每小时 10 条（本文件的 _ip_window）
  * 验证码错 5 次作废；5 分钟过期
"""
from __future__ import annotations

import base64
import hashlib
import re
import time
import unicodedata

import admin_web
import ec
import sms as sms_mod

# 同 auth_pwd：用 [0-9] 严格匹配，别让全角/阿拉伯-印度数字绕过「一号码一账号」
PHONE_RE = re.compile(r"^1[3-9][0-9]{9}$")
_IP_WINDOW: dict[str, tuple[int, int]] = {}
_IP_BUCKET = 3600


class RegError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def _phone(raw) -> str:
    p = unicodedata.normalize("NFKC", str(raw or ""))   # 全角数字先转半角
    p = re.sub(r"[\s\-+]", "", p)
    if p.startswith("86"):
        p = p[2:]
    if not PHONE_RE.match(p):
        raise RegError(400, "BAD_PHONE", "手机号格式不正确")
    return p


def _mask(p: str) -> str:
    return p[:3] + "****" + p[-4:]


def _gate(app, key: str) -> None:
    """注册口只在 `sms`（手机号 + 验证码）模式下开放。

    激活码模式下不允许自助注册，账号必须由后台创建后发激活码给用户。
    """
    import auth_mode
    if auth_mode.strict(app) and not auth_mode.can_register(app):
        raise RegError(403, "MODE_ACTIVATION",
                       "当前是激活码登录模式，不能自助注册，请联系管理员开通账号")


def _ip_allow(app, ip: str) -> None:
    limit = int((app.cfg.get("sms") or {}).get("ip_hourly") or 10)
    now = int(time.time())
    start, n = _IP_WINDOW.get(ip, (now, 0))
    if now - start >= _IP_BUCKET:
        start, n = now, 0
    if n >= limit:
        raise RegError(429, "TOO_MANY", "请求太频繁，稍后再试")
    _IP_WINDOW[ip] = (start, n + 1)


def _hash(code: str) -> str:
    return hashlib.sha256(("muyu-sms:" + code).encode()).hexdigest()


def send_code(h, body: bytes) -> None:
    _gate(h.app, "register")
    data = h._parse_json(body)
    phone = _phone(data.get("phone"))
    _ip_allow(h.app, h._client_ip())
    cfg = h.app.cfg.get("sms") or {}
    ttl = int(cfg.get("code_ttl") or 300)
    # mock 通道固定 123456，方便测试版直接走通
    provider = (cfg.get("provider") or "mock").lower()
    code = "123456" if provider == "mock" else "%06d" % (int.from_bytes(
        __import__("os").urandom(3), "big") % 1000000)

    interval = int(cfg.get("interval_sec") or 120)
    hourly = int(cfg.get("hourly_limit") or 5)

    if sms_mod.platform_verify(h.app):
        # 平台托管：码由阿里云生成，本地不存；但发送频率（120 秒 / 每小时 5 条）我们自己把关
        ok, why = h.app.store.sms_rate(phone, interval, hourly)
        if not ok:
            raise RegError(429, "TOO_OFTEN", why)
        if not sms_mod.send_code(h.app, phone, ""):
            # 阿里云自己的频控（同号 120 秒）也会拦，翻译成 429 而不是“服务挂了”
            if "FREQUENCY" in (sms_mod.LAST_ERROR or "").upper():
                raise RegError(429, "TOO_OFTEN", "太频繁了，稍后再试")
            raise RegError(502, "SMS_FAILED", "短信发送失败，请稍后再试")
        h.app.store.sms_rate_bump(phone)
        h._ok(ttl=ttl, phoneMasked=_mask(phone), code="", debug=False)
        return

    ok, why = h.app.store.sms_rate(phone, interval, hourly)
    if ok:
        ok, why = h.app.store.sms_save(phone, _hash(code), ttl,
                                       time.strftime("%Y-%m-%d"), interval, hourly)
    if not ok:
        raise RegError(429, "TOO_OFTEN", why)
    sent = sms_mod.send_code(h.app, phone, code)
    if not sent:
        raise RegError(502, "SMS_FAILED", "短信发送失败，请稍后再试")
    h.app.store.sms_rate_bump(phone)
    echo = sms_mod.debug_echo(h.app)
    h._ok(ttl=ttl, phoneMasked=_mask(phone),
          code=code if echo else "", debug=echo)


def register(h, body: bytes) -> None:
    _gate(h.app, "register")
    data = h._parse_json(body)
    phone = _phone(data.get("phone"))
    code = str(data.get("code") or "").strip()
    name = str(data.get("username") or "").strip()
    app = h.app

    if not re.match(r"^\d{6}$", code):
        raise RegError(400, "BAD_CODE", "验证码应为 6 位数字")
    if not admin_web.USERNAME_RE.match(name):
        raise RegError(400, "BAD_NAME", "账号只能由 2-32 位字母、数字、下划线、点、横线组成")

    if sms_mod.platform_verify(app):
        ok, why = sms_mod.verify_code(app, phone, code)
    else:
        ok, why = app.store.sms_verify(phone, _hash(code))
    if not ok:
        app.store.audit("register_fail", name, h._client_ip(), why)
        raise RegError(400, "BAD_CODE", why)

    if app.store.user_by_name(name):
        raise RegError(409, "NAME_TAKEN", "账号已存在，换一个")
    row = app.store._conn().execute(
        "SELECT username FROM users WHERE phone=?", (phone,)).fetchone()
    if row is not None:
        raise RegError(409, "PHONE_TAKEN", "这个手机号已经注册过（账号 %s）" % row["username"])

    d, point = ec.keygen()
    pub_b64 = base64.b64encode(ec.pub_to_bytes(point)).decode()
    uid = app.store.create_user(name, pub_b64, phone=phone, note="自助注册")
    activation = admin_web._activation(name, d, point)
    # 注册完直接给一个一次性验证码：客户端拿它 + 激活信息走标准登录，不用再去后台领
    otp = app.store.issue_otp(uid, ttl_seconds=admin_web.OTP_TTL)
    app.store.audit("register", name, h._client_ip(), "uid=%d phone=%s" % (uid, _mask(phone)))
    h._ok(username=name, activation=activation, otp=otp,
          phoneMasked=_mask(phone), uid=uid)


ROUTES = {
    ("POST", "/api/v1/register/sms"): send_code,
    ("POST", "/api/v1/register"): register,
}
