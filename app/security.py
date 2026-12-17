import hashlib
import hmac
import secrets
import time

from fastapi import Request

from app.config import Settings
from app.errors import ServiceError

SESSION_COOKIE = "__Host-theater_session"
CSRF_COOKIE = "__Host-theater_csrf"


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def issue_csrf(settings: Settings) -> str:
    payload = f"{int(time.time())}.{secrets.token_urlsafe(32)}"
    signature = hmac.new(
        settings.csrf_secret.get_secret_value().encode(), payload.encode(), hashlib.sha256
    ).hexdigest()
    return payload + "." + signature


def check_csrf(request: Request, settings: Settings) -> None:
    origin = request.headers.get("origin", "")
    cookie = request.cookies.get(CSRF_COOKIE, "")
    header = request.headers.get("x-csrf-token", "")
    try:
        timestamp, nonce, signature = cookie.split(".")
        payload = timestamp + "." + nonce
        expected = hmac.new(
            settings.csrf_secret.get_secret_value().encode(), payload.encode(), hashlib.sha256
        ).hexdigest()
        age = time.time() - int(timestamp)
        valid = (
            0 <= age <= 3600
            and bool(nonce)
            and hmac.compare_digest(signature, expected)
            and hmac.compare_digest(cookie, header)
            and origin in settings.allowed_origins
        )
    except (ValueError, TypeError):
        valid = False
    if not valid:
        raise ServiceError(403, "csrf_rejected", "Request origin or CSRF token is invalid")
