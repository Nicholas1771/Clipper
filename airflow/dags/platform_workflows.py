from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
import logging
import re
import subprocess
from typing import Any

from airflow import DAG
from airflow.configuration import conf
from airflow.exceptions import AirflowFailException
from airflow.models.param import Param
from airflow.models.dag import DagModel
from airflow.models.dagrun import DagRun
from airflow.models.pool import Pool
from airflow.models.variable import Variable
from airflow.operators.python import PythonOperator, ShortCircuitOperator
from airflow.operators.trigger_dagrun import TriggerDagRunOperator
from airflow.utils.session import create_session

from airflow_alerts import capture_task_failure, send_airflow_email, send_airflow_failure_alert
from clipper_platform_accounts import load_platform_accounts
from clipper_state import (
    platform_is_stopped,
    connect_state_db,
    fail_unprepared_youtube_slots,
    finalize_failed_platform_run,
    get_clip_run,
    is_platform_run,
    reset_queued_clip_run,
    source_retry_is_safe,
)
from common.run_store import ACTIVE_STAGES
from clipper_pipeline_setup import (
    PLATFORMS,
    SHARED_SCHEDULER_DAG_ID,
    publish_clip_dag_id,
    scheduler_dag_id,
    youtube_preparation_dag_id,
)

logger = logging.getLogger(__name__)


class WorkerCommandFailed(RuntimeError):
    pass


_SECRET_QUERY = re.compile(r"((?:access_token|refresh_token|client_secret|token|key)=)[^&\s\"']+")


def _run(command: list[str], timeout: int) -> str:
    result = subprocess.run(command, capture_output=True, text=True, timeout=timeout, check=False)
    output = _SECRET_QUERY.sub(r"\1***", result.stderr[-20000:]).strip()
    if result.returncode:
        raise WorkerCommandFailed(f"Command failed with status {result.returncode}: {output[-4000:]}")
    if output:
        logger.info("Worker output:\n%s", output)
    return result.stdout.strip()


def find_due(account: str, platform: str) -> list[dict[str, object]]:
    output = _run(
        ["sudo", "-n", "/usr/local/sbin/clipper-airflow-platform-scheduler", account, platform, "dispatch"], 930,
    )
    items = json.loads(output)
    if not isinstance(items, list):
        raise RuntimeError("Platform scheduler returned an invalid result.")
    result = []
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("run_id"), str):
            raise RuntimeError("Platform scheduler returned an invalid run.")
        run_id = item["run_id"]
        result.append({"conf": {"clip_run_id": run_id}, "trigger_run_id": run_id})
    return result


def generate_plan(account: str, platform: str) -> dict[str, object]:
    output = _run(
        ["sudo", "-n", "/usr/local/sbin/clipper-airflow-platform-scheduler", account, platform, "generate"], 90,
    )
    plan = json.loads(output)
    if not isinstance(plan, dict) or plan.get("account_id") != account or plan.get("platform") != platform:
        raise RuntimeError("Platform scheduler returned an invalid plan.")
    return plan


def youtube_preparation_due(account: str, **context: Any) -> list[dict[str, object]]:
    dag_id = youtube_preparation_dag_id(account)
    with create_session() as session:
        active = session.query(DagRun).filter(
            DagRun.dag_id == dag_id, DagRun.state.in_(["queued", "running"]),
        ).first()
        if active is not None:
            return []
    connection = connect_state_db()
    try:
        with connection.cursor() as cursor:
            if platform_is_stopped(cursor, account, "youtube"):
                return []
            cursor.execute(
                "SELECT slot_key, stage FROM clipper.clip_runs "
                "WHERE account_id=%s AND stage = ANY(%s) "
                "ORDER BY slot_at, run_id LIMIT 1",
                (account, list(ACTIVE_STAGES)),
            )
            active = cursor.fetchone()
            if active and (active[1] != "queued" or not active[0].startswith("youtube-")):
                return []
            if active is None:
                cursor.execute(
                    "SELECT 1 FROM clipper.clip_runs WHERE account_id=%s AND slot_key LIKE 'youtube-%%' "
                    "AND stage='pending' AND slot_at <= now() LIMIT 1",
                    (account,),
                )
                if cursor.fetchone() is None:
                    return []
    finally:
        connection.close()
    tick = context["dag_run"].run_id
    run_id = "prepare_" + hashlib.sha256(tick.encode()).hexdigest()
    return [{"conf": {}, "trigger_run_id": run_id}]


