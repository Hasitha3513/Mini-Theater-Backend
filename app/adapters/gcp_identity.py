from datetime import timedelta
from typing import cast

import firebase_admin
from firebase_admin import auth, exceptions, tenant_mgt
from google.auth.exceptions import GoogleAuthError
from requests.exceptions import RequestException

from app.config import Settings
from app.errors import ServiceError
from app.identity import Identity


class GcpIdentityProvider:
    """Official SDK verifies signatures/project/tenant and revocation; no JWT decoding shortcut."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.app = firebase_admin.initialize_app(
            options={"projectId": settings.project_id, "httpTimeout": 10},
            name="theater-" + str(id(self)),
        )
        self.tenant = (
            tenant_mgt.auth_for_tenant(settings.tenant_id, app=self.app)
            if settings.tenant_id
            else None
        )

    def _identity(self, claims: dict[str, object]) -> Identity:
        firebase = claims.get("firebase")
        provider = firebase if isinstance(firebase, dict) else {}
        if self.settings.tenant_id and provider.get("tenant") != self.settings.tenant_id:
            raise ServiceError(401, "invalid_identity", "Authentication is invalid")
        if not self.settings.tenant_id and provider.get("tenant"):
            raise ServiceError(401, "invalid_identity", "Unexpected tenant")
        uid, email, auth_time = claims.get("sub"), claims.get("email"), claims.get("auth_time")
        if not isinstance(uid, str) or not isinstance(email, str) or not isinstance(auth_time, int):
            raise ServiceError(401, "invalid_identity", "Authentication is invalid")
        return Identity(
            uid,
            email,
            claims.get("email_verified") is True,
            auth_time,
            bool(provider.get("sign_in_second_factor")),
        )

    def _verify(self, token: str, session: bool) -> Identity:
        try:
            if self.tenant:
                claims = (
                    self.tenant.verify_session_cookie(token, check_revoked=True)
                    if session
                    else self.tenant.verify_id_token(token, check_revoked=True)
                )
            else:
                claims = (
                    auth.verify_session_cookie(token, app=self.app, check_revoked=True)
                    if session
                    else auth.verify_id_token(token, app=self.app, check_revoked=True)
                )
            return self._identity(cast(dict[str, object], claims))
        except (auth.CertificateFetchError, exceptions.UnavailableError) as exc:
            raise ServiceError(503, "identity_unavailable", "Identity service unavailable") from exc
        except (
            auth.InvalidIdTokenError,
            auth.InvalidSessionCookieError,
            auth.UserDisabledError,
            auth.UserNotFoundError,
            ValueError,
        ) as exc:
            raise ServiceError(401, "invalid_identity", "Authentication is invalid") from exc
        except (exceptions.FirebaseError, GoogleAuthError, RequestException) as exc:
            raise ServiceError(503, "identity_unavailable", "Identity service unavailable") from exc

    def verify_id_token(self, token: str) -> Identity:
        return self._verify(token, session=False)

    def verify_session(self, cookie: str) -> Identity:
        return self._verify(cookie, session=True)

    def create_session(self, token: str, seconds: int) -> str:
        try:
            if self.tenant:
                return cast(
                    str, self.tenant.create_session_cookie(token, timedelta(seconds=seconds))
                )
            return cast(
                str, auth.create_session_cookie(token, timedelta(seconds=seconds), app=self.app)
            )
        except (auth.InvalidIdTokenError, ValueError) as exc:
            raise ServiceError(401, "invalid_identity", "Authentication is invalid") from exc
        except (exceptions.FirebaseError, GoogleAuthError, RequestException) as exc:
            raise ServiceError(503, "identity_unavailable", "Identity service unavailable") from exc

    def revoke_sessions(self, uid: str) -> None:
        try:
            if self.tenant:
                self.tenant.revoke_refresh_tokens(uid)
            else:
                auth.revoke_refresh_tokens(uid, app=self.app)
        except (exceptions.FirebaseError, GoogleAuthError, RequestException) as exc:
            raise ServiceError(503, "identity_unavailable", "Identity service unavailable") from exc
