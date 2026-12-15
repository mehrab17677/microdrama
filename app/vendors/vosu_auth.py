"""VOSU sign-in: OAuth 2.1 with a public client, the device-code grant and rotating refresh tokens.

VOSU has no API key. Its MCP server (https://vosu.ai/mcp) accepts a bearer token from VOSU's OAuth server (metadata at
/.well-known/oauth-authorization-server, read 14 Dec 2026): public clients (token_endpoint_auth_method "none"),
the device-code grant at /oauth/device for a client identified by a metadata-document URL (docs/vosu-client.json), refresh tokens with scope offline_access.

An operator signs in once with `python -m scripts.vosu_login` (a link and a code to approve in a browser). The token set is stored in
`vendor_tokens`, encrypted with Fernet under the key in the environment variable VOSU_TOKEN_KEY (never in the database or the logs).
Workers read it, refresh the access token under a Postgres advisory lock (several workers, one refresh) and write the rotated refresh
token in the same transaction. The access token is cached in process memory only.
"""
from __future__ import annotations

import json
import os
import threading
import time

import httpx

from app import db
from app.jobs.errors import PermanentError, TransientError

BASE = "https://vosu.ai"
SCOPE = "openid email offline_access"
DEVICE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"
KEY_ENV = "VOSU_TOKEN_KEY"
VENDOR = "vosu"
CLIENT_METADATA_URL = "https://raw.githubusercontent.com/mehrab17677/microdrama/claude/loving-euler-5td32w/docs/vosu-client.json"
REFRESH_LOCK = 7_364_010          # advisory lock: one refresh at a time across workers
EARLY_SECONDS = 120               # refresh an access token this long before it expires

_cache: dict = {}
_cache_lock = threading.Lock()


class NotSignedIn(PermanentError):
    """No usable VOSU sign-in (none stored, the key is missing, or VOSU refused the refresh token). Run scripts/vosu_login.py."""


# ---------------------------------------------------------------- encryption

def _fernet():
    from cryptography.fernet import Fernet

    key = os.environ.get(KEY_ENV)
    if not key:
        raise NotSignedIn(f"{KEY_ENV} is not set (generate one with scripts/vosu_login.py --new-key, store it with scripts/set_secret.sh {KEY_ENV})")
    try:
        return Fernet(key.encode())
    except ValueError as exc:
        raise NotSignedIn(f"{KEY_ENV} is not a valid Fernet key") from exc


def new_key() -> str:
    from cryptography.fernet import Fernet

    return Fernet.generate_key().decode()


def _seal(tokens: dict) -> bytes:
    return _fernet().encrypt(json.dumps(tokens).encode())


def _open(blob: bytes) -> dict:
    from cryptography.fernet import InvalidToken

    try:
        return json.loads(_fernet().decrypt(bytes(blob)))
    except InvalidToken as exc:
        raise NotSignedIn(f"the stored VOSU sign-in cannot be decrypted with this {KEY_ENV}: sign in again") from exc


# ---------------------------------------------------------------- HTTP

def _post_form(path: str, data: dict) -> httpx.Response:
    try:
        return httpx.post(f"{BASE}{path}", data=data, headers={"Accept": "application/json"}, timeout=30)
    except (httpx.TimeoutException, httpx.ConnectError, httpx.ReadError, httpx.RemoteProtocolError) as exc:
        raise TransientError(f"VOSU OAuth: {type(exc).__name__}") from exc


