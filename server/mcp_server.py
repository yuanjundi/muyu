#!/usr/bin/env python3
"""电子木鱼 · MCP 管理端点（Streamable HTTP）

给「其他 AI」用的一条受控管理通道：任何支持 HTTP MCP 的客户端
填 `https://<你的域名>:28443/mcp` + Bearer token 就能连上，
不用装插件、不用登网页、不用碰私钥。

设计要点
--------
* 传输：MCP Streamable HTTP 的「单条 JSON 响应」模式（POST /mcp，返回 application/json）。
  initialize / notifications/initialized / ping / tools/list / tools/call 全部支持。
* 鉴权：独立的高强度 Bearer token（state/mcp.json，600），与网页后台密码、APP 会话互不相干。
  换 token 只影响 AI 通道，不会把用户踢下线；token 泄露可以单独吊销。
* 权限：token 持有者就是管理员，能建号/发码/归零/启停/发布/推送；
  所有操作写审计，event 带 `mcp:` 前缀，网页后台的审计页能看到。
* 敏感输出：建号/发码返回的激活码含用户私钥，只在当次调用里出现一次，不落库、不写日志。
* 发布 APK：MCP 请求体走 8KB 上限，不适合传 5MB 文件；因此提供
  `publish_apk_from_path`，从服务端本机路径读取，路径限定在 update 目录或 /tmp。

这个文件不监听端口，只提供 handle(h, body) 给 muyu_server 的路由表调用。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import time

import admin_web
import apkcheck
import ec

PROTOCOL_VERSION = "2025-03-26"
SUPPORTED_VERSIONS = ("2025-03-26", "2024-11-05", "2024-06-18")
SERVER_NAME = "muyu-woodfish-admin"
APK_MAGIC = b"PK\x03\x04"
USERNAME_RE = re.compile(r"^[A-Za-z0-9_.\-]{2,32}$")


# --------------------------------------------------------------------------
# token 管理
# --------------------------------------------------------------------------

def _token_path(app) -> str:
    return os.path.join(app.cfg["state_dir"], "mcp.json")


def ensure_token(app, logger=None) -> str:
    """读取或首次生成 MCP token。首次生成时只写日志，不回显给普通请求。"""
    path = _token_path(app)
    token = ""
    try:
        if os.path.isfile(path):
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            token = str(data.get("token") or "")
    except Exception:
        token = ""
    if token:
        return token

    token = "muyu_" + secrets.token_urlsafe(36)
    meta = {"token": token, "createdAt": int(time.time()), "scope": "admin"}
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(meta, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    if logger is not None:
        # 故意只打一次：以后要查用 admin.py mcp-token，不把 token 泡在日志里
        logger.warning("MCP 管理通道 token（只显示这一次）：%s", token)
    return token


def rotate_token(app) -> str:
    """吊销旧 token 并换新的，返回新 token。"""
    path = _token_path(app)
    if os.path.isfile(path):
        os.unlink(path)
    return ensure_token(app)


def _authorized(h, body: bytes) -> bool:
    header = h.headers.get("Authorization") or ""
    if not header.lower().startswith("bearer "):
        return False
    supplied = header[7:].strip().encode("utf-8")
    expected = ensure_token(h.app).encode("utf-8")
    # 长度不同也走一次比较，避免纯粹靠长度分辨真伪
    return hmac.compare_digest(supplied, expected)


# --------------------------------------------------------------------------
# JSON-RPC 骨架
# --------------------------------------------------------------------------

def _send(h, status: int, payload: dict | None, extra: dict | None = None) -> None:
    if payload is None:
        try:
            h.send_response(status)
            for k, v in (extra or {}).items():
                h.send_header(k, v)
            h._common_headers()
            h.send_header("Content-Length", "0")
            h.end_headers()
        except (BrokenPipeError, ConnectionResetError):
            h.close_connection = True
        return
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
    try:
        h.send_response(status)
        h.send_header("Content-Type", "application/json; charset=utf-8")
        h.send_header("Content-Length", str(len(body)))
        h._common_headers()
        h.send_header("MCP-Protocol-Version", PROTOCOL_VERSION)
        for k, v in (extra or {}).items():
            h.send_header(k, v)
        h.end_headers()
        h.wfile.write(body)
    except (BrokenPipeError, ConnectionResetError):
        h.close_connection = True


def _rpc_error(h, rid, code: int, message: str, status: int = 200) -> None:
    _send(h, status, {"jsonrpc": "2.0", "id": rid,
                      "error": {"code": code, "message": message}})


def _rpc_result(h, rid, result, extra: dict | None = None) -> None:
    _send(h, 200, {"jsonrpc": "2.0", "id": rid, "result": result}, extra)


def handle(h, body: bytes) -> None:
    """muyu_server 路由入口：POST /mcp（也接受 GET，按 JSON-RPC 报错）。"""
    if not _authorized(h, body):
        h._send_json(401, {"jsonrpc": "2.0", "id": None,
                           "error": {"code": -32001, "message": "Unauthorized: 检查 Bearer token"}})
        return

    if not body:
        _rpc_error(h, None, -32700, "Parse error: empty body")
        return
    try:
        msg = json.loads(body)
    except Exception:
        _rpc_error(h, None, -32700, "Parse error")
        return
    if not isinstance(msg, dict):
        _rpc_error(h, None, -32600, "Invalid Request（不支持批量）")
        return

    rid = msg.get("id")
    method = msg.get("method") or ""
    params = msg.get("params") or {}
    if not isinstance(params, dict):
        params = {}

    if method == "initialize":
        asked = str(params.get("protocolVersion") or "")
        ver = asked if asked in SUPPORTED_VERSIONS else PROTOCOL_VERSION
        session = "muyu-" + secrets.token_hex(12)
        _rpc_result(h, rid, {
            "protocolVersion": ver,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": SERVER_NAME, "version": h.app.version},
            "instructions": "电子木鱼 NAS 管理通道。建号返回的激活码含私钥，只显示一次，请勿外传。",
        }, {"Mcp-Session-Id": session})
        return

    if method in ("notifications/initialized", "initialized", "notifications/cancelled"):
        _send(h, 202, None)
        return

    if method == "ping":
        _rpc_result(h, rid, {})
        return

    if method == "tools/list":
        _rpc_result(h, rid, {"tools": TOOLS})
        return

    if method == "tools/call":
        name = str(params.get("name") or "")
        args = params.get("arguments") or {}
        if not isinstance(args, dict):
            args = {}
        impl = TOOL_IMPL.get(name)
        if impl is None:
            _rpc_result(h, rid, {"content": [{"type": "text", "text": "未知工具：" + name}],
                                 "isError": True})
            return
        try:
            text = impl(h.app, args, h._client_ip())
            _rpc_result(h, rid, {"content": [{"type": "text", "text": text}], "isError": False})
        except ToolError as exc:
            _rpc_result(h, rid, {"content": [{"type": "text", "text": exc.message}],
                                 "isError": True})
        except Exception as exc:
            h.app.logger.warning("MCP tool %s failed: %s", name, exc)
            _rpc_result(h, rid, {"content": [{"type": "text", "text": "工具执行失败：" + str(exc)}],
                                 "isError": True})
        return

    if method.startswith("resources/") or method.startswith("prompts/"):
        _rpc_result(h, rid, {"resources": [], "prompts": []})
        return

    _rpc_error(h, rid, -32601, "Method not found: " + method)


class ToolError(Exception):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def _dump(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=2, default=str)


# --------------------------------------------------------------------------
# 工具实现
# --------------------------------------------------------------------------

def _require(app, name: str):
    user = app.store.user_by_name(name)
    if user is None:
        raise ToolError("账号不存在：" + name)
    return user


def tool_overview(app, args, ip):
    now = int(time.time())
    users = app.store.admin_users()
    release = admin_web._read_release(app)
    push = app.store.kv_get("push")
    if isinstance(push, dict) and int(push.get("versionCode") or 0) > 0:
        push = dict(push)
        push.update(app.store.push_stats(int(push.get("at") or 0),
                                         int(push.get("versionCode") or 0)))
    return _dump({
        "server": {"version": app.version, "uptimeSeconds": now - app.started_at,
                   "publicUrl": admin_web._public_url(app)},
        "users": {"total": len(users),
                  "active": sum(1 for u in users if u["status"] == "active"),
                  "online5min": len(app.store.online_users(300)),
                  "online30min": len(app.store.online_users(1800)),
                  "onlineDevices": app.store.online_devices(300)},
        "taps": {"currentTotal": sum(int(u["count"]) for u in users),
                 "today": app.store.taps_today(),
                 "last7days": app.store.taps_since(now - 7 * 86400),
                 "last14days": app.store.taps_series(14)},
        "versions": app.store.version_share(),
        "release": release,
        "push": push,
        "topToday": [{"username": u["username"], "today": u["today"], "count": u["count"]}
                     for u in sorted(users, key=lambda x: -int(x["today"]))[:8]],
    })


def tool_list_users(app, args, ip):
    rows = app.store.admin_users()
    return _dump([{
        "username": u["username"],
        "userNo": u["user_no"] if "user_no" in u.keys() else "",
        "status": u["status"], "count": u["count"],
        "today": u["today"], "week": u["week"], "devices": u["devices"],
        "version": u["app_version"], "versionCode": u["version_code"],
        "online": admin_web._online_flag(u["last_seen"], int(time.time())),
        "lastSeen": u["last_seen"], "note": u["note"],
    } for u in rows])


def tool_user_detail(app, args, ip):
    name = str(args.get("username") or "").strip()
    user = _require(app, name)
    uid = int(user["id"])
    now = int(time.time())
    return _dump({
        "user": {"username": user["username"], "status": user["status"],
                 "count": user["count"], "rev": user["rev"], "note": user["note"],
                 "phone": user["phone"], "createdAt": user["created_at"],
                 "lastSeen": user["last_seen"]},
        "devices": [{"deviceId": d["device_id"][:16] + "…", "version": d["app_version"],
                     "versionCode": d["version_code"], "ip": d["ip"],
                     "lastSeen": d["last_seen"],
                     "pushAck": int(d["push_ack"] or 0) if "push_ack" in d.keys() else 0}
                    for d in app.store.devices_for_user(uid)],
        "sessions": [{"createdAt": s["created_at"], "expiresAt": s["expires_at"],
                      "revoked": bool(s["revoked"]), "ip": s["ip"]}
                     for s in app.store.sessions_for_user(uid)],
        "taps14days": app.store.user_taps_series(uid, 14),
        "taps24hours": app.store.user_hourly(uid, 24),
    })


def tool_create_user(app, args, ip):
    name = str(args.get("username") or "").strip()
    note = str(args.get("note") or "").strip()[:200]
    phone = str(args.get("phone") or "").strip()[:40]
    if not USERNAME_RE.match(name):
        raise ToolError("账号只能由 2-32 位字母、数字、下划线、点、横线组成")
    if app.store.user_by_name(name):
        raise ToolError("账号已存在：" + name)
    d, point = ec.keygen()
    pub_b64 = base64.b64encode(ec.pub_to_bytes(point)).decode()
    uid = app.store.create_user(name, pub_b64, phone=phone, note=note)
    code = admin_web._activation(name, d, point)
    otp = app.store.issue_otp(uid, ttl_seconds=admin_web.OTP_TTL)
    app.store.audit("create_user", name, ip, "uid=%d via=mcp" % uid)
    return _dump({
        "username": name, "uid": uid,
        "activation": code,
        "otp": otp,
        "otpExpiresAt": int(time.time()) + admin_web.OTP_TTL,
        "fingerprint": "sha256:" + ec.fingerprint(ec.pub_to_bytes(point)),
        "server": admin_web._public_url(app),
        "warning": "激活码含私钥，只显示这一次；请通过安全渠道交给用户，不要存进聊天记录。",
    })


def tool_issue_otp(app, args, ip):
    name = str(args.get("username") or "").strip()
    user = _require(app, name)
    if user["status"] != "active":
        raise ToolError("账号已停用")
    otp = app.store.issue_otp(int(user["id"]), ttl_seconds=admin_web.OTP_TTL)
    app.store.audit("issue_otp", name, ip, "via=mcp")
    return _dump({"username": name, "otp": otp,
                  "expiresAt": int(time.time()) + admin_web.OTP_TTL,
                  "warning": "验证码 72 小时有效，一次性；请通过安全渠道转交。"})


def tool_reset_counter(app, args, ip):
    name = str(args.get("username") or "").strip()
    user = _require(app, name)
    result = app.store.reset_count(int(user["id"]), int(user["rev"]))
    if result is None:
        raise ToolError("计数刚刚变化（有人正在敲），请重试")
    app.store.audit("reset_count", name, ip, "from=%d via=mcp" % int(user["count"]))
    return _dump({"username": name, "before": int(user["count"]), "count": 0})


def tool_set_status(app, args, ip):
    name = str(args.get("username") or "").strip()
    status = str(args.get("status") or "").strip()
    if status not in ("active", "disabled"):
        raise ToolError("status 只能是 active 或 disabled")
    user = _require(app, name)
    app.store.set_status(int(user["id"]), status)
    if status == "disabled":
        app.store.revoke_all_sessions(int(user["id"]))
    app.store.audit("set_status", name, ip, status + " via=mcp")
    return _dump({"username": name, "status": status})


def tool_push(app, args, ip):
    release = admin_web._read_release(app) or {}
    previous = app.store.kv_get("push") or {}
    history = app.store.kv_get("push_history") or []
    if args.get("reuse") and isinstance(previous, dict) and previous:
        code = int(previous.get("versionCode") or 0)
        message = str(previous.get("message") or "")
        force = bool(previous.get("force"))
        version_name = str(previous.get("versionName") or "")
        if code <= 0:
            raise ToolError("还没有推送过，先推送一次")
        if args.get("message") is not None:
            message = str(args.get("message") or "").strip()[:300]
        if args.get("force") is not None:
            force = bool(args.get("force"))
    else:
        try:
            code = int(args.get("versionCode") or 0)
        except (TypeError, ValueError):
            code = 0
        if code <= 0:
            code = int(release.get("versionCode") or 0)
        if code <= 0:
            raise ToolError("还没有发布过安装包，先发布一个")
        message = str(args.get("message") or "").strip()[:300]
        force = bool(args.get("force"))
        version_name = str(args.get("versionName") or release.get("versionName") or "")
    push = {
        "versionCode": code, "versionName": version_name, "message": message,
        "force": force, "at": int(time.time()),
        "round": int(previous.get("round") or 0) + 1
                 if code == int(previous.get("versionCode") or 0) else 1,
    }
    app.store.kv_set("push", push)
    history = [dict(x) for x in history if isinstance(x, dict)][-14:]
    history.append({k: push[k] for k in
                    ("versionCode", "versionName", "message", "force", "at", "round")})
    app.store.kv_set("push_history", history[-15:])
    app.store.audit("push_update", "mcp", ip,
                    "code=%d round=%d force=%s" % (code, push["round"], force))
    return _dump({"push": push, "note": "客户端前台每 5 分钟拉一次；强制更新不可跳过。"})


def tool_security(app, args, ip):
    """最近一次 APK 上传的安全检测报告。"""
    rp = os.path.join(app.cfg["state_dir"], "apk_report.json")
    if not os.path.isfile(rp):
        raise ToolError("还没有上传过 APK，没有检测报告")
    try:
        with open(rp, "r", encoding="utf-8") as fh:
            report = json.load(fh)
    except Exception as exc:
        raise ToolError("检测报告读取失败：" + str(exc))
    return _dump(report)


def tool_clear_push(app, args, ip):
    app.store.kv_del("push")
    app.store.audit("push_clear", "mcp", ip)
    return _dump({"push": None, "message": "已撤回推送"})


def tool_release(app, args, ip):
    release = admin_web._read_release(app)
    if release is None:
        raise ToolError("还没有发布过安装包")
    return _dump({**release,
                  "downloadUrl": admin_web._public_url(app) + "/api/v1/app/download"})


def _prepare_publish(app, args, ip, previous_path: str | None = None):
    """校验并读出待发布的 APK：路径白名单 + ZIP 头 + 签名/安全检测。

    游戏客户端与管理 App 走同一套校验，只是落盘目录不同。
    """
    path = str(args.get("path") or "").strip()
    code = int(args.get("versionCode") or 0)
    name = str(args.get("versionName") or "").strip()
    notes = str(args.get("notes") or "").strip()[:480]   # 太长会把老客户端的弹窗按钮顶出屏幕
    if code <= 0:
        raise ToolError("versionCode 必须是正整数")
    if not re.match(r"^[0-9A-Za-z._\-]{1,24}$", name):
        raise ToolError("versionName 不合法")
    if not path or not os.path.isabs(path):
        raise ToolError("path 必须是服务端上的绝对路径")
    real = os.path.realpath(path)
    allowed = [os.path.realpath(app.cfg.get("update", {}).get("dir") or ""),
               os.path.realpath("/tmp")]
    inside = False
    for d in allowed:
        if not d:
            continue
        try:
            if os.path.commonpath([os.path.normcase(real),
                                   os.path.normcase(d)]) == os.path.normcase(d):
                inside = True
                break
        except ValueError:   # Windows 上不同盘符
            continue
    if not inside:
        raise ToolError("只允许发布 update 目录或 /tmp 下的 APK")
    if not real.lower().endswith(".apk") or not os.path.isfile(real):
        raise ToolError("文件不存在或不是 .apk")
    if os.path.getsize(real) > admin_web.DEFAULT_MAX_UPLOAD:
        raise ToolError("文件超过 32MB 上限")
    with open(real, "rb") as fh:
        payload = fh.read()
    if len(payload) < 100 * 1024 or not payload.startswith(APK_MAGIC):
        raise ToolError("不是有效的 APK（ZIP 头不对或太小）")

    # 与网页上传同一套安全检测（签名 / 安全信息 / 相似度 / 启发式病毒）
    sec = app.cfg.get("security") or {}
    try:
        previous = None
        if previous_path and os.path.isfile(previous_path):
            with open(previous_path, "rb") as fh:
                previous = fh.read()
        report = apkcheck.scan(
            payload, expected_cn=sec.get("expected_cn") or apkcheck.EXPECTED_CN,
            trusted=set(sec.get("trusted_fingerprints") or []),
            previous=previous, filename=name + ".apk")
    except Exception as exc:
        raise ToolError("APK 安全检测失败：" + str(exc))
    if sec.get("block_on_signature_mismatch", True) and not report["signature"]["ok"]:
        app.store.audit("publish_rejected", "mcp", ip,
                        " SIGNER=%s" % report["signature"]["cn"])
        raise ToolError("签名核验不通过：CN=%s（要求 %s），指纹 %s"
                        % (report["signature"]["cn"] or "无",
                           sec.get("expected_cn") or apkcheck.EXPECTED_CN,
                           report["signature"]["sha256"][:16] or "无"))
    if sec.get("block_on_high_risk", True) and report["verdict"] == "blocked":
        app.store.audit("publish_rejected", "mcp", ip, " HIGH_RISK")
        raise ToolError("安全检测判定为高风险，拒绝发布")
    app.store.audit("apk_scanned", "mcp", ip,
                    "%s verdict=%s risk=%d" % (name, report["verdict"], report["riskScore"]))
    return payload, report, code, name, notes


def tool_publish_from_path(app, args, ip):
    """从服务端本机路径发布 APK（请求体 8KB 上限，传不了 5MB 文件）。"""
    prev_path = os.path.join(admin_web._update_dir(app),
                             (app.cfg.get("update") or {}).get("file") or "muyu.apk")
    payload, report, code, name, notes = _prepare_publish(app, args, ip, prev_path)

    d = admin_web._update_dir(app)
    os.makedirs(d, exist_ok=True)
    dst = os.path.join(d, (app.cfg.get("update") or {}).get("file") or "muyu.apk")
    tmp = dst + ".upload"
    with open(tmp, "wb") as fh:
        fh.write(payload)
    os.replace(tmp, dst)
    digest = hashlib.sha256(payload).hexdigest()
    meta = {"versionCode": code, "versionName": name, "size": len(payload),
            "sha256": digest, "notes": notes, "publishedAt": int(time.time()),
            "signer": report.get("signature", {}).get("cn", ""),
            "signerFingerprint": report.get("signature", {}).get("sha256", ""),
            "securityVerdict": report.get("verdict", "unknown"),
            "riskScore": report.get("riskScore", 0)}
    with open(os.path.join(d, "version.json"), "w", encoding="utf-8") as fh:
        json.dump(meta, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    report["scannedAt"] = int(time.time())
    report["versionCode"] = code
    report["versionName"] = name
    rp = os.path.join(app.cfg["state_dir"], "apk_report.json")
    with open(rp + ".tmp", "w", encoding="utf-8") as fh:
        json.dump(report, fh, ensure_ascii=False, indent=2, default=str)
    os.replace(rp + ".tmp", rp)
    app.store.audit("publish_update", "mcp", ip,
                    "%s/%d %dB %s" % (name, code, len(payload), digest[:16]))
    return _dump({"release": meta, "security": report,
                  "message": "发布成功；可用 push_update 推送给客户端"})


def tool_publish_admin_from_path(app, args, ip):
    """发布手机端管理 App 的新版本：走独立通道，不会影响游戏客户端的更新弹窗。"""
    payload, report, code, name, notes = _prepare_publish(
        app, args, ip, admin_web.admin_apk_path(app))

    d = admin_web.admin_update_dir(app)
    os.makedirs(d, exist_ok=True)
    dst = admin_web.admin_apk_path(app)
    tmp = dst + ".upload"
    with open(tmp, "wb") as fh:
        fh.write(payload)
    os.replace(tmp, dst)
    digest = hashlib.sha256(payload).hexdigest()
    meta = {"versionCode": code, "versionName": name, "size": len(payload),
            "sha256": digest, "notes": notes, "publishedAt": int(time.time()),
            "signer": report.get("signature", {}).get("cn", ""),
            "signerFingerprint": report.get("signature", {}).get("sha256", ""),
            "securityVerdict": report.get("verdict", "unknown"),
            "riskScore": report.get("riskScore", 0)}
    with open(os.path.join(d, admin_web.ADMIN_APP_META), "w", encoding="utf-8") as fh:
        json.dump(meta, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    app.store.audit("publish_admin_update", "mcp", ip,
                    "%s/%d %dB %s" % (name, code, len(payload), digest[:16]))
    return _dump({"release": meta, "security": report,
                  "message": "管理端发布成功；App 下次启动/检查更新时会看到"})


def tool_audit(app, args, ip):
    try:
        limit = min(max(int(args.get("limit") or 30), 1), 200)
    except (TypeError, ValueError):
        limit = 30
    rows = app.store.recent_audit(limit)
    return _dump([{"ts": r["ts"], "event": r["event"], "username": r["username"],
                   "ip": r["ip"], "detail": r["detail"]} for r in rows])


def tool_health(app, args, ip):
    return _dump({"ok": True, "version": app.version,
                  "uptimeSeconds": int(time.time()) - app.started_at,
                  "serverTime": int(time.time()), "stats": dict(app.stats)})


# --------------------------------------------------------------------------
# 工具清单（MCP inputSchema）
# --------------------------------------------------------------------------

def _str_schema(desc: str, required: bool = False) -> dict:
    return {"type": "string", "description": desc}


TOOLS = [
    {"name": "get_overview",
     "description": "查看后台概览：在线人数、今日/累计计数、近 14 天曲线、版本分布、当前版本与推送覆盖情况。",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "list_users",
     "description": "列出全部账号：状态、当前计数、今日/近 7 日敲击、客户端版本、设备数、是否在线。",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "get_user_detail",
     "description": "查看某个账号的详情：设备、会话、14 天曲线、24 小时分布。",
     "inputSchema": {"type": "object", "properties": {
         "username": _str_schema("账号名")}, "required": ["username"]}},
    {"name": "create_user",
     "description": "新建账号：生成独立密钥对，返回激活码（含私钥，仅此一次）与 72 小时验证码。务必通过安全渠道转交。",
     "inputSchema": {"type": "object", "properties": {
         "username": _str_schema("账号名，2-32 位字母/数字/下划线/点/横线"),
         "note": _str_schema("备注，可选"),
         "phone": _str_schema("手机号/联系方式，可选")}, "required": ["username"]}},
    {"name": "issue_otp",
     "description": "给已有账号重新签发一次性验证码（72 小时有效）。",
     "inputSchema": {"type": "object", "properties": {
         "username": _str_schema("账号名")}, "required": ["username"]}},
    {"name": "reset_counter",
     "description": "把某个账号的累计计数归零（不可撤销）。",
     "inputSchema": {"type": "object", "properties": {
         "username": _str_schema("账号名")}, "required": ["username"]}},
    {"name": "set_user_status",
     "description": "停用或启用账号。停用会撤销该账号的全部会话，客户端需重新登录。",
     "inputSchema": {"type": "object", "properties": {
         "username": _str_schema("账号名"),
         "status": {"type": "string", "enum": ["active", "disabled"],
                    "description": "active=启用，disabled=停用"}},
         "required": ["username", "status"]}},
    {"name": "get_release",
     "description": "查看当前已发布的客户端版本、SHA-256、更新说明与公网下载地址。",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "publish_apk_from_path",
     "description": "从服务端本机路径发布新版 APK（请求体传不了大文件）。路径只能在 update 目录或 /tmp 下，必须是 .apk。",
     "inputSchema": {"type": "object", "properties": {
         "path": _str_schema("服务端上 APK 的绝对路径"),
         "versionCode": {"type": "integer", "description": "递增的整数版本号"},
         "versionName": _str_schema("版本名，如 1.8.1"),
         "notes": _str_schema("更新说明，可选")},
         "required": ["path", "versionCode", "versionName"]}},
    {"name": "publish_admin_apk_from_path",
     "description": "发布手机端管理 App 的新版本（独立通道，不会给游戏客户端弹更新）。路径同样限定 update 目录或 /tmp，必须是 .apk。",
     "inputSchema": {"type": "object", "properties": {
         "path": _str_schema("服务端上管理端 APK 的绝对路径"),
         "versionCode": {"type": "integer", "description": "递增的整数版本号"},
         "versionName": _str_schema("版本名，如 1.1.0"),
         "notes": _str_schema("更新说明，可选")},
         "required": ["path", "versionCode", "versionName"]}},
    {"name": "push_update",
     "description": "向所有客户端推送更新通知。reuse=true 表示沿用上轮版本与文案重新推送（客户端会再次弹窗）。",
     "inputSchema": {"type": "object", "properties": {
         "reuse": {"type": "boolean", "description": "沿用上一次推送重新发一轮"},
         "message": _str_schema("推送文案，可选"),
         "force": {"type": "boolean", "description": "强制更新（客户端不能跳过）"},
         "versionCode": {"type": "integer", "description": "指定版本，默认取当前发布版"}},
         "required": []}},
    {"name": "clear_push",
     "description": "撤回进行中的推送通知。",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "get_security",
     "description": "查看最近一次 APK 上传的安全检测报告：签名核验（要求 CN 与 expected_cn 一致）、权限/SDK 安全信息、与上一版的 DEX 代码相似度、本地病毒启发式扫描结果与风险分。",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "get_audit",
     "description": "查看最近的后台审计日志（建号、发码、归零、发布、推送、启停等）。",
     "inputSchema": {"type": "object", "properties": {
         "limit": {"type": "integer", "description": "条数，1-200，默认 30"}}}},
    {"name": "health",
     "description": "检查服务健康状态、运行时间与请求统计。",
     "inputSchema": {"type": "object", "properties": {}}},
]

TOOL_IMPL = {
    "get_overview": tool_overview,
    "list_users": tool_list_users,
    "get_user_detail": tool_user_detail,
    "create_user": tool_create_user,
    "issue_otp": tool_issue_otp,
    "reset_counter": tool_reset_counter,
    "set_user_status": tool_set_status,
    "get_release": tool_release,
    "publish_apk_from_path": tool_publish_from_path,
    "publish_admin_apk_from_path": tool_publish_admin_from_path,
    "push_update": tool_push,
    "clear_push": tool_clear_push,
    "get_audit": tool_audit,
    "get_security": tool_security,
    "health": tool_health,
}
