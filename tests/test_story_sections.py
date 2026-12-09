"""Story review in three sections (Gate 2a summary, 2b cast, 2c beats and scripts): schema, generation, edits, regeneration."""
import json

import pytest
from helpers import at_gate, drive
from test_phase5 import client, env, gate, jobs_of, runner, start  # noqa: F401 (fixtures)

from app import db
from app.graphs import common
from app.stages import story


# ---------------------------------------------------------------- phase 1: rows are the source of truth

def test_the_cast_fields_that_lived_only_in_the_bible_json_are_columns_and_the_view_reads_the_tables(runner):
    c = client()
    sid = start(c)
    drive(runner, sid, at_gate(2))
    lead = db.fetch_one("select age, personality, speaks, slot_role, human_edited from characters where series_id = %s and code = 'CH01'", (sid,))
    assert lead == {"age": 28, "personality": "guarded", "speaks": True, "slot_role": "female lead", "human_edited": False}
    view = story.bible_view(sid)
    assert [(ch.code, ch.slot_role) for ch in view.characters] == [("CH01", "female lead"), ("CH02", None)]
    assert len(view.sets) == 4 and view.sets[0].times_of_day == ["day", "night"]
    # a change to the rows shows up in the view (and in what the prompts and validators read)
    db.execute("update characters set name = 'Edited', speaks = false where series_id = %s and code = 'CH02'", (sid,))
    view = story.bible_view(sid)
    assert view.characters[1].name == "Edited" and view.characters[1].speaks is False
    assert common.speaking_codes(sid) == {"CH01"}
    assert story.series_context(sid)["bible"].characters[1].name == "Edited"


def test_new_columns_have_safe_defaults(env):
    row = db.fetch_one("select column_name from information_schema.columns where table_name = 'series' and column_name = 'runtime_min_seconds'")
    assert row
    for table, column in (("dialogue_lines", "tts_text"), ("characters", "speech_style"), ("episodes", "script_edited"), ("story_bibles", "source")):
        assert db.fetch_one("select 1 from information_schema.columns where table_name = %s and column_name = %s", (table, column)), (table, column)
    with pytest.raises(Exception):      # the range must be ordered
        db.execute("insert into series (owner_id, title, category, language, status, current_stage, thread_id, runtime_min_seconds, runtime_max_seconds)"
                   " select id, 't', 'standard', 'en', 'running', 'story', gen_random_uuid()::text, 90, 75 from users limit 1")


# ---------------------------------------------------------------- phase 2: three gates, one number

def test_parse_gate_reads_the_story_sections_and_the_other_gates():
    from app.models.enums import SeriesStage, parse_gate, story_stage

    assert parse_gate("gate2_cast") == (2, "cast") and parse_gate("gate3") == (3, None) and parse_gate("gate0") == (0, None)
    assert parse_gate("story") is None and parse_gate("done") is None and parse_gate("gatex") is None
    assert [story_stage(s) for s in ("summary", "cast", "script")] == [SeriesStage.gate2_summary, SeriesStage.gate2_cast, SeriesStage.gate2_script]


def test_the_story_review_opens_summary_then_cast_then_script_and_each_decision_is_its_own_round(runner):
    from helpers import at_gate

    c = client()
    sid = start(c)
    drive(runner, sid, at_gate("2a"))
    page = c.get(f"/productions/{sid}/review/story")                              # no section: the open one is shown
    assert page.status_code == 200 and 'name="section" value="summary"' in page.text
    assert c.get(f"/productions/{sid}/review/story/nonsense").status_code == 404
    # the wrong section is a 409, an unknown one a 400, and the summary and cast sections only approve
    assert c.post(f"/productions/{sid}/gate/2", data={"section": "cast", "decision": "approve"}).status_code == 409
    assert c.post(f"/productions/{sid}/gate/2", data={"section": "extras", "decision": "approve"}).status_code == 400
    assert c.post(f"/productions/{sid}/gate/2", data={"section": "summary", "decision": "reject", "notes": "n", "target": "bible"}).status_code == 400     # no reject any more
    assert c.post(f"/productions/{sid}/gate/2", data={"section": "summary", "decision": "regenerate"}).status_code == 400                           # feedback is needed
    assert c.post(f"/productions/{sid}/gate/3", data={"section": "summary", "decision": "approve"}).status_code == 400     # only gate 2 has sections
    assert c.post(f"/productions/{sid}/gate/2", data={"section": "summary", "decision": "approve"}).status_code == 303
    drive(runner, sid, at_gate("2b"))
    assert db.fetch_one("select current_stage from series where id = %s", (sid,))["current_stage"] == "gate2_cast"
    # without a section the open one is meant
    assert c.post(f"/productions/{sid}/gate/2", data={"decision": "approve"}).status_code == 303
    drive(runner, sid, at_gate("2c"))
    rows = db.fetch_all("select section, round, decision from gate_decisions where series_id = %s and gate = 2 order by created_at", (sid,))
    assert [(r["section"], r["round"], r["decision"]) for r in rows] == [("summary", 1, "approve"), ("cast", 1, "approve")]


