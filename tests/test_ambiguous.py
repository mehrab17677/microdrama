"""The ambiguous-submission guard: a paid request that was sent but whose answer was lost (or whose worker died before recording the vendor's id)
is parked as 'ambiguous' for a person, never resent automatically to a vendor that cannot recognise a repeat (fal, VOSU)."""
from types import SimpleNamespace

import httpx
import pytest
from test_phase2 import env, job, make_episode, make_series, make_user, spent, status, video_job, video_setup  # noqa: F401 (fixtures)

from app import db
from app.config import clear_config_cache
from app.graphs import runner
from app.jobs import ledger, poller, queue, worker
from app.jobs.errors import AmbiguousSubmit
from app.jobs.handlers import register
from app.vendors import falmedia, vosu


def set_guard(on: bool):
    from psycopg.types.json import Jsonb

    db.execute("update config set value = %s where key = 'ambiguous_submission_guard'", (Jsonb(on),))
    clear_config_cache()


def test_a_dead_worker_after_a_paid_submission_started_is_parked_not_resent(env):
    s, ep, owner, admin = video_setup(100)
    j = video_job(s, ep, 4)
    assert queue.claim("dead")["id"] == j["id"] and spent(s) == 4
    ledger.mark_submit_started(j["id"])
    db.execute("update jobs set locked_at = now() - interval '20 minutes' where id = %s", (j["id"],))
    poller.tick()
    row = status(j["id"])
    assert row["status"] == "ambiguous" and "may be generating" in row["error"]
    assert spent(s) == 4                                                        # not refunded: the vendor may be billing it
    assert queue.claim("w2") is None                                            # and never claimed again by itself
    assert db.fetch_one("select count(*) n from alerts where kind = 'job_ambiguous'")["n"] == 2   # owner and admin


def test_without_the_marker_or_with_the_guard_off_a_dead_workers_job_is_requeued_as_before(env):
    s, ep, *_ = video_setup(100)
    a = video_job(s, ep, 4)
    queue.claim("dead")
    db.execute("update jobs set locked_at = now() - interval '20 minutes' where id = %s", (a["id"],))
    poller.tick()
    assert status(a["id"])["status"] == "queued"                               # died before any request was sent: safe to resend
    set_guard(False)
    b = video_job(s, ep, 3)
    db.execute("update jobs set status = 'succeeded' where id = %s", (a["id"],))
    queue.claim("dead")
    ledger.mark_submit_started(b["id"])                                       # the guard is off: no marker is written
    db.execute("update jobs set locked_at = now() - interval '20 minutes' where id = %s", (b["id"],))
    poller.tick()
    assert status(b["id"])["status"] == "queued"


def test_a_lost_answer_parks_the_job_and_keeps_its_group_waiting(env):
    def lost(j):
        raise AmbiguousSubmit("fal: ReadTimeout after sending")
    register("fake", SimpleNamespace(submit=lost, finalize=lambda j: {}))
    s = make_series(make_user(), status="waiting_jobs")
    j = job(s, wait_group="g1")
    db.execute("update series set waiting_group = 'g1' where id = %s", (s,))
    worker.run_one("w")
    assert status(j["id"])["status"] == "ambiguous"
    assert runner.resume_finished_groups() == 0                                 # the graph waits for a person
    set_guard(False)
    k = job(s, wait_group="g2")
    worker.run_one("w")
    assert status(k["id"])["status"] == "failed"                               # guard off: an ordinary failure, as before


def test_recording_the_vendor_id_is_retried_and_a_lost_id_parks_the_job(env, monkeypatch):
    register("fake", SimpleNamespace(submit=lambda j: "vendor-77", finalize=lambda j: {}))
    calls = []

    def flaky(job_id, rid, conn=None):
        calls.append(rid)
        raise RuntimeError("database gone")
    monkeypatch.setattr(ledger, "mark_submitted", flaky)
    j = job()
    worker.run_one("w")
    row = status(j["id"])
    assert len(calls) == 4 and row["status"] == "ambiguous" and "vendor-77" in row["error"]


def test_a_person_resolves_an_ambiguous_job(env):
    s, ep, owner, admin = video_setup(100)
    a, b = video_job(s, ep, 4), video_job(s, ep, 5)
    for j in (a, b):
        queue.claim("w")
        ledger.park_ambiguous(j["id"], "lost")
    assert spent(s) == 9
    assert ledger.resolve_ambiguous(a["id"], "resubmit", admin)
    assert status(a["id"])["status"] == "queued" and spent(s) == 5             # refunded, and charged again when it is claimed
    assert queue.claim("w")["id"] == a["id"] and spent(s) == 9
    assert ledger.resolve_ambiguous(b["id"], "fail", admin)
    assert status(b["id"])["status"] == "failed" and spent(s) == 4
    assert not ledger.resolve_ambiguous(b["id"], "fail", admin)                # decided once
    assert {r["action"] for r in db.fetch_all("select action from audit_log where action like 'job.ambiguous_%'")} == {"job.ambiguous_resubmit", "job.ambiguous_fail"}
    with pytest.raises(ValueError):
        ledger.resolve_ambiguous(a["id"], "maybe", admin)


def test_fal_is_submitted_with_one_post_and_a_lost_answer_is_ambiguous(env, monkeypatch):
    from app.jobs.errors import PermanentError, TransientError

    monkeypatch.setenv("DRY_RUN", "0")
    monkeypatch.setenv("FAL_KEY", "id:secret")
    calls = []

    def post_with(outcome):
        def post(url, json=None, params=None, headers=None, timeout=None):
            calls.append({"url": url, "json": json, "params": params, "headers": headers})
            if isinstance(outcome, Exception):
                raise outcome
            status, body = outcome
            return httpx.Response(status, json=body, request=httpx.Request("POST", url))
        return post

    monkeypatch.setattr(falmedia.httpx, "post", post_with((200, {"request_id": "req-1", "status_url": "s", "response_url": "r", "cancel_url": "c"})))
    assert falmedia.submit("fal-ai/kling-video/v3/pro/image-to-video", {"prompt": "p"}) == "req-1"
    assert calls[0]["url"] == "https://queue.fal.run/fal-ai/kling-video/v3/pro/image-to-video" and calls[0]["json"] == {"prompt": "p"}
    assert calls[0]["headers"]["Authorization"] == "Key id:secret"
    for outcome, error in ((httpx.ReadTimeout("slow"), AmbiguousSubmit), (httpx.RemoteProtocolError("cut"), AmbiguousSubmit), ((500, {}), AmbiguousSubmit),
                           (httpx.ConnectError("refused"), TransientError), ((429, {}), TransientError), ((503, {}), TransientError),
                           ((422, {"detail": "bad"}), PermanentError)):
        calls.clear()
        monkeypatch.setattr(falmedia.httpx, "post", post_with(outcome))
        with pytest.raises(error):
            falmedia.submit("fal-ai/latentsync", {})
        assert len(calls) == 1                                                  # never sent twice here


def test_a_lost_vosu_answer_is_an_ambiguous_submission():
    assert issubclass(vosu.SubmitUncertain, AmbiguousSubmit)

