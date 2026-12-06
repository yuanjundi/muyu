#!/usr/bin/env python3
"""客户端编译服务。

一个很小的 HTTP 服务，只干一件事：收到 `POST /build` 就调 Gradle 编一个
release APK 出来，把字节直接返回。

为什么能编：镜像里带了 JDK 17 + Android SDK + 客户端源码（见 builder/Dockerfile）。
签名用的是首次启动时生成的自签 keystore（存在 /work/keystore.jks，随卷保留），
所以同一个部署反复编译出来的包签名一致，能覆盖安装。

接口：
  GET  /health           -> {"ok":true,"sdk":true,"jdk":"17...","cached":bool}
  POST /build            -> body {"serverUrl":"https://...","certPin":"..."}
                           成功返回 application/vnd.android.package-archive
                           失败返回 {"ok":false,"error":"..."} + 4xx/5xx

并发：编译很吃内存（~2GB），同一时间只允许一个任务，后来的排队等锁。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

PORT = int(os.environ.get("MUYU_BUILDER_PORT", "28500"))
ANDROID_DIR = os.environ.get("MUYU_ANDROID_DIR", "/app/android")
WORK_DIR = os.environ.get("MUYU_BUILD_WORK", "/work")
KEYSTORE = os.path.join(WORK_DIR, "keystore.jks")
KEY_ALIAS = "muyu"
KEY_PASS = "muyu-builder"

# 同一时间只编一个
_build_lock = threading.Lock()
_state = {"building": False, "started": 0.0, "last_ms": 0, "last_err": ""}


def _log(msg: str) -> None:
    sys.stdout.write("[%s] %s\n" % (time.strftime("%H:%M:%S"), msg))
    sys.stdout.flush()


def _ensure_keystore() -> None:
    """第一次启动生成自签 keystore，之后复用（保证签名稳定）。"""
    os.makedirs(WORK_DIR, exist_ok=True)
    if os.path.isfile(KEYSTORE):
        return
    _log("生成签名密钥 keystore.jks（首次）")
    subprocess.run([
        "keytool", "-genkeypair", "-noprompt",
        "-keystore", KEYSTORE, "-storepass", KEY_PASS, "-keypass", KEY_PASS,
        "-alias", KEY_ALIAS, "-keyalg", "RSA", "-keysize", "2048",
        "-validity", "36500",
        "-dname", "CN=muyu-builder, O=muyu, C=CN",
    ], check=True, capture_output=True)


def _sdk_ready() -> bool:
    sdk = os.environ.get("ANDROID_SDK_ROOT", "")
    if not sdk:
        return False
    return os.path.isdir(os.path.join(sdk, "platforms")) and os.path.isdir(
        os.path.join(sdk, "build-tools"))


def _jdk_version() -> str:
    try:
        out = subprocess.run(["java", "-version"], capture_output=True, text=True,
                             timeout=10)
        first = (out.stderr or out.stdout).splitlines()[0]
        return first.strip()
    except Exception:
        return "unknown"


def build_apk(server_url: str, cert_pin: str = "") -> bytes:
    """跑 Gradle，返回 APK 字节。"""
    with _build_lock:
        _state.update(building=True, started=time.time(), last_err="")
        try:
            _ensure_keystore()
            gradlew = os.path.join(ANDROID_DIR, "gradlew")
            if not os.path.isfile(gradlew):
                raise RuntimeError("找不到 android/gradlew，镜像构建可能不完整")
            os.chmod(gradlew, 0o755)

            args = [
                gradlew, ":app:assembleRelease",
                "--no-daemon", "--console=plain",
                "-Dorg.gradle.vfs.watch=false",
                "-Pmuyu.serverUrl=%s" % server_url,
                # 签名配置指到 builder 自己的 keystore
                "-Pandroid.injected.signing.store.file=%s" % KEYSTORE,
                "-Pandroid.injected.signing.store.password=%s" % KEY_PASS,
                "-Pandroid.injected.signing.key.alias=%s" % KEY_ALIAS,
                "-Pandroid.injected.signing.key.password=%s" % KEY_PASS,
            ]
            if cert_pin:
                args.append("-Pmuyu.certPin=%s" % cert_pin)

            _log("开始编译：%s" % server_url)
            t0 = time.time()
            proc = subprocess.run(args, cwd=ANDROID_DIR, capture_output=True,
                                  text=True, timeout=1800)
            if proc.returncode != 0:
                tail = (proc.stderr or proc.stdout or "")[-1500:]
                _state["last_err"] = tail
                raise RuntimeError("Gradle 失败：\n" + tail)

            out = os.path.join(ANDROID_DIR, "app", "build", "outputs", "apk",
                               "release", "app-release.apk")
            if not os.path.isfile(out):
                raise RuntimeError("编译成功但没找到 app-release.apk")
            with open(out, "rb") as fh:
                data = fh.read()
            _state["last_ms"] = int((time.time() - t0) * 1000)
            _log("编译完成：%.1f MB，耗时 %.1f 分钟"
                 % (len(data) / 1048576, (time.time() - t0) / 60))
            return data
        finally:
            _state["building"] = False


class Handler(BaseHTTPRequestHandler):
    server_version = "muyu-builder/1.0"

    def log_message(self, fmt, *args):  # 静音默认访问日志
        pass

    def _json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/health":
            self._json(200, {
                "ok": True,
                "sdk": _sdk_ready(),
                "jdk": _jdk_version(),
                "building": _state["building"],
                "lastBuildMs": _state["last_ms"],
                "lastError": _state["last_err"][-300:],
            })
            return
        self._json(404, {"ok": False, "error": "not found"})

    def do_POST(self):
        path = urlparse(self.path).path
        if path != "/build":
            self._json(404, {"ok": False, "error": "not found"})
            return

        length = int(self.headers.get("Content-Length") or 0)
        if length > 65536:
            self._json(413, {"ok": False, "error": "请求体过大"})
            return
        try:
            data = json.loads(self.rfile.read(length) or b"{}")
        except Exception:
            self._json(400, {"ok": False, "error": "JSON 解析失败"})
            return

        server_url = str(data.get("serverUrl") or "").strip().rstrip("/")
        cert_pin = str(data.get("certPin") or "").strip()
        if not server_url.startswith(("https://", "http://")):
            self._json(400, {"ok": False, "error": "serverUrl 要以 https:// 开头"})
            return

        try:
            apk = build_apk(server_url, cert_pin)
        except subprocess.TimeoutExpired:
            self._json(504, {"ok": False, "error": "编译超时（超过 30 分钟）"})
            return
        except Exception as exc:
            _log("编译失败：" + str(exc)[:300])
            self._json(500, {"ok": False, "error": str(exc)[:800]})
            return

        self.send_response(200)
        self.send_header("Content-Type",
                         "application/vnd.android.package-archive")
        self.send_header("Content-Length", str(len(apk)))
        self.send_header("X-Build-Ms", str(_state["last_ms"]))
        self.end_headers()
        self.wfile.write(apk)


def main() -> None:
    _log("编译服务启动，端口 %d" % PORT)
    _log("Android SDK: %s（%s）"
         % (os.environ.get("ANDROID_SDK_ROOT", "?"),
            "就绪" if _sdk_ready() else "缺失"))
    try:
        _ensure_keystore()
    except Exception:
        _log("keystore 生成失败，首次编译时会重试：\n" + traceback.format_exc())
    httpd = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    httpd.serve_forever()


if __name__ == "__main__":
    main()
