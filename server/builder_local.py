#!/usr/bin/env python3
"""「安卓编译模块」管理 —— 后台上传一个 zip，服务端检测、解压、执行里面的 py。

模块形态（v2）
--------------
zip 里只要有一个 **Python 入口**，不再要求自带 JDK/SDK：

    muyu-module/
      module.json        可选，声明 entry / name / version
      build.py           入口：build.py <服务器地址> <输出APK路径>
      android/           客户端源码（含 gradlew）
      keystore.jks       签名密钥（要覆盖安装就必须固定）

工具链（JDK / Android SDK）由入口脚本在编译时从云端下载，缓存到数据目录，
第二次编译不再重复下载。模块 zip 于是从 600–900MB 降到十几 MB。

兼容旧模块：如果 zip 里只有 run.sh 没有 py，仍然按老方式执行（整包自带工具链）。

服务端只做三件事：**检测 zip 内容** → 安全解压 → 调入口，把 APK 读回来。
编不编得出来是模块自己的事，服务端不碰 Android 工具链。
"""
from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import zipfile

MODULE_DIRNAME = "builder-module"
CACHE_DIRNAME = "builder-cache"
MANIFEST_NAME = ".installed.json"
MODULE_META = "module.json"

# 入口候选，按优先级
ENTRY_CANDIDATES = ("build.py", "main.py", "run.sh")

BUILD_TIMEOUT = 2400                 # 40 分钟，首次要下 JDK+SDK
MAX_MODULE_BYTES = 3 * 1024 * 1024 * 1024
MAX_SINGLE_FILE = 512 * 1024 * 1024
MAX_FILE_COUNT = 20000
SUSPICIOUS_RATIO = 200               # 压缩比超过这个且解压后 > 64MB，当作压缩炸弹提醒
SUSPICIOUS_SIZE = 64 * 1024 * 1024


class ModuleError(Exception):
    def __init__(self, message: str, code: str = "MODULE_ERROR"):
        super().__init__(message)
        self.code = code


def _root(state_dir: str) -> str:
    return os.path.join(state_dir, MODULE_DIRNAME)


def _cache_dir(state_dir: str) -> str:
    return os.path.join(state_dir, CACHE_DIRNAME)


def _manifest(state_dir: str) -> str:
    return os.path.join(_root(state_dir), MANIFEST_NAME)


def _safe_member(name: str) -> bool:
    """挡路径穿越：绝对路径、盘符、.. 一律拒。"""
    if not name or name.startswith("/") or name.startswith("\\"):
        return False
    if ":" in name.split("/")[0]:
        return False
    parts = name.replace("\\", "/").split("/")
    return ".." not in parts


def _is_symlink(info: zipfile.ZipInfo) -> bool:
    mode = (info.external_attr >> 16) & 0o170000
    return mode == 0o120000


