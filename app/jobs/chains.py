"""What a finished clip starts at once, inside the step that is already running (no graph round trip, no barrier between shots):

1. its own lip-sync, when the shot needs one and either config pipeline_lipsync is on or the shot is part of a chain;
2. the next shot of its chain (config last_frame_handoff): the real last frame of this shot's final clip becomes that shot's start frame, and its clip job
   is enqueued in the same wait group.

Called from VideoClip.finalize and Lipsync.finalize, before the finishing job is marked succeeded, so the group never looks done in between
(app/graphs/runner.py resumes a group only when it has no active job). A chain that cannot continue (a failed face check, attempts used up) leaves the
next shot 'planned' without its chain; the graph's settle_chains node then sends it through the ordinary keyframe path.
"""
from __future__ import annotations

import logging
import tempfile
from pathlib import Path

from app import db
from app.graphs import common, steps, work
from app.media import chains, ffmpeg, providers
from app.vendors import storage

log = logging.getLogger("chains")


def handoff_on() -> bool:
    return bool(providers.setting("last_frame_handoff"))


def _row(shot_id) -> dict:
    return db.fetch_one("select s.*, e.number episode_number, e.batch, cardinality(s.line_ids) line_count from shots s join episodes e on e.id = s.episode_id where s.id = %s", (shot_id,))


def _in_chain(shot: dict) -> bool:
    return bool((shot.get("spec") or {}).get("chain"))


def after_raw_clip(job: dict, shot_id) -> None:
    """A raw clip arrived for a shot that is lip-synced next: start the lip-sync now (pipelined) instead of after the whole clips step."""
    shot = _row(shot_id)
    if not (providers.setting("pipeline_lipsync") or (handoff_on() and _in_chain(shot))):
        return
    item = work.lipsync_item_for(job["series_id"], shot)
    if item is not None and steps.enqueue_into(job["series_id"], job["wait_group"], item) is None:
        log.warning("lip-sync of shot %s used up its attempts; the lipsync step reports it", shot_id)


def after_final_clip(job: dict, shot_id) -> None:
    """The shot's final clip exists (no lip-sync needed, or lip-sync done): release the next shot of its chain."""
    if not handoff_on():
        return
    shot = _row(shot_id)
    nxt_idx = ((shot.get("spec") or {}).get("chain") or {}).get("next")
    if nxt_idx is None:
        return
    nxt = db.fetch_one("select s.*, e.number episode_number, e.batch, cardinality(s.line_ids) line_count from shots s join episodes e on e.id = s.episode_id"
                       " where s.episode_id = %s and s.idx = %s", (shot["episode_id"], nxt_idx))
    if nxt is None or nxt["status"] != "chain_wait":
        return                                  # already released, repaired or reset: a re-rendered predecessor does not cascade
    sid = job["series_id"]
    draft = "_draft" if (shot.get("spec") or {}).get("rendered_quality") == "draft" else ""
    key = f"series/{sid}/episodes/{shot['episode_number']:02d}/shots/{shot['idx']}/last_frame_a{shot['attempts']}_s{shot['sync_attempts']}{draft}.png"
    with tempfile.TemporaryDirectory() as tmp:
        clip, frame = Path(tmp) / "final.mp4", Path(tmp) / "last.png"
        storage.get_to_file(shot["final_clip_r2_key"], clip)
        info = ffmpeg.probe(clip)
        t = chains.frame_time(float(shot["planned_duration"] or info["duration"]), info["duration"], info.get("fps"))
        ffmpeg.run(["-ss", f"{t:.3f}", "-i", str(clip), "-frames:v", "1", str(frame)])
        storage.put_file(key, frame)
        reason = _gate(sid, nxt, frame.read_bytes())
    db.execute("update shots set last_frame_r2_key = %s where id = %s", (key, shot["id"]))
    if reason:
        break_chain(sid, nxt, reason)
        return
    with db.transaction() as conn:
        released = conn.execute("update shots set keyframe_r2_key = %s, status = 'keyframe_ready' where id = %s and status = 'chain_wait'", (key, nxt["id"])).rowcount
    if not released:
        return
    item = work.clip_item_for(sid, nxt["batch"], _row(nxt["id"]))
    if steps.enqueue_into(sid, job["wait_group"], item) is None:
        break_chain(sid, nxt, "its clip used up its attempts")


