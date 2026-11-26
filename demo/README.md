# The demo

Abilian Analytics with three made-up sites, and visits that keep coming: a coffee roaster's shop, an open-source project's docs, a city library. On its first start, a demo instance makes their projects with 90 days of history, which takes a few minutes. Then it adds the visits of each minute. Everything is made up, and the visits go through the same code as real ones: filtering, daily salts, the lot.

Once it has filled in, the shop's report is public, through a share link: `/share/northwind-coffee/`.

This directory is a project of its own: the app comes from PyPI, at the version `uv.lock` names (`pyproject.toml`). Run `uv lock` here after each release.

## With Docker

```bash
docker compose up
```

The released app on PostgreSQL, at <http://localhost:5000/share/northwind-coffee/>. `docker compose down --volumes` starts over.

## On Hop3

```bash
hop3 deploy
```

Run it from this directory: its `hop3.toml` deploys the app `analytics-demo`, at the domain it names (change it for yours), on a PostgreSQL addon. The demo fills itself in after the first deploy.

## From this checkout

To try a change before it's released, run the demo from the repository's source, with [uv](https://docs.astral.sh/uv/):

```bash
make -C demo run
```

It keeps its database in `demo/data/`, on SQLite, and serves <http://localhost:5000/share/northwind-coffee/>. Delete `demo/data/` to start over.

## Signing in

The projects belong to `demo@example.com`, an account without a password. To see the rest (the overview, the settings, the visit log), use the link the app prints at each start, which signs you in to that account:

```text
  Sign in without a password:
    http://localhost:5000/auth/demo/…
```

It's in the terminal, in `docker compose logs app`, or in `hop3 logs --app analytics-demo`. The link comes from `SECRET_KEY`, so whoever reads the log can sign in: give the share link to everyone else.

## In an instance of your own

`abilian-analytics demo seed --owner you@example.com` adds the three projects to your organization, with their history. They're made-up data beside your real projects: use it on an instance meant for trying things.