def _human(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return ("%d %s" % (n, unit)) if unit == "B" else ("%.1f %s" % (n, unit))
        n /= 1024.0
    return "%d B" % n


def inspect_zip(zip_path: str, list_limit: int = 200) -> dict:
    """只看不动：报出包里有什么、入口是哪个、有没有可疑内容。

    这是「上传前先看一眼」的接口，不写磁盘、不执行任何东西。
    """
    if not os.path.isfile(zip_path):
        raise ModuleError("文件不存在", "NO_FILE")
    size = os.path.getsize(zip_path)
    if size > MAX_MODULE_BYTES:
        raise ModuleError("模块包超过 3GB", "TOO_LARGE")
    if not zipfile.is_zipfile(zip_path):
        raise ModuleError("不是有效的 zip 文件", "BAD_ZIP")

    result = {
        "ok": True,
        "zipBytes": size,
        "zipText": _human(size),
        "fileCount": 0,
        "totalBytes": 0,
        "totalText": "",
        "entry": "",
        "entryKind": "",
        "pyFiles": [],
        "topLevel": [],
        "hasGradleWrapper": False,
        "hasKeystore": False,
        "hasAndroidSrc": False,
        "meta": {},
        "files": [],
        "warnings": [],
        "blocked": [],
    }
    names: list[str] = []
    with zipfile.ZipFile(zip_path) as zf:
        infos = [i for i in zf.infolist() if not i.is_dir()]
        if len(infos) > MAX_FILE_COUNT:
            raise ModuleError("模块里文件太多（%d 个）" % len(infos), "TOO_MANY_FILES")
        for info in infos:
            raw = info.filename.replace("\\", "/")
            if not _safe_member(raw):
                result["blocked"].append("非法路径：%s" % raw[:120])
                continue
            if _is_symlink(info):
                result["blocked"].append("符号链接：%s" % raw[:120])
                continue
            if info.file_size > MAX_SINGLE_FILE:
                result["blocked"].append("单文件过大：%s（%s）"
                                         % (raw[:80], _human(info.file_size)))
                continue
            if (info.file_size > SUSPICIOUS_SIZE and info.compress_size > 0
                    and info.file_size / info.compress_size > SUSPICIOUS_RATIO):
                result["warnings"].append("疑似压缩炸弹：%s（%s → %s）"
                                          % (raw[:80], _human(info.compress_size),
                                             _human(info.file_size)))
            names.append(raw)
            result["fileCount"] += 1
            result["totalBytes"] += info.file_size

        # 允许 zip 里套一层目录（打包习惯），剥掉后判断
        base = ""
        heads = {n.split("/")[0] for n in names}
        if len(heads) == 1:
            only = next(iter(heads))
            if all("/" in n for n in names):
                base = only + "/"
        rel = [n[len(base):] if base and n.startswith(base) else n for n in names]
        result["totalText"] = _human(result["totalBytes"])
        result["topLevel"] = sorted({n.split("/")[0] for n in rel})[:20]
        result["files"] = sorted(rel)[:list_limit]

        for n in rel:
            low = n.lower()
            if low.endswith(".py"):
                result["pyFiles"].append(n)
            if low.endswith("gradlew"):
                result["hasGradleWrapper"] = True
            if low.endswith((".jks", ".keystore")):
                result["hasKeystore"] = True
            if low.startswith("android/") or "/app/build.gradle" in low:
                result["hasAndroidSrc"] = True

        # module.json 里的声明（可选）
        meta_name = base + MODULE_META
        if meta_name in names:
            try:
                with zf.open(meta_name) as fh:
                    meta = json.loads(fh.read(64 * 1024).decode("utf-8", "replace"))
                if isinstance(meta, dict):
                    result["meta"] = {k: meta[k] for k in ("name", "version", "entry", "desc")
                                      if k in meta}
            except Exception:
                result["warnings"].append("module.json 解析失败，已忽略")

        # 入口：module.json 指定 → build.py → main.py → run.sh → 唯一的 py
        declared = str((result["meta"] or {}).get("entry") or "")
        candidates = ([declared] if declared else []) + list(ENTRY_CANDIDATES)
        for cand in candidates:
            if cand and cand in rel:
                result["entry"] = cand
                break
        if not result["entry"] and len(result["pyFiles"]) == 1:
            result["entry"] = result["pyFiles"][0]
        if result["entry"]:
            result["entryKind"] = "shell" if result["entry"].endswith(".sh") else "python"
        else:
            result["blocked"].append("没找到入口：需要 build.py（或 main.py / run.sh）在包根目录")

        if result["totalBytes"] > 200 * 1024 * 1024:
            result["warnings"].append(
                "包内有 %s 内容，如果自带 JDK/SDK 可以去掉——v2 模块由入口脚本自动下载"
                % _human(result["totalBytes"]))
        if result["entryKind"] == "shell" and not result["hasAndroidSrc"]:
            result["warnings"].append("旧式 run.sh 模块：需自带完整工具链")
        if result["entryKind"] == "shell" and not result["hasKeystore"]:
            result["warnings"].append("旧式模块包内没有 keystore，编出来的 APK 签名会变，无法覆盖安装")
        if result["entryKind"] == "python" and not result["hasAndroidSrc"] and result["pyFiles"]:
            result["warnings"].append("没发现 android/ 源码，入口需要自己想办法弄到工程")
        result["baseDir"] = base.rstrip("/")
        result["ok"] = not result["blocked"]
        return result


def status(state_dir: str) -> dict:
    """模块是否已安装、多大、入口是什么、什么时候装的。"""
    root = _root(state_dir)
    manifest = {}
    try:
        with open(_manifest(state_dir), "r", encoding="utf-8") as fh:
            manifest = json.load(fh)
    except Exception:
        manifest = {}
    entry = manifest.get("entry") or ""
    if not entry or not os.path.isfile(os.path.join(root, entry)):
        entry = ""
        for cand in ENTRY_CANDIDATES:
            if os.path.isfile(os.path.join(root, cand)):
                entry = cand
                break
    if not entry:
        return {"installed": False, "dir": root}
    size = 0
    files = 0
    for dirpath, _dirnames, filenames in os.walk(root):
        for name in filenames:
            files += 1
            try:
                size += os.path.getsize(os.path.join(dirpath, name))
            except OSError:
                pass
    kind = "shell" if entry.endswith(".sh") else "python"
    return {
        "installed": True,
        "dir": root,
        "size": size,
        "sizeText": _human(size),
        "fileCount": manifest.get("fileCount") or files,
        "entry": entry,
        "entryKind": kind,
        "name": manifest.get("name") or "",
        "version": manifest.get("version") or "",
        "installedAt": manifest.get("installedAt") or "",
        "cacheDir": _cache_dir(state_dir),
    }


def install(state_dir: str, zip_path: str) -> dict:
    """检测 → 安全解压 → 整体替换旧模块（失败不动旧的）。"""
    info = inspect_zip(zip_path)
    if not info["ok"]:
        raise ModuleError("；".join(info["blocked"]), "BAD_MODULE")

    base_prefix = (info["baseDir"] + "/") if info["baseDir"] else ""
    staging = tempfile.mkdtemp(prefix="muyu-mod-", dir=state_dir)
    try:
        with zipfile.ZipFile(zip_path) as zf:
            for zi in zf.infolist():
                if zi.is_dir():
                    continue
                raw = zi.filename.replace("\\", "/")
                if not _safe_member(raw) or _is_symlink(zi):
                    continue
                rel = raw[len(base_prefix):] if base_prefix and raw.startswith(base_prefix) else raw
                if not rel:
                    continue
                target = os.path.join(staging, rel)
                os.makedirs(os.path.dirname(target) or staging, exist_ok=True)
                with zf.open(zi) as src, open(target, "wb") as dst:
                    shutil.copyfileobj(src, dst, 1024 * 1024)

        entry = info["entry"]
        entry_path = os.path.join(staging, entry)
        if not os.path.isfile(entry_path):
            raise ModuleError("解压后找不到入口 %s" % entry, "NO_ENTRY")
        mode = os.stat(entry_path).st_mode
        os.chmod(entry_path, mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        gradlew = os.path.join(staging, "android", "gradlew")
        if os.path.isfile(gradlew):
            os.chmod(gradlew, os.stat(gradlew).st_mode | stat.S_IXUSR)

        root = _root(state_dir)
        old = root + ".old"
        if os.path.isdir(old):
            shutil.rmtree(old, ignore_errors=True)
        if os.path.isdir(root):
            os.rename(root, old)
        os.rename(staging, root)
        staging = None
        if os.path.isdir(old):
            shutil.rmtree(old, ignore_errors=True)

        manifest = {
            "installedAt": time.strftime("%Y-%m-%d %H:%M:%S"),
            "fileCount": info["fileCount"],
            "entry": entry,
            "name": (info["meta"] or {}).get("name", ""),
            "version": (info["meta"] or {}).get("version", ""),
            "zipBytes": info["zipBytes"],
        }
        with open(_manifest(state_dir), "w", encoding="utf-8") as fh:
            json.dump(manifest, fh, ensure_ascii=False)
        try:
            os.chmod(_manifest(state_dir), 0o600)
        except OSError:
            pass
        out = status(state_dir)
        out["inspect"] = {k: info[k] for k in ("fileCount", "totalBytes", "totalText",
                                              "warnings", "pyFiles", "hasKeystore",
                                              "hasAndroidSrc", "entry", "entryKind")}
        return out
    finally:
        if staging and os.path.isdir(staging):
            shutil.rmtree(staging, ignore_errors=True)


def remove(state_dir: str) -> None:
    root = _root(state_dir)
    if os.path.isdir(root):
        shutil.rmtree(root, ignore_errors=True)


def cache_usage(state_dir: str) -> dict:
    """下载缓存（JDK/SDK/Gradle）占了多少空间。"""
    root = _cache_dir(state_dir)
    size = 0
    files = 0
    for dirpath, _dirnames, filenames in os.walk(root):
        for name in filenames:
            files += 1
            try:
                size += os.path.getsize(os.path.join(dirpath, name))
            except OSError:
                pass
    return {"dir": root, "size": size, "sizeText": _human(size), "fileCount": files}


def clear_cache(state_dir: str) -> None:
    shutil.rmtree(_cache_dir(state_dir), ignore_errors=True)


def build(state_dir: str, server_url: str, out_apk: str, target: str = "app") -> dict:
    """跑模块入口编一个 APK。

    target: "app" = 游戏客户端，"admin" = 手机端管理后台。
    """
    st = status(state_dir)
    if not st["installed"]:
        raise ModuleError("没有安装编译模块", "NOT_INSTALLED")
    if target not in ("app", "admin"):
        raise ModuleError("target 只能是 app 或 admin", "BAD_TARGET")

    root = _root(state_dir)
    entry = st["entry"]
    cache = _cache_dir(state_dir)
    os.makedirs(cache, exist_ok=True)
    tmpdir = tempfile.mkdtemp(prefix="muyu-build-", dir=state_dir)
    env = dict(os.environ)
    env.update({
        "MUYU_SERVER_URL": server_url,
        "MUYU_OUT_APK": out_apk,
        "MUYU_MODULE_DIR": root,
        "MUYU_CACHE_DIR": cache,
        "MUYU_TARGET": target,
        "TMPDIR": tmpdir,
        "PYTHONUNBUFFERED": "1",
    })
    if entry.endswith(".sh"):
        cmd = [os.path.join(root, entry), server_url, out_apk]
    else:
        cmd = [sys.executable, "-u", os.path.join(root, entry), server_url, out_apk]
    started = time.time()
    try:
        proc = subprocess.run(cmd, cwd=root, capture_output=True, text=True,
                              timeout=BUILD_TIMEOUT, env=env)
        out = (proc.stdout or "") + (("\n" + proc.stderr) if proc.stderr else "")
        ms = int((time.time() - started) * 1000)
        if proc.returncode != 0:
            return {"ok": False, "ms": ms,
                    "error": "入口退出码 %d" % proc.returncode, "log": out[-4000:]}
        if not os.path.isfile(out_apk) or os.path.getsize(out_apk) < 100 * 1024:
            return {"ok": False, "ms": ms,
                    "error": "入口跑完了但没产出 APK", "log": out[-4000:]}
        return {"ok": True, "ms": ms, "error": "", "log": out[-4000:],
                "apkBytes": os.path.getsize(out_apk)}
    except subprocess.TimeoutExpired:
        return {"ok": False, "ms": int((time.time() - started) * 1000),
                "error": "编译超时（超过 %d 分钟）" % (BUILD_TIMEOUT // 60), "log": ""}
    except OSError as exc:
        return {"ok": False, "ms": int((time.time() - started) * 1000),
                "error": "无法执行 %s：%s" % (entry, exc), "log": ""}
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
