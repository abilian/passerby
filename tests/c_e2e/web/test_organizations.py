"""Organizations: what each role does with the projects, who belongs to one,
and invitations."""

from __future__ import annotations

import re
from datetime import timedelta

import pytest
from litestar.testing import AsyncTestClient
from neozen.core.authz import ScopeType
from neozen.storage.sqlalchemy.models import (
    Invitation,
    Organization,
    OrganizationMembership,
    Role as RoleRow,
    RoleAssignment,
)
from sqlalchemy import select, update

from passerby.accounts.models import User, user_with_email
from passerby.accounts.roles import ROLE_IDS, MemberRole
from passerby.db import utcnow
from passerby.projects.models import Project, StatusEnum
from passerby.sharing.models import ShareLink
from passerby.web.routes import members as members_routes
from tests.c_e2e.conftest import (
    E2ETestSettings,
    add_user,
    add_visit,
    as_device,
    create_test_app,
    make_project,
    signed_in,
)
from tests.organizations import give_role, make_organization, organization_of

pytestmark = pytest.mark.anyio

ROLE_NAMES = {row_id: name for name, row_id in ROLE_IDS.items()}


class Agency:
    """The owner's organization: its projects, and people to give roles to."""

    def __init__(self, db, owner: User, settings: E2ETestSettings) -> None:
        self.db, self.owner, self.settings = db, owner, settings
        self.id = organization_of(db, owner)
        self.url = f"/members/{self.id}/"
        self.project = make_project(db, owner, "lab.example.com", name="Lab")
        self.other = make_project(db, owner, "shop.example.com", name="Shop")

    def person(self, name: str, role: str = "") -> User:
        """Someone with an account, and a role here."""
        user = add_user(self.db, User.new(f"{name}@example.com", name))
        if role:
            give_role(self.db, user, role, organization_id=self.id)
        return user

    def cookies(self, user: User) -> dict[str, str]:
        return signed_in(self.db, user, self.settings)

    def roles(self, user: User) -> set[str]:
        """Those someone holds in the organization."""
        self.db.expire_all()
        return {
            ROLE_NAMES[role_id]
            for role_id in self.db.scalars(
                select(RoleAssignment.role_id).where(
                    RoleAssignment.subject_id == user.subject_id,
                    RoleAssignment.scope_type == ScopeType.ORGANIZATION,
                    RoleAssignment.scope_id == self.id,
                )
            )
        }

    def belongs(self, user: User) -> bool:
        self.db.expire_all()
        key = (self.id, user.subject_id)
        return self.db.get(OrganizationMembership, key) is not None


@pytest.fixture
def agency(db_session, owner, test_settings) -> Agency:
    return Agency(db_session, owner, test_settings)


@pytest.fixture
async def client(litestar_app):
    async with AsyncTestClient(app=litestar_app) as test_client:
        yield test_client


def link_in(page: str) -> str:
    """The path of the invitation's link a page shows."""
    [path] = re.findall(r"http://testserver[^/]*(/invitations/[^/]+/)", page)
    return path


async def invite(client, agency: Agency, email: str, role: str = "viewer") -> str:
    as_device(client, agency.cookies(agency.owner))
    page = await client.post(
        agency.url + "invitations/", data={"email": email, "role": role}
    )
    assert page.status_code == 200
    return link_in(page.text)


# ----- What each role does -----


