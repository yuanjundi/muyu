import io

# ---------- 1) 配置默认值 ----------
p = "server/muyu_server.py"
s = io.open(p, encoding="utf-8").read()
anchor = '    "security": {'
add = '''    # 短信验证码（注册用）。provider: mock / aliyun / smsbao，详见 sms.py
    "sms": {
        "provider": "mock", "debug": True,
        "app_key": "", "app_secret": "",
        "sign_name": "", "template_code": "",
        "code_ttl": 300, "interval_sec": 60, "daily_limit": 5, "ip_hourly": 10,
    },
'''
assert anchor in s
s = s.replace(anchor, add + anchor, 1)
io.open(p, "w", encoding="utf-8", newline="").write(s)

# ---------- 2) 存储：验证码表 + 方法 ----------
p = "server/store.py"
s = io.open(p, encoding="utf-8").read()
anchor = "CREATE TABLE IF NOT EXISTS otps ("
add = '''CREATE TABLE IF NOT EXISTS sms_codes (
    phone      TEXT PRIMARY KEY,
    code_hash  TEXT NOT NULL,
    expires_at INTEGER NOT NULL,
    attempts   INTEGER NOT NULL DEFAULT 0,
    sent_at    INTEGER NOT NULL,
    day_key    TEXT NOT NULL DEFAULT '',
    day_count  INTEGER NOT NULL DEFAULT 0
);
'''
assert anchor in s
s = s.replace(anchor, add + anchor, 1)

anchor2 = "    def user_by_name(self, username: str):"
add2 = '''    # ---- 注册验证码 ----

    def sms_status(self, phone: str) -> dict:
        row = self._conn().execute(
            "SELECT * FROM sms_codes WHERE phone=?", (phone,)).fetchone()
        return dict(row) if row else {}

    def sms_save(self, phone: str, code_hash: str, ttl: int,
                 day_key: str, interval_sec: int, daily_limit: int) -> tuple[bool, str]:
        """写码；同一手机号 60 秒内、每天超限都拒绝。返回 (ok, reason)。"""
        conn = self._conn()
        now = int(time.time())
        row = conn.execute("SELECT * FROM sms_codes WHERE phone=?", (phone,)).fetchone()
        if row is not None and now - int(row["sent_at"]) < interval_sec:
            return False, "太频繁了，%d 秒后再试" % (interval_sec - (now - int(row["sent_at"])))
        count = int(row["day_count"]) if row is not None and row["day_key"] == day_key else 0
        if count >= daily_limit:
            return False, "今天验证码次数用完了"
        if row is None:
            conn.execute(
                "INSERT INTO sms_codes(phone, code_hash, expires_at, attempts, sent_at, day_key, day_count)"
                " VALUES(?,?,?,0,?,?,1)",
                (phone, code_hash, now + ttl, now, day_key))
        else:
            conn.execute(
                "UPDATE sms_codes SET code_hash=?, expires_at=?, attempts=0, sent_at=?, "
                "day_key=?, day_count=? WHERE phone=?",
                (code_hash, now + ttl, now, day_key, count + 1, phone))
        conn.commit()
        return True, ""

    def sms_verify(self, phone: str, code_hash: str) -> tuple[bool, str]:
        """校验并消费验证码；错一次记一次，5 次作废。"""
        conn = self._conn()
        now = int(time.time())
        row = conn.execute("SELECT * FROM sms_codes WHERE phone=?", (phone,)).fetchone()
        if row is None:
            return False, "请先获取验证码"
        if now > int(row["expires_at"]):
            conn.execute("DELETE FROM sms_codes WHERE phone=?", (phone,))
            conn.commit()
            return False, "验证码已过期"
        if int(row["attempts"]) >= 5:
            conn.execute("DELETE FROM sms_codes WHERE phone=?", (phone,))
            conn.commit()
            return False, "错误次数太多，请重新获取"
        if not hmac.compare_digest(str(row["code_hash"]), code_hash):
            conn.execute("UPDATE sms_codes SET attempts=attempts+1 WHERE phone=?", (phone,))
            conn.commit()
            return False, "验证码不正确"
        conn.execute("DELETE FROM sms_codes WHERE phone=?", (phone,))
        conn.commit()
        return True, ""

'''
assert anchor2 in s
s = s.replace(anchor2, add2 + anchor2, 1)

if "import hmac" not in s:
    s = s.replace("import json\n", "import hmac\nimport json\n", 1)
io.open(p, "w", encoding="utf-8", newline="").write(s)
print("config + store ready")
