"""Who may do what with which project: the check of one project (`may`) and
the list of them (`projects`) answer alike, for each kind of account and
each permission."""

from __future__ import annotations

from datetime import timedelta

import pytest
from neozen.core.authz import ScopeType, organization
from neozen.core.authz.testing import disagreements
from neozen.storage.sqlalchemy.factories import role_service
from sqlalchemy import select

from passerby.accounts.roles import MemberRole, Permission
from passerby.accounts.users import create_user
from passerby.db import utcnow
from passerby.organizations.access import Access, project_scope
from passerby.organizations.members import Members
from passerby.projects.models import Project
from tests.b_integration.organizations.test_members import SETTINGS

pytestmark = pytest.mark.anyio


async def test_the_check_and_the_list_agree(db_session) -> None:
    db, roles = db_session, role_service(db_session)
    members = Members(db, SETTINGS)

    async def person(name: str):
        return await create_user(db, f"{name}@example.com", "a-long-password")

    ann, bob = await person("ann"), await person("bob")  # each owns their own
    (lab,), (other,) = (
        await members.organizations_of(ann),
        await members.organizations_of(bob),
    )
    one, two, elsewhere = (
        Project(name="One", organization_id=lab.id),
        Project(name="Two", organization_id=lab.id),
        Project(name="Elsewhere", organization_id=other.id),
    )
    db.add_all([one, two, elsewhere])
    await db.flush()
    editor, viewer, guest, lapsed, staff, everywhere, outsider = [
        await person(name)
        for name in ("editor", "viewer", "guest", "lapsed", "staff", "global", "out")
    ]
    in_lab = organization(lab.id)
    await roles.assign_role(editor.subject_id, MemberRole.EDITOR, scope=in_lab)
    await roles.assign_role(viewer.subject_id, MemberRole.VIEWER, scope=in_lab)
    await roles.assign_role(
        guest.subject_id, MemberRole.VIEWER, scope=project_scope(one.id)
    )
    await roles.assign_role(
        lapsed.subject_id,
        MemberRole.EDITOR,
        scope=in_lab,
        expires_at=utcnow() - timedelta(days=1),
    )
    await roles.assign_role(staff.subject_id, "staff")
    await roles.assign_role(
        everywhere.subject_id, MemberRole.VIEWER, scope_type=ScopeType.GLOBAL
    )
    people = [ann, bob, editor, viewer, guest, lapsed, staff, everywhere, outsider]
    projects = [one, two, elsewhere]
    access = Access(db)

    listed = {}
    for permission in Permission:
        allowed = {
            (user, project): await access.may(user, permission, project)
            for user in people
            for project in projects
        }
        shown = listed[permission] = {
            user: set(
                await db.scalars(
                    select(Project.id).where(await access.projects(user, permission))
                )
            )
            for user in people
        }
        found = disagreements(
            people,
            projects,
            lambda user, project, allowed=allowed: allowed[user, project],
            shown.__getitem__,
            key=lambda project: project.id,
        )
        assert found == [], permission

    # The two agree on the rule itself, not on refusing everything.
    reads = {user.id: ids for user, ids in listed[Permission.READ].items()}
    assert reads[ann.id] == reads[editor.id] == reads[viewer.id] == {one.id, two.id}
    assert reads[guest.id] == {one.id}
    assert reads[bob.id] == {elsewhere.id}
    assert reads[lapsed.id] == reads[staff.id] == reads[everywhere.id] == set()
    assert reads[outsider.id] == set()
