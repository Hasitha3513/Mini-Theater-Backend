from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class Identity:
    uid: str
    email: str
    email_verified: bool
    auth_time: int
    second_factor: bool


class IdentityProvider(Protocol):
    def verify_id_token(self, token: str) -> Identity: ...
    def create_session(self, token: str, seconds: int) -> str: ...
    def verify_session(self, cookie: str) -> Identity: ...
    def revoke_sessions(self, uid: str) -> None: ...
