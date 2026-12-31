"""Password hashing with Argon2id."""

import asyncio
import secrets
import unicodedata
from concurrent.futures import ThreadPoolExecutor

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from pydantic import SecretStr

# The library's defaults follow RFC 9106: 64 MiB of memory per hash.
_hasher = PasswordHasher()
# Hashing is slow on purpose, so it runs outside the event loop. Few threads, so
# that many logins at once cannot use up the memory.
_executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="argon2")
# Checked when there is no real hash, so that the response takes equally long.
_DUMMY_HASH = _hasher.hash(secrets.token_urlsafe())


def _to_bytes(password: SecretStr) -> bytes:
    # Devices can encode the same accented character in different ways.
    return unicodedata.normalize("NFKC", password.get_secret_value()).encode()


async def hash_password(password: SecretStr) -> str:
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(_executor, _hasher.hash, _to_bytes(password))


async def verify_password(password: SecretStr, password_hash: str | None) -> bool:
    """Check a password. Pass None when there is no such user or no password."""

    def verify() -> bool:
        try:
            _hasher.verify(password_hash or _DUMMY_HASH, _to_bytes(password))
        except (VerificationError, InvalidHashError):
            return False
        return password_hash is not None

    return await asyncio.get_running_loop().run_in_executor(_executor, verify)


def needs_rehash(password_hash: str) -> bool:
    """Whether the hash was made with older settings than the current ones."""
    return _hasher.check_needs_rehash(password_hash)
