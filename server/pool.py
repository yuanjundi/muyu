#!/usr/bin/env python3
"""全网匹配池开关与配置。

只保存一个开关：客户端是否获准上传「用户名 + 历史功德」。
服务端始终接收（接收端不需要额外开关，池子空着也没意义），
但客户端上传必须同时满足：管理员勾选了 uploadEnabled，且用户在客户端明确同意。
"""
from __future__ import annotations

import json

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
