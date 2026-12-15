"""New references instead of re-rolls, and the reference bank (config repair_refs). Dry runs; the QA results are injected as test_phase9 does."""
from test_phase5 import client, env, runner, start  # noqa: F401 (fixtures)
from test_phase9 import episode1_shot, jobs_for, to_pilot_gate, vq

from app import db
from app.config import clear_config_cache
from app.jobs.handlers import build_handlers
from app.media import repair_refs


def set_config(key, value):
    from psycopg.types.json import Jsonb

    db.execute("update config set value = %s where key = %s", (Jsonb(value), key))
    clear_config_cache()


def _episode(shot):
    return db.fetch_one("select number from episodes where id = %s", (shot["episode_id"],))["number"]


def fail_twice_then_pass(category="action"):
    def failing(shot):
        if _episode(shot) == 1 and shot["idx"] == 0 and shot["attempts"] < 2:
            return vq(severity="major", category=category, action_happens=False, artefacts=["the hand passes through the cup"])
        return None
    return failing


def test_a_shot_that_fails_the_same_way_twice_gets_a_new_reference_and_its_still_joins_the_bank(runner, monkeypatch):
    set_config("repair_refs", True)
    sid = to_pilot_gate(runner, failing=fail_twice_then_pass(), monkeypatch=monkeypatch)
    shot = episode1_shot(sid, 0)
    assert shot["status"] == "qa_passed" and shot["attempts"] == 2
    actions = [r["detail"]["text"] for r in db.fetch_all("select detail from audit_log where series_id = %s and action = 'note:repair:1:0' order by created_at", (sid,))]
    assert actions == ["rerender", "new_reference"]                                        # the first failure re-rolls; the same failure again gets new pixels
    [log] = db.fetch_all("select * from repair_log where shot_id = %s", (shot["id"],))
    assert log["category"] == "action" and log["attempt"] == 2 and log["outcome"] == "passed" and log["ref_asset_id"]
    assert any("hand passes through the cup" in c for c in log["guidance"]["change"])
    kf = [j for j in jobs_for(sid, "image_keyframe", shot["id"]) if j["request"].get("attempt") == 2]
    assert kf and kf[0]["request"].get("rr") == str(log["id"])                           # new work for the ledger
    asset = db.fetch_one("select * from character_assets where id = %s", (log["ref_asset_id"],))
    assert asset["kind"] == "repair_ref" and asset["approved"] and asset["passes"] == 1 and asset["r2_key_clean"] == shot["keyframe_r2_key"]
    # a later keyframe of the same character in the same outfit uses the bank still as an extra reference
    spec = shot["spec"]
    refs, labels, _ = build_handlers.keyframe_references(sid, {**spec, "repair_ref": None})
    assert any("as drawn well before" in l for l in labels)
    assert "Change: " in build_handlers.repair_block({"repair_ref": {"category": "action", "change": ["x"], "preserve": ["y"], "prev_frame_key": "k"}})


def test_a_new_reference_that_still_fails_is_never_reused(runner, monkeypatch):
    set_config("repair_refs", True)

    def always(shot):
        return vq(severity="major", category="action", action_happens=False) if _episode(shot) == 1 and shot["idx"] == 0 else None
    sid = to_pilot_gate(runner, failing=always, monkeypatch=monkeypatch)
    shot = episode1_shot(sid, 0)
    logs = db.fetch_all("select * from repair_log where shot_id = %s", (shot["id"],))
    assert logs and {l["outcome"] for l in logs} == {"failed"}
    assert not db.fetch_all("select 1 from character_assets where kind = 'repair_ref' and approved and series_id = %s", (sid,))


def test_with_the_setting_off_a_repeated_failure_is_re_rolled_as_before(runner, monkeypatch):
    sid = to_pilot_gate(runner, failing=fail_twice_then_pass(), monkeypatch=monkeypatch)
    actions = [r["detail"]["text"] for r in db.fetch_all("select detail from audit_log where series_id = %s and action = 'note:repair:1:0' order by created_at", (sid,))]
    assert "new_reference" not in actions and not db.fetch_all("select 1 from repair_log")


def test_bank_stills_that_rarely_lead_to_a_pass_are_retired(env):
    sid = start(client())
    char = db.fetch_one("insert into characters (series_id, code, name, role, is_lead, visual_description) values (%s, 'CH09', 'X', 'r', false, 'v') returning id", (sid,))
    good = db.fetch_one("insert into character_assets (series_id, character_id, kind, tags, r2_key_clean, approved, uses, passes) values (%s,%s,'repair_ref','{\"outfit\":\"W01\"}','k1',true,4,3) returning id", (sid, char["id"]))
    weak = db.fetch_one("insert into character_assets (series_id, character_id, kind, tags, r2_key_clean, approved, uses, passes) values (%s,%s,'repair_ref','{\"outfit\":\"W01\"}','k2',true,5,0) returning id", (sid, char["id"]))
    assert [r["id"] for r in repair_refs.bank_for(sid, "CH09", "W01", 5)] == [good["id"], weak["id"]]
    assert repair_refs.retire_weak() == 1
    assert [r["id"] for r in repair_refs.bank_for(sid, "CH09", "W01", 5)] == [good["id"]]
