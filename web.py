import base64
import hmac
import ipaddress
import json
import os
import socket
import ssl
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ASSETS = Path(__file__).parent
SOCKET = "/run/pve-netlimit/agent.sock"

def rpc(payload):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.settimeout(45)
        connection.connect(SOCKET)
        with connection.makefile("rwb") as stream:
            stream.write(json.dumps(payload).encode() + b"\n")
            stream.flush()
            return json.loads(stream.readline(4_000_000))


class Panel(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(10)
        super().setup()

    def send_content(self, status, kind, content, challenge=False):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; script-src 'self'; style-src 'self'; "
                         "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'")
        if challenge:
            self.send_header("WWW-Authenticate", 'Basic realm="PVE NetLimit"')
        self.end_headers()
        self.wfile.write(content)

    def authorized(self):
        claim = self.headers.get("Authorization", "").encode()
        if hmac.compare_digest(claim, self.server.authorization):
            return True
        self.send_content(401, "text/plain; charset=utf-8",
                          "请使用限速面板的管理员账号登录。".encode(), True)
        return False

    def respond(self, payload, status=200):
        self.send_content(status, "application/json; charset=utf-8",
                          json.dumps(payload, ensure_ascii=False).encode())

    def dispatch(self, request):
        try:
            result = rpc(request)
            self.respond(result, 409 if "request_error" in result else 200)
        except (OSError, ValueError):
            self.respond({"request_error": "限速代理暂不可用，请检查服务状态。"}, 503)

    def do_GET(self):
        if not self.authorized():
            return
        if self.path == "/api/nics":
            self.dispatch({"action": "list"})
            return
        assets = {
            "/": ("index.html", "text/html; charset=utf-8"),
            "/panel.css": ("panel.css", "text/css; charset=utf-8"),
            "/panel.js": ("panel.js", "text/javascript; charset=utf-8"),
        }
        if self.path not in assets:
            self.send_error(404)
            return
        name, kind = assets[self.path]
        self.send_content(200, kind, (ASSETS / name).read_bytes())

    def do_POST(self):
        if not self.authorized():
            return
        if self.path != "/api/nics":
            self.send_error(404)
            return
        if self.headers.get("Origin") != "https://" + self.headers.get("Host", "") \
                or self.headers.get_content_type() != "application/json":
            self.send_error(403)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 4096:
                raise ValueError("长度无效")
            data = json.loads(self.rfile.read(length))
            if not isinstance(data, dict):
                raise ValueError("请求格式错误")
        except (OSError, ValueError):
            self.respond({"request_error": "无法读取限速请求。"}, 400)
            return
        self.dispatch({**data, "action": "save"})


def main():
    credentials = Path(os.environ["CREDENTIALS_DIRECTORY"])
    password = (credentials / "password").read_bytes().strip()
    address = ipaddress.IPv4Address(os.environ["NETLIMIT_BIND"])
    if not address.is_private or address.is_unspecified or address.is_link_local:
        raise ValueError("请选择局域网 IPv4 地址")
    server = ThreadingHTTPServer((str(address), 8443), Panel)
    server.timeout = 10
    server.authorization = b"Basic " + base64.b64encode(b"admin:" + password)
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.minimum_version = ssl.TLSVersion.TLSv1_2
    tls.load_cert_chain(credentials / "cert.pem", credentials / "key.pem")
    server.socket = tls.wrap_socket(server.socket, server_side=True, do_handshake_on_connect=False)
    server.serve_forever()


if __name__ == "__main__":
    main()
