# AGENTS.md: knowledge base for coding agents

This file is the source of truth for any coding agent working in this repository. Read it before changing code. When the code and this file
disagree, the code wins: fix this file in the same change. Deeper detail lives in `docs/` (index at the end).

---

## 1. What this is

A pipeline that turns a story brief into a full **vertical micro-drama series**: 45 to 50 episodes of 75 to 90 seconds each (the runtime range is set per series at the summary review), 9:16, 1080x1920, 24 fps,
dialogue in **Bangla (`bn`) or English (`en`)**. It writes the story, designs the look and the voices, plans shots, generates images and video, lip-syncs,
mixes sound and music, burns captions, checks quality, and stops at human approval gates. Two categories:

- **standard**: an ordinary drama.
- **ad_placement**: a real product (the brand's own photos and logo) appears *inside* generated scenes, drawn by the video model; never a pasted-on ad.

Built for the Toffee team. Owner/operator: one person plus a small team (max 5 active users, 1 admin).

**Stack:** Python 3.12, FastAPI + Jinja templates, LangGraph (with the Postgres checkpointer), Postgres 16 with pgvector, Cloudflare R2 (S3 API), ffmpeg
(libx264, libass with harfbuzz/fribidi), OpenCV face models. No ORM. Docker Compose for deployment (Caddy in front for HTTPS).

**Vendors (all behind the job ledger):**

| Vendor | Used for |
|---|---|
| Anthropic | Every language-model role (story, scripts, shot lists, prompts, vision QA, copy) through LangChain `init_chat_model` |
| VOSU | Video: Happy Wan (tier A), MAGI-2 (tiers B2, C), through VOSU's OAuth-protected MCP server (no API key; see `docs/VOSU.md`) |
| Higgsfield | Video: Seedance 2.0 (fallback and brand shots); can also run Happy Wan and MAGI-2 (`video_vendors`) |
| fal | Images (GPT Image 2.5 Flare, Nano Banana Pro), embeddings (text-embedding-3-small route), Kling Avatar v2 Pro (tier B1), Kling LipSync, LatentSync, video failover |
| ElevenLabs | Voice design, speech (`eleven_v3`), music, ambience/sound effects, speech-to-text |
| OpenAI | Optional only (if `image_provider`, `embedding_provider` or an LLM role is set to openai) |

---

## 2. Ground rules (non-negotiable)

These come from the binding Development Guide (the original spec; `docs/DEVELOPMENT_PLAN.md` summarises it and records decisions) and from the owner.

1. **Every paid call is a job in the ledger** (`jobs` table, `app/jobs/ledger.py`). Never call a vendor from a web route, a graph node or a script that
   runs inside the app. Nodes enqueue; workers call vendors.
2. **Everything must run with `DRY_RUN=1`** on fixtures at zero cost. Every vendor client has a dry-run branch. Every test runs with `DRY_RUN=1`.
3. **Numbers live in the `config` table**, never hard-coded: prices, thresholds, limits, model ids, routing. Defaults are in `app/config_defaults.py`
   and seeded by `scripts/seed_config.py` (an upsert, safe to re-run). Read with `get_config(key)` (30 s cache; tests call `clear_config_cache()`).
   For keys added after a database was seeded, read through a fallback to `CONFIG_DEFAULTS` (see `app/media/providers.py::setting`).
4. **Every status/kind list is a `StrEnum` in `app/models/enums.py`, defined once.** Do not invent new status strings elsewhere.
5. **No ORM.** Plain SQL through `app/db.py` (`fetch_one`, `fetch_all`, `execute`, `transaction()`, `to_vector`). Schema changes are new numbered files in
   `migrations/` applied by `scripts/migrate.py` (records them in `schema_migrations`). Never edit an applied migration.
6. **Fixed names.** Table, column, status, job-kind and route names follow the guide. Don't rename them.
7. **Never store a presigned URL.** Job requests store R2 keys (`*_key`, `image_keys`); `app/media/requests.py::resolve_keys` presigns at submit time.
   The ledger rejects presigned URLs in a request.
8. **Read the vendor's docs before writing or changing vendor parameters.** Record facts and differences in `docs/VENDOR_NOTES.md`. Do not guess field names.
9. **Secrets:** read only from environment variables. Never print, log, commit or paste keys. Logs never include request headers.
   On a server, keys are set with `bash scripts/set_secret.sh NAME` (hidden prompt).
10. **No real-money calls without the owner's explicit go-ahead.** Stop and ask if any single real-money step would exceed $5, or on a guide stop
    condition (Bengali missing from the TTS model, a full-quality clip under 1080 px wide or not 9:16, unusable lip-sync scorer).
11. **Open-source stand-ins** (`IMAGE_BACKEND`, `EMBEDDING_BACKEND`, `VOICE_BACKEND`, `SKIP_PACK_KINDS`) are for tests only, off by default, never in production.
12. **Bangla is a first-class language** in code paths (captions, chunking, blocklists in both scripts). Tests use English fixtures.
13. **Git:** develop on the branch named by the session (currently `claude/affectionate-goodall-r14vry`). Commit only when the **full test suite is green**;
    an isolated, already-verified change (docs, a single fixed test) may be committed after running the tests it touches, stated openly in the message.
    Do not open pull requests unless asked.

---

## 3. Processes

One Docker image, several process types, one Postgres, one R2 bucket (`docker-compose.yml`):

| Service | Command | Role |
|---|---|---|
| `db` | pgvector/pgvector:pg16 | Postgres with pgvector |
| `migrate` | `scripts/migrate.py && scripts/seed_config.py` | one-shot schema and config |
| `web` | `uvicorn app.web.main:app` | pages, gates, feedback, SSE events, fal webhook. Writes `graph_commands`; **never runs the graph or calls a paid API** |
| `worker` (x2) | `python -m app.jobs.worker` | claims jobs (`app/jobs/queue.py`, `SKIP LOCKED`), runs handlers, threads = `WORKER_CONCURRENCY` |
| `runner` | `python -m app.graphs.runner` | runs the LangGraph production graph; turns finished job groups into resume commands |
| `poller` | `python -m app.jobs.poller` | every 20 s: polls submitted video jobs (fal, Higgsfield and VOSU), times out stale ones, requeues dead workers' jobs, gate reminders |
| `retention` | `python -m scripts.retention` daily | deletes raw and failed clips older than `raw_retention_days` |
| `caddy` | caddy:2 | HTTPS for `PUBLIC_HOST` |

---

## 4. Repository map

```
app/
  config.py            Settings from env (read on every call), get_config(), live_llm_roles()
  config_defaults.py   CONFIG_DEFAULTS: every config row with its description
  db.py                connection pool, fetch_one/fetch_all/execute/transaction, to_vector
  models/enums.py      every StrEnum (statuses, kinds, tiers, vendors, ...)
  models/*.py          Pydantic schemas for model outputs (story, look, shots, library)
  intake.py            brief validation (all problems at once, with field names), POST /productions create
  library.py           source upload batches, genres (normalised names)
  audit.py alerts.py events.py   audit_log, alerts, the /events SSE stream
  budget.py            per-batch video budget: 100% alert, 125% hold, approve more
  decisions.py         gate decisions -> graph commands
  feedback.py          Gate 4/5 feedback: parse "Episode N (mm:ss-mm:ss) note", map to shots via edit_entries, classify, confirm
  placement.py         ad placements: planned placements, reference assets, approval, report
  overview.py          dashboard data: stage tracker, progress, spend, Gate 4 projection, draft-pilot cost
  retry.py             Retry button: which node to restart after a failed step
  delivery.py          delivery page file list, cost and QA CSVs
  retention.py text.py logging_setup.py
  graphs/
    state.py           ProductionState: series_id, batch, round, last_resume (nothing else)
    production.py      the graph: nodes, edges, gates, repair loop, draft-pilot upgrade
    work.py            items_fn per step: which WorkItems (jobs) each step enqueues; planned video cost
    steps.py           WorkItem, enqueue_step (groups, attempts, exhaustion)
    common.py          series helpers, notes (audit_log 'note:*'), retry epochs, batch_shots/episodes
    runner.py          GraphRunner: PostgresSaver, per-series advisory lock, command processing
  jobs/
    ledger.py          enqueue (sha256 idempotency key), status transitions, cost_log, budget adjust
    queue.py           claim with vendor_concurrency limits and budget check
    worker.py          run/submit/finalize, TransientError backoff (2,4,8,16,32 s), PermanentError
    poller.py          see processes
    errors.py          TransientError, PermanentError
    handlers/          one module per area; each lists KINDS (or a HANDLERS table)
      story_handlers.py  llm_bible (the series summary), llm_cast, llm_wardrobe (outfit catalogue), llm_regen_cast, llm_regen_beat, llm_beats, llm_placement_plan,
                         llm_script, llm_continuity, llm_originality, llm_outfit_assign, llm_character_state
      look_handlers.py   llm_trait_sheet, llm_voice_profile, llm_audio_tag, image_master, image_pack, image_set_plate, sfx_ambience, voice_design
      brand_handlers.py  llm_product_sheet
      build_handlers.py  llm_shot_list, tts_line, music_episode, llm_shot_request, image_keyframe, ffmpeg_insert, ffmpeg_compile,
                         video_clip (VideoClip, async), lipsync (Lipsync, async)
      qa_handlers.py     qa_shot, qa_episode, qa_brand, llm_rule, llm_feedback_classify
      delivery_handlers.py ffmpeg_master, llm_marketing
      ingest_source.py, llm_story_check.py
      dryrun_stubs.py    stand-ins registered only when DRY_RUN=1 for kinds without a real handler
  story_edit.py       hand edits at the story review (summary, cast, beats, scripts): plain DB writes, checked, only while the section's gate is open
  stages/              the domain logic handlers call: story.py (prompt assembly, retrieval, validation), story_sections.py (prompts, validators and in-place
                       persistence for the three review sections, regen_block), speech.py (speech elements: tags, limits, dialects), originality.py,
                       look.py, shots.py, brand.py, brand_qa.py, ingest.py, learning.py, validation.py, story_fixtures.py
  media/
    routing.py         shot type -> tier -> model key; fallback method; lip-sync need and engine
    providers.py       which vendor runs a model (video_vendors), failover, clip quality (draft/final)
    requests.py        video/lip-sync/brand request builders for Higgsfield and fal, resolve_keys
    costs.py           clip and lip-sync cost by model, vendor and quality
    durations.py       planned vs render durations, tier minimums, runtime fitting
    ffmpeg.py compile.py subtitles.py review.py   probing, shot audio, compile, ASS captions, review images
  qa/                  face.py (YuNet + SFace, thread-locked), vision.py, shot.py, episode.py, lipsync.py (scorer protocol; NullScorer), repair.py, brand.py
  vendors/             llm.py, images.py, eleven.py, falmedia.py, falwebhook.py, higgsfield.py, vosu.py (MCP client), vosu_auth.py (OAuth sign-in, encrypted tokens),
                       storage.py, errors.py, fixtures.py,
                       local_images.py / local_embeddings.py / local_voice.py (test-only open-source stand-ins)
  web/                 main.py, auth.py (argon2, sessions), deps.py, templating.py, routes/*.py, templates/*.html
migrations/            0001_init.sql ... 0012_character_states.sql
scripts/               migrate, seed_config, preflight, create_admin, reset_password, smoke_vendors, smoke_story, smoke_look,
                       retention, retire_rules, reembed_library, make_fixtures, dev_postgres.sh, set_secret.sh, live_story.sh, vosu_login, vosu_check, chain_timing,
                       gcp_create_vm.sh, vm_bootstrap.sh
tests/                 conftest.py (DRY_RUN=1, test DB), helpers.py (in-process simulation), test_*.py, fixtures/
docs/                  see section 19
models/                OpenCV face model files (YuNet 2026may, SFace 2021dec)
```

---

## 5. Data model (tables)

`users`, `audit_log`, `alerts`, `config`, `genres`, `sources`, `source_chunks` (text + embedding), `pattern_cards` (+ embedding), `blocklist_terms`,
`series`, `briefs`, `brief_refs` (lead photos, look references), `brand_briefs`, `brand_assets`, `story_bibles`, `characters`, `character_assets`
(masters, packs, lineup, `repair_ref` bank stills with uses/passes; face vectors), `sets`, `wardrobe_items`, `pronunciations`, `placements`, `episodes`, `dialogue_lines` (audio, timings),
`camera_setups` (+ embedding, counters, `avoid_models`), `shots` (tier, status, attempts, fallback_used, keyframe/raw/final clip keys, `spec` jsonb),
`edit_entries` (shot positions in each cut), `jobs`, `graph_commands`, `budgets`, `cost_log`, `qa_results`, `learned_rules` (+ embedding, hits, wins),
`gate_decisions`, `feedback_items`, `character_states` (visible states per character and scene range), `repair_log` (new-reference repairs and their outcomes), `vendor_tokens` (VOSU's OAuth token set, Fernet-encrypted with `VOSU_TOKEN_KEY`), plus LangGraph's checkpoint tables and `schema_migrations`.

R2 keys follow `series/<series id>/...` (for example `series/<id>/episodes/NN/shots/<idx>/raw_a<attempt>[_draft].mp4`, `series/<id>/delivery/master.mp4`).
The database stores keys, never URLs.

Useful `shots.spec` keys: `brand`, `placement_kind`, `feedback_id`, `feedback_note`, `prev_keyframe`, `rendered_quality` (draft|final), `quality` (final after
the pilot upgrade), `learn_counted`, `continues_previous` and `chain` ({pred, next, rest}; chained shots, `docs/CHAINED_SHOTS.md`), `states` (visible character states in the shot's scene), `repair_ref`. `shots.last_frame_r2_key` is the
frame a chained successor starts from. Audit notes (`audit_log.action` like `note:<key>`) carry free text between steps (gate notes, repair notes, redo notes).

---

## 6. Lifecycle: stages and gates

`series.current_stage` follows `SeriesStage`: gate0 -> gate1 -> story -> gate2_summary -> gate2_cast -> gate2_script -> visual -> gate3 -> build -> qa -> gate4 -> gate5 -> delivery -> done.
`enums.parse_gate(stage)` returns `(gate number, section)`; never slice a stage string. Gate 2 is decided per **section** (`gate_decisions.section`, `decision` payload carries it).
`series.status`: running | waiting_jobs | waiting_gate | held_budget | done | discarded | failed.

| Gate | What the human decides |
|---|---|
| 0 | Category (standard or ad placement), created with the production |
| 1 | Intake: a user's own story is checked; an incomplete one waits here for edits |
| 2a | Series summary (title, logline, episode count and runtime range, summary, tone, conflict, world rules): edit by hand, or regenerate with one feedback text |
| 2b | Characters, sets, wardrobe (outfit catalogue): edit every field, add and remove rows, tick rows or whole groups to regenerate (all feedback sent in ONE call) |
| 2c | Beat sheet and scripts: edit each episode's beat and script by hand, or send beats and scripts back one by one with feedback; approval re-validates everything |
| 3 | Look: masters, packs, plates, voices (approve; or tick images to redo with notes, optionally with Nano Banana Pro) |
| 4 | Pilot (first 3 episodes): continue, feedback (limited rounds: `pilot_rework_rounds`), or discard |
| 5 | Final cut: approve or feedback |

Batches: `pilot` (first episodes) then `full`. Episode status: outlined -> scripted -> shots_planned -> voiced -> keyframed -> rendered -> compiled -> qa_passed -> approved.
Job status: queued -> running -> submitted -> succeeded | failed | cancelled, or `ambiguous` (outcome unknown; a person decides).
Shot status: planned (or chain_wait: a chained shot waiting for its predecessor's last frame) -> keyframe_ready -> rendering -> rendered -> syncing -> ready -> qa_passed | qa_failed | needs_human.

---

## 7. The job system

- **Enqueue** (`ledger.enqueue`): idempotency key = sha256 of `kind | series | episode | shot | attempt | canonical JSON request`; `ON CONFLICT DO NOTHING`.
  The same work enqueued twice is one row. Anything that must re-run needs a different request (a new attempt, a feedback id, a quality marker).
- **Steps** (`graphs/steps.py`): a step's items form a wait group `"{series}:{step}:{batch}:{round}"`. Failed items are re-enqueued as new attempts up to
  `max_attempts`; then a per-shot step sends the shot to `needs_human`, any other step fails the series (`series.failed` audit row, Retry button).
- **Handlers**: sync kinds implement `run(job) -> dict`; async kinds (`video_clip`, `lipsync`) implement `submit(job) -> vendor request id` and
  `finalize(job) -> dict`. Results may include `actual_cost` and `cost_log` rows (`{vendor, model, units, unit_name, cost_usd}`).
- **Errors**: raise `TransientError` (429, 5xx, timeouts; retried in place with backoff) or `PermanentError` (the attempt fails; repair logic decides next).
  `AmbiguousSubmit` (a `PermanentError`) means a paid request was sent and its answer lost: with `ambiguous_submission_guard` on, the worker parks the job as
  `ambiguous` instead (see below).
- **Ambiguous submissions** (fal and VOSU take no idempotency key; Higgsfield does): `ledger.mark_submit_started` is committed just before the paid POST; a worker
  that dies after it, without recording the vendor's id, leaves a job that `requeue_stale_running` parks as `ambiguous` (not refunded, never re-claimed). An
  `ambiguous` job counts as active (its wait group waits), alerts the owner and admins (`job_ambiguous`), and is listed on the production page, where only the
  admin resends it (accepting a possible double charge) or marks it failed (`POST /productions/{id}/jobs/{job_id}/resolve`, audit-logged).
  fal is submitted with ONE plain POST to its queue (`falmedia.submit`), because `fal_client.submit` retries a POST up to 10 times on a lost answer.
  `app/vendors/errors.py` maps HTTP/SDK errors.
- **Claiming** respects `vendor_concurrency` per vendor (a limit of 0 pauses a vendor), `model_concurrency` per vendor and model, and, for `budget_class = video`
  jobs in the submit phase, the budget. Within a series, higher `jobs.priority` goes first (shots still to come in a chain), after the per-series fairness.
- **Inside a running step** a job can add work to its own wait group (`steps.enqueue_into`), before it is marked succeeded: a finished clip starts its lip-sync
  (`pipeline_lipsync`, and always in a chain) and releases the next chained shot (`app/jobs/chains.py`).
- **Budget** (`app/budget.py`): one row per series and batch, created when clips are first enqueued (planned cost of one attempt of every clip and lip-sync).
  Estimates are charged at claim; spend over 100% alerts; over 125% (plus approved extra) holds the series (`held_budget`) until the owner approves more.
- **Async completion**: fal webhooks (`POST /webhooks/fal`, Ed25519 verified) or the poller; Higgsfield and VOSU are poll-only. All move the job to phase `finalize`.
  `fal_timeout_minutes` applies to every vendor.

---

## 8. The graph (LangGraph)

- `build_production_graph()` in `app/graphs/production.py`; one thread per series; checkpoints in Postgres (`PostgresSaver`, autocommit, dict rows, no prepared statements).
- Each build step is `enq_<step>` + `wait_<step>` (`add_step`). The wait node and the gate nodes contain **only** `interrupt()`. Edges decide: waiting -> wait node;
  stale resume -> wait again; failed jobs -> re-enqueue; done -> next step.
- The runner inserts a `resume` command when a group has no active jobs (a conditional UPDATE prevents double resumes) and processes `graph_commands` per series
  in `created_at` order under an advisory lock. Command kinds: `start`, `resume`, `retry` (restart at a node with `Command(goto=...)`).
- **Nodes never call vendors** and keep no data in state; everything is in Postgres.
- Story chain: `enq_bible` (summary) -> `gate2_summary` -> `enq_cast` -> `enq_wardrobe` -> `gate2_cast` -> `enq_beats` (+ `enq_placement`, `validate_beats`) -> `enq_scripts` ->
  `enq_continuity` -> `enq_story_checks` (originality) -> `enq_outfits` -> `enq_character_states` (config character_states) -> `gate2_script` -> `enq_outfits_final` ->
  `enq_character_states_final` -> visual. A `regenerate` decision goes back to the step
  that rewrites the section (`enq_bible`; `enq_regen_cast`; `regen_script` -> `enq_regen_beats` / `enq_scripts`) and then to the same gate. Regeneration prompts carry the
  current version and the feedback (`story_sections.regen_block`); rows are updated in place by code, never deleted and inserted (other rows point at them).
  Tables are the source of truth for cast, sets, outfits, beats and scripts; `story_bibles` versions hold only the summary fields; `story.bible_view(sid)` assembles the prompt view.
- Build order: shot_lists -> validate_shots -> audio_tags -> tts -> fit_durations -> keyframes -> keyframe_check -> requests -> clips -> lipsync -> settle_chains (back to
  keyframes once for chained shots that could not continue) -> sound ->
  compile -> qa -> plan_repairs (loops back to keyframes, max rounds) -> learn -> apply_learning -> gate4 (pilot) or gate5 (full).
- `to_full_batch` (Gate 4 continue) runs `upgrade_draft_pilot`, then switches the batch to `full`.
- `apply_feedback` resets the affected shots by category (picture/brand -> new keyframe; lipsync -> redo lip-sync; voice -> re-voice and refit durations;
  music -> new track; sound/caption -> recompile only) and loops to `enq_audio_tags`.

---

## 9. Video routing

Shot type -> tier (`app/media/routing.py`): non_speaking=A, speaking_closeup=B1, speaking_wider=B2, hero=C, static_insert=INSERT.

| Tier | Model key | Default vendor / endpoint | Notes |
|---|---|---|---|
| A | `happy_wan` | VOSU `happy-wan` (MCP tool `generate_video_model`); Higgsfield `alibaba/happy-wan/image-to-video` if set | 2 to 45 s, 480p/720p/1080p; on VOSU it always makes sound (no switch) |
| B1 | `kling_avatar_v2_pro` | fal `fal-ai/kling-video/ai-avatar/v2/pro` | audio-driven talking head; never a draft |
| B2, C | `magi_2` | VOSU `magi-2`; Higgsfield `sand/magi-2/image-to-video` if set | VOSU: 4 to 15 s, 720p/1080p, keeps the start image's shape, `options.generate_audio` off when the shot speaks (lip-synced afterwards), no concurrency limit. Higgsfield: 4 to 30 s, 1080p only, **one generation at a time per account** (`model_concurrency` `higgsfield:magi_2`) |
| S (fallback after two failed attempts of A, B2, C) | `seedance_2_0_i2v` | Higgsfield `bytedance/seedance-2.0/image-to-video` | B1's fallback is the B2 method |
| Brand shots (A or B2 slots) | `seedance_2_0_ref` | Higgsfield `bytedance/seedance-2.0/reference-to-video` | keyframe + real product photos + logo; always final quality |
| INSERT | none | local ffmpeg from the set plate | |

- Lip-sync (fal): Kling LipSync first; LatentSync (`lipsync_fallback`) for the redo after a failed check or after Kling refuses.
- **Model keys name the model, not the host**, so learned rules and camera counters carry over between vendors. The vendor is the config row `video_vendors`.
- **Failover** (`video_failover`): if VOSU has no sign-in, no credit, does not know the model or is down, or if Higgsfield returns no credit (HTTP 403 `not_enough_credits`), rejects the key or is unavailable at submit, the clip is
  or answers `model_unavailable` (the account has no access to the model), the clip is rendered on fal (Happy Wan and MAGI-2 both become Kling V3 Pro there, key `kling_v3_pro`);
  the job row's `vendor`, `endpoint` and `request.failed_over` are updated.
- **Draft pilot** (`pilot_quality = draft`): pilot clips render at 720p (Happy Wan, Seedance, and MAGI-2 on VOSU at `pilot_draft_resolution`; MAGI-2 on Higgsfield has 1080p only, so its pilot clips there are final and are not rendered again); raw files end
  `_draft.mp4`; Gate 4 shows a draft note and a full-quality projection; Gate 4 continue renders them again at full quality.
- Higgsfield and VOSU need public https inputs (presigned R2 URLs). Higgsfield ignores unknown fields silently, so match its documented field names exactly.
- **VOSU has no idempotency key**: a submission whose answer is lost raises `vosu.SubmitUncertain` and is never failed over or resent automatically (it may be generating and charged).
- Compile strips every clip's own audio track; the soundtrack is the ElevenLabs speech (+ ambience, music) for speaking shots and the clip's own sound for silent ones.

Prices live in `price_book.video` (fal keys, `hf_*` keys, and `vosu_*` keys in credits per second with `vosu_credit_usd`). Details: `docs/VOSU.md`, `docs/HIGGSFIELD.md`.

---

## 10. Images, voices, language models

- **Images** (`app/vendors/images.py`): `image_models` per purpose (master, pack, plate, keyframe, brand_keyframe, default): `gpt_image_flare` (default) or
  `nano_banana_pro` (brand keyframes; selectable at the Look gate). Generated at 1152x2048 and scaled to 1080x1920. References are sent as data URIs (up to 16).
  Masters at `master_image_quality`. Look-gate redo passes the rejected image and the note to the model.
- **Embeddings**: `embedding_provider` (fal by default), 1536 dims, batched.
- **Voices** (`app/vendors/eleven.py`): voice design from a character voice profile (ElevenLabs prompting guide rules in `app/stages/look.py`), speech with
  `eleven_v3` and word timings, music (`music_model`), ambience/sfx (`sfx_model`), speech-to-text (`stt_model`). Speech comes first: shot durations are fitted to the lines.
- **Language models** (`app/vendors/llm.py::complete(role, system, messages, schema, images, fixture)`): role -> model from `llm_roles`
  (story/writer/originality/compiler/product_sheet/rule_writer/vision_qa_strong = Sonnet 5.5, director = Opus 5.5, vision_qa/copy = Haiku 5.5).
  Structured output with `method="json_schema"`, one retry on a validation error. In DRY_RUN it returns `fixture` (or a synthesised valid object) unless the
  role is listed in `LIVE_LLM_ROLES` (demo mode).

---

## 11. Story and retrieval

- Library ingestion (`ingest_source`): text extracted (txt, epub, pdf), chunked (`chunk_words`, lower for Bangla), embedded; the writer model produces pattern
  cards, a plot summary and a blocklist (Latin and Bangla script); `lore_version` per genre; duplicates skipped by sha256.
- Story prompts get the **top 20 pattern cards by embedding similarity** to genre + keywords, from the series' pinned lore version. **Raw source text is never
  sent to the writing models.**
- Originality (`app/stages/originality.py`): blocklist term match, any 8-word identical run against source chunks, scene embedding cosine above
  `originality_cosine_max`, and an LLM plot comparison against the 5 closest plot summaries.
- Bible validation and a correction loop live in `story_handlers.py` and `stages/story.py` (visual description rule: 35 to 80 words; forbidden terms; episode count).

---

## 12. QA, repair, learning

- `qa_shot` (vision QA, face match against the master with `face_match_min`, lip-sync scorer: `NullScorer` until a scorer's licence is cleared, clipping),
  `qa_episode` (runtime, hook, cliffhanger, loudness, continuity contact sheet, captions), `qa_brand` for ad dramas.
- `plan_repairs` applies one action per failed shot (`app/qa/repair.py`): new prompt and render, new keyframe, lip-sync redo, fallback route, or `needs_human`.
  With `repair_refs` on, a shot failing the same category twice gets `new_reference` (a new keyframe from the failed frame plus guidance); stills that lead
  to a pass join a per-character reference bank used by later keyframes (`app/media/repair_refs.py`, `docs/REPAIR_REFERENCES.md`, including the contract a new QA step must keep).
  Max rounds; flagged shots are listed at the gate rather than blocking it.
- Learning: failures become short `learned_rules` per model key (deduplicated at cosine >= 0.88, hits and wins counters); camera setups track uses, passes and
  `avoid_models`. Shot requests read the 5 nearest rules.

---

## 13. Ad placement

Intake requires a brand brief (product, description, label texts, placement types, frequency, minimum exposure, exclusions, forbidden claims) and real assets
(logo, product photos >= 800 px with views). `llm_product_sheet` describes the product once. The shot list puts a placement on one natural shot; brand shots
use Nano Banana Pro keyframes and Seedance 2.0 reference-to-video with the real photos; prompts are assembled by code from fixed templates plus one validated
action sentence (never naming the brand or printed text). `qa_brand` checks presence, exposure and exclusions; a human approves each placement; a placement
report is delivered. Details: `docs/AD_PLACEMENT.md`.

---

## 14. Web app

Server-rendered Jinja pages (`app/web/templates`), sessions with argon2 passwords, roles admin/member, pending users need approval (5 active seats).
Forms post with `data-inline` and get JSON field errors back so inputs are kept. Live progress via `/events` (SSE).

Routes: `/auth/{register,login,logout}`, `/` (dashboard), `/alerts`, `/team`, `/library` (+ `/library/upload`, `/library/genres`), `/productions/new`,
`POST /productions`, `/productions/{id}` (tracker, progress rings, failure panel, Retry), `/productions/{id}/review/story[/{summary,cast,script}]`, `/productions/{id}/review/{look,episodes}`,
`POST /productions/{id}/story/summary/save`, `/story/cast/save`, `/story/script/{n}/{beat,script}` (hand edits, JSON field errors), `POST /productions/{id}/title` (rename),
`POST /productions/{id}/gate/{n}` (Gate 2 takes `section`, `decision` approve or regenerate, and `regen` JSON), `/pilot`, `/retry`, `/budget`, `/feedback` (+ send, confirm), `/placements/{pid}/{approve,reject}`, `/reassemble`,
`/delivery` (+ `cost.csv`, `qa.csv`, `placements.csv`), `/media/{series_id}/{path}` (auth check, then 307 to a 1-hour presigned R2 URL), `POST /webhooks/fal`.

---

## 15. Storage and delivery

`app/vendors/storage.py`: R2 when `R2_*` is set, otherwise a local directory under `MEDIA_TMP_DIR` (tests, dry runs). Vendors read inputs through presigned GET
URLs (6 h). Vendor outputs are downloaded to R2 immediately (fal URLs expire fast; Higgsfield keeps 7 days). The master is ffmpeg concat with stream copy of
the approved episodes. The bucket stays private; downloads go through `/media/...`.

---

## 16. Config keys (all in `app/config_defaults.py`)

llm_roles, llm_max_tokens, price_book, vendor_concurrency, video_vendors, video_failover, pilot_quality, pilot_draft_resolution, max_attempts,
lipsync_fallback, timing, qa_thresholds, originality_cosine_max, image_quality, master_image_quality, image_provider, embedding_provider, image_models,
nano_banana_resolution, image_prices, image_size_mode, seedance_fps, ambience_db, fal_timeout_minutes, gate_reminder_hours, story_min_words, chunk_words,
ingest_group_words, max_upload_mb, pilot_rework_rounds, raw_retention_days, shot_count_range, episode_count_range, dryrun_episode_count, music_model,
sfx_model, stt_model, voice_design_model, tts_model, runtime_bounds, speech_elements (off by default), speech_dialects, model_concurrency (`vendor:model_key`),
vosu_models, vosu_folder, ambiguous_submission_guard (on by default), last_frame_handoff, handoff_max_chain, handoff_tiers, chain_gate, pipeline_lipsync, repair_refs, repair_bank_max_refs, repair_ref_max_per_shot, character_states, face_match_state_margin, story_pacing_rules (all off by default).

Adding a key: add it to `CONFIG_DEFAULTS` with a description, read it with a fallback to the default if older databases may lack it, run
`python -m scripts.seed_config` on existing databases, and mention it in the relevant doc.

---

## 17. Environment variables

`DATABASE_URL` (Supabase: session pooler port 5432, never the 6543 transaction pooler), `DRY_RUN` (1 = fixtures only), `ANTHROPIC_API_KEY`
(or `MICRODRAMA_ANTHROPIC_API_KEY`), `FAL_KEY`, `HIGGSFIELD_API_KEY` (`KEY_ID:KEY_SECRET`; `HF_KEY` also read), `ELEVENLABS_API_KEY`, `OPENAI_API_KEY` (optional),
`R2_ACCOUNT_ID` or `R2_ENDPOINT`, `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY`, `R2_BUCKET`, `PUBLIC_BASE_URL` (fal webhooks), `PUBLIC_HOST` (Caddy),
`SESSION_SECRET`, `WORKER_CONCURRENCY`, `MEDIA_TMP_DIR`, `VOSU_TOKEN_KEY` (Fernet key that encrypts VOSU's stored sign-in; `scripts/vosu_login.py --new-key`),
`VOSU_CLIENT_ID` (optional: another URL of the VOSU client metadata document).
Demo/test only: `LIVE_LLM_ROLES`, `IMAGE_BACKEND`, `EMBEDDING_BACKEND`, `VOICE_BACKEND`, `SKIP_PACK_KINDS`, `FAST_COMPILE`, `FFMPEG_PRESET`,
`TEST_DATABASE_URL`, `SMOKE_PRODUCT_PHOTO`, `SMOKE_LOGO`. Where a network proxy injects keys, set the key variable to any placeholder.

---

## 18. Testing

```bash
bash scripts/dev_postgres.sh               # Postgres 16 + pgvector on localhost:5433 (databases microdrama, microdrama_test)
.venv/bin/python -m pytest -q              # full suite, ~430 tests, ~18 minutes; DRY_RUN=1 forced by conftest
.venv/bin/python -m pytest -q tests/test_higgsfield.py -x
```

- `tests/conftest.py` sets `DRY_RUN=1`, `FAST_COMPILE=1`, points `DATABASE_URL` at `TEST_DATABASE_URL` and drops the schema once per session. Only one pytest
  run at a time per test database (they truncate tables).
- The `env` fixture (in `tests/test_phase5.py`, imported by other files) migrates, truncates, seeds config, lowers episode counts (5 episodes: 3 pilot + 2 full),
  stubs face detection, creates three users and a ready source. `runner` gives a `GraphRunner`.
- `tests/helpers.py` simulates the processes in-process: `step()` runs workers, the poller, group resumes and commands; `drive(runner, sid, until)` loops until
  a condition (`at_gate(n)`, `is_status(...)`) or fails with a snapshot. `to_gate(runner, client, sid, n)` approves gates up to n.
- Use `client()` (FastAPI TestClient signed in), `start(c)` (create a production), `gate(c, sid, n, ...)`, `set_config` patterns (update the row, then
  `clear_config_cache()`).
- Vendor HTTP tests use fakes (monkeypatch `httpx.request` and set `DRY_RUN=0` inside the test). Never hit a real vendor in tests.
- Test files by area: phase0 (migrations, preflight), phase1 (auth, team), phase2 (ledger, queue, budget), phase3 (vendor clients, webhook), phase4 (library),
  phase5 (graph, gates, intake), phase6 (story), test_story_sections (three-section story review, edits, regeneration), test_speech_elements, phase7 (look), phase8 (build, compile), phase9 (QA, repair, learning), phase10 (feedback, money, pages),
  phase11 (ad placement), phase12 (delivery, retention, concurrency), plus test_vosu, test_ambiguous, test_ambiguous_web, test_chains, test_repair_refs, test_character_states, test_pacing_rules, test_higgsfield, test_video_models, test_lipsync_fallback, test_fal_images,
  test_local_images, test_live_roles, test_retry, test_gate_feedback, test_ui_flows, test_hardening.

---

## 19. Recipes

**Add a job kind**: add it to `JobKind`; write the handler (sync `run` or async `submit`/`finalize`) in the right `handlers/*.py` and list it in `KINDS`/`HANDLERS`;
return `actual_cost`/`cost_log` for paid calls; add a dry-run path (a fixture or a stub in `dryrun_stubs.py`); enqueue it from an items function in
`graphs/work.py` with the right `Vendor`, `budget_class` and `estimated_cost`; wire the step with `add_step` in `production.py`; add tests.

**Add or move a video model**: add the endpoint and price (`price_book.video`), the request builder in `media/requests.py` (both vendors if it can fail over),
cost in `media/costs.py`, routing in `media/routing.py` and/or `video_vendors`; check durations in `media/durations.py`; verify field names against the vendor
docs (and Higgsfield's free `POST /estimate/{model}`); add a smoke step in `scripts/smoke_vendors.py`; record facts in `docs/VENDOR_NOTES.md`.

**Change a gate's behaviour**: the route posts a decision (`app/decisions.py`) that becomes a `resume` command; routing functions `route_gate*` in
`production.py` pick the next node. Feedback text must reach the models: store it on the shot (`spec.feedback_note`) or as an audit note and read it in the prompt builder.

**Schema change**: new `migrations/000N_name.sql`; never edit an applied file; update code and tests in the same change.

---

## 20. Scripts and operations

- `scripts/preflight.py`: one line per check (database, config, ffmpeg, Bangla caption rendering, face models; vendors skipped in dry-run).
- `scripts/smoke_vendors.py --out DIR --steps ... --yes-spend` (needs `DRY_RUN=0`): real-money checks per vendor; Higgsfield steps `higgsfield_estimates` (free)
  and `higgsfield_clips` (~$1.75).
- `scripts/vosu_login.py` (one-time VOSU sign-in: a link and a code to approve in a browser; `--new-key` prints a `VOSU_TOKEN_KEY`), `scripts/vosu_check.py --out DIR [--call TOOL --args JSON]`
  (VOSU tool list and free tool calls; spending tools need `--yes-spend`).
- `scripts/create_admin.py`, `scripts/reset_password.py`, `scripts/set_secret.sh NAME`, `scripts/live_story.sh on|off` (demo with real story roles).
- Staging on Google Cloud: `scripts/gcp_create_vm.sh`, `scripts/vm_bootstrap.sh`; web address `https://<ip-with-dashes>.sslip.io`. Stop the VM with
  `gcloud compute instances stop microdrama-staging --zone us-central1-a`. After pulling code: `sudo docker compose build && sudo docker compose up -d`.

---

## 21. Documents

| File | Contents |
|---|---|
| `README.md` | overview, processes, develop |
| `docs/DEVELOPMENT_PLAN.md` | the phase plan from the guide, verified dependencies, decisions |
| `docs/VENDOR_NOTES.md` | every vendor fact checked, differences from the guide, per-phase decisions |
| `docs/CHARACTER_STATES.md` | visible character states (injuries, dirt, props, hair) by scene range, carried into shots |
| `docs/REPAIR_REFERENCES.md` | new references instead of re-rolls, the reference bank, the QA contract |
| `docs/CHAINED_SHOTS.md` | chained shots: the last frame of one shot starts the next; fast release, priority, fall-back |
| `docs/VOSU.md` | video on VOSU (Happy Wan, MAGI-2): MCP client, sign-in, prices, test clips |
| `docs/HIGGSFIELD.md` | video on Higgsfield, failover, draft pilot, prices, smoke test |
| `docs/IMAGE_MODELS.md` | image models, purposes, prices, Look-gate redo, embeddings |
| `docs/AD_PLACEMENT.md` | brand placement design and limits |
| `docs/LIPSYNC_OPTIONS.md` | lip-sync engines and scorer status |
| `docs/DEPLOYMENT.md`, `docs/GCP_STAGING_SETUP.md` | deploy and operate; Google Cloud staging step by step |
| `docs/PILOT_RUNBOOK.md` | paid checks and pilots in order, costs, stop conditions |
| `docs/DRY_RUN_CHECKLIST.md`, `docs/LIVE_STORY_DEMO.md` | stakeholder demos |
| `docs/OPEN_SOURCE_TEST_SUBSTITUTES.md` | test-only local stand-ins |

---

## 22. Known gaps and unverified items

- Not built: scripted sound effects (`sfx_effect` is a stub), label compositing onto generated products, a real lip-sync scorer (`NullScorer`), email alerts,
  per-IP rate limits and CSRF tokens, batch-API mode (planned Phase 13), test-voice cleanup on ElevenLabs.
- Gate 4/5 sound and caption feedback only recompiles.
- Unverified with real clips: Happy Wan and MAGI-2 output size (1080x1920 for `9:16`?), frame rate and audio via Higgsfield, whether the account has MAGI-2 access
  (**it answers `model_unavailable` on 10 Dec 2026**: until Higgsfield grants it, every B2/C clip fails over to fal as Kling V3 Pro, dearer than the budget plan; preflight says so), how long a
  MAGI-2 clip takes (one at a time per account), MAGI-2's price (page only; Happy Wan's was confirmed by the estimate endpoint, no invoice for either), Higgsfield's reading of `@Image1` tags in brand prompts, moderation of real logos and faces, Nano Banana Pro 2K portrait size,
  fal embedding limits, Seedance 2.0 1080p price on fal.
- Speech elements (`speech_elements.enabled`, off): the tags are checked and the mechanics tested, and an open-source model (Bark, English) performed them without reading
  the tag words aloud, but ElevenLabs `eleven_v3` has not been tried (no account yet), and nothing is verified in Bangla. Run `smoke_vendors.py --steps speech_elements` first.
- Higgsfield list prices per output second: Happy Wan 1080p 0.20 (more than the Kling 4.0 it replaced at 0.1879), 720p 0.10; MAGI-2 1080p 0.08, sound included.
- VOSU (15 Dec 2026): Happy Wan 1080p $0.24/s (dearer than Higgsfield), MAGI-2 1080p $0.111/s. Verified with one 4 s test clip each (1080x1920; Happy Wan 60 fps with sound,
  MAGI-2 25 fps silent; ready in about 8 and 5 minutes). Unverified: VOSU's account concurrency limit, refresh-token lifetime, latency under load.

---

## 23. Gotchas

- Gate 2 has three stages (`gate2_summary`, `gate2_cast`, `gate2_script`); tests use `at_gate("2a"|"2b"|"2c")`, and `at_gate(2)` means the whole story is ready (it approves the first two sections on the way).
- An edit function that holds the series row lock must write with its own connection (a second connection waits for the lock): `persist_summary` and `persist_script` take `conn`.
- `dialogue_lines.text` is always the clean spoken words; the performed line (with `[tags]`) is `tts_text`. Read `text` everywhere except TTS.
- A job that must run again needs a different request; otherwise the ledger returns the old row and nothing happens.
- Never call `fal_client.submit` for a paid job: it retries the POST internally. Use `falmedia.submit` (one POST). Polling through `fal_client` is fine.
- `get_config` caches for 30 s; tests must call `clear_config_cache()` after changing config.
- The web process must never import or run the graph.
- Graph state holds only four keys; do not add lists (no reducers exist).
- Budget estimates come from the planned vendor; a failover to fal costs more and can trip the 125% hold (by design).
- OpenCV face models are not thread-safe; `app/qa/face.py` holds a lock.
- Image sizes for GPT Image must be multiples of 16 (hence 1152x2048, scaled down).
- Lip-sync needs clips 2 to 10 s and both sides 720 to 1920 px; drafts must not go below 720p.
- ffmpeg must have libass with harfbuzz and fribidi for Bangla captions (preflight renders a Bengali conjunct).
- Use `-I` and separate directories when processing downloaded or uploaded files; uploads are untrusted.
