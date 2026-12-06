#!/usr/bin/env python3
"""短信通道（2.4.6）：注册验证码。

三条实现，配置里选一条：

  mock        本地调试用：验证码固定 123456，且接口把它一起返回（只在 sms.debug=true 时）
  aliyun      阿里云「普通短信」—— 自定义签名/模板、自己生成码、自己校验
              需要企业资质（个人开不了），配置 app_key/app_secret/sign_name/template_code
  smsbao      短信宝之类的简单 HTTP 网关 —— 个人可开，文案可改，签名需报备

**关于阿里云 PNVS（短信认证）**：个人实名能开，但文案和验证码都由阿里云托管，
拿不到码，也就没法"自行校验"。所以这里没有实现它 —— 要自定义内容就必须走普通短信。

发送失败不会抛异常给客户端细节，只记日志；调用方按"发不出去"处理即可。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid


def _percent(v: str) -> str:
    return urllib.parse.quote(str(v), safe="~")


def _aliyun_signature(params: dict, secret: str, method: str = "POST") -> str:
    """阿里云 RPC 签名（HMAC-SHA1），只用标准库，不引 SDK。"""
    items = sorted(params.items())
    canonical = "&".join("%s=%s" % (_percent(k), _percent(v)) for k, v in items)
    string_to_sign = "%s&%s&%s" % (method, _percent("/"), _percent(canonical))
    digest = hmac.new((secret + "&").encode(), string_to_sign.encode(), hashlib.sha1).digest()
    return base64.b64encode(digest).decode()


def _send_aliyun(cfg: dict, phone: str, code: str) -> None:
    params = {
        "AccessKeyId": cfg["app_key"],
        "Action": "SendSms",
        "Format": "JSON",
        "PhoneNumbers": phone,
        "RegionId": "cn-hangzhou",
        "SignName": cfg["sign_name"],
        "SignatureMethod": "HMAC-SHA1",
        "SignatureNonce": uuid.uuid4().hex,
        "SignatureVersion": "1.0",
        "TemplateCode": cfg["template_code"],
        "TemplateParam": json.dumps({"code": code}, ensure_ascii=False),
        "Timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "Version": "2017-05-25",
    }
    params["Signature"] = _aliyun_signature(params, cfg["app_secret"])
    # 必须用 %20 而不是 +，否则和签名时算的串对不上
    body = urllib.parse.urlencode(params, quote_via=urllib.parse.quote).encode()
    req = urllib.request.Request("https://dysmsapi.aliyuncs.com/", data=body,
                                 headers={"Content-Type": "application/x-www-form-urlencoded"})
    with urllib.request.urlopen(req, timeout=10) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    if data.get("Code") != "OK":
        raise RuntimeError("aliyun: %s %s" % (data.get("Code"), data.get("Message")))


def _send_smsbao(cfg: dict, phone: str, code: str) -> None:
    text = cfg.get("text") or "【木鱼】验证码 {code}，5 分钟内有效。请勿泄露。"
    content = text.replace("{code}", code)
    query = urllib.parse.urlencode({
        "u": cfg["user"], "p": cfg["pass"], "m": phone,
        "c": urllib.parse.quote(content),
    })
    url = "https://api.smsbao.com/sms?" + query
    with urllib.request.urlopen(url, timeout=10) as resp:
        raw = resp.read().decode("utf-8", "ignore").strip()
    if raw != "0":
        raise RuntimeError("smsbao: code=%s" % raw)


def _pnvs_call(cfg: dict, action: str, params: dict) -> dict:
    """号码认证服务（dypnsapi）RPC 调用：同一个 AK，只换 Action。"""
    p = {
        "AccessKeyId": cfg["app_key"],
        "Action": action,
        "Format": "JSON",
        "RegionId": "cn-hangzhou",
        "SignatureMethod": "HMAC-SHA1",
        "SignatureNonce": uuid.uuid4().hex,
        "SignatureVersion": "1.0",
        "Timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "Version": "2017-05-25",
    }
    p.update({k: v for k, v in params.items() if v not in (None, "")})
    p["Signature"] = _aliyun_signature(p, cfg["app_secret"])
    req = urllib.request.Request("https://dypnsapi.aliyuncs.com/",
                                 data=urllib.parse.urlencode(p, quote_via=urllib.parse.quote).encode(),
                                 headers={"Content-Type": "application/x-www-form-urlencoded"})
    try:
        with urllib.request.urlopen(req, timeout=12) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        # 4xx 也会带 JSON 错误体：读出来才知道是「号码不合法」还是「签名不对」
        raw = exc.read().decode("utf-8", "ignore")
        try:
            data = json.loads(raw)
        except Exception:
            raise RuntimeError("%s: HTTP %s %s" % (action, exc.code, raw[:120]))
    if data.get("Code") != "OK":
        raise RuntimeError("%s: %s %s" % (action, data.get("Code"), data.get("Message")))
    return data


def _send_pnvs(cfg: dict, phone: str) -> None:
    """短信认证：签名和模板用控制台赠送的，验证码由平台按 ##code## 生成并保管。

    注意 CodeLength 默认是 4 位，这里显式要 6 位，和客户端输入框对齐。
    """
    _pnvs_call(cfg, "SendSmsVerifyCode", {
        "PhoneNumber": phone,
        "SignName": cfg["sign_name"],
        "TemplateCode": cfg["template_code"],
        "TemplateParam": json.dumps({"code": "##code##", "min": "5"}),
        "CodeLength": int(cfg.get("code_length") or 6),
        "ValidTime": int(cfg.get("code_ttl") or 300),
        "CodeType": 1,
        "DuplicatePolicy": 1,
        "Interval": int(cfg.get("interval_sec") or 120),
        "ReturnVerifyCode": "false",
    })


def verify_pnvs(cfg: dict, phone: str, code: str) -> tuple[bool, str]:
    """短信认证的核验：接口调通不等于校验通过，只看 Model.VerifyResult。"""
    try:
        data = _pnvs_call(cfg, "CheckSmsVerifyCode", {
            "PhoneNumber": phone, "VerifyCode": code,
        })
    except Exception as exc:
        msg = str(exc)
        # 没有发过码 / 码不对 / 已过期，阿里云都回 isv.ValidateFail，这属于正常失败
        if "ValidateFail" in msg or "验证失败" in msg:
            return False, "验证码不正确或已过期"
        return False, "短信服务异常：%s" % msg
    model = data.get("Model") or {}
    if str(model.get("VerifyResult")) == "PASS":
        return True, ""
    return False, "验证码不正确或已过期"


LAST_ERROR = ""


def send_code(app, phone: str, code: str) -> bool:
    """按配置发一条验证码。返回是否真的发出去了（mock 也算成功）。"""
    cfg = (app.cfg.get("sms") or {})
    provider = (cfg.get("provider") or "mock").lower()
    try:
        if provider == "aliyun_pnvs":
            _send_pnvs(cfg, phone)
        elif provider == "aliyun":
            _send_aliyun(cfg, phone, code)
        elif provider == "smsbao":
            _send_smsbao(cfg, phone, code)
        else:
            app.logger.info("sms(mock) %s -> %s", phone, code)
        return True
    except Exception as exc:
        global LAST_ERROR
        LAST_ERROR = str(exc)
        app.logger.warning("短信发送失败(%s): %s", provider, exc)
        return False


def platform_verify(app) -> bool:
    """PNVS：验证码由阿里云生成与校验，本地不存码。"""
    return ((app.cfg.get("sms") or {}).get("provider") or "").lower() == "aliyun_pnvs"


def verify_code(app, phone: str, code: str) -> tuple[bool, str]:
    cfg = app.cfg.get("sms") or {}
    if platform_verify(app):
        return verify_pnvs(cfg, phone, code)
    return None, ""      # 本地校验由调用方处理


def debug_echo(app) -> bool:
    """mock 通道且开了 debug 时，把验证码一起返回给测试版客户端。"""
    cfg = (app.cfg.get("sms") or {})
    return (cfg.get("provider") or "mock").lower() == "mock" and bool(cfg.get("debug", True))
