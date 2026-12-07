"""OAuth sign-in for HTTP MCP servers that need it (Granola, and others like it).

    servers:
      granola: {url: https://mcp.granola.ai/mcp, auth: oauth}

The server is signed in to once, from Settings → Connections: Gabe
registers itself with the server's authorization server, opens the browser, and catches
the redirect on a loopback port. Tokens and the client registration are kept in one
file per server under the data dir (owner-only). In the background, tokens are
refreshed as needed; when they can't be, the server shows as needing sign-in rather
than opening a browser on its own.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
import webbrowser
from pathlib import Path
from typing import Any, Awaitable, Callable
from urllib.parse import parse_qs, urlparse

log = logging.getLogger("gabe.mcp")

SIGN_IN_TIMEOUT = 300.0
NEEDS_SIGN_IN = "needs sign-in"


class NeedsSignIn(Exception):
    def __str__(self) -> str:
        return NEEDS_SIGN_IN


def store_path(oauth_dir: Path, server: str) -> Path:
    return Path(oauth_dir) / f"{server}.json"


def signed_in(path: Path) -> bool:
    try:
        return bool(json.loads(Path(path).read_text()).get("tokens"))
    except (OSError, ValueError):
        return False


def sign_out(path: Path) -> None:
    Path(path).unlink(missing_ok=True)


class FileTokenStorage:
    """Tokens, their expiry and the client registration, in one owner-only JSON file."""

    def __init__(self, path: Path):
        self.path = Path(path)

    def _load(self) -> dict[str, Any]:
        try:
            return json.loads(self.path.read_text())
        except (OSError, ValueError):
            return {}

    def _save(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(data, f)
        os.replace(tmp, self.path)

    def expires_at(self) -> float | None:
        return self._load().get("expires_at")

    def redirect_uri(self) -> str | None:
        uris = (self._load().get("client_info") or {}).get("redirect_uris") or []
        return uris[0] if uris else None

    async def get_tokens(self):
        from mcp.shared.auth import OAuthToken

        raw = self._load().get("tokens")
        return OAuthToken.model_validate(raw) if raw else None

    async def set_tokens(self, tokens) -> None:
        data = self._load()
        data["tokens"] = tokens.model_dump(mode="json", exclude_none=True)
        data["expires_at"] = time.time() + tokens.expires_in if tokens.expires_in else None
        self._save(data)

    async def get_client_info(self):
        from mcp.shared.auth import OAuthClientInformationFull

        raw = self._load().get("client_info")
        return OAuthClientInformationFull.model_validate(raw) if raw else None

    async def set_client_info(self, client_info) -> None:
        data = self._load()
        data["client_info"] = client_info.model_dump(mode="json", exclude_none=True)
        self._save(data)


def _metadata(redirect_uri: str):
    from mcp.shared.auth import OAuthClientMetadata

    return OAuthClientMetadata(
        client_name="Gabe",
        redirect_uris=[redirect_uri],
        grant_types=["authorization_code", "refresh_token"],
        response_types=["code"],
        token_endpoint_auth_method="none",
    )


def provider(url: str, path: Path,
             redirect_uri: str | None = None,
             redirect_handler: Callable[[str], Awaitable[None]] | None = None,
             callback_handler: Callable[[], Awaitable[Any]] | None = None):
    """An httpx auth for `url`. Without handlers it never opens a browser: a server that
    wants a fresh sign-in raises NeedsSignIn."""
    from mcp.client.auth import OAuthClientProvider

    storage = FileTokenStorage(path)

    async def no_browser(_url: str) -> None:
        raise NeedsSignIn()

    async def no_callback():
        raise NeedsSignIn()

    class _Provider(OAuthClientProvider):
        async def _initialize(self) -> None:
            await super()._initialize()
            # The SDK forgets when a stored token expires; without this an expired token is
            # sent, refused, and the flow falls through to a full sign-in instead of a refresh.
            self.context.token_expiry_time = storage.expires_at()

    return _Provider(
        server_url=url,
        client_metadata=_metadata(redirect_uri or storage.redirect_uri() or "http://127.0.0.1/callback"),
        storage=storage,
        redirect_handler=redirect_handler or no_browser,
        callback_handler=callback_handler or no_callback,
    )


_PAGE = ("<!doctype html><meta charset=utf-8><title>Gabe</title>"
         "<body style='font:16px system-ui;padding:3em;text-align:center'>{}</body>")


async def _loopback() -> tuple[asyncio.AbstractServer, int, asyncio.Future]:
    """A one-shot HTTP listener on 127.0.0.1 that resolves with the redirect's query."""
    got: asyncio.Future = asyncio.get_running_loop().create_future()

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            line = (await reader.readline()).decode("latin-1")
            while (await reader.readline()) not in (b"\r\n", b"\n", b""):
                pass
            target = line.split(" ")[1] if len(line.split(" ")) > 1 else "/"
            parsed = urlparse(target)
            query = {k: v[0] for k, v in parse_qs(parsed.query).items()}
            if parsed.path != "/callback" or not ({"code", "error"} & query.keys()):
                writer.write(b"HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                return
            ok = "code" in query
            body = _PAGE.format("Signed in. You can close this tab." if ok else
                                "Sign-in didn't finish. You can close this tab.").encode()
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/html; charset=utf-8\r\n"
                         + f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode() + body)
            if not got.done():
                got.set_result(query)
        finally:
            try:
                await writer.drain()
            finally:
                writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    return server, port, got


async def sign_in(url: str, path: Path, open_browser: Callable[[str], Any] = webbrowser.open,
                  timeout: float = SIGN_IN_TIMEOUT) -> list[str]:
    """Run the browser sign-in for `url`, keep the tokens in `path`, return the server's tool names."""
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from mcp.shared._httpx_utils import create_mcp_http_client
    from mcp.shared.auth import AuthorizationCodeResult

    listener, port, got = await _loopback()
    redirect_uri = f"http://127.0.0.1:{port}/callback"
    sign_out(path)  # a new loopback port needs a new registration; old tokens go with it

    async def redirect(auth_url: str) -> None:
        open_browser(auth_url)

    async def callback():
        query = await asyncio.wait_for(got, timeout)
        if "error" in query:
            raise RuntimeError(query.get("error_description") or query["error"])
        return AuthorizationCodeResult(code=query["code"], state=query.get("state"), iss=query.get("iss"))

    auth = provider(url, path, redirect_uri, redirect, callback)
    try:
        async with create_mcp_http_client(auth=auth) as http:
            async with streamable_http_client(url, http_client=http) as streams:
                async with ClientSession(streams[0], streams[1]) as session:
                    await session.initialize()
                    tools = await session.list_tools()
                    return sorted(t.name for t in tools.tools)
    finally:
        listener.close()
