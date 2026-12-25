import time

import jwt
import pytest

from app.core.config import get_settings
from app.utils.security import (
    create_access_token,
    create_refresh_token,
    decode_token,
    hash_password,
    verify_password,
)


def test_password_hash_roundtrip():
    hashed = hash_password("correct horse battery staple")
    assert hashed != "correct horse battery staple"
    assert verify_password("correct horse battery staple", hashed)
    assert not verify_password("wrong password", hashed)


def test_password_hash_is_argon2():
    assert hash_password("x").startswith("$argon2")


def test_access_token_payload_and_type():
    token = create_access_token("user-id-1", "user")
    payload = decode_token(token)
    assert payload["sub"] == "user-id-1"
    assert payload["role"] == "user"
    assert payload["type"] == "access"


def test_refresh_token_has_no_role():
    payload = decode_token(create_refresh_token("user-id-1"))
    assert payload["type"] == "refresh"
    assert "role" not in payload


def test_token_expiry():
    token = jwt.encode(
        {"sub": "u", "type": "access", "exp": int(time.time()) - 10},
        get_settings().jwt_secret_key,
        algorithm=get_settings().jwt_algorithm,
    )
    with pytest.raises(jwt.ExpiredSignatureError):
        decode_token(token)
