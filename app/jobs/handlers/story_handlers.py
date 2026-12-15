"""Real handlers for the story stages (guide 9.4): bible, beats, placement plan, scripts, continuity,
wardrobe, originality. Roles: story (bible, beats), writer (the rest), originality (plot comparison).

Each handler gathers context, asks the model (or a dry-run fixture) for a schema object, validates it
in code and raises PermanentError with every problem; the graph retries as a new attempt and the next
attempt is shown what went wrong. Persistence happens only after validation passes.
"""
from __future__ import annotations

import json
from types import SimpleNamespace

from app import db
from app.jobs.errors import PermanentError
from app.models.story import (BeatSheetOut, CastOut, CastRegenOut, ContinuityReport, EpisodeBeat, EpisodeBeatOut, EpisodeScript, OutfitAssignPlan, OutfitCatalogue,
                              PlacementPlan, SeriesSummary, StoryBible, WardrobePlan)
from app.stages import brand as brand_stage, originality, story, story_fixtures as fx, story_sections as sections
from app.stages.ingest import _cost_rows
from app.vendors import llm

BIBLE_ATTEMPTS = 2    # model calls per bible job; each failed check is told to the model once before the job fails
CHUNK_ATTEMPTS = 3   # tries per beat-sheet chunk before the whole job fails
KINDS = ["llm_bible", "llm_cast", "llm_regen_cast", "llm_regen_beat", "llm_beats", "llm_placement_plan", "llm_script", "llm_continuity", "llm_wardrobe", "llm_outfit_assign", "llm_character_state",
         "llm_originality"]


def _fail_if(problems: list[str]) -> None:
    if problems:
        raise PermanentError(f"{len(problems)} problem(s): " + "; ".join(problems[:12]))


def _result(usages: list[dict], **extra) -> dict:
    usages = [u for u in usages if u]
    return {**extra, "actual_cost": round(sum(u["cost_usd"] for u in usages), 6), "cost_log": _cost_rows(usages)}


def _user(material: str, job: dict) -> list[dict]:
    req = job["request"]
    notes = "\n".join(x for x in (req.get("notes", ""), ("Problems found in the last version of this step:\n" + req["errors"]) if req.get("errors") else "") if x)
    return [{"role": "user", "content": material + story.notes_block(job, notes)}]


# ---------------------------------------------------------------- series summary (Gate 2a)

def llm_bible(job: dict) -> dict:
    """The series summary (the fields a reviewer edits at Gate 2a). With `feedback` in the request it rewrites the summary that exists now."""
    sid = job["series_id"]
    ctx = story.series_context(sid)
    cards, embed_usage = story.retrieve_cards(ctx)
    brief = ctx["brief"]
    lo, hi = story.runtime_range(ctx["series"])
    material = "\n\n".join([
        f"Genre: {ctx['genre_name']}",
        "Keywords: " + ", ".join(brief["keywords"]),
        ("Aesthetic note: " + brief["aesthetic_note"]) if brief["aesthetic_note"] else "",
        f"Intake role labels (each becomes one fixed character slot later): {json.dumps(ctx['roles'], ensure_ascii=False)}",
        f"Every episode plays for {lo:.0f} to {hi:.0f} seconds.",
        ("Brand brief (keep the story natural; the product appears only through the planned placements, as a normal part of a scene):\n" + brand_stage.data_block(ctx["brand"])
         + "\n" + json.dumps({k: ctx["brand"][k] for k in ("brand_name", "placement_types", "frequency_note", "exclusions", "forbidden_claims")}, ensure_ascii=False)) if ctx["brand"] else "",
        "Pattern cards (structure only, never names or plot):\n" + "\n".join(f"- [{c['kind']}] {c['title']}: {c['body']}" for c in cards) if cards else "No reference pattern cards are available.",
    ])
    feedback = (job["request"].get("feedback") or "").strip()
    current = sections.current_summary(sid) if feedback else None
    if current:
        material += "\n\n" + sections.regen_block("series summary", current.model_dump(), feedback)
    system = story.build_system(sections.SUMMARY_INSTRUCTIONS, ctx, with_bible=False)
    messages = _user(material + ("\n" + story.episode_count_note()).rstrip(), job)
    usages = [embed_usage]
    problems: list[str] = []
    for attempt in range(BIBLE_ATTEMPTS):          # a failed check costs one more call here, not a whole new job
        summary, usage = llm.complete("story", system, messages, schema=SeriesSummary, fixture=lambda: fx.make_summary(ctx))
        usages.append(usage)
        problems = sections.validate_summary(summary, story.blocklist(sid))
        if not problems:
            break
        messages = [*messages[:-1], {"role": "user", "content": messages[-1]["content"] + "\n\nA draft of this summary was rejected by the checks for these problems. Write the complete summary again and fix every one of them:\n- " + "\n- ".join(problems)}]
    _fail_if(problems)
    sections.persist_summary(sid, summary)
    return _result(usages, episodes=summary.episode_count)


