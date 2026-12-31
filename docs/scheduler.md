# Scheduler

Airflow owns all scheduling. `clipper-scheduler` contains reusable plan-building logic; it is not a persistent service.

The scheduler creates separate Instagram and YouTube plans from PostgreSQL account/creator settings, timezone, quotas, and posting windows. It honors minimum spacing, assigns creators to runs, and records the plan and run rows in PostgreSQL. YouTube replay selection can choose recent successful Instagram posts; see [Publisher](publisher.md).

Account-level daily quotas are derived from the sum of creators' platform quotas; a platform without an account name in `clipper.account` has none. Fractional YouTube quotas are supported when `source_youtube_from_instagram_ranked` is on; each day's plan determines whether a fractional slot is scheduled.

One worker processes every account in turn, so a slot may start up to 45 minutes late (`SLOT_GRACE`) before it is skipped. The dispatcher also closes runs left `running` for more than 2.5 hours once their worker has stopped.

Before dispatching a replay, the scheduler checks that publisher settings and saved replay slots match the platform plan. An invalid or conflicting plan fails closed rather than re-ranking or uploading; inspect the plan and history before correcting it.

Use Airflow DAG controls to pause or activate schedules. PostgreSQL records schedule activation, platform plans, and run status.
