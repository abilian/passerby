"""Seed a development database with an admin user and a demo project.

Testing tool only: the admin credentials are fixed and public.
"""

from __future__ import annotations

import asyncio

from alembic import command
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from passerby.accounts.models import user_with_email
from passerby.accounts.roles import Permission
from passerby.accounts.users import create_user
from passerby.config import get_settings
from passerby.db import alembic_config
from passerby.organizations.access import Access
from passerby.projects.models import HostPattern, Project

ADMIN_EMAIL = "admin@example.com"
ADMIN_PASSWORD = "admin123"  # noqa: S105 - dev-only fixture, never used in prod


def migrate() -> None:
    """Bring the schema up to date, as a deployment would."""
    command.upgrade(alembic_config(), "head")
    print("✓ Database schema up to date")


async def seed() -> None:
    """An administrator, and a project claiming localhost, so that the /demo/
    page records visits; what is there already stays."""
    engine = create_async_engine(get_settings().async_database_url)
    async with AsyncSession(engine) as db:
        admin = await db.scalar(user_with_email(ADMIN_EMAIL))
        if admin is None:
            admin = await create_user(db, ADMIN_EMAIL, ADMIN_PASSWORD, superuser=True)
            print(f"✓ Admin user created: {ADMIN_EMAIL}")
        if not await db.scalar(select(Project.id).where(Project.name == "Demo")):
            own, *_ = await Access(db).organizations(admin, Permission.CREATE)
            db.add(
                Project(
                    name="Demo",
                    organization_id=own.id,
                    host_patterns=[HostPattern(pattern="localhost")],
                )
            )
            print("✓ Demo project created")
        await db.commit()
    await engine.dispose()


def main() -> None:
    print(f"Database: {get_settings().database_url}")
    migrate()
    asyncio.run(seed())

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
