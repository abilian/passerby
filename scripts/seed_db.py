"""Seed a development database with an admin user and a demo project.

Testing tool only: the admin credentials are fixed and public.
"""

from __future__ import annotations

from alembic import command
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.accounts.models import User
from app.config import get_settings
from app.db import alembic_config
from app.projects.models import HostPattern, Project

ADMIN_EMAIL = "admin@example.com"
ADMIN_PASSWORD = "admin123"  # noqa: S105 - dev-only fixture, never used in prod


def migrate() -> None:
    """Bring the schema up to date, as a deployment would."""
    command.upgrade(alembic_config(), "head")
    print("✓ Database schema up to date")


def create_admin_user(session: Session, email: str, password: str) -> User:
    """Create an admin user."""
    # Check if user already exists
    existing = session.query(User).filter_by(email=email).first()
    if existing:
        print(f"✓ Admin user already exists: {email}")
        return existing

    user = User(
        email=email,
        username=email.split("@", maxsplit=1)[0],
        is_active=True,
        is_staff=True,
        is_superuser=True,
    )
    user.set_password(password)
    session.add(user)
    session.commit()
    print(f"✓ Admin user created: {email}")
    return user


def create_demo_project(session: Session, owner: User) -> Project:
    """A project claiming localhost, so the /demo/ page records visits."""
    existing = session.query(Project).filter_by(name="Demo").first()
    if existing:
        print("✓ Demo project already exists")
        return existing

    project = Project(
        name="Demo", owner=owner, host_patterns=[HostPattern(pattern="localhost")]
    )
    session.add(project)
    session.commit()
    print(f"✓ Demo project created: {project.id}")
    return project


def main():
    settings = get_settings()

    # Use sync database URI for seeding (convert async URI to sync)
    db_uri = settings.database_url
    # Remove async driver prefix if present
    if "+aiosqlite" in db_uri:
        db_uri = db_uri.replace("+aiosqlite", "")
    elif "+asyncpg" in db_uri:
        db_uri = db_uri.replace("+asyncpg", "")
    print(f"Database: {db_uri}")

    engine = create_engine(db_uri)

    migrate()

    # Create admin user and demo project
    with Session(engine) as session:
        admin = create_admin_user(
            session,
            email=ADMIN_EMAIL,
            password=ADMIN_PASSWORD,
        )
        create_demo_project(session, admin)

    print()
    print("=" * 50)
    print("Database seeded successfully!")
    print()
    print("Login credentials:")
    print(f"  Email:    {ADMIN_EMAIL}")
    print(f"  Password: {ADMIN_PASSWORD}")
    print("=" * 50)


if __name__ == "__main__":
    main()
