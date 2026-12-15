"""Work items for each graph step. Every builder selects work by status, so running a node twice
enqueues nothing new (guide 8.2). Builders read and write Postgres; they never call a vendor."""
from __future__ import annotations

import hashlib

from app import db, library
from app.config import get_config
from app.graphs import common
from app.graphs.steps import WorkItem
from app.media import costs, providers
from app.media.routing import MODEL_KEY_BY_TIER, is_brand, lipsync_engine, method_tier, needs_lipsync, shot_model_key
from app.models.enums import JobKind, Vendor
from app.stages import look, story, story_sections
from app.vendors import eleven, falmedia, images

ANTHROPIC, OPENAI, ELEVEN, FAL, LOCAL = Vendor.anthropic, Vendor.openai, Vendor.elevenlabs, Vendor.fal, Vendor.local
HIGGSFIELD = Vendor.higgsfield
VOSU = Vendor.vosu


def _fb(shot: dict) -> dict:
    """The feedback item that sent this shot back for rework goes into every job request, so the ledger key is new (guide 12.6)."""
    spec = shot.get("spec") or {}
    fid = spec.get("feedback_id")
    rr = (spec.get("repair_ref") or {}).get("id")
    return {**({"fb": fid} if fid else {}), **({"rr": rr} if rr else {})}


def img_vendor() -> Vendor:
    """Image jobs are filed under the provider that makes the pictures (fal by default), so vendor_concurrency limits and cost rows are right."""
    return Vendor.fal if images.job_vendor() == "fal" else Vendor.openai


def copy_vendor() -> Vendor:
    """Jobs that call the "copy" language-model role are filed under that role's provider (Anthropic by default)."""
    from app.vendors import llm

    return Vendor.openai if llm.model_for_role("copy").startswith("openai:") else Vendor.anthropic


def look_identity(kind: str, character_id, tags: dict | None = None) -> str:
    """A stable name for one look image, so a Look-gate rejection (its notes, the model chosen, the rejected picture) finds the job that remakes it."""
    if kind == "master":
        return f"master:{character_id}"
    if kind == "lineup":
        return "lineup"
    return f"pack:{character_id}:{kind}:{_tag_key(tags or {})}"


def look_redo(sid, identity: str) -> dict:
    """What the Look gate said about this image: {notes, model, prev}; empty when it was never rejected. It goes into the job request, so the redo is new work."""
    row = db.fetch_one("select detail from audit_log where series_id = %s and action = 'note:look_redo' and detail->>'identity' = %s order by created_at desc, id desc limit 1", (sid, identity))
    if not row:
        return {}
    d = row["detail"]
    return {k: v for k, v in (("notes", d.get("text")), ("model", d.get("model")), ("prev", d.get("prev"))) if v}


def _digest(parts) -> str:
    return hashlib.sha1("|".join(map(str, parts)).encode()).hexdigest()[:12]


# ------------------------------------------------------------------ story

def story_ingest_items(sid, batch, rnd) -> list[WorkItem]:
    series = common.get_series(sid)
    if series["genre_id"] is not None:  # library genre: nothing to ingest
        return []
    brief = common.latest_brief(sid)
    source_id = library.ensure_story_source(sid, brief["story_text"] or "")
    return [
        WorkItem(JobKind.ingest_source, ANTHROPIC, {"source_id": str(source_id)}),
        WorkItem(JobKind.llm_story_check, ANTHROPIC, {"brief_version": brief["version"], "source_id": str(source_id)}),
    ]


def _rev(sid) -> int:
    """How many times the beats and scripts section was sent back: requests carry it, so redone work is new work."""
    return common.gate_revs(sid, 2, "script")


def bible_items(sid, batch, rnd) -> list[WorkItem]:
    """The series summary (Gate 2a). A regeneration carries the reviewer's feedback; the handler sends the summary that exists now with it."""
    rev = common.gate_revs(sid, 2, "summary")
    return [WorkItem(JobKind.llm_bible, ANTHROPIC, {"rev": rev, "feedback": common.latest_note(sid, "reviewer_summary") if rev else ""})]


def cast_items(sid, batch, rnd) -> list[WorkItem]:
    return [WorkItem(JobKind.llm_cast, ANTHROPIC, {"rev": 0})]