def _json(resp: httpx.Response) -> dict:
    try:
        body = resp.json()
        return body if isinstance(body, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _with_expiry(tokens: dict) -> dict:
    out = {k: tokens[k] for k in ("access_token", "refresh_token", "scope", "token_type") if tokens.get(k)}
    out["expires_at"] = time.time() + float(tokens.get("expires_in") or 3600)
    return out


def client_id() -> str:
    """VOSU's device sign-in accepts only a client id that is the https URL of a client metadata document (dynamic registration does not
    allow the device-code grant; checked 14 Dec 2026). The document is docs/vosu-client.json in this repository, served from GitHub;
    the env variable VOSU_CLIENT_ID can point at another copy (for example one served by the app's own public address)."""
    return os.environ.get("VOSU_CLIENT_ID") or CLIENT_METADATA_URL


def start_device_flow(client_id: str) -> dict:
    """{device_code, user_code, verification_uri, verification_uri_complete?, expires_in, interval}. Only user_code and the URI are shown to a person."""
    resp = _post_form("/oauth/device", {"client_id": client_id, "scope": SCOPE})
    body = _json(resp)
    if resp.status_code >= 400 or not body.get("device_code"):
        raise PermanentError(f"VOSU device authorisation failed: HTTP {resp.status_code} {body.get('error_description') or body.get('error') or ''}")
    return body


def wait_for_device_token(client_id: str, device: dict, sleep=time.sleep) -> dict:
    """Poll the token endpoint until the person approves (RFC 8628). Returns the token set with expires_at."""
    interval = float(device.get("interval") or 5)
    deadline = time.time() + float(device.get("expires_in") or 600)
    while time.time() < deadline:
        sleep(interval)
        resp = _post_form("/oauth/token", {"grant_type": DEVICE_GRANT, "device_code": device["device_code"], "client_id": client_id})
        body = _json(resp)
        if resp.status_code < 400 and body.get("access_token"):
            return _with_expiry(body)
        err = body.get("error")
        if err == "authorization_pending":
            continue
        if err == "slow_down":
            interval += 5
            continue
        raise NotSignedIn(f"VOSU sign-in did not complete: {err or resp.status_code} {body.get('error_description') or ''}".strip())
    raise NotSignedIn("VOSU sign-in timed out: the code was not approved in time")


# ---------------------------------------------------------------- storage

def save(client_id: str, tokens: dict, conn=None) -> None:
    sql = ("insert into vendor_tokens (vendor, client_id, ciphertext, updated_at) values (%s, %s, %s, now())"
           " on conflict (vendor) do update set client_id = excluded.client_id, ciphertext = excluded.ciphertext, updated_at = now()")
    if conn is not None:
        conn.execute(sql, (VENDOR, client_id, _seal(tokens)))
    else:
        db.execute(sql, (VENDOR, client_id, _seal(tokens)))
    with _cache_lock:
        _cache.clear()


def signed_in() -> bool:
    try:
        return db.fetch_one("select 1 from vendor_tokens where vendor = %s", (VENDOR,)) is not None
    except Exception:  # noqa: BLE001  (a database without the table)
        return False


def _refresh(client_id: str, tokens: dict) -> dict:
    resp = _post_form("/oauth/token", {"grant_type": "refresh_token", "refresh_token": tokens.get("refresh_token", ""), "client_id": client_id})
    body = _json(resp)
    if resp.status_code >= 500 or resp.status_code == 429:
        raise TransientError(f"VOSU token refresh: HTTP {resp.status_code}")
    if resp.status_code >= 400 or not body.get("access_token"):
        raise NotSignedIn(f"VOSU refused the stored sign-in ({body.get('error') or resp.status_code}): run scripts/vosu_login.py again")
    fresh = _with_expiry(body)
    fresh.setdefault("refresh_token", tokens.get("refresh_token"))   # a server that does not rotate keeps the old one valid
    return fresh


def access_token() -> str:
    """A valid access token: from memory, else from the database, else refreshed (one worker at a time, rotation saved atomically)."""
    now = time.time()
    with _cache_lock:
        if _cache.get("access_token") and _cache.get("expires_at", 0) - EARLY_SECONDS > now:
            return _cache["access_token"]
    with db.transaction() as conn:
        conn.execute("select pg_advisory_xact_lock(%s)", (REFRESH_LOCK,))
        row = conn.execute("select client_id, ciphertext from vendor_tokens where vendor = %s", (VENDOR,)).fetchone()
        if row is None:
            raise NotSignedIn("no VOSU sign-in is stored: run scripts/vosu_login.py")
        tokens = _open(row["ciphertext"])
        if not (tokens.get("access_token") and tokens.get("expires_at", 0) - EARLY_SECONDS > now):   # another worker may have refreshed already
            tokens = _refresh(row["client_id"], tokens)
            conn.execute("update vendor_tokens set ciphertext = %s, updated_at = now() where vendor = %s", (_seal(tokens), VENDOR))
    with _cache_lock:
        _cache.update(access_token=tokens["access_token"], expires_at=tokens["expires_at"])
    return tokens["access_token"]


def force_expire() -> None:
    """Mark the stored access token expired so the next call refreshes (used after a 401 with a token that looked valid)."""
    with db.transaction() as c:
        c.execute("select pg_advisory_xact_lock(%s)", (REFRESH_LOCK,))
        row = c.execute("select ciphertext from vendor_tokens where vendor = %s", (VENDOR,)).fetchone()
        if row:
            tokens = _open(row["ciphertext"])
            tokens["expires_at"] = 0
            c.execute("update vendor_tokens set ciphertext = %s, updated_at = now() where vendor = %s", (_seal(tokens), VENDOR))
    with _cache_lock:
        _cache.clear()
