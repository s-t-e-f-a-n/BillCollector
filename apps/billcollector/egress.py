"""Default-deny browser egress with DNS pinning and manual-session coverage."""

import ipaddress
import select
import socket
import socketserver
import threading
import time
import weakref
from urllib.parse import urlsplit

from . import recipe_safety

ALLOW_PRIVATE_EGRESS = False
PUMP_MS = 500  # event time per tick of a manual session's waiting loop
_ACTIVE_PROXIES = weakref.WeakSet()
_ACTIVE_LOCK = threading.Lock()


class EgressDenied(ValueError):
    pass


class EgressPolicy:
    def __init__(self, *, allow_insecure_http=None, allow_private=None, resolver=None):
        if allow_insecure_http is None:
            allow_insecure_http = recipe_safety._env_enabled(
                recipe_safety.ALLOW_INSECURE_HTTP_ENV)
        if allow_private is None:
            allow_private = ALLOW_PRIVATE_EGRESS
        self.allow_insecure_http = bool(allow_insecure_http)
        self.allow_private = bool(allow_private)
        self.resolver = resolver or socket.getaddrinfo

    def resolve(self, url):
        try:
            _parsed, scheme, host, port = recipe_safety._http_url(
                url, "browser egress")
        except ValueError as exc:
            raise EgressDenied("invalid browser destination") from exc
        if scheme == "http" and not self.allow_insecure_http:
            raise EgressDenied("browser egress requires HTTPS")
        local_name = (host in recipe_safety._LOCAL_HOSTNAMES
                      or any(host.endswith(f".{name}")
                             for name in recipe_safety._LOCAL_HOSTNAMES))
        if local_name and not self.allow_private:
            raise EgressDenied("local browser destination is forbidden")
        try:
            answers = self.resolver(host, port, type=socket.SOCK_STREAM)
        except (OSError, ValueError) as exc:
            raise EgressDenied("browser destination does not resolve") from exc
        addresses = []
        for answer in answers or ():
            try:
                address = ipaddress.ip_address(answer[4][0])
            except (ValueError, IndexError, TypeError) as exc:
                raise EgressDenied("invalid browser address") from exc
            forbidden = (address.is_unspecified or address.is_multicast
                         or address.is_reserved
                         or (not self.allow_private and not address.is_global))
            if forbidden:
                raise EgressDenied("non-public browser address is forbidden")
            addresses.append(address)
        if not addresses:
            raise EgressDenied("browser destination does not resolve")
        return host, port, addresses[0].compressed

    def validate_url(self, url):
        self.resolve(url)


def chrome_proxy_args(proxy):
    return [f"--proxy-server={proxy.url}", "--proxy-bypass-list=<-loopback>"]


def install_context_egress(context, policy):
    def check(route):
        try:
            policy.validate_url(route.request.url)
        except (EgressDenied, OSError, ValueError):
            route.abort()
        else:
            route.continue_()
    context.route("**/*", check)


def _read_head(sock):
    data = b""
    while b"\r\n\r\n" not in data:
        chunk = sock.recv(4096)
        if not chunk:
            raise EgressDenied("incomplete proxy request")
        data += chunk
        if len(data) > 65536:
            raise EgressDenied("oversized proxy request")
    head, rest = data.split(b"\r\n\r\n", 1)
    lines = head.decode("iso-8859-1").split("\r\n")
    method, target, _version = lines[0].split(" ", 2)
    headers = []
    for line in lines[1:]:
        name, value = line.split(":", 1)
        headers.append((name.strip(), value.strip()))
    return method, target, headers, rest


def _connect(policy, url):
    host, port, address = policy.resolve(url)
    return socket.create_connection((address, port), timeout=20), host, port


def _relay(downstream, upstream, initial=b""):
    if initial:
        upstream.sendall(initial)
    sockets = (downstream, upstream)
    try:
        while True:
            readable, _writable, _exceptional = select.select(sockets, (), (), 300)
            if not readable:
                return
            for source in readable:
                data = source.recv(65536)
                if not data:
                    return
                destination = upstream if source is downstream else downstream
                destination.sendall(data)
    finally:
        for sock in sockets:
            try:
                sock.close()
            except OSError:
                pass


def _forbidden_response(downstream):
    try:
        downstream.sendall(
            b"HTTP/1.1 403 Forbidden\r\nConnection: close\r\n"
            b"Content-Length: 0\r\n\r\n")
    except OSError:
        pass