def wardrobe_items(sid, batch, rnd) -> list[WorkItem]:
    return [WorkItem(JobKind.llm_wardrobe, ANTHROPIC, {"rev": 0})]


def regen_cast_items(sid, batch, rnd) -> list[WorkItem]:
    """ONE job for everything the reviewer marked at Gate 2b (rows with their own feedback, and whole groups with one)."""
    rev = common.gate_revs(sid, 2, "cast")
    detail = common.latest_note_detail(sid, "cast_regen")
    if not rev or not detail:
        return []
    return [WorkItem(JobKind.llm_regen_cast, ANTHROPIC, {"rev": rev, "items": detail.get("items", []), "groups": detail.get("groups", [])})]


def _script_regen(sid) -> list[dict]:
    return common.latest_note_detail(sid, "script_regen").get("episodes", []) if _rev(sid) else []


def regen_beats_items(sid, batch, rnd) -> list[WorkItem]:
    rev = _rev(sid)
    wanted = {e["number"]: e["feedback"] for e in _script_regen(sid) if e["what"] == "beat"}
    if not wanted:
        return []
    return [WorkItem(JobKind.llm_regen_beat, ANTHROPIC, {"episode": e["number"], "rev": rev, "feedback": wanted[e["number"]]}, episode_id=e["id"])
            for e in db.fetch_all("select id, number from episodes where series_id = %s and number = any(%s) order by number", (sid, list(wanted)))]


def beats_items(sid, batch, rnd) -> list[WorkItem]:
    # "try" counts validation failures: a redo must be a different request, or the ledger would hand back the old answer
    return [WorkItem(JobKind.llm_beats, ANTHROPIC, {"rev": _rev(sid), "notes": "", "errors": common.latest_note(sid, "beats_errors"),
                                                    "try": common.count_notes(sid, "beats_redo")})]


def placement_items(sid, batch, rnd) -> list[WorkItem]:
    if common.get_series(sid)["category"] != "ad_placement":
        return []
    return [WorkItem(JobKind.llm_placement_plan, ANTHROPIC, {"rev": _rev(sid), "try": common.count_notes(sid, "beats_redo")})]


def scripts_items(sid, batch, rnd) -> list[WorkItem]:
    """Every episode still outlined: first writing, a beat that was rewritten, or a script the reviewer sent back (its feedback goes with it)."""
    rev = _rev(sid)
    feedback = {e["number"]: e["feedback"] for e in _script_regen(sid) if e["what"] == "script"}
    return [
        WorkItem(JobKind.llm_script, ANTHROPIC, {"episode": e["number"], "rev": rev, "feedback": feedback.get(e["number"], "")}, episode_id=e["id"])
        for e in db.fetch_all("select id, number from episodes where series_id = %s and status = 'outlined' order by number", (sid,))
    ]


def continuity_items(sid, batch, rnd) -> list[WorkItem]:
    return [WorkItem(JobKind.llm_continuity, ANTHROPIC, {"rev": _rev(sid)})]


def story_check_items(sid, batch, rnd) -> list[WorkItem]:
    return [WorkItem(JobKind.llm_originality, ANTHROPIC, {"rev": _rev(sid)})]


def outfit_items(sid, batch, rnd) -> list[WorkItem]:
    """Which outfit each character wears in each scene. The request holds a fingerprint of the scripts, so it runs again only when a script changed."""
    return [WorkItem(JobKind.llm_outfit_assign, ANTHROPIC, {"digest": story_sections.scripts_digest(story.load_scripts(sid))})]


def character_state_items(sid, batch, rnd) -> list[WorkItem]:
    """The visible character states (config character_states; nothing when it is off). Runs again only when a script changed (fingerprint in the request)."""
    if not providers.setting("character_states"):
        return []
    return [WorkItem(JobKind.llm_character_state, ANTHROPIC, {"digest": story_sections.scripts_digest(story.load_scripts(sid))})]


# ------------------------------------------------------------------ look

