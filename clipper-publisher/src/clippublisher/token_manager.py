from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any

import requests

from clippublisher.config import AppConfig
logger = logging.getLogger(__name__)
from common.credential_store import load_instagram_state, save_instagram_state

MIN_LONG_LIVED_TOKEN_SECONDS = 30 * 24 * 60 * 60


class InstagramTokenError(RuntimeError):
    """Publishing cannot safely continue with the configured Instagram token."""


def _read_json() -> dict[str, Any]:
    return load_instagram_state()


def _write_json(payload: dict[str, Any]) -> None:
    save_instagram_state(payload)


def _token_request(url: str, *, params: dict[str, str]) -> requests.Response:
    try:
        return requests.get(url, params=params, timeout=(10, 60))
    except requests.RequestException:
        raise RuntimeError("Meta token request failed; saved credentials were not changed. Check network connectivity and Meta credentials.") from None


def _debug_token(config: AppConfig, access_token: str) -> dict[str, Any]:
    app_access_token = f"{config.facebook_app_id}|{config.facebook_app_secret}"
    response = _token_request(
        "https://graph.facebook.com/v20.0/debug_token",
        params={
            "input_token": access_token,
            "access_token": app_access_token,
        },
    )
    if response.status_code >= 400:
        raise RuntimeError(f"Token debug request failed: HTTP {response.status_code}.")
    payload = response.json()
    data = payload.get("data")
    if not isinstance(data, dict):
        raise RuntimeError("Token debug response was missing data payload.")
    return data


def _exchange_for_long_lived(config: AppConfig, access_token: str) -> tuple[str, int]:
    response = _token_request(
        "https://graph.facebook.com/v20.0/oauth/access_token",
        params={
            "grant_type": "fb_exchange_token",
            "client_id": config.facebook_app_id,
            "client_secret": config.facebook_app_secret,
            "fb_exchange_token": access_token,
        },
    )
    if response.status_code >= 400:
        raise RuntimeError(f"Long-lived token exchange failed: HTTP {response.status_code}.")
    payload = response.json()
    token = str(payload.get("access_token") or "").strip()
    expires_in = int(payload.get("expires_in") or 0)
    if not token:
        raise RuntimeError("Long-lived token exchange returned no access_token.")
    return token, expires_in


def _expiry_from_debug(data: dict[str, Any]) -> datetime | None:
    raw = data.get("expires_at")
    if isinstance(raw, int) and raw > 0:
        return datetime.fromtimestamp(raw, tz=timezone.utc)
    return None


def _exchange_verified_long_lived_token(config: AppConfig, access_token: str) -> tuple[str, datetime]:
    refreshed_token, expires_in = _exchange_for_long_lived(config, access_token)
    if expires_in < MIN_LONG_LIVED_TOKEN_SECONDS:
        raise RuntimeError(
            "Meta returned an exchanged Instagram token with less than 30 days remaining; "
            "the saved token was not changed. Check the Meta app and token authorization."
        )

    debug = _debug_token(config, refreshed_token)
    if not debug.get("is_valid") or str(debug.get("app_id")) != config.facebook_app_id:
        raise RuntimeError("Exchanged Instagram token failed validation; the saved token was not changed.")

    expires_at = _expiry_from_debug(debug)
    if expires_at is None:
        expires_at = datetime.now(timezone.utc) + timedelta(seconds=expires_in)
    if expires_at - datetime.now(timezone.utc) < timedelta(seconds=MIN_LONG_LIVED_TOKEN_SECONDS):
        raise RuntimeError(
            "Meta reports that the exchanged Instagram token expires in less than 30 days; "
            "the saved token was not changed. Check the Meta app and token authorization."
        )
    return refreshed_token, expires_at


def _find_linked_page(config: AppConfig, user_access_token: str) -> tuple[str, str]:
    if not config.instagram_user_id:
        raise ValueError("account.instagram_user_id is required to select the linked Facebook Page.")
    response = _token_request(
        "https://graph.facebook.com/v20.0/me/accounts",
        params={
            "fields": "id,name,access_token,instagram_business_account",
            "access_token": user_access_token,
        },
    )
    if response.status_code >= 400:
        raise RuntimeError(f"Could not list Facebook Pages for Instagram account: HTTP {response.status_code}.")
    payload = response.json()
    pages = payload.get("data")
    if not isinstance(pages, list):
        raise RuntimeError("Facebook Page lookup response was missing its data list.")

    matches = [
        page for page in pages
        if isinstance(page, dict)
        and isinstance(page.get("instagram_business_account"), dict)
        and str(page["instagram_business_account"].get("id", "")) == config.instagram_user_id
        and str(page.get("access_token", "")).strip()
    ]
    if len(matches) != 1:
        raise RuntimeError(
            "Expected exactly one Facebook Page linked to account.instagram_user_id, "
            f"but found {len(matches)}. Check the account's linked Page and permissions."
        )
    page = matches[0]
    return str(page["id"]), str(page["access_token"]).strip()


