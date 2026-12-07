#!/usr/bin/env python3
"""专属纯数字编号自测：分配 / 老库迁移 / 三端下发 / 编号登录。

用法：python3 tests/user_no_test.py
"""
from __future__ import annotations

import os
import sqlite3
import sys
import tempfile
import types

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import store as store_mod  # noqa: E402
import auth_pwd  # noqa: E402

PASS = FAIL = 0


def check(name, ok, detail=""):
    global PASS, FAIL
    if ok:
        PASS += 1
        print("  OK  " + name)
    else:
        FAIL += 1
        print("  XX  " + name + "  " + str(detail))
    return ok


def main() -> int:
    tmp = tempfile.mkdtemp(prefix="muyu-userno-")
    db = os.path.join(tmp, "muyu.db")
    s = store_mod.Store(db)
    uid = s.create_user("mama_test", "AAAA", "13912349002")
    no = store_mod.Store._make_user_no(uid)
    check("新用户分配纯数字编号", no.isdigit() and s.user_by_no(no) is not None, no)
    check("编号是 100000+uid", no == str(100000 + uid))
    check("编号不撞号", s.user_by_no(str(int(no) + 1)) is None)
    check("全角数字不当编号", s.user_by_no(no.translate(str.maketrans("0123456789", "０１２３４５６７８９"))) is None)
    check("后台列表下发 user_no", any(
        u["user_no"] == no for u in s.admin_users() if u["id"] == uid))

    # 老库：把 user_no 列与索引去掉，再让迁移逻辑回填
    conn = sqlite3.connect(db)
    ddl = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='users'").fetchone()[0]
    cols = [r[1] for r in conn.execute("PRAGMA table_info(users)") if r[1] != "user_no"]
    info = conn.execute("PRAGMA table_info(users)").fetchall()
    defs = []
    for col in info:
        if col[1] == "user_no":
            continue
        part = '"%s" %s' % (col[1], col[2] or "TEXT")
        if col[5]:
            part += " PRIMARY KEY"
        elif col[3]:
            part += " NOT NULL"
        if col[4] is not None:
            part += " DEFAULT %s" % col[4]
        defs.append(part)
    old_ddl = "CREATE TABLE users (" + ",".join(defs) + ")"
    conn.execute("DROP INDEX IF EXISTS idx_users_no")
    conn.execute('ALTER TABLE users RENAME TO users_old')
    conn.execute(old_ddl)
    conn.execute("INSERT INTO users(%s) SELECT %s FROM users_old" % (
        ",".join(cols), ",".join(cols)))
    conn.execute("DROP TABLE users_old")
    conn.commit()
    conn.close()
    s2 = store_mod.Store(db)
    row = s2.user_by_name("mama_test")
    check("老库迁移回填编号", row is not None and row["user_no"] == no,
          row["user_no"] if row else "no user")
    check("迁移后仍唯一", s2.user_by_no(no) is not None)

    # 登录标识解析：用户名 / 手机号 / 编号；全角数字不能借编号旁路
    app = types.SimpleNamespace(store=s2, cfg={}, secret=b"test")
    check("用户名解析", auth_pwd._user_by_login(app, "mama_test")["id"] == uid)
    check("手机号解析", auth_pwd._user_by_login(app, "13912349002")["id"] == uid)
    check("编号解析", auth_pwd._user_by_login(app, no)["id"] == uid)
    check("全角编号不解析", auth_pwd._user_by_login(
        app, no.translate(str.maketrans("0123456789", "０１２３４５６７８９"))) is None)
    check("不存在的编号", auth_pwd._user_by_login(app, "999999") is None)

    print("\n%d passed, %d failed" % (PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    raise SystemExit(main())
