# Projects and hostnames

A **project** gathers the sites you report on together: a client's, a lab's, a product's. It claims their hostnames with patterns, so that one snippet serves every site:

- `example.com` claims `example.com` and `www.example.com`.
- `*.lab.example.com` claims every subdomain of `lab.example.com`, but not `lab.example.com` itself: add it too if needed.

Every site uses the same [snippet](tracking.md). When a page sends a hit, the server finds the project whose pattern matches the page's hostname, the most specific pattern winning. Each hostname appears as a **site** of the project on its first visit: a new site under `*.lab.example.com` needs no setup at all.

A visit belongs to the project, not to one site: a visitor moving from `a.lab.example.com` to `b.lab.example.com` makes one visit.

Create a project with **Projects → New project**, its hostnames one per line.

On a project's pages, the menu lists them under the project's name: **Report**, **Visits** (outside consent-exempt mode), **Excluded traffic** and **Settings**. The settings have six pages, each saved on its own:

- **General**: the name and hostname patterns, the [labels](#labels), the sites they caught, the icon, archiving and deleting;
- **Tracking**: the snippet, and the [goals](reports.md#goals);
- **Privacy**: [consent-exempt mode](consent-exemption.md), Do Not Track, [filtering](filtering.md) rules, how long visits are [kept](privacy.md#how-long-data-is-kept), and the privacy notice;
- **Monitoring**: which sites are [checked](uptime.md) for being up;
- **Alerts**: where [alerts](reports.md#needs-attention) go;
- **Sharing**: who can [see the report](sharing.md).

## Labels

Labels sort projects into sets: your own sites and your clients', say. Set them on the **General** page of a project's settings, or when you create it: tick those already in use, or type new ones, separated by commas. A project has up to ten, and a label up to 50 characters. "clients" and "Clients" are the same label.

The menu lists the labels under **Overview**. Each opens an overview of the projects that have it, with their totals and their visits together on one chart. The **Label** menu above the list does the same, and combines with **Starred** and **Archived**. The address can be bookmarked. You can also type a label in the search box to find the projects that have it.

Only a project's owners and editors see the labels: viewers and share links don't. A label goes once no project has it.

## Archiving

Archiving stops recording hits and keeps the data. A whole project is archived from the **General** page of its settings: it leaves the menu and the overview's list, and shows under **Archived** at the top of that list.

A single site is archived from the **Sites** card, on the same page, which lists the hostnames the patterns have caught. Use it for a test or retired site the patterns still cover: its hits are no longer recorded, while its history stays in the project's reports. **Restore** records its hits again.

## Unclaimed hostnames

Hits from a hostname that no project claims are not recorded; only the hostname and a hit count are kept. Staff accounts see them under **Administration → Unclaimed hostnames**, where one click adds a pattern to a project.

Local names (`localhost`, `*.local`) and IP addresses are ignored, unless a project claims them explicitly.
