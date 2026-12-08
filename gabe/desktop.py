"""Gabe as a desktop app (macOS and Windows).

Runs the web API on a random local port, locked to this window by a per-launch token,
inside a native window (WKWebView on macOS, WebView2 on Windows). Settings and data live
in the user's app-data folder, not next to the code:

    macOS:   ~/Library/Application Support/Gabe/{config,data}
    Windows: %APPDATA%\\Gabe\\{config,data}
    (override with GABE_HOME)

The daily brief is written on schedule while the app is open.
"""

from __future__ import annotations

import json
import logging
import os
import secrets
import shutil
import socket
import sys
import threading
import time
from pathlib import Path

APP_NAME = "Gabe"
KEYRING_SERVICE = "Gabe"
API_KEY_NAMES = ("ANTHROPIC_API_KEY", "SLACK_BOT_TOKEN", "SLACK_APP_TOKEN", "SLACK_ASSISTANT_BOT_TOKEN",
                 "SLACK_ASSISTANT_APP_TOKEN", "SLACK_USER_TOKEN")

log = logging.getLogger("gabe.desktop")


def app_home() -> Path:
    if os.environ.get("GABE_HOME"):
        return Path(os.environ["GABE_HOME"]).expanduser()
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / APP_NAME
    if sys.platform == "win32":
        return Path(os.environ.get("APPDATA", Path.home())) / APP_NAME
    return Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "gabe"


def bundled(*parts: str) -> Path:
    """A file shipped with the app (inside the PyInstaller bundle, or the source tree)."""
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    return base.joinpath(*parts)


def use_bundled_certs() -> None:
    """Point OpenSSL at certifi's CA bundle in the packaged app.

    The bundled OpenSSL looks for CA certificates at the build machine's path
    (/Library/Frameworks/Python.framework/...), which doesn't exist on users' Macs, so
    anything using the stdlib's default context (urllib in slack_sdk, its Socket Mode
    websocket) fails with CERTIFICATE_VERIFY_FAILED. httpx already uses certifi.
    """
    if not getattr(sys, "frozen", False) or os.environ.get("SSL_CERT_FILE"):
        return
    try:
        import certifi
    except ImportError:
        return
    path = certifi.where()
    if os.path.isfile(path):
        os.environ["SSL_CERT_FILE"] = path


def ensure_config(home: Path) -> Path:
    """First launch: copy the starter config and playbooks into the app-data folder."""
    cfg_dir = home / "config"
    cfg = cfg_dir / "gabe.yaml"
    (home / "data").mkdir(parents=True, exist_ok=True)
    if not cfg.exists():
        cfg_dir.mkdir(parents=True, exist_ok=True)
        from datetime import date

        from gabe.briefing import FIRST_RUN

        (home / "data" / FIRST_RUN).write_text(date.today().isoformat())  # no "missed" brief on day one
        shutil.copy(bundled("gabe", "defaults", "gabe.yaml"), cfg)
        shutil.copy(bundled("gabe", "defaults", "team.yaml"), cfg_dir / "team.yaml")
        books = bundled("config", "playbooks")
        if books.is_dir():
            shutil.copytree(books, cfg_dir / "playbooks", dirs_exist_ok=True)
    else:
        _upgrade_starter_team(cfg)
    try:
        from gabe.claude_code import ensure_guide

        ensure_guide(cfg)  # how to change this installation, for Claude Code
    except Exception as e:
        log.warning("couldn't write the Claude Code guide: %s", e)
    return cfg


def check_main() -> int:
    """`Gabe check` from the packaged app: check the app's config folder."""
    from gabe.check import check_config

    use_bundled_certs()
    report = check_config(ensure_config(app_home()))
    print(report.text())
    return 0 if report.ok else 1


