#!/usr/bin/env python3
"""电子木鱼 · 意见反馈（/api/v1/feedback + 后台查看）

安全约束（用户明确要求，任何改动不得放松）
------------------------------------------
1. 文本：一律按**纯文本**存储与展示，后台渲染必须转义；服务端绝不执行、
   不解析、不当模板。长度 20~2000 字，剔除控制字符与零宽字符。
2. 文件：**只认 magic bytes**，不信 Content-Type、不信文件名扩展名。
   白名单：JPEG / PNG / WebP / MP4（ftyp）。伪装成图片的可执行文件会被拒。
3. 存储：文件名一律由服务端生成（`<fid>/<序号>.<由magic决定的扩展名>`），
   原始文件名丢弃；目录在 state 下、不在任何静态服务路径里。
4. 下载：Content-Type 由服务端按 magic 决定，并带
   `X-Content-Type-Options: nosniff` + `Content-Disposition: inline; filename=服务端名`，
   浏览器不会把内容当 HTML/脚本执行。
5. 限流：每用户每小时最多 5 条；请求体总大小在 muyu_server 侧单独限到 20MB。
6. 服务端自始至终只做「读取字节 → 校验 → 落盘 → 原样回吐」，不执行、不解压、不转码。
"""
from __future__ import annotations

import base64
import json
import os
import ssl
import time
import urllib.request

MIN_TEXT = 20
MAX_TEXT = 2000
MAX_IMAGES = 3
MAX_IMAGE_BYTES = 2 * 1024 * 1024
MAX_VIDEO_BYTES = 12 * 1024 * 1024
MAX_PER_HOUR = 5
MAX_PER_DAY = 100                    # 匿名转发：全站每日上限，防分布式刷盘
BODY_CAP = 20 * 1024 * 1024          # 与 muyu_server 的 limit 对应

_SUBMIT_LOG: dict[int, list] = {}


class FeedbackError(Exception):
    def __init__(self, status: int, code: str, message: str):
        self.status = status
        self.code = code
        self.message = message
        super().__init__(message)


def _state_dir(app) -> str:
    return app.cfg.get("state_dir", "state")


def feedback_dir(app) -> str:
    d = os.path.join(_state_dir(app), "feedback")
    os.makedirs(d, exist_ok=True)
    return d


def _sniff(data: bytes):
    """只看 magic bytes，返回 (ext, mime)；不认识的返回 None。

    这是唯一判据 —— 用户给的 Content-Type 和文件名一概不信。
    """
    if not data or len(data) < 12:
        return None
    if data[:3] == b"\xff\xd8\xff":
        return ("jpg", "image/jpeg")
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return ("png", "image/png")
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ("webp", "image/webp")
    if data[4:8] == b"ftyp":                 # MP4 / MOV 容器
        return ("mp4", "video/mp4")
    return None


def _clean_text(raw) -> str:
    t = str(raw or "")
    if len(t) > MAX_TEXT * 8:                 # 粗筛，别先做大字符串处理
        raise FeedbackError(400, "TEXT_TOO_LONG", "详细描述最多 2000 字")
    out = []
    for ch in t:
        o = ord(ch)
        if ch in "\n\t":
            out.append(ch)
        elif o < 32 or o == 127:              # 其他控制字符全丢
            continue
        elif o in (0x200B, 0x200C, 0x200D, 0xFEFF):   # 零宽字符（常用于藏内容）
            continue
        else:
            out.append(ch)
    t = "".join(out).strip()
    if len(t) < MIN_TEXT:
        raise FeedbackError(400, "TEXT_TOO_SHORT", "详细描述至少 20 个字")
    if len(t) > MAX_TEXT:
        raise FeedbackError(400, "TEXT_TOO_LONG", "详细描述最多 2000 字")
    return t


def _rate_check(uid: int) -> None:
    """只统计**成功提交**的次数。

    校验失败（字数不够、文件不合法）不占用户配额，否则正常用户误操作一次
    就少一次机会；这类请求由全局 rate_limit 兜底，不会打穿服务。
    """
    now = int(time.time())
    lst = [x for x in _SUBMIT_LOG.get(uid, []) if now - x < 3600]
    _SUBMIT_LOG[uid] = lst
    if len(lst) >= MAX_PER_HOUR:
        raise FeedbackError(429, "TOO_MANY", "提交太频繁了，请稍后再试")


def _rate_mark(uid: int) -> None:
    now = int(time.time())
    lst = [x for x in _SUBMIT_LOG.get(uid, []) if now - x < 3600]
    lst.append(now)
    _SUBMIT_LOG[int(uid)] = lst


