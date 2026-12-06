#!/usr/bin/env python3
"""生成「客户端安装包」供部署者下载。

两种来源，服务端自动探测：

  1) 编译模式（可选）：环境变量 MUYU_BUILDER_URL 指向 builder 服务，
     探测 /health 通就把服务器地址交给它，现场编一个带地址的 APK。
  2) 通用模式（默认）：仓库自带的通用 APK 模板，不含任何地址，
     装完在登录页手填服务器地址。

不开编译服务也能用，只是用户要多填一次地址。开了就装完直接登录。

调用方也可以强制指定 mode=compile|universal，方便后台给两个按钮。
"""
from __future__ import annotations

import io
import json
import os
import urllib.error
import urllib.request
import zipfile

APK_NAME = "muyu.apk"
APK_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "apk", APK_NAME)

BUILDER_URL = (os.environ.get("MUYU_BUILDER_URL") or "").rstrip("/")
BUILDER_PROBE_TIMEOUT = 2.0
BUILDER_BUILD_TIMEOUT = 1800.0


def apk_ready() -> bool:
    try:
        return os.path.isfile(APK_PATH) and os.path.getsize(APK_PATH) > 100 * 1024
    except OSError:
        return False


def apk_size() -> int:
    try:
        return os.path.getsize(APK_PATH)
    except OSError:
        return 0


# ---------------------------------------------------------------- builder

def builder_status(timeout: float = BUILDER_PROBE_TIMEOUT) -> dict:
    """探测编译服务。任何异常都当成「没开」，不让它阻塞生成流程。"""
    if not BUILDER_URL:
        return {"online": False, "reason": "未配置 MUYU_BUILDER_URL", "url": ""}
    try:
        req = urllib.request.Request(BUILDER_URL + "/health",
                                     headers={"User-Agent": "muyu-server"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8") or "{}")
        if not data.get("ok"):
            return {"online": False, "reason": "编译服务返回异常", "url": BUILDER_URL}
        return {
            "online": True,
            "sdk": bool(data.get("sdk")),
            "jdk": str(data.get("jdk") or ""),
            "building": bool(data.get("building")),
            "lastBuildMs": int(data.get("lastBuildMs") or 0),
            "url": BUILDER_URL,
        }
    except Exception as exc:
        return {"online": False, "reason": "连不上：%s" % type(exc).__name__,
                "url": BUILDER_URL}


def build_via_builder(base_url: str, cert_pin: str = "") -> bytes:
    """让编译服务现场编一个 APK，返回字节。慢，可能要几分钟。"""
    payload = json.dumps({"serverUrl": base_url, "certPin": cert_pin}).encode()
    req = urllib.request.Request(
        BUILDER_URL + "/build", data=payload, method="POST",
        headers={"Content-Type": "application/json", "User-Agent": "muyu-server"})
    try:
        with urllib.request.urlopen(req, timeout=BUILDER_BUILD_TIMEOUT) as resp:
            data = resp.read()
    except urllib.error.HTTPError as exc:
        detail = exc.read()[:600].decode("utf-8", "ignore")
        raise RuntimeError("编译失败（HTTP %d）：%s" % (exc.code, detail))
    except Exception as exc:
        raise RuntimeError("请求编译服务失败：%s" % exc)
    if len(data) < 100 * 1024:
        raise RuntimeError("编译服务返回的内容不像 APK（%d 字节）" % len(data))
    return data


# ---------------------------------------------------------------- 打包

def _readme(base_url: str, host_hint: str, compiled: bool) -> str:
    lan = (host_hint or "").strip()
    lines = ["电子木鱼 · 客户端安装包", "=" * 34, ""]
    if compiled:
        lines += [
            "【本包已内置服务器地址】",
            "  " + base_url,
            "",
            "  装上直接打开就能登录，不用填地址。",
            "",
        ]
    else:
        lines += ["【服务器地址】", "  " + base_url, ""]

    if lan and lan.rstrip("/") != base_url.rstrip("/"):
        lines += ["【局域网地址（在家连 WiFi 时更快）】", "  " + lan, ""]

    lines += ["【安装步骤】", "  1. 安装 muyu.apk（首次安装需允许「安装未知来源应用」）"]
    if compiled:
        lines += [
            "  2. 打开 App，直接用账号登录即可",
            "  3. 输入账号 + 激活码（账号由管理员开通）",
        ]
    else:
        lines += [
            "  2. 打开 App，登录页有「服务器地址」一栏，把上面的地址填进去并保存",
            "  3. 输入账号 + 激活码（账号由管理员开通）",
        ]

    lines += [
        "",
        "【关于证书】",
        "  服务端用自签证书，客户端做了指纹锁定。管理员换过证书后旧客户端会连不上，",
        "  重新下载这个安装包即可。",
        "",
        "【没有账号？】",
        "  激活码模式：让管理员在后台「用户」页建号，把激活码发给你。",
        "  手机验证码模式：直接在登录页注册手机号。",
        "",
    ]
    if compiled:
        lines += [
            "【这一份是现场编译的】",
            "  服务器地址已经写进包内，签名用的是编译服务自己的自签密钥。",
            "",
        ]
    else:
        lines += [
            "【这一份是通用包】",
            "  想要「装完直接能用」的版本，可以让管理员启用编译服务（builder/），",
            "  之后重新生成即可。",
            "",
        ]
    return "\n".join(lines)


def build(base_url: str, host_hint: str = "", mode: str = "auto",
          cert_pin: str = "") -> tuple:
    """打包 zip，返回 (zip 字节, 实际模式 compile|universal, 附注)。"""
    base_url = base_url.rstrip("/")
    used = "universal"
    apk = None
    note = ""

    want_compile = mode in ("auto", "compile") and bool(BUILDER_URL)
    if want_compile:
        st = builder_status()
        if st["online"] and st.get("sdk"):
            try:
                apk = build_via_builder(base_url, cert_pin)
                used = "compile"
            except Exception as exc:
                note = "编译没成功，已退回通用包：%s" % str(exc)[:300]
        else:
            note = "编译服务不可用，已用通用包：%s" % st.get("reason", "")

    if apk is None:
        if not apk_ready():
            raise FileNotFoundError(
                "既没有可用的编译服务，也没有通用 APK 模板（server/apk/muyu.apk）")
        with open(APK_PATH, "rb") as fh:
            apk = fh.read()

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        # APK 本身已是压缩格式，用 STORED，省一次没有收益的压缩
        zf.writestr(zipfile.ZipInfo(APK_NAME), apk, compress_type=zipfile.ZIP_STORED)
        zf.writestr("安装说明.txt", _readme(base_url, host_hint, used == "compile"))
        zf.writestr("deploy.json", json.dumps({
            "server": base_url,
            "mode": "compiled" if used == "compile" else "universal",
            "note": ("地址已内置，装完直接登录" if used == "compile"
                     else "装完在登录页填上面这个地址"),
            "warning": note,
        }, ensure_ascii=False, indent=2))
    return (buf.getvalue(), used, note)


def filename(base_url: str, used: str = "universal") -> str:
    host = base_url.replace("https://", "").replace("http://", "")
    host = host.split(":")[0].split("/")[0]
    safe = "".join(c if (c.isalnum() or c in "-._") else "_" for c in host)[:40]
    return "muyu-client-%s-%s.zip" % (safe or "server", used)
