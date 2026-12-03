# Passerby

Passerby measures the audience of many sites at once, for those who run them: agencies, research labs, public bodies. It runs on your server, without cookies, and needs no consent banner.[^consent]

![The overview: three projects with their visits, the change on the week before, the visits per day over 30 days, and their alerts](images/screenshots/overview.png)

**See it working:** [the demo](https://analytics-demo.hop3.abilian.com/share/northwind-coffee/), a made-up coffee roaster's shop, with visits coming in as you look.

## No consent banner

Nothing is stored in visitors' browsers unless they opt out. The server keeps no IP address: it recognises a visit by a hash whose salt changes every day and is deleted after two. Set up as [described](guide/no-consent-banner.md), the app meets the conditions under which the CNIL exempts audience measurement from consent.

## One snippet for every site

[Projects](guide/projects.md) claim hostnames by pattern (`example.com`, `*.lab.example.com`). [One line](guide/tracking.md) on every page does the rest: a new site under a pattern shows up on its own, with no site ID to copy.

## Each client sees their project

Your team works on all the projects of your organization, as [members](guide/members.md): owners, editors or viewers. A client reads their project and nothing else, with an account or with a [share link](guide/sharing.md) that needs none. A link can ask for a password, or embed the report in a page of theirs; the report can also come by email.

![A share link's report: the project's figures and chart, without the app's menu](images/screenshots/share.png)

## Is the site up?

Every 5 minutes, the app [checks the sites](guide/uptime.md) you choose: whether they answer, how fast, and until when their certificate holds; once a day, when their domain name expires. Outages show on the charts. When a site goes down, an alert goes out by webhook or email. A public status page and an uptime badge can show the same to your visitors.

![The Uptime card: a site up now, the share of checks it answered, its response time and its certificate's end](images/screenshots/uptime.png)

## Clean numbers

Crawlers, AI bots, headless browsers, hosting networks, referrer spam and the countries you block are recorded, then [left out of the reports](guide/filtering.md). Each such visit keeps its reason. The rules can also be applied again to past visits.

![Excluded traffic: the visits counted and left out over 30 days, and how many each rule left out](images/screenshots/excluded.png)

## What needs a look

A bell counts [what deserves your attention](guide/reports.md#needs-attention): a tracker gone silent, traffic down by half or a spike, a wave of bots, an address not found, a site down, a certificate or a domain name about to expire. The same alerts can go to Slack, Mattermost, Discord, Pushover or any webhook, signed, and by email.

## Your history comes along

The app imports years of history from [Umami, Matomo or a CSV file](guide/importing.md). Where both tracked the same site, each period is counted once.

## Your scripts and assistants

The [API](reference/api.md) reads every figure of the reports; with a token that writes, it also adds notes to the charts and imports history. AI assistants read the reports through its MCP server.

## Where to start

- **To look around**, open [the demo](https://analytics-demo.hop3.abilian.com/share/northwind-coffee/), or [run it on your machine](get-started/install.md) with made-up data.
- **To run it for your sites**, [deploy it](get-started/deploy.md) on Hop3 or behind any reverse proxy. The [first deployment runbook](operations/first-deployment.md) goes from an empty server to production, history included.
- **To track a site**, add [the snippet](guide/tracking.md) to its pages, and create a [project](guide/projects.md) that claims its hostname.
- **To read the figures**, see [reports](guide/reports.md).

## Credits

Passerby is developed by [Abilian](https://abilian.com), under the [Apache License 2.0](https://www.apache.org/licenses/LICENSE-2.0). Countries and networks come from [DB-IP](https://db-ip.com)'s free databases, under the Creative Commons Attribution 4.0 licence.

[^consent]: In France, under the CNIL's criteria for audience measurement, by our own assessment, with the app set up as [described](guide/no-consent-banner.md). [The fine print](guide/no-consent-banner.md#the-fine-print) says what it covers.
