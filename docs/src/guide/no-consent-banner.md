# No consent banner

Your visitors see your site first, with no cookie wall in front of it. Abilian Analytics measures your audience without asking anyone for consent: it was built to meet the conditions under which the CNIL, France's data protection authority, exempts audience measurement from consent ([the fine print](#the-fine-print)).

A banner costs you twice. It stands between your visitors and your content. Then each visitor who clicks "Reject" is missing from your figures. Without it, the figures count every visitor who doesn't object.

## Four conditions, met by design

**It measures for you alone.** The app runs on your server, with the data in your database. It sends no visit anywhere, and has no telemetry. Each project is counted on its own, never pooled with others.

**It keeps statistics, never people.** It sets no cookie and stores no IP address. The pages of a visit are linked by a hash that changes every day. Its salt is deleted after two days: from then on, a visit can't be tied to a person any more, even by you. Nothing counts unique visitors across days or sites. A figure about fewer than 10 visits is held back, so that no filter narrows a report down to one person.

**It forgets.** Set it to keep visits for 25 months at most, the CNIL's limit. Bots and the rest of the excluded traffic go after 30 days.

**Visitors know, and can say no.** The app writes your privacy notice, with an opt-out switch to paste into your privacy page. Do Not Track and Global Privacy Control count as a no.

## What you keep

Consent-exempt mode turns off what the criteria exclude: campaign parameters, the visit log, and referrers' full addresses, of which their site stays. The rest is all there: visits, pages, sources, countries, devices, events, goals, funnels, page flows, Core Web Vitals, uptime, alerts and email reports. Figures about fewer than 10 visits are held back.

## Setting it up

Check these on each project's **Privacy** settings:

1. **Consent-exempt mode** is on: new projects start with it.
2. **Ignore visitors who send Do Not Track or Global Privacy Control** is on, as by default.
3. **Keep visits for** says 760 days or less.
4. **The privacy notice** is pasted into each site's privacy page, with its opt-out switch.

The **Without a consent banner** card, on the same page, checks the four points and says what is missing.

## The fine print

- This is our own assessment, made with the CNIL's [self-assessment tool](https://www.cnil.fr/sites/default/files/2025-07/outil_d_auto-evaluation_mesure_d_audience.pdf) (July 2025). The CNIL certifies no tool. [Measuring without a consent banner](consent-exemption.md) answers its criteria one by one, in the form of the CNIL's template.
- It holds in France, with the app set up as above. Other European regulators apply the same ePrivacy rule, with guidance of their own.
- It covers consent only. The GDPR's other duties remain, such as a privacy policy and a record of processing activities.
- Whoever runs the app for you is your processor: ask them for the agreement that the GDPR's article 28 requires.
