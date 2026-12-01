"""The demo's made-up sites, and who visits them: where from, with what,
and what they do there."""

from __future__ import annotations

from dataclasses import dataclass, field

from passerby.reporting.models import GoalKind

# By country: the browser's language, and the networks people browse from.
COUNTRIES: dict[str, tuple[str, tuple[tuple[int, str], ...]]] = {
    "FR": ("fr", ((3215, "Orange"), (12322, "Free SAS"), (15557, "SFR"))),
    "BE": ("fr", ((5432, "Proximus NV"),)),
    "CH": ("de", ((3303, "Swisscom (Schweiz) AG"),)),
    "DE": ("de", ((3320, "Deutsche Telekom AG"),)),
    "GB": ("en", ((2856, "British Telecommunications PLC"),)),
    "US": ("en", ((7922, "Comcast Cable Communications, LLC"),)),
    "CA": ("en", ((812, "Rogers Communications Canada Inc."),)),
    "ES": ("es", ((3352, "Telefonica de Espana S.A.U."),)),
    "IT": ("it", ((3269, "Telecom Italia S.p.A."),)),
    "NL": ("nl", ((1136, "KPN B.V."),)),
    "IN": ("en", ((24560, "Bharti Airtel Ltd."),)),
    "JP": ("ja", ((2516, "KDDI CORPORATION"),)),
}
# Hosting providers' networks, which the filtering leaves out, by country.
HOSTING = (
    ("US", 16509, "AMAZON-02"),
    ("DE", 24940, "Hetzner Online GmbH"),
    ("US", 14061, "DIGITALOCEAN-ASN"),
    ("FR", 16276, "OVH SAS"),
)
NETWORK_NAMES = {asn: name for _, nets in COUNTRIES.values() for asn, name in nets}
NETWORK_NAMES |= {asn: name for _, asn, name in HOSTING}

_WIN = "Windows NT 10.0; Win64; x64"
_MAC = "Macintosh; Intel Mac OS X 10_15_7"
_KHTML = "AppleWebKit/537.36 (KHTML, like Gecko)"
_IOS = "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.6 Mobile/15E148"
# (weight, user agent, the screen classes it comes with)
BROWSERS = (
    (
        22,
        f"Mozilla/5.0 ({_WIN}) {_KHTML} Chrome/142.0.0.0 Safari/537.36",
        "laptop desktop",
    ),
    (
        6,
        f"Mozilla/5.0 ({_WIN}) {_KHTML} Chrome/142.0.0.0 Safari/537.36 Edg/142.0.0.0",
        "laptop desktop",
    ),
    (
        5,
        f"Mozilla/5.0 ({_WIN}; rv:145.0) Gecko/20100101 Firefox/145.0",
        "laptop desktop",
    ),
    (
        9,
        f"Mozilla/5.0 ({_MAC}) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/26.1 Safari/605.1.15",
        "laptop",
    ),
    (
        5,
        f"Mozilla/5.0 ({_MAC}) {_KHTML} Chrome/142.0.0.0 Safari/537.36",
        "laptop desktop",
    ),
    (
        2,
        "Mozilla/5.0 (X11; Linux x86_64; rv:145.0) Gecko/20100101 Firefox/145.0",
        "laptop desktop",
    ),
    (
        24,
        f"Mozilla/5.0 (iPhone; CPU iPhone OS 18_6 like Mac OS X) {_IOS} Safari/604.1",
        "phone",
    ),
    (
        18,
        f"Mozilla/5.0 (Linux; Android 10; K) {_KHTML} Chrome/142.0.0.0 Mobile Safari/537.36",
        "phone",
    ),
    (
        4,
        f"Mozilla/5.0 (Linux; Android 14; SM-S921B) {_KHTML} SamsungBrowser/28.0 Chrome/130.0.0.0 Mobile Safari/537.36",
        "phone",
    ),
    (5, f"Mozilla/5.0 (iPad; CPU OS 18_6 like Mac OS X) {_IOS} Safari/604.1", "tablet"),
)
CRAWLERS = (
    "Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)",
    "Mozilla/5.0 (compatible; bingbot/2.0; +http://www.bing.com/bingbot.htm)",
    f"Mozilla/5.0 {_KHTML}; compatible; GPTBot/1.2; +https://openai.com/gptbot)",
    "Mozilla/5.0 (compatible; AhrefsBot/7.0; +http://ahrefs.com/robot/)",
    "python-requests/2.32.3",
)
HEADLESS = (
    f"Mozilla/5.0 (X11; Linux x86_64) {_KHTML} HeadlessChrome/142.0.0.0 Safari/537.36"
)
SPAM_REFERRER = "https://darodar.com/"
# Of every 100 visitors, how many are people, and how many what the
# filtering leaves out.
VISITORS = (
    ("person", 84),
    ("crawler", 8),
    ("hosting", 5),
    ("headless", 2),
    ("spam", 1),
)


