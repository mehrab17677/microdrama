"""Default rows for the `config` table (guide section 14). Seeded by scripts/seed_config.py.

Values that differ from the guide because vendor docs differ are marked VERIFIED-CHANGE
and explained in docs/VENDOR_NOTES.md.
"""

CONFIG_DEFAULTS: dict[str, tuple[object, str]] = {
    "llm_roles": (
        {
            "story": "anthropic:claude-sonnet-5-5",
            "writer": "anthropic:claude-sonnet-5-5",
            "originality": "anthropic:claude-sonnet-5-5",
            "director": "anthropic:claude-opus-5-5",
            "compiler": "anthropic:claude-sonnet-5-5",
            "vision_qa": "anthropic:claude-haiku-5-5",
            "vision_qa_strong": "anthropic:claude-sonnet-5-5",
            "product_sheet": "anthropic:claude-sonnet-5-5",    # reads the real product photos once; its own role so a demo can run it live without making the shot judges live
            "rule_writer": "anthropic:claude-sonnet-5-5",
            "copy": "anthropic:claude-haiku-5-5",     # line tags, emotion groups, feedback sorting, marketing text: no OpenAI account needed
        },
        "Role -> model string (guide 6.1)",
    ),
    "llm_max_tokens": (
        {"default": 8000, "story": 16000, "writer": 16000, "director": 16000, "originality": 2000, "compiler": 2000, "vision_qa": 2000,
         "vision_qa_strong": 2000, "product_sheet": 4000, "rule_writer": 500, "copy": 4000},
        "Output token limit per language-model role",
    ),
    "price_book": (
        {
            # USD per million tokens
            "llm": {
                "anthropic:claude-opus-5-5": {"in": 4.0, "out": 20.0},
                "anthropic:claude-sonnet-5-5": {"in": 2.0, "out": 10.0},
                # Haiku: 5x higher above 100,000 prompt tokens (in 0.50, out 2.50)
                "anthropic:claude-haiku-5-5": {"in": 0.10, "out": 0.50, "long_in": 0.50, "long_out": 2.50, "long_threshold": 100000},
                "openai:gpt-6-luna": {"in": 0.10, "out": 0.50},
            },
            "embedding_per_m": {"text-embedding-3-small": 0.02},
            "image_per_m": {"text_in": 5.0, "image_in": 8.0, "image_out": 30.0},
            # VERIFIED-CHANGE: guide said 0.10; ElevenLabs API pricing page says 0.08 per 1,000 chars
            "speech_per_1k_chars": 0.08,
            "music_per_minute": 0.15,
            "sfx_per_minute": 0.12,
            "stt_per_hour": 0.20,
            "video": {
                "kling_v3_pro": {"per_s_audio": 0.168, "per_s_silent": 0.112},
                "kling_avatar_v2_pro": {"per_audio_s": 0.115},
                "kling_lipsync": {"per_s": 0.014, "step_s": 5},
                "latentsync": {"flat": 0.20, "flat_up_to_s": 40, "per_s_over": 0.005},
                "seedance_2_0_ref": {"per_s": {"720p": 0.3024, "1080p": 0.682}, "resolution": "1080p"},
                "seedance_2_0_i2v": {"per_s": {"720p": 0.3024, "1080p": 0.682}, "resolution": "1080p"},   # fallback for tiers A, B2, C; the 1080p price is the family rate (fal shows 720p on the page): UNVERIFIED
                # Higgsfield (self-serve list prices per output second). Seedance: its estimate endpoint, 23 Nov 2026. Happy Wan and MAGI-2: the model pages on open.higgsfield.ai,
                # 10 Dec 2026. Happy Wan's rates were confirmed by the estimate endpoint the same day; MAGI-2's are the page's (the estimate answers model_unavailable: no access yet). No invoice yet.
                "hf_happy_wan": {"per_s": {"480p": 0.05, "720p": 0.10, "1080p": 0.20}, "resolution": "1080p", "draft_resolution": "720p"},     # sound included
                "hf_magi_2": {"per_s": {"1080p": 0.08}, "resolution": "1080p", "draft_resolution": "1080p"},    # 1080p is the only size, so there is no cheaper draft; sound included
                "hf_seedance_2_0_i2v": {"per_s": {"480p": 0.0804, "720p": 0.1735, "1080p": 0.4293}, "resolution": "1080p", "draft_resolution": "720p"},
                "hf_seedance_2_0_ref": {"per_s": {"480p": 0.0804, "720p": 0.1735, "1080p": 0.4293}, "resolution": "1080p", "draft_resolution": "1080p"},   # no input video; brand shots are never drafts
                # VOSU (MCP tool model_options, 15 Dec 2026, with a start image): credits per output second by resolution, sound included; one credit is $0.05
                # (vosu.ai/pricing: 0.8 credits = $0.04). Happy Wan has no sound switch; MAGI-2 has generate_audio and, unlike on Higgsfield, a 720p tier.
                "vosu_credit_usd": 0.05,
                "vosu_happy_wan": {"credits_per_s": {"480p": 1.2, "720p": 2.4, "1080p": 4.8}, "resolution": "1080p", "draft_resolution": "720p"},
                "vosu_magi_2": {"credits_per_s": {"720p": 1.14, "1080p": 2.226}, "resolution": "1080p", "draft_resolution": "720p"},
            },
        },
        "Prices used for estimates and cost_log (guide 6.1-6.4, with verified changes)",
    ),
    "vendor_concurrency": ({"fal": 8, "higgsfield": 6, "vosu": 6, "elevenlabs": 4, "openai": 4, "anthropic": 6, "local": 2},
                           "Max running+submitted jobs per vendor. Higgsfield queues extra requests itself; its own limit is 2 for a new account, 10 once $25 of credit was added in the last 28 days, 20 at $100. VOSU states no limit; 6 until measured"),
    "model_concurrency": ({"higgsfield:magi_2": 1},
                          "Max clip jobs of one video model on one vendor submitted at the same time, keyed 'vendor:model_key' (video_clip jobs only; pairs not listed have no limit; a bare model key, as saved before 15 Dec 2026, means Higgsfield). MAGI-2 runs one generation at a time per Higgsfield account, so the others wait in OUR queue; VOSU has no such limit"),
    "video_vendors": ({"happy_wan": "vosu", "magi_2": "vosu", "seedance_2_0_i2v": "higgsfield", "seedance_2_0_ref": "higgsfield"},
                      "Which vendor renders each video model: vosu (Happy Wan, MAGI-2), higgsfield or fal. The avatar (B1) and both lip-sync engines are fal only. fal has neither Happy Wan nor MAGI-2 here: a model set to fal renders as Kling V3 Pro there"),
    "vosu_models": ({"happy_wan": "happy-wan", "magi_2": "magi-2"},
                    "VOSU model id for each of our video model keys (VOSU MCP tool generate_video_model). Only the models listed can be routed to VOSU"),
    "vosu_folder": ("microdrama", "Folder in the VOSU workspace that receives every clip the pipeline generates there"),
    "video_failover": (True, "If Higgsfield or VOSU has no credit, rejects the key or sign-in, or is down when a clip is submitted, render the clip on fal instead (Happy Wan and MAGI-2 both become Kling V3 Pro there). Also used when the account has no access to the model (`model_unavailable`)"),
    "pilot_quality": ("draft", "draft: pilot clips render at lower quality (720p) for the Gate 4 approval, then the pilot is rendered again at full quality after approval; final: pilot at full quality"),
    "pilot_draft_resolution": ("720p", "Resolution of a draft clip (Happy Wan, Seedance 2.0, and MAGI-2 on VOSU; MAGI-2 on Higgsfield has only 1080p, so its pilot clips there are final). Lip-sync needs at least 720 px on both sides, so do not go lower than 720p"),
    "max_attempts": (3, "Attempts per failed work item"),
    "last_frame_handoff": (False, "Chained shots: when the director marks a shot as continuing the previous one (same scene, set, time of day, a shared character in the same "
                                  "outfit), the real last frame of the previous shot's final clip is its start frame (no keyframe image), and its clip starts the moment that frame exists"),
    "handoff_max_chain": (3, "Most shots in one chain (a chain longer than this is cut and the next shot starts a new chain): bounds the serial render time"),
    "handoff_tiers": (["A", "B2", "C", "S"], "Tiers that may start from the previous shot's last frame. B1 (the talking-head avatar) is left out: it needs a clean portrait"),
    "chain_gate": ("none", "Check on a last frame before it becomes the next start frame: none, or face (the character's face must match the master, as for keyframes; "
                           "a failed check gives the next shot its own keyframe instead)"),
    "repair_refs": (False, "A shot that fails the same check category twice gets a NEW keyframe (drawn from its failed frame and the check's guidance) instead of "
                           "another seed of the same picture; a new still that leads to a pass joins the character's reference bank for later shots"),
    "repair_bank_max_refs": (2, "Most reference-bank stills added to one keyframe (per character, best pass rate first)"),
    "repair_ref_max_per_shot": (2, "Most new-reference repairs per shot"),
    "character_states": (False, "Visible character states: after the scripts, the writer lists what a camera can see change on a character (injury, dirt, wet or torn "
                                "clothes, a prop carried, hair) and from which scene to which; shots, keyframes and video prompts then carry the state of that moment"),
    "face_match_state_margin": (0.05, "A keyframe of a character with a state that changes the face (an injury, a bruise) may score this much below face_match_min"),
    "story_pacing_rules": (False, "Pacing and continuity rules for the screenwriter (wants and changes in every scene, no regressions without cause, no padding, "
                                  "keep an exchange together) and the script supervisor (report regressions)"),
    "pipeline_lipsync": (False, "Start each speaking shot's lip-sync as soon as its raw clip arrives instead of after every clip of the step (shots in a chain always do)"),
    "ambiguous_submission_guard": (True, "Never resend a paid video or lip-sync submission whose outcome is unknown (worker died after sending it, or the answer was lost) to a "
                                         "vendor that cannot recognise a repeat (fal, VOSU): park the job as 'ambiguous' for a person instead. Higgsfield takes an idempotency key and is not affected"),
    "lipsync_fallback": ("latentsync", "Lip-sync engine for the first redo and after Kling refuses a clip: latentsync, or none to keep Kling only"),
    "timing": ({"pad_head": 0.25, "pad_tail": 0.35, "line_gap": 0.30}, "Seconds"),
    "qa_thresholds": (
        {
            "likeness_max": 0.30,
            "pack_match_min": 0.40,
            "face_match_min": 0.36,
            "lipsync_conf_min": 3.0,
            "lipsync_offset_max": 3,
            "clipping_max_db": -0.5,
            "loudness_target": -16,
            "loudness_tolerance": 1.5,
            "hook_max_seconds": 4.0,
        },
        "Initial values; calibrate on the pilot",
    ),
    "originality_cosine_max": (0.90, "Scene similarity limit"),
    "image_quality": ("medium", "auto|low|medium|high|xhigh|max (GPT Image models)"),
    "master_image_quality": ("high", "Quality for master (prime) portraits: they set every later image's identity, and there are only a few"),
    "image_provider": ("fal", "Where GPT Image requests go: fal or openai (Nano Banana Pro is fal only)"),
    "embedding_provider": ("fal", "Where embeddings are made: fal (OpenRouter route, text-embedding-3-small) or openai"),
    "image_models": ({"default": "gpt_image_flare", "brand_keyframe": "nano_banana_pro"},
                     "Image model per purpose (master, pack, plate, keyframe, brand_keyframe, else default): gpt_image_flare or nano_banana_pro. Ad-placement shot keyframes use Nano Banana Pro"),
    "nano_banana_resolution": ("2K", "Nano Banana Pro output tier: 1K, 2K or 4K (4K costs double); the result is scaled to 1080x1920"),
    # fal image prices in USD per image (fal pricing pages, Nov 2026). GPT Image 2.5 Flare edit/text at 1024x1536; 1152x2048 is a little larger and may cost slightly more.
    "image_prices": ({"gpt_image_flare": {"edit": {"low": 0.0131, "medium": 0.0186, "high": 0.0495}, "text": {"low": 0.0048, "medium": 0.0104, "high": 0.0413}},
                      "nano_banana_pro": {"1K": 0.15, "2K": 0.15, "4K": 0.30}}, "fal image prices per image; UNVERIFIED against an invoice"),
    # VERIFIED-CHANGE: OpenAI requires both sides to be multiples of 16, so 1080x1920 is invalid.
    # Modes: native_1080x1920 | scale_1152x2048 | crop_1024x1536
    "image_size_mode": ("scale_1152x2048", "Generate 1152x2048 (exact 9:16) and Lanczos-scale to 1080x1920"),
    "seedance_fps": (24, "UNVERIFIED: read from the first clip with ffprobe"),
    "ambience_db": (-24, "Ambience level under dialogue, dB"),
    "fal_timeout_minutes": (30, "Fail submitted jobs after this long"),
    "gate_reminder_hours": (24, "Reminder period for open gates"),
    "story_min_words": (1500, "Minimum length of a user-supplied story"),
    # Library ingestion. Bangla text uses far more embedding tokens per word, so its limits are lower.
    "chunk_words": ({"en": 3000, "bn": 1000}, "Largest source chunk (guide: 3,000 words; Bangla lower to stay inside embedding limits)"),
    "ingest_group_words": ({"en": 12000, "bn": 4000}, "Words of a source sent to the writer model per analysis call"),
    "max_upload_mb": (50, "Largest accepted source file"),
    "pilot_rework_rounds": (1, "Gate 4 feedback rounds allowed"),
    "raw_retention_days": (30, "Retention for raw and failed clips"),
    "shot_count_range": ([8, 12], "Shots per episode (guide 9.6)"),
    "speech_elements": (
        {
            "enabled": False,                      # OFF until a real voice test shows the tags are performed, not read aloud (docs/SPEECH_ELEMENTS.md)
            "max_tags_per_line": 2,
            "max_per_100_words": 6,
            # category -> tag -> extra seconds the performance takes on top of the words (used by the runtime estimate)
            "tags": {
                "reactions": {"sighs": 0.7, "exhales": 0.6, "gasps": 0.5, "clears throat": 0.6, "swallows": 0.4, "gulps": 0.4, "laughs": 0.8, "giggles": 0.7, "snorts": 0.4,
                              "crying": 1.0, "wheezing": 0.8, "inhales": 0.5, "sniffs": 0.4, "chuckles": 0.6, "sobbing": 1.0, "yawns": 0.8, "groans": 0.7},
                "pacing": {"pause": 0.5, "short pause": 0.3, "long pause": 0.9, "rushed": 0.0, "drawn out": 0.2},
                "manner": {"whispers": 0.0, "whispering": 0.0, "shouts": 0.0, "shouting": 0.0, "softly": 0.0, "quietly": 0.0, "muttering": 0.0, "voice breaking": 0.2,
                           "trembling voice": 0.2, "flat": 0.0},
                "emotion": {"sarcastic": 0.0, "curious": 0.0, "excited": 0.0, "worried": 0.0, "nervous": 0.0, "dismissive": 0.0, "sympathetic": 0.0, "reassuring": 0.0,
                            "frustrated": 0.0, "warmly": 0.0, "mischievously": 0.0, "delighted": 0.0},
            },
            # tags that ElevenLabs does not document for v3: left out until a voice test shows they work (remove from this list to allow them)
            "disabled": ["inhales", "sniffs", "chuckles", "sobbing", "yawns", "groans", "short pause", "long pause", "softly", "quietly", "muttering", "voice breaking",
                         "trembling voice", "flat", "nervous"],
            "gap_seconds": {"short": 0.6, "medium": 1.0, "long": 1.6},          # silence before a line; `none` is timing.line_gap
            "punctuation_seconds": {"...": 0.3, "…": 0.3, "—": 0.15, "--": 0.15},
        },
        "Natural speech elements in scripts (sighs, pauses, hesitations): canonical tags, limits, extra seconds each adds, and the silence between lines. Off by default",
    ),
    "speech_dialects": (
        {
            "eleven_v3": {"mode": "bracket"},      # ElevenLabs reads [tags] as performance direction
            "eleven_v4": {"mode": "bracket"},
            "local": {"mode": "strip"},            # the test-only open-source voice has no emotion control: tags are removed
            # open-source expressive models for tests (English only); a tag with no entry is dropped, a pause becomes an ellipsis
            "dia": {"mode": "map", "map": {"sighs": "(sighs)", "laughs": "(laughs)", "chuckles": "(chuckles)", "clears throat": "(clears throat)", "gasps": "(gasps)", "coughs": "(coughs)"}},
            "bark": {"mode": "map", "map": {"sighs": "[sighs]", "laughs": "[laughs]", "giggles": "[laughs]", "chuckles": "[laughs]", "gasps": "[gasps]", "clears throat": "[clears throat]"}},
            "orpheus": {"mode": "map", "map": {"sighs": "<sigh>", "laughs": "<laugh>", "chuckles": "<chuckle>", "gasps": "<gasp>", "groans": "<groan>", "yawns": "<yawn>", "sniffs": "<sniffle>"}},
        },
        "How each voice model wants the canonical speech tags written: bracket (as written), strip (removed) or map (the model's own marks)",
    ),
    "runtime_bounds": ([45, 150], "Shortest and longest episode runtime in seconds that the summary review accepts for a series' runtime range (default 75 to 90 s)"),
    "episode_count_range": ([45, 50], "Episodes per series (guide 9.4). Tests lower the minimum to keep runs fast"),
    # DRY_RUN fixtures only: how big the fake productions are
    "dryrun_episode_count": (45, "Episodes in a dry-run story bible (guide: 45 to 50)"),
    "music_model": ("music_v2", "ElevenLabs music model (music_v2_5 also valid; never leave the default music_v1)"),
    # Added from vendor verification (docs/VENDOR_NOTES.md)
    "sfx_model": ("eleven_text_to_sound_v3", "Sound-effects default is deprecated; always send this"),
    "stt_model": ("scribe_v3", "ElevenLabs speech to text"),
    "voice_design_model": ("eleven_multilingual_ttv_v2", "API default; eleven_ttv_v3 is the alternative. Judge Bangla accents in the voice test"),
    "tts_model": ("eleven_v3", "ElevenLabs speech model"),
}