def _upgrade_starter_team(cfg: Path) -> None:
    """Configs created by the first app build list two specialists under `delegates:`. If they
    are still exactly the starter ones, move to the starter team file (org chart, notes keeper)."""
    import yaml

    raw = yaml.safe_load(cfg.read_text()) or {}
    starter = yaml.safe_load(bundled("gabe", "defaults", "gabe_v0_delegates.yaml").read_text())
    if raw.get("team_file") or raw.get("delegates") != starter:
        return
    team = cfg.parent / "team.yaml"
    if not team.exists():
        shutil.copy(bundled("gabe", "defaults", "team.yaml"), team)
    raw.pop("delegates")
    raw["team_file"] = "team.yaml"
    raw.setdefault("assistant", {}).setdefault("own_tools", ["get_current_time", "recall"])
    shutil.copy(cfg, cfg.with_name(cfg.name + ".bak"))
    cfg.write_text(yaml.safe_dump(raw, sort_keys=False, allow_unicode=True))
    log.info("moved the starter specialists to %s", team)


# -- API key in the OS keychain (macOS Keychain / Windows Credential Manager) -----

def get_secret(name: str) -> str | None:
    try:
        import keyring

        return keyring.get_password(KEYRING_SERVICE, name)
    except Exception:  # no keychain available: fall back to the environment only
        return None


def set_secret(name: str, value: str | None) -> None:
    import keyring

    if value:
        keyring.set_password(KEYRING_SERVICE, name, value)
        os.environ[name] = value
    else:
        try:
            keyring.delete_password(KEYRING_SERVICE, name)
        except Exception:
            pass
        os.environ.pop(name, None)


def load_secrets(extra: tuple[str, ...] | list[str] = ()) -> None:
    """`extra`: other keys to load, e.g. each provider's ${NAME_API_KEY} (gabe/providers)."""
    for name in (*API_KEY_NAMES, *[n for n in extra if n not in API_KEY_NAMES]):
        if not os.environ.get(name):
            value = get_secret(name)
            if value:
                os.environ[name] = value


# -- Native bits the page can call (window.pywebview.api.*) ---------------------

class NativeApi:
    def __init__(self, config_path: Path) -> None:
        self._config_path = config_path
        self.window = None

    def save_text(self, filename: str, content: str) -> bool:
        """Show a Save dialog and write `content` there."""
        import webview

        target = self.window.create_file_dialog(webview.FileDialog.SAVE, save_filename=filename)
        if not target:
            return False
        path = target if isinstance(target, str) else target[0]
        Path(path).write_text(content)
        return True

    def open_logs(self) -> None:
        """Show the logs folder (to send someone when Gabe misbehaves)."""
        open_folder(app_home() / "data" / "logs")

    def open_url(self, url: str) -> None:
        if url.startswith(("https://", "http://")):
            import webbrowser

            webbrowser.open(url)


# -- Notifications: questions and approvals never wait silently ------------------

def describe_request(rec: dict) -> tuple[str, str]:
    """Title and body for a notification about something waiting for the person in charge."""
    who = rec.get("agent") or APP_NAME
    args = rec.get("args") or {}
    if rec.get("kind") == "question":
        return f"{who} has a question", str(args.get("question", ""))
    tool = rec.get("tool", "")
    if tool in ("send_email", "draft_email"):
        to = ", ".join(args.get("to") or [])
        body = f"Send an email to {to}: {args.get('subject', '')}"
    elif tool in ("create_event", "update_event"):
        guests = ", ".join(args.get("attendees") or [])
        what = "Book" if tool == "create_event" else "Change"
        body = f"{what} {args.get('title') or 'a meeting'}{' ' + args['start'] if args.get('start') else ''}" \
            + (f" with {guests}" if guests else "")
    elif tool == "cancel_event":
        body = "Cancel a meeting"
    elif tool == "respond_to_invite":
        body = f"Answer an invitation: {args.get('response', '')}"
    elif tool == "add_team_member":
        body = f"Add {args.get('name', 'a new bot')} to the team"
    elif tool == "change_gabe":
        body = f"Change Gabe's setup: {args.get('request', '')}"
    elif tool == "reply_on_slack":
        body = f"Answer in {args.get('channel', 'Slack')}: {args.get('question', '')}"
    else:
        body = tool.replace("_", " ").capitalize()
    return f"{who} needs your OK", body


