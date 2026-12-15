"""Productions: start one (guide 12.4), view it, decide gates (12.5). The web process only reads and
writes Postgres; it never runs the graph."""
from __future__ import annotations

import json
import uuid

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from app import db, decisions, intake, library
from app.models.enums import STORY_SECTIONS, parse_gate
from app.models.story import EpisodeScript
from app.web.deps import get_current_user, require_decider
from app.web.templating import templates

router = APIRouter()

STAGES = ["gate0", "gate1", "story", "gate2_summary", "gate2_cast", "gate2_script", "visual", "gate3", "build", "qa", "gate4", "gate5", "delivery", "done"]


def _read(files: list[UploadFile]) -> list[tuple[str, bytes]]:
    return [(f.filename, f.file.read()) for f in files if f.filename]


@router.get("/productions/new", response_class=HTMLResponse)
def new_production(request: Request, category: str = "", user: dict = Depends(get_current_user)):
    return templates.TemplateResponse(request, "production_new.html", {
        "user": user, "category": category if category in ("standard", "ad_placement") else "", "genres": library.ready_genres(),
        "errors": [], "alert_text": intake.NOT_LISTED_ALERT, "placement_types": intake.PLACEMENT_TYPES, "asset_kinds": intake.BRAND_ASSET_KINDS,
    })


@router.post("/productions")
def create_production(
    request: Request,
    category: str = Form(""),
    genre_id: str = Form(""),
    custom_genre: str = Form(""),
    story_text: str = Form(""),
    keywords: str = Form(""),
    language: str = Form(""),
    aesthetic_note: str = Form(""),
    char_roles: list[str] = Form(default=[]),
    char_files: list[UploadFile] = File(default=[]),
    leads: str = Form(""),
    male_photo: UploadFile | None = File(None),
    female_photo: UploadFile | None = File(None),
    aesthetic_files: list[UploadFile] = File(default=[]),
    brand_name: str = Form(""),
    product: str = Form(""),
    placement_types: list[str] = Form(default=[]),
    frequency_note: str = Form(""),
    exclusions: str = Form(""),
    spoken_wording: str = Form(""),
    brand_color: str = Form("#FFFFFF"),
    product_description: str = Form(""),
    product_physical: str = Form(""),
    label_texts: str = Form(""),
    forbidden_claims: str = Form(""),
    min_exposure_seconds: float = Form(3.0),
    brand_views: list[str] = Form(default=[]),
    brand_kinds: list[str] = Form(default=[]),
    brand_labels: list[str] = Form(default=[]),
    brand_files: list[UploadFile] = File(default=[]),
    user: dict = Depends(get_current_user),
):
    chars = [f for f in char_files if f.filename]
    char_refs = [(char_roles[i] if i < len(char_roles) else "", f.file.read()) for i, f in enumerate(chars)]
    two_leads = leads == "2"       # the page's two photo boxes; the older char_files + char_roles way still works through the API
    if two_leads:
        for role, upload in (("male lead", male_photo), ("female lead", female_photo)):
            if upload is not None and upload.filename:
                char_refs.append((role, upload.file.read()))
    form = intake.IntakeForm(
        category=category, genre_id=genre_id or None, custom_genre=custom_genre, story_text=story_text, keywords=intake.parse_keywords(keywords),
        language=language, aesthetic_note=aesthetic_note,
        char_refs=char_refs, two_leads=two_leads,
        aesthetic_refs=[data for _, data in _read(aesthetic_files)],
        brand_name=brand_name, product=product, placement_types=placement_types, frequency_note=frequency_note,
        exclusions=intake.parse_keywords(exclusions), spoken_wording=spoken_wording, brand_color=brand_color, product_description=product_description,
        product_physical=product_physical, label_texts=[t for t in label_texts.splitlines() if t.strip()], forbidden_claims=intake.parse_keywords(forbidden_claims),
        min_exposure_seconds=min_exposure_seconds,
        brand_assets=[((brand_kinds[i] if i < len(brand_kinds) else "product"), (brand_labels[i] if i < len(brand_labels) else ""), name, data,
                       (brand_views[i] if i < len(brand_views) and brand_views[i] else "front"))
                      for i, (name, data) in enumerate(_read(brand_files))],
    )
    problems = intake.validate(form)
    if problems:
        if "application/json" in request.headers.get("accept", ""):
            return JSONResponse({"errors": [str(p) for p in problems], "fields": intake.fields_of(problems)}, status_code=400)
        return templates.TemplateResponse(request, "production_new.html", {
            "user": user, "category": category if category in ("standard", "ad_placement") else "", "genres": library.ready_genres(), "errors": problems,
            "alert_text": intake.NOT_LISTED_ALERT, "placement_types": intake.PLACEMENT_TYPES, "asset_kinds": intake.BRAND_ASSET_KINDS,
        }, status_code=400)
    series_id = intake.create_production(user["id"], form)
    return RedirectResponse(f"/productions/{series_id}", status_code=303)


