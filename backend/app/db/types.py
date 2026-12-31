"""Custom column types."""

from typing import Any

from cryptography.fernet import Fernet
from pydantic import SecretStr
from sqlalchemy import Dialect, Text
from sqlalchemy.types import TypeDecorator

from app.config import get_settings


def _cipher() -> Fernet:
    key = get_settings().token_encryption_key.get_secret_value()
    if not key:
        raise RuntimeError("Set TOKEN_ENCRYPTION_KEY to store or read OAuth tokens.")
    return Fernet(key)


class EncryptedSecret(TypeDecorator[SecretStr]):
    """Encrypts a secret before it reaches the database.

    Values are SecretStr in Python, so they do not show up in logs or reprs. The
    same secret encrypts differently every time, so the column cannot be searched.
    """

    impl = Text
    cache_ok = True

    def process_bind_param(self, value: Any, dialect: Dialect) -> str | None:
        if value is None:
            return None
        if not isinstance(value, SecretStr):
            raise TypeError("Wrap secrets in SecretStr before storing them.")
        return _cipher().encrypt(value.get_secret_value().encode()).decode()

    def process_result_value(
        self, value: str | None, dialect: Dialect
    ) -> SecretStr | None:
        if value is None:
            return None
        return SecretStr(_cipher().decrypt(value.encode()).decode())