def _decode_b64(s, what: str) -> bytes:
    if not isinstance(s, str) or not s:
        raise FeedbackError(400, "BAD_FILE", "%s 数据为空" % what)
    try:
        return base64.b64decode(s, validate=True)
    except Exception:
        raise FeedbackError(400, "BAD_FILE", "%s 不是有效的 base64" % what)


_RELAY_HITS: dict[str, tuple[int, int]] = {}


def _relay_allow(ip: str) -> bool:
    """总服务器接收外部反馈：每 IP 每小时 3 条，防刷爆磁盘。"""
    now = int(time.time())
    slot = now // 3600
    old_slot, n = _RELAY_HITS.get(ip, (slot, 0))
    if old_slot != slot:
        old_slot, n = slot, 0
    n += 1
    _RELAY_HITS[ip] = (old_slot, n)
    if len(_RELAY_HITS) > 5000:
        _RELAY_HITS.clear()
    return n <= 3


def _feedback_cfg(app) -> dict:
    c = app.cfg.get("feedback")
    return c if isinstance(c, dict) else {}


def forward_only(app) -> str:
    """Docker 部署配置了总服务器地址时，反馈一律转发、不在本地留副本。"""
    return str(_feedback_cfg(app).get("forwardTo") or "").strip()


def _forward(app, h, body: bytes) -> None:
    url = forward_only(app)
    insecure = bool(_feedback_cfg(app).get("insecure", True))
    ctx = ssl._create_unverified_context() if insecure else ssl.create_default_context()
    req = urllib.request.Request(url, data=body, method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("X-Muyu-Relay", "1")
    req.add_header("X-Muyu-App", str(h.headers.get("X-Muyu-App", ""))[:32])
    try:
        from pool import source_id
        req.add_header("X-Muyu-Source", source_id(app))
    except Exception:
        req.add_header("X-Muyu-Source", "open")
    relay_key = str(_feedback_cfg(app).get("relayKey") or "").strip()
    if relay_key:
        req.add_header("X-Muyu-Relay-Key", relay_key)
    try:
        with urllib.request.urlopen(req, timeout=20, context=ctx) as resp:
            raw = resp.read()
            out = json.loads(raw or b"{}")
    except Exception as exc:
        raise FeedbackError(502, "FORWARD_FAILED", "反馈转发失败，请稍后再试（%s）"
                            % str(exc)[:60])
    if not out.get("ok"):
        raise FeedbackError(502, "FORWARD_REJECTED", "总服务器拒收了这条反馈")
    h._ok(forwarded=True, id=out.get("id", 0))


def submit(h, body: bytes, relay: bool = False) -> None:
    """用户提交反馈：详情文本 + 图片（必须≥1）+ 可选视频。

    relay=True 是总服务器的接收口：不要求本地账号签名，但限 IP 频控，
    并且同样走文本清洗 + magic bytes 校验，绝不因为「匿名」就降低校验。
    """
    if relay:
        app = h.app
        if not _relay_allow(h._client_ip()):
            raise FeedbackError(429, "RATE_LIMITED", "提交过于频繁，请稍后再试")
        if app.store.feedback_count_since(86400) >= MAX_PER_DAY:
            raise FeedbackError(429, "DAILY_LIMIT", "今日反馈量已达上限，请明天再试")
        uid = 0
        user = {"username": ""}
    else:
        user, uid = h._signed_auth(body)
        app = h.app
        if forward_only(app):
            _forward(app, h, body)
            return
    try:
        data = h._parse_json(body)
    except Exception:
        raise FeedbackError(400, "BAD_JSON", "请求格式不正确")
    if relay:
        name = str(data.get("name") or "外部用户").strip()[:32] or "外部用户"
        user = {"username": name}

    text = _clean_text(data.get("text"))
    _rate_check(int(uid))

    raw_images = data.get("images") or []
    raw_video = data.get("video") or ""
    if not isinstance(raw_images, list):
        raise FeedbackError(400, "BAD_FILE", "图片格式不正确")
    if len(raw_images) > MAX_IMAGES:
        raise FeedbackError(400, "TOO_MANY_IMAGES", "最多上传 %d 张图片" % MAX_IMAGES)

    images = []
    for i, item in enumerate(raw_images):
        buf = _decode_b64(item, "第 %d 张图片" % (i + 1))
        if len(buf) > MAX_IMAGE_BYTES:
            raise FeedbackError(413, "IMAGE_TOO_BIG", "单张图片不能超过 2MB")
        sniffed = _sniff(buf)
        if sniffed is None or sniffed[1] not in ("image/jpeg", "image/png", "image/webp"):
            # 伪装成图片的文件（可执行、HTML、压缩包等）在这里被挡掉
            raise FeedbackError(400, "BAD_IMAGE_TYPE", "图片只能是 JPG / PNG / WebP")
        images.append((buf, sniffed[0], sniffed[1]))
    if not images:
        raise FeedbackError(400, "NO_IMAGE", "请至少上传一张截图")

    videos = []
    if raw_video:
        buf = _decode_b64(raw_video, "视频")
        if len(buf) > MAX_VIDEO_BYTES:
            raise FeedbackError(413, "VIDEO_TOO_BIG", "视频不能超过 12MB")
        sniffed = _sniff(buf)
        if sniffed is None or sniffed[1] != "video/mp4":
            raise FeedbackError(400, "BAD_VIDEO_TYPE", "视频只能是 MP4")
        videos.append((buf, sniffed[0], sniffed[1]))

    # 先落库拿 id（文件名要用它），再把文件写到该 id 的独立目录
    meta_img = [{"f": "%d.%s" % (i, ext), "t": mime, "n": len(buf)}
                for i, (buf, ext, mime) in enumerate(images)]
    meta_vid = [{"f": "v%d.%s" % (i, ext), "t": mime, "n": len(buf)}
                for i, (buf, ext, mime) in enumerate(videos)]
    ua = str(h.headers.get("X-Muyu-App", ""))[:32]
    fid = app.store.add_feedback(int(uid), str(user["username"]), text,
                                 json.dumps(meta_img), json.dumps(meta_vid),
                                 h._client_ip(), ua)
    d = os.path.join(feedback_dir(app), str(fid))
    os.makedirs(d, exist_ok=True)
    try:
        for item in meta_img:
            idx = int(item["f"].split(".")[0])
            p = os.path.join(d, item["f"])
            with open(p, "wb") as fh:
                fh.write(images[idx][0])
            os.chmod(p, 0o600)            # 显式去执行位：用户上传的文件永远不可执行
        for i, (buf, ext, mime) in enumerate(videos):
            p = os.path.join(d, "v%d.%s" % (i, ext))
            with open(p, "wb") as fh:
                fh.write(buf)
            os.chmod(p, 0o600)
        os.chmod(d, 0o700)
    except Exception:
        app.store.conn_delete_feedback(fid)
        raise FeedbackError(500, "SAVE_FAILED", "附件保存失败，请重试")
    _rate_mark(int(uid))
    app.store.audit("feedback_submit", str(user["username"]), h._client_ip(),
                    "id=%d imgs=%d vid=%d chars=%d" % (fid, len(images), len(videos), len(text)))
    h._ok(id=fid, message="已收到，感谢反馈")


# ---------------------------------------------------------------- 后台查看

def admin_list(h, body: bytes) -> None:
    from admin_web import _authorize, AdminError, _query
    _authorize(h)
    if not _admin_visible(h.app):
        raise AdminError(403, "NO_FEEDBACK_CHANNEL", "此部署不提供反馈回看")
    app = h.app
    try:
        limit = int(_query(h).get("limit") or 50)
    except Exception:
        limit = 50
    limit = max(1, min(limit, 200))
    rows = app.store.list_feedback(limit)
    out = []
    for r in rows:
        try:
            imgs = json.loads(r["images"] or "[]")
        except Exception:
            imgs = []
        try:
            vids = json.loads(r["videos"] or "[]")
        except Exception:
            vids = []
        out.append({
            "id": int(r["id"]), "username": r["username"], "status": r["status"],
            "createdAt": int(r["created_at"]), "appVer": r["app_ver"],
            "preview": (r["text"] or "")[:60], "textLen": len(r["text"] or ""),
            "images": imgs, "videos": vids,
        })
    h._ok(items=out, total=len(out))


def admin_detail(h, body: bytes) -> None:
    from admin_web import _authorize, AdminError, _query
    _authorize(h)
    if not _admin_visible(h.app):
        raise AdminError(403, "NO_FEEDBACK_CHANNEL", "此部署不提供反馈回看")
    app = h.app
    q = _query(h)
    try:
        fid = int(q.get("id") or 0)
    except (TypeError, ValueError):
        fid = 0
    row = app.store.get_feedback(fid)
    if row is None:
        raise AdminError(404, "NO_FEEDBACK", "反馈不存在")
    imgs = json.loads(row["images"] or "[]")
    vids = json.loads(row["videos"] or "[]")
    h._ok(item={
        "id": int(row["id"]), "username": row["username"], "text": row["text"],
        "status": row["status"], "createdAt": int(row["created_at"]),
        "ip": row["ip"], "appVer": row["app_ver"],
        "images": imgs, "videos": vids,
    })


def admin_file(h, body: bytes) -> None:
    """按 id + 附件序号回吐文件。Content-Type 由 magic 决定，强制 nosniff。"""
    from admin_web import _authorize, AdminError, _query
    _authorize(h)
    if not _admin_visible(h.app):
        raise AdminError(403, "NO_FEEDBACK_CHANNEL", "此部署不提供反馈回看")
    app = h.app
    q = _query(h)
    try:
        fid = int(q.get("id") or 0)
    except (TypeError, ValueError):
        fid = 0
    name = str(q.get("f") or "")
    # 只允许「纯文件名」，杜绝 ../ 之类路径穿越
    if not name or "/" in name or "\\" in name or ".." in name or len(name) > 40:
        raise AdminError(400, "BAD_FILE", "附件名不合法")
    row = app.store.get_feedback(fid)
    if row is None:
        raise AdminError(404, "NO_FEEDBACK", "反馈不存在")
    allowed = set()
    for blob in (row["images"], row["videos"]):
        try:
            for it in json.loads(blob or "[]"):
                allowed.add(str(it.get("f")))
        except Exception:
            pass
    if name not in allowed:
        raise AdminError(404, "NO_FILE", "附件不存在")
    path = os.path.join(feedback_dir(app), str(fid), name)
    if not os.path.isfile(path):
        raise AdminError(404, "NO_FILE", "附件不存在")
    with open(path, "rb") as fh:
        data = fh.read()
    sniffed = _sniff(data) or ("bin", "application/octet-stream")
    ctype = sniffed[1]
    total = len(data)
    # 只读回吐，Content-Type 由 magic 决定（不是用户给的），nosniff 防浏览器猜类型；
    # 视频支持 Range，后台 <video> 才能拖动进度。
    rng = (h.headers.get("Range") or "").strip()
    start, end = 0, total - 1
    partial = False
    if rng.startswith("bytes=") and total > 0:
        spec = rng[6:].split(",")[0].strip()
        a, _, b = spec.partition("-")
        try:
            if a == "" and b:                 # bytes=-500 → 末尾 500 字节
                start = max(0, total - int(b))
            elif a:
                start = max(0, int(a))
                if b:
                    end = min(total - 1, int(b))
            partial = 0 <= start <= end < total
        except ValueError:
            partial = False
    if not partial:
        start, end = 0, total - 1
    chunk = data[start:end + 1]
    h.send_response(206 if partial else 200)
    h.send_header("Content-Type", ctype)
    h.send_header("Content-Length", str(len(chunk)))
    h.send_header("X-Content-Type-Options", "nosniff")
    h.send_header("Content-Disposition", 'inline; filename="%s"' % name)
    h.send_header("Accept-Ranges", "bytes")
    if partial:
        h.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, total))
    h.send_header("Cache-Control", "private, max-age=600")
    h.end_headers()
    h.wfile.write(chunk)


