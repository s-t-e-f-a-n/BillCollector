"""Host and Origin/Referer middleware for the daemon UI."""

import ipaddress
import os
from urllib.parse import urlsplit

from starlette.datastructures import Headers
from starlette.responses import PlainTextResponse
from starlette.types import ASGIApp, Receive, Scope, Send
from starlette.websockets import WebSocket


def ui_allowed_hosts() -> list[str]:
    """Return exact Host-header names; wildcards and URL parts are invalid."""
    hosts = {"127.0.0.1", "localhost", "::1"}
    bind = os.environ.get("BC_UI_HOST", "127.0.0.1").strip()
    if bind and bind not in {"0.0.0.0", "::"}:
        hosts.add(bind)
    for raw in os.environ.get("BC_UI_ALLOWED_HOSTS", "").split(","):
        item = raw.strip()
        if not item:
            continue
        try:
            hosts.add(ipaddress.ip_address(item).compressed)
            continue
        except ValueError:
            pass
        try:
            parsed = urlsplit(f"//{item}")
            host = parsed.hostname
            _port = parsed.port
        except ValueError:
            raise ValueError("invalid BC_UI_ALLOWED_HOSTS entry") from None
        if (not host or parsed.path or parsed.query or parsed.fragment
                or parsed.username is not None or "*" in item
                or any(character.isspace() for character in item)):
            raise ValueError("invalid BC_UI_ALLOWED_HOSTS entry")
        try:
            host = host.encode("idna").decode("ascii").lower().rstrip(".")
        except UnicodeError:
            raise ValueError("invalid BC_UI_ALLOWED_HOSTS entry") from None
        if (not host or any(not label or label.startswith("-")
                            or label.endswith("-") for label in host.split("."))):
            raise ValueError("invalid BC_UI_ALLOWED_HOSTS entry")
        hosts.add(host)
    return sorted(hosts)


def _origin_tuple(scheme: str, authority: str):
    try:
        parsed = urlsplit(f"{scheme.lower()}://{authority}")
        host = parsed.hostname
        port = parsed.port
    except ValueError:
        return None
    if not host or parsed.username is not None or parsed.password is not None:
        return None
    scheme = scheme.lower()
    if scheme not in {"http", "https"}:
        return None
    return (scheme, host.rstrip(".").lower(),
            port or (443 if scheme == "https" else 80))


def _configured_origins() -> set[tuple]:
    origins = set()
    for raw in os.environ.get("BC_UI_ALLOWED_ORIGINS", "").split(","):
        value = raw.strip()
        if not value:
            continue
        parsed = urlsplit(value)
        if (parsed.scheme not in {"http", "https"} or not parsed.hostname
                or parsed.path not in {"", "/"} or parsed.query
                or parsed.fragment or parsed.username is not None
                or parsed.password is not None):
            raise ValueError("invalid BC_UI_ALLOWED_ORIGINS entry")
        origin = _origin_tuple(parsed.scheme, parsed.netloc)
        if origin is None:
            raise ValueError("invalid BC_UI_ALLOWED_ORIGINS entry")
        origins.add(origin)
    return origins


def _origin_allowed(scope: Scope) -> bool:
    headers = Headers(scope=scope)
    origin = headers.get("origin")
    referer = headers.get("referer")
    if scope["type"] == "websocket" and not origin:
        return False
    scheme = scope.get("scheme", "http")
    if scheme == "ws":
        scheme = "http"
    elif scheme == "wss":
        scheme = "https"
    expected = _origin_tuple(scheme, headers.get("host", ""))
    allowed = _configured_origins()
    for value, is_origin in ((origin, True), (referer, False)):
        if not value:
            continue
        parsed = urlsplit(value)
        if (parsed.scheme not in {"http", "https"} or not parsed.hostname
                or parsed.fragment or parsed.username is not None
                or parsed.password is not None
                or (is_origin and (parsed.path not in {"", "/"}
                                   or parsed.query))):
            return False
        candidate = _origin_tuple(parsed.scheme, parsed.netloc)
        if candidate is None or (candidate != expected and candidate not in allowed):
            return False
    return True


class OriginMiddleware:
    """Reject cross-origin browser requests and origin-less WebSockets."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in {"http", "websocket"}:
            await self.app(scope, receive, send)
            return
        try:
            allowed = _origin_allowed(scope)
        except ValueError:
            allowed = False
        if allowed:
            await self.app(scope, receive, send)
            return
        if scope["type"] == "websocket":
            await WebSocket(scope, receive, send).close(code=1008)
        else:
            await PlainTextResponse("Forbidden origin", status_code=403)(
                scope, receive, send)
