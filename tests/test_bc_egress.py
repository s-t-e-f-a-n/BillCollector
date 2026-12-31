"""Adversarial and loopback integration tests for browser egress."""

import http.client
import ipaddress
import socket
import socketserver
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from unittest import mock
from urllib.parse import urlsplit

import pytest

from billcollector import egress, runner

pytestmark = pytest.mark.default_portal_policy


def _resolver(address="127.0.0.1"):
    def resolve(host, port, type=0):
        try:
            ip = ipaddress.ip_address(host).compressed
        except ValueError:
            ip = address
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))]
    return resolve


def _policy(**kwargs):
    kwargs.setdefault("allow_insecure_http", True)
    kwargs.setdefault("allow_private", True)
    kwargs.setdefault("resolver", _resolver())
    return egress.EgressPolicy(**kwargs)


def test_policy_enforces_scheme_public_dns_and_test_opt_in():
    policy = egress.EgressPolicy(
        allow_insecure_http=False, allow_private=False,
        resolver=_resolver("93.184.216.34"))
    assert policy.resolve("https://example.com/") == (
        "example.com", 443, "93.184.216.34")
    with pytest.raises(egress.EgressDenied):
        policy.validate_url("http://example.com/")
    with pytest.raises(egress.EgressDenied):
        policy.validate_url("file:///etc/passwd")
    with pytest.raises(egress.EgressDenied):
        policy.validate_url("https://127.0.0.1/")
    with pytest.raises(egress.EgressDenied):
        policy.validate_url("https://localhost/")
    with pytest.raises(egress.EgressDenied):
        policy.validate_url("https://2130706433/")

    private = egress.EgressPolicy(
        allow_insecure_http=False, allow_private=False,
        resolver=_resolver("10.0.0.8"))
    with pytest.raises(egress.EgressDenied):
        private.validate_url("https://intranet.example/")

    mixed = egress.EgressPolicy(
        allow_insecure_http=False, allow_private=False,
        resolver=lambda host, port, type=0: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port)),
        ])
    with pytest.raises(egress.EgressDenied):
        mixed.validate_url("https://rebind.example/")

    local = _policy()
    assert local.resolve("http://127.0.0.1:8787/")[0] == "127.0.0.1"


def test_route_checks_every_url_and_aborts_non_http(monkeypatch):
    context = mock.Mock()
    egress.install_context_egress(context, _policy())
    handler = context.route.call_args.args[1]

    def route(url):
        result = SimpleNamespace(
            request=SimpleNamespace(url=url), abort=mock.Mock(),
            continue_=mock.Mock())
        handler(result)
        return result

    assert route("file:///etc/passwd").abort.called
    assert route("https://example.com/").continue_.called
    assert route("https://example.com/redirected").continue_.called


class _PortalHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/redirect":
            self.send_response(302)
            self.send_header("Location", "/final")
            self.end_headers()
            return
        if self.path == "/redirect-blocked":
            self.send_response(302)
            self.send_header("Location", "http://blocked.example/final")
            self.end_headers()
            return
        body = self.server.body.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        pass


def _portal(body="ok", host="127.0.0.1"):
    server = ThreadingHTTPServer((host, 0), _PortalHandler)
    server.body = body
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread, f"http://{host}:{server.server_port}"


def _stop_portal(server, thread):
    server.shutdown()
    server.server_close()
    thread.join()


def _proxy_get(proxy, url):
    connection = http.client.HTTPConnection(
        "127.0.0.1", proxy.server.server_address[1], timeout=5)
    connection.request("GET", url, headers={"Host": urlsplit(url).netloc})
    response = connection.getresponse()
    body = response.read()
    status = response.status
    connection.close()
    return status, body


def test_http_proxy_and_redirects_are_revalidated(monkeypatch):
    server, thread, base = _portal("final")
    proxy = egress.EgressProxy(_policy())
    try:
        assert _proxy_get(proxy, base + "/ok") == (200, b"final")
        opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": proxy.url}))
        monkeypatch.setattr(urllib.request, "proxy_bypass", lambda _host: False)
        with opener.open(base + "/redirect", timeout=5) as response:
            assert response.read() == b"final"

        original_resolve = proxy.policy.resolve
        def resolve(url):
            if "blocked.example" in url:
                raise egress.EgressDenied("blocked redirect")
            return original_resolve(url)
        monkeypatch.setattr(proxy.policy, "resolve", resolve)
        with pytest.raises(urllib.error.HTTPError) as error:
            opener.open(base + "/redirect-blocked", timeout=5)
        assert error.value.code == 403
    finally:
        proxy.close()
        _stop_portal(server, thread)