# ----- What they do -----


@dataclass(frozen=True)
class Step:
    """A page (`page`, or `missing` for a not-found one), or what is done on
    the page before: a custom event (`event`), a click on an outbound link
    (`out`) or on a file (`download`)."""

    kind: str
    value: str
    properties: dict[str, str] = field(default_factory=dict)


def page(url: str) -> Step:
    return Step("page", url)


@dataclass(frozen=True)
class DemoProject:
    name: str
    patterns: tuple[str, ...]
    label: str
    visits_per_day: int
    weekend: float  # a weekend day's visits, against a weekday's
    countries: tuple[tuple[str, int], ...]
    sources: tuple[tuple[str, int], ...]  # referrers; "" for none
    journeys: tuple[tuple[tuple[Step, ...], int], ...]
    fills: dict[str, tuple[str, ...]]  # what "{product}" in a URL can be
    slow: tuple[str, ...] = ()  # paths that load slowly
    consent_exempt: bool = False
    goals: tuple[tuple[GoalKind, str], ...] = ()
    funnel: tuple[str, tuple[tuple[GoalKind, str], ...]] | None = None
    newsletter: bool = False
    # (days ago, visits more that day, as a share of its usual ones, the
    # referrer that brought them, the note on the chart)
    spike: tuple[int, float, str, str] | None = None
    monitored: str = ""  # the hostname of the site whose uptime is shown


_SHOP, _WWW = (
    "https://shop.northwind-coffee.example",
    "https://www.northwind-coffee.example",
)
_DOCS, _BLOG = "https://docs.harbor.example", "https://blog.harbor.example"
_LIB = "https://www.citylibrary.example"

