"""One address for all demo stores: a small reverse proxy that reads the seller id out of the path.

serve_demo starts one uvicorn per store on 8101..810N. Sharing that outside this PC would mean six
addresses (or six tunnels). This gateway listens on one port and forwards each request to the store
named in its path: /pos/merchant-3/... and /seller/merchant-3/..., /kiosk/merchant-3/... and
/media/merchant-3/... go to 8103. Paths without a seller id (/static/..., /favicon.ico) go to the
first store; they are the same files everywhere. "/" is a plain index of the stores.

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
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SELLER = re.compile(r"^/(?:pos|seller|kiosk|media)/merchant-(\d+)(?:/|$)")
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

        def _index(self) -> None:
            rows = []
            for n in range(1, merchants + 1):
                name = STORES[n - 1] if n <= len(STORES) else f"merchant-{n}"
                links = [f'<a href="/pos/merchant-{n}/">POS</a>', f'<a href="/seller/merchant-{n}/today">사장님</a>']
                if n in KIOSK:
                    links.insert(1, f'<a href="/kiosk/merchant-{n}/">키오스크</a>')
                rows.append(f"<tr><td>{html.escape(name)}</td><td>{' · '.join(links)}</td></tr>")
            body = ("<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
                    "<title>데모 가게</title><style>body{font:15px/1.6 Pretendard,'Apple SD Gothic Neo','Malgun Gothic',sans-serif;"
                    "max-width:560px;margin:40px auto;padding:0 20px;color:#1b2118}table{border-collapse:collapse;width:100%}"
                    "td{padding:10px 8px;border-bottom:1px solid #d8ddd0}td:first-child{font-weight:600}a{color:#3f5b2b;font-weight:600}"
                    "p{color:#5e685a;font-size:13px}</style><h1 style='font-size:22px'>데모 가게</h1><table>" + "".join(rows) +
                    "</table><p>사장님·POS 로그인: owner-1 / demo-pass-1234. 키오스크는 사장님 로그인 뒤 한 번 열면 그 브라우저에서 돌아요. "
                    "결제·출력은 전부 연출이에요.</p>").encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _proxy(self) -> None:
            if self.path in ("/", ""):
                return self._index()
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
