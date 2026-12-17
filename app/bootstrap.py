"""Trusted operator CLI only. No HTTP bootstrap route or token command-line argument."""

import argparse
import getpass
import sys

from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from app.adapters.gcp_identity import GcpIdentityProvider
from app.config import Settings
from app.database import session_factory
from app.errors import ServiceError
from app.onboarding import bootstrap


def main() -> int:
    parser = argparse.ArgumentParser(description="Create the first Theater New Super Admin once")
    parser.add_argument("--uid", required=True, help="Expected Identity Platform UID")
    parser.add_argument("--confirm-project", required=True, help="Explicit target GCP project ID")
    args = parser.parse_args()
    try:
        settings = Settings()
    except ValidationError:
        print("Invalid configuration; secret values are not displayed", file=sys.stderr)
        return 2
    if not settings.configured or args.confirm_project != settings.project_id:
        print("Required configuration or target project confirmation is invalid", file=sys.stderr)
        return 2
    if not sys.stdin.isatty():
        print(
            "Run in an interactive terminal; tokens must not appear in arguments or pipelines",
            file=sys.stderr,
        )
        return 2
    try:
        token = getpass.getpass("Recently authenticated MFA Identity Platform ID token (hidden): ")
        identity = GcpIdentityProvider(settings).verify_id_token(token)
        with session_factory(settings)() as db:
            account = bootstrap(db, identity, args.uid, settings)
        print("Initial Super Admin created:", account.id)
        print("Existing application sessions revoked. Sign in again with MFA.")
        return 0
    except ServiceError as exc:
        print(exc.code + ": " + exc.message, file=sys.stderr)
        return 1
    except SQLAlchemyError:
        print(
            "Database operation failed; no credentials or connection details shown", file=sys.stderr
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
