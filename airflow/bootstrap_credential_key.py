from __future__ import annotations

import base64
import secrets

import boto3
from botocore.exceptions import ClientError

PARAMETER = "/clipper/prod/shared/credential-encryption-key"
REGION = "us-east-2"


def main() -> None:
    client = boto3.client("ssm", region_name=REGION)
    try:
        client.get_parameter(Name=PARAMETER, WithDecryption=False)
    except ClientError as error:
        if error.response.get("Error", {}).get("Code") != "ParameterNotFound":
            raise
        client.put_parameter(
            Name=PARAMETER,
            Value=base64.urlsafe_b64encode(secrets.token_bytes(32)).decode().rstrip("="),
            Type="SecureString",
            Tier="Standard",
            Overwrite=False,
        )


if __name__ == "__main__":
    main()
