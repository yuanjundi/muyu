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
ADMIN_APK_NAME = "admin.apk"
_APK_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "apk")
APK_PATH = os.path.join(_APK_DIR, APK_NAME)
ADMIN_APK_PATH = os.path.join(_APK_DIR, ADMIN_APK_NAME)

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


def admin_apk_ready() -> bool:
    try:
        return os.path.isfile(ADMIN_APK_PATH) and os.path.getsize(ADMIN_APK_PATH) > 100 * 1024
    except OSError:
        return False


def admin_apk_size() -> int:
    try:
        return os.path.getsize(ADMIN_APK_PATH)
    except OSError:
        return 0


# ---------------------------------------------------------------- builder

def builder_status(state_dir: str = "", timeout: float = BUILDER_PROBE_TIMEOUT) -> dict:
    """探测编译能力。本地模块优先，其次远程 builder 容器。

    任何异常都当成「没有」，不让它阻塞生成流程。
    """
    local = {"installed": False}
    if state_dir:
        try:
            import builder_local
            local = builder_local.status(state_dir)
        except Exception:
            local = {"installed": False}

    if local.get("installed"):
        return {
            "online": True,
            "kind": "module",
            "sdk": True,
            "reason": "",
            "size": local.get("size", 0),
            "installedAt": local.get("installedAt", ""),
            "url": "",
        }

    if not BUILDER_URL:
        return {"online": False, "kind": "none", "sdk": False,
                "reason": "未安装编译模块", "url": ""}
    try:
        req = urllib.request.Request(BUILDER_URL + "/health",
                                     headers={"User-Agent": "muyu-server"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8") or "{}")
        if not data.get("ok"):
            return {"online": False, "kind": "remote", "sdk": False,
                    "reason": "编译服务返回异常", "url": BUILDER_URL}
        return {
            "online": True,
            "kind": "remote",
            "sdk": bool(data.get("sdk")),
            "jdk": str(data.get("jdk") or ""),
            "building": bool(data.get("building")),
            "lastBuildMs": int(data.get("lastBuildMs") or 0),
            "reason": "",
            "url": BUILDER_URL,
        }
    except Exception as exc:
        return {"online": False, "kind": "remote", "sdk": False,
                "reason": "连不上编译服务：%s" % type(exc).__name__,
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

def _readme(base_url: str, host_hint: str, compiled: bool, is_admin: bool = False) -> str:
    lan = (host_hint or "").strip()
    app_label = "手机端管理后台" if is_admin else "客户端"
    lines = ["电子木鱼 · %s 安装包" % app_label, "=" * 34, ""]
    if compiled:
        lines += [
            "【本包已固化服务器地址】",
            "  " + base_url,
            "",
            "  地址已经编译进安装包，界面里没有修改入口 —— 这是有意为之：",
            "  这一份就是给「只连这台服务器」的人用的，装完直接用。",
            "  要换服务器，得让管理员重新生成一份。",
            "",
        ]
    else:
        lines += [
            "【服务器地址】",
            "  " + base_url,
            "",
            "  这一份是通用版：装完在登录页把地址填进去，之后随时可以改。",
            "  要给多台服务器用、或者地址还没定下来，就用这个。",
            "",
        ]

    if lan and lan.rstrip("/") != base_url.rstrip("/"):
        lines += ["【局域网地址（在家连 WiFi 时更快）】", "  " + lan, ""]

    apk_file = "muyu-admin.apk" if is_admin else "muyu.apk"
    lines += ["【安装步骤】", "  1. 安装 " + apk_file + "（首次安装需允许「安装未知来源应用」）"]
    if compiled:
        lines += [
            "  2. 打开 App，直接用账号登录（地址已固化，不用填）",
            "  3. 用后台账号密码登录（和网页后台同一套账号）",
        ]
    else:
        lines += [
            "  2. 打开 App，登录页有「服务器地址」一栏，把上面的地址填进去并保存",
            "  3. 用后台账号密码登录（和网页后台同一套账号）",
        ]

    lines += [
        "",
        "【关于证书】",
        "  服务端用自签证书，客户端做了指纹锁定。管理员换过证书后旧客户端会连不上，",
        "  重新下载这个安装包即可。",
        "",
        "【没有账号？】",
        "  管理后台用的是后台管理员账号（网页后台那套），不是普通用户账号。",
        "",
    ]
    if compiled:
        lines += [
            "【这一份是编译版】",
            "  服务器地址和证书指纹都在打包时写死了，App 读到的就是编译进去的那份，",
            "  本地存了别的值也不会生效。签名用编译模块自己的自签密钥。",
            "",
        ]
    else:
        lines += [
            "【这一份是通用版】",
            "  服务器地址只是「默认值」，用户能在登录页改，也能随时换到别的服务器。",
            "  想要「装完直接用、不给改」的版本，让管理员装编译模块后重新生成。",
            "",
        ]
    return "\n".join(lines)


def build(base_url: str, host_hint: str = "", mode: str = "auto",
          cert_pin: str = "", state_dir: str = "", target: str = "app") -> tuple:
    """打包 zip，返回 (zip 字节, 实际模式 compile|universal, 附注)。

    target: "app" = 游戏客户端（默认），"admin" = 手机端管理后台。
    admin 没有通用模板可退，所以 target=admin 时必须有编译模块，否则报错。

    编译来源优先级：本地编译模块（后台传的 zip） > 远程 builder 容器 > 通用模板。
    """
    base_url = base_url.rstrip("/")
    used = "universal"
    apk = None
    note = ""
    is_admin = target == "admin"

    if mode in ("auto", "compile"):
        # 1) 本地模块
        local_installed = False
        if state_dir:
            try:
                import builder_local
                st = builder_local.status(state_dir)
                local_installed = st.get("installed", False)
                if local_installed:
                    out = os.path.join(state_dir, "builder-out-%d-%s.apk"
                                       % (os.getpid(), target))
                    try:
                        r = builder_local.build(state_dir, base_url, out, target=target)
                        if r["ok"]:
                            with open(out, "rb") as fh:
                                apk = fh.read()
                            used = "compile"
                        else:
                            note = "模块编译失败：%s" % (r.get("error") or "")
                    finally:
                        try:
                            if os.path.isfile(out):
                                os.remove(out)
                        except OSError:
                            pass
            except Exception as exc:
                note = "模块调用异常：%s" % str(exc)[:200]

        # 2) 远程 builder 容器（只支持 app）
        if apk is None and not is_admin and not local_installed and BUILDER_URL:
            st = builder_status()
            if st.get("online") and st.get("kind") == "remote" and st.get("sdk"):
                try:
                    apk = build_via_builder(base_url, cert_pin)
                    used = "compile"
                except Exception as exc:
                    note = "远程编译没成功，已退回通用包：%s" % str(exc)[:300]
            elif not note:
                note = "编译能力不可用，已用通用包：%s" % st.get("reason", "")

    if apk is None:
        if is_admin:
            # 管理端没有「通用模板」，只能用镜像里自带的通用包
            if not admin_apk_ready():
                raise FileNotFoundError(
                    "编译出一份管理端需要编译模块；服务端也没有通用管理端 APK")
            with open(ADMIN_APK_PATH, "rb") as fh:
                apk = fh.read()
            note = note or "没有编译模块，给的是通用管理端（登录页手填地址）"
        else:
            if not apk_ready():
                raise FileNotFoundError(
                    "既没有可用的编译能力，也没有通用 APK 模板（server/apk/muyu.apk）")
            with open(APK_PATH, "rb") as fh:
                apk = fh.read()

    buf = io.BytesIO()
    apk_name = "muyu-admin.apk" if is_admin else APK_NAME
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        # APK 本身已是压缩格式，用 STORED，省一次没有收益的压缩
        zf.writestr(zipfile.ZipInfo(apk_name), apk, compress_type=zipfile.ZIP_STORED)
        zf.writestr("安装说明.txt",
                    _readme(base_url, host_hint, used == "compile", is_admin))
        zf.writestr("deploy.json", json.dumps({
            "server": base_url,
            "target": target,
            "mode": "compiled" if used == "compile" else "universal",
            "note": ("地址已固化进包，界面上改不了" if used == "compile"
                     else "地址可改：装完在登录页填，之后随时换"),
            "warning": note,
        }, ensure_ascii=False, indent=2))
    return (buf.getvalue(), used, note)


def filename(base_url: str, used: str = "universal", target: str = "app") -> str:
    host = base_url.replace("https://", "").replace("http://", "")
    host = host.split(":")[0].split("/")[0]
    safe = "".join(c if (c.isalnum() or c in "-._") else "_" for c in host)[:40]
    kind = "admin" if target == "admin" else "client"
    return "muyu-%s-%s-%s.zip" % (kind, safe or "server", used)
