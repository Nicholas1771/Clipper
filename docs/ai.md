# AI

ClipAI uses Gemini for source analysis, caption/context generation, summaries, and YouTube metadata. Publisher may also use Gemini to screen YouTube titles and descriptions before upload.

Prompts are repository assets. Models and the timeout are set in `clipper.app_settings`, and the API key is the [SSM](aws-ssm.md) parameter `google-api-key`. Request usage and cost metadata are recorded in PostgreSQL; prompts, credentials, audio, and generated text are not stored in the usage ledger.

AI analysis output is an artifact attached to the run. Queue phase and creator/reporting metadata are stored in PostgreSQL. See [State and data](state.md).

Prompts live in `clipper-ai/ai-prompt`. Run artifacts include `ai/analysis.json`, `ai/summary.txt`, `ai/youtube_title.txt`, and `ai/youtube_description.txt`; the editor reads these rather than invoking Gemini again.
