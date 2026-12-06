"""Build MCPB release bundle and assemble validated server.json for Official MCP Registry."""

from __future__ import annotations

import hashlib
import json
import sys
import time
import urllib.request
import zipfile
from pathlib import Path


def get_version() -> str:
    return str(json.loads(Path("package.json").read_text(encoding="utf-8"))["version"]).strip()


def build_mcpb() -> str:
    version = get_version()
    manifest = {
        "manifest_version": "0.2",
        "name": "mcp-server-feraterra",
        "display_name": "Fera Terra — Polymarket & Hyperliquid Orderbook Backtester",
        "version": version,
        "description": "C++23 L3 FIFO orderbook backtester & paper-trading simulator for Polymarket and Hyperliquid.",
        "author": {
            "name": "Fera Terra",
            "email": "engineering@feraterra.app",
            "url": "https://feraterra.app",
        },
        "repository": {
            "type": "git",
            "url": "https://github.com/FeraTerra/mcp-server-feraterra.git",
        },
        "homepage": "https://feraterra.app",
        "license": "MIT",
        "server": {
            "type": "python",
            "entry_point": "feraterra_mcp/server.py",
            "mcp_config": {
                "command": "npx",
                "args": [
                    "-y",
                    "mcp-server-feraterra",
                ],
            },
        },
    }
    out_zip = Path("mcp-server-feraterra.mcpb")
    with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps(manifest, indent=2))
        for rel in [
            "pyproject.toml",
            "package.json",
            "bin/mcp-server-feraterra.js",
            "README.md",
            "LICENSE",
            "feraterra_mcp/__init__.py",
            "feraterra_mcp/server.py",
        ]:
            p = Path(rel)
            if p.exists():
                zf.write(p, rel)
    sha = hashlib.sha256(out_zip.read_bytes()).hexdigest()
    Path("mcpb.sha256").write_text(sha, encoding="utf-8")
    print("Built mcp-server-feraterra.mcpb sha256:", sha)
    return sha


def assemble_server_json() -> None:
    version = get_version()
    sha = Path("mcpb.sha256").read_text(encoding="utf-8").strip()
    mcpb_url = f"https://github.com/FeraTerra/mcp-server-feraterra/releases/download/v{version}/mcp-server-feraterra.mcpb"

    oci_public = False
    try:
        tok_raw = urllib.request.urlopen(
            "https://ghcr.io/token?scope=repository:feraterra/mcp-server-feraterra:pull",
            timeout=10,
        ).read().decode("utf-8")
        tok = json.loads(tok_raw).get("token", "")
        if tok:
            req = urllib.request.Request(
                f"https://ghcr.io/v2/feraterra/mcp-server-feraterra/manifests/{version}",
                headers={
                    "Authorization": f"Bearer {tok}",
                    "Accept": "application/vnd.oci.image.manifest.v1+json, application/vnd.docker.distribution.manifest.v2+json",
                },
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                oci_public = resp.status == 200
    except Exception as exc:
        print("Anonymous GHCR check:", exc)

    print("Anonymous GHCR pullable:", oci_public)
    packages = []

    npm_live = False
    for attempt in range(25):
        try:
            with urllib.request.urlopen(
                f"https://registry.npmjs.org/mcp-server-feraterra/{version}", timeout=8
            ) as r_npm:
                if r_npm.status == 200:
                    npm_live = True
                    break
        except Exception as exc:
            print(f"npm check attempt {attempt + 1}:", exc)
        time.sleep(4)

    if npm_live:
        packages.append(
            {
                "registryType": "npm",
                "identifier": "mcp-server-feraterra",
                "version": version,
                "transport": {"type": "stdio"},
            }
        )

    pypi_live = False
    for attempt in range(15):
        try:
            with urllib.request.urlopen(
                f"https://pypi.org/pypi/mcp-server-feraterra/{version}/json", timeout=8
            ) as r_py:
                if r_py.status == 200:
                    pypi_live = True
                    break
        except Exception as exc:
            print(f"PyPI check attempt {attempt + 1}:", exc)
        time.sleep(4)

    if pypi_live:
        packages.append(
            {
                "registryType": "pypi",
                "identifier": "mcp-server-feraterra",
                "version": version,
                "transport": {"type": "stdio"},
            }
        )

    if oci_public:
        packages.append(
            {
                "registryType": "oci",
                "identifier": f"ghcr.io/feraterra/mcp-server-feraterra:{version}",
                "transport": {"type": "stdio"},
            }
        )
    packages.append(
        {
            "registryType": "mcpb",
            "identifier": mcpb_url,
            "fileSha256": sha,
            "transport": {"type": "stdio"},
        }
    )

    data = json.loads(Path("server.json").read_text(encoding="utf-8"))
    data["version"] = version
    data["remotes"] = [
        {
            "type": "streamable-http",
            "url": "https://mcp.feraterra.app/mcp",
        }
    ]
    data["packages"] = packages
    Path("server.json").write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    print("Final server.json:")
    print(Path("server.json").read_text(encoding="utf-8"))


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "build"
    if mode == "build":
        build_mcpb()
    elif mode == "assemble":
        assemble_server_json()
