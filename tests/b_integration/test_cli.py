"""The admin CLI against a real SQLite database."""

from __future__ import annotations

import io
from typing import TYPE_CHECKING

import pytest
from alembic import command
from neozen.core.api_tokens import hash_api_token
from neozen.storage.sqlalchemy.models import ApiToken
from sqlalchemy import create_engine, inspect, select
from sqlalchemy.orm import Session

from passerby import cli
from passerby.accounts.models import User, user_with_email
from passerby.config import get_settings
from passerby.db import alembic_config, schema_is_current
from passerby.projects.models import Project
from tests.organizations import organization_of

if TYPE_CHECKING:
    from collections.abc import Generator
    from pathlib import Path


@pytest.fixture
def db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[Session]:
    path = tmp_path / "cli.sqlite3"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{path}")
    monkeypatch.setenv("DEBUG", "true")
    get_settings.cache_clear()
    command.upgrade(alembic_config(), "head")  # NeoZen's migrations, then ours
    engine = create_engine(f"sqlite:///{path}")
    with Session(engine) as session:
        yield session
    engine.dispose()
    get_settings.cache_clear()


def run(monkeypatch: pytest.MonkeyPatch, stdin: str, *argv: str) -> int:
    monkeypatch.setattr("sys.stdin", io.StringIO(stdin))
    return cli.main(argv)


def user(db: Session, email: str) -> User:
    db.expire_all()
    return db.scalars(user_with_email(email)).one()


def test_user_create_then_set_password(db: Session, monkeypatch) -> None:
    assert run(monkeypatch, "first\n", "user", "create", "a@example.com") == 0
    assert user(db, "a@example.com").check_password("first")
    assert user(db, "a@example.com").username == "a"

    assert run(monkeypatch, "second\n", "user", "set-password", "a@example.com") == 0
    assert user(db, "a@example.com").check_password("second")


def test_a_taken_email_is_refused_before_the_password(
    db: Session, monkeypatch, capsys
) -> None:
    """Not after it was typed twice."""
    run(monkeypatch, "first\n", "user", "create", "a@example.com")
    capsys.readouterr()

    assert run(monkeypatch, "", "user", "create", "a@example.com") == 1
    assert "already exists" in capsys.readouterr().err


def test_a_token_lasts_a_day_at_least(db: Session, monkeypatch, capsys) -> None:
    run(monkeypatch, "pw\n", "user", "create", "a@example.com")
    capsys.readouterr()

    assert run(monkeypatch, "", "token", "issue", "a@example.com", "--days", "0") == 1
    assert "1 or more" in capsys.readouterr().err


def test_set_a_generated_password(db: Session, monkeypatch, capsys) -> None:
    run(monkeypatch, "first\n", "user", "create", "a@example.com")
    capsys.readouterr()

    # No input: a remote command has no terminal to prompt on.
    assert (
        run(monkeypatch, "", "user", "set-password", "a@example.com", "--generate") == 0
    )

    password = capsys.readouterr().out.rsplit(": ", 1)[1].strip()
    assert user(db, "a@example.com").check_password(password)


def test_emails_are_kept_and_found_in_lower_case(db: Session, monkeypatch) -> None:
    assert run(monkeypatch, "first\n", "user", "create", "Ann@Example.com") == 0
    assert user(db, "ann@example.com").check_password("first")

    assert run(monkeypatch, "second\n", "user", "set-password", "ANN@example.com") == 0
    assert user(db, "ann@example.com").check_password("second")


def test_user_create_superuser(db: Session, monkeypatch) -> None:
    run(monkeypatch, "pw\n", "user", "create", "root@example.com", "--superuser")
    assert user(db, "root@example.com").is_superuser


def test_user_list(db: Session, monkeypatch, capsys) -> None:
    run(monkeypatch, "pw\n", "user", "create", "root@example.com", "--superuser")
    run(monkeypatch, "pw\n", "user", "create", "ann@example.com")
    capsys.readouterr()

    assert run(monkeypatch, "", "user", "list") == 0

    lines = capsys.readouterr().out.splitlines()
    assert [line.split()[:4] for line in lines[:2]] == [
        ["ann@example.com", "ann", "user", "active"],
        ["root@example.com", "root", "superuser", "active"],
    ]
    assert lines[2] == "2 users"


def test_duplicate_user_is_an_error(db: Session, monkeypatch, capsys) -> None:
    run(monkeypatch, "pw\n", "user", "create", "a@example.com")
    assert run(monkeypatch, "pw\n", "user", "create", "a@example.com") == 1
    assert "already exists" in capsys.readouterr().err


def test_empty_password_is_rejected(db: Session, monkeypatch) -> None:
    assert run(monkeypatch, "\n", "user", "create", "a@example.com") == 1
    assert db.scalars(select(User)).first() is None


def test_unknown_user_is_an_error(db: Session, monkeypatch, capsys) -> None:
    assert run(monkeypatch, "pw\n", "user", "set-password", "x@example.com") == 1
    assert "No user" in capsys.readouterr().err


def test_token_issue_prints_a_working_token(db: Session, monkeypatch, capsys) -> None:
    run(monkeypatch, "pw\n", "user", "create", "a@example.com")
    capsys.readouterr()

    assert run(monkeypatch, "", "token", "issue", "a@example.com") == 0
    token = capsys.readouterr().out.strip()
    stored = db.scalars(select(ApiToken)).one()
    assert stored.token_hash == hash_api_token(token)
    assert stored.subject_id == user(db, "a@example.com").subject_id