def traits_items(sid, batch, rnd) -> list[WorkItem]:
    items = []
    for ref in db.fetch_all("select id from brief_refs where series_id = %s and kind = 'character' order by created_at", (sid,)):
        items.append(WorkItem(JobKind.llm_trait_sheet, ANTHROPIC, {"ref_id": str(ref["id"])}))
    speaking = common.speaking_codes(sid)
    for c in db.fetch_all("select id, code from characters where series_id = %s order by code", (sid,)):
        if c["code"] in speaking:
            items.append(WorkItem(JobKind.llm_voice_profile, ANTHROPIC, {"character_id": str(c["id"])}))
    return items


def masters_items(sid, batch, rnd) -> list[WorkItem]:
    """image_master per character without a master. A regeneration after a likeness failure is try 2
    (with the photo) or try 3 (without it)."""
    items = []
    for c in db.fetch_all(
        "select c.id, c.code from characters c where c.series_id = %s and not exists"
        " (select 1 from character_assets a where a.character_id = c.id and a.kind = 'master') order by c.code", (sid,)
    ):
        n = 1 + common.count_notes(sid, f"likeness_retry:{c['id']}")
        items.append(WorkItem(JobKind.image_master, img_vendor(), {"character_id": str(c["id"]), "try": n, "use_photo": n <= 2, **look_redo(sid, look_identity("master", c["id"]))}))
    return items


def emotion_group_items(sid, batch, rnd) -> list[WorkItem]:
    speaking = common.speaking_codes(sid)
    return [
        WorkItem(JobKind.llm_audio_tag, copy_vendor(), {"purpose": "emotion_groups", "character_id": str(c["id"])})
        for c in db.fetch_all("select id, code from characters where series_id = %s and emotion_groups is null order by code", (sid,))
        if c["code"] in speaking
    ]


def pack_items(sid, batch, rnd) -> list[WorkItem]:
    rev, retry = common.gate_revs(sid, 3), common.count_notes(sid, "pack_retry")
    items: list[WorkItem] = []
    skip = images.unsupported_pack_kinds()   # sheets the image backend cannot make are skipped, visibly (Gate 3 page)
    chars = db.fetch_all("select * from characters where series_id = %s order by code", (sid,))
    for c in chars:
        outfits = [w["code"] for w in db.fetch_all("select code from wardrobe_items where character_id = %s order by code", (c["id"],))]
        groups = sorted(set((c["emotion_groups"] or {}).values()))
        have = {(a["kind"], _tag_key(a["tags"])) for a in db.fetch_all("select kind, tags from character_assets where character_id = %s", (c["id"],))}
        for spec in look.pack_plan(c["is_lead"], outfits, groups):
            if spec["kind"] not in skip and (spec["kind"], _tag_key(spec["tags"])) not in have:
                items.append(WorkItem(JobKind.image_pack, img_vendor(), {"character_id": str(c["id"]), "kind": spec["kind"], "tags": spec["tags"], "try": retry, "rev": rev,
                                                                            **look_redo(sid, look_identity(spec["kind"], c["id"], spec["tags"]))}))
    if chars and "lineup" not in skip and not db.fetch_one("select 1 from character_assets where series_id = %s and kind = 'lineup'", (sid,)):
        items.append(WorkItem(JobKind.image_pack, img_vendor(), {"character_id": None, "kind": "lineup", "tags": {}, "try": retry, "rev": rev, **look_redo(sid, "lineup")}))
    for s in db.fetch_all("select id, code, time_of_day from sets where series_id = %s and plate_r2_key is null order by code, time_of_day", (sid,)):
        items.append(WorkItem(JobKind.image_set_plate, img_vendor(), {"set_id": str(s["id"]), "rev": rev, **look_redo(sid, f"plate:{s['id']}")}))
    for s in db.fetch_all("select distinct code from sets where series_id = %s and ambience_r2_key is null order by code", (sid,)):
        items.append(WorkItem(JobKind.sfx_ambience, ELEVEN, {"set_code": s["code"], "rev": rev}, estimated_cost=eleven.sfx_cost(30)))
    if db.fetch_one("select 1 from brand_briefs where series_id = %s and product_sheet is null limit 1", (sid,)):   # ad placement: describe the real product once
        items.append(WorkItem(JobKind.llm_product_sheet, ANTHROPIC, {"try": retry, "rev": rev}))
    speaking = common.speaking_codes(sid)
    for c in chars:
        if c["code"] in speaking and not db.fetch_one("select 1 from character_assets where character_id = %s and kind = 'voice_sample'", (c["id"],)):
            items.append(WorkItem(JobKind.voice_design, ELEVEN, {"character_id": str(c["id"]), "try": retry, "rev": rev}))
    return items


