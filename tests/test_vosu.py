"""Video on VOSU (Happy Wan for tier A, MAGI-2 for B2 and C since 15 Dec 2026): the encrypted sign-in, the MCP client, requests, prices, routing,
the per-vendor MAGI-2 cap and the fal failover. Everything runs as a dry run or against a fake HTTP layer; no real VOSU call is made."""
import json as js

import httpx
import pytest
from cryptography.fernet import Fernet
from helpers import at_gate, drive
from test_phase5 import client, env, gate, jobs_of, runner, start, to_gate, voices  # noqa: F401 (fixtures)

from app import db
from app.config import clear_config_cache
from app.media import costs, providers, requests
from app.vendors import falmedia, storage, vosu, vosu_auth


def shot(lines=0, attempts=0, render=8):
    return {"id": "11111111-1111-1111-1111-111111111111", "keyframe_r2_key": "k/kf.png", "render_duration": render, "attempts": attempts, "line_count": lines}


def set_config(key, value):
    from psycopg.types.json import Jsonb

    db.execute("update config set value = %s where key = %s", (Jsonb(value), key))
    clear_config_cache()


@pytest.fixture(autouse=True)
def fresh_vosu(request, monkeypatch):
    """No MCP session and no cached token leak between tests; a test with a database leaves no stored sign-in behind."""
    vosu._session.clear()
    vosu_auth._cache.clear()
    monkeypatch.setenv("VOSU_TOKEN_KEY", Fernet.generate_key().decode())
    yield
    vosu._session.clear()
    vosu_auth._cache.clear()
    if "env" in request.fixturenames or "runner" in request.fixturenames:
        db.execute("delete from vendor_tokens")


# ---------------------------------------------------------------- routing, quality, price

def test_happy_wan_and_magi_2_default_to_vosu_and_only_models_with_a_vosu_id_can_go_there(env):
    assert providers.video_vendor("happy_wan") == providers.video_vendor("magi_2") == "vosu"
    assert providers.video_vendor("seedance_2_0_i2v") == providers.video_vendor("seedance_2_0_ref") == "higgsfield"
    set_config("video_vendors", {"happy_wan": "vosu", "seedance_2_0_i2v": "vosu", "kling_avatar_v2_pro": "vosu"})
    assert providers.video_vendor("happy_wan") == "vosu"
    assert providers.video_vendor("seedance_2_0_i2v") == providers.video_vendor("kling_avatar_v2_pro") == "fal"   # no VOSU id configured: fal


def test_magi_2_can_be_a_draft_pilot_on_vosu_but_not_on_higgsfield(env):
    assert providers.clip_quality("pilot", {}, "magi_2") == "draft"                     # VOSU offers MAGI-2 at 720p
    set_config("video_vendors", {"magi_2": "higgsfield"})
    assert providers.clip_quality("pilot", {}, "magi_2") == "final"                     # Higgsfield: 1080p only


def test_tier_a_on_vosu_is_happy_wan_with_the_start_frame_at_9_16_and_a_fal_failover(env):
    r = requests.video_request("A", shot(0, render=9), "She looks out of the window.", True, vendor="vosu")
    assert r["vendor"] == "vosu" and r["model_key"] == "happy_wan" and r["endpoint"] == "vosu/happy-wan" and r["quality"] == "final"
    assert r["arguments"] == {"model": "happy-wan", "prompt": "She looks out of the window. The camera does not move.", "image_key": "k/kf.png",
                              "duration": 9, "aspect_ratio": "9:16", "resolution": "1080p"}            # Happy Wan has no sound switch: no options
    assert r["failover"]["endpoint"] == falmedia.KLING_V3 and r["failover"]["model_key"] == "kling_v3_pro"
    draft = requests.video_request("A", shot(0), "x", False, vendor="vosu", quality="draft")
    assert draft["arguments"]["resolution"] == "720p" and draft["quality"] == "draft"


def test_b2_and_c_on_vosu_are_magi_2_with_sound_only_when_nobody_speaks(env, monkeypatch):
    speaking = requests.video_request("B2", shot(2, render=6), "He answers.", False, vendor="vosu")
    silent = requests.video_request("C", shot(0, render=6), "A door slams.", False, vendor="vosu")
    assert speaking["arguments"]["model"] == silent["arguments"]["model"] == "magi-2"
    assert speaking["arguments"]["options"] == {"generate_audio": False} and silent["arguments"]["options"] == {"generate_audio": True}
    monkeypatch.setattr(storage, "presign_get", lambda key: f"https://r2.example/{key}?sig")
    sent = requests.resolve_keys(speaking["arguments"])
    assert sent["image_url"] == "https://r2.example/k/kf.png?sig" and "image_key" not in sent


