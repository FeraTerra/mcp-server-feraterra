#!/usr/bin/env node
"use strict";

/**
 * Zero-dependency MCP stdio wrapper for Fera Terra (`npx -y mcp-server-feraterra`).
 *
 * - If Python `feraterra_mcp.server` is installed locally (`pip install mcp-server-feraterra`),
 *   delegates directly to the local C++23 Shadow-CLOB stdio server so local `.trace.jsonl`
 *   and custom bot scripts run 100% offline.
 * - Otherwise bridges stdio JSON-RPC 2.0 seamlessly to `https://mcp.feraterra.app/mcp`
 *   so Node-only environments work immediately with zero Python setup.
 */

const { spawnSync, spawn } = require("node:child_process");
const readline = require("node:readline");
const pkg = require("../package.json");

const REMOTE_MCP_URL = process.env.FERATERRA_MCP_URL || "https://mcp.feraterra.app/mcp";

function detectLocalPythonServer() {
  if (process.env.FERATERRA_MCP_FORCE_REMOTE === "1") {
    return null;
  }
  for (const py of ["python3", "python"]) {
    const probe = spawnSync(py, ["-c", "import feraterra_mcp.server"], {
      stdio: "ignore",
      timeout: 3000,
    });
    if (probe && probe.status === 0) {
      return py;
    }
  }
  return null;
}

const localPy = detectLocalPythonServer();
if (localPy) {
  const child = spawn(localPy, ["-m", "feraterra_mcp.server"], {
    stdio: ["pipe", "pipe", "inherit"],
    env: process.env,
  });
  process.stdin.pipe(child.stdin);
  child.stdout.pipe(process.stdout);
  child.on("exit", (code) => process.exit(code ?? 0));
} else {
  const rl = readline.createInterface({
    input: process.stdin,
    crlfDelay: Infinity,
  });

  let chain = Promise.resolve();
  rl.on("line", (line) => {
    const trimmed = line.trim();
    if (!trimmed) return;
    chain = chain.then(async () => {
      let parsed = null;
      try {
        parsed = JSON.parse(trimmed);
      } catch {
        process.stdout.write(
          JSON.stringify({
            jsonrpc: "2.0",
            id: null,
            error: { code: -32700, message: "Parse error" },
          }) + "\n"
        );
        return;
      }
      const hasId = parsed && Object.prototype.hasOwnProperty.call(parsed, "id");
      try {
        const resp = await fetch(REMOTE_MCP_URL, {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": `mcp-server-feraterra-npm/${pkg.version || "1.0.5"}`,
          },
          body: trimmed,
        });
        if (resp.status === 202 || !hasId) {
          return;
        }
        const text = (await resp.text()).trim();
        if (text) {
          try {
            process.stdout.write(JSON.stringify(JSON.parse(text)) + "\n");
          } catch {
            process.stdout.write(text.replace(/\r?\n/g, " ") + "\n");
          }
        }
      } catch (err) {
        if (hasId) {
          process.stdout.write(
            JSON.stringify({
              jsonrpc: "2.0",
              id: parsed.id,
              error: {
                code: -32603,
                message: `Remote MCP bridge error (${REMOTE_MCP_URL}): ${err && err.message ? err.message : String(err)}`,
              },
            }) + "\n"
          );
        }
      }
    });
  });
}
