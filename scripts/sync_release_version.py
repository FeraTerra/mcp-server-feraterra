"""One-command zero-login release bumper & tagger for mcp-server-feraterra.

Usage:
  python scripts/sync_release_version.py 1.0.5 --tag --push

Updates package.json, pyproject.toml, feraterra_mcp/__init__.py, feraterra_mcp/server.py,
and server.json in lockstep, commits, creates git tag vX.Y.Z, and pushes main + tag so
GitHub Actions OIDC automatically publishes npm, PyPI, GHCR, GitHub Release (.mcpb),
and the Official MCP Registry with zero manual logins.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def update_files(ver: str) -> None:
    if not re.fullmatch(r"\d+\.\d+\.\d+", ver):
        raise ValueError(f"Expected semver MAJOR.MINOR.PATCH, got {ver!r}")

    pkg_p = ROOT / "package.json"
    pkg = json.loads(pkg_p.read_text(encoding="utf-8"))
    pkg["version"] = ver
    pkg_p.write_text(json.dumps(pkg, indent=2) + "\n", encoding="utf-8", newline="\n")

    pyp_p = ROOT / "pyproject.toml"
    pyp = pyp_p.read_text(encoding="utf-8")
    pyp = re.sub(r'^version\s*=\s*"[^"]+"', f'version = "{ver}"', pyp, count=1, flags=re.MULTILINE)
    pyp_p.write_text(pyp, encoding="utf-8", newline="\n")

    init_p = ROOT / "feraterra_mcp" / "__init__.py"
    init_txt = init_p.read_text(encoding="utf-8")
    init_txt = re.sub(r'^__version__\s*=\s*"[^"]+"', f'__version__ = "{ver}"', init_txt, count=1, flags=re.MULTILINE)
    init_p.write_text(init_txt, encoding="utf-8", newline="\n")

    srv_p = ROOT / "feraterra_mcp" / "server.py"
    srv_txt = srv_p.read_text(encoding="utf-8")
    srv_txt = re.sub(r'^SERVER_VERSION\s*=\s*"[^"]+"', f'SERVER_VERSION = "{ver}"', srv_txt, count=1, flags=re.MULTILINE)
    srv_p.write_text(srv_txt, encoding="utf-8", newline="\n")

    sj_p = ROOT / "server.json"
    sj = json.loads(sj_p.read_text(encoding="utf-8"))
    sj["version"] = ver
    sj["packages"] = [
        {
            "registryType": "npm",
            "identifier": "mcp-server-feraterra",
            "version": ver,
            "transport": {"type": "stdio"},
        },
        {
            "registryType": "pypi",
            "identifier": "mcp-server-feraterra",
            "version": ver,
            "transport": {"type": "stdio"},
        },
        {
            "registryType": "oci",
            "identifier": f"ghcr.io/feraterra/mcp-server-feraterra:{ver}",
            "transport": {"type": "stdio"},
        },
    ]
    sj_p.write_text(json.dumps(sj, indent=2) + "\n", encoding="utf-8", newline="\n")


def run_git(args: list[str]) -> None:
    subprocess.run(
        [
            "git",
            "-C",
            str(ROOT),
            "-c",
            "user.name=FeraTerra",
            "-c",
            "user.email=361408431+FeraTerra@users.noreply.github.com",
        ]
        + args,
        check=True,
    )


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("version", help="Semver release version, e.g. 1.0.5")
    ap.add_argument("--tag", action="store_true", help="Commit all files and create git tag v<version>")
    ap.add_argument("--push", action="store_true", help="Push main and tag v<version> to origin")
    ns = ap.parse_args()

    update_files(ns.version)
    print(f"Synced version {ns.version} across package.json, pyproject.toml, feraterra_mcp, and server.json.")

    if ns.tag:
        run_git(["add", "-A"])
        run_git(["commit", "-m", f"Release v{ns.version}: zero-restart MCP session unlock and $2 24h Pass across npm, PyPI, GHCR & MCP Registry"])
        run_git(["tag", f"v{ns.version}"])
        print(f"Created commit and git tag v{ns.version}.")
    if ns.push:
        run_git(["push", "origin", "main"])
        run_git(["push", "origin", f"v{ns.version}"])
        print(f"Pushed main and v{ns.version} to origin.")


if __name__ == "__main__":
    main()
