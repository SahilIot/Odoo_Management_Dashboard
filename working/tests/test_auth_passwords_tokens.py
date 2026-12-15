"""Password hashing/policy and JWT behaviour (offline, deterministic clock)."""
import base64
import json
from datetime import timedelta

import jwt
import pytest
from argon2 import PasswordHasher

from app.auth import passwords, tokens
from tests.auth_support import JWT_SECRET, T0, fast_hasher  # noqa: F401

DEFAULT_HASHER = passwords._HASHER      # captured before any test replaces it
PW = "Correct-Horse-Battery-9"
pytestmark = pytest.mark.usefixtures("fast_hasher")


# ---- passwords ------------------------------------------------------------------------------------------------------
def test_production_hasher_is_argon2id_with_strong_parameters():
    h = DEFAULT_HASHER.hash(PW)
    assert h.startswith("$argon2id$") and DEFAULT_HASHER.time_cost >= 2 and DEFAULT_HASHER.memory_cost >= 19456


def test_hash_is_not_plaintext_is_salted_and_verifies():
    a, b = passwords.hash_password(PW), passwords.hash_password(PW)
    assert a != b and PW not in a and a.startswith("$argon2")
    assert passwords.verify_password(a, PW) and passwords.verify_password(b, PW)


@pytest.mark.parametrize("candidate", ["wrong", PW + " ", PW.lower(), "", None, 123, b"bytes"])
def test_wrong_or_malformed_passwords_never_verify_and_never_raise(candidate):
    assert passwords.verify_password(passwords.hash_password(PW), candidate) is False


@pytest.mark.parametrize("bad_hash", ["", "plain", "$argon2id$garbage", None, "$2b$12$notargon"])
def test_corrupt_hashes_never_verify_and_never_raise(bad_hash):
    assert passwords.verify_password(bad_hash, PW) is False


def test_rehash_detection_for_weaker_parameters():
    weak = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1)
    strong = PasswordHasher(time_cost=2, memory_cost=16, parallelism=1)
    h = weak.hash(PW)
    assert passwords.needs_rehash(h) is False
    assert passwords._HASHER.check_needs_rehash(strong.hash(PW)) is True
    assert passwords.needs_rehash("not a hash") is False


@pytest.mark.parametrize("pw,fragment", [("short", "at least"), ("x" * 129, "at most"), ("Valid-pass-12\x00", "control"),
                                         ("Valid-pass-12\n", "control"), ("            ", "blank"), (None, "text"), (12345678901234, "text")])
def test_policy_rejections_use_fixed_messages(pw, fragment):
    with pytest.raises(passwords.PasswordPolicyError) as e:
        passwords.validate_password_policy(pw)
    assert fragment in str(e.value) and (not isinstance(pw, str) or not pw.strip() or pw not in str(e.value))


def test_policy_rejects_the_username_inside_the_password_and_accepts_good_ones():
    with pytest.raises(passwords.PasswordPolicyError):
        passwords.validate_password_policy("my-ADMIN.one-password", "admin.one")
    assert passwords.validate_password_policy("a" * 12) and passwords.validate_password_policy("é" * 12 + "ü")
    assert passwords.validate_password_policy("x" * 128)


def test_hash_password_enforces_policy():
    with pytest.raises(passwords.PasswordPolicyError):
        passwords.hash_password("short")


def test_dummy_verification_never_raises_and_never_matches():
    passwords.verify_dummy(PW)
    passwords.verify_dummy(None)
    assert passwords._DUMMY_HASH.startswith("$argon2")


# ---- tokens ----------------------------------------------------------------------------------------------------------
def issue(**kw):
    args = dict(user_id=7, token_version=3, now=T0)
    args.update(kw)
    return tokens.issue_token(JWT_SECRET, **args)


def test_round_trip_and_claims():
    token, claims = issue()
    got = tokens.decode_token(JWT_SECRET, token, now=T0 + timedelta(seconds=10))
    assert got == claims and got.user_id == 7 and got.token_version == 3
    assert got.expires_at - got.issued_at == timedelta(seconds=tokens.DEFAULT_TTL_SECONDS)
    assert len(got.jti) >= 16 and issue()[1].jti != got.jti


def test_payload_has_only_the_expected_claims_and_no_user_secrets():
    token, _ = issue()
    payload = jwt.decode(token, options={"verify_signature": False})
    assert set(payload) == {"sub", "jti", "tv", "iss", "aud", "iat", "exp"} and payload["sub"] == "7"
    assert "password" not in json.dumps(payload).lower()


