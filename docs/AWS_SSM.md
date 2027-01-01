# AWS and secrets

API secrets and the platform credential encryption key are in AWS Systems Manager Parameter Store (`us-east-2`) as `SecureString` parameters under `/clipper/prod/shared/`. Workers read them through the EC2 instance role when they need them. Per-account platform tokens are AES-GCM ciphertext on `clipper.account`; see [STATE.md](STATE.md). Do not put plaintext secret values in database settings, repository files, DAG parameters, XCom, or logs.

| Parameter | Used for |
|---|---|
| `google-api-key` | Gemini |
| `litescrape-api-key` | TikTok search |
| `facebook-app-secret` | Instagram token checks and exchange |
| `youtube-client-secret` | YouTube login and uploads |
| `alert-email-username`, `alert-email-password` | Alert emails |
| `airflow-admin-password` | Airflow UI, written by `airflow/bootstrap_admin.py` |
| `dashboard-admin-username` | Clipper dashboard Admin login |
| `dashboard-admin-password` | Clipper dashboard Admin login; generated on first install if absent |
| `credential-encryption-key` | 32-byte AES-GCM key, base64-encoded, for per-account platform token ciphertext in `clipper.account` |

A parameter that does not exist counts as unset. Change one with `aws ssm put-parameter --overwrite --type SecureString`, keeping the value out of shell history. Do not put AWS access keys on the host.

Facebook and YouTube client secrets may be overridden per account at:

- `/clipper/prod/accounts/<account>/facebook-app-secret`
- `/clipper/prod/accounts/<account>/youtube-client-secret`

Runtime code falls back to the matching shared parameter when an account-specific value is absent. Cloudflare R2 is no longer an app configuration option; publishing uses Amazon S3.

For Airflow UI access, the webserver binds to `127.0.0.1:8080` by default. The installed Cloudflare quick tunnel provides HTTPS but its hostname is temporary. For a stable bookmark, configure a named Cloudflare Tunnel and a domain you control. A public Elastic IP with port 8080 is possible but exposes plain HTTP; do not open it broadly.
