"""The story review in three sections (Gate 2a series summary, 2b characters/sets/wardrobe, 2c beat sheet and scripts).

Prompts, validators and the in-place persistence for the pieces that are generated, edited by hand, or regenerated
from a reviewer's feedback. Rows are updated in place by code (never deleted and inserted again), because other rows
point at them: deleting a character removes its outfits, lines and shots.
"""
from __future__ import annotations

import json

from psycopg.types.json import Jsonb

from app import db
from app.graphs import common
from app.models.story import (CastOut, CastRegenOut, CharacterDef, EpisodeBeat, EpisodeScript, OutfitAssignment, OutfitAssignPlan, OutfitCatalogue, OutfitOut, SceneRef,
                              SeriesSummary, SetDef)
from app.stages import story
from app.text import word_count

SUMMARY_FIELDS = ("title", "logline", "tone", "central_conflict", "world_rules", "episode_count", "series_summary")

SUMMARY_INSTRUCTIONS = """You are the Showrunner of a vertical micro-drama studio (episodes watched on a phone).
Write the series summary for a new series. Characters, sets and episodes are written later from your summary, so do not write them now.

Rules:
- Reference material is structure only. The pattern cards describe tropes and beats in general terms. Never reuse a name,
  place, invented term or plot from any reference. The story must be original.
- `title`: the name of the drama (short, memorable, suits the dialogue language and setting).
- `logline`: one sentence that sells the premise.
- `tone`: a few words (for example tense, slow-burn, bittersweet).
- `central_conflict`: what the story is about, in one or two sentences.
- `world_rules`: a short list of facts about the setting that every episode must respect.
- `episode_count`: 45 by default, up to 50 only when the story needs the room.
- `series_summary`: about 300 words covering the whole arc. Mention every intake role label by what it does in the story.
- Write everything in English except names, which suit the dialogue language."""

CAST_INSTRUCTIONS = """You are the Showrunner. From the approved series summary, write the cast and the recurring sets.

Rules:
- Cast from the brief. Each intake role label becomes one fixed character slot: set `slot_role` to that exact label on exactly
  one character. Add supporting characters with `slot_role` null. Give characters codes CH01, CH02, ... Names suit the dialogue
  language and the setting. `visual_description` is 35 to 80 words of physical appearance and styling only (no personality,
  no names, no brand names).
- `speech_style`: one or two sentences on how the character talks (pace, habits such as trailing off, clearing the throat,
  fillers). The script writer uses it to make the dialogue sound like a person.
- 4 to 8 recurring sets, codes SET01, SET02, ... Each lists its times_of_day from: day, night, dusk.
- Write everything in English except names, which suit the dialogue language."""

OUTFIT_INSTRUCTIONS = """You are the Costume Designer. Create the wardrobe catalogue for every character who appears in the cast.
Each item: character_code, code (W01, W02, ... per character), and a concrete description (garments, colours, fabrics, no names or brands).
Limits: at most 4 outfits for a lead character and 1 for every other character. Every speaking character needs at least one outfit.
Do not decide which scene wears which outfit; that is done once the scripts exist."""

ASSIGN_INSTRUCTIONS = """You are the Costume Supervisor. You are given each character's outfits and every episode script. For every character, say which outfit
they wear in each scene where they speak. Return assignments: character_code, outfit_code and the scenes as {episode, scene}.
Every (episode, scene) in which a character speaks must be covered exactly once for that character. Use only outfit codes that
belong to that character. Keep an outfit across neighbouring scenes unless the story gives a reason to change."""

CAST_REGEN_INSTRUCTIONS = """You are the Showrunner revising the cast after a human review. You are given the whole current cast, sets and outfits (as written earlier;
a person may have edited them by hand, so every detail is intended unless the feedback says otherwise) and a list of rows to rewrite, each with
the reviewer's feedback, or a whole group to rewrite with one feedback.
Return ONLY the rewritten rows, in `characters`, `sets` and `outfits`, with exactly the same codes as the rows you were asked to rewrite. Leave a list empty when
nothing in it was asked for. Keep everything a row's feedback does not mention exactly as it is. Keep every `slot_role`. Follow the same rules as the original
(visual_description 35 to 80 words of physical appearance only, times_of_day from day, night, dusk, outfit limits)."""

BEAT_REGEN_INSTRUCTIONS = """You are the Showrunner revising ONE episode of the beat sheet after a human review. You are given the current beat (a person may have edited it,
so every detail is intended unless the feedback says otherwise), the neighbouring episodes and the reviewer's feedback. Return the new beat for that episode only,
with the same number. Use only character and set codes that exist. Keep the handoff consistent with the neighbouring episodes."""