# ---------------------------------------------------------------- cast and sets (Gate 2b)

def _summary_block(sid) -> str:
    summary = sections.current_summary(sid)
    return "## Approved series summary (JSON)\n" + sections.summary_text(summary) if summary else ""


def llm_cast(job: dict) -> dict:
    sid = job["series_id"]
    ctx = story.series_context(sid)
    if sections.current_summary(sid) is None:
        raise PermanentError("there is no series summary yet")
    brief = ctx["brief"]
    material = "\n\n".join(x for x in (
        f"Intake role labels (each becomes one fixed character slot): {json.dumps(ctx['roles'], ensure_ascii=False)}",
        ("Aesthetic note: " + brief["aesthetic_note"]) if brief["aesthetic_note"] else "",
        ("Brand brief (the product appears only through the planned placements):\n" + brand_stage.data_block(ctx["brand"])) if ctx["brand"] else "",
    ) if x)
    system = story.build_system(sections.CAST_INSTRUCTIONS, ctx, with_bible=False) + "\n\n" + _summary_block(sid)
    messages = _user(material, job)
    usages: list[dict] = []
    problems: list[str] = []
    for attempt in range(BIBLE_ATTEMPTS):
        cast, usage = llm.complete("story", system, messages, schema=CastOut, fixture=lambda: fx.make_cast(ctx))
        usages.append(usage)
        problems = story.validate_cast(cast.characters, cast.sets, ctx["roles"], story.blocklist(sid))
        problems += [f"{c.code} needs a speech_style" for c in cast.characters if c.speaks and not c.speech_style.strip()]
        if not problems:
            break
        messages = [*messages[:-1], {"role": "user", "content": messages[-1]["content"] + "\n\nA draft of the cast was rejected by the checks for these problems. Write the complete cast again and fix every one of them:\n- " + "\n- ".join(problems)}]
    _fail_if(problems)
    sections.persist_cast(sid, cast)
    return _result(usages, characters=len(cast.characters), sets=len(cast.sets))


def llm_wardrobe(job: dict) -> dict:
    """The outfit catalogue of every character. Which scene wears which outfit is decided later (llm_outfit_assign), once the scripts exist."""
    sid = job["series_id"]
    ctx = story.series_context(sid)
    characters = ctx["bible"].characters
    material = "Characters:\n" + "\n".join(f"{c.code} {c.name} ({'lead' if c.is_lead else 'supporting'}{'' if c.speaks else ', does not speak'}): {c.visual_description}" for c in characters)
    out, usage = llm.complete("writer", story.build_system(sections.OUTFIT_INSTRUCTIONS, ctx, with_bible=False) + "\n\n" + _summary_block(sid), _user(material, job), schema=OutfitCatalogue,
                              fixture=lambda: fx.make_outfits(ctx), cache_system=True)
    _fail_if(sections.validate_outfits(out.items, characters))
    sections.persist_outfits(sid, out)
    return _result([usage], outfits=len(out.items))


