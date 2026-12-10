# Natural speech elements in scripts

Goal: dialogue that sounds like people. The script writer writes each line as it should be *performed*: sighs, breaths, silences, hesitations, false starts. **Off by default**
(`config speech_elements.enabled = false`) until a real ElevenLabs test shows the tags are performed and not read aloud (below).

## Design

* The writer puts `[tags]` from a canonical vocabulary (the ElevenLabs v3 tag names) inside `text`, plus ordinary writing: ellipses, em dashes, written fillers, stammers, capitals for stress.
* `dialogue_lines.text` stays the **clean spoken words** (`strip_tags`), so captions, word counts, the language check, originality, shot prompts and the voice preview are unchanged.
  The performed line is `dialogue_lines.tts_text`; `episodes.script` keeps it too. Invariant (tested): `strip_tags(tts_text) == text`.
* At speech time `tts_line` sends `speech.render_for_backend(tts_text, dialect_key)` (after tag-aware pronunciations): `eleven_v3` gets the brackets as written; the test-only local voice gets
  the words only; open-source test models get their own marks (config `speech_dialects`: `bark`, `dia`, `orpheus`). A pause the model cannot play becomes an ellipsis; a tag it cannot perform is dropped.
  A line with no `tts_text` keeps the old way (`[audio_tag] text`, the Haiku pass that reads only the emotion label).
* `ScriptLine.gap` (`none|short|medium|long`) is the silence the writer asks for **before** a line. `none` is `timing.line_gap` (0.3 s); the others come from `speech_elements.gap_seconds`.
  It lengthens the shot (`durations.planned_seconds(..., line_gaps)`), the shot audio (`ffmpeg.build_shot_audio(..., gaps)`) and the caption timing (`subtitles.episode_events`, `gap_before`).
* `characters.speech_style` (written at the cast review, editable) tells the writer how each person talks; it also goes to the voice design prompt.
* The runtime estimate adds the seconds each tag, ellipsis, dash and gap takes (`extra_seconds`); fitting still uses the measured audio.

## The list (`speech_elements.tags`; each can be switched off in `disabled` if a voice reads it aloud)

D = in the ElevenLabs v3/v4 documentation (read 9 Dec 2026). T = not documented: **disabled by default**, enable one by removing it from `disabled` after a voice test.

| Category | Tags |
|---|---|
| Breath and reactions | `[sighs]` D, `[exhales]` D, `[gasps]` D, `[clears throat]` D, `[swallows]` D, `[gulps]` D, `[laughs]` D, `[giggles]` D, `[snorts]` D, `[crying]` D, `[wheezing]` D, `[inhales]` T, `[sniffs]` T, `[chuckles]` T, `[sobbing]` T, `[yawns]` T, `[groans]` T |
| Silence and pacing | `[pause]` D, `[rushed]` D, `[drawn out]` D, `[short pause]` T, `[long pause]` T; ellipsis `...` D, em dash `—` D, line break D, CAPS emphasis D. **No SSML `<break>` on v3/v4** |
| Volume and manner | `[whispers]` D, `[whispering]` D, `[shouts]` D, `[shouting]` D, `[softly]` T, `[quietly]` T, `[muttering]` T, `[voice breaking]` T, `[trembling voice]` T, `[flat]` T |
| Emotion and attitude | `[sarcastic]` D, `[curious]` D, `[excited]` D, `[worried]` D, `[dismissive]` D, `[sympathetic]` D, `[reassuring]` D, `[frustrated]` D, `[warmly]` D, `[mischievously]` D, `[delighted]` D, `[nervous]` T |
| Written disfluency (plain words, not tags) | fillers (uh, um, you know, I mean, hmm; মানে, ইয়ে, আসলে, হুম, আচ্ছা), false starts and repeats ("I— I didn't"), stammer ("w-what"), self-correction, trailing off, elongation, back-channels, interruption (a line ending in `—`) |
| Never in dialogue | sound effects (`[gunshot]`, `[applause]`, `[explosion]`), accents, `[sings]`: those belong to the sound-effect pipeline |

Tags stay English inside brackets even in Bangla scripts. Guardrails (`validate_text`, `validate_density`): whitelisted tags only, at most 2 per line, at most 6 per 100 spoken words, never a tag-only line,
no stray brackets, and tags are refused while the feature is off (so a `[` cannot reach the voice model by accident).

## What was verified

* Mechanics (tests/test_speech_elements.py): the clean/performed split, tag-aware pronunciations, dialect conversion, limits, runtime estimate, persistence, continuity edits, hand edits, shot timing, caption timing,
  the voice call for each path, and that nothing changes while the switch is off.
* **Open-source model, English only (Bark small, `suno/bark-small`, CPU, one sample each, 9 Dec 2026):** the line
  `[sighs] I know what you did... [clears throat] and I will not stay silent about it any longer.` came out 9.25 s long against 6.03 s for the same words without tags, and a speech-to-text readback
  (Whisper small) heard "Uh, I know what you did, and I will not stay silent about it any longer." for the tagged line and the clean words for the other: the sigh was performed, **no tag word was read aloud**,
  and the spoken words were the clean words. This checks the mechanics, not ElevenLabs' rendering; it is a single noisy sample.
* **Not verified:** `eleven_v3` with these tags (no account yet), anything in Bangla (no open-source expressive Bangla voice exists), whether the with-timestamps alignment returns the bracket
  characters (`word_timings` assumes it does and skips them), which of the T tags work.

## Turning it on (when an ElevenLabs account exists)

1. `python scripts/smoke_vendors.py --out DIR --steps speech_elements --yes-spend` (about $0.15 of speech plus speech-to-text). It speaks three tagged lines in English and Bangla, transcribes them with scribe,
   and reports tag words found in the transcript and whether the alignment has the bracket characters.
2. A native Bangla listener approves the audio. Record the result in `docs/VENDOR_NOTES.md`.
3. Disable any tag a voice reads aloud (`speech_elements.disabled`), then set `speech_elements.enabled` to true. Choose a voice with a wide emotional range for tag-heavy scripts (ElevenLabs' own advice);
   the voice design prompt of a series that uses this should say so.
