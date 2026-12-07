import io
import json
import zipfile

from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

import gabe.updater as upd
from gabe.updater import UpdateError, Updater, UpdateSettings

OLD, NEW = "a" * 40, "b" * 40


def commit(sha, msg):
    return {"sha": sha, "commit": {"message": msg + "\n\nbody", "committer": {"date": "2026-11-26T10:00:00Z"}}}


def github(routes, seen=None):
    def handler(req: httpx.Request):
        if seen is not None:
            seen.append(req)
        for prefix, body in routes.items():
            if req.url.path.startswith(prefix):
                if isinstance(body, int):
                    return httpx.Response(body, json={"message": "nope"})
                if isinstance(body, bytes):
                    return httpx.Response(200, content=body)
                return httpx.Response(200, json=body)
        return httpx.Response(404, json={"message": "Not Found"})
    return httpx.MockTransport(handler)


ZIP_SHA = "f" * 64  # replaced with the real sha256 where a download is installed
BUILD = {"sha": NEW, "version": "0.3.0", "tag": "v0.3.0", "message": "Add the thing", "date": "2026-11-26T10:00:00Z",
         "files": {"Gabe-mac.zip": ZIP_SHA, "Gabe.dmg": "e" * 64, "GabeSetup.exe": "d" * 64}}
ROUTES = {
    "/repos/o/r/commits/main": commit(NEW, "Add the thing"),
    "/o/r/releases/latest/download/build.json": BUILD,
    f"/repos/o/r/compare/{OLD}...{NEW}": {"ahead_by": 2, "behind_by": 0,
                                         "commits": [commit("c" * 40, "First"), commit(NEW, "Add the thing")]},
}


def sha256(data: bytes) -> str:
    import hashlib

    return hashlib.sha256(data).hexdigest()


@pytest.fixture
def make(tmp_path, monkeypatch):
    monkeypatch.setenv("GABE_GITHUB_TOKEN", "t" * 30)
    monkeypatch.setattr("gabe.desktop.get_secret", lambda name: None)  # not this computer's keychain
    notes = []

    def _make(kind="mac_app", routes=ROUTES, installed=OLD, auto=True, seen=None, channel="stable"):
        monkeypatch.setattr(upd, "installed_commit", lambda: installed)
        u = Updater(tmp_path / "updates", lambda: UpdateSettings(repo="o/r", auto=auto, channel=channel),
                    notify=lambda *a: notes.append(a), kind=kind, transport=github(routes, seen))
        u.notes = notes
        return u
    return _make


def test_check_finds_new_commits(make):
    seen = []
    st = make(seen=seen).check()
    assert st["state"] == "available" and st["behind"] == 2
    assert [c["message"] for c in st["commits"]] == ["Add the thing", "First"]  # newest first
    assert st["latest"]["sha"] == NEW and st["latest"]["version"] == "0.3.0"
    assert "_download" not in st and "sha256" not in st["latest"]
    # The release is read from github.com without the token; only the API call carries it.
    assert seen[0].url.host == "github.com" and "authorization" not in seen[0].headers
    assert seen[1].headers["authorization"] == "Bearer " + "t" * 30


def test_check_up_to_date(make):
    seen = []
    assert make(installed=NEW, seen=seen).check()["state"] == "current"
    assert [r.url.host for r in seen] == ["github.com"]  # nothing to compare: no API call


def test_installed_ahead_of_its_channel_is_not_an_update(make):
    routes = {**ROUTES, f"/repos/o/r/compare/{OLD}...{NEW}": {"ahead_by": 0, "behind_by": 3, "commits": []}}
    assert make(routes=routes).check()["state"] == "current"  # e.g. a beta copy switched to stable


def test_beta_channel_reads_the_beta_release(make):
    routes = {"/o/r/releases/download/beta/build.json": {**BUILD, "tag": "beta", "version": "0.3.0.4"},
              f"/repos/o/r/compare/{OLD}...{NEW}": ROUTES[f"/repos/o/r/compare/{OLD}...{NEW}"]}
    u = make(routes=routes, channel="beta")
    assert u.check()["latest"]["version"] == "0.3.0.4"
    assert u.status["_download"] == "https://github.com/o/r/releases/download/beta/Gabe-mac.zip"