def _tag_key(tags: dict) -> str:
    return "|".join(f"{k}={tags[k]}" for k in sorted(tags))


# ------------------------------------------------------------------ build

def shot_list_items(sid, batch, rnd) -> list[WorkItem]:
    rev = common.gate_revs(sid, 2)
    return [
        WorkItem(JobKind.llm_shot_list, ANTHROPIC, {"episode": e["number"], "rev": rev, "try": common.count_notes(sid, f"shots_redo:{e['number']}"),
                                                    "errors": common.latest_note(sid, f"shots_errors:{e['number']}"), "standing": common.latest_note(sid, "standing_notes")}, episode_id=e["id"])
        for e in common.batch_episodes(sid, batch, ("scripted",))
    ]


def audio_tag_items(sid, batch, rnd) -> list[WorkItem]:
    items = []
    for e in common.batch_episodes(sid, batch):
        lines = db.fetch_all("select id, version from dialogue_lines where episode_id = %s and audio_tag is null and tts_text is null order by idx", (e["id"],))
        if lines:
            items.append(WorkItem(JobKind.llm_audio_tag, copy_vendor(), {"purpose": "line_tags", "episode": e["number"], "lines": _digest(f"{l['id']}:{l['version']}" for l in lines),
                                                                                  **({"note": note} if (note := common.latest_note(sid, f"voice_note:{e['number']}")) else {})}, episode_id=e["id"]))
    return items


def tts_items(sid, batch, rnd) -> list[WorkItem]:
    items = []
    price = get_config("price_book")["speech_per_1k_chars"]
    for e in common.batch_episodes(sid, batch):
        for l in db.fetch_all("select id, version, text, tts_text, character_id from dialogue_lines where episode_id = %s and audio_r2_key is null order by idx", (e["id"],)):
            items.append(WorkItem(JobKind.tts_line, ELEVEN, {"line_id": str(l["id"]), "version": l["version"]}, episode_id=e["id"], estimated_cost=len(l["tts_text"] or l["text"]) / 1000 * price))
    return items


def keyframe_cache_key(spec: dict) -> str:
    """character, outfit, emotion group, set, time of day, camera setup (guide 9.6)."""
    chars = ",".join(f"{c['code']}:{c['outfit_code']}" for c in spec.get("characters", []))
    brand = f"brand:{spec.get('placement_kind')}:{spec.get('idx')}" if spec.get("brand") else ""   # a brand shot never shares a keyframe with another shot
    from app.stages import states as states_stage

    parts = [brand, chars, str(spec.get("emotion_group", "")), spec.get("set_code", ""), spec.get("time_of_day", ""), spec.get("camera_setup_name", "")]
    if spec.get("states"):              # a character with an injury or wet clothes never shares a keyframe drawn without them
        parts.append(states_stage.codes(spec["states"]))
    return "|".join(parts)


def keyframe_items(sid, batch, rnd) -> list[WorkItem]:
    """image_keyframe per planned shot, after a cache lookup: a shot whose cache key already has a
    keyframe takes it without a job; one job per distinct key; repaired shots (attempts > 0) never use the cache."""
    shots = db.fetch_all(
        "select s.*, e.number episode_number from shots s join episodes e on e.id = s.episode_id"
        " where s.series_id = %s and e.batch = %s and s.status = 'planned' and s.tier <> 'INSERT' order by e.number, s.idx", (sid, batch),
    )
    done = {}
    for s in db.fetch_all("select spec, keyframe_r2_key from shots where series_id = %s and keyframe_r2_key is not null and attempts = 0", (sid,)):
        done.setdefault(keyframe_cache_key(s["spec"]), s["keyframe_r2_key"])
    items, queued_keys = [], set()
    for s in shots:
        key = keyframe_cache_key(s["spec"])
        if s["attempts"] == 0 and not _fb(s):   # a repaired shot or one sent back by feedback is always drawn again
            if key in done:
                db.execute("update shots set keyframe_r2_key = %s, status = 'keyframe_ready' where id = %s", (done[key], s["id"]))
                continue
            if key in queued_keys:
                continue  # the representative's job will link this shot when it finishes
            queued_keys.add(key)
        items.append(WorkItem(JobKind.image_keyframe, img_vendor(), {"shot_id": str(s["id"]), "attempt": s["attempts"], "cache_key": key, **_fb(s)}, episode_id=s["episode_id"], shot_id=s["id"]))
    return items


