"""This build's version and channel, from git tags. Prints KEY=value lines (for $GITHUB_ENV or eval).

    a v1.2.3 tag          GABE_VERSION=1.2.3       GABE_CHANNEL=stable
    a v1.2.3-rc.1 tag     GABE_VERSION=1.2.3-rc.1  GABE_CHANNEL=stable   (published as a prerelease)
    anything else         GABE_VERSION=1.2.3.14    GABE_CHANNEL=beta     (14 commits after v1.2.3)

GABE_SHORT_VERSION is the X.Y.Z part, for places that only take numbers (macOS bundle version).
Before the first tag, the base is pyproject.toml's version.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def git(*args: str) -> str:
    out = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True)
    return out.stdout.strip() if out.returncode == 0 else ""


def pyproject_version() -> str:
    m = re.search(r'^version\s*=\s*"([^"]+)"', (ROOT / "pyproject.toml").read_text(), re.M)
    return m.group(1) if m else "0.0.0"


def version(ref: str) -> tuple[str, str]:
    if ref.startswith("refs/tags/v"):
        return ref[len("refs/tags/v"):], "stable"
    tag = git("describe", "--tags", "--abbrev=0", "--match", "v[0-9]*")
    base = tag[1:] if tag else pyproject_version()
    count = git("rev-list", "--count", f"{tag}..HEAD" if tag else "HEAD") or "0"
    base = numeric(base)
    return (f"{base}.{count}" if count != "0" else base), "beta"


def numeric(v: str) -> str:
    m = re.match(r"\d+\.\d+\.\d+", v)
    return m.group(0) if m else "0.0.0"


def main() -> int:
    v, channel = version(os.environ.get("GITHUB_REF", ""))
    short = numeric(v)
    print(f"GABE_VERSION={v}\nGABE_SHORT_VERSION={short}\nGABE_CHANNEL={channel}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
