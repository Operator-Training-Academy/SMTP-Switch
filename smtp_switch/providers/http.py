"""Fixed-origin transactional adapters. No redirects, automatic replay or raw error logging."""

from __future__ import annotations

import base64
import html
import json
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from email import policy
from email.parser import BytesParser
from email.utils import parsedate_to_datetime
from typing import Any

import aiohttp

from smtp_switch.config import ProviderAPI
from smtp_switch.dispatch import sender
from smtp_switch.providers.discovery import public_socket

API_SPECS: dict[str, dict[str, Any]] = {
    "smtp2go": {
        "endpoint": "https://api.smtp2go.com/v3/email/mime", "key": "API key", "region": True,
        "regions": ["global", "us", "eu", "eea", "au"],
    },
    "sendpulse": {
        "endpoint": "https://api.sendpulse.com/smtp/emails", "key": "Client ID",
        "secret": "Client secret",
        "token_endpoint": "https://api.sendpulse.com/oauth/access_token",
    },
    "brevo": {"endpoint": "https://api.brevo.com/v3/smtp/email", "key": "API key"},
    "mailjet": {
        "endpoint": "https://api.mailjet.com/v3.1/send", "key": "API key", "secret": "Secret key",
    },
    "mailtrap": {
        "endpoint": "https://send.api.mailtrap.io/api/send", "key": "API token", "region": True,
        "regions": ["global", "eu"], "stream": "Delivery stream",
        "stream_hint": "transactional or bulk",
    },
    "resend": {"endpoint": "https://api.resend.com/emails", "key": "API key"},
    "mailgun": {
        "endpoint": "https://api.mailgun.net/v3/{domain}/messages", "key": "API key",
        "domain": True, "region": True, "regions": ["global", "us", "eu"],
    },
    "elasticemail": {
        "endpoint": "https://api.elasticemail.com/v5/emails/transactional", "key": "API key",
    },
    "ahasend": {
        "endpoint": "https://api.ahasend.com/v2/accounts/{account_id}/messages",
        "key": "API key", "account": "Account ID",
    },
    "mailersend": {"endpoint": "https://api.mailersend.com/v1/email", "key": "API token"},
    "postmark": {
        "endpoint": "https://api.postmarkapp.com/email", "key": "Server token",
        "stream": "Message stream", "stream_hint": "outbound",
    },
    "emaillabs": {
        "endpoint": "https://api.emaillabs.io/v2.1/email", "key": "Application key",
        "secret": "Authorization key", "smtp_account": "SMTP account",
    },
    "onesignal": {
        "endpoint": "https://api.onesignal.com/notifications?c=email", "key": "REST API key",
    },
}
ENDPOINTS = {adapter: spec["endpoint"] for adapter, spec in API_SPECS.items()}
PROBES = {
    "smtp2go": ("POST", "https://api.smtp2go.com/v3/api/echo"),
    "mailtrap": ("GET", "https://mailtrap.io/api/accounts"),
    "mailjet": ("GET", "https://api.mailjet.com/v3/REST/sender"),
    "elasticemail": ("GET", "https://api.elasticemail.com/v5/domains"),
    "resend": ("GET", "https://api.resend.com/domains"),
    "onesignal": ("GET", "https://api.onesignal.com/notifications?app_id={app_id}&limit=1"),
    "emaillabs": ("OPTIONS", "https://api.emaillabs.io/v2.1/email/smtpAccount"),
    "ahasend": ("GET", "https://api.ahasend.com/v2/accounts/{account_id}/domains"),
    "brevo": ("GET", "https://api.brevo.com/v3/account"),
    "mailgun": ("GET", "https://api.mailgun.net/v3/domains/{domain}"),
    "mailersend": ("GET", "https://api.mailersend.com/v1/domains"),
    "postmark": ("GET", "https://api.postmarkapp.com/server"),
}
SENDPULSE_TOKEN_URL = "https://api.sendpulse.com/oauth/access_token"
_SENDPULSE_TOKENS: dict[tuple[str, str], tuple[str, float]] = {}


@dataclass(frozen=True)
class ParsedMessage:
    from_header: str
    from_name: str
    from_address: str
    to_name: str
    to_address: str
    subject: str
    text: str | None
    html: str | None
    reply_to: str | None
    attachments: list[dict[str, str]]