@router.get("/productions/{series_id}", response_class=HTMLResponse)
def production_page(request: Request, series_id: uuid.UUID, user: dict = Depends(get_current_user)):
    from app import overview

    s = db.fetch_one("select s.*, u.display_name owner_name from series s join users u on u.id = s.owner_id where s.id = %s", (series_id,))
    if s is None:
        raise HTTPException(404, "Production not found.")
    can_decide = user["role"] == "admin" or s["owner_id"] == user["id"]
    return templates.TemplateResponse(request, "production.html", {
        "user": user, "s": s, "can_decide": can_decide, "tracker": overview.tracker(s), "progress": overview.progress(s), "episodes": overview.episode_grid(series_id), "spend": overview.spend(series_id),
        "activity": overview.activity(series_id),
        "ambiguous": db.fetch_all("select id, kind, vendor, endpoint, error, submitted_at, locked_at, created_at from jobs where series_id = %s and status = 'ambiguous' order by created_at", (series_id,)),
        "gate": (parse_gate(s["current_stage"]) or (None, None))[0] if s["status"] == "waiting_gate" else None,
        "gate_section": (parse_gate(s["current_stage"]) or (None, None))[1] if s["status"] == "waiting_gate" else None,
    })


SECTION_LABELS = {"summary": "2a Series summary", "cast": "2b Characters, sets, wardrobe", "script": "2c Beat sheet and scripts"}
STATE_LABELS = {"done": "approved", "open": "waiting for you", "working": "being written", "pending": "not yet"}


def _story_tabs(s: dict, open_section: str | None) -> list[dict]:
    approved = {r["section"] for r in db.fetch_all("select section from gate_decisions where series_id = %s and gate = 2 and decision = 'approve' and section is not null", (s["id"],))}
    first_left = next((k for k in STORY_SECTIONS if k not in approved), None)
    out = []
    for key in STORY_SECTIONS:
        state = "done" if key in approved else "open" if key == open_section else "working" if (open_section is None and key == first_left and s["status"] in ("running", "waiting_jobs")) else "pending"
        out.append({"key": key, "label": SECTION_LABELS[key], "state": state, "state_label": STATE_LABELS[state]})
    return out


@router.get("/productions/{series_id}/review/story", response_class=HTMLResponse)
@router.get("/productions/{series_id}/review/story/{section}", response_class=HTMLResponse)
def review_story(request: Request, series_id: uuid.UUID, section: str = "", user: dict = Depends(get_current_user)):
    """Gate 2 review, one page per section: the series summary (2a), characters, sets and wardrobe (2b), beat sheet and scripts (2c)."""
    from app.config import get_config
    from app.graphs import common
    from app.stages import story, story_sections
    from app import story_edit

    s = db.fetch_one("select s.*, u.display_name owner_name from series s join users u on u.id = s.owner_id where s.id = %s", (series_id,))
    if s is None:
        raise HTTPException(404, "Production not found.")
    parsed = parse_gate(s["current_stage"]) if s["status"] == "waiting_gate" else None
    open_section = parsed[1] if parsed and parsed[0] == 2 else None
    section = section or open_section or "script"            # no section in the address: the open one, else the last
    if section not in STORY_SECTIONS:
        raise HTTPException(404, "Unknown story section.")
    can_decide = user["role"] == "admin" or s["owner_id"] == user["id"]
    tabs = _story_tabs(s, open_section)
    state = next(t["state"] for t in tabs if t["key"] == section)
    ctx = {"user": user, "s": s, "section": section, "open_section": open_section, "can_decide": can_decide, "tabs": tabs, "state": state,
           "editable": open_section == section and can_decide, "working": state == "working", "saved": bool(request.query_params.get("saved")),
           "runtime": common.runtime_range(s)}
    if section == "summary":
        ctx.update(summary=story_sections.current_summary(series_id), episode_range=get_config("episode_count_range"), runtime_bounds=story_edit.runtime_bounds())
        return templates.TemplateResponse(request, "review_story_summary.html", ctx)
    if section == "cast":
        ctx.update(cast=story_sections.cast_snapshot(series_id), times_of_day=story.TIMES_OF_DAY)
        return templates.TemplateResponse(request, "review_story_cast.html", ctx)
    from app.stages import states as states_stage

    view = story.bible_view(series_id)
    chars = [{"code": c.code, "name": c.name, "speaks": c.speaks} for c in (view.characters if view else [])]
    sets = [{"code": x.code, "name": x.name} for x in (view.sets if view else [])]
    lo, hi = ctx["runtime"]
    episodes = []
    for e in db.fetch_all("select number, batch, beat, script, beat_edited, script_edited from episodes where series_id = %s order by number", (series_id,)):
        est = story.estimate_runtime(EpisodeScript.model_validate(e["script"])) if e["script"] else None
        episodes.append({**e, "estimate": est, "in_range": est is None or lo <= est <= hi})
    wardrobe = db.fetch_all(
        "select c.code character_code, c.name, w.code, w.description, w.scenes from wardrobe_items w join characters c on c.id = w.character_id"
        " where w.series_id = %s order by c.code, w.code", (series_id,))
    ctx.update(
        episodes=episodes, wardrobe=wardrobe, names={c["code"]: c["name"] for c in chars}, set_names={x["code"]: x["name"] for x in sets},
        data={"episodes": [{"number": e["number"], "beat": e["beat"], "script": e["script"]} for e in episodes], "chars": chars, "sets": sets},
        originality=db.fetch_one("select passed, detail from qa_results where series_id = %s and check_name = 'originality' order by created_at desc limit 1", (series_id,)),
        placements=db.fetch_all("select episode_number, kind, description from placements where series_id = %s order by episode_number", (series_id,)),
        states=states_stage.all_states(series_id))
    return templates.TemplateResponse(request, "review_story_script.html", ctx)