APPROVE_ACTION = "approve"
OPEN_ACTION = "open"
APPROVAL_CATEGORY = "approval"
NOTIFICATION_DECIDER = "You (notification)"
# Approvable from the notification: actions whose notification says everything there is to
# decide. An email or Slack answer needs its text read first, so those only get Open.
SIMPLE_YES_NO = {"create_event", "update_event", "cancel_event", "respond_to_invite", "block_time",
                 "create_task", "update_task"}


def approvable(rec: dict) -> bool:
    return rec.get("kind") != "question" and rec.get("tool") in SIMPLE_YES_NO


def approve_from_notification(state, approval_id: str) -> bool:
    """The Approve button on a notification: approve it as it stands, unless it was decided
    meanwhile. Returns whether it was approved."""
    rec = state.approvals.get(approval_id)
    if not rec or rec.get("status") != "pending" or not approvable(rec):
        return False
    try:
        state.approvals.decide(approval_id, True, None, "", NOTIFICATION_DECIDER)
    except (ValueError, KeyError):
        return False
    state.audit().record(agent=NOTIFICATION_DECIDER, tool="approve", input={"action": rec.get("tool")},
                         outcome="ok", error=False)
    return True


class Notifier:
    """macOS: Notification Center (in the packaged app) plus a Dock badge with the number
    waiting. Clicking a notification brings Gabe forward on Today. An approval's notification
    also has Approve (macOS asks for the Mac's password or Touch ID first) and Open buttons.
    Elsewhere, or when running from source, falls back to `osascript` / nothing."""

    def __init__(self, window_getter, on_approve=None) -> None:
        self._window = window_getter
        self.on_approve = on_approve  # called with an approval id from the Approve button
        self.targets: dict[str, str] = {}  # notification id -> page to open when it's clicked
        self._center = None
        self._delegate = None
        if sys.platform == "darwin" and getattr(sys, "frozen", False):
            try:
                self._setup_center()
            except Exception as e:  # never let notifications stop the app
                log.warning("notification center unavailable: %s", e)
                self._center = None

    def _setup_center(self) -> None:
        from Foundation import NSObject
        from UserNotifications import (UNAuthorizationOptionAlert, UNAuthorizationOptionBadge,
                                       UNAuthorizationOptionSound, UNUserNotificationCenter)

        notifier = self

        class _Delegate(NSObject):
            def userNotificationCenter_willPresentNotification_withCompletionHandler_(self, center, note, handler):
                # In front already: the in-app banner shows it, so no system banner (just the sound).
                handler(0 if notifier._is_active() else (1 << 4) | (1 << 3) | (1 << 1))

            def userNotificationCenter_didReceiveNotificationResponse_withCompletionHandler_(self, center, resp, handler):
                ident = str(resp.notification().request().identifier())
                notifier.respond(ident, str(resp.actionIdentifier()))
                handler()

        self._center = UNUserNotificationCenter.currentNotificationCenter()
        self._delegate = _Delegate.alloc().init()
        self._center.setDelegate_(self._delegate)
        self._register_actions()
        self._center.requestAuthorizationWithOptions_completionHandler_(
            UNAuthorizationOptionAlert | UNAuthorizationOptionSound | UNAuthorizationOptionBadge,
            lambda granted, err: log.info("notifications allowed: %s", bool(granted)))

    def _register_actions(self) -> None:
        from Foundation import NSSet
        from UserNotifications import UNNotificationAction, UNNotificationCategory

        # Approving does something real, so macOS asks for the Mac's password or Touch ID first
        # (AuthenticationRequired); Open brings the app forward (Foreground).
        approve = UNNotificationAction.actionWithIdentifier_title_options_(APPROVE_ACTION, "Approve", 1)
        open_ = UNNotificationAction.actionWithIdentifier_title_options_(OPEN_ACTION, "Open", 4)
        cat = UNNotificationCategory.categoryWithIdentifier_actions_intentIdentifiers_options_(
            APPROVAL_CATEGORY, [approve, open_], [], 0)
        self._center.setNotificationCategories_(NSSet.setWithObject_(cat))

    def respond(self, ident: str, action: str) -> None:
        """What a click on a notification, or one of its buttons, does."""
        if action == APPROVE_ACTION and self.on_approve is not None:
            try:
                if self.on_approve(ident):
                    return
            except Exception:
                log.exception("couldn't approve %s from a notification", ident)
        self.open_path(self.targets.get(ident, "/"))

    def _main(self, fn) -> None:
        try:
            from PyObjCTools import AppHelper

            AppHelper.callAfter(fn)
        except Exception:
            pass

    def _is_active(self) -> bool:
        try:
            from AppKit import NSApplication

            return bool(NSApplication.sharedApplication().isActive())
        except Exception:
            return False

    def notify(self, ident: str, title: str, body: str, path: str = "/", approvable: bool = False) -> None:
        self.targets[ident] = path
        if self._center is not None:
            from UserNotifications import (UNMutableNotificationContent, UNNotificationRequest,
                                           UNNotificationSound)

            content = UNMutableNotificationContent.alloc().init()
            content.setTitle_(title)
            content.setBody_(body[:240])
            content.setSound_(UNNotificationSound.defaultSound())
            if approvable:
                content.setCategoryIdentifier_(APPROVAL_CATEGORY)
            req = UNNotificationRequest.requestWithIdentifier_content_trigger_(ident, content, None)
            self._center.addNotificationRequest_withCompletionHandler_(req, None)
        elif sys.platform == "darwin":
            import subprocess

            esc = lambda t: t.replace("\\", "\\\\").replace('"', '\\"')
            subprocess.run(["osascript", "-e", f'display notification "{esc(body[:240])}" with title "{esc(title)}" sound name "default"'],
                           check=False, capture_output=True)
        if sys.platform == "darwin" and not self._is_active():
            def bounce():
                from AppKit import NSApplication

                NSApplication.sharedApplication().requestUserAttention_(10)  # NSInformationalRequest
            self._main(bounce)

    def badge(self, count: int) -> None:
        if sys.platform != "darwin":
            return

        def set_badge():
            from AppKit import NSApplication

            NSApplication.sharedApplication().dockTile().setBadgeLabel_(str(count) if count else None)
        self._main(set_badge)

    def open_approvals(self) -> None:
        self.open_path("/")

    def bring_forward(self) -> None:
        def front():
            try:
                from AppKit import NSApplication

                NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
            except Exception:
                pass
        self._main(front)
        w = self._window()
        if w is not None:
            w.restore()
            w.show()

    def open_path(self, path: str) -> None:
        self.bring_forward()
        w = self._window()
        if w is not None:
            w.evaluate_js(f"history.pushState(null, '', {json.dumps(path)}); dispatchEvent(new PopStateEvent('popstate'))")


