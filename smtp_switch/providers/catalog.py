"""Non-secret connection suggestions, independent of configured accounts."""

import re
from urllib.parse import urlsplit

from sqlalchemy import select

from smtp_switch.db.models import Preference
from smtp_switch.db.session import session_scope


def preset(label, domain, host, username="", hint="SMTP username and password", adapter=None,
           api_region="global"):
    return {"label": label, "domain": domain, "host": host, "username": username,
            "hint": hint, "port": 587, "mode": "starttls", "adapter": adapter,
            "api_region": api_region}


CATALOG = [
    preset("SMTP2GO", "smtp2go.com", "mail.smtp2go.com", adapter="smtp2go"),
    preset("SendPulse", "sendpulse.com", "smtp-pulse.com", adapter="sendpulse"),
    preset("Brevo", "brevo.com", "smtp-relay.brevo.com", hint="SMTP login and SMTP key",
           adapter="brevo"),
    preset("Mailjet", "mailjet.com", "in-v3.mailjet.com", hint="API key and secret key",
           adapter="mailjet"),
    preset("Mailtrap", "mailtrap.io", "live.smtp.mailtrap.io", "api", "Live sending API token",
           adapter="mailtrap"),
    preset("Mailtrap EU", "eu.mailtrap.io", "live.smtp.eu.mailtrap.io", "api", "EU API token",
           adapter="mailtrap", api_region="eu"),
    preset("Resend", "resend.com", "smtp.resend.com", "resend", "Use your API key as password",
           adapter="resend"),
    preset("Maileroo", "maileroo.com", "smtp.maileroo.com", adapter="maileroo"),
    preset("Mailgun", "mailgun.com", "smtp.mailgun.org", adapter="mailgun", api_region="us"),
    preset("Mailgun EU", "eu.mailgun.org", "smtp.eu.mailgun.org", adapter="mailgun",
           api_region="eu"),
    preset("Elastic Email", "elasticemail.com", "smtp.elasticemail.com", adapter="elasticemail"),
    preset("AhaSend", "ahasend.com", "send.ahasend.com", adapter="ahasend"),
    preset("MailerSend", "mailersend.com", "smtp.mailersend.net", adapter="mailersend"),
    preset("Postmark", "postmarkapp.com", "smtp.postmarkapp.com",
           hint="Transactional SMTP token", adapter="postmark"),
    preset("TurboSMTP", "serversmtp.com", "pro.turbo-smtp.com"),
    preset("TurboSMTP EU", "eu.turbo-smtp.com", "pro.eu.turbo-smtp.com"),
    {"label": "EmailLabs", "domain": "emaillabs.io", "api_only": True, "adapter": "emaillabs"},
    {"label": "OneSignal", "domain": "onesignal.com", "api_only": True, "adapter": "onesignal"},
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
