"""Pacing and continuity rules for the writers (config story_pacing_rules, off by default)."""
from test_phase5 import env  # noqa: F401 (fixture)

from app import db
from app.config import clear_config_cache
from app.stages import story


def set_config(key, value):
    from psycopg.types.json import Jsonb

    db.execute("update config set value = %s where key = %s", (Jsonb(value), key))
    clear_config_cache()


def test_the_rules_are_added_only_when_the_setting_is_on(env):
    series = {"runtime_min": None, "runtime_max": None}
    assert "Do not pad" not in story.script_instructions(series) and story.continuity_instructions() == story.CONTINUITY_INSTRUCTIONS
    set_config("story_pacing_rules", True)
    assert "Do not pad" in story.script_instructions(series) and "Keep an exchange together" in story.script_instructions(series)
    assert "goes back to an earlier state" in story.continuity_instructions()
