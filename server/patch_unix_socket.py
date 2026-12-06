#!/usr/bin/env python3
"""补丁：给 muyu_server.py 加 Unix socket 后台口（飞牛统一网关用）。"""
import io
import os

p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "muyu_server.py")
s = io.open(p, encoding="utf-8").read()
orig = s

# 1) 配置：unix_socket 默认值
s = s.replace(
    '''        "http_host": "127.0.0.1",
        "http_port": 28444,''',
    '''        "http_host": "127.0.0.1",
        "http_port": 28444,
        # 飞牛统一网关用：网关连 /var/apps/<app>/target/app.sock，
        # 那个路径是软链到这里的；只允许本机 root 连。
        "unix_socket": "state/admin.sock",''',
    1,
)

# 2) Unix 监听器
anchor = "GATEWAY_PREFIX_RE = re.compile("
unix_cls = '''class AdminUnixServer(ThreadedHTTPServer):
    """Unix socket 版后台口，专供飞牛统一网关（gatewaySocket）反代。

    网关以 root 连过来，浏览器那一跳走飞牛自己的 https，证书是系统那张，
    所以桌面 iframe 里既没有自签警告，也没有混合内容问题。
    """

    admin_mode = True
    address_family = socket.AF_UNIX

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


'''
s = s.replace(anchor, unix_cls + anchor, 1)

# 3) main 里启动 unix 口
s = s.replace(
    '''        except OSError as exc:
            app.logger.warning("后台明文口起不来（%s），飞牛桌面图标会打不开，"
                               "不影响 APP 与 https://<域名>:%s/admin", exc, cfg["port"])
            admin_server = None''',
    '''        except OSError as exc:
            app.logger.warning("后台明文口起不来（%s），飞牛桌面图标会打不开，"
                               "不影响 APP 与 https://<域名>:%s/admin", exc, cfg["port"])
            admin_server = None

    unix_server = None
    unix_path = adm_cfg.get("unix_socket")
    if unix_path:
        if not os.path.isabs(unix_path):
            unix_path = os.path.join(os.getcwd(), unix_path)
        try:
            unix_server = AdminUnixServer(unix_path, Handler, app)
            threading.Thread(target=unix_server.serve_forever,
                             kwargs={"poll_interval": 0.5}, daemon=True).start()
            app.logger.info("admin unix socket on %s", unix_path)
        except OSError as exc:
            app.logger.warning("后台 unix socket 起不来（%s），飞牛桌面图标会打不开", exc)
            unix_server = None''',
    1,
)

s = s.replace(
    '''        if admin_server is not None:
            threading.Thread(target=admin_server.shutdown, daemon=True).start()''',
    '''        if admin_server is not None:
            threading.Thread(target=admin_server.shutdown, daemon=True).start()
        if unix_server is not None:
            threading.Thread(target=unix_server.shutdown, daemon=True).start()''',
    1,
)

# 4) 导入 socket
s = s.replace("import signal\nimport ssl", "import signal\nimport socket\nimport ssl", 1)

assert s != orig
io.open(p, "w", encoding="utf-8", newline="\n").write(s)
print("patched", len(s))
