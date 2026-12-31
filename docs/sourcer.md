# Sourcer

ClipSourcer fetches TikTok candidates for the creator assigned to the Airflow run, filters and ranks them, and writes the selected source manifest and optional video to the run's media directory.

Candidate caches, attempted IDs, seen history, run status, creator snapshots, and reporting context are stored in PostgreSQL. Each run must have an assigned creator when an account has multiple creators. Candidates are reserved before downstream processing; a clip becomes seen only after a successful publish.

Set sourcing targets, filters, and download permissions per creator in `clipper.account_creator`. See [Litescrape](litescrape.md) for the search provider and [State and data](state.md) for persistence boundaries.

The selected manifest and downloaded video are placed under the run's `source/` directory. The run's PostgreSQL queue record identifies those artifacts and carries the creator snapshot to later stages.

## Selection filters

Candidates come from the PostgreSQL cache. Litescrape is queried for the creator's `source_hashtags`, all pages, only when the cache has nothing eligible.

Applied before any download:

| Filter | Setting |
|---|---|
| Posted within the lookback window | creator `lookback_hours` |
| Keyword in caption or hashtags | creator `keyword_filter` |
| Minimum views | creator `minimum_view_count` |
| Not already published or attempted | PostgreSQL history |

Survivors are ranked by engagement per view (shares weigh most, then saves, comments, likes) plus the logarithm of views, divided by age to the power 0.6.

## Download and checks

Candidates are tried one at a time, best first, and the first that passes is used.

1. Download permission: the author must be in the creator's `authorized_download_profiles` with `download_video_files` on. `app_settings.allow_download_bypass` skips this check.
2. Download through yt-dlp, then TikWM. H.264 and HEVC MP4 files are kept as downloaded, because the editor re-encodes its output; other formats are converted to H.264 first.
3. The file must be non-empty and contain a video stream.
4. With `require_source_kick_branding`, Gemini checks frames at 0.5, 1.5 and 3 seconds. One frame must show the Kick wordmark, black bar and URL text together, with confidence of at least 0.85.

A clip that fails the branding check is marked attempted. A detector error does not reject it; two errors in one attempt end the attempt. A slot gets `app_settings.source_attempts_per_slot` attempts (default 3), and no new candidate is tried after 8 minutes.

## Performance

Filtering and ranking are effectively instant and the branding check takes seconds; downloading dominates. Keep yt-dlp current (see `clipper-sourcer/requirements.txt`), so fewer clips fall back to the other downloaders. A possible further improvement, not yet implemented, is to check branding from the first few seconds before downloading the whole video.