def _handle_client(downstream, policy):
    downstream.settimeout(20)
    established = False
    upstream = None
    try:
        method, target, headers, rest = _read_head(downstream)
        header_map = {name.lower(): value for name, value in headers}
        if method.upper() == "CONNECT":
            upstream, _host, _port = _connect(policy, f"https://{target}")
            downstream.sendall(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            established = True
            _relay(downstream, upstream, rest)
            return
        host_header = header_map.get("host")
        if not host_header:
            raise EgressDenied("missing HTTP Host header")
        url = target if "://" in target else f"http://{host_header}{target}"
        parsed = urlsplit(url)
        if parsed.scheme != "http":
            raise EgressDenied("plain HTTP proxy requires an http URL")
        upstream, _host, _port = _connect(policy, url)
        path = parsed.path or "/"
        if parsed.query:
            path += f"?{parsed.query}"
        outgoing = [f"{method} {path} HTTP/1.1\r\n".encode("iso-8859-1")]
        for name, value in headers:
            lower = name.lower()
            if lower in {"connection", "proxy-connection", "proxy-authorization"}:
                continue
            outgoing.append(f"{name}: {value}\r\n".encode("iso-8859-1"))
        outgoing.append(b"Connection: close\r\n\r\n")
        upstream.sendall(b"".join(outgoing) + rest)
        established = True
        _relay(downstream, upstream)
    except (EgressDenied, OSError, ValueError):
        if not established:
            _forbidden_response(downstream)
        if upstream is not None:
            try:
                upstream.close()
            except OSError:
                pass
        try:
            downstream.close()
        except OSError:
            pass


class _ThreadingProxyServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    daemon_threads = True
    allow_reuse_address = True


class _Handler(socketserver.BaseRequestHandler):
    def handle(self):
        _handle_client(self.request, self.server.policy)


class EgressProxy:
    def __init__(self, policy=None):
        self.policy = policy or EgressPolicy()
        self.server = _ThreadingProxyServer(("127.0.0.1", 0), _Handler)
        self.server.policy = self.policy
        self.thread = threading.Thread(
            target=self.server.serve_forever,
            name="bc-egress-proxy", daemon=True)
        self.thread.start()
        self._closed = False
        with _ACTIVE_LOCK:
            _ACTIVE_PROXIES.add(self)

    @property
    def url(self):
        return f"http://127.0.0.1:{self.server.server_address[1]}"

    def close(self):
        if self._closed:
            return
        self._closed = True
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        with _ACTIVE_LOCK:
            _ACTIVE_PROXIES.discard(self)

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()


def close_all_proxies():
    with _ACTIVE_LOCK:
        proxies = list(_ACTIVE_PROXIES)
    for proxy in proxies:
        proxy.close()


class ManualEgress:
    """Keep a CDP route barrier attached for the whole manual session."""

    def __init__(self, cdp_port, start_url, policy, *, process=None, attempts=50,
                 on_paste=None):
        from playwright.sync_api import sync_playwright

        self._pw = sync_playwright().start()
        try:
            browser = None
            for attempt in range(attempts):
                if process is not None and process.poll() is not None:
                    raise RuntimeError("manual browser exited before CDP attach")
                try:
                    browser = self._pw.chromium.connect_over_cdp(
                        f"http://127.0.0.1:{int(cdp_port)}", no_defaults=True)
                    break
                except Exception:
                    if attempt + 1 >= attempts:
                        raise
                    time.sleep(0.1)
            self.context = browser.contexts[0]
            self.context.clear_permissions()
            install_context_egress(self.context, policy)
            if on_paste is not None:
                self.context.expose_function("__bcClearClipboardOnPaste", on_paste)
                self.context.add_init_script(
                    "document.addEventListener('paste', () => { "
                    "window.__bcClearClipboardOnPaste(); }, true);")
            if start_url:
                policy.validate_url(start_url)
                page = self.context.pages[0] if self.context.pages else self.context.new_page()
                page.goto(start_url, wait_until="commit")
        except Exception:
            self._pw.stop()
            raise

    @property
    def playwright(self):
        """The session's Playwright instance: the sync API allows only one
        per thread, so the trace capture attaches through this one."""
        return self._pw

    def pump(self):
        """Process pending CDP events, including the paste-only clear hook.

        Every request of the session waits for the route barrier, whose
        handler runs only while a Playwright call dispatches events. Reading
        a cached property such as ``page.url`` does not dispatch any."""
        for page in self.context.pages:
            try:
                page.wait_for_timeout(PUMP_MS)
                return
            except Exception:
                continue  # closed meanwhile: use another page

    def close(self):
        self._pw.stop()