def reset_untriggered(context: dict[str, Any]) -> None:
    try:
        task = context["task_instance"]
        suffix = task.task_id.removeprefix("trigger_clip")
        arguments = task.xcom_pull(task_ids=f"find_due{suffix}")
        if not isinstance(arguments, list) or not 0 <= task.map_index < len(arguments):
            raise RuntimeError("Cannot identify the failed platform trigger.")
        run_id = arguments[task.map_index].get("trigger_run_id")
        if not isinstance(run_id, str) or not reset_queued_clip_run(run_id):
            raise RuntimeError("Could not reset the failed platform trigger.")
    finally:
        capture_task_failure(context)


def resolve_run(account: str, platform: str, **context: Any) -> str:
    conf = context["dag_run"].conf or {}
    run_id = conf.get("clip_run_id")
    if not run_id:
        creator = str(conf.get("creator_id") or context["params"].get("creator_id") or "").strip().lower()
        if not creator:
            raise ValueError("Provide creator_id for an ad-hoc clip.")
        run_id = _run(
            ["sudo", "-n", "/usr/local/sbin/clipper-airflow-adhoc", account, creator, platform], 90,
        )
    if not isinstance(run_id, str) or not run_id:
        raise ValueError("No clip run ID was supplied.")
    run = get_clip_run(run_id)
    if (
        run is None
        or run["account_id"] != account
        or run["platforms"] != [platform]
        or not is_platform_run(run["slot_key"])
    ):
        raise ValueError("Clip run does not belong to this account and platform.")
    return run_id


def run_stage(account: str, platform: str, stage: str, clip_run_id: str, **context: Any) -> str:
    dag_run = context["dag_run"]
    owner = hashlib.sha256(f"{dag_run.dag_id}\0{dag_run.run_id}".encode()).hexdigest()
    try:
        return _run(
            ["sudo", "-n", "/usr/local/sbin/clipper-airflow-stage", account, clip_run_id, platform, stage, owner],
            7500,
        )
    except WorkerCommandFailed as error:
        if stage == "source":
            try:
                safe = source_retry_is_safe(clip_run_id, account, platform)
            except Exception:
                logger.exception("Could not verify whether the source worker can safely be retried.")
                raise AirflowFailException("Source retry safety could not be verified; inspect the run.") from error
            if safe:
                raise
        raise AirflowFailException("Worker failed after or during its claim; inspect the run before recovery.") from error
    except subprocess.TimeoutExpired as error:
        raise AirflowFailException("Worker command timed out; inspect the worker and run before recovery.") from error
    except (OSError, subprocess.SubprocessError) as error:
        raise AirflowFailException("Worker command could not be verified; inspect the run before recovery.") from error


def needs_remaining_stages(clip_run_id: str) -> bool:
    run = get_clip_run(clip_run_id)
    if run is None:
        raise ValueError("Clip run disappeared.")
    if run["stage"] in {"published", "skipped"}:
        return False
    if run["stage"] != "ai":
        raise RuntimeError("Source stage did not produce an AI-ready clip.")
    return True


def mark_failed(context: dict[str, Any]) -> None:
    try:
        dag_run = context.get("dag_run")
        if dag_run is not None:
            run_id = (dag_run.conf or {}).get("clip_run_id")
            task = context.get("task_instance")
            if not run_id and task is not None:
                run_id = task.xcom_pull(task_ids="resolve_run")
            if isinstance(run_id, str):
                owner = hashlib.sha256(f"{dag_run.dag_id}\0{dag_run.run_id}".encode()).hexdigest()
                finalize_failed_platform_run(run_id, owner, dag_run_id=dag_run.run_id)
    except Exception:
        logger.exception("Could not safely finalize the failed platform run; manual reconciliation is required.")
    finally:
        send_airflow_failure_alert(context)


