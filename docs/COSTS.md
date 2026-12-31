# Costs

## Monthly summary

| Item | Monthly |
|---|---|
| EC2 server (`t4g.small`) | CA$17.20 |
| Public IPv4 address | CA$5.10 |
| EBS volume | CA$2.25 |
| EBS snapshots | CA$1.70 |
| S3 media storage | under CA$0.10 |
| Data transfer, SSM, KMS | CA$0 |
| Gemini | CA$1.50–4 |
| Litescrape (TikTok search) | CA$0 on free credits, then under CA$1 |
| Instagram, YouTube, TikWM, email, Cloudflare tunnel | CA$0 |
| **Total** | **about CA$28–31** |

The Apify Starter plan (US$19, about CA$26.60 a month) is no longer used. It is billed until cancelled and is not in the total.

Estimates from January 2027, before tax and AWS credits, at 1.4021 CAD per USD (`gemini_usage.py`, dated 2026-10-22).

Figures checked 2026-12-29. In the details below, AWS amounts are USD from Cost Explorer before credits, and other usage comes from PostgreSQL. Prices and plan terms change, so re-check before relying on them.

## Deadlines

| Date | What happens | Action |
|---|---|---|
| 2026-12-31 | The `t4g.small` [free trial](https://repost.aws/articles/ARi_gf6vo6TuqNtMQdiYPKyA/announcing-amazon-ec2-t4g-free-trial-extension) ends; EC2 compute starts costing about US$12/month. | Expect the higher bill. |
| 2027-04-11 | The AWS **Free account plan** ends, sooner if credits run out. [AWS then closes the account](https://docs.aws.amazon.com/awsaccountbilling/latest/aboutv2/free-tier-plans.html). | **Upgrade to the Paid plan before then.** |

Remaining AWS credit: US$83.35. It offsets the whole AWS bill today.

## AWS (`us-east-2`)

| Resource | Monthly | Basis |
|---|---|---|
| EC2 `t4g.small`, always on | US$12.26 | 730 h at US$0.0168; free until 2026-12-31 |
| Public IPv4 address | US$3.65 | 730 h at US$0.005 |
| EBS volume, 20 GB gp3 | US$1.60 | US$0.08 per GB |
| EBS snapshots, daily, 2 kept | about US$1.05–1.40 | Changed blocks only; policy `clipper-daily-snapshots` |
| S3 media bucket | under US$0.05 | About 0.13 GB; objects under `vrlclipmoments/` expire after 3 days |
| Data transfer out | US$0 | About 4 GB, within the 100 GB free allowance |
| SSM Parameter Store, KMS | US$0 | Standard parameters; requests within free limits |

Possible extras: burstable instances can charge for sustained CPU above baseline, and each Cost Explorer API request costs US$0.01. No CloudWatch alarms or custom metrics exist.

Past charges before credits (EC2 compute free):

| Month | EBS and snapshots | Public IPv4 and networking | Total |
|---|---|---|---|
| Oct 2026 | US$1.57 | US$2.51 | US$4.08 |
| Nov 2026 | US$2.85 | US$3.60 | US$6.45 |
| Dec 2026 (to the 28th) | US$2.60 | US$3.36 | US$5.98 (includes US$0.02 Cost Explorer) |

## Litescrape (TikTok search)

A search is made only when a creator's candidate cache has nothing eligible. It reads 5–7 pages, one credit each; see [Litescrape](PIPELINE.md#litescrape). The account started with 2,500 free credits; after that it is US$0.15 per 1,000 requests, prepaid from US$10. Even 100 requests a day is about US$0.45 a month.

The app records each successful page at CA$0.210315 per 1,000 (`LITESCRAPE_CAD_PER_1000` in `common/reporting.py`). Rows recorded before 2026-12-29 count results from the previous provider at their own rates, so December totals mix both.

## Gemini

Paid-tier list prices, US$ per million tokens ([pricing](https://ai.google.dev/gemini-api/docs/pricing)):

| Model | Input | Output | Used for |
|---|---|---|---|
| `gemini-2.5-flash-lite` | 0.10 (audio 0.30) | 0.40 | Branding, captions, summaries, YouTube metadata and policy |
| `gemini-3.5-flash-lite` | 0.30 | 2.50 | Watermark detection, transcription context, Kick placement |

A post costs roughly US$0.005 in Gemini calls. Recorded: Oct US$2.44, Nov US$2.66, Dec US$1.35.

Caveats:

- Google does not bill refused prompts, HTTP errors, or answers stopped for reasons such as recitation, so these are recorded at zero ([billing rules](https://ai.google.dev/gemini-api/docs/billing)).
- `gemini-3.5-flash-lite` calls recorded before 2026-12-30 have no stored cost; the dashboard prices them from their token counts.
- From December 9 to 16, YouTube policy screening ran about 1,700 times a day for 12 clips, mostly prompts Gemini refused. A refusal now rejects the clip instead of being retried.
- Whether the API key is billed or on the free tier was not checked.

## No charge at current volume

- Instagram Graph API and YouTube Data API (within its daily quota)
- TikWM download fallback and yt-dlp
- Alert email over SMTP
- Cloudflare quick tunnel
- Airflow and PostgreSQL (on the same EC2 host)

## Checking actual spend

AWS, before credits:

```bash
aws ce get-cost-and-usage --profile clipper --region us-east-1 \
  --time-period Start=2027-01-01,End=2027-02-01 --granularity MONTHLY --metrics UnblendedCost \
  --filter '{"Dimensions":{"Key":"RECORD_TYPE","Values":["Usage"]}}' \
  --group-by Type=DIMENSION,Key=SERVICE
aws freetier get-account-plan-state --profile clipper --region us-east-1
```

Search (CAD) and priced Gemini calls (USD), on the host:

```bash
sudo -u postgres psql -d clipper_state <<'SQL'
SELECT substr(occurred_at,1,7) AS month, sum(coalesce(results,0) * cad_per_1000::numeric) / 1000 AS search_cad
FROM clipper.reporting_apify GROUP BY 1 ORDER BY 1;
SELECT substr(occurred_at,1,7) AS month, count(*) AS calls, count(cost_usd) AS priced, sum(cost_usd::numeric) AS usd
FROM clipper.reporting_gemini GROUP BY 1 ORDER BY 1;
SQL
```
