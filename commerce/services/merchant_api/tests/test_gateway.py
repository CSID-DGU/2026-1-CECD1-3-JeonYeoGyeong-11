"""The one-address gateway: paths carrying a seller id reach that store's port, everything else the
first store, and what the store answers (status, cookies, body) comes back untouched."""
import http.client
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

from commerce.services.merchant_api import gateway


class _Upstream(BaseHTTPRequestHandler):
    """A stand-in store: echoes which port it is, the path and the request body; sets a cookie."""
    def log_message(self, fmt, *args):
        pass

    def _answer(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        out = f"{self.server.server_port} {self.command} {self.path} {body.decode()} host={self.headers.get('Host')}".encode()
        ok_login = self.path.endswith("/login") and ("username=owner-%d" % (self.server.server_port % 10)).encode() in body
        self.send_response(303 if ok_login else 200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Set-Cookie", f"seller_{self.server.server_port}=x; Path=/")
        self.send_header("Set-Cookie", "csrf=y; Path=/")
        if ok_login:
            self.send_header("Location", "/seller/merchant-%d/today" % (self.server.server_port % 10))
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    do_GET = do_POST = _answer


class GatewayTest(unittest.TestCase):
    def setUp(self):
        self.ports = {}
        for n in (1, 2):
            srv = HTTPServer(("127.0.0.1", 0), _Upstream)
            self.ports[n] = srv.server_port
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            self.addCleanup(srv.shutdown)
        # the gateway maps merchant-n to base_port + n; give it a base so that base+1 and base+2 are our servers
        self.base = self.ports[1] - 1
        handler = gateway.make_handler(2, base_port=self.base) if self.ports[2] == self.base + 2 else None
        if handler is None:  # ports were not consecutive: remap with a tiny subclass
            ports = self.ports

            class Handler(gateway.make_handler(2, base_port=0)):
                def _target(self):
                    m = gateway.SELLER.match(self.path)
                    if m:
                        n = int(m.group(1))
                        return ports.get(n)
                    return ports[1]
            handler = Handler
        self.gw = gateway.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=self.gw.serve_forever, daemon=True).start()
        self.addCleanup(self.gw.shutdown)

    def _req(self, method, path, body=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.gw.server_port, timeout=5)
        conn.request(method, path, body=body, headers={"Content-Length": str(len(body))} if body else {})
        r = conn.getresponse()
        data = r.read().decode()
        conn.close()
        return r, data

    def test_paths_with_a_seller_id_reach_that_store(self):
        r, data = self._req("GET", "/pos/merchant-2/")
        self.assertEqual(r.status, 200)
        self.assertTrue(data.startswith(f"{self.ports[2]} GET /pos/merchant-2/"), data)
        self.assertIn(f"host=127.0.0.1:{self.ports[2]}", data)
        r, data = self._req("GET", "/favicon/merchant-2.svg")
        self.assertTrue(data.startswith(f"{self.ports[2]} GET /favicon/merchant-2.svg"), data)
        for path in ("/seller/merchant-1/today", "/kiosk/merchant-1/api/orders", "/media/merchant-1/menu-x.jpg", "/static/pos.css"):
            r, data = self._req("GET", path)
            self.assertTrue(data.startswith(f"{self.ports[1]} GET {path}"), data)

    def test_body_status_location_and_every_cookie_pass_through(self):
        r, data = self._req("POST", "/seller/merchant-2/login", body=self._creds(2))
        self.assertEqual(r.status, 303)
        self.assertEqual(r.getheader("Location"), "/seller/merchant-%d/today" % (self.ports[2] % 10))
        self.assertIn("username=owner-", data)
        cookies = [v for k, v in r.getheaders() if k.lower() == "set-cookie"]
        self.assertEqual(cookies, [f"seller_{self.ports[2]}=x; Path=/", "csrf=y; Path=/"])

    def _creds(self, n):
        return ("username=owner-%d&password=pw" % (self.ports[n] % 10)).encode()

    def test_one_login_finds_the_store_that_knows_the_account(self):
        r, page = self._req("GET", "/")
        self.assertIn("<form", page)
        r, _ = self._req("POST", "/login", body=self._creds(2))
        self.assertEqual(r.status, 303)
        self.assertEqual(r.getheader("Location"), "/seller/merchant-%d/today" % (self.ports[2] % 10))
        self.assertTrue(any(v.startswith(f"seller_{self.ports[2]}=") for k, v in r.getheaders() if k.lower() == "set-cookie"))
        r, page = self._req("POST", "/login", body=b"username=nobody&password=x")
        self.assertEqual(r.status, 200)
        self.assertIn("맞는 계정이 없습니다", page)

    def test_unknown_store_and_index(self):
        r, _ = self._req("GET", "/pos/merchant-9/")
        self.assertEqual(r.status, 404)
        r, data = self._req("GET", "/stores")
        self.assertEqual(r.status, 200)
        self.assertIn("/pos/merchant-2/", data)
        self.assertIn("오이네 한식당", data)


if __name__ == "__main__":
    unittest.main()