def regenerate_platform_schedule(**context: Any) -> list[dict[str, object]]:
    params = context["params"]
    account = params["account_id"].strip().lower()
    platform = params["platform"]
    output = _run(
        ["sudo", "-n", "/usr/local/sbin/clipper-airflow-platform-regenerate", account, platform], 200,
    )
    result = json.loads(output)
    if not isinstance(result, list):
        raise RuntimeError("Platform regeneration returned an invalid result.")
    return result


def notify_platform_regeneration(plans: list[dict[str, object]]) -> None:
    from common.alerts import format_schedule_time

    lines = ["Summary", f"Pipelines updated: {len(plans)}"]
    for plan in plans:
        slots = plan.get("slots")
        if not isinstance(slots, list) or not all(isinstance(slot, str) for slot in slots):
            raise RuntimeError("Platform regeneration returned invalid slots.")
        lines.extend([
            "", "Schedule",
            f"Account: {plan.get('account_id')}",
            f"Platform: {plan.get('platform')}",
            f"Date: {plan.get('date')}",
            f"Regenerated posts: {len(slots)}",
        ])
        lines.extend(
            f"Post {index}: {format_schedule_time(datetime.fromisoformat(slot))}"
            for index, slot in enumerate(slots, 1)
        )
        if not slots:
            lines.append("No pending posts needed rescheduling.")
    if not send_airflow_email(subject="Schedule regeneration", body="\n".join(lines)):
        raise RuntimeError("Schedules were regenerated, but the notification could not be sent.")


def make_regeneration() -> DAG:
    dag = DAG(
        dag_id="_clipper_create_pipeline_schedule",
        description="Regenerate pending slots for one platform, without changing history or replay slots.",
        start_date=datetime(2024, 1, 1, tzinfo=timezone.utc),
        schedule=None,
        catchup=False,
        params={
            "account_id": Param("all", type="string", description="Enabled account ID, or all."),
            "platform": Param("instagram", enum=list(PLATFORMS), description="Platform to regenerate."),
        },
        default_args={"owner": "clipper", "retries": 0, "on_failure_callback": capture_task_failure},
        max_active_runs=1,
        on_failure_callback=send_airflow_failure_alert,
        tags=["clipper", "scheduler"],
    )
    with dag:
        regeneration = PythonOperator(
            task_id="regenerate_pending_slots", python_callable=regenerate_platform_schedule,
        )
        notification = PythonOperator(
            task_id="notify_regeneration", python_callable=notify_platform_regeneration,
            op_args=[regeneration.output], retries=2,
        )
        regeneration >> notification
    return dag


def activate_platform_schedules(**context: Any) -> list[dict[str, object]]:
    selector = context["params"]["account_id"].strip().lower()
    allow_uncertain = context["params"]["allow_uncertain"]
    if not isinstance(allow_uncertain, bool):
        raise ValueError("allow_uncertain must be a boolean.")
    accounts = load_platform_accounts()
    if selector != "all":
        if selector not in accounts:
            raise ValueError("Account is not active in the account registry.")
        accounts = (selector,)
    if not accounts:
        raise ValueError("No enabled accounts are available for cutover.")
    if conf.getint("core", "parallelism") < 2:
        raise RuntimeError("Airflow parallelism must be at least 2 so schedules can run during clip processing.")
    with create_session() as session:
        pool = Pool.get_pool("clipper_workers", session=session)
        if pool is None or pool.slots != 1:
            raise RuntimeError("The clipper_workers pool must exist and have exactly one slot.")
        shared = DagModel.get_dagmodel(SHARED_SCHEDULER_DAG_ID, session=session)
        if shared is None or not shared.is_active or shared.is_paused:
            raise RuntimeError(f"Required DAG {SHARED_SCHEDULER_DAG_ID} is missing, inactive, or paused.")
        for account in accounts:
            for platform in PLATFORMS:
                required = [publish_clip_dag_id(account, platform)]
                if platform == "youtube":
                    required.append(youtube_preparation_dag_id(account))
                for dag_id in required:
                    model = DagModel.get_dagmodel(dag_id, session=session)
                    if model is None or not model.is_active or model.is_paused:
                        raise RuntimeError(f"Required DAG {dag_id} is missing, inactive, or paused.")
    command = ["sudo", "-n", "/usr/local/sbin/clipper-airflow-platform-activate", selector]
    if allow_uncertain:
        command.append("--allow-uncertain")
    result = json.loads(_run(command, 200))
    if not isinstance(result, list):
        raise RuntimeError("Platform activation returned an invalid result.")
    return result


