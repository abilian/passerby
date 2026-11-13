"""Password hashing, including the upgrade from the superseded scheme.

Passwords are stored as Argon2id. Hashes written before that change used
PBKDF2-SHA256 and must keep working until their owner next logs in.
"""

from __future__ import annotations

import hashlib
import os

import pytest

from app.accounts.models import User, _hash_password, _verify_password

PASSWORD = "correct horse battery staple"


def legacy_pbkdf2_hash(password: str) -> str:
    """Reproduce the hash format used before the move to Argon2."""
    salt = os.urandom(32)
    key = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 100000)
    return f"{salt.hex()}${key.hex()}"


def make_user(password_hash: str) -> User:
    return User(username="u", email="u@example.com", password_hash=password_hash)


class TestArgon2Hashing:
    def test_new_hashes_are_argon2id(self) -> None:
        assert _hash_password(PASSWORD).startswith("$argon2id$")

    def test_correct_password_verifies(self) -> None:
        assert _verify_password(PASSWORD, _hash_password(PASSWORD)) is True

    def test_wrong_password_is_rejected(self) -> None:
        assert _verify_password("wrong", _hash_password(PASSWORD)) is False

    def test_hashes_are_salted(self) -> None:
        """The same password must not produce the same stored hash twice."""
        assert _hash_password(PASSWORD) != _hash_password(PASSWORD)

    @pytest.mark.parametrize("garbage", ["", "not-a-hash", "$argon2id$broken"])
    def test_malformed_hash_is_rejected(self, garbage: str) -> None:
        """A corrupt stored hash must deny access, not raise."""
        assert _verify_password(PASSWORD, garbage) is False


class TestLegacyPasswordUpgrade:
    def test_legacy_hash_still_verifies(self) -> None:
        """Existing users must not be locked out by the scheme change."""
        assert _verify_password(PASSWORD, legacy_pbkdf2_hash(PASSWORD)) is True

    def test_legacy_hash_rejects_wrong_password(self) -> None:
        assert _verify_password("wrong", legacy_pbkdf2_hash(PASSWORD)) is False

    def test_legacy_hash_is_flagged_for_rehash(self) -> None:
        assert make_user(legacy_pbkdf2_hash(PASSWORD)).needs_password_rehash is True

    def test_argon2_hash_is_not_flagged(self) -> None:
        assert make_user(_hash_password(PASSWORD)).needs_password_rehash is False

    def test_rehashing_preserves_the_password(self) -> None:
        """After the upgrade the same password still works, in the new format."""
        user = make_user(legacy_pbkdf2_hash(PASSWORD))

        user.set_password(PASSWORD)

        assert user.password_hash.startswith("$argon2id$")
        assert user.check_password(PASSWORD) is True
        assert user.needs_password_rehash is False
