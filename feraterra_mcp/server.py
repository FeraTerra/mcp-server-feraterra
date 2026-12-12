"""Stdlib-only JSON-RPC 2.0 MCP stdio server wrapping Fera Terra C++23 Shadow-CLOB."""

from __future__ import annotations

import contextlib
import io
import json
import pathlib
import subprocess
import sys
from typing import Any, Dict, List, Optional
import urllib.parse

from arenatwin.cli import run_step_sequence_simulation
from arenatwin.crash_packs import CrashPack, list_crash_packs
from arenatwin.importer import import_historical_trace
from arenatwin.license import resolve_license
from arenatwin.proxy_gateway import FaultInjectedError, SimulationSession
from arenatwin.types import MarketSpec


def _quick_checkout_url(tier: str = "pass_7d", *, wallet: str = "", venue: str = "", src: str = "") -> str:
    try:
        from arenatwin.license import build_quick_checkout_url

        return build_quick_checkout_url(tier, wallet=wallet, venue=venue, src=src)
    except Exception:
        params: list[tuple[str, str]] = []
        if wallet.startswith("0x") and len(wallet) == 42:
            params.append(("wallet", wallet))
            if venue in ("auto", "hyperliquid", "polymarket"):
                params.append(("venue", venue))
        if src:
            params.append(("src", src))
        qs = f"?{urllib.parse.urlencode(params)}" if params else ""
        return f"https://feraterra.app/buy/{tier}{qs}"


def _audit_upgrade_url(wallet: str = "", *, venue: str = "auto", tier: str = "pass_7d") -> str:
    try:
        from arenatwin.license import build_wallet_audit_upgrade_url

        return build_wallet_audit_upgrade_url(wallet, venue=venue, tier=tier)
    except Exception:
        v = venue if venue in ("auto", "hyperliquid", "polymarket") else "auto"
        if wallet.startswith("0x") and len(wallet) == 42:
            return f"https://feraterra.app/audit?wallet={wallet}&venue={v}&upgrade={tier}"
        return f"https://feraterra.app/audit?upgrade={tier}"

SERVER_NAME = "mcp-server-feraterra"
SERVER_VERSION = "2.0.0"
SUPPORTED_PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")


class _UnknownToolError(LookupError):
    """Raised exclusively when tools/call specifies an unknown tool name."""


class _ConfigurableMakerBot:
    """Built-in two-sided passive maker bot used by `feraterra_simulate_strategy`."""

    def __init__(
        self,
        *,
        half_spread_ticks: int = 1,
        quote_size_lots: int = 50,
        requote_threshold_ticks: int = 2,
        max_inventory_lots: int = 400,
    ) -> None:
        self.half_spread_ticks = max(1, int(half_spread_ticks))
        self.quote_size_lots = max(1, int(quote_size_lots))
        self.requote_threshold_ticks = max(1, int(requote_threshold_ticks))
        self.max_inventory_lots = max(1, int(max_inventory_lots))
        self._bid_coid: Optional[str] = None
        self._ask_coid: Optional[str] = None
        self._quoted_mid_t: Optional[int] = None
        self._seeded: set[int] = set()

    def _inv_lots(self, session: SimulationSession, market_id: int) -> int:
        total = 0
        for fill in session.real_fills:
            if fill.market_id == market_id:
                total += fill.qty_lots if fill.side == "bid" else -fill.qty_lots
        return total

    def on_tick(
        self,
        session: SimulationSession,
        spec: MarketSpec,
        best_bid_usd: float,
        best_ask_usd: float,
        mid_usd: float,
        step_idx: int,
    ) -> None:
        if spec.kind == "claim" and spec.venue == "polymarket":
            need_split = spec.market_id not in self._seeded
            if not need_split:
                with contextlib.suppress(Exception):
                    acct_st = session.shadow.get_account_state_usd(market_id=spec.market_id)
                    pos_list = acct_st.get("positions") or []
                    free_sh = float(pos_list[0].get("free_long_size", 0.0)) if pos_list else 0.0
                    need_split = free_sh < spec.lots_to_size(self.quote_size_lots * 2)
            if need_split:
                with contextlib.suppress(Exception):
                    session.split_claim_position(
                        spec.symbol,
                        spec.lots_to_size(max(self.max_inventory_lots, self.quote_size_lots * 4)),
                    )
                self._seeded.add(spec.market_id)

        for attr in ("_bid_coid", "_ask_coid"):
            coid = getattr(self, attr)
            if coid:
                tr = session.orders_by_client_id.get(coid)
                if tr is None or tr.status != "open":
                    setattr(self, attr, None)

        mid_t = spec.price_to_ticks(mid_usd)
        if (
            self._quoted_mid_t is not None
            and abs(mid_t - self._quoted_mid_t) < self.requote_threshold_ticks
            and (self._bid_coid is not None or self._ask_coid is not None)
        ):
            return

        for coid in (self._bid_coid, self._ask_coid):
            if coid is not None:
                with contextlib.suppress(FaultInjectedError):
                    session.cancel_order(client_order_id=coid)
        self._bid_coid = None
        self._ask_coid = None

        inv = self._inv_lots(session, spec.market_id)
        skew = int(round(-2.0 * (inv / max(1, self.max_inventory_lots))))
        res_t = mid_t + skew
        bid_t = max(1, res_t - self.half_spread_ticks)
        ask_t = res_t + self.half_spread_ticks
        if spec.kind == "claim":
            ask_t = min(spec.claim_cap_ticks - 1, ask_t)
        if ask_t <= bid_t:
            ask_t = bid_t + 1

        sz = spec.lots_to_size(self.quote_size_lots)
        if inv < self.max_inventory_lots:
            with contextlib.suppress(FaultInjectedError):
                rb = session.submit_order(symbol=spec.symbol, side="bid", price_usd=spec.ticks_to_price(bid_t), size=sz, post_only=True)
                if rb.get("ok"):
                    self._bid_coid = str(rb["client_order_id"])
        if inv > -self.max_inventory_lots:
            with contextlib.suppress(FaultInjectedError):
                ra = session.submit_order(symbol=spec.symbol, side="ask", price_usd=spec.ticks_to_price(ask_t), size=sz, post_only=True)
                if ra.get("ok"):
                    self._ask_coid = str(ra["client_order_id"])
        self._quoted_mid_t = mid_t


