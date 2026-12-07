"""Open Gabe when the person signs in, so the daily brief and recurring jobs (which run while the
app is open) aren't missed. Installed apps only; a source checkout has nothing to open.

    macOS     a LaunchAgent, ~/Library/LaunchAgents/app.gabe.desktop.plist, that opens Gabe.app
    Windows   the "Gabe" value under HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run
              (the uninstaller removes it)
"""

from __future__ import annotations

import plistlib
import sys
from pathlib import Path

LABEL = "app.gabe.desktop"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE = "Gabe"


def _target() -> Path | None:
    from gabe.updater import app_bundle

    app = app_bundle()  # Gabe.app on macOS, the folder holding Gabe.exe on Windows
    if app is None:
        return None
    return app if sys.platform == "darwin" else app / "Gabe.exe"


def plist_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def supported() -> bool:
    return sys.platform in ("darwin", "win32") and _target() is not None


def is_enabled() -> bool:
    if sys.platform == "darwin":
        return plist_path().exists()
    if sys.platform == "win32":
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
                winreg.QueryValueEx(k, RUN_VALUE)
            return True
        except OSError:
            return False
    return False


def set_enabled(on: bool) -> None:
    target = _target()
    if on and target is None:
        raise RuntimeError("Only the installed app can open at sign-in.")
    if sys.platform == "darwin":
        path = plist_path()
        if on:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(plistlib.dumps({
                "Label": LABEL,
                "ProgramArguments": ["/usr/bin/open", "-a", str(target)],
                "RunAtLoad": True,
                "LimitLoadToSessionType": "Aqua",
            }))
        else:
            path.unlink(missing_ok=True)
    elif sys.platform == "win32":
        import winreg

        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            if on:
                winreg.SetValueEx(k, RUN_VALUE, 0, winreg.REG_SZ, f'"{target}"')
            else:
                try:
                    winreg.DeleteValue(k, RUN_VALUE)
                except OSError:
                    pass


DECIDED = "login_item"  # in the data folder, once Gabe has turned this on by itself


def start(data_dir: Path) -> None:
    """On each start of the installed app. The first time, Gabe opens at sign-in from then on
    (Settings → Advanced turns it off, and that's kept). After that, keep the entry pointing at
    where Gabe is now, in case it was moved."""
    if not supported():
        return
    marker = data_dir / DECIDED
    if not marker.exists():
        set_enabled(True)
        marker.write_text("on by default\n")
    elif is_enabled():
        set_enabled(True)
