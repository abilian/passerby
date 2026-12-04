# Passerby

Passerby measures the audience of many sites at once, for those who run them: agencies, research labs, public bodies. It runs on your server, without cookies, and needs no consent banner.[^consent]

![The overview: three projects with their visits, the change on the week before, the visits per day over 30 days, and their alerts](https://analytics.lab.abilian.com/images/screenshots/overview.png)

**See it working:** [the demo](https://analytics-demo.hop3.abilian.com/share/northwind-coffee/), a made-up coffee roaster's shop, with visits coming in as you look.

## Why this one

- **No consent banner.** Nothing is stored in visitors' browsers unless they opt out. The server keeps no IP address: it recognises a visit by a hash whose salt changes every day and is deleted after two. [What it takes](https://analytics.lab.abilian.com/guide/no-consent-banner/), in plain words.
- **One snippet for every site.** Projects claim hostnames by pattern (`example.com`, `*.lab.example.com`). A new site under a pattern shows up on its own, with no site ID to copy.
- **Each client sees their project.** Your team works on all the projects. A client reads theirs and nothing else, with an account or with a share link that needs none.
- **Uptime in the same place.** The app checks your sites every 5 minutes, marks the outages on the charts, and warns before a certificate expires.
- **Your history comes along.** Import years of Umami and Matomo data. Where both tracked the same site, each period is counted once.

## What it does

**Measure.** The reports give visits, page views, bounce rate and visit duration, against the period before or the year before. They break them down by page, referrer and campaign, country, browser, device and language. They measure scroll depth, time on page and Core Web Vitals, follow visitors from page to page, and list the addresses not found with the links that lead there. The snippet records outbound links, downloads and custom events, which goals and funnels count. Every table exports to CSV. An API reads the rest, as does an MCP server for AI assistants.

**Watch.** A bell lists what needs a look: a tracker gone silent, traffic down by half or a spike, a wave of bots, an address not found, a site down, a certificate or a domain name about to expire. Alerts go to Slack, Mattermost, Discord, Pushover or any webhook, signed, and by email. Reports come by email, daily, weekly or monthly. A public status page and badges show the sites' uptime to anyone.

**Filter.** Crawlers, AI bots, headless browsers, hosting networks, referrer spam and the countries you block are recorded, then left out of the reports. Each such visit keeps its reason, for you to inspect, and the rules can be applied again to past visits.

**Share.** Organizations with owners, editors and viewers. Guests on one project, read-only share links with a password if you like, reports embedded in your pages or emailed to clients without an account. Labels and stars help you find your way among many projects. Sign-in through your identity provider (OpenID Connect).

**Host.** One Python process and one PostgreSQL database, on your server, under the Apache 2.0 licence. Countries and networks come from DB-IP's databases, downloaded to the server: no visitor's address leaves it. History comes along from Umami, Matomo or a CSV file.

## Try it

Run the demo on your machine with [uv](https://docs.astral.sh/uv/), which fetches the app and a Python for it, or with Docker ([its README](demo/)):

```bash
export DATABASE_URL=sqlite:///$PWD/demo.sqlite3 DEMO=true PUBLIC_URL=http://localhost:5000
export SECRET_KEY=$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')
uvx passerby db upgrade
uvx passerby serve      # http://localhost:5000
```

The demo fills itself with 90 days of made-up visits, in a few minutes, then adds the visits of each minute. It prints a link that signs you in, to see everything from the overview to the settings.

For your sites, [deploy it](https://analytics.lab.abilian.com/get-started/deploy/) on Hop3 or behind any reverse proxy, then add one line to your pages:

```html
<script defer src="https://analytics.example.com/t.js"></script>
```

## Documentation

At <https://analytics.lab.abilian.com/>:

- [Get started](https://analytics.lab.abilian.com/get-started/install/): try it, then deploy it.
- [The guide](https://analytics.lab.abilian.com/guide/projects/): projects, the snippet, reports, uptime, sharing, filtering, privacy, imports.
- [Operations](https://analytics.lab.abilian.com/operations/first-deployment/): a first deployment, day to day, troubleshooting.
- [Reference](https://analytics.lab.abilian.com/reference/configuration/): configuration, command line, API.

## Contributing

Bug reports, fixes and documentation are welcome. [Contributing](https://analytics.lab.abilian.com/project/contributing/) says how to set up, check a change and send it.

## Credits

Passerby is developed by [Abilian](https://abilian.com). Countries and networks come from [DB-IP](https://db-ip.com)'s free databases, under the Creative Commons Attribution 4.0 licence.

## License

[Apache License 2.0](LICENSE).

[^consent]: In France, under the CNIL's criteria for audience measurement, by our own assessment, with the app set up as [described](https://analytics.lab.abilian.com/guide/no-consent-banner/). [The fine print](https://analytics.lab.abilian.com/guide/no-consent-banner/#the-fine-print) says what it covers.