PROJECTS = (
    DemoProject(
        name="Northwind Coffee",
        patterns=("northwind-coffee.example", "*.northwind-coffee.example"),
        label="Clients",
        visits_per_day=140,
        weekend=1.15,
        countries=(
            ("FR", 50),
            ("BE", 10),
            ("CH", 7),
            ("DE", 6),
            ("GB", 5),
            ("US", 8),
            ("CA", 6),
            ("ES", 3),
            ("IT", 3),
            ("NL", 2),
        ),
        sources=(
            ("", 30),
            ("https://www.google.com/", 32),
            ("https://duckduckgo.com/", 5),
            ("https://www.bing.com/", 5),
            ("https://www.qwant.com/", 4),
            ("https://www.ecosia.org/", 3),
            ("https://l.instagram.com/", 7),
            ("https://m.facebook.com/", 4),
            ("https://www.pinterest.com/", 2),
        ),
        journeys=(
            (
                (
                    page(f"{_WWW}/"),
                    page(f"{_SHOP}/products/"),
                    page(f"{_SHOP}/products/{{product}}/"),
                    Step("event", "Add to cart", {"product": "{product}"}),
                    page(f"{_SHOP}/cart/"),
                    page(f"{_SHOP}/checkout/"),
                    page(f"{_SHOP}/checkout/thanks/"),
                ),
                50,
            ),
            (
                (
                    page(f"{_SHOP}/products/{{product}}/"),
                    Step("event", "Add to cart", {"product": "{product}"}),
                    page(f"{_SHOP}/cart/"),
                    page(f"{_SHOP}/checkout/"),
                    page(f"{_SHOP}/checkout/thanks/"),
                ),
                40,
            ),
            (
                (
                    page(f"{_WWW}/journal/{{post}}/"),
                    page(f"{_SHOP}/products/"),
                    page(f"{_SHOP}/products/{{product}}/"),
                ),
                30,
            ),
            (
                (
                    page(f"{_WWW}/"),
                    page(f"{_WWW}/about/"),
                    page(f"{_WWW}/cafes/"),
                    Step("out", "https://maps.example.org/northwind"),
                ),
                20,
            ),
            ((page(f"{_WWW}/"), Step("event", "Newsletter signup")), 10),
            (
                (
                    Step("missing", f"{_SHOP}/products/winter-blend-2024/"),
                    page(f"{_SHOP}/products/"),
                ),
                3,
            ),
        ),
        fills={
            "product": (
                "ethiopia-guji",
                "colombia-huila",
                "house-espresso",
                "decaf-peru",
                "kenya-nyeri",
                "brewing-kit",
            ),
            "post": (
                "how-to-brew-a-v60",
                "our-trip-to-huila",
                "why-light-roasts",
                "grinders-compared",
            ),
        },
        slow=("/products/",),
        goals=(
            (GoalKind.PAGE, "/checkout/thanks/"),
            (GoalKind.EVENT, "Add to cart"),
            (GoalKind.EVENT, "Newsletter signup"),
        ),
        funnel=(
            "Purchase",
            (
                (GoalKind.PAGE, "/products/*"),
                (GoalKind.EVENT, "Add to cart"),
                (GoalKind.PAGE, "/checkout/"),
                (GoalKind.PAGE, "/checkout/thanks/"),
            ),
        ),
        newsletter=True,
        monitored="shop.northwind-coffee.example",
    ),
    DemoProject(
        name="Harbor",
        patterns=("*.harbor.example",),
        label="Ours",
        visits_per_day=110,
        weekend=0.45,
        countries=(
            ("US", 28),
            ("DE", 12),
            ("FR", 10),
            ("GB", 10),
            ("IN", 12),
            ("NL", 5),
            ("CA", 5),
            ("JP", 5),
            ("ES", 3),
            ("IT", 3),
            ("CH", 2),
            ("BE", 2),
        ),
        sources=(
            ("", 22),
            ("https://www.google.com/", 32),
            ("https://duckduckgo.com/", 12),
            ("https://github.com/", 10),
            ("https://stackoverflow.com/", 8),
            ("https://www.reddit.com/", 4),
            ("https://mastodon.social/", 4),
            ("https://news.ycombinator.com/", 2),
        ),
        journeys=(
            (
                (
                    page(f"{_DOCS}/"),
                    page(f"{_DOCS}/getting-started/"),
                    Step("event", "Copy code", {"language": "shell"}),
                    page(f"{_DOCS}/guide/{{topic}}/"),
                    page(f"{_DOCS}/reference/api/"),
                ),
                5,
            ),
            (
                (
                    page(f"{_DOCS}/guide/{{topic}}/"),
                    Step("event", "Copy code", {"language": "python"}),
                    page(f"{_DOCS}/guide/{{topic}}/"),
                ),
                5,
            ),
            ((page(f"{_DOCS}/reference/api/"), page(f"{_DOCS}/reference/cli/")), 3),
            (
                (
                    page(f"{_BLOG}/posts/{{post}}/"),
                    page(f"{_DOCS}/getting-started/"),
                    Step("out", "https://forum.harbor-users.example/"),
                ),
                3,
            ),
            (
                (
                    page(f"{_DOCS}/"),
                    page(f"{_DOCS}/changelog/"),
                    Step("download", f"{_DOCS}/files/harbor-handbook.pdf"),
                ),
                2,
            ),
            (
                (
                    Step("missing", f"{_DOCS}/v1/getting-started/"),
                    page(f"{_DOCS}/getting-started/"),
                ),
                2,
            ),
            ((page(f"{_DOCS}/privacy/"),), 1),
        ),
        fills={
            "topic": (
                "installation",
                "configuration",
                "deploying",
                "plugins",
                "upgrading",
                "troubleshooting",
            ),
            "post": (
                "harbor-3-0",
                "a-faster-scheduler",
                "plugins-in-rust",
                "year-in-review",
            ),
        },
        slow=("/reference/api/",),
        consent_exempt=True,
        goals=((GoalKind.PAGE, "/getting-started/"), (GoalKind.EVENT, "File download")),
        spike=(
            17,
            4.0,
            "https://news.ycombinator.com/item?id=46012345",
            "On the front page of Hacker News",
        ),
    ),
    DemoProject(
        name="City Library",
        patterns=("citylibrary.example",),
        label="Clients",
        visits_per_day=45,
        weekend=0.7,
        countries=(("FR", 92), ("BE", 3), ("CH", 2), ("DE", 1), ("GB", 1), ("US", 1)),
        sources=(
            ("", 40),
            ("https://www.google.com/", 35),
            ("https://www.qwant.com/", 8),
            ("https://m.facebook.com/", 8),
            ("https://www.ville.example/", 9),
        ),
        journeys=(
            ((page(f"{_LIB}/"), page(f"{_LIB}/opening-hours/")), 5),
            (
                (
                    page(f"{_LIB}/"),
                    page(f"{_LIB}/catalogue/"),
                    page(f"{_LIB}/catalogue/search/"),
                ),
                4,
            ),
            (
                (
                    page(f"{_LIB}/events/"),
                    page(f"{_LIB}/events/{{event}}/"),
                    Step("event", "Book a seat", {"event": "{event}"}),
                ),
                3,
            ),
            ((page(f"{_LIB}/privacy/"),), 1),
        ),
        fills={
            "event": ("story-time", "comics-workshop", "author-talk", "repair-cafe")
        },
        consent_exempt=True,
        goals=((GoalKind.EVENT, "Book a seat"),),
    ),
)
