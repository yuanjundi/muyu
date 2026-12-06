#!/usr/bin/env python3
"""生成「客户端安装包」供部署者下载。

背景：开源版不提供成品 APK —— 成品包里写死了某一台服务器的地址和证书指纹，
发出去等于把自己的服务暴露了。所以改成：

  * 仓库里带一个**通用 APK**（不含任何地址，首次启动在登录页手填）
  * 管理员在后台填好服务器地址后点「生成安装包」
  * 服务端把 通用 APK + 一份写清地址和步骤的说明 打成一个 zip 返回

「真编译」需要 Android SDK + 签名密钥，容器里不现实（镜像会从 100MB 涨到 2GB，
每个部署者还得自己生成 keystore）。通用 APK + 说明实现的效果一样：
装上 → 填地址 → 输账号激活码，就能用。
"""
from __future__ import annotations

import io
import os
import zipfile

APK_NAME = "muyu.apk"
APK_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "apk", APK_NAME)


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


def _readme(base_url: str, host_hint: str) -> str:
    lan = (host_hint or "").strip()
    lines = [
        "电子木鱼 · 客户端安装包",
        "=" * 34,
        "",
        "【服务器地址】",
        "  " + base_url,
        "",
    ]
    if lan and lan.rstrip("/") != base_url.rstrip("/"):
        lines += [
            "【局域网地址（在家连 WiFi 时更快）】",
            "  " + lan,
            "",
        ]
    lines += [
        "【安装步骤】",
        "  1. 安装 muyu.apk（首次安装需允许「安装未知来源应用」）",
        "  2. 打开 App，登录页有「服务器地址」一栏，把上面的地址填进去并保存",
        "  3. 输入账号 + 激活码登录（账号由管理员开通）",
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
    return "\n".join(lines)


def build(base_url: str, host_hint: str = "") -> bytes:
    """打包 zip：通用 APK + 安装说明 + 机器可读的 deploy.json。"""
    if not apk_ready():
        raise FileNotFoundError("服务端没有找到通用 APK 模板（server/apk/muyu.apk）")

    with open(APK_PATH, "rb") as fh:
        apk = fh.read()

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        # APK 自身已经是压缩格式，这里 STORED 存，避免二次压缩白耗 CPU
        zf.writestr(zipfile.ZipInfo(APK_NAME), apk, compress_type=zipfile.ZIP_STORED)
        zf.writestr("安装说明.txt", _readme(base_url, host_hint))
        zf.writestr(
            "deploy.json",
            '{\n  "server": "%s",\n'
            '  "note": "把这个地址填进 App 登录页的\\u300c\\u670d\\u52a1\\u5668\\u5730\\u5740\\u300d"\n}\n'
            % base_url,
        )
    return buf.getvalue()


def filename(base_url: str) -> str:
    """文件名带上主机名，避免下载一堆同名的 zip。"""
    host = base_url.replace("https://", "").replace("http://", "")
    host = host.split(":")[0].split("/")[0]
    safe = "".join(c if (c.isalnum() or c in "-._") else "_" for c in host)[:40]
    return "muyu-client-%s.zip" % (safe or "server")
