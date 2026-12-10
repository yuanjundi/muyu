#!/usr/bin/env python3
"""电子木鱼 · 编译模块入口（v2）

服务端会这样调它：

    python3 build.py <服务器地址> [输出APK路径]

可用环境变量：
    MUYU_TARGET        app（默认，游戏客户端）| admin（手机端管理后台）
    MUYU_CACHE_DIR     工具链缓存目录（由服务端提供，跨次编译复用）
    MUYU_MODULE_DIR    模块目录（你正待着的这个目录）
    MUYU_SERVER_URL    同第一个参数
    MUYU_OUT_APK       同第二个参数

工具链不随包分发，首次编译时从云端下载并缓存：
    JDK 17      Adoptium Temurin
    Android SDK Google commandline-tools + platforms/build-tools
    Gradle 8.7  services.gradle.org

国内网络慢的话，可以覆盖这几个地址（服务端 process 环境里设即可）：
    MUYU_JDK_URL            直接指向 jdk tar.gz
    MUYU_GRADLE_URL         直接指向 gradle-bin.zip
    MUYU_SDK_CMDLINE_URL    直接指向 commandlinetools zip
    MUYU_GRADLE_REPO        依赖仓库镜像，默认 https://maven.aliyun.com/repository/public

只用 Python 标准库，不需要 pip 装任何东西。
"""
from __future__ import annotations

import os
import platform
import shutil
import stat
import subprocess
import sys
import tarfile
import time
import urllib.request
import zipfile

JDK_VER = "17"
GRADLE_VER = "8.7"
SDK_PLATFORM = os.environ.get("MUYU_SDK_PLATFORM") or "android-34"
SDK_BUILD_TOOLS = os.environ.get("MUYU_SDK_BUILD_TOOLS") or "34.0.0"
KEYSTORE_PASS = "muyu-module"
KEYSTORE_ALIAS = "muyu"

HERE = os.path.dirname(os.path.abspath(__file__))


def log(msg: str) -> None:
    print("[muyu-module] %s" % msg, flush=True)


def die(msg: str, code: int = 1) -> None:
    print("[muyu-module] 错误：%s" % msg, file=sys.stderr, flush=True)
    raise SystemExit(code)


def _arch() -> str:
    m = platform.machine().lower()
    if m in ("aarch64", "arm64"):
        return "aarch64"
    return "x64"


