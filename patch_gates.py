import io

p = "server/auth_pwd.py"
s = io.open(p, encoding="utf-8").read()
if "def _gate" not in s:
    s = s.replace('''def _phone(raw) -> str:''',
                  '''def _gate(app, key: str) -> None:
    """后台开关关掉后，对应入口直接 403，避免只靠客户端隐藏。"""
    if app.store.setting("feature:" + key, "1") != "1":
        raise PwdError(403, "FEATURE_OFF", "该功能已被管理员关闭")


def _phone(raw) -> str:''', 1)

pairs = [
    ("def pwd_login(h, body: bytes) -> None:\n    app = h.app", "password_login"),
    ("def pwd_login2(h, body: bytes) -> None:\n    app = h.app", "password_login"),
    ("def sms_send(h, body: bytes) -> None:\n    app = h.app", "password_login"),
    ("def sms_login(h, body: bytes) -> None:\n    app = h.app", "password_login"),
    ("def reg_check(h, body: bytes) -> None:\n    app = h.app", "register"),
    ("def reg_complete(h, body: bytes) -> None:\n    app = h.app", "register"),
]
for marker, key in pairs:
    assert marker in s, marker
    s = s.replace(marker, marker + '\n    _gate(app, "%s")' % key, 1)
io.open(p, "w", encoding="utf-8", newline="").write(s)

p = "server/muyu_server.py"
s = io.open(p, encoding="utf-8").read()
old = '''def api_login(h: Handler, body: bytes) -> None:
    app = h.app
    ip = h._client_ip()'''
new = '''def api_login(h: Handler, body: bytes) -> None:
    app = h.app
    # 后台「功能开关」关掉老式激活码登录后，这个入口直接拒
    if app.store.setting("feature:legacy_login", "1") != "1":
        raise ApiError(403, "FEATURE_OFF", "该功能已被管理员关闭")
    ip = h._client_ip()'''
assert old in s
s = s.replace(old, new, 1)
io.open(p, "w", encoding="utf-8", newline="").write(s)
print("gates applied")
