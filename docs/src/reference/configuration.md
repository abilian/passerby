# Configuration

Everything is set through environment variables, or a `.env` file in development. `DATABASE_URL`, `HOST` and `PORT` must be in the environment itself: Myxo's layout reads them there, to start the app's process.

| Variable | Default | Meaning |
|---|---|---|
| `DATABASE_URL` | (required) | Database URL: `postgresql://user:password@host/db` in production. The app refuses to start without it. The Makefile's `run`, `db-upgrade` and `seed-db` targets set `sqlite:///data/db.sqlite3` when it isn't set. |
| `HOST`, `PORT` | `127.0.0.1`, `5000` | Where `passerby serve` listens, unless given `--host` and `--port`. `hop3.toml` passes `0.0.0.0` and Hop3's port; `make run` listens on `0.0.0.0`. |
| `SECRET_KEY` | (required) | Signs and encrypts login cookies. At least 32 random characters; the app refuses to start without it unless `DEBUG` is on. |
| `DEBUG` | `false` | Development mode. Never in production: it also allows non-HTTPS cookies. |
| `PUBLIC_URL` | (none) | The app's address as its users reach it, such as `https://stats.example.com`. Alerts link to the report with it; without it, they have no link. Email reports to addresses without an account need it, for the link that stops them. An identity provider needs it. |
| `SMTP_HOST` | (none) | The SMTP server the app sends mail through: alerts and email reports. Without it, the app sends no mail and offers none. Hop3's email addon sets it. |
| `SMTP_PORT` | `25` | Its port. The app doesn't authenticate: point it at a local relay, which holds the provider's credentials. |
| `SMTP_FROM` | (none) | The sender's address, on a domain with SPF, DKIM and DMARC records. Hop3's email addon sets it. |
| `OIDC_ISSUER` | (none) | The identity provider people may sign in through ([how](../operations/identity-provider.md)): its OpenID Connect issuer, exactly as its discovery document names it. Without it, passwords alone sign in. With it, the app refuses to start without the next two and `PUBLIC_URL`. |
| `OIDC_CLIENT_ID`, `OIDC_CLIENT_SECRET` | (none) | What the provider knows the app as. |
| `OIDC_NAME` | `your organization` | The provider's name on the pages: "Sign in with …". |
| `OIDC_ALLOWED_DOMAINS` | (none) | The email domains whose verified addresses open an account, or create one, separated by commas. Subdomains don't count. Without any, the provider signs in linked accounts only. |
| `OIDC_TRUST_EMAIL` | `false` | Takes the provider's addresses as verified when it doesn't say. Only for a provider that verifies every address. |
| `DEMO` | `false` | A demo instance: on their first run, the background jobs make three projects of made-up sites with 90 days of history, then add made-up visits every minute. At each start, the app prints a link that signs in to the projects' owner without a password. |
| `GEOIP_DIR` | `data/geoip` | Where the country and network databases are kept (`country.mmdb`, `asn.mmdb`). |
| `VISIT_TIMEOUT_MINUTES` | `30` | A visit ends after this much inactivity. |
| `EXCLUDED_RETENTION_DAYS` | `30` | Visits left out of the reports (bots, datacenters…) are deleted after this many days. |
| `AUTH_SESSION_TIMEOUT` | `86400` | Login session lifetime, in seconds. |
| `AUTH_COOKIE_NAME` | `aa_session` | The login cookie's name. |

On Hop3, the PostgreSQL addon sets `DATABASE_URL` and `hop3.toml` generates `SECRET_KEY`: nothing needs to be set by hand.
