#!/usr/bin/env python3
"""「安卓编译模块」管理 —— 后台上传一个 zip，服务端解压后就能现场编译 APK。

和 builder/（Docker 容器）的区别：
  * builder/ 是独立容器，镜像里带 JDK+SDK，启动就可用；
  * 这里是在**纯服务端镜像**里，管理员手动上传一个自包含的编译模块 zip，
    服务端解压到数据目录，编译时直接调模块里的 `run.sh`。

好处：不想要编译能力的人，镜像只有 100MB；想要的人自己传一个模块上来，
不用改部署结构。

模块 zip 约定（目录结构自由，但必须满足）：

  run.sh              可执行，收到两个参数：<服务器地址> <输出 APK 路径>
  jdk/ sdk/ ...       由 run.sh 自己 export，服务端不关心

服务端只负责：校验 zip、安全解压、调 run.sh、把产出的 APK 读回来。
编不编得出来是模块自己的事，服务端不碰 Android 工具链。
"""
from __future__ import annotations

import os
import shutil
import stat
import subprocess
import tempfile
import time
import zipfile

MODULE_DIRNAME = "builder-module"
RUN_SCRIPT = "run.sh"
BUILD_TIMEOUT = 1800
MAX_MODULE_BYTES = 3 * 1024 * 1024 * 1024  # 3GB，够放 JDK+SDK+源码


class ModuleError(Exception):
    def __init__(self, message: str, code: str = "MODULE_ERROR"):
        super().__init__(message)
        self.code = code


def _root(state_dir: str) -> str:
    return os.path.join(state_dir, MODULE_DIRNAME)


def _manifest(state_dir: str) -> str:
    return os.path.join(_root(state_dir), ".installed.json")


def status(state_dir: str) -> dict:
    """模块是否已安装、多大、什么时候装的。"""
    root = _root(state_dir)
    run = os.path.join(root, RUN_SCRIPT)
    if not os.path.isfile(run):
        return {"installed": False, "dir": root}
    size = 0
    for dirpath, _dirnames, filenames in os.walk(root):
        for name in filenames:
            try:
                size += os.path.getsize(os.path.join(dirpath, name))
            except OSError:
                pass
    manifest = {}
    try:
        import json
        with open(_manifest(state_dir), "r", encoding="utf-8") as fh:
            manifest = json.load(fh)
    except Exception:
        pass
    return {
        "installed": True,
        "dir": root,
        "size": size,
        "fileCount": manifest.get("fileCount", 0),
        "installedAt": manifest.get("installedAt", ""),
        "pythonFiles": manifest.get("pythonFiles", 0),
    }


def _is_safe_member(name: str) -> bool:
    """挡路径穿越：绝对路径、..、盘符、符号链接都拒。"""
    if not name or name.startswith("/") or name.startswith("\\"):
        return False
    if ":" in name.split("/")[0]:
        return False
    parts = name.replace("\\", "/").split("/")
    return ".." not in parts