def _verified_page_token(config: AppConfig, page_access_token: str) -> None:
    debug = _debug_token(config, page_access_token)
    if not debug.get("is_valid") or str(debug.get("app_id")) != config.facebook_app_id:
        raise RuntimeError("Linked Facebook Page token failed validation.")
    if str(debug.get("type", "")).upper() != "PAGE":
        raise RuntimeError("Meta did not return a Facebook Page access token.")
    if debug.get("expires_at") != 0:
        raise RuntimeError("Linked Facebook Page token has a scheduled expiry; refusing to save it.")


def _validate_instagram_user_scopes(debug: dict[str, Any]) -> None:
    scopes = set(debug.get("scopes") or [])
    required = {
        "instagram_basic",
        "instagram_content_publish",
        "pages_read_engagement",
        "pages_show_list",
    }
    missing = sorted(required - scopes)
    if missing:
        raise ValueError(f"Replacement user token is missing required permissions: {', '.join(missing)}.")


def _save_token_state(
    config: AppConfig,
    *,
    access_token: str,
    expires_at: datetime | None,
    source: str,
    token_type: str | None = None,
    page_id: str | None = None,
) -> None:
    payload: dict[str, Any] = {
        "access_token": access_token,
        "source": source,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    if token_type:
        payload["token_type"] = token_type
    if page_id:
        payload["page_id"] = page_id
    if expires_at is not None:
        payload["expires_at"] = expires_at.isoformat()
    _write_json(payload)


def replace_access_token(config: AppConfig, access_token: str) -> str:
    """Validate and exchange an explicit replacement before touching saved credentials."""
    access_token = access_token.strip()
    if not access_token:
        raise ValueError("Replacement Instagram token must not be empty.")
    if not config.facebook_app_id or not config.facebook_app_secret:
        raise ValueError("app_settings.facebook_app_id and SSM facebook-app-secret are required to replace the token.")
    debug = _debug_token(config, access_token)
    if not debug.get("is_valid"):
        raise ValueError("Replacement Instagram token is invalid.")
    if str(debug.get("app_id")) != config.facebook_app_id:
        raise ValueError("Replacement token belongs to a different Meta app.")
    if str(debug.get("type", "")).upper() != "USER":
        raise ValueError("Supply a Facebook User access token for the selected Meta app.")
    _validate_instagram_user_scopes(debug)

    user_expiry = _expiry_from_debug(debug)
    if debug.get("expires_at") == 0:
        user_access_token = access_token
    elif user_expiry is None or user_expiry - datetime.now(timezone.utc) < timedelta(
        seconds=MIN_LONG_LIVED_TOKEN_SECONDS
    ):
        user_access_token, _ = _exchange_verified_long_lived_token(config, access_token)
    else:
        user_access_token = access_token

    page_id, page_access_token = _find_linked_page(config, user_access_token)
    _verified_page_token(config, page_access_token)
    _save_token_state(
        config,
        access_token=page_access_token,
        expires_at=None,
        source="page_access_token",
        token_type="PAGE",
        page_id=page_id,
    )
    logger.info("Saved non-expiring Page access token for linked Facebook Page %s.", page_id)
    return page_access_token


def read_access_token(config: AppConfig) -> str:
    """Current token without validation, refresh or any state write."""
    token = str(_read_json().get("access_token") or "").strip()
    if not token:
        raise ValueError("No Instagram access token is stored in PostgreSQL for this account.")
    return token


def resolve_publish_access_token(config: AppConfig, *, force_refresh: bool = False) -> str:
    if force_refresh:
        raise RuntimeError(
            "Facebook Login does not provide an automatic renewal flow for an existing long-lived user token. "
            "Authorize a fresh user token and store it with set_credentials.py ACCOUNT instagram --authorize."
        )

    state = _read_json()
    access_token = str(state.get("access_token") or "").strip()
    if not access_token:
        raise ValueError("No Instagram access token is stored in PostgreSQL for this account.")

    if not config.facebook_app_id or not config.facebook_app_secret:
        raise InstagramTokenError(
            "app_settings.facebook_app_id and SSM facebook-app-secret are required to validate "
            "the Instagram publishing token."
        )

    debug = _debug_token(config, access_token)
    if not bool(debug.get("is_valid", False)):
        raise InstagramTokenError("Current Instagram access token is invalid. Authorize a fresh token and replace it.")
    if str(debug.get("app_id")) != config.facebook_app_id:
        raise InstagramTokenError("Current Instagram access token belongs to a different Meta app.")
    if str(debug.get("type", "")).upper() != "PAGE":
        raise InstagramTokenError(
            "The saved Instagram publishing token is not a Facebook Page token. "
            "Authorize a fresh user token and replace it to derive the linked Page token."
        )
    return access_token
