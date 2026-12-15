# Vendor notes

Differences between the Development Guide and the vendors' own documentation, read on 17 Nov 2026.
The vendor page wins (guide rule 2). Config keys mentioned live in `app/config_defaults.py`.

## Changes to the guide
| Area | Guide said | Docs say | What we do |
|---|---|---|---|
| OpenAI image size | 1080x1920 (UNVERIFIED) | Custom sizes must have both sides divisible by 16; 1080 is not | `image_size_mode = scale_1152x2048`: generate 1152x2048 (exact 9:16), Lanczos-scale to 1080x1920. Fallback `crop_1024x1536`. |
| OpenAI image edits | model implied | The edits endpoint defaults to `gpt-image-2.5-sunburst` | Always send `model='gpt-image-2.5-flare'` |
| ElevenLabs v3 price | $0.10 / 1K chars | $0.08 / 1K chars | `price_book.speech_per_1k_chars = 0.08` |
| ElevenLabs music | `model_id music_v2` | API default is deprecated `music_v1`; `force_instrumental` exists; `seed` is not allowed with `prompt` | Always send `model_id`; send `force_instrumental=true` |
| ElevenLabs sound effects | not specified | Default `eleven_text_to_sound_v2` is deprecated; v3 supports `loop` | `sfx_model = eleven_text_to_sound_v3` |
| ElevenLabs voice design | read the reference | `POST /v1/text-to-voice/design` then `POST /v1/text-to-voice`; preview field is `audio_base_64` | |
| Anthropic structured output | `.with_structured_output(Model)` | Opus/Sonnet 5.5 reject forced `tool_choice` | `with_structured_output(Model, method="json_schema")` |
| Postgres connection | any URI | Supabase transaction pooler (6543) breaks prepared statements; direct host is IPv6-only | Session pooler on 5432; `prepare_threshold=None`; checkpointer connection uses autocommit + dict rows |
| fal queue | status IN_QUEUE / IN_PROGRESS / COMPLETED | COMPLETED also reports failures (`error`, `error_type`); webhooks may carry `payload_error` | Treat any error field as PermanentError |
| fal defaults | | Seedance defaults to 16:9 and audio on; Kling v3 defaults to audio on | Always send `aspect_ratio` and `generate_audio` |
| OpenCV | `opencv-python`, YuNet | OpenCV 5 needs `face_detection_yunet_2026may.onnx`; YuNet is MIT, SFace is Apache-2.0 | `opencv-python-headless` (no GUI libs in Docker); model files committed in `models/` |
| R2 / boto3 | | Newer boto3 may send checksum headers R2 rejects (community report, unofficial) | `Config(request_checksum_calculation='when_required', response_checksum_validation='when_required')` |
| SyncNet | | Code is MIT; licence of the pretrained weights is not stated | Ship `NullScorer` until the owner clears the weights (guide 14) |

## Model files (`models/`)
- `face_detection_yunet_2026may.onnx` sha256 `ebafce4e3c118d6554634be5c27ab333b4c047a9a8c3faf1d7cf93101c22f0f0` (MIT)
- `face_recognition_sface_2021dec.onnx` sha256 `0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79` (Apache-2.0)
- Fetched from `https://media.githubusercontent.com/media/opencv/opencv_zoo/main/models/...` (the plain `raw` URL returns a Git LFS pointer).

## Preflight notes
- fal has no documented key-check call. Preflight asks for the status of an unknown request id on `queue.fal.run`: 401/403 means a bad key, 404 means the key works. Nothing is generated.
- The shape of the ElevenLabs `/v1/models` language list was not in the docs read; preflight searches the `eleven_v3` entry for "bengali" or `'bn'`. Confirm the real shape on the first real call.

## First real calls (Phase 0, 17 Nov 2026)
- fal key accepted (404 for an unknown request id).
- `gpt-6-luna` answered through `init_chat_model("openai:gpt-6-luna")`.
- OpenAI embeddings request returned HTTP 429 "no credits remaining" on the key in use.

## Phase 3: clients built, and what the first real calls showed (17 Nov 2026)
Clients: `app/vendors/{llm,images,eleven,falmedia,falwebhook,storage,errors,fixtures}.py`, webhook route
`app/web/routes/webhooks.py`, smoke script `scripts/smoke_vendors.py`. All have dry-run branches and tests.

Real calls made:
| Call | Result |
|---|---|
| `gpt-6-luna` through `init_chat_model("openai:gpt-6-luna")`, plain text | Works |
| `gpt-6-luna` with `.with_structured_output(Model, method="json_schema", include_raw=True)` | Works; `usage_metadata` gives token counts used for the cost log |
| OpenAI embeddings and images | **Blocked: HTTP 429 "You have no credits remaining"** on the key in use. Mapped to PermanentError (not retried) |
| fal queue, Seedance 4 s 1080p silent | **Blocked: HTTP 403 "User is locked. Reason: Exhausted balance"**. Key is accepted; the account needs a top-up |
| Cloudflare R2 | First attempt failed at the egress proxy (TLS handshake). Later the same day, with `R2_BUCKET` set, **it works**: put, presigned GET (6 h, bytes match), get_to_file, delete, through `app/vendors/storage.py` and the preflight |
| Anthropic, ElevenLabs | No key in this session |

Still to record once the accounts allow it (guide section 13): output resolution and frame rate of Seedance, Kling V3,
Kling Avatar and Kling LipSync; whether fal accepts base64 data URIs for `image_url` / `audio_url` (not stated in the docs
read; the smoke script tries it); whether Kling LipSync accepts a Seedance 1080p clip (stop condition, guide 14); Bengali on
`eleven_v3`; the `/v1/models` language list shape; whether image requests at `1152x2048` are accepted.

## Webhook behaviour
- Verified with locally generated Ed25519 keys: bad signature, changed body, stale or future timestamp (over 300 s), and each
  missing header give 401; repeated deliveries change nothing; unknown request ids give 404 so fal retries (the row may not be
  saved yet; the poller is the backstop); keys are cached for 24 hours and refetched once on a failed verification (rotation).
- Not yet exercised: a real delivery from fal. It needs a public HTTPS `PUBLIC_BASE_URL`; the sandbox has none.

## Other decisions
- `R2_ENDPOINT` (full URL) is accepted instead of `R2_ACCOUNT_ID`.
- ElevenLabs voice design uses `eleven_multilingual_ttv_v2` (the API default) via config key `voice_design_model`; compare with
  `eleven_ttv_v3` in the voice test.
