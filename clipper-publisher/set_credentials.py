"""Store platform credentials for an account in PostgreSQL."""
from __future__ import annotations

import argparse
from getpass import GetPassWarning, getpass
import json
from pathlib import Path
import re
import sys
from types import SimpleNamespace
import warnings

APP_ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(APP_ROOT / "src"))
sys.path.insert(0, str(APP_ROOT.parent / "clipper-common" / "src"))

from common.credential_store import save_instagram_state, save_youtube_state
from common.job import job


def _hidden_input(prompt: str) -> str:
    with warnings.catch_warnings():
        warnings.simplefilter("error", GetPassWarning)
        return getpass(prompt)


def _save_pasted(platform: str) -> None:
    try:
        payload = json.loads(_hidden_input("Credential JSON (input hidden): "))
    except ValueError as error:
        raise ValueError("Credential input must be a JSON object.") from error
    field = "access_token" if platform == "instagram" else "refresh_token"
    if not isinstance(payload, dict) or not isinstance(payload.get(field), str) or not payload[field].strip():
        raise ValueError(f"Credential JSON must contain a nonempty {field}.")
    if platform == "instagram":
        save_instagram_state(payload)
    else:
        save_youtube_state(payload)


def _exchange_instagram_token(account_id: str) -> None:
    from clippublisher.config import AppConfig
    from clippublisher.token_manager import replace_access_token
    from common.runtime import load_runtime

    config = AppConfig.from_runtime(load_runtime(account_id), resolve_media_url=False)
    replace_access_token(config, _hidden_input("New Instagram user token (input hidden): ").strip())


def _authorize_youtube(account_id: str) -> None:
    from clippublisher.youtube_auth import run_youtube_auth
    from common.settings import load_secrets
    from common.runtime import load_runtime

    runtime = load_runtime(account_id)
    run_youtube_auth(SimpleNamespace(
        youtube_client_id=runtime.account.get("youtube_client_id", runtime.settings.get("youtube_client_id", "")),
        youtube_client_secret=load_secrets(account_id)["youtube_client_secret"],
    ))


def main() -> None:
    parser = argparse.ArgumentParser(description="Store a platform credential directly in PostgreSQL.")
    parser.add_argument("account_id")
    parser.add_argument("platform", choices=("instagram", "youtube"))
    parser.add_argument(
        "--authorize", action="store_true",
        help="Instagram: exchange a new user token (registered accounts). YouTube: run the OAuth login.",
    )
    args = parser.parse_args()
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,47}", args.account_id):
        raise ValueError("Invalid account identifier.")
    with job(args.account_id):
        if not args.authorize:
            _save_pasted(args.platform)
        elif args.platform == "instagram":
            _exchange_instagram_token(args.account_id)
        else:
            _authorize_youtube(args.account_id)
    print(f"Stored {args.platform} credentials in PostgreSQL for {args.account_id}.")


if __name__ == "__main__":
    main()
