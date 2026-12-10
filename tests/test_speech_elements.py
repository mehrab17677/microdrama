"""Natural speech elements: sighs, silences, hesitations written into the script and performed by the voice model (off by default)."""
import json

import pytest
from helpers import at_gate, drive
from test_phase5 import client, env, runner, start  # noqa: F401 (fixtures)
from test_phase6 import recorder

from app import db
from app.config import clear_config_cache
from app.jobs.handlers import build_handlers as B
from app.media import durations, ffmpeg, subtitles
from app.models.story import EpisodeScript, Scene, ScriptLine
from app.stages import speech, story, story_fixtures as fx
from app.text import replace_outside_tags, strip_tags, tags_in
from app.vendors import eleven, fixtures


def switch(enabled: bool, **over):
    cfg = db.fetch_one("select value from config where key = 'speech_elements'")["value"]
    cfg.update({"enabled": enabled, **over})
    db.execute("update config set value = %s::jsonb where key = 'speech_elements'", (json.dumps(cfg),))
    clear_config_cache()


# ---------------------------------------------------------------- the words and the tags are separated

def test_the_spoken_words_are_the_line_without_its_tags():
    assert strip_tags("[sighs] I know [pause] what you did") == "I know what you did"
    assert strip_tags("আমি [clears throat] জানি") == "আমি জানি" and strip_tags("no tags... here — yes") == "no tags... here — yes"
    assert tags_in("[Sighs] x [clears throat]") == ["sighs", "clears throat"] and tags_in("plain") == []
    assert replace_outside_tags("Ali [sighs] said Ali", lambda t: t.replace("Ali", "Ahlee")) == "Ahlee [sighs] said Ahlee"


def test_a_pronunciation_never_rewrites_a_tag():
    assert eleven.apply_pronunciations("[sighs] Sighs of Ali", [("Ali", "Ahlee"), ("sighs", "XX")]) == "[sighs] Sighs of Ahlee"


# ---------------------------------------------------------------- the rules (config speech_elements)

def test_tags_are_refused_while_the_feature_is_off_and_checked_when_it_is_on(env):
    assert speech.enabled() is False
    assert "switched off" in speech.validate_text("[sighs] I know")[0]
    assert speech.validate_text("I know... but — fine") == []                      # punctuation and fillers are ordinary writing
    switch(True)
    assert speech.validate_text("[sighs] I know") == [] and speech.validate_text("[whispers] I know [pause] it") == []
    assert "unknown or switched-off speech tags: [explosion]" in speech.validate_text("[explosion] boom")[0]
    assert "[inhales]" in speech.validate_text("[inhales] hm")[0]                    # not documented for v3: off by default
    assert any("limit is 2" in p for p in speech.validate_text("[sighs] a [pause] b [gasps] c"))
    assert any("only speech tags" in p for p in speech.validate_text("[sighs]"))
    assert any("stray square brackets" in p for p in speech.validate_text("I [know"))
    assert speech.validate_density(["[sighs] a b c d"] * 10) and speech.validate_density(["a b c d e f g h i j"] * 30 + ["[sighs] a"]) == []
    switch(True, disabled=[])                                                        # allowed again once a voice test shows they work
    assert speech.validate_text("[inhales] hm") == []


def test_script_checks_read_the_spoken_words_not_the_tags(env):
    ctx = {"language": "bn", "bible": story_fixtures_bible()}
    script = fx.make_script(ctx, 1)
    script.scenes[0].lines[0].text = "[sighs] " + script.scenes[0].lines[0].text
    assert any("switched off" in p for p in story.validate_script(script, 1, ctx["bible"], "bn"))
    switch(True)
    assert story.validate_script(script, 1, ctx["bible"], "bn") == []                 # the Latin letters of the tag do not fail the Bangla check; the tag is not a word
    twenty = " ".join(["আমি"] * 20)
    script.scenes[0].lines[0].text = "[whispers] " + twenty
    assert story.validate_script(script, 1, ctx["bible"], "bn") == []                 # 20 words plus a tag is still 20 words
    script.scenes[0].lines[0].text = "[whispers] " + twenty + " আমি"
    assert any("has 21 words" in p for p in story.validate_script(script, 1, ctx["bible"], "bn"))
    script.scenes[0].lines[0].gap = "forever"
    assert any("gap must be one of" in p for p in story.validate_script(script, 1, ctx["bible"], "bn"))


