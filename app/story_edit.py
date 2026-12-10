"""Hand edits at the story review (Gate 2a summary, 2b cast, 2c beats and scripts).

Plain database writes by the web process: no model call, no graph. Each function runs inside the caller's transaction,
locks the series row, and only works while that section is the open gate. An edit becomes the source for the next
section (the tables and the bible version are what the next prompts read). Rows are updated in place by code; a new
row gets the next free code; the checks are the same ones the generated text passes. Problems come back as
EditError(400) with field-level messages keyed like `characters.CH02.name`, so a form keeps everything typed.
"""
from __future__ import annotations

import re

from psycopg.types.json import Jsonb

from app import audit, db
from app.config import get_config
from app.graphs import common
from app.media.providers import setting
from app.models.enums import story_stage
from app.models.story import CharacterDef, EpisodeBeat, EpisodeScript, OutfitOut, Pronunciation, Scene, ScriptLine, SeriesSummary, SetDef
from app.stages import story, story_sections
from app.text import word_count

RUNTIME_SPREAD_MIN = 10          # the max must be at least this many seconds above the min


class EditError(Exception):
    def __init__(self, status: int, errors: list[str] | None = None, fields: dict[str, list[str]] | None = None):
        self.status, self.errors, self.fields = status, errors or [], fields or {}
        super().__init__("; ".join(self.errors) or "; ".join(m for v in self.fields.values() for m in v))

    def body(self) -> dict:
        return {"errors": self.errors, "fields": self.fields}


def _lock(conn, series_id, section: str) -> dict:
    s = conn.execute("select * from series where id = %s for no key update", (series_id,)).fetchone()   # still excludes a gate decision (for update); rows that point at the series can be written meanwhile
    if s is None:
        raise EditError(404, ["Production not found."])
    if s["status"] != "waiting_gate" or s["current_stage"] != story_stage(section):
        raise EditError(409, ["This section is not open for editing."])
    return s


def _text(data: dict, name: str, fields: dict, label: str, required: bool = True, limit: int = 4000) -> str:
    value = str(data.get(name) if data.get(name) is not None else "").strip()
    if required and not value:
        fields.setdefault(name, []).append(f"{label} must not be empty.")
    if len(value) > limit:
        fields.setdefault(name, []).append(f"{label} is too long ({len(value)} characters; the limit is {limit}).")
    return value


def _int(data: dict, name: str, fields: dict, label: str, lo: int, hi: int) -> int | None:
    try:
        value = int(str(data.get(name)).strip())
    except (TypeError, ValueError):
        fields.setdefault(name, []).append(f"{label} must be a whole number.")
        return None
    if not lo <= value <= hi:
        fields.setdefault(name, []).append(f"{label} must be between {lo} and {hi}.")
        return None
    return value


def _lines(value) -> list[str]:
    """A list of strings from a list or from text with one item per line."""
    items = value if isinstance(value, list) else str(value or "").splitlines()
    return [str(i).strip() for i in items if str(i).strip()]


# ------------------------------------------------------------------ 2a: the series summary

def runtime_bounds() -> tuple[int, int]:
    lo, hi = setting("runtime_bounds")
    return int(lo), int(hi)


def save_summary(conn, series_id, user_id, data: dict) -> dict:
    _lock(conn, series_id, "summary")
    fields: dict[str, list[str]] = {}
    lo, hi = get_config("episode_count_range")
    blo, bhi = runtime_bounds()
    title = _text(data, "title", fields, "The title", limit=200)
    logline = _text(data, "logline", fields, "The logline", limit=600)
    tone = _text(data, "tone", fields, "The tone", limit=300)
    conflict = _text(data, "central_conflict", fields, "The central conflict", limit=1200)
    summary_text = _text(data, "series_summary", fields, "The series summary", limit=6000)
    rules = _lines(data.get("world_rules"))
    episodes = _int(data, "episode_count", fields, "The episode count", lo, hi)
    rmin = _int(data, "runtime_min_seconds", fields, "The shortest episode", blo, bhi)
    rmax = _int(data, "runtime_max_seconds", fields, "The longest episode", blo, bhi)
    if rmin is not None and rmax is not None and rmax - rmin < RUNTIME_SPREAD_MIN:
        fields.setdefault("runtime_max_seconds", []).append(f"The longest episode must be at least {RUNTIME_SPREAD_MIN} seconds longer than the shortest, so the edit has room to fit.")
    if fields:
        raise EditError(400, fields=fields)
    summary = SeriesSummary(title=title, logline=logline, tone=tone, central_conflict=conflict, world_rules=rules, episode_count=episodes, series_summary=summary_text)
    version = story_sections.persist_summary(series_id, summary, source="edited", user_id=user_id, conn=conn)
    conn.execute("update series set runtime_min_seconds = %s, runtime_max_seconds = %s, updated_at = now() where id = %s", (rmin, rmax, series_id))
    audit.log(conn, user_id, "story.edit", series_id, {"section": "summary", "version": version})
    return {"version": version}


