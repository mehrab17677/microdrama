"""VOSU: a minimal client for VOSU's remote MCP server (https://vosu.ai/mcp), used for video generation.

VOSU has no REST API; its programmatic interface is an OAuth-protected MCP server (Streamable HTTP, JSON-RPC 2.0). This module speaks
just enough of it: `initialize`, `notifications/initialized`, `tools/list` and `tools/call`, with JSON or Server-Sent-Events replies and the
`Mcp-Session-Id` header. Tokens come from app/vendors/vosu_auth.py. Tool names and arguments are recorded in docs/VOSU.md.
"""
from __future__ import annotations

import itertools
import json
import threading

import httpx

from app.config import dry_run
from app.jobs.errors import PermanentError, TransientError
from app.vendors import vosu_auth

MCP_URL = "https://vosu.ai/mcp"
PROTOCOL_VERSION = "2025-06-18"
CLIENT_INFO = {"name": "microdrama-pipeline", "version": "1"}

_ids = itertools.count(1)
_session: dict = {}
_session_lock = threading.Lock()


class Unavailable(TransientError):
    """VOSU is down, rate limited or busy."""


class OutOfCredit(PermanentError):
    """The VOSU balance is too low for this generation. Retrying cannot help; the clip handler fails over to fal."""


class ModelUnavailable(PermanentError):
    """VOSU does not offer this model (or not with these settings). The clip handler fails over to fal."""


class ToolError(PermanentError):
    """A VOSU tool answered with an error."""


def _classify(text: str) -> PermanentError:
    low = text.lower()
    if any(w in low for w in ("insufficient", "not enough credit", "balance", "top up", "payment required")):
        return OutOfCredit(f"VOSU: {text[:300]}")
    if any(w in low for w in ("unknown model", "model not found", "not available", "unsupported model", "invalid model")):
        return ModelUnavailable(f"VOSU: {text[:300]}")
    return ToolError(f"VOSU: {text[:300]}")


def _parse(resp: httpx.Response, want_id) -> dict | None:
    """The JSON-RPC message answering `want_id`, from a JSON body or an SSE stream (the last matching `data:` event)."""
    ctype = resp.headers.get("content-type", "")
    if "text/event-stream" in ctype:
        found = None
        for line in resp.text.splitlines():
            if line.startswith("data:"):
                try:
                    msg = json.loads(line[5:].strip())
                except ValueError:
                    continue
                if isinstance(msg, dict) and msg.get("id") == want_id:
                    found = msg
        return found
    if not resp.content:
        return None
    msg = resp.json()
    if isinstance(msg, list):
        msg = next((m for m in msg if isinstance(m, dict) and m.get("id") == want_id), None)
    return msg


def _http(payload: dict, session_id: str | None) -> httpx.Response:
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
               "Authorization": f"Bearer {vosu_auth.access_token()}", "MCP-Protocol-Version": PROTOCOL_VERSION}
    if session_id:
        headers["Mcp-Session-Id"] = session_id
    try:
        return httpx.post(MCP_URL, json=payload, headers=headers, timeout=120)
    except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
        raise Unavailable(f"VOSU: {type(exc).__name__}") from exc
    except (httpx.ReadTimeout, httpx.ReadError, httpx.RemoteProtocolError) as exc:
        raise Unavailable(f"VOSU: {type(exc).__name__} after sending") from exc


def _open_session() -> str | None:
    rid = next(_ids)
    resp = _http({"jsonrpc": "2.0", "id": rid, "method": "initialize",
                  "params": {"protocolVersion": PROTOCOL_VERSION, "capabilities": {}, "clientInfo": CLIENT_INFO}}, None)
    _check_http(resp)
    msg = _parse(resp, rid) or {}
    if "error" in msg:
        raise PermanentError(f"VOSU initialize failed: {msg['error']}")
    sid = resp.headers.get("Mcp-Session-Id")
    _http({"jsonrpc": "2.0", "method": "notifications/initialized"}, sid)
    return sid


def _check_http(resp: httpx.Response) -> None:
    if resp.status_code == 401:
        raise _Unauthorized()
    if resp.status_code == 429 or resp.status_code >= 500:
        raise Unavailable(f"VOSU HTTP {resp.status_code}")
    if resp.status_code == 402:
        raise OutOfCredit("VOSU HTTP 402: the balance is too low")
    if resp.status_code >= 400:
        raise PermanentError(f"VOSU HTTP {resp.status_code}: {resp.text[:200]}")


class _Unauthorized(Exception):
    pass


def _session_id(reset: bool = False) -> str | None:
    with _session_lock:
        if reset or "id" not in _session:
            _session["id"] = _open_session()
        return _session["id"]


def rpc(method: str, params: dict | None = None) -> dict:
    """One JSON-RPC request with session handling: a 401 refreshes the token once, an expired session (404) is reopened once."""
    for attempt in range(3):
        try:
            sid = _session_id(reset=attempt > 0)
            rid = next(_ids)
            resp = _http({"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}}, sid)
            if resp.status_code == 404 and sid:
                continue
            _check_http(resp)
        except _Unauthorized:
            if attempt == 0:
                vosu_auth.force_expire()
                continue
            raise vosu_auth.NotSignedIn("VOSU rejected the access token twice: run scripts/vosu_login.py again")
        msg = _parse(resp, rid)
        if msg is None:
            raise Unavailable(f"VOSU sent no reply to {method}")
        if "error" in msg:
            err = msg["error"]
            raise _classify(f"{err.get('code')}: {err.get('message')}")
        return msg.get("result") or {}
    raise Unavailable(f"VOSU session could not be opened for {method}")


def list_tools() -> list[dict]:
    tools, cursor = [], None
    while True:
        result = rpc("tools/list", {"cursor": cursor} if cursor else {})
        tools.extend(result.get("tools") or [])
        cursor = result.get("nextCursor")
        if not cursor:
            return tools


def call_tool(name: str, arguments: dict) -> dict:
    """The tool's structured result (structuredContent, or the JSON in its first text block, or {'text': ...})."""
    result = rpc("tools/call", {"name": name, "arguments": arguments})
    texts = [c.get("text", "") for c in result.get("content") or [] if c.get("type") == "text"]
    if result.get("isError"):
        raise _classify(" ".join(texts) or "tool error")
    if isinstance(result.get("structuredContent"), dict):
        return result["structuredContent"]
    for t in texts:
        try:
            parsed = json.loads(t)
            if isinstance(parsed, dict):
                return parsed
        except ValueError:
            continue
    return {"text": "\n".join(texts)}


def enabled() -> bool:
    """True when VOSU calls can be made: a dry run (fixtures) or a stored sign-in."""
    return dry_run() or vosu_auth.signed_in()
