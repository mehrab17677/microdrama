"""Chained shots (config last_frame_handoff): the real last frame of a finished shot is the start frame of the next shot in a continuous run, released the
moment it exists; pipelined lip-sync; critical-path-first claiming; the fall-back to an ordinary keyframe. Dry runs only."""
import json

import pytest
from helpers import at_gate, drive
from test_phase5 import client, env, gate, jobs_of, runner, start, to_gate, voices  # noqa: F401 (fixtures)

from app import db
from app.config import clear_config_cache
from app.jobs import chains as chain_jobs
from app.media import chains
from app.stages import shots as shots_stage


def set_config(key, value):
    from psycopg.types.json import Jsonb

    db.execute("update config set value = %s where key = %s", (Jsonb(value), key))
    clear_config_cache()


def spec(idx, scene=1, set_code="SET01", tod="day", chars=(("CH01", "W01"),), cont=True, **extra):
    return {"idx": idx, "scene_index": scene, "set_code": set_code, "time_of_day": tod, "continues_previous": cont, "is_hook": idx == 0,
            "characters": [{"code": c, "outfit_code": o} for c, o in chars], "placement_kind": None, **extra}


TIERS_OK = {"A", "B2", "C", "S"}


# ---------------------------------------------------------------- the rules

def test_a_shot_chains_only_when_marked_and_the_moment_really_continues():
    s = [spec(0, cont=False), spec(1), spec(2, scene=2), spec(3, chars=(("CH01", "W02"),)), spec(4, chars=(("CH02", "W01"),)), spec(5, cont=False), spec(6)]
    links, notes = chains.link(s, ["A"] * 7, 5, TIERS_OK)
    assert links == {1: 0, 6: 5}
    assert any("scene index changes" in n for n in notes) and any("same outfit" in n for n in notes)


def test_inserts_avatars_hooks_and_brand_shots_never_chain():
    s = [spec(0), spec(1), spec(2), spec(3, placement_kind="product_shown"), spec(4)]
    assert chains.link(s, ["A", "B1", "INSERT", "A", "A"], 5, TIERS_OK)[0] == {}
    reasons = [chains.can_follow(s[0], "A", s[1], "B1", TIERS_OK), chains.can_follow(s[1], "B1", s[2], "INSERT", TIERS_OK),
               chains.can_follow(s[2], "A", s[3], "A", TIERS_OK), chains.can_follow(s[0], "A", spec(0), "A", TIERS_OK)]
    assert all(reasons)                                                                  # each refused, with a reason


def test_a_chain_is_cut_at_its_maximum_length_and_annotated_with_what_follows():
    s = [spec(0, cont=False)] + [spec(i) for i in range(1, 6)]
    links, notes = chains.link(s, ["A"] * 6, 3, TIERS_OK)
    assert links == {1: 0, 2: 1, 4: 3, 5: 4} and any("handoff_max_chain" in n for n in notes)
    marked = chains.annotate(s, links)
    assert [m["chain"]["rest"] for m in marked] == [2, 1, 0, 2, 1, 0]
    assert marked[0]["chain"] == {"pred": None, "next": 1, "rest": 2} and marked[2]["chain"]["next"] is None


def test_the_hand_off_frame_is_the_last_frame_the_viewer_sees():
    assert chains.frame_time(4.2, 5.0, 25) == pytest.approx(4.16)      # the compile trims to the planned length
    assert chains.frame_time(6.0, 4.24, 25) == pytest.approx(4.2)      # a clip shorter than planned is held on its own last frame
    assert chains.frame_time(3.0, 4.0, None) == pytest.approx(3.0 - 1 / 24)


# ---------------------------------------------------------------- end to end (dry run)

def _all_continue(monkeypatch):
    """The dry-run director marks every shot after the first as continuing; the code keeps only the eligible ones."""
    real = shots_stage.fixture_shot_list

    def marked(sid, episode):
        out = real(sid, episode)
        return out.model_copy(update={"shots": [s.model_copy(update={"continues_previous": i > 0}) for i, s in enumerate(out.shots)]})
    monkeypatch.setattr(shots_stage, "fixture_shot_list", marked)


def _to_pilot(runner):
    from app import budget

    c = client()
    sid = start(c)
    to_gate(runner, c, sid, 3)
    with db.transaction() as conn:
        budget.create_budget(conn, sid, "pilot", 1000)
    assert gate(c, sid, 3, decision="approve", voices=json.dumps(voices(sid))).status_code == 303
    drive(runner, sid, at_gate(4))
    return sid


def _shots(sid):
    return db.fetch_all("select s.*, e.number episode_number from shots s join episodes e on e.id = s.episode_id where s.series_id = %s and e.batch = 'pilot'"
                        " order by e.number, s.idx", (sid,))


