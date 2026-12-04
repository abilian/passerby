"""What a chat reads of an incident, and what may be watched."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

from passerby.alerts.send import incident_alert
from passerby.config import Settings
from passerby.liveness.checks import Change
from passerby.liveness.models import Incident
from passerby.liveness.status import watchable
from passerby.mail import message
from passerby.projects.models import Site
from passerby.text import lasted, when

START = datetime(2026, 11, 16, 14, 2, tzinfo=UTC)


def test_lasted() -> None:
    assert lasted(timedelta(seconds=20)) == "1 min"
    assert lasted(timedelta(minutes=12)) == "12 min"
    assert lasted(timedelta(hours=3, minutes=5)) == "3 h 05 min"
    assert lasted(timedelta(days=2, hours=4, minutes=30)) == "2 d 4 h"


def test_a_site_is_watched_on_its_own_hostname() -> None:
    assert watchable("https://example.com/health", "example.com")
    assert watchable("http://example.com:8080/", "example.com")
    assert watchable("https://www.example.com/", "example.com")  # its site's
    assert not watchable("https://localhost/", "example.com")
    assert not watchable("https://example.com.evil.net/", "example.com")
    assert not watchable("ftp://example.com/", "example.com")
    assert not watchable("http://[x/", "example.com")
    # Addresses urlsplit takes and httpx refuses: one would stop every check.
    assert not watchable("https://example.com:443x/", "example.com")
    assert not watchable("http://300.1.1.1/", "300.1.1.1")


def test_incident_messages() -> None:
    site = Site(project_id=uuid4(), hostname="example.com")
    incident = Incident(started_at=START, reason="HTTP 502 Bad Gateway")

    link = f" https://stats/projects/{site.project_id}/"
    down = incident_alert(Change(site, incident, "down"), "Europe/Paris", "")
    still = incident_alert(Change(site, incident, "still-down"), "Europe/Paris", "")
    incident.ended_at = START + timedelta(minutes=12)
    back = incident_alert(Change(site, incident, "up"), "UTC", link)

    since = when(START, "Europe/Paris")  # 16 Nov 15:02, the year added in 2027
    assert down.subject == "example.com is down"
    assert down.text == f"example.com is down since {since}: HTTP 502 Bad Gateway."
    assert (still.subject, still.event) == ("example.com is still down", "still-down")
    assert (
        still.text == f"example.com is still down, since {since}: HTTP 502 Bad Gateway."
    )
    assert back.subject == "example.com is back up"
    assert back.text == f"example.com is back up, after 12 min.{link}"


def test_a_subject_is_one_line() -> None:
    """Names come from forms and dumps; a line break in a header raises."""
    settings = Settings(DATABASE_URL="sqlite://", DEBUG=True, SMTP_FROM="a@b.example")

    mail = message(settings, "x@example.com", "Shop\nBcc: y@example.com: down", "t")

    assert mail["Subject"] == "Shop Bcc: y@example.com: down"
    assert mail["Bcc"] is None