def shot_request_items(sid, batch, rnd) -> list[WorkItem]:
    return [
        WorkItem(JobKind.llm_shot_request, ANTHROPIC, {"shot_id": str(s["id"]), "attempts": s["attempts"], "model_key": shot_model_key(s), **_fb(s)},
                 episode_id=s["episode_id"], shot_id=s["id"])
        for s in _batch_shots(sid, batch, ("keyframe_ready", "chain_wait")) if s["tier"] != "INSERT"   # a chained shot's prompt is written before its start frame exists
    ]


_batch_shots = common.batch_shots


def _shot_quality(batch, s) -> str:
    """'draft' or 'final' for a shot's clip: the pilot is drafted only where the shot's model has a cheaper tier."""
    mt = method_tier(s["tier"], s["fallback_used"], s.get("line_count", 0))
    return providers.clip_quality(batch, s["spec"], MODEL_KEY_BY_TIER.get(mt))


def planned_video_cost(sid, batch) -> float:
    """The batch budget: every clip and lip-sync step, one attempt each (guide 7.5)."""
    total = 0.0
    for s in db.fetch_all(
        "select s.tier, s.fallback_used, s.spec, s.planned_duration, s.render_duration, cardinality(s.line_ids) line_count from shots s join episodes e on e.id = s.episode_id"
        " where s.series_id = %s and e.batch = %s", (sid, batch),
    ):
        if s["planned_duration"] is None:
            continue
        total += costs.shot_clip_cost(s["tier"], float(s["planned_duration"]), s["render_duration"], s["line_count"], s["fallback_used"], is_brand(s["spec"]), _shot_quality(batch, s))
        total += costs.shot_lipsync_cost(s["tier"], s["line_count"], s["render_duration"], s["fallback_used"])
    return round(total, 6)


def clip_items(sid, batch, rnd) -> list[WorkItem]:
    return [clip_item_for(sid, batch, s) for s in _batch_shots(sid, batch, ("keyframe_ready", "rendering"))]


def _priority(s) -> int:
    """Shots still to come in this shot's chain: the longest remaining chain is claimed first (0 for a shot in no chain)."""
    return int(((s.get("spec") or {}).get("chain") or {}).get("rest") or 0)


def clip_item_for(sid, batch, s) -> WorkItem:
    """The clip job of one shot (a row of common.batch_shots). Used by the clips step and by a chained shot's release, so both build the same request."""
    from app.media import requests as media_requests

    if s["tier"] == "INSERT":
        return WorkItem(JobKind.ffmpeg_insert, LOCAL, {"shot_id": str(s["id"]), "attempt": s["attempts"], **_fb(s)}, episode_id=s["episode_id"], shot_id=s["id"])
    prompt = _latest_prompt(s["id"], s["attempts"])
    audio_key = f"series/{sid}/episodes/{s['episode_number']:02d}/shots/{s['idx']}/shot_audio.mp3"
    if is_brand(s["spec"]) and s["tier"] in ("A", "B2"):
        return _brand_clip_item(sid, s, prompt, audio_key)
    mt = method_tier(s["tier"], s["fallback_used"], s["line_count"])
    model = MODEL_KEY_BY_TIER[mt]
    quality = providers.clip_quality(batch, s["spec"], model)
    vendor = providers.video_vendor(model)
    shot = {"id": str(s["id"]), "keyframe_r2_key": s["keyframe_r2_key"], "render_duration": s["render_duration"], "attempts": s["attempts"], "line_count": s["line_count"]}
    req = media_requests.video_request(mt, shot, prompt["prompt"], prompt["camera_fixed"], audio_key, vendor=vendor, quality=quality)
    cost = costs.shot_clip_cost(s["tier"], float(s["planned_duration"]), s["render_duration"], s["line_count"], s["fallback_used"], is_brand(s["spec"]), quality)
    return WorkItem(JobKind.video_clip, _clip_vendor(req["vendor"]), _clip_payload(s, mt, req, audio_key), endpoint=req["endpoint"], episode_id=s["episode_id"], shot_id=s["id"],
                    budget_class="video", estimated_cost=cost, priority=_priority(s))


