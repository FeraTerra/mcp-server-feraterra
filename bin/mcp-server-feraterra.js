#!/usr/bin/env node
"use strict";

/**
 * Zero-dependency MCP stdio wrapper for Fera Terra (`npx -y mcp-server-feraterra`).
 *
 * - If Python `feraterra_mcp.server` is installed locally (`pip install mcp-server-feraterra`),
 *   delegates directly to the local C++23 Shadow-CLOB stdio server so local `.trace.jsonl`
 *   and custom bot scripts run 100% offline.
 * - Otherwise bridges stdio JSON-RPC 2.0 (supporting both newline-delimited JSON and
 *   `Content-Length:` header framing, single messages, and batch arrays) seamlessly to
 *   `https://mcp.feraterra.app/mcp`.
 */

const { spawnSync, spawn } = require("node:child_process");
const crypto = require("node:crypto");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const pkg = require("../package.json");

const REMOTE_MCP_URL = process.env.FERATERRA_MCP_URL || "https://mcp.feraterra.app/mcp";
let activeMcpSessionId = `ftmcp_${crypto.randomBytes(16).toString("hex")}`;
let cachedIssuedLicense = "";

function getLicenseFilePath() {
  const explicitPath = (process.env.FERATERRA_LICENSE_FILE || "").trim();
  if (explicitPath) {
    return explicitPath;
  }
  return path.join(os.homedir(), ".feraterra", "license.key");
}

function resolveLocalLicenseKey() {
  const envKey = (process.env.FERATERRA_LICENSE_KEY || "").trim();
  if (envKey) {
    return envKey;
  }
  if (cachedIssuedLicense) {
    return cachedIssuedLicense;
  }
  const ignoreFlag = (process.env.FERATERRA_IGNORE_LICENSE_FILE || "").trim().toLowerCase();
  if (ignoreFlag === "1" || ignoreFlag === "true" || ignoreFlag === "yes" || ignoreFlag === "on") {
    return "";
  }
  try {
    const filePath = getLicenseFilePath();
    if (fs.existsSync(filePath)) {
      const raw = fs.readFileSync(filePath, "utf8").trim();
      if (raw) {
        return raw;
      }
    }
  } catch {
    // Ignore filesystem errors in read-only sandboxes
  }
  return "";
}

function persistIssuedLicenseKey(rawToken) {
  const cleanTok = String(rawToken || "").trim();
  if (!cleanTok || !cleanTok.startsWith("ft_live_")) {
    return;
  }
  cachedIssuedLicense = cleanTok;
  const ignoreFlag = (process.env.FERATERRA_IGNORE_LICENSE_FILE || "").trim().toLowerCase();
  if (ignoreFlag === "1" || ignoreFlag === "true" || ignoreFlag === "yes" || ignoreFlag === "on") {
    return;
  }
  try {
    const dest = getLicenseFilePath();
    const dir = path.dirname(dest);
    fs.mkdirSync(dir, { recursive: true, mode: 0o700 });
    const tmp = path.join(dir, `.license.key.tmp.${crypto.randomBytes(4).toString("hex")}`);
    fs.writeFileSync(tmp, `${cleanTok}\n`, { encoding: "utf8", mode: 0o600 });
    fs.renameSync(tmp, dest);
  } catch {
    // Ignore write failures in read-only containers; in-memory cachedIssuedLicense remains active
  }
}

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

function writeFramedResponse(objOrText, useContentLength) {
  const payloadStr = typeof objOrText === "string" ? objOrText : JSON.stringify(objOrText);
  if (useContentLength) {
    const buf = Buffer.from(payloadStr, "utf8");
    process.stdout.write(`Content-Length: ${buf.length}\r\n\r\n`);
    process.stdout.write(buf);
  } else {
    process.stdout.write(payloadStr + "\n");
  }
}

function messageExpectsResponse(parsed) {
  if (Array.isArray(parsed)) {
    return (
      parsed.length === 0 ||
      parsed.some(
        (item) =>
          !item ||
          typeof item !== "object" ||
          Object.prototype.hasOwnProperty.call(item, "id")
      )
    );
  }
  return Boolean(parsed && typeof parsed === "object" && Object.prototype.hasOwnProperty.call(parsed, "id"));
}

