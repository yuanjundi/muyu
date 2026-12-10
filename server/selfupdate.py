#!/usr/bin/env python3
"""从 GitHub 拉取开源版更新：服务端代码 + 客户端/管理端 APK。

为什么要做「代码落地到 /data 再重启」而不是原地改镜像：
容器里 /app 属于镜像层，重建容器就没了；/data 是挂载卷，升级能留下。
所以流程是：下载 → 校验 → 解到 $DATA/server-live → 容器重启 → 入口脚本优先跑 server-live。

数据来源（都在 Release 附件里，公开仓库无需 token）：
    服务端   muyu-server-<版本>-docker.zip
    客户端   muyu-universal-v<版本>.apk
    管理端   muyu-admin-universal-v<版本>.apk

国内直连 GitHub 经常不通，所以每个下载都按 MIRRORS 顺序重试。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import threading
import time
import urllib.request
import zipfile

REPO = os.environ.get("MUYU_UPDATE_REPO") or "yuanjundi/muyu"
API = os.environ.get("MUYU_UPDATE_API") or ("https://api.github.com/repos/%s/releases/latest" % REPO)

# 下载加速前缀，按顺序尝试；空字符串表示直连
MIRRORS = [""]
for extra in (os.environ.get("MUYU_UPDATE_MIRRORS") or
              "https://ghproxy.net/,https://gh-proxy.com/,https://hub.gitmirror.com/"):
    for item in extra.split(","):
        item = item.strip().rstrip("/")
        if item and item not in MIRRORS:
            MIRRORS.append(item + "/")

UA = "muyu-server-selfupdate/1.0"
TIMEOUT = 25
SERVER_RE = re.compile(r"muyu-server-(\d+\.\d+\.\d+)-docker\.zip$")
CLIENT_RE = re.compile(r"muyu-universal-v(\d+\.\d+\.\d+)\.apk$")
# 管理端有时叫 muyu-admin-universal-v1.2.6.apk，有时不带 v，宽松一点
ADMIN_RE = re.compile(r"muyu-admin[a-z-]*v?(\d+\.\d+\.\d+)?\.apk$")

_lock = threading.Lock()
_state = {"lastCheck": 0, "latest": "", "error": "", "checked": False}


def current_version() -> str:
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "VERSION")
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return fh.read().strip()[:32]
    except OSError:
        return "0.0.0"


def _ver_tuple(v: str) -> tuple:
    out = []
    for part in re.split(r"[.\-+]", v.strip().lstrip("v")):
        out.append(int(part) if part.isdigit() else 0)
    while len(out) < 3:
        out.append(0)
    return tuple(out[:4])


def _get(url: str, timeout: float = TIMEOUT) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA,
                                               "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def _fetch_json(url: str) -> dict:
    data = json.loads(_get(url).decode("utf-8") or "{}")
    if not isinstance(data, dict):
        raise ValueError("接口返回不是对象")
    return data


def check(force: bool = False) -> dict:
    """问 GitHub 最新版是什么。结果缓存 10 分钟，避免反复打 API。"""
    with _lock:
        if (not force and _state["checked"]
                and time.time() - _state["lastCheck"] < 600):
            return dict(_state, current=current_version(),
                        hasUpdate=_ver_tuple(_state["latest"]) > _ver_tuple(current_version()))
        cur = current_version()
        try:
            rel = _fetch_json(API)
        except Exception as exc:
            _state.update({"error": "查不到最新版本：%s" % exc, "checked": True})
            return dict(_state, current=cur, hasUpdate=False)

        assets = rel.get("assets") if isinstance(rel.get("assets"), list) else []
        names = [str(a.get("name") or "") for a in assets]
        server_ver, server_url, apk = "", "", {}
        for a in assets:
            name = str(a.get("name") or "")
            url = str(a.get("browser_download_url") or "")
            m = SERVER_RE.search(name)
            if m and _ver_tuple(m.group(1)) > _ver_tuple(server_ver or "0"):
                server_ver, server_url = m.group(1), url
            if CLIENT_RE.search(name):
                apk["app"] = url
            if ADMIN_RE.search(name):
                apk["admin"] = url
        _state.update({
            "checked": True,
            "lastCheck": int(time.time()),
            "latest": server_ver,
            "tag": rel.get("tag_name") or "",
            "notes": (rel.get("body") or "")[:1500],
            "serverUrl": server_url,
            "apk": apk,
            "error": "" if server_ver else "Release 里没有服务端包",
            "names": names,
        })
        return dict(_state, current=cur,
                    hasUpdate=bool(server_ver) and _ver_tuple(server_ver) > _ver_tuple(cur))


def _download(url: str, dest: str, progress=None) -> None:
    """带镜像前缀重试的下载。"""
    errs = []
    for prefix in MIRRORS:
        target = url if not prefix else prefix + url
        try:
            req = urllib.request.Request(target, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=120) as resp, open(dest, "wb") as fh:
                total = int(resp.headers.get("Content-Length") or 0)
                got = 0
                while True:
                    chunk = resp.read(1024 * 256)
                    if not chunk:
                        break
                    fh.write(chunk)
                    got += len(chunk)
                    if progress and total:
                        progress(got * 100 // total)
            if os.path.getsize(dest) < 1024:
                raise IOError("文件太小")
            return
        except Exception as exc:
            errs.append("%s -> %s" % (target[:60], exc))
            if os.path.exists(dest):
                try:
                    os.remove(dest)
                except OSError:
                    pass
    raise RuntimeError("下载失败：" + "；".join(errs)[:400])


def apply_server(state_dir: str, info: dict | None = None) -> dict:
    """下载服务端包并解到 server-live，下一次重启生效。"""
    info = info or check(force=True)
    if not info.get("serverUrl"):
        return {"ok": False, "error": info.get("error") or "没有服务端包"}
    ver = info.get("latest") or "0"
    work = os.path.join(state_dir, "update")
    os.makedirs(work, exist_ok=True)
    zip_path = os.path.join(work, "server-%s.zip" % ver)
    _download(info["serverUrl"], zip_path)

    if not zipfile.is_zipfile(zip_path):
        return {"ok": False, "error": "下载到的不是 zip"}
    live = os.path.join(state_dir, "server-live")
    staging = tempfile.mkdtemp(prefix="srv-", dir=state_dir)
    got = []
    with zipfile.ZipFile(zip_path) as zf:
        for zi in zf.infolist():
            name = zi.filename.replace("\\", "/")
            if zi.is_dir() or not name.startswith(("server/", "builder/")):
                continue
            rel = name.split("/", 1)[1] if "/" in name else ""
            if not rel or ".." in rel.split("/"):
                continue
            target = os.path.join(staging, name)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with zf.open(zi) as src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst, 1024 * 1024)
            got.append(name)
    if not os.path.isfile(os.path.join(staging, "server", "muyu_server.py")):
        shutil.rmtree(staging, ignore_errors=True)
        return {"ok": False, "error": "包里没有 server/muyu_server.py"}

    new_live = live + ".new"
    old_live = live + ".prev"
    shutil.rmtree(new_live, ignore_errors=True)
    shutil.copytree(staging, new_live)
    shutil.rmtree(staging, ignore_errors=True)
    with open(os.path.join(new_live, "server", "VERSION"), "w", encoding="utf-8") as fh:
        fh.write(ver + "\n")
    shutil.rmtree(old_live, ignore_errors=True)
    if os.path.isdir(live):
        os.rename(live, old_live)
    os.rename(new_live, live)
    try:
        os.remove(zip_path)
    except OSError:
        pass
    return {"ok": True, "version": ver, "files": len(got), "dir": live,
            "needRestart": True}


def apply_apk(state_dir: str, info: dict | None = None) -> dict:
    """下载通用版客户端/管理端 APK，落到 $DATA/apk 并同步进当前运行目录。"""
    info = info or check(force=True)
    urls = info.get("apk") or {}
    if not urls:
        return {"ok": False, "error": "Release 里没有 APK"}
    apk_dir = os.path.join(state_dir, "apk")
    os.makedirs(apk_dir, exist_ok=True)
    done = {}
    for kind, filename in (("app", "muyu.apk"), ("admin", "admin.apk")):
        url = urls.get(kind)
        if not url:
            continue
        dest = os.path.join(apk_dir, filename)
        _download(url, dest)
        # 运行目录里的那份也换掉，下载接口立刻就能给出新版
        for base in (os.path.join(os.path.dirname(os.path.abspath(__file__)), "apk"),
                     os.path.join(os.path.dirname(os.path.abspath(__file__)), "..",
                                  "server", "apk")):
            target = os.path.abspath(os.path.join(base, filename))
            try:
                if os.path.isdir(os.path.dirname(target)):
                    shutil.copyfile(dest, target)
            except OSError:
                pass
        done[kind] = {"size": os.path.getsize(dest)}
    return {"ok": bool(done), "apk": done, "dir": apk_dir}


def restart_process(delay: float = 2.0) -> None:
    """重启容器里的服务进程：PID 1 退出后由 docker 的 restart 策略拉起。

    入口脚本会优先跑 $DATA/server-live，所以重启即完成切换。
    """
    def _bye():
        time.sleep(delay)
        os._exit(0)

    threading.Thread(target=_bye, daemon=True).start()


def auto_loop(state_dir: str, interval_hours: float = 24.0) -> None:
    """后台线程：定期检查，授权后自动更新服务端并重启。"""
    interval = max(1.0, interval_hours) * 3600
    time.sleep(120)                       # 启动后缓一会儿再查，别和启动抢带宽
    while True:
        try:
            info = check(force=True)
            if info.get("hasUpdate") and _auto_enabled(state_dir):
                res = apply_server(state_dir, info)
                if res.get("ok"):
                    apply_apk(state_dir, info)
                    restart_process()
                    return
        except Exception:
            pass
        time.sleep(interval)


def _auto_enabled(state_dir: str) -> bool:
    path = os.path.join(state_dir, "config.json")
    try:
        with open(path, "r", encoding="utf-8") as fh:
            cfg = json.load(fh)
        return bool((cfg.get("update") or {}).get("auto", True))
    except Exception:
        return True
