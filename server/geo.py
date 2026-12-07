#!/usr/bin/env python3
"""IP 归属省份解析（只用于匹配池展示，不保存原始 IP 到池表）。

开源服务端在转发池数据时把客户端 IP 解析成省份，总服务端只存省份字符串。
使用 ipwho.is 的免费接口，中文返回；失败/内网返回空或「局域网」。
结果按 IP 缓存 24 小时，避免每次上报都请求外网。
"""
from __future__ import annotations

import ipaddress
import json
import threading
import time
import urllib.parse
import urllib.request

_CACHE: dict[str, tuple[str, float]] = {}
_LOCK = threading.Lock()
_TTL = 24 * 3600
_SUFFIXES = ("维吾尔自治区", "壮族自治区", "回族自治区", "特别行政区",
             "自治区", "省", "市")


def _private(ip: str) -> bool:
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return True
    return addr.is_private or addr.is_loopback or addr.is_link_local


def _normalize(region: str) -> str:
    s = (region or "").strip()
    for suf in _SUFFIXES:
        if s.endswith(suf):
            s = s[: -len(suf)]
            break
    return s[:16]


def province_for(ip: str) -> str:
    ip = str(ip or "").split("%", 1)[0]
    if not ip or _private(ip):
        return "局域网"
    now = time.time()
    with _LOCK:
        hit = _CACHE.get(ip)
        if hit and now - hit[1] < _TTL:
            return hit[0]
    out = ""
    try:
        url = "https://ipwho.is/%s?lang=zh-CN&fields=success,country,region" % urllib.parse.quote(ip)
        with urllib.request.urlopen(url, timeout=4) as resp:
            data = json.loads(resp.read(4096).decode("utf-8", "replace"))
        if data.get("success"):
            country = str(data.get("country") or "")
            region = _normalize(str(data.get("region") or ""))
            if country in ("中国", "China"):
                out = region or "中国"
            else:
                out = country or "境外"
    except Exception:
        out = ""
    if out:
        with _LOCK:
            _CACHE[ip] = (out, now)
            if len(_CACHE) > 1000:
                for k, (_, ts) in list(_CACHE.items()):
                    if now - ts >= _TTL:
                        _CACHE.pop(k, None)
    return out