def admin_status(h, body: bytes) -> None:
    from admin_web import _authorize, AdminError
    _authorize(h)
    if not _admin_visible(h.app):
        raise AdminError(403, "NO_FEEDBACK_CHANNEL", "此部署不提供反馈回看")
    app = h.app
    data = h._parse_json(body)
    try:
        fid = int(data.get("id") or 0)
    except (TypeError, ValueError):
        fid = 0
    status = str(data.get("status") or "")
    if status not in ("new", "read", "done"):
        raise AdminError(400, "BAD_STATUS", "状态只能是 new / read / done")
    if not app.store.set_feedback_status(fid, status):
        raise AdminError(404, "NO_FEEDBACK", "反馈不存在")
    app.store.audit("feedback_status", "admin", h._client_ip(), "id=%d %s" % (fid, status))
    h._ok(id=fid, status=status)


def relay(h, body: bytes) -> None:
    """总服务器接收口：只给其它部署转发用，公开但限频、限尺寸、只认 magic bytes。"""
    submit(h, body, relay=True)


def _admin_visible(app) -> bool:
    return bool(_feedback_cfg(app).get("adminVisible", True))


ROUTES = {
    ("POST", "/api/v1/feedback"): submit,
    ("POST", "/api/v1/feedback/relay"): relay,
    ("GET", "/admin/api/feedback/list"): admin_list,
    ("GET", "/admin/api/feedback/detail"): admin_detail,
    ("GET", "/admin/api/feedback/file"): admin_file,
    ("POST", "/admin/api/feedback/status"): admin_status,
}
