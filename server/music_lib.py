#!/usr/bin/env python3
"""云端曲库（Music Library，1.13.0）

把 NAS 上的自有音乐目录索引成一张可搜索的曲库，合奏客户端在准备阶段
按需把选中的音频下载到本机，再在本地做混响与播放——服务端只负责
「列目录 / 发音频流」，不缓存、不转码、不向第三方平台取任何内容。

为什么是这个形态：
  * 音频文件是用户自己 NAS 上的资料，服务端只对已登录、已进房间的账号
    签发短时效下载令牌，等于「自己家的音乐自己听」；
  * 手机端下载一次就缓存在本地，之后同一首歌开合奏不再走网络；
  * 曲库索引落盘缓存，避免每次搜索都去扫 2 万多个文件。

索引结构（短键省体积，2 万首约 3-4MB）：
    i=id(路径 sha1 前 16 位)  t=标题  a=艺术家  p=绝对路径
    s=字节数  m=mtime  e=扩展名
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import threading
import time

AUDIO_EXTS = (".mp3", ".flac", ".m4a", ".aac", ".wav", ".ogg", ".opus")
INDEX_VERSION = 2
INDEX_NAME = "music_index.json"
MIN_SIZE = 300 * 1024          # 小于 300KB 的多半是试听片段/占位文件，不收
DEFAULT_ROOTS = (os.environ.get("MUYU_MUSIC_DIR", "/data/music"),)
MAX_INDEX_AGE = 6 * 3600       # 索引超过 6 小时，后台重扫一次

MIME = {
    ".mp3": "audio/mpeg",
    ".flac": "audio/flac",
    ".m4a": "audio/mp4",
    ".aac": "audio/aac",
    ".wav": "audio/wav",
    ".ogg": "audio/ogg",
    ".opus": "audio/ogg",
}

_BRACKET_TAIL = re.compile(r"\s*[\[\(（【][^\]\)）】]*[\]\)）】]\s*$")


def _song_id(path: str) -> str:
    return hashlib.sha1(path.encode("utf-8", "surrogateescape")).hexdigest()[:16]


def _split_name(stem: str, parent: str) -> tuple[str, str]:
    """从文件名猜「艺术家 - 标题」。

    曲库里命名不统一：多数是「歌手 - 歌名」，也有「歌名」或带 [HIGH] 之类
    后缀的。宁可猜错也别把整串当标题，猜不出来就退化成标题=文件名、
    艺术家=上级目录（跳过 a/b/c 这类首字母分桶目录）。
    """
    stem = _BRACKET_TAIL.sub("", stem).strip() or stem
    if " - " in stem:
        left, right = stem.split(" - ", 1)
        left, right = left.strip(), right.strip()
        if left and right:
            return right, left
    artist = ""
    if parent and not (len(parent) <= 2 and parent.isascii()):
        artist = parent
    return stem, artist


class MusicLib:
    """曲库索引：后台扫描 + 内存检索 + 惰性 ffprobe（时长/BPM）。"""

    def __init__(self, state_dir: str, roots=None, logger=None):
        self.state_dir = state_dir
        self.roots = [r for r in (roots or DEFAULT_ROOTS)]
        self.logger = logger
        self.path = os.path.join(state_dir, INDEX_NAME)
        self._lock = threading.Lock()
        self._songs: list[dict] = []
        self._by_id: dict[str, dict] = {}
        self._built_at = 0
        self._scanning = False
        self._probe_cache: dict[str, dict] = {}
        self._thread: threading.Thread | None = None

    # ---- 索引生命周期 ----

    def start(self) -> None:
        """启动时调用：先读磁盘缓存（秒开），再按需后台重扫。"""
        self._load()
        if not self._songs or time.time() - self._built_at > MAX_INDEX_AGE:
            self.refresh_async()
        else:
            self._log("曲库缓存 %d 首（%.1f 小时前）",
                      len(self._songs), (time.time() - self._built_at) / 3600)

    def refresh_async(self) -> None:
        with self._lock:
            if self._scanning:
                return
            self._scanning = True
        self._thread = threading.Thread(target=self._scan_worker, name="music-scan",
                                        daemon=True)
        self._thread.start()

    def ensure_loaded(self, wait: float = 10.0) -> None:
        """首次搜索时如果索引还没建好，等一会儿；实在没有就同步扫一遍。

        2 万首在 NAS 上约 3-8 秒，只影响开服后的第一次搜索。
        """
        if self._songs:
            return
        deadline = time.time() + wait
        while time.time() < deadline:
            with self._lock:
                if self._songs:
                    return
                scanning = self._scanning
            if not scanning:
                self._scan_worker()
                return
            time.sleep(0.1)
        with self._lock:
            if not self._songs and not self._scanning:
                self._scan_worker()

    def _scan_worker(self) -> None:
        try:
            songs = self._scan()
            with self._lock:
                self._songs = songs
                self._by_id = {s["i"]: s for s in songs}
                self._built_at = int(time.time())
            self._save()
            self._log("曲库扫描完成：%d 首", len(songs))
        except Exception as exc:                       # 扫描失败不能拖垮服务
            self._log("曲库扫描失败：%s", exc)
        finally:
            with self._lock:
                self._scanning = False

    def _scan(self) -> list[dict]:
        songs: list[dict] = []
        seen = set()
        for root in self.roots:
            if not os.path.isdir(root):
                self._log("曲库目录不存在：%s", root)
                continue
            for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
                dirnames[:] = [d for d in dirnames if not d.startswith(".")]
                parent = os.path.basename(dirpath)
                for name in filenames:
                    if name.startswith("."):
                        continue
                    ext = os.path.splitext(name)[1].lower()
                    if ext not in AUDIO_EXTS:
                        continue
                    full = os.path.join(dirpath, name)
                    if full in seen:
                        continue
                    try:
                        st = os.stat(full)
                    except OSError:
                        continue
                    if st.st_size < MIN_SIZE:
                        continue
                    seen.add(full)
                    title, artist = _split_name(os.path.splitext(name)[0], parent)
                    songs.append({
                        "i": _song_id(full),
                        "t": title[:120],
                        "a": artist[:80],
                        "p": full,
                        "s": int(st.st_size),
                        "m": int(st.st_mtime),
                        "e": ext.lstrip("."),
                    })
        songs.sort(key=lambda s: (s["a"].lower(), s["t"].lower()))
        return songs

    def _load(self) -> None:
        try:
            with open(self.path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except Exception:
            return
        if int(data.get("v") or 0) != INDEX_VERSION:
            return
        songs = data.get("songs") or []
        with self._lock:
            self._songs = [s for s in songs if isinstance(s, dict) and s.get("i")]
            self._by_id = {s["i"]: s for s in self._songs}
            self._built_at = int(data.get("at") or 0)

    def _save(self) -> None:
        tmp = self.path + ".tmp"
        try:
            with self._lock:
                payload = {"v": INDEX_VERSION, "at": self._built_at,
                           "roots": self.roots, "songs": self._songs}
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, ensure_ascii=False, separators=(",", ":"))
            os.replace(tmp, self.path)
        except Exception as exc:
            self._log("曲库缓存写入失败：%s", exc)

    # ---- 检索 ----

    def count(self) -> int:
        return len(self._songs)

    def search(self, q: str, offset: int = 0, limit: int = 40) -> tuple[int, list[dict]]:
        q = (q or "").strip().lower()
        terms = [t for t in re.split(r"\s+", q) if t]
        hits = []
        for s in self._songs:
            if terms:
                hay = "%s %s %s" % (s["t"], s["a"], os.path.basename(s["p"]))
                hay = hay.lower()
                if not all(t in hay for t in terms):
                    continue
            hits.append(s)
        total = len(hits)
        offset = max(0, int(offset))
        limit = max(1, min(200, int(limit)))
        page = hits[offset:offset + limit]
        return total, [self._public(s) for s in page]

    def get(self, song_id: str) -> dict | None:
        return self._by_id.get((song_id or "").strip())

    def _public(self, s: dict) -> dict:
        return {"id": s["i"], "title": s["t"], "artist": s["a"],
                "size": s["s"], "ext": s["e"]}

    def probe(self, song: dict) -> dict:
        """ffprobe 读时长与 BPM 标签（惰性，选歌时才调一次）。

        没有 BPM 标签的曲子回退 100 BPM —— 客户端只是拿它生成木鱼节拍，
        不是音乐分析，听感上差别不大。
        """
        sid = song["i"]
        cached = self._probe_cache.get(sid)
        if cached:
            return cached
        info = {"duration": 0, "bpm": 100}
        try:
            out = subprocess.run(
                ["ffprobe", "-v", "quiet", "-print_format", "json",
                 "-show_format", "-show_streams", song["p"]],
                capture_output=True, timeout=10, check=False)
            data = json.loads(out.stdout or b"{}")
            fmt = data.get("format") or {}
            dur = float(fmt.get("duration") or 0)
            if dur <= 0:
                for st in data.get("streams") or []:
                    dur = float(st.get("duration") or 0)
                    if dur > 0:
                        break
            if dur > 0:
                info["duration"] = int(dur * 1000)
            tags = {str(k).lower(): v for k, v in (fmt.get("tags") or {}).items()}
            bpm = tags.get("tbpm") or tags.get("bpm")
            if bpm:
                val = float(str(bpm).split("/")[0].strip())
                if 40 <= val <= 220:
                    info["bpm"] = round(val, 1)
        except Exception:
            pass
        self._probe_cache[sid] = info
        return info

    # ---- 杂项 ----

    def mime_for(self, ext: str) -> str:
        return MIME.get("." + ext.lower(), "application/octet-stream")

    def _log(self, fmt: str, *args) -> None:
        if self.logger:
            self.logger.info(fmt, *args)
        else:
            print(fmt % args if args else fmt, flush=True)