def test_what_a_clip_costs_on_vosu(env):
    assert costs.clip_price("happy_wan", duration=5) == pytest.approx(5 * 4.8 * 0.05)                 # 24 credits = $1.20
    assert costs.clip_price("happy_wan", duration=5, quality="draft") == pytest.approx(5 * 2.4 * 0.05)
    assert costs.clip_price("magi_2", duration=4) == pytest.approx(4 * 2.226 * 0.05)                   # 8.9 credits, as VOSU charged for the test clip
    assert costs.clip_price("magi_2", duration=4, quality="draft") == pytest.approx(4 * 1.14 * 0.05)
    assert costs.clip_price("magi_2", duration=4, vendor="fal") == costs.clip_price("kling_v3_pro", duration=4, vendor="fal")   # after a failover


def _clip_job(vendor, model_key, n):
    from app.jobs import ledger

    return ledger.enqueue("video_clip", vendor=vendor, endpoint=f"{vendor}/{model_key}", request={"model_key": model_key, "n": n})


def test_magi_2_on_vosu_is_not_held_by_the_one_at_a_time_cap_of_higgsfield(env):
    from app.jobs import queue

    for n in (1, 2, 3):
        _clip_job("vosu", "magi_2", n)
    _clip_job("higgsfield", "magi_2", 4), _clip_job("higgsfield", "magi_2", 5)
    claimed = [j for j in (queue.claim("w1") for _ in range(6)) if j]
    assert sorted(j["vendor"] for j in claimed) == ["higgsfield", "vosu", "vosu", "vosu"]         # every VOSU clip; one Higgsfield clip
    db.execute("update jobs set status = 'queued', locked_by = null")
    set_config("model_concurrency", {"magi_2": 1})                                                   # a row saved before 15 Dec 2026: a bare key means Higgsfield
    claimed = [j for j in (queue.claim("w1") for _ in range(6)) if j]
    assert sorted(j["vendor"] for j in claimed) == ["higgsfield", "vosu", "vosu", "vosu"]


# ---------------------------------------------------------------- the MCP client

