# Editor

ClipEditor transforms the source video into the configured vertical output, applies the creator's Kick branding (`account_creator.kick_branding_path`, if set) and account watermark, and writes the edited media and publishing metadata into the run's artifact directory. The watermark is the Instagram account name, or the YouTube account name for a YouTube run and for accounts without Instagram. Video and watermark settings are in `clipper.app_settings`.

The editor reads its creator snapshot and stage status from PostgreSQL. Video output and diagnostics are stored with the run's artifacts. It advances the run to publishing by updating PostgreSQL.

Inputs include the source manifest/video and `ai/analysis.json`. Outputs under `editor/` include the edited MP4, `branding.json`, caption, title, description, and YouTube metadata.
