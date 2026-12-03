"""What each webhook gets of an alert, and how a receiver checks that it
came from us."""

from __future__ import annotations

import base64
import hmac
import json
from datetime import UTC, datetime
from hashlib import sha256
from uuid import uuid4

from passerby.alerts.send import Alert, signature, webhook_request, webhook_secret
from passerby.projects.models import Project

NOW = datetime(2026, 12, 3, 9, 0, tzinfo=UTC)
ALERT = Alert(
    subject="Lab: Traffic down 60%", text="Lab: Traffic down 60%. …", event="drop"
)
LINK = "https://stats/projects/p/"


def request(url: str) -> tuple[str, dict[str, object]]:
    project = Project(id=uuid4(), name="Lab", webhook_url=url)
    to, body = webhook_request(project, ALERT, LINK)
    return str(to), body


def test_each_service_reads_its_own_form() -> None:
    slack = "https://hooks.slack.com/services/T/B/x"
    discord = "https://discord.com/api/webhooks/1/x"
    assert request(slack) == (slack, {"text": ALERT.text})
    assert request(discord) == (discord, {"content": ALERT.text})
    assert request("https://api.pushover.net/1/messages.json?token=app&user=me") == (
        "https://api.pushover.net/1/messages.json",  # the keys go in the body
        {
            "token": "app",
            "user": "me",
            "title": ALERT.subject,
            "message": ALERT.text,
            "url": LINK,
        },
    )


def test_any_other_address_gets_the_parts_too() -> None:
    project = Project(id=uuid4(), name="Lab", webhook_url="https://ci.example/hook")

    _, body = webhook_request(project, ALERT, LINK)

    assert body == {
        "text": ALERT.text,  # what Mattermost shows
        "subject": ALERT.subject,
        "event": "drop",
        "project": {"id": str(project.id), "name": "Lab"},
        "link": LINK,
    }


def test_a_receiver_checks_the_signature() -> None:
    """As Standard Webhooks' libraries do, with the secret alone."""
    secret = webhook_secret()
    content = json.dumps({"text": "x"}).encode()

    headers = signature(secret, content, NOW)

    key = base64.b64decode(secret.removeprefix("whsec_"))
    signed = f"{headers['webhook-id']}.{headers['webhook-timestamp']}.".encode()
    expected = hmac.new(key, signed + content, sha256).digest()
    version, digest = headers["webhook-signature"].split(",")
    assert version == "v1"
    assert hmac.compare_digest(base64.b64decode(digest), expected)
    assert headers["webhook-timestamp"] == str(int(NOW.timestamp()))
    assert signature(secret, content, NOW)["webhook-id"] != headers["webhook-id"]
    assert len(base64.b64decode(secret.removeprefix("whsec_"))) == 24