def _download(url: str, dst: str) -> None:
    """下载到 dst.part 再改名。慢速国际链路要留足超时，失败重试 3 次。"""
    if os.path.isfile(dst) and os.path.getsize(dst) > 1024 * 1024:
        log("已有缓存：%s（%d MB）" % (os.path.basename(dst),
                                     os.path.getsize(dst) // 1048576))
        return
    os.makedirs(os.path.dirname(dst) or ".", exist_ok=True)
    part = dst + ".part"
    last_err = None
    for attempt in range(1, 4):
        try:
            log("下载（第 %d 次）%s" % (attempt, url))
            req = urllib.request.Request(url, headers={"User-Agent": "muyu-builder/2.0"})
            started = time.time()
            with urllib.request.urlopen(req, timeout=300) as resp, open(part, "wb") as fh:
                total = int(resp.headers.get("Content-Length") or 0)
                got = 0
                last = 0.0
                while True:
                    chunk = resp.read(1024 * 512)
                    if not chunk:
                        break
                    fh.write(chunk)
                    got += len(chunk)
                    now = time.time()
                    if now - last > 10:
                        last = now
                        pct = ("%.0f%%" % (got * 100.0 / total)) if total else "?"
                        speed = got / max(now - started, 1) / 1048576
                        log("  %d MB / %s（%.1f MB/s）" % (got // 1048576, pct, speed))
            if total and os.path.getsize(part) != total:
                raise IOError("下载不完整：%d/%d 字节" % (os.path.getsize(part), total))
            os.replace(part, dst)
            log("下载完成：%s（%d MB）" % (os.path.basename(dst), os.path.getsize(dst) // 1048576))
            return
        except Exception as exc:                      # 网络问题就重试
            last_err = exc
            log("下载失败：%s" % exc)
            try:
                os.remove(part)
            except OSError:
                pass
            if attempt < 3:
                time.sleep(5 * attempt)
    die("下载失败（重试 3 次仍不行）：%s\n可以设 MUYU_JDK_URL / MUYU_GRADLE_URL / "
        "MUYU_SDK_CMDLINE_URL 指向国内镜像。" % last_err)


def _extract_tar(archive: str, dest: str) -> None:
    os.makedirs(dest, exist_ok=True)
    with tarfile.open(archive, "r:*") as tf:
        tf.extractall(dest)


def _extract_zip(archive: str, dest: str) -> None:
    os.makedirs(dest, exist_ok=True)
    with zipfile.ZipFile(archive) as zf:
        zf.extractall(dest)


def _find_dir(root: str, marker: str) -> str:
    """在 root 下找第一个含 marker 的子目录（解压后的顶层目录名不固定）。"""
    direct = os.path.join(root, marker)
    if os.path.exists(direct):
        return root
    for name in sorted(os.listdir(root)):
        cand = os.path.join(root, name)
        if os.path.isdir(cand) and os.path.exists(os.path.join(cand, marker)):
            return cand
    return ""


def _download_any(urls, dst: str) -> None:
    """按顺序试多个下载源，第一个成功就停。

    国内网络下 api.adoptium.net / services.gradle.org 经常直接不通（连了也是 0 字节），
    所以默认先走国内镜像，环境变量指定的地址永远排第一。
    """
    errs = []
    for url in urls:
        if not url:
            continue
        try:
            _download(url, dst)
            return
        except SystemExit:
            raise
        except Exception as exc:
            errs.append("%s -> %s" % (url, exc))
            log("换下一个源…")
    die("所有下载源都失败：\n  " + "\n  ".join(errs))


def ensure_jdk(cache: str) -> str:
    jdk = os.path.join(cache, "jdk")
    if os.path.isfile(os.path.join(jdk, "bin", "javac")):
        return jdk
    a = _arch()
    huawei = {
        "x64": "https://mirrors.huaweicloud.com/openjdk/17.0.2/openjdk-17.0.2_linux-x64_bin.tar.gz",
        "aarch64": "https://mirrors.huaweicloud.com/openjdk/17.0.2/openjdk-17.0.2_linux-aarch64_bin.tar.gz",
    }[a]
    adoptium = ("https://api.adoptium.net/v3/binary/latest/%s/ga/linux/%s/jdk/hotspot/normal/eclipse"
                % (JDK_VER, a))
    urls = [os.environ.get("MUYU_JDK_URL"), huawei, adoptium]
    archive = os.path.join(cache, "jdk.tar.gz")
    _download_any(urls, archive)
    log("解压 JDK…")
    tmp = os.path.join(cache, "_jdk_tmp")
    shutil.rmtree(tmp, ignore_errors=True)
    _extract_tar(archive, tmp)
    base = _find_dir(tmp, "bin")
    if not base:
        die("JDK 包里没找到 bin/")
    shutil.rmtree(jdk, ignore_errors=True)
    shutil.move(base, jdk)
    shutil.rmtree(tmp, ignore_errors=True)
    os.chmod(os.path.join(jdk, "bin", "java"), 0o755)
    os.chmod(os.path.join(jdk, "bin", "javac"), 0o755)
    return jdk


def ensure_gradle(cache: str) -> str:
    gradle = os.path.join(cache, "gradle-%s" % GRADLE_VER)
    if os.path.isfile(os.path.join(gradle, "bin", "gradle")):
        return gradle
    urls = [os.environ.get("MUYU_GRADLE_URL"),
            "https://mirrors.cloud.tencent.com/gradle/gradle-%s-bin.zip" % GRADLE_VER,
            "https://services.gradle.org/distributions/gradle-%s-bin.zip" % GRADLE_VER]
    archive = os.path.join(cache, "gradle-%s-bin.zip" % GRADLE_VER)
    _download_any(urls, archive)
    log("解压 Gradle…")
    tmp = os.path.join(cache, "_gradle_tmp")
    shutil.rmtree(tmp, ignore_errors=True)
    _extract_zip(archive, tmp)
    base = _find_dir(tmp, "bin")
    if not base:
        die("Gradle 包里没找到 bin/")
    shutil.rmtree(gradle, ignore_errors=True)
    shutil.move(base, gradle)
    shutil.rmtree(tmp, ignore_errors=True)
    os.chmod(os.path.join(gradle, "bin", "gradle"), 0o755)
    return gradle


def ensure_sdk(cache: str, java_home: str) -> str:
    sdk = os.path.join(cache, "sdk")
    sdkmanager = os.path.join(sdk, "cmdline-tools", "latest", "bin", "sdkmanager")
    if not os.path.isfile(sdkmanager):
        urls = [os.environ.get("MUYU_SDK_CMDLINE_URL"),
                "https://dl.google.com/android/repository/commandlinetools-linux-11076708_latest.zip",
                "https://mirrors.cloud.tencent.com/AndroidSDK/commandlinetools-linux-11076708_latest.zip"]
        archive = os.path.join(cache, "cmdline-tools.zip")
        _download_any(urls, archive)
        log("解压 Android commandline-tools…")
        tmp = os.path.join(cache, "_sdk_tmp")
        shutil.rmtree(tmp, ignore_errors=True)
        _extract_zip(archive, tmp)
        base = _find_dir(tmp, "bin")
        if not base:
            die("commandline-tools 包里没找到 bin/")
        os.makedirs(os.path.join(sdk, "cmdline-tools"), exist_ok=True)
        shutil.rmtree(os.path.join(sdk, "cmdline-tools", "latest"), ignore_errors=True)
        shutil.move(base, os.path.join(sdk, "cmdline-tools", "latest"))
        shutil.rmtree(tmp, ignore_errors=True)
        os.chmod(sdkmanager, 0o755)

    env = dict(os.environ)
    env["JAVA_HOME"] = java_home
    env["PATH"] = os.path.join(java_home, "bin") + os.pathsep + env.get("PATH", "")
    installed = os.path.isdir(os.path.join(sdk, "platforms", SDK_PLATFORM)) and \
        os.path.isdir(os.path.join(sdk, "build-tools", SDK_BUILD_TOOLS))
    if not installed:
        log("安装 SDK 组件：%s / build-tools %s" % (SDK_PLATFORM, SDK_BUILD_TOOLS))
        subprocess.run([sdkmanager, "--sdk_root=" + sdk, "--licenses"],
                       input="y\n" * 40, text=True, env=env, check=False,
                       capture_output=True)
        proc = subprocess.run([sdkmanager, "--sdk_root=" + sdk,
                               "platform-tools", "platforms;" + SDK_PLATFORM,
                               "build-tools;" + SDK_BUILD_TOOLS],
                              text=True, env=env, capture_output=True)
        sys.stdout.write(proc.stdout or "")
        sys.stderr.write(proc.stderr or "")
        if proc.returncode != 0:
            die("sdkmanager 安装失败（退出码 %d）" % proc.returncode)
    return sdk


def ensure_keystore(cache: str, java_home: str) -> str:
    """签名固定，才能覆盖安装。密钥存在缓存里，跨次编译不变。"""
    ks = os.path.join(cache, "keystore.jks")
    if os.path.isfile(ks):
        return ks
    keytool = os.path.join(java_home, "bin", "keytool")
    log("生成签名密钥（首次，之后复用）…")
    proc = subprocess.run([
        keytool, "-genkeypair", "-noprompt", "-keystore", ks,
        "-storepass", KEYSTORE_PASS, "-keypass", KEYSTORE_PASS,
        "-alias", KEYSTORE_ALIAS, "-keyalg", "RSA", "-keysize", "2048",
        "-validity", "36500", "-dname", "CN=muyu-module, O=muyu, C=CN",
    ], capture_output=True, text=True)
    if proc.returncode != 0:
        die("生成 keystore 失败：%s" % (proc.stderr or proc.stdout)[-400:])
    return ks


def _mem_available_mb() -> int:
    """读 /proc/meminfo 的 MemAvailable（MB）；读不到就返回 0。"""
    try:
        with open("/proc/meminfo", "r", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) // 1024
    except Exception:
        pass
    return 0


def main() -> None:
    server_url = (sys.argv[1] if len(sys.argv) > 1 else os.environ.get("MUYU_SERVER_URL") or "").strip()
    out_apk = (sys.argv[2] if len(sys.argv) > 2 else os.environ.get("MUYU_OUT_APK") or "").strip()
    target = (os.environ.get("MUYU_TARGET") or "app").strip()
    if not server_url or not out_apk:
        die("用法：build.py <服务器地址> <输出APK路径>", 2)
    if target not in ("app", "admin"):
        die("MUYU_TARGET 只能是 app 或 admin，收到：%s" % target, 2)

    cache = os.environ.get("MUYU_CACHE_DIR") or os.path.join(HERE, ".cache")
    os.makedirs(cache, exist_ok=True)
    android = os.path.join(HERE, "android")
    if not os.path.isdir(android):
        die("模块里没有 android/ 源码目录")

    log("开始编译：target=%s server=%s" % (target, server_url))
    java_home = ensure_jdk(cache)
    gradle = ensure_gradle(cache)
    sdk = ensure_sdk(cache, java_home)
    keystore = ensure_keystore(cache, java_home)

    with open(os.path.join(android, "local.properties"), "w", encoding="utf-8") as fh:
        fh.write("sdk.dir=%s\n" % sdk)

    gradle_home = os.path.join(cache, "gradle-home")
    os.makedirs(gradle_home, exist_ok=True)
    # 依赖仓库：默认全走阿里云镜像。直连 google() / plugin portal 在国内会卡到超时，
    # 看上去像"编译卡住"，其实一直在等 TCP。
    repo = os.environ.get("MUYU_GRADLE_REPO") or "https://maven.aliyun.com/repository/public"
    repo_google = os.environ.get("MUYU_GRADLE_REPO_GOOGLE") or "https://maven.aliyun.com/repository/google"
    repo_plugin = os.environ.get("MUYU_GRADLE_REPO_PLUGIN") or "https://maven.aliyun.com/repository/gradle-plugin"
    init_script = os.path.join(cache, "init-repo.gradle")
    with open(init_script, "w", encoding="utf-8") as fh:
        fh.write(
            "def repos = { handler ->\n"
            "  handler.maven { url '%s' }\n"
            "  handler.maven { url '%s' }\n"
            "  handler.maven { url '%s' }\n"
            "}\n"
            "settingsEvaluated { s ->\n"
            "  s.pluginManagement.repositories { repos(delegate) }\n"
            "  s.dependencyResolutionManagement.repositories { repos(delegate) }\n"
            "}\n" % (repo_google, repo_plugin, repo))

    env = dict(os.environ)
    env.update({
        "JAVA_HOME": java_home,
        "ANDROID_HOME": sdk,
        "ANDROID_SDK_ROOT": sdk,
        "GRADLE_USER_HOME": gradle_home,
        "JAVA_TOOL_OPTIONS": "-Dfile.encoding=UTF-8",
        "PATH": os.path.join(java_home, "bin") + os.pathsep + env.get("PATH", ""),
    })
    module = ":app" if target == "app" else ":admin"
    cmd = [
        os.path.join(gradle, "bin", "gradle"),
        "--project-dir", android,
        "--no-daemon", "--console=plain", "--stacktrace",
        "-I", init_script,
    ]
    # 小内存机器（2GB 的 NAS/虚拟机很常见）：工程默认 -Xmx2560m，直接跑会 OOM。
    mem = _mem_available_mb()
    if mem and mem < 3200:
        heap = max(900, min(1600, mem - 500))
        log("可用内存 %d MB，按小内存模式编译（-Xmx%dm，单 worker）" % (mem, heap))
        cmd += ["-Dorg.gradle.jvmargs=-Xmx%dm -XX:MaxMetaspaceSize=512m "
                "-Dfile.encoding=UTF-8" % heap,
                "--max-workers=1", "-Porg.gradle.parallel=false"]
    cmd += [
        "-Pmuyu.serverUrl=%s" % server_url,
        "-Pmuyu.lockServer=true",
        "-Pandroid.injected.signing.store.file=%s" % keystore,
        "-Pandroid.injected.signing.store.password=%s" % KEYSTORE_PASS,
        "-Pandroid.injected.signing.key.alias=%s" % KEYSTORE_ALIAS,
        "-Pandroid.injected.signing.key.password=%s" % KEYSTORE_PASS,
        "%s:assembleRelease" % module,
    ]
    log("执行：%s" % " ".join(cmd[:6]) + " …")
    proc = subprocess.run(cmd, cwd=android, env=env, text=True,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    tail = (proc.stdout or "")[-4000:]
    sys.stdout.write(tail)
    if proc.returncode != 0:
        die("Gradle 编译失败（退出码 %d）" % proc.returncode, 3)

    rel = ("app/build/outputs/apk/release/app-release.apk" if target == "app"
           else "admin/build/outputs/apk/release/admin-release.apk")
    apk = os.path.join(android, rel)
    if not os.path.isfile(apk):
        die("没找到产物 %s" % rel, 4)
    os.makedirs(os.path.dirname(out_apk) or ".", exist_ok=True)
    try:
        shutil.copyfile(apk, out_apk)
    except OSError as exc:
        die("APK 编出来了（%s），但写不到 %s：%s\n"
            "（服务端挂载的输出目录可能失效或不可写）"
            % (rel, out_apk, exc), 5)
    os.chmod(out_apk, 0o644)
    log("完成：%s（%d MB，%s）" % (out_apk, os.path.getsize(out_apk) // 1048576, target))


if __name__ == "__main__":
    main()
