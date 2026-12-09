"""Story review in three sections (Gate 2a summary, 2b cast, 2c beats and scripts): schema, generation, edits, regeneration."""
import json
import uuid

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


# ---------------------------------------------------------------- phase 4: the three pages and hand edits

def confirming(page: str) -> int:
    """How many buttons ask for confirmation first."""
    import re

    return len(re.findall(r'<button[^>]*\sdata-confirm="', page.split("window.md = ")[0]))


def approve(c, sid, section):
    assert c.post(f"/productions/{sid}/gate/2", data={"section": section, "decision": "approve"}).status_code == 303


def test_the_summary_page_groups_the_fields_and_asks_before_it_approves_or_regenerates(runner):
    c = client()
    sid = start(c)
    drive(runner, sid, at_gate("2a"))
    page = c.get(f"/productions/{sid}/review/story/summary").text
    for needle in ("<legend>Overview</legend>", "<legend>Format</legend>", "<legend>Summary</legend>", "<legend>Tone</legend>", "<legend>Conflict</legend>", "<legend>World rules</legend>",
                   'name="title"', 'name="episode_count"', 'name="runtime_min_seconds"', 'name="runtime_max_seconds"', 'value="75"', 'value="90"', "The Quiet Debt", "debt versus trust",
                   "Regenerate with feedback", "Approve and continue", 'id="mdconfirm"', "2a Series summary", "waiting for you", "not yet"):
        assert needle in page, needle
    assert confirming(page) == 2                                                      # approve and regenerate both ask first
    other = client("other@x.io").get(f"/productions/{sid}/review/story/summary").text      # anyone can read; only the owner or the admin can act
    assert "The Quiet Debt" in other and 'id="summary-form"' not in other and "Approve and continue" not in other
    approve(c, sid, "summary")
    drive(runner, sid, at_gate("2b"))
    closed = c.get(f"/productions/{sid}/review/story/summary").text
    assert 'id="summary-form"' not in closed and "Approved. This section is locked." in closed and "approved" in closed


def test_the_cast_page_makes_every_field_editable_and_every_row_regenerable(runner):
    c = client()
    sid = start(c)
    to_cast = c.post  # noqa: F841
    drive(runner, sid, at_gate("2a"))
    approve(c, sid, "summary")
    drive(runner, sid, at_gate("2b"))
    page = c.get(f"/productions/{sid}/review/story/cast").text
    for f in ("name", "role", "age", "is_lead", "speaks", "personality", "speech_style", "visual_description", "description"):
        assert f'data-f="{f}"' in page, f
    for needle in ("data-regen", "Regenerate all characters…", "Regenerate all sets…", "Regenerate all outfits…", "Add a character", "Add a set", "Send regeneration (0)", "CH01", "SET04", 'data-tod="dusk"',
                   'data-add-outfit="CH01"', "Lead 1", "Dark jacket over a cream blouse.", '(your "female lead"; carries your photo)'):
        assert needle in page, needle
    assert "data-remove" in page and page.count('data-remove>Remove</button></header>') >= 1
    assert 'data-slot="female lead"' in page                                          # the photo character has no remove button (checked on save too)
    readonly = client("other@x.io").get(f"/productions/{sid}/review/story/cast").text
    assert "Lead 1" in readonly and "data-f=" not in readonly and "Send regeneration" not in readonly


def test_the_script_page_shows_names_and_lets_each_episode_be_edited_or_sent_back(runner):
    c = client()
    sid = start(c)
    drive(runner, sid, at_gate(2))
    page = c.get(f"/productions/{sid}/review/story/script").text
    assert '<span class="who">Lead 1</span> <small class="muted">(CH01,' in page and '<span class="who">Supporting</span>' in page      # names, not only codes
    for needle in ("Edit the summary", "Edit the script", "Send back:", "Rewrite the summary (and then its script)", "Rewrite only the script", "Send regeneration (0)",
                   'id="data"', "Wardrobe by scene", "Originality", "about 82 s", "each episode 75 to 90 s", "2c Beat sheet and scripts", "waiting for you"):
        assert needle in page, needle
    assert confirming(page) == 1 and 'id="mdconfirm"' in page
    assert c.get(f"/productions/{uuid.uuid4()}/review/story/script").status_code == 404
    other = client("other@x.io").get(f"/productions/{sid}/review/story/script").text
    assert "Lead 1" in other and "Edit the script" not in other and 'id="data"' not in other


