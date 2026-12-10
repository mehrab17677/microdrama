# Dry-run checklist (staging server, one full rehearsal)

Address: `https://136-116-197-246.sslip.io`  ·  Admin: `mehrab17677@gmail.com`  ·  Dry-run = built-in sample media, nothing paid is called.

## 1. Gather these files (before you start)
- [ ] **Two lead photos**: one clear photo of the **male lead** and one of the **female lead** (one face each, at least 512 px, photos you may use). More than one face or no face is rejected. Supporting characters need no photo: their sheets are made from the story.
- [ ] **Look pictures**: 3 or more images, or a description of 20+ words.
- [ ] **Library source**: any `.txt` file (the text does not matter in dry-run).
- [ ] **Ad demo**: a logo (PNG, at least 300 px) and a real product photo (at least 800 px).
- [ ] The admin password, and your GitHub token (for `git pull`).

## 2. Wake the server and shorten the run
In Cloud Shell (the `>_` icon):
- [ ] Start the server if it is stopped: `gcloud compute instances start microdrama-staging --zone us-central1-a`
- [ ] Connect: `gcloud compute ssh microdrama-staging --zone us-central1-a` (the prompt must say `microdrama-staging`)
- [ ] Update: `cd ~/microdrama && git pull && sudo docker compose build && sudo docker compose up -d`
- [ ] Make the run 5 episodes instead of 45:
  ```
  sudo docker compose exec db psql -U postgres -d microdrama -c "update config set value='5'::jsonb where key='dryrun_episode_count'; update config set value='[1,50]'::jsonb where key='episode_count_range';"
  ```
- [ ] `sudo docker compose ps` shows web, worker, runner, poller, db, caddy running.

## 3. Run it in the browser
- [ ] Sign in. The dashboard loads (the first visit can take a minute for the HTTPS certificate).
- [ ] **Library**: upload the `.txt` with genre "revenge romance". Wait for status *ready*.
- [ ] **New production → Standard drama**: pick the genre, 3 to 8 keywords, language English, the male lead photo and the female lead photo, look pictures. Start. *(Try leaving a field empty first: each problem appears under its own field and everything else you entered stays. Pictures show a preview with a ✕ to remove them.)*
- [ ] **Gate 2a, Series summary**: change the title or the runtime range and press *Save changes* (an invalid range shows an error under its field and keeps everything). Type feedback and press *Regenerate with feedback*: a confirmation appears, then the summary is written again and waits for you. Approve (confirm).
- [ ] **Gate 2b, Characters, sets, wardrobe**: edit a name, add a character (it needs an outfit before approval), tick *Regenerate* on one row and on a whole group, press *Send regeneration (N)*: one call rewrites exactly those rows. Approve (confirm).
- [ ] **Gate 2c, Beat sheet and scripts**: open an episode, edit its script (speaker names are shown, not codes), save, then send one episode back for a rewrite. Approve (confirm).
- [ ] **Gate 3, Look**: check character sheets and voices. Approval must be refused while a voice is missing; then approve.
- [ ] **Look gate redo** (Gate 3): tick a picture (a sheet picture, a master, a set plate), type what to change, choose *Nano Banana Pro* and press *Redo the ticked pictures*. The same page returns with that picture made again. (In dry-run the picture is the sample, but the model choice and your note are recorded: Activity shows the redo.)
- [ ] **Gate 4, Pilot episodes** (3 episodes): play one, mark a range, send feedback such as `Episode 2 (00:05-00:10) the pacing is slow`; confirm it maps to shots; then approve.
- [ ] **Live view**: the production page shows the overall progress bar, a ring per stage (a spinning ring while a stage works, a tick when done) and the job counts; the left side panel lists the pages in groups.
- [ ] **Retry:** if a production stops with a failure, the page lists the failed attempts and their reasons with a **Retry** button (on the failed stage and in the red panel). Press it: the same step runs again.
- [ ] **Spend bar**: visible on the dashboard and the production page.
- [ ] **Gate 5, Final cut**: approve. **Delivery** page shows the master and the reports (CSV links work).
- [ ] **Ad placement drama**: New production → Ad placement. Fill brand, product, description (20+ words), printed text, placement types, add the logo and the product photos (each preview has a kind and view menu: logo; product with view front, back, ...). Run the gates.
  - [ ] Final-cut approval is **refused** until each placement is approved on the page; approve them, then approve.
  - [ ] Placement report page and CSV open.
- [ ] **Team**: register a second email in a private window, approve it as admin, sign in as that person.

## 3b. Optional: the same run with real Claude (needs Anthropic credit)
See `docs/LIVE_STORY_DEMO.md` (costs about $3 to $8; set a spend limit in the Anthropic console first).
- [ ] On the server: `bash ~/microdrama/scripts/live_story.sh on` (paste the key at the hidden prompt). Preflight shows `OK anthropic`.
- [ ] Use a short public-domain story as the library source, and photos you may share.
- [ ] Run a standard drama. The story, characters, shot lists, line tags (and, for ads, the product sheet) are now real; pictures, voices and video are still samples.
- [ ] When done: `bash ~/microdrama/scripts/live_story.sh off`

## 4. Afterwards
- [ ] Note anything confusing or broken (page, what you clicked, what you saw) and send it to me.
- [ ] Put the run back to the real settings if you will start a production for real:
  ```
  sudo docker compose exec db psql -U postgres -d microdrama -c "update config set value='45'::jsonb where key='dryrun_episode_count'; update config set value='[45,50]'::jsonb where key='episode_count_range';"
  ```
- [ ] Save credit: `gcloud compute instances stop microdrama-staging --zone us-central1-a`

## What to expect
Every episode shows the same sample clip and sample voice. You are checking the workflow, gates, checks and cost tracking, not the quality of the drama. Stuck? `sudo docker compose logs --tail=80 web worker runner`.
