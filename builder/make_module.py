#!/usr/bin/env python3
"""把 Android 工具链 + 客户端源码打成一个「编译模块」zip，供后台上传。

产物结构（服务端只认 run.sh）：

    muju-module/
      run.sh             编译入口：run.sh <服务器地址> <输出APK路径>
      jdk/               精简 JDK（自带，不依赖宿主机）
      sdk/               Android SDK（platform + build-tools）
      gradle/            Gradle 发行版
      android/           客户端源码
      keystore.jks       自签密钥（签名稳定，可覆盖安装）

用法（在开发机上跑，需要已经装好 JDK / Android SDK / Gradle）：

    python3 builder/make_module.py \
        --jdk    /path/to/jdk-17 \
        --sdk    $ANDROID_HOME \
        --gradle /path/to/gradle-8.7 \
        --out    muyu-builder-module.zip

    # 只要源码 + 工具链，不要 Gradle 缓存（体积小一半，首次编译要联网下依赖）：
    python3 builder/make_module.py ... --no-cache

打出来的 zip 一般 600–900MB。传到后台「设置 → 安卓编译模块」即可。
"""
from __future__ import annotations

import argparse
import os
import shutil
import stat
import sys
import tempfile
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ANDROID_SRC = os.path.join(ROOT, "android")
MODULE_NAME = "muyu-module"

RUN_SH = r"""#!/bin/sh
# 编译入口：$1 = 服务器地址，$2 = 输出 APK 路径
# 环境变量 MUYU_TARGET: app（默认，游戏客户端）| admin（手机端管理后台）
set -e

DIR=$(cd "$(dirname "$0")" && pwd)
export JAVA_HOME="$DIR/jdk"
export ANDROID_HOME="$DIR/sdk"
export ANDROID_SDK_ROOT="$DIR/sdk"
export PATH="$JAVA_HOME/bin:$DIR/gradle/bin:$PATH"
export GRADLE_USER_HOME="$DIR/gradle-home"
export JAVA_TOOL_OPTIONS="-Dfile.encoding=UTF-8"

SERVER_URL="$1"
OUT_APK="$2"
TARGET="${MUYU_TARGET:-app}"
if [ -z "$SERVER_URL" ] || [ -z "$OUT_APK" ]; then
    echo "用法: run.sh <服务器地址> <输出APK路径>" >&2
    exit 2
fi

case "$TARGET" in
    app)   MODULE=":app";   APK_REL="app/build/outputs/apk/release/app-release.apk" ;;
    admin) MODULE=":admin"; APK_REL="admin/build/outputs/apk/release/admin-release.apk" ;;
    *) echo "MUYU_TARGET 只能是 app 或 admin，收到：$TARGET" >&2; exit 2 ;;
esac

cd "$DIR/android"
chmod +x ./gradlew 2>/dev/null || true

./gradlew "$MODULE:assembleRelease" \
    --no-daemon --console=plain \
    -Dorg.gradle.vfs.watch=false \
    -Pmuyu.serverUrl="$SERVER_URL" \
    -Pmuyu.lockServer=true \
    -Pandroid.injected.signing.store.file="$DIR/keystore.jks" \
    -Pandroid.injected.signing.store.password="muyu-module" \
    -Pandroid.injected.signing.key.alias="muyu" \
    -Pandroid.injected.signing.key.password="muyu-module"

APK="$DIR/android/$APK_REL"
if [ ! -f "$APK" ]; then
    echo "没找到编译产物 $APK_REL" >&2
    exit 3
fi
mkdir -p "$(dirname "$OUT_APK")"
cp "$APK" "$OUT_APK"
echo "APK 已输出到 $OUT_APK（$TARGET）"
"""


def _copy_tree(src: str, dst: str, skip_names: set) -> int:
    """复制目录，跳过不需要的（构建产物、缓存、VCS）。"""
    count = 0
    for dirpath, dirnames, filenames in os.walk(src):
        dirnames[:] = [d for d in dirnames if d not in skip_names]
        rel = os.path.relpath(dirpath, src)
        target_dir = os.path.join(dst, rel) if rel != "." else dst
        os.makedirs(target_dir, exist_ok=True)
        for name in filenames:
            if name in skip_names:
                continue
            src_file = os.path.join(dirpath, name)
            try:
                shutil.copy2(src_file, os.path.join(target_dir, name))
            except (OSError, shutil.SameFileError):
                continue
            count += 1
    return count


