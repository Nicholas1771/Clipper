from __future__ import annotations

import argparse
from datetime import datetime, time as datetime_time, timedelta
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent / "apps" / "Common" / "src"))
from common.env import available_accounts, parse_bool, read_dotenv

APPS = ("scheduler", "sourcer", "ai", "editor", "publisher")
APP_DIRS = {
    "scheduler": "ClipScheduler",
    "sourcer": "ClipSourcer",
    "ai": "ClipAI",
    "editor": "ClipEditor",
    "publisher": "ClipPublisher",
}
RETRY_INITIAL_SECONDS = 60
RETRY_MAX_SECONDS = 4 * 60 * 60


def discover_profiles() -> list[str]:
    """Every accounts/<name>.env is a runnable account."""
    return available_accounts(Path(__file__).resolve().parent)


def is_account_enabled(repo_root: Path, profile: str) -> bool:
    if profile not in available_accounts(repo_root):
        raise FileNotFoundError(f"Account '{profile}' has no config file in {repo_root / 'accounts'}.")
    values = read_dotenv(repo_root / "accounts" / f"{profile}.env")
    return parse_bool(os.environ.get("ACCOUNT_ENABLED", values.get("ACCOUNT_ENABLED")), default=True)


def wait_while_disabled() -> int:
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        return 0


def seconds_until_next_day(repo_root: Path, profile: str, now: datetime | None = None) -> float:
    settings = read_dotenv(repo_root / "accounts" / f"{profile}.env")
    timezone = ZoneInfo(settings.get("TIMEZONE_NAME", "America/New_York").strip() or "America/New_York")
    local_now = (now or datetime.now(timezone)).astimezone(timezone)
    next_day = local_now.date() + timedelta(days=1)
    midnight = datetime.combine(next_day, datetime_time.min, tzinfo=timezone)
    return max(1.0, (midnight - local_now).total_seconds())


def run_with_retries(
    plan: list[tuple[str, Path, list[str]]],
    *,
    stop_mode: bool,
    test_mode: bool,
    profile: str,
    repo_root: Path,
) -> int:
    retry_delay = RETRY_INITIAL_SECONDS
    max_delay_attempted = False
    while True:
        code = launch_processes(plan, stop_mode=stop_mode, test_mode=test_mode, profile=profile)
        if code == 0:
            return 0

        if max_delay_attempted:
            wait_seconds = seconds_until_next_day(repo_root, profile)
            print(
                f"[launcher] {profile} exhausted retries for today; waiting until the next local day "
                f"({wait_seconds / 3600:.2f} hours).",
                flush=True,
            )
            time.sleep(wait_seconds)
            retry_delay = RETRY_INITIAL_SECONDS
            max_delay_attempted = False
            continue

        midnight_seconds = seconds_until_next_day(repo_root, profile)
        if midnight_seconds <= retry_delay:
            print(
                f"[launcher] {profile} reached the next local day; retrying now and resetting backoff.",
                flush=True,
            )
            time.sleep(midnight_seconds)
            retry_delay = RETRY_INITIAL_SECONDS
            max_delay_attempted = False
        else:
            print(
                f"[launcher] {profile} pipeline exited with code {code}; retrying in "
                f"{retry_delay} seconds.",
                flush=True,
            )
            time.sleep(retry_delay)
            if retry_delay >= RETRY_MAX_SECONDS:
                max_delay_attempted = True
            else:
                retry_delay = min(retry_delay * 2, RETRY_MAX_SECONDS)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Launch ClipScheduler -> ClipSourcer -> ClipAI -> ClipEditor -> ClipPublisher as separate processes."
    )
    profile_group = parser.add_mutually_exclusive_group()
    profiles = discover_profiles()
    for name in profiles:
        profile_group.add_argument(f"--{name}", dest="profile", action="store_const", const=name, help=f"Run the {name} account (accounts\\{name}.env).")
    default_profile = os.getenv("CLIPPER_PROFILE", "").strip().lower()
    if not default_profile:
        default_profile = profiles[0] if profiles else "default"
    parser.set_defaults(profile=default_profile)
    parser.add_argument("--now", action="store_true", help="Fire the first cycle immediately, then run as normal.")
    parser.add_argument(
        "--stop-after",
        choices=APPS,
        help="Archive existing queue items, run one fresh cycle through this app, then shut everything down.",
    )
    parser.add_argument("--test", action="store_true", help="Run everything inside <QUEUE_DIR>/Test, using its source folder instead of sourcing a new clip.")
    parser.add_argument("--dry-run", action="store_true", help="Print commands without launching.")
    parser.add_argument("--schedule", action="store_true", help="Run start-of-day schedule creation (default: tomorrow 00:00) and exit without launching workers.")
    parser.add_argument("--schedule-date", help="YYYY-MM-DD day to initialize with --schedule.")
    args = parser.parse_args()
    if args.schedule_date and not args.schedule:
        parser.error("--schedule-date requires --schedule")
    if args.schedule and (args.now or args.stop_after or args.test):
        parser.error("--schedule cannot be combined with --now, --stop-after, or --test")
    return args


def build_launch_plan(repo_root: Path, args: argparse.Namespace) -> list[tuple[str, Path, list[str]]]:
    if getattr(args, "schedule", False):
        flags = ["--schedule"] + ([f"--schedule-date={args.schedule_date}"] if getattr(args, "schedule_date", None) else [])
        return [("ClipScheduler", repo_root / "apps" / "ClipScheduler", flags)]
    apps = APPS[: APPS.index(args.stop_after) + 1] if args.stop_after else APPS
    plan = []
    for app in apps:
        flags: list[str] = []
        if app == "scheduler":
            if args.stop_after:
                flags = ["--stop-after", args.stop_after]
            elif args.now:
                flags = ["--now"]
        plan.append((APP_DIRS[app], repo_root / "apps" / APP_DIRS[app], flags))
    return plan


def terminate_children(children: list[subprocess.Popen]) -> None:
    for child in children:
        if child.poll() is None:
            child.terminate()
    deadline = time.time() + 8
    while time.time() < deadline:
        if all(child.poll() is not None for child in children):
            return
        time.sleep(0.2)
    for child in children:
        if child.poll() is None:
            child.kill()


def launch_processes(plan: list[tuple[str, Path, list[str]]], stop_mode: bool, test_mode: bool = False, profile: str = "default") -> int:
    children: list[subprocess.Popen] = []
    env = dict(os.environ, CLIPPER_PROFILE=profile)
    if test_mode:
        env["CLIPPER_TEST_MODE"] = "1"
    print(f"[launcher] profile: {profile}")
    try:
        for name, dir_path, flags in plan:
            command = [sys.executable, "main.py", *flags]
            print(f"[launcher] starting {name}: {' '.join(command)}")
            try:
                children.append(subprocess.Popen(command, cwd=dir_path, env=env))
            except OSError as error:
                print(f"[launcher] Could not start {name}: {error}. Stopping remaining apps.")
                terminate_children(children)
                return 1
            time.sleep(1.0)

        scheduler = children[0]
        while True:
            for child in children:
                code = child.poll()
                if code is None or (stop_mode and child is scheduler and code == 0):
                    continue
                if code != 0:
                    print(f"[launcher] {child.args} exited with code {code}. Stopping remaining apps.")
                    terminate_children(children)
                    return code
                print(f"[launcher] {child.args} exited unexpectedly with code 0. Stopping remaining apps.")
                terminate_children(children)
                return 1
            if stop_mode and scheduler.poll() == 0:
                print("[launcher] target stage complete. Shutting down all apps.")
                terminate_children(children)
                return 0
            if all(child.poll() is not None for child in children):
                print("[launcher] All apps exited unexpectedly; restarting the pipeline.")
                return 1
            time.sleep(1.0)
    except KeyboardInterrupt:
        print("[launcher] interrupt received. Stopping all apps.")
        terminate_children(children)
        return 0


def main() -> int:
    args = parse_args()
    repo_root = Path(__file__).resolve().parent
    if not is_account_enabled(repo_root, args.profile):
        print(f"[launcher] [{args.profile}] ACCOUNT_ENABLED=false; no apps will start. "
              "Set ACCOUNT_ENABLED=true and restart to resume.", flush=True)
        if args.dry_run or args.schedule or args.stop_after or args.test or args.now:
            return 0
        # Stay idle so systemd Restart=always does not create a restart loop.
        return wait_while_disabled()
    plan = build_launch_plan(repo_root, args)
    if args.dry_run:
        for name, dir_path, flags in plan:
            print(f"[dry-run] [{args.profile}] {name} @ {dir_path}: main.py {' '.join(flags)}".rstrip())
        return 0
    if args.schedule:
        return launch_processes(plan, stop_mode=True, test_mode=False, profile=args.profile)
    return run_with_retries(
        plan,
        stop_mode=bool(args.stop_after),
        test_mode=args.test,
        profile=args.profile,
        repo_root=repo_root,
    )


if __name__ == "__main__":
    if os.name != "nt":
        signal.signal(signal.SIGTERM, lambda _sig, _frame: sys.exit(0))
    raise SystemExit(main())