def regen_block(label: str, current, feedback: str) -> str:
    """What a regeneration sends the model: the version that exists now and the human feedback, so the feedback is understood in context."""
    shown = current if isinstance(current, str) else json.dumps(current, ensure_ascii=False, indent=1)
    return (f"## Current version of the {label} (written earlier; a person may have edited it by hand, so treat every detail as intended unless the feedback says otherwise)\n{shown}\n\n"
            f"## Reviewer feedback\n{(feedback or '').strip()}\n\n"
            "Write the new version applying the feedback. Keep everything the feedback does not mention exactly as it is.")


# ------------------------------------------------------------------ the series summary (2a)

def current_summary(series_id) -> SeriesSummary | None:
    row = common.latest_bible(series_id)
    if not row:
        return None
    c = row["content"]
    return SeriesSummary(title=c.get("title", ""), logline=c.get("logline", ""), tone=c.get("tone", ""), central_conflict=c.get("central_conflict", ""),
                         world_rules=list(c.get("world_rules") or []), episode_count=int(c.get("episode_count") or 0), series_summary=row["series_summary"] or c.get("series_summary", ""))


def summary_text(summary: SeriesSummary) -> str:
    return json.dumps(summary.model_dump(), ensure_ascii=False, indent=1)


def validate_summary(summary: SeriesSummary, terms: list[str]) -> list[str]:
    from app.config import get_config

    problems: list[str] = []
    for name in ("title", "logline", "tone", "central_conflict", "series_summary"):
        if not getattr(summary, name).strip():
            problems.append(f"{name} must not be empty")
    lo, hi = get_config("episode_count_range")
    if not lo <= summary.episode_count <= hi:
        problems.append(f"episode_count must be {lo} to {hi}, not {summary.episode_count}")
    hits = story.blocklist_hits(summary.model_dump(), terms)
    if hits:
        problems.append("the summary uses names or terms from reference material: " + ", ".join(hits[:8]))
    return problems


def persist_summary(series_id, summary: SeriesSummary, source: str = "generated", user_id=None, conn=None) -> int:
    """A new bible version holding the series-level fields; the series title and episode count follow. Returns the version.
    A caller that holds the series row lock passes its own connection (a second connection would wait for that lock)."""
    def write(c) -> int:
        version = c.execute("select coalesce(max(version), 0) + 1 v from story_bibles where series_id = %s", (series_id,)).fetchone()["v"]
        c.execute("insert into story_bibles (series_id, version, content, series_summary, source, edited_by) values (%s, %s, %s, %s, %s, %s)",
                  (series_id, version, Jsonb(summary.model_dump()), summary.series_summary, source, user_id))
        common.set_series(series_id, conn=c, title=summary.title.strip()[:200], episode_count=summary.episode_count)
        return version

    if conn is not None:
        return write(conn)
    with db.transaction() as c:
        return write(c)


# ------------------------------------------------------------------ cast, sets, outfits (2b)

def cast_snapshot(series_id) -> dict:
    """The cast as plain data, in the shape the regeneration prompt and the review page use."""
    chars = db.fetch_all("select * from characters where series_id = %s order by code", (series_id,))
    sets: dict[str, dict] = {}
    for r in db.fetch_all("select * from sets where series_id = %s order by code, time_of_day", (series_id,)):
        e = sets.setdefault(r["code"], {"code": r["code"], "name": r["name"], "description": r["description"], "times_of_day": []})
        e["times_of_day"].append(r["time_of_day"])
    outfits = db.fetch_all("select c.code character_code, w.code, w.description from wardrobe_items w join characters c on c.id = w.character_id"
                           " where w.series_id = %s order by c.code, w.code", (series_id,))
    return {
        "characters": [{"code": c["code"], "slot_role": c["slot_role"], "name": c["name"], "role": c["role"], "is_lead": c["is_lead"], "age": c["age"] or 30,
                       "personality": c["personality"], "visual_description": c["visual_description"], "speaks": c["speaks"], "speech_style": c["speech_style"]} for c in chars],
        "sets": list(sets.values()),
        "outfits": [dict(o) for o in outfits],
    }