def _brand_clip_item(sid, s, prompt: dict, audio_key: str) -> WorkItem:
    """A brand shot goes to Seedance 2.0 reference-to-video with its keyframe and the REAL product photos and logo. The final prompt is assembled by code
    from fixed templates and the one validated action sentence (app/stages/brand.py)."""
    from app import placement
    from app.media import requests as media_requests
    from app.stages import brand

    kind = s["spec"]["placement_kind"]
    rows = placement.reference_assets(sid, kind)
    products = [r["r2_key"] for r in rows if r["kind"] != "logo"]
    logo = next((r["r2_key"] for r in rows if r["kind"] == "logo"), None)
    keys = [s["keyframe_r2_key"], *products, *([logo] if logo else [])]
    tag = brand.tags(1, len(products), bool(logo))
    line = " ".join(f'"{l["text"]}"' for l in db.fetch_all("select text from dialogue_lines where id = any(%s) order by idx", (s["line_ids"],))) if s["line_ids"] else None
    minimum = float((placement.brief(sid) or {}).get("min_exposure_seconds") or 3)
    text = brand.compose_video_prompt(prompt["prompt"], kind, tag, int(minimum), s["attempts"], bool(s["line_count"]), line)
    req = media_requests.brand_video_request(keys, text, s["render_duration"], audio=(s["tier"] == "A"), vendor=providers.video_vendor("seedance_2_0_ref"))
    cost = costs.shot_clip_cost(s["tier"], float(s["planned_duration"]), s["render_duration"], s["line_count"], s["fallback_used"], True)
    return WorkItem(JobKind.video_clip, _clip_vendor(req["vendor"]), _clip_payload(s, s["tier"], req, audio_key, brand=kind),
                    endpoint=req["endpoint"], episode_id=s["episode_id"], shot_id=s["id"], budget_class="video", estimated_cost=cost)


def _clip_vendor(vendor: str) -> Vendor:
    return {"higgsfield": HIGGSFIELD, "vosu": VOSU, "fal": FAL}[vendor]


def _clip_payload(s, tier: str, req: dict, audio_key: str, brand: str | None = None) -> dict:
    """The job request of a clip. model_key, vendor, quality and the seconds let the handler price the clip after a failover; `failover` is the same clip as a fal request."""
    payload = {"tier": tier, "shot_id": str(s["id"]), "attempt": s["attempts"], "endpoint": req["endpoint"], "arguments": req["arguments"], "shot_audio_key": audio_key,
               "model_key": req["model_key"], "vendor": req["vendor"], "quality": req["quality"], "seconds": s["render_duration"], "audio": s["line_count"] == 0 or bool(brand and s["tier"] == "A"),
               "failover": req["failover"], **_fb(s)}
    if brand:
        payload["brand"] = brand
    return payload


def _latest_prompt(shot_id, attempts) -> dict:
    row = db.fetch_one(
        "select result from jobs where kind = 'llm_shot_request' and shot_id = %s and status = 'succeeded' order by finished_at desc limit 1", (shot_id,)
    )
    result = (row or {}).get("result") or {}
    return {"prompt": result.get("prompt", ""), "camera_fixed": bool(result.get("camera_fixed", False))}


def lipsync_items(sid, batch, rnd) -> list[WorkItem]:
    return [item for s in _batch_shots(sid, batch, ("rendered", "syncing")) if (item := lipsync_item_for(sid, s)) is not None]