def test_no_stable_release_yet(make):
    st = make(routes={}).check()
    assert st["state"] == "error" and st["error"] == "No stable release yet."


def test_release_without_a_build_for_this_computer(make):
    routes = {"/o/r/releases/latest/download/build.json": {**BUILD, "files": {"GabeSetup.exe": "d" * 64}}}
    st = make(routes=routes).check()
    assert st["state"] == "error" and "no build for this computer" in st["error"]


def test_unknown_build_offers_update_but_not_automatically(make):
    u = make(installed=None)
    st = u.check()
    assert st["state"] == "available" and st["behind"] is None and not u.status["known"]


def test_bad_token_is_a_plain_error(make):
    st = make(routes={**ROUTES, f"/repos/o/r/compare/{OLD}...{NEW}": 401}).check()
    assert st["state"] == "error" and "token" in st["error"]


def test_checks_without_a_token(make, monkeypatch):
    monkeypatch.setattr(upd, "github_token", lambda: None)
    seen = []
    u = make(kind="windows_app", seen=seen)
    assert u.check()["state"] == "available"
    assert not any("authorization" in r.headers for r in seen)
    assert u.status["_download"] == "https://github.com/o/r/releases/download/v0.3.0/GabeSetup.exe"


def test_windows_install_runs_the_installer_and_quits(make, monkeypatch, tmp_path):
    exe = b"MZ fake"
    routes = {**ROUTES, "/o/r/releases/latest/download/build.json": {**BUILD, "files": {"GabeSetup.exe": sha256(exe)}},
              "/o/r/releases/download/v0.3.0/GabeSetup.exe": exe}
    u = make(kind="windows_app", routes=routes)
    spawned, quit = [], []
    u.quit_app = lambda: quit.append(1)
    monkeypatch.setattr(upd, "app_bundle", lambda: tmp_path / "Gabe")
    monkeypatch.setattr(u, "_spawn", lambda argv: spawned.append(argv))
    monkeypatch.setattr(upd.threading, "Timer", lambda t, fn: type("T", (), {"start": lambda self: fn()})())
    st = u.install()
    assert st["state"] == "installing" and quit == [1]
    assert (u.dir / "GabeSetup.exe").read_bytes() == exe
    script = (u.dir / "update.ps1").read_text()
    assert "/VERYSILENT" in script and str(tmp_path / "Gabe" / "Gabe.exe") in script
    assert spawned[0][0] == "powershell.exe"
    assert json.loads(u.attempt_file.read_text())["sha"] == NEW


def test_a_download_that_doesnt_match_is_not_installed(make, monkeypatch, tmp_path):
    routes = {**ROUTES, "/o/r/releases/download/v0.3.0/GabeSetup.exe": b"MZ tampered"}
    u = make(kind="windows_app", routes=routes)
    monkeypatch.setattr(upd, "app_bundle", lambda: tmp_path / "Gabe")
    monkeypatch.setattr(u, "_spawn", lambda argv: pytest.fail("installer ran"))
    with pytest.raises(UpdateError, match="didn't match"):
        u.install()
    assert not (u.dir / "GabeSetup.exe").exists() and u.status["state"] == "error"


def test_mac_install_swaps_in_the_download_and_quits(make, monkeypatch, tmp_path):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("Gabe.app/Contents/Info.plist", b"<plist/>")
    data = buf.getvalue()
    routes = {**ROUTES, "/o/r/releases/latest/download/build.json": {**BUILD, "files": {"Gabe-mac.zip": sha256(data)}},
              "/o/r/releases/download/v0.3.0/Gabe-mac.zip": data}
    app = tmp_path / "Apps" / "Gabe.app"
    app.parent.mkdir()
    monkeypatch.setattr(upd, "app_bundle", lambda: app)
    monkeypatch.setattr(upd.threading, "Timer", lambda t, fn: type("T", (), {"start": lambda self: fn()})())
    u = make(routes=routes)
    spawned, quit = [], []
    u.quit_app = lambda: quit.append(1)
    monkeypatch.setattr(u, "_spawn", lambda argv: spawned.append(argv))
    st = u.install()
    assert st["state"] == "installing" and quit == [1]
    assert (u.dir / "new" / "Gabe.app" / "Contents" / "Info.plist").exists()
    script = (u.dir / "update.sh").read_text()
    assert f"ditto '{u.dir / 'new' / 'Gabe.app'}' '{app}'" in script and f"open '{app}'" in script
    assert spawned == [["/bin/sh", str(u.dir / "update.sh")]]
    assert json.loads(u.attempt_file.read_text())["sha"] == NEW


