from datetime import UTC, datetime, timedelta
from uuid import uuid4

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import VerificationError

HASHER = PasswordHasher(time_cost=2, memory_cost=19456, parallelism=1)


def hash_password(password):
    return HASHER.hash(password)


def verify_password(encoded, password):
    try:
        return HASHER.verify(encoded, password)
    except (VerificationError, ValueError):
        return False


def issue_token(user_id, secret):
    if len(secret) < 32:
        raise ValueError("JWT_SECRET must have at least 32 characters")
    return jwt.encode(
        {
            "sub": user_id,
            "iss": "chargepilot",
            "jti": uuid4().hex,
            "iat": datetime.now(UTC),
            "exp": datetime.now(UTC) + timedelta(hours=2),
        },
        secret,
        algorithm="HS256",
    )


def decode_token(token, secret):
    return jwt.decode(
        token,
        secret,
        algorithms=["HS256"],
        issuer="chargepilot",
        options={"require": ["sub", "exp", "iat", "iss", "jti"]},
    )