def validate_outfits(items: list[OutfitOut], characters: list[CharacterDef], require_for_speakers: bool = True) -> list[str]:
    """Outfit rules. `require_for_speakers` is off while a reviewer is still building the cast (a new character is saved first, its outfit added next); approval checks it."""
    problems: list[str] = []
    chars = {c.code: c for c in characters}
    per: dict[str, list[OutfitOut]] = {}
    for it in items:
        if it.character_code not in chars:
            problems.append(f"outfit {it.code} is for unknown character {it.character_code}")
            continue
        per.setdefault(it.character_code, []).append(it)
        if not it.description.strip():
            problems.append(f"outfit {it.character_code} {it.code} needs a description")
    for code, mine in per.items():
        limit = 4 if chars[code].is_lead else 1
        if len(mine) > limit:
            problems.append(f"{code} has {len(mine)} outfits; the limit is {limit}")
        codes = [i.code for i in mine]
        if len(set(codes)) != len(codes):
            problems.append(f"{code} reuses an outfit code")
    for c in characters:
        if require_for_speakers and c.speaks and c.code not in per:
            problems.append(f"{c.code} speaks but has no outfit")
    return problems


def persist_cast(series_id, cast: CastOut) -> None:
    """The first write of the cast: replaces whatever is there (nothing downstream exists yet)."""
    with db.transaction() as conn:
        conn.execute("delete from episodes where series_id = %s", (series_id,))
        conn.execute("delete from characters where series_id = %s", (series_id,))    # their outfits go with them
        conn.execute("delete from sets where series_id = %s", (series_id,))
        for c in cast.characters:
            conn.execute("insert into characters (series_id, code, name, role, is_lead, visual_description, age, personality, speaks, slot_role, speech_style)"
                         " values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                         (series_id, c.code, c.name, c.role, c.is_lead, c.visual_description.strip(), c.age, c.personality, c.speaks, c.slot_role, c.speech_style.strip()))
        for s in cast.sets:
            for tod in s.times_of_day:
                conn.execute("insert into sets (series_id, code, name, description, time_of_day) values (%s, %s, %s, %s, %s)", (series_id, s.code, s.name, s.description, tod))


def persist_outfits(series_id, catalogue: OutfitCatalogue) -> None:
    chars = {r["code"]: r["id"] for r in db.fetch_all("select id, code from characters where series_id = %s", (series_id,))}
    with db.transaction() as conn:
        conn.execute("delete from wardrobe_items where series_id = %s", (series_id,))
        for it in catalogue.items:
            conn.execute("insert into wardrobe_items (series_id, character_id, code, description, scenes) values (%s, %s, %s, %s, '[]'::jsonb)",
                         (series_id, chars[it.character_code], it.code, it.description.strip()))


def merged_cast(snapshot: dict, out: CastRegenOut) -> tuple[list[CharacterDef], list[SetDef], list[OutfitOut]]:
    """The cast after the regenerated rows replace their old versions (by code); used to validate before anything is written."""
    chars = {c["code"]: CharacterDef(**c) for c in snapshot["characters"]}
    for c in out.characters:
        old = chars.get(c.code)
        chars[c.code] = c.model_copy(update={"slot_role": old.slot_role if old else c.slot_role})
    sets = {s["code"]: SetDef(**s) for s in snapshot["sets"]}
    for s in out.sets:
        sets[s.code] = s
    outfits = {(o["character_code"], o["code"]): OutfitOut(**o) for o in snapshot["outfits"]}
    for o in out.outfits:
        outfits[(o.character_code, o.code)] = o
    return list(chars.values()), list(sets.values()), list(outfits.values())


def apply_cast_regen(series_id, out: CastRegenOut) -> dict:
    """Write the regenerated rows over the existing ones, in place and by code. A regenerated row is no longer a hand edit."""
    n = {"characters": 0, "sets": 0, "outfits": 0}
    with db.transaction() as conn:
        for c in out.characters:
            r = conn.execute("update characters set name = %s, role = %s, is_lead = %s, visual_description = %s, age = %s, personality = %s, speaks = %s, speech_style = %s,"
                             " human_edited = false, edited_at = null where series_id = %s and code = %s",
                             (c.name, c.role, c.is_lead, c.visual_description.strip(), c.age, c.personality, c.speaks, c.speech_style.strip(), series_id, c.code))
            n["characters"] += r.rowcount
        for s in out.sets:
            have = {r["time_of_day"] for r in conn.execute("select time_of_day from sets where series_id = %s and code = %s", (series_id, s.code)).fetchall()}
            if not have:
                continue
            conn.execute("update sets set name = %s, description = %s, human_edited = false where series_id = %s and code = %s", (s.name, s.description, series_id, s.code))
            for tod in set(s.times_of_day) - have:
                conn.execute("insert into sets (series_id, code, name, description, time_of_day) values (%s, %s, %s, %s, %s)", (series_id, s.code, s.name, s.description, tod))
            for tod in have - set(s.times_of_day):
                conn.execute("delete from sets where series_id = %s and code = %s and time_of_day = %s", (series_id, s.code, tod))
            n["sets"] += 1
        for o in out.outfits:
            r = conn.execute("update wardrobe_items set description = %s, human_edited = false where series_id = %s and code = %s"
                             " and character_id = (select id from characters where series_id = %s and code = %s)", (o.description.strip(), series_id, o.code, series_id, o.character_code))
            n["outfits"] += r.rowcount
    return n


# ------------------------------------------------------------------ beats (2c)

def persist_beat_regen(series_id, number: int, beat: EpisodeBeat) -> None:
    """The new beat for one episode. Its script (written for the old beat) is dropped so the scripts step writes it again."""
    with db.transaction() as conn:
        ep = conn.execute("select id from episodes where series_id = %s and number = %s", (series_id, number)).fetchone()
        conn.execute("delete from dialogue_lines where episode_id = %s", (ep["id"],))
        conn.execute("update episodes set beat = %s, status = 'outlined', script = null, runtime_seconds = null, beat_edited = false, script_edited = false where id = %s",
                     (Jsonb(beat.model_dump()), ep["id"]))


# ------------------------------------------------------------------ outfits per scene (after the scripts)

def trivial_assignment(outfits: list[dict], scripts: dict[int, EpisodeScript]) -> OutfitAssignPlan | None:
    """When every speaking character has exactly one outfit there is nothing to decide: that outfit is worn everywhere."""
    per: dict[str, list[str]] = {}
    for o in outfits:
        per.setdefault(o["character_code"], []).append(o["code"])
    appearances = story.line_appearances(scripts)
    if any(len(per.get(code, [])) != 1 for code in appearances):
        return None
    return OutfitAssignPlan(assignments=[OutfitAssignment(character_code=code, outfit_code=per[code][0], scenes=[SceneRef(episode=e, scene=s) for e, s in sorted(scenes)])
                                         for code, scenes in sorted(appearances.items())])


def validate_assignment(plan: OutfitAssignPlan, outfits: list[dict], scripts: dict[int, EpisodeScript]) -> list[str]:
    problems: list[str] = []
    known = {(o["character_code"], o["code"]) for o in outfits}
    seen: dict[str, dict[tuple[int, int], int]] = {}
    for a in plan.assignments:
        if (a.character_code, a.outfit_code) not in known:
            problems.append(f"{a.character_code} has no outfit {a.outfit_code}")
            continue
        for sc in a.scenes:
            seen.setdefault(a.character_code, {}).setdefault((sc.episode, sc.scene), 0)
            seen[a.character_code][(sc.episode, sc.scene)] += 1
    for code, wanted in story.line_appearances(scripts).items():
        got = seen.get(code, {})
        missing = sorted(wanted - set(got))
        if missing:
            problems.append(f"{code} speaks in scenes with no outfit assigned: " + ", ".join(f"ep {e} scene {s}" for e, s in missing[:6]))
        twice = sorted(k for k, v in got.items() if v > 1)
        if twice:
            problems.append(f"{code} has two outfits in: " + ", ".join(f"ep {e} scene {s}" for e, s in twice[:6]))
    return problems


def persist_assignments(series_id, plan: OutfitAssignPlan) -> None:
    by_item: dict[tuple[str, str], list[dict]] = {}
    for a in plan.assignments:
        by_item.setdefault((a.character_code, a.outfit_code), []).extend({"episode": s.episode, "scene": s.scene} for s in a.scenes)
    with db.transaction() as conn:
        conn.execute("update wardrobe_items set scenes = '[]'::jsonb where series_id = %s", (series_id,))
        for (char_code, outfit_code), scenes in by_item.items():
            conn.execute("update wardrobe_items set scenes = %s where series_id = %s and code = %s and character_id = (select id from characters where series_id = %s and code = %s)",
                         (Jsonb(sorted(scenes, key=lambda x: (x["episode"], x["scene"]))), series_id, outfit_code, series_id, char_code))


def scripts_digest(scripts: dict[int, EpisodeScript]) -> str:
    """A short fingerprint of every script, so outfit assignment runs again only when a script changed."""
    import hashlib

    blob = json.dumps({n: s.model_dump() for n, s in sorted(scripts.items())}, ensure_ascii=False, sort_keys=True)
    return hashlib.sha1(blob.encode()).hexdigest()[:12]


def word_ok(text: str, lo: int, hi: int) -> bool:
    return lo <= word_count(text) <= hi