def _basic(username: str, password: str) -> str:
    encoded = base64.b64encode(f"{username}:{password}".encode()).decode()
    return f"Basic {encoded}"


def _endpoint(api: ProviderAPI) -> str:
    if api.adapter == "discovered":
        assert api.discovered
        return api.discovered.endpoint
    url = ENDPOINTS[api.adapter]
    if api.adapter == "smtp2go":
        regional = {"us": "us-api.smtp2go.com", "eu": "eu-api.smtp2go.com",
                    "eea": "eu2-api.smtp2go.com", "au": "au-api.smtp2go.com"}
        if api.region in regional:
            url = url.replace("api.smtp2go.com", regional[api.region])
    if api.adapter == "mailgun" and api.region == "eu":
        url = url.replace("api.mailgun.net", "api.eu.mailgun.net")
    if api.adapter == "mailtrap" and api.region == "eu":
        url = url.replace("send.api.mailtrap.io", "send.api.eu.mailtrap.io")
    if api.adapter == "mailtrap" and api.stream == "bulk":
        url = url.replace("send.api", "bulk.api")
    return url.format(domain=api.domain or "", account_id=api.account_id or "")


def _probe_target(api: ProviderAPI) -> tuple[str, str] | None:
    """Non-sending credential check. Never use a live send endpoint."""
    if api.adapter not in PROBES:
        return None
    method, url = PROBES[api.adapter]
    url = url.format(
        app_id=api.app_id or "", account_id=api.account_id or "", domain=api.domain or "",
    )
    if api.adapter == "smtp2go":
        regional = {"us": "us-api.smtp2go.com", "eu": "eu-api.smtp2go.com",
                    "eea": "eu2-api.smtp2go.com", "au": "au-api.smtp2go.com"}
        if api.region in regional:
            url = url.replace("api.smtp2go.com", regional[api.region])
    if api.adapter == "mailtrap" and api.region == "eu":
        url = url.replace("://mailtrap.io", "://eu.mailtrap.io")
    if api.adapter == "mailgun" and api.region == "eu":
        url = url.replace("api.mailgun.net", "api.eu.mailgun.net")
    return method, url


async def _sendpulse_token(api: ProviderAPI) -> str | None:
    assert api.secret
    identity = (api.key, api.secret)
    cached = _SENDPULSE_TOKENS.get(identity)
    if cached and cached[1] > time.monotonic() + 30:
        return cached[0]
    try:
        timeout = aiohttp.ClientTimeout(total=api.timeout_seconds)
        async with aiohttp.ClientSession(timeout=timeout) as client, client.post(
            SENDPULSE_TOKEN_URL,
            data={"grant_type": "client_credentials", "client_id": api.key,
                  "client_secret": api.secret},
            allow_redirects=False,
        ) as response:
            if not 200 <= response.status < 300:
                return None
            data = await response.json(content_type=None)
    except (aiohttp.ClientError, OSError, ValueError):
        return None
    token = data.get("access_token") if isinstance(data, dict) else None
    expires = data.get("expires_in", 3600) if isinstance(data, dict) else 3600
    if not isinstance(token, str) or not token:
        return None
    try:
        lifetime = max(60, int(expires))
    except (TypeError, ValueError):
        lifetime = 3600
    _SENDPULSE_TOKENS[identity] = (token, time.monotonic() + lifetime)
    return token


async def headers(api: ProviderAPI) -> dict[str, str] | None:
    if api.adapter == "smtp2go":
        return {"X-Smtp2go-Api-Key": api.key}
    if api.adapter == "brevo":
        return {"api-key": api.key}
    if api.adapter == "mailjet":
        return {"Authorization": _basic(api.key, api.secret or "")}
    if api.adapter == "mailgun":
        return {"Authorization": _basic("api", api.key)}
    if api.adapter == "elasticemail":
        return {"X-Auth-Token": api.key}
    if api.adapter == "ahasend":
        return {"Authorization": f"Bearer {api.key}"}
    if api.adapter == "postmark":
        return {"X-Postmark-Server-Token": api.key}
    if api.adapter == "emaillabs":
        return {"Application-Key": api.key, "Authorization": api.secret or ""}
    if api.adapter == "onesignal":
        return {"Authorization": f"Key {api.key}"}
    if api.adapter == "sendpulse":
        token = await _sendpulse_token(api)
        return {"Authorization": f"Bearer {token}"} if token else None
    if api.adapter == "discovered":
        assert api.discovered
        if api.discovered.auth == "bearer":
            return {api.discovered.auth_header: f"Bearer {api.key}"}
        return {api.discovered.auth_header: api.key}
    return {"Authorization": f"Bearer {api.key}"}


