# Deploy

Passerby needs a PostgreSQL database, a `SECRET_KEY`, and a reverse proxy that terminates HTTPS. One process serves the web app and runs the background jobs: GeoIP updates, alerts, monitoring checks, email reports. Every setting is an environment variable: see [configuration](../reference/configuration.md).

## On Hop3

The repository has a `hop3.toml` that declares everything:

- the app's one process, `passerby serve`: the web app, and the background jobs on their schedules (GeoIP updates, with the databases in a volume kept across deploys; alerts; monitoring checks; email reports);
- a PostgreSQL addon, which sets the `DATABASE_URL` the app requires;
- a generated `SECRET_KEY`;
- the database migrations, `passerby db upgrade`, run before each start;
- a health check on `/health`, which fails when the database doesn't answer or misses migrations.

Before the first deployment, put your hostname in `hop3.toml`, under `[domains]` and in `PUBLIC_URL`. Then deploy from the repository with `make deploy` (that is, `hop3 deploy`). The [runbook](../operations/first-deployment.md) goes from an empty server to production, the import of Umami's and Matomo's history included.

## Elsewhere

Any Linux server with PostgreSQL 14 or newer and a reverse proxy will do. Nothing is compiled: [uv](https://docs.astral.sh/uv/) installs the app from PyPI, with a Python recent enough for it (3.12.4 or newer).

1. Create a PostgreSQL database. Create a system user for the app too, say `analytics`, with `/var/lib/analytics` for home.
2. As that user, install the app: `uv tool install passerby`. It puts the `passerby` command in `~/.local/bin`.
3. Write the settings in `/etc/passerby.env`, readable by root and that user only. `python3 -c 'import secrets; print(secrets.token_urlsafe(32))'` makes a secret key.
   ```
   DATABASE_URL=postgresql://analytics:PASSWORD@localhost/analytics
   SECRET_KEY=…
   PUBLIC_URL=https://analytics.example.com
   GEOIP_DIR=/var/lib/analytics/geoip
   ```
4. As that user, with those settings, create the schema and your account. The last command prints a password: change it on your account page.
   ```
   set -a; . /etc/passerby.env; set +a
   passerby db upgrade
   passerby user create you@example.com --superuser --generate
   ```
5. Run the app as a service, in `/etc/systemd/system/passerby.service`, then start it with `systemctl enable --now passerby`. It brings the schema up to date before each start, listens on 127.0.0.1:5000, and runs the background jobs: the GeoIP databases download at the first start.
   ```ini
   [Unit]
   Description=Passerby
   After=network-online.target postgresql.service
   Wants=network-online.target

   [Service]
   User=analytics
   WorkingDirectory=/var/lib/analytics
   EnvironmentFile=/etc/passerby.env
   ExecStartPre=/var/lib/analytics/.local/bin/passerby db upgrade
   ExecStart=/var/lib/analytics/.local/bin/passerby serve
   Restart=on-failure

   [Install]
   WantedBy=multi-user.target
   ```
6. Put the reverse proxy in front, with HTTPS. With nginx:
   ```nginx
   server {
       listen 443 ssl;
       server_name analytics.example.com;
       # ssl_certificate and ssl_certificate_key: your certificate's files

       location / {
           proxy_pass http://127.0.0.1:5000;
           proxy_set_header Host $host;
           proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
       }
   }
   ```

The process runs on [Myxo](https://myxo.lab.abilian.com), which keeps the schedules in the app's database: each job runs once per period, wherever the process restarts. A job that fails is logged, with its traceback, and runs again at its next period; the other jobs go on.

!!! warning "The client's address"

    The reverse proxy must append the client's address to `X-Forwarded-For` (nginx: `proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;`). The app trusts only the right-most entry of that header, the one your proxy adds, and only from a private or loopback address, as your proxy's is. With a second proxy in front, such as a CDN, the addresses it records would be the CDN's.

## GeoIP databases

Countries and networks come from [DB-IP](https://db-ip.com)'s free "Lite" databases (country and ASN), published monthly under the Creative Commons Attribution 4.0 licence. The app's pages credit DB-IP in their footer, as the licence asks.

- `passerby geoip update` downloads both into `GEOIP_DIR`; with `--max-age 7`, only those missing or more than a week old. A download is checked before it replaces a database, so a failed one leaves the old one in place.
- The app's background jobs do the same daily, the first time at the first start, and download a database again once it is a week old.
- The app reopens a database when its file changes: no restart is needed.

Without them, visits have no country or network, so blocked countries and hosting networks aren't filtered. **Administration → Instance health** says how old they are.

## What the server requests

The app sends nothing about visitors anywhere. The server itself makes these requests, which a firewall that limits its traffic must allow:

- `download.db-ip.com`, daily, for the GeoIP databases;
- the monitored sites, every 5 minutes, and their favicons, once;
- `data.iana.org` and the RDAP servers of the monitored sites' registries, daily, with the domain names alone;
- the projects' webhooks and the SMTP server, for alerts and email reports.

The checks, the favicons and the webhooks reach public addresses only: never the server's own network.

## Backups

Everything is in the database. Back it up daily, for instance with `pg_dump --format=custom`, and try a restore once.

## Upgrading

Read the [changelog](../reference/changelog.md) first: it says when an upgrade asks for more. Then, as the app's user, `uv tool upgrade passerby`, and `systemctl restart passerby`: the service brings the schema up to date before it starts. On Hop3, `make deploy` does both.
