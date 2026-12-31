"""Manual sessions keep loading pages while the runner only pumps events."""

import socket
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from playwright.sync_api import sync_playwright

from billcollector import egress


def _free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def test_page_opened_by_the_user_loads_while_pumping(tmp_path):
    hits = []

    class Portal(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_GET(self):
            hits.append(self.path)
            # The browser itself navigates on, as after a click in noVNC.
            body = {
                "/": b"<script>setTimeout(() => location = '/next', 300)</script>",
                "/next": b"<script src='/a.js'></script>",
                "/a.js": b"fetch('/done')",
            }.get(self.path, b"")
            self.send_response(200)
            self.send_header("Content-Type", "text/javascript"
                             if self.path.endswith(".js") else "text/html")
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Portal)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    with sync_playwright() as playwright:
        binary = playwright.chromium.executable_path
    port = _free_port()
    browser = subprocess.Popen(
        [binary, "--headless", f"--remote-debugging-port={port}",
         f"--user-data-dir={tmp_path}", "--no-first-run", "about:blank"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    manual = None
    try:
        manual = egress.ManualEgress(
            port, f"http://127.0.0.1:{server.server_port}/",
            egress.EgressPolicy(allow_insecure_http=True, allow_private=True),
            process=browser, attempts=100)
        deadline = time.monotonic() + 15
        while "/done" not in hits and time.monotonic() < deadline:
            time.sleep(0.05)
            manual.pump()
        assert [path for path in hits if path != "/favicon.ico"] == [
            "/", "/next", "/a.js", "/done"]
    finally:
        if manual is not None:
            manual.close()
        browser.kill()
        browser.wait(timeout=5)
        server.shutdown()
        server.server_close()
