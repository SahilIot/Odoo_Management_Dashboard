"""JWT access tokens (HS256, signed with the existing dashboard JWT secret).

Signature, algorithm, issuer, audience and required claims are validated by PyJWT with the algorithm
pinned. Expiry and issue time are checked here against an injected clock, so behaviour is deterministic
and testable. Tokens are never logged.
"""
from __future__ import annotations

import re
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import jwt

ALGORITHM = "HS256"
ISSUER = "odoo-dashboard"
AUDIENCE = "odoo-dashboard-client"
# A session is meant to last until the user presses Logout, so the lifetime is only a far-off backstop. Logout revokes the token at once,
# and a deactivated account or changed role is still refused on the very next request.
DEFAULT_TTL_SECONDS = 30 * 24 * 3600          # 30 days
MAX_TTL_SECONDS = DEFAULT_TTL_SECONDS
LEEWAY_SECONDS = 5
MAX_TOKEN_LENGTH = 2048
_SUBJECT_RE = re.compile(r"[0-9]{1,19}", re.ASCII)       # ASCII decimal digits only
MAX_USER_ID = 2**63 - 1                                 # PostgreSQL BIGINT
_REQUIRED = ["exp", "iat", "sub", "jti", "iss", "aud", "tv"]


class TokenError(Exception):
    """Any problem with a token. Deliberately carries no detail."""


@dataclass(frozen=True)
class TokenClaims:
    user_id: int
    jti: str
    token_version: int
    issued_at: datetime
    expires_at: datetime


def issue_token(secret: str, *, user_id: int, token_version: int, now: datetime,
                ttl_seconds: int = DEFAULT_TTL_SECONDS) -> tuple[str, TokenClaims]:
    if not isinstance(secret, str) or len(secret.encode()) < 32:
        raise ValueError("A JWT secret of at least 32 bytes is required.")
    if not 0 < ttl_seconds <= MAX_TTL_SECONDS:
        raise ValueError("The token lifetime must be between 1 second and 30 days.")
    if now.tzinfo is None:
        raise ValueError("The clock must be timezone-aware.")
    issued = now.astimezone(timezone.utc).replace(microsecond=0)
    expires = issued + timedelta(seconds=ttl_seconds)
    jti = secrets.token_urlsafe(18)
    payload = {"sub": str(user_id), "jti": jti, "tv": token_version, "iss": ISSUER, "aud": AUDIENCE,
               "iat": int(issued.timestamp()), "exp": int(expires.timestamp())}
    token = jwt.encode(payload, secret, algorithm=ALGORITHM)
    return token, TokenClaims(user_id, jti, token_version, issued, expires)


def decode_token(secret: str, token: object, *, now: datetime) -> TokenClaims:
    if not isinstance(token, str) or not token or len(token) > MAX_TOKEN_LENGTH:
        raise TokenError
    try:
        payload = jwt.decode(
            token, secret, algorithms=[ALGORITHM], audience=AUDIENCE, issuer=ISSUER,
            options={"require": _REQUIRED, "verify_exp": False, "verify_iat": False, "verify_nbf": False},
        )
        sub, jti, tv, exp, iat = payload["sub"], payload["jti"], payload["tv"], payload["exp"], payload["iat"]
        if not (isinstance(sub, str) and _SUBJECT_RE.fullmatch(sub) and int(sub) <= MAX_USER_ID and isinstance(jti, str) and 8 <= len(jti) <= 64
                and type(tv) is int and tv >= 0 and type(exp) is int and type(iat) is int):
            raise TokenError
    except (jwt.PyJWTError, KeyError, ValueError, TypeError):
        raise TokenError from None
    current = int(now.astimezone(timezone.utc).timestamp())
    if exp <= iat or exp - iat > MAX_TTL_SECONDS:
        raise TokenError
    if current >= exp + LEEWAY_SECONDS:          # expired
        raise TokenError
    if iat > current + LEEWAY_SECONDS:            # issued in the future
        raise TokenError
    return TokenClaims(int(sub), jti, tv, datetime.fromtimestamp(iat, timezone.utc),
                       datetime.fromtimestamp(exp, timezone.utc))
