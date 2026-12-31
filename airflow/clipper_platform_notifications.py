from __future__ import annotations

from datetime import datetime
import logging

from clipper_state import connect_state_db
from common.alerts import format_schedule_time, send_email_alert

logger = logging.getLogger(__name__)


def send_platform_notification(account_id: str, platform: str, now: datetime, event: str) -> bool:
    if platform not in {"instagram", "youtube"} or event not in {"schedule", "daily_report"}:
        raise ValueError("Invalid platform notification.")

    connection = connect_state_db()
    try:
        with connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO clipper.platform_notifications (account_id, platform, local_date, event) "
                    "VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING RETURNING event",
                    (account_id, platform, now.date(), event),
                )
                if cursor.fetchone() is None:
                    return False
                cursor.execute(
                    "SELECT slot_key, slot_at, status, creator_name FROM clipper.clip_runs "
                    "WHERE account_id=%s AND local_date=%s AND slot_key LIKE %s ORDER BY slot_at, slot_key",
                    (account_id, now.date(), f"{platform}-%"),
                )
                rows = cursor.fetchall()
                lines = ["Info", f"Account: {account_id}", f"Platform: {platform}", f"Date: {now.date()}",
                         "", "Schedule"]
                lines.extend(
                    f"Post {index}: {format_schedule_time(when.astimezone(now.tzinfo))} | "
                    f"{creator or 'Unassigned'} | {status}"
                    for index, (_, when, status, creator) in enumerate(rows, 1)
                )
                if not rows:
                    lines.append("No scheduled slots.")
                if not send_email_alert(
                    app_name="ClipScheduler",
                    subject="Schedule generated" if event == "schedule" else "Daily report",
                    body="\n".join(lines), platform=platform, include_platform=True, include_account=True,
                ):
                    raise RuntimeError(f"Could not send {event} notification for {account_id}/{platform}.")
                return True
    finally:
        connection.close()


def notify_platform_events(account_id: str, platform: str, now: datetime, report_time: str) -> None:
    try:
        send_platform_notification(account_id, platform, now, "schedule")
    except Exception:
        logger.exception("Schedule notification failed for %s/%s; it will be retried.", account_id, platform)