def watch_requests(state, notifier: Notifier, stop: threading.Event) -> None:
    """Announce every new question or approval, and every job that finished or failed, once;
    keep the Dock badge current."""
    seen = {a["id"] for a in state.approvals.all() if a["status"] == "pending"}
    seen |= {n["id"] for n in state.notices.load().get("notices", [])}
    last = None
    announced = False
    while not stop.wait(1.5):
        if not announced and state.resumed:
            announced = True
            n = len(state.resumed)
            first = state.resumed[0]["title"] or "a job"
            notifier.notify("resumed", "Gabe picked up where it left off",
                            f"Restarted {first}" + (f" and {n - 1} more" if n > 1 else "") + " after the app closed.",
                            f"/ask/{state.resumed[0]['session_id']}")
            log.info("resumed %s interrupted job(s)", n)
        try:
            pending = [a for a in state.approvals.all() if a["status"] == "pending"]
            notices = state.notices.load().get("notices", [])
        except Exception:
            log.exception("couldn't read what needs announcing")
            continue
        for n in notices:
            if n["id"] not in seen:
                seen.add(n["id"])
                path = f"/ask/{n['session_id']}" if n.get("session_id") else "/"
                notifier.notify(n["id"], n["title"], n.get("body", ""), path)
        for rec in pending:
            if rec["id"] not in seen:
                seen.add(rec["id"])
                title, body = describe_request(rec)
                notifier.notify(rec["id"], title, body, approvable=approvable(rec))
                log.info("notified: %s", title)
        if len(pending) != last:
            last = len(pending)
            notifier.badge(last)


