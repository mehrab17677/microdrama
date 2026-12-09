"""Deciding a gate (guide 12.5) and the pilot (decide_pilot). Every deciding route runs one of these."""
from __future__ import annotations

import json

import psycopg
from psycopg.types.json import Jsonb

from app import audit
from app.graphs import common
from app.models.enums import STORY_SECTIONS, parse_gate, story_stage

DISCARD_CATEGORIES = ("story", "look", "voice", "quality", "cost")
REJECT_TARGETS = ("bible", "beats", "scripts")


class DecisionError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status, self.detail = status, detail


def _commit(conn, series_id, user_id, gate: int, decision: str, notes: str | None, payload: dict, audit_detail: dict | None = None, section: str | None = None) -> None:
    """The transaction from guide 12.5. The caller has already locked the series row and checked the gate."""
    rnd = conn.execute("select coalesce(max(round), 0) + 1 r from gate_decisions where series_id = %s and gate = %s and coalesce(section, '') = %s",
                       (series_id, gate, section or "")).fetchone()["r"]
    try:
        with conn.transaction():  # a savepoint, so a duplicate decision can be reported as 409
            conn.execute("insert into gate_decisions (series_id, gate, section, round, decision, notes, decided_by) values (%s, %s, %s, %s, %s, %s, %s)",
                         (series_id, gate, section, rnd, decision, notes or None, user_id))
    except psycopg.errors.UniqueViolation:
        raise DecisionError(409, "This gate was already decided.") from None
    conn.execute("update series set status = 'running', updated_at = now() where id = %s", (series_id,))
    row = conn.execute("select thread_id from series where id = %s", (series_id,)).fetchone()
    conn.execute(
        "insert into graph_commands (series_id, graph, thread_id, kind, payload, created_at) values (%s, 'production', %s, 'resume', %s, clock_timestamp())",
        (series_id, row["thread_id"], Jsonb(payload)),
    )
    audit.log(conn, user_id, "gate.decide", series_id, {"gate": gate, **({"section": section} if section else {}), "decision": decision, **(audit_detail or {})})


def _lock_gate(conn, series_id, gate: int, section: str | None = None) -> dict:
    """Lock the series row and check that this gate (and, for the story review, this section) is the open one."""
    s = conn.execute("select * from series where id = %s for update", (series_id,)).fetchone()
    if s is None:
        raise DecisionError(404, "Production not found.")
    expected = story_stage(section) if section else f"gate{gate}"
    if s["status"] != "waiting_gate" or s["current_stage"] != expected:
        raise DecisionError(409, "This gate was already decided.")
    return s


def open_story_section(conn, series_id) -> str | None:
    """The story-review section that is open now ('summary', 'cast' or 'script'), or None."""
    row = conn.execute("select status, current_stage from series where id = %s", (series_id,)).fetchone()
    parsed = parse_gate(row["current_stage"]) if row and row["status"] == "waiting_gate" else None
    return parsed[1] if parsed and parsed[0] == 2 else None


def look_targets(conn, series_id, target: str) -> list[str]:
    """The Look-gate ids that exist: character asset ids, or set:<id> for a set plate. Unknown ids are dropped."""
    out = []
    for raw in (i.strip() for i in (target or "").split(",") if i.strip()):
        if raw.startswith("set:"):
            if conn.execute("select 1 from sets where series_id = %s and id::text = %s", (series_id, raw[4:])).fetchone():
                out.append(raw)
        elif conn.execute("select 1 from character_assets where series_id = %s and id::text = %s", (series_id, raw)).fetchone():
            out.append(raw)
    return out