def story_fixtures_bible():
    return fx.make_bible({"roles": ["female lead"], "language": "bn", "bible": None})


def test_the_performance_adds_seconds_to_the_runtime_estimate_only_when_on(env):
    script = EpisodeScript(number=1, hook_action="A.", cliffhanger_action="B.", pronunciations=[], scenes=[
        Scene(index=0, set_code="SET01", time_of_day="day", action="C.", lines=[ScriptLine(character_code="CH01", text="[sighs] I know... [pause] what you did", emotion="x", gap="long")])])
    off = story.estimate_runtime(script)
    switch(True)
    on = story.estimate_runtime(script)
    assert on - off == pytest.approx(0.7 + 0.5 + 0.3 + (1.6 - 0.3))                  # sighs, pause, one ellipsis, and the long silence beyond the ordinary gap


# ---------------------------------------------------------------- the model's own syntax

def test_a_performed_line_is_written_in_the_syntax_of_the_voice_model(env):
    line = "[sighs] I know [pause] what you did [clears throat] tonight"
    assert speech.render_for_backend(line, "eleven_v3") == line                       # ElevenLabs reads the brackets as direction
    assert speech.render_for_backend(line, "local") == "I know what you did tonight"        # the test-only voice has no emotion control
    assert speech.render_for_backend(line, "dia") == "(sighs) I know ... what you did (clears throat) tonight"       # its own marks; a pause it cannot play becomes an ellipsis
    assert speech.render_for_backend("[whispers] hi [laughs]", "orpheus") == "hi <laugh>"     # a tag it cannot perform is dropped
    assert speech.render_for_backend(line, "unknown-model") == line


def test_the_voice_model_in_use_picks_the_dialect(env, monkeypatch):
    assert eleven.dialect_key() == "eleven_v3"
    monkeypatch.setenv("VOICE_BACKEND", "local")
    assert eleven.dialect_key() == "local"


# ---------------------------------------------------------------- the writer prompt and what is stored

def test_the_writer_is_told_about_speech_elements_only_when_they_are_on(runner, monkeypatch):
    seen = recorder(monkeypatch)
    c = client()
    sid = start(c)
    drive(runner, sid, at_gate(2))
    assert not any("SPEECH ELEMENTS" in x.system for x in seen if x.schema == "EpisodeScript")
    assert db.fetch_one("select count(*) n from dialogue_lines where series_id = %s and tts_text is not null", (sid,))["n"] == 0
    switch(True)
    seen.clear()
    sid2 = start(c)
    drive(runner, sid2, at_gate(2))
    system = next(x.system for x in seen if x.schema == "EpisodeScript")
    for needle in ("SPEECH ELEMENTS", "[sighs]", "[pause]", "[whispers]", "BEFORE the words it colours", "At most 2 tags", "6 tags per 100 spoken words", "মানে", "silence before"):
        assert needle in system, needle
    assert "[inhales]" not in system and "[explosion]" not in system                 # the switched-off and excluded tags are not offered
    rows = db.fetch_all("select idx, text, tts_text, gap from dialogue_lines where episode_id = (select id from episodes where series_id = %s and number = 1) order by idx", (sid2,))
    assert rows[0]["tts_text"].startswith("[sighs] ") and rows[0]["text"] == strip_tags(rows[0]["tts_text"]) and "[" not in rows[0]["text"]       # clean words and the performed line
    assert rows[7]["gap"] == "short" and rows[7]["tts_text"].startswith("[whispers]") and rows[1]["tts_text"] is None and rows[1]["gap"] == "none"
    ep = db.fetch_one("select script from episodes where series_id = %s and number = 1", (sid2,))["script"]
    assert ep["scenes"][0]["lines"][0]["text"].startswith("[sighs]")                 # the script keeps the performed text
    page = c.get(f"/productions/{sid2}/review/story/script").text
    assert '<span class="chip tag">sighs</span>' in page and "short silence before" in page and "[sighs]" not in page.split('id="data"')[0]


