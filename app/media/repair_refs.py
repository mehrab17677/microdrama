"""New references instead of re-rolls, and the reference bank (config repair_refs). Idea from StateWeaver (CC BY-NC 4.0: the idea only).

QA-agnostic: it reads what the QA step wrote to qa_results (check, category, passed, and detail.attempts; optional detail.change / detail.preserve lists,
and detail.artefacts) and the final shot status. A replacement QA workflow only has to keep writing those, or call `new_reference_plan` itself.

- A shot that fails with the same category as on its previous attempt is not just re-rolled: its next attempt gets a NEW keyframe, drawn from the failed frame
  ("keep what works") plus what to change, so the clip starts from different pixels.
- That new still is kept as a bank candidate (character_assets kind 'repair_ref'). When the shot ends accepted it is approved and later shots of the same
  character and outfit use it as an extra reference (best pass rate first); when it fails again it is never reused. repair_log records every attempt.
"""
from __future__ import annotations

import uuid

from psycopg.types.json import Jsonb

from app import db
from app.media.providers import setting


def enabled() -> bool:
    try:
        return bool(setting("repair_refs"))
    except Exception:  # noqa: BLE001 - no database (pure unit tests of the repair table): off
        return False


def _rows(shot_id, attempt: int) -> list[dict]:
    return db.fetch_all("select check_name, category, passed, detail from qa_results where shot_id = %s and qa_round in ('qa1','qa2')"
                        " and (detail ->> 'attempts')::int = %s and passed = false and category is distinct from 'unscored'", (shot_id, attempt))


def repeated_category(shot: dict) -> str | None:
    """The failure category of the newest attempt when the attempt before it failed with the same category, else None."""
    if shot["attempts"] < 1:
        return None
    now = {r["category"] for r in _rows(shot["id"], shot["attempts"]) if r["category"]}
    before = {r["category"] for r in _rows(shot["id"], shot["attempts"] - 1) if r["category"]}
    same = sorted(now & before)
    return same[0] if same else None


def guidance(shot_id, attempt: int) -> dict:
    """What to change and what to keep, from the failed checks of that attempt (whatever the QA wrote)."""
    change, keep = [], []
    for r in _rows(shot_id, attempt):
        d = r["detail"] or {}
        change += [str(x) for x in d.get("change") or []] or [f"fix: {a}" for a in d.get("artefacts") or []]
        keep += [str(x) for x in d.get("preserve") or []]
        if r["category"] and not d.get("change"):
            change.append(f"the {r['category']} was judged wrong")
    clean = lambda xs: list(dict.fromkeys(x.strip()[:200] for x in xs if x and x.strip()))[:6]
    return {"change": clean(change), "preserve": clean(keep)}


def new_reference_plan(shot: dict, category: str) -> dict | None:
    """The spec update that makes the next keyframe a new reference (None when the shot used up repair_ref_max_per_shot). Logged in repair_log."""
    used = db.fetch_one("select count(*) n from repair_log where shot_id = %s", (shot["id"],))["n"]
    if used >= int(setting("repair_ref_max_per_shot")):
        return None
    rid = str(uuid.uuid4())
    g = guidance(shot["id"], shot["attempts"])
    db.execute("insert into repair_log (id, series_id, shot_id, attempt, category, guidance, prev_frame_key) values (%s,%s,%s,%s,%s,%s,%s)",
               (rid, shot["series_id"], shot["id"], shot["attempts"] + 1, category, Jsonb(g), shot.get("keyframe_r2_key")))
    return {"repair_ref": {"id": rid, "category": category, **g, "prev_frame_key": shot.get("keyframe_r2_key")}}


def bank_for(sid, character_code: str, outfit_code: str, limit: int | None = None) -> list[dict]:
    """Approved bank stills of this character in this outfit, best pass rate first."""
    limit = int(setting("repair_bank_max_refs")) if limit is None else limit
    if limit <= 0:
        return []
    return db.fetch_all("select a.id, a.r2_key_clean from character_assets a join characters c on c.id = a.character_id where a.series_id = %s and c.code = %s"
                        " and a.kind = 'repair_ref' and a.approved and a.tags ->> 'outfit' = %s order by (a.passes + 1)::float / (a.uses + 2) desc, a.created_at desc limit %s",
                        (sid, character_code, outfit_code, limit))


def record_still(sid, shot: dict, key: str, bank_ids: list) -> None:
    """After a new-reference keyframe was drawn: keep it as a bank candidate (not approved yet) and note which bank stills were used."""
    rr = (shot.get("spec") or {}).get("repair_ref")
    chars = (shot.get("spec") or {}).get("characters") or []
    if bank_ids:
        db.execute("update character_assets set uses = uses + 1 where id = any(%s)", (list(bank_ids),))
    if not rr or not chars:
        return
    char = db.fetch_one("select id from characters where series_id = %s and code = %s", (sid, chars[0]["code"]))
    if char is None:
        return
    asset = db.fetch_one("insert into character_assets (series_id, character_id, kind, tags, r2_key_clean, approved) values (%s,%s,'repair_ref',%s,%s,false) returning id",
                         (sid, char["id"], Jsonb({"outfit": chars[0].get("outfit_code"), "category": rr.get("category"), "shot_id": str(shot["id"]), "repair_id": rr["id"]}), key))
    db.execute("update repair_log set ref_asset_id = %s, bank_ids = %s where id = %s", (asset["id"], list(bank_ids), rr["id"]))


def settle_outcomes(sid, batch) -> dict:
    """After the batch's QA loop: a pending repair whose shot ended accepted (qa_passed) approves its still and credits the bank stills it used; one whose shot
    still fails is closed as failed (its still is never used). Returns the counts."""
    done = {"passed": 0, "failed": 0}
    rows = db.fetch_all("select l.id, l.ref_asset_id, l.bank_ids, s.status from repair_log l join shots s on s.id = l.shot_id join episodes e on e.id = s.episode_id"
                        " where l.series_id = %s and e.batch = %s and l.outcome = 'pending'", (sid, batch))
    with db.transaction() as conn:
        for r in rows:
            if r["status"] in ("qa_passed",):
                conn.execute("update repair_log set outcome = 'passed' where id = %s", (r["id"],))
                if r["ref_asset_id"]:
                    conn.execute("update character_assets set approved = true, passes = passes + 1 where id = %s", (r["ref_asset_id"],))
                if r["bank_ids"]:
                    conn.execute("update character_assets set passes = passes + 1 where id = any(%s)", (list(r["bank_ids"]),))
                done["passed"] += 1
            elif r["status"] in ("qa_failed", "needs_human"):
                conn.execute("update repair_log set outcome = 'failed' where id = %s", (r["id"],))
                done["failed"] += 1
    return done


def retire_weak(min_uses: int = 3, max_pass_rate: float = 0.34) -> int:
    """Bank stills used often that rarely led to a pass stop being used."""
    return db.execute("update character_assets set approved = false where kind = 'repair_ref' and approved and uses >= %s and passes::float / uses < %s", (min_uses, max_pass_rate))