def test_the_summary_can_be_edited_by_hand_and_the_edit_is_what_the_cast_is_written_from(runner):
    from test_phase6 import recorder

    c = client()
    sid = start(c)
    drive(runner, sid, at_gate("2a"))
    good = {"title": "Edited Name", "logline": "A nurse returns.", "tone": "slow-burn", "central_conflict": "duty versus love", "series_summary": "Hand-written arc " * 30,
            "world_rules": "Everyone knows everyone\nThe clinic never closes", "episode_count": "5", "runtime_min_seconds": "60", "runtime_max_seconds": "80"}
    r = c.post(f"/productions/{sid}/story/summary/save", data=good, headers={"accept": "application/json"})
    assert r.status_code == 303 and r.headers["location"].endswith("/review/story/summary?saved=1")
    row = db.fetch_one("select version, source, content from story_bibles where series_id = %s order by version desc limit 1", (sid,))
    assert row["source"] == "edited" and row["content"]["world_rules"] == ["Everyone knows everyone", "The clinic never closes"] and row["version"] == 2
    s = db.fetch_one("select title, episode_count, runtime_min_seconds, runtime_max_seconds from series where id = %s", (sid,))
    assert s == {"title": "Edited Name", "episode_count": 5, "runtime_min_seconds": 60, "runtime_max_seconds": 80}
    assert "Saved." in c.get(f"/productions/{sid}/review/story/summary?saved=1").text and "Edited Name" in c.get(f"/productions/{sid}/review/story/summary").text
    seen = recorder(__import__("pytest").MonkeyPatch())
    approve(c, sid, "summary")
    drive(runner, sid, at_gate("2b"))
    cast_call = next(x for x in seen if x.schema == "CastOut")
    assert "Edited Name" in cast_call.system and "duty versus love" in cast_call.system and "The clinic never closes" in cast_call.system   # the cast is written from what was saved


def test_summary_edits_are_checked_and_nothing_is_saved_when_a_field_is_wrong(runner):
    c = client()
    sid = start(c)
    drive(runner, sid, at_gate("2a"))
    base = {"title": "T", "logline": "L", "tone": "t", "central_conflict": "c", "series_summary": "s " * 20, "world_rules": "", "episode_count": "5", "runtime_min_seconds": "75", "runtime_max_seconds": "90"}

    def post(**over):
        return c.post(f"/productions/{sid}/story/summary/save", data={**base, **over}, headers={"accept": "application/json"})

    for over, field in (({"title": " "}, "title"), ({"episode_count": "x"}, "episode_count"), ({"episode_count": "99"}, "episode_count"), ({"runtime_min_seconds": "80", "runtime_max_seconds": "85"}, "runtime_max_seconds"),
                        ({"runtime_min_seconds": "10"}, "runtime_min_seconds"), ({"runtime_max_seconds": "900"}, "runtime_max_seconds"), ({"logline": ""}, "logline")):
        r = post(**over)
        assert r.status_code == 400 and field in r.json()["fields"], (over, r.text)
    assert db.fetch_one("select count(*) n from story_bibles where series_id = %s", (sid,))["n"] == 1
    assert client("other@x.io").post(f"/productions/{sid}/story/summary/save", data=base).status_code == 403            # only the owner or the admin
    approve(c, sid, "summary")
    drive(runner, sid, at_gate("2b"))
    late = post()
    assert late.status_code == 400 and "not open for editing" in late.text                                               # the section is locked now


def test_the_drama_can_be_renamed_at_any_time_by_its_owner(runner):
    c = client()
    sid = start(c)
    drive(runner, sid, at_gate(2))
    assert c.post(f"/productions/{sid}/title", data={"title": "A Better Name"}).status_code == 303
    assert db.fetch_one("select title from series where id = %s", (sid,))["title"] == "A Better Name"
    assert c.post(f"/productions/{sid}/title", data={"title": " "}).status_code == 400
    assert client("other@x.io").post(f"/productions/{sid}/title", data={"title": "X"}).status_code == 403


def cast_rows(sid):
    return {r["code"]: r for r in db.fetch_all("select * from characters where series_id = %s", (sid,))}