def test_expiry_boundaries_and_leeway():
    token, claims = issue()
    ok = claims.expires_at + timedelta(seconds=tokens.LEEWAY_SECONDS - 1)
    assert tokens.decode_token(JWT_SECRET, token, now=ok)
    for late in (claims.expires_at + timedelta(seconds=tokens.LEEWAY_SECONDS), claims.expires_at + timedelta(days=1)):
        with pytest.raises(tokens.TokenError):
            tokens.decode_token(JWT_SECRET, token, now=late)


def test_token_issued_in_the_future_is_rejected():
    token, _ = issue(now=T0 + timedelta(hours=1))
    with pytest.raises(tokens.TokenError):
        tokens.decode_token(JWT_SECRET, token, now=T0)


def test_wrong_secret_and_tampering_are_rejected():
    token, _ = issue()
    with pytest.raises(tokens.TokenError):
        tokens.decode_token("y" * 8 + "abcdefghijklmnopqrstuvwxyz0123456789", token, now=T0)
    head, body, sig = token.split(".")
    payload = json.loads(base64.urlsafe_b64decode(body + "=="))
    payload["sub"] = "1"
    forged = base64.urlsafe_b64encode(json.dumps(payload).encode()).rstrip(b"=").decode()
    for bad in (f"{head}.{forged}.{sig}", f"{head}.{body}.{sig[:-2]}AA", f"{head}.{body}."):
        with pytest.raises(tokens.TokenError):
            tokens.decode_token(JWT_SECRET, bad, now=T0)


@pytest.mark.filterwarnings("ignore::jwt.warnings.InsecureKeyLengthWarning")
def test_algorithm_is_pinned():
    payload = {"sub": "1", "jti": "j" * 16, "tv": 0, "iss": tokens.ISSUER, "aud": tokens.AUDIENCE,
               "iat": int(T0.timestamp()), "exp": int(T0.timestamp()) + 600}
    none_token = jwt.encode(payload, None, algorithm="none")
    hs512 = jwt.encode(payload, JWT_SECRET, algorithm="HS512")
    for bad in (none_token, hs512):
        with pytest.raises(tokens.TokenError):
            tokens.decode_token(JWT_SECRET, bad, now=T0)


@pytest.mark.parametrize("override", [{"iss": "other"}, {"aud": "other"}, {"sub": "abc"}, {"sub": 5}, {"tv": "1"}, {"tv": -1},
                                      {"tv": True}, {"jti": "short"}, {"exp": 10 ** 12}, {"iat": 10 ** 9}, {"exp": None}])
def test_forged_claims_signed_with_the_right_secret_are_rejected(override):
    payload = {"sub": "1", "jti": "j" * 16, "tv": 0, "iss": tokens.ISSUER, "aud": tokens.AUDIENCE,
               "iat": int(T0.timestamp()), "exp": int(T0.timestamp()) + 600}
    payload.update(override)
    with pytest.raises(tokens.TokenError):
        tokens.decode_token(JWT_SECRET, jwt.encode(payload, JWT_SECRET, algorithm="HS256"), now=T0)


@pytest.mark.parametrize("missing", ["sub", "jti", "tv", "iss", "aud", "iat", "exp"])
def test_every_required_claim_is_required(missing):
    payload = {"sub": "1", "jti": "j" * 16, "tv": 0, "iss": tokens.ISSUER, "aud": tokens.AUDIENCE,
               "iat": int(T0.timestamp()), "exp": int(T0.timestamp()) + 600}
    del payload[missing]
    with pytest.raises(tokens.TokenError):
        tokens.decode_token(JWT_SECRET, jwt.encode(payload, JWT_SECRET, algorithm="HS256"), now=T0)


@pytest.mark.parametrize("garbage", ["", "abc", "a.b.c", None, 5, b"x", "x" * 5000, "Bearer abc"])
def test_garbage_is_rejected_without_detail(garbage):
    with pytest.raises(tokens.TokenError) as e:
        tokens.decode_token(JWT_SECRET, garbage, now=T0)
    assert str(e.value) == ""


def test_issue_guards():
    for kw in ({"ttl_seconds": 0}, {"ttl_seconds": 3601}, {"ttl_seconds": -5}):
        with pytest.raises(ValueError):
            issue(**kw)
    with pytest.raises(ValueError):
        tokens.issue_token("short", user_id=1, token_version=0, now=T0)
    with pytest.raises(ValueError):
        issue(now=T0.replace(tzinfo=None))
