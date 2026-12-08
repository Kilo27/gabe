# PyInstaller spec for Gabe.app. Build with packaging/macos/build.sh.
import os
from PyInstaller.utils.hooks import collect_data_files, collect_submodules

ROOT = os.path.abspath(os.path.join(SPECPATH, "..", ".."))
VERSION = os.environ.get("GABE_SHORT_VERSION") or "0.1.0"  # X.Y.Z: macOS only takes numbers here
BUILD = os.environ.get("GITHUB_RUN_NUMBER") or VERSION
# A Developer ID (build.sh): PyInstaller then signs every binary in the bundle with the hardened
# runtime, which notarisation needs. Otherwise build.sh signs the finished app.
SIGN_ID = os.environ.get("GABE_CODESIGN_ID") or None
ENTITLEMENTS = os.path.join(ROOT, "packaging", "macos", "entitlements.plist") if SIGN_ID else None
# The macOS 26 layered icon, compiled from Gabe.icon by build.sh (Xcode 26+). Gabe.icns stays
# CFBundleIconFile either way, and is the only icon in builds without it.
CAR = os.path.join(ROOT, "packaging", "build", "icons", "car", "Assets.car")
HAS_CAR = os.path.exists(CAR)

hidden = (
    collect_submodules("gabe")            # integrations are imported by name at runtime
    + collect_submodules("uvicorn")
    + collect_submodules("keyring.backends")
    + collect_submodules("slack_sdk.socket_mode")  # Slack FAQ bot (imported lazily)
    + collect_submodules("mcp", filter=lambda n: not n.startswith("mcp.cli"))  # MCP client (lazy); its CLI needs typer
    + ["googleapiclient.discovery", "google_auth_oauthlib.flow",
       "UserNotifications", "AppKit", "Foundation", "PyObjCTools.AppHelper"]  # notifications, Dock badge
)
datas = (
    [(os.path.join(ROOT, "gabe", "web", "static"), "gabe/web/static"),
     (os.path.join(ROOT, "gabe", "defaults"), "gabe/defaults"),
     (os.path.join(ROOT, "config", "playbooks"), "config/playbooks")]
    # Gabe's Google OAuth client (Desktop app type) for "Sign in with Google". Not in git.
    + ([(os.path.join(ROOT, "packaging", "google_oauth_client.json"), "gabe/defaults")]
       if os.path.exists(os.path.join(ROOT, "packaging", "google_oauth_client.json")) else [])
    + collect_data_files("googleapiclient")   # Gmail API discovery documents
    + ([(CAR, ".")] if HAS_CAR else [])       # lands in Contents/Resources
)

a = Analysis(
    [os.path.join(ROOT, "packaging", "gabe_app.py")],
    pathex=[ROOT],
    datas=datas,
    hiddenimports=hidden,
    excludes=["tkinter", "pytest", "PyInstaller", "mcp.cli"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="Gabe", console=False,
          argv_emulation=False, codesign_identity=SIGN_ID, entitlements_file=ENTITLEMENTS)
coll = COLLECT(exe, a.binaries, a.datas, name="Gabe")
app = BUNDLE(
    coll,
    name="Gabe.app",
    icon=os.path.join(ROOT, "packaging", "build", "icons", "Gabe.icns"),
    bundle_identifier="app.gabe.desktop",
    version=VERSION,
    info_plist={
        "CFBundleName": "Gabe",
        "CFBundleDisplayName": "Gabe",
        "CFBundleShortVersionString": VERSION,
        "CFBundleVersion": BUILD,
        "LSMinimumSystemVersion": "12.0",
        "NSHighResolutionCapable": True,
        "LSApplicationCategoryType": "public.app-category.productivity",
        "NSRequiresAquaSystemAppearance": False,
        **({"CFBundleIconName": "Gabe"} if HAS_CAR else {}),
    },
)
