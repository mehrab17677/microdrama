# Story review in three gates (2a, 2b, 2c)

Gate 2 used to be one page: approve the whole story, or reject it with a note aimed at the bible, the beats or the scripts, and watch everything after that target
be deleted and written again without ever seeing what it had written before. It is now three sections, each approved (or sent back) on its own, with hand editing and
regeneration from feedback.

| Section | Stage | What it holds | Hand edits | Regeneration |
|---|---|---|---|---|
| 2a Series summary | `gate2_summary` | title, logline, episode count, runtime range, summary, tone, conflict, world rules | every field, grouped in the form | one feedback text |
| 2b Characters, sets, wardrobe | `gate2_cast` | characters, recurring sets (times of day), the outfit catalogue | every field; add and remove characters, sets, outfits | per row, or a whole group; everything marked goes in ONE call |
| 2c Beat sheet and scripts | `gate2_script` | each episode's beat and script, originality report, placement plan, outfits by scene | each beat and each script (speaker by name, lines, scenes, pronunciations) | per episode: its beat (then its script) or only its script |

Gate numbers 3, 4 and 5 are unchanged. `gate_decisions` has a `section` column; `enums.parse_gate("gate2_cast") == (2, "cast")`.

## Flow

```
enq_bible -> gate2_summary -> enq_cast -> enq_wardrobe -> gate2_cast -> enq_beats [-> enq_placement] -> validate_beats -> enq_scripts
          -> enq_continuity -> enq_story_checks (originality) -> enq_outfits -> gate2_script -> enq_outfits_final -> visual (Gate 3 look)
```

* **Forward only.** An approved section is locked (read-only on its page). To change something upstream, discard the production.
* **Regenerate** returns to the step that rewrites the section and then to the same gate: `enq_bible`; `enq_regen_cast`; `regen_script` -> `enq_regen_beats` (a rewritten beat drops that
  episode's script, so the scripts step writes it again) or `enq_scripts`. Continuity, originality and outfit assignment run again after any script change.
* **A hand edit is the source for the next section.** The edit functions (`app/story_edit.py`) write the tables and a new `story_bibles` version (`source = 'edited'`); the next prompts
  read them (`story.bible_view`).
* **Approval re-validates** (`decisions.approval_problems`): the summary, the whole cast and outfits (every speaker needs an outfit), every beat and every script. A script whose estimated runtime is
  outside the series range is saved with a warning but blocks approval.

## Regeneration sees what was written before

`story_sections.regen_block(label, current, feedback)` puts the current version (JSON) and the reviewer's feedback into the prompt: *"Current version ... treat every detail as intended unless
the feedback says otherwise ... Keep everything the feedback does not mention exactly as it is."* Cast rows not marked are sent as read-only context. The model returns only the rewritten rows,
keyed by code; `apply_cast_regen` updates them in place (deleting a character cascades to its outfits, lines and shots). The feedback travels in an `audit_log` note (`reviewer_summary`,
`cast_regen`, `script_regen`) read by `common.latest_note` / `latest_note_detail`; request fields (`rev` = `gate_revs(sid, 2, section)`, the feedback itself) make each regeneration a new ledger row.

## Data model

* `characters`: `age`, `personality`, `speaks`, `slot_role`, `speech_style`, `human_edited`, `edited_at`. The intake photo character (`slot_role`) cannot be removed.
* `sets` stay one row per `(code, time_of_day)`; `wardrobe_items.scenes` is derived (which outfit in which scene) by `llm_outfit_assign` after the scripts, and not asked of the model when every
  character has one outfit.
* `series.runtime_min_seconds` / `runtime_max_seconds` (default 75 / 90; bounds in config `runtime_bounds`) replace the fixed window in the script check, shot fitting and episode QA.
* `episodes.beat_edited`, `script_edited`; `story_bibles.source`, `edited_by`.

## Concurrency

Edits and decisions lock the series row. The edit functions use `for no key update` so rows that point at the series can be written meanwhile, and write with their own connection (a second
connection would wait for the lock). Edits only work while the section's gate is open (`409` otherwise); a decision on a closed section is `409` as before.

## Pages

`/productions/{id}/review/story` shows the open section (else the last); `/review/story/{summary,cast,script}` the section. Every approve and every send-regeneration asks for confirmation
(a native `<dialog>`; `data-confirm` buttons), and refuses while edits are unsaved (`data-needs-saved`). The drama title can also be renamed from the production page.
