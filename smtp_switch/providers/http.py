"""Fixed-origin transactional adapters. No redirects, automatic replay or raw error logging."""

import base64
import html
import json
from datetime import UTC, datetime
from email import policy
from email.parser import BytesParser
from email.utils import parsedate_to_datetime

import aiohttp

from smtp_switch.config import ProviderAPI
from smtp_switch.dispatch import sender

ENDPOINTS = {
    "smtp2go": "https://api.smtp2go.com/v3/email/mime",
    "resend": "https://api.resend.com/emails",
    "onesignal": "https://api.onesignal.com/notifications?c=email",
}
PROBES = {
    "smtp2go": ("POST", "https://api.smtp2go.com/v3/api/echo"),
    "resend": ("GET", "https://api.resend.com/domains"),
    "onesignal": ("GET", "https://api.onesignal.com/notifications?app_id={app_id}&limit=1"),
}


def headers(api: ProviderAPI) -> dict[str, str]:
    if api.adapter == "smtp2go":
        return {"X-Smtp2go-Api-Key": api.key}
    scheme = "Key" if api.adapter == "onesignal" else "Bearer"
    return {"Authorization": f"{scheme} {api.key}"}


def payload(api: ProviderAPI, raw: bytes, origin: str, recipients: list[str]) -> dict | None:
    """Only use APIs when visible recipients exactly represent the SMTP envelope."""
    try:
        msg = BytesParser(policy=policy.default).parsebytes(raw)
        if (len(recipients) != 1 or not origin or msg.defects
                or any(k.lower() in {"bcc", "cc", "sender", "return-path"}
                       or k.lower().startswith("resent-") for k in msg)):
            return None
        for field, expected in (("From", origin), ("To", recipients[0])):
            if len(msg.get_all(field, [])) != 1 or msg[field].defects:
                return None
            if [a.addr_spec for a in msg[field].addresses] != [expected]:
                return None
        if api.adapter == "smtp2go":
            return {"mime_email": base64.b64encode(raw).decode(), "fastaccept": False}
        # Structured endpoints cannot preserve signatures, arbitrary MIME or list headers.
        safe = {"from", "to", "subject", "date", "message-id", "mime-version", "content-type",
                "content-transfer-encoding", "reply-to"}
        if any(k.lower() not in safe for k in msg) or not msg.get("Subject"):
            return None
        if len(msg.get_all("Subject", [])) != 1 or len(msg.get_all("Reply-To", [])) > 1:
            return None
        reply = msg.get("Reply-To")
        if reply and (reply.defects or len(reply.addresses) != 1):
            return None
        bodies: dict[str, str] = {}
        attachments = []
        for part in msg.walk():
            kind = part.get_content_type()
            if part.defects or part.get("Content-ID"):
                return None
            if kind in ("multipart/alternative", "multipart/mixed") and part.is_multipart():
                continue
            if part.is_multipart() or kind in ("text/calendar", "application/pkcs7-mime"):
                return None
            if part.get_content_disposition() == "attachment" and part.get_filename():
                if api.adapter not in ("resend", "demo"):
                    return None
                blob = part.get_payload(decode=True)
                if not isinstance(blob, bytes):
                    return None
                content = base64.b64encode(blob).decode()
                attachments.append({"filename": part.get_filename(), "content": content,
                                    "content_type": kind})
            elif kind in ("text/plain", "text/html") and not part.get_filename():
                key = "html" if kind == "text/html" else "text"
                if key in bodies:
                    return None
                bodies[key] = part.get_content(errors="strict")
            else:
                return None
            if part.defects:
                return None
        if not any(bodies.values()):
            return None
        if api.adapter == "onesignal":
            if len(bodies) != 1:
                return None
            body = bodies.get("html") or f"<pre>{html.escape(bodies['text'])}</pre>"
            if "{{" in body or "{%" in body or "{{" in str(msg["Subject"]):
                return None
            result = {"app_id": str(api.app_id), "email_to": recipients,
                      "email_subject": str(msg["Subject"]), "email_body": body,
                      "email_from_address": origin, "disable_email_click_tracking": True}
            if msg["From"].addresses[0].display_name:
                result["email_from_name"] = msg["From"].addresses[0].display_name
            if reply:
                result["email_reply_to_address"] = reply.addresses[0].addr_spec
            return result
        return {"from": str(msg["From"]), "to": recipients, "subject": str(msg["Subject"]),
                **bodies, **({"attachments": attachments} if attachments else {}),
                **({"reply_to": reply.addresses[0].addr_spec} if reply else {})}
    except (ValueError, TypeError, LookupError, AttributeError, RecursionError):
        return None


