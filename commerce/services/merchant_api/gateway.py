"""One address for all demo stores: a small reverse proxy that reads the seller id out of the path.

serve_demo starts one uvicorn per store on 8101..810N. Sharing that outside this PC would mean six
addresses (or six tunnels). This gateway listens on one port and forwards each request to the store
named in its path: /pos/merchant-3/... and /seller/merchant-3/..., /kiosk/merchant-3/... and
/media/merchant-3/... go to 8103. Paths without a seller id (/static/..., /favicon.ico) go to the
first store; they are the same files everywhere. "/" is one login for all stores: the credentials
are tried against each store in turn and the one that accepts them gets the session (owner-3 only
exists at merchant-3, so there is exactly one). "/stores" lists the stores for kiosk links.

    python -m commerce.services.merchant_api.gateway --port 8100 --merchants 6
    cloudflared tunnel --url http://127.0.0.1:8100      # then share the printed https address

Cookies are already named per seller, so one host works for all stores. Nothing is cached or
rewritten: the apps only use relative links. HTTP/1.1 only, no websockets (the apps have none).
"""
from __future__ import annotations

import argparse
import html
import http.client
import re
from urllib.parse import parse_qs, urlencode
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SELLER = re.compile(r"^/(?:pos|seller|kiosk|media|favicon)/merchant-(\d+)(?:[/.]|$)")
HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailers",
       "transfer-encoding", "upgrade", "host", "content-length"}
STORES = ["오이네 한식당", "돌담 흑돼지", "한라 분식", "오름 카페 & 브런치", "바다향 중화요리", "그린볼 샐러드"]
KIOSK = {3, 4, 6}


def make_handler(merchants: int, base_port: int = 8100):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):  # quiet; uvicorn logs its own side
            pass

        def _target(self) -> int | None:
            m = SELLER.match(self.path)
            if m:
                n = int(m.group(1))
                return base_port + n if 1 <= n <= merchants else None
            return base_port + 1

        PAGE = ("<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
                "<title>%s</title><style>body{font:15px/1.6 Pretendard,'Apple SD Gothic Neo','Malgun Gothic',sans-serif;"
                "max-width:420px;margin:60px auto;padding:0 20px;color:#1b2118}h1{font-size:22px;margin:0 0 18px}"
                "label{display:block;font-size:13px;color:#5e685a;margin:12px 0 4px}input{width:100%%;box-sizing:border-box;font:inherit;"
                "padding:10px 12px;border:1px solid #c9cfc0;border-radius:8px}button{margin-top:18px;width:100%%;font:600 15px inherit;"
                "padding:12px;border:0;border-radius:8px;background:#3f5b2b;color:#fff}table{border-collapse:collapse;width:100%%}"
                "td{padding:10px 8px;border-bottom:1px solid #d8ddd0}td:first-child{font-weight:600}a{color:#3f5b2b;font-weight:600}"
                "p{color:#5e685a;font-size:13px}.err{color:#a3301f;font-size:13px;margin:10px 0 0}</style>%s")

        def _page(self, title: str, body: str, status: int = 200) -> None:
            data = (self.PAGE % (html.escape(title), body)).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)

        def _login_page(self, error: str = "", username: str = "") -> None:
            self._page("로그인", "<h1>로그인</h1><form method=post action=/login>"
                       "<label for=u>아이디</label><input id=u name=username required autofocus value=\"%s\">"
                       "<label for=p>비밀번호</label><input id=p name=password type=password required>"
                       "%s<button type=submit>들어가기</button></form>"
                       "<p>계정의 가게로 바로 들어갑니다. <a href=/stores>가게 목록</a></p>"
                       % (html.escape(username), ("<p class=err>%s</p>" % html.escape(error)) if error else ""))

        def _stores(self) -> None:
            rows = []
            for n in range(1, merchants + 1):
                name = STORES[n - 1] if n <= len(STORES) else f"merchant-{n}"
                links = [f'<a href="/pos/merchant-{n}/">POS</a>', f'<a href="/seller/merchant-{n}/today">사장님</a>']
                if n in KIOSK:
                    links.insert(1, f'<a href="/kiosk/merchant-{n}/">키오스크</a>')
                rows.append(f"<tr><td>{html.escape(name)}</td><td>{' · '.join(links)}</td></tr>")
            self._page("가게 목록", "<h1>가게 목록</h1><table>" + "".join(rows) + "</table><p><a href=/>로그인</a></p>")

        def _login(self) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            form = parse_qs(self.rfile.read(length).decode("utf-8", "replace")) if length else {}
            username = (form.get("username") or [""])[0].strip()
            password = (form.get("password") or [""])[0]
            if not username or not password:
                return self._login_page("아이디와 비밀번호를 넣어 주세요", username)
            body = urlencode({"username": username, "password": password}).encode()
            for n in range(1, merchants + 1):
                port = base_port + n
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
                try:
                    conn.request("POST", f"/seller/merchant-{n}/login", body=body,
                                 headers={"Content-Type": "application/x-www-form-urlencoded", "Content-Length": str(len(body))})
                    resp = conn.getresponse()
                    resp.read()
                    location = resp.getheader("Location") or ""
                    if resp.status == 303 and "/login" not in location:  # this store knows the account
                        self.send_response(303)
                        for k, v in resp.getheaders():
                            if k.lower() == "set-cookie":
                                self.send_header("Set-Cookie", v)
                        self.send_header("Location", location)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                except OSError:
                    continue
                finally:
                    conn.close()
            self._login_page("맞는 계정이 없습니다", username)

        def _proxy(self) -> None:
            if self.path in ("/", ""):
                return self._login() if self.command == "POST" else self._login_page()
            if self.path == "/login":
                return self._login() if self.command == "POST" else self._login_page()
            if self.path == "/stores":
                return self._stores()
            port = self._target()
            if port is None:
                return self.send_error(404)
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length) if length else None
            headers = {k: v for k, v in self.headers.items() if k.lower() not in HOP}
            headers["Host"] = f"127.0.0.1:{port}"
            headers["X-Forwarded-For"] = self.client_address[0]
            headers["X-Forwarded-Host"] = self.headers.get("Host", "")
            headers["X-Forwarded-Proto"] = self.headers.get("X-Forwarded-Proto", "http")
            if body is not None:
                headers["Content-Length"] = str(length)
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=60)
            try:
                conn.request(self.command, self.path, body=body, headers=headers)
                resp = conn.getresponse()
                data = resp.read()
                self.send_response(resp.status, resp.reason)
                for k, v in resp.getheaders():
                    if k.lower() not in HOP:
                        self.send_header(k, v)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(data)
            except OSError:
                self.send_error(502, "store not running")
            finally:
                conn.close()

        do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = do_OPTIONS = _proxy

    return Handler


def serve(port: int = 8100, merchants: int = 6, host: str = "127.0.0.1") -> ThreadingHTTPServer:
    server = ThreadingHTTPServer((host, port), make_handler(merchants))
    server.daemon_threads = True
    return server


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, default=8100)
    parser.add_argument("--merchants", type=int, default=6)
    parser.add_argument("--host", default="127.0.0.1")
    args = parser.parse_args(argv)
    server = serve(args.port, args.merchants, args.host)
    print(f"gateway http://{args.host}:{args.port}/ -> 127.0.0.1:8101..{8100 + args.merchants}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