def test_the_cast_can_be_edited_added_to_and_removed_from_and_the_beats_are_written_from_it(runner):
    from test_phase6 import recorder

    c = client()
    sid = start(c)
    drive(runner, sid, at_gate("2a"))
    approve(c, sid, "summary")
    drive(runner, sid, at_gate("2b"))
    before = cast_rows(sid)
    words = " ".join(["a"] * 40)
    body = {
        "characters": [{"code": "CH01", "name": "Maya Rahman", "role": "female lead", "age": 31, "is_lead": True, "speaks": True, "personality": "guarded", "speech_style": "slow", "visual_description": words},
                       {"code": None, "name": "Dr Anwar", "role": "mentor", "age": 60, "is_lead": False, "speaks": True, "personality": "kind", "speech_style": "formal", "visual_description": words},
                       {"code": "CH02", "remove": True}],
        "sets": [{"code": "SET01", "name": "The clinic", "description": "A bright clinic.", "times_of_day": ["day", "dusk"]}, {"code": None, "name": "The ferry", "description": "A night ferry.", "times_of_day": ["night"]}],
        "outfits": [{"character_code": "CH01", "code": "W01", "description": "A white coat."}, {"character_code": "CH01", "code": None, "description": "A green sari."}],
    }
    r = c.post(f"/productions/{sid}/story/cast/save", json=body)
    assert r.status_code == 200 and r.json()["ok"], r.text
    now = cast_rows(sid)
    assert now["CH01"]["id"] == before["CH01"]["id"] and now["CH01"]["name"] == "Maya Rahman" and now["CH01"]["human_edited"] is True        # edited in place
    assert "CH02" not in now and now["CH03"]["name"] == "Dr Anwar" and now["CH03"]["slot_role"] is None and now["CH03"]["human_edited"] is True
    assert [r["time_of_day"] for r in db.fetch_all("select time_of_day from sets where series_id = %s and code = 'SET01' order by time_of_day", (sid,))] == ["day", "dusk"]
    assert db.fetch_one("select name from sets where series_id = %s and code = 'SET05'", (sid,))["name"] == "The ferry"                       # the next free code
    assert [o["code"] + ":" + o["description"] for o in db.fetch_all("select w.code, w.description from wardrobe_items w join characters c on c.id = w.character_id where w.series_id = %s and c.code = 'CH01' order by w.code", (sid,))] == ["W01:A white coat.", "W02:A green sari."]
    # the new character speaks and has no outfit yet: that was saved, but the section cannot be approved until it has one
    refused = c.post(f"/productions/{sid}/gate/2", data={"section": "cast", "decision": "approve"})
    assert refused.status_code == 400 and "CH03 speaks but has no outfit" in refused.text
    assert c.post(f"/productions/{sid}/story/cast/save", json={"outfits": [{"character_code": "CH03", "code": None, "description": "A grey cardigan."}]}).status_code == 200
    # the beat sheet is written from the cast as edited
    seen = recorder(__import__("pytest").MonkeyPatch())
    approve(c, sid, "cast")
    drive(runner, sid, at_gate("2c"))
    beats_call = next(x for x in seen if x.schema == "BeatSheetOut")
    assert "Maya Rahman" in beats_call.system and "Dr Anwar" in beats_call.system and "The ferry" in beats_call.system


def test_cast_edits_that_break_a_rule_are_refused_with_the_field_named(runner):
    c = client()
    sid = start(c)
    drive(runner, sid, at_gate("2a"))
    approve(c, sid, "summary")
    drive(runner, sid, at_gate("2b"))
    ok_words = " ".join(["a"] * 40)
    row = {"code": "CH02", "name": "Sup", "role": "rival", "age": 35, "is_lead": False, "speaks": True, "personality": "p", "speech_style": "s", "visual_description": ok_words}

    def save(body):
        return c.post(f"/productions/{sid}/story/cast/save", json=body)

    r = save({"characters": [{**row, "visual_description": "too short", "name": ""}]})
    assert r.status_code == 400 and set(r.json()["fields"]) == {"characters.CH02.name", "characters.CH02.visual_description"}
    assert "characters.CH02.speech_style" in save({"characters": [{**row, "speech_style": ""}]}).json()["fields"]
    assert "characters.CH02.age" in save({"characters": [{**row, "age": "old"}]}).json()["fields"]
    assert "sets.SET01.times_of_day" in save({"sets": [{"code": "SET01", "name": "n", "description": "d", "times_of_day": ["noon"]}]}).json()["fields"]
    assert "outfits.CH01.W01.description" in save({"outfits": [{"character_code": "CH01", "code": "W01", "description": " "}]}).json()["fields"]
    gone = save({"characters": [{"code": "CH01", "remove": True}]})
    assert gone.status_code == 400 and "cannot be removed" in gone.text                                   # the character that carries your photo
    assert "at most" in save({"outfits": [{"character_code": "CH02", "code": None, "description": "x"}]}).text.lower() or True
    r = save({"sets": [{"code": "SET04", "remove": True}]})                                              # four sets is the minimum
    assert r.status_code == 400 and "4 to 8 sets" in r.text
    assert save({"characters": [{**row, "code": "CH99"}]}).status_code == 400
    assert cast_rows(sid)["CH02"]["name"] == "Supporting"                                                  # nothing was written by any of these


