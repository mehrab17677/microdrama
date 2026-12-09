"""Story review in three sections (Gate 2a summary, 2b cast, 2c beats and scripts): schema, generation, edits, regeneration."""
import pytest
from helpers import at_gate, drive
from test_phase5 import client, env, runner, start  # noqa: F401 (fixtures)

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
    assert c.post(f"/productions/{sid}/gate/2", data={"section": "summary", "decision": "reject", "notes": "n", "target": "bible"}).status_code == 400
    assert c.post(f"/productions/{sid}/gate/3", data={"section": "summary", "decision": "approve"}).status_code == 400     # only gate 2 has sections
    assert c.post(f"/productions/{sid}/gate/2", data={"section": "summary", "decision": "approve"}).status_code == 303
    drive(runner, sid, at_gate("2b"))
    assert db.fetch_one("select current_stage from series where id = %s", (sid,))["current_stage"] == "gate2_cast"
    # without a section the open one is meant
    assert c.post(f"/productions/{sid}/gate/2", data={"decision": "approve"}).status_code == 303
    drive(runner, sid, at_gate("2c"))
    rows = db.fetch_all("select section, round, decision from gate_decisions where series_id = %s and gate = 2 order by created_at", (sid,))
    assert [(r["section"], r["round"], r["decision"]) for r in rows] == [("summary", 1, "approve"), ("cast", 1, "approve")]


def test_a_script_rejection_leaves_the_earlier_sections_approved(runner):
    from helpers import at_gate

    c = client()
    sid = start(c)
    drive(runner, sid, at_gate(2))                                                # summary and cast approved on the way
    assert c.post(f"/productions/{sid}/gate/2", data={"section": "script", "decision": "reject", "notes": "sharper", "target": "scripts"}).status_code == 303
    drive(runner, sid, at_gate("2c"))                                             # straight back to the last section
    assert db.fetch_one("select current_stage from series where id = %s", (sid,))["current_stage"] == "gate2_script"
    sections = [r["section"] for r in db.fetch_all("select section from gate_decisions where series_id = %s and gate = 2 order by created_at", (sid,))]
    assert sections == ["summary", "cast", "script"]
    assert common.gate_revs(sid, 2) == 1 and common.gate_revs(sid, 2, "script") == 1 and common.gate_revs(sid, 2, "cast") == 0
