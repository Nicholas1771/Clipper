"""Host-wide settings from PostgreSQL and API secrets from AWS SSM Parameter Store."""
from __future__ import annotations

from typing import Any

from common import db

SSM_REGION = "us-east-2"
SSM_PREFIX = "/clipper/prod/shared/"
SECRET_PARAMETERS = (
    "google-api-key",
    "facebook-app-secret",
    "youtube-client-secret",
    "litescrape-api-key",
    "alert-email-username",
    "alert-email-password",
)


def load_settings() -> dict[str, Any]:
    connection = db.connect()
    try:
        with connection, connection.cursor() as cursor:
            cursor.execute("SELECT * FROM clipper.app_settings")
            row = cursor.fetchone()
            if row is None:
                raise RuntimeError("clipper.app_settings is empty; apply the Airflow migrations.")
            return {column[0]: value for column, value in zip(cursor.description, row) if column[0] != "id"}
    finally:
        connection.close()


def load_secrets(account_id: str = "") -> dict[str, str]:
    """Secrets keyed by parameter name with underscores; a parameter that does not exist is empty."""
    import boto3
    from botocore.exceptions import ClientError

    client = boto3.client("ssm", region_name=SSM_REGION)
    secrets = {}
    for name in SECRET_PARAMETERS:
        try:
            value = client.get_parameter(Name=SSM_PREFIX + name, WithDecryption=True)["Parameter"]["Value"]
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") != "ParameterNotFound":
                raise
            value = ""
        secrets[name.replace("-", "_")] = value.strip()
        if account_id and name in {"facebook-app-secret", "youtube-client-secret"}:
            try:
                account_value = client.get_parameter(
                    Name=f"/clipper/prod/accounts/{account_id}/{name}", WithDecryption=True,
                )["Parameter"]["Value"].strip()
            except ClientError as error:
                if error.response.get("Error", {}).get("Code") != "ParameterNotFound":
                    raise
            else:
                if account_value:
                    secrets[name.replace("-", "_")] = account_value
    return secrets
