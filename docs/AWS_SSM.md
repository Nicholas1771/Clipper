# AWS and secrets

API secrets and the platform credential encryption key are in AWS Systems Manager Parameter Store (`us-east-2`) as `SecureString` parameters under `/clipper/prod/shared/`. Workers read them through the EC2 instance role when they need them. Per-account platform tokens are AES-GCM ciphertext on `clipper.account`; see [STATE.md](STATE.md). Do not put plaintext secret values in database settings, repository files, DAG parameters, XCom, or logs.

| Parameter | Used for |
|---|---|
| `google-api-key` | Gemini |
| `litescrape-api-key` | TikTok search |
| `facebook-app-secret` | Instagram token checks and exchange |
| `youtube-client-secret` | YouTube login and uploads |
| `r2-access-key-id`, `r2-secret-access-key` | R2 media storage; only if R2 is configured |
| `alert-email-username`, `alert-email-password` | Alert emails |
| `airflow-admin-password` | Airflow UI, written by `airflow/bootstrap_admin.py` |
| `dashboard-admin-username` | Clipper dashboard Admin login |
| `dashboard-admin-password` | Clipper dashboard Admin login; generated on first install if absent |
| `credential-encryption-key` | 32-byte AES-GCM key, base64-encoded, for per-account platform token ciphertext in `clipper.account` |

A parameter that does not exist counts as unset. Change one with `aws ssm put-parameter --overwrite --type SecureString`, keeping the value out of shell history. Do not put AWS access keys on the host.

For Airflow UI access, the webserver binds to `127.0.0.1:8080` by default. The installed Cloudflare quick tunnel provides HTTPS but its hostname is temporary. For a stable bookmark, configure a named Cloudflare Tunnel and a domain you control. A public Elastic IP with port 8080 is possible but exposes plain HTTP; do not open it broadly.