async def test_an_editor_sets_projects_up_and_leaves_the_members_alone(
    client, db_session, agency
) -> None:
    editor, viewer = agency.person("ed", "editor"), agency.person("vi", "viewer")
    base = f"/projects/{agency.project.id}/"
    as_device(client, agency.cookies(editor))

    renamed = await client.post(
        base + "settings/", data={"name": "Renamed", "patterns": "lab.example.com"}
    )
    for page in ("settings/", "settings/sharing/", "visits/", "filtering/", "live/"):
        assert (await client.get(base + page)).status_code == 200
    await client.post(base + "share/", data={"label": "the board"})
    await client.post(base + "archive/")
    deleted = await client.post(base + "delete/")
    refused = [
        await client.post(agency.url + "invitations/", data={"email": "x@example.com"}),
        await client.post(agency.url + "name", data={"name": "Mine"}),
        await client.post(f"{agency.url}{viewer.id}/role", data={"role": "editor"}),
        await client.post(
            f"{agency.url}{editor.id}/role", data={"role": MemberRole.OWNER}
        ),
        await client.post(f"{agency.url}{viewer.id}/delete"),
        await client.post(agency.url + "invitations/x/delete"),
    ]

    assert renamed.status_code == 200
    db_session.expire_all()
    project = db_session.get_one(Project, agency.project.id)
    assert (project.name, project.status) == ("Renamed", StatusEnum.ARCHIVED)
    assert db_session.scalar(select(ShareLink.label)) == "the board"
    assert deleted.status_code == 403
    assert [response.status_code for response in refused] == [403] * 6
    assert (agency.roles(viewer), agency.roles(editor)) == ({"viewer"}, {"editor"})
    assert db_session.get_one(Organization, agency.id).name == "owner"
    settings = await client.get(base + "settings/")
    assert base + "delete/" not in settings.text  # not offered either


async def test_only_an_owner_keeps_visits_for_less_time(
    client, db_session, agency
) -> None:
    """The next purge deletes the visits past the new period: as deleting
    the project would, which an editor can't."""
    editor = agency.person("ed", "editor")
    privacy = f"/projects/{agency.project.id}/settings/privacy/"

    async def keep(days: str, who: User) -> int:
        as_device(client, agency.cookies(who))
        response = await client.post(privacy, data={"retention_days": days})
        return response.status_code

    statuses = [
        await keep("30", editor),  # from keeping everything
        await keep("30", agency.owner),
        await keep("60", editor),  # longer
        await keep("", editor),  # for good
    ]

    assert statuses == [400, 200, 200, 200]
    db_session.expire_all()
    assert db_session.get_one(Project, agency.project.id).retention_days is None


async def test_an_editor_creates_projects_in_the_organization(
    client, db_session, agency
) -> None:
    as_device(client, agency.cookies(agency.person("ed", "editor")))

    form = await client.get("/projects/create/")
    await client.post(
        "/projects/create/",
        data={"name": "New", "patterns": "new.example.com", "organization": agency.id},
    )

    assert f'value="{agency.id}"' in form.text
    new = db_session.scalars(select(Project).where(Project.name == "New")).one()
    assert new.organization_id == agency.id


async def test_a_new_project_is_ones_own_without_a_choice(
    client, db_session, agency
) -> None:
    editor = agency.person("ed", "editor")
    as_device(client, agency.cookies(editor))

    await client.post(
        "/projects/create/", data={"name": "New", "patterns": "new.example.com"}
    )

    new = db_session.scalars(select(Project).where(Project.name == "New")).one()
    assert new.organization_id == organization_of(db_session, editor) != agency.id


async def test_no_project_in_an_organization_one_only_reads(
    client, db_session, agency
) -> None:
    as_device(client, agency.cookies(agency.person("vi", "viewer")))

    response = await client.post(
        "/projects/create/",
        data={"name": "New", "patterns": "new.example.com", "organization": agency.id},
    )

    assert response.status_code == 403
    assert db_session.scalar(select(Project).where(Project.name == "New")) is None


async def test_a_viewer_reads_every_project_and_changes_none(
    client, db_session, agency
) -> None:
    add_visit(db_session, agency.project, "lab.example.com", "/pricing")
    as_device(client, agency.cookies(agency.person("vi", "viewer")))
    base = f"/projects/{agency.project.id}/"

    overview = await client.get("/dashboard/")
    report = await client.get(base + "?range=24h")
    other = await client.get(f"/projects/{agency.other.id}/")
    closed = [
        await client.get(base + "settings/"),
        await client.get(base + "visits/"),
        await client.get(base + "filtering/"),
        await client.post(base + "settings/", data={"name": "X", "patterns": "x.com"}),
        await client.post(base + "archive/"),
        await client.post(base + "delete/"),
        await client.post(base + "share/", data={"label": "me"}),
        await client.post(base + "guests/", data={"email": "owner@example.com"}),
    ]

    assert "Lab" in overview.text
    assert "Shop" in overview.text
    assert "/pricing" in report.text
    assert base + "settings/" not in report.text
    assert other.status_code == 200
    assert [response.status_code for response in closed] == [403] * 8


