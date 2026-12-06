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

import hashlib
import json
import os
import re
import sys
import urllib.error
import urllib.request

_GUARD_SALT = "ft_guard_9c4e2a71d803b5f6_"
_FORBIDDEN_IDENTIFIER_HASHES = frozenset(
    {
        "6e8922d802662b050564af431eb0413929e25e376a4473683a2fd2d0915a1218",
        "6e69df46aea52508370eeb8e943e6377e192ac5d23124c553c9d6cf04103ccbb",
        "71a9d8ff6e638be565c9e810746eb1c898772050b07feb2499b193ce4a96b858",
        "6b795ba95f97f98f229a37e0c9b11ce645c8af93800f0d8f2cc7e379e79df8fd",
        "ea2ccb160e58f832029676d4bed6ac199104287a27cd74c2f6bfbab2ea2ab960",
        "d51757ff200266f8ce879eb7863e2074580cedc67326686082c7a770f019d77a",
        "62e208f4d0ab1d142458e5a7a29cc75aed47f7bfe3d5842e794f24fa2a43240b",
    }
)
_GUARD_TOKEN_RE = re.compile(r"(?:c:)?[/\\]users[/\\][a-z0-9_]+|[a-z0-9_]{5,}", re.IGNORECASE)
_SECRET_LEAK_RE = re.compile(r"(?:BEGIN (?:RSA |EC |OPENSSH |)PRIVATE KEY|sk_live_[0-9a-zA-Z]{16,}|whsec_[0-9a-zA-Z]{20,})")
_FORBIDDEN_REPO_SUFFIXES = (
    ".cpp",
    ".cc",
    ".cxx",
    ".hpp",
    ".hxx",
    ".h",
    "cmakelists.txt",
    "billing_server.py",
    "website.py",
    ".pem",
    ".key",
    ".env",
)


def scan_public_surface(label: str, text: str, failures: list[str]) -> None:
    if _SECRET_LEAK_RE.search(text):
        failures.append(f"[leak-guard:{label}] Live secret pattern detected!")
    lowered = text.lower()
    for match in _GUARD_TOKEN_RE.findall(lowered):
        digest = hashlib.sha256((_GUARD_SALT + match).encode("utf-8")).hexdigest()
        if digest in _FORBIDDEN_IDENTIFIER_HASHES:
            failures.append(f"[anonymity-guard:{label}] Forbidden personal identifier hash matched!")
            break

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

    # 5. PyPI, npm, Open VSX, and Official MCP Registry APIs (+ zero-sdist check on feraterra!)
    pypi_ft_raw = check_200("pypi-feraterra", "https://pypi.org/pypi/feraterra/json")
    if pypi_ft_raw:
        try:
            ft_urls = json.loads(pypi_ft_raw.decode("utf-8")).get("urls", [])
            sdists = [u.get("filename") for u in ft_urls if u.get("packagetype") == "sdist" or str(u.get("filename", "")).endswith(".tar.gz")]
            if sdists:
                failures.append(f"[leak-guard:pypi-feraterra] Prohibited source distribution (sdist) found on PyPI: {sdists}")
        except Exception as exc:
            failures.append(f"[leak-guard:pypi-feraterra] Failed parsing PyPI JSON: {exc}")

    for reg_label, reg_url in [
        ("pypi-mcp", "https://pypi.org/pypi/mcp-server-feraterra/json"),
        ("npm-mcp", "https://registry.npmjs.org/mcp-server-feraterra"),
        ("open-vsx", "https://open-vsx.org/api/FeraTerra/feraterra-quant"),
        ("mcp-registry", "https://registry.modelcontextprotocol.io/v0/servers?search=feraterra"),
    ]:
        check_200(reg_label, reg_url)

    # 6. Public GitHub READMEs + Repo File-Tree Anti-Leak Audit
    scan_public_surface("llms.txt", llms_raw, failures)
    gh_headers = {"User-Agent": "FeraTerra-Ecosystem-Watchdog/1.0", "Accept": "application/vnd.github+json"}
    gh_tok = os.environ.get("GITHUB_TOKEN", "").strip()
    if gh_tok:
        gh_headers["Authorization"] = f"Bearer {gh_tok}"

    for repo in PUBLIC_REPOS + ("FeraTerra",):
        try:
            req_tree = urllib.request.Request(
                f"https://api.github.com/repos/FeraTerra/{repo}/git/trees/HEAD?recursive=1",
                headers=gh_headers,
            )
            with urllib.request.urlopen(req_tree, timeout=15) as r_tree:
                tree_items = json.loads(r_tree.read().decode("utf-8")).get("tree", [])
                leaked_paths = [
                    it["path"]
                    for it in tree_items
                    if it.get("type") == "blob" and str(it.get("path", "")).lower().endswith(_FORBIDDEN_REPO_SUFFIXES)
                ]
                if leaked_paths:
                    failures.append(f"[leak-guard:{repo}] Forbidden proprietary/secret files in public repo: {leaked_paths}")
        except Exception as exc:
            failures.append(f"[leak-guard:{repo}] Git tree check failed: {exc}")

    for repo in PUBLIC_REPOS:
        raw_readme_url = f"https://raw.githubusercontent.com/FeraTerra/{repo}/main/README.md"
        readme_txt = check_200(f"readme:{repo}", raw_readme_url).decode("utf-8", errors="replace")
        scan_public_surface(f"readme:{repo}", readme_txt, failures)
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
