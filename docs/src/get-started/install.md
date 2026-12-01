# Try it locally

## Requirements

- [uv](https://docs.astral.sh/uv/), which fetches the app and a Python recent enough for it (3.12.4 or newer). Nothing is compiled.
- SQLite, which Python includes, is enough to try it. Production uses PostgreSQL 14 or newer.
- Network access to `download.db-ip.com`, for DB-IP's free country and network databases. No account is needed. Without them, visits simply have no country or network.

## With made-up data

The demo shows the app at work before you track a site: three made-up sites with 90 days of visits, then the visits of each minute.

```bash
export DATABASE_URL=sqlite:///$PWD/demo.sqlite3 DEMO=true PUBLIC_URL=http://localhost:5000
export SECRET_KEY=$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')
uvx abilian-analytics db upgrade
uvx abilian-analytics serve      # http://localhost:5000
```

It prints a link that signs you in without a password. The 90 days take a few minutes to fill in. Then the coffee roaster's report opens to anyone at <http://localhost:5000/share/northwind-coffee/>. The demo keeps its data in `demo.sqlite3`: delete it to start over. [Its README](https://github.com/abilian/abilian-analytics/tree/main/demo) also runs it with Docker, on Hop3, or from a checkout.

## With your own visits

```bash
git clone https://github.com/abilian/abilian-analytics.git
cd abilian-analytics
make develop     # installs dependencies and the pre-commit hooks
make seed-db     # creates data/db.sqlite3, an admin and a "Demo" project
make run         # http://localhost:5000
```

The seed script creates the account `admin@example.com` with the password `admin123`, and a project claiming `localhost`. Sign in, open <http://localhost:5000/demo/> in another tab, click around, and the visits appear in the Demo project.

The demo page exists in development mode only (`DEBUG=true`, which `make run` sets). Use the seed script on development databases only: its credentials are public.

To see countries and networks, download the GeoIP databases: `uv run abilian-analytics geoip update`.

## Next

- [Deploy it](deploy.md) for your own sites.
- Read the [guide](../guide/projects.md), starting with projects and hostnames.
