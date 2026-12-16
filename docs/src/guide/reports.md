# Reports

The overview shows all your projects at a glance. A project's report says how many people came, from where, what they read, and how fast the pages were. The bell lists what needs a look, and reports can come by email, daily, weekly or monthly.

## The overview

The overview lists your projects and those shared with you, with their visits, the change from the period compared, page views, a small chart of their visits, pages per visit, bounce rate, visit duration, and alerts. Above the list are their totals, and a chart of all their visits together. With a label or an organization chosen, the list, the totals and that chart show the projects in it alone.

![The overview: the totals and chart of three projects, then their visits over 7 days, the change on the week before, their visits per day, and alerts](../images/screenshots/overview.png)

The charts follow the period: visits per hour over a day, per day up to a few months, per month beyond. The period compared is drawn dashed beneath each line. Behind the chart of all the projects, a grey band shows the usual range: for each hour or day, the fewest and the most visits at the same hour or day in the 4 weeks before. Weeks without any visit don't count. The band needs two weeks with visits, and charts by month have none. Point at the chart to read the range. A project with several sites lists them under it (click **2 sites**), with the figures and chart of each. A project without a visit in the period says when it had its last.

Two columns appear when some project needs them. **Conversions** counts the visits that reached one of a project's [goals](#goals), with their share of the project's visits. **Uptime** shows the [watched sites](uptime.md): a dot for the state of the worst one (red when down, orange when the last check failed) and the lowest share of checks answered over 30 days. Point at it to see each site; it links to the report's Uptime card.

Under the list, three cards show the top pages, referrers and countries of the projects listed, taken together. Pages are named with their site's hostname, as `shop.example.com/cart`. A consent-exempt project's rows of fewer than 10 visits are left out of them, as on its report.

- Click a column's title to sort by it, and again for the other way round.
- Star a project with the **Star** button on the project's page to keep it at the top of the overview, where a small star marks it; **Starred** shows the starred projects alone. With more than 6 projects, the menu lists the starred ones only, the 6 latest starred, and **More projects** opens the others: type a few letters to narrow the list, then Enter to open the first one.
- **CSV**, above the list, downloads it: a line per project, and one per site of those with several.
- The search box in the top bar finds a project, or a page of the menu, as you type: by name, or by any of the project's hostnames, archived projects included. Press ⌘K (Ctrl K on Windows and Linux) or / to get there, the arrows to choose, Enter to open. Enter with nothing chosen lists every match.

## Needs attention

The bell in the top bar counts what needs your look in your own projects, and leads to the **Needs attention** page, which lists them over the last 7 days against the 7 before:

- a project gone silent for 2 days or more;
- traffic down by half or more;
- a spike: 50 visits or more in the last 24 hours, three times a day of the week before or more, as when a post is widely shared;
- visits left out by the filters (bots, hosting networks, spam, blocked countries) at least doubling on the week before;
- an address marked not found viewed 10 times or more (see [Not found](#not-found));
- a monitored site down, or with a certificate expiring within 14 days (see [Is the site up?](uptime.md));
- for administrators, hostnames that send hits no project claims.

![Needs attention: two addresses not found, each in its project, with a link to look and a cross to dismiss it](../images/screenshots/attention.png)

**Dismiss all**, or the ✕ on a row, hides them for a week; those still there then show again. The count can take up to 5 minutes to show a new alert. On the overview, an icon marks a project with the alerts the bell counts, whatever the period shown, and names them when you point at it. Above the figures, a project's report lists the alerts of that project over the last 7 days.

To have them come to you, give a project a **webhook** on the **Alerts** page of its settings: a Slack, Mattermost or Discord incoming webhook, or any public address taking JSON. For Pushover, the address is `https://api.pushover.net/1/messages.json?token=…&user=…`, with your application's token and your user key. Any other address gets the message as `text`, which Mattermost shows, with its parts: `subject`, `event` (`silence`, `drop`, `spike`, `surge`, `not-found`, `down`, `still-down`, `up`, or `test`), `project` (`id` and `name`) and `link`.

Each post is signed as [Standard Webhooks](https://www.standardwebhooks.com/) describes, with the **signing secret** the settings show: the headers `webhook-id`, `webhook-timestamp` and `webhook-signature`. A receiver of your own checks them with the secret, using that standard's library for its language, and refuses a post that doesn't come from your instance. A new address gets a new secret.

The app checks every 5 minutes, and posts each problem once, when it appears; a problem that goes away and comes back is posted again. Dismissing a problem in the app doesn't stop the post: the channel isn't yours alone. If a post fails, the settings say why, and the app tries again at the next check. Set `PUBLIC_URL` for the posts to link to the report. On an instance that sends mail, **Email them to the owners and editors too** sends the same alerts to each [owner and editor](members.md).

**Send a test**, under the saved settings, posts a test alert to the webhook, `event` `test`, and emails it to you alone, then says whether each got it.

## Email reports

On an instance that sends mail, your account page lists the projects you can read, with an **Email reports** choice for each: none, daily, weekly or monthly. They go out at 7:00 your time: a daily report every morning, for the day before; a weekly one on Monday, for the week before; a monthly one on the 1st, for the month before. Each gives the figures against the period before, the top pages and referrers, and, for the projects you set up, what needs a look, with a link to the full report. They are plain text: they read the same in any mail client. The first goes the next morning, Monday or 1st after you ask; and a viewer whose access ends stops getting them.

## A project's report

A project's page shows visits, page views, bounce rate, visit duration, the visitors online now, a chart, and the top pages, referrers, sites, countries, browsers, operating systems, devices, screen sizes and languages. Click a site to see the figures of that site alone.

![A project's report: visits, page views, pages per visit, bounce rate and visit duration over 30 days, and the chart against the 30 days before](../images/screenshots/report.png)

Point at the chart to read the figures of a day (or an hour, or a month), with those of the period compared. Drag across it to report on the days you mark, or click a day to see it hour by hour; Back returns to where you were. Focused, the chart answers the arrow keys too. Enter opens the day shown.

**Notes** explain a change on the chart: a release, a campaign, an outage. Under the chart, give a date and time, in your time zone, and a short text. The chart marks the moment with a dashed line; point at the marker above it to read the note. Notes show on share links and to viewers too; only the owners and editors add and delete them.

Above the countries, a map shades each country by the visits from it; hover over a country for the figure, click it to filter the report. The map comes from [Natural Earth](https://www.naturalearthdata.com)'s public-domain data, served by the app itself; very small countries, too small at its scale, appear in the table only.

The pages come in three tabs: **Pages** counts page views; **Entry pages** and **Exit pages** count visits by the page they started on and the page they ended on. Campaigns, next to the referrers, are read from the page each visit started on. **From AI assistants**, under the referrers, keeps the visits that followed a link from ChatGPT, Perplexity, Claude, Gemini, Copilot, Le Chat and the like, as one referrer.

**Referrers** are grouped by domain (`google.com`, not every search URL). **Campaigns** come from the `utm_campaign` and `utm_source` of the page each visit started on. When there are campaigns, a card lists the visits by the three other parameters: **Mediums** (`utm_medium`), **Terms** (`utm_term`) and **Contents** (`utm_content`).

The browsers and the operating systems each have a second tab, **Browser versions** and **System versions**, by major version: "Firefox 131", "Android 14". **Screen sizes** sorts visits into four classes by the window's width: phone (under 576 pixels), tablet (under 992), laptop (under 1440) and desktop. **Languages** gives the browser's language. The tracker of 0.5 sends these facts, so these tables leave out the visits recorded before it, which have none of them.

## Engagement and speed

Under the tables, **Engagement and speed** takes the top pages again and tells how their views went:

- **Time**: the median time on the page, from the page view to the last heartbeat. A view counts up to 30 minutes, beyond which the tab was left open. A view with no heartbeat, left before any, has no time and is left out.
- **Scroll**: the median of how far down each view went.
- **LCP**, **INP** and **CLS**: the [Core Web Vitals](https://web.dev/articles/vitals), at the 75th percentile, as Google judges them: three views in four did at least as well. LCP is when the main content showed; INP, how long the page took to answer the slowest click or key; CLS, how much it moved while loading. Each is green, orange or red by Google's thresholds (2.5 and 4 seconds; 200 and 500 ms; 0.1 and 0.25).
- **Load**: the load time, at the 75th percentile.

A dash means no view measured it: pages viewed before the tracker of 0.5, browsers that don't measure vitals yet (older versions of Safari and Firefox), or a single-page app's later views, which have no LCP. **All pages** at the bottom gives the same columns for every page. In consent-exempt mode, a figure measured by fewer than 10 visits shows as a dash.

## Page flows

A page's **flow** tells where its visitors came from and where they went, within each visit. Filter the report by the page and follow **Where its visitors came from and went**, or follow **flow** next to a page in the pages' tables in full. The page lists, over the same period and filters:

- **Came from**: the page viewed just before; or, for a visit that began on the page, the site it came from, or "directly" when the browser named none;
- **Went to**: the next page viewed, or the end of the visit.

Each lists the 10 most frequent, with their share of the page's views. Click a page to see its own flow. A prefix works too: the flow of `/docs/*` covers every page of the docs. In consent-exempt mode, a step taken by fewer than 10 visits is left out, and referrers show as sites.

## Not found

When a site marks the page it shows for a missing address ([how](tracking.md#not-found-pages)), the report gets a **Not found** card under the tables. The card lists the missing addresses that were viewed, and for each, what led visitors there:

- for a link on the site itself, the page viewed just before;
- for a link from another site, the referrer;
- with neither, "Direct, or unknown".

Fix the link where it is, or redirect the address. In consent-exempt mode, the card names referrers by their site, and leaves out the addresses and sources of fewer than 10 visits.

## Ranges

- "Last 24 hours" and "last 7/30/90 days" end now, and compare with the same length of time just before.
- "Today", "yesterday", "this month", "last month", "this year", "last year" and custom dates follow your timezone, which your browser reports when you use the app. Last month and last year end at midnight, and compare with the same number of days just before.
- "All time" starts on the day of the first visit, imported ones included.

Ranges of two days or less are charted by hour, those over two years by month, the others by day. A custom range covers up to 50 years, from 1990 on; when dates are refused, the menu says why and the report shows the last 30 days.

The range you choose holds as you move between projects, the overview and the tables in full, until you choose another; custom dates apply to the page they were chosen on. A browser cookie keeps the choice; it holds nothing else.

## Live

**Live**, in the project's menu and next to the report's range, shows the last 30 minutes to the members and to viewers, though not through share links: who is online now, the visits and page views, and the top pages, referrers and countries. For the project's owners and editors, the page also lists the latest visits, as the visit log does. It asks for fresh figures every 15 seconds without reloading, and pauses while the tab is hidden.

In consent-exempt mode, the page lists no visits, and shows "< 10" for a figure about 1 to 9 visits, which on a small site is most of the time.

## Comparisons

A report compares the figures with the period before, of the same length. **Compare with**, next to the range, offers instead:

- **A year earlier, same weekdays**: the same period 52 weeks back, so that a Monday is drawn against a Monday. Over more than two years, charted by month, the same dates of the year before.
- **No comparison**: the changes, the chart's dashed line and the tables' earlier columns go.

The email reports always compare with the period before. On a report, the choice applies to the figures' changes, the chart's dashed line, the goals and the tables in full; on the overview, to the changes and the dashed lines. It holds from one page to the next in a second cookie, as the range does.

## Tables in full

The report's tables show their first ten rows. The link at the bottom of each, such as **All pages**, opens the whole table over the same period and filters, a hundred rows at a time, with each row's share, the count in the compared period and the change. Pages, entry and exit pages, referrers and campaigns can be searched. Click a row to go back to the report, filtered by it. Shared reports have these pages too.

**CSV**, at the top of a table in full, downloads every row of the table, over the same period, filters and search, with the same columns. Values are written as stored: country codes (`FR`), language codes (`fr`), screen sizes (`phone`). A figure the page holds back, in consent-exempt mode, is left empty in the file. A page's flow has a **CSV** link too. Viewers and share links download them as the owners do: a file holds nothing the page doesn't show.

## Filters

Click a row in any table (a page, a referrer, a site, a country, a browser or a version, a system or a version, a device, a screen size, a language) to narrow the whole report to it, or use **Add filter**. Filters combine, and show above the report as labels you click to remove.

- Filtering by page or referrer keeps the visits that include such a page view. A page ending with `*` covers every page under it: `/docs/*` keeps the visits that saw a page of the docs.
- Filtering by country, device, browser, system, screen size or language keeps those visitors' page views.
- Under a referrer filter, the referrer table lists the exact links.

**Segments** are filters saved under a name: "Mobile visitors from France", "Arrived from the newsletter". With filters in place, an owner or editor opens **Add filter** and saves them under **Save these filters as**. The menu then offers the segment at the top, to everyone who reads the report, viewers and share links included; choosing it replaces the filters in place with its own. They remove segments on the **Tracking** page of the project's settings; a project has 20 at most.

Filters live in the URL, so a filtered report can be bookmarked, and the [API](../reference/api.md)'s stats endpoint takes the same parameters (`site`, `page`, `referrer`, `country`, `device`, `browser`, `browser_version`, `os`, `os_version`, `screen`, `language`, `event`).

## Events

**Events** lists the [custom events](tracking.md#custom-events) sent during the visits the report counts: how many visits sent each one, and their share of all visits (the conversion). Click an event to narrow the report to the visits that sent it; its properties then show below, each with its values.

## Goals

Goals are what a project counts as a success: a page seen (`/pricing`, or every page under a prefix, `/docs/*`) or an event sent (`Signup`). Set them on the **Tracking** page of the project's settings; a project has 20 at most.

The report then lists them: for each goal, the visits that reached it, the conversion rate (the share of the visits counted above), and how both changed from the period before. The report's filters apply: under a country filter, the goals count that country's visits. Click a goal to narrow the report to the visits that reached it.

A goal is a definition, not data: adding or changing one also changes the reports of the past.

## Funnels

A funnel follows visits through steps taken in order: the pricing page, then the docs, then the `Signup` event. Under **Funnels**, on the same **Tracking** page, give it a name and 2 to 6 steps, one a line. A line starting with `/` is a page, or a prefix such as `/docs/*`; any other line is an event's name. A project has 10 funnels at most.

The report gives each funnel a card. For each step, it shows the visits that took it after the steps before it, within the same visit, with the share kept from the step before and the share of the first step's visits. A visit that reaches the docs before the pricing page counts at the first step only. Click a step to narrow the report to the visits that reached its page or event, whatever their order. The report's filters apply, as for goals.

In consent-exempt mode, a step reached by fewer than 10 visits, and the steps after it, show as "< 10". Like a goal, a funnel is a definition: changing one changes past reports too.

## The visit log

**Visits** lists recent visits, those the reports count; **Left out** lists the others (bots, hosting networks, blocked countries, spam), each with its reason, and **All** both. The log can be exported as CSV.