def _gate(sid, nxt: dict, png: bytes) -> str | None:
    """config chain_gate: 'face' checks the frame against the master portrait of the next shot's main character (no detectable face passes, as for keyframes)."""
    if str(providers.setting("chain_gate")) != "face":
        return None
    from app.config import get_config
    from app.qa import face

    chars = (nxt.get("spec") or {}).get("characters") or []
    code = next((c["code"] for c in chars if c.get("mouth_visible_speaking")), None) or next((c["code"] for c in chars), None)
    row = db.fetch_one("select a.face_vector::text fv from character_assets a join characters c on c.id = a.character_id"
                       " where a.series_id = %s and c.code = %s and a.kind = 'master' and a.face_vector is not null limit 1", (sid, code)) if code else None
    if row is None:
        return None
    vec = face.face_vector(png)
    if vec is None:
        return None
    master = [float(x) for x in row["fv"].strip("[]").split(",")]
    sim = face.similarity(vec, master)
    floor = get_config("qa_thresholds")["face_match_min"]
    return None if sim >= floor else f"the last frame of the previous shot lost {code}'s face (similarity {sim:.2f} < {floor})"


def break_chain(sid, shot: dict, reason: str) -> None:
    """The shot will not start from the previous shot's frame: it goes back to 'planned' without its chain and gets its own keyframe (settle_chains)."""
    db.execute("update shots set status = 'planned', keyframe_r2_key = null, spec = spec - 'chain' where id = %s and status in ('chain_wait','keyframe_ready')", (shot["id"],))
    common.add_note(sid, f"chain_break:{shot.get('episode_number', '')}", f"shot {shot['idx']}: drawn from its own keyframe ({reason})", shot_id=str(shot["id"]))
    log.info("chain broken at shot %s: %s", shot["id"], reason)


def settle(sid, batch) -> int:
    """After the clip and lip-sync steps: a shot still waiting for a predecessor that will not deliver (failed, needs a person, ambiguous) is released to
    the ordinary path. Returns how many shots were released."""
    rows = db.fetch_all("select s.id, s.idx, e.number episode_number from shots s join episodes e on e.id = s.episode_id"
                        " where s.series_id = %s and e.batch = %s and s.status = 'chain_wait'", (sid, batch))
    for r in rows:
        break_chain(sid, r, "its predecessor did not finish")
    return len(rows)


def reset_for_upgrade(conn, episode_id) -> None:
    """The draft pilot is rendered again at full quality: chained shots wait for their predecessor's new final frame instead of reusing the draft's."""
    conn.execute("update shots set status = 'chain_wait', keyframe_r2_key = null where episode_id = %s and status = 'keyframe_ready'"
                 " and (spec -> 'chain' ->> 'pred') is not null and exists (select 1 from shots p where p.episode_id = shots.episode_id"
                 " and p.idx = (shots.spec -> 'chain' ->> 'pred')::int and p.status = 'keyframe_ready')", (episode_id,))   # only when the predecessor renders again


def safely(fn, job: dict, shot_id) -> None:
    """Run a hook without ever failing the clip job that called it: on an error the next shot of the chain is released to the ordinary path."""
    try:
        fn(job, shot_id)
    except Exception:  # noqa: BLE001
        log.exception("chain hook %s failed for shot %s", fn.__name__, shot_id)
        try:
            shot = _row(shot_id)
            nxt_idx = ((shot.get("spec") or {}).get("chain") or {}).get("next")
            if nxt_idx is not None:
                nxt = db.fetch_one("select s.id, s.idx, e.number episode_number from shots s join episodes e on e.id = s.episode_id"
                                   " where s.episode_id = %s and s.idx = %s and s.status = 'chain_wait'", (shot["episode_id"], nxt_idx))
                if nxt:
                    break_chain(job["series_id"], nxt, "the hand-off failed")
        except Exception:  # noqa: BLE001
            log.exception("could not release the next shot after a failed hook")