def _make_keystore(path: str) -> None:
    if os.path.isfile(path):
        return
    keytool = shutil.which("keytool")
    if not keytool:
        print("警告：找不到 keytool，跳过生成 keystore（模块里需要自带一份）", file=sys.stderr)
        return
    import subprocess
    subprocess.run([
        keytool, "-genkeypair", "-noprompt",
        "-keystore", path, "-storepass", "muyu-module", "-keypass", "muyu-module",
        "-alias", "muyu", "-keyalg", "RSA", "-keysize", "2048", "-validity", "36500",
        "-dname", "CN=muyu-module, O=muyu, C=CN",
    ], check=True, capture_output=True)


def build(jdk: str, sdk: str, gradle: str, out: str, with_cache: bool) -> None:
    if not os.path.isdir(ANDROID_SRC):
        sys.exit("找不到 android/ 源码目录：%s" % ANDROID_SRC)
    for label, path in (("JDK", jdk), ("Android SDK", sdk), ("Gradle", gradle)):
        if not os.path.isdir(path):
            sys.exit("%s 目录不存在：%s" % (label, path))

    staging = tempfile.mkdtemp(prefix="muyu-mod-")
    root = os.path.join(staging, MODULE_NAME)
    skip = {"build", ".gradle", "__pycache__", ".git", "node_modules"}

    try:
        print("复制 JDK…")
        _copy_tree(jdk, os.path.join(root, "jdk"), skip)
        print("复制 Android SDK…")
        _copy_tree(sdk, os.path.join(root, "sdk"),
                   skip | {"emulator", "system-images", "sources", "docs", "samples"})
        print("复制 Gradle…")
        _copy_tree(gradle, os.path.join(root, "gradle"), skip)
        print("复制客户端源码…")
        _copy_tree(ANDROID_SRC, os.path.join(root, "android"), skip)

        if with_cache:
            cache = os.path.expanduser("~/.gradle")
            if os.path.isdir(cache):
                print("复制 Gradle 依赖缓存（体积会大很多，但首次编译不用联网）…")
                _copy_tree(os.path.join(cache, "caches"), os.path.join(root, "gradle-home", "caches"),
                           skip | {"modules-2"} | {"transforms-3"})

        _make_keystore(os.path.join(root, "keystore.jks"))

        run_sh = os.path.join(root, "run.sh")
        with open(run_sh, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(RUN_SH)
        os.chmod(run_sh, os.stat(run_sh).st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

        print("打包 zip（这一步最慢）…")
        out_dir = os.path.dirname(os.path.abspath(out))
        os.makedirs(out_dir, exist_ok=True)
        tmp_zip = out + ".part"
        total = 0
        with zipfile.ZipFile(tmp_zip, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            for dirpath, _dirnames, filenames in os.walk(root):
                for name in filenames:
                    full = os.path.join(dirpath, name)
                    arc = os.path.relpath(full, staging)
                    # 可执行位要保住，否则 run.sh 解压后不能直接跑
                    info = zipfile.ZipInfo(arc)
                    mode = os.stat(full).st_mode
                    info.external_attr = (mode & 0xFFFF) << 16
                    info.compress_type = zipfile.ZIP_DEFLATED
                    with open(full, "rb") as src, zf.open(info, "w") as dst:
                        shutil.copyfileobj(src, dst, 1024 * 1024)
                    total += os.path.getsize(full)
            # run.sh 放最前面，方便检查
        os.replace(tmp_zip, out)
        print("完成：%s（原始 %.1f GB，压缩后 %.1f GB）"
              % (out, total / 1073741824, os.path.getsize(out) / 1073741824))
        print("把它传到后台「设置 → 安卓编译模块 → 上传并安装」即可。")
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def main() -> None:
    ap = argparse.ArgumentParser(description="打包安卓编译模块 zip")
    ap.add_argument("--jdk", required=True, help="JDK 17 目录")
    ap.add_argument("--sdk", required=True, help="Android SDK 目录（含 platforms / build-tools）")
    ap.add_argument("--gradle", required=True, help="Gradle 发行版目录（含 bin/gradle）")
    ap.add_argument("--out", default="muyu-builder-module.zip", help="输出 zip 路径")
    ap.add_argument("--no-cache", action="store_true",
                    help="不打包 Gradle 依赖缓存（体积小，但模块首次编译要联网）")
    args = ap.parse_args()
    build(args.jdk, args.sdk, args.gradle, args.out, not args.no_cache)


if __name__ == "__main__":
    main()
