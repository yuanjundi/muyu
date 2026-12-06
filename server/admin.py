#!/usr/bin/env python3
"""电子木鱼 · 管理 CLI（只在 NAS 上用，APP 不提供注册入口）

用法（在 NAS 上）：
    cd /data
    sudo -u muyu python3 server/admin.py create-user mama
    sudo -u muyu python3 server/admin.py issue-otp mama
    sudo -u muyu python3 server/admin.py list
    sudo -u muyu python3 server/admin.py audit -n 30

权限模型：账号只能由这里创建；每个用户创建时生成独立 P-256 密钥对，
公钥入库，私钥只打印一次（不落库），由管理员转交用户导入 APP。
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import shutil
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ec  # noqa: E402
from muyu_server import USERNAME_RE, load_config  # noqa: E402
from store import Store  # noqa: E402

KEY_PREFIX = "MUYU1"


def b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def fmt_time(ts: int) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(int(ts or 0)))


def activation_package(username: str, d: int, point) -> str:
    pkcs8 = ec.pkcs8_der(d, point)
    pub = ec.pub_to_bytes(point)
    return f"{KEY_PREFIX}.{b64(pkcs8)}.{b64(pub)}"


def loading_animation(*_):
    return None


def cmd_create_user(store: Store, cfg: dict, args) -> int:
    name = args.username
    if not USERNAME_RE.match(name):
        print("账号只能由 2-32 位字母、数字、下划线、点、横线组成")
        return 1
    if store.user_by_name(name):
        print(f"账号已存在: {name}")
        return 1

    d, point = ec.keygen()
    pub_b64 = base64.b64encode(ec.pub_to_bytes(point)).decode()
    uid = store.create_user(name, pub_b64, phone=args.phone or "",
                            note=args.note or "",
                            internal=1 if getattr(args, "internal", False) else 0)
    code = activation_package(name, d, point)

    print("=" * 66)
    print("  电子木鱼 · 激活包（私钥只显示这一次，请立刻转交用户）")
    print("=" * 66)
    print(f"  账号      : {name}")
    print(f"  用户 ID   : {uid}")
    print(f"  服务器    : {cfg.get('public_url', 'https://localhost:%d' % cfg['port'])}")
    print(f"  公钥指纹  : sha256:{ec.fingerprint(ec.pub_to_bytes(point))}")
    if getattr(args, "internal", False):
        print("  账号类型  : 内部研发（客户端显示水印与欢迎框）")
    print("  私钥(激活码):")
    print(code)
    print("-" * 66)
    print(f"  以上激活码长度 {len(code)} 字符，复制整段粘进 APP 登录页即可。")

    if not args.no_otp:
        otp = store.issue_otp(uid, ttl_seconds=args.otp_ttl)
        print(f"  本次登录验证码: {otp}   （{args.otp_ttl // 60} 分钟内有效，一次性）")
    print("=" * 66)

    if args.out:
        path = os.path.abspath(args.out)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(f"账号: {name}\n激活码: {code}\n"
                     f"服务器: {cfg.get('public_url') or ('https://localhost:%d' % cfg['port'])}\n")
        print(f"已写入 {path}（权限 600）")

    store.audit("create_user", name, "cli", f"uid={uid}")
    return 0


def cmd_issue_otp(store: Store, cfg: dict, args) -> int:
    user = store.user_by_name(args.username)
    if not user:
        print("账号不存在")
        return 1
    if user["status"] != "active":
        print("账号已停用")
        return 1
    code = store.issue_otp(int(user["id"]), ttl_seconds=args.ttl)
    store.audit("issue_otp", args.username, "cli")
    print(f"账号 {args.username} 的一次性验证码: {code}")
    print(f"有效期 {args.ttl // 60} 分钟，只能成功使用一次，错误 5 次即作废。")
    return 0


def cmd_list(store: Store, cfg: dict, args) -> int:
    rows = store.list_users()
    if not rows:
        print("还没有任何用户")
        return 0
    print(f"{'ID':>3}  {'账号':<16} {'状态':<8} {'计数':>10} {'rev':>5}  {'最近登录':<20} 备注")
    for r in rows:
        print(f"{r['id']:>3}  {r['username']:<16} {r['status']:<8} {r['count']:>10} "
              f"{r['rev']:>5}  {fmt_time(r['last_seen']) if r['last_seen'] else '-':<20} {r['note']}")
    return 0


def cmd_show(store: Store, cfg: dict, args) -> int:
    user = store.user_by_name(args.username)
    if not user:
        print("账号不存在")
        return 1
    print(json.dumps({
        "id": user["id"], "username": user["username"], "status": user["status"],
        "count": user["count"], "rev": user["rev"], "phone": user["phone"],
        "note": user["note"], "created_at": fmt_time(user["created_at"]),
        "last_seen": fmt_time(user["last_seen"]) if user["last_seen"] else None,
        "pubkey_fingerprint": "sha256:" + ec.fingerprint(base64.b64decode(user["pubkey"])),
    }, ensure_ascii=False, indent=2))
    return 0


def cmd_rotate_key(store: Store, cfg: dict, args) -> int:
    user = store.user_by_name(args.username)
    if not user:
        print("账号不存在")
        return 1
    d, point = ec.keygen()
    store.set_pubkey(int(user["id"]), base64.b64encode(ec.pub_to_bytes(point)).decode())
    store.revoke_all_sessions(int(user["id"]))
    store.audit("rotate_key", args.username, "cli")
    print("已换发新密钥，旧密钥与会话全部失效。")
    print("新的激活码（只显示这一次）:")
    print(activation_package(args.username, d, point))
    if not args.no_otp:
        print(f"新的登录验证码: {store.issue_otp(int(user['id']))}")
    return 0


def cmd_reset_count(store: Store, cfg: dict, args) -> int:
    user = store.user_by_name(args.username)
    if not user:
        print("账号不存在")
        return 1
    rev = int(user["rev"])
    result = store.reset_count(int(user["id"]), rev)
    if result is None:
        print("归零失败：rev 已变化，请重试")
        return 1
    store.audit("reset_count_cli", args.username, "cli", f"from={user['count']}")
    print(f"已把 {args.username} 的计数从 {user['count']} 归零（rev={result[1]}）")
    return 0


def cmd_status(store: Store, cfg: dict, args) -> int:
    user = store.user_by_name(args.username)
    if not user:
        print("账号不存在")
        return 1
    status = "disabled" if user["status"] == "active" else "active"
    store.set_status(int(user["id"]), status)
    if status == "disabled":
        store.revoke_all_sessions(int(user["id"]))
    store.audit("set_status", args.username, "cli", status)
    print(f"{args.username} 状态已改为 {status}")
    return 0


def cmd_revoke(store: Store, cfg: dict, args) -> int:
    user = store.user_by_name(args.username)
    if not user:
        print("账号不存在")
        return 1
    store.revoke_all_sessions(int(user["id"]))
    store.audit("revoke_sessions", args.username, "cli")
    print(f"已注销 {args.username} 的全部会话（{len([]) or 'APP 需重新登录'}）")
    return 0


def cmd_delete_user(store: Store, cfg: dict, args) -> int:
    user = store.user_by_name(args.username)
    if not user:
        print("账号不存在")
        return 1
    if not args.yes:
        print(f"确认删除 {args.username}（计数 {user['count']}）？加 --yes 才会执行")
        return 1
    store.delete_user(int(user["id"]))
    store.audit("delete_user", args.username, "cli", f"count={user['count']}")
    print(f"已删除 {args.username}")
    return 0


def cmd_publish_update(store: Store, cfg: dict, args) -> int:
    """把 APK 放进 update 目录并写 version.json，客户端下次启动就会发现新版本。"""
    apk = os.path.abspath(args.apk)
    if not os.path.isfile(apk):
        print("找不到 APK：%s" % apk)
        return 1
    upd = cfg.get("update") or {}
    d = upd.get("dir") or os.path.join(os.path.dirname(cfg["db_path"]), "update")
    d = os.path.abspath(d)
    os.makedirs(d, exist_ok=True)
    name = upd.get("file") or "muyu.apk"
    dst = os.path.join(d, name)
    if os.path.abspath(dst) != apk:
        shutil.copyfile(apk, dst)
    os.chmod(dst, 0o644)

    digest = hashlib.sha256()
    with open(dst, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    meta = {
        "versionCode": int(args.code),
        "versionName": args.name,
        "size": os.path.getsize(dst),
        "sha256": digest.hexdigest(),
        "notes": args.notes or "",
        "publishedAt": int(time.time()),
    }
    with open(os.path.join(d, "version.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=2)
        f.write(chr(10))
    print("已发布：%s (%d bytes)" % (dst, meta["size"]))
    print("  versionCode : %d" % meta["versionCode"])
    print("  versionName : %s" % meta["versionName"])
    print("  sha256      : %s" % meta["sha256"])
    print("  notes       : %s" % (meta["notes"] or "-"))
    return 0


def cmd_set_password(store: Store, cfg: dict, args) -> int:
    """设置 Web 后台的账号与密码。不传密码就生成一个（适合无人值守）。"""
    import admin_web

    class _Ctx:
        pass

    ctx = _Ctx()
    ctx.cfg = cfg
    ctx.store = store
    password = args.password or admin_web._gen_password()
    user = args.user or admin_web.current_user(ctx)
    if len(password) < 8:
        print("密码至少 8 位")
        return 1
    if not admin_web.USERNAME_RE.match(user or ""):
        print("账号只能是 2-32 位字母、数字、下划线、点或横线")
        return 1
    admin_web.set_credentials(ctx, user, password)
    print(f"后台账号已设置：{user}")
    print(f"后台密码已设置：{password}")
    print("入口：飞牛桌面 → 木鱼管理（仅登录飞牛后台后可打开）")
    return 0


def cmd_mcp_token(store: Store, cfg: dict, args) -> int:
    """查看 / 轮换 MCP 管理通道的 Bearer token。"""
    import mcp_server

    class _LiteApp:
        pass

    app = _LiteApp()
    app.cfg = cfg

    if getattr(args, "rotate", False):
        token = mcp_server.rotate_token(app)
        print("已轮换 MCP token，旧 token 立即失效：")
    else:
        token = mcp_server.ensure_token(app)
        print("MCP 管理通道 Bearer token：")
    print("  " + token)
    print()
    print("连接地址：" + (cfg.get("public_url") or
                       "https://%s:%d" % (cfg.get("public_host") or "localhost",
                                          int(cfg["port"]))) + "/mcp")
    print("提示：token 等同于管理员权限，不要贴进公开聊天或提交到代码仓库。")
    return 0


def cmd_audit(store: Store, cfg: dict, args) -> int:
    for row in store.recent_audit(args.n):
        print(f"{fmt_time(row['ts'])}  {row['event']:<18} {row['username']:<14} "
              f"{row['ip']:<16} {row['detail']}")
    return 0


def cmd_selftest(store: Store, cfg: dict, args) -> int:
    """用库里的第一个用户做一次本地签名/验签自检（不需要联网）。"""
    row = store.list_users()
    if not row:
        print("库里没有用户，跳过")
        return 0
    user = store.user_by_name(row[0]["username"])
    pub = base64.b64decode(user["pubkey"])
    d, point = ec.keygen()
    sig = ec.sign(d, b"selftest")
    ok1 = ec.verify(ec.pub_to_bytes(point), b"selftest", sig)
    ok2 = not ec.verify(pub, b"selftest", sig)
    print(f"ecdsa sign/verify = {ok1}, reject-wrong-key = {ok2}")
    return 0 if (ok1 and ok2) else 1


def _default_config() -> str:
    here = os.path.dirname(os.path.abspath(__file__))
    for candidate in (os.path.join(here, "config.json"),
                      os.path.join(os.path.dirname(here), "config.json")):
        if os.path.isfile(candidate):
            return candidate
    return os.path.join(here, "config.json")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="电子木鱼管理 CLI")
    parser.add_argument("--config", default=_default_config())
    sub = parser.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("create-user", help="创建用户并生成独立密钥对")
    p.add_argument("username")
    p.add_argument("--phone", default="")
    p.add_argument("--note", default="")
    p.add_argument("--internal", action="store_true",
                   help="标记为内部研发账号（客户端显示水印与欢迎框）")
    p.add_argument("--otp-ttl", type=int, default=1800)
    p.add_argument("--no-otp", action="store_true")
    p.add_argument("--out", default="")
    p.set_defaults(func=cmd_create_user)

    p = sub.add_parser("issue-otp", help="给已存在的用户签发一次性登录验证码")
    p.add_argument("username")
    p.add_argument("--ttl", type=int, default=300)
    p.set_defaults(func=cmd_issue_otp)

    p = sub.add_parser("list", help="列出所有用户")
    p.set_defaults(func=cmd_list)

    p = sub.add_parser("show", help="查看单个用户")
    p.add_argument("username")
    p.set_defaults(func=cmd_show)

    p = sub.add_parser("rotate-key", help="换发密钥（旧密钥/会话立即失效）")
    p.add_argument("username")
    p.add_argument("--no-otp", action="store_true")
    p.set_defaults(func=cmd_rotate_key)

    p = sub.add_parser("reset-count", help="把某个用户的计数归零")
    p.add_argument("username")
    p.set_defaults(func=cmd_reset_count)

    p = sub.add_parser("toggle-status", help="启用/停用账号")
    p.add_argument("username")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("revoke", help="注销该用户全部会话")
    p.add_argument("username")
    p.set_defaults(func=cmd_revoke)

    p = sub.add_parser("delete-user", help="删除用户及其计数/会话")
    p.add_argument("username")
    p.add_argument("--yes", action="store_true")
    p.set_defaults(func=cmd_delete_user)

    p = sub.add_parser("publish-update", help="发布 APK，供客户端自动升级")
    p.add_argument("apk")
    p.add_argument("--code", type=int, required=True, help="APK 的 versionCode")
    p.add_argument("--name", required=True, help="APK 的 versionName")
    p.add_argument("--notes", default="", help="更新说明，客户端会显示")
    p.set_defaults(func=cmd_publish_update)

    p = sub.add_parser("audit", help="查看审计日志")
    p.add_argument("-n", type=int, default=30)
    p.set_defaults(func=cmd_audit)

    p = sub.add_parser("mcp-token", help="查看 / 轮换 MCP 管理通道的 Bearer token")
    p.add_argument("--rotate", action="store_true", help="轮换 token（旧 token 立即失效）")
    p.set_defaults(func=cmd_mcp_token)

    p = sub.add_parser("set-password", help="设置 Web 后台账号密码（密码不填则随机生成）")
    p.add_argument("password", nargs="?", default="")
    p.add_argument("--user", default="", help="后台登录账号（默认沿用当前账号）")
    p.set_defaults(func=cmd_set_password)

    p = sub.add_parser("selftest", help="本地签名/验签自检")
    p.set_defaults(func=cmd_selftest)

    args = parser.parse_args(argv)
    cfg = load_config(args.config)
    store = Store(cfg["db_path"])
    return args.func(store, cfg, args)


if __name__ == "__main__":
    sys.exit(main())
