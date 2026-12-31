# Clipper

Clipper creates short-form videos and publishes them to the owner's Instagram and YouTube accounts. Apache Airflow orchestrates every pipeline run; PostgreSQL is the source of truth for runtime state.

```text
Airflow -> Sourcer -> AI -> Editor -> Publisher
              |         |       |
              +--------- PostgreSQL ---------+
```

Video and media files remain pipeline artifacts. Queue status, schedules, account and creator configuration, host settings, credentials, replay plans, publishing history, and usage records live in PostgreSQL, and API secrets in AWS SSM Parameter Store. No `.env` files are used.

## Documentation

- [Documentation index](docs/index.md)
- [State and data](docs/state.md)
- [Local development](docs/local-development.md)
- [Production deployment](docs/production-deployment.md)
- [AWS and secrets](docs/aws-ssm.md)
- [Airflow](docs/airflow.md)
- [Scheduler](docs/scheduler.md)
- [Sourcer](docs/sourcer.md) and [Litescrape](docs/litescrape.md)
- [AI](docs/ai.md)
- [Editor](docs/editor.md)
- [Publisher](docs/publisher.md)
- [Privacy policy](docs/privacy.md)

Each application directory contains its dependency manifest, source, and focused tests.
