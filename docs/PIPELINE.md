# Pipeline

One run takes a clip from scheduling to publishing. Airflow drives it (see [DAGS.md](DAGS.md)); state and configuration are in PostgreSQL (see [STATE.md](STATE.md)).

```text
schedule -> source -> AI -> edit -> publish
```

| Stage | Code |
|---|---|
| Scheduling | `clipper-scheduler/`, `airflow/clipper_platform_plan.py`, `airflow/clipper_platform_scheduler.py` |
| Sourcing | `clipper-sourcer/src/clipsourcer/` |
| AI | `clipper-ai/src/clipai/`, prompts in `clipper-ai/ai-prompt/` |
| Editing | `clipper-editor/src/clipeditor/` |
| Publishing | `clipper-publisher/src/clippublisher/` |
| Stage glue | `airflow/clipper_staged_pipeline.py`, `airflow/clipper_pipeline.py` |

Each stage runs as its own process: `clipper_staged_pipeline.py <account> <platform> <stage> <run-id> <owner>`. It loads the account with `common.runtime.load_runtime`, and each app builds its settings with `AppConfig.from_runtime`.

## Runs

A run is one row in `clipper.clip`, from the planned slot to the post. It is the only run state: no other table or view records where a run is. When sourcing turns a clip down, it adds a second row with the same `run_id`, `stage = 'rejected'`, the clip's stats and a `rejection_reason`. Run queries explicitly exclude rejected rows.

- Run ID: `<account>-<YYYYMMDD>-<platform>-NNN`, or `<account>-<YYYYMMDD>-platform-adhoc-<hex>` for a manual run. Imported older posts start with `history-`.
- `kind`: `clip`, or `youtube_replay` (ranked YouTube).
- `stage`: where the run is.