def retry_seconds(value: str) -> int:
    try:
        if value.isdecimal():
            return max(1, min(int(value), 31_536_000))
        delta = parsedate_to_datetime(value) - datetime.now(UTC)
        return max(1, min(int(delta.total_seconds()) + 1, 31_536_000))
    except (TypeError, ValueError, OverflowError):
        return 60


def classify(adapter: str, status: int, data: dict, retry: str) -> sender.RelayResult:
    def outcome(kind, detail, remote=None, delay=0):
        return sender.RelayResult(kind, None, detail, kind in (sender.SENT, sender.UNCERTAIN),
                                  http_status=status, remote_id=remote, retry_after=delay)

    unknown = outcome(sender.UNCERTAIN, "API acceptance could not be confirmed")
    info = data.get("data") if adapter == "smtp2go" else data
    if not isinstance(info, dict):
        info = {}
    code = str(info.get("name") or info.get("error_code") or "").lower()
    if status in (401, 403) or code.endswith(("endpoint_permission_denied", "invalid_api_key")):
        return outcome(sender.AUTH_ERROR, "API access denied")
    if status in (402, 429) or code in ("daily_quota_exceeded", "monthly_quota_exceeded"):
        return outcome(sender.THROTTLED, "Account throttled", delay=retry_seconds(retry))
    if status in (400, 413, 422):
        return outcome(sender.REJECTED, "API rejected message or recipient")
    if not 200 <= status < 300:
        return unknown
    remote = info.get("id")
    if adapter == "smtp2go":
        remote = info.get("email_id") or data.get("request_id")
        if info.get("succeeded") == 0 and (info.get("failed") or info.get("failures")):
            return outcome(sender.REJECTED, "SMTP2GO rejected submission")
        if (info.get("succeeded") != 1 or info.get("failed") != 0 or info.get("failures")
                or info.get("error")):
            return unknown
    if adapter == "onesignal" and remote == "" and info.get("errors"):
        return outcome(sender.REJECTED, "No eligible OneSignal recipient")
    if info.get("errors") or info.get("error"):
        return unknown
    if not isinstance(remote, str) or not remote.strip() or len(remote) > 255:
        return unknown
    return outcome(sender.SENT, "Provider accepted submission", remote)


async def send(api: ProviderAPI, body: dict, token: str) -> sender.RelayResult:
    auth = headers(api)
    if api.adapter in ("resend", "demo"):
        auth["Idempotency-Key"] = token
    elif api.adapter == "onesignal":
        body = {**body, "idempotency_key": token}
    timeout = aiohttp.ClientTimeout(total=api.timeout_seconds)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as client, client.post(
            ENDPOINTS[api.adapter], headers=auth, json=body, allow_redirects=False,
        ) as response:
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
                            response.headers.get("Retry-After", ""))
    except (aiohttp.ClientConnectorError, aiohttp.ConnectionTimeoutError):
        return sender.RelayResult(sender.CONNECT_ERROR, None, "API connection failed", False)
    except (aiohttp.ClientError, OSError):
        return sender.RelayResult(sender.UNCERTAIN, None, "API handoff not confirmed", True)


async def probe(api: ProviderAPI) -> bool:
    method, url = PROBES[api.adapter]
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as client, \
                client.request(method, url.format(app_id=api.app_id), headers=headers(api),
                               allow_redirects=False, json={} if method == "POST" else None
                               ) as response:
            return 200 <= response.status < 300
    except (OSError, aiohttp.ClientError):
        return False
