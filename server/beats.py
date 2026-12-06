#!/usr/bin/env python3
"""云端曲目的木鱼节奏提取（1.14.0）

目标：木鱼不再「每拍固定敲一下」，而是像鼓一样跟着歌走——有疏有密、有轻有重、
有高有低。做法是把音频解码成 8kHz 单声道，算短时能量包络，用自适应阈值找
能量突增点（onset，也就是鼓点/重音），再给每一击配上力度与音高：

  * 时间 t：onset 的时刻（毫秒）
  * 力度 v：这一下的能量相对局部峰值的比例，映射到 40..120
  * 音高 p：击打窗口内的过零率（高频成分越多听起来越高），映射到 -7..+9 半音

结果缓存到 `state/beats/<song>.json`，同一首歌只分析一次。
"""

from __future__ import annotations

import json
import math
import os
import struct
import subprocess

SR = 8000
FRAME = 256            # 32ms 分析窗
HOP = 128              # 16ms 步进
SAMPLE_STEP = 4        # 窗内抽样，速度提升 4 倍，对包络几乎无影响
MIN_GAP_MS = 105       # 两击最小间隔：再密就不是鼓点而是噪声了
MAX_SECONDS = 420      # 最长分析 7 分钟
CACHE_VERSION = 2

# 五声音阶（半音，C 为 0）：宫商角徵羽跨两个八度，木鱼按这个取音高不会跑调
SCALE = (-9, -7, -5, -2, 0, 2, 4, 5, 7, 9)


def _decode(path: str, max_sec: int) -> list[int]:
    try:
        out = subprocess.run(
            ["ffmpeg", "-v", "quiet", "-nostdin", "-i", path, "-ac", "1",
             "-ar", str(SR), "-f", "s16le", "-t", str(max_sec), "-"],
            capture_output=True, timeout=180, check=False)
    except Exception:
        return []
    raw = out.stdout or b""
    n = len(raw) // 2
    if n <= FRAME:
        return []
    return list(struct.unpack("<%dh" % n, raw[:n * 2]))


def _envelope(samples: list[int]) -> tuple[list[float], list[float]]:
    energy: list[float] = []
    zcr: list[float] = []
    total = len(samples) - FRAME
    cnt = FRAME // SAMPLE_STEP
    for start in range(0, total, HOP):
        acc = 0
        cross = 0
        prev = samples[start]
        for j in range(start, start + FRAME, SAMPLE_STEP):
            v = samples[j]
            acc += v * v
            if (v >= 0) != (prev >= 0):
                cross += 1
            prev = v
        energy.append(math.sqrt(acc / cnt) / 32768.0)
        zcr.append(cross / cnt)
    return energy, zcr


def _peaks(energy: list[float]) -> list[tuple[int, float]]:
    """自适应阈值的 onset 检测：取局部 75 分位做底噪，能量上升沿超过它才算一击。"""
    n = len(energy)
    flux = [0.0] * n
    for i in range(1, n):
        d = energy[i] - energy[i - 1]
        flux[i] = d if d > 0 else 0.0
    win = 16                      # 前后各 256ms
    out: list[tuple[int, float]] = []
    last_ms = -10_000
    for i in range(2, n - 2):
        if not (flux[i] >= flux[i - 1] and flux[i] >= flux[i + 1]):
            continue
        lo = max(0, i - win)
        hi = min(n, i + win + 1)
        window = sorted(flux[lo:hi])
        floor = window[int(len(window) * 0.75)] if window else 0.0
        thr = floor * 1.35 + 0.0016
        if flux[i] <= thr:
            continue
        ms = int(i * HOP * 1000 / SR)
        if ms - last_ms < MIN_GAP_MS:
            continue
        last_ms = ms
        out.append((i, flux[i]))
    return out


def _bpm(peaks: list[int]) -> float:
    if len(peaks) < 8:
        return 0.0
    gaps = sorted(b - a for a, b in zip(peaks, peaks[1:]) if b - a >= MIN_GAP_MS)
    if not gaps:
        return 0.0
    med = gaps[len(gaps) // 2]
    if med <= 0:
        return 0.0
    bpm = 60000.0 / med
    while bpm < 60:
        bpm *= 2
    while bpm > 180:
        bpm /= 2
    return round(bpm, 1)


def analyze(path: str, max_sec: int = MAX_SECONDS) -> dict:
    samples = _decode(path, max_sec)
    if not samples:
        return {"notes": [], "bpm": 0, "duration": 0}
    energy, zcr = _envelope(samples)
    peaks = _peaks(energy)
    if not peaks:
        return {"notes": [], "bpm": 0,
                "duration": int(len(samples) * 1000 / SR)}

    # 力度：用这一击的能量相对局部（±1.5s）峰值的比例
    notes = []
    # 音高：先把所有击打点的过零率按分位拉开，再映射到 -8..+8。
    # 直接用绝对值会全撞在同一个音上（不同曲子的 ZCR 基线差很多）。
    zs = sorted(zcr[idx] for idx, _ in peaks)
    z_lo = zs[int(len(zs) * 0.10)] if zs else 0.0
    z_hi = zs[int(len(zs) * 0.90)] if zs else 1.0
    z_span = max(1e-6, z_hi - z_lo)
    for idx, flux in peaks:
        lo = max(0, idx - 90)
        hi = min(len(energy), idx + 90)
        local_max = max(energy[lo:hi]) if hi > lo else energy[idx]
        ratio = energy[idx] / local_max if local_max > 1e-6 else 0.5
        v = int(48 + 66 * max(0.0, min(1.0, ratio)))

        norm = (zcr[idx] - z_lo) / z_span
        raw_p = (max(0.0, min(1.0, norm)) - 0.5) * 16
        # 量化到五声音阶（宫商角徵羽）：随便怎么跳都不会难听
        p = min(SCALE, key=lambda s: abs(s - raw_p))

        # 相邻两击限制在 ±5 半音内，避免突然大跳；太近又同高则错开
        if notes:
            prev = notes[-1][2]
            p = max(prev - 5, min(prev + 5, p))
            p = min(SCALE, key=lambda s: abs(s - p))
            if idx - notes[-1][0] < 6 and prev == p:
                p = min(SCALE, key=lambda s: abs(s - (p + 3)))
        notes.append((idx, v, p))

    out = [{"t": int(idx * HOP * 1000 / SR), "v": v, "p": p} for idx, v, p in notes]
    return {
        "notes": out,
        "bpm": _bpm([n["t"] for n in out]),
        "duration": int(len(samples) * 1000 / SR),
    }


def analyze_cached(path: str, cache_dir: str, song_id: str) -> dict:
    """带磁盘缓存的分析：同一个歌只解码一次。"""
    os.makedirs(cache_dir, exist_ok=True)
    safe = "".join(ch for ch in song_id if ch.isalnum())[:32] or "song"
    cache_path = os.path.join(cache_dir, safe + ".json")
    try:
        with open(cache_path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if int(data.get("v") or 0) == CACHE_VERSION and isinstance(data.get("notes"), list):
            return data
    except Exception:
        pass
    result = analyze(path)
    result["v"] = CACHE_VERSION
    result["songId"] = song_id
    tmp = cache_path + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(result, fh, ensure_ascii=False, separators=(",", ":"))
        os.replace(tmp, cache_path)
    except Exception:
        pass
    return result
