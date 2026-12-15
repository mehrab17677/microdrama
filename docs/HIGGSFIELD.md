# Video on Higgsfield, and the lower-quality pilot

> **15 Dec 2026: Happy Wan and MAGI-2 now render on VOSU by default (`docs/VOSU.md`).** Higgsfield keeps Seedance 2.0 (the fallback and brand shots) and can
> run Happy Wan and MAGI-2 again by setting them to `higgsfield` in `video_vendors`. The MAGI-2 one-at-a-time cap is now the key `higgsfield:magi_2`.

From 23 Nov 2026 the video models for tier A, tiers B2 and C, the fallback and the brand shots run on **Higgsfield**. On 10 Dec 2026 **Happy Wan replaced Kling 4.0 (tier A) and MAGI-2 replaced Kling 3.0 Pro (tiers B2 and C)**; both stay on Higgsfield. fal keeps the talking-head avatar (tier B1), both lip-sync engines, the images
and the embeddings. Everything is a setting: any model can go back to fal without a code change.

## Which model runs where

| Shot | Model (key) | Higgsfield endpoint | Notes |
|---|---|---|---|
| Tier A (no speech) | Happy Wan (`happy_wan`) | `alibaba/happy-wan/image-to-video` | start frame, 2 to 45 s, 480p/720p/1080p, `aspect_ratio` (sent as `9:16`), `generate_audio` on only when nobody speaks. No seed field |
| Tiers B2 and C | MAGI-2 (`magi_2`) | `sand/magi-2/image-to-video` | start frame, 4 to 30 s, **1080p only**, `aspect_ratio` (**default 16:9, so always sent as `9:16`**), `generate_audio` on only when nobody speaks, `seed`; lip-sync follows on fal. **One generation at a time per account** |
| Fallback "S" (after two failed attempts) | Seedance 2.0 (`seedance_2_0_i2v`) | `bytedance/seedance-2.0/image-to-video` | 4 to 15 s, 1080p, no seed field |
| Brand placement shots | Seedance 2.0 reference-to-video (`seedance_2_0_ref`) | `bytedance/seedance-2.0/reference-to-video` | up to 9 reference images, always full quality |
| Tier B1 (close-up speech) | Kling Avatar v2 Pro | fal | not offered by Higgsfield |
| Failover (Higgsfield cannot run the clip) | Kling V3 Pro (`kling_v3_pro`) | fal | the stand-in for both Happy Wan and MAGI-2; dearer |
| Lip-sync | Kling LipSync, LatentSync | fal | not offered by Higgsfield |

The model keys name the MODEL, whichever host runs it, so learned rules and the camera library carry over when a model moves.

Settings (config table, edited like any other row; `python -m scripts.seed_config` adds the new rows to an older database, and the app falls back to the shipped defaults until then):

| Key | Default | Meaning |
|---|---|---|
| `video_vendors` | all four models on `higgsfield` | set a model to `fal` to move it back (it then renders as Kling V3 Pro). A row saved before 10 Dec 2026 lists `kling_v4` and `kling_v3_pro`: Happy Wan and MAGI-2 take over the setting of the model each replaced |
| `model_concurrency` | `{"magi_2": 1}` | clip jobs of one model submitted at once. MAGI-2 runs one generation at a time per account: the others wait in our queue instead of aging in Higgsfield's |
| `video_failover` | `true` | if Higgsfield has no credit, rejects the key, is down, or answers `model_unavailable` (no access to the model) when a clip is submitted, the clip is rendered on fal as Kling V3 Pro and the job row says so (`request.failed_over`) |
| `pilot_quality` | `draft` | `draft` or `final` (see below) |
| `pilot_draft_resolution` | `720p` | the draft size for Happy Wan and Seedance. Do not go lower: lip-sync needs 720 px on both sides. MAGI-2 has no draft size |
| `vendor_concurrency.higgsfield` | 6 | Higgsfield queues extra requests itself |

A failover that costs more than the budget plan (fal is dearer than Higgsfield) trips the usual 125% hold and alerts the owner.

## The lower-quality pilot

The pilot is what the owner approves at Gate 4, and it is the stage most likely to be redone. With `pilot_quality = draft`:

1. Pilot clips render at **720p**: Happy Wan at 720p and Seedance at the draft resolution. Keyframes, voices, music, captions and the compile are unchanged.
   Brand placement shots, the talking-head avatar shots and **MAGI-2 shots (tiers B2 and C)** are always full quality: the owner must see the real product, the avatar has no cheaper tier, and MAGI-2 has only 1080p, so a draft would cost the same and be paid for twice.
2. Gate 4 shows a note ("This pilot is a lower-quality draft") and a projection that already uses full-quality prices, plus what rendering the pilot again will cost.
3. **Continue** at Gate 4 renders every draft pilot clip again at full quality, from the same keyframe, prompt, voice-over and camera, and joins those episodes to the full batch. Their lip-sync, compile and
   QA run again, and the full-quality cut is reviewed at Gate 5. Feedback at Gate 4 re-renders only the named shots, still as drafts.

