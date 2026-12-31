# Litescrape (TikTok search)

ClipSourcer retrieves TikTok candidates from the [litescrape.com hashtag search](https://litescrape.com/docs/tiktok-search-hashtag). Do not change the provider without the owner's approval.

Creator records define the hashtag, keyword, lookback, minimum views, and whether authorized source videos may be downloaded. Only hashtag sourcing is supported. Candidate cache and attempted/seen history are PostgreSQL state.

## Configuration

The SSM parameter `/clipper/prod/shared/litescrape-api-key`; see [AWS and secrets](aws-ssm.md). Do not save it in creator rows or source control.

## Requests

- A search runs only when the creator's candidate cache has nothing eligible.
- The creator's `source_hashtags` may list several hashtags. Each is read and duplicates are merged; the creator's keyword filter applies to all of them. Navaeh uses `nevaehakira` and `nevaeh`.
- Each search reads every hashtag from the first page, 30 results per page (the maximum), until `has_more` is false (usually 5–8 pages per hashtag, 10 at most). No cursor is kept between searches.
- Each page gets 5 tries on timeouts, connection errors, 429 and 5xx, with the same cursor. If a page still fails, the other pages already fetched are used.
- A scheduled slot that finds nothing searches again, up to `app_settings.source_attempts_per_slot` times.

## Behaviour seen on 2026-12-29

- Results have no sort or date option, and old and new posts are mixed.
- A second full read returned mostly the same clips. Two extra reads raised eligible clips from 11 to 13 (`#n3on`), 17 to 19 (`#nevaehakira`) and 65 to 76 (`#blueface`).

## Cost and reporting

Each successful page costs one credit: 2,500 free, then US$0.15 per 1,000 with a US$10 minimum top-up. Failed requests are free. HTTP 402 means the credits ran out.

Publish alerts and the daily report count successful pages as search requests and price them at list price, including while free credits last.
