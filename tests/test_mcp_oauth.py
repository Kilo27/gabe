"""OAuth sign-in for HTTP MCP servers (Granola): storage, the loopback redirect, and status."""

import asyncio
import time
import urllib.request

import pytest

pytest.importorskip("mcp")

from mcp.shared.auth import OAuthToken  # noqa: E402

from gabe.app import base_registry  # noqa: E402
from gabe.integrations import mcp as m  # noqa: E402
from gabe.integrations import mcp_oauth as o  # noqa: E402
from tests.test_mcp import fresh_manager, make_config  # noqa: E402,F401

GRANOLA = "        granola: {url: 'http://127.0.0.1:9/mcp', auth: oauth, risk: read}"


def test_storage_keeps_tokens_expiry_and_registration(tmp_path):
    path = tmp_path / "s.json"
    store = o.FileTokenStorage(path)
    assert not o.signed_in(path)
    asyncio.run(store.set_tokens(OAuthToken(access_token="a", refresh_token="r", expires_in=60)))
    assert o.signed_in(path)
    assert (path.stat().st_mode & 0o777) == 0o600
    assert abs(store.expires_at() - (time.time() + 60)) < 5
    tokens = asyncio.run(store.get_tokens())
    assert tokens.access_token == "a" and tokens.refresh_token == "r"
    o.sign_out(path)
    assert not o.signed_in(path)


def test_provider_restores_expiry_so_an_old_token_is_refreshed(tmp_path):
    path = tmp_path / "s.json"
    store = o.FileTokenStorage(path)
    asyncio.run(store.set_tokens(OAuthToken(access_token="a", refresh_token="r", expires_in=1)))
    data = store._load()
    data["expires_at"] = time.time() - 10
    store._save(data)
    auth = o.provider("https://example.com/mcp", path)
    asyncio.run(auth._initialize())
    assert not auth.context.is_token_valid()


def test_loopback_catches_the_redirect():
    async def go():
        server, port, got = await o._loopback()
        try:
            def fetch(path):
                with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}") as r:
                    return r.status, r.read().decode()

            loop = asyncio.get_running_loop()
            try:
                await loop.run_in_executor(None, fetch, "/favicon.ico")
            except urllib.error.HTTPError as e:
                assert e.code == 404
            assert not got.done()
            status, body = await loop.run_in_executor(None, fetch, "/callback?code=c1&state=s1")
            assert status == 200 and "Signed in" in body
            return await asyncio.wait_for(got, 2)
        finally:
            server.close()

    assert asyncio.run(go()) == {"code": "c1", "state": "s1"}


def test_server_without_sign_in_shows_as_needing_it(tmp_path):
    reg = base_registry(make_config(tmp_path, GRANOLA))
    assert not [t for t in reg.tools() if t.integration == "granola"]
    assert m.status()["granola"]["state"] == "sign_in"
    assert m.status()["granola"]["error"] == o.NEEDS_SIGN_IN


def test_connect_granola_adds_it_and_sign_out_removes_tokens(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from gabe.web.server import create_app

    cfg_path = tmp_path / "gabe.yaml"
    cfg_path.write_text("company: {name: TestCo, timezone: UTC}\ndata_dir: data\n"
                        "integrations: [core]\nteam_file: team.yaml\n")
    (tmp_path / "team.yaml").write_text("members: []\n")
    seen = {}

    async def fake_sign_in(url, path):
        seen["url"] = url
        await o.FileTokenStorage(path).set_tokens(OAuthToken(access_token="a"))
        return ["list_meetings"]

    monkeypatch.setattr(o, "sign_in", fake_sign_in)
    reconnected = []  # no network: the real server is never contacted
    monkeypatch.setattr(m.Manager, "sync", lambda self, wanted, *a, **k: seen.setdefault("wanted", wanted))
    monkeypatch.setattr(m.Manager, "reconnect", lambda self, name, *a, **k: reconnected.append(name))
    client = TestClient(create_app(cfg_path))
    assert client.post("/api/settings/mcp/granola/sign-in").status_code == 200
    for _ in range(50):
        job = client.get("/api/jobs/mcp-granola").json()
        if job["status"] != "running":
            break
        time.sleep(0.1)
    assert job["status"] == "done", job
    assert seen["url"] == "https://mcp.granola.ai/mcp" and reconnected == ["granola"]
    assert seen["wanted"]["granola"]["oauth_store"].endswith("granola.json")
    text = cfg_path.read_text()
    assert "mcp.granola.ai" in text and "oauth" in text and "trust_annotations: true" in text and "sign_out" in text
    store = tmp_path / "data" / "mcp" / "oauth" / "granola.json"
    assert o.signed_in(store)
    entry = next(i for i in client.get("/api/settings").json()["integrations"] if i["name"] == "mcp")
    assert entry["servers"][0]["name"] == "granola" and entry["servers"][0]["oauth"] is True
    assert client.post("/api/settings/mcp/granola/sign-out").json() == {"ok": True}
    assert not o.signed_in(store)
    assert client.post("/api/settings/mcp/other/sign-in").status_code == 400
