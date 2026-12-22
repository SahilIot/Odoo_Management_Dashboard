# Password Security and Hashing Module.
from argon2 import PasswordHasher
from argon2 import exceptions as argon2_exceptions
MIN_PASSWORD_LENGTH = 6
MAX_PASSWORD_LENGTH = 128
_HASHER = PasswordHasher()
_DUMMY_HASH: str | None = None

class PasswordPolicyError(ValueError):
    """The message is fixed text and never contains the rejected password."""

def validate_password_policy(password: object, username: str | None = None) -> str:
    if not isinstance(password, str):
        raise PasswordPolicyError("The password must be text.")
    if len(password) < MIN_PASSWORD_LENGTH:
        raise PasswordPolicyError(f"The password must be at least {MIN_PASSWORD_LENGTH} characters long.")
    if len(password) > MAX_PASSWORD_LENGTH:
        raise PasswordPolicyError(f"The password must be at most {MAX_PASSWORD_LENGTH} characters long.")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in password):
        raise PasswordPolicyError("The password must not contain control characters.")
    if not password.strip():
        raise PasswordPolicyError("The password must not be blank.")
    if username and username.lower() in password.lower():
        raise PasswordPolicyError("The password must not contain the username.")
    return password


def hash_password(password: str) -> str:
    return _HASHER.hash(validate_password_policy(password))


def verify_password(password_hash: str, password: object) -> bool:
    if not isinstance(password, str) or not isinstance(password_hash, str):
        return False
    try:
        return bool(_HASHER.verify(password_hash, password))
    except (argon2_exceptions.VerifyMismatchError, argon2_exceptions.VerificationError,
            argon2_exceptions.InvalidHashError):
        return False


def needs_rehash(password_hash: str) -> bool:
    try:
        return _HASHER.check_needs_rehash(password_hash)
    except argon2_exceptions.InvalidHashError:
        return False


def verify_dummy(password: object) -> None:
    global _DUMMY_HASH
    if _DUMMY_HASH is None or not _DUMMY_HASH.startswith("$argon2"):
        _DUMMY_HASH = _HASHER.hash("dummy-password-for-timing-only")
    verify_password(_DUMMY_HASH, password if isinstance(password, str) else "")