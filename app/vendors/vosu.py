"""VOSU: a minimal client for VOSU's remote MCP server (https://vosu.ai/mcp), used for video generation.

VOSU has no REST API; its programmatic interface is an OAuth-protected MCP server (Streamable HTTP, JSON-RPC 2.0). This module speaks
just enough of it: `initialize`, `notifications/initialized`, `tools/list` and `tools/call`, with JSON or Server-Sent-Events replies and the
`Mcp-Session-Id` header. Tokens come from app/vendors/vosu_auth.py. Tool names and arguments are recorded in docs/VOSU.md.
"""
from __future__ import annotations

import itertools
import json
import threading
import uuid

import httpx

from app.config import dry_run, get_config
from app.jobs.errors import AmbiguousSubmit, PermanentError, TransientError
from app.vendors import fixtures, vosu_auth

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


class NoReply(TransientError):
    """The request was sent but no answer came back (read timeout, dropped connection). Safe to retry for reads; for a generation the outcome
    is unknown (it may be running and charged), so `submit` turns it into SubmitUncertain instead of retrying."""


class SubmitUncertain(AmbiguousSubmit):
    """A generation request was sent and its answer was lost: VOSU may have accepted and charged it. Never fail over or resubmit blindly."""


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
    except (httpx.ReadTimeout, httpx.ReadError, httpx.RemoteProtocolError, httpx.WriteError) as exc:
        raise NoReply(f"VOSU: {type(exc).__name__} after sending") from exc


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
            try:
                _session["id"] = _open_session()
            except NoReply as exc:   # nothing was generated yet: a plain outage
                raise Unavailable(str(exc)) from exc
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


# ---------------------------------------------------------------- video generation

GENERATE_TOOL = "generate_video_model"
STATUS_TOOL = "get_generation_status"
DONE_STATES = {"completed", "complete", "succeeded", "success", "done", "ready", "finished"}
FAILED_STATES = {"failed", "error", "errored", "cancelled", "canceled", "rejected", "nsfw", "moderated", "blocked"}


def model_ids() -> dict:
    """Our video model key -> VOSU model id (config vosu_models)."""
    from app.media.providers import setting

    return dict(setting("vosu_models") or {})


def submit(arguments: dict) -> str:
    """Start one generation with generate_video_model and return VOSU's job id. `arguments` already has presigned URLs (requests.resolve_keys).
    VOSU takes no client reference, so a lost answer cannot be retried safely: it becomes SubmitUncertain."""
    if dry_run():
        return "dry-vosu-" + uuid.uuid4().hex
    from app.media.providers import setting

    args = {**arguments, "count": 1}
    if setting("vosu_folder"):
        args.setdefault("folder", setting("vosu_folder"))
    try:
        result = call_tool(GENERATE_TOOL, args)
    except NoReply as exc:
        raise SubmitUncertain(f"{exc}: the clip may be generating at VOSU; check it there before trying again") from exc
    job_id = result.get("jobId") or (result.get("jobIds") or [None])[0]
    if not job_id:
        raise _classify(result.get("text") or f"VOSU returned no jobId: {str(result)[:200]}")
    return job_id


def _job_entry(result: dict, job_id: str) -> dict:
    for key in ("jobs", "results", "items"):
        for entry in result.get(key) or []:
            if isinstance(entry, dict) and entry.get("jobId") in (job_id, None):
                return entry
    return result


def _file_url(entry: dict) -> str | None:
    for key in ("url", "fileUrl", "file_url", "videoUrl", "video_url", "outputUrl", "downloadUrl"):
        value = entry.get(key)
        if isinstance(value, str) and value.startswith("https://"):
            return value
    for key in ("files", "outputs", "urls", "videos"):
        for item in entry.get(key) or []:
            url = item if isinstance(item, str) else (item or {}).get("url")
            if isinstance(url, str) and url.startswith("https://"):
                return url
    return None


def poll_status(job: dict) -> tuple[str, object]:
    """For the poller: ('pending', None) | ('done', payload with video.url) | ('error', message)."""
    if dry_run():
        return "done", {"dry_run": True, "video": {"url": fixtures.fixture_path("clip_4s_1080x1920.mp4").as_uri()}}
    result = call_tool(STATUS_TOOL, {"jobId": job["vendor_request_id"]})
    entry = _job_entry(result, job["vendor_request_id"])
    state = str(entry.get("status") or entry.get("state") or "").lower()
    if state in FAILED_STATES:
        return "error", f"{state}: {entry.get('error') or entry.get('message') or entry.get('reason') or 'no detail'}"[:500]
    url = _file_url(entry)
    if state in DONE_STATES or entry.get("done") is True or (url and not state):
        if not url:
            return "error", f"VOSU finished the job but gave no file URL: {str(entry)[:300]}"
        return "done", {"video": {"url": url}, "vosu": {k: entry.get(k) for k in ("status", "jobId", "vosuUrl", "creditCost") if k in entry}}
    return "pending", None


def estimate_cost(model_key: str, *, duration: float, quality: str = "final") -> float:
    """USD for one clip: credits per second at the resolution used (price_book video.vosu_*) times the credit price."""
    from app.config_defaults import CONFIG_DEFAULTS

    video = {**CONFIG_DEFAULTS["price_book"][0]["video"], **get_config("price_book")["video"]}
    p = video.get("vosu_" + model_key)
    if not p:
        raise PermanentError(f"no VOSU price for video model key {model_key!r}")
    res = p["draft_resolution"] if quality == "draft" else p["resolution"]
    return round(duration * p["credits_per_s"][res] * float(video.get("vosu_credit_usd", 0.05)), 6)