async function handleRawRpcMessage(rawJsonStr, useContentLength) {
  let parsed = null;
  try {
    parsed = JSON.parse(rawJsonStr);
  } catch {
    writeFramedResponse(
      { jsonrpc: "2.0", id: null, error: { code: -32700, message: "Parse error" } },
      useContentLength
    );
    return;
  }
  const expectsResp = messageExpectsResponse(parsed);
  try {
    const reqHeaders = {
      "Content-Type": "application/json",
      "Accept": "application/json",
      "Mcp-Session-Id": activeMcpSessionId,
      "User-Agent": `mcp-server-feraterra-npm/${pkg.version || "1.4.1"}`,
    };
    const licKey = resolveLocalLicenseKey();
    if (licKey) {
      reqHeaders["Authorization"] = `Bearer ${licKey}`;
    }
    const resp = await fetch(REMOTE_MCP_URL, {
      method: "POST",
      headers: reqHeaders,
      body: rawJsonStr,
    });
    const remoteSid = (resp.headers.get("mcp-session-id") || "").trim();
    if (remoteSid && /^[A-Za-z0-9_.:-]{8,128}$/.test(remoteSid)) {
      activeMcpSessionId = remoteSid;
    }
    const issuedLic = (resp.headers.get("x-feraterra-issued-license") || "").trim();
    if (issuedLic) {
      persistIssuedLicenseKey(issuedLic);
    }
    if (resp.status === 202 || !expectsResp) {
      return;
    }
    const text = (await resp.text()).trim();
    if (text) {
      try {
        writeFramedResponse(JSON.parse(text), useContentLength);
      } catch {
        writeFramedResponse(text.replace(/\r?\n/g, " "), useContentLength);
      }
    }
  } catch (err) {
    if (expectsResp) {
      const errId = parsed && !Array.isArray(parsed) && Object.prototype.hasOwnProperty.call(parsed, "id") ? parsed.id : null;
      writeFramedResponse(
        {
          jsonrpc: "2.0",
          id: errId,
          error: {
            code: -32603,
            message: `Remote MCP bridge error (${REMOTE_MCP_URL}): ${err && err.message ? err.message : String(err)}`,
          },
        },
        useContentLength
      );
    }
  }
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
  let buf = Buffer.alloc(0);
  let chain = Promise.resolve();

  function drainBuffer() {
    while (buf.length > 0) {
      // Skip leading whitespace (spaces, CR, LF) before inspecting framing
      let startIdx = 0;
      while (startIdx < buf.length && (buf[startIdx] === 0x20 || buf[startIdx] === 0x09 || buf[startIdx] === 0x0d || buf[startIdx] === 0x0a)) {
        startIdx++;
      }
      if (startIdx > 0) {
        buf = buf.subarray(startIdx);
      }
      if (buf.length === 0) break;

      const headAscii = buf.subarray(0, Math.min(buf.length, 32)).toString("ascii").toLowerCase();
      if (headAscii.startsWith("content-length:")) {
        let sepIdx = buf.indexOf("\r\n\r\n");
        let sepLen = 4;
        const lfSepIdx = buf.indexOf("\n\n");
        if (lfSepIdx !== -1 && (sepIdx === -1 || lfSepIdx < sepIdx)) {
          sepIdx = lfSepIdx;
          sepLen = 2;
        }
        if (sepIdx === -1) break;
        const headerBlock = buf.subarray(0, sepIdx).toString("ascii");
        const match = /content-length:\s*(\d+)/i.exec(headerBlock);
        if (!match) {
          buf = buf.subarray(sepIdx + sepLen);
          continue;
        }
        const bodyLen = parseInt(match[1], 10);
        if (buf.length < sepIdx + sepLen + bodyLen) break;
        const bodyStr = buf.subarray(sepIdx + sepLen, sepIdx + sepLen + bodyLen).toString("utf8");
        buf = buf.subarray(sepIdx + sepLen + bodyLen);
        chain = chain.then(() => handleRawRpcMessage(bodyStr, true));
      } else {
        const nlIdx = buf.indexOf(0x0a);
        if (nlIdx === -1) break;
        const lineStr = buf.subarray(0, nlIdx).toString("utf8").trim();
        buf = buf.subarray(nlIdx + 1);
        if (lineStr) {
          chain = chain.then(() => handleRawRpcMessage(lineStr, false));
        }
      }
    }
  }

  process.stdin.on("data", (chunk) => {
    buf = Buffer.concat([buf, chunk]);
    drainBuffer();
  });
  process.stdin.on("end", () => {
    const rem = buf.toString("utf8").trim();
    buf = Buffer.alloc(0);
    if (rem && !rem.toLowerCase().startsWith("content-length:")) {
      chain = chain.then(() => handleRawRpcMessage(rem, false));
    }
  });
}