def test_a_continuity_edit_keeps_the_performed_line_and_the_clean_words_together(runner):
    from app.models.story import ContinuityEdit

    switch(True)
    c = client()
    sid = start(c)
    drive(runner, sid, at_gate(2))
    scripts = story.load_scripts(sid)
    n = story.apply_continuity_edits(sid, [ContinuityEdit(episode=1, scene=0, line_index=1, new_text="[gasps] আমি জানি", reason="x")], scripts)
    assert n == 1
    row = db.fetch_one("select text, tts_text from dialogue_lines where episode_id = (select id from episodes where series_id = %s and number = 1) and idx = 1", (sid,))
    assert row == {"text": "আমি জানি", "tts_text": "[gasps] আমি জানি"}
    valid, skipped = story.validate_continuity(__import__("app.models.story", fromlist=["x"]).ContinuityReport(edits=[ContinuityEdit(episode=1, scene=0, line_index=0, new_text="[explosion] hi", reason="x")]), scripts, "bn")
    assert not valid and "unknown or switched-off" in skipped[0]


# ---------------------------------------------------------------- the voice call

def make_line(sid):
    ep = db.fetch_one("select id, number from episodes where series_id = %s and number = 1", (sid,))
    db.execute("update characters set voice_id = 'v1' where series_id = %s", (sid,))
    return db.fetch_one("select id from dialogue_lines where episode_id = %s and idx = 0", (ep["id"],))["id"], ep


def test_the_voice_call_sends_the_performed_line_or_the_old_leading_tag(runner, monkeypatch):
    switch(True)
    c = client()
    sid = start(c)
    drive(runner, sid, at_gate(2))
    line_id, ep = make_line(sid)
    sent = []

    def fake(text, voice_id, language_code, seed):
        sent.append(text)
        return {"audio": fixtures.fixture_bytes("speech_2s.mp3"), "alignment": None, "words": []}, {"model": "m", "chars": len(text), "cost_usd": 0.01}

    monkeypatch.setattr(eleven, "speech", fake)
    job = {"series_id": sid, "episode_id": ep["id"], "request": {"line_id": str(line_id)}}
    db.execute("update pronunciations set spoken_as = spoken_as")                     # (none in the fixture)
    B.tts_line(job)
    assert sent[-1].startswith("[sighs] ") and sent[-1].count("[") == 1             # the writer's performance, brackets as ElevenLabs wants them
    monkeypatch.setenv("VOICE_BACKEND", "local")
    monkeypatch.setattr(eleven, "_local", lambda: True)
    B.tts_line(job)
    assert "[" not in sent[-1] and sent[-1] == strip_tags(sent[-1])                  # the open-source test voice gets the words only
    monkeypatch.setattr(eleven, "_local", lambda: False)
    db.execute("update dialogue_lines set tts_text = null, audio_tag = 'angry' where id = %s", (line_id,))
    B.tts_line(job)
    assert sent[-1].startswith("[angry] ")                                           # a line with no performance keeps the old way
    switch(False)
    db.execute("update dialogue_lines set tts_text = '[sighs] x' where id = %s", (line_id,))
    B.tts_line(job)
    assert sent[-1].startswith("[angry] ")                                           # switched off: the performance is ignored


# ---------------------------------------------------------------- silences between lines

