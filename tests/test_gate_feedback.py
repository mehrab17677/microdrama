"""Audit: what a person types at each gate reaches the model that redoes the work."""
import json
import uuid
from types import SimpleNamespace

from helpers import at_gate, drive
from test_phase5 import brief, client, env, gate, runner, start, to_gate  # noqa: F401 (fixtures)

from app import db
from app.jobs.handlers import HANDLERS, llm_story_check
from app.vendors import llm


def watch(monkeypatch):
    """Record (role, system, messages text) of every language-model call, then run it as usual."""
    seen = []
    real = llm.complete

    def spy(role, system, messages, *a, **k):
        seen.append(SimpleNamespace(role=role, system=system, text=" ".join(str(m["content"]) for m in messages)))
        return real(role, system, messages, *a, **k)

    monkeypatch.setattr(llm, "complete", spy)
    return seen


def test_gate_1_the_edited_story_is_what_the_story_check_reads(runner, monkeypatch):
    calls = []

    def check(job):
        calls.append(1)
        if len(calls) == 1:
            return {"has_named_leads": True, "has_conflict": False, "has_beginning_middle_end": True}
        return llm_story_check.run(job)

    HANDLERS["llm_story_check"] = SimpleNamespace(run=check)
    c = client()
    data, files = brief(data={"genre_id": "", "custom_genre": "Dark fantasy", "story_text": "word " * 1600})
    sid = uuid.UUID(c.post("/productions", data=data, files=files, headers={"accept": "application/json"}).headers["location"].rsplit("/", 1)[1])
    drive(runner, sid, at_gate(1))
    seen = watch(monkeypatch)
    assert gate(c, sid, 1, decision="approve", story_text="word " * 1700 + " ZEPHYR_CONFLICT_MARKER").status_code == 303
    drive(runner, sid, at_gate(2))
    assert any(x.role == "writer" and "ZEPHYR_CONFLICT_MARKER" in x.text for x in seen)


def test_gate_2_feedback_reaches_every_section_together_with_what_was_written_before(runner, monkeypatch):
    c = client()
    sid = start(c, data={"language": "en"})
    drive(runner, sid, at_gate("2a"))
    seen = watch(monkeypatch)
    # 2a: one feedback text; the summary that exists now goes with it
    assert gate(c, sid, 2, section="summary", decision="regenerate", notes="make the lead a night-shift nurse").status_code == 303
    drive(runner, sid, at_gate("2a"))
    hits = [x for x in seen if x.role == "story" and "Reviewer feedback\nmake the lead a night-shift nurse" in x.text]
    assert hits and "Current version of the series summary" in hits[0].text and "A fixture story bible." in hits[0].text
    assert gate(c, sid, 2, section="summary", decision="approve").status_code == 303
    drive(runner, sid, at_gate("2b"))
    # 2b: every marked row and group in ONE call, with the whole current cast as context
    seen.clear()
    regen = {"items": [{"type": "character", "code": "CH02", "feedback": "older and tired"}, {"type": "outfit", "character_code": "CH01", "code": "W01", "feedback": "add a scarf"}],
             "groups": [{"type": "sets", "feedback": "make every set rainier"}]}
    assert gate(c, sid, 2, section="cast", decision="regenerate", regen=json.dumps(regen)).status_code == 303
    drive(runner, sid, at_gate("2b"))
    calls = [x for x in seen if "Rows to rewrite" in x.text]
    assert len(calls) == 1
    for needle in ("older and tired", "add a scarf", "make every set rainier", "Current cast, sets and outfits", "Lead 1", "SET04"):
        assert needle in calls[0].text, needle
    assert gate(c, sid, 2, section="cast", decision="approve").status_code == 303
    drive(runner, sid, at_gate("2c"))
    # 2c: a beat and a script sent back, each with its current version
    seen.clear()
    regen = {"episodes": [{"number": 2, "what": "beat", "feedback": "slow the first reveal to episode 3"}, {"number": 3, "what": "script", "feedback": "shorter, sharper lines"}]}
    assert gate(c, sid, 2, section="script", decision="regenerate", regen=json.dumps(regen)).status_code == 303
    drive(runner, sid, at_gate("2c"))
    beat = [x for x in seen if "slow the first reveal to episode 3" in x.text]
    assert len(beat) == 1 and "Current version of the beat of episode 2" in beat[0].text and "Episode 2 moves the debt plot forward." in beat[0].text
    script = [x for x in seen if x.role == "writer" and "shorter, sharper lines" in x.text]
    assert len(script) == 1 and "Current version of the script of episode 3" in script[0].text
    assert len([x for x in seen if x.role == "writer" and "Write the script for episode 2." in x.text]) == 1          # the rewritten beat gets a new script