"""Password hashing and opaque bearer token helpers using Python stdlib."""

from __future__ import annotations

import hashlib
import hmac
import secrets


def hash_password(password: str) -> str:
    """Hash a password with scrypt and a random 16-byte salt."""
    salt = secrets.token_bytes(16)
    derived = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=16384, r=8, p=1, dklen=32)
    return f"scrypt${salt.hex()}${derived.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Verify a password against a stored scrypt hash in constant time."""
    try:
        scheme, salt_hex, hash_hex = stored_hash.split("$", 2)
        if scheme != "scrypt":
            return False
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(hash_hex)
        derived = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=16384, r=8, p=1, dklen=32)
        return hmac.compare_digest(derived, expected)
    except Exception:
        return False


def generate_token() -> str:
    """Generate a cryptographically secure opaque bearer token."""
    return f"tg_{secrets.token_urlsafe(32)}"


def hash_token(token: str) -> str:
    """Hash a bearer token with SHA-256 for storage and lookup."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()
