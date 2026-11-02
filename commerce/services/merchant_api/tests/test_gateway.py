"""The one-address gateway: paths carrying a seller id reach that store's port, everything else the
first store, and what the store answers (status, cookies, body) comes back untouched."""
import http.client
import os
import threading
import unittest
from unittest import mock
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
        # the whole port names the account: two stand-ins whose ports share a last digit stay apart
        ok_login = self.path.endswith("/login") and ("username=owner-%d&" % self.server.server_port).encode() in body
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
        if handler is None:  # ports were not consecutive (Linux hands out random ones): remap every store lookup
            ports = self.ports

            class Handler(gateway.make_handler(2, base_port=0)):
                def _store_port(self, n):
                    return ports[n]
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
        return ("username=owner-%d&password=pw" % self.ports[n]).encode()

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

    def test_public_address_serves_only_the_demo_screens(self):
        for path in ("/sellers/merchant-1/orders", "/buyer/merchant-1/", "/seller/merchant-1/signup", "/docs", "/openapi.json"):
            r, _ = self._req("GET", path)
            self.assertEqual(r.status, 404, path)
        r, _ = self._req("POST", "/sellers/merchant-1/orders", body=b"{}")
        self.assertEqual(r.status, 404)
        self.assertTrue(gateway.allowed("/kiosk/merchant-3/api/orders") and gateway.allowed("/static/pos.css"))

    def test_encoded_and_dotted_paths_do_not_pass(self):
        """B review on !49: /sign%75p reached sign-up. The gate reads the path the app will route."""
        for path in ("/seller/merchant-1/sign%75p", "/%73eller/merchant-1/signup", "/seller/merchant-1/%2573ignup",
                     "/pos/merchant-1/../../seller/merchant-1/signup", "/pos/merchant-1/%2e%2e/%2e%2e/sellers/merchant-1/orders",
                     "/pos/merchant-1/..%2f..%2fsellers/merchant-1/orders", "/seller//merchant-1/signup",
                     "//seller/merchant-1/signup", "/pos/merchant-1/%5c..%5csellers"):
            self.assertFalse(gateway.allowed(path), path)
            r, _ = self._req("GET", path)
            self.assertEqual(r.status, 404, path)
        self.assertTrue(gateway.allowed("/pos/merchant-%31/"))  # decoded like the app does, still a POS page
        self.assertTrue(gateway.allowed("/kiosk/merchant-3/?q=%2e%2e"))  # the query is not the path

    def test_require_access_code_refuses_to_start_without_one(self):
        with mock.patch.dict("os.environ", {}, clear=False):
            os.environ.pop("GATEWAY_ACCESS_CODE", None)
            with self.assertRaises(SystemExit):
                gateway.main(["--require-access-code", "--port", "0"])

    def test_access_code_gates_everything_until_shown_once(self):
        gw = gateway.ThreadingHTTPServer(("127.0.0.1", 0), gateway.make_handler(2, base_port=self.base, access_code="오이-2026"))
        threading.Thread(target=gw.serve_forever, daemon=True).start()
        self.addCleanup(gw.shutdown)

        def req(method, path, body=None, cookie=None):
            conn = http.client.HTTPConnection("127.0.0.1", gw.server_port, timeout=5)
            headers = {"Content-Length": str(len(body))} if body else {}
            if cookie:
                headers["Cookie"] = cookie
            conn.request(method, path, body=body, headers=headers)
            r = conn.getresponse(); r.read(); conn.close()
            return r
        self.assertEqual(req("GET", "/stores").status, 401)
        self.assertEqual(req("GET", "/stores?code=wrong").status, 401)
        r = req("GET", "/stores?code=%EC%98%A4%EC%9D%B4-2026")
        self.assertEqual((r.status, r.getheader("Location")), (303, "/stores"))
        cookie = r.getheader("Set-Cookie").split(";")[0]
        self.assertEqual(req("GET", "/stores", cookie=cookie).status, 200)
        r = req("POST", "/gate", body="code=%EC%98%A4%EC%9D%B4-2026".encode())
        self.assertEqual(r.status, 303)

    def test_a_dot_after_the_store_number_goes_nowhere(self):
        for path in ("/seller/merchant-1.x/signup", "/seller/merchant-1.x/today", "/favicon/merchant-1.x"):
            r, _ = self._req("GET", path)
            self.assertEqual(r.status, 404, path)

    def test_unknown_store_and_index(self):
        r, _ = self._req("GET", "/pos/merchant-9/")
        self.assertEqual(r.status, 404)
        r, data = self._req("GET", "/stores")
        self.assertEqual(r.status, 200)
        self.assertIn("/pos/merchant-2/", data)
        self.assertIn("오이네 한식당", data)


if __name__ == "__main__":
    unittest.main()
