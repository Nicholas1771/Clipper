from __future__ import annotations

from datetime import datetime
import logging

from clipper_state import connect_state_db
from common.alerts import format_schedule_time, send_email_alert

logger = logging.getLogger(__name__)


def send_schedule_email(account_id: str, platform: str, now: datetime) -> None:
    """Email today's slots for one platform. Best effort: a failure is logged, not retried."""
    try:
        connection = connect_state_db()
        try:
            with connection, connection.cursor() as cursor:
                cursor.execute(
                    "SELECT slot_at, stage, creator_name FROM clipper.clip "
                    "WHERE account_id=%s AND local_date=%s AND slot_key LIKE %s "
                    "AND stage <> 'rejected' ORDER BY slot_at, slot_key",
                    (account_id, now.date(), f"{platform}-%"),
                )
                rows = cursor.fetchall()
        finally:
            connection.close()
        lines = ["Info", f"Account: {account_id}", f"Platform: {platform}", f"Date: {now.date()}", "", "Schedule"]
        lines.extend(
            f"Post {index}: {format_schedule_time(when.astimezone(now.tzinfo))} | "
            f"{creator or 'Unassigned'} | {stage}"
            for index, (when, stage, creator) in enumerate(rows, 1)
        )
        if not rows:
            lines.append("No scheduled slots.")
        if not send_email_alert(
            app_name="ClipScheduler", subject="Schedule generated",
            body="\n".join(lines), platform=platform, include_platform=True, include_account=True,
        ):
            logger.error("Could not send the schedule email for %s/%s.", account_id, platform)
    except Exception:
        logger.exception("Could not send the schedule email for %s/%s.", account_id, platform)