# ------------------------------------------------------------------ 2b: characters, sets, outfits

def _next_code(prefix: str, width: int, taken: set[str]) -> str:
    n = 1
    while f"{prefix}{n:0{width}d}" in taken:
        n += 1
    return f"{prefix}{n:0{width}d}"


def save_cast(conn, series_id, user_id, data: dict) -> dict:
    """Apply every edit, add and remove in `data` ({characters, sets, outfits}, each a list of row dicts, a row with
    remove=true is deleted, a row without a code is new), check the whole cast as it would be, then write the difference."""
    _lock(conn, series_id, "cast")
    snap = story_sections.cast_snapshot(series_id)
    ctx = story.series_context(series_id)
    fields: dict[str, list[str]] = {}
    errors: list[str] = []

    # ---- characters
    chars = {c["code"]: dict(c) for c in snap["characters"]}
    for row in data.get("characters") or []:
        code = row.get("code")
        key = code or "new"
        if row.get("remove"):
            if code in chars:
                if chars[code]["slot_role"]:
                    errors.append(f"{code} is your '{chars[code]['slot_role']}' character (it carries your reference photo); it cannot be removed.")
                else:
                    del chars[code]
            continue
        base = dict(chars[code]) if code in chars else {"code": _next_code("CH", 2, set(chars)), "slot_role": None}
        if code and code not in chars:
            errors.append(f"There is no character {code}.")
            continue
        label = base["code"]
        for name, text in (("name", "The name"), ("role", "The role"), ("personality", "The personality"), ("visual_description", "The visual description")):
            value = str(row.get(name, base.get(name, "")) if row.get(name) is not None else base.get(name, "")).strip()
            if not value and name in ("name", "role", "visual_description"):
                fields.setdefault(f"characters.{key if not code else label}.{name}", []).append(f"{text} must not be empty.")
            base[name] = value
        base["speech_style"] = str(row.get("speech_style", base.get("speech_style", "")) or "").strip()
        base["is_lead"] = bool(row.get("is_lead", base.get("is_lead", False)))
        base["speaks"] = bool(row.get("speaks", base.get("speaks", True)))
        try:
            base["age"] = int(row.get("age", base.get("age", 30)))
            if not 5 <= base["age"] <= 110:
                raise ValueError
        except (TypeError, ValueError):
            fields.setdefault(f"characters.{label}.age", []).append("The age must be a whole number between 5 and 110.")
        n = word_count(base.get("visual_description", ""))
        if base.get("visual_description") and not 35 <= n <= 80:
            fields.setdefault(f"characters.{label}.visual_description", []).append(f"The visual description is {n} words; it must be 35 to 80.")
        if base["speaks"] and not base["speech_style"]:
            fields.setdefault(f"characters.{label}.speech_style", []).append("A character who speaks needs a speech style.")
        chars[base["code"]] = base
    removed_chars = set(c["code"] for c in snap["characters"]) - set(chars)

    # ---- sets
    sets = {s["code"]: {**s, "times_of_day": list(s["times_of_day"])} for s in snap["sets"]}
    for row in data.get("sets") or []:
        code = row.get("code")
        if row.get("remove"):
            sets.pop(code, None)
            continue
        if code and code not in sets:
            errors.append(f"There is no set {code}.")
            continue
        base = sets[code] if code in sets else {"code": _next_code("SET", 2, set(sets)), "name": "", "description": "", "times_of_day": []}
        label = base["code"]
        for name, text in (("name", "The name"), ("description", "The description")):
            value = str(row.get(name) if row.get(name) is not None else base[name]).strip()
            if not value:
                fields.setdefault(f"sets.{label if code else 'new'}.{name}", []).append(f"{text} must not be empty.")
            base[name] = value
        times = row.get("times_of_day", base["times_of_day"])
        times = _lines(times) if not isinstance(times, list) else [str(t).strip() for t in times if str(t).strip()]
        if not times or any(t not in story.TIMES_OF_DAY for t in times):
            fields.setdefault(f"sets.{label if code else 'new'}.times_of_day", []).append(f"Choose times of day from {', '.join(story.TIMES_OF_DAY)}.")
        base["times_of_day"] = sorted(set(times), key=story.TIMES_OF_DAY.index) if all(t in story.TIMES_OF_DAY for t in times) else times
        sets[base["code"]] = base

    # ---- outfits
    outfits = {(o["character_code"], o["code"]): dict(o) for o in snap["outfits"] if o["character_code"] in chars}
    for row in data.get("outfits") or []:
        ch, code = row.get("character_code"), row.get("code")
        if ch not in chars:
            errors.append(f"There is no character {ch} for that outfit.")
            continue
        if row.get("remove"):
            outfits.pop((ch, code), None)
            continue
        if code and (ch, code) not in outfits:
            errors.append(f"There is no outfit {code} for {ch}.")
            continue
        description = str(row.get("description") or "").strip()
        label = code or "new"
        if not description:
            fields.setdefault(f"outfits.{ch}.{label}.description", []).append("The outfit description must not be empty.")
        if not code:
            code = _next_code("W", 2, {o[1] for o in outfits if o[0] == ch})
        outfits[(ch, code)] = {"character_code": ch, "code": code, "description": description}

    if fields or errors:
        raise EditError(400, errors, fields)

    # ---- the whole cast as it would be
    characters = [CharacterDef(**c) for c in sorted(chars.values(), key=lambda c: c["code"])]
    set_defs = [SetDef(**s) for s in sorted(sets.values(), key=lambda s: s["code"])]
    problems = story.validate_cast(characters, set_defs, ctx["roles"], []) + story_sections.validate_outfits([OutfitOut(**o) for o in outfits.values()], characters, require_for_speakers=False)
    if problems:
        raise EditError(400, problems)

    # ---- write the difference
    old_chars = {c["code"]: c for c in snap["characters"]}
    for code, c in chars.items():
        if code in old_chars:
            before = old_chars[code]
            if any(before.get(k) != c.get(k) for k in ("name", "role", "is_lead", "age", "personality", "speaks", "speech_style", "visual_description")):
                conn.execute("update characters set name = %s, role = %s, is_lead = %s, age = %s, personality = %s, speaks = %s, speech_style = %s, visual_description = %s,"
                             " human_edited = true, edited_at = now() where series_id = %s and code = %s",
                             (c["name"], c["role"], c["is_lead"], c["age"], c["personality"], c["speaks"], c["speech_style"], c["visual_description"], series_id, code))
        else:
            conn.execute("insert into characters (series_id, code, name, role, is_lead, visual_description, age, personality, speaks, slot_role, speech_style, human_edited, edited_at)"
                         " values (%s, %s, %s, %s, %s, %s, %s, %s, %s, null, %s, true, now())",
                         (series_id, code, c["name"], c["role"], c["is_lead"], c["visual_description"], c["age"], c["personality"], c["speaks"], c["speech_style"]))
    for code in removed_chars:
        conn.execute("delete from characters where series_id = %s and code = %s", (series_id, code))        # its outfits go with it
    old_sets = {s["code"]: s for s in snap["sets"]}
    for code, s in sets.items():
        have = set(old_sets[code]["times_of_day"]) if code in old_sets else set()
        if code in old_sets and (old_sets[code]["name"], old_sets[code]["description"]) != (s["name"], s["description"]):
            conn.execute("update sets set name = %s, description = %s, human_edited = true where series_id = %s and code = %s", (s["name"], s["description"], series_id, code))
        for tod in set(s["times_of_day"]) - have:
            conn.execute("insert into sets (series_id, code, name, description, time_of_day, human_edited) values (%s, %s, %s, %s, %s, true)", (series_id, code, s["name"], s["description"], tod))
        for tod in have - set(s["times_of_day"]):
            conn.execute("delete from sets where series_id = %s and code = %s and time_of_day = %s", (series_id, code, tod))
    for code in set(old_sets) - set(sets):
        conn.execute("delete from sets where series_id = %s and code = %s", (series_id, code))
    old_outfits = {(o["character_code"], o["code"]): o for o in snap["outfits"]}
    for (ch, code), o in outfits.items():
        if (ch, code) in old_outfits:
            if old_outfits[(ch, code)]["description"] != o["description"]:
                conn.execute("update wardrobe_items set description = %s, human_edited = true where series_id = %s and code = %s and character_id = (select id from characters where series_id = %s and code = %s)",
                             (o["description"], series_id, code, series_id, ch))
        else:
            conn.execute("insert into wardrobe_items (series_id, character_id, code, description, scenes, human_edited)"
                         " select %s, id, %s, %s, '[]'::jsonb, true from characters where series_id = %s and code = %s", (series_id, code, o["description"], series_id, ch))
    for (ch, code) in set(old_outfits) - set(outfits):
        if ch in chars:                                                                                          # outfits of a removed character are already gone
            conn.execute("delete from wardrobe_items where series_id = %s and code = %s and character_id = (select id from characters where series_id = %s and code = %s)", (series_id, code, series_id, ch))
    audit.log(conn, user_id, "story.edit", series_id, {"section": "cast"})
    return {"characters": len(chars), "sets": len(sets), "outfits": len(outfits)}


