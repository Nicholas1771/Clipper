# Clipper

Clipper creates short-form videos and publishes them to the owner's Instagram and YouTube accounts. Apache Airflow orchestrates every pipeline run; PostgreSQL is the source of truth for runtime state.

```text
Airflow -> Sourcer -> AI -> Editor -> Publisher
              |         |       |
              +--------- PostgreSQL ---------+
```

Video and media files remain pipeline artifacts. Queue status, schedules, account and creator configuration, host settings, credentials, replay plans, publishing history, and usage records live in PostgreSQL, and API secrets in AWS SSM Parameter Store. No `.env` files are used.

## Documentation

- [Pipeline](docs/PIPELINE.md): scheduling, sourcing, AI, editing and publishing
- [DAGs](docs/DAGS.md)
- [State and data](docs/STATE.md)
- [Production deployment](docs/PRODUCTION_DEPLOYMENT.md)
- [Local development](docs/LOCAL_DEVELOPMENT.md)
- [AWS and secrets](docs/AWS_SSM.md)
- [Dashboard](docs/DASHBOARD.md)
- [Costs](docs/COSTS.md)
- [Privacy policy](docs/privacy.md)

Each application directory contains its dependency manifest, source, and focused tests.