def test_purge(db: Session, monkeypatch, capsys) -> None:
    assert run(monkeypatch, "", "purge") == 0
    assert "Deleted 0 visits" in capsys.readouterr().out


def test_db_upgrade_makes_the_schema(tmp_path: Path, monkeypatch) -> None:
    path = tmp_path / "new.sqlite3"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{path}")
    monkeypatch.setenv("DEBUG", "true")
    get_settings.cache_clear()

    assert run(monkeypatch, "", "db", "upgrade") == 0

    engine = create_engine(f"sqlite:///{path}")
    with engine.connect() as connection:
        assert schema_is_current(connection)
        # Myxo's, where the jobs' schedules record their runs.
        assert any(
            name.startswith("myxo_") for name in inspect(connection).get_table_names()
        )
    engine.dispose()
    get_settings.cache_clear()


def test_a_missing_secret_key_is_named(tmp_path: Path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/db.sqlite3")
    monkeypatch.setenv("DEBUG", "false")
    monkeypatch.delenv("SECRET_KEY", raising=False)
    get_settings.cache_clear()

    assert run(monkeypatch, "", "db", "upgrade") == 1

    assert capsys.readouterr().err.startswith("error: SECRET_KEY is required.")
    get_settings.cache_clear()


def test_demo_seed_once(db: Session, monkeypatch, capsys) -> None:
    run(monkeypatch, "pw\n", "user", "create", "a@example.com")
    capsys.readouterr()

    assert (
        run(monkeypatch, "", "demo", "seed", "--owner", "a@example.com", "--days", "1")
        == 0
    )
    out = capsys.readouterr().out
    assert "/share/northwind-coffee/" in out
    assert "no site is monitored" in out
    assert run(monkeypatch, "", "demo", "seed", "--owner", "a@example.com") == 1
    assert "there already" in capsys.readouterr().err


def test_demo_seed_has_an_owner_of_its_own(db: Session, monkeypatch, capsys) -> None:
    assert run(monkeypatch, "", "demo", "seed", "--days", "1") == 0
    assert user(db, "demo@example.com").username == "demo"


@pytest.mark.parametrize("source", ["umami", "matomo"])
def test_import_a_missing_file(db: Session, monkeypatch, capsys, source) -> None:
    run(monkeypatch, "pw\n", "user", "create", "a@example.com")
    args = ("import", source, "/nonexistent/dump.sql", "--owner", "a@example.com")

    assert run(monkeypatch, "", *args) == 1
    assert "No such file" in capsys.readouterr().err


def test_import_matomo_from_something_else(
    db: Session, monkeypatch, capsys, tmp_path
) -> None:
    run(monkeypatch, "pw\n", "user", "create", "a@example.com")
    dump = tmp_path / "umami.sql"
    dump.write_text("COPY public.website (website_id) FROM stdin;\n\\.\n")
    args = ("import", "matomo", str(dump), "--owner", "a@example.com")

    assert run(monkeypatch, "", *args) == 1
    assert "No Matomo log_visit table" in capsys.readouterr().err


def test_import_with_an_unknown_owner(db: Session, monkeypatch, capsys) -> None:
    args = ("import", "umami", "dump.sql", "--owner", "nobody@example.com")

    assert run(monkeypatch, "", *args) == 1
    assert "No user" in capsys.readouterr().err


def test_an_outdated_schema_is_refused(db: Session, monkeypatch, capsys) -> None:
    command.downgrade(alembic_config(), "-1")

    assert run(monkeypatch, "pw\n", "user", "create", "a@example.com") == 1
    assert "out of date" in capsys.readouterr().err


def test_rules_reapply(db: Session, monkeypatch, capsys) -> None:
    assert run(monkeypatch, "", "rules", "reapply") == 0
    assert "No visit changed" in capsys.readouterr().out


def test_rules_reapply_unknown_project(db: Session, monkeypatch, capsys) -> None:
    assert run(monkeypatch, "", "rules", "reapply", "--project", "nope") == 1
    assert "No project" in capsys.readouterr().err


def test_icons_fetch_keeps_an_uploaded_icon(db: Session, monkeypatch, capsys) -> None:
    run(monkeypatch, "pw\n", "user", "create", "owner@example.com")
    project = Project(
        name="Lab",
        organization_id=organization_of(db, user(db, "owner@example.com")),
        icon=b"\x89PNG\r\n\x1a\n",
        icon_type="image/png",
        icon_version="v1",
        icon_uploaded=True,
    )
    db.add(project)
    db.commit()

    assert run(monkeypatch, "", "icons", "fetch", "--project", "Lab") == 0
    assert "Lab: keeps its uploaded icon" in capsys.readouterr().out


def test_missing_setting_is_one_line(tmp_path: Path, monkeypatch, capsys) -> None:
    monkeypatch.chdir(tmp_path)  # no .env
    monkeypatch.delenv("DATABASE_URL", raising=False)
    get_settings.cache_clear()

    assert run(monkeypatch, "", "rules", "reapply") == 1
    assert capsys.readouterr().err == "error: DATABASE_URL: Field required\n"
    get_settings.cache_clear()
