from __future__ import annotations

import os

import psycopg2

from common.credential_crypto import encrypt_token


TOKEN_COLUMNS = {
    "instagram_access_token",
    "youtube_refresh_token",
}
CREDENTIAL_COLUMNS = (
    "instagram_access_token",
    "instagram_token_type",
    "instagram_page_id",
    "instagram_token_expires_at",
    "instagram_token_source",
    "instagram_updated_at",
    "youtube_refresh_token",
    "youtube_updated_at",
)


def migrate_credentials(cursor) -> None:
    cursor.execute("SELECT to_regclass('clipper.credential_state')")
    if cursor.fetchone()[0] is None:
        return
    cursor.execute(
        "SELECT c.account_id, "
        + ", ".join(f"c.{column}" for column in CREDENTIAL_COLUMNS)
        + " FROM clipper.credential_state c "
        "JOIN clipper.account a USING (account_id)"
    )
    for row in cursor.fetchall():
        account_id, *legacy_values = row
        values = []
        for column, legacy in zip(CREDENTIAL_COLUMNS, legacy_values, strict=True):
            if legacy is not None and column in TOKEN_COLUMNS:
                legacy = encrypt_token(account_id, column, str(legacy))
            values.append(legacy)
        cursor.execute(
            "UPDATE clipper.account SET "
            + ", ".join(f"{column} = COALESCE({column}, %s)" for column in CREDENTIAL_COLUMNS)
            + " WHERE account_id = %s",
            (*values, account_id),
        )
    cursor.execute("DROP TABLE clipper.credential_state")


def main() -> None:
    connection = psycopg2.connect(
        dbname=os.environ.get("CLIPPER_STATE_DB", "clipper_state"),
        connect_timeout=5,
    )
    try:
        with connection:
            with connection.cursor() as cursor:
                migrate_credentials(cursor)
                cursor.execute("DROP TABLE IF EXISTS clipper.platform_daily_plans")
    finally:
        connection.close()


if __name__ == "__main__":
    main()