def lipsync_item_for(sid, s) -> WorkItem | None:
    """The lip-sync job of one shot (a row of common.batch_shots), or None when the shot is not lip-synced. Shared by the lipsync step and by a clip that starts
    its own lip-sync as soon as it arrives (config pipeline_lipsync, and always inside a chain)."""
    from app.media import requests as media_requests

    if not needs_lipsync(s["tier"], s["line_count"], s["fallback_used"]):
        return None
    audio_key = f"series/{sid}/episodes/{s['episode_number']:02d}/shots/{s['idx']}/shot_audio.mp3"
    kling_failed = db.fetch_one("select count(*) n from jobs where kind = 'lipsync' and shot_id = %s and endpoint = %s and status = 'failed'", (s["id"], falmedia.KLING_LIPSYNC))["n"]
    engine = lipsync_engine(s["sync_attempts"], kling_failed, str(get_config("lipsync_fallback")))
    req = media_requests.lipsync_request(s["raw_clip_r2_key"], audio_key, engine, seed_from=f"{s['id']}{s['sync_attempts']}")
    cost = costs.shot_lipsync_cost(s["tier"], s["line_count"], s["render_duration"], s["fallback_used"], engine)
    return WorkItem(JobKind.lipsync, FAL, {"shot_id": str(s["id"]), "sync_attempt": s["sync_attempts"], "endpoint": req["endpoint"], "arguments": req["arguments"], **_fb(s)},
                    endpoint=req["endpoint"], episode_id=s["episode_id"], shot_id=s["id"], budget_class="video", estimated_cost=cost, priority=_priority(s))


def sound_items(sid, batch, rnd) -> list[WorkItem]:
    items = []
    for e in common.batch_episodes(sid, batch):
        if e["music_r2_key"] is None:
            ms = int((float(e["runtime_seconds"] or 80)) * 1000)
            items.append(WorkItem(JobKind.music_episode, ELEVEN, {"episode": e["number"], "length_ms": ms, "note": common.latest_note(sid, f"music_note:{e['number']}")},
                                  episode_id=e["id"], estimated_cost=eleven.music_cost(ms)))
    return items


def compile_items(sid, batch, rnd) -> list[WorkItem]:
    items = []
    for e in common.batch_episodes(sid, batch, ("rendered",)):
        bad = db.fetch_one("select 1 from shots where episode_id = %s and status not in ('ready','qa_passed') limit 1", (e["id"],))
        if not bad:
            items.append(WorkItem(JobKind.ffmpeg_compile, LOCAL, {"episode": e["number"], "cut": e["cut_version"] + 1}, episode_id=e["id"]))
    return items


def qa_items(sid, batch, rnd) -> list[WorkItem]:
    qa_round = "qa1" if batch == "pilot" else "qa2"
    items = []
    for e in common.batch_episodes(sid, batch, ("compiled",)):
        for s in db.fetch_all("select id, attempts, sync_attempts from shots where episode_id = %s and status = 'ready' order by idx", (e["id"],)):
            items.append(WorkItem(JobKind.qa_shot, LOCAL, {"shot_id": str(s["id"]), "attempts": s["attempts"], "sync": s["sync_attempts"], "cut": e["cut_version"], "round": qa_round},
                                  episode_id=e["id"], shot_id=s["id"]))
        items.append(WorkItem(JobKind.qa_episode, LOCAL, {"episode": e["number"], "cut": e["cut_version"], "round": qa_round}, episode_id=e["id"]))
        if db.fetch_one("select 1 from placements where series_id = %s and episode_number = %s limit 1", (sid, e["number"])):
            items.append(WorkItem(JobKind.qa_brand, ANTHROPIC, {"episode": e["number"], "cut": e["cut_version"], "round": qa_round}, episode_id=e["id"]))
    return items


def learn_items(sid, batch, rnd) -> list[WorkItem]:
    return [
        WorkItem(JobKind.llm_rule, ANTHROPIC, {"shot_id": str(r["shot_id"]), "check": r["check_name"], "round": rnd}, shot_id=r["shot_id"])
        for r in db.fetch_all(
            "select distinct q.shot_id, q.check_name from qa_results q join shots s on s.id = q.shot_id join episodes e on e.id = s.episode_id"
            " where q.series_id = %s and e.batch = %s and q.passed = false and q.check_name in ('vision','lipsync') and q.category is distinct from 'unscored'", (sid, batch),
        )
    ]


def delivery_items(sid, batch, rnd) -> list[WorkItem]:
    items = [WorkItem(JobKind.ffmpeg_master, LOCAL, {"rev": common.gate_revs(sid, 5)})]
    items += [WorkItem(JobKind.llm_marketing, copy_vendor(), {"episode": e["number"]}, episode_id=e["id"]) for e in db.fetch_all("select id, number from episodes where series_id = %s order by number", (sid,))]
    return items
