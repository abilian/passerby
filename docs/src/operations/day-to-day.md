# Day to day

Running the instance once it is in production. Commands run on the server as in the [first deployment](first-deployment.md#2-the-first-account): `hop3 run --app abilian-analytics '<command>'`.

## Upgrades

Deploy the new version; migrations run before the app starts. If one stops the start, `hop3 logs --app abilian-analytics` says why: for instance, the migration that lowercases emails stops when two accounts differ only by case, and names them; merge or rename one, then deploy again.

### To 0.10.0

Back up just before: NeoZen's migrations drop the organizations' plans and the team scopes, which Passerby never used, and can't be undone, so returning to 0.9.0 means restoring the backup.

The migrations add the projects' ignored paths and the incidents' reminders, and move each account's API token into NeoZen's tables: the tokens keep working, and scripts change nothing. A new token starts with `pby_`. Webhooks may get a new event, `still-down`, when a site is still down after 24 and 48 hours; a receiver that sorts events should expect it.

Then **Instance health** should find the schema current.

### To 0.9.0

The app is now named Passerby; on Hop3 the app keeps the name `abilian-analytics`. The repository's `hop3.toml` runs the new commands: `passerby db upgrade` before each start, then `passerby serve`. The build now needs Node 18 or later, to minify the tracker (`make tracker`); Hop3's hosts have it. An instance installed with uv swaps the package: `uv tool uninstall abilian-analytics`, `uv tool install passerby`, and the service runs the same two commands ([deploy guide](../get-started/deploy.md#elsewhere)).

The migrations add what the new features keep, and give each existing webhook a signing secret; a receiver that doesn't check signatures sees no change. Going back to 0.8.1 fails once a hostname has sites in two projects: back up first.

Then **Instance health** should find the schema current. The new daily job asks the registries when the monitored sites' domain names expire: a server that may only reach a few hosts needs to reach those too ([deploy guide](../get-started/deploy.md#what-the-server-requests)).

### To 0.8.0

Back up just before: the backup is the only way back. Once projects belong to organizations, NeoZen refuses to downgrade, so returning to 0.7.0 means restoring the backup and losing what changed since.

The migration gives each account an organization named after its username, which owns the account's projects, with the account as owner. Each viewer of a project gets a role on that project alone, and administrators get the app's `administrator` role in place of NeoZen's `superuser`. Everyone reads and changes what they did before. On PostgreSQL, NeoZen locks the roles table for a moment while it rebuilds a type; the app starts once the migration is done.

Then **Instance health** should find the schema current. Each account's overview lists the projects it had before.

## Backups

Everything is in PostgreSQL (the GeoIP volume can be downloaded again). Hop3 backs it up. Elsewhere, run `pg_dump --format=custom` daily from cron. Try a restore once.

## Health

**Administration → Instance health** after each upgrade, and when something looks off. It checks collection, GeoIP freshness, the monitoring of sites, the daily housekeeping (salts, retention) and the schema. Monitored sites not checked for 15 minutes mean the background jobs have stopped, and with them alerts and email reports: check `hop3 logs`.

## Mail

The app sends alerts and email reports through the SMTP server that `SMTP_HOST` names, without authentication. On Hop3, the `email` addon gives it a local relay; the server's operator first chooses where that relay sends (a provider such as Brevo or Scaleway TEM), then:

```
hop3 addon email create mail --from noreply@example.com
hop3 addon attach mail --app abilian-analytics --type email
```

The address must be on the relay's verified domain, which needs SPF, DKIM and DMARC records, or the large mailboxes will refuse the mail or file it as spam. The addon isn't declared in `hop3.toml`. A mail the relay refuses is reported in the app's log, `WARNING mail to … failed:` or `WARNING report to … failed:`; a report is tried again at the next turn, an alert at the next check.

## The log

The app logs what happens, one line per event: a site down (`WARNING`) or back up, an alert sent (`alert by webhook: …`), a report sent, a GeoIP database downloaded, a failure with its traceback. A start logs a few lines; after that, the log stays quiet while all goes well. It logs no requests: they would be the visitors' hits, which the app keeps no record of. Hop3's nginx logs them; how long it keeps them is the server's setting. In development (`DEBUG`), the app logs a line per request: method, path, status and time.

## GeoIP

The app keeps the databases up to date on its own, in a daily job. When **Instance health** shows them more than 45 days old, check `hop3 logs` for `jobs.geoip failed`: the server can't reach db-ip.com.

## Filtering lists

The lists of bots, hosting networks and spam referrers come with the application. After an upgrade that changes them, re-apply them to past visits: `hop3 run --app abilian-analytics 'passerby rules reapply'` (all projects, all history), or **Re-apply the rules** on a project's Excluded traffic page (for the period shown). The same goes after changing a project's blocked countries or networks, for the history before the change.

## A lost password

`passerby user set-password you@example.com --generate` sets a new one and prints it, once. Without `--generate`, it asks for the password, which needs a terminal that `hop3 run` doesn't provide. Administrators can also reset others' passwords under **Administration → Users**.

## Rate limits

One address can send up to 600 hits and 10 password attempts a minute. The password attempts are counted in the database; the hits, in the memory of the app's process (it runs one). The address is the one nginx appends to `X-Forwarded-For` (see [the first deployment](first-deployment.md#4-the-tracking-snippet)).