def _media(series_id, key: str | None) -> str | None:
    prefix = f"series/{series_id}/"
    return f"/media/{series_id}/{key[len(prefix):]}" if key and key.startswith(prefix) else None


def _brand_pack(series_id) -> dict | None:
    """Gate 3: the brand's real assets and the product sheet written from them, for the owner to check."""
    from app import placement
    from app.stages import brand

    b = placement.brief(series_id)
    if b is None:
        return None
    sheet = brand.get_sheet(series_id)
    return {"brief": b, "sheet": sheet, "assets": [{"label": a["label"], "kind": a["kind"], "view": a["view"], "url": _media(series_id, a["r2_key"])}
                                                    for a in db.fetch_all("select * from brand_assets where series_id = %s order by kind, created_at", (series_id,))]}


def _image_choices() -> list[dict]:
    """The models offered when redoing pictures at the Look gate: the default one first, then Nano Banana Pro."""
    from app.config import get_config
    from app.vendors import images

    default = images.model_for("pack")
    notes = {"gpt_image_flare": "Fast and inexpensive; follows a written correction well.",
             "nano_banana_pro": "Slower and about seven times the price; the strongest at keeping a face and reading a product label."}
    keys = [default] + [k for k in images.IMAGE_MODELS if k != default]
    out = []
    for i, k in enumerate(keys):
        price = images.fal_image_cost(k, edit=True, quality=get_config("image_quality"), resolution=get_config("nano_banana_resolution"))
        out.append({"value": "" if i == 0 else k, "label": images.IMAGE_MODELS[k]["label"] + (" (default)" if i == 0 else ""), "price": price, "note": notes.get(k, "")})
    return out


@router.get("/productions/{series_id}/review/look", response_class=HTMLResponse)
def review_look(request: Request, series_id: uuid.UUID, user: dict = Depends(get_current_user)):
    """Gate 3 review: each character's pack beside the reference photo, set plates, and a voice sample per speaking character."""
    from app.stages import look as look_stage
    from app.vendors import images

    s = db.fetch_one("select s.*, u.display_name owner_name from series s join users u on u.id = s.owner_id where s.id = %s", (series_id,))
    if s is None:
        raise HTTPException(404, "Production not found.")
    refs = look_stage.character_refs(series_id)
    scores = {r["detail"]["character_id"]: r for r in db.fetch_all("select score, passed, detail from qa_results where series_id = %s and check_name = 'likeness'", (series_id,))}
    characters, voices = [], {}
    for c in db.fetch_all("select * from characters where series_id = %s order by code", (series_id,)):
        assets = db.fetch_all("select id, kind, tags, r2_key_review, r2_key_clean, version from character_assets where character_id = %s order by kind, created_at", (c["id"],))
        master = next((a for a in assets if a["kind"] == "master"), None)
        voice = next((a for a in assets if a["kind"] == "voice_sample"), None)
        if voice:
            voices[c["code"]] = voice["tags"].get("voice_id")
        ref = refs.get(c["id"])
        score = scores.get(str(c["id"]))
        characters.append({
            "c": c, "ref_url": ref and _media(series_id, ref["r2_key"]), "ref_role": ref and ref["role_label"], "master": master and {**master, "url": _media(series_id, master["r2_key_review"])},
            "packs": [{**a, "url": _media(series_id, a["r2_key_review"])} for a in assets if a["kind"] not in ("master", "voice_sample")],
            "voice": voice and {**voice, "url": _media(series_id, voice["r2_key_clean"])},
            "score": score and float(score["score"]), "too_similar": score and not score["passed"],
        })
    lineup = db.fetch_one("select id, r2_key_review from character_assets where series_id = %s and kind = 'lineup' limit 1", (series_id,))
    sets = [{**r, "plate_url": _media(series_id, r["plate_r2_key"]), "ambience_url": _media(series_id, r["ambience_r2_key"])} for r in db.fetch_all("select * from sets where series_id = %s order by code, time_of_day", (series_id,))]
    can_decide = user["role"] == "admin" or s["owner_id"] == user["id"]
    return templates.TemplateResponse(request, "review_look.html", {
        "user": user, "s": s, "characters": characters, "lineup": lineup and {**lineup, "url": _media(series_id, lineup["r2_key_review"])}, "sets": sets,
        "models": _image_choices(), "brand": _brand_pack(series_id), "skipped_kinds": sorted(images.unsupported_pack_kinds()), "voices_json": json.dumps(voices), "at_gate": s["status"] == "waiting_gate" and s["current_stage"] == "gate3", "can_decide": can_decide,
    })