async def test_a_client_of_one_project_sees_that_project_alone(
    client, db_session, agency
) -> None:
    guest = agency.person("guest")
    editor = agency.person("ed", "editor")
    as_device(client, agency.cookies(editor))  # an editor may add them
    await client.post(
        f"/projects/{agency.project.id}/guests/", data={"email": guest.email}
    )
    as_device(client, agency.cookies(guest))

    overview = await client.get("/dashboard/")
    finder = await client.get("/projects/finder.json")
    report = await client.get(f"/projects/{agency.project.id}/")
    other = await client.get(f"/projects/{agency.other.id}/")
    settings = await client.get(f"/projects/{agency.project.id}/settings/")
    members = await client.get(agency.url)

    assert "Lab" in overview.text
    assert "Shop" not in overview.text
    assert [project["label"] for project in finder.json()] == ["Lab"]
    codes = [r.status_code for r in (report, other, settings, members)]
    assert codes == [200, 404, 403, 404]
    assert not agency.belongs(guest)


async def test_a_guest_role_goes_to_nobody_who_reads_the_project_already(
    client, db_session, agency
) -> None:
    viewer = agency.person("vi", "viewer")
    as_device(client, agency.cookies(agency.owner))

    for email in (viewer.email, agency.owner.email):
        await client.post(
            f"/projects/{agency.project.id}/guests/", data={"email": email}
        )

    on_projects = RoleAssignment.scope_type == ScopeType.RESOURCE
    assert db_session.scalar(select(RoleAssignment).where(on_projects)) is None


@pytest.mark.parametrize("role_id", ["analytics:administrator", "builtin:superuser"])
async def test_a_global_role_opens_nobodys_projects(
    client, db_session, agency, role_id
) -> None:
    """Not an administrator's; not NeoZen's `superuser`, which nobody should
    hold, either."""
    admin = agency.person("admin")
    if role_id not in ROLE_NAMES:
        db_session.add(
            RoleRow(id=role_id, name="superuser", permissions="*:*", is_system=True)
        )
        db_session.flush()
    db_session.add(
        RoleAssignment(
            id="r",
            subject_id=admin.subject_id,
            role_id=role_id,
            scope_type=ScopeType.GLOBAL,
            granted_at=utcnow(),
        )
    )
    db_session.commit()
    as_device(client, agency.cookies(admin))

    overview = await client.get("/dashboard/")
    report = await client.get(f"/projects/{agency.project.id}/")
    members = await client.get(agency.url)

    assert "Lab" not in overview.text
    assert (report.status_code, members.status_code) == (404, 404)


# ----- Members -----


async def test_the_members_page_for_a_viewer(client, agency) -> None:
    """Who belongs, and leaving: nothing to change, no invitation to read."""
    await invite(client, agency, "new@example.com")
    viewer = agency.person("vi", "viewer")
    as_device(client, agency.cookies(viewer))

    page = await client.get(agency.url)

    assert "owner@example.com" in page.text
    assert f"{agency.url}{viewer.id}/delete" in page.text  # Leave
    assert f"{agency.url}{agency.owner.id}/delete" not in page.text
    assert "new@example.com" not in page.text
    assert "Invite someone" not in page.text


async def test_one_organization_goes_unnamed(client, agency) -> None:
    as_device(client, agency.cookies(agency.owner))

    for path in ("/dashboard/", agency.url, "/projects/create/"):
        # Up to the foot: debug mode's performance bar comes after it.
        page = (await client.get(path)).text.split("aa-foot")[0]
        assert "rganization" not in page
        assert f'href="{agency.url}"' in page  # Members


