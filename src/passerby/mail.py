"""Sending mail: alerts and reports, from the worker, through the SMTP server
the settings name (Hop3's email addon: a local relay, no authentication)."""

from __future__ import annotations

import asyncio
import smtplib
from email.message import EmailMessage
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from passerby.config import Settings

# What the SMTP server gets to answer, in seconds.
SMTP_TIMEOUT = 30


def message(settings: Settings, to: str, subject: str, text: str) -> EmailMessage:
    """A plain-text message, from the instance's address. The subject on one
    line: it names projects and organizations, whose names come from forms
    and dumps, and a line break in a header raises."""
    mail = EmailMessage()
    mail["From"] = settings.smtp_from
    mail["To"] = to
    mail["Subject"] = " ".join(subject.split())
    mail.set_content(text)
    return mail


def _send(settings: Settings, mail: EmailMessage) -> None:
    with smtplib.SMTP(
        settings.smtp_host, settings.smtp_port, timeout=SMTP_TIMEOUT
    ) as server:
        server.send_message(mail)


async def send(settings: Settings, mail: EmailMessage) -> None:
    """Hand a message to the SMTP server; OSError (smtplib.SMTPException is
    one) if it can't be."""
    await asyncio.to_thread(_send, settings, mail)