def test_proxy_pins_the_resolved_ip_not_the_hostname():
    server, thread, _base = _portal("pinned", host="127.0.0.2")
    policy = _policy(resolver=_resolver("127.0.0.2"))
    proxy = egress.EgressProxy(policy)
    try:
        url = f"http://portal.test:{server.server_port}/pinned"
        assert _proxy_get(proxy, url) == (200, b"pinned")
    finally:
        proxy.close()
        _stop_portal(server, thread)


class _EchoHandler(socketserver.BaseRequestHandler):
    def handle(self):
        data = self.request.recv(1024)
        self.request.sendall(data)


def test_connect_tunnel_relays_raw_bytes():
    server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), _EchoHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    proxy = egress.EgressProxy(_policy())
    try:
        client = socket.create_connection(proxy.server.server_address, timeout=5)
        client.sendall(
            f"CONNECT 127.0.0.1:{server.server_address[1]} HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{server.server_address[1]}\r\n\r\n".encode())
        data = b""
        while b"\r\n\r\n" not in data:
            data += client.recv(4096)
        assert data.startswith(b"HTTP/1.1 200")
        client.sendall(b"ping")
        assert client.recv(4) == b"ping"
        client.close()
    finally:
        proxy.close()
        server.shutdown()
        server.server_close()
        thread.join()


def test_manual_egress_installs_route_before_navigation(monkeypatch):
    events = []

    class Page:
        url = "https://portal.example/start"

        def goto(self, url, wait_until):
            events.append(("goto", url, wait_until))

        def wait_for_timeout(self, timeout):
            events.append(("dispatch", timeout))

    class Context:
        pages = [Page()]

        def clear_permissions(self):
            events.append(("permissions", None))

        def route(self, pattern, handler):
            events.append(("route", pattern))

        def expose_function(self, name, callback):
            events.append(("expose", name))
            self.callback = callback

        def add_init_script(self, script):
            events.append(("init", script))

    class Browser:
        contexts = [Context()]

    class Chromium:
        def connect_over_cdp(self, _url, **_kwargs):
            events.append(("connect", None))
            return Browser()

    class Playwright:
        chromium = Chromium()

        def stop(self):
            events.append(("stop", None))

    class Manager:
        def start(self):
            return Playwright()

    monkeypatch.setattr("playwright.sync_api.sync_playwright", Manager)
    manual = egress.ManualEgress(
        9222, "https://portal.example/start", _policy(),
        on_paste=lambda: events.append(("paste", None)))
    assert events[0] == ("connect", None)
    assert events[1] == ("permissions", None)
    assert events[2] == ("route", "**/*")
    assert events[3][0] == "expose"
    assert events[4][0] == "init"
    assert events[5] == ("goto", "https://portal.example/start", "commit")
    manual.context.callback()
    assert events[-1] == ("paste", None)
    manual.pump()
    assert events[-1] == ("dispatch", egress.PUMP_MS)
    manual.close()


def test_manual_launch_validates_before_popen_and_uses_about_blank(monkeypatch):
    events = []

    class Proxy:
        url = "http://127.0.0.1:9999"
        policy = SimpleNamespace(
            validate_url=lambda url: events.append(("validate", url)))

        def close(self):
            events.append(("close", None))

    class Manual:
        def __init__(self, port, start_url, policy, *, process, on_paste=None):
            events.append(("attach", start_url))

        def close(self):
            pass

    process = mock.Mock()
    process.poll.return_value = None

    def popen(args, **_kwargs):
        events.append(("popen", args))
        return process

    monkeypatch.setattr(runner.egress, "EgressProxy", lambda: Proxy())
    monkeypatch.setattr(runner.egress, "ManualEgress", Manual)
    monkeypatch.setattr(runner.subprocess, "Popen", popen)
    _proc, _manual, _proxy = runner._launch_manual_browser(
        "chrome", ["chrome"], 9222, "https://portal.example/start")
    assert events[0] == ("validate", "https://portal.example/start")
    assert events[1][0] == "popen"
    assert events[2] == ("attach", "https://portal.example/start")
    args = events[1][1]
    assert args[-1] == "about:blank"
    assert args[-2] == "--"
    assert "https://portal.example/start" not in args
    assert "--proxy-bypass-list=<-loopback>" in args
