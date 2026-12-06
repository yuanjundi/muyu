#!/usr/bin/env python3
"""登录方式配置（开源部署用）

两种模式
--------
* `sms`        ：手机号 + 短信验证码登录，可自助注册。需要阿里云短信 AK。
* `activation` ：账号 + 激活码登录，**不能自助注册**，账号只能在后台建。

配置写在 `config.json`：

    {
      "auth": { "mode": "sms" },
      "sms":  { "provider": "aliyun_pnvs", "access_key_id": "...",
                "access_key_secret": "...", "sign_name": "...",
                "template_code": "...", "sdk_app_id": "..." }
    }

`auth.mode` 省略时按下面规则推断（不用改老配置文件也能跑）：
  * 配了短信 AK → `sms`
  * 没配         → `activation`（开源用户开箱可用，不必先申请短信服务）

后台改完写回 config.json 并同步内存，**不用重启**。
短信 AK 属于敏感信息，只落配置文件（600），不进数据库、不进日志。
"""
from __future__ import annotations

import json
import os
import tempfile

MODE_SMS = "sms"
MODE_ACTIVATION = "activation"
MODES = (MODE_SMS, MODE_ACTIVATION)

# 后台允许修改的短信字段（其余字段如 provider 由部署方自己决定）
SMS_EDITABLE = ("access_key_id", "access_key_secret", "sign_name",
                "template_code", "sdk_app_id", "provider", "debug")
SMS_SECRET_FIELDS = ("access_key_secret",)


def auth_cfg(app) -> dict:
    a = app.cfg.get("auth")
    return a if isinstance(a, dict) else {}


def sms_cfg(app) -> dict:
    c = app.cfg.get("sms")
    return c if isinstance(c, dict) else {}


def sms_ready(app) -> bool:
    """能否真的发出验证码。

    * 生产：`aliyun_pnvs` + AccessKeyId/Secret 齐全
    * 本地/测试：`mock` 通道（码固定，不发真实短信）也算可用，
      否则本地跑起来会被判定成「不能短信登录」而全盘走激活码，调试很别扭
    """
    c = sms_cfg(app)
    provider = str(c.get("provider") or "aliyun_pnvs").lower()
    if provider == "mock":
        return bool(c.get("debug", True))
    return bool(str(c.get("access_key_id") or "").strip()
                and str(c.get("access_key_secret") or "").strip())


def explicit(app) -> str:
    """配置文件里显式写的模式；没写返回空串。"""
    m = str(auth_cfg(app).get("mode") or "").strip().lower()
    return m if m in MODES else ""


def strict(app) -> bool:
    """是否按互斥规则执行（只有显式配置了 mode 才算）。

    没显式配置 = 兼容模式：密码/验证码登录和激活码登录**都放行**。
    这样老部署（config.json 里没有 auth 段）升级后行为完全不变，
    也不会把同时依赖两种登录的联调环境卡死；一旦后台点过开关，
    `auth.mode` 被写进配置，就变成严格互斥。
    """
    return explicit(app) != ""


def mode(app) -> str:
    """给客户端登录页用的推荐模式。"""
    m = explicit(app)
    if m:
        return m
    # 没显式配置：有短信通道就走短信，没有就回落到激活码（开源默认）
    return MODE_SMS if sms_ready(app) else MODE_ACTIVATION


def can_register(app) -> bool:
    """自助注册只在短信模式开放；激活码模式必须后台建号。"""
    return mode(app) == MODE_SMS


def public_info(app) -> dict:
    """给客户端登录页的公开信息（不暴露任何密钥）。"""
    m = mode(app)
    return {
        "mode": m,
        # 客户端据此决定显示「手机号 + 验证码」还是「激活码」
        "register": m == MODE_SMS,
        "smsReady": sms_ready(app),
    }


def masked_settings(app) -> dict:
    """后台展示用：AK 只露前 4 位，Secret 只回「是否已设置」。"""
    m = mode(app)
    c = sms_cfg(app)
    ak = str(c.get("access_key_id") or "")
    out = {
        "mode": m,
        "modeExplicit": str(auth_cfg(app).get("mode") or "") != "",
        "smsReady": sms_ready(app),
        "sms": {
            "provider": str(c.get("provider") or "aliyun_pnvs"),
            "access_key_id": (ak[:4] + "****" + ak[-2:]) if len(ak) >= 8 else ak,
            "access_key_secret_set": bool(str(c.get("access_key_secret") or "")),
            "sign_name": str(c.get("sign_name") or ""),
            "template_code": str(c.get("template_code") or ""),
            "sdk_app_id": str(c.get("sdk_app_id") or ""),
        },
    }
    return out


def _write_config(app, cfg: dict) -> None:
    """原子写回 config.json；先写临时文件再 os.replace，避免写一半断电变空文件。"""
    path = getattr(app, "cfg_path", "") or ""
    if not path or not os.path.isfile(path):
        raise RuntimeError("找不到配置文件，无法保存")
    d = os.path.dirname(os.path.abspath(path)) or "."
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".config-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(cfg, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        os.chmod(tmp, 0o600)          # 里面有 AK Secret，权限收紧
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def save(app, mode_value: str | None = None, sms_updates: dict | None = None) -> dict:
    """保存设置。返回保存后的（脱敏）状态。

    * `sms_updates` 里值为空串表示「不改这一项」，避免前端每次都把脱敏后的值回传。
    * 切到 `sms` 模式要求 AK 齐备，否则抛 ValueError（由调用方转 400）。
    """
    cfg = app.cfg
    new = json.loads(json.dumps(cfg))      # 深拷贝，避免改一半失败留脏数据

    auth = new.get("auth")
    if not isinstance(auth, dict):
        auth = {}
        new["auth"] = auth

    sms = new.get("sms")
    if not isinstance(sms, dict):
        sms = {}
        new["sms"] = sms

    if sms_updates:
        for k in SMS_EDITABLE:
            if k not in sms_updates:
                continue
            v = sms_updates.get(k)
            v = "" if v is None else str(v).strip()
            if v == "":
                continue                    # 空 = 不改
            sms[k] = v
        if "provider" not in sms:
            sms["provider"] = "aliyun_pnvs"

    target = (mode_value or "").strip().lower()
    if target:
        if target not in MODES:
            raise ValueError("登录方式只能是 sms 或 activation")
        auth["mode"] = target

    # 用临时 app 视图判断，避免先写盘再发现不可用
    probe = type("P", (), {"cfg": new})()
    if mode(probe) == MODE_SMS and not sms_ready(probe):
        raise ValueError("还没填好阿里云短信 AK，不能开启手机验证码登录")

    _write_config(app, new)
    # 内存同步：直接替换字段，服务立即按新配置工作
    cfg.clear()
    cfg.update(new)
    return masked_settings(app)