# -- Startup --------------------------------------------------------------------

def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _serve(app, port: int) -> None:
    import uvicorn

    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", log_config=None)
    uvicorn.Server(config).run()


def _wait_for(port: int, timeout: float = 20) -> None:
    end = time.time() + timeout
    while time.time() < end:
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                return
        time.sleep(0.05)
    raise RuntimeError("The Gabe service didn't start.")


def _scheduler(config_path: Path, state) -> None:
    from gabe.briefing import run_scheduler
    from gabe.config import load_config

    def on_error(e: Exception) -> None:
        log.error("brief failed: %s: %s", type(e).__name__, e)
        state.job_failed("Daily brief", e, "Write and send today's scheduled daily brief.")

    run_scheduler(
        load_config(config_path),
        on_brief=lambda text, path: state.notify("done", "Daily brief ready", path.stem),
        on_error=on_error,
    )


def open_folder(path: Path) -> None:
    import subprocess

    path.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        os.startfile(path)  # type: ignore[attr-defined]
    else:
        subprocess.run(["open" if sys.platform == "darwin" else "xdg-open", str(path)], check=False)


_crash_log = None  # kept open for faulthandler


def setup_logging(logs: Path) -> None:
    """app.log (rotated), stdout/stderr of the windowed build, and crashes, all in data/logs."""
    global _crash_log
    from logging.handlers import RotatingFileHandler

    logs.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(logs / "app.log", maxBytes=5_000_000, backupCount=3, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    logging.basicConfig(level=logging.INFO, handlers=[handler])
    if sys.stdout is None or sys.stderr is None:  # windowed build: nowhere to print
        out = logs / "app.out.log"
        if out.exists() and out.stat().st_size > 5_000_000:
            out.replace(logs / "app.out.log.1")
        stream = open(out, "a", buffering=1, encoding="utf-8")
        sys.stdout = sys.stdout or stream
        sys.stderr = sys.stderr or stream
    import faulthandler

    _crash_log = open(logs / "crash.log", "a", buffering=1, encoding="utf-8")
    faulthandler.enable(_crash_log)  # a hard crash (segfault in a library) still leaves a trace
    sys.excepthook = lambda t, v, tb: log.critical("Gabe crashed", exc_info=(t, v, tb))
    threading.excepthook = lambda a: log.error("thread %s crashed", getattr(a.thread, "name", "?"),
                                               exc_info=(a.exc_type, a.exc_value, a.exc_traceback))


def hold_instance_lock(home: Path):
    """The lock this copy holds while it runs, or None when another copy of Gabe has it."""
    path = home / "data" / "gabe.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    f = open(path, "a+")
    try:
        if sys.platform == "win32":
            import msvcrt

            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return None
    return f


def instance_file(home: Path) -> Path:
    return home / "data" / "instance.json"


def write_instance(home: Path, port: int, focus_token: str) -> None:
    """How a second copy reaches this one (only to bring it forward)."""
    path = instance_file(home)
    path.write_text(json.dumps({"port": port, "focus": focus_token, "pid": os.getpid()}))
    try:
        path.chmod(0o600)
    except OSError:
        pass


def bring_forward_running(home: Path) -> bool:
    """Ask the copy that's already running to show its window."""
    try:
        import httpx

        info = json.loads(instance_file(home).read_text())
        r = httpx.post(f"http://127.0.0.1:{int(info['port'])}/focus", headers={"X-Gabe-Focus": info["focus"]}, timeout=5)
        return r.status_code == 200
    except Exception:
        return False


def main() -> int:
    use_bundled_certs()
    home = app_home()
    home.mkdir(parents=True, exist_ok=True)
    setup_logging(home / "data" / "logs")

    lock = hold_instance_lock(home)
    if lock is None:  # Gabe is already open: show that window instead of starting a second copy
        log.info("already running; bringing it forward: %s", bring_forward_running(home))
        return 0

    import webview

    from gabe import login_item
    from gabe.cli import load_dotenv
    from gabe.web.server import create_app

    config_path = ensure_config(home)
    load_dotenv(str(home / ".env"))  # optional, for people who prefer a file
    try:
        login_item.start(home / "data")
    except Exception:
        log.exception("couldn't set Gabe to open at sign-in")

    token = secrets.token_urlsafe(32)
    port = _free_port()
    key_ready = threading.Event()  # Gabe's model has its key: work that needs it can start
    keys_loaded = threading.Event()  # the keychain has been read (key or not)
    app = create_app(config_path, token=token, desktop=True, resume_when=key_ready, keys_loaded=keys_loaded)
    app.state.focus_token = secrets.token_urlsafe(24)
    write_instance(home, port, app.state.focus_token)
    threading.Thread(target=_serve, args=(app, port), daemon=True, name="api").start()

    def secrets_in_background():
        # macOS may ask the person to allow Keychain access (e.g. after an update). Waiting for
        # that must never hold up the window, so the key loads here and agents pick it up after.
        from gabe.config import load_config
        from gabe.providers import key_vars, model_ready

        try:
            cfg = load_config(config_path)
            extra = key_vars(cfg.provider, cfg.providers)
        except Exception:  # a config problem shows in the app; the main key still loads
            cfg, extra = None, []
        load_secrets(extra)
        app.state.gabe.sessions.reset_idle()
        try:
            ready = model_ready(cfg.provider, cfg.providers)
        except Exception:  # no config, or one the app will report
            ready = bool(os.environ.get("ANTHROPIC_API_KEY"))
        keys_loaded.set()
        if ready:
            key_ready.set()  # interrupted work is picked up now that the model can be reached
        # Otherwise the welcome screen asks for the key, and saving it sets key_ready.
        log.info("API key %s", "loaded" if ready else "not set")

    threading.Thread(target=secrets_in_background, daemon=True, name="keychain").start()
    def scheduler_after_key():
        key_ready.wait()  # a missed brief is caught up first, which needs the model
        _scheduler(config_path, app.state.gabe)

    threading.Thread(target=scheduler_after_key, daemon=True, name="brief-scheduler").start()
    _wait_for(port)

    api = NativeApi(config_path)
    window = webview.create_window(
        APP_NAME, f"http://127.0.0.1:{port}/#t={token}", js_api=api,
        width=1320, height=860, min_size=(960, 640), background_color="#1e1f22",
    )
    api.window = window
    app.state.updater.quit_app = window.destroy  # the installer replaces Gabe once it's closed
    notifier = Notifier(lambda: window, on_approve=lambda aid: approve_from_notification(app.state.gabe, aid))
    app.state.focus = notifier.bring_forward
    stop = threading.Event()
    threading.Thread(target=watch_requests, args=(app.state.gabe, notifier, stop), daemon=True,
                     name="needs-you").start()
    log.info("Gabe started on port %s with config %s", port, config_path)
    webview.start(private_mode=False, storage_path=str(home / "webview"))
    stop.set()
    instance_file(home).unlink(missing_ok=True)
    lock.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
