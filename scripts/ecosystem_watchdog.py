"""Automated Zero-404 & Registry Sync Watchdog for Fera Terra's Public Ecosystem.

Verifies every public URL across:
1. https://feraterra.app/sitemap.xml (all <loc> entries return HTTP 200)
2. https://feraterra.app/llms.txt (all markdown links return HTTP 200)
3. https://mcp.feraterra.app/mcp (Streamable HTTP JSON-RPC ping + tools/list)
4. PyPI (`feraterra`, `mcp-server-feraterra`), Open VSX (`FeraTerra/feraterra-quant`),
   and Official MCP Registry (`io.github.FeraTerra/mcp-server-feraterra`)
5. Live `README.md` external links across all 7 canonical `@FeraTerra` public repositories.
"""

from __future__ import annotations

import json
import re
import sys
import urllib.error
import urllib.request

PUBLIC_REPOS = (
    "mcp-server-feraterra",
    "polymarket-paper-trading",
    "hyperliquid-backtest-sim",
    "ci-gate-action",
    "quant-execution-skill",
    "feraterra-benchmarks",
    "vscode-feraterra",
)

CANONICAL_REDIRECT_SLUGS = (
    "pypi",
    "mcp-pypi",
    "npm",
    "mcp-npm",
    "mcp",
    "openvsx",
    "vscode",
    "polymarket",
    "hyperliquid",
    "feraterra-quant-bots",
    "feraterra-sdk",
)

SKIP_PREFIXES = (
    "http://127.0.0.1",
    "https://127.0.0.1",
    "http://localhost",
    "https://localhost",
    "https://img.shields.io/",
    "https://colab.research.google.com/",
)


def fetch_url(url: str, *, method: str = "GET", body: bytes | None = None, content_type: str | None = None) -> tuple[int, bytes]:
    headers = {"User-Agent": "FeraTerra-Ecosystem-Watchdog/1.0"}
    if content_type:
        headers["Content-Type"] = content_type
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=15) as resp:
        return resp.status, resp.read()


def main() -> int:
    failures: list[str] = []
    checked_urls: set[str] = set()

    def check_200(label: str, url: str) -> bytes:
        if url.startswith("https://www.npmjs.com/package/"):
            pkg_slug = url.removeprefix("https://www.npmjs.com/package/").strip("/")
            url = f"https://registry.npmjs.org/{pkg_slug}"
        try:
            st, data = fetch_url(url)
            checked_urls.add(url)
            if st != 200:
                failures.append(f"[{label}] {url} returned HTTP {st}")
            return data
        except Exception as exc:
            failures.append(f"[{label}] {url} failed: {exc}")
            return b""

    # 1. Sitemap XML
    sm_raw = check_200("sitemap", "https://feraterra.app/sitemap.xml").decode("utf-8", errors="replace")
    locs = re.findall(r"<loc>(.*?)</loc>", sm_raw)
    if len(locs) < 18:
        failures.append(f"[sitemap] Expected >=18 <loc> URLs, found {len(locs)}")
    for loc in locs:
        check_200("sitemap-loc", loc)

    # 2. llms.txt links
    llms_raw = check_200("llms.txt", "https://feraterra.app/llms.txt").decode("utf-8", errors="replace")
    for md_url in re.findall(r"\]\((https://[^\s\)]+)\)", llms_raw):
        if md_url == "https://mcp.feraterra.app/mcp":
            continue
        if md_url not in checked_urls and not md_url.startswith(SKIP_PREFIXES):
            check_200("llms-link", md_url)

    # 3. Remote Streamable HTTP MCP + well-known card
    check_200("well-known-mcp", "https://feraterra.app/.well-known/mcp.json")
    try:
        st_mcp, raw_mcp = fetch_url(
            "https://mcp.feraterra.app/mcp",
            method="POST",
            body=b'{"jsonrpc":"2.0","id":1,"method":"tools/list"}',
            content_type="application/json",
        )
        tools = json.loads(raw_mcp.decode("utf-8")).get("result", {}).get("tools", [])
        if st_mcp != 200 or len(tools) < 4:
            failures.append(f"[remote-mcp] Expected HTTP 200 & >=4 tools, got status={st_mcp} tools={len(tools)}")
    except Exception as exc:
        failures.append(f"[remote-mcp] https://mcp.feraterra.app/mcp failed: {exc}")

    # 4. Canonical /go/* 302 redirects
    class _NoRedir(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None

    no_redir = urllib.request.build_opener(_NoRedir)
    for slug in CANONICAL_REDIRECT_SLUGS:
        go_url = f"https://feraterra.app/go/{slug}"
        try:
            no_redir.open(go_url, timeout=10)
            failures.append(f"[go-redirect] {go_url} did not return 302")
        except urllib.error.HTTPError as exc:
            if exc.code != 302:
                failures.append(f"[go-redirect] {go_url} returned HTTP {exc.code}")

    # 5. PyPI, npm, Open VSX, and Official MCP Registry APIs
    for reg_label, reg_url in [
        ("pypi-feraterra", "https://pypi.org/pypi/feraterra/json"),
        ("pypi-mcp", "https://pypi.org/pypi/mcp-server-feraterra/json"),
        ("npm-mcp", "https://registry.npmjs.org/mcp-server-feraterra"),
        ("open-vsx", "https://open-vsx.org/api/FeraTerra/feraterra-quant"),
        ("mcp-registry", "https://registry.modelcontextprotocol.io/v0/servers?search=feraterra"),
    ]:
        check_200(reg_label, reg_url)

    # 6. Public GitHub READMEs
    for repo in PUBLIC_REPOS:
        raw_readme_url = f"https://raw.githubusercontent.com/FeraTerra/{repo}/main/README.md"
        readme_txt = check_200(f"readme:{repo}", raw_readme_url).decode("utf-8", errors="replace")
        for url in set(re.findall(r"https://[A-Za-z0-9._~:/?#@!$&'*+,;=%-]+", readme_txt)):
            cleaned = url.rstrip(".,;:)`\"'>]")
            if cleaned.startswith("https://www.npmjs.com/package/"):
                pkg_slug = cleaned.removeprefix("https://www.npmjs.com/package/").strip("/")
                cleaned = f"https://registry.npmjs.org/{pkg_slug}"
            if (
                cleaned in checked_urls
                or cleaned.startswith(SKIP_PREFIXES)
                or cleaned == "https://mcp.feraterra.app/mcp"
                or "{" in cleaned
                or "<" in cleaned
            ):
                continue
            check_200(f"readme-link:{repo}", cleaned)

    print(f"Checked {len(checked_urls)} unique public URLs + {len(CANONICAL_REDIRECT_SLUGS)} /go/* redirects.")
    if failures:
        print("ECOSYSTEM WATCHDOG FAILURES:")
        for item in failures:
            print("  -", item)
        return 1
    print("ECOSYSTEM WATCHDOG OK: 0 broken links or endpoints.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
