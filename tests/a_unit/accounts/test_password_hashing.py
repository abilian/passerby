"""Passwords: Argon2id, as NeoZen hashes them, on the account's subject."""

from __future__ import annotations

import hashlib
import os

from argon2 import PasswordHasher

from passerby.accounts.models import User

PASSWORD = "correct horse battery staple"


def test_a_password_is_kept_as_an_argon2id_hash() -> None:
    user = User.new("u@example.com", "u", PASSWORD)

    assert (user.subject.hashed_password or "").startswith("$argon2id$")
    assert user.subject.password_changed_at is not None
    assert user.check_password(PASSWORD)
    assert not user.check_password("wrong")


def test_hashes_made_before_neozen_still_verify() -> None:
    """argon2-cffi's, which the app wrote itself until then."""
    user = User.new("u@example.com", "u")
    user.subject.hashed_password = PasswordHasher().hash(PASSWORD)

    assert user.check_password(PASSWORD)


def test_a_pbkdf2_hash_matches_nothing() -> None:
    """The format before 2026-09-14: an administrator resets those."""
    salt = os.urandom(32)
    key = hashlib.pbkdf2_hmac("sha256", PASSWORD.encode(), salt, 100000)
    user = User.new("u@example.com", "u")
    user.subject.hashed_password = f"{salt.hex()}${key.hex()}"

    assert not user.check_password(PASSWORD)


def test_without_a_password_nothing_signs_in() -> None:
    assert not User.new("u@example.com", "u").check_password("")