def decide_gate(conn, series_id, user_id, gate: int, decision: str, notes: str = "", target: str = "", voices: dict | None = None, story_text: str | None = None,
                image_model: str = "", section: str = "") -> dict:
    """resume_gate for gates 1, 2, 3 and 5. Returns the payload sent to the graph. Gate 2 is decided per section
    (summary, cast, script); without a section the one that is open now is meant."""
    if gate not in (1, 2, 3, 5):
        raise DecisionError(400, "Gates 0 and 4 are not decided here.")
    section = (section or "").strip() or None
    if gate == 2:
        if section is None:
            section = open_story_section(conn, series_id)
        if section is None:
            raise DecisionError(409, "This gate was already decided.")
        if section not in STORY_SECTIONS:
            raise DecisionError(400, f"Choose a story section: {', '.join(STORY_SECTIONS)}.")
    elif section:
        raise DecisionError(400, f"Gate {gate} has no sections.")
    s = _lock_gate(conn, series_id, gate, section)
    notes, target = (notes or "").strip(), (target or "").strip()
    allowed = {1: ("approve",), 2: ("approve",) if section != "script" else ("approve", "reject"), 3: ("approve", "reject"), 5: ("approve",)}[gate]
    if decision not in allowed:
        raise DecisionError(400, f"Gate {gate} accepts: {', '.join(allowed)}.")

    if gate == 5 and decision == "approve":
        from app import placement

        waiting = placement.unapproved(series_id)
        if waiting:
            names = ", ".join(f"episode {w['episode_number']} ({w['kind'].replace('_', ' ')})" for w in waiting)
            raise DecisionError(400, f"Approve every brand placement against the real assets before the final cut: {names}.")
    if gate == 1:
        if not (story_text or "").strip():
            raise DecisionError(400, "Edit the story, then continue.")
        brief = conn.execute("select * from briefs where series_id = %s order by version desc limit 1", (series_id,)).fetchone()
        conn.execute("insert into briefs (series_id, version, keywords, aesthetic_note, story_text) values (%s, %s, %s, %s, %s)",
                     (series_id, brief["version"] + 1, brief["keywords"], brief["aesthetic_note"], story_text.strip()))
    elif gate == 2 and decision == "reject":
        if not notes:
            raise DecisionError(400, "Rejecting the story needs notes.")
        if target not in REJECT_TARGETS:
            raise DecisionError(400, f"Choose what to redo: {', '.join(REJECT_TARGETS)}.")
        audit.log(conn, None, f"note:reviewer_{target}", series_id, {"text": notes})
    elif gate == 3 and decision == "approve":
        speaking = [r["code"] for r in conn.execute("select code from characters where series_id = %s and voice_profile is not null order by code", (series_id,)).fetchall()]
        chosen = {k: v for k, v in (voices or {}).items() if str(v).strip()}
        missing = [c for c in speaking if c not in chosen]
        if missing:
            raise DecisionError(400, "Choose one voice for every speaking character. Missing: " + ", ".join(missing) + ".")
    elif gate == 3 and decision == "reject":
        from app.vendors import images

        ids = look_targets(conn, series_id, target)
        if not ids:
            raise DecisionError(400, "Select the pictures to redo.")
        if image_model and image_model not in images.IMAGE_MODELS:
            raise DecisionError(400, f"Choose an image model: {', '.join(images.IMAGE_MODELS)}.")
        target = ",".join(ids)
        if notes:
            audit.log(conn, None, "note:reviewer_look", series_id, {"text": notes})

    payload = {"type": "gate", "gate": gate, "decision": decision, "notes": notes, "target": target}
    if section:
        payload["section"] = section
    if gate == 3 and decision == "reject":
        payload["image_model"] = image_model or ""
    if gate == 3 and decision == "approve":
        payload["voices"] = {k: str(v) for k, v in (voices or {}).items()}
    detail = {"target": target} if target else None
    if payload.get("image_model"):
        detail = {**(detail or {}), "image_model": payload["image_model"]}
    _commit(conn, series_id, user_id, gate, decision, notes, payload, detail, section)
    return payload


def decide_pilot(conn, series_id, user_id, decision: str, notes: str = "", category: str = "") -> dict:
    """decide_pilot at Gate 4: continue to the full build, or discard (which needs notes and a category)."""
    _lock_gate(conn, series_id, 4)
    notes, category = (notes or "").strip(), (category or "").strip()
    if decision not in ("continue", "discard"):
        raise DecisionError(400, "Choose continue or discard.")
    if decision == "discard":
        if not notes:
            raise DecisionError(400, "Discarding needs notes.")
        if category not in DISCARD_CATEGORIES:
            raise DecisionError(400, f"Choose why: {', '.join(DISCARD_CATEGORIES)}.")
    payload = {"type": "gate", "gate": 4, "decision": decision, "notes": notes, "category": category}
    _commit(conn, series_id, user_id, 4, decision, notes, payload)
    return payload


def decide_feedback(conn, series_id, user_id, reassemble: list[int] | None = None) -> dict:
    """Send the confirmed feedback items to the graph (gate 4 or 5, decision 'feedback'), or recompile listed episodes ('reassemble').
    Gate 4 allows config key pilot_rework_rounds rounds of feedback; after that only continue or discard are offered."""
    from app import alerts, feedback
    from app.config import get_config
    from app.models.enums import AlertKind

    s = conn.execute("select * from series where id = %s for update", (series_id,)).fetchone()
    if s is None:
        raise DecisionError(404, "Production not found.")
    if s["status"] != "waiting_gate" or s["current_stage"] not in ("gate4", "gate5"):
        raise DecisionError(409, "Feedback can only be sent while the pilot or the final cut waits for your decision.")
    gate = int(s["current_stage"][4:])
    if reassemble:
        numbers = sorted({int(n) for n in reassemble})
        eps = conn.execute("select number, final_r2_key from episodes where series_id = %s and number = any(%s)", (series_id, numbers)).fetchall()
        if len(eps) != len(numbers) or any(not e["final_r2_key"] for e in eps):
            raise DecisionError(400, "Only compiled episodes can be reassembled.")
        ids = []
        for n in numbers:   # a recompile is a caption-category item with no shots: the compile step runs again and nothing is rendered
            row = conn.execute(
                "insert into feedback_items (series_id, episode_number, start_seconds, end_seconds, note, category, status, created_by) values (%s,%s,0,0,'Reassemble','caption','confirmed',%s) returning id",
                (series_id, n, user_id)).fetchone()
            ids.append(str(row["id"]))
        notes = "reassemble"
    else:
        if gate == 4:
            used = conn.execute("select count(*) n from gate_decisions where series_id = %s and gate = 4 and decision = 'feedback' and coalesce(notes, '') <> 'reassemble'", (series_id,)).fetchone()["n"]
            if used >= int(get_config("pilot_rework_rounds")):
                raise DecisionError(400, "The pilot rework rounds are used up. Continue to the full build or discard.")
        ids = feedback.confirmed_ids(conn, series_id)
        if not ids:
            raise DecisionError(400, "Confirm at least one feedback item first.")
        notes = ""
    payload = {"type": "gate", "gate": gate, "decision": "feedback", "notes": notes, "feedback_ids": ids}
    _commit(conn, series_id, user_id, gate, "feedback", notes, payload, {"items": len(ids)})
    alerts.notify([user_id], AlertKind.action_started, ("Recompile started." if reassemble else f"Rework started on {len(ids)} feedback item(s)."), f"/productions/{series_id}", series_id, conn=conn)
    return payload
