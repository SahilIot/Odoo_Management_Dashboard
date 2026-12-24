# HTTP protections: Host allow-list, request body limit and security headers (plain ASGI middleware).
from __future__ import annotations
import re

MAX_BODY_BYTES = 16 * 1024
# Names this computer is reached by. Read on every request, so the test suite can add its own test client name.
ALLOWED_HOSTS: frozenset[str] = frozenset({"localhost", "127.0.0.1", "::1"})
_HOST = re.compile(r"(?:\[(?P<v6>[0-9a-fA-F:]+)\]|(?P<name>[A-Za-z0-9.\-]+))(?::(?P<port>[0-9]{1,5}))?")

SECURITY_HEADERS: tuple[tuple[bytes, bytes], ...] = (
    (b"cache-control", b"no-store"),
    (b"x-content-type-options", b"nosniff"),
    (b"x-frame-options", b"DENY"),
    (b"referrer-policy", b"no-referrer"),
)
_CSP = b"default-src 'none'; frame-ancestors 'none'"
_DOCS_CSP = b"frame-ancestors 'none'"                 # the documentation pages load their own scripts and styles
DOCS_PATHS = frozenset({"/docs", "/docs/oauth2-redirect", "/redoc"})

def host_name(value: str) -> str | None:
    match = _HOST.fullmatch(value)
    if match is None or int(match["port"] or 0) > 65535:
        return None
    return (match["v6"] or match["name"]).lower()

async def _refuse(send, status: int, detail: str) -> None:
    body = b'{"detail":"' + detail.encode("ascii") + b'"}'
    await send({"type": "http.response.start", "status": status, "headers": [
        (b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()), (b"connection", b"close")]})
    await send({"type": "http.response.body", "body": body})

class SecurityHeadersMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        policy = _DOCS_CSP if scope.get("path") in DOCS_PATHS else _CSP
        fixed = [*SECURITY_HEADERS, (b"content-security-policy", policy)]
        names = {name for name, _ in fixed}

        async def send_with_headers(message):
            if message.get("type") == "http.response.start":
                kept = [(k, v) for k, v in message.get("headers", ()) if k.lower() not in names]
                message = {**message, "headers": kept + fixed}
            await send(message)

        await self.app(scope, receive, send_with_headers)

class HostAllowListMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") == "lifespan":
            await self.app(scope, receive, send)
            return
        hosts = [v for k, v in scope.get("headers", ()) if k.lower() == b"host"]
        if len(hosts) != 1 or host_name(hosts[0].decode("latin-1")) not in ALLOWED_HOSTS:
            if scope.get("type") == "websocket":
                await send({"type": "websocket.close", "code": 1008})
                return
            await _refuse(send, 400, "Invalid host header")
            return
        await self.app(scope, receive, send)

class BodyLimitMiddleware:
    def __init__(self, app, max_bytes: int = MAX_BODY_BYTES):
        self.app, self.max_bytes = app, max_bytes

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        for name, value in scope.get("headers", ()):
            if name.lower() == b"content-length" and value.isdigit() and int(value) > self.max_bytes:
                await _refuse(send, 413, "Request body too large")
                return
        body = bytearray()
        while True:
            message = await receive()
            if message["type"] != "http.request":              # the client went away: nothing to answer
                return
            body += message.get("body", b"")
            if len(body) > self.max_bytes:
                await _refuse(send, 413, "Request body too large")
                return
            if not message.get("more_body", False):
                break
        delivered = False

        async def replay():
            nonlocal delivered
            if delivered:
                return await receive()
            delivered = True
            return {"type": "http.request", "body": bytes(body), "more_body": False}

        await self.app(scope, replay, send)