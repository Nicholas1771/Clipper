from __future__ import annotations

import secrets
import subprocess

import boto3

AIRFLOW = "/var/lib/airflow/venv/bin/airflow"
PARAMETER = "/clipper/prod/shared/airflow-admin-password"
REGION = "us-east-2"


def main() -> None:
    users = subprocess.run(
        [AIRFLOW, "users", "list"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    if "clipper-admin" in users:
        return

    client = boto3.client("ssm", region_name=REGION)
    password = secrets.token_urlsafe(32)
    client.put_parameter(
        Name=PARAMETER,
        Description="Local-only Airflow UI admin password",
        Value=password,
        Type="SecureString",
        Tier="Standard",
        Overwrite=True,
    )
    result = subprocess.run(
        [
            AIRFLOW,
            "users",
            "create",
            "--username",
            "clipper-admin",
            "--firstname",
            "Clipper",
            "--lastname",
            "Admin",
            "--role",
            "Admin",
            "--email",
            "clipper-admin@localhost",
            "--password",
            password,
        ],
        check=False,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    if result.returncode:
        raise RuntimeError("Airflow admin creation failed; the password was not logged.")


if __name__ == "__main__":
    main()