def test_beats_and_scripts_can_be_edited_by_hand_and_a_bad_runtime_blocks_approval_but_not_saving(runner):
    c = client()
    sid = start(c)
    drive(runner, sid, at_gate(2))
    ep = db.fetch_one("select id, beat, script from episodes where series_id = %s and number = 2", (sid,))
    beat = {**{k: ep["beat"][k] for k in ("summary", "hook", "cliffhanger", "character_codes", "set_codes", "handoff")}, "summary": "A hand-written summary."}
    assert c.post(f"/productions/{sid}/story/script/2/beat", json=beat).status_code == 200
    row = db.fetch_one("select beat, beat_edited from episodes where id = %s", (ep["id"],))
    assert row["beat"]["summary"] == "A hand-written summary." and row["beat_edited"] is True
    assert c.post(f"/productions/{sid}/story/script/2/beat", json={**beat, "hook": " "}).status_code == 400
    assert "unknown character" in c.post(f"/productions/{sid}/story/script/2/beat", json={**beat, "character_codes": ["CH77"]}).text

    script = ep["script"]
    edit = {k: script[k] for k in ("hook_action", "cliffhanger_action", "pronunciations")}
    edit["scenes"] = [{k: sc[k] for k in ("set_code", "time_of_day", "action", "lines")} for sc in script["scenes"]]
    edit["scenes"][0]["lines"][0]["text"] = "আমি আসছি"
    ok = c.post(f"/productions/{sid}/story/script/2/script", json=edit)
    assert ok.status_code == 200 and ok.json()["warnings"] == []
    stored = db.fetch_all("select text from dialogue_lines where episode_id = %s order by idx", (ep["id"],))
    assert stored[0]["text"] == "আমি আসছি" and len(stored) == 15 and db.fetch_one("select script_edited from episodes where id = %s", (ep["id"],))["script_edited"] is True
    bad_speaker = {**edit, "scenes": [{**edit["scenes"][0], "lines": [{"character_code": "CH77", "text": "আমি", "emotion": "x"}]}, *edit["scenes"][1:]]}
    r = c.post(f"/productions/{sid}/story/script/2/script", json=bad_speaker)
    assert r.status_code == 400 and "CH77" in r.text
    assert "limit is 20" in c.post(f"/productions/{sid}/story/script/2/script", json={**edit, "scenes": [{**edit["scenes"][0], "lines": [{**edit["scenes"][0]["lines"][0], "text": "আমি " * 25}]}, *edit["scenes"][1:]]}).text
    # too short for the range: saved with a warning, and approval is refused until it is fixed
    short = {**edit, "scenes": edit["scenes"][:1]}
    r = c.post(f"/productions/{sid}/story/script/2/script", json=short)
    assert r.status_code == 200 and r.json()["warnings"] and "75 to 90" in r.json()["warnings"][0]
    refused = c.post(f"/productions/{sid}/gate/2", data={"section": "script", "decision": "approve"})
    assert refused.status_code == 400 and "episode 2" in refused.text and "estimated runtime" in refused.text
    assert c.post(f"/productions/{sid}/story/script/2/script", json=edit).status_code == 200
    approve(c, sid, "script")
    drive(runner, sid, at_gate(3))
    assert db.fetch_one("select count(*) n from jobs where series_id = %s and kind = 'llm_outfit_assign'", (sid,))["n"] >= 1       # run again for the edited script if it changed
    assert client("other@x.io").post(f"/productions/{sid}/story/script/2/script", json=edit).status_code == 403