def _cast_requests(snapshot: dict, request: dict) -> tuple[dict[str, str], dict[str, str], dict[tuple[str, str], str]]:
    """Which rows to rewrite and the feedback for each: a row's own note wins over its group's note."""
    chars: dict[str, str] = {}
    sets: dict[str, str] = {}
    outfits: dict[tuple[str, str], str] = {}
    for g in request.get("groups") or []:
        text = (g.get("feedback") or "").strip()
        if not text:
            continue
        if g["type"] == "characters":
            chars.update({c["code"]: text for c in snapshot["characters"]})
        elif g["type"] == "sets":
            sets.update({s["code"]: text for s in snapshot["sets"]})
        elif g["type"] == "wardrobe":
            outfits.update({(o["character_code"], o["code"]): text for o in snapshot["outfits"]})
    for it in request.get("items") or []:
        text = (it.get("feedback") or "").strip()
        if not text:
            continue
        if it["type"] == "character":
            chars[it["code"]] = text
        elif it["type"] == "set":
            sets[it["code"]] = text
        elif it["type"] == "outfit":
            outfits[(it["character_code"], it["code"])] = text
    return chars, sets, outfits


def llm_regen_cast(job: dict) -> dict:
    """Every cast row a reviewer marked, rewritten in ONE call with the whole current cast as context; the rows are updated in place."""
    sid = job["series_id"]
    ctx = story.series_context(sid)
    snapshot = sections.cast_snapshot(sid)
    chars, sets, outfits = _cast_requests(snapshot, job["request"])
    if not (chars or sets or outfits):
        raise PermanentError("nothing was selected to regenerate")
    wanted = [f"- character {c}: {t}" for c, t in sorted(chars.items())] + [f"- set {c}: {t}" for c, t in sorted(sets.items())] \
        + [f"- outfit {ch} {o}: {t}" for (ch, o), t in sorted(outfits.items())]
    material = ("## Current cast, sets and outfits (JSON)\n" + json.dumps(snapshot, ensure_ascii=False, indent=1)
                + "\n\n## Rows to rewrite, each with the reviewer's feedback\n" + "\n".join(wanted)
                + "\n\nReturn exactly these rows, rewritten, with the same codes.")
    system = story.build_system(sections.CAST_REGEN_INSTRUCTIONS, ctx, with_bible=False) + "\n\n" + _summary_block(sid)
    messages = [{"role": "user", "content": material}]
    terms = story.blocklist(sid)
    usages: list[dict] = []
    problems: list[str] = []
    for attempt in range(BIBLE_ATTEMPTS):
        out, usage = llm.complete("story", system, messages, schema=CastRegenOut, fixture=lambda: fx.make_cast_regen(snapshot, set(chars), set(sets), set(outfits)))
        usages.append(usage)
        problems = []
        for label, got, want in (("characters", {c.code for c in out.characters}, set(chars)), ("sets", {s.code for s in out.sets}, set(sets)),
                                 ("outfits", {(o.character_code, o.code) for o in out.outfits}, set(outfits))):
            if got != want:
                problems.append(f"return exactly the {label} that were asked for ({sorted(map(str, want))}); got {sorted(map(str, got))}")
        if not problems:
            merged_chars, merged_sets, merged_outfits = sections.merged_cast(snapshot, out)
            problems = story.validate_cast(merged_chars, merged_sets, ctx["roles"], terms) + sections.validate_outfits(merged_outfits, merged_chars)
        if not problems:
            break
        messages = [*messages[:-1], {"role": "user", "content": messages[-1]["content"] + "\n\nYour last answer was rejected for these problems. Fix every one of them:\n- " + "\n- ".join(problems)}]
    _fail_if(problems)
    written = sections.apply_cast_regen(sid, out)
    return _result(usages, **written)


# ---------------------------------------------------------------- beats