# ------------------------------------------------------------------ 2c: beats and scripts

def save_beat(conn, series_id, user_id, number: int, data: dict) -> dict:
    _lock(conn, series_id, "script")
    ep = conn.execute("select id, beat from episodes where series_id = %s and number = %s", (series_id, number)).fetchone()
    if ep is None:
        raise EditError(404, [f"There is no episode {number}."])
    ctx = story.series_context(series_id)
    fields: dict[str, list[str]] = {}
    summary = _text(data, "summary", fields, "The summary", limit=1200)
    hook = _text(data, "hook", fields, "The hook", limit=600)
    cliff = _text(data, "cliffhanger", fields, "The cliffhanger", limit=600)
    handoff = {str(k).strip(): str(v).strip() for k, v in (data.get("handoff") or {}).items() if str(v).strip()}
    beat = EpisodeBeat(number=number, summary=summary, character_codes=_lines(data.get("character_codes")), set_codes=_lines(data.get("set_codes")), hook=hook, cliffhanger=cliff,
                       handoff=handoff, placement=ep["beat"].get("placement"))
    problems = story.validate_beat_chunk([beat], number, number, ctx["bible"], [])
    if fields or problems:
        raise EditError(400, problems, fields)
    conn.execute("update episodes set beat = %s, beat_edited = true where id = %s", (Jsonb(beat.model_dump()), ep["id"]))
    audit.log(conn, user_id, "story.edit", series_id, {"section": "script", "what": "beat", "episode": number})
    return {"episode": number}