def _parse(raw: bytes, origin: str, recipients: list[str]) -> ParsedMessage | None:
    try:
        message = BytesParser(policy=policy.default).parsebytes(raw)
        if (len(recipients) != 1 or not origin or message.defects
                or any(key.lower() in {"bcc", "cc", "sender", "return-path"}
                       or key.lower().startswith("resent-") for key in message)):
            return None
        for field, expected in (("From", origin), ("To", recipients[0])):
            if len(message.get_all(field, [])) != 1 or message[field].defects:
                return None
            if [address.addr_spec for address in message[field].addresses] != [expected]:
                return None
        if len(message.get_all("Subject", [])) != 1 or len(message.get_all("Reply-To", [])) > 1:
            return None
        reply = message.get("Reply-To")
        if reply and (reply.defects or len(reply.addresses) != 1):
            return None
        safe = {"from", "to", "subject", "date", "message-id", "mime-version", "content-type",
                "content-transfer-encoding", "reply-to"}
        if any(key.lower() not in safe for key in message) or not message.get("Subject"):
            return None
        bodies: dict[str, str] = {}
        attachments = []
        for part in message.walk():
            kind = part.get_content_type()
            if part.defects or part.get("Content-ID"):
                return None
            if kind in ("multipart/alternative", "multipart/mixed") and part.is_multipart():
                continue
            if part.is_multipart() or kind in ("text/calendar", "application/pkcs7-mime"):
                return None
            filename = part.get_filename()
            if part.get_content_disposition() == "attachment" and filename:
                content = part.get_payload(decode=True)
                if not isinstance(content, bytes):
                    return None
                attachments.append({"filename": filename, "content":
                                    base64.b64encode(content).decode(), "content_type": kind})
            elif kind in ("text/plain", "text/html") and not part.get_filename():
                key = "html" if kind == "text/html" else "text"
                if key in bodies:
                    return None
                bodies[key] = part.get_content(errors="strict")
            else:
                return None
        if not any(bodies.values()):
            return None
        from_address = message["From"].addresses[0]
        to_address = message["To"].addresses[0]
        return ParsedMessage(
            from_header=str(message["From"]), from_name=from_address.display_name or "",
            from_address=origin, to_name=to_address.display_name or "", to_address=recipients[0],
            subject=str(message["Subject"]), text=bodies.get("text"), html=bodies.get("html"),
            reply_to=reply.addresses[0].addr_spec if reply else None, attachments=attachments,
        )
    except (ValueError, TypeError, LookupError, AttributeError, RecursionError):
        return None


def _addresses(message: ParsedMessage) -> tuple[dict[str, str], dict[str, str]]:
    sender = {"email": message.from_address}
    recipient = {"email": message.to_address}
    if message.from_name:
        sender["name"] = message.from_name
    if message.to_name:
        recipient["name"] = message.to_name
    return sender, recipient


def _attachments(
    adapter: str, attachments: list[dict[str, str]],
) -> list[dict] | dict[str, str] | None:
    if not attachments:
        return []
    if adapter in {"resend", "mailgun"}:
        return attachments
    if adapter == "brevo":
        return [{"name": item["filename"], "content": item["content"]} for item in attachments]
    if adapter == "mailjet":
        return [{"Filename": item["filename"], "ContentType": item["content_type"],
                 "Base64Content": item["content"]} for item in attachments]
    if adapter == "mailtrap":
        return [{"filename": item["filename"], "content": item["content"],
                 "type": item["content_type"], "disposition": "attachment"} for item in attachments]
    if adapter == "sendpulse":
        return {item["filename"]: item["content"] for item in attachments}
    if adapter == "mailersend":
        return [{"filename": item["filename"], "content": item["content"],
                 "disposition": "attachment"} for item in attachments]
    if adapter == "postmark":
        return [{"Name": item["filename"], "Content": item["content"],
                 "ContentType": item["content_type"]} for item in attachments]
    if adapter == "ahasend":
        return [{"file_name": item["filename"], "content_type": item["content_type"],
                 "base64": True, "data": item["content"]} for item in attachments]
    if adapter == "emaillabs":
        return [{"fileName": item["filename"], "fileMime": item["content_type"],
                 "fileContent": item["content"], "inline": False} for item in attachments]
    return None