def llm_beats(job: dict) -> dict:
    sid = job["series_id"]
    ctx = story.series_context(sid)
    bible = ctx["bible"]
    if bible is None:
        raise PermanentError("there is no Story Bible yet")
    terms = story.blocklist(sid)
    cards, embed_usage = story.retrieve_cards(ctx)
    cards_text = "\n".join(f"- [{c['kind']}] {c['title']}: {c['body']}" for c in cards) or "No reference pattern cards are available."
    beats: list[EpisodeBeat] = []
    usages = [embed_usage]
    cursor = 1
    while cursor <= bible.episode_count:
        end = min(bible.episode_count, cursor + story.BEAT_CHUNK - 1)
        feedback = ""
        for attempt in range(CHUNK_ATTEMPTS):
            material = f"Write episodes {cursor} to {end} of {bible.episode_count}.\n\nPattern cards (structure only):\n{cards_text}"
            if beats:
                material += "\n\nThe episodes so far (continue from the last handoff):\n" + "\n".join(f"{b.number}. {b.summary} | handoff: {json.dumps(b.handoff, ensure_ascii=False)}" for b in beats[-4:])
            out, usage = llm.complete("story", story.build_system(story.BEATS_INSTRUCTIONS, ctx), _user(material + feedback, job), schema=BeatSheetOut,
                                      fixture=lambda s=cursor, e=end: BeatSheetOut.from_sheet(fx.make_beats(ctx, s, e)), cache_system=True)
            usages.append(usage)
            chunk = out.to_sheet().episodes
            problems = story.validate_beat_chunk(chunk, cursor, end, bible, terms)
            if not problems:
                beats += chunk
                cursor = end + 1
                break
            # A model that stops early still gave valid episodes: keep the good start and ask only for the rest.
            good = story.valid_prefix(chunk, cursor, bible, terms)
            if good:
                beats += good
                cursor += len(good)
                break
            feedback = "\n\nYour last answer for these episodes was rejected. Fix all of these:\n- " + "\n- ".join(problems[:8])
        else:
            raise PermanentError(f"episodes {cursor} to {end} failed validation {CHUNK_ATTEMPTS} times: " + "; ".join(problems[:6]))
    story.persist_beats(sid, beats)
    return _result(usages, episodes=len(beats))


# ---------------------------------------------------------------- placement plan (ad placement dramas)

def llm_placement_plan(job: dict) -> dict:
    sid = job["series_id"]
    ctx = story.series_context(sid)
    if not ctx["brand"]:
        return {"skipped": "no brand brief"}
    beats = {r["number"]: EpisodeBeat.model_validate(r["beat"]) for r in db.fetch_all("select number, beat from episodes where series_id = %s order by number", (sid,))}
    brand = ctx["brand"]
    material = ("Brand brief:\n" + brand_stage.data_block(brand) + "\n"
                + json.dumps({k: brand[k] for k in ("brand_name", "placement_types", "frequency_note", "exclusions", "spoken_wording", "forbidden_claims")}, ensure_ascii=False)
                + "\n\nBeat sheet:\n" + "\n".join(f"{n}. {b.summary}" for n, b in sorted(beats.items())))
    plan, usage = llm.complete("writer", story.build_system(story.PLACEMENT_INSTRUCTIONS, ctx), _user(material, job), schema=PlacementPlan,
                               fixture=lambda: fx.make_placement(ctx, list(beats)), cache_system=True)
    _fail_if(story.validate_placement(plan, brand, {n: b.summary for n, b in beats.items()}))
    story.persist_placement(sid, plan)
    return _result([usage], placements=len(plan.placements))


# ---------------------------------------------------------------- scripts

def _beat_neighbours(sid, number) -> tuple[EpisodeBeat | None, EpisodeBeat, EpisodeBeat | None]:
    def get(n):
        row = db.fetch_one("select beat from episodes where series_id = %s and number = %s", (sid, n))
        return EpisodeBeat.model_validate(row["beat"]) if row else None
    return get(number - 1), get(number), get(number + 1)


def generate_script(ctx: dict, number: int, job: dict, extra_notes: str = "") -> tuple[EpisodeScript, dict]:
    """One validated episode script (the model call plus the code checks). Raises PermanentError.
    With `feedback` in the request the script that exists now goes to the model with the reviewer's words."""
    prev, beat, nxt = _beat_neighbours(ctx["id"], number)
    material = f"Write the script for episode {number}.\n\nThis episode's beat:\n{json.dumps(beat.model_dump(), ensure_ascii=False)}"
    feedback = (job["request"].get("feedback") or "").strip()
    if feedback:
        row = db.fetch_one("select script from episodes where series_id = %s and number = %s", (ctx["id"], number))
        if row and row["script"]:
            material += "\n\n" + sections.regen_block(f"script of episode {number}", row["script"], feedback)
        else:
            material += "\n\nReviewer feedback (apply it):\n" + feedback
    if prev:
        material += f"\n\nPrevious episode (do not contradict its handoff): {prev.summary} | handoff: {json.dumps(prev.handoff, ensure_ascii=False)}"
    if nxt:
        material += f"\n\nNext episode (do not spoil it): {nxt.summary}"
    messages = [{"role": "user", "content": material + story.notes_block(job, "\n".join(x for x in (job["request"].get("notes", ""), extra_notes) if x))}]
    script, usage = llm.complete("writer", story.build_system(story.script_instructions(ctx["series"]), ctx), messages, schema=EpisodeScript,
                                 fixture=lambda: fx.make_script(ctx, number), cache_system=True)
    _fail_if(story.validate_script(script, number, ctx["bible"], ctx["language"], story.runtime_range(ctx["series"])))
    return script, usage