def test_mac_script_only_takes_builds_from_the_same_team():
    script = upd.mac_script(pid=1, new=Path("/tmp/new/Gabe.app"), app=Path("/Applications/Gabe.app"),
                            result=Path("/tmp/result.json"))
    assert 'fail "signed by a different team"' in script
    assert "spctl --assess --type execute '/tmp/new/Gabe.app' || fail" in script
    # The checks come before the old app is moved aside.
    assert script.index("different team") < script.index("mv '/Applications/Gabe.app'")


def test_mac_install_in_a_folder_this_account_cant_change(make, monkeypatch, tmp_path):
    apps = tmp_path / "Apps"
    apps.mkdir()
    apps.chmod(0o555)
    monkeypatch.setattr(upd, "app_bundle", lambda: apps / "Gabe.app")
    u = make()
    try:
        with pytest.raises(UpdateError, match="can't change"):
            u.install()
    finally:
        apps.chmod(0o755)


def test_settle_reports_success_after_restart(make, monkeypatch):
    u = make(installed=NEW)
    u.attempt_file.write_text(json.dumps({"sha": NEW, "message": "Add the thing", "started": upd._now()}))
    u.settle()
    assert u.notes[-1] == ("done", "Gabe updated", "Add the thing")
    assert not u.attempt_file.exists()


def test_settle_reports_failed_build(make):
    u = make()
    u.attempt_file.write_text(json.dumps({"sha": NEW, "started": upd._now()}))
    (u.dir / "result.json").write_text('{"ok": false, "error": "build"}')
    u.status["state"] = "installing"
    u.settle()
    assert u.status["state"] == "error" and u.notes[-1][1] == "Gabe update failed"


def test_auto_install_waits_until_idle(make, monkeypatch):
    u = make()
    installs = []
    monkeypatch.setattr(u, "install", lambda: installs.append(1))
    stop = upd.threading.Event()
    calls = []

    def idle():
        calls.append(1)
        stop.set()  # one round is enough
        return False

    u.run_forever(idle, stop, first_delay=0)
    assert calls and not installs
    assert u.notes == []  # auto is on: no "update available" nag, it installs once idle


def test_api_endpoints(config_file, monkeypatch, tmp_path):
    from gabe.web.server import create_app

    monkeypatch.setenv("GABE_GITHUB_TOKEN", "t" * 30)
    monkeypatch.setattr(upd, "installed_commit", lambda: NEW)
    config_file.write_text(config_file.read_text() + "\nupdates: {repo: o/r}\n")
    app = create_app(config_file, run_schedules=False, run_slack=False)
    app.state.updater.kind = "mac_app"
    app.state.updater._transport = github({**ROUTES, "/o/r/releases/download/beta/build.json": {**BUILD, "tag": "beta"}})
    c = TestClient(app)
    st = c.post("/api/updates/check").json()
    assert st["state"] == "current" and st["channel"] == "stable" and st["installed"]["version"]
    assert c.put("/api/updates/settings", json={"auto": False}).json()["auto"] is False
    assert "auto: false" in config_file.read_text()
    st = c.put("/api/updates/settings", json={"channel": "beta"}).json()
    assert st["channel"] == "beta" and st["state"] == "current"  # checked again on the new channel
    assert "channel: beta" in config_file.read_text()
    assert c.put("/api/updates/settings", json={"channel": "nightly"}).status_code == 400
