from __future__ import annotations

from collections import defaultdict
from datetime import datetime, time, timedelta
import json
import logging
from pathlib import Path
import sys
from zoneinfo import ZoneInfo

REPO_ROOT = Path(__file__).resolve().parents[1]
for app in ("clipper-common", "clipper-scheduler", "clipper-publisher"):
    sys.path.insert(0, str(REPO_ROOT / app / "src"))

import psycopg2

from clipper_schedule_utils import account_configs, selected_accounts
from clipper_state import connect_state_db
from clipper_eod_views import build_top_posts
from common.cost_reports import search_cost, usage_between
from common.gemini_usage import GeminiUsage
from common.run_store import ACTIVE_STAGES

REPORT_TZ = ZoneInfo("America/New_York")


def report_window(end: datetime) -> tuple[datetime, datetime, datetime]:
    if end.tzinfo is None or end.utcoffset() is None:
        raise ValueError("Report time must include a timezone.")
    local = end.astimezone(REPORT_TZ)
    start = datetime.combine(local.date(), time.min, REPORT_TZ)
    next_day = datetime.combine(local.date() + timedelta(days=1), time.min, REPORT_TZ)
    return start, local, next_day


def build_report(end: datetime) -> str:
    start, cutoff, next_day = report_window(end)
    accounts = selected_accounts("all", allow_empty=True)
    configs = account_configs(accounts)

    queues = [config.queue_dir.resolve() for config in configs.values()]
    if len(queues) != len(set(queues)):
        raise RuntimeError("Accounts share a reporting journal; refusing to double-count usage.")

    connection = connect_state_db()
    try:
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT account_id, creator_name, slot_key, stage, platforms FROM clipper.clip_runs "
                "WHERE account_id = ANY(%s) AND slot_at >= %s AND slot_at < %s "
                "AND (slot_key LIKE 'instagram-%%' OR slot_key LIKE 'youtube-%%' "
                "OR slot_key LIKE 'clip-%%' OR slot_key LIKE 'youtube_replay-%%')",
                (accounts, start, next_day),
            )
            runs = cursor.fetchall()
    finally:
        connection.close()

    groups: dict[tuple[str, str], dict] = defaultdict(
        lambda: {"scheduled": defaultdict(int), "stages": defaultdict(int), "search": [], "ai": []}
    )
    labels = {}
    for account, config in configs.items():
        for creator in config.creators:
            key = (account, creator.display_name.casefold())
            labels[key] = creator.display_name
            groups[key]
    for account, creator, slot_key, stage, platforms in runs:
        name = creator.strip() or "Unassigned"
        key = (account, name.casefold())
        labels.setdefault(key, name)
        group = groups[key]
        if slot_key.startswith("youtube_replay-") and platforms == []:
            platforms = ["youtube"]
        if not isinstance(platforms, list) or not platforms or any(
            platform not in {"instagram", "youtube"} for platform in platforms
        ):
            raise RuntimeError(f"Scheduled run {account}/{slot_key} has invalid platforms.")
        for platform in set(platforms):
            group["scheduled"][platform] += 1
            group["stages"][stage] += 1

    for account in accounts:
        search, ai = usage_between(account, start, cutoff)
        for row in search:
            name = (row["creator"] or "").strip() or "Unattributed"
            key = (account, name.casefold())
            labels.setdefault(key, name)
            groups[key]["search"].append(row)
        for row in ai.rows:
            name = (row["creator"] or "").strip() or "Unattributed"
            key = (account, name.casefold())
            labels.setdefault(key, name)
            groups[key]["ai"].append(row)

    lines = []
    for key in sorted(groups):
        account, _ = key
        group = groups[key]
        stages = group["stages"]
        if lines:
            lines.append("")
        lines.append(f"Summary - {' '.join(labels[key].split())} ({account})")
        if len(lines) == 1:
            lines.append(f"Date: {start.date()}")
        lines.extend([
            f"Scheduled: Instagram {group['scheduled']['instagram']} | YouTube {group['scheduled']['youtube']}",
            f"Posts: {stages['published']} successful | {stages['failed']} failed | {stages['skipped']} skipped",
        ])
        pending = sum(stages[stage] for stage in ("pending", *ACTIVE_STAGES))
        if pending:
            lines.append(f"Pending or in progress: {pending}")
        if stages["publish_uncertain"]:
            lines.append(f"Publish uncertain: {stages['publish_uncertain']}")
        search = group["search"]
        ai = GeminiUsage(tuple(group["ai"]))
        unknown_search = sum(row["results"] is None for row in search)
        lines.extend([
            f"Search requests: {sum(row['results'] or 0 for row in search):,}"
            + (f" ({unknown_search} unknown)" if unknown_search else ""),
            f"Search cost: ${search_cost(search):.4f} CAD"
            + (" known subtotal" if unknown_search else ""),
            f"AI calls: {len(ai.rows):,}",
            f"AI cost: ${ai.cost_cad:.4f} CAD"
            + (f" known subtotal ({ai.unknown_calls} unknown)" if ai.unknown_calls else ""),
        ])
    if not groups:
        lines.extend(["Summary", f"Date: {start.date()}", "No enabled creators or scheduled posts."])
    try:
        lines.extend(build_top_posts(accounts, cutoff))
    except (psycopg2.Error, RuntimeError) as error:
        logging.getLogger(__name__).error("Top posts unavailable (%s).", type(error).__name__)
        lines.extend(["", "Top Instagram posts this month (>1,000 views)",
                      f"View rankings unavailable ({type(error).__name__}); check the report deployment and database."])
    return "\n".join(lines)


def main() -> int:
    if len(sys.argv) != 2:
        raise SystemExit("Usage: clipper_eod_report.py <timezone-aware-cutoff>")
    print(json.dumps({"body": build_report(datetime.fromisoformat(sys.argv[1]))}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
