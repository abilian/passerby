# Changelog

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.11] - 2026-12-17

### Added

- **A chart of all the projects' visits**, on the overview, under their totals, against the period compared: of all your projects, of a label's, or of an organization's.
- **An Organization menu** on the overview, for those who belong to several, showing one organization's projects alone.
- **Page views** on the overview, as a column to sort by.
- **The overview as CSV**: a line per project, and per site of those with several.
- **Compare with**, on the overview as on a report: the period before, a year earlier, or no comparison.
- **Conversions** on the overview, for projects with goals: the visits that reached one, and their share of the visits.
- **Top pages, referrers and countries** of the projects listed on the overview, taken together: of all your projects, of a label's or of an organization's.
- **The usual range** behind the overview's chart: the fewest and the most visits at the same hour or day in the 4 weeks before, so a dip or a spike shows at a glance.
- **Uptime** on the overview, for projects with watched sites: whether they are up, with their share of checks answered over 30 days.

### Changed

- **The overview's small charts follow the period**, per hour, day or month, with the period compared dashed beneath: they showed the last 30 days, whatever the period.
- **A project's sites, on the overview**, show their bounce rate, visit duration and chart, as the project does.
- **A project without a visit in the period** shows the date of the last one, on the overview, in place of the change.
- **The overview's alerts are the bell's**, over the last 7 days, whatever the period shown.

### Fixed

- **Comparing with a year earlier** across a change of time: a period from midnight is compared with one from midnight too, not from an hour before or after.

## [0.10.0] - 2026-12-06

**Upgrading**: back up first. `passerby db upgrade` adds the projects' ignored paths and the incidents' reminders, and moves the API tokens into NeoZen's tables, where they keep working; Hop3 runs it on release. NeoZen's own migrations drop the organizations' plans and the team scopes, which Passerby never used, and can't be undone: going back to 0.9.0 means restoring the backup.

### Added

- **Last month, this year and last year**, in the period menu, in your timezone.
- **Ignored paths**: a project's privacy settings take paths, with `*`, whose page views and events aren't recorded at all: `/admin/*`, `/preview/*`.
- **Addresses with something personal** (`/orders/8812`) can be changed in the browser before they are sent, or not sent at all: `data-before-send` on the script tag names a function of the page that does it.
- **From AI assistants**, under the referrers: the visits that followed a link from ChatGPT, Perplexity, Claude, Gemini, Copilot, Le Chat and the like, as one referrer.
- **Plausible's export** imports as it is, the zip file: the page views per page and day.
- **Forms sent** are counted without markup, as "Form submission" events, with the form's id, name or path: never what was typed. `data-forms="off"` on the script tag turns them off.
- **Daily email reports**, for the day before, besides the weekly and monthly ones: on the account page, and for addresses without an account.
- **Events from a server**: `POST /api/v1/projects/{id}/events`, with a token that writes, records a page view or an event for a visitor, given their address, browser and languages, counted and filtered as the snippet's hits.
- **Monitor a site without the snippet**: on a project's Monitoring settings, an address on one of its hostnames adds the site and checks it.
- **A site still down** is told again after 24 hours and after 48 hours, as a `still-down` event to webhooks.
- **The incidents of the last 90 days**, with why each happened, on a project's Monitoring settings.
- **From Google Analytics**: the import guide says how to bring GA4's page views per page and day in as a CSV file; days written `20240501` import as they are.
- **Send a test**, on a project's Alerts settings: a test alert to the webhook, and by email to you, saying whether each got it.

### Changed

- **A site may be monitored at its `www.` address**, or without it: both are the same site.
- **CSV files open in Excel** with their accents: the downloads start with a byte order mark. CSV files saved by Excel import too.
- **NeoZen 0.16** or later.
- **API tokens are NeoZen's**, as the accounts are: issuing and revoking one goes in the audit log. A new token starts with `pby_`, so that it can be told from others; those issued before keep working.

### Security

- **A session ends with the password it was opened for.** A sign-in that checked the old password while it was being changed, or reset by an administrator, kept its session. The sessions opened before the upgrade aren't checked.