What is marked where: each clip job records `request.quality`; each shot records `spec.rendered_quality`; the raw file of a draft ends `_draft.mp4`, so a draft and its final render never share a
file or a ledger key; an audit note `draft_upgrade:<episode>` records the step. Cost rows (`cost_log`) are written for every clip with the vendor that ran it.

Draft prices are 50% (Happy Wan) and 60% (Seedance) lower than final; MAGI-2 clips have no draft, so most of the pilot's saving comes from tier A and the fallback. The saving is real only when the pilot is judged on story, casting and acting, not on
sharpness. If a pilot is approved without comment, the draft pass is extra cost (about the draft cost of the pilot's video). Set `pilot_quality` to `final` for a client demo.

## Credit, concurrency, limits

- **MAGI-2 runs one generation at a time per account** across all its modes (Higgsfield queues the rest). A series of many B2/C shots therefore renders those clips in a line: `model_concurrency` keeps the waiting ones in our queue. How long one clip takes is not yet measured.
- A new account has **2** concurrent generations; **10** once $25 of credit was added in the last 28 days, **20** at $100, **40** at $1,000. Funds expire a year after they are added. Failed and moderated (`nsfw`) clips are not charged.
- The API does not show the balance. An empty balance returns HTTP 403 `not_enough_credits`; the app treats it as "fail over to fal". `scripts/preflight.py` checks the key (free estimate call); the smoke test checks credit.
- Inputs must be public https URLs (the app sends presigned R2 URLs; data URIs and `asset://` are rejected). Outputs are kept 7 days: the app downloads each clip to R2 at once.
- The key is `HIGGSFIELD_API_KEY=KEY_ID:KEY_SECRET` (sent as `Authorization: Key KEY_ID:KEY_SECRET`). On the server: `bash scripts/set_secret.sh HIGGSFIELD_API_KEY`.
- No webhooks: the poller (every 20 s) checks each submitted clip.

## Prices used (USD per output second, Higgsfield self-serve)

Happy Wan: 480p 0.05, 720p 0.10, 1080p 0.20 (`price = (input video seconds + output seconds) x rate`; there is no input video here). MAGI-2: 0.08 at 1080p, sound included, so a silent and a spoken clip cost the same.
Both from the model pages on open.higgsfield.ai, 10 Dec 2026. The free estimate endpoint confirmed Happy Wan's rates the same day; for MAGI-2 it answers **`model_unavailable`**, so MAGI-2's price is the page's and nothing has been invoiced.
Seedance 2.0 (estimate endpoint, 23 Nov 2026): 480p 0.0804, 720p 0.1735, 1080p 0.4293. They live in `price_book.video.hf_*`.

What changed against Kling for a 48-episode series: tier A at 1080p costs **more** than before (0.20 against Kling 4.0's 0.1879) and at 720p less (0.10 against 0.1257); B2 and C cost 0.08 for every clip,
against 0.0962 silent and 0.1443 with sound. Happy Wan's saving is in the draft pilot (50%), not in the final render.

## Smoke test (needs credit)

```bash
DRY_RUN=0 python scripts/smoke_vendors.py --out /tmp/smoke --steps higgsfield_estimates,higgsfield_clips --yes-spend
```
`higgsfield_estimates` is free. `higgsfield_clips` makes four real clips (Happy Wan 1080p 3 s, Happy Wan 720p 3 s, MAGI-2 1080p 4 s, Seedance 2.0 720p 4 s), about $1.91 (0.60 + 0.30 + 0.32 + 0.69), and records size, frame rate and
audio. If the account has no MAGI-2 access that clip is recorded as `not_available` and costs nothing. Stop and ask the owner if a full-quality clip is under 1080 px wide or not 9:16.

## Not yet verified (no credit when this was built)

- Output size and frame rate of Happy Wan and MAGI-2 through Higgsfield, in particular that `aspect_ratio` 9:16 at "1080p" gives 1080x1920, and that MAGI-2 holds the keyframe's face and clothes (it is built for reference images).
- **MAGI-2 access:** the account answers `model_unavailable` (checked 10 Dec 2026 with the free estimate call; the model page says "Contact Sales"). Until Higgsfield enables it, `scripts/preflight.py` reports it and every B2/C clip renders on fal as Kling V3 Pro (0.112 silent, 0.168 with sound per second, against the 0.08 planned), which can trip the 125% budget hold. Setting `video_vendors.magi_2` to `fal` skips the refused call and prices the clips as fal from the start. How long one MAGI-2 clip takes is not measured.
- Whether Happy Wan's clip carries usable sound when `generate_audio` is on (silent shots use the clip's own sound).
- Whether Higgsfield's reading of the `@Image1` tags in the brand prompt matches fal's (Seedance 2.0 reference-to-video), and whether moderation accepts real brand logos and faces.
- Whether Kling LipSync accepts a Higgsfield clip as it does a fal clip.
