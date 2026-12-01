# Command line

The `abilian-analytics` command administers an instance. It reads the same [configuration](configuration.md) as the app: run it where the app runs. On Hop3, quote the whole command: `hop3 run --app abilian-analytics 'abilian-analytics …'`.

```
abilian-analytics serve [--host HOST] [--port PORT]
abilian-analytics db upgrade
abilian-analytics user create EMAIL [--username NAME] [--superuser] [--generate]
abilian-analytics user list
abilian-analytics user set-password EMAIL [--generate]
abilian-analytics token issue EMAIL [--days N]
abilian-analytics purge
abilian-analytics rules reapply [--project PROJECT] [--since YYYY-MM-DD]
abilian-analytics icons fetch [--project PROJECT]
abilian-analytics import umami|matomo DUMP --owner EMAIL [--dry-run]
abilian-analytics geoip update [--max-age DAYS]
abilian-analytics demo seed [--owner EMAIL] [--days N]
```

`abilian-analytics --help`, and `--help` after any command, say the same.

## Running the app

`serve`
:   Runs the app's one process until stopped: the web app, on `HOST` and `PORT` (127.0.0.1 and 5000 by default, or `--host` and `--port`), and the background jobs. It runs on [Myxo](https://myxo.lab.abilian.com), with the layout in the package.

`db upgrade`
:   Brings the database's schema up to date: NeoZen's tables, the app's, then Myxo's, where the jobs' schedules record their runs. Run it before each start. After an upgrade, the other commands refuse the schema until it has run.

## Users and tokens

`user create`
:   Creates an account. `--username` defaults to the email's local part; `--superuser` makes it an administrator.

`user list`
:   Lists the accounts, by email: username, role (user, staff or superuser), whether it is active, and when it was created.

`user set-password`
:   Sets an account's password.

`token issue`
:   Issues an [API](api.md) token for an account, valid `--days` days (365 by default), and prints it, once.

Passwords are read from a prompt, or from standard input when it isn't a terminal. With `--generate`, a password is made up and printed once: use it where there is neither, as in a command run on the server through `hop3`.

## Data

`purge`
:   Deletes the data past its [retention period](../guide/privacy.md#how-long-data-is-kept). The server also does it once a day.

`rules reapply`
:   Classifies the stored visits again, with today's [filtering rules](../guide/filtering.md#re-applying-the-rules): every project's whole history, or one project's (by name or id), since a date.

`icons fetch`
:   Fetches the projects' favicons. Icons uploaded by hand stay.

`import umami`
`import matomo`
:   Import a tool's history from a dump of its database: see [importing](../guide/importing.md). `--owner` is whose organization gets the projects created for the tool's websites; `--dry-run` reports what would be imported, and changes nothing.

## GeoIP

`geoip update`
:   Downloads DB-IP's country and network databases into `GEOIP_DIR`; with `--max-age`, only those missing or older than that many days. The app reloads them.

The app's background jobs keep them current on their own: there is no command to run for that. They run in the app's process (`serve`), each on its schedule: GeoIP updates daily, alerts and monitoring checks every 5 minutes, email reports every 15 minutes.

## A demo

`demo seed`
:   Creates three projects of made-up sites in the owner's organization, with 90 days of made-up visits (`--days`), which takes a few minutes. Without `--owner`, they go to `demo@example.com`, an account made without a password. The first project gets a share link, `/share/northwind-coffee/`, and with `PUBLIC_URL` set, a monitored site, which the checks reach on the instance's own `/health`. The projects sit beside the real ones: use it on an instance meant for trying things.

A demo instance needs no command: with `DEMO=true`, the background jobs make the same projects on their first run, then add visits every minute. The repository's `demo/` directory runs one ([its README](https://github.com/abilian/abilian-analytics/tree/main/demo)).