def test_a_silence_before_a_line_lengthens_the_shot_the_audio_and_the_caption_timing(env, monkeypatch):
    timing = {"pad_head": 0.25, "pad_tail": 0.35, "line_gap": 0.3}
    assert durations.planned_seconds([2.0, 2.0], None, timing) == pytest.approx(0.25 + 4.0 + 0.3 + 0.35)
    assert durations.planned_seconds([2.0, 2.0], None, timing, [0.3, 1.6]) == pytest.approx(0.25 + 4.0 + 1.6 + 0.35)       # the first line's gap is ignored
    fitted = durations.fit_episode([{"idx": 0, "tier": "B2", "line_durations": [2.0, 2.0], "line_gaps": [0.3, 1.0], "est_seconds": None}], timing, (1.0, 99.0))
    assert fitted["planned"][0] == pytest.approx(0.25 + 4.0 + 1.0 + 0.35)
    assert speech.gap_seconds("none", timing) == 0.3 and speech.gap_seconds("long", timing) == 1.6
    events = subtitles.episode_events("en", [{"start": 10.0, "lines": [{"text": "one two", "duration": 2.0, "words": None}, {"text": "three four", "duration": 2.0, "words": None, "gap_before": 1.6}]}], timing)
    assert [round(e[0], 2) for e in events] == [10.25, 10.25 + 2.0 + 1.6] or events[0][0] == pytest.approx(10.25) and events[-1][0] >= 10.25 + 2.0 + 1.6 - 0.01
    default = subtitles.episode_events("en", [{"start": 10.0, "lines": [{"text": "one two", "duration": 2.0, "words": None}, {"text": "three four", "duration": 2.0, "words": None}]}], timing)
    assert min(e[0] for e in default if e[0] > 11) == pytest.approx(10.25 + 2.0 + 0.3)     # unchanged without a gap_before
    calls = []
    monkeypatch.setattr(ffmpeg, "run", lambda args, **k: calls.append(list(args)))
    monkeypatch.setattr(ffmpeg, "duration", lambda p: 5.0)
    monkeypatch.setattr(ffmpeg.Path, "stat", lambda self: type("S", (), {"st_size": 10})())
    ffmpeg.build_shot_audio(["a.mp3", "b.mp3"], [2.0, 2.0], timing, 6.0, "out.mp3", [0.3, 1.6])
    silences = [calls[0][i + 1] for i, a in enumerate(calls[0]) if a == "-t"]
    assert silences[0] == "0.250" and silences[1] == "1.600"                          # head pad, then the long silence before the second line


# ---------------------------------------------------------------- hand edits

def test_a_reviewer_can_write_tags_and_silences_by_hand_once_the_feature_is_on(runner):
    c = client()
    sid = start(c)
    drive(runner, sid, at_gate(2))
    script = db.fetch_one("select script from episodes where series_id = %s and number = 2", (sid,))["script"]
    edit = {k: script[k] for k in ("hook_action", "cliffhanger_action", "pronunciations")}
    edit["scenes"] = [{k: sc[k] for k in ("set_code", "time_of_day", "action", "lines")} for sc in script["scenes"]]
    edit["scenes"][0]["lines"][0]["text"] = "[sighs] " + edit["scenes"][0]["lines"][0]["text"]
    refused = c.post(f"/productions/{sid}/story/script/2/script", json=edit)
    assert refused.status_code == 400 and "switched off" in refused.text
    switch(True)
    edit["scenes"][0]["lines"][1]["gap"] = "long"
    ok = c.post(f"/productions/{sid}/story/script/2/script", json=edit)
    assert ok.status_code == 200, ok.text
    rows = db.fetch_all("select text, tts_text, gap from dialogue_lines where episode_id = (select id from episodes where series_id = %s and number = 2) order by idx limit 2", (sid,))
    assert rows[0]["tts_text"].startswith("[sighs] ") and not rows[0]["text"].startswith("[") and rows[1]["gap"] == "long" and rows[1]["tts_text"] is None
    edit["scenes"][0]["lines"][1]["gap"] = "forever"
    assert c.post(f"/productions/{sid}/story/script/2/script", json=edit).status_code == 400
