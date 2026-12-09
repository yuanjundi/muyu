#!/usr/bin/env python3
"""容器首次启动的初始化：配置、自签证书、后台密码。

只做「缺什么补什么」，已有的文件一律不覆盖 —— 重启容器不会把用户
改过的配置或证书冲掉。所有产出都在 /data 里，通过卷持久化。
"""
from __future__ import annotations

import json
import os
import secrets
import string
import subprocess
import sys

DATA = os.environ.get("MUYU_DATA", "/data")
DOMAIN = os.environ.get("MUYU_DOMAIN", "localhost").strip() or "localhost"
EXTRA_HOSTS = os.environ.get("MUYU_EXTRA_HOSTS", "").strip()
ADMIN_PASS = os.environ.get("MUYU_ADMIN_PASSWORD", "").strip()


def log(msg: str) -> None:
    print("[muyu-init] " + msg, flush=True)


def ensure_dirs() -> None:
    for sub in ("state", "tls", "logs", "update"):
        os.makedirs(os.path.join(DATA, sub), exist_ok=True)
    try:
        os.chmod(os.path.join(DATA, "state"), 0o700)
        os.chmod(os.path.join(DATA, "tls"), 0o700)
    except OSError:
        pass


def ensure_config() -> dict:
    path = os.path.join(DATA, "config.json")
    if os.path.isfile(path):
        with open(path, "r", encoding="utf-8") as fh:
            cfg = json.load(fh)
        log("沿用已有 config.json")
    else:
        with open(os.path.join(os.path.dirname(__file__), "config.default.json"),
                  "r", encoding="utf-8") as fh:
            cfg = json.load(fh)
        # 证书里写的 CN 要和 expect_hosts 对得上，否则自签校验会失败
        hosts = [DOMAIN, "localhost", "127.0.0.1"]
        hosts += [h.strip() for h in EXTRA_HOSTS.split(",") if h.strip()]
        cfg["expect_hosts"] = list(dict.fromkeys(hosts))
        cfg["public_url"] = f"https://{DOMAIN}:{cfg['port']}"
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(cfg, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
        os.chmod(path, 0o600)
        log(f"生成 config.json（域名 {DOMAIN}）")
    return cfg


def ensure_cert(cfg: dict) -> None:
    crt = os.path.join(DATA, cfg["cert_file"])
    key = os.path.join(DATA, cfg["key_file"])
    if os.path.isfile(crt) and os.path.isfile(key):
        log("沿用已有证书")
        return
    os.makedirs(os.path.dirname(crt), exist_ok=True)
    alt = ",".join("DNS:" + h if not h[0].isdigit() else "IP:" + h
                   for h in cfg.get("expect_hosts", []) if h)
    cmd = [
        "openssl", "req", "-x509", "-newkey", "ec",
        "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes",
        "-keyout", key, "-out", crt, "-days", "3650",
        "-subj", f"/CN={DOMAIN}",
        "-addext", f"subjectAltName={alt or 'DNS:' + DOMAIN}",
    ]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        log("证书生成失败：" + (r.stderr or "")[:300])
        sys.exit(1)
    os.chmod(key, 0o600)
    log(f"生成自签证书（CN={DOMAIN}）—— 客户端需要信任这张证书或使用 pin")


def ensure_admin(cfg: dict) -> None:
    """后台账号初始化。

    通用版不再在日志里生成随机密码 —— 首次打开网页后台会进入初始化向导，
    由用户自己设置账号密码，并在最后一页选择是否加入全国匹配池。
    只有显式传入 MUYU_ADMIN_PASSWORD 时才沿用"环境变量直设密码"这种无人值守方式。
    """
    path = os.path.join(DATA, "admin.json")
    if os.path.isfile(path):
        log("沿用已有后台账号")
        return
    if not ADMIN_PASS:
        port = ((cfg.get("admin") or {}).get("http_port")) or 28444
        log("后台尚未初始化 —— 请用电脑浏览器打开网页后台完成首次设置")
        log(f"    入口：http://<服务器IP>:{port}/admin")
        log("    向导会依次让你：设置账号密码 → 选择是否加入全国匹配池")
        log("    初始化之前，手机端管理 App 无法登录（也没有安装包可生成）")
        return
    log("使用环境变量 MUYU_ADMIN_PASSWORD 设置后台密码")
    here = os.path.dirname(os.path.abspath(__file__))
    server = os.path.join(os.path.dirname(here), "server", "admin.py")
    r = subprocess.run([sys.executable, server, "--config",
                        os.path.join(DATA, "config.json"),
                        "set-password", ADMIN_PASS, "--user", "admin"],
                       capture_output=True, text=True)
    if r.returncode != 0:
        log("设置后台密码失败：" + (r.stdout + r.stderr)[:400])
        sys.exit(1)


def main() -> int:
    ensure_dirs()
    cfg = ensure_config()
    ensure_cert(cfg)
    ensure_admin(cfg)
    mode = (cfg.get("auth") or {}).get("mode", "")
    if mode:
        log(f"登录方式：{mode}")
    else:
        log("登录方式：未显式配置（有短信 AK 走验证码，否则激活码）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