| `stage` | Meaning |
|---|---|
| `pending` | Planned, waiting for its slot |
| `queued` | Dispatched to Airflow |
| `source`, `ai`, `editor`, `publisher` | The pipeline task that is working or runs next |
| `publishing` | Upload started |
| `published`, `skipped`, `failed` | Finished |
| `publish_uncertain` | The upload may or may not have posted; see [uncertain publishes](#uncertain-publishes) |
| `rejected` | Not a run: a source clip the run turned down |

The values and the queries shared by the apps are in `common/run_store.py`. Only the pipeline moves a run on: the apps read `stage` to find their work, and `begin_publish` and `confirm_publish` in `run_store` set `publishing` and `published` around the upload.

The `source` stage claims a `queued` run by writing `execution_owner`, a hash of the Airflow DAG and run IDs. Every later stage must present the same owner. A claim fails if the account is stopped, has no name for the platform, or already has a claimed run.

On an error, the run becomes `publish_uncertain` if it was `publishing`, and `failed` otherwise. A run that is already `published` stays so and keeps the message in `error`.

Sourcing sets `source_clip_id` with the clip's stats (`source_account_name`, `source_url`, `source_clip_view_count`, likes, shares, comments, saves, `source_clip_age_hours` at pick time, `viral_score`) and `queue_run_dir` (the run folder). Publishing sets `published_at`, `post_id` (the Instagram media ID or YouTube video ID) and `post_url`. The end-of-day report fills `post_view_count` once a post passes `app_settings.post_view_threshold`. Search and AI usage are recorded under `run_id`.

## Run folder

Media lives in an automatically derived flow queue: `data/queue/<account>/<flow>`. Each run folder is named `YYYYMMDD_HHMMSS_<author>_<clip_id>`.

```text
<queue>/
  <run>/
    source/   <author>_<clip_id>.json (manifest) and the downloaded video
    ai/       analysis.json, summary.txt, transcript.txt, youtube_title.txt, youtube_description.txt,
              reference_frame_1..3.jpg, watermark_candidates*.jpg, kick_regions_*.jpg, kick_placement_results.json
    editor/   <source>_edited.mp4, caption.txt, title.txt, description.txt,
              youtube_title.txt, youtube_description.txt, branding.json
  Archive/    published runs; failed publishes end in _failed
```

A folder is matched to its run by name, so archiving it does not break the link.

## Scheduling

### Plans

Each creator flow stores its current slice of the account's Instagram and YouTube plans in `account_creator_flow.instagram_plan` / `youtube_plan`. The first scheduler tick of the day builds them, and a new day's plan overwrites the old slice. Every slot still becomes a `clip` row, which is the history; there is no separate plan table. Use the regeneration DAG to move today's pending slots.

- The timezone is always `America/New_York`. Each flow owns its Instagram and YouTube posting windows.
- The target count is the flow's `*_posts_per_day`. A plan built mid-day is scaled to the part of the window left, but never below `*_min_posts_per_day` while it is inside that window.
- Slots are spread randomly but evenly over the window, at least `min_gap_minutes` apart (never less than 60 seconds). A full day that cannot fit raises an error.
- Creators are assigned to slots randomly, in proportion to their quotas.
- A flow has a stable `flow_name` and may share its creator with other flows in the same account. Each platform has target/minimum quotas and an enabled flag. The next scheduler tick automatically starts newly enabled flows; disabled platforms do not receive work.
- A platform with no account name gets no slots.

### Dispatch

Every minute, for each account and platform:

1. Close runs claimed by a pipeline for more than 2.5 hours (`STALE_RUN_AGE`) once their worker has stopped.
2. Skip pending slots more than 45 minutes old (`SLOT_GRACE`).
3. For each creator independently, re-send its queued run or queue its oldest due slot. One creator never blocks a different creator in the same account.
4. Trigger separate pipeline DAG runs. The `clipper_workers` pool still limits physical CPU use, but run state and retry ownership are per account + creator.

The worker pool can make slots wait, but it no longer serializes their state at account level.

## Sourcing

1. Take the creator assigned to the slot.
2. Exclude every `source_clip_id` the account already has in `clipper.clip`, posted or rejected. An account with a `publish_uncertain` run cannot source until it is [reconciled](#uncertain-publishes).
3. Use the flow's `candidate_cache`. The cache is keyed to the hashtag list and branding requirement, so changing either forces a new search.
4. If nothing cached is eligible, search Litescrape.
5. Try candidates best first until one downloads and passes the checks.
6. Put it on the run and write `source/`.

A clip that fails to download or has no video gets a `rejected` row. A clip is never picked twice.

### Filters and ranking

| Filter | Creator column |
|---|---|
| Posted within the window | `lookback_hours` |
| Keyword in caption (case-insensitive) or hashtags; empty matches all | `keyword_filter` |
| Minimum views | `minimum_view_count` |

```text
weighted  = likes*1.5 + comments*4 + shares*8 + saves*6
density   = weighted / max(views, 1) * 1000
score     = (density*2.5 + ln(1 + views)*12) / max(age_hours, 0.25) ^ 0.6
```

### Litescrape

The only TikTok search provider ([hashtag search API](https://litescrape.com/docs/tiktok-search-hashtag)). Do not change it without the owner's approval. Key: SSM `litescrape-api-key`.

- Each of `source_hashtags` is read from page 1, 30 results per page, up to 10 pages or until `has_more` is false. Clip IDs are de-duplicated across hashtags.
- Each page gets 5 tries on timeouts, connection errors, 429 and 5xx, with exponential backoff.
- HTTP 402 means credits ran out. Only successful pages are billed: see [COSTS.md](COSTS.md).

### Download and checks

- Allowed only if the creator has `download_video_files` and the author is in `authorized_download_profiles`. `app_settings.allow_download_bypass` skips this check.
- yt-dlp is tried first, then TikWM. H.264 and HEVC MP4 files are kept; other formats are converted to H.264 (300 s limit).
- The file must be non-empty and contain a video stream.
- With `require_source_kick_branding`, Gemini checks frames at 0.5, 1.5 and 3 seconds. The clip passes only if a frame shows the wordmark, black bar and URL text together with confidence ≥ 0.85. A clip without branding is rejected and the next is tried. A detector error does not reject it; a second error ends the attempt.

### Outcomes

A slot gets `app_settings.source_attempts_per_slot` attempts, and no new candidate is started after 8 minutes (`SOURCE_TIME_BUDGET_SECONDS`). If all attempts fail, the run is `skipped` (nothing eligible) or `failed` (an error occurred), and an email is sent.

## AI

Stage order: branding detection, caption detection, watermark detection, Kick placement, transcript and context, summary, YouTube text. All calls use Gemini `generateContent` with a `(10 s, gemini_timeout_seconds)` timeout, temperature 0.2 unless noted. Key: SSM `google-api-key`.

| Task | Prompt | Model setting | Notes |
|---|---|---|---|
| Kick branding in source | `overlay_detection.txt` | `gemini_model` | Needs all four evidence flags and confidence ≥ 0.85 |
| Source captions | `caption_detection.txt` | `gemini_model` | Ignored below 0.5 confidence; finds top, bottom or both |
| Source watermark | `watermark_detection.txt` | `watermark_model` | Temperature 0; confidence ≥ 0.7, box ≤ 0.15 high and ≤ 0.15 area; Kick and Twitch text excluded |
| Kick logo placement | `kick_placement.txt` | `kick_placement_model` | Temperature 0; marks protected areas and code picks the spot |
| Transcript and context | `context_analysis.txt` | `context_model` | Audio in; retried once if truncated; gives up to two hashtags |
| Summary | `summary_clip.txt`, or `summary_streamer.txt` if context is too thin | `gemini_model` | Empty output fails the stage |
| YouTube description | `youtube_description.txt` | `gemini_model` | Only for YouTube or ranked accounts; falls back to the summary |

Usage and cost are recorded in `reporting_gemini`. Prompts, audio, keys and responses are never stored there.

## Editing

FFmpeg renders in this order:

1. Remove a detected source watermark (`delogo`).
2. Center-crop with zoom 1.01.
3. Scale to fit 1080×1920, keeping the aspect ratio.
4. Apply `source_contrast`, `source_sharpness` and a slight color balance (red +0.005, blue −0.005).
5. Pad to 1080×1920 with black.
6. Draw the account watermark.
7. Overlay the Kick logo, if used.

Output is H.264 (`libx264`, medium, CRF 23, `yuv420p`) with AAC and `+faststart`; 20-minute limit. `trim_start_seconds` and `trim_end_seconds` cut the clip, and `audio_pitch_scale` changes pitch when it is not 1.

**Watermark.** The Instagram account name; the YouTube name for YouTube runs and accounts without Instagram. It is centred at `watermark_top_y` or `watermark_bottom_y`, or over the removed source watermark. Font: `watermark_font_file`, then `watermark_font_name`, then a system fallback (DejaVu Sans on Linux).

**Kick logo.** Added only if the source has no Kick branding and the creator has `kick_branding_path`. It goes at the bottom, or at the top when captions are only at the bottom. The AI's position is used if it is inside `kick_overlay_top_y`–`kick_overlay_bottom_y` and clear of the watermark; otherwise the nearest clear position is chosen. If no position avoids the watermark, the render fails. `branding.json` records `Manual`, `Original` or `None`.

**Text.** `caption.txt` is the clip caption, `title.txt` is `<title_prefix> - @<author>`, and `description.txt` is the AI summary (or the caption) plus the source hashtags.

## Publishing

The publisher takes the run's folder while the run is at `publisher` and its video and manifest have not changed for `ready_stability_seconds`. A publish is attempted **once**: moving the run to `publishing` is what starts the upload, so it cannot start twice. Success moves the folder to `Archive/`, and failure moves it to `Archive/<run>_failed`. An invalid Instagram token fails the run and leaves the folder in the queue.

### Instagram (Meta Graph v20.0)

1. Caption: `account.instagram_caption_file` verbatim if set; otherwise the description, the optional `caption_prefix` and hashtags. Maximum 2200 characters.
2. Upload the video (and `instagram_cover_image`, a JPEG up to 8 MiB) to R2 if configured, else S3 (`s3_*` settings plus the account's `s3_key_prefix`), else serve it from `media_base_url`.
3. Create a `REELS` container and poll it up to 60 times, 5 seconds apart.
4. Publish, retrying "not ready" up to 6 times with `10 × attempt` seconds.
5. Read the post's `permalink` into `post_url`. A failed lookup is logged and does not fail the post.

### YouTube

1. Gemini screens the metadata with `youtube_policy_screening.txt`. Anything but `allow`, or a failed screen, blocks the upload.
2. Exchange the refresh token for an access token.
3. Resumable upload with up to 5 attempts.

The title is the AI YouTube description (or the first paragraph of the caption) plus the streamer and other hashtags, within 100 characters. The API description is empty. Privacy is always public; category comes from the flow's `youtube_category_id`.

### Uncertain publishes

Before an upload, the run becomes `publishing`. After confirmation it becomes `published`. If the outcome is unknown, the run is `publish_uncertain`: it is never retried, and the account cannot source until you check the platform and reconcile. Pause the account, confirm the worker stopped, then on the host as `ubuntu`:

```bash
/home/ubuntu/venv/bin/python airflow/reconcile_publish.py --account ACCOUNT --run-id RUN_ID --source-clip-id CLIP_ID \
  --outcome published --verified-worker-stopped
```

Use `--outcome not_published` if it did not post. Then start the account again with the [account control DAG](DAGS.md#_clipper_restart_pipeline).

## Ranked YouTube (replay)

With a flow's `youtube_source_mode = instagram_top` and both account names, YouTube reposts the best Instagram clips instead of sourcing new ones. Without an Instagram name, that flow falls back to normal sourcing and fractional quotas round up.

- **Slots:** `floor(youtube_posts_per_day)`, plus one with probability equal to the fraction.
- **Window:** published Instagram runs from the flow's configured `youtube_source_days`, ending yesterday. Clips already used on YouTube are excluded.
- **Ranking:** Instagram Insights views (`instagram_insights_api_version`, v23.0 or newer), highest first; ties by publish time, clip ID and media ID.
- **Creators:** each gets up to `ceil(youtube_posts_per_day)` clips. The chosen clips are shuffled into slots.
- **Screening:** a clip that fails the policy screen is replaced by the next ranked one, both when ranking and just before upload.

Everything is on the slot's run row (`kind = 'youtube_replay'`). Ranking writes `source_clip_id` and its stats, `queue_run_dir` and creator onto each open slot; a slot left without a clip is `skipped`. If views or screening are unavailable, the slots stay open and ranking is retried.

## Platform credentials

Instagram Page tokens and YouTube refresh tokens are encrypted values on `clipper.account`. They are decrypted only inside the credential store; the SSM key is never written to PostgreSQL. On the host as `ubuntu`:

```bash
/home/ubuntu/venv/bin/python clipper-publisher/set_credentials.py ACCOUNT instagram
/home/ubuntu/venv/bin/python clipper-publisher/set_credentials.py ACCOUNT youtube
```

Paste one line of JSON at the hidden prompt: Instagram needs `access_token`, YouTube needs `refresh_token`. Add `--authorize` to exchange a new Instagram user token for a Page token, or to run the YouTube OAuth login. Instagram Page tokens do not expire and are not auto-renewed; a YouTube access token is fetched for every upload.

## Settings by stage

| Stage | Account and creator columns | `app_settings` | SSM |
|---|---|---|---|
| Scheduling | hours, `min_gap_minutes`, `timezone`, posts per day | — | — |
| Sourcing | creator `source_hashtags`, `keyword_filter`, `require_source_kick_branding`; flow `lookback_hours`, `minimum_view_count` | `source_attempts_per_slot`, `allow_download_bypass` | `litescrape-api-key` |
| AI | `streamer_name`, `streamer_hashtag` | `gemini_model`, `watermark_model`, `kick_placement_model`, `context_model`, `gemini_timeout_seconds` | `google-api-key` |
| Editing | account names, `kick_branding_path` | `title_prefix`, `source_*`, `watermark_*`, `kick_overlay_*`, `trim_*`, `audio_pitch_scale` | — |
| Publishing | account `instagram_user_id`; flow captions, cover, category, and automatic account/creator object prefix | `ready_stability_seconds`, `facebook_app_id`, `youtube_client_id`, `media_base_url`, `r2_*`, `s3_*` | `facebook-app-secret`, `youtube-client-secret`, `google-api-key`, `r2-*` |
