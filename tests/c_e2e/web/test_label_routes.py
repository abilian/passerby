"""Labels: an owner sorts their projects, and reads each set apart."""

from __future__ import annotations

import pytest
from litestar.testing import AsyncTestClient
from sqlalchemy import select

from passerby.projects.models import MAX_LABEL, Project, ProjectLabel
from passerby.sharing.models import ShareLink
from tests.c_e2e.conftest import add_visit, as_device, make_project
from tests.organizations import give_role

pytestmark = pytest.mark.anyio


def label(db_session, project: Project, *names: str) -> None:
    db_session.add_all(ProjectLabel(project_id=project.id, name=n) for n in names)
    db_session.commit()


def labels(db_session, project: Project) -> list[str]:
    db_session.expire_all()
    return sorted(
        db_session.scalars(
            select(ProjectLabel.name).where(ProjectLabel.project_id == project.id)
        )
    )


def main(page: str) -> str:
    """A page without its menu and top bar."""
    return page.split('id="content"')[1]


async def test_label_a_project_in_its_settings(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    shop = make_project(db_session, owner, "shop.example.com", name="Shop")
    lab = make_project(db_session, owner, "lab.example.com", name="Lab")
    label(db_session, shop, "Clients", "Shops")
    page = f"/projects/{lab.id}/settings/"
    fields = {"name": "Lab", "patterns": "lab.example.com"}

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        offered = await client.get(page)
        await client.post(
            page, data=fields | {"labels": "Clients", "new_labels": "Own, shops"}
        )
        several = labels(db_session, lab)
        again = await client.get(page)
        await client.post(page, data=fields | {"labels": ["Clients", "Own"]})
        fewer = labels(db_session, lab)
        await client.post(page, data=fields)
        none = labels(db_session, lab)

    assert 'name="labels" value="Clients">' in offered.text
    assert several == ["Clients", "Own", "Shops"]  # as the other spells it
    assert 'name="labels" value="Own" checked>' in again.text
    assert fewer == ["Clients", "Own"]
    assert none == []
    assert labels(db_session, shop) == ["Clients", "Shops"]


async def test_a_refused_label_changes_nothing(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    project = make_project(db_session, owner, "example.com", name="Lab")
    label(db_session, project, "Clients")

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        response = await client.post(
            f"/projects/{project.id}/settings/",
            data={
                "name": "Renamed",
                "patterns": "example.com",
                "new_labels": "x" * (MAX_LABEL + 1),
            },
        )

    assert response.status_code == 400
    assert "50 characters at most" in response.text
    assert labels(db_session, project) == ["Clients"]
    assert db_session.get_one(Project, project.id).name == "Lab"


async def test_a_new_project_with_labels(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        await client.post(
            "/projects/create/",
            data={"name": "Lab", "patterns": "example.com", "new_labels": "Own"},
        )

    project = db_session.scalars(select(Project)).one()
    assert labels(db_session, project) == ["Own"]


async def test_the_overview_of_a_label(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    """Its projects, and totals and top pages of theirs alone."""
    shop = make_project(db_session, owner, "shop.example.com", name="Shop")
    lab = make_project(db_session, owner, "lab.example.com", name="Lab")
    for host in ("a", "b", "c"):
        add_visit(db_session, shop, f"{host}.shop.example.com", "/")
    add_visit(db_session, lab, "lab.example.com", "/")
    label(db_session, shop, "Clients")
    label(db_session, lab, "Own")

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        every = await client.get("/dashboard/?range=7d")
        clients = await client.get("/dashboard/?range=7d&label=clients")
        unknown = await client.get("/dashboard/?range=7d&label=Nothing")

    figure = '<span class="aa-figure">{}</span>'
    assert figure.format(4) in every.text
    assert figure.format(3) in clients.text
    assert figure.format(4) not in clients.text
    assert "<strong>Shop</strong>" in clients.text
    assert "<strong>Lab</strong>" not in clients.text
    assert '<h2 class="abl-card__title">Top pages</h2>' in clients.text
    assert 'title="a.shop.example.com/"' in clients.text
    assert 'title="lab.example.com/"' in every.text
    assert 'title="lab.example.com/"' not in clients.text
    # The menu's entry is the current one, and the period's links keep the label.
    assert 'href="/dashboard/?label=Own"' in every.text
    menu = clients.text.split('id="content"')[0]
    entry = menu.split('href="/dashboard/?label=Clients"')[1].split(">")[0]
    assert 'aria-current="page"' in entry
    assert "label=Clients" in main(clients.text).split("30 days")[0]
    # A project's own address doesn't.
    assert f'href="/projects/{shop.id}/?range=7d"' in clients.text
    assert "No project here has the label Nothing" in unknown.text


async def test_a_label_with_starred_and_archived_projects(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    star = make_project(db_session, owner, "s.example.com", name="Star")
    plain = make_project(db_session, owner, "p.example.com", name="Plain")
    old = make_project(db_session, owner, "o.example.com", name="Old")
    other = make_project(db_session, owner, "x.example.com", name="Other")
    for project in (star, plain, old):
        label(db_session, project, "Clients")

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        for project in (star, other):
            await client.post(f"/projects/{project.id}/star")
        await client.post(f"/projects/{old.id}/archive/")
        starred = await client.get("/dashboard/?label=Clients&starred=1")
        archived = await client.get("/dashboard/?label=Clients&archived=1")

    def listed(page) -> list[str]:
        names = ("Star", "Plain", "Old", "Other")
        return [n for n in names if f"<strong>{n}</strong>" in page.text]

    assert listed(starred) == ["Star"]
    assert listed(archived) == ["Old"]


async def test_find_projects_by_label(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    shop = make_project(db_session, owner, "shop.example.com", name="Shop")
    make_project(db_session, owner, "lab.example.com", name="Lab")
    label(db_session, shop, "Clients")

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        finder = (await client.get("/projects/finder.json")).json()
        found = await client.get("/projects/search/?q=CLIENT", follow_redirects=False)

    assert {e["label"]: e["labels"] for e in finder} == {"Shop": ["Clients"], "Lab": []}
    assert found.headers["location"] == f"/projects/{shop.id}/"


async def test_only_the_owner_sees_labels(
    litestar_app, db_session, owner, owner_cookies, client_user, client_cookies
) -> None:
    project = make_project(db_session, owner, "example.com", name="Lab")
    add_visit(db_session, project, "example.com", "/")
    label(db_session, project, "Secretname")
    give_role(db_session, client_user, "viewer", project=project)
    db_session.commit()

    async with AsyncTestClient(app=litestar_app) as client:
        as_device(client, owner_cookies)
        await client.post(f"/projects/{project.id}/share/", data={"label": "Client"})
        token = db_session.query(ShareLink).one().token
        as_device(client, client_cookies)
        pages = [
            await client.get(path)
            for path in (
                "/dashboard/",
                f"/projects/{project.id}/",
                "/projects/finder.json",
                "/projects/create/",
            )
        ]
        filtered = await client.get("/dashboard/?label=secretname")
        as_device(client, {})
        pages.append(await client.get(f"/share/{token}/"))

    for page in pages:
        assert page.status_code == 200
        assert "Secretname" not in page.text
    # Asked for by name, it isn't confirmed: no project has it, for them.
    assert "Secretname" not in filtered.text
    assert "<strong>Lab</strong>" not in filtered.text


async def test_deleting_a_project_deletes_its_labels(
    litestar_app, db_session, owner, owner_cookies
) -> None:
    project = make_project(db_session, owner, "example.com", name="Lab")
    label(db_session, project, "Clients")

    async with AsyncTestClient(app=litestar_app, cookies=owner_cookies) as client:
        await client.post(f"/projects/{project.id}/delete/")

    assert list(db_session.scalars(select(ProjectLabel))) == []