def llm_script(job: dict) -> dict:
    sid = job["series_id"]
    ctx = story.series_context(sid)
    ep = db.fetch_one("select id, number from episodes where id = %s", (job["episode_id"],))
    script, usage = generate_script(ctx, ep["number"], job)
    story.persist_script(sid, ep["id"], script)
    return _result([usage], episode=ep["number"])


# ---------------------------------------------------------------- continuity and wardrobe

def _scripts_digest(scripts: dict) -> str:
    out = []
    for ep, sc in sorted(scripts.items()):
        out.append(f"## Episode {ep}\nHook: {sc.hook_action}")
        for scene in sc.scenes:
            out.append(f"Scene {scene.index} ({scene.set_code}, {scene.time_of_day}): {scene.action}")
            out += [f"  {i}. {l.character_code} [{l.emotion}]: {l.text}" for i, l in enumerate(scene.lines)]
        out.append(f"Cliffhanger: {sc.cliffhanger_action}")
    return "\n".join(out)


def llm_continuity(job: dict) -> dict:
    sid = job["series_id"]
    ctx = story.series_context(sid)
    scripts = story.load_scripts(sid)
    if not scripts:
        return {"edits": 0}
    report, usage = llm.complete("writer", story.build_system(story.continuity_instructions(), ctx), _user(_scripts_digest(scripts), job), schema=ContinuityReport,
                                 fixture=fx.make_continuity, cache_system=True)
    valid, skipped = story.validate_continuity(report, scripts, ctx["language"])
    applied = story.apply_continuity_edits(sid, valid, scripts)
    return _result([usage], edits=applied, skipped=skipped)


def llm_outfit_assign(job: dict) -> dict:
    """Which outfit each character wears in each scene where they speak (fills wardrobe_items.scenes), from the scripts as they are now."""
    sid = job["series_id"]
    ctx = story.series_context(sid)
    scripts = story.load_scripts(sid)
    snapshot = sections.cast_snapshot(sid)
    plan = sections.trivial_assignment(snapshot["outfits"], scripts)        # one outfit each: nothing to decide, nothing to pay for
    usages: list[dict] = []
    if plan is None:
        material = ("Outfits:\n" + "\n".join(f"{o['character_code']} {o['code']}: {o['description']}" for o in snapshot["outfits"])
                    + "\n\nWhere each character speaks (episode, scene): " + json.dumps({k: sorted(v) for k, v in story.line_appearances(scripts).items()})
                    + "\n\nScripts:\n" + _scripts_digest(scripts))
        plan, usage = llm.complete("writer", story.build_system(sections.ASSIGN_INSTRUCTIONS, ctx, with_bible=False), _user(material, job), schema=OutfitAssignPlan,
                                   fixture=lambda: fx.make_assignment(snapshot["outfits"], scripts), cache_system=True)
        usages.append(usage)
    _fail_if(sections.validate_assignment(plan, snapshot["outfits"], scripts))
    sections.persist_assignments(sid, plan)
    return _result(usages, assignments=len(plan.assignments))


def llm_character_state(job: dict) -> dict:
    """The visible character states (config character_states), from the scripts as they are now."""
    from app.models.story import CharacterStatePlan
    from app.stages import states as states_stage

    sid = job["series_id"]
    ctx = story.series_context(sid)
    scripts = story.load_scripts(sid)
    codes = {r["code"] for r in db.fetch_all("select code from characters where series_id = %s", (sid,))}
    material = "Characters: " + ", ".join(sorted(codes)) + "\n\nScripts:\n" + _scripts_digest(scripts)
    plan, usage = llm.complete("writer", story.build_system(states_stage.STATE_INSTRUCTIONS, ctx, with_bible=False), _user(material, job), schema=CharacterStatePlan,
                               fixture=lambda: fx.make_character_states(sid, scripts), cache_system=True)
    _fail_if(states_stage.validate(plan, codes, scripts))
    n = states_stage.persist(sid, plan)
    return _result([usage], states=n)