def _fail(exc: decisions.DecisionError):
    raise HTTPException(exc.status, exc.detail)


@router.post("/productions/{series_id}/gate/{n}")
def decide_gate(
    n: int,
    ctx: dict = Depends(require_decider),
    decision: str = Form("approve"),
    notes: str = Form(""),
    target: str = Form(""),
    voices: str = Form(""),
    story_text: str = Form(""),
    redo: list[str] = Form(default=[]),
    image_model: str = Form(""),
    section: str = Form(""),
    regen: str = Form(""),
):
    target = target or ",".join(redo)          # the review page sends one checkbox per asset to redo
    try:
        voice_map = json.loads(voices) if voices.strip() else {}
        if not isinstance(voice_map, dict):
            raise ValueError
    except ValueError:
        raise HTTPException(400, "voices must be a JSON object of character code to voice id.") from None
    try:
        regen_map = json.loads(regen) if regen.strip() else {}
        if not isinstance(regen_map, dict):
            raise ValueError
    except ValueError:
        raise HTTPException(400, "regen must be a JSON object.") from None
    try:
        with db.transaction() as conn:
            decisions.decide_gate(conn, ctx["series"]["id"], ctx["user"]["id"], n, decision, notes, target, voice_map, story_text, image_model, section, regen_map)
    except decisions.DecisionError as exc:
        _fail(exc)
    return RedirectResponse(f"/productions/{ctx['series']['id']}", status_code=303)


@router.post("/productions/{series_id}/retry")
def retry_production(ctx: dict = Depends(require_decider)):
    """Retry a failed production from the step that failed (owner or admin). The runner enters the graph at that step."""
    from app import retry

    try:
        with db.transaction() as conn:
            retry.request_retry(conn, ctx["series"]["id"], ctx["user"]["id"])
    except retry.RetryError as exc:
        raise HTTPException(exc.status, exc.detail) from exc
    return RedirectResponse(f"/productions/{ctx['series']['id']}", status_code=303)


@router.post("/productions/{series_id}/jobs/{job_id}/resolve")
def resolve_ambiguous_job(job_id: uuid.UUID, ctx: dict = Depends(require_decider), action: str = Form("")):
    """A paid submission whose outcome is unknown (status ambiguous): resend it, accepting a possible double charge, or mark it failed. Admin only."""
    from app.jobs import ledger

    if ctx["user"]["role"] != "admin":
        raise HTTPException(403, "Only the admin can resolve a paid submission whose outcome is unknown.")
    job = db.fetch_one("select series_id from jobs where id = %s", (job_id,))
    if job is None or job["series_id"] != ctx["series"]["id"]:
        raise HTTPException(404, "Job not found.")
    if action not in ("resubmit", "fail"):
        raise HTTPException(400, "Choose resubmit or fail.")
    if not ledger.resolve_ambiguous(job_id, action, ctx["user"]["id"]):
        raise HTTPException(409, "This job is no longer waiting for a decision.")
    return RedirectResponse(f"/productions/{ctx['series']['id']}#ambiguous", status_code=303)


@router.post("/productions/{series_id}/pilot")
def decide_pilot(ctx: dict = Depends(require_decider), decision: str = Form(""), notes: str = Form(""), category: str = Form("")):
    try:
        with db.transaction() as conn:
            decisions.decide_pilot(conn, ctx["series"]["id"], ctx["user"]["id"], decision, notes, category)
    except decisions.DecisionError as exc:
        _fail(exc)
    return RedirectResponse(f"/productions/{ctx['series']['id']}", status_code=303)