## [0.9.0] - 2026-12-03

**Upgrading**: `passerby db upgrade` lets two projects each have a site of the same hostname, and adds what the new features keep: each existing webhook gets its signing secret, which a receiver may ignore. Hop3 runs it on release. Going back to 0.8.1 fails while a hostname has sites in two projects. The [operations guide](https://analytics.lab.abilian.com/operations/day-to-day/#to-090) gives the steps.

**Abilian Analytics is now Passerby.** The command `abilian-analytics`, the package on PyPI and the Python package `app` are now all named `passerby`. The commands that start the app change too, as the layout moved into the package: `passerby db upgrade` replaces `alembic upgrade head` and `myxo migrate layout.toml`, and `passerby serve` replaces `myxo serve layout.toml`. The repository's `hop3.toml` uses them; a service of your own needs them too.

Three things may stop working. A site watched on an address of the server's network fails the checks, and shows as down. A webhook on such an address fails; the project's settings say why. An app run by uvicorn alone, without the background jobs, no longer deletes expired data: `passerby serve` runs both.

### Added

- **A password on a share link**: whoever opens the link gives it once. Their browser then keeps the link open for a month, until the password changes. The tables as CSV ask for it too.
- **Email reports to addresses without an account**: a client gets the project's week or month by email, as a share link shows it, with a link that stops it. On the **Sharing** page of the project's settings, on an instance that sends mail and sets `PUBLIC_URL`.
- **Public pages**: a status page of the monitored sites, with their uptime over 24 hours to 90 days and their incidents, and images for any page: an uptime badge, a visit counter and a card of the last 30 days. Off until a project's owner turns them on, on the **Sharing** page.
- **Domain names' expiry**: asked of their registries once a day, through RDAP, for the monitored sites. A name that expires within 30 days shows on the bell. The server then requests `data.iana.org` and the registries' RDAP servers, with the domain names alone.
- **A spike of traffic** shows on the bell, and goes to the project's alerts: 50 visits or more in the last 24 hours, three times a day of the week before or more.
- **Signed webhooks**: each post is signed, after Standard Webhooks, with a secret the alerts' settings show, so that a receiver you wrote can check that a post comes from your instance. Discord and Pushover now get alerts in the form they read; any other address gets the alert's parts besides its text: what happened, the project and the link.
- **Importing a CSV file** of page views or daily figures, from any tool: on a project's settings page, or with `passerby import csv`.
- **API tokens that write**: they add notes to the charts, from a deploy script say, and import CSV files. Other tokens only read.
- **An MCP server** at `/mcp`, for AI assistants to read the reports with an API token.
- **`passerby serve`** runs the app's process, the web app and the background jobs, from an installed package, without a checkout or a layout file. `--host` and `--port` say where it listens.
- **The deploy guide** installs the app from PyPI with uv, and gives a systemd unit and an nginx configuration. The README runs the demo without a checkout.

### Changed

- **The name and the logo**: Passerby, by Abilian. Its mark draws a chart's rising bars and a passer-by, in Abilian's colours.
- **Installing needs no C compiler or PostgreSQL headers**: the app no longer requires psycopg2, which PyPI has as source only. It connects through asyncpg, as it did.
- **The tracker is minified**: 2.5 KB compressed, half the size. The readable source stays at `/static/t.js`. Running the app from a checkout needs Node 18 or later, to build it (`make tracker`); Hop3 does it on deploy, with the host's Node. An installed package has it built already.
- **`passerby db upgrade`** creates Myxo's tables too, where the jobs' schedules record their runs.

### Fixed

- **A hostname moved to another project** took the site along, and the first project's visits then broke the overview and the bell. Each project now has a site for the hostname; the first keeps the history.
- **A hostname pattern can't overlap another organization's**: the most specific pattern takes the hits, so a project could claim a subdomain of another organization's site and receive the visits.
- **Importing a dump again** deleted that tool's history in all organizations. It now deletes it in the projects the dump fills. A Matomo dump the importer can't read, or an Umami event without a session, now stops the import instead of importing nothing.
- **Alerts and email reports went out again at each run** when one of them failed, since the failure undid the record of those already sent. A project name with a line break was such a failure.
- **On PostgreSQL, hits failed for a while each day**: the first hit of the day ran the purge, and those arriving meanwhile waited on it. The purge is now a daily background job. A visitor's hits are also recorded one after the other, so two at once don't make two visits.
- **A heartbeat from a tab hidden for long** started a new visit, with no page viewed. The tracker marks its heartbeats: the app drops a late one.
- **The webhooks, the site checks and the certificate reads** request public addresses only, as the favicon fetcher did: no loopback, private network or cloud metadata service. A watched address that the checks couldn't read stopped all the checks.
- **A site no longer watched while it was down** stayed down on the bell for good, and on the report's chart. The incident now ends at the next round of checks. A site watched again no longer opens one on a single failure, dated from before the pause. A certificate's warning no longer vanishes, then comes back as a new alert, when a check fails to read the certificate.
- **Deleting a project with a monitored site** could fail on PostgreSQL when the checks ran meanwhile, and that round of checks then failed for every site. Each now waits for the other.
- **An email report dropped as it went out** held back the others until the next turn, 15 minutes later.
- **Consent-exempt projects** showed counts of fewer than 10 visits that the report holds back: a filtered table's total, a page's flow, a site's visits on the overview, and who is online.
- **Rate limits could be dodged** by a client reaching the app without a proxy, by sending its own `X-Forwarded-For`. The app now reads that header from private and loopback addresses only. Invitations are limited per account.
- **Shortening a project's retention** deletes the older visits at the next purge, as deleting the project would: owners alone can now do it. Editors can still keep visits longer.
- **A page prefix** in a filter, a goal or a funnel now matches case on SQLite too, as on PostgreSQL.
- **An IPv6 referrer** lost all but the first group of the address.
- **A site that doesn't answer**, or is too slow, no longer loses the project's icon.
- **Figures just under a million** read 1.0M: 999,600 used to read 1000k.
- **The command line**: `user create` checks the email before asking for a password; `token issue` refuses less than a day; an unknown email points to `user list`.
- **A missing `SECRET_KEY`** is reported as missing, no longer as a placeholder that contains "change-me".

## [0.8.1] - 2026-11-26

### Added

- **A demo**: with `DEMO=true`, an instance makes three projects of made-up sites, with 90 days of history and a share link, then adds visits every minute. At each start, it prints a link that signs in without a password. `demo/` deploys one with the released app, on Hop3 or with Docker Compose, or runs one from a checkout. `abilian-analytics demo seed` adds the same projects to an instance.
- **`abilian-analytics db upgrade`** brings the schema up to date, as `alembic upgrade head` does in a checkout: the migrations are now inside the package, so an app installed from PyPI can migrate its database.
- **No consent banner**: a page of the guide explains, in plain words, why the app needs none, with the fine print.

### Fixed

- **A project with a monitored site loads fast again.** Once the site had a few weeks of checks, its report took seconds to find the latest one, about 9 seconds after 30 days on SQLite. The checks are now indexed by site and time (a migration).
- **The alerts find a project's last visit through an index**, instead of reading all its visits: tens of milliseconds less on each report and on the bell's page.

## [0.8.0] - 2026-11-26

**Upgrading**: needs NeoZen 0.13. `alembic upgrade head` gives each account an organization, which owns the account's projects, and turns viewers into roles: everyone reads and changes what they did before. Hop3 runs it on release. Back up first: going back to 0.7.0 means restoring the backup ([operations guide](https://analytics.lab.abilian.com/operations/day-to-day/#to-080)).

### Added

- **Members**: several people work on the same projects. Owners invite them by email, as viewers, who read the reports, or editors, who set the projects up too. The [guide](https://analytics.lab.abilian.com/guide/members/) says what each role does.
- **The overview** groups projects by organization, for someone who belongs to several.

### Changed

- **Projects belong to an organization** in place of one account. Each account starts with one, which the pages leave unnamed while it is the only one.
- **Alerts** go to a project's owners and editors. **Share links** show days in the time zone of the organization's first owner.
- **Administrators** hold a role of the app's (`administrator`), in place of NeoZen's `superuser`, which would open every project.

## [0.7.0] - 2026-11-24

**Upgrading**: `alembic upgrade head` adds a table for labels; Hop3 runs it on release.

### Added

- **Sign-in through an identity provider** (OpenID Connect), beside passwords, for instances that name one (`OIDC_ISSUER`). Verified addresses under the allowed domains open their account, or a new one; administrators link theirs from their account page. The [guide](https://analytics.lab.abilian.com/operations/identity-provider/) says how to set it up.
- **Labels** sort projects into sets, such as one's own sites and one's clients'. They are set in a project's General settings. The menu opens an overview of each, with the totals of its projects alone, and the quick finder finds projects by them. Viewers and share links don't see them.

### Changed

- **The daily purge** deletes expired sessions too.
- **The overview** with **Starred** or a label computes the figures of the projects it shows only, and **All time** starts at their first visit.

## [0.6.1] - 2026-11-23

**Upgrading**: `alembic upgrade head` adds an index on the excluded visits; Hop3 runs it on release.

### Fixed

- **CSV files** open safely in a spreadsheet: a text that starts as a formula would (`=`, `+`, `-`, `@`) is written after a quote. Paths, referrers and campaign terms come from whoever sends hits.
- **Signing out** deletes the session cookie with the attributes it was set with, so that the browser drops it.
- **The menu highlights Live** on a project's live page, as it does the project's other pages.

### Changed

- **The instance health page is faster**: finding the last hit and the oldest excluded visit no longer reads every event and every visit. The daily purge finds the expired excluded visits through the same new index.

## [0.6.0] - 2026-11-19

**Upgrading**: everyone signs in again once, as sessions move to the database. Passwords set before 2026-09-14 and not used since can't sign in: count them before upgrading (below), and an administrator resets them. `alembic upgrade head` runs the new migrations, as before.

### Added

- **CSV** of any table in full, and of a page's flow: all the rows, over the report's period, filters and search, for the owner, viewers and share links alike.
- **The API** gives a table of the report in full (`/tables/{table}`) and a page's flow (`/flow`). Its stats take `compare`.
- **Embeds**: a share link's report in a frame on the sites the link names (**Allow embedding on**), without the page's header and footer (`?embed`).

### Fixed

- **The API's stats** failed for a project with goals or funnels.

### Changed

- **Accounts, passwords and sessions are [NeoZen](https://neozen.lab.abilian.com/)'s**, Abilian's library for sign-in and permissions. Everyone signs in again once, after the upgrade. Sessions are kept in the database: signing out, a password change, a reset or a deactivation ends them for good, where a copied cookie used to last until it expired.
- **Staff and administrators are NeoZen roles** (`staff`, and NeoZen's built-in `superuser`), in place of two flags on the account. The upgrade converts the flags; nothing changes on the pages.
- **`alembic upgrade head` migrates NeoZen's tables too**, before the app's, so deploying runs the same command as before.
- **Passwords set before 2026-09-14 and never used since** (an older hashing scheme) no longer sign in: an administrator resets them. Count them before upgrading: `SELECT count(*) FROM "user" WHERE password_hash NOT LIKE '$argon2%';`
- **A deactivated account** is told "Invalid email or password", as a wrong password is, so the page doesn't tell that the account exists.
- **A report's header is lighter**: the project's other pages (live, visits, excluded traffic, settings) are in the menu only, no longer repeated beside the period; the comparison's button says "vs. previous", "vs. last year" or "No comparison".
- **The menu lists at most 6 projects**: past that, the starred ones only (the 6 latest starred), and **More projects** opens a panel of the others, with a filter; the overview lists them all. **New project** is on the overview only.
- **The search box is a quick finder**: projects and the menu's pages show under it as you type, by name or hostname; arrows choose and Enter opens. ⌘K (Ctrl K) reaches it from anywhere, as / did.
- **Archived projects** are on the overview, under **Archived**, no longer in the menu. The page that listed the projects is gone: `/projects/` leads to the overview, as deleting a project does.
- **The folded menu opens smoothly**: its entries stay in place and their labels fade in as it widens; they used to drop down, wrap and spill over.
- **`/health`** checks the database: it fails when the database doesn't answer, and answers `Migrations to apply` (a 503) when the schema is behind the code, so that a deploy whose migrations didn't run fails its health check.

## [0.5.1] - 2026-11-17

### Added

- **More tables** in the report, each a filter: browser and system versions (major versions, as second tabs of the browsers' and systems' tables), screen sizes and languages; and, when there are campaigns, the visits by `utm_medium`, `utm_term` and `utm_content`. The API's stats take the new filters: `browser_version`, `os_version`, `screen` and `language`.
- **Page flows**: for a page, the pages viewed just before it and just after, the sites visitors arrived from, and how many visits ended there. From the report filtered by the page, or the pages' tables in full; shared reports have it too.
- **Funnels**, in a project's Tracking settings: 2 to 6 steps, each a page, a prefix or an event. For each step, the report counts the visits that took it after the steps before, with the share kept.
- **Segments**: filters saved under a name by a project's owner, from the report's Add filter menu, which then offers them to all who read the report, viewers and share links included.
- **Live**: a project's last 30 minutes, refreshed every 15 seconds: online now, visits, page views, top pages, referrers and countries, and for the owner, the latest visits.

### Fixed

- **Reports over short ranges** failed on Python 3.12 when a top page had a single measured view: the engagement figures asked Python's `quantiles` for one value, which it refuses before 3.13. The weekly and monthly email reports failed the same way. `make test-oldest` runs the tests on Python 3.12.

## [0.5.0] - 2026-11-17

### Added

- **The tracker measures more**, for the reports of 0.5: the Core Web Vitals (LCP, INP, CLS) and how far each page is scrolled, sent with the heartbeats and once more when the page is hidden; the screen's width as a class (phone, tablet, laptop, desktop) and the browser's language. Visits keep the browser's and system's major versions. A page marked `data-404`, or that calls `abilianAnalytics.notFound()`, counts as not found. The privacy notice says so.
- **Engagement and speed**, a card of the report: for the top pages, the median time on the page and scroll depth, and the 75th percentile of LCP, INP, CLS and the load time, coloured by Google's thresholds. The table in full lists every page.
- **Compare with**, next to a report's range: the period before, as until now; the same period a year earlier, weekdays matching; or nothing. The figures, the chart's dashed line, the goals and the tables in full follow the choice, which holds from one project to the next.
- **Not found**, a card of the report: the addresses that a site marks as not found, with the links that led there: the page before, for the site's own, or the referrer. One viewed 10 times in a week shows on the bell and in the alerts.

### Changed

- **One process** runs the web app and the background jobs, on [Myxo](https://myxo.lab.abilian.com): `myxo serve layout.toml`. The jobs keep their schedules in the app's database, so each runs once per period. The `worker` process is gone, with the `worker` and `geoip keep-updated` commands. Before each start, `myxo migrate layout.toml` creates Myxo's tables (on Hop3, `hop3.toml` runs it); `make run` starts both, restarted when a file changes.
- **The range** chosen holds from one project to the next, and on the overview, until another is chosen.
- **A report's controls** sit on a row under the title, whatever the project's name: the range on the left, the links to Visits, Excluded traffic and Settings on the right.
- **Excluded traffic** is the new name of the Filtering page, which lists what the rules left out; the report's filters keep their name. "Add filter" now has a plus.
- **The menu** lists starred projects first.
- **One-line forms** (a goal, a person, a share link, a site to monitor) keep their fields on one line, as tall as their buttons.
- **The theme toggle** shows a moon in light mode, a sun in dark.
- **Monitoring** is a page of its own in a project's settings: each site with the address checked, whether it is up, the answers over 30 days, response time and certificate, and **Start monitoring** or **Stop monitoring**. It says where incidents are sent, and when they are not. It was the Uptime card of the Alerts page.
- **The log** has one format, Myxo's, and one line per event: a site down or back up, an alert or a report sent, a GeoIP download, a failure. Successful outgoing requests are left out, as are Alembic's start-up lines. Incoming requests are logged in development only: method, path, status and time, without address or query string.
- **Instance health** and the Monitoring page say when monitored sites go unchecked: the background jobs have stopped, or the app was started without them.

## [0.4.1] - 2026-11-17

### Added

- **Email**: weekly or monthly **email reports**, chosen per project on the account page; and alerts by email, from a project's settings. Through the SMTP server `SMTP_HOST` names, such as Hop3's email addon; without it, nothing is offered.
- **Liveness checks**, optional, per site: the worker requests the site every 5 minutes. Two failures in a row open an incident, shown on the bell and the report, posted to the webhook, and marked on the chart; an **Uptime** card gives each watched site's availability over 30 days, response time and certificate expiry. A certificate expiring within 14 days shows on the bell.
- **Alerts by webhook**: a project's settings take a Slack or Mattermost incoming webhook, or any address taking JSON. The worker posts each problem the bell shows once, when it appears, with a link to the report when `PUBLIC_URL` is set.
- **`abilian-analytics worker`** runs the background jobs, each at a set interval; a failing job is retried at the next turn without stopping the others. On Hop3, the `geoip` worker becomes `worker`.
- **Notes on the chart**: a dated text, added from a project's report, marked on the chart with a dashed line. Share links and viewers see them.

### Changed

- **A project's settings** are five pages, each saved separately: General, Tracking, Privacy, Alerts and Sharing. Checking that a site answers moved from the Sites card to the Alerts page. A new project's page asks for the name, hostnames and privacy settings only. Each form ends with Cancel and Save buttons. Snippets, links, tokens and the privacy notice show as code with a Copy button, no longer as read-only fields.
- **The menu** lists the current project's pages under the project's name: Report, Visits, Filtering and Settings.

## [0.4.0] - 2026-11-16

### Added

- **`user list`**, on the command line: every account, with the username, role, whether it is active, and when it was created.
- **Opting out:** `<div data-aa-optout></div>` on a site's privacy page shows a checkbox; a visitor who unticks it is no longer counted in this browser. The objection is the only thing the snippet stores, in the site's local storage. A site's consent interface can call `abilianAnalytics.optOut()`, `optIn()` and `isOptedOut()`. The project's settings show the element to paste, and show on which page of each site the switch was last seen.
- **Consent-exempt mode**, a project setting, on for new projects: it collects and shows only what the CNIL's exemption from consent allows. No campaign parameters, referrers reduced to their site, no visit log, and no figure about 1 to 9 visits (table rows, goals, comparisons, filtered reports). A guide, **Without a consent banner**, goes through the CNIL's criteria one by one. A card of the same name in each project's settings checks those the settings decide: the mode, the opt-out switch seen on each site, retention within 25 months, Do Not Track respected. Instance health counts the projects that meet them.
- **A privacy notice** in each project's settings, in English and French, to paste into the sites' privacy page: what is measured, how long visits are kept and how to object, filled from the project's settings, with the opt-out switch.
- **Import** of Matomo's history from a `mysqldump` file, after Umami's: on each site, it stops where Umami's history, or our tracker's, starts. Imported visits are judged on their browser's name too: the headless browsers Matomo counted are left out.
- **All time**, next to "90 days": from the day of the first visit, imported ones included.
- **A map of countries** above the countries table, each shaded by its visits; click one to filter the report. Drawn from Natural Earth's public-domain data and served by the app: no third-party tiles or scripts.
- **Archiving a site**, from the new **Sites** card of a project's settings: its hits are no longer recorded, its history stays in the reports; **Restore** records them again.
- **Goals**, in a project's settings: a page, every page under a prefix (`/docs/*`), or an event. The report lists the visits that reached each, the conversion rate and their change from the period before; click one to filter the report by it. The page filter takes prefixes too.
- **Outbound links and downloads**, counted by the snippet without markup: clicks on links to other sites, and on links to files (PDF, archives, office documents, media), as "Outbound link" and "File download" events with the link's address, less its query string. `data-outbound="off"` on the script tag turns them off.
- **Exit pages**, next to pages and entry pages: the page each visit ended on. Visits now keep their entry and exit pages, which an upgrade fills in for the visits already stored; entry pages and campaigns get cheaper to count.
- **Tables in full:** each table of a report links to a page with every row over the same period and filters, a hundred at a time, with their share and their change from the period before. Pages, entry and exit pages, referrers and campaigns can be searched. Shared reports have them too.
- **Documentation** as a site, built with Zensical from `docs/` and deployed on Hop3 at analytics.lab.abilian.com: getting started, a guide, operations and a reference.
- **Pagebar** in production, for administrators only: each page's time and SQL queries, with the slowest, in a corner.

### Changed

- **Needs attention** moved from the overview to a page of its own, behind a bell in the top bar that counts the alerts, judged over the last 7 days. On the overview, a project with alerts shows an icon, which names them in a tip; a project's report shows its own alerts above its figures.
- Switching between "Pages" and "Entry pages", or "Referrers" and "Campaigns", no longer reloads the page. The address still names the tab, so a reload or a filter keeps it.
- **Custom periods** cover up to 50 years, not two, so an imported history can be seen whole; beyond two years the chart counts per month. A period that was too long fell back to the last 30 days without saying so.

### Fixed

- `user set-password` takes `--generate`, as `user create` does: run remotely, with no terminal to type the password in, it failed with "Empty password".
- A hit, a form or a favicon with an address that isn't one, such as `http://[x`, made the request fail; it now counts as invalid.
- The custom dates and "Add filter" menus had their fields against the menu's edges.
- Custom dates the wrong way round, before 1990 or over 50 years now say why they were refused, in the open menu, instead of showing the last 30 days without a word.

## [0.1.0] - 2026-11-13

This first release runs in production on our own sites, next to Umami.

### Added

- **Projects** that claim hostnames by pattern (`example.com`, `*.example.com`), with sites created as their hits arrive; a list of the hostnames no project claims, attached in one click; archiving; favicons fetched and served from our domain, or uploaded; search.
- **Collection:** one snippet for every site (`/t.js`), single-page apps included, and a pixel for pages without JavaScript; custom events (`data-event`, `track()`) with a few short properties. Nothing stored in the browser, nor any IP address (a daily-salted visitor hash); Do Not Track and Global Privacy Control respected; of a page's address, only the path and the standard UTM parameters are kept.
- **Filtering:** each visit left out gets its reason: declared bots and AI crawlers, headless browsers, hosting networks, blocked countries, referrer spam. The lists ship with the app; projects and administrators add to them, from the settings or in one click on the filtering page; the rules can be re-applied to past visits. Forged hits are refused.
- **Reports** per project, in the viewer's time zone: visits, page views, bounce, duration and pages per visit against the period before; hourly or daily charts; pages, entry pages, referrers, campaigns, countries, devices, browsers and systems; filters on any of them; events and their properties; a visit log with CSV export.
- **Overview** of every project, sorted by any column, starred projects first, with what needs a look (silence, traffic down, visits left out rising, unclaimed hostnames), dismissed for a week.
- **Sharing:** read-only links to a project's report; read access for other accounts.
- **Administration:** users, instance-wide filtering rules, instance health (collection, GeoIP freshness, housekeeping, schema).
- **API** under `/api/v1`, with bearer tokens.
- **Import** of Umami's history from a `pg_dump` file, without counting twice what our tracker recorded.
- **Command line:** `abilian-analytics` for users, tokens, imports, rules, icons, GeoIP and purges.
- **Deployment** on Hop3 (`hop3.toml`), with a runbook in `docs/user-guide/runbook.md`.

### Upgrading an instance deployed before this release

- Migrations run before the app starts. One lowercases stored emails, and stops, naming them, if two accounts differ only by case: merge or rename one, then deploy again. Another strips stored page addresses down to their UTM parameters and referrers down to their path: what it removes can't be restored.
- API scripts must use `/api/v1`.
