#!/usr/bin/env python3
"""匹配池自测：只存三项数据、同名覆盖、撤销删除、隐私字段不入库。"""
from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
import types

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

import store as store_mod  # noqa: E402
import pool  # noqa: E402

PASS = FAIL = 0


def check(name, ok, detail=""):
    global PASS, FAIL
    if ok:
        PASS += 1
        print("  OK  " + name)
    else:
        FAIL += 1
        print("  XX  " + name + "  " + str(detail))


def main() -> int:
    db = os.path.join(tempfile.mkdtemp(prefix="muyu-pool-"), "muyu.db")
    s = store_mod.Store(db)
    s.pool_upsert("alice", 120, 7)
    s.pool_upsert("bob", 90, 3)
    s.pool_upsert("alice", 130, 11)          # 同名覆盖，不累积
    check("只保留两条同名记录", s.pool_stats()[0] == 2)
    check("功德取最新值", s.pool_members()[0]["merit"] == 130)
    check("实时敲击取最新值", s.pool_members()[0]["liveTaps"] == 11)
    check("只回三项字段", set(s.pool_members()[0]) == {"username", "merit", "liveTaps"})

    app = types.SimpleNamespace(cfg={}, store=s)
    st = pool.settings(app)
    check("默认不允许上传", st["uploadEnabled"] is False)
    check("默认接收开启", st["acceptEnabled"] is True)
    check("统计带实时敲击总数", st["totalLiveTaps"] == 14, st)

    s.pool_remove("alice")
    check("撤销后记录删除", all(m["username"] != "alice" for m in s.pool_members()))

    cols = {r[1] for r in sqlite3.connect(db).execute("PRAGMA table_info(match_pool)")}
    check("库里没有隐私字段",
          not ({"phone", "gps", "ssid", "bt", "ip", "device"} & cols), cols)

    print("\n%d passed, %d failed" % (PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
