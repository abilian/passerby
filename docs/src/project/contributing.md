# Contributing

Bug reports, fixes, features and documentation are welcome. For anything beyond a small fix, open an issue first to discuss it: the [design notes](https://github.com/abilian/abilian-analytics/tree/main/notes) say what the project aims at, and what it leaves out on purpose.

## Setting up

You need Git, Python 3.12 or newer, and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/abilian/abilian-analytics.git
cd abilian-analytics
make develop     # dependencies, pre-commit hooks, git configuration
make seed-db     # a local SQLite database, an admin account and a "Demo" project
make run         # http://localhost:5000, reloaded as you edit
```

[Try it locally](../get-started/install.md) says what the seed script creates.

## Checking your changes

```bash
make test             # the tests, on SQLite
make test-postgres-docker  # the same on PostgreSQL, in Docker (tests/docker)
make lint             # Ruff, formatting and type checks
make format           # fixes the formatting
```

Production runs PostgreSQL: run both test suites. The tests are in three layers, `tests/a_unit`, `tests/b_integration` (against a real database) and `tests/c_e2e` (through the app's routes).

## Where things are

- `src/passerby/` has one package per area of the domain, each with its models and its logic: `accounts`, `projects`, `sharing`, `filtering`, `tracking`, `reporting`, `housekeeping`, and `imports` for the Umami and Matomo history. [ADR 002](https://github.com/abilian/abilian-analytics/blob/main/notes/adrs/002-packages-by-domain.md) says why, and which may import which; a test checks it.
- `src/passerby/web/`: the web app (Litestar), its routes, templates and the tracker, `static/t.js`. The app serves it minified, as `static/t.min.js`, which `make tracker` builds with esbuild, and the other targets build when `t.js` changes. It needs Node 18 or later.
- `src/passerby/migrations/`: the Alembic migrations, inside the package, so that an installed app can migrate its database (`passerby db upgrade`). A model change comes with its migration: `uv run alembic revision --autogenerate`, then check it.
- `src/passerby/cli.py`: the `passerby` command.
- `mockups/`: the pages' design reference.
- `scripts/`: the development database's seed, the reports' benchmark, and the world map's build from Natural Earth's data.

The interface uses the Abilian Design System, copied into `static/ads/` and `templates/ads/` by `uv run abilian-ds sync`: never edit those files. The app's own styles are in `static/theme.css`. Apart from the tracker, there is no front-end build step.

## Sending a change

1. Fork the repository and create a branch.
2. Make your change, with its tests, and an entry in `CHANGES.md` if users will notice it.
3. Commit with [Conventional Commits](https://www.conventionalcommits.org/) messages (`fix: …`, `feat(reports): …`).
4. Open a pull request against `main`.

## The documentation

This site is built with [Zensical](https://zensical.org) from `docs/src/`:

```bash
make -C docs serve     # http://localhost:8000, rebuilt as you edit
make -C docs build     # into docs/site/
make -C docs deploy    # build, then deploy to analytics.lab.abilian.com (Hop3)
```

Write in plain English, in short paragraphs, one per line (no hard wrapping).

The screenshots are taken on the demo's made-up data, and the diagrams drawn from their Mermaid sources in `docs/diagrams/`, each by a script with a headless Chromium. Run them again after changing the interface or a diagram, then look at the result before committing it:

```bash
make screenshots       # docs/src/images/screenshots/, in a few minutes
make diagrams          # docs/src/images/diagrams/
```

## Conduct

Everyone taking part follows the [code of conduct](code-of-conduct.md).
