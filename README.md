<!-- mcp-name: io.github.FeraTerra/mcp-server-feraterra -->

# `mcp-server-feraterra`: Polymarket & Hyperliquid Backtesting MCP Server

[![MCP Server Stdio & C++23 Engine CI](https://github.com/FeraTerra/mcp-server-feraterra/actions/workflows/ci.yml/badge.svg)](https://github.com/FeraTerra/mcp-server-feraterra/actions/workflows/ci.yml)
[![PyPI - mcp-server-feraterra](https://img.shields.io/pypi/v/mcp-server-feraterra.svg)](https://pypi.org/project/mcp-server-feraterra/)
[![npm - mcp-server-feraterra](https://img.shields.io/npm/v/mcp-server-feraterra.svg)](https://www.npmjs.com/package/mcp-server-feraterra)
[![PyPI - feraterra](https://img.shields.io/pypi/v/feraterra.svg)](https://pypi.org/project/feraterra/)
[![License: MIT](https://img.shields.io/badge/License-MIT-emerald.svg)](LICENSE)

<a href="https://glama.ai/mcp/servers/FeraTerra/mcp-server-feraterra">
  <img width="380" height="200" src="https://glama.ai/mcp/servers/FeraTerra/mcp-server-feraterra/badges/score.svg" alt="FeraTerra/mcp-server-feraterra MCP server" />
</a>

Model Context Protocol (`stdio` JSON-RPC 2.0) server giving **Claude Code**, **Cursor**, **Claude Desktop**, and **Windsurf** direct access to [**Fera Terra**](https://feraterra.app)'s local C++23 L3 FIFO order-book matching engine (`pip install feraterra`).

Instead of letting coding agents validate trading bots with naive mid-price fill assumptions, `mcp-server-feraterra` lets your AI coding agent test Polymarket (`$0.001` binary claim books) and Hyperliquid (`BTC-PERP`, `ETH-PERP`, `SOL-PERP` ALO perps) strategies against real resting queue priority, taker sweeps, and cancel-window latency (**100% locally on your machine with zero API keys**).

---

## Exposed MCP Tools

| Tool Name | Description |
| :--- | :--- |
| `feraterra_doctor` | Run `<1s` preflight diagnostics on the local C++23 Shadow-CLOB engine, Python environment, license tier, and localhost ports. |
| `feraterra_list_crash_packs` | List deterministic 5-sigma microstructure stress scenarios (`polymarket_news_shock`, `whipsaw_funding_squeeze`, `flash_crash_5sigma`, `liquidity_vacuum_cascade`). |
| `feraterra_simulate_strategy` | Run a deterministic C++23 L3 FIFO vs. Naive Paper simulation with configurable `scenario`, `steps`, `order_latency_ms`, `cancel_latency_ms`, `half_spread_ticks`, and `quote_size_lots`. Works free on the `$0` Hobby tier. |
| `feraterra_replay_trace` | Replay any local `.trace.jsonl` order-book & trade-sweep tape against a custom Python `ArenaTwinBot` file (`bot_path`). |
| `feraterra_import_trace` | Convert historical Tardis.dev `book_snapshot_25`/`trades` CSVs (`.csv.gz`) or Hyperliquid S3 `l2Book` JSONL archives into `.trace.jsonl`. |
| `feraterra_audit_wallet` | Audit any public Hyperliquid or Polymarket `0x` wallet address or Polymarket `@username` (zero keys) across real recent fills and 1-minute post-fill prices to quantify fee drag and 60-second stale-quote pick-off losses. |
| `feraterra_optimize_spread` | Sweep passive maker half-spreads inside the C++23 L3 FIFO matching engine at a given cancel latency and rank which spread maximizes real net PnL. |
| `feraterra_fetch_market_tape` | Fetch real recent 1-minute Hyperliquid perp candles or Polymarket binary CLOB price history + live L2 depth profile into a deterministic `.trace.jsonl` file (zero Tardis CSVs required). |
| `feraterra_tune_wallet` | Closed-loop C++23 wallet auto-tuner: audits any `0x` wallet or `@username`, sweeps half-spreads in C++23 FIFO simulation on its #1 bleeding market, and synthesizes a runnable calibrated Python maker & `feraterra guard` script (`runnable_bot_bundle`). |
| `feraterra_simulate_arbitrage` | Synchronized two-book C++23 L3 FIFO simulator for Polymarket `YES+NO` complement arbitrage and Hyperliquid `SPOT+PERP` basis carry (legging failures, broken-leg flatten slippage, and perp funding). |
| `feraterra_scan_markets` | Live Hyperliquid perpetual (`l2Book` depth-walk) and Polymarket binary / exhaustive `negRisk` slate (`POST /books` equal-share bundle walk) opportunity & execution-drag scanner. |
| `feraterra_simulate_copy_trade` | Empirical `0x` whale & `@username` copy-trade feasibility simulator measuring maker-to-taker fee flips, L2 book-walk slippage, reaction-delay decay (`100ms..60s`), and runnable Python L2 copy-filter synthesis (`runnable_bot_bundle`). |
| `feraterra_capture_ws_tape` | Sub-second live WebSocket L2 order-book + trade-print tape recorder writing deterministic `.trace.jsonl` files for C++23 replay and spread optimization. |
| `feraterra_discover_whales` | Discover real live active Hyperliquid and Polymarket `0x` whales from public venue tapes and leaderboards with account equity and active positions. |
| `feraterra_rank_copyable_whales` | Live Copy-Alpha Whale Leaderboard ranking active Hyperliquid & Polymarket whales by empirical net follower copy PnL (separating copyable swing whales from maker-rebate traps; Ranks `#4+` free, Top 3 unlocked via `$2` 24-Hour Pass). |
| `feraterra_live_alpha_radar` | 24/7 Live Alpha, Whale-Conviction & L2-Dislocation Radar combining net-positive whale entries, L2-walked Polymarket bundle arbs, Hyperliquid funding carry, maker-trap warnings, and `feraterra cockpit` basket export. |
| `feraterra_unlock_info` | Check active license status (`~/.feraterra/license.key`) and return zero-restart `$2` 24-Hour Pro Pass, `$9` 7-Day Pro Pass, `feraterra unlock` CLI, EIP-681 USDC QR SVG, and `$0.25` `x402` USDC options. |

---

## Quick Setup (1-Click Remote HTTP or Local `uvx`)

### Option A: Zero-Install Remote Streamable HTTP (`https://mcp.feraterra.app/mcp`)

Connect **Claude Code** or **Cursor** immediately with zero local install:

```bash
claude mcp add --transport http feraterra https://mcp.feraterra.app/mcp
```

Or in `.cursor/mcp.json`:

```json
{
  "mcpServers": {
    "feraterra": {
      "url": "https://mcp.feraterra.app/mcp"
    }
  }
}
```

### Option B: Local `stdio` via `npx` or `uvx` (Test Your Own Local Python / Rust / Go Bots)

Add to `.cursor/mcp.json` or `claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "feraterra": {
      "command": "npx",
      "args": [
        "-y",
        "mcp-server-feraterra"
      ]
    }
  }
}
```

Or via Python `uvx`:

```json
{
  "mcpServers": {
    "feraterra": {
      "command": "uvx",
      "args": [
        "mcp-server-feraterra"
      ]
    }
  }
}
```

### Option C: Claude Code Local `stdio` CLI

```bash
claude mcp add feraterra -- uvx mcp-server-feraterra
```

### Option D: Local `pip` Install

```bash
pip install mcp-server-feraterra
mcp-server-feraterra
```

---

## Glama MCP Server Listing & Online Inspector

View [`FeraTerra/mcp-server-feraterra` on Glama](https://glama.ai/mcp/servers/FeraTerra/mcp-server-feraterra) to:
- Browse the server's exposed tools, schemas, and quality score.
- Test the server online using the [MCP Inspector](https://glama.ai/mcp/inspector).

## Links

- **Operational Manual & License Activation (`FERATERRA_LICENSE_KEY`):** [https://feraterra.app/docs](https://feraterra.app/docs)
- **Website & Interactive Sandbox:** [https://feraterra.app](https://feraterra.app)
- **Live Hyperliquid & Polymarket `0x` Wallet Audit & Copy-Sim:** [https://feraterra.app/audit](https://feraterra.app/audit)
- **Quickstart Recipes Repository:** [https://github.com/FeraTerra/feraterra-quickstart](https://github.com/FeraTerra/feraterra-quickstart)
- **Free Execution Fee & Slippage Calculators:** [https://feraterra.app/tools](https://feraterra.app/tools)
- **Cursor & Windsurf Extension (Open VSX):** [https://open-vsx.org/extension/FeraTerra/feraterra-quant](https://open-vsx.org/extension/FeraTerra/feraterra-quant)
- **Polymarket Starter Repo:** [https://github.com/FeraTerra/polymarket-paper-trading](https://github.com/FeraTerra/polymarket-paper-trading)
- **Hyperliquid Starter Repo:** [https://github.com/FeraTerra/hyperliquid-backtest-sim](https://github.com/FeraTerra/hyperliquid-backtest-sim)

<!-- mcp-name: io.github.FeraTerra/mcp-server-feraterra -->