# ---------------------------------------------------------------- originality

def llm_originality(job: dict) -> dict:
    sid = job["series_id"]
    ctx = story.series_context(sid)
    usages: list[dict] = []

    def rewrite(ep_number: int, reasons: list[str]) -> EpisodeScript | None:
        """One more script attempt for the episode, told what was too close to the references."""
        ep = db.fetch_one("select id from episodes where series_id = %s and number = %s", (sid, ep_number))
        note = ("This script was rejected by the originality check:\n- " + "\n- ".join(reasons)
                + "\nKeep the beat, but rewrite with entirely new wording, names and images.")
        try:
            script, usage = generate_script(ctx, ep_number, job, note)
        except PermanentError:
            return None  # the failure stays in the report for the reviewer
        usages.append(usage)
        story.persist_script(sid, ep["id"], script)
        return script

    def load_beats():
        return {r["number"]: EpisodeBeat.model_validate(r["beat"]) for r in db.fetch_all("select number, beat from episodes where series_id = %s", (sid,))}

    report, used = originality.run(ctx, rewrite, load_beats)
    return _result([*usages, *used], passed=report["passed"], same_story=report["same_story"], rewritten=report["rewritten_episodes"])


def llm_regen_beat(job: dict) -> dict:
    """One episode's beat written again from the reviewer's feedback, with the current beat and its neighbours as context. Its script is dropped (the scripts step writes it again)."""
    sid = job["series_id"]
    ctx = story.series_context(sid)
    ep = db.fetch_one("select number from episodes where id = %s", (job["episode_id"],))
    prev, beat, nxt = _beat_neighbours(sid, ep["number"])
    feedback = (job["request"].get("feedback") or "").strip()
    material = f"Revise episode {ep['number']} of {ctx['bible'].episode_count}.\n\n" + sections.regen_block(f"beat of episode {ep['number']}", beat.model_dump(), feedback)
    if prev:
        material += f"\n\nPrevious episode (its handoff must still make sense): {prev.summary} | handoff: {json.dumps(prev.handoff, ensure_ascii=False)}"
    if nxt:
        material += f"\n\nNext episode (do not spoil it, and it must still follow from this one): {nxt.summary}"
    terms = story.blocklist(sid)
    system = story.build_system(sections.BEAT_REGEN_INSTRUCTIONS, ctx)
    messages = _user(material, job)
    usages: list[dict] = []
    problems: list[str] = []
    for attempt in range(CHUNK_ATTEMPTS):
        out, usage = llm.complete("story", system, messages, schema=EpisodeBeatOut, fixture=lambda: fx.make_beat_regen(beat), cache_system=True)
        usages.append(usage)
        new = out.to_beat()
        problems = story.validate_beat_chunk([new], ep["number"], ep["number"], ctx["bible"], terms)
        if not problems:
            break
        messages = [*messages[:-1], {"role": "user", "content": messages[-1]["content"] + "\n\nYour last answer was rejected. Fix all of these:\n- " + "\n- ".join(problems[:8])}]
    _fail_if(problems)
    sections.persist_beat_regen(sid, ep["number"], new)
    return _result(usages, episode=ep["number"])


HANDLERS = {
    "llm_bible": SimpleNamespace(run=llm_bible), "llm_cast": SimpleNamespace(run=llm_cast), "llm_regen_cast": SimpleNamespace(run=llm_regen_cast),
    "llm_regen_beat": SimpleNamespace(run=llm_regen_beat), "llm_outfit_assign": SimpleNamespace(run=llm_outfit_assign),
    "llm_character_state": SimpleNamespace(run=llm_character_state),
    "llm_beats": SimpleNamespace(run=llm_beats), "llm_placement_plan": SimpleNamespace(run=llm_placement_plan),
    "llm_script": SimpleNamespace(run=llm_script), "llm_continuity": SimpleNamespace(run=llm_continuity), "llm_wardrobe": SimpleNamespace(run=llm_wardrobe),
    "llm_originality": SimpleNamespace(run=llm_originality),
}
