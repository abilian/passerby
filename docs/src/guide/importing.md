# Importing history

You keep your history when moving from Umami, Matomo, [Plausible](#from-plausible), [Google Analytics](#from-google-analytics) or [any other tool](#from-any-tool-a-csv-file). Years of page views come into your projects, and where both tools tracked a site, each period is counted once.

The import reads a dump of the tool's database: Umami's PostgreSQL database as plain SQL, Matomo's MySQL or MariaDB database with `--hex-blob`. Either can be gzipped. Import Umami before Matomo.

```bash
pg_dump <umami_db> > umami.sql                          # on the Umami server
mysqldump --single-transaction --hex-blob <matomo_db> matomo_site \
  matomo_log_visit matomo_log_link_visit_action matomo_log_action \
  | gzip > matomo.sql.gz                                # on the Matomo server
passerby import umami umami.sql --owner you@example.com --dry-run
passerby import umami umami.sql --owner you@example.com
passerby import matomo matomo.sql.gz --owner you@example.com --dry-run
passerby import matomo matomo.sql.gz --owner you@example.com
```

Matomo's tables may be prefixed `piwik_` rather than `matomo_`: its `config/config.ini.php` says which (`tables_prefix`), with the database's name and credentials.

A dry run changes nothing: it reports the projects it would create and the visits and events it would import per hostname. It also lists what it would skip. Read it before the real import. On Hop3, the [runbook](../operations/first-deployment.md#5-umamis-and-matomos-history) gives the exact commands.

## What goes where

- Each of the tool's websites gets a project, named after it and claiming its domain, in the organization of the `--owner` account. To group several websites in one project, create it first with the right patterns (say `abilian.com` and `*.abilian.com`): websites whose domain a project already claims get no project of their own. A Matomo website without a main URL gets none either: create a project claiming its hostnames, then import again.
- Each page view goes to the project claiming its hostname, as live hits do. The report lists the hostnames no project claims (other domains, staging sites, `localhost`, scanners probing made-up subdomains); their page views are skipped. Add patterns and import again to include some of them.

## Each period counted once

On each site, an import stops at the first visit of a source that comes before it: our tracker, then Umami, then Matomo. A period that two tools tracked is counted once.

Importing again replaces what the previous import from that tool brought to the projects it fills. The rest stays as it is: the other tools' imports, and the same tool's imports into other projects, such as another organization's.

## What is kept

- The dumps keep neither IP addresses nor user agents. Imported visits are judged on the browser's name (Matomo counts headless Chrome, which is left out here), the country and the referrer, but not on the network.
- From Matomo, only page views are imported: downloads, outlinks, site searches and Matomo's events are left out. Matomo records one referrer per visit, which goes with the visit's first page.
- A visit's duration runs from its first page to its last.

Delete the dumps once imported: they hold the tools' raw data, Matomo's with the visitors' IP addresses.

## From any tool: a CSV file

Other tools, or your server's logs, can give a CSV file of page views, or of daily figures per page. Upload it under **Import history** on the project's **General** settings page, up to 10 MB, or import it from the command line:

```bash
passerby import csv hits.csv --owner you@example.com --dry-run
passerby import csv hits.csv --owner you@example.com
```

The first line names the columns, in any order:

| Column | What it holds |
| --- | --- |
| `time` | `2024-05-01T10:02:00Z`, or a day, `2024-05-01` or `20240501`, counted at noon UTC. Without a timezone, UTC. Required. |
| `url` | `https://example.com/pricing?utm_source=news`; or `hostname` and `path`. Required. |
| `referrer` | The address the visitor came from. |
| `visit` | Rows with the same value make one visit; without the column, each row is one visit. |
| `count` | So many visits alike: for daily figures, one row per page and day. |
| `event` | The name of a custom event; the row is then no page view. |
| `country`, `browser`, `os` | A two-letter country code, and the browser and system as the tool names them. |

```csv
time,url,referrer,count
2024-05-01,https://example.com/,https://www.google.com/,42
2024-05-01,https://example.com/pricing,,7
```

### From Plausible

The zip file of CSV files that Plausible's site settings export imports as it is: by upload, from the command line or through the API. The page views per page and day come in, each as a one-page visit, from the `imported_pages` file. Sources, countries and devices sit in other files of the export, which don't say which page they go with, so they are left out.

### From Google Analytics

Google Analytics 4 gives its page views per page and day as a CSV file, which imports once the header is ours:

1. In **Reports**, open **Engagement › Pages and screens**, and choose the period: the whole history, or a year at a time if the table is long.
2. Make **Page path and screen class** the table's dimension, and add **Date** as a second one, with the **+** next to it.
3. Download the table: **Share this report › Download file › Download CSV**.
4. Open the file in a spreadsheet. Delete the lines above the table's header, which start with `#`, and any line of totals. Keep three columns: the date, the page path and **Views**. Name them `time`, `path` and `count`, and add a column `hostname` holding the site's hostname on every row. Save it as CSV.

```csv
time,path,count,hostname
20240501,/,42,www.example.com
20240501,/pricing,7,www.example.com
```

Each page and day comes in as so many one-page visits, as Plausible's do. A report under **Reports** keeps the whole history. An exploration only covers the property's data retention, 2 to 14 months, so it is no use for older history. Universal Analytics, the version before GA4, stopped in July 2024; its data is gone unless it was exported then.

### Where it goes

A CSV import comes last in the order above: on each site, it stops where our tracker, Umami or Matomo started. Uploaded from the settings page, a file fills that project alone: rows of other hostnames are skipped and listed. From the command line, each row goes to the project claiming its hostname, as with the other tools, and creates no project. Importing a file again, or another one, replaces what the last CSV import brought to the projects it fills: put the whole history in one file.