def notify_platform_cutover(accounts: list[dict[str, object]]) -> None:
    lines = ["Summary", f"Accounts: {len(accounts)}"]
    for account in accounts:
        lines.extend([
            "", "Schedule",
            f"Account: {account.get('account_id')}",
            f"Start date: {account.get('start_date')}",
            f"Unresolved publish outcomes: {'yes' if account.get('unresolved_publish_outcomes') else 'no'}",
        ])
    if not send_airflow_email(subject="Platform workflow cutover scheduled", body="\n".join(lines)):
        raise RuntimeError("The cutover was scheduled, but the notification could not be sent.")


def make_activation() -> DAG:
    dag = DAG(
        dag_id="_clipper_activate_platform_workflows",
        description="Schedule platform workflow cutover for the next local day.",
        start_date=datetime(2024, 1, 1, tzinfo=timezone.utc),
        schedule=None,
        catchup=False,
        params={
            "account_id": Param("all", type="string", description="Enabled account ID, or all."),
            "allow_uncertain": Param(
                False, type="boolean",
                description="Accept duplicate-post risk from unresolved previous publish outcomes.",
            ),
        },
        default_args={"owner": "clipper", "retries": 0, "on_failure_callback": capture_task_failure},
        max_active_runs=1,
        on_failure_callback=send_airflow_failure_alert,
        tags=["clipper", "scheduler", "cutover"],
    )
    with dag:
        activation = PythonOperator(task_id="schedule_cutover", python_callable=activate_platform_schedules)
        notification = PythonOperator(
            task_id="notify_cutover", python_callable=notify_platform_cutover,
            op_args=[activation.output], retries=2,
        )
        activation >> notification
    return dag


def schedule_enabled(account: str, platform: str) -> bool:
    settings = Variable.get("clipper_scheduler_enabled", default_var={}, deserialize_json=True)
    if not isinstance(settings, dict):
        raise ValueError("clipper_scheduler_enabled must be a JSON object.")
    key = scheduler_dag_id(account, platform)
    enabled = settings.get(key, True)
    if not isinstance(enabled, bool):
        raise ValueError(f"Scheduler setting for {key} must be a boolean.")
    return enabled


def make_schedule(accounts: tuple[str, ...]) -> DAG:
    dag = DAG(
        dag_id=SHARED_SCHEDULER_DAG_ID,
        description="Generate and dispatch each account's independent platform schedule.",
        start_date=datetime(2024, 1, 1, tzinfo=timezone.utc),
        schedule="* * * * *",
        catchup=False,
        # Alerts are sent per task: Airflow cannot build a DAG-level callback context for mapped tasks.
        default_args={"owner": "clipper", "retries": 0, "on_failure_callback": send_airflow_failure_alert},
        max_active_runs=1,
        is_paused_upon_creation=True,
        tags=["clipper", "scheduler"],
    )
    with dag:
        for account in accounts:
            for platform in PLATFORMS:
                suffix = f"__{account}__{platform}"
                enabled = ShortCircuitOperator(
                    task_id=f"enabled{suffix}", python_callable=schedule_enabled, op_args=[account, platform],
                )
                plan = PythonOperator(
                    task_id=f"generate_plan{suffix}", python_callable=generate_plan, op_args=[account, platform],
                )
                if platform == "youtube":
                    probe = PythonOperator(
                        task_id=f"find_youtube_preparation{suffix}",
                        python_callable=youtube_preparation_due, op_args=[account],
                    )
                    preparation = TriggerDagRunOperator.partial(
                        task_id=f"trigger_youtube_preparation{suffix}",
                        trigger_dag_id=youtube_preparation_dag_id(account),
                        reset_dag_run=False, skip_when_already_exists=True, wait_for_completion=False,
                    ).expand_kwargs(probe.output)
                    enabled >> plan >> probe >> preparation
                    continue
                due = PythonOperator(
                    task_id=f"find_due{suffix}", python_callable=find_due, op_args=[account, platform],
                )
                triggers = TriggerDagRunOperator.partial(
                    task_id=f"trigger_clip{suffix}",
                    trigger_dag_id=publish_clip_dag_id(account, platform),
                    reset_dag_run=False,
                    skip_when_already_exists=True,
                    wait_for_completion=False,
                    on_failure_callback=[reset_untriggered, send_airflow_failure_alert],
                ).expand_kwargs(due.output)
                enabled >> plan >> due >> triggers
    return dag


