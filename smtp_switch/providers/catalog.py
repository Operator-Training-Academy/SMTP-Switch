"""Non-secret connection suggestions, independent of configured accounts."""

import re
from urllib.parse import urlsplit

from sqlalchemy import select

from smtp_switch.db.models import Preference
from smtp_switch.db.session import session_scope


def preset(label, domain, host, username="", hint="SMTP username and password"):
    return {"label": label, "domain": domain, "host": host, "username": username,
            "hint": hint, "port": 587, "mode": "starttls"}


CATALOG = [
    preset("SMTP2GO", "smtp2go.com", "mail.smtp2go.com"),
    preset("SendPulse", "sendpulse.com", "smtp-pulse.com"),
    preset("Brevo", "brevo.com", "smtp-relay.brevo.com", hint="SMTP login and SMTP key"),
    preset("Mailjet", "mailjet.com", "in-v3.mailjet.com", hint="API key and secret key"),
    preset("Mailtrap", "mailtrap.io", "live.smtp.mailtrap.io", "api", "Live sending API token"),
    preset("Mailtrap EU", "eu.mailtrap.io", "live.smtp.eu.mailtrap.io", "api", "EU API token"),
    preset("Resend", "resend.com", "smtp.resend.com", "resend", "Use your API key as password"),
    preset("Maileroo", "maileroo.com", "smtp.maileroo.com"),
    preset("Mailgun", "mailgun.com", "smtp.mailgun.org"),
    preset("Mailgun EU", "eu.mailgun.org", "smtp.eu.mailgun.org"),
    preset("Elastic Email", "elasticemail.com", "smtp.elasticemail.com"),
    preset("AhaSend", "ahasend.com", "send.ahasend.com"),
    preset("MailerSend", "mailersend.com", "smtp.mailersend.net"),
    preset("Postmark", "postmarkapp.com", "smtp.postmarkapp.com", hint="Transactional SMTP token"),
    preset("TurboSMTP", "serversmtp.com", "pro.turbo-smtp.com"),
    preset("TurboSMTP EU", "eu.turbo-smtp.com", "pro.eu.turbo-smtp.com"),
    {"label": "OneSignal", "domain": "onesignal.com", "api_only": True},
]


def hostname(value: str) -> str:
    parsed = urlsplit(value if "://" in value else "//" + value)
    host = (parsed.hostname or "").rstrip(".")
    if parsed.username is not None or len(host) > 253 or not all(
        re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", part) for part in host.split(".")
    ):
        raise ValueError("Invalid hostname")
    return host


async def catalog() -> list[dict]:
    async with session_scope() as db:
        saved = await db.scalars(select(Preference).where(Preference.key.like("preset:%")))
        return CATALOG + [p.value for p in saved]
