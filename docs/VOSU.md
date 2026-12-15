# Video on VOSU (Happy Wan and MAGI-2)

From 15 Dec 2026 **Happy Wan (tier A) and MAGI-2 (tiers B2 and C) render on VOSU** by default. Seedance 2.0 (the fallback "S" and the brand shots) stays
on Higgsfield; the avatar (B1) and both lip-sync engines stay on fal. Everything is a setting (`video_vendors`); a model can move back to Higgsfield or fal
without a code change. If VOSU cannot take a clip (no sign-in, no credit, model unknown, outage), the clip is rendered on fal as Kling V3 Pro (`video_failover`),
exactly as for Higgsfield.

## How the app talks to VOSU

VOSU has **no REST API and no API key**. Its programmatic interface is a remote **MCP server**, `https://vosu.ai/mcp` (Streamable HTTP, JSON-RPC 2.0),
protected by OAuth. `app/vendors/vosu.py` is a minimal MCP client (`initialize`, `tools/list`, `tools/call`; JSON or SSE replies; `Mcp-Session-Id`).
The pipeline uses three tools:

| Tool | Use | Cost |
|---|---|---|
| `generate_video_model` | submit a clip; returns `jobId`, `creditCost`, `estimatedSeconds` | charged per output second |
| `get_generation_status` | poll; a job has `status` (`processing`, `completed`, `failed`), `done`, and when finished `videoUrl` (CDN, mp4) and `imageUrl` (poster) | free |
| `model_options`, `check_balance` | preflight and checks | free |

Arguments sent by `app/media/requests.py::_vosu_clip` (verified 15 Dec 2026): `model` (`happy-wan` / `magi-2`, config `vosu_models`), `prompt`, `image_url`
(the keyframe, presigned R2 URL; VOSU maps it to the model's start-frame key), `duration` (whole seconds), `aspect_ratio` `9:16`, `resolution` (`1080p`,
or `720p` for a draft), `count` 1, `folder` (config `vosu_folder`), and for MAGI-2 `options.generate_audio` (off when the shot speaks).

- Happy Wan: 2 to 45 s, 480p/720p/1080p, **always makes sound** (no switch; the compile replaces clip sound on speaking shots anyway). Prompt up to 20,000 characters.
- MAGI-2: 4 to 15 s on VOSU (30 s on Higgsfield; our shots are 10 s at most), **720p and 1080p** (plus `1080p-uhd`), `generate_audio` option. With a start image it
  keeps the image's own shape (9:16 for our keyframes; VOSU says so in its reply). Prompt up to 15,000 characters.
- **No one-at-a-time limit on VOSU.** `model_concurrency` is keyed `vendor:model` (`higgsfield:magi_2 = 1`); MAGI-2 on VOSU is capped only by
  `vendor_concurrency.vosu` (6 until VOSU's account limit is known).
- **No idempotency key.** `generate_video_model` takes no client reference, so a submission whose answer is lost (read timeout, dropped connection) raises
  `SubmitUncertain` and is **not** failed over or resent automatically: the clip may already be generating and charged. Check the VOSU library first.

## Sign-in (once per deployment)

VOSU's OAuth server (`/.well-known/oauth-authorization-server`, read 14 Dec 2026) offers public clients, the device-code grant and rotating refresh tokens.
Its device flow accepts only a client id that is the https URL of a **client metadata document**: `docs/vosu-client.json` in this public repository,
served by GitHub (`VOSU_CLIENT_ID` can point at another copy).

```bash
python -m scripts.vosu_login --new-key           # first time only: prints a key
bash scripts/set_secret.sh VOSU_TOKEN_KEY         # paste it (hidden prompt)
python -m scripts.vosu_login                      # prints a link and a code; approve them in a browser signed in to VOSU (10 minutes)
python -m scripts.preflight                       # the vosu line: signed in, both models offered, balance
```

The token set is stored in `vendor_tokens` **encrypted with Fernet under `VOSU_TOKEN_KEY`** (the key lives only in the environment; this is the one
place where a vendor credential is in the database, because OAuth rotates refresh tokens and every worker must see the newest one). Workers refresh the
access token under a Postgres advisory lock and write the rotated refresh token in the same transaction; the access token is cached in memory only.
If VOSU refuses the stored sign-in, clips fail over to fal and the worker error says "run scripts/vosu_login.py again".

The client metadata URL must stay reachable: the client id in `docs/vosu-client.json` names the branch it was created on. **Before the production sign-in,
make sure the file exists at the URL in its own `client_id`** (after merging to `main`, change both the file's `client_id` and
`vosu_auth.CLIENT_METADATA_URL` to the `main` URL, then sign in).

## Prices (credits; one credit = $0.05, vosu.ai/pricing, 15 Dec 2026)

| Model | 720p | 1080p | Higgsfield 1080p, for comparison |
|---|---|---|---|
| Happy Wan | 2.4 credits/s = $0.12/s | 4.8 credits/s = **$0.24/s** | $0.20/s |
| MAGI-2 | 1.14 credits/s = $0.057/s | 2.226 credits/s = **$0.111/s** | $0.08/s list, but not available to our Higgsfield account (fails over to Kling V3 Pro on fal) |

Happy Wan costs about 20% more on VOSU than on Higgsfield; set `video_vendors.happy_wan` to `higgsfield` to move it back. Prices live in
`price_book.video.vosu_*` and `vosu_credit_usd`.

## Test clips (15 Dec 2026, 28.1 credits in total)

Both from the same 1080x1920 start image, 4 s, 9:16, 1080p, prompt "A pale moon rises slowly in a twilight sky ...":

| Model | Charged | Ready after | Output |
|---|---|---|---|
| Happy Wan | 19.2 credits | about 8 min (VOSU estimate "up to about 8 minutes") | 1080x1920, H.264, **60 fps**, 4.02 s, AAC 44.1 kHz sound |
| MAGI-2 (sound off) | 8.9 credits | about 5 min | 1080x1920, H.264, **25 fps**, 4.24 s, no audio track |

Both kept the start frame and followed the prompt. The compile re-encodes every clip at 24 fps, so the frame rates do not matter downstream.

## Not yet verified

- VOSU's real concurrency limit per account; refresh-token lifetime; how long a 10 s clip takes under load.
- Whether `vosuUrl`/CDN links expire (the app downloads to R2 straight away, as for every vendor).
- A real character keyframe (the test used an abstract image).