def _party(email: str, name: str, *, min_name: int = 1, max_name: int = 255) -> dict[str, str]:
    party = {"email": email}
    if name and min_name <= len(name) <= max_name:
        party["name"] = name
    return party


def _set_path(body: dict, path: str, value) -> None:
    current = body
    parts = path.split(".")
    for part in parts[:-1]:
        current = current.setdefault(part, {})
    current[parts[-1]] = value


def _path_value(data: dict, path: str) -> object | None:
    current: object = data
    for part in path.split("."):
        if not isinstance(current, dict):
            return None
        current = current.get(part)
    return current


def discovered_test_payload(api: ProviderAPI, recipient: str) -> dict:
    """Build the one explicit, operator-requested message used to test a discovered API."""
    assert api.adapter == "discovered" and api.discovered
    values = {
        "from": "smtp-switch-test@invalid.example", "to": [recipient],
        "subject": "SMTP-Switch API verification", "text": "This is an API verification email.",
        "html": "<p>This is an API verification email.</p>", "reply_to": None,
    }
    body: dict = {}
    for source, target in api.discovered.mapping.items():
        value = values[source]
        if value is not None:
            _set_path(body, target, value)
    return body


def payload(api: ProviderAPI, raw: bytes, origin: str, recipients: list[str]) -> dict | None:
    message = _parse(raw, origin, recipients)
    if message is None:
        return None
    if api.adapter == "smtp2go":
        return {"mime_email": base64.b64encode(raw).decode(), "fastaccept": False}
    if api.adapter == "onesignal":
        if len(message.attachments) or (message.text is not None and message.html is not None):
            return None
        html_body = message.html or f"<pre>{html.escape(message.text or '')}</pre>"
        if "{{" in html_body or "{%" in html_body or "{{" in message.subject:
            return None
        result = {"app_id": str(api.app_id), "email_to": [message.to_address],
                  "email_subject": message.subject, "email_body": html_body,
                  "email_from_address": message.from_address, "disable_email_click_tracking": True}
        if message.from_name:
            result["email_from_name"] = message.from_name
        if message.reply_to:
            result["email_reply_to_address"] = message.reply_to
        return result
    if api.adapter == "discovered":
        if message.attachments:
            return None
        assert api.discovered
        values = {
            "from": message.from_header, "to": [message.to_address], "subject": message.subject,
            "text": message.text, "html": message.html, "reply_to": message.reply_to,
        }
        body: dict = {}
        for source, target in api.discovered.mapping.items():
            value = values[source]
            if value is not None:
                _set_path(body, target, value)
        return body
    attachments = _attachments(api.adapter, message.attachments)
    if attachments is None:
        return None
    sender, recipient = _addresses(message)
    if api.adapter == "resend":
        return {"from": message.from_header, "to": [message.to_address], "subject": message.subject,
                **({"text": message.text} if message.text is not None else {}),
                **({"html": message.html} if message.html is not None else {}),
                **({"attachments": attachments} if attachments else {}),
                **({"reply_to": message.reply_to} if message.reply_to else {})}
    if api.adapter == "sendpulse":
        email = {"subject": message.subject, "from": sender, "to": [recipient],
                 **({"text": message.text} if message.text is not None else {}),
                 **({"html": base64.b64encode(message.html.encode()).decode()}
                    if message.html else {}),
                 **({"reply_to": {"email": message.reply_to}} if message.reply_to else {}),
                 **({"attachments_binary": attachments} if attachments else {})}
        return {"email": email}
    if api.adapter == "brevo":
        return {"sender": sender, "to": [recipient], "subject": message.subject,
                **({"textContent": message.text} if message.text is not None else {}),
                **({"htmlContent": message.html} if message.html is not None else {}),
                **({"replyTo": {"email": message.reply_to}} if message.reply_to else {}),
                **({"attachment": attachments} if attachments else {})}
    if api.adapter == "mailjet":
        content = {"From": {"Email": sender["email"], "Name": sender.get("name", "")},
                   "To": [{"Email": recipient["email"], "Name": recipient.get("name", "")}],
                   "Subject": message.subject,
                   **({"TextPart": message.text} if message.text is not None else {}),
                   **({"HTMLPart": message.html} if message.html is not None else {}),
                   **({"ReplyTo": {"Email": message.reply_to}} if message.reply_to else {}),
                   **({"Attachments": attachments} if attachments else {})}
        return {"Messages": [content]}
    if api.adapter == "mailtrap":
        return {"from": sender, "to": [recipient], "subject": message.subject,
                **({"text": message.text} if message.text is not None else {}),
                **({"html": message.html} if message.html is not None else {}),
                **({"reply_to": {"email": message.reply_to}} if message.reply_to else {}),
                **({"attachments": attachments} if attachments else {})}
    if api.adapter == "mailgun":
        return {"from": message.from_header, "to": message.to_address, "subject": message.subject,
                **({"text": message.text} if message.text is not None else {}),
                **({"html": message.html} if message.html is not None else {}),
                **({"h:Reply-To": message.reply_to} if message.reply_to else {}),
                **({"attachment": message.attachments} if message.attachments else {})}
    if api.adapter == "elasticemail":
        content = {"From": message.from_header, "Subject": message.subject,
                   "Body": ([{"ContentType": "PlainText", "Content": message.text}]
                            if message.text is not None else [])
                   + ([{"ContentType": "Html", "Content": message.html}]
                      if message.html is not None else [])}
        return {"Recipients": {"To": [message.to_address]}, "Content": content,
                **({"ReplyTo": message.reply_to} if message.reply_to else {})}
    if api.adapter == "ahasend":
        return {"from": sender, "recipients": [recipient], "subject": message.subject,
                **({"text_content": message.text} if message.text is not None else {}),
                **({"html_content": message.html} if message.html is not None else {}),
                **({"reply_to": {"email": message.reply_to}} if message.reply_to else {}),
                **({"attachments": attachments} if attachments else {})}
    if api.adapter == "mailersend":
        return {"from": sender, "to": [recipient], "subject": message.subject,
                **({"text": message.text} if message.text is not None else {}),
                **({"html": message.html} if message.html is not None else {}),
                **({"reply_to": {"email": message.reply_to}} if message.reply_to else {}),
                **({"attachments": attachments} if attachments else {})}
    if api.adapter == "postmark":
        return {"From": message.from_header, "To": message.to_address, "Subject": message.subject,
                "MessageStream": api.stream or "outbound",
                **({"TextBody": message.text} if message.text else {}),
                **({"HtmlBody": message.html} if message.html else {}),
                **({"ReplyTo": message.reply_to} if message.reply_to else {}),
                **({"Attachments": attachments} if attachments else {})}
    if api.adapter == "emaillabs":
        content = {}
        if message.text is not None:
            content["text"] = message.text
        if message.html is not None:
            content["html"] = message.html
        submitted: dict[str, Any] = {
            "subject": message.subject, "smtpAccount": api.smtp_account, "content": content,
            "from": _party(message.from_address, message.from_name, min_name=2, max_name=64),
            "to": [_party(message.to_address, message.to_name, min_name=2, max_name=64)],
            "headers": {"X-TRACKING-OFF": "1"},
        }
        if message.reply_to:
            submitted["replyTo"] = {"email": message.reply_to}
        if attachments:
            submitted["attachments"] = attachments
        return submitted
    return None


