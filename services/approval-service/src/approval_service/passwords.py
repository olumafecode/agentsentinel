"""Staff passwords, stored only as salted scrypt hashes.

A stored hash reads ``scrypt$<n>$<r>$<p>$<salt>$<hash>``, with the salt and the hash in
base64url, so the cost can be raised later without making older hashes unreadable.
"""

import base64
import binascii
import hashlib
import hmac
import secrets
from functools import cache

SCHEME = "scrypt"
COST = 2**14
BLOCK_SIZE = 8
PARALLELISM = 1
SALT_BYTES = 16
HASH_BYTES = 32
MAX_COST = 2**20
_MAX_MEMORY = 256 * 1024 * 1024


def hash_password(password: str) -> str:
    """A new salted hash of ``password``, ready to store."""
    salt = secrets.token_bytes(SALT_BYTES)
    digest = _scrypt(password, salt, COST, BLOCK_SIZE, PARALLELISM)
    return "$".join(
        (
            SCHEME,
            str(COST),
            str(BLOCK_SIZE),
            str(PARALLELISM),
            _encode(salt),
            _encode(digest),
        )
    )


def verify_password(password: str, stored: str) -> bool:
    """True when ``password`` matches the stored hash. A hash that cannot be read
    never matches."""
    parts = stored.split("$")
    if len(parts) != 6 or parts[0] != SCHEME:
        return False
    try:
        cost, block_size, parallelism = (int(part) for part in parts[1:4])
        salt, expected = _decode(parts[4]), _decode(parts[5])
    except (ValueError, binascii.Error):
        return False
    if not (
        2 <= cost <= MAX_COST
        and cost & (cost - 1) == 0
        and 1 <= block_size <= 16
        and 1 <= parallelism <= 4
        and 128 * cost * block_size <= _MAX_MEMORY // 2
        and len(salt) >= SALT_BYTES
        and len(expected) == HASH_BYTES
    ):
        return False
    digest = _scrypt(password, salt, cost, block_size, parallelism)
    return hmac.compare_digest(digest, expected)


def verify_nobody(password: str) -> None:
    """Spend the same time as checking a real password, for a staff ID that does not
    exist, so the time taken does not tell which staff IDs exist."""
    verify_password(password, _stand_in())


@cache
def _stand_in() -> str:
    return hash_password(secrets.token_urlsafe(24))


def _scrypt(
    password: str, salt: bytes, cost: int, block_size: int, parallelism: int
) -> bytes:
    return hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=cost,
        r=block_size,
        p=parallelism,
        maxmem=_MAX_MEMORY,
        dklen=HASH_BYTES,
    )


def _encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
