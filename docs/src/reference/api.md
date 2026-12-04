# API

The API reads projects, visits, events and figures, for scripts and dashboards of your own. With a token that writes, it also records page views and events sent by a server, adds notes to the charts and imports history.

Issue a token on your **Account** page, or with `passerby token issue you@example.com` (it is shown once), then send it as a bearer token:

```bash
curl -H "Authorization: Bearer <token>" https://analytics.example.com/api/v1/projects
```

A token acts as its account, and reaches the projects it owns. It only reads unless issued to write: check **One that writes** on the account page, or add `--write` to the command.

| Endpoint | Returns |
|---|---|
| `GET /api/v1/me` | The token's account |
| `GET /api/v1/projects` | Its projects, with their figures over the last 30 days |
| `GET /api/v1/projects/{id}/stats` | A project's report between `start` and `end`: ISO dates or datetimes, UTC unless an offset is given; the last 30 days by default. Its figures, chart, top rows of each table, goals, funnels, engagement and not-found pages |
| `GET /api/v1/projects/{id}/tables/{table}` | One of the report's tables in full, 100 rows a page (`p`), those containing `q` |
| `GET /api/v1/projects/{id}/flow?page=/pricing` | Where a page's views came from and went to, within each visit |
| `GET /api/v1/projects/{id}/visits` | Its visits, the latest first, those left out included |
| `GET /api/v1/projects/{id}/events` | Its events, the latest first |
| `POST /api/v1/projects/{id}/events` | Records a page view, or an event with `name` and `props`, that a server sends for one of its visitors: `url`, and the visitor's `ip`, `user_agent` and `accept_language` ([from a server](../guide/tracking.md#from-a-server)). Returns the `outcome`: `recorded`, or why not. Writes |
| `POST /api/v1/projects/{id}/notes` | Adds a note to the chart: `{"text": "Release 2.0", "at": "2024-05-01T10:00"}`, `at` being now by default. Writes |
| `POST /api/v1/projects/{id}/hits/import` | Imports the body, a [CSV file](../guide/importing.md#from-any-tool-a-csv-file), gzipped or not, or Plausible's export, up to 10 MB, into the project, in place of the last CSV import. Returns the visits and events imported, and the page views skipped by hostname. Writes |

A deploy script can mark each release on the chart:

```bash
curl -H "Authorization: Bearer <token>" -H "Content-Type: application/json" \
  -d '{"text": "Release 2.0"}' https://analytics.example.com/api/v1/projects/<id>/notes
```

- Every endpoint and its parameters are documented at `/docs` on your instance.
- The version is in the path (`/api/v1`): a change that would break clients comes as `/api/v2`.
- Lists are paged: `limit`, at most 1,000, and `offset`.
- The report's endpoints (stats, tables, flow) cover at most 50 years per call, and take the same filters as the [reports](../guide/reports.md#filters): `site`, `page`, `referrer`, `country`, `device`, `browser`, `browser_version`, `os`, `os_version`, `screen`, `language`, `event`. Stats and tables take `compare` too: `previous` (the default), `year` or `none`.
- The tables are those of the report's tables in full: `pages`, `entry-pages`, `exit-pages`, `engagement`, `referrers`, `campaigns`, `mediums`, `terms`, `contents`, `sites`, `countries`, `browsers`, `browser-versions`, `systems`, `system-versions`, `devices`, `screens`, `languages`. Each row has its `value`, its `count`, and the compared period's count (`previous`).
- Goals and funnels come with what defines them: a goal's `kind` (`page` or `event`) and `value`, a funnel's `name` and `steps`.
- A consent-exempt project's answers hold back what its report does: no row or figure about 1 to 9 visits, and no visit log.

## MCP server

AI assistants that speak the [Model Context Protocol](https://modelcontextprotocol.io) can read the reports at `/mcp`, with the same bearer token: Claude, ChatGPT, Cursor and others connect to it as a remote server over HTTP. It only reads, whatever the token, and reaches the same projects as the API. Its tools:

- `list_projects`: the projects, with their figures over the last 30 days;
- `get_stats`: a project's report over a period, against the period before;
- `get_table`: one of the report's tables in full.

```json
{
  "mcpServers": {
    "passerby": {
      "type": "http",
      "url": "https://analytics.example.com/mcp",
      "headers": {"Authorization": "Bearer <token>"}
    }
  }
}
```

What the assistant reads goes to its maker's servers: the projects' figures, not the visitors, whom the reports don't name.