def retry_seconds(value: str) -> int:
    try:
        if value.isdecimal():
            return max(1, min(int(value), 31_536_000))
        delta = parsedate_to_datetime(value) - datetime.now(UTC)
        return max(1, min(int(delta.total_seconds()) + 1, 31_536_000))
    except (TypeError, ValueError, OverflowError):
        return 60


def _remote_id(adapter: str, data: dict, response_headers: dict[str, str],
               response_id_path: str | None = None) -> str | None:
    if adapter == "discovered":
        value = _path_value(data, response_id_path or "") if response_id_path else None
        return value if isinstance(value, str) else None
    if adapter == "smtp2go":
        info = data.get("data")
        return info.get("email_id") if isinstance(info, dict) else data.get("request_id")
    if adapter == "brevo":
        return data.get("messageId")
    if adapter == "mailjet":
        messages = data.get("Messages")
        if isinstance(messages, list) and messages and isinstance(messages[0], dict):
            if str(messages[0].get("Status", "")).lower() != "success":
                return None
            recipients = messages[0].get("To")
            if isinstance(recipients, list) and recipients and isinstance(recipients[0], dict):
                return recipients[0].get("MessageUUID") or str(recipients[0].get("MessageID") or "")
        return None
    if adapter == "mailtrap":
        ids = data.get("message_ids")
        return ids[0] if data.get("success") and isinstance(ids, list) and ids else None
    if adapter == "sendpulse":
        info = data.get("data")
        if data.get("result") is True:
            return data.get("id") or (info.get("id") if isinstance(info, dict) else None)
        return None
    if adapter == "elasticemail":
        info = data.get("data")
        if isinstance(info, dict):
            return info.get("TransactionId") or info.get("MessageId")
        return None
    if adapter == "ahasend":
        entries = data.get("data")
        if isinstance(entries, list) and entries and isinstance(entries[0], dict):
            status = entries[0].get("status")
            return entries[0].get("id") if status in {"queued", "scheduled"} else None
        return None
    if adapter == "mailersend":
        return next((v for k, v in response_headers.items() if k.lower() == "x-message-id"), None)
    if adapter == "postmark":
        return data.get("MessageID") if data.get("ErrorCode") == 0 else None
    if adapter == "emaillabs":
        entries = data.get("data")
        if isinstance(entries, list) and entries and isinstance(entries[0], dict):
            recipients = entries[0].get("to")
            if isinstance(recipients, list) and recipients and isinstance(recipients[0], dict):
                return recipients[0].get("messageId")
        return None
    return data.get("id")