def test_a_script_regeneration_leaves_the_earlier_sections_approved(runner):
    from helpers import at_gate

    c = client()
    sid = start(c)
    drive(runner, sid, at_gate(2))                                                # summary and cast approved on the way
    regen = json.dumps({"episodes": [{"number": 1, "what": "script", "feedback": "sharper"}]})
    assert c.post(f"/productions/{sid}/gate/2", data={"section": "script", "decision": "regenerate", "regen": regen}).status_code == 303
    drive(runner, sid, at_gate("2c"))                                             # straight back to the last section
    assert db.fetch_one("select current_stage from series where id = %s", (sid,))["current_stage"] == "gate2_script"
    sections = [r["section"] for r in db.fetch_all("select section from gate_decisions where series_id = %s and gate = 2 order by created_at", (sid,))]
    assert sections == ["summary", "cast", "script"]
    assert common.gate_revs(sid, 2) == 1 and common.gate_revs(sid, 2, "script") == 1 and common.gate_revs(sid, 2, "cast") == 0


# ---------------------------------------------------------------- phase 3: generation in sections, regeneration with context

def to_cast_section(runner, c, sid):
    """Drive to Gate 2b: the summary is approved on the way."""
    drive(runner, sid, at_gate("2a"))
    assert c.post(f"/productions/{sid}/gate/2", data={"section": "summary", "decision": "approve"}).status_code == 303
    drive(runner, sid, at_gate("2b"))


def test_each_section_generates_only_its_own_work_and_the_next_one_waits_for_approval(runner):
    from helpers import at_gate

    c = client()
    sid = start(c)
    drive(runner, sid, at_gate("2a"))
    assert [len(jobs_of(sid, k)) for k in ("llm_bible", "llm_cast", "llm_wardrobe", "llm_beats", "llm_script")] == [1, 0, 0, 0, 0]
    assert c.post(f"/productions/{sid}/gate/2", data={"decision": "approve"}).status_code == 303
    drive(runner, sid, at_gate("2b"))
    assert [len(jobs_of(sid, k)) for k in ("llm_cast", "llm_wardrobe", "llm_beats", "llm_script")] == [1, 1, 0, 0]
    assert db.fetch_one("select count(*) n from wardrobe_items where series_id = %s", (sid,))["n"] == 2
    assert db.fetch_one("select count(*) n from wardrobe_items where series_id = %s and scenes <> '[]'::jsonb", (sid,))["n"] == 0        # scenes come after the scripts
    assert c.post(f"/productions/{sid}/gate/2", data={"decision": "approve"}).status_code == 303
    drive(runner, sid, at_gate("2c"))
    assert [len(jobs_of(sid, k)) for k in ("llm_beats", "llm_script", "llm_continuity", "llm_originality", "llm_outfit_assign")] == [1, 5, 1, 1, 1]
    scenes = db.fetch_all("select scenes from wardrobe_items where series_id = %s", (sid,))
    assert all(len(r["scenes"]) == 15 for r in scenes)                                 # both speak in all 3 scenes of all 5 episodes
    # the summary is the only thing in the bible version now; the cast lives in its tables
    assert set(db.fetch_one("select content from story_bibles where series_id = %s", (sid,))["content"]) == {
        "title", "logline", "tone", "central_conflict", "world_rules", "episode_count", "series_summary"}


