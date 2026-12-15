# Chained shots: the last frame of one shot starts the next

Config `last_frame_handoff` (off by default). Idea from StateWeaver (ghost233lism/StateWeaver, CC BY-NC 4.0: the idea only, no code): a shot that
continues the previous moment should start from what the viewer actually saw last, not from a freshly drawn keyframe, so a continuous action does not jump
at the cut.

## Which shots chain

The Lead Director marks a shot `continues_previous` (the shot list schema, `app/models/shots.py`; the rule is added to the director's instructions only while
the setting is on). Code keeps the flag only when the hand-off makes sense (`app/media/chains.py::can_follow`):

- the same scene, set and time of day, and at least one character in both shots wearing the same outfit;
- not the first (hook) shot, not an insert, not a brand or placement shot (those are drawn from the real product pictures);
- the shot's tier animates a start frame (`handoff_tiers`, default A, B2, C, S; the B1 talking-head avatar needs a clean portrait);
- at most `handoff_max_chain` shots in one chain (default 3), so the serial render time stays bounded.

A dropped flag is noted (`note:chain_notes:<episode>`) and the shot renders the ordinary way. Each member's `spec.chain` holds `{pred, next, rest}`.

## How it runs (and why it is fast)

- A successor is stored as `chain_wait`: it gets **no keyframe image** (one image generation saved per chained shot) and its video prompt is written up front
  (`stages/shots.py::continuation_line`: "the next instant; do not replay or restart; no new establishing view").
- When the predecessor's **final** clip exists (after lip-sync for a speaking shot, since lip-sync redraws the mouth), `app/jobs/chains.py` extracts the
  frame the viewer sees last (the compile trims to the planned length: `min(planned, clip length)` minus one frame), stores it as
  `shots.last_frame_r2_key` (`.../last_frame_a<attempt>_s<sync>[_draft].png`), makes it the successor's start frame and **enqueues the successor's clip in the
  same wait group** while the finishing job is still running. No graph round trip, no wave barrier: total time is about the longest chain, and every chain of
  every episode runs at once.
- A shot in a chain starts its own lip-sync the moment its raw clip lands (`pipeline_lipsync` does that for every speaking shot).
- `jobs.priority` = shots still to come in the chain; within a series the queue claims higher priority first (after the per-series fairness), so the longest
  remaining chain gets the next free vendor slot.
- `chain_gate` (`none` or `face`): `face` checks the last frame against the master portrait before it is used; a failure gives the shot its own keyframe.
- **Fall-back**: anything that stops a chain (a failed check, attempts used up, a predecessor that failed or needs a person) puts the shot back to `planned`
  without its chain; the `settle_chains` node after the lip-sync step loops once through the keyframe step for those shots. Notes: `note:chain_break:<episode>`.
- **Draft pilot**: chains run in the draft too (Gate 4 shows the continuity). After the approval, a chained shot whose predecessor renders again waits for the
  new full-quality frame.
- **Repairs**: a shot repaired after QA is not cascaded to its successor (its start frame is then older than the predecessor's new end); the QA workflow
  decides whether to redo it.

## Limits

- A chained shot cannot change framing much: it starts exactly where the previous shot ended. The director's flag is the guard ("a movement that carries on,
  a walk into a room", not a cut to a new angle).
- Brand shots never chain (Seedance 2.0 reference-to-video does not pin its first frame).
- Measure before raising `handoff_max_chain`: the serial time per link is one clip plus one lip-sync on the vendor that renders it.
  `python -m scripts.chain_timing` prints the measured minutes per model from the job ledger and the serial time of a chain.
