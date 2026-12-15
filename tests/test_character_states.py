"""Visible character states (config character_states): validation, the scene lookup, and states carried into shots, keyframes and video prompts. Dry runs."""
import json

from helpers import at_gate, drive
from test_phase5 import client, env, gate, runner, start, to_gate, voices  # noqa: F401 (fixtures)

from app import db
from app.config import clear_config_cache
from app.graphs import work
from app.jobs.handlers import build_handlers
from app.models.story import CharacterStateOut, CharacterStatePlan, EpisodeScript, Scene, SceneAnchor, ScriptLine
from app.stages import shots as shots_stage, states, story_fixtures


def set_config(key, value):
    from psycopg.types.json import Jsonb

    db.execute("update config set value = %s where key = %s", (Jsonb(value), key))
    clear_config_cache()


def st(code="S01", char="CH01", kind="injury", start=(1, 1), end=None, desc="a fresh cut on the left cheek", face=True):
    return CharacterStateOut(character_code=char, code=code, kind=kind, description=desc, affects_face=face,
                             start=SceneAnchor(episode=start[0], scene=start[1]), end=SceneAnchor(episode=end[0], scene=end[1]) if end else None)


def scripts():
    line = ScriptLine(character_code="CH01", text="Hi.", emotion="calm")
    scene = lambda i: Scene(index=i, set_code="SET01", time_of_day="day", action="x", lines=[line])
    return {1: EpisodeScript(number=1, hook_action="h", scenes=[scene(1), scene(2)], cliffhanger_action="c", pronunciations=[]),
            2: EpisodeScript(number=2, hook_action="h", scenes=[scene(1)], cliffhanger_action="c", pronunciations=[])}


def test_states_must_name_real_characters_and_scenes_and_stay_short():
    ok = CharacterStatePlan(states=[st(), st("S02", kind="prop", start=(1, 2), end=(2, 1), desc="carries the red folder", face=False)])
    assert states.validate(ok, {"CH01"}, scripts()) == []
    bad = CharacterStatePlan(states=[st(char="CH09"), st("S03", kind="mood"), st("S04", start=(3, 1)), st("S05", start=(2, 1), end=(1, 1)),
                                     st("S06", desc=" ".join(["word"] * 30)), st("S03", desc="again")])
    problems = " | ".join(states.validate(bad, {"CH01"}, scripts()))
    for words in ("unknown character", "kind must be", "does not exist", "ends before it starts", "1 to 25 words", "used twice"):
        assert words in problems


def test_a_state_is_visible_from_its_start_scene_to_its_end_scene(env):
    sid = start(client())
    db.execute("insert into characters (series_id, code, name, role, is_lead, visual_description) values (%s, 'CH01', 'Ana', 'lead', true, 'v')", (sid,))
    states.persist(sid, CharacterStatePlan(states=[st(start=(1, 2), end=(2, 1)), st("S02", kind="wet", start=(2, 1), desc="soaked hair", face=False)]))
    assert states.active(sid, 1, 1) == {}
    assert [x["code"] for x in states.active(sid, 1, 2)["CH01"]] == ["S01"]
    assert [x["code"] for x in states.active(sid, 2, 1)["CH01"]] == ["S01", "S02"]
    assert [x["code"] for x in states.active(sid, 3, 4)["CH01"]] == ["S02"]                        # no end: to the end of the series
    assert states.codes(states.active(sid, 2, 1)) == "CH01:S01,CH01:S02" and states.affects_face(states.active(sid, 2, 1))


def test_shots_carry_the_visible_states_into_keyframes_and_video_prompts(runner, monkeypatch):
    from app import budget

    set_config("character_states", True)

    def one_state(sid, scripts_):
        code = db.fetch_one("select code from characters where series_id = %s order by code limit 1", (sid,))["code"]
        first = scripts_[1].scenes[0].index
        return CharacterStatePlan(states=[st(char=code, start=(1, first), desc="a bandage on the right hand", face=False)])
    monkeypatch.setattr(story_fixtures, "make_character_states", one_state)
    c = client()
    sid = start(c)
    to_gate(runner, c, sid, 3)
    assert [s["description"] for s in states.all_states(sid)] == ["a bandage on the right hand"]
    assert "a bandage on the right hand" in c.get(f"/productions/{sid}/review/story/script").text
    with db.transaction() as conn:
        budget.create_budget(conn, sid, "pilot", 1000)
    assert gate(c, sid, 3, decision="approve", voices=json.dumps(voices(sid))).status_code == 303
    drive(runner, sid, at_gate(4))
    shot = db.fetch_one("select s.*, e.number episode_number, cardinality(s.line_ids) line_count from shots s join episodes e on e.id = s.episode_id"
                        " where s.series_id = %s and s.spec ? 'states' order by e.number, s.idx limit 1", (sid,))
    assert shot, "a shot of that character in episode 1 carries the state"
    code = next(iter(shot["spec"]["states"]))
    assert f"{code}:S01" in work.keyframe_cache_key(shot["spec"])                                   # never shares a keyframe drawn without the bandage
    assert "shows: a bandage on the right hand" in build_handlers.keyframe_prompt(sid, shot, [], 0)
    assert "Visible on the characters (keep it)" in shots_stage.request_material(sid, shot, "happy_wan", [])


def test_with_the_setting_off_no_states_are_written(runner):
    c = client()
    sid = start(c)
    to_gate(runner, c, sid, 3)
    assert states.all_states(sid) == [] and not db.fetch_all("select 1 from jobs where series_id = %s and kind = 'llm_character_state'", (sid,))
