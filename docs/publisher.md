# Publisher

ClipPublisher consumes edited runs dispatched by Airflow and publishes to the assigned platform. Instagram and YouTube publishing outcomes, seen history, replay plans, credentials, and usage records are stored in PostgreSQL.

Instagram Page tokens and YouTube refresh tokens are in `clipper.credential_state`; API secrets are in [SSM](aws-ssm.md). Never supply a token through a checked-in file or DAG parameter.

## Platform credentials

On the host, as `ubuntu`, store a credential for an account:

```bash
/home/ubuntu/venv/bin/python clipper-publisher/set_credentials.py ACCOUNT_ID instagram
/home/ubuntu/venv/bin/python clipper-publisher/set_credentials.py ACCOUNT_ID youtube
```

Paste a single-line JSON object at the hidden prompt: Instagram requires `access_token`; YouTube requires `refresh_token`. The command replaces that platform's existing credential. For a registered account, `instagram --authorize` exchanges a new user token for a long-lived one, and `youtube --authorize` runs the OAuth login.

Instagram requires a reachable public media URL or configured remote object storage. The pipeline checks this configuration before sourcing and again before claiming an edited item; reachability still depends on the external service. YouTube replay plans select eligible previously published Instagram runs and retain per-run outcomes in PostgreSQL. Media remains in the queue/archive or remote media store; publish state does not.

The `clipper_cleanup` DAG deletes expired videos at 4 a.m.; see [Airflow operations](airflow.md#daily-cleanup).

Before an Instagram publish, the pipeline records a publish intent; after confirmation it records the clip in seen history. Do not retry an uncertain publish without checking the platform: doing so can duplicate a post. The replay plan tracks scheduled slots, attempts, and results separately from Instagram clip runs.