class FakeMcp:
    """VOSU's MCP endpoint: answers initialize with a session id, accepts notifications, then serves the given answers for other requests in order.
    An answer is (status, result) for a JSON reply, (status, result, 'sse') for an event stream, or an exception to raise."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls = []

    def __call__(self, url, json=None, headers=None, timeout=None):
        self.calls.append({"url": url, "json": json, "headers": headers})
        req = httpx.Request("POST", url)
        method = json.get("method")
        if method == "initialize":
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": json["id"], "result": {"protocolVersion": vosu.PROTOCOL_VERSION}},
                                  headers={"Mcp-Session-Id": "s-1"}, request=req)
        if method.startswith("notifications/"):
            return httpx.Response(202, request=req)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        status, result, *mode = answer
        body = {"jsonrpc": "2.0", "id": json["id"], "result": result}
        if mode == ["sse"]:
            return httpx.Response(status, text=f"event: message\ndata: {js.dumps(body)}\n\n", headers={"content-type": "text/event-stream"}, request=req)
        if status >= 400:
            return httpx.Response(status, json={"error": "x"}, request=req)
        return httpx.Response(status, json=body, request=req)

    def tool_calls(self):
        return [c for c in self.calls if c["json"].get("method") == "tools/call"]


def tool_result(payload: dict, error: bool = False) -> dict:
    return {"content": [{"type": "text", "text": js.dumps(payload) if not error else payload["text"]}], "isError": error}


@pytest.fixture()
def live(monkeypatch):
    monkeypatch.setenv("DRY_RUN", "0")
    monkeypatch.setattr(vosu_auth, "access_token", lambda: "tok-1")
    monkeypatch.setattr(vosu, "model_ids", lambda: {"happy_wan": "happy-wan", "magi_2": "magi-2"})
    import app.media.providers as prov
    monkeypatch.setattr(prov, "setting", lambda key: {"vosu_folder": "microdrama"}.get(key))

    def install(*answers):
        fake = FakeMcp(*answers)
        monkeypatch.setattr(vosu.httpx, "post", fake)
        return fake
    return install


def test_submit_opens_a_session_and_calls_generate_video_model_once_with_the_bearer_token(live):
    fake = live((200, tool_result({"jobId": "gen_vid_1", "creditCost": 19.2}), "sse"))
    assert vosu.submit({"model": "happy-wan", "prompt": "p", "duration": 4, "image_url": "https://r2/x.png"}) == "gen_vid_1"
    [call] = fake.tool_calls()
    assert call["json"]["params"]["name"] == "generate_video_model"
    assert call["json"]["params"]["arguments"] == {"model": "happy-wan", "prompt": "p", "duration": 4, "image_url": "https://r2/x.png", "count": 1, "folder": "microdrama"}
    assert call["headers"]["Authorization"] == "Bearer tok-1" and call["headers"]["Mcp-Session-Id"] == "s-1"


def test_a_lost_answer_to_a_generation_is_uncertain_and_is_not_sent_again(live):
    fake = live(httpx.ReadTimeout("slow"))
    with pytest.raises(vosu.SubmitUncertain):
        vosu.submit({"model": "magi-2", "prompt": "p", "duration": 4})
    assert len(fake.tool_calls()) == 1


def test_an_empty_balance_is_out_of_credit_and_an_unknown_model_is_model_unavailable(live):
    live((200, tool_result({"text": "Insufficient balance: this needs 19.2 credits"}, error=True)))
    with pytest.raises(vosu.OutOfCredit):
        vosu.submit({"model": "happy-wan", "prompt": "p", "duration": 4})
    vosu._session.clear()
    live((200, tool_result({"text": "Unknown model 'nope'"}, error=True)))
    with pytest.raises(vosu.ModelUnavailable):
        vosu.submit({"model": "nope", "prompt": "p", "duration": 4})


def test_a_rejected_token_is_refreshed_once(live, monkeypatch):
    expired = []
    monkeypatch.setattr(vosu_auth, "force_expire", lambda: expired.append(1))
    fake = live((401, {}), (200, tool_result({"jobId": "gen_vid_2"})))
    assert vosu.submit({"model": "happy-wan", "prompt": "p", "duration": 4}) == "gen_vid_2"
    assert expired == [1] and len(fake.tool_calls()) == 2


def test_polling_maps_every_status_and_finds_the_video_url(live):
    job = {"vendor_request_id": "gen_vid_3"}
    entry = {"kind": "video", "jobId": "gen_vid_3"}
    live((200, tool_result({"jobs": [{**entry, "status": "processing", "done": False}]})))
    assert vosu.poll_status(job) == ("pending", None)
    live((200, tool_result({"jobs": [{**entry, "status": "completed", "done": True, "videoUrl": "https://cdn.vosu.ai/v/a.mp4",
                                      "imageUrl": "https://cdn.vosu.ai/v/a.jpg"}]})))
    state, payload = vosu.poll_status(job)
    assert state == "done" and falmedia.video_url(payload) == "https://cdn.vosu.ai/v/a.mp4"
    live((200, tool_result({"jobs": [{**entry, "status": "failed", "error": "moderated"}]})))
    assert vosu.poll_status(job) == ("error", "failed: moderated")


def test_the_dry_run_never_calls_vosu(env, monkeypatch):
    monkeypatch.setattr(vosu.httpx, "post", lambda *a, **k: pytest.fail("no HTTP in a dry run"))
    assert vosu.submit({"model": "happy-wan"}).startswith("dry-vosu-")
    state, payload = vosu.poll_status({"vendor_request_id": "dry-vosu-1"})
    assert state == "done" and falmedia.video_url(payload).startswith("file://")


# ---------------------------------------------------------------- the sign-in

class FakeTokenEndpoint:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, url, data=None, headers=None, timeout=None):
        self.calls.append({"url": url, "data": data})
        status, body = self.responses.pop(0)
        return httpx.Response(status, json=body, request=httpx.Request("POST", url))


def test_the_sign_in_is_stored_encrypted_and_a_rotated_refresh_token_replaces_the_old_one(env, monkeypatch):
    vosu_auth.save(vosu_auth.client_id(), {"access_token": "access-token-one", "refresh_token": "refresh-token-one", "expires_at": 0})
    raw = bytes(db.fetch_one("select ciphertext from vendor_tokens where vendor = 'vosu'")["ciphertext"])
    assert b"refresh-token-one" not in raw and b"access-token-one" not in raw and b"token" not in raw
    fake = FakeTokenEndpoint((200, {"access_token": "access-token-two", "refresh_token": "refresh-token-two", "expires_in": 3600}))
    monkeypatch.setattr(vosu_auth.httpx, "post", fake)
    assert vosu_auth.access_token() == "access-token-two"
    assert fake.calls[0]["data"] == {"grant_type": "refresh_token", "refresh_token": "refresh-token-one", "client_id": vosu_auth.client_id()}
    stored = vosu_auth._open(db.fetch_one("select ciphertext from vendor_tokens where vendor = 'vosu'")["ciphertext"])
    assert stored["refresh_token"] == "refresh-token-two"
    assert vosu_auth.access_token() == "access-token-two" and len(fake.calls) == 1        # cached in memory until it nears expiry


def test_a_token_still_valid_in_the_database_is_used_without_a_refresh(env, monkeypatch):
    import time

    vosu_auth.save("cid", {"access_token": "a1", "refresh_token": "r1", "expires_at": time.time() + 3600})   # another worker refreshed already
    monkeypatch.setattr(vosu_auth.httpx, "post", lambda *a, **k: pytest.fail("no refresh needed"))
    assert vosu_auth.access_token() == "a1"


def test_without_a_stored_sign_in_or_a_key_or_with_a_refused_refresh_it_is_not_signed_in(env, monkeypatch):
    with pytest.raises(vosu_auth.NotSignedIn, match="vosu_login"):
        vosu_auth.access_token()
    vosu_auth.save("cid", {"access_token": "a1", "refresh_token": "r1", "expires_at": 0})
    monkeypatch.setattr(vosu_auth.httpx, "post", FakeTokenEndpoint((400, {"error": "invalid_grant"})))
    with pytest.raises(vosu_auth.NotSignedIn, match="invalid_grant"):
        vosu_auth.access_token()
    monkeypatch.setenv("VOSU_TOKEN_KEY", Fernet.generate_key().decode())            # a different key cannot read the stored token
    with pytest.raises(vosu_auth.NotSignedIn, match="decrypted"):
        vosu_auth.access_token()
    monkeypatch.delenv("VOSU_TOKEN_KEY")
    with pytest.raises(vosu_auth.NotSignedIn, match="VOSU_TOKEN_KEY"):
        vosu_auth.access_token()


def test_the_device_sign_in_waits_for_approval_and_slows_down_when_asked(monkeypatch):
    fake = FakeTokenEndpoint((400, {"error": "authorization_pending"}), (400, {"error": "slow_down"}),
                             (200, {"access_token": "a", "refresh_token": "r", "expires_in": 60}))
    monkeypatch.setattr(vosu_auth.httpx, "post", fake)
    slept = []
    tokens = vosu_auth.wait_for_device_token("cid", {"device_code": "d", "interval": 5, "expires_in": 600}, sleep=slept.append)
    assert tokens["access_token"] == "a" and tokens["refresh_token"] == "r" and slept == [5.0, 5.0, 10.0]
    assert fake.calls[0]["data"]["grant_type"] == vosu_auth.DEVICE_GRANT


# ---------------------------------------------------------------- end to end (dry run)

def test_the_poller_asks_vosu_for_a_vosu_job(env, monkeypatch):
    from app.jobs import poller

    seen = []
    monkeypatch.setattr(vosu, "poll_status", lambda job: seen.append("vosu") or ("pending", None))
    poller.default_status({"vendor": "vosu", "vendor_request_id": "r"})
    assert seen == ["vosu"]


def _to_pilot_gate(runner):
    from app import budget

    c = client()
    sid = start(c)
    to_gate(runner, c, sid, 3)
    with db.transaction() as conn:       # a roomy budget keeps these tests about routing, not the 125% hold
        budget.create_budget(conn, sid, "pilot", 1000)
    assert gate(c, sid, 3, decision="approve", voices=json_voices(sid)).status_code == 303
    drive(runner, sid, at_gate(4))
    return sid


def json_voices(sid):
    return js.dumps(voices(sid))


def test_a_dry_run_pilot_renders_happy_wan_and_magi_2_on_vosu_and_logs_vosu_costs(runner):
    sid = _to_pilot_gate(runner)
    jobs = jobs_of(sid, "video_clip")
    on_vosu = [j for j in jobs if j["request"]["model_key"] in ("happy_wan", "magi_2")]
    assert on_vosu and {j["vendor"] for j in on_vosu} == {"vosu"} and {j["status"] for j in jobs} == {"succeeded"}
    assert all(j["vendor_request_id"].startswith("dry-vosu-") for j in on_vosu)
    assert "vosu" in {r["vendor"] for r in db.fetch_all("select c.vendor from cost_log c join jobs j on j.id = c.job_id where j.kind = 'video_clip'")}


def test_without_a_vosu_sign_in_every_vosu_clip_is_rendered_on_fal(runner, monkeypatch):
    def refuse(arguments):
        raise vosu_auth.NotSignedIn("no VOSU sign-in is stored: run scripts/vosu_login.py")
    monkeypatch.setattr(vosu, "submit", refuse)
    sid = _to_pilot_gate(runner)
    jobs = jobs_of(sid, "video_clip")
    moved = [j for j in jobs if "failed_over" in j["request"]]
    assert moved and all(j["vendor"] == "fal" and j["endpoint"] == falmedia.KLING_V3 and "vosu_login" in j["request"]["failed_over"] for j in moved)
    assert {j["status"] for j in jobs} == {"succeeded"}