- `price_book` gained `sfx_per_minute` (0.12) and `stt_per_hour` (0.20) from the ElevenLabs pricing page; voice design has no
  price in the docs read and is logged at 0.

## Phase 4 (library) decisions
- **Duplicates.** `sources.file_sha256` is unique, so a skipped duplicate is stored as `<sha>:dup:<id>` with status `skipped_duplicate` and a note naming the original. A failed source releases its hash (`<sha>:failed:<id>`) so the same file can be uploaded again; unsupported or oversized files are stored as `<sha>:rejected:<id>`.
- **Chunk size.** The guide says 3,000 words. Bangla needs many more embedding tokens per word, which would exceed the 8,192-token input limit, so `chunk_words` is `{"en": 3000, "bn": 1000}`. A chapter longer than the limit is split further. A last-resort character cap also applies before embedding.
- **Analysis.** Two steps so long books fit: per-part notes and name lists (`ingest_group_words`), then pattern cards, plot summary and source card from the notes. Code rejects cards that are not 5 to 15, run over 80 words, contain a source name or term, or share 8 identical consecutive words with the source; the model gets one retry with the problems listed.
- **Bangla matching.** Python's `\w` does not treat Bangla vowel signs as word characters; matching text is normalised by Unicode category so words stay whole. Latin terms match whole words only; Bangla terms match as substrings because suffixes attach to names.
- **Alerts.** `action_started` is sent when a batch is accepted; `action_finished` (with ready, skipped and failed counts) once when its last source finishes, even if several finish at once.
- **Worker hook.** A handler may define `on_failure(job, error)`; the worker calls it after a job fails for good, so a source never stays "processing".
- **Real calls so far:** the writer model analysis (below). Embeddings are still dry-run only (OpenAI has no credit).