def build_script(number: int, data: dict) -> tuple[EpisodeScript, dict[str, list[str]]]:
    fields: dict[str, list[str]] = {}
    scenes = []
    for i, sc in enumerate(data.get("scenes") or []):
        lines = []
        for j, ln in enumerate(sc.get("lines") or []):
            text = str(ln.get("text") or "").strip()
            if not text:
                fields.setdefault(f"scenes.{i}.lines.{j}.text", []).append("The line must not be empty (remove it instead).")
            lines.append(ScriptLine(character_code=str(ln.get("character_code") or "").strip(), text=text, emotion=str(ln.get("emotion") or "").strip() or "neutral",
                                    gap=str(ln.get("gap") or "none").strip()))
        scenes.append(Scene(index=i, set_code=str(sc.get("set_code") or "").strip(), time_of_day=str(sc.get("time_of_day") or "").strip(), action=str(sc.get("action") or "").strip(), lines=lines))
    pron = [Pronunciation(term=str(p.get("term") or "").strip(), spoken_as=str(p.get("spoken_as") or "").strip())
            for p in (data.get("pronunciations") or []) if str(p.get("term") or "").strip() and str(p.get("spoken_as") or "").strip()]
    script = EpisodeScript(number=number, hook_action=str(data.get("hook_action") or "").strip(), scenes=scenes,
                           cliffhanger_action=str(data.get("cliffhanger_action") or "").strip(), pronunciations=pron)
    return script, fields


def save_script(conn, series_id, user_id, number: int, data: dict) -> dict:
    """The structure must be sound (known speakers and sets, line length, language). The runtime estimate is only a warning here: it blocks approval, not saving."""
    _lock(conn, series_id, "script")
    ep = conn.execute("select id from episodes where series_id = %s and number = %s", (series_id, number)).fetchone()
    if ep is None:
        raise EditError(404, [f"There is no episode {number}."])
    ctx = story.series_context(series_id)
    script, fields = build_script(number, data)
    rng = story.runtime_range(ctx["series"])
    problems = story.validate_script(script, number, ctx["bible"], ctx["language"], rng)
    warnings = [p for p in problems if p.startswith("estimated runtime")]
    hard = [p for p in problems if p not in warnings]
    if fields or hard:
        raise EditError(400, hard, fields)
    story.persist_script(series_id, ep["id"], script, conn=conn)
    conn.execute("update episodes set script_edited = true where id = %s", (ep["id"],))
    audit.log(conn, user_id, "story.edit", series_id, {"section": "script", "what": "script", "episode": number})
    return {"episode": number, "warnings": warnings, "estimated_runtime": round(story.estimate_runtime(script), 1)}


def title_only(conn, series_id, user_id, title: str) -> str:
    """Rename the drama at any time (cosmetic; it does not touch the story)."""
    title = (title or "").strip()
    if not title or len(title) > 200:
        raise EditError(400, fields={"title": ["The title must be 1 to 200 characters."]})
    conn.execute("update series set title = %s, updated_at = now() where id = %s", (title, series_id))
    audit.log(conn, user_id, "series.rename", series_id, {"title": title})
    return title
