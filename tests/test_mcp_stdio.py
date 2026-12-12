"""End-to-end stdio JSON-RPC 2.0 tests for mcp-server-feraterra."""

from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys
import unittest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]


class TestFeraTerraMcpStdio(unittest.TestCase):
    def test_stdio_lifecycle_and_cpp23_simulation(self) -> None:
        env = dict(os.environ)
        existing_pp = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = f"{REPO_ROOT}{os.pathsep}{existing_pp}" if existing_pp else str(REPO_ROOT)

        proc = subprocess.Popen(
            [sys.executable, "-m", "feraterra_mcp"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            env=env,
        )
        assert proc.stdin is not None and proc.stdout is not None

        def rpc(msg: dict) -> dict:
            proc.stdin.write(json.dumps(msg) + "\n")
            proc.stdin.flush()
            line = proc.stdout.readline()
            self.assertTrue(line, "Expected JSON-RPC response line on stdout")
            return json.loads(line)

        try:
            init_resp = rpc(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2024-11-05",
                        "capabilities": {},
                        "clientInfo": {"name": "test-suite", "version": "1.0.0"},
                    },
                }
            )
            self.assertEqual(init_resp["result"]["serverInfo"]["name"], "mcp-server-feraterra")

            # Notification must not emit a response
            proc.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
            proc.stdin.flush()

            ping_resp = rpc({"jsonrpc": "2.0", "id": 2, "method": "ping"})
            self.assertEqual(ping_resp["result"], {})

            tools_resp = rpc({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
            tool_names = [t["name"] for t in tools_resp["result"]["tools"]]
            self.assertEqual(
                tool_names,
                [
                    "feraterra_doctor",
                    "feraterra_list_crash_packs",
                    "feraterra_simulate_strategy",
                    "feraterra_replay_trace",
                    "feraterra_import_trace",
                    "feraterra_audit_wallet",
                    "feraterra_optimize_spread",
                    "feraterra_fetch_market_tape",
                    "feraterra_tune_wallet",
                    "feraterra_simulate_arbitrage",
                    "feraterra_scan_markets",
                    "feraterra_simulate_copy_trade",
                    "feraterra_capture_ws_tape",
                    "feraterra_discover_whales",
                    "feraterra_rank_copyable_whales",
                    "feraterra_live_alpha_radar",
                    "feraterra_unlock_info",
                ],
            )

            unlock_resp = rpc(
                {
                    "jsonrpc": "2.0",
                    "id": 31,
                    "method": "tools/call",
                    "params": {"name": "feraterra_unlock_info", "arguments": {}},
                }
            )
            self.assertFalse(unlock_resp["result"]["isError"], unlock_resp)
            unlock_j = json.loads(unlock_resp["result"]["content"][0]["text"])
            self.assertEqual(unlock_j["cli_one_command_unlock"], "pip install -U feraterra && feraterra unlock")

            packs_resp = rpc(
                {
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "tools/call",
                    "params": {"name": "feraterra_list_crash_packs", "arguments": {}},
                }
            )
            self.assertFalse(packs_resp["result"]["isError"])
            packs_data = json.loads(packs_resp["result"]["content"][0]["text"])
            self.assertGreaterEqual(len(packs_data["crash_packs"]), 4)

            sim_pm = rpc(
                {
                    "jsonrpc": "2.0",
                    "id": 5,
                    "method": "tools/call",
                    "params": {
                        "name": "feraterra_simulate_strategy",
                        "arguments": {
                            "scenario": "polymarket_news_shock",
                            "steps": 45,
                            "cancel_latency_ms": 140.0,
                            "half_spread_ticks": 1,
                        },
                    },
                }
            )
            self.assertFalse(sim_pm["result"]["isError"], sim_pm)
            pm_summary = json.loads(sim_pm["result"]["content"][0]["text"])
            self.assertEqual(pm_summary["venue"], "polymarket")
            self.assertGreater(pm_summary["total_orders_submitted"], 0)

            sim_hl = rpc(
                {
                    "jsonrpc": "2.0",
                    "id": 6,
                    "method": "tools/call",
                    "params": {
                        "name": "feraterra_simulate_strategy",
                        "arguments": {
                            "scenario": "whipsaw_funding_squeeze",
                            "steps": 45,
                            "cancel_latency_ms": 120.0,
                            "half_spread_ticks": 1,
                        },
                    },
                }
            )
            self.assertFalse(sim_hl["result"]["isError"], sim_hl)
            hl_summary = json.loads(sim_hl["result"]["content"][0]["text"])
            self.assertEqual(hl_summary["venue"], "hyperliquid")
            self.assertGreater(hl_summary["total_orders_submitted"], 0)

            opt_fc = rpc(
                {
                    "jsonrpc": "2.0",
                    "id": 7,
                    "method": "tools/call",
                    "params": {
                        "name": "feraterra_optimize_spread",
                        "arguments": {
                            "scenario": "flash_crash_5sigma",
                            "cancel_latency_ms": 140.0,
                        },
                    },
                }
            )
            self.assertFalse(opt_fc["result"]["isError"], opt_fc)
            opt_j = json.loads(opt_fc["result"]["content"][0]["text"])
            self.assertIn("best", opt_j)
            self.assertEqual(
                opt_j["one_click_pass_7d_checkout_url"],
                "https://feraterra.app/buy/pass_7d?src=mcp_stdio_optimize",
            )
            self.assertEqual(
                pm_summary["one_click_pass_7d_checkout_url"],
                "https://feraterra.app/buy/pass_7d?src=mcp_stdio_simulate",
            )

            arb_pm = rpc(
                {
                    "jsonrpc": "2.0",
                    "id": 8,
                    "method": "tools/call",
                    "params": {
                        "name": "feraterra_simulate_arbitrage",
                        "arguments": {
                            "scenario": "polymarket_complement_arb",
                            "execution_mode": "simultaneous_ioc",
                            "steps": 32,
                            "order_latency_ms": 35.0,
                        },
                    },
                }
            )
            self.assertFalse(arb_pm["result"]["isError"], arb_pm)
            arb_j = json.loads(arb_pm["result"]["content"][0]["text"])
            self.assertEqual(arb_j["scenario"], "polymarket_complement_arb")
            self.assertGreater(arb_j["legged_unhedged_cycles"], 0)
            self.assertEqual(
                arb_j["one_click_pass_7d_checkout_url"],
                "https://feraterra.app/buy/pass_7d?src=mcp_stdio_arb",
            )
        finally:
            proc.stdin.close()
            proc.stdout.close()
            if proc.stderr is not None:
                proc.stderr.close()
            proc.wait(timeout=10)

        # Verify Hobby laptop gate (no license key, non-CI laptop env) returns 1-click $9 7-Day Pass URL
        from unittest import mock
        from arenatwin.license import _CI_ENV_VARS
        from feraterra_mcp.server import handle_rpc_request

        hobby_env = {
            k: v
            for k, v in os.environ.items()
            if k not in _CI_ENV_VARS and "LICENSE_KEY" not in k
        }
        with mock.patch.dict(os.environ, hobby_env, clear=True):
            fetch_gate = handle_rpc_request(
                {
                    "jsonrpc": "2.0",
                    "id": 8,
                    "method": "tools/call",
                    "params": {
                        "name": "feraterra_fetch_market_tape",
                        "arguments": {
                            "venue": "hyperliquid",
                            "symbol": "BTC",
                            "minutes": 120,
                            "out_path": "gated_2h.trace.jsonl",
                        },
                    },
                }
            )
        assert fetch_gate is not None
        self.assertTrue(fetch_gate["result"]["isError"], fetch_gate)
        fg_j = json.loads(fetch_gate["result"]["content"][0]["text"])
        self.assertEqual(
            fg_j["one_click_pass_7d_checkout_url"],
            "https://feraterra.app/buy/pass_7d?src=mcp_stdio_fetch",
        )

        with mock.patch.dict(os.environ, hobby_env, clear=True):
            arb_gate = handle_rpc_request(
                {
                    "jsonrpc": "2.0",
                    "id": 9,
                    "method": "tools/call",
                    "params": {
                        "name": "feraterra_simulate_arbitrage",
                        "arguments": {
                            "scenario": "hyperliquid_basis_carry",
                            "steps": 40,
                        },
                    },
                }
            )
        assert arb_gate is not None
        self.assertTrue(arb_gate["result"]["isError"], arb_gate)
        ag_j = json.loads(arb_gate["result"]["content"][0]["text"])
        self.assertEqual(
            ag_j["one_click_pass_7d_checkout_url"],
            "https://feraterra.app/buy/pass_7d?src=mcp_stdio_arb",
        )

        with (
            mock.patch.dict(os.environ, hobby_env, clear=True),
            mock.patch(
                "arenatwin.market_scanner.scan_markets",
                return_value={"ok": True, "venue": "hyperliquid", "opportunities": [{"symbol": "BTC"}]},
            ),
        ):
            scan_gate = handle_rpc_request(
                {
                    "jsonrpc": "2.0",
                    "id": 10,
                    "method": "tools/call",
                    "params": {
                        "name": "feraterra_scan_markets",
                        "arguments": {
                            "venue": "hyperliquid",
                            "top": 10,
                        },
                    },
                }
            )
        assert scan_gate is not None
        self.assertFalse(scan_gate["result"]["isError"], scan_gate)
        sg_j = json.loads(scan_gate["result"]["content"][0]["text"])
        self.assertTrue(sg_j["preview_only"])
        self.assertTrue(sg_j["requires_license"])
        self.assertEqual(sg_j["hobby_limit_top"], 5)
        self.assertEqual(sg_j["price_usd"], 9)
        self.assertEqual(
            sg_j["one_click_pass_7d_checkout_url"],
            "https://feraterra.app/buy/pass_7d?src=mcp_stdio_scan",
        )

        sample_w = "0x" + "1" * 40
        with (
            mock.patch.dict(os.environ, hobby_env, clear=True),
            mock.patch(
                "arenatwin.wallet_audit.audit_wallet",
                return_value={
                    "ok": True,
                    "wallet": sample_w,
                    "venue": "hyperliquid",
                    "fills_analyzed": 120,
                    "toxic_maker_loss_1m_usd": -240.5,
                    "total_fees_usd": 45.0,
                    "by_coin": [{"coin": "ETH", "breakeven_extra_spread_bps": 4.2}],
                },
            ),
        ):
            tune_gate = handle_rpc_request(
                {
                    "jsonrpc": "2.0",
                    "id": 11,
                    "method": "tools/call",
                    "params": {
                        "name": "feraterra_tune_wallet",
                        "arguments": {
                            "wallet": sample_w,
                            "venue": "hyperliquid",
                        },
                    },
                }
            )
        assert tune_gate is not None
        self.assertFalse(tune_gate["result"]["isError"], tune_gate)
        tg_j = json.loads(tune_gate["result"]["content"][0]["text"])
        self.assertTrue(tg_j["preview_only"])
        self.assertTrue(tg_j["requires_license"])
        self.assertEqual(tg_j["price_usd"], 9)
        self.assertEqual(tg_j["pass_1d_price_usd"], 2)
        self.assertEqual(tg_j["free_audit_preview"]["top_bleeding_market"], "ETH")
        self.assertIn(f"wallet={sample_w}", tg_j["one_click_pass_1d_checkout_url"])
        self.assertIn(f"wallet={sample_w}", tg_j["one_click_pass_7d_checkout_url"])

        with (
            mock.patch.dict(os.environ, hobby_env, clear=True),
            mock.patch(
                "arenatwin.whale_leaderboard.rank_copyable_whales",
                return_value={
                    "ok": True,
                    "venue": "all",
                    "top_ranks_locked": 3,
                    "whales_ranked": 4,
                    "leaderboard": [{"rank": 1, "is_locked_row": True, "wallet": "0x1111...LOCKED"}],
                },
            ),
        ):
            rk_gate = handle_rpc_request(
                {
                    "jsonrpc": "2.0",
                    "id": 12,
                    "method": "tools/call",
                    "params": {
                        "name": "feraterra_rank_copyable_whales",
                        "arguments": {"venue": "all", "limit": 4},
                    },
                }
            )
        assert rk_gate is not None
        self.assertFalse(rk_gate["result"]["isError"], rk_gate)
        rk_j = json.loads(rk_gate["result"]["content"][0]["text"])
        self.assertEqual(rk_j["top_ranks_locked"], 3)
        self.assertIn("pass_1d", rk_j["one_click_pass_1d_checkout_url"])

    def test_node_npx_bridge_mcp_session_and_auto_license_save(self) -> None:
        from http.server import BaseHTTPRequestHandler, HTTPServer
        import shutil
        import tempfile
        import threading

        if shutil.which("node") is None:
            self.skipTest("node runtime not installed")

        seen_requests: list[dict[str, str]] = []
        minted_tok = "ft_live_eyJ0aWVyIjoicHJvIn0.test_sig"

        class _StubMcpHandler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length", "0"))
                raw = self.rfile.read(length).decode("utf-8")
                msg = json.loads(raw)
                seen_requests.append(
                    {
                        "sid": self.headers.get("Mcp-Session-Id", ""),
                        "auth": self.headers.get("Authorization", ""),
                        "method": msg.get("method", ""),
                    }
                )
                resp_bytes = json.dumps({"jsonrpc": "2.0", "id": msg.get("id"), "result": {"ok": True}}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Mcp-Session-Id", "ftmcp_server_assigned_session_01")
                if len(seen_requests) == 2:
                    self.send_header("X-FeraTerra-Issued-License", minted_tok)
                self.send_header("Content-Length", str(len(resp_bytes)))
                self.end_headers()
                self.wfile.write(resp_bytes)

            def log_message(self, *_args: object) -> None:
                return

        httpd = HTTPServer(("127.0.0.1", 0), _StubMcpHandler)
        th = threading.Thread(target=httpd.serve_forever, daemon=True)
        th.start()
        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                lic_file = pathlib.Path(tmpdir) / "license.key"
                env = dict(os.environ)
                env.pop("FERATERRA_LICENSE_KEY", None)
                env["FERATERRA_MCP_FORCE_REMOTE"] = "1"
                env["FERATERRA_MCP_URL"] = f"http://127.0.0.1:{httpd.server_port}/mcp"
                env["FERATERRA_LICENSE_FILE"] = str(lic_file)

                proc = subprocess.Popen(
                    ["node", str(REPO_ROOT / "bin" / "mcp-server-feraterra.js")],
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                    env=env,
                )
                assert proc.stdin is not None and proc.stdout is not None
                try:
                    for idx in (1, 2, 3):
                        proc.stdin.write(json.dumps({"jsonrpc": "2.0", "id": idx, "method": "ping"}) + "\n")
                        proc.stdin.flush()
                        line = proc.stdout.readline()
                        self.assertTrue(line)
                        self.assertEqual(json.loads(line)["id"], idx)
                finally:
                    proc.stdin.close()
                    proc.stdout.close()
                    if proc.stderr is not None:
                        proc.stderr.close()
                    proc.wait(timeout=10)

                self.assertEqual(len(seen_requests), 3)
                self.assertTrue(seen_requests[0]["sid"].startswith("ftmcp_"))
                self.assertEqual(seen_requests[0]["auth"], "")
                # Request 2 echoes server-assigned Mcp-Session-Id and receives X-FeraTerra-Issued-License
                self.assertEqual(seen_requests[1]["sid"], "ftmcp_server_assigned_session_01")
                self.assertEqual(seen_requests[1]["auth"], "")
                # Request 3 automatically sends Bearer ft_live_... AND license.key was persisted to disk!
                self.assertEqual(seen_requests[2]["sid"], "ftmcp_server_assigned_session_01")
                self.assertEqual(seen_requests[2]["auth"], f"Bearer {minted_tok}")
                self.assertEqual(lic_file.read_text(encoding="utf-8").strip(), minted_tok)
        finally:
            httpd.shutdown()
            httpd.server_close()


if __name__ == "__main__":
    unittest.main()