def classify(adapter: str, status: int, data: dict, retry: str,
             response_headers: dict[str, str] | None = None,
             response_id_path: str | None = None) -> sender.RelayResult:
    def outcome(kind, detail, remote=None, delay=0):
        return sender.RelayResult(kind, None, detail, kind in (sender.SENT, sender.UNCERTAIN),
                                  http_status=status, remote_id=remote, retry_after=delay)

    response_headers = response_headers or {}
    info = data.get("data") if adapter == "smtp2go" and isinstance(data.get("data"), dict) else data
    if not isinstance(info, dict):
        info = {}
    code = str(info.get("name") or info.get("error_code") or info.get("code") or "").lower()
    if status in (401, 403) or code.endswith(("endpoint_permission_denied", "invalid_api_key")):
        return outcome(sender.AUTH_ERROR, "API access denied")
    if status in (402, 429) or code in (
        "daily_quota_exceeded", "monthly_quota_exceeded", "rate_limited",
    ):
        return outcome(sender.THROTTLED, "Account throttled", delay=retry_seconds(retry))
    if status in (400, 413, 420, 422):
        return outcome(sender.REJECTED, "API rejected message or recipient")
    if not 200 <= status < 300:
        return outcome(sender.UNCERTAIN, "API acceptance could not be confirmed")
    if adapter == "smtp2go" and info.get("succeeded") == 0 and (
        info.get("failed") or info.get("failures")
    ):
        return outcome(sender.REJECTED, "SMTP2GO rejected submission")
    if adapter == "smtp2go" and (
        info.get("succeeded") != 1 or info.get("failed") != 0 or info.get("failures")
        or info.get("error")
    ):
        return outcome(sender.UNCERTAIN, "API acceptance could not be confirmed")
    if adapter == "mailjet":
        messages = data.get("Messages")
        if not isinstance(messages, list) or not messages or not isinstance(messages[0], dict):
            return outcome(sender.UNCERTAIN, "API handoff not confirmed")
        if str(messages[0].get("Status", "")).lower() != "success":
            return outcome(sender.REJECTED, "Mailjet rejected submission")
    if adapter == "sendpulse" and data.get("result") is not True:
        return outcome(sender.REJECTED, "SendPulse rejected submission")
    if adapter == "mailtrap" and data.get("success") is False:
        return outcome(sender.REJECTED, "Mailtrap rejected submission")
    if adapter == "ahasend":
        results = data.get("data")
        if not isinstance(results, list) or not results or not isinstance(results[0], dict):
            return outcome(sender.UNCERTAIN, "API handoff not confirmed")
        if results[0].get("status") == "error":
            return outcome(sender.REJECTED, "AhaSend rejected submission")
        if results[0].get("status") not in {"queued", "scheduled"}:
            return outcome(sender.UNCERTAIN, "API handoff not confirmed")
    if adapter == "onesignal" and (not data.get("id") or data.get("errors")):
        return outcome(sender.REJECTED, "No eligible OneSignal recipient")
    if adapter == "postmark" and data.get("ErrorCode") != 0:
        return outcome(sender.REJECTED, str(data.get("Message") or "Postmark rejected submission"))
    if adapter == "emaillabs":
        meta_raw = data.get("meta")
        meta = meta_raw if isinstance(meta_raw, dict) else {}
        entries = data.get("data")
        delivery = ""
        if isinstance(entries, list) and entries and isinstance(entries[0], dict):
            delivery = str(entries[0].get("status") or "").lower()
        if data.get("errors") or meta.get("numberOfErrors") or delivery in {
            "hardbounce", "spambounce", "dropped",
        }:
            return outcome(sender.REJECTED, "EmailLabs rejected submission")
    remote = _remote_id(adapter, data, response_headers, response_id_path)
    if not isinstance(remote, str) or not remote.strip() or len(remote) > 255:
        return outcome(sender.UNCERTAIN, "API handoff not confirmed")
    return outcome(sender.SENT, "Provider accepted submission", remote)