def test_a_cast_regeneration_is_one_call_updates_rows_in_place_and_touches_nothing_else(runner, monkeypatch):
    from helpers import at_gate
    from test_gate_feedback import watch

    c = client()
    sid = start(c)
    to_cast_section(runner, c, sid)
    before = {r["code"]: r for r in db.fetch_all("select id, code, name, visual_description from characters where series_id = %s", (sid,))}
    sets_before = db.fetch_all("select id, code, description from sets where series_id = %s order by code, time_of_day", (sid,))
    db.execute("update characters set human_edited = true, edited_at = now() where series_id = %s and code = 'CH02'", (sid,))
    seen = watch(monkeypatch)
    regen = {"items": [{"type": "character", "code": "CH02", "feedback": "older and tired"}], "groups": [{"type": "sets", "feedback": "rainier"}]}
    assert c.post(f"/productions/{sid}/gate/2", data={"section": "cast", "decision": "regenerate", "regen": json.dumps(regen)}).status_code == 303
    drive(runner, sid, at_gate("2b"))
    assert len([x for x in seen if "Rows to rewrite" in x.text]) == 1 and len(jobs_of(sid, "llm_regen_cast")) == 1
    after = {r["code"]: r for r in db.fetch_all("select id, code, name, visual_description, human_edited from characters where series_id = %s", (sid,))}
    assert {k: v["id"] for k, v in after.items()} == {k: v["id"] for k, v in before.items()}                    # same rows: nothing else that points at them was lost
    assert after["CH02"]["visual_description"].endswith("revised.") and after["CH02"]["human_edited"] is False
    assert after["CH01"]["visual_description"] == before["CH01"]["visual_description"]                         # not selected: untouched
    sets_after = db.fetch_all("select id, code, description from sets where series_id = %s order by code, time_of_day", (sid,))
    assert [r["id"] for r in sets_after] == [r["id"] for r in sets_before] and all(r["description"].endswith("revised.") for r in sets_after)
    assert db.fetch_one("select count(*) n from wardrobe_items where series_id = %s", (sid,))["n"] == 2        # outfits not selected: untouched, not regenerated
    assert jobs_of(sid, "llm_beats") == []                                                                      # and the section is waiting again


def test_regeneration_requests_are_checked_before_anything_runs(runner):
    from helpers import at_gate

    c = client()
    sid = start(c)
    to_cast_section(runner, c, sid)

    def regen(body):
        return c.post(f"/productions/{sid}/gate/2", data={"section": "cast", "decision": "regenerate", "regen": json.dumps(body)}).status_code

    assert regen({}) == 400 and regen({"items": [{"type": "character", "code": "CH02", "feedback": " "}]}) == 400            # nothing selected
    assert regen({"items": [{"type": "character", "code": "CH99", "feedback": "x"}]}) == 400
    assert regen({"items": [{"type": "planet", "code": "CH01", "feedback": "x"}]}) == 400
    assert regen({"items": [{"type": "outfit", "character_code": "CH01", "code": "W09", "feedback": "x"}]}) == 400
    assert regen({"groups": [{"type": "everything", "feedback": "x"}]}) == 400
    assert c.post(f"/productions/{sid}/gate/2", data={"section": "cast", "decision": "regenerate", "regen": "not json"}).status_code == 400
    assert jobs_of(sid, "llm_regen_cast") == [] and db.fetch_one("select status from series where id = %s", (sid,))["status"] == "waiting_gate"
    assert regen({"groups": [{"type": "wardrobe", "feedback": "warmer colours"}]}) == 303


def test_a_beat_regeneration_rewrites_that_episodes_beat_and_script_and_leaves_the_others(runner):
    from helpers import at_gate

    c = client()
    sid = start(c)
    drive(runner, sid, at_gate(2))
    beats = {r["number"]: (r["id"], r["beat"]["summary"]) for r in db.fetch_all("select id, number, beat from episodes where series_id = %s", (sid,))}
    regen = {"episodes": [{"number": 2, "what": "beat", "feedback": "slow the reveal"}]}
    assert c.post(f"/productions/{sid}/gate/2", data={"section": "script", "decision": "regenerate", "regen": json.dumps(regen)}).status_code == 303
    drive(runner, sid, at_gate("2c"))
    now = {r["number"]: (r["id"], r["beat"]["summary"], r["status"]) for r in db.fetch_all("select id, number, beat, status from episodes where series_id = %s", (sid,))}
    assert now[2][0] == beats[2][0] and now[2][1].endswith("revised.") and now[2][2] == "scripted"                       # same row, new beat, a script written for it
    assert all(now[n][1] == beats[n][1] for n in (1, 3, 4, 5))
    assert len(jobs_of(sid, "llm_regen_beat")) == 1 and len(jobs_of(sid, "llm_script")) == 6                          # only episode 2 got a new script
    assert len(jobs_of(sid, "llm_continuity")) == 2 and len(jobs_of(sid, "llm_originality")) == 2