## Phase 5 (graph skeleton) decisions
- **Waiting and retrying.** A step is `enq_X` plus `wait_X`. A failed job is retried as a new attempt (up to `max_attempts`) in a new wait group (`...:a2`), so earlier failures never count against the retry. A repeat of the same request would be answered from the ledger, so every redo loop changes its request (`try`, `rev`, `attempt`).
- **Stale resumes.** The edge after a wait checks the resume's group against `series.waiting_group` and pauses again on a mismatch, so a stray or late resume cannot skip a step.
- **Routes come from the database.** Check nodes (`validate_*`, `likeness_check`, `pack_check`, `keyframe_check`, `plan_repairs`) make their changes atomically and the edge after them decides from what is in the database ("does any episode still need a shot list?"), so a node re-run after a crash cannot leave a stale verdict.
- **Revisions.** `rev` in a request is the number of rejections or feedback rounds at a gate; an approval never changes it, so finished steps stay finished.
- **Isolated shot failures.** Per-shot steps (keyframes, requests, clips, lip-sync) that run out of attempts mark the shot `needs_human` and the batch carries on; other steps stop the series with an alert. An episode with a flagged shot is not compiled and is listed at the gate.
- **Runner recovery.** A command left `running` by a dead runner is requeued once its advisory lock is free. The runner then reads the checkpoint: a pending pause gets the resume, a run cut off mid-way carries on, a finished run is ignored.
- **Added steps** the guide implies but does not list: `enq_placement` (the placement plan needs the beat sheet first), `enq_emotion_groups` (before the pack images), and `enq_audio_tags` / `enq_tts` (the guide's `enq_dialogue`: tags first, then speech).
- **Notes** the graph keeps (reviewer notes, validation errors, retry counts) are rows in `audit_log` with action `note:<key>`; the schema has no other place for them.
- **Dry-run stubs** (`app/jobs/handlers/dryrun_stubs.py`) fake every kind that has no real handler. They register only when `DRY_RUN=1`. A stub production uses `dryrun_episode_count` episodes and ten shots per episode (five speaking, three lines each) so the real checks (8 to 12 shots, runtime 75 to 90 s) pass honestly.
- **Not done yet, by design:** the per-failure repair table (phase 9: `plan_repairs` resets any failed shot to a fresh keyframe for now), the full feedback flow and its pages (phase 10: `apply_feedback` handles the categories but has no route), the script redo when runtime is outside 75 to 90 s (phase 8: it is recorded as a failed `runtime` check and shown at the gate).
- **Face module** (`app/qa/face.py`) verified on a real photo with OpenCV 5: one face found, 128-number vector, a downscaled copy still matches at 0.96. The photo is not in the repo; tests replace face detection.

## Real Anthropic calls (17 Nov 2026)
- Preflight: `claude-opus-5-5`, `claude-sonnet-5-5` and `claude-haiku-5-5` all answered with the key from `MICRODRAMA_ANTHROPIC_API_KEY`.
- Source analysis on a 3-chapter original story, role `writer` (Sonnet 5.5): two calls, 22 s, $0.027. `with_structured_output(..., method="json_schema", include_raw=True)` returned valid `GroupAnalysis` and `SourceAnalysis` objects first time; the code checks passed (10 pattern cards, none naming a character or place, 179-word plot summary). Names came back with Latin and Bangla forms (for example Kabir / কবীর). First names and full names are listed as separate blocklist terms.

## Open-source image backend for tests (`IMAGE_BACKEND=local_sd`)
Added because the OpenAI image account has no credit. **Tests and development only; never the production default.**
- **Model:** `stabilityai/sd-turbo` through `diffusers`, CPU, one step. Licence: Stability AI Community License (free for research, non-commercial and limited commercial use; commercial use needs registration with Stability and has a revenue ceiling). Install with `pip install -r requirements-local-images.txt` (not in the Docker image). The model (about 2.5 GB) downloads from Hugging Face on first use.
- **Speed on 4 CPU cores:** about 25 s to load once per process, then about 13 to 20 s per image. Memory about 5 GB.
- **1080x1920:** the model is trained on squares and a tall canvas stacks duplicate faces (the detector counted two). It generates at 512x512 and the picture is placed full-width in the middle of a 9:16 canvas over a blurred, enlarged copy of itself.
- **References:** the first reference (its middle square) is the starting point of an image-to-image run. This keeps the person roughly the same; it is not identity guidance. Only one reference is used.
- **Switch:** `IMAGE_BACKEND=local_sd` also applies under `DRY_RUN=1` (it costs nothing). The tests clear it, so they always use fixtures.
- **Embeddings are not covered** (OpenAI embeddings still need credit).

First real runs (17 Nov 2026), through `images.generate_image`:
| Comparison (SFace cosine) | Score | Rule |
|---|---|---|
| master vs an image-to-image variation of her | 0.57 | pack match needs at least 0.40: passes |
| master vs a real reference photo | 0.22 | likeness needs under 0.30: passes |
| master vs a different generated person (older man) | **0.35** | face match needs at least 0.36 |

The last row matters: two different people can score about as high as the keyframe face-match threshold, so that check separates characters only weakly on stylised faces. Calibrate `qa_thresholds` on the pilot (the guide already asks for this) and consider a margin between "same person" and "other characters in the cast" rather than a single floor.

## Phase 6 (story stage) decisions
- **Real handlers** for `llm_bible`, `llm_beats`, `llm_placement_plan`, `llm_script`, `llm_continuity`, `llm_wardrobe`, `llm_originality` (`app/jobs/handlers/story_handlers.py`, logic in `app/stages/story.py` and `originality.py`). In DRY_RUN the same code runs: `llm.complete(fixture=...)` returns a schema-valid fixture (`story_fixtures.py`) and the real validators and database writes still execute. The Phase 5 stand-ins for these kinds are no longer used.
- **Free-form dicts return empty from Claude.** Tested for real: a `dict[str, str]` field (`EpisodeBeat.handoff`) is accepted by the API but comes back `{}`. The model is asked for a list of `{code, state}` (and `{episode, scene}` for the wardrobe) and the result is converted to the guide's shapes.
- **Output limits.** `llm_max_tokens` (config) sets a limit per role. ChatAnthropic's own default is 128,000 tokens, too high for a non-streaming call.
- **Prompt caching.** Stage instructions, Story Bible JSON and series summary form one identical system prefix (marked cacheable); the per-call material and reviewer notes go in the user message (guide 9.2 order).
- **Beats in chunks of 15 episodes**, each told the last four beats. A chunk is retried up to three times with the errors fed back; a model that stops early keeps its valid start and is asked only for the remainder (seen for real: it returned 12 of 15). The graph's own check still validates the whole sheet and redoes the step at most twice.
- **Retries show the model what went wrong.** A failed attempt's error is stored on the job; the next attempt's prompt lists it ("Your previous attempt was rejected for these problems"). Gate 2 reviewer notes are added too.
- **Ranges are config:** `episode_count_range` [45, 50]; tests lower the minimum to keep runs fast.
- **Originality** (`app/stages/originality.py`): blocklist (every script line, action and beat); wording (8 identical words in a row, whole corpus streamed once, same language); similarity (nearest chunk by cosine, over `originality_cosine_max`, same language, pinned lore version, own story included); plot (the model, any language, top five sources). Failing episodes get ONE rewrite inside the originality job; `same_story` is only reported. The report is a `qa_results` row (`check_name = 'originality'`) shown on the review page.
- **Gate 2 pages:** `GET /productions/{id}/review/story/{summary,cast,script}` (three sections, each with hand edits and regeneration from feedback; see docs/STORY_GATES.md).
- **Open-source embeddings for tests** (`EMBEDDING_BACKEND=local`): all-MiniLM-L6-v2, 384 numbers zero-padded to 1536 (padding keeps cosine similarity). English only; vectors must not be mixed with OpenAI ones in one database. Tests clear it.

## Real story-stage run (17 Nov 2026, Claude Sonnet 5.5, Bangla, `scripts/smoke_story.py`)
A library source (short English story, analysed by the model) and a new Bangla series, run through the real handlers with local embeddings.
| Stage | Time | Cost | Result |
|---|---|---|---|
| Library source analysis | n/a | $0.039 | 3 chunks, 11 pattern cards, 12 blocklist terms |
| Story bible | 62 s | $0.073 | passed first time: 45 episodes, 8 characters, 7 sets |
| Beat sheet (45 episodes, 3 chunks) | **632 s** | **$0.891** | valid; one chunk first came back 3 episodes short and was handled per chunk |
| Script, episode 1 | 62 s | $0.056 | attempt 1 estimated at 60 s (rejected), attempt 2 passed with the error shown to the model |
| Script, episode 2 | 35 s | $0.064 | passed first time (Bangla lines, 20 words or fewer) |
| Continuity (2 scripts) | 11 s | $0.027 | |
| Wardrobe | 11 s | $0.032 | scene coverage validated |
| Originality | 10 s | $0.012 | passed; the plot comparison noted shared motifs and judged it a different story |

- **Cost and time of a whole story stage** extrapolate to roughly $4 to $5 (bible 0.07, beats 0.9, 45 scripts at about 0.06 each, then continuity, wardrobe, originality over all scripts) and 25 to 40 minutes, mostly the beat sheet and scripts. Costs are computed from token counts without the prompt-cache discount, so they overstate slightly. The guide's batch API would roughly halve the script cost (phase 13).
- Everything the model returned passed through the real validators and the same persistence code as the dry run.
- A script's own length estimate often lands just outside 75 to 90 s; the retry with the error shown fixes it. Expect about one script in a few to need a second attempt.

## Phase 7 (look stage) decisions
- **Real handlers** (`app/jobs/handlers/look_handlers.py`, logic in `app/stages/look.py`): trait sheet (vision, role writer), voice profile (writer), emotion groups and line tags (role copy, `gpt-6-luna`), master portrait, pack images, set plates, ambience and voice design. Dry run executes the same code on fixtures; a dry-run master with no detectable face uses a deterministic stand-in vector so the likeness loop is still exercised.
- **Reference order for masters:** the reference photo goes first on tries 1 and 2 and is left out on try 3 (guide 8.5/9.5 read together: twice at most, the second regeneration without the photo). With the OpenAI edits endpoint order is irrelevant; the local backend uses only the first image.
- **Review images** are the clean image plus a Pillow caption bar (name and tags); clean images carry no text. Both are stored (`_review.png`, `_clean.png`) and tested pixel for pixel.
- **Media route** `GET /media/{series_id}/{path}`: login required, any active member may view; it redirects to a one-hour presigned R2 URL (or serves the local test store) and refuses `..` paths and unknown series.
- **Gate 3 page** `GET /productions/{id}/review/look`: reference photo beside each master with the likeness score (flagged if it stayed too similar), pack images, voice sample player with the sample line, set plates and ambience, and a "redo" checkbox per asset. Approving posts the current voice of each speaking character; ticked assets plus "reject" redo exactly those.
- **Image media type:** the model wrapper now labels images with their real type (found by the first bytes); Claude rejected a JPEG labelled PNG in the first real vision call. Intake converts references to PNG, so the pipeline itself was unaffected.
- **Open-source stand-ins** are documented separately in `docs/OPEN_SOURCE_TEST_SUBSTITUTES.md`.

### Real look-stage run (17 Nov 2026; Claude and gpt-6-luna real, images and voices from the open-source backends)
| Step | Time | Cost | Result |
|---|---|---|---|
| Trait sheet (Claude, from a real photo) | 7 s | $0.004 | a faithful 55-word description; no names |
| Voice profile x2 (Claude) | 5 s each | $0.005 each | valid, distinct descriptions |
| Emotion groups x2 (`gpt-6-luna`) | 2 to 4 s | $0.0001 | every emotion grouped (for example "defiant" under anger) |
| Master portraits x2 (local SD) | 14 to 23 s | free | one face each; Lead 1 vs the photo scored 0.36 (limit 0.30: it would be regenerated) |
| Pack images (turnaround, expression, wardrobe) | 19 s each | free | match to master 0.63, 0.66, 0.74 (floor 0.40) |
| Line-up, set plate, ambience, voice design x2 | 4 to 19 s | free | all written; review bars show the right names and tags |
Whole stage about 3 minutes and $0.015 for this slice. With the real image and voice APIs the cost is dominated by images (about 25 per lead character).

### Phase 7 adjustment: sheets follow the plan, limited backends skip sheets
- `look.pack_prompt`: turnaround, wardrobe and pose are full body head to toe; expression is a tight face close-up; all reference the prime portrait.
- `images.unsupported_pack_kinds()` (env `SKIP_PACK_KINDS`, `local_sd` default list) filters `work.pack_items`; `pack_check` writes `note:pack_skipped`; Gate 3 page shows the notice.
- Intake rejects `bn` when `VOICE_BACKEND=local`.

## Phase 8 decisions (build one episode)
- Shot list: role `director`, schemas in `app/models/shots.py` (`est_seconds` added per guide 10). The 30 nearest camera setups are retrieved by embedding and exclude any that avoid `kling_v3_pro` (the likely tier A/B2 model). New setups are inserted once, with an embedding, origin series and genre. `emotion_group` is added to the stored spec from the speaker's `characters.emotion_groups` map (falls back to `calm`) so the keyframe cache key and the expression reference can use it.
- Wardrobe check: a shot's outfit must exist for that character and, where the wardrobe plan covers (episode, scene) for them, must equal the planned outfit.
- Keyframe references: master portrait, the outfit image, the speaker's expression image for the emotion group, the set plate. A kind that does not exist (sheets skipped by a limited image backend) is left out, so the master portrait alone is enough. The face pre-check (`keyframe_face`, threshold = `face_match_min` 0.36) is recorded as a precheck row; it only fails the job when the image backend can hold an identity (not `local_sd`). A shot with no detectable face passes with `{no_face: true}`. One internal retry, then PermanentError (the graph retries as a new attempt).
- Shot request: role `compiler`; the prompt rules are checked in code (ending phrases, line text present, no character names or codes, no brand name, no on-screen-text words, one sentence for B1, at most 1,500 characters). Spoken line text is exempt from the name check. The ids of the learned rules used are returned in the job result as `rules_used` for Phase 9 to credit.
- Shot audio: B1 builds it at video submit with T = planned; B2 and C build it at lip-sync submit with T = the probed length of the raw clip (equals render_duration in practice, and always equals the video). The compile rebuilds it locally with T = max(planned, 2 s) and trims to planned.
- Durations: a B1 shot with dialogue is stretched to at least 2.0 s, because the Kling audio limit is 2 s (guide 10.3 asserts it) and a 1.2 s line plus pads is only 1.8 s. This is the one deviation from guide 10.2.
- Compile: per-shot video is trimmed and scaled/padded as in 10.6, and a clip shorter than planned holds its last frame (`tpad`) so audio and video lengths stay equal. Scripted sound effects are not generated yet (`sfx_effect` is still a stub), so speaking shots get speech plus ambience only.
- Captions: the guide's "offset of the line inside the shot audio" already includes pad_head, so it is not added twice. When the respelled text and the original have different word counts, word timings are mapped by position. Frame-grab test confirms Bangla conjuncts render with Noto Sans Bengali.
- `FAST_COMPILE=1` (set by `tests/conftest.py`, honoured only under DRY_RUN) makes graph tests use the quick stub compile; `tests/test_phase8.py` turns it off and runs the real compile. `FFMPEG_PRESET` overrides the x264 preset (default medium).

## Phase 9 decisions (QA, repairs, learning)
- **Lip-sync scorer: NullScorer shipped.** The SyncNet reference code is MIT but the licence of its pretrained weights is not stated (checked at planning time), so the licence condition of guide 11.2 is not met; CPU speed was therefore not evaluated. Every speaking shot's `lipsync` check is recorded as failed with category `unscored`, never auto-repaired, and listed in the episode's `lipsync_review` row ("judged by people at the gates"). A scorer can be added with `app/qa/lipsync.set_scorer()`; LatentSync's SyncNet (Apache-2.0) is the candidate to ask the owner about.
- **QA rows are kept per render attempt** (`detail.attempts`, `detail.sync_attempts`), so a failure that was repaired stays on record and the learn step can write a rule from it; re-checking the same attempt (after a clipping repair) replaces that attempt's rows. `repair.failures()` reads the newest attempt of the newest round.
- **Repairs** (`app/qa/repair.py`, `plan_repairs`): the table in guide 11.5, earliest stage wins when several checks fail. Rounds: repairs run while `round < 3`, so at most three repair passes; the loop also ends when nothing was reset. A shot that fails with `attempts = 2` on the main model switches to the fallback route (`fallback_used`, `attempts = 3`, render duration recomputed for the fallback method); `attempts >= 3` becomes `needs_human`. A shot that is still failing when the rounds run out stays `qa_failed` and is listed at the gate. Clipping: speech gain goes down 3 dB per repair (stored as `spec.audio_gain_db`, applied by the compile), and a shot still too loud at -9 dB becomes `needs_human`.
- **Fallback routing** is `routing.method_tier()`: A -> Kling V3 (audio on), B1 -> the B2 method (Seedance silent clip + lip-sync), B2 -> Kling V3 audio off + lip-sync, C -> Seedance (+ lip-sync with speech). Requests, costs, lip-sync need and the shot request's model key all use it.
- **Dry-run:** face matching is recorded as `{dry_run: true}` (fixture clips have no faces to match) and the four frame grabs are skipped, since the fixture vision answer ignores images. Real runs extract the frames at 10/35/65/90 %.
- **Episode QA:** runtime, hook (is_hook and planned <= 4 s), cliffhanger, loudness (ebur128 integrated, -16 LUFS +-1.5), continuity (contact sheet, role `vision_qa`) and captions (every word of every line covered, no overlaps; the caption chunk end is now clamped to the next chunk's start). Episode-level failures are not auto-repaired. After the learn step all compiled episodes become `qa_passed`; flagged shots stay listed.
- **Learned rules:** `llm_rule` (role `rule_writer`, at most 25 words) -> de-duplicated by embedding (cosine >= 0.88 increments `hits`) per model key. `llm_shot_request` adds `hits` when it reads rules, returns their ids as `rule_ids`, and the learn step adds a `win` for each when the shot passed QA on its first attempt (`attempts = 0` and `sync_attempts = 0`). Retirement: `python -m scripts.retire_rules` (hits >= 20 and wins/hits < 0.5).
- **Camera library:** the guide's schema has only `uses` and `passes` per setup, so the per-model pass rate for `avoid_models` (>= 10 uses on one model key, first-attempt pass rate < 0.5) is derived from the `shots` table instead of stored. Counters are updated once per shot (`spec.learn_counted`), so running the learn step again never double counts. The first wording that passes on a model key is saved in `prompt_by_model`.

## ElevenLabs key check (18 Nov 2026)
- The saved key authenticates and has the generation permissions (dialogue, music, sound effects, voice design, voice create and speech-to-text all passed authentication and returned a body-validation 422), but it **lacks the read permissions** `models_read`, `voices_read`, `user_read` and `speech_history_read`. `scripts/preflight.py` therefore proves the key with a free 422 probe and says plainly that Bengali on `eleven_v3` is not verified.
- The account is on the **free plan**: a real speech call with a library voice returned HTTP 402 `paid_plan_required`, and voice design / saving a voice returned HTTP 403 `feature_not_available` ("Creating a voice through the API is only available on a paid plan"). **No real ElevenLabs speech, voice or (probably) music call can run until the plan is upgraded.** The Bengali stop condition of guide section 14 therefore stays unchecked. Local test voices (`VOICE_BACKEND=local`) keep working for English.

## Phase 10 decisions (decisions and money)
- **Feedback** (`app/feedback.py`): `Episode N (MM:SS-MM:SS)` plus a note, validated (compiled, start < end, end <= runtime), mapped to the shots of the episode's latest cut whose `edit_entries` strictly overlap the range (a shot that only touches the boundary is not included), classified by `llm_feedback_classify` (role copy; the dry-run fixture is keyword-based), editable and confirmed by a person, then sent with decision `feedback`. Pilot feedback is limited to `pilot_rework_rounds` (1); a recompile ("reassemble", notes `reassemble`) is not counted as a rework round. At Gate 5 there is no limit.
- **Rework** (`apply_feedback`): the guide's table. The feedback id is stored on the shot (`spec.feedback_id`) and added to every job request so ledger keys are new (a reworked shot never uses the keyframe cache). A voice change re-fits durations (episode goes back to `shots_planned`) and passes the note to the audio-tag prompt. Sound and caption rebuild only in the compile. An episode reworked at Gate 5 that belongs to the pilot batch joins the current batch (its rework spend is counted against the full budget). Items become `fixed` (with an alert to the author) when the episode passes QA again.
- **Money:** `POST /productions/{id}/budget` approves an amount (positive dollars) or declines (audit row, series stays held). The 100% / 125% logic is the Phase 2 code. The Gate 4 projection is pilot video spend per pilot second times the planned seconds of the remaining episodes (82.5 s each until measured).
- **Live updates:** `GET /events?series=id,id` polls every 2 s for new alerts and for changes of `series.updated_at` (every job status change bumps it), sending `alert` and `progress` events; pages reload on `progress` unless a form has focus. Alerts that existed when the stream opened are not replayed.
- **Pages:** dashboard (waiting strip + table), production page (stage tracker, episode grid, spend bar with marks at 100% and 125%, activity feed), episode review page (player with Mark range, QA report, feedback list, projection, continue/discard/approve, reassemble), alerts list with unread count in the header.

## Lip-sync fallback (18 to 19 Nov 2026)
- `fal-ai/latentsync` (the open-source LatentSync on fal) is the fallback lip-sync engine, as the owner approved. Input fields read from fal's page: `video_url`, `audio_url`, `guidance_scale` (default 1), `seed`, `loop_mode`, `enable_safety_checker`; output `video.url`. Price: $0.20 per video up to 40 s, $0.005 per second above (price_book `video.latentsync`).
- Routing (`routing.lipsync_engine`, config `lipsync_fallback`, `none` turns it off): Kling LipSync first; LatentSync for the redo after a failed lip-sync check (`sync_attempts >= 1`) and for any retry after a Kling lip-sync job failed on that shot (covers Kling refusing a Seedance clip). The endpoint is part of the job request, so the ledger key is new. LatentSync gets its own limit check (video up to 40 s, audio and video lengths equal); the Kling limits (2 to 10 s, 720 to 1920 px) are not applied to it. Existing databases need `python -m scripts.seed_config` to pick up the new price and config key.
- ElevenLabs (19 Nov): after the permission change `models_read` works and `eleven_v3` / `eleven_v4` list Bengali (`bn`), so the Bengali stop condition of guide section 14 is cleared. The account is still on the free plan: library voices (HTTP 402) and voice design (403) are not available through the API until it is upgraded.

## Phase 11 decisions (ad placement): REDONE 19 Nov 2026
The first Phase 11 built full-frame inserts (an in-stream-ad style). The owner corrected this: the brand's real product must appear INSIDE the generated scene (for example a character
using a Vaseline lip balm), drawn by the video model, with the brand assets kept original. The full-frame insert code was removed. The design, the layers that put the product into prompts,
the checks and the limits are in `docs/AD_PLACEMENT.md`. Decisions worth recording here:
- **Model:** brand shots use `bytedance/seedance-2.0/reference-to-video` on fal (schema read from fal's page: `prompt`, `image_urls` up to 9 with `@Image1` tags, `resolution` 480p/720p/1080p/4k,
  `duration` 4 to 15 s, `aspect_ratio`, `generate_audio`, `bitrate_mode`, output `video.url` and `seed`). We send the keyframe plus the real product photos and logo (3 to 5 images, the
  range the prompt guides recommend), 1080p, 9:16, high bitrate. Price in `price_book.video.seedance_2_0_ref`: $0.3024/s at 720p and $0.682/s at 1080p (fal, Nov 2026), so a 5 s brand shot is about
  $3.40 per attempt. Repeated redraws can pass the 125% budget hold; that is expected and the owner approves more. Kling V3 Pro is the model for ordinary shots (Seedance 1.5 Pro, used before, was removed from fal).
- **No fallback model for brand shots** (a different model is a different, unapproved look): the ladder is redraw the keyframe and the clip three times with stricter motion each time, then `needs_human`.
- **Checks:** `brand_fidelity` (shot level, role `vision_qa_strong`, decision and label comparison in code: label lines must match the printed text at 85% similarity per line and 75% of the lines),
  the same check on the keyframe before it is used, and `qa_brand` at episode level (`placement_count`, `exposure` against the brief's minimum seconds, `exclusions`, `claims`).
  The seconds the product is visible are estimated from four frames; this is an estimate for the report, not a measurement.
- **Human sign-off:** every visual placement is approved or rejected by a person against the real assets; a rejection becomes a confirmed `brand` feedback item; Gate 5 approval is refused until all are approved. An approval is cleared when the shot is rendered again.
- **Untrusted brand text:** typed fields are cleaned and length-limited at intake, handed to models only inside `<<<... (data)>>>` blocks, and never reach a video or image prompt except through the product sheet (validated: no brand name or printed text) and the compiler's one action sentence (validated: one sentence, no brand, product or label text, no `@` tags, no character names).
- **Not verified:** whether fal/ByteDance moderation accepts real brand logos, and how well Seedance 2.0 keeps real label text. A real smoke test (one 4 s 720p brand shot, about $1.20) is needed before the pilot. Compositing the real label pixels onto a generated product is not built.
- **Migration 0003** adds the brand pack columns, `brand_assets.view`, the new placement kinds and approval columns; `0002` (brand colour, product_full) is superseded but kept.

## Phase 12 decisions (delivery and hardening)
- **Master:** `ffmpeg_master` joins the episodes' final files in order with the concat demuxer and stream copy (no re-encode; all episodes are encoded the same way) and refuses a result whose length does not match the sum of the episodes.
- **Marketing copy:** `llm_marketing` (role copy) per episode: title (60 characters), teaser (200), 2 to 3 hooks, 3 to 6 hashtags, in the series language, stored as JSON under `delivery/marketing/`. For an ad drama the client's forbidden claims go to the model as a data block and the output is rejected if it uses one.
- **Delivery page** `/productions/{id}/delivery` (any signed-in user): master with a player, each episode's video, subtitle file and marketing copy, the cost report (`/delivery/cost.csv`: spend by vendor and model, by episode, the video budget, a note that video spend is an estimate until compared with the fal invoice), the QA report (`/delivery/qa.csv`: the newest result per check, with the lip-sync "no scorer: judged by people" note and any flagged shots) and, for an ad drama, the placement report.
- **Retention** (`python -m scripts.retention [--dry-run]`, a daily `retention` service in docker-compose): deletes `raw_aN.mp4` and `synced_aN.mp4` clips older than `raw_retention_days` (30) in productions that have ended (done, discarded, failed). It never deletes a clip a shot uses as its final clip, finished episodes, subtitles, audio, keyframes, brand assets, the master or anything in a running production. Storage gained `list_objects` and `delete`.
- **Structured logs** (`app/logging_setup.py`): one JSON object per line (ts, level, logger, message, series_id, job_id, kind, vendor, duration_ms), set up in the worker, poller, runner and web processes. Fields named like headers or keys are dropped, and bearer tokens, API keys (including fal's `id:secret`), cookies and presigned-URL signatures are scrubbed from messages and exceptions. httpx, urllib3 and botocore are held at WARNING because their lines carry headers and signed URLs.
- **Crash safety:** a worker killed with SIGKILL mid-job leaves its job `running`; the poller requeues it after the stale limit (15 minutes) and a healthy worker finishes it; the finished wait group then produces exactly one resume. Three dry-run productions run together to done with no shared files, jobs or costs.


## Images and embeddings moved to fal (Nov 2026)
Read from fal's pages on 20 to 22 Nov 2026 (no key or credit was available to call them). Full summary and prices: `docs/IMAGE_MODELS.md`.
- **GPT Image 2.5 Flare on fal:** `openai/gpt-image-2.5/flare/edit` (`image_urls`, up to 16) and `.../text-to-image`. Inputs: `prompt`, `image_size` (preset, or an object `{width, height}`: both multiples of 16, long edge at most 3840, ratio at most 3:1, 655,360 to 8,294,400 pixels), `quality` (auto, low, medium, high, xhigh, max; default high), `num_images`, `output_format`, `background`, `enable_safety_checker`. Output: `images[].url, width, height`. Prices (1024×1536 edit): low $0.0131, medium $0.0186, high $0.0495; text-only is cheaper.
- **Nano Banana Pro on fal:** `fal-ai/nano-banana-pro/edit` (`image_urls`; total references including `context` images limited to 14) and `fal-ai/nano-banana-pro`. Inputs: `prompt`, `aspect_ratio` (includes `9:16`), `resolution` (1K, 2K, 4K), `output_format`, `num_images`, `safety_tolerance` (1 strict to 6 loose, default 4), `limit_generations`, `thinking_level` (high only). $0.15 per image; 4K is charged double. Output size at 2K for 9:16 is not published: record it from the first call.
- **Embeddings on fal:** `openrouter/router/openai/v1/embeddings`, an OpenAI-format pass-through to OpenRouter (request body `{model, input}`; response `data[].embedding`, `usage` replaced by fal's accounting incl. `cost`). Model string used: `openai/text-embedding-3-small`. fal's schema for it is untyped, so field behaviour follows OpenRouter's docs; batch and rate limits are not documented on fal's page (the client sends 64 texts per request).
- **Client:** `fal_client.subscribe(endpoint, arguments=..., interval=2.0, client_timeout=300)` (blocking; image jobs run inside a worker, so no webhook is used). References are sent as JPEG data URIs scaled to 1600 px on the long edge.
- **Unverified until a real call:** quality of identity and label text per model, content-check behaviour on real faces and logos, Nano Banana Pro's 2K portrait size, fal's embedding limits.


## fal endpoint check, 22 Nov 2026 (what the app calls, and whether fal still serves it)
Read from each model's page on fal (no key or credit was available to call them). **Seedance 1.5 Pro was removed from fal on 11 Nov 2026** ("API requests are no longer supported"); the app no longer uses it.

| Used for | Endpoint | Status | Price on fal |
|---|---|---|---|
| Tiers A, B2, C (main) | `fal-ai/kling-video/v3/pro/image-to-video` | active | $0.112 per second silent, $0.168 with audio |
| Tier B1 (close-up speaker) | `fal-ai/kling-video/ai-avatar/v2/pro` | active | $0.115 per second of audio |
| Lip-sync (main) | `fal-ai/kling-video/lipsync/audio-to-video` | active (video 2 to 10 s, 720 to 1920 px) | $0.014 per second, in 5-second steps |
| Lip-sync (fallback) | `fal-ai/latentsync` | active | $0.20 up to 40 s |
| Fallback for A, B2, C | `bytedance/seedance-2.0/image-to-video` | active | $0.682 per second at 1080p (page also shows $0.3024 at 720p; fast tier `.../fast/image-to-video` $0.2419 at 720p) |
| Brand shots | `bytedance/seedance-2.0/reference-to-video` | active (up to 9 images, 4 to 15 s) | $0.682 per second at 1080p |
| Images | `openai/gpt-image-2.5/flare/edit` and `/text-to-image` | active | see `docs/IMAGE_MODELS.md` |
| Images | `fal-ai/nano-banana-pro/edit` and `fal-ai/nano-banana-pro` | active | $0.15 |
| Embeddings | `openrouter/router/openai/v1/embeddings` | active | per token |
Replaced: `fal-ai/bytedance/seedance/v1.5/pro/image-to-video` (removed). Seedance 2.5 exists but only at 480p and 720p, so it cannot make the 1080-wide clips the app requires.

- **Kling V3 Pro request:** `prompt`, `start_image_url`, `duration` as a string "3" to "15", `generate_audio`, optional `end_image_url`, `negative_prompt`, `cfg_scale`, `multi_prompt`, `elements`. There is no `camera_fixed`, `aspect_ratio` or `resolution` (the output follows the start frame): the app says "The camera does not move." in the prompt instead. Native audio supports Chinese and English only; the app uses it only for shots with no speech. The page does not state the output resolution or frame rate: record them from the first clip (`smoke_vendors.py --steps kling`). Stop and ask if it is under 1080 px wide.
- **Seedance 2.0 image-to-video request:** `prompt`, `image_url`, `resolution` (480p, 720p, 1080p), `duration` ("auto" or "4" to "15"), `aspect_ratio` (includes 9:16), `generate_audio`, `seed`, `end_image_url`. Audio is included in the price whether or not it is generated.
- **Routing now:** A and C use Kling V3 with audio on only when nobody speaks; B2 and C shots that speak are Kling V3 without audio, then lip-sync; after two failed attempts A, B2 and C use method S (Seedance 2.0 at 1080p, then lip-sync when they speak); B1's fallback is a silent Kling clip plus lip-sync.

## Higgsfield (video), 23 Nov 2026

Read from docs.higgsfield.ai and open.higgsfield.ai, and checked with Higgsfield's free `POST /estimate/{model_id}` on all 104 model ids in the catalog (every id exists; 91 return a price, the other 13
return HTTP 400 for a missing required field of my minimal test body). Full reference and settings: `docs/HIGGSFIELD.md`.

- **Auth and flow:** `Authorization: Key KEY_ID:KEY_SECRET`; `POST https://api.higgsfield.ai/{model_id}` returns `request_id`, `status_url`, `cancel_url`; poll `GET /requests/{id}/status` until `completed`, `failed`, `nsfw` or `canceled`; the output is `video.url`. An `Idempotency-Key` header makes a retried submit safe. Failed and `nsfw` requests are not charged. Outputs are kept 7 days.
- **Inputs:** public https URLs only (data URIs and `asset://` are rejected). `POST /files/generate-upload-url` gives a presigned upload (jpeg, png, webp, gif, wav, mp4).
- **Empty balance:** HTTP 403 `{"detail": "not_enough_credits"}` (seen on the unfunded account). Queue full: 429 `account_queue_full` with `Retry-After`; nothing is charged.
- **Concurrency:** 2 for a new account, 10 at $25 added in the last 28 days, 20 at $100, 40 at $1,000 (pricing page; the landing page's "20 per key" is not what the pricing page says).
- **Kling 4.0 image-to-video** (`kling-video/v4.0/image-to-video`): `image_url` (required first frame), `prompt`, `image_urls` (up to 8 middle frames), `end_image_url`, `duration` 3 to 30, `resolution` 720p or 1080p. No `aspect_ratio` and no sound field.
- **Kling 3.0 Pro image-to-video:** `image_url`, `prompt` (2,500 characters at most), `duration` 3 to 15, `sound` on or off (default on), `last_image_url`, `cfg_scale`, `multi_shots` and `multi_prompt` (1 to 6 shots), `elements`. No `aspect_ratio` or `resolution`.
- **Seedance 2.0:** image-to-video takes `image_url`, `prompt`, `duration` 4 to 15, `resolution` 480p to 4k, `generate_audio`, `end_image_url` (no seed). Reference-to-video takes `image_urls` (up to 9), `audio_urls` (up to 3), `video_urls`, `aspect_ratio`, the same resolutions and duration.
- **Not offered:** Kling Avatar, Kling LipSync, LatentSync, Nano Banana Pro, standalone GPT Image (it exists as Marketing Studio Image 2.5 Flare, `marketing-studio/image/flare`, up to 16 references, not wired in), embeddings, any voice or audio model.
- **Soul and Soul ID** (not used): Soul ID locks one person's face, trained from 1 to 100 images ($2.50), per model family; Soul 2 takes one Soul ID and at most one reference image per call.
- Prices (estimate endpoint, USD per output second): Kling 4.0 0.1257 (720p) and 0.1879 (1080p); Kling 3.0 Pro 0.0962 (1080p, sound off); Kling 3.0 Standard 0.0714 (720p); Seedance 2.0 0.0804, 0.1735, 0.4293 (480p, 720p, 1080p).


## Happy Wan and MAGI-2 on Higgsfield, 10 Dec 2026 (replace Kling 4.0 and Kling 3.0 Pro)

Read from the model pages on open.higgsfield.ai (API reference and playground). No clip was generated (no credit). The free estimate endpoint was called on 10 Dec 2026: Happy Wan returned its price description (480p $0.05, 720p $0.10, 1080p $0.20 per second); MAGI-2 returned `model_unavailable`.

- **Happy Wan image-to-video** (`alibaba/happy-wan/image-to-video`, Alibaba): `prompt` (1 to 25,000 characters, required), `image_url` and/or `end_image_url` (at least one), `duration` integer 2 to 45 (no automatic `-1`), `resolution` 480p/720p/1080p (default 1080p), `aspect_ratio` auto/21:9/16:9/4:3/1:1/3:4/9:16 (default auto), `generate_audio` (default true), `mode` fixed to `i2v` (omit). No seed. Price per output second 0.05 / 0.10 / 0.20, the same with or without sound. We send `9:16` explicitly. There is also a Happy Wan **Prime** (0.068 to 0.28 per second, not used).
- **MAGI-2 image-to-video** (`sand/magi-2/image-to-video`, Sand AI): `image_url` (required, start frame), `end_image_url`, `prompt` (1 to 15,000), `duration` 4 to 30 (default 5), `resolution` **1080p only**, `aspect_ratio` 21:9/16:9/4:3/1:1/3:4/9:16 (**default 16:9**: always send it), `generate_audio` (default true), `seed` 0 to 4294967295. USD 0.08 per second, sound included. **One generation at a time per account across its three modes** (text, image, reference); further requests wait in Higgsfield's queue. Reference inputs (image under 30 MB, video MP4/MOV up to 200 MB and 2 to 30 s, audio up to 15 MB) must be public https URLs. The model page shows "Contact Sales"; an earlier attempt returned `model_unavailable`, which the client now maps to `ModelUnavailable` (the clip fails over to fal).
- Differences from the Kling models they replace: tier A costs more at 1080p (0.20 against 0.1879); MAGI-2 has no 720p, so no draft tier (pilot clips are final); minimum clip lengths are 2 s (Happy Wan) and 4 s (MAGI-2), so `render_seconds` for tier C is now 4 (was 3); the prompt limits are far larger than Kling 3.0's 2,500 characters (fal's Kling V3 Pro, used on failover, still has 2,500: the app cuts there).


## ElevenLabs speech tags (read 9 Dec 2026, docs and blog; nothing here was run against the real API)

- Eleven v3 and v4 **do not support SSML `<break>`**. Pauses come from ellipses, dashes, line breaks and the `[pause]` tag; too many break tags in one generation make the voice speed up or add artefacts.
- Audio tags are inline `[square brackets]` read as performance direction: `[laughs]`, `[laughs harder]`, `[starts laughing]`, `[wheezing]`, `[whispers]`, `[sighs]`, `[exhales]`, `[sarcastic]`, `[curious]`, `[excited]`, `[crying]`, `[snorts]`, `[mischievously]`, `[swallows]`, `[gulps]`, `[frustrated sigh]`, `[giggles]`, `[gasps]`, `[clears throat]`, `[pause]`, `[rushed]`, `[drawn out]`, `[worried]`, `[dismissive]`, `[sympathetic]`, `[reassuring]`, `[warmly]`, `[delighted]`; sound effects and accents (`[gunshot]`, `[applause]`, `[strong X accent]`) also exist but are not used in dialogue.
- A tag can be read aloud as text when the voice does not match the delivery (for example a soft voice asked to `[shout]`); "choose a voice with a wide emotional range for tag-heavy scripts". Capitalisation adds emphasis; ellipses add pause and weight.
- Unverified here: whether Bengali responds to tags, whether the with-timestamps alignment returns the bracket characters, `stability`/`voice_settings` (none are sent). See docs/SPEECH_ELEMENTS.md.

## VOSU (video), 14 to 15 Dec 2026: Happy Wan and MAGI-2 move off Higgsfield

- VOSU has no REST API and no API key; its programmatic interface is the OAuth-protected MCP server `https://vosu.ai/mcp` (401 without a token).
  OAuth metadata (`https://vosu.ai/.well-known/oauth-authorization-server`): `authorization_code` (PKCE S256), `refresh_token`, device code
  (`/oauth/device`), public clients (`token_endpoint_auth_method: none`), scopes `openid email offline_access`, dynamic registration and client id
  metadata documents.
- Dynamic registration refuses the device grant ("grant_types may only include authorization_code and refresh_token"); the device endpoint accepts only a
  client id that is a URL ("client_id is not a valid URL") of a metadata document that declares `redirect_uris` ("client_id metadata declares no redirect_uris").
  Hence `docs/vosu-client.json` (public, no secrets).
- `tools/list`: 138 tools. Used: `generate_video_model` (required `prompt`, `duration`; `model`, `aspect_ratio`, `resolution`, `options`, `image_url`,
  `image_urls`, `end_image_url`, `video_url`, `audio_urls`, `count`, `project`, `folder`), `get_generation_status` (`jobId` or `jobIds`), `model_options`,
  `check_balance`. No client reference / idempotency field.
- `model_options` (with a start image): Happy Wan `happy-wan` 2 to 45 s, 480p/720p/1080p at 1.2/2.4/4.8 credits per second, no options (always sound),
  prompt 20,000; MAGI-2 `magi-2` 4 to 15 s, 720p/1080p/1080p-uhd at 1.14/2.226/3.0 credits per second, `generate_audio` option, prompt 15,000, image mode
  keeps the image's shape. vosu.ai/pricing: 0.8 credits = $0.04, so one credit = $0.05.
- Test clips (approved by the owner, 28.1 credits): see `docs/VOSU.md`. Status reply: `{"jobs": [{"jobId", "status": "processing|completed", "done",
  "vosuUrl", "videoUrl", "imageUrl"}], "allDone"}`; the video is on `cdn.vosu.ai`.
- Terms (vosu.ai/policy/tos, effective 7 Dec 2026): automated processes and integrations are allowed; the account owner manages their access.

## Ambiguous submissions and fal_client's own retries (15 Dec 2026)

- `fal_client` 1.0.3 (`client.py`: `_maybe_retry_request`, `MAX_ATTEMPTS = 10`) retries the queue submission POST on any `httpx.TimeoutException` (unless a
  request-timeout header was set), any `httpx.TransportError` (dropped connection, read error) and HTTP 408, 409 and 429, with no idempotency key. A lost
  answer could therefore become a second, paid request inside the library. The app now sends the queue POST itself, once (`falmedia.submit`:
  `POST https://queue.fal.run/{endpoint}`, `?fal_webhook=` when a public URL is set, `Authorization: Key FAL_KEY`, answer `{request_id, status_url,
  response_url, cancel_url}`, the same wire format fal_client uses). Polling and results still go through fal_client (safe to repeat).
- Before this, a worker that died after the POST but before recording the request id was requeued after 15 minutes and resent (a double charge), and a
  read timeout was retried in place up to 5 times. Both now park the job as `ambiguous` (config `ambiguous_submission_guard`, on). VOSU is treated the same
  (no idempotency key); Higgsfield sends `Idempotency-Key` = job id and is not affected.