async def send(api: ProviderAPI, body: dict, token: str) -> sender.RelayResult:
    auth = await headers(api)
    if auth is None:
        return sender.RelayResult(sender.AUTH_ERROR, None, "API authentication failed", False)
    if api.adapter in {"resend", "elasticemail", "ahasend"}:
        auth["Idempotency-Key"] = token
    elif api.adapter == "onesignal":
        body = {**body, "idempotency_key": token}
    timeout = aiohttp.ClientTimeout(total=api.timeout_seconds)
    request: dict = {"headers": auth, "allow_redirects": False}
    if api.adapter == "mailgun":
        form = aiohttp.FormData()
        for key, value in body.items():
            if key == "attachment":
                for attachment in value:
                    form.add_field(
                        "attachment", base64.b64decode(attachment["content"]),
                        filename=attachment["filename"], content_type=attachment["content_type"],
                    )
            else:
                form.add_field(key, value)
        request["data"] = form
    else:
        request["json"] = body
    try:
        connector = (aiohttp.TCPConnector(socket_factory=public_socket)
                     if api.adapter == "discovered" else None)
        session = aiohttp.ClientSession(timeout=timeout, connector=connector)
        async with session as client, client.post(_endpoint(api), **request) as response:
            raw = bytearray()
            async for chunk in response.content.iter_chunked(8192):
                raw.extend(chunk)
                if len(raw) > 65536:
                    break
            try:
                data = json.loads(raw)
            except (ValueError, RecursionError):
                data = {}
            return classify(api.adapter, response.status, data if isinstance(data, dict) else {},
                            response.headers.get("Retry-After", ""), dict(response.headers),
                            api.discovered.response_id_path if api.discovered else None)
    except (aiohttp.ClientConnectorError, aiohttp.ConnectionTimeoutError):
        return sender.RelayResult(sender.CONNECT_ERROR, None, "API connection failed", False)
    except (aiohttp.ClientError, OSError):
        return sender.RelayResult(sender.UNCERTAIN, None, "API handoff not confirmed", True)


async def probe(api: ProviderAPI) -> bool:
    auth = await headers(api)
    if auth is None:
        return False
    if api.adapter == "sendpulse":
        return True
    target = _probe_target(api)
    if target is None:
        return False
    method, url = target
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as client, \
                client.request(method, url, headers=auth, allow_redirects=False,
                               json={} if method == "POST" and api.adapter != "mailgun" else None
                               ) as response:
            ok = 200 <= response.status < 300
            if method == "POST" and api.adapter == "smtp2go" and response.status in (400, 422):
                ok = True
            return ok
    except (OSError, aiohttp.ClientError):
        return False