async def test_several_organizations_group_the_overview(
    client, db_session, agency
) -> None:
    """Each under its name, and what is shared with one apart."""
    editor = agency.person("ed", "editor")
    make_project(db_session, editor, "own.example.com", name="Own")
    stranger = agency.person("stranger")
    theirs = make_project(db_session, stranger, "theirs.example.com", name="Theirs")
    give_role(db_session, editor, "viewer", project=theirs)
    as_device(client, agency.cookies(editor))

    page = (await client.get("/dashboard/")).text

    groups = re.findall(r'scope="rowgroup">([^<]+)</th>', page)
    assert groups == ["ed", "owner", "Shared with you"]
    body = page.split("Shared with you</th>")[1]
    assert "Theirs" in body
    assert "Lab" not in body.split("</tbody>")[0]


async def test_the_overview_of_one_organization(client, db_session, agency) -> None:
    """Its projects alone, under its name, their visits together on a chart."""
    editor = agency.person("ed", "editor")
    make_project(db_session, editor, "own.example.com", name="Own")
    as_device(client, agency.cookies(editor))

    everything = (await client.get("/dashboard/")).text
    page = (await client.get(f"/dashboard/?organization={agency.id}")).text

    assert f'&amp;organization={agency.id}"' in everything  # its menu
    assert "<strong>Lab</strong>" in page
    assert "<strong>Own</strong>" not in page
    assert "Visits per day to owner, last 7 days" in page
    assert "data-aa-chart" in page


async def test_change_a_members_role_one_at_a_time(client, agency) -> None:
    person = agency.person("vi", "viewer")
    as_device(client, agency.cookies(agency.owner))
    seen = []

    for role in ("editor", MemberRole.OWNER, "viewer"):
        await client.post(f"{agency.url}{person.id}/role", data={"role": role})
        seen.append(agency.roles(person))

    assert seen == [{"editor"}, {MemberRole.OWNER}, {"viewer"}]
    assert agency.belongs(person)


async def test_an_owner_steps_down_once_there_is_another(client, agency) -> None:
    as_device(client, agency.cookies(agency.owner))
    url = f"{agency.url}{agency.owner.id}"

    alone = [
        await client.post(url + "/role", data={"role": "editor"}),
        await client.post(url + "/delete"),
    ]
    kept = agency.roles(agency.owner)
    agency_2 = agency.person("second", MemberRole.OWNER)
    await client.post(url + "/role", data={"role": "editor"})

    assert [response.status_code for response in alone] == [400, 400]
    assert "only owner" in alone[0].text
    assert kept == {MemberRole.OWNER}  # nothing half done
    assert agency.roles(agency.owner) == {"editor"}
    assert agency.roles(agency_2) == {MemberRole.OWNER}


async def test_a_removed_member_loses_every_role_here_and_no_other(
    client, db_session, agency
) -> None:
    person, stranger = agency.person("vi", "viewer"), agency.person("stranger")
    theirs = make_project(db_session, stranger, "theirs.example.com", name="Theirs")
    give_role(db_session, person, "viewer", project=agency.project)
    give_role(db_session, person, "viewer", project=theirs)
    as_device(client, agency.cookies(agency.owner))

    await client.post(f"{agency.url}{person.id}/delete")

    assert not agency.belongs(person)
    as_device(client, agency.cookies(person))
    codes = [
        (await client.get(f"/projects/{project.id}/")).status_code
        for project in (agency.project, agency.other, theirs)
    ]
    assert codes == [404, 404, 200]


async def test_a_role_that_expired_opens_nothing_and_shows_nowhere(
    client, db_session, agency
) -> None:
    """NeoZen's command line may give one for a while."""
    member, guest = agency.person("vi", "viewer"), agency.person("guest")
    give_role(db_session, guest, "viewer", project=agency.project)
    db_session.execute(
        update(RoleAssignment)
        .where(RoleAssignment.role_id == ROLE_IDS["viewer"])
        .values(expires_at=utcnow() - timedelta(minutes=1))
    )
    db_session.commit()

    for person in (member, guest):
        as_device(client, agency.cookies(person))
        report = await client.get(f"/projects/{agency.project.id}/")
        assert report.status_code == 404
    as_device(client, agency.cookies(agency.owner))
    members = (await client.get(agency.url)).text
    sharing = await client.get(f"/projects/{agency.project.id}/settings/sharing/")

    assert "vi@example.com" in members  # still belongs
    assert "<td>None</td>" in members
    assert "guest@example.com" not in sharing.text