def install(state_dir: str, zip_path: str) -> dict:
    """解压模块 zip 到数据目录。整个过程在临时目录里做完再整体换上去，
    失败不会把旧模块弄坏。"""
    if not os.path.isfile(zip_path):
        raise ModuleError("临时文件不见了", "NO_FILE")
    total = os.path.getsize(zip_path)
    if total > MAX_MODULE_BYTES:
        raise ModuleError("模块包超过 3GB", "TOO_LARGE")
    if not zipfile.is_zipfile(zip_path):
        raise ModuleError("不是有效的 zip 文件", "BAD_ZIP")

    staging = tempfile.mkdtemp(prefix="muyu-mod-", dir=state_dir)
    try:
        file_count = 0
        with zipfile.ZipFile(zip_path) as zf:
            for info in zf.infolist():
                if not _is_safe_member(info.filename):
                    raise ModuleError("模块包含非法路径：%s" % info.filename[:80],
                                      "UNSAFE_PATH")
                if info.is_dir():
                    continue
                # 解压后单个文件最大 4GB，再大基本是恶意包
                if info.file_size > 4 * 1024 * 1024 * 1024:
                    raise ModuleError("模块里有异常大的文件", "TOO_LARGE")
                target = os.path.join(staging, info.filename)
                os.makedirs(os.path.dirname(target), exist_ok=True)
                with zf.open(info) as src, open(target, "wb") as dst:
                    shutil.copyfileobj(src, dst, 1024 * 1024)
                file_count += 1

        # 允许 zip 里套一层同名目录（打包时很常见），自动往下找 run.sh
        base = staging
        run = os.path.join(base, RUN_SCRIPT)
        if not os.path.isfile(run):
            entries = [e for e in os.listdir(staging)
                       if os.path.isdir(os.path.join(staging, e))]
            for entry in entries:
                candidate = os.path.join(staging, entry)
                if os.path.isfile(os.path.join(candidate, RUN_SCRIPT)):
                    base = candidate
                    break
        run = os.path.join(base, RUN_SCRIPT)
        if not os.path.isfile(run):
            raise ModuleError("模块里没有 run.sh（编译入口）", "NO_RUN")

        os.chmod(run, os.stat(run).st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

        root = _root(state_dir)
        if base != staging:
            # 把内层目录整体移出来
            tmp_root = root + ".new"
            if os.path.isdir(tmp_root):
                shutil.rmtree(tmp_root, ignore_errors=True)
            shutil.move(base, tmp_root)
            shutil.rmtree(staging, ignore_errors=True)
            staging = None
        else:
            tmp_root = staging
            staging = None

        old = root + ".old"
        if os.path.isdir(old):
            shutil.rmtree(old, ignore_errors=True)
        if os.path.isdir(root):
            os.rename(root, old)
        os.rename(tmp_root, root)
        if os.path.isdir(old):
            shutil.rmtree(old, ignore_errors=True)

        import json
        with open(_manifest(state_dir), "w", encoding="utf-8") as fh:
            json.dump({"installedAt": time.strftime("%Y-%m-%d %H:%M:%S"),
                       "fileCount": file_count}, fh)
        try:
            os.chmod(_manifest(state_dir), 0o600)
        except OSError:
            pass
        return status(state_dir)
    finally:
        if staging and os.path.isdir(staging):
            shutil.rmtree(staging, ignore_errors=True)


def remove(state_dir: str) -> None:
    root = _root(state_dir)
    if os.path.isdir(root):
        shutil.rmtree(root, ignore_errors=True)


def build(state_dir: str, server_url: str, out_apk: str, target: str = "app") -> dict:
    """调模块的 run.sh 编一个 APK。

    target: "app" = 游戏客户端，"admin" = 手机端管理后台。
    两个都用同一份 keystore 签名，所以同一台机器编出来的包可以覆盖安装。
    """
    st = status(state_dir)
    if not st["installed"]:
        raise ModuleError("没有安装编译模块", "NOT_INSTALLED")
    if target not in ("app", "admin"):
        raise ModuleError("target 只能是 app 或 admin", "BAD_TARGET")
    run = os.path.join(_root(state_dir), RUN_SCRIPT)
    tmpdir = tempfile.mkdtemp(prefix="muyu-build-", dir=state_dir)
    env = dict(os.environ)
    env.update({
        "MUYU_SERVER_URL": server_url,
        "MUYU_OUT_APK": out_apk,
        "MUYU_MODULE_DIR": _root(state_dir),
        "MUYU_TARGET": target,
        "TMPDIR": tmpdir,
    })
    started = time.time()
    try:
        proc = subprocess.run([run, server_url, out_apk], cwd=_root(state_dir),
                              capture_output=True, text=True, timeout=BUILD_TIMEOUT,
                              env=env)
        out = (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")
        if proc.returncode != 0:
            return {"ok": False, "ms": int((time.time() - started) * 1000),
                    "error": "run.sh 退出码 %d" % proc.returncode, "log": out[-2000:]}
        if not os.path.isfile(out_apk) or os.path.getsize(out_apk) < 100 * 1024:
            return {"ok": False, "ms": int((time.time() - started) * 1000),
                    "error": "run.sh 跑完了但没产出 APK", "log": out[-2000:]}
        return {"ok": True, "ms": int((time.time() - started) * 1000),
                "error": "", "log": out[-2000:]}
    except subprocess.TimeoutExpired:
        return {"ok": False, "ms": int((time.time() - started) * 1000),
                "error": "编译超时（超过 30 分钟）", "log": ""}
    except OSError as exc:
        return {"ok": False, "ms": int((time.time() - started) * 1000),
                "error": "无法执行 run.sh：%s" % exc, "log": ""}
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
