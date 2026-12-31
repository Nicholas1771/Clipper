from __future__ import annotations

import logging
import smtplib
from datetime import datetime
from email.message import EmailMessage
from html import escape
from pathlib import Path
from urllib.parse import urlsplit

from common.alert_subjects import format_alert_subject
from common.job import current_job
from common.settings import load_secrets, load_settings


logger = logging.getLogger(__name__)


def render_alert_html(body: str, *, section_titles: set[str] | None = None) -> str:
    sections = {"Info", "Source", "Usage", "Error", "Summary", "Schedule", "Details", "Publish Skip", "Publish Failure",
                "Started", "Status", "Remaining Schedule", "Planned Schedule", "Daily Report",
                "Post Status", "Monthly Cost", "Search", "Gemini AI", "Editor",
                "Top Instagram posts this month (>1,000 views)"} | (section_titles or set())
    rows = []
    for line in body.splitlines():
        if not line:
            rows.append('<tr><td colspan="2" style="height:16px"></td></tr>')
        elif line in sections or line.startswith(("Summary - ", "Account - ", "Usage - ")):
            rows.append(
                '<tr><th colspan="2" style="text-align:left;padding:10px 12px;'
                f'background:#eef2f6;font-size:17px">{escape(line)}</th></tr>'
            )
        else:
            label, separator, value = line.partition(": ")
            if not separator:
                rows.append(f'<tr><td colspan="2" style="padding:4px 12px">{escape(line)}</td></tr>')
                continue
            content = escape(value)
            if label == "Link":
                try:
                    url = urlsplit(value)
                    valid_link = url.scheme in {"http", "https"} and bool(url.netloc)
                except ValueError:
                    valid_link = False
                if valid_link:
                    content = f'<a href="{escape(value, quote=True)}" style="color:#0969da">{escape(value)}</a>'
            rows.append(
                '<tr><th style="text-align:left;vertical-align:top;padding:6px 12px;'
                f'width:34%;overflow-wrap:anywhere">{escape(label)}</th>'
                f'<td style="padding:6px 12px;overflow-wrap:anywhere">{content}</td></tr>'
            )
    return (
        '<!doctype html><html><body style="margin:0;padding:20px;background:#f6f8fa;'
        'color:#1f2328;font:15px/1.5 Arial,sans-serif">'
        '<table role="presentation" style="width:100%;max-width:760px;margin:auto;'
        'background:white;border:1px solid #d0d7de;border-collapse:collapse">'
        + "".join(rows) + "</table></body></html>"
    )


def format_schedule_time(value: datetime) -> str:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Scheduled time must include a timezone.")
    return value.strftime("%I:%M %p %z").lstrip("0")


def send_email_alert(
    *,
    app_name: str,
    subject: str,
    body: str,
    html_body: str | None = None,
    platform: str = "",
    include_platform: bool | None = None,
    include_account: bool | None = None,
) -> bool:
    try:
        settings, secrets = load_settings(), load_secrets()
    except Exception as error:
        logger.warning("Email alert skipped because the alert settings could not be read: %s", error)
        return False
    if not settings["alert_email_enabled"]:
        return False
    smtp_host = (settings["alert_email_smtp_host"] or "").strip()
    if not smtp_host:
        logger.warning("Email alert skipped because alert_email_smtp_host is not configured.")
        return False
    smtp_port = settings["alert_email_smtp_port"]
    use_tls = settings["alert_email_use_tls"]
    username = secrets["alert_email_username"].strip()
    password = secrets["alert_email_password"].strip()
    from_address = (settings["alert_email_from"] or "").strip() or username
    to_address = (settings["alert_email_to"] or "").strip()
    if not to_address:
        logger.warning("Email alert skipped because alert_email_to is not configured.")
        return False
    timeout_seconds = settings["alert_email_timeout_seconds"]
    if not from_address:
        logger.warning("Email alert skipped because neither alert_email_from nor alert_email_username is set.")
        return False

    final_subject = format_alert_subject(
        subject=subject,
        platform=platform,
        include_platform=include_platform,
        include_account=include_account,
        environment=settings["environment"],
    )

    message = EmailMessage()
    message["Subject"] = final_subject
    message["From"] = from_address
    message["To"] = to_address
    message.set_content(body)
    message.add_alternative(html_body if html_body is not None else render_alert_html(body), subtype="html")

    try:
        with smtplib.SMTP(smtp_host, smtp_port, timeout=timeout_seconds) as smtp:
            smtp.ehlo()
            if use_tls:
                smtp.starttls()
                smtp.ehlo()
            if username and password:
                smtp.login(username, password)
            smtp.send_message(message)
        return True
    except Exception as error:
        logger.warning("Failed to send email alert: %s", error)
        return False


def send_scheduled_failure_alert(*, queue_dir: Path, stage: str, error_type: str, details: str) -> bool:
    account = current_job().account_id
    if not account:
        logger.warning("Could not send the %s failure alert without an explicit account.", stage)
        return False
    from common.run_state_store import load_stage_state
    state = load_stage_state(account, "scheduler", "scheduler")
    if not isinstance(state, dict) or not state.get("scheduled_for"):
        logger.warning("Could not send the %s failure alert without scheduled slot details.", stage)
        return False

    from common.platforms import PLATFORM_LABELS, normalize_platforms

    platforms = normalize_platforms(state.get("platforms"))
    platform_text = ", ".join(PLATFORM_LABELS[platform] for platform in platforms)
    platform = PLATFORM_LABELS[platforms[0]] if len(platforms) == 1 else ""
    creator = str(state.get("creator_name") or "").strip()
    lines = [
        "Publish Failure",
        f"Stage: {stage}",
        f"Scheduled for: {state['scheduled_for']}",
        f"Platforms: {platform_text}",
    ]
    if creator:
        lines.append(f"Creator: {creator}")
    lines.extend(["", "Error", f"Type: {error_type}", f"Details: {details.strip()}"])
    body = "\n".join(lines) + "\n"
    html_body = render_alert_html(body, section_titles={"Publish Failure", "Error"})
    return send_email_alert(
        app_name=stage,
        subject=f"Fail - {stage}",
        body=body,
        html_body=html_body,
        platform=platform,
    )


def send_failure_alert(
    *,
    app_name: str,
    error: Exception,
    context: str,
    clip_id: str | None = None,
    details: str = "",
    title: str = "",
    subject: str | None = None,
    platform: str = "",
) -> None:
    from common.creators import active_creator_name

    creator = active_creator_name.get()
    creator_text = f"Creator: {creator}\n" if creator else ""
    subject = subject or (f"Fail - {clip_id}" if clip_id else f"Fail - {app_name}")
    body = (
        f"Info\nApp: {app_name}\n"
        f"{creator_text}"
        f"Context: {context}\n"
        f"\nError\nType: {type(error).__name__}\n"
        f"Details: {error}\n"
        f"{details}"
    )
    if title:
        body += f"\n\nDetails\n{title}\n"
    send_email_alert(app_name=app_name, subject=subject, body=body, platform=platform)