async def test_leave(client, agency) -> None:
    person = agency.person("vi", "viewer")
    as_device(client, agency.cookies(person))

    await client.post(f"{agency.url}{person.id}/delete")

    assert not agency.belongs(person)
    assert (await client.get(agency.url)).status_code == 404


async def test_someone_removed_meanwhile(client, agency) -> None:
    stranger = agency.person("stranger")
    as_device(client, agency.cookies(agency.owner))

    for action, data in (("role", {"role": "editor"}), ("delete", {})):
        response = await client.post(f"{agency.url}{stranger.id}/{action}", data=data)
        assert response.status_code == 400
        assert "a member any more" in response.text

    assert agency.roles(stranger) == set()


async def test_an_owner_of_one_is_nobody_in_another(client, db_session, agency) -> None:
    """The organization's id is in the address: it is checked like any."""
    stranger = agency.person("stranger")
    as_device(client, agency.cookies(stranger))

    codes = [
        (await client.get(agency.url)).status_code,
        (
            await client.post(
                agency.url + "invitations/", data={"email": stranger.email}
            )
        ).status_code,
        (
            await client.post(
                f"{agency.url}{stranger.id}/role", data={"role": MemberRole.OWNER}
            )
        ).status_code,
    ]

    assert codes == [404, 404, 404]
    assert agency.roles(stranger) == set()


async def test_rename(client, db_session, agency) -> None:
    as_device(client, agency.cookies(agency.owner))

    await client.post(agency.url + "name", data={"name": " The\n Agency "})
    empty = await client.post(agency.url + "name", data={"name": " "})

    db_session.expire_all()
    assert db_session.get_one(Organization, agency.id).name == "The Agency"
    assert empty.status_code == 400


# ----- Invitations -----


async def test_join_by_invitation(client, db_session, agency) -> None:
    person = agency.person("new")
    path = await invite(client, agency, "New@Example.com", "editor")
    listed = await client.get(agency.url)
    client.cookies.clear()
    unknown = await client.get(path)  # signed out: what it is, and to sign in
    as_device(client, agency.cookies(person))
    offered = await client.get(path)
    await client.post(path)
    again = await client.post(path)

    assert "new@example.com" in listed.text
    assert "Sign in as new@example.com" in unknown.text
    assert "owner@example.com</strong> invites" in offered.text
    assert "as an editor" in offered.text
    assert agency.roles(person) == {"editor"}
    assert agency.belongs(person)
    assert "valid any more" in again.text  # used once


async def test_an_invitation_lets_in_its_address_alone(client, agency) -> None:
    path = await invite(client, agency, "new@example.com", "editor")
    other = agency.person("other")
    as_device(client, agency.cookies(other))

    page = await client.get(path)
    accepted = await client.post(path)

    assert "You are signed in as other@example.com" in page.text
    assert "sent to new@example.com" in accepted.text
    assert agency.roles(other) == set()
    assert not agency.belongs(other)


async def test_accepting_takes_an_account(client, agency) -> None:
    path = await invite(client, agency, "new@example.com")
    client.cookies.clear()

    response = await client.post(path)

    assert response.status_code == 401


async def test_an_invitation_that_is_over(client, db_session, agency) -> None:
    """Renewed, withdrawn, or expired: its link opens nothing."""
    person = agency.person("new")
    first = await invite(client, agency, person.email)
    second = await invite(client, agency, person.email)
    invitation_id = db_session.scalar(select(Invitation.id))
    await client.post(f"{agency.url}invitations/{invitation_id}/delete")
    third = await invite(client, agency, person.email)
    db_session.execute(
        update(Invitation).values(expires_at=utcnow() - timedelta(minutes=1))
    )
    db_session.commit()
    listed = await client.get(agency.url)
    as_device(client, agency.cookies(person))

    for path in (first, second, third, "/invitations/unknown/"):
        page = await client.get(path)
        assert (page.status_code, "valid any more" in page.text) == (404, True)
        assert "valid any more" in (await client.post(path)).text

    assert agency.roles(person) == set()
    assert person.email not in listed.text


