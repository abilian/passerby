# Sharing

Show a client their project's report alone: give their account access to the project, send them a share link, which needs no account and can embed the report in a page of theirs, or have the report emailed to them. Public pages show overall figures to anyone.

## Giving someone access

A client with an account on the instance can read one project's report. On the **Sharing** page of the project's settings, under **People with access**, add the email of their account; administrators create accounts under **Administration → Users**. A colleague who works on all your projects is better [invited as a member](members.md).

They then find the project under **Shared with you** in the menu, and on their overview. They see the report, with its ranges and filters, and nothing else: not the visit log, the excluded traffic or the settings, and no "needs attention" alerts, which are for the owners and editors to act on. Remove them to take the access back.

## Share links

To show a project's report to someone without an account (a client, a board), create a share link on the **Sharing** page of the project's settings, under **Share links**, with a word saying who it is for.

Whoever opens the link sees the report, read-only: the figures, the chart, the breakdowns and the events, with the ranges and filters, but not the visit log, the excluded traffic or the settings.

![A share link's report: the project's figures and chart, without the app's menu](../images/screenshots/share.png)

- Revoke the link to close it. Create one per audience, so that each can be revoked alone.
- The pages a link opens are not indexed by search engines, and don't pass the link on to the sites they link to.

### A password

A link forwarded beyond its audience shows the report to whoever gets it. To keep it to the people you gave it to, give it a **Password** under the link, of 8 characters or more, and send the password apart from the link. Whoever opens the link then gives the password once; their browser keeps the link open for a month. A new password asks everyone again; saving it empty removes it. Ten wrong passwords in a minute from one address are refused for the rest of that minute.

A link with a password can't be embedded: a frame on another site gets no cookie to keep the link open, and would ask at every page. Make two links, one for the frame and one with a password.

## Embedding a report

A share link's report can appear in a frame on another site, such as a client's intranet. Under the link, in **Allow embedding on**, write the sites whose pages may frame it, space apart: `https://intranet.client.com`. Only the scheme and host count, so all the site's pages may frame it. The settings then give the `<iframe>` to paste into the page.

- The frame opens the link with `?embed`. The report drops its header and the footer. Its links stay within the frame.
- Other sites still can't frame the report: the link's pages tell browsers which sites may frame them (`Content-Security-Policy: frame-ancestors`). A link without sites can't be framed at all, like every other page of the app.
- A frame on a public page publishes the link, since anyone can read it in the page's source. Embed a link on pages for the people it is meant for.
- Revoking the link empties the frame.

In consent-exempt mode, the frame shows what the shared report shows, held back alike.

## Public pages

For figures anyone may see, turn on **Public pages** on the **Sharing** page. The card then gives the address of a [status page](uptime.md#a-public-status-page) and of three images, with the `<img>` tag to paste into a page, a README or an email signature:

- `uptime.svg`, a badge with the monitored sites' uptime over 30 days;
- `visits.svg`, a counter of every visit counted;
- `card.svg`, a card of the last 30 days' visits, against the 30 days before.

They show overall figures alone. A consent-exempt project shows a dash for fewer than 10 visits, as the report does. Images are cached 5 minutes. **Turn off** closes the pages and empties the images wherever they are shown; turned on again, the pages get a new address.

## Email reports without an account

A client can get the project's report by email, daily, weekly or monthly, without an account. On the **Sharing** page of the project's settings, under **Email reports**, add their address and choose how often; adding it again changes how often. A report goes to 20 addresses at most.

Each report gives what a share link shows: the figures against the period before, the top pages and referrers, without what needs a look and without a link to the report, which would ask them to sign in. It goes out at 7:00 in the timezone of the project's first owner: every morning, on Monday, or on the 1st. It ends with a link that stops it, which mail clients also offer as an **Unsubscribe** button. **Remove** stops it from your side.

The card shows only on an instance that sends mail and knows its address, `PUBLIC_URL`: without it, a report would have no link to stop it.