def test_chained_shots_start_from_the_real_last_frame_and_are_released_in_the_running_step(runner, monkeypatch):
    set_config("last_frame_handoff", True)
    _all_continue(monkeypatch)
    sid = _to_pilot(runner)
    shots = _shots(sid)
    by_pos = {(s["episode_id"], s["idx"]): s for s in shots}
    successors = [s for s in shots if ((s["spec"].get("chain") or {}).get("pred")) is not None]
    assert successors, "the dry-run shot list has continuing shots of tiers A and B2 in one scene"
    keyframe_jobs = {j["shot_id"] for j in jobs_of(sid, "image_keyframe")}
    for s in successors:
        pred = by_pos[(s["episode_id"], s["spec"]["chain"]["pred"])]
        assert pred["last_frame_r2_key"] and s["keyframe_r2_key"] == pred["last_frame_r2_key"]          # started from the predecessor's real last frame
        assert s["id"] not in keyframe_jobs                                                             # no keyframe image was drawn for it
        clip = next(j for j in jobs_of(sid, "video_clip") if j["shot_id"] == s["id"])
        pred_jobs = [j for j in jobs_of(sid, "video_clip") + jobs_of(sid, "lipsync") if j["shot_id"] == pred["id"]]
        assert clip["wait_group"] in {j["wait_group"] for j in pred_jobs}                               # released inside the running step, not a new wave
        assert clip["request"]["arguments"].get("image_key") == pred["last_frame_r2_key"] or clip["request"]["arguments"].get("start_image_key") == pred["last_frame_r2_key"]
        assert "do not replay" in shots_stage.continuation_line(s).lower() or "Do not replay" in shots_stage.continuation_line(s)
    assert {s["status"] for s in shots} <= {"qa_passed", "ready", "needs_human"} and "chain_wait" not in {s["status"] for s in shots}
    assert {j["status"] for j in jobs_of(sid, "video_clip")} == {"succeeded"}


def test_a_chain_that_cannot_continue_gives_the_shot_its_own_keyframe(runner, monkeypatch):
    set_config("last_frame_handoff", True)
    _all_continue(monkeypatch)
    monkeypatch.setattr(chain_jobs, "_gate", lambda sid, nxt, png: "the face check failed (test)")
    sid = _to_pilot(runner)
    shots = {str(s["id"]): s for s in _shots(sid)}
    noted = db.fetch_all("select detail ->> 'shot_id' shot_id from audit_log where series_id = %s and action like 'note:chain_break:%%'", (sid,))
    broken = [shots[n["shot_id"]] for n in noted if n["shot_id"] in shots]
    assert broken
    frames = {s["last_frame_r2_key"] for s in shots.values() if s["last_frame_r2_key"]}
    for s in broken:                                                                    # back on the ordinary path after settle_chains: its own (or a cached) keyframe
        assert not s["spec"].get("chain") and s["keyframe_r2_key"] and s["keyframe_r2_key"] not in frames
        assert s["status"] in ("ready", "qa_passed", "needs_human")
    assert "chain_wait" not in {s["status"] for s in shots.values()}


def test_with_the_setting_off_no_shot_waits_for_another(runner, monkeypatch):
    _all_continue(monkeypatch)                                                          # the director's flags are ignored
    sid = _to_pilot(runner)
    shots = _shots(sid)
    assert not any(s["spec"].get("chain") for s in shots) and not any(s["last_frame_r2_key"] for s in shots)


def test_pipelined_lipsync_starts_inside_the_clips_step(runner):
    set_config("pipeline_lipsync", True)
    sid = _to_pilot(runner)
    syncs = jobs_of(sid, "lipsync")
    assert syncs and all(":clips:" in j["wait_group"] for j in syncs)


def test_the_longest_remaining_chain_is_claimed_first_within_a_series(env):
    from app.jobs import ledger, queue

    sid = start(client())
    short = ledger.enqueue("fake", series_id=sid, vendor="test", request={"n": 1}, priority=0)
    long = ledger.enqueue("fake", series_id=sid, vendor="test", request={"n": 2}, priority=2)
    assert queue.claim("w")["id"] == long["id"] and queue.claim("w")["id"] == short["id"]


def test_after_the_pilot_approval_chained_shots_start_again_from_the_full_quality_frames(runner, monkeypatch):
    set_config("last_frame_handoff", True)
    _all_continue(monkeypatch)
    sid = _to_pilot(runner)
    draft_frames = {s["id"]: s["keyframe_r2_key"] for s in _shots(sid) if (s["spec"].get("chain") or {}).get("pred") is not None}
    assert draft_frames and all(k.endswith("_draft.png") for k in draft_frames.values() if k)   # the pilot ran as a draft: its frames are draft frames
    c = client()
    assert c.post(f"/productions/{sid}/pilot", data={"decision": "continue"}).status_code == 303
    drive(runner, sid, at_gate(5))
    after = {s["id"]: s for s in db.fetch_all("select * from shots where id = any(%s)", (list(draft_frames),))}
    rerun = [s for sid_, s in after.items() if s["spec"].get("rendered_quality") == "final" and draft_frames[sid_]]
    assert rerun and all(s["keyframe_r2_key"] and not s["keyframe_r2_key"].endswith("_draft.png") for s in rerun)   # released again from the final frame
    assert "chain_wait" not in {r["status"] for r in db.fetch_all("select status from shots where series_id = %s", (sid,))}