async def test_the_inviter_must_still_be_allowed(client, db_session, agency) -> None:
    person = agency.person("new")
    path = await invite(client, agency, person.email)
    agency.person("second", MemberRole.OWNER)
    await client.post(f"{agency.url}{agency.owner.id}/role", data={"role": "viewer"})
    as_device(client, agency.cookies(person))

    response = await client.post(path)

    assert "valid any more" in response.text
    assert not agency.belongs(person)
    db_session.expire_all()
    assert db_session.scalar(select(Invitation.status)) == "revoked"  # for good


async def test_who_cant_be_invited(client, db_session, agency) -> None:
    agency.person("vi", "viewer")
    as_device(client, agency.cookies(agency.owner))
    url = agency.url + "invitations/"

    member = await client.post(url, data={"email": "vi@example.com"})
    nobody = await client.post(url, data={"email": "a\nb@example.com"})
    owner = await client.post(
        url, data={"email": "x@example.com", "role": MemberRole.OWNER}
    )

    assert [r.status_code for r in (member, nobody, owner)] == [400, 400, 400]
    assert "a member already" in member.text
    assert db_session.scalar(select(Invitation)) is None


@pytest.mark.parametrize("public_url", ["https://stats.example.com", ""])
async def test_an_invitation_goes_by_email_where_the_instance_sends_mail(
    db_session, agency, monkeypatch, public_url
) -> None:
    """And knows its address: the request's is whatever the inviter says."""
    received = []

    async def send(settings, mail) -> None:
        received.append(mail)

    monkeypatch.setattr(members_routes, "send_mail", send)
    app = create_test_app(
        E2ETestSettings(
            SMTP_HOST="127.0.0.1",
            SMTP_FROM="noreply@example.com",
            PUBLIC_URL=public_url,
        )
    )

    async with AsyncTestClient(
        app=app, cookies=agency.cookies(agency.owner)
    ) as test_client:
        page = await test_client.post(
            agency.url + "invitations/", data={"email": "new@example.com"}
        )

    if not public_url:
        assert received == []
        assert "Pass this link on to" in page.text
        return
    [mail] = received
    assert mail["To"] == "new@example.com"
    assert mail["Subject"] == "owner@example.com invites you to owner"
    assert f"{public_url}/invitations/nz_inv_" in mail.get_content()
    assert "The invitation is sent to" in page.text


# ----- Accounts -----


async def test_a_new_account_has_an_organization_of_its_own(
    client, db_session, admin_cookies
) -> None:
    as_device(client, admin_cookies)

    await client.post("/admin/users/", data={"email": "new@example.com"})

    user = db_session.scalars(user_with_email("new@example.com")).one()
    [held] = db_session.scalars(
        select(RoleAssignment).where(RoleAssignment.subject_id == user.subject_id)
    )
    assert held.role_id == ROLE_IDS[MemberRole.OWNER]
    assert db_session.get_one(Organization, held.scope_id).name == "new"
    assert db_session.get_one(OrganizationMembership, (held.scope_id, user.subject_id))


async def test_the_users_page_counts_the_projects_one_owns(
    client, db_session, agency, admin_cookies
) -> None:
    """Over the organizations one owns; not those one edits."""
    second = make_organization(db_session, agency.owner, "Second")
    db_session.add(Project(name="Third", organization_id=second))
    agency.person("ed", "editor")
    db_session.commit()
    as_device(client, admin_cookies)

    page = (await client.get("/admin/users/")).text

    counts = dict(
        re.findall(
            r'<strong>(\w+)@example.com</strong>.*?<td class="abl-end">(\d+)</td>',
            page,
            re.DOTALL,
        )
    )
    assert (counts["owner"], counts["ed"]) == ("3", "0")
