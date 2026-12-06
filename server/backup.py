#!/usr/bin/env python3
"""每日备份 SQLite（在线热备，不锁库），保留 14 天。

用 sqlite3 的 backup API 而不是直接拷贝文件，避免 WAL 模式下拷到半截事务。
由 /etc/cron.d/muyu-backup 每天 03:30 以 muyu 用户运行。
"""

from __future__ import annotations

import datetime
import gzip
import os
import shutil
import sqlite3
import sys

APP_DIR = os.environ.get("MUYU_APP_DIR", "/data")
DB = os.path.join(APP_DIR, "state", "muyu.db")
DEST = os.path.join(APP_DIR, "backup")
KEEP_DAYS = 14


def main() -> int:
    if not os.path.exists(DB):
        print("数据库不存在，跳过")
        return 1
    os.makedirs(DEST, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    tmp = os.path.join(DEST, f".muyu-{stamp}.db")
    final = os.path.join(DEST, f"muyu-{stamp}.db.gz")

    src = sqlite3.connect(DB)
    dst = sqlite3.connect(tmp)
    with dst:
        src.backup(dst)
    dst.close()
    src.close()

    with open(tmp, "rb") as fin, gzip.open(final, "wb", compresslevel=6) as fout:
        shutil.copyfileobj(fin, fout)
    os.unlink(tmp)

    cutoff = datetime.datetime.now() - datetime.timedelta(days=KEEP_DAYS)
    removed = 0
    for name in os.listdir(DEST):
        if not name.startswith("muyu-") or not name.endswith(".db.gz"):
            continue
        path = os.path.join(DEST, name)
        if datetime.datetime.fromtimestamp(os.path.getmtime(path)) < cutoff:
            os.unlink(path)
            removed += 1
    print(f"backup ok: {final} ({os.path.getsize(final)} bytes), removed {removed}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