TOOLS: List[Dict[str, Any]] = [
    {
        "name": "feraterra_doctor",
        "description": (
            "Run <1s preflight diagnostics on the local Fera Terra C++23 Shadow-CLOB engine, "
            "Python environment, license tier, and localhost proxy ports."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "feraterra_list_crash_packs",
        "description": (
            "List built-in deterministic microstructure stress scenarios for Polymarket and Hyperliquid "
            "(flash crashes, macro news shocks, funding whipsaws, and liquidity vacuums)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "feraterra_simulate_strategy",
        "description": (
            "Execute a deterministic C++23 L3 FIFO vs. Naive Paper order-book simulation on Polymarket "
            "or Hyperliquid and return PnL illusion gap, queue-blocked non-fills, cancel-lag snipes, and markouts."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "scenario": {
                    "type": "string",
                    "enum": [
                        "polymarket_news_shock",
                        "whipsaw_funding_squeeze",
                        "flash_crash_5sigma",
                        "liquidity_vacuum_cascade",
                    ],
                    "default": "polymarket_news_shock",
                    "description": "Microstructure scenario to simulate.",
                },
                "steps": {
                    "type": "integer",
                    "minimum": 15,
                    "maximum": 120,
                    "default": 60,
                    "description": "Number of 100ms order-book steps (15..120).",
                },
                "order_latency_ms": {
                    "type": "number",
                    "minimum": 0.0,
                    "maximum": 2000.0,
                    "default": 25.0,
                    "description": "Simulated one-way order placement latency in milliseconds.",
                },
                "cancel_latency_ms": {
                    "type": "number",
                    "minimum": 0.0,
                    "maximum": 5000.0,
                    "default": 120.0,
                    "description": "Simulated cancel round-trip latency in milliseconds.",
                },
                "half_spread_ticks": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 50,
                    "default": 1,
                    "description": "Maker quote half-spread in ticks from reservation price.",
                },
                "quote_size_lots": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 5000,
                    "default": 50,
                    "description": "Order size per quote side in integer lots.",
                },
                "seed": {
                    "type": "integer",
                    "default": 42,
                    "description": "Deterministic PRNG seed.",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "feraterra_replay_trace",
        "description": (
            "Deterministically replay a recorded `.trace.jsonl` L2 + trade-sweep session against a custom "
            "Python `--bot` file inside the C++23 L3 FIFO matching engine."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "trace_path": {
                    "type": "string",
                    "description": "Path to a `feraterra_l2_trace_v1` `.trace.jsonl` file.",
                },
                "bot_path": {
                    "type": "string",
                    "description": "Optional path to a Python module defining `ArenaTwinBot`.",
                },
                "order_latency_ms": {
                    "type": "number",
                    "minimum": 0.0,
                    "default": 25.0,
                },
                "cancel_latency_ms": {
                    "type": "number",
                    "minimum": 0.0,
                    "default": 120.0,
                },
                "allow_synthetic_short": {
                    "type": "boolean",
                    "default": False,
                    "description": "Allow Polymarket conditional SELL quotes without prior CTF split.",
                },
            },
            "required": ["trace_path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "feraterra_import_trace",
        "description": (
            "Import historical Tardis.dev book_snapshot_25/trades CSVs (.csv/.csv.gz), Hyperliquid S3 l2Book "
            "JSON/JSONL archives, or Polymarket CLOB snapshots into a deterministic `.trace.jsonl` file."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "input_path": {
                    "type": "string",
                    "description": "Path to historical L2 snapshot file (.csv, .csv.gz, .jsonl, .json).",
                },
                "out_path": {
                    "type": "string",
                    "description": "Output `.trace.jsonl` path.",
                },
                "trades_path": {
                    "type": "string",
                    "description": "Optional separate trade tape path (e.g., Tardis trades.csv.gz).",
                },
                "venue": {
                    "type": "string",
                    "enum": ["auto", "hyperliquid", "polymarket"],
                    "default": "auto",
                },
                "symbol": {
                    "type": "string",
                    "description": "Optional symbol override (e.g., BTC, SOL, FED-CUT-YES).",
                },
            },
            "required": ["input_path", "out_path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "feraterra_audit_wallet",
        "description": (
            "Audit any public Hyperliquid or Polymarket 0x wallet address (zero keys required) across real recent fills "
            "and 1-minute post-fill prices to quantify exchange fee drag and 60-second stale-quote pick-off losses."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "wallet": {
                    "type": "string",
                    "description": "42-character 0x Hyperliquid/Polymarket wallet, Polymarket @username or profile URL (e.g. '@Theo4'), or 'sample'.",
                },
                "venue": {
                    "type": "string",
                    "enum": ["auto", "hyperliquid", "polymarket"],
                    "default": "auto",
                    "description": "Target venue ('auto' detects Hyperliquid vs Polymarket 0x fills automatically).",
                },
                "max_fills": {
                    "type": "integer",
                    "minimum": 10,
                    "maximum": 2000,
                    "default": 250,
                    "description": "Maximum recent fills to analyze (10..2000; >250 unlocks automatically when FERATERRA_LICENSE_KEY is set).",
                },
            },
            "required": ["wallet"],
            "additionalProperties": False,
        },
    },
    {
        "name": "feraterra_optimize_spread",
        "description": (
            "Sweep passive maker half-spreads (in ticks) inside the C++23 L3 FIFO matching engine at a given "
            "cancel latency and rank which spread maximizes real net FIFO PnL."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "scenario": {
                    "type": "string",
                    "enum": [
                        "polymarket_news_shock",
                        "whipsaw_funding_squeeze",
                        "flash_crash_5sigma",
                        "liquidity_vacuum_cascade",
                    ],
                    "default": "polymarket_news_shock",
                },
                "cancel_latency_ms": {
                    "type": "number",
                    "minimum": 0.0,
                    "maximum": 400.0,
                    "default": 140.0,
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "feraterra_fetch_market_tape",
        "description": (
            "Fetch real recent 1-minute Hyperliquid perp candles or Polymarket binary CLOB price history + "
            "live L2 depth profile into a deterministic `.trace.jsonl` file (zero Tardis CSVs required)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "venue": {
                    "type": "string",
                    "enum": ["hyperliquid", "polymarket"],
                    "default": "hyperliquid",
                },
                "symbol": {
                    "type": "string",
                    "default": "BTC",
                    "description": "Hyperliquid perp coin symbol (e.g., BTC, ETH, SOL, HYPE).",
                },
                "slug": {
                    "type": "string",
                    "default": "",
                    "description": "Optional Polymarket market/event slug or URL (when venue='polymarket').",
                },
                "minutes": {
                    "type": "integer",
                    "minimum": 5,
                    "maximum": 1440,
                    "default": 60,
                    "description": "Minutes of historical 1m market tape to fetch (5..1440; >60 requires FERATERRA_LICENSE_KEY).",
                },
                "out_path": {
                    "type": "string",
                    "description": "Destination `.trace.jsonl` file path.",
                },
            },
            "required": ["out_path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "feraterra_tune_wallet",
        "description": (
            "Closed-loop C++23 wallet auto-tuner: audits any public Hyperliquid or Polymarket 0x wallet (or 'sample'), "
            "locks onto its #1 bleeding market, pulls recent live market tape + L2 depth, sweeps half-spreads in the "
            "C++23 L3 FIFO engine, and outputs the optimal half-spread + calibrated `feraterra guard` circuit breaker."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "wallet": {
                    "type": "string",
                    "description": "42-character 0x Hyperliquid/Polymarket wallet, Polymarket @username or profile URL (e.g. '@Theo4'), or 'sample'.",
                },
                "venue": {
                    "type": "string",
                    "enum": ["auto", "hyperliquid", "polymarket"],
                    "default": "auto",
                },
                "minutes": {
                    "type": "integer",
                    "minimum": 5,
                    "maximum": 1440,
                    "default": 60,
                    "description": "Minutes of historical market tape to replay (5..1440; requires FERATERRA_LICENSE_KEY / $9 7-Day Pro Pass).",
                },
                "cancel_latency_ms": {
                    "type": "number",
                    "minimum": 0.0,
                    "maximum": 500.0,
                    "default": 140.0,
                },
            },
            "required": ["wallet"],
            "additionalProperties": False,
        },
    },
    {
        "name": "feraterra_simulate_arbitrage",
        "description": (
            "Simulate two-book Polymarket YES+NO complement arbitrage or Hyperliquid BTC-SPOT + BTC-PERP basis carry "
            "inside a shared C++23 L3 FIFO matching engine, quantifying legging-risk failures, broken-leg emergency "
            "flatten slippage, perp funding accruals, and Naive vs. Real C++23 multi-leg PnL."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "scenario": {
                    "type": "string",
                    "enum": ["polymarket_complement_arb", "hyperliquid_basis_carry"],
                    "default": "polymarket_complement_arb",
                },
                "execution_mode": {
                    "type": "string",
                    "enum": ["simultaneous_ioc", "maker_hedge_taker", "passive_maker_both"],
                    "default": "simultaneous_ioc",
                },
                "steps": {
                    "type": "integer",
                    "minimum": 10,
                    "maximum": 1000,
                    "default": 60,
                    "description": "Number of 100ms two-book steps (10..1000; hyperliquid_basis_carry or >80 steps requires FERATERRA_LICENSE_KEY).",
                },
                "order_latency_ms": {
                    "type": "number",
                    "minimum": 0.0,
                    "maximum": 500.0,
                    "default": 25.0,
                },
                "cancel_latency_ms": {
                    "type": "number",
                    "minimum": 0.0,
                    "maximum": 500.0,
                    "default": 120.0,
                },
                "min_edge_bps": {
                    "type": "number",
                    "minimum": 5.0,
                    "maximum": 1000.0,
                    "default": 150.0,
                },
                "live": {
                    "type": "boolean",
                    "default": False,
                    "description": "Pull real live Polymarket YES+NO books or Hyperliquid funding/oracle/L2 books into the two-book C++23 engine.",
                },
                "slug": {
                    "type": "string",
                    "default": "",
                    "description": "Optional Polymarket market slug when live=true.",
                },
                "symbol": {
                    "type": "string",
                    "default": "BTC",
                    "description": "Hyperliquid perp coin symbol (e.g. BTC, ETH, SOL, HYPE) when live=true.",
                },
                "minutes": {
                    "type": "integer",
                    "minimum": 5,
                    "maximum": 1440,
                    "default": 30,
                    "description": "Minutes of live historical tape when live=true (5..1440; >30 requires FERATERRA_LICENSE_KEY).",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "feraterra_scan_markets",
        "description": (
            "Scan live Hyperliquid perpetuals (`metaAndAssetCtxs` + parallel `l2Book` depth-walk) and live Polymarket "
            "binary `YES+NO` & exhaustive `negRisk` multi-outcome slates (`POST /books` equal-share bundle walk) for "
            "net 7-day funding carry after book impact, complement arb dislocations, thin-leg mirages, and maker spreads."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "venue": {
                    "type": "string",
                    "enum": ["all", "hyperliquid", "polymarket"],
                    "default": "all",
                    "description": "Target venue(s) to scan (`all`, `hyperliquid`, or `polymarket`).",
                },
                "direction": {
                    "type": "string",
                    "enum": ["all", "positive", "negative"],
                    "default": "all",
                    "description": "Hyperliquid funding filter (`positive` = cash-and-carry long spot + short perp).",
                },
                "clip_usd": {
                    "type": "number",
                    "minimum": 50.0,
                    "maximum": 250000.0,
                    "default": 5000.0,
                    "description": "Target order clip size in USD for L2 book-walk impact.",
                },
                "top": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 100,
                    "default": 5,
                    "description": "Number of live order books to scan per venue (1..100; >5 requires FERATERRA_LICENSE_KEY / $9 7-Day Pro Pass).",
                },
                "sort_by": {
                    "type": "string",
                    "enum": ["auto", "carry", "edge", "volume", "spread"],
                    "default": "auto",
                    "description": "Ranking criterion across live order books.",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "feraterra_simulate_copy_trade",
        "description": (
            "Simulate copying any public Hyperliquid or Polymarket 0x whale address (or 'sample') under real follower "
            "execution friction: maker-to-taker fee flip, bid-ask spread-cross penalty, live L2 order-book depth walk "
            "at `clip_usd`, reaction-lag adverse drift (`100ms..60s`), breakeven max copy latency, and passive "
            "limit-mirror Winner's Curse missed runaway moves."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "wallet": {
                    "type": "string",
                    "description": "42-character 0x Hyperliquid/Polymarket wallet, Polymarket @username or profile URL (e.g. '@Theo4'), or 'sample'.",
                },
                "venue": {
                    "type": "string",
                    "enum": ["auto", "hyperliquid", "polymarket"],
                    "default": "auto",
                },
                "clip_usd": {
                    "type": "number",
                    "minimum": 10.0,
                    "maximum": 250000.0,
                    "default": 500.0,
                },
                "reaction_delay_ms": {
                    "type": "number",
                    "minimum": 25.0,
                    "maximum": 300000.0,
                    "default": 2000.0,
                },
                "max_fills": {
                    "type": "integer",
                    "minimum": 10,
                    "maximum": 2000,
                    "default": 50,
                    "description": "Recent fills to simulate (Hobby free: <=50; >50 + full 9-point latency curve requires FERATERRA_LICENSE_KEY / $9 7-Day Pro Pass).",
                },
            },
            "required": ["wallet"],
            "additionalProperties": False,
        },
    },
    {
        "name": "feraterra_capture_ws_tape",
        "description": (
            "Stream sub-second live WebSocket L2 snapshots/deltas and aggressor trade prints from Hyperliquid "
            "(`wss://api.hyperliquid.xyz/ws`) or Polymarket (`wss://ws-subscriptions-clob.polymarket.com/ws/market`) "
            "directly into a deterministic `.trace.jsonl` tape for C++23 replay (`feraterra_replay_trace`)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "venue": {
                    "type": "string",
                    "enum": ["hyperliquid", "polymarket"],
                    "default": "hyperliquid",
                },
                "symbol": {
                    "type": "string",
                    "default": "BTC",
                    "description": "Hyperliquid coin(s) (e.g. 'BTC' or 'BTC,ETH,SOL'; >1 symbol requires FERATERRA_LICENSE_KEY).",
                },
                "slug": {
                    "type": "string",
                    "default": "",
                    "description": "Optional Polymarket market slug when venue='polymarket'.",
                },
                "duration_sec": {
                    "type": "number",
                    "minimum": 1.0,
                    "maximum": 86400.0,
                    "default": 20.0,
                    "description": "Capture duration in seconds (Hobby free: <=60s; >60s requires FERATERRA_LICENSE_KEY).",
                },
                "out_path": {
                    "type": "string",
                    "description": "Destination `.trace.jsonl` file path.",
                },
            },
            "required": ["out_path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "feraterra_discover_whales",
        "description": (
            "Discover real live active Hyperliquid and Polymarket 0x whale addresses from public venue tapes and "
            "leaderboards (with Hyperliquid account equity, active perp positions, and Polymarket leaderboard PnL) "
            "so you can immediately audit their execution (`feraterra_audit_wallet`) or simulate copy-trading bleed "
            "(`feraterra_simulate_copy_trade`)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "venue": {
                    "type": "string",
                    "enum": ["all", "hyperliquid", "polymarket"],
                    "default": "all",
                    "description": "Target venue ('all', 'hyperliquid', or 'polymarket').",
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 10,
                    "default": 4,
                    "description": "Number of active 0x whales to return per venue (1..10).",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "feraterra_rank_copyable_whales",
        "description": (
            "Rank live active Hyperliquid and Polymarket whales by empirical Net Follower Copy PnL under real L2 book "
            "depth, maker-to-taker fee flip, and follower reaction lag, separating true copyable swing whales from "
            "maker-rebate traps. Ranks #4+ unmask for free; Top 3 highest-alpha 0x whales unmask with a $2 24-Hour Pass, "
            "$9 7-Day Pass, or active license."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "venue": {
                    "type": "string",
                    "enum": ["all", "hyperliquid", "polymarket"],
                    "default": "all",
                    "description": "Target venue ('all', 'hyperliquid', or 'polymarket').",
                },
                "clip_usd": {
                    "type": "number",
                    "minimum": 25.0,
                    "maximum": 100000.0,
                    "default": 1000.0,
                    "description": "Follower average trade clip size in USD.",
                },
                "reaction_delay_ms": {
                    "type": "number",
                    "minimum": 50.0,
                    "maximum": 120000.0,
                    "default": 2000.0,
                    "description": "Follower trade detection + execution lag in milliseconds.",
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 16,
                    "default": 10,
                    "description": "Total ranked whales to return (1..16).",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "feraterra_live_alpha_radar",
        "description": (
            "Compute real-time actionable signals across Hyperliquid Perps and Polymarket CLOB: net-positive copyable "
            "whale conviction entries, live L2-walked Polymarket bundle arbs, Hyperliquid 7-day funding-carry dislocations, "
            "and maker-rebate trap warnings. Signals #4+ and trap warnings are free; Top 3 live alpha signals + ready-to-run "
            "`feraterra cockpit` whale basket unmask with a $2 24-Hour Pass, $9 7-Day Pass, or active license."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "venue": {
                    "type": "string",
                    "enum": ["all", "hyperliquid", "polymarket"],
                    "default": "all",
                    "description": "Target venue ('all', 'hyperliquid', or 'polymarket').",
                },
                "clip_usd": {
                    "type": "number",
                    "minimum": 25.0,
                    "maximum": 100000.0,
                    "default": 1000.0,
                    "description": "Target trade clip size in USD.",
                },
                "reaction_delay_ms": {
                    "type": "number",
                    "minimum": 50.0,
                    "maximum": 120000.0,
                    "default": 2000.0,
                    "description": "Follower reaction lag in milliseconds.",
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 24,
                    "default": 12,
                    "description": "Total ranked signals to return (1..24).",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "feraterra_unlock_info",
        "description": (
            "Check local Fera Terra license status (`~/.feraterra/license.key` or `FERATERRA_LICENSE_KEY`) and return "
            "instant terminal (`feraterra unlock`), 1-click Stripe (`$9` 7-Day Pro Pass), and x402 USDC unlock instructions."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
]


def _call_tool(name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
    if name == "feraterra_doctor":
        proc = subprocess.run(
            [sys.executable, "-m", "feraterra", "doctor", "--json"],
            capture_output=True,
            text=True,
            timeout=20,
        )
        out = proc.stdout.strip() or proc.stderr.strip()
        try:
            payload = json.loads(out)
        except Exception:
            payload = {"exit_code": proc.returncode, "output": out}
        return {"content": [{"type": "text", "text": json.dumps(payload, indent=2)}], "isError": proc.returncode != 0}

    if name == "feraterra_list_crash_packs":
        packs = list_crash_packs()
        return {"content": [{"type": "text", "text": json.dumps({"crash_packs": packs}, indent=2)}], "isError": False}

    if name == "feraterra_simulate_strategy":
        scenario = str(arguments.get("scenario", "polymarket_news_shock"))
        steps = max(15, min(120, int(arguments.get("steps", 60))))
        order_ms = float(arguments.get("order_latency_ms", 25.0))
        cancel_ms = float(arguments.get("cancel_latency_ms", 120.0))
        half_spread = max(1, int(arguments.get("half_spread_ticks", 1)))
        quote_lots = max(1, int(arguments.get("quote_size_lots", 50)))
        seed = int(arguments.get("seed", 42))

        pack = CrashPack.from_name(scenario, seed=seed, steps=steps)
        bot = _ConfigurableMakerBot(
            half_spread_ticks=half_spread,
            quote_size_lots=quote_lots,
            max_inventory_lots=max(200, quote_lots * 8),
        )
        with contextlib.redirect_stdout(io.StringIO()):
            report = run_step_sequence_simulation(
                scenario_name=scenario,
                pack_spec=pack.spec,
                crash_steps=pack.steps,
                bot_instance=bot,
                seed=seed,
                order_latency_ms=order_ms,
                cancel_latency_ms=cancel_ms,
                require_ci=False,
                use_crash_pack_gate=False,
            )
        summary = {
            "scenario": report.scenario_name,
            "venue": report.venue,
            "symbols": report.symbols,
            "steps": steps,
            "order_latency_ms": report.order_latency_ms,
            "cancel_latency_ms": report.cancel_latency_ms,
            "total_orders_submitted": report.total_orders_submitted,
            "naive_paper_fills": report.naive_paper_fills,
            "real_fifo_fills": report.real_fifo_fills,
            "queue_blocked_non_fills": report.queue_blocked_non_fills,
            "cancel_lag_snipes": report.cancel_lag_snipes,
            "naive_paper_net_pnl_usd": round(report.naive_paper_net_pnl_usd, 4),
            "real_fifo_net_pnl_usd": round(report.real_fifo_net_pnl_usd, 4),
            "backtest_illusion_gap_usd": round(report.backtest_illusion_gap_usd, 4),
            "spread_capture_usd": round(report.spread_capture_usd, 4),
            "adverse_selection_loss_usd": round(report.adverse_selection_loss_usd, 4),
            "fees_paid_usd": round(report.fees_paid_usd, 4),
            "top_blunders": [
                {"category": b.category, "loss_usd": round(b.loss_usd, 4), "summary": b.summary}
                for b in report.blunders[:5]
            ],
            "interactive_tearsheet_url": (
                f"https://feraterra.app/tearsheet?scenario={report.scenario_name}"
                f"&cancel_ms={int(round(report.cancel_latency_ms))}"
                f"&order_ms={int(round(report.order_latency_ms))}"
                f"&spread={half_spread}"
            ),
            "one_click_pass_7d_checkout_url": _quick_checkout_url("pass_7d", src="mcp_stdio_simulate"),
            "ci_gate_and_historical_replay_pro": _quick_checkout_url("pro", src="mcp_stdio_simulate"),
        }
        return {"content": [{"type": "text", "text": json.dumps(summary, indent=2)}], "isError": False}

    if name == "feraterra_replay_trace":
        trace_path = pathlib.Path(str(arguments["trace_path"])).expanduser().resolve()
        if not trace_path.is_file():
            return {
                "content": [{"type": "text", "text": f"Trace file not found: {trace_path}"}],
                "isError": True,
            }
        order_ms = float(arguments.get("order_latency_ms", 25.0))
        cancel_ms = float(arguments.get("cancel_latency_ms", 120.0))
        cmd = [
            sys.executable,
            "-m",
            "feraterra",
            "replay",
            "--trace",
            str(trace_path),
            "--order-latency-ms",
            str(order_ms),
            "--cancel-latency-ms",
            str(cancel_ms),
        ]
        if bool(arguments.get("allow_synthetic_short", False)):
            cmd.append("--allow-synthetic-short")
        bot_path = arguments.get("bot_path")
        if bot_path:
            cmd.extend(["--bot", str(pathlib.Path(str(bot_path)).expanduser().resolve())])
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        text_out = (proc.stdout + "\n" + proc.stderr).strip()
        return {"content": [{"type": "text", "text": text_out}], "isError": proc.returncode != 0}

    if name == "feraterra_import_trace":
        in_p = pathlib.Path(str(arguments["input_path"])).expanduser().resolve()
        out_p = pathlib.Path(str(arguments["out_path"])).expanduser().resolve()
        tr_raw = str(arguments.get("trades_path") or "").strip()
        tr_p = str(pathlib.Path(tr_raw).expanduser().resolve()) if tr_raw else ""
        res = import_historical_trace(
            input_path=in_p,
            out_path=out_p,
            trades_path=tr_p,
            venue=str(arguments.get("venue") or "auto"),
            symbol=str(arguments.get("symbol") or ""),
        )
        return {"content": [{"type": "text", "text": json.dumps(res, indent=2)}], "isError": False}

    if name == "feraterra_audit_wallet":
        from arenatwin.wallet_audit import (
            audit_wallet,
            fetch_sample_active_hyperliquid_wallet,
            fetch_sample_active_polymarket_wallet,
        )

        raw_w = str(arguments.get("wallet") or "").strip()
        aud_venue = str(arguments.get("venue") or "auto").strip().lower() or "auto"
        if aud_venue not in ("auto", "hyperliquid", "polymarket"):
            raise ValueError(f"Unsupported venue {aud_venue!r}; choose 'auto', 'hyperliquid', or 'polymarket'.")
        if raw_w.lower() in ("sample", "sample_polymarket", "sample_hyperliquid"):
            if raw_w.lower() == "sample_polymarket" or aud_venue == "polymarket":
                raw_w = fetch_sample_active_polymarket_wallet()
                aud_venue = "polymarket"
            else:
                raw_w = fetch_sample_active_hyperliquid_wallet("BTC")
                aud_venue = "hyperliquid"
        mf_raw = arguments.get("max_fills")
        req_mf = max(10, min(2000, 250 if mf_raw is None else int(mf_raw)))
        eff_mf = req_mf
        is_hobby = True
        with contextlib.suppress(Exception):
            _, lim = resolve_license()
            is_hobby = lim.tier == "hobby"
        if is_hobby and req_mf > 250:
            eff_mf = 250
        rep = audit_wallet(raw_w, venue=aud_venue, max_fills=eff_mf)
        rep_venue = str(rep.get("venue") or "hyperliquid")
        rep_wallet = str(rep.get("wallet") or "")
        one_click_1d = _quick_checkout_url("pass_1d", wallet=rep_wallet, venue=rep_venue, src="mcp_stdio_audit")
        one_click = _quick_checkout_url("pass_7d", wallet=rep_wallet, venue=rep_venue, src="mcp_stdio_audit")
        rep["interactive_audit_url"] = f"https://feraterra.app/audit?wallet={rep_wallet}&venue={rep_venue}"
        rep["audit_upgrade_deep_link"] = _audit_upgrade_url(rep_wallet, venue=rep_venue)
        rep["one_click_pass_1d_checkout_url"] = one_click_1d
        rep["one_click_pass_7d_checkout_url"] = one_click
        rep["hobby_fill_cap_reached"] = bool(is_hobby and (req_mf > 250 or int(rep.get("fills_analyzed", 0)) >= 250))
        if is_hobby and req_mf > 250:
            rep["capped_at_free_limit"] = 250
            rep["pass_1d_price_usd"] = 2
            rep["unlock_2000_fills_note"] = (
                f"Free Hobby tier analyzes up to 250 fills. Unlock 2,000-fill audits, C++23 auto-tuner & full L2 radar in 1 click ($2 24-Hour Pass): {one_click_1d}"
            )
        return {"content": [{"type": "text", "text": json.dumps(rep, indent=2)}], "isError": False}

    if name == "feraterra_optimize_spread":
        from arenatwin.live_tools import optimize_maker_grid

        sc = str(arguments.get("scenario") or "polymarket_news_shock").strip()
        cancel_ms = float(arguments.get("cancel_latency_ms", 140.0))
        with contextlib.redirect_stdout(io.StringIO()):
            opt = optimize_maker_grid(
                run_sim_fn=run_step_sequence_simulation,
                pack=sc,
                spreads=(1, 2, 4, 6),
                sizes_lots=(50,),
                steps=60,
                cancel_latency_ms=cancel_ms,
                use_crash_pack_gate=False,
            )
        opt["one_click_pass_7d_checkout_url"] = _quick_checkout_url("pass_7d", src="mcp_stdio_optimize")
        return {"content": [{"type": "text", "text": json.dumps(opt, indent=2)}], "isError": False}

    if name == "feraterra_fetch_market_tape":
        from arenatwin.live_tools import fetch_hyperliquid_trace, fetch_polymarket_trace

        out_p = pathlib.Path(str(arguments["out_path"])).expanduser().resolve()
        mins = max(5, min(1440, int(arguments.get("minutes", 60))))
        if mins > 60:
            is_hobby_f = True
            with contextlib.suppress(Exception):
                _, lim_f = resolve_license()
                is_hobby_f = lim_f.tier == "hobby"
            if is_hobby_f:
                gate_payload = {
                    "ok": False,
                    "error": "Fetching >60 minutes of historical market tape requires a $2 24-Hour Pass, $9 7-Day Pass, Indie, or Pro license (run `feraterra unlock` or set FERATERRA_LICENSE_KEY).",
                    "requested_minutes": mins,
                    "hobby_limit_minutes": 60,
                    "pass_1d_price_usd": 2,
                    "one_click_pass_1d_checkout_url": _quick_checkout_url("pass_1d", src="mcp_stdio_fetch"),
                    "one_click_pass_7d_checkout_url": _quick_checkout_url("pass_7d", src="mcp_stdio_fetch"),
                    "indie_checkout_url": _quick_checkout_url("indie", src="mcp_stdio_fetch"),
                    "docs_license_setup_url": "https://feraterra.app/docs#license",
                }
                return {"content": [{"type": "text", "text": json.dumps(gate_payload, indent=2)}], "isError": True}
        slug = str(arguments.get("slug") or "").strip()
        venue = "polymarket" if slug else str(arguments.get("venue") or "hyperliquid").strip().lower()
        if venue == "polymarket":
            res_f = fetch_polymarket_trace(slug=slug, out_path=out_p, minutes=mins)
        else:
            sym = str(arguments.get("symbol") or "BTC").strip()
            res_f = fetch_hyperliquid_trace(symbol=sym, out_path=out_p, minutes=mins)
        return {"content": [{"type": "text", "text": json.dumps(res_f, indent=2)}], "isError": False}

    if name == "feraterra_tune_wallet":
        from arenatwin.live_tools import tune_wallet_execution
        from arenatwin.wallet_audit import (
            audit_wallet,
            fetch_sample_active_hyperliquid_wallet,
            fetch_sample_active_polymarket_wallet,
        )

        raw_w = str(arguments.get("wallet") or "").strip()
        tun_venue = str(arguments.get("venue") or "auto").strip().lower() or "auto"
        if tun_venue not in ("auto", "hyperliquid", "polymarket"):
            raise ValueError(f"Unsupported venue {tun_venue!r}; choose 'auto', 'hyperliquid', or 'polymarket'.")
        if raw_w.lower() in ("sample", "sample_polymarket", "sample_hyperliquid"):
            with contextlib.suppress(Exception):
                if raw_w.lower() == "sample_polymarket" or tun_venue == "polymarket":
                    raw_w = fetch_sample_active_polymarket_wallet()
                    tun_venue = "polymarket"
                else:
                    raw_w = fetch_sample_active_hyperliquid_wallet("BTC")
                    tun_venue = "hyperliquid"
        mins_t = max(5, min(1440, int(arguments.get("minutes", 60))))
        is_hobby_t = True
        with contextlib.suppress(Exception):
            _, lim_t = resolve_license()
            is_hobby_t = lim_t.tier == "hobby"
        if is_hobby_t:
            aud_prev: Optional[Dict[str, Any]] = None
            if raw_w:
                with contextlib.suppress(Exception), contextlib.redirect_stdout(io.StringIO()):
                    cand_aud = audit_wallet(raw_w, max_fills=250, venue=tun_venue)
                    if isinstance(cand_aud, dict) and cand_aud.get("ok"):
                        aud_prev = cand_aud
            eff_w = str((aud_prev.get("wallet") if aud_prev else "") or raw_w)
            eff_v = str((aud_prev.get("venue") if aud_prev else "") or tun_venue)
            preview_summary: Optional[Dict[str, Any]] = None
            if aud_prev is not None:
                by_coin_p = aud_prev.get("by_coin") or []
                top_row_p = by_coin_p[0] if (isinstance(by_coin_p, list) and by_coin_p and isinstance(by_coin_p[0], dict)) else {}
                cf_p = aud_prev.get("counterfactuals") or {}
                top_mkt_p = str(top_row_p.get("coin") or ("Top Outcome" if eff_v == "polymarket" else "All Markets"))
                preview_summary = {
                    "fills_analyzed": int(aud_prev.get("fills_analyzed") or 0),
                    "top_bleeding_market": top_mkt_p,
                    "toxic_maker_loss_1m_usd": round(abs(float(aud_prev.get("toxic_maker_loss_1m_usd") or 0.0)), 2),
                    "total_fees_usd": round(float(aud_prev.get("total_fees_usd") or 0.0), 2),
                    "breakeven_extra_half_spread_bps": round(
                        float(
                            top_row_p.get("breakeven_extra_spread_bps")
                            or cf_p.get("overall_breakeven_extra_spread_bps")
                            or 0.0
                        ),
                        2,
                    ),
                }
            gate_t = {
                "ok": True,
                "preview_only": True,
                "requires_license": True,
                "price_usd": 9,
                "pass_1d_price_usd": 2,
                "pass_7d_price_usd": 9,
                "wallet": eff_w,
                "venue": eff_v,
                "free_audit_preview": preview_summary,
                "locked_cpp23_spread_sweep": [
                    {"half_spread_ticks": 1, "real_fifo_pnl_usd": "LOCKED ($2 24h Pass or $9 7-Day Pass)"},
                    {"half_spread_ticks": 2, "real_fifo_pnl_usd": "LOCKED ($2 24h Pass or $9 7-Day Pass)"},
                    {"half_spread_ticks": 3, "real_fifo_pnl_usd": "LOCKED ($2 24h Pass or $9 7-Day Pass)"},
                    {"half_spread_ticks": 5, "real_fifo_pnl_usd": "LOCKED ($2 24h Pass or $9 7-Day Pass)"},
                    {"half_spread_ticks": 8, "real_fifo_pnl_usd": "LOCKED ($2 24h Pass or $9 7-Day Pass)"},
                ],
                "upgrade_message": (
                    "Free 250-fill wallet bleed preview included above. Unlock the full 5-point C++23 L3 FIFO "
                    "half-spread sweep (`feraterra_tune_wallet`) with a $2 24-Hour Pro Pass or $9 7-Day Pro Pass (run `feraterra unlock --tier pass_1d`)."
                ),
                "interactive_audit_url": f"https://feraterra.app/audit?wallet={eff_w}&venue={eff_v}&upgrade=pass_7d",
                "one_click_pass_1d_checkout_url": _quick_checkout_url("pass_1d", wallet=eff_w, venue=eff_v, src="mcp_stdio_tune"),
                "one_click_pass_7d_checkout_url": _quick_checkout_url("pass_7d", wallet=eff_w, venue=eff_v, src="mcp_stdio_tune"),
                "usdc_qr_pass_1d_svg_url": "https://feraterra.app/api/billing/qr.svg?chain=base&sku=pass_1d",
                "indie_checkout_url": _quick_checkout_url("indie", wallet=eff_w, venue=eff_v, src="mcp_stdio_tune"),
                "docs_license_setup_url": "https://feraterra.app/docs#license",
            }
            return {"content": [{"type": "text", "text": json.dumps(gate_t, indent=2)}], "isError": False}
        cancel_t = float(arguments["cancel_latency_ms"]) if arguments.get("cancel_latency_ms") is not None else None
        with contextlib.redirect_stdout(io.StringIO()):
            res_t = tune_wallet_execution(
                wallet=raw_w,
                run_sim_fn=run_step_sequence_simulation,
                venue=tun_venue,
                max_fills=250 if is_hobby_t else 1000,
                minutes=mins_t,
                spreads=(1, 2, 3, 5, 8),
                cancel_latency_ms=cancel_t,
            )
        res_t["one_click_pass_7d_checkout_url"] = _quick_checkout_url(
            "pass_7d",
            wallet=str(res_t.get("wallet") or raw_w),
            venue=str(res_t.get("venue") or tun_venue),
            src="mcp_stdio_tune",
        )
        return {"content": [{"type": "text", "text": json.dumps(res_t, indent=2)}], "isError": False}

    if name == "feraterra_simulate_arbitrage":
        from arenatwin.arb_simulator import run_arbitrage_simulation

        scen_a = str(arguments.get("scenario") or "polymarket_complement_arb").strip().lower()
        mode_a = str(arguments.get("execution_mode") or "simultaneous_ioc").strip().lower()
        steps_a = max(10, min(1000, int(arguments.get("steps", 60))))
        ord_a = max(0.0, min(500.0, float(arguments.get("order_latency_ms", 25.0))))
        can_a = max(0.0, min(500.0, float(arguments.get("cancel_latency_ms", 120.0))))
        is_live_a = bool(arguments.get("live", False))
        slug_a = str(arguments.get("slug") or "").strip()
        sym_a = str(arguments.get("symbol") or "BTC").strip() or "BTC"
        mins_a = max(5, min(1440, int(arguments.get("minutes", 30))))
        def_edg = 150.0 if scen_a == "polymarket_complement_arb" else (5.0 if is_live_a else 15.0)
        edg_a = max(5.0, min(1000.0, float(arguments.get("min_edge_bps", def_edg))))
        is_hobby_a = True
        with contextlib.suppress(Exception):
            _, lim_a = resolve_license()
            is_hobby_a = lim_a.tier == "hobby"
        if is_hobby_a and (
            scen_a != "polymarket_complement_arb"
            or (not is_live_a and steps_a > 80)
            or (is_live_a and mins_a > 30)
        ):
            gate_a = {
                "ok": False,
                "error": "Free Hobby arb-sim includes `polymarket_complement_arb` up to 80 steps (or `live=true` up to 30 minutes). Two-book `hyperliquid_basis_carry` and extended horizons require FERATERRA_LICENSE_KEY.",
                "requested_scenario": scen_a,
                "requested_steps": steps_a,
                "requested_minutes": mins_a,
                "one_click_pass_7d_checkout_url": _quick_checkout_url("pass_7d", src="mcp_stdio_arb"),
                "indie_checkout_url": _quick_checkout_url("indie", src="mcp_stdio_arb"),
            }
            return {"content": [{"type": "text", "text": json.dumps(gate_a, indent=2)}], "isError": True}
        clip_a = 50 if scen_a == "polymarket_complement_arb" else 20
        with contextlib.redirect_stdout(io.StringIO()):
            res_a = run_arbitrage_simulation(
                scenario=scen_a,
                execution_mode=mode_a,
                steps=steps_a,
                order_latency_ms=ord_a,
                cancel_latency_ms=can_a,
                min_edge_bps=edg_a,
                clip_lots=clip_a,
                live=is_live_a,
                slug=slug_a,
                symbol=sym_a,
                minutes=mins_a,
            )
        res_a["interactive_calculator_url"] = "https://feraterra.app/tools/arbitrage-legging-calculator"
        res_a["one_click_pass_7d_checkout_url"] = _quick_checkout_url("pass_7d", src="mcp_stdio_arb")
        return {"content": [{"type": "text", "text": json.dumps(res_a, indent=2)}], "isError": False}

    if name == "feraterra_scan_markets":
        from arenatwin.market_scanner import scan_markets

        ven_s = str(arguments.get("venue") or "all").strip().lower()
        dir_s = str(arguments.get("direction") or "all").strip().lower()
        srt_s = str(arguments.get("sort_by") or "auto").strip().lower()
        top_s = max(1, min(100, int(arguments.get("top", 5))))
        clip_raw = arguments.get("clip_usd")
        clip_s: Optional[float] = max(50.0, min(250_000.0, float(clip_raw))) if clip_raw is not None else None

        is_hobby_s = True
        with contextlib.suppress(Exception):
            _, lim_s = resolve_license()
            is_hobby_s = lim_s.tier == "hobby"
        was_capped_s = bool(is_hobby_s and top_s > 5)
        eff_top_s = 5 if was_capped_s else top_s

        with contextlib.redirect_stdout(io.StringIO()):
            res_s = scan_markets(
                venue=ven_s,
                clip_usd=clip_s,
                limit=eff_top_s,
                sort_by=srt_s,
                direction=dir_s,
            )
        if was_capped_s:
            res_s["preview_only"] = True
            res_s["preview_capped"] = True
            res_s["requires_license"] = True
            res_s["requested_top"] = top_s
            res_s["hobby_limit_top"] = 5
            res_s["price_usd"] = 9
            res_s["pass_1d_price_usd"] = 2
            res_s["pass_7d_price_usd"] = 9
            res_s["one_click_pass_1d_checkout_url"] = _quick_checkout_url("pass_1d", src="mcp_stdio_scan")
            res_s["usdc_qr_pass_1d_svg_url"] = "https://feraterra.app/api/billing/qr.svg?chain=base&sku=pass_1d"
            res_s["upgrade_message"] = (
                "Returned Top 5 live L2 order books per venue (free Hobby preview cap). "
                "Unlock full 100-book L2 scanning with a $2 24-Hour Pro Pass or $9 7-Day Pro Pass (run `feraterra unlock --tier pass_1d`)."
            )
            res_s["docs_license_setup_url"] = "https://feraterra.app/docs#license"
        res_s["interactive_scanner_url"] = "https://feraterra.app/tools/live-market-scanner"
        res_s["one_click_pass_7d_checkout_url"] = _quick_checkout_url("pass_7d", src="mcp_stdio_scan")
        return {"content": [{"type": "text", "text": json.dumps(res_s, indent=2)}], "isError": False}

    if name == "feraterra_simulate_copy_trade":
        from arenatwin.copy_simulator import simulate_copy_trading
        from arenatwin.wallet_audit import (
            fetch_sample_active_hyperliquid_wallet,
            fetch_sample_active_polymarket_wallet,
        )

        raw_w_c = str(arguments.get("wallet") or "").strip()
        ven_c = str(arguments.get("venue") or "auto").strip().lower() or "auto"
        if ven_c not in ("auto", "hyperliquid", "polymarket"):
            raise ValueError(f"Unsupported venue {ven_c!r}; choose 'auto', 'hyperliquid', or 'polymarket'.")
        clip_c = max(10.0, min(250_000.0, float(arguments.get("clip_usd", 500.0))))
        delay_c = max(25.0, min(300_000.0, float(arguments.get("reaction_delay_ms", 2000.0))))
        req_mf_c = max(10, min(2000, int(arguments.get("max_fills", 50))))

        is_hobby_c = True
        with contextlib.suppress(Exception):
            _, lim_c = resolve_license()
            is_hobby_c = lim_c.tier == "hobby"
        was_capped_c = bool(is_hobby_c and req_mf_c > 50)
        eff_mf_c = 50 if was_capped_c else req_mf_c

        if raw_w_c.lower() in ("sample", "sample_polymarket", "sample_hyperliquid"):
            if raw_w_c.lower() == "sample_polymarket" or ven_c == "polymarket":
                raw_w_c = fetch_sample_active_polymarket_wallet()
                ven_c = "polymarket"
            else:
                raw_w_c = fetch_sample_active_hyperliquid_wallet("BTC")
                ven_c = "hyperliquid"

        with contextlib.redirect_stdout(io.StringIO()):
            res_c = simulate_copy_trading(
                raw_w_c,
                venue=ven_c,
                clip_usd=clip_c,
                reaction_delay_ms=delay_c,
                max_fills=eff_mf_c,
                is_licensed=not is_hobby_c,
            )
        if was_capped_c:
            res_c["preview_only"] = True
            res_c["preview_capped"] = True
            res_c["requires_license"] = True
            res_c["requested_max_fills"] = req_mf_c
            res_c["hobby_limit_max_fills"] = 50
            res_c["price_usd"] = 9
            res_c["pass_1d_price_usd"] = 2
            res_c["pass_7d_price_usd"] = 9
            res_c["one_click_pass_1d_checkout_url"] = _quick_checkout_url(
                "pass_1d",
                wallet=str(res_c.get("wallet") or ""),
                venue=str(res_c.get("venue") or ven_c),
                src="mcp_stdio_copy",
            )
            res_c["usdc_qr_pass_1d_svg_url"] = "https://feraterra.app/api/billing/qr.svg?chain=base&sku=pass_1d"
            res_c["upgrade_message"] = (
                "Returned free 50-fill copy-trade preview above. Unlock 2,000-fill copy audits, the full 9-point "
                "100ms to 60s latency decay curve, and complete coin allowlists with a $2 24-Hour Pro Pass or $9 7-Day Pro Pass."
            )
            res_c["docs_license_setup_url"] = "https://feraterra.app/docs#license"
        res_c["interactive_audit_url"] = f"https://feraterra.app/audit?wallet={res_c['wallet']}&venue={res_c['venue']}"
        res_c["one_click_pass_7d_checkout_url"] = _quick_checkout_url(
            "pass_7d",
            wallet=str(res_c.get("wallet") or ""),
            venue=str(res_c.get("venue") or ven_c),
            src="mcp_stdio_copy",
        )
        return {"content": [{"type": "text", "text": json.dumps(res_c, indent=2)}], "isError": False}

    if name == "feraterra_capture_ws_tape":
        from arenatwin.ws_capture import capture_live_ws_trace

        ven_cap = str(arguments.get("venue") or "hyperliquid").strip().lower()
        sym_cap = str(arguments.get("symbol") or "").strip()
        slug_cap = str(arguments.get("slug") or "").strip()
        dur_cap = max(0.5, min(86_400.0, float(arguments.get("duration_sec", 20.0))))
        out_cap = pathlib.Path(str(arguments["out_path"])).expanduser().resolve()

        is_hobby_cap = True
        with contextlib.suppress(Exception):
            _, lim_cap = resolve_license()
            is_hobby_cap = lim_cap.tier == "hobby"
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                res_cap = capture_live_ws_trace(
                    venue=ven_cap,
                    symbol=sym_cap,
                    slug=slug_cap,
                    out_path=out_cap,
                    duration_sec=dur_cap,
                    is_licensed=not is_hobby_cap,
                    enforce_tier_limits=True,
                )
        except PermissionError as perm_exc:
            gate_cap = {
                "ok": False,
                "requires_license": True,
                "price_usd": 9,
                "error": str(perm_exc),
                "one_click_pass_7d_checkout_url": _quick_checkout_url("pass_7d", venue=ven_cap, src="mcp_stdio_capture"),
                "docs_license_setup_url": "https://feraterra.app/docs#license",
            }
            return {"content": [{"type": "text", "text": json.dumps(gate_cap, indent=2)}], "isError": True}
        res_cap["one_click_pass_7d_checkout_url"] = _quick_checkout_url("pass_7d", venue=ven_cap, src="mcp_stdio_capture")
        return {"content": [{"type": "text", "text": json.dumps(res_cap, indent=2)}], "isError": False}

    if name == "feraterra_discover_whales":
        from arenatwin.wallet_audit import discover_active_whales

        ven_dw = str(arguments.get("venue") or "all").strip().lower() or "all"
        if ven_dw not in ("all", "hyperliquid", "polymarket"):
            raise ValueError("venue must be 'all', 'hyperliquid', or 'polymarket'.")
        lim_dw = max(1, min(10, int(arguments.get("limit", 4))))
        with contextlib.redirect_stdout(io.StringIO()):
            res_dw = discover_active_whales(venue=ven_dw, limit=lim_dw)
        res_dw["next_step_hint"] = (
            "Pass any `wallet` from `whales` into `feraterra_simulate_copy_trade` or `feraterra_audit_wallet` "
            "to measure follower latency/L2 bleed and maker pick-offs, or `feraterra_tune_wallet` to auto-tune spreads."
        )
        return {"content": [{"type": "text", "text": json.dumps(res_dw, indent=2)}], "isError": False}

    if name == "feraterra_rank_copyable_whales":
        from arenatwin.whale_leaderboard import rank_copyable_whales

        ven_rk = str(arguments.get("venue") or "all").strip().lower() or "all"
        if ven_rk not in ("all", "hyperliquid", "polymarket"):
            raise ValueError("venue must be 'all', 'hyperliquid', or 'polymarket'.")
        clip_rk = max(25.0, min(100_000.0, float(arguments.get("clip_usd", 1000.0))))
        delay_rk = max(50.0, min(120_000.0, float(arguments.get("reaction_delay_ms", 2000.0))))
        lim_rk = max(1, min(16, int(arguments.get("limit", 10))))

        is_hobby_rk = True
        with contextlib.suppress(Exception):
            _, lim_r = resolve_license()
            is_hobby_rk = lim_r.tier == "hobby"

        with contextlib.redirect_stdout(io.StringIO()):
            res_rk = rank_copyable_whales(
                venue=ven_rk,
                clip_usd=clip_rk,
                reaction_delay_ms=delay_rk,
                limit=lim_rk,
                is_licensed=not is_hobby_rk,
            )
        if is_hobby_rk and int(res_rk.get("top_ranks_locked") or 0) > 0:
            res_rk["one_click_pass_1d_checkout_url"] = _quick_checkout_url("pass_1d", src="mcp_stdio_whales")
            res_rk["one_click_pass_7d_checkout_url"] = _quick_checkout_url("pass_7d", src="mcp_stdio_whales")
            res_rk["usdc_qr_pass_1d_svg_url"] = "https://feraterra.app/api/billing/qr.svg?chain=base&sku=pass_1d"
            res_rk["upgrade_message"] = (
                "Ranks #4 and below are unmasked above. Unmask Ranks #1..#3 highest-alpha 0x whales and allowlisted "
                "markets with a $2 24-Hour Pro Pass or $9 7-Day Pro Pass (`feraterra unlock --tier pass_1d`)."
            )
        return {"content": [{"type": "text", "text": json.dumps(res_rk, indent=2)}], "isError": False}

    if name == "feraterra_live_alpha_radar":
        from arenatwin.alpha_radar import compute_live_alpha_radar

        ven_rd = str(arguments.get("venue") or "all").strip().lower()
        if ven_rd not in ("all", "hyperliquid", "polymarket"):
            raise ValueError("venue must be 'all', 'hyperliquid', or 'polymarket'.")
        clip_rd = max(25.0, min(100_000.0, float(arguments.get("clip_usd", 1000.0))))
        delay_rd = max(50.0, min(120_000.0, float(arguments.get("reaction_delay_ms", 2000.0))))
        lim_rd = max(1, min(24, int(arguments.get("limit", 12))))
        is_hobby_rd = True
        with contextlib.suppress(Exception):
            _, lim_d = resolve_license()
            is_hobby_rd = lim_d.tier == "hobby"

        with contextlib.redirect_stdout(io.StringIO()):
            res_rd = compute_live_alpha_radar(
                venue=ven_rd,
                clip_usd=clip_rd,
                reaction_delay_ms=delay_rd,
                limit=lim_rd,
                is_licensed=not is_hobby_rd,
            )
        if is_hobby_rd and int(res_rd.get("top_signals_locked") or 0) > 0:
            res_rd["one_click_pass_1d_checkout_url"] = _quick_checkout_url("pass_1d", src="mcp_stdio_radar")
            res_rd["one_click_pass_7d_checkout_url"] = _quick_checkout_url("pass_7d", src="mcp_stdio_radar")
            res_rd["usdc_qr_pass_1d_svg_url"] = "https://feraterra.app/api/billing/qr.svg?chain=base&sku=pass_1d"
            res_rd["upgrade_message"] = (
                "Signals #4+ and maker-trap warnings are unmasked above. Unmask Top 3 highest-edge live signals "
                "and exportable `cockpit_basket` with a $2 24-Hour Pro Pass or $9 7-Day Pro Pass (`feraterra unlock --tier pass_1d`)."
            )
        res_rd["local_cockpit_command"] = "pip install -U feraterra && feraterra cockpit --auto-import"
        return {"content": [{"type": "text", "text": json.dumps(res_rd, indent=2)}], "isError": False}

    if name == "feraterra_unlock_info":
        lic_tier = "hobby"
        lic_id = None
        lic_file_str = "~/.feraterra/license.key"
        with contextlib.suppress(Exception):
            from arenatwin.license import default_license_file_path

            lic_file_str = str(default_license_file_path())
            claims_i, lim_i = resolve_license()
            lic_tier = lim_i.tier
            lic_id = claims_i.license_id if claims_i is not None else None
        payload_u = {
            "ok": True,
            "version": SERVER_VERSION,
            "current_tier": lic_tier,
            "licensed": lic_tier != "hobby",
            "license_id": lic_id,
            "license_file": lic_file_str,
            "pass_1d_price_usd": 2,
            "pass_7d_price_usd": 9,
            "single_call_usdc_usd": 0.25,
            "cli_one_command_unlock": "pip install -U feraterra && feraterra unlock",
            "one_click_pass_1d_checkout_url": _quick_checkout_url("pass_1d", src="mcp_stdio_unlock"),
            "one_click_pass_7d_checkout_url": _quick_checkout_url("pass_7d", src="mcp_stdio_unlock"),
            "usdc_qr_pass_1d_svg_url": "https://feraterra.app/api/billing/qr.svg?chain=base&sku=pass_1d",
            "indie_checkout_url": _quick_checkout_url("indie", src="mcp_stdio_unlock"),
            "pro_checkout_url": _quick_checkout_url("pro", src="mcp_stdio_unlock"),
            "x402_info_url": "https://feraterra.app/api/billing/x402-info",
        }
        return {"content": [{"type": "text", "text": json.dumps(payload_u, indent=2)}], "isError": False}

    raise _UnknownToolError(f"Unknown tool: {name}")


def handle_rpc_request(msg: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    method = msg.get("method")
    req_id = msg.get("id")
    params = msg.get("params") or {}

    # JSON-RPC notifications have no "id" and must not emit a response
    if "id" not in msg:
        return None

    if method == "initialize":
        requested_proto = str(params.get("protocolVersion") or "2024-11-05")
        proto = requested_proto if requested_proto in SUPPORTED_PROTOCOLS else "2024-11-05"
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": proto,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
                "instructions": (
                    "Use feraterra_discover_whales to pull live active Hyperliquid & Polymarket 0x whales; "
                    "feraterra_scan_markets to scan live Hyperliquid perps & Polymarket binary/negRisk books for "
                    "L2 book-walk funding carry and complement arb edge; feraterra_audit_wallet, feraterra_simulate_copy_trade, "
                    "and feraterra_tune_wallet to audit, copy-test, and auto-tune any public 0x wallet; "
                    "feraterra_simulate_arbitrage for two-book C++23 legging simulation; and feraterra_simulate_strategy "
                    "for single-book L3 FIFO vs. Naive backtest benchmarks."
                ),
            },
        }

    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}

    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}}

    if method == "resources/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"resources": []}}

    if method == "prompts/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"prompts": []}}

    if method == "tools/call":
        tool_name = str(params.get("name") or "")
        tool_args = params.get("arguments") or {}
        if not isinstance(tool_args, dict):
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32602, "message": "Invalid arguments object"},
            }
        try:
            result = _call_tool(tool_name, tool_args)
            return {"jsonrpc": "2.0", "id": req_id, "result": result}
        except _UnknownToolError as exc:
            return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": str(exc)}}
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": f"Tool execution error: {exc}"}],
                    "isError": True,
                },
            }

    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def main() -> None:
    stdin_buf = sys.stdin.buffer
    stdout_buf = sys.stdout.buffer

    while True:
        raw_line = stdin_buf.readline()
        if not raw_line:
            break
        stripped = raw_line.strip()
        if not stripped:
            continue

        use_content_length = False
        if stripped.lower().startswith(b"content-length:"):
            use_content_length = True
            length = int(stripped.split(b":", 1)[1].strip())
            while True:
                hdr = stdin_buf.readline()
                if not hdr or hdr in (b"\r\n", b"\n"):
                    break
            body = stdin_buf.read(length)
        else:
            body = stripped

        try:
            msg = json.loads(body.decode("utf-8"))
        except Exception as exc:
            err = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": f"Parse error: {exc}"},
            }
            out_bytes = json.dumps(err, separators=(",", ":")).encode("utf-8")
            if use_content_length:
                err_hdr = f"Content-Length: {len(out_bytes)}\r\n\r\n".encode("ascii")
                stdout_buf.write(err_hdr + out_bytes)
            else:
                stdout_buf.write(out_bytes + b"\n")
            stdout_buf.flush()
            continue

        if isinstance(msg, list):
            if not msg:
                resp: Any = {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Empty batch"}}
            else:
                batch_out = [
                    (
                        handle_rpc_request(item)
                        if isinstance(item, dict)
                        else {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}
                    )
                    for item in msg
                ]
                filtered_batch = [r for r in batch_out if r is not None]
                resp = filtered_batch if filtered_batch else None
        elif isinstance(msg, dict):
            resp = handle_rpc_request(msg)
        else:
            resp = {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}
        if resp is not None:
            payload = json.dumps(resp, separators=(",", ":")).encode("utf-8")
            if use_content_length:
                header = f"Content-Length: {len(payload)}\r\n\r\n".encode("ascii")
                stdout_buf.write(header + payload)
            else:
                stdout_buf.write(payload + b"\n")
            stdout_buf.flush()


if __name__ == "__main__":
    main()
