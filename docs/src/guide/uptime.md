# Is the site up?

Besides counting visits, the app can check that a site answers: every 5 minutes, the app requests an address of the site, and records whether it answered, how fast, and until when its TLS certificate is valid. It's optional, site by site.

## Monitoring a site

The **Monitoring** page of the project's settings lists its sites. **Start monitoring** checks a site at the address next to it, its home page unless you change it: give another address of the same site if the home page is slow or redirects, such as a health page. The address must be on the site's own hostname, and public: the app requests nothing on its own network. The page then shows whether the site is up, the share of checks it answered over 30 days, its response time and its certificate's end. **Stop monitoring** ends it and keeps its incidents: one still open ends at the next round of checks. A site stays at "Waiting for the first check" until the next round of checks, within 5 minutes; if no check comes, the page says so.

A site appears in the list with its first visit. To monitor a site without the snippet, or before anyone has visited it, give the site's address under the list and click **Monitor this address**. The site joins the list if its hostname matches one of the project's patterns.

A check fails when the site doesn't answer within 10 seconds, or answers with an error (a status of 400 or more). Redirects are followed.

## Incidents

Two failed checks in a row open an **incident**, dated from the first; the first success closes it. A short hiccup thus raises nothing. While a site is down:

- the bell counts it, and the **Needs attention** page lists it;
- the project's report says so above its figures;
- the project's alerts, by webhook or email if it has them, say when the site goes down, and again if it is still down after 24 hours and after 48 hours. Another follows when it comes back, with how long it lasted ([alerts](reports.md#needs-attention)).

The **Monitoring** page lists the incidents of the last 90 days: when each began, how long it lasted, and why the checks failed, such as `HTTP 503 Service Unavailable` or no answer within 10 seconds.

A certificate that expires within 14 days shows on the bell too.

## Domain names

Once a day, the app asks the registry of each monitored site's domain name when the name expires, through RDAP, the registries' public service that replaces WHOIS. Only the domain name leaves the server; IANA's list says which registry to ask. The **Monitoring** page shows the date. A domain name that expires within 30 days shows on the bell.

Where a registry gives no date, or a top-level domain has no RDAP service yet, the page shows a dash.

## On the report

The report's **Uptime** card lists the monitored sites: whether each is up now, the share of checks it answered over the last 30 days, its average response time, and its certificate's end. The chart marks each incident of the period, with how long it lasted. Checks are kept 30 days, and incidents for good.

![The Uptime card: a site up now, the share of checks it answered, its response time and its certificate's end](../images/screenshots/uptime.png)

## A public status page

To show visitors or clients whether the sites are up, turn on **Public pages** on the **Sharing** page of the project's settings. The status page lists the monitored sites, whether each is up now, the uptime over 24 hours, 7, 30 and 90 days, and the incidents of the last 90 days, with when they started and how long they lasted. The reasons and addresses stay private.

The uptime is reckoned from the incidents, which are kept for good: the time from the start of an incident to the end counts as down, the rest as up, including any time before the site was monitored. The same card gives an **uptime badge** for a README or a site's footer, with the lowest uptime of the sites over 30 days; it says "down" while one is. The [other images](sharing.md#public-pages) give visit counts.

## Letting the checks through

A firewall or a bot protection may take the checks for a robot's requests and refuse them, which shows as an incident. What they look like:

- a `GET` of the address checked, every 5 minutes, following redirects;
- from the public address of the server that runs the app, the same each time;
- with the user agent `Passerby liveness check`;
- without cookies or JavaScript: a page that sends a challenge to prove a browser fails.

If a site answers `HTTP 403 Forbidden` while it works in a browser, its protection refused the check. Allow the server's address, or the user agent, in the firewall or the protection's rules (on Cloudflare, a WAF custom rule that skips the checks for that user agent or address). Or check a page the protection leaves alone, such as a `/health` page. A user agent is easy to copy, so the server's address makes the safer rule.

## What a monitor can't see

The checks run on the server that runs the app. If that server goes down, or loses its network, nothing checks the sites, and no alert leaves: a monitor can't watch itself. When the sites and the app share a server, the sites' outages that matter most go unseen.

- Run the app on another server than the sites it watches, if you can.
- Or watch the app itself from outside, with a "dead man's switch" service that alerts you when it stops hearing from it, or an outside check of its `/health` page.

The checks come from one place: they can't tell a site that's down from a network fault between it and the server. Two failures in a row filter out the shortest faults.
