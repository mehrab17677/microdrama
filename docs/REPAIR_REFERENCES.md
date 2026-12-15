# New references instead of re-rolls, and the reference bank

Config `repair_refs` (off by default). Idea from StateWeaver (CC BY-NC 4.0: the idea only, no code): when a shot fails the same way twice, another seed of
the same picture rarely helps; the next attempt needs new information. And what fixed a shot should help later shots, so the pipeline improves over time.

## What happens

1. QA fails a shot; the repair loop re-renders it as before (`app/qa/repair.py`).
2. If the shot fails again **with the same category** as on its previous attempt, the action is `new_reference` (`app/media/repair_refs.py`):
   - a new **keyframe** is drawn (status `planned`), not just a new clip seed;
   - the keyframe prompt says what the check found wrong and what to keep (`repair_block`); the failed frame is the last reference image ("keep what works,
     change only what is listed"); for a chained shot, the previous shot's real last frame is a reference too;
   - `repair_log` records the attempt (category, guidance, the failed frame) and `_fb()` puts its id in the job requests, so the ledger sees new work;
   - at most `repair_ref_max_per_shot` (2) such repairs per shot; the fallback model and the round limit apply as before.
3. The new still is kept as a **bank candidate** (`character_assets` kind `repair_ref`, tagged with the outfit, not approved).
4. After the batch's QA loop (`apply_learning` node), `settle_outcomes` closes each pending repair by the shot's final status:
   - `qa_passed`: the still is **approved** (`passes + 1`) and the bank stills used for it are credited;
   - `qa_failed` / `needs_human`: closed as failed; the still is never used.
5. Every later keyframe of the same character in the same outfit gets up to `repair_bank_max_refs` (2) approved bank stills as extra references, best pass
   rate first (`uses` counts each use). `python -m scripts.retire_rules` (weekly) also retires bank stills with 3 or more uses and a pass rate under 34%.

## Contract for a QA workflow (the QA model is being replaced)

This module reads only `qa_results` and the shot's status. A new QA step keeps it working if it writes, per failed check of a shot:

- `qa_round` `qa1`/`qa2`, `check_name`, `passed = false`, a `category` (the kind of failure; repeated categories trigger a new reference);
- `detail.attempts` = the shot's `attempts` when it was checked;
- optionally `detail.change` and `detail.preserve` (lists of short phrases: what must change, what must stay). Without them `detail.artefacts` and the category
  are used.

A QA workflow can also call `repair_refs.new_reference_plan(shot, category)` itself and merge the returned spec, then set the shot to `planned` with
`attempts + 1`.
