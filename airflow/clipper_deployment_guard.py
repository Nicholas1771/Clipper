from __future__ import annotations

import json
import subprocess
import sys
import time

from airflow.models.dag import DagModel
from airflow.models.dagrun import DagRun
from airflow.models.variable import Variable
from airflow.utils.session import create_session
from sqlalchemy import or_

SNAPSHOT_KEY = "clipper_deployment_pause_states"


def _snapshot(session) -> dict[str, bool] | None:
    record = session.query(Variable).filter(Variable.key == SNAPSHOT_KEY).one_or_none()
    if record is None:
        return None
    states = json.loads(record.val)
    if not isinstance(states, dict) or any(
        not isinstance(key, str)
        or not key.startswith(("clipper_", "_clipper_"))
        or not isinstance(value, bool)
        for key, value in states.items()
    ):
        raise RuntimeError("Invalid deployment pause snapshot.")
    return states


def _models(session):
    return (
        session.query(DagModel)
        .filter(or_(
            DagModel.dag_id.startswith("clipper_", autoescape=True),
            DagModel.dag_id.startswith("_clipper_", autoescape=True),
        ))
        .with_for_update()
        .all()
    )


def _active_runs(session, dag_ids: list[str]) -> list[str]:
    if not dag_ids:
        return []
    rows = (
        session.query(DagRun.dag_id, DagRun.run_id)
        .filter(DagRun.dag_id.in_(dag_ids), DagRun.state.in_(["queued", "running"]))
        .limit(10)
        .all()
    )
    return [f"{dag_id}:{run_id}" for dag_id, run_id in rows]


def _active_workers() -> list[str]:
    result = subprocess.run(
        [
            "/usr/bin/systemctl", "list-units", "--all", "--no-pager", "--plain",
            "--no-legend", "--type=service", "--state=active,activating,reloading",
            "clipper-airflow-*", "clipper-account-preflight-*",
        ],
        capture_output=True, text=True, timeout=15, check=True,
    )
    return result.stdout.splitlines()


def _deployment_dags() -> list[str]:
    from clipper_platform_accounts import load_platform_accounts

    dag_ids = [
        "_clipper_deploy_new_pipeline",
        "_clipper_create_pipeline_schedule",
        "_clipper_restart_pipeline",
        "_clipper_activate_platform_workflows",
        "clipper_scheduler",
        "clipper_eod_report",
        "clipper_cleanup",
    ]
    dag_ids.extend(f"clipper_prepare_youtube_{account}" for account in load_platform_accounts())
    return dag_ids


def resume(*, finish: bool = False) -> None:
    expected = _deployment_dags() if finish else []
    with create_session() as session:
        states = _snapshot(session)
        if states is None:
            raise RuntimeError("No deployment pause snapshot exists.")
        models = {model.dag_id: model for model in _models(session)}
        missing = sorted(set(states) - set(models))
        if missing:
            raise RuntimeError(f"Deployment DAGs disappeared: {', '.join(missing)}.")
        if finish:
            missing = sorted(dag_id for dag_id in expected if dag_id not in models or not models[dag_id].is_active)
            if missing:
                raise RuntimeError(f"Deployment DAGs are not registered: {', '.join(missing)}.")
            cutover = session.query(Variable).filter_by(key="clipper_scheduler_cutover_complete").one_or_none()
            migrated = cutover is not None and cutover.val == "true"
            for dag_id in expected:
                is_new_workflow = (
                    dag_id in {"clipper_scheduler", "clipper_eod_report"}
                    or dag_id.startswith("clipper_prepare_youtube_")
                )
                if dag_id not in states and (not is_new_workflow or not migrated):
                    models[dag_id].is_paused = False
            if not migrated:
                Variable.set("clipper_scheduler_cutover_complete", "true", session=session)
            Variable.delete("clipper_shared_scheduler_paused_before_deploy", session=session)
        for dag_id, paused in states.items():
            models[dag_id].is_paused = paused
        Variable.delete(SNAPSHOT_KEY, session=session)


def pause(*, require_new: bool = False) -> None:
    workers = _active_workers()
    if workers:
        raise RuntimeError("Clipper workers are active; wait for them before deploying.")
    created = False
    with create_session() as session:
        models = _models(session)
        runs = _active_runs(session, [model.dag_id for model in models])
        if runs:
            raise RuntimeError(f"Clipper workflows are active; wait before deploying: {', '.join(runs)}.")
        states = _snapshot(session)
        if require_new and states is not None:
            raise RuntimeError("An unfinished deployment or restart already has workflows paused.")
        created = states is None
        if states is None:
            states = {model.dag_id: bool(model.is_paused) for model in models}
        for model in models:
            model.is_paused = True
        Variable.set(SNAPSHOT_KEY, states, serialize_json=True, session=session)

    verified = False
    try:
        time.sleep(5)
        with create_session() as session:
            models = _models(session)
            runs = _active_runs(session, [model.dag_id for model in models])
            unpaused = [model.dag_id for model in models if not model.is_paused]
        if runs or unpaused or _active_workers():
            raise RuntimeError("Clipper work started during deployment pause; wait and retry.")
        verified = True
    finally:
        if created and not verified:
            resume()


def main() -> None:
    if len(sys.argv) != 2 or sys.argv[1] not in {"pause", "pause-restart", "resume", "finish"}:
        raise SystemExit("Usage: clipper_deployment_guard.py <pause|pause-restart|resume|finish>")
    if sys.argv[1] in {"pause", "pause-restart"}:
        pause(require_new=sys.argv[1] == "pause-restart")
    else:
        resume(finish=sys.argv[1] == "finish")


if __name__ == "__main__":
    main()
