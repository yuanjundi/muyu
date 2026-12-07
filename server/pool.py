#!/usr/bin/env python3
"""全网匹配池开关与配置。

只保存一个开关：客户端是否获准上传「用户名 + 历史功德」。
服务端始终接收（接收端不需要额外开关，池子空着也没意义），
但客户端上传必须同时满足：管理员勾选了 uploadEnabled，且用户在客户端明确同意。
"""
from __future__ import annotations

import hashlib
import json
import re
import ssl
import threading
import urllib.request

KEY = "match_pool"


def _cfg(app) -> dict:
    c = app.cfg.get(KEY)
    return c if isinstance(c, dict) else {}


def settings(app) -> dict:
    c = _cfg(app)
    n, total, live = app.store.pool_stats()
    return {
        "uploadEnabled": bool(c.get("uploadEnabled", False)),
        "acceptEnabled": bool(c.get("acceptEnabled", True)),
        "members": n,
        "totalMerit": total,
        "totalLiveTaps": live,
    }


def source_id(app) -> str:
    """开源部署的唯一来源标识；同名用户在不同部署之间不会互相覆盖。"""
    c = _cfg(app)
    raw = str(c.get("source") or "").strip()
    if not raw:
        base = str(app.cfg.get("public_url") or app.cfg.get("server_name") or "open")
        raw = "docker-" + hashlib.sha256(base.encode("utf-8")).hexdigest()[:10]
    return (re.sub(r"[^A-Za-z0-9._-]", "", raw)[:64] or "open")


def forward_contribution(app, username: str, merit: int, live_taps: int, ip: str = "") -> None:
    """把一条池记录转发总服务端；失败只记日志，不影响本地请求。

    只有后台管理员勾选“允许上传”时才转发；未勾选绝不外发。
    """
    if not upload_enabled(app):
        return
    c = _cfg(app)
    url = str(c.get("forwardTo") or "").strip()
    if not url:
        return
    source = source_id(app)
    key = str(c.get("relayKey") or "").strip()

    def _run():
        try:
            from geo import province_for
            province = province_for(ip)
            data = json.dumps({"source": source, "username": str(username)[:32],
                               "merit": int(merit), "liveTaps": int(live_taps),
                               "province": province},
                              ensure_ascii=False).encode("utf-8")
            req = urllib.request.Request(url, data=data, method="POST")
            req.add_header("Content-Type", "application/json")
            req.add_header("X-Muyu-Source", source)
            if key:
                req.add_header("X-Muyu-Relay-Key", key)
            ctx = ssl._create_unverified_context() if bool(c.get("insecure", True)) \
                else ssl.create_default_context()
            with urllib.request.urlopen(req, timeout=5, context=ctx) as resp:
                resp.read(2048)
        except Exception as exc:
            app.logger.warning("pool forward failed: %s", str(exc)[:160])

    threading.Thread(target=_run, name="pool-forward", daemon=True).start()


def upload_enabled(app) -> bool:
    return bool(_cfg(app).get("uploadEnabled", False))


def accept_enabled(app) -> bool:
    return bool(_cfg(app).get("acceptEnabled", True))


def save(app, updates: dict) -> dict:
    """只接受两个布尔字段；其余配置一律不动。"""
    if not isinstance(updates, dict):
        return settings(app)
    import auth_mode
    cfg = app.cfg
    new = json.loads(json.dumps(cfg))
    pool = new.get(KEY)
    if not isinstance(pool, dict):
        pool = {}
        new[KEY] = pool
    for k in ("uploadEnabled", "acceptEnabled"):
        if k in updates:
            pool[k] = bool(updates[k])
    auth_mode._write_config(app, new)
    cfg.clear()
    cfg.update(new)
    return settings(app)