def test_outfits_per_scene_use_the_model_only_when_a_character_has_a_choice(runner, monkeypatch):
    from helpers import at_gate
    from test_phase6 import recorder

    c = client()
    sid = start(c)
    to_cast_section(runner, c, sid)
    lead = db.fetch_one("select id from characters where series_id = %s and code = 'CH01'", (sid,))["id"]
    db.execute("insert into wardrobe_items (series_id, character_id, code, description, scenes) values (%s, %s, 'W02', 'A red coat.', '[]'::jsonb)", (sid, lead))      # a choice now
    seen = recorder(monkeypatch)
    drive(runner, sid, at_gate(2))
    assert len([x for x in seen if x.schema == "OutfitAssignPlan"]) == 1
    assert [len(r["scenes"]) for r in db.fetch_all("select scenes from wardrobe_items w join characters c on c.id = w.character_id where w.series_id = %s and c.code = 'CH01' order by w.code", (sid,))] == [15, 0]
    # with one outfit each there is nothing to decide, so the model is not asked
    c2 = client()
    sid2 = start(c2)
    seen.clear()
    drive(runner, sid2, at_gate(2))
    assert [x for x in seen if x.schema == "OutfitAssignPlan"] == []


def test_a_script_that_no_longer_validates_cannot_be_approved_and_the_reasons_are_listed(runner):
    from helpers import at_gate

    c = client()
    sid = start(c)
    drive(runner, sid, at_gate(2))
    db.execute("update episodes set script = jsonb_set(script, '{hook_action}', '\"\"') where series_id = %s and number = 3", (sid,))
    r = c.post(f"/productions/{sid}/gate/2", data={"section": "script", "decision": "approve"})
    assert r.status_code == 400 and "episode 3" in r.text and "hook_action" in r.text
    assert db.fetch_one("select status from series where id = %s", (sid,))["status"] == "waiting_gate"


def test_each_series_has_its_own_runtime_range(runner):
    from app.media import durations
    from app.models.story import EpisodeScript
    from app.qa import episode as episode_qa
    from app.stages import story_fixtures as fx

    ctx = {"language": "bn", "bible": story_fixtures_bible()}
    script = fx.make_script(ctx, 1)
    assert story.validate_script(script, 1, ctx["bible"], "bn") == []                                           # 80 s by the estimate: fine for 75 to 90
    problems = story.validate_script(script, 1, ctx["bible"], "bn", (50.0, 70.0))
    assert any("must be 50 to 70 s" in p and "cut dialogue" in p for p in problems)
    assert story.script_instructions({"runtime_min_seconds": 50, "runtime_max_seconds": 70}).count("50 to 70 seconds") == 1
    assert "about 60 seconds" in story.script_instructions({"runtime_min_seconds": 50, "runtime_max_seconds": 70})
    assert "75 to 90 seconds" in story.script_instructions({})
    from app.config import get_config

    shots = [{"idx": i, "tier": "B2", "line_durations": [5.0], "est_seconds": None} for i in range(6)]         # speaking shots only: the fit cannot stretch them
    short_range = durations.fit_episode(shots, get_config("timing"), (30.0, 40.0))
    assert short_range["in_range"] and 30 <= short_range["runtime"] <= 40
    assert not durations.fit_episode(shots, get_config("timing"))["in_range"]                                  # the default 75 to 90 s
    assert episode_qa.runtime_check([10] * 6, (50.0, 70.0))[0] and not episode_qa.runtime_check([10] * 6)[0]
    assert common.runtime_range({"runtime_min_seconds": 60, "runtime_max_seconds": 75}) == (60.0, 75.0) and common.runtime_range({}) == (75.0, 90.0)


def story_fixtures_bible():
    from app.stages import story_fixtures as fx

    return fx.make_bible({"roles": ["female lead"], "language": "bn", "bible": None})