def make_youtube_preparation(account: str) -> DAG:
    dag = DAG(
        dag_id=youtube_preparation_dag_id(account),
        description=f"Prepare and dispatch a due {account} YouTube slot.",
        start_date=datetime(2024, 1, 1, tzinfo=timezone.utc),
        schedule=None,
        catchup=False,
        default_args={"owner": "clipper", "retries": 0, "on_failure_callback": send_airflow_failure_alert},
        max_active_runs=1,
        tags=["clipper", account, "youtube", "preparation"],
    )

    def close_slot(context: dict[str, Any]) -> None:
        lines = str(context.get("exception") or "").strip().splitlines()
        fail_unprepared_youtube_slots(account, f"YouTube preparation failed: {lines[-1] if lines else 'unknown error'}")

    with dag:
        due = PythonOperator(
            task_id="find_due", python_callable=find_due, op_args=[account, "youtube"],
            pool="clipper_workers",
            retries=2,
            retry_delay=timedelta(minutes=3),
            retry_exponential_backoff=True,
            on_failure_callback=[close_slot, send_airflow_failure_alert],
        )
        triggers = TriggerDagRunOperator.partial(
            task_id="trigger_clip", trigger_dag_id=publish_clip_dag_id(account, "youtube"),
            reset_dag_run=False, skip_when_already_exists=True, wait_for_completion=False,
            on_failure_callback=[reset_untriggered, send_airflow_failure_alert],
        ).expand_kwargs(due.output)
        due >> triggers
    return dag


def make_pipeline(account: str, platform: str) -> DAG:
    dag = DAG(
        dag_id=publish_clip_dag_id(account, platform),
        description=f"Execute one {account} {platform} clip or a YouTube replay.",
        start_date=datetime(2024, 1, 1, tzinfo=timezone.utc),
        schedule=None,
        catchup=False,
        params={"creator_id": Param("", type="string", description="Creator for a manual standalone clip.")},
        default_args={"owner": "clipper", "retries": 0, "on_failure_callback": capture_task_failure},
        max_active_runs=1,
        max_active_tasks=1,
        dagrun_timeout=timedelta(hours=2, minutes=10),
        on_failure_callback=mark_failed,
        tags=["clipper", account, platform, "publishing"],
    )
    with dag:
        resolved = PythonOperator(
            task_id="resolve_run", python_callable=resolve_run, op_args=[account, platform],
        )
        source = PythonOperator(
            task_id="source", python_callable=run_stage,
            op_args=[account, platform, "source", resolved.output],
            pool="clipper_workers",
            retries=10,
            retry_delay=timedelta(minutes=1),
        )
        should_continue = ShortCircuitOperator(
            task_id="clip_has_remaining_stages", python_callable=needs_remaining_stages,
            op_args=[resolved.output],
        )
        ai = PythonOperator(
            task_id="ai", python_callable=run_stage, op_args=[account, platform, "ai", resolved.output],
            pool="clipper_workers",
        )
        editor = PythonOperator(
            task_id="editor", python_callable=run_stage, op_args=[account, platform, "editor", resolved.output],
            pool="clipper_workers",
        )
        publisher = PythonOperator(
            task_id="publisher", python_callable=run_stage,
            op_args=[account, platform, "publisher", resolved.output],
            pool="clipper_workers",
        )
        resolved >> source >> should_continue >> ai >> editor >> publisher
    return dag


platform_regeneration = make_regeneration()
platform_activation = make_activation()
accounts = load_platform_accounts()
platform_schedule = make_schedule(accounts)
for account in accounts:
    globals()[f"{account}_youtube_preparation"] = make_youtube_preparation(account)
    for platform in PLATFORMS:
        globals()[f"{account}_{platform}_clip"] = make_pipeline(account, platform)
