#!/usr/bin/env python3
"""打一个「安卓编译模块」zip —— v2：只放源码 + 一个 py 入口，工具链云端拉。

产物结构：

    muyu-module/
      module.json        声明名字/版本/入口
      build.py           入口（就是 builder/module_entry.py）
      README.md          给人看的说明
      android/           客户端源码（不含 local.properties / build / .gradle）

打出来的 zip 一般十几 MB。传到后台「设置 → 安卓编译模块 → 上传」即可，
服务端会先检测包内容再解压；首次编译时模块自己下载 JDK / Android SDK / Gradle，
缓存到数据目录，之后每次编译只要 1–3 分钟。

用法：
    python3 builder/make_module.py --out muyu-builder-module-2.0.zip
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ANDROID_SRC = os.path.join(ROOT, "android")
ENTRY_SRC = os.path.join(ROOT, "builder", "module_entry.py")
MODULE_NAME = "muyu-module"
VERSION = "2.0"

SKIP_DIRS = {"build", ".gradle", "__pycache__", ".git", "node_modules", ".idea", "captures"}
SKIP_FILES = {"local.properties", ".DS_Store"}

README = """# 电子木鱼 · 安卓编译模块 %s

把它传到后台「设置 → 安卓编译模块 → 上传并安装」，服务端会先检测包内容，
再解压到数据目录。之后后台点「生成安装包」就会走**编译模式**：
服务器地址直接编进 APK，装完不用手填、也不给改。

## 里面有什么

```
module.json   声明名字/版本/入口
build.py      编译入口（服务端执行它）
android/      客户端源码
```

**不含** JDK / Android SDK / Gradle。首次编译时 `build.py` 会自己下载并缓存：

| 组件 | 来源 | 大约 |
|---|---|---|
| JDK 17 (Temurin) | api.adoptium.net | 180 MB |
| Android cmdline-tools + platform-34 + build-tools 34.0.0 | dl.google.com | 250 MB |
| Gradle %s | services.gradle.org | 130 MB |

第一次 5–15 分钟（看带宽），之后复用缓存，1–3 分钟。

## 国内网络慢怎么办

在服务端的容器环境变量里覆盖下载地址即可（也支持本地文件路径）：

```
MUYU_JDK_URL=https://mirrors.tuna.tsinghua.edu.cn/Adoptium/17/jdk/x64/linux/OpenJDK17U-jdk_x64_linux_hotspot_17.0.11_9.tar.gz
MUYU_GRADLE_URL=https://mirrors.cloud.tencent.com/gradle/gradle-8.7-bin.zip
MUYU_SDK_CMDLINE_URL=https://mirrors.cloud.tencent.com/AndroidSDK/commandlinetools-linux-11076708_latest.zip
MUYU_GRADLE_REPO=https://maven.aliyun.com/repository/public
```

## 签名

首次编译会在数据目录的 `builder-cache/keystore.jks` 生成一把密钥并**一直复用**，
所以同一台服务器编出来的包可以覆盖安装。换服务器/清缓存会换签名，
届时需要先卸载旧版本。

## 自己重新打包

```bash
python3 builder/make_module.py --out muyu-builder-module-%s.zip
```
""" % (VERSION, "8.7", VERSION)


def _zip_write(zf: zipfile.ZipFile, full: str, arc: str) -> None:
    info = zipfile.ZipInfo(arc)
    mode = os.stat(full).st_mode
    info.external_attr = (mode & 0xFFFF) << 16
    info.compress_type = zipfile.ZIP_DEFLATED
    info.date_time = (2026, 1, 1, 0, 0, 0)
    with open(full, "rb") as src, zf.open(info, "w") as dst:
        shutil.copyfileobj(src, dst, 1024 * 1024)


def build(out: str) -> None:
    if not os.path.isdir(ANDROID_SRC):
        sys.exit("找不到 android/ 源码目录：%s" % ANDROID_SRC)
    if not os.path.isfile(ENTRY_SRC):
        sys.exit("找不到入口脚本：%s" % ENTRY_SRC)

    staging = tempfile.mkdtemp(prefix="muyu-mod-")
    root = os.path.join(staging, MODULE_NAME)
    os.makedirs(root, exist_ok=True)
    try:
        print("写入入口与声明…")
        shutil.copy2(ENTRY_SRC, os.path.join(root, "build.py"))
        os.chmod(os.path.join(root, "build.py"), 0o755)
        meta = {
            "name": "muyu-android-builder",
            "version": VERSION,
            "entry": "build.py",
            "desc": "电子木鱼安卓编译模块：自动下载 JDK/SDK/Gradle 后现场编译 APK",
        }
        with open(os.path.join(root, "module.json"), "w", encoding="utf-8") as fh:
            json.dump(meta, fh, ensure_ascii=False, indent=2)
        with open(os.path.join(root, "README.md"), "w", encoding="utf-8", newline="\n") as fh:
            fh.write(README)

        print("复制客户端源码…")
        count = 0
        for dirpath, dirnames, filenames in os.walk(ANDROID_SRC):
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
            rel = os.path.relpath(dirpath, ANDROID_SRC)
            target_dir = os.path.join(root, "android", rel) if rel != "." else os.path.join(root, "android")
            os.makedirs(target_dir, exist_ok=True)
            for name in filenames:
                if name in SKIP_FILES or name.endswith((".jks", ".keystore")):
                    continue
                src = os.path.join(dirpath, name)
                if os.path.getsize(src) > 64 * 1024 * 1024:
                    print("  跳过超大文件：%s" % name)
                    continue
                shutil.copy2(src, os.path.join(target_dir, name))
                count += 1
        print("  源码文件 %d 个" % count)

        print("打包 zip…")
        os.makedirs(os.path.dirname(os.path.abspath(out)) or ".", exist_ok=True)
        tmp_zip = out + ".part"
        raw = 0
        with zipfile.ZipFile(tmp_zip, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
            for dirpath, _dirnames, filenames in os.walk(root):
                for name in filenames:
                    full = os.path.join(dirpath, name)
                    arc = os.path.relpath(full, staging).replace(os.sep, "/")
                    _zip_write(zf, full, arc)
                    raw += os.path.getsize(full)
        os.replace(tmp_zip, out)
        print("完成：%s" % out)
        print("  原始 %.1f MB → 压缩后 %.1f MB" % (raw / 1048576, os.path.getsize(out) / 1048576))
        print("  传到后台「设置 → 安卓编译模块 → 上传并安装」即可。")
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def main() -> None:
    ap = argparse.ArgumentParser(description="打包安卓编译模块 zip（v2，入口为 py）")
    ap.add_argument("--out", default="muyu-builder-module-%s.zip" % VERSION, help="输出 zip 路径")
    args = ap.parse_args()
    build(args.out)


if __name__ == "__main__":
    main()
