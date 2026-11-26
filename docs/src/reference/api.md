# API

The API reads projects, visits, events and figures, for scripts and dashboards of your own.

Issue a token with `abilian-analytics token issue you@example.com` (it is shown once), then send it as a bearer token:

```bash
curl -H "Authorization: Bearer <token>" https://analytics.example.com/api/v1/projects
```

A token acts as its account, and reaches the projects it owns.

| Endpoint | Returns |
|---|---|
| `GET /api/v1/me` | The token's account |
| `GET /api/v1/projects` | Its projects, with their figures over the last 30 days |
| `GET /api/v1/projects/{id}/stats` | A project's report between `start` and `end`: ISO dates or datetimes, UTC unless an offset is given; the last 30 days by default. Its figures, chart, top rows of each table, goals, funnels, engagement and not-found pages |
| `GET /api/v1/projects/{id}/tables/{table}` | One of the report's tables in full, 100 rows a page (`p`), those containing `q` |
| `GET /api/v1/projects/{id}/flow?page=/pricing` | Where a page's views came from and went to, within each visit |
| `GET /api/v1/projects/{id}/visits` | Its visits, the latest first, those left out included |
| `GET /api/v1/projects/{id}/events` | Its events, the latest first |

- Every endpoint and its parameters are documented at `/docs` on your instance.
- The version is in the path (`/api/v1`): a change that would break clients comes as `/api/v2`.
- Lists are paged: `limit`, at most 1,000, and `offset`.
- The report's endpoints (stats, tables, flow) cover at most 50 years per call, and take the same filters as the [reports](../guide/reports.md#filters): `site`, `page`, `referrer`, `country`, `device`, `browser`, `browser_version`, `os`, `os_version`, `screen`, `language`, `event`. Stats and tables take `compare` too: `previous` (the default), `year` or `none`.
- The tables are those of the report's tables in full: `pages`, `entry-pages`, `exit-pages`, `engagement`, `referrers`, `campaigns`, `mediums`, `terms`, `contents`, `sites`, `countries`, `browsers`, `browser-versions`, `systems`, `system-versions`, `devices`, `screens`, `languages`. Each row has its `value`, its `count`, and the compared period's count (`previous`).
- Goals and funnels come with what defines them: a goal's `kind` (`page` or `event`) and `value`, a funnel's `name` and `steps`.
- A consent-exempt project's answers hold back what its report does: no row or figure about 1 to 9 visits, and no visit log.
