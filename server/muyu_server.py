#!/usr/bin/env python3
"""电子木鱼 · 云端计数服务（Python3 标准库，单文件可部署）

安全模型
--------
* 账号只能由管理员用 admin.py 创建；APP 没有注册入口。
* 每个用户创建时生成一对 NIST P-256 密钥：公钥存服务端，私钥交给用户导入 APP。
* 登录 = 一次性验证码（管理员签发，5 分钟有效、一次性、错误 5 次作废）
        + 用该用户私钥对请求签名（证明持有私钥）。
* 登录成功换取会话 token（HMAC-SHA256，默认 30 天，可吊销）。
* 后续每个请求都要求：Bearer token + 时间戳在 ±120s 内 + 一次性 nonce
        + 对「方法/路径/时间戳/nonce/body 哈希」的 ECDSA 签名。
  服务端用公钥验签，并靠 nonce 缓存与 op_id 唯一约束双重防重放。
* 服务端不保存任何私钥；私钥只在创建时打印一次。

计数一致性
----------
客户端把每次敲击变成一条 (op_id, delta=1) 操作，本地先落库再上传；
服务端用 (user_id, op_id) 主键做幂等，重复上传只计一次。
所以断网、超时重试、恢复补传都不会多计或少计；换机时以服务端计数为准再叠加本地未上传操作。
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import re
import secrets
import signal
import socket
import ssl
import sys
import tempfile
import threading
import time
import traceback
from collections import deque
from http.server import BaseHTTPRequestHandler, HTTPServer
from logging.handlers import RotatingFileHandler
from socketserver import ThreadingMixIn

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import admin_web
import builder_local  # noqa: E402
import ec  # noqa: E402
import mcp_server  # noqa: E402
import mobile_admin  # noqa: E402
import pk as pk_mod  # noqa: E402
import jam as jam_mod  # noqa: E402
import auth_pwd as pwd_mod  # noqa: E402
import register as reg_mod  # noqa: E402
import shop as shop_mod  # noqa: E402
import feedback as feedback_mod  # noqa: E402
import tls_check  # noqa: E402
from store import Store  # noqa: E402

def _read_version() -> str:
    """版本号写在 server/VERSION 里，升级时直接改文件即可，不用改代码。"""
    try:
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "VERSION")
        with open(path, "r", encoding="utf-8") as fh:
            return fh.read().strip()[:32] or "0.0.0"
    except OSError:
        return "0.0.0"


VERSION = _read_version()
USERNAME_RE = re.compile(r"^[A-Za-z0-9_.\-]{2,32}$")
NONCE_RE = re.compile(r"^[A-Za-z0-9_\-]{16,64}$")
OPID_RE = re.compile(r"^[A-Za-z0-9_\-]{8,64}$")
OTP_RE = re.compile(r"^\d{6}$")
# 设备指纹：客户端 SHA-256 取前 48 位十六进制；只允许小写 hex，长度 16~64
DEVICE_RE = re.compile(r"^[0-9a-f]{16,64}$")

DEFAULT_CONFIG = {
    "host": "0.0.0.0",
    "port": 28443,
    "cert_file": "tls/server.crt",
    "key_file": "tls/server.key",
    "db_path": "state/muyu.db",
    "state_dir": "state",
    "server_name": "muyu",
    "expect_hosts": ["localhost", "127.0.0.1"],
    "tls": {
        "min_version": "TLSv1.2",
        "max_validity_days": 4000,
        "handshake_timeout": 10,
    },
    "session_ttl_seconds": 31536000,     # 令牌 365 天，靠续期滚动延长
    "session_grace_seconds": 2592000,    # 过期后 30 天内仍可用私钥续期
    "clock_skew_seconds": 120,
    "max_body_bytes": 8192,
    "allow_otp_request_api": False,
    # 短信验证码（注册用）。provider: mock / aliyun / smsbao，详见 sms.py
    "sms": {
        "provider": "mock", "debug": True,
        "app_key": "", "app_secret": "",
        "sign_name": "", "template_code": "",
        "code_ttl": 300, "interval_sec": 60, "daily_limit": 5, "ip_hourly": 10,
    },
    "admin": {
        "path": "/admin",
        "session_ttl": 43200,
        "password_file": "admin.json",
        "max_upload_bytes": 33554432,
        # 飞牛桌面图标的网关反代口：只绑 127.0.0.1 的明文 HTTP，
        # 浏览器那一跳由飞牛 nginx 用系统证书兜住，公网仍然只有 28443 的 TLS 口。
        "http_host": "127.0.0.1",
        "http_port": 28444,
        # 飞牛统一网关用：网关连 /var/apps/<app>/target/app.sock，
        # 那个路径是软链到这里的；只允许本机 root 连。
        "unix_socket": "state/admin.sock",
    },
    "rate_limit": {
        "ip_per_sec": 30,
        "ip_burst": 60,
        "auth_per_10min": 12,
        "sync_per_sec": 50,
        "sync_burst": 100,
        "reset_per_hour": 20,
        "renew_per_hour": 90,
        "max_concurrent": 64,
        "max_concurrent_per_ip": 8,
    },
    "ban": {"max_auth_failures": 8, "window_seconds": 600, "ban_seconds": 1800},
    "log": {"file": "logs/server.log", "level": "INFO", "max_bytes": 5_242_880, "backups": 5},
}


def _deep_merge(base: dict, override: dict) -> dict:
    out = dict(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def load_config(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as fh:
        raw = json.load(fh)
    cfg = _deep_merge(DEFAULT_CONFIG, raw)
    base = os.path.dirname(os.path.abspath(path))
    for key in ("cert_file", "key_file", "db_path", "state_dir"):
        if not os.path.isabs(cfg[key]):
            cfg[key] = os.path.normpath(os.path.join(base, cfg[key]))
    if not os.path.isabs(cfg["log"]["file"]):
        cfg["log"]["file"] = os.path.normpath(os.path.join(base, cfg["log"]["file"]))
    return cfg


# --------------------------------------------------------------------------
# 限流 / 封禁
# --------------------------------------------------------------------------

class TokenBucket:
    def __init__(self, rate: float, burst: float):
        self.rate = rate
        self.burst = burst
        self._data: dict[str, tuple[float, float]] = {}
        self._lock = threading.Lock()

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        with self._lock:
            tokens, last = self._data.get(key, (self.burst, now))
            tokens = min(self.burst, tokens + (now - last) * self.rate)
            if tokens < 1.0:
                self._data[key] = (tokens, now)
                return False
            self._data[key] = (tokens - 1.0, now)
            if len(self._data) > 20000:
                cutoff = now - 300
                self._data = {k: v for k, v in self._data.items() if v[1] > cutoff}
            return True


class FixedWindow:
    def __init__(self, limit: int, window: int):
        self.limit = limit
        self.window = window
        self._data: dict[str, tuple[int, int]] = {}
        self._lock = threading.Lock()

    def allow(self, key: str) -> bool:
        now = int(time.time())
        slot = now // self.window
        with self._lock:
            stored_slot, count = self._data.get(key, (slot, 0))
            if stored_slot != slot:
                stored_slot, count = slot, 0
            count += 1
            self._data[key] = (stored_slot, count)
            if len(self._data) > 20000:
                self._data = {k: v for k, v in self._data.items() if v[0] >= slot - 1}
            return count <= self.limit


class Gate:
    """并发闸门：全局 + 单 IP 上限，防止线程被瞬间打爆。"""

    def __init__(self, max_total: int, max_per_ip: int):
        self.max_total = max_total
        self.max_per_ip = max_per_ip
        self._total = 0
        self._per_ip: dict[str, int] = {}
        self._lock = threading.Lock()

    def enter(self, ip: str) -> bool:
        with self._lock:
            if self._total >= self.max_total:
                return False
            if self._per_ip.get(ip, 0) >= self.max_per_ip:
                return False
            self._total += 1
            self._per_ip[ip] = self._per_ip.get(ip, 0) + 1
            return True

    def leave(self, ip: str) -> None:
        with self._lock:
            self._total = max(0, self._total - 1)
            if ip in self._per_ip:
                self._per_ip[ip] -= 1
                if self._per_ip[ip] <= 0:
                    del self._per_ip[ip]


class NonceCache:
    def __init__(self, ttl: int = 600):
        self.ttl = ttl
        self._data: dict[tuple[int, str], float] = {}
        self._lock = threading.Lock()

    def check_and_store(self, uid: int, nonce: str) -> bool:
        now = time.monotonic()
        key = (uid, nonce)
        with self._lock:
            exp = self._data.get(key)
            if exp is not None and exp > now:
                return False
            self._data[key] = now + self.ttl
            if len(self._data) > 50000:
                self._data = {k: v for k, v in self._data.items() if v > now}
            return True


class BanList:
    def __init__(self, max_failures: int, window: int, ban_seconds: int):
        self.max_failures = max_failures
        self.window = window
        self.ban_seconds = ban_seconds
        self._fails: dict[str, deque] = {}
        self._bans: dict[str, float] = {}
        self._lock = threading.Lock()

    def banned(self, ip: str) -> bool:
        now = time.monotonic()
        with self._lock:
            until = self._bans.get(ip)
            if until and until > now:
                return True
            if until:
                del self._bans[ip]
            return False

    def record_failure(self, ip: str) -> None:
        now = time.monotonic()
        with self._lock:
            queue = self._fails.setdefault(ip, deque())
            queue.append(now)
            while queue and queue[0] < now - self.window:
                queue.popleft()
            if len(queue) >= self.max_failures:
                self._bans[ip] = now + self.ban_seconds
                self._fails.pop(ip, None)

    def clear(self, ip: str) -> None:
        with self._lock:
            self._fails.pop(ip, None)


# --------------------------------------------------------------------------
# 应用上下文
# --------------------------------------------------------------------------

class App:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.cfg_path = ""          # main() 里补上，后台改设置时要写回这个文件
        self.store = Store(cfg["db_path"])
        self.logger = _make_logger(cfg)
        self.secret = _load_secret(cfg["state_dir"])
        rl = cfg["rate_limit"]
        self.ip_bucket = TokenBucket(rl["ip_per_sec"], rl["ip_burst"])
        self.auth_window = FixedWindow(rl["auth_per_10min"], 600)
        self.sync_bucket = TokenBucket(rl["sync_per_sec"], rl["sync_burst"])
        self.reset_window = FixedWindow(rl["reset_per_hour"], 3600)
        self.renew_window = FixedWindow(rl.get("renew_per_hour", 60), 3600)
        # 匹配池上传：每账号每小时 12 次就够（客户端只在启动/手动触发时传）
        self.pool_window = FixedWindow(12, 3600)
        self.gate = Gate(rl["max_concurrent"], rl["max_concurrent_per_ip"])
        self.nonces = NonceCache(ttl=cfg["clock_skew_seconds"] * 4)
        ban = cfg["ban"]
        self.bans = BanList(ban["max_auth_failures"], ban["window_seconds"], ban["ban_seconds"])
        self.admin_window = FixedWindow(10, 600)   # 后台登录：10 次 / 10 分钟 / IP
        self.version = VERSION
        self.tls_info: dict = {}
        self.started_at = int(time.time())
        self.stats = {"requests": 0, "bad_sig": 0, "replay": 0, "rate_limited": 0}
        # 通用版：首次启动不再生成随机密码。管理员打开网页后台后走向导，
        # 自己设账号密码，最后一页选择是否加入全国匹配池。
        # 初始化之前手机端管理 App 一律不可用（没有凭证，也没有安装包可生成）。
        if admin_web.setup_needed(self):
            self.logger.warning("=" * 58)
            self.logger.warning("  后台尚未初始化")
            self.logger.warning("  请用电脑浏览器打开：http://<服务器IP>:%s/admin",
                                (cfg.get("admin") or {}).get("http_port", 28444))
            self.logger.warning("  首次进入会启动初始化向导：设置账号密码 → 选择是否加入匹配池")
            self.logger.warning("  初始化完成后，才能登录后台、生成手机端管理 App 安装包")
            self.logger.warning("=" * 58)

    def prune_loop(self) -> None:
        while True:
            time.sleep(6 * 3600)
            try:
                self.store.prune()
            except Exception:
                self.logger.warning("prune failed", exc_info=True)


def _load_secret(state_dir: str) -> bytes:
    os.makedirs(state_dir, exist_ok=True)
    path = os.path.join(state_dir, "secret.key")
    if os.path.exists(path):
        with open(path, "rb") as fh:
            data = fh.read().strip()
        return bytes.fromhex(data.decode())
    secret = secrets.token_bytes(32)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(secret.hex())
    return secret


def _make_logger(cfg: dict) -> logging.Logger:
    logger = logging.getLogger("muyu")
    logger.setLevel(getattr(logging, cfg["log"]["level"].upper(), logging.INFO))
    logger.handlers.clear()
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    stream = logging.StreamHandler()
    stream.setFormatter(fmt)
    logger.addHandler(stream)
    try:
        os.makedirs(os.path.dirname(cfg["log"]["file"]), exist_ok=True)
        fh = RotatingFileHandler(cfg["log"]["file"], maxBytes=cfg["log"]["max_bytes"],
                                 backupCount=cfg["log"]["backups"], encoding="utf-8")
        fh.setFormatter(fmt)
        logger.addHandler(fh)
    except Exception:
        pass
    return logger


# --------------------------------------------------------------------------
# 工具函数
# --------------------------------------------------------------------------

def b64u_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def b64u_decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def canonical_string(method: str, path: str, ts: int, nonce: str, body: bytes) -> bytes:
    return "\n".join([
        "MUYU1", method.upper(), path, str(ts), nonce,
        hashlib.sha256(body).hexdigest(),
    ]).encode("utf-8")


def make_token(secret: bytes, uid: int, sid: str, ttl: int) -> tuple[str, int]:
    now = int(time.time())
    exp = now + ttl
    payload = json.dumps({"uid": uid, "sid": sid, "iat": now, "exp": exp},
                         separators=(",", ":")).encode()
    body = b64u_encode(payload)
    sig = hmac.new(secret, body.encode(), hashlib.sha256).digest()
    return body + "." + b64u_encode(sig), exp


def read_token(secret: bytes, token: str, ignore_exp: bool = False):
    if not token or token.count(".") != 1 or len(token) > 512:
        return None
    body, sig = token.split(".", 1)
    expected = b64u_encode(hmac.new(secret, body.encode(), hashlib.sha256).digest())
    if not hmac.compare_digest(sig, expected):
        return None
    try:
        payload = json.loads(b64u_decode(body))
    except Exception:
        return None
    if not isinstance(payload, dict):
        return None
    if not ignore_exp and int(payload.get("exp", 0)) < int(time.time()):
        return "expired"
    return payload


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, extra: dict | None = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.extra = extra or {}


# --------------------------------------------------------------------------
# HTTP 处理
# --------------------------------------------------------------------------

class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "muyu"
    sys_version = ""
    app: App  # 由 build_server 注入

    # ---- 基础 ----

    def log_message(self, fmt, *args):  # 关掉 stderr 默认日志，走自建 logger
        self.app.logger.debug("%s %s", self.address_string(), fmt % args)

    def _common_headers(self) -> None:
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        # 后台页面要被飞牛桌面用 iframe 嵌进去（/app/muyu-admin），
        # 所以那一页显式跳过这条；其余响应照旧只允许同源。
        if not getattr(self, "allow_frame", False):
            self.send_header("X-Frame-Options", "SAMEORIGIN")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Strict-Transport-Security", "max-age=31536000")

    def _send_json(self, status: int, payload: dict,
                   extra_headers: list | None = None) -> None:
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self._common_headers()
            for key, value in (extra_headers or []):
                # HTTP 头只能是 latin-1。中文提示（例如「模块编译失败：…」）直接塞会
                # 抛 UnicodeEncodeError，把整个响应变成 500，所以这里做一次百分号编码。
                try:
                    str(value).encode("latin-1")
                    safe = str(value)
                except UnicodeEncodeError:
                    from urllib.parse import quote
                    safe = quote(str(value), safe=" -._~/:,;=+%()[]")
                self.send_header(key, safe)
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True

    def _send_file(self, path: str, content_type: str, filename: str) -> None:
        """整包发送（APK 只有几 MB，不做 Range，省得引入分片逻辑）。"""
        size = os.path.getsize(path)
        try:
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(size))
            self.send_header("Content-Disposition", 'attachment; filename="%s"' % filename)
            self._common_headers()
            self.end_headers()
            with open(path, "rb") as f:
                while True:
                    chunk = f.read(65536)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True

    def _send_bytes(self, data: bytes, content_type: str, filename: str = "",
                    extra_headers: list | None = None) -> None:
        """发内存里的二进制（例如动态打包的客户端安装包 zip）。"""
        try:
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            if filename:
                self.send_header("Content-Disposition",
                                 'attachment; filename="%s"' % filename)
            self.send_header("Cache-Control", "no-store")
            for key, value in (extra_headers or []):
                # HTTP 头只能是 latin-1。中文提示（例如「模块编译失败：…」）直接塞会
                # 抛 UnicodeEncodeError，把整个响应变成 500，所以这里做一次百分号编码。
                try:
                    str(value).encode("latin-1")
                    safe = str(value)
                except UnicodeEncodeError:
                    from urllib.parse import quote
                    safe = quote(str(value), safe=" -._~/:,;=+%()[]")
                self.send_header(key, safe)
            self._common_headers()
            self.end_headers()
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True

    def _ok(self, **payload) -> None:
        payload.setdefault("ok", True)
        payload["serverTime"] = int(time.time())
        self._send_json(200, payload)

    def _fail(self, status: int, code: str, message: str, extra: dict | None = None) -> None:
        payload = {"ok": False, "code": code, "message": message,
                   "serverTime": int(time.time())}
        if extra:
            payload.update(extra)
        self._send_json(status, payload)

    def _client_ip(self) -> str:
        ip = self.client_address[0] if self.client_address else "?"
        # 双栈监听时 IPv4 客户端表现为 ::ffff:10.0.0.2，归一化后限流/封禁才一致
        if ip.startswith("::ffff:"):
            return ip[7:]
        return ip

    def _headers_ok(self) -> bool:
        # 头部数量/长度闸门（http.server 本身还有 64KB 单行限制）
        if len(self.headers) > 40:
            self.close_connection = True
            return False
        return True

    def _stream_to_temp(self, cap: int, suffix: str = ".zip") -> str:
        """大文件流式写临时文件，不占内存。返回临时路径。"""
        if self.headers.get("Transfer-Encoding"):
            raise ApiError(400, "BAD_REQUEST", "不支持分块传输，请带 Content-Length")
        raw = self.headers.get("Content-Length")
        if not raw or not raw.isdigit():
            raise ApiError(411, "LENGTH_REQUIRED", "缺少 Content-Length")
        length = int(raw)
        if length <= 0:
            raise ApiError(400, "BAD_REQUEST", "空的请求体")
        if length > cap:
            self.close_connection = True
            raise ApiError(413, "PAYLOAD_TOO_LARGE",
                           "文件太大（上限 %.1f GB）" % (cap / 1073741824))
        fd, path = tempfile.mkstemp(prefix="muyu-up-", suffix=suffix)
        remain = length
        try:
            with os.fdopen(fd, "wb") as fh:
                while remain > 0:
                    chunk = self.rfile.read(min(1024 * 1024, remain))
                    if not chunk:
                        break
                    fh.write(chunk)
                    remain -= len(chunk)
            if remain > 0:
                raise ApiError(400, "INCOMPLETE", "上传中断，收到 %d 字节"
                               % (length - remain))
            return path
        except Exception:
            try:
                os.remove(path)
            except OSError:
                pass
            raise

    def _read_body(self, limit: int | None = None) -> bytes:
        if self.headers.get("Transfer-Encoding"):
            raise ApiError(400, "BAD_REQUEST", "不支持分块传输")
        cap = self.app.cfg["max_body_bytes"] if limit is None else limit
        raw_len = self.headers.get("Content-Length")
        length = 0
        if raw_len:
            if not raw_len.isdigit():
                raise ApiError(400, "BAD_REQUEST", "Content-Length 非法")
            length = int(raw_len)
        if length > cap:
            self.close_connection = True
            raise ApiError(413, "PAYLOAD_TOO_LARGE", "请求体过大")
        if length <= 0:
            return b""
        return self.rfile.read(length)

    def _parse_json(self, body: bytes) -> dict:
        if not body:
            return {}
        try:
            data = json.loads(body)
        except Exception:
            raise ApiError(400, "BAD_REQUEST", "JSON 解析失败")
        if not isinstance(data, dict):
            raise ApiError(400, "BAD_REQUEST", "请求体必须是对象")
        return data

    # ---- 安全前置 ----

    def _preflight(self) -> None:
        app = self.app
        ip = self._client_ip()
        app.stats["requests"] += 1
        if app.bans.banned(ip):
            raise ApiError(403, "BANNED", "来源已被临时封禁")
        if not app.ip_bucket.allow(ip):
            app.stats["rate_limited"] += 1
            raise ApiError(429, "RATE_LIMITED", "请求过于频繁")
        if not self._headers_ok():
            raise ApiError(431, "BAD_HEADERS", "请求头过多")

    def _signed_auth(self, body: bytes, need_token: bool = True,
                     allow_expired_token: bool = False):
        """校验 token + 时间戳 + nonce + ECDSA 签名，返回 (user_row, uid)。

        allow_expired_token=True 只给 /auth/renew 用：令牌过期了也先放行到
        「验签 + 会话未撤销 + 在宽限期内」这一步，靠私钥把会话续上，
        免得用户隔了两三个月没用就得重新找管理员要验证码。
        """
        app = self.app
        ip = self._client_ip()

        username = (self.headers.get("X-Muyu-User") or "").strip()
        ts_raw = (self.headers.get("X-Muyu-Ts") or "").strip()
        nonce = (self.headers.get("X-Muyu-Nonce") or "").strip()
        sig_b64 = (self.headers.get("X-Muyu-Sig") or "").strip()

        if not (username and ts_raw.isdigit() and nonce and sig_b64):
            raise ApiError(401, "UNAUTHORIZED", "缺少签名头")
        if not USERNAME_RE.match(username):
            raise ApiError(401, "UNAUTHORIZED", "用户名非法")
        if not NONCE_RE.match(nonce):
            raise ApiError(401, "UNAUTHORIZED", "nonce 非法")
        if len(sig_b64) > 200:
            raise ApiError(401, "UNAUTHORIZED", "签名过长")

        ts = int(ts_raw)
        now = int(time.time())
        if abs(now - ts) > app.cfg["clock_skew_seconds"]:
            raise ApiError(401, "CLOCK_SKEW", "客户端时间偏差过大")

        user = app.store.user_by_name(username)
        if user is None:
            raise ApiError(401, "UNAUTHORIZED", "账号不存在")
        if user["status"] != "active":
            raise ApiError(403, "FORBIDDEN", "账号已停用")

        token_payload = None
        if need_token:
            auth = self.headers.get("Authorization") or ""
            if not auth.startswith("Bearer "):
                raise ApiError(401, "UNAUTHORIZED", "缺少会话令牌")
            token_payload = read_token(app.secret, auth[7:].strip(),
                                       ignore_exp=allow_expired_token)
            if token_payload is None:
                raise ApiError(401, "TOKEN_INVALID", "会话令牌无效")
            if token_payload == "expired":
                raise ApiError(401, "TOKEN_EXPIRED", "会话令牌已过期")
            if int(token_payload.get("uid", -1)) != int(user["id"]):
                raise ApiError(401, "TOKEN_INVALID", "令牌与账号不匹配")
            if not allow_expired_token:
                # 续期接口自己会连同宽限期、撤销状态、设备绑定一起判断，
                # 这里不能先用 session_valid 把过期令牌毙掉
                if not app.store.session_valid(str(token_payload.get("sid")), int(user["id"])):
                    raise ApiError(401, "TOKEN_REVOKED", "会话已失效，请重新登录")

        try:
            pub = base64.b64decode(user["pubkey"], validate=True)
        except Exception:
            raise ApiError(500, "INTERNAL", "账号公钥损坏")

        message = canonical_string(self.command, self.path.split("?")[0], ts, nonce, body)
        try:
            sig = base64.b64decode(sig_b64, validate=True)
        except Exception:
            raise ApiError(401, "BAD_SIGNATURE", "签名编码非法")

        if not ec.verify(pub, message, sig):
            app.stats["bad_sig"] += 1
            app.bans.record_failure(ip)
            app.store.audit("bad_signature", username, ip)
            raise ApiError(401, "BAD_SIGNATURE", "签名校验失败")

        if not app.nonces.check_and_store(int(user["id"]), nonce):
            app.stats["replay"] += 1
            app.store.audit("replay", username, ip, nonce[:16])
            raise ApiError(401, "REPLAY", "请求重复（nonce 已使用）")

        # 顺手记一笔设备与版本：每个签名请求都带，后台就能看到在线人数和版本分布。
        # 老客户端不带这两个头，note_device 会直接忽略，不影响功能。
        version_name, version_code = self._app_version()
        device_id = (self.headers.get("X-Muyu-Device") or "").strip()
        app.store.note_device(int(user["id"]), device_id,
                              version_name, version_code, ip)
        # 刚升级完的首个请求：清掉同一台手机在旧版本下留下的「影子设备」
        if (self.headers.get("X-Muyu-Upgrade") or "").strip() == "1":
            removed = app.store.drop_shadow_devices(int(user["id"]), device_id,
                                                    ip, version_code)
            if removed:
                app.logger.info("upgrade cleanup: removed %d shadow device(s) for uid=%s",
                                removed, user["id"])

        return user, int(user["id"])

    def _app_version(self) -> tuple[str, int]:
        raw = (self.headers.get("X-Muyu-App") or "").strip()
        if not raw:
            return "", 0
        name, _, code = raw.partition("/")
        name = re.sub(r"[^0-9A-Za-z._\-]", "", name)[:24]
        try:
            code_int = int(code)
        except ValueError:
            code_int = 0
        if code_int < 0 or code_int > 2_000_000_000:
            code_int = 0
        return name, code_int

    # ---- 路由 ----

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def do_PUT(self):
        self._dispatch("PUT")

    def do_DELETE(self):
        self._dispatch("DELETE")

    def _dispatch(self, method: str) -> None:
        # MCP 内网口只服务 /mcp，别的路径一律不认（缩小暴露面）
        if getattr(self.server, "mcp_only", False):
            if self.path.split("?")[0].rstrip("/") != "/mcp":
                raise ApiError(404, "NOT_FOUND", "接口不存在")
        # 飞牛网关会把 /app/<appname>/... 反代过来（前缀是否剥掉看版本），
        # 这里两种都认，统一归一化成 /admin 或 /admin/api/...
        if getattr(self.server, "admin_mode", False):
            self.path = _admin_http_path(self.path)
        path = self.path.split("?")[0].rstrip("/") or "/"
        started = time.monotonic()
        status = 200
        try:
            # 木鱼后台只在管理端口（unix socket / 127.0.0.1）裸露；
            # 公网口一律 404 —— 必须先登录飞牛后台，由网关转发到 app.sock 才够得着。
            # （admin.expose_on_public 只给自测用，生产配置不要打开）
            # 例外：手机端 /mapi/* 必须能从公网进（App 是独立客户端），
            # 它自带 30 天令牌 + HMAC 签名 + 限流 + 锁账号，比 cookie 那套更硬。
            if not getattr(self.server, "admin_mode", False) \
                    and not (self.app.cfg.get("admin") or {}).get("expose_on_public") \
                    and (path == "/admin" or path.startswith("/admin/")) \
                    and not path.startswith("/mapi/"):
                raise ApiError(404, "NOT_FOUND", "接口不存在")
            self._preflight()
            # 编译模块上传：几百 MB 到 GB 级，走流式写盘，不读进内存
            if method == "POST" and path == "/admin/api/builder/upload":
                tmp = self._stream_to_temp(builder_local.MAX_MODULE_BYTES)
                admin_web.api_builder_upload(self, tmp)
                return
            # 只检测不安装：上传同样的 zip，返回清单/入口/可疑项
            if method == "POST" and path == "/admin/api/builder/inspect":
                tmp = self._stream_to_temp(builder_local.MAX_MODULE_BYTES)
                admin_web.api_builder_inspect(self, tmp)
                return
            # 只有后台发布接口吃大包（APK 几 MB），其余仍旧 8KB 上限
            limit = None
            if path in ("/admin/api/publish", "/mapi/publish"):
                limit = int((self.app.cfg.get("admin") or {}).get("max_upload_bytes")
                            or admin_web.DEFAULT_MAX_UPLOAD)
            elif path == "/api/v1/feedback":
                # 反馈带截图/视频（base64 放 JSON 里），单独放宽到 20MB；
                # 具体单文件大小仍由 feedback 模块逐个校验
                limit = feedback_mod.BODY_CAP
            body = self._read_body(limit)
            # 手机端请求签名覆盖 body，这里先把摘要留好（不额外复制大文件）
            self.body_sha256 = hashlib.sha256(body).hexdigest() if body else \
                hashlib.sha256(b"").hexdigest()
            handler = ROUTES.get((method, path))
            if handler is None:
                if method not in ("GET", "POST"):
                    raise ApiError(405, "METHOD_NOT_ALLOWED", "方法不允许")
                raise ApiError(404, "NOT_FOUND", "接口不存在")
            handler(self, body)
        except ApiError as exc:
            status = exc.status
            self._fail(exc.status, exc.code, exc.message, exc.extra)
        except admin_web.AdminError as exc:
            status = exc.status
            self._fail(exc.status, exc.code, exc.message)
        except pk_mod.PKError as exc:
            status = exc.status
            self._fail(exc.status, exc.code, exc.message)
        except jam_mod.JamError as exc:
            status = exc.status
            self._fail(exc.status, exc.code, exc.message)
        except pwd_mod.PwdError as exc:
            status = exc.status
            self._fail(exc.status, exc.code, exc.message)
        except reg_mod.RegError as exc:
            status = exc.status
            self._fail(exc.status, exc.code, exc.message)
        except shop_mod.ShopError as exc:
            status = exc.status
            self._fail(exc.status, exc.code, exc.message)
        except feedback_mod.FeedbackError as exc:
            status = exc.status
            self._fail(exc.status, exc.code, exc.message)
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            self.close_connection = True
            return
        except Exception:
            status = 500
            self.app.logger.error("unhandled error on %s %s\n%s", method, path,
                                  traceback.format_exc())
            self._fail(500, "INTERNAL", "服务器内部错误")
        finally:
            elapsed = (time.monotonic() - started) * 1000
            self.app.logger.info("%s %s %s %s %dms", self._client_ip(), method, path,
                                 status, elapsed)


# ---- 具体接口 ----

def api_health(h: Handler, body: bytes) -> None:
    h._ok(service="muyu", version=VERSION, uptime=int(time.time()) - h.app.started_at)


def api_auth_mode(h: Handler, body: bytes) -> None:
    """公开：客户端登录页据此决定显示「手机号 + 验证码」还是「激活码」。

    只回模式与「能否注册」，不暴露任何密钥；登录前也要能调用，所以不验签。
    """
    import auth_mode
    h._ok(**auth_mode.public_info(h.app))


def _update_dir(app) -> str:
    cfg = app.cfg.get("update") or {}
    d = cfg.get("dir") or os.path.join(os.path.dirname(app.cfg["db_path"]), "update")
    return os.path.abspath(d)


def api_app_latest(h: Handler, body: bytes) -> None:
    """公开的版本信息：客户端启动时拉一次，比对 versionCode。不含任何敏感内容。

    管理员在后台点「推送」后，这里会多一个 push 字段，客户端看到就会立刻弹窗，
    不用等它自己的 3 小时自动检查周期。
    """
    meta_path = os.path.join(_update_dir(h.app), "version.json")
    if not os.path.isfile(meta_path):
        raise ApiError(404, "NO_RELEASE", "还没有发布过安装包")
    try:
        with open(meta_path, "r", encoding="utf-8") as f:
            meta = json.load(f)
    except Exception:
        h.app.logger.error("version.json 解析失败")
        raise ApiError(500, "BAD_RELEASE", "版本信息损坏")
    if not isinstance(meta, dict) or "versionCode" not in meta:
        raise ApiError(500, "BAD_RELEASE", "版本信息缺少 versionCode")
    push = h.app.store.kv_get("push")
    if isinstance(push, dict) and int(push.get("versionCode") or 0) > 0:
        meta = dict(meta)
        meta["push"] = {
            "versionCode": int(push.get("versionCode") or 0),
            "versionName": str(push.get("versionName") or ""),
            "message": str(push.get("message") or ""),
            "force": bool(push.get("force")),
            "at": int(push.get("at") or 0),
        }
    h._ok(**meta)


def api_presence(h: Handler, body: bytes) -> None:
    """心跳：APP 在前台时每分钟一次，用来算在线人数。

    签名请求，服务端顺便把设备型号/版本记进 devices 表（note_device 自带节流），
    所以就算客户端不发心跳，只要还在敲，后台也能看到它在线。
    """
    app = h.app
    user, uid = h._signed_auth(body)
    data = h._parse_json(body)
    try:
        version_code = int(data.get("versionCode") or 0)
    except (TypeError, ValueError):
        version_code = 0
    device_id = str(data.get("deviceId") or "")[:64]
    app.store.note_device(uid, device_id, str(data.get("appVersion") or "")[:24],
                          version_code, h._client_ip())
    try:
        push_ack = int(data.get("pushAck") or 0)
    except (TypeError, ValueError):
        push_ack = 0
    app.store.ack_push(uid, device_id, push_ack)
    app.store.touch(uid)
    h._ok(online=len(app.store.online_users(300)))


def api_app_download(h: Handler, body: bytes) -> None:
    cfg = h.app.cfg.get("update") or {}
    name = cfg.get("file") or "muyu.apk"
    path = os.path.join(_update_dir(h.app), name)
    if not os.path.isfile(path):
        raise ApiError(404, "NO_RELEASE", "安装包不存在")
    h._send_file(path, "application/vnd.android.package-archive", name)


def api_tls(h: Handler, body: bytes) -> None:
    info = h.app.tls_info or {}
    h._ok(sha256=info.get("sha256"), pinned=info.get("pinned"),
          not_after=info.get("not_after"), san=info.get("san"))


LAN_NETS = [ipaddress.ip_network(n) for n in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",
    "100.64.0.0/10",      # 运营商大内网 / 部分光猫会给这个段
    "169.254.0.0/16", "127.0.0.0/8",
    "fc00::/7", "fe80::/10", "::1/128",
)]


def _is_lan_ip(ip: str, host: str = "") -> bool:
    """是不是从家里内网进来的。

    只看来源地址会误判：在家用公网域名访问时，请求经过路由器回环，
    服务端看到的源地址可能是公网出口 IP。所以再补两个判断：
      1. 请求的 Host 本身就是内网地址（192.168.x / *.local）；
      2. 源地址落在上面的内网段（含 100.64/10 这种运营商大内网）。
    """
    raw = (ip or "").strip()
    if raw.startswith("::ffff:"):
        raw = raw[7:]
    try:
        addr = ipaddress.ip_address(raw)
    except ValueError:
        addr = None
    if addr is not None and any(addr in net for net in LAN_NETS if net.version == addr.version):
        return True
    h = (host or "").split(":")[0].strip().lower()
    if h in ("localhost",) or h.endswith(".local"):
        return True
    try:
        haddr = ipaddress.ip_address(h)
        return any(haddr in net for net in LAN_NETS if net.version == haddr.version)
    except ValueError:
        return False


def api_login(h: Handler, body: bytes) -> None:
    app = h.app
    # 激活码登录只在 activation 模式下开放；切成短信模式后这个入口自动关掉
    import auth_mode
    if auth_mode.strict(app) and auth_mode.mode(app) != auth_mode.MODE_ACTIVATION:
        raise ApiError(403, "MODE_SMS",
                       "当前是手机验证码登录模式，请用手机号登录")
    ip = h._client_ip()
    if not app.auth_window.allow("ip:" + ip):
        raise ApiError(429, "RATE_LIMITED", "登录尝试过多，请稍后再试")

    data = h._parse_json(body)
    username = str(data.get("username") or "").strip()
    otp = str(data.get("otp") or "").strip()
    if not USERNAME_RE.match(username):
        raise ApiError(400, "BAD_REQUEST", "账号格式不正确")
    if not OTP_RE.match(otp):
        raise ApiError(400, "BAD_REQUEST", "验证码必须是 6 位数字")

    header_user = (h.headers.get("X-Muyu-User") or "").strip()
    if header_user != username:
        raise ApiError(401, "UNAUTHORIZED", "账号与签名头不一致")

    user, uid = h._signed_auth(body, need_token=False)

    ok, reason = app.store.verify_otp(uid, otp)
    if not ok:
        app.bans.record_failure(ip)
        app.store.audit("login_fail", username, ip, reason)
        msg = {"no_otp": "没有可用的验证码，请联系管理员获取",
               "expired": "验证码已过期，请联系管理员重新获取",
               "too_many_attempts": "验证码尝试次数过多，请重新获取",
               "bad_code": "验证码错误"}.get(reason, "验证码校验失败")
        raise ApiError(401, "BAD_OTP", msg)

    sid = secrets.token_urlsafe(24)
    ttl = int(app.cfg["session_ttl_seconds"])
    device_id = str(data.get("deviceId") or "").strip()[:64]
    if device_id and not DEVICE_RE.match(device_id):
        raise ApiError(400, "BAD_REQUEST", "设备标识格式不正确")
    # 单设备策略（用户明确要求）：同一账号同一时间只允许一台设备在线。
    # 任何一次新登录都会作废该账号的全部旧会话，旧设备下次请求即 401 → 重新登录。
    # ⚠️ 这条对「测试」同样生效：联调 / 演练不要借用真人账号（mama / yhm / jie），
    # 否则会把机主踢下线。项目备了专用测试账号 simtest（见 dist/simtest-激活信息.txt）。
    app.store.revoke_all_sessions(uid)
    expires_at = app.store.create_session(uid, sid, ttl, ip,
                                          h.headers.get("User-Agent", "")[:120],
                                          device_id)
    token, _ = make_token(app.secret, uid, sid, ttl)
    count, rev = app.store.get_count(uid)
    app.bans.clear(ip)
    app.store.audit("login_ok", username, ip,
                    f"device={device_id[:12]}" if device_id else "device=-")
    # 注意：激活码登录**不换密钥** —— 用户手里那张激活码里的私钥就是当前的合法私钥，
    # 换掉会让客户端本地保存的旧私钥立刻失效（后续请求全部签名不通过）。
    # 密钥轮换只发生在密码登录（那时候客户端还没有私钥，必须服务端发一对新的）。
    h._ok(token=token, expiresAt=expires_at,
          user={"name": user["username"], "count": count, "rev": rev},
          deviceBound=bool(device_id),
          # 登录来源：设备弹窗要显示「内网登录」还是「外网 IP」
          clientIp=ip, homeNet=_is_lan_ip(ip, h.headers.get("Host", "")),
          # 内部研发账号标记：客户端据此显示水印与欢迎框（后台可勾选）
          internal=bool(user["internal"]) if "internal" in user.keys() else False,
          tlsPin=(app.tls_info or {}).get("pinned"))


def api_renew(h: Handler, body: bytes) -> None:
    """滑动续期：凭私钥 + 未撤销的会话换一个新的长期令牌。

    在宽限期内即使令牌已经过期也能续上 —— 只要手机没换、私钥还在、会话没被管理员撤销，
    就不需要再找管理员要验证码。设备指纹对不上则直接拒绝（私钥被拷到别的手机的情况）。
    """
    app = h.app
    ip = h._client_ip()
    if not app.renew_window.allow("ip:" + ip):
        raise ApiError(429, "RATE_LIMITED", "续期过于频繁，稍后再试")

    user, uid = h._signed_auth(body, need_token=True, allow_expired_token=True)
    data = h._parse_json(body)
    device_id = str(data.get("deviceId") or "").strip()[:64]
    if device_id and not DEVICE_RE.match(device_id):
        raise ApiError(400, "BAD_REQUEST", "设备标识格式不正确")

    auth = h.headers.get("Authorization") or ""
    payload = read_token(app.secret, auth[7:].strip(), ignore_exp=True)
    if not isinstance(payload, dict):
        raise ApiError(401, "TOKEN_INVALID", "会话令牌无效")
    sid = str(payload.get("sid") or "")

    ttl = int(app.cfg["session_ttl_seconds"])
    grace = int(app.cfg.get("session_grace_seconds", 0))
    result = app.store.renew_session(sid, uid, ttl, device_id, grace)
    if result == "DEVICE_MISMATCH":
        app.store.audit("renew_device_mismatch", user["username"], ip, device_id[:12])
        raise ApiError(403, "DEVICE_MISMATCH", "设备和这个会话绑定的设备不一致")
    if result is None:
        app.store.audit("renew_fail", user["username"], ip)
        raise ApiError(401, "TOKEN_REVOKED", "会话已失效，请重新登录")

    token, _ = make_token(app.secret, uid, sid, ttl)
    app.store.audit("renew_ok", user["username"], ip, device_id[:12] if device_id else "-")
    h._ok(token=token, expiresAt=int(result), deviceBound=bool(device_id),
          serverTime=int(time.time()))


def api_logout(h: Handler, body: bytes) -> None:
    user, uid = h._signed_auth(body)
    auth = h.headers.get("Authorization") or ""
    payload = read_token(h.app.secret, auth[7:].strip())
    if isinstance(payload, dict):
        h.app.store.revoke_session(str(payload.get("sid")))
    h.app.store.audit("logout", user["username"], h._client_ip())
    h._ok()


def _validate_ops(data: dict):
    ops = data.get("ops")
    if ops is None:
        ops = []
    if not isinstance(ops, list):
        raise ApiError(400, "BAD_REQUEST", "ops 必须是数组")
    if len(ops) > 200:
        raise ApiError(400, "BAD_REQUEST", "单次最多 200 条操作")
    now = int(time.time())
    clean = []
    seen = set()
    for item in ops:
        if not isinstance(item, dict):
            raise ApiError(400, "BAD_REQUEST", "操作格式错误")
        op_id = str(item.get("id") or "")
        if not OPID_RE.match(op_id):
            raise ApiError(400, "BAD_REQUEST", "操作 id 非法")
        if op_id in seen:
            continue
        seen.add(op_id)
        try:
            delta = int(item.get("delta"))
        except Exception:
            raise ApiError(400, "BAD_REQUEST", "delta 必须是整数")
        if delta != 1:
            raise ApiError(400, "BAD_REQUEST", "delta 只允许 1")
        try:
            ts = int(item.get("ts") or now)
        except Exception:
            ts = now
        if abs(now - ts) > 30 * 86400:
            ts = now
        clean.append({"id": op_id, "delta": delta, "ts": ts})
    return clean


def api_sync(h: Handler, body: bytes) -> None:
    app = h.app
    user, uid = h._signed_auth(body)
    if not app.sync_bucket.allow("u:" + str(uid)):
        raise ApiError(429, "RATE_LIMITED", "敲击太快了，稍等一下")

    data = h._parse_json(body)
    ops = _validate_ops(data)
    count, rev, accepted = app.store.apply_ops(uid, ops)
    if accepted:
        app.logger.info("sync user=%s accepted=%d count=%d", user["username"], accepted, count)
    h._ok(count=count, rev=rev, accepted=accepted,
          acked=[op["id"] for op in ops])


def api_count(h: Handler, body: bytes) -> None:
    user, uid = h._signed_auth(body)
    count, rev = h.app.store.get_count(uid)
    h._ok(count=count, rev=rev, name=user["username"])


def api_profile(h: Handler, body: bytes) -> None:
    """账号档案：内部研发标记 + 登录来源。升级后没重新登录的老会话也能拿到，
    客户端启动时问一次，就知道要不要显示水印/欢迎框。"""
    user, uid = h._signed_auth(body)
    ip = h._client_ip()
    no = str(user["user_no"] or "") if "user_no" in user.keys() else ""
    if not no:
        no = h.app.store._make_user_no(uid)
    phone = str(user["phone"] or "") if "phone" in user.keys() else ""
    # 个人信息展示用：11 位号隐藏中间四位（159****9002），特殊号只留前三位
    if len(phone) == 11:
        masked = phone[:3] + "****" + phone[-4:]
    elif phone:
        masked = phone[:3] + "****"
    else:
        masked = ""
    h._ok(username=user["username"],
          userNo=no,
          phoneMasked=masked,
          internal=bool(user["internal"]) if "internal" in user.keys() else False,
          clientIp=ip, homeNet=_is_lan_ip(ip))


def api_pool_stats(h: Handler, body: bytes) -> None:
    """匹配池状态：数量、功德总量与候选名单（只有用户名 + 历史功德）。"""
    h._signed_auth(body)
    import pool
    st = pool.settings(h.app)
    st["candidates"] = h.app.store.pool_members(50) if st["acceptEnabled"] else []
    h._ok(**st)


def api_pool_contribute(h: Handler, body: bytes) -> None:
    """自愿上传：功德值一律取服务端权威计数，客户端不能自己报数。"""
    user, uid = h._signed_auth(body)
    if not h.app.pool_window.allow("u:" + str(uid)):
        raise ApiError(429, "RATE_LIMITED", "上传过于频繁，请稍后再试")
    import pool
    if not pool.accept_enabled(h.app):
        raise ApiError(403, "POOL_DISABLED", "服务端未开启匹配池接收")
    if not pool.upload_enabled(h.app):
        raise ApiError(403, "POOL_UPLOAD_OFF", "管理员尚未允许上传匹配池数据")
    count, _rev = h.app.store.get_count(uid)
    live = h.app.store.pool_recent_taps(uid, 300)
    h.app.store.pool_upsert(user["username"], count, live)
    # 开源部署同时把这份数据转发给总服务端；失败不影响本地返回
    pool.forward_contribution(h.app, user["username"], count, live, h._client_ip())
    st = pool.settings(h.app)
    h._ok(merit=count, liveTaps=live, members=st["members"])


def api_pool_leave(h: Handler, body: bytes) -> None:
    """撤销同意：按签名身份删掉池里自己的那一条，不留下历史。"""
    user, _uid = h._signed_auth(body)
    h.app.store.pool_remove(user["username"])
    h._ok(left=True)


def api_reset(h: Handler, body: bytes) -> None:
    app = h.app
    user, uid = h._signed_auth(body)
    if not app.reset_window.allow("u:" + str(uid)):
        raise ApiError(429, "RATE_LIMITED", "归零过于频繁")
    data = h._parse_json(body)
    try:
        expected_rev = int(data.get("expectedRev"))
    except Exception:
        raise ApiError(400, "BAD_REQUEST", "expectedRev 必须是整数")
    result = app.store.reset_count(uid, expected_rev)
    if result is None:
        count, rev = app.store.get_count(uid)
        app.store.audit("reset_conflict", user["username"], h._client_ip(),
                        f"client_rev={expected_rev} server_rev={rev}")
        raise ApiError(409, "CONFLICT", f"计数已变化（服务端 rev={rev}, count={count}）",
                       {"count": count, "rev": rev})
    count, rev = result
    app.store.audit("reset", user["username"], h._client_ip())
    h._ok(count=count, rev=rev)


def api_request_otp(h: Handler, body: bytes) -> None:
    app = h.app
    if not app.cfg.get("allow_otp_request_api"):
        raise ApiError(403, "FORBIDDEN", "自助获取验证码已关闭，请联系管理员")
    data = h._parse_json(body)
    username = str(data.get("username") or "").strip()
    if not USERNAME_RE.match(username):
        raise ApiError(400, "BAD_REQUEST", "账号格式不正确")
    if not app.auth_window.allow("otp:" + username):
        raise ApiError(429, "RATE_LIMITED", "请求过于频繁")
    user = app.store.user_by_name(username)
    if user is not None and user["status"] == "active":
        code = app.store.issue_otp(int(user["id"]))
        spool = os.path.join(app.cfg["state_dir"], "otp_outbox.jsonl")
        with open(spool, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"ts": int(time.time()), "username": username,
                                 "code": code}, ensure_ascii=False) + "\n")
        app.store.audit("otp_requested", username, h._client_ip())
    h._ok(message="如果账号存在，验证码已生成并交由管理员转发")


# ---------------------------------------------------------------------------
# 2.0.0 装扮商店 + 房间展示事件流
# ---------------------------------------------------------------------------

def _internal_of(user) -> bool:
    return bool(user["internal"]) if "internal" in user.keys() else False


def api_shop_catalog(h: Handler, body: bytes) -> None:
    user, uid = h._signed_auth(body)
    h._ok(**h.app.store.shop_catalog(uid, _internal_of(user)))


def api_shop_buy(h: Handler, body: bytes) -> None:
    user, uid = h._signed_auth(body)
    data = h._parse_json(body)
    item = str(data.get("itemId") or "").strip()
    h.app.store.audit("shop_buy", user["username"], h._client_ip(), item)
    h._ok(**h.app.store.shop_buy(uid, item, _internal_of(user)))


def api_shop_equip(h: Handler, body: bytes) -> None:
    user, uid = h._signed_auth(body)
    data = h._parse_json(body)
    slot = str(data.get("slot") or "").strip()
    item = str(data.get("itemId") or "").strip()
    h.app.store.audit("shop_equip", user["username"], h._client_ip(), slot + "=" + item)
    h._ok(**h.app.store.shop_equip(uid, slot, item, _internal_of(user)))


def _require_room_member(h: Handler, kind: str, rid: int, uid: int) -> None:
    """只看自己所在房间的事件，防止拿着房间号偷看别人的敲击。"""
    conn = h.app.store._conn()
    if kind == "pk":
        r = conn.execute("SELECT host_uid,guest_uid FROM pk_rooms WHERE id=?", (rid,)).fetchone()
        if r is None or uid not in (int(r["host_uid"]), int(r["guest_uid"])):
            raise ApiError(403, "NOT_IN_ROOM", "你不在这个房间里")
    else:
        r = conn.execute("SELECT 1 FROM jam_members WHERE room_id=? AND uid=?",
                         (rid, int(uid))).fetchone()
        if r is None:
            raise ApiError(403, "NOT_IN_ROOM", "你不在这个房间里")


def api_room_events(h: Handler, body: bytes) -> None:
    user, uid = h._signed_auth(body)
    from urllib.parse import parse_qs, urlparse
    q = {k: v[0] for k, v in parse_qs(urlparse(h.path).query).items() if v}
    kind = str(q.get("kind") or "pk").strip().lower()
    if kind not in ("pk", "jam"):
        raise ApiError(400, "BAD_REQUEST", "房间类型不正确")
    try:
        rid = int(q.get("roomId") or 0)
        after = int(q.get("after") or 0)
    except (TypeError, ValueError):
        raise ApiError(400, "BAD_REQUEST", "参数不正确")
    if rid <= 0:
        raise ApiError(400, "BAD_REQUEST", "房间号不正确")
    _require_room_member(h, kind, rid, uid)
    events, last = h.app.store.room_events(kind, rid, max(after, 0))
    h._ok(events=events, lastSeq=last, srvMs=int(time.time() * 1000))


def api_room_tap(h: Handler, body: bytes) -> None:
    user, uid = h._signed_auth(body)
    data = h._parse_json(body)
    kind = str(data.get("kind") or "pk").strip().lower()
    try:
        rid = int(data.get("roomId") or 0)
    except (TypeError, ValueError):
        rid = 0
    if kind not in ("pk", "jam") or rid <= 0:
        raise ApiError(400, "BAD_REQUEST", "房间参数不正确")
    _require_room_member(h, kind, rid, uid)
    taps = data.get("taps") or []
    if not isinstance(taps, list):
        raise ApiError(400, "BAD_REQUEST", "taps 必须是数组")
    seq = h.app.store.room_taps(kind, rid, uid, taps)
    h._ok(seq=seq)


ROUTES = {
    ("GET", "/api/v1/health"): api_health,
    ("GET", "/api/v1/auth/mode"): api_auth_mode,     # 公开：登录页选哪种登录方式
    ("GET", "/api/v1/tls"): api_tls,
    ("GET", "/api/v1/app/latest"): api_app_latest,
    ("GET", "/api/v1/app/download"): api_app_download,
    ("GET", "/api/v1/count"): api_count,
    ("GET", "/api/v1/profile"): api_profile,
    ("GET", "/api/v1/pool/stats"): api_pool_stats,
    ("POST", "/api/v1/pool/contribute"): api_pool_contribute,
    ("POST", "/api/v1/pool/leave"): api_pool_leave,
    ("POST", "/api/v1/auth/login"): api_login,
    ("POST", "/api/v1/auth/logout"): api_logout,
    ("POST", "/api/v1/auth/renew"): api_renew,
    ("POST", "/api/v1/auth/request-otp"): api_request_otp,
    ("POST", "/api/v1/count/sync"): api_sync,
    ("POST", "/api/v1/count/reset"): api_reset,
    ("POST", "/api/v1/presence"): api_presence,

    # PK 对战（服务器中继，全部走签名 + HTTPS）
    ("POST", "/api/v1/pk/create"): pk_mod.api_pk_create,
    ("POST", "/api/v1/pk/join"): pk_mod.api_pk_join,
    ("GET", "/api/v1/pk/nearby"): pk_mod.api_pk_nearby,
    ("POST", "/api/v1/pk/hit"): pk_mod.api_pk_hit,
    ("POST", "/api/v1/pk/hits"): pk_mod.api_pk_hits,
    ("POST", "/api/v1/pk/kick"): pk_mod.api_pk_kick,
    ("GET", "/api/v1/pk/state"): pk_mod.api_pk_state,
    ("POST", "/api/v1/pk/ready"): pk_mod.api_pk_ready,
    ("POST", "/api/v1/pk/cancel"): pk_mod.api_pk_cancel,

    # 多人合奏（1.12.0）：≤7 人同房间，服务端时钟锚定的同步演奏
    ("POST", "/api/v1/jam/create"): jam_mod.api_jam_create,
    ("POST", "/api/v1/jam/join"): jam_mod.api_jam_join,
    ("GET", "/api/v1/jam/state"): jam_mod.api_jam_state,
    ("GET", "/api/v1/jam/scores"): jam_mod.api_jam_scores,
    ("GET", "/api/v1/jam/score"): jam_mod.api_jam_score,
    ("GET", "/api/v1/jam/library"): jam_mod.api_jam_library,
    ("GET", "/api/v1/jam/audio"): jam_mod.api_jam_audio,
    ("POST", "/api/v1/jam/select"): jam_mod.api_jam_select,
    ("POST", "/api/v1/jam/play"): jam_mod.api_jam_play,
    ("POST", "/api/v1/jam/pause"): jam_mod.api_jam_pause,
    ("POST", "/api/v1/jam/stop"): jam_mod.api_jam_stop,
    ("POST", "/api/v1/jam/leave"): jam_mod.api_jam_leave,
    ("GET", "/api/v1/jam/clock"): jam_mod.api_jam_clock,

    # 2.0.0 装扮商店 + 房间内多人展示事件
    ("GET", "/api/v1/shop/catalog"): api_shop_catalog,
    ("POST", "/api/v1/shop/buy"): api_shop_buy,
    ("POST", "/api/v1/shop/equip"): api_shop_equip,
    ("GET", "/api/v1/room/events"): api_room_events,
    ("POST", "/api/v1/room/taps"): api_room_tap,

    # 后台管理（同一个端口，/admin）
    ("GET", "/admin"): admin_web.page,
    ("GET", "/admin/api/setup/status"): admin_web.api_setup_status,
    ("POST", "/admin/api/setup"): admin_web.api_setup,
    ("POST", "/admin/api/login"): admin_web.api_login,
    ("POST", "/admin/api/logout"): admin_web.api_logout,
    ("POST", "/admin/api/password"): admin_web.api_password,
    ("GET", "/admin/api/summary"): admin_web.api_summary,
    # 开源版自动更新：查 GitHub Release、拉服务端包 / 通用 APK
    ("GET", "/admin/api/update/check"): admin_web.api_update_check,
    ("POST", "/admin/api/update/apply"): admin_web.api_update_apply,
    ("GET", "/admin/api/security"): admin_web.api_security,
    ("GET", "/admin/api/settings"): admin_web.api_settings,
    ("POST", "/admin/api/settings"): admin_web.api_settings,
    ("POST", "/admin/api/settings/test-sms"): admin_web.api_settings_test_sms,
    ("GET", "/admin/api/client/info"): admin_web.api_client_info,
    ("GET", "/admin/api/client/admin-apk"): admin_web.api_client_admin_apk,
    ("GET", "/admin/api/builder/info"): admin_web.api_builder_info,
    ("POST", "/admin/api/builder/remove"): admin_web.api_builder_remove,
    ("GET", "/admin/api/client/download"): admin_web.api_client_download,
    ("GET", "/admin/api/pool"): admin_web.api_pool,
    ("GET", "/admin/api/users"): admin_web.api_users,
    ("POST", "/admin/api/user/create"): admin_web.api_user_create,
    ("POST", "/admin/api/user/bind"): admin_web.api_user_bind,
    ("POST", "/admin/api/user/otp"): admin_web.api_user_otp,
    ("POST", "/admin/api/user/reset"): admin_web.api_user_reset,
    ("POST", "/admin/api/user/status"): admin_web.api_user_status,
    ("GET", "/admin/api/user/detail"): admin_web.api_user_detail,
    ("POST", "/admin/api/user/delete"): admin_web.api_user_delete,
    ("POST", "/admin/api/user/unban"): admin_web.api_user_unban,
    ("POST", "/admin/api/user/internal"): admin_web.api_user_internal,
    ("POST", "/admin/api/user/adjust"): admin_web.api_user_adjust,
    ("POST", "/admin/api/user/coins"): admin_web.api_user_coins,
    ("POST", "/admin/api/user/devices/purge"): admin_web.api_user_devices_purge,
    ("GET", "/admin/api/audit"): admin_web.api_audit,
    ("GET", "/admin/api/pk/rooms"): admin_web.api_pk_rooms,
    ("GET", "/admin/api/pk/room"): admin_web.api_pk_room_detail,
    ("POST", "/admin/api/pk/room/close"): admin_web.api_pk_room_close,
    ("GET", "/admin/api/jam/rooms"): admin_web.api_jam_rooms,
    ("POST", "/admin/api/jam/room/close"): admin_web.api_jam_room_close,
    ("POST", "/admin/api/publish"): admin_web.api_publish,
    ("POST", "/admin/api/push"): admin_web.api_push,

    # MCP 管理通道（Streamable HTTP，Bearer token 鉴权，工具集见 mcp_server.py）
    ("GET", "/mcp"): mcp_server.handle,
    ("POST", "/mcp"): mcp_server.handle,
}

# 手机端管理后台（2.4.0）：/mapi/*，令牌 30 天，业务实现复用 admin_web
# 注册（2.4.6）：公开接口，靠短信验证码 + 频控防刷
for _mk2, _fn2 in reg_mod.ROUTES.items():
    ROUTES[_mk2] = _fn2
for _mk3, _fn3 in pwd_mod.ROUTES.items():
    ROUTES[_mk3] = _fn3

for _mk, _fn in mobile_admin.MOBILE_API.items():
    ROUTES[(_mk[0], "/mapi/" + _mk[1])] = _fn

# 意见反馈（2026-12-06）：提交 + 后台查看
for _mk4, _fn4 in feedback_mod.ROUTES.items():
    ROUTES[_mk4] = _fn4


# --------------------------------------------------------------------------
# 服务器
# --------------------------------------------------------------------------

class ThreadedHTTPServer(ThreadingMixIn, HTTPServer):
    daemon_threads = True
    block_on_close = False
    # Linux 上 SO_REUSEADDR 只影响 TIME_WAIT 重绑（重启不用等 60s）；
    # Windows 上它意味着「可以抢占别人已绑定的端口」，必须关掉。
    allow_reuse_address = os.name != "nt"

    def __init__(self, addr, handler_cls, app: App, ssl_ctx: ssl.SSLContext):
        self.app = app
        self.ssl_context = ssl_ctx
        if ":" in str(addr[0]):  # host 写成 "::" 时走 IPv6 双栈
            import socket as _socket
            self.address_family = _socket.AF_INET6
        super().__init__(addr, handler_cls)

    def server_bind(self):
        import socket as _socket
        if self.address_family == _socket.AF_INET6:
            try:
                # 0 = 同一个端口同时接受 IPv4 与 IPv6（Linux 默认就是 0，这里显式设一遍）
                self.socket.setsockopt(_socket.IPPROTO_IPV6, _socket.IPV6_V6ONLY, 0)
            except OSError:
                pass
        super().server_bind()

    def get_request(self):
        sock, addr = self.socket.accept()
        sock.settimeout(self.app.cfg["tls"]["handshake_timeout"])
        try:
            tls = self.ssl_context.wrap_socket(sock, server_side=True)
        except (ssl.SSLError, OSError):
            try:
                sock.close()
            except Exception:
                pass
            raise
        tls.settimeout(20)
        try:
            tls._muyu_ip = addr[0]  # type: ignore[attr-defined]
        except Exception:
            pass
        return tls, addr

    def process_request(self, request, client_address):
        ip = client_address[0]
        if not self.app.gate.enter(ip):
            try:
                request.close()
            except Exception:
                pass
            self.app.logger.debug("drop %s: concurrency limit", ip)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self.app.gate.leave(ip)
            raise

    def shutdown_request(self, request):
        ip = getattr(request, "_muyu_ip", None)
        super().shutdown_request(request)
        if ip:
            self.app.gate.leave(ip)

    def handle_error(self, request, client_address):
        exc = sys.exc_info()[1]
        if isinstance(exc, (ssl.SSLError, ConnectionResetError, BrokenPipeError, TimeoutError)):
            self.app.logger.debug("conn error from %s: %s", client_address[0], exc)
            return
        self.app.logger.warning("handler error from %s: %s", client_address[0],
                                traceback.format_exc())


class AdminHTTPServer(ThreadedHTTPServer):
    """只给飞牛网关用的明文 HTTP 口（默认绑 127.0.0.1:28444）。

    飞牛桌面图标是 iframe + 系统反向代理，上游只支持 http://127.0.0.1:port；
    所以这里单独开一个只服务后台页面的口，且只绑回环地址 ——
    局域网的其它机器、公网，都碰不到它。
    """

    admin_mode = True

    def __init__(self, addr, handler_cls, app: App):
        import socket as _socket
        self.app = app
        self.ssl_context = None
        if ":" in str(addr[0]):
            self.address_family = _socket.AF_INET6
        HTTPServer.__init__(self, addr, handler_cls)

    def get_request(self):
        sock, addr = self.socket.accept()
        sock.settimeout(20)
        try:
            sock._muyu_ip = addr[0]  # type: ignore[attr-defined]
        except Exception:
            pass
        return sock, addr


class MCPHTTPServer(ThreadedHTTPServer):
    """给本机与其它 AI 客户端用的内网明文 MCP 口（默认 0.0.0.0:28445）。

    为什么单开一个口而不是复用 28443 的 TLS：那张自签证书在不少 AI 客户端里
    会被直接拒掉，连握手都做不了。这个口只在局域网可达，公网碰不到；
    而且每个请求仍然要有 Bearer token，token 不泄露就没有管理能力。
    """

    mcp_only = True

    def __init__(self, addr, handler_cls, app: App):
        self.app = app
        self.ssl_context = None
        HTTPServer.__init__(self, addr, handler_cls)

    def get_request(self):
        sock, addr = self.socket.accept()
        sock.settimeout(20)
        try:
            sock._muyu_ip = addr[0]  # type: ignore[attr-defined]
        except Exception:
            pass
        return sock, addr


class AdminUnixServer(ThreadedHTTPServer):
    """Unix socket 版后台口，专供飞牛统一网关（gatewaySocket）反代。

    网关以 root 连过来，浏览器那一跳走飞牛自己的 https，证书是系统那张，
    所以桌面 iframe 里既没有自签警告，也没有混合内容问题。
    """

    admin_mode = True
    # Windows 的 Python 没有 AF_UNIX，这里给个占位；Windows 上不会实例化这个类
    address_family = getattr(socket, "AF_UNIX", socket.AF_INET)

    def __init__(self, path, handler_cls, app: App):
        self.app = app
        self.ssl_context = None
        self.socket_path = path
        parent = os.path.dirname(os.path.abspath(path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        try:
            if os.path.exists(path):
                os.unlink(path)
        except OSError:
            pass
        HTTPServer.__init__(self, path, handler_cls)
        try:
            os.chmod(path, 0o660)
        except OSError:
            pass

    def server_bind(self):
        # AF_UNIX 不能走 TCPServer 那套 getfqdn(host) 逻辑，直接 bind 就好
        self.socket.bind(self.server_address)
        self.server_name = "muyu-admin"
        self.server_port = 0

    def get_request(self):
        sock, _ = self.socket.accept()
        sock.settimeout(30)
        try:
            sock._muyu_ip = "unix"  # type: ignore[attr-defined]
        except Exception:
            pass
        return sock, ("unix", 0)

    def process_request(self, request, client_address):
        # 后台口不走全局并发闸门：浏览器一个页面对同源会开好几条连接，
        # 按 IP 限流失真；网关本身已经有登录态校验了。
        t = threading.Thread(target=self.process_request_thread,
                             args=(request, client_address), daemon=True)
        t.start()

    def server_close(self):
        super().server_close()
        try:
            os.unlink(self.socket_path)
        except OSError:
            pass


GATEWAY_PREFIX_RE = re.compile(r"^/app/[A-Za-z0-9_.\-]+(?=/|$)")


def _admin_http_path(raw: str) -> str:
    """把网关反代过来的路径归一化到后台路由。

    /app/muyu-admin/            → /admin
    /app/muyu-admin/api/users   → /admin/api/users
    /api/users                  → /admin/api/users
    /admin/api/users            → 原样
    """
    path, sep, query = raw.partition("?")
    path = GATEWAY_PREFIX_RE.sub("", path) or "/"
    if path in ("/", "/index.html"):
        path = "/admin"
    elif path.startswith("/api/"):
        path = "/admin" + path
    return path + (sep + query if sep else "")


def build_ssl_context(cfg: dict) -> ssl.SSLContext:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.options |= ssl.OP_NO_COMPRESSION
    if hasattr(ssl, "OP_NO_RENEGOTIATION"):
        ctx.options |= ssl.OP_NO_RENEGOTIATION
    try:
        ctx.set_ciphers("ECDHE+AESGCM:ECDHE+CHACHA20:!aNULL:!MD5:!3DES")
    except ssl.SSLError:
        pass
    ctx.load_cert_chain(cfg["cert_file"], cfg["key_file"])
    ctx.verify_mode = ssl.CERT_NONE  # 不做客户端证书；身份靠 ECDSA 请求签名
    return ctx


def _default_config() -> str:
    here = os.path.dirname(os.path.abspath(__file__))
    for candidate in (os.path.join(here, "config.json"),
                      os.path.join(os.path.dirname(here), "config.json")):
        if os.path.isfile(candidate):
            return candidate
    return os.path.join(here, "config.json")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="电子木鱼云端服务")
    parser.add_argument("--config", default=_default_config())
    parser.add_argument("--host", default=None)
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--insecure-skip-tls-check", action="store_true")
    parser.add_argument("--check-only", action="store_true", help="只做证书体检然后退出")
    args = parser.parse_args(argv)

    cfg = load_config(args.config)
    if args.host:
        cfg["host"] = args.host
    if args.port:
        cfg["port"] = args.port

    app = App(cfg)
    app.cfg_path = args.config
    try:
        info = tls_check.check(cfg["cert_file"], cfg["key_file"], cfg["expect_hosts"],
                               max_validity_days=cfg["tls"]["max_validity_days"])
        app.tls_info = info
        app.logger.info("TLS ok: %s  sha256=%s  not_after=%s",
                        info.get("subject", "?"), info.get("sha256"),
                        time.strftime("%Y-%m-%d", time.localtime(info.get("not_after", 0))))
        for warning in info.get("warnings", []):
            app.logger.warning("TLS: %s", warning)
        if args.check_only:
            print(json.dumps(info, ensure_ascii=False, indent=2))
            return 0
    except Exception as exc:
        if not args.insecure_skip_tls_check:
            app.logger.error("TLS 证书校验失败，拒绝启动: %s", exc)
            return 2
        app.logger.warning("TLS 证书校验失败但已跳过（仅调试）: %s", exc)

    Handler.app = app
    ssl_ctx = build_ssl_context(cfg)
    server = None
    for attempt in range(1, 46):  # 端口处于 TIME_WAIT 时等它释放，最多等 90 秒
        try:
            server = ThreadedHTTPServer((cfg["host"], cfg["port"]), Handler, app, ssl_ctx)
            break
        except OSError as exc:
            if exc.errno == 99 and cfg["host"] == "::":  # EADDRNOTAVAIL：本机没 IPv6
                app.logger.warning("本机没有可用 IPv6，回落到 0.0.0.0")
                cfg["host"] = "0.0.0.0"
                continue
            if exc.errno in (98, 48, 10048) and attempt < 45:
                app.logger.warning("端口 %s 暂时不可用（%s），2 秒后重试 %d/45",
                                   cfg["port"], exc.strerror, attempt)
                time.sleep(2)
            else:
                raise

    threading.Thread(target=app.prune_loop, daemon=True).start()

    # 开源版自动更新：默认每天查一次 GitHub Release，有新服务端就拉下来重启生效。
    # 想关掉：config.json 里 update.auto = false
    try:
        import selfupdate
        if (cfg.get("update") or {}).get("auto", True):
            threading.Thread(target=selfupdate.auto_loop, args=(state_dir,),
                             daemon=True).start()
    except Exception as exc:                      # 更新模块坏了不能影响主服务
        app.logger.warning("自动更新没启动：%s", exc)

    # MCP 管理通道：首次启动生成 token，日志里只出现一次。
    mcp_server.ensure_token(app, app.logger)
    app.logger.info("MCP 端点就绪：%s/mcp（Bearer token，可用 admin.py mcp-token 查看）",
                    admin_web._public_url(app))

    # 内网明文 MCP 口：给本机和其他 AI 客户端直连，绕开自签证书的兼容问题。
    # 只绑局域网地址，公网碰不到；每条请求仍要 Bearer token。
    mcp_server_http = None
    mcp_cfg = cfg.get("mcp") or {}
    if mcp_cfg.get("http_port"):
        try:
            mcp_server_http = MCPHTTPServer(
                (mcp_cfg.get("http_host") or "0.0.0.0", int(mcp_cfg["http_port"])),
                Handler, app)
            threading.Thread(target=mcp_server_http.serve_forever,
                             kwargs={"poll_interval": 0.5}, daemon=True).start()
            app.logger.info("MCP LAN http on %s:%s",
                            mcp_cfg.get("http_host") or "0.0.0.0", mcp_cfg["http_port"])
        except OSError as exc:
            app.logger.warning("MCP 内网口 %s 起不来：%s（公网 28443/mcp 仍可用）",
                               mcp_cfg.get("http_port"), exc)
            mcp_server_http = None

    # 飞牛网关用的明文后台口（只回环）。起不来不影响主服务。
    admin_server = None
    adm_cfg = cfg.get("admin") or {}
    if adm_cfg.get("http_port"):
        try:
            admin_server = AdminHTTPServer((adm_cfg.get("http_host") or "127.0.0.1",
                                            int(adm_cfg["http_port"])), Handler, app)
            threading.Thread(target=admin_server.serve_forever,
                             kwargs={"poll_interval": 0.5}, daemon=True).start()
            app.logger.info("admin http (loopback) on %s:%s",
                            adm_cfg.get("http_host") or "127.0.0.1", adm_cfg["http_port"])
        except OSError as exc:
            app.logger.warning("后台明文口起不来（%s），飞牛桌面图标会打不开，"
                               "不影响 APP 与 https://<域名>:%s/admin", exc, cfg["port"])
            admin_server = None

    unix_server = None
    unix_path = adm_cfg.get("unix_socket")
    if unix_path and hasattr(socket, "AF_UNIX"):
        if not os.path.isabs(unix_path):
            unix_path = os.path.join(os.getcwd(), unix_path)
        try:
            unix_server = AdminUnixServer(unix_path, Handler, app)
            threading.Thread(target=unix_server.serve_forever,
                             kwargs={"poll_interval": 0.5}, daemon=True).start()
            app.logger.info("admin unix socket on %s", unix_path)
        except OSError as exc:
            app.logger.warning("后台 unix socket 起不来（%s），飞牛桌面图标会打不开", exc)
            unix_server = None

    def _stop(signum, frame):
        app.logger.info("收到信号 %s，正在停止", signum)
        if mcp_server_http is not None:
            threading.Thread(target=mcp_server_http.shutdown, daemon=True).start()
        if admin_server is not None:
            threading.Thread(target=admin_server.shutdown, daemon=True).start()
        if unix_server is not None:
            threading.Thread(target=unix_server.shutdown, daemon=True).start()
        threading.Thread(target=server.shutdown, daemon=True).start()

    try:
        signal.signal(signal.SIGTERM, _stop)
        signal.signal(signal.SIGINT, _stop)
    except ValueError:
        pass

    app.logger.info("muyu server %s listening on %s:%s (pid=%d)",
                    VERSION, cfg["host"], cfg["port"], os.getpid())
    print(f"PIN {app.tls_info.get('pinned', 'n/a')}", flush=True)
    try:
        server.serve_forever(poll_interval=0.5)
    finally:
        server.server_close()
        app.logger.info("server stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
