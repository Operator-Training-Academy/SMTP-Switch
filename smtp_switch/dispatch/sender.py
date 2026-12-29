"""Outbound relay: hand one message to one upstream provider over SMTP."""

from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
import time
from dataclasses import dataclass

import aiosmtplib
from aiosmtplib.errors import (
    SMTPAuthenticationError,
    SMTPConnectError,
    SMTPConnectTimeoutError,
    SMTPException,
    SMTPRecipientsRefused,
    SMTPResponseException,
    SMTPServerDisconnected,
    SMTPTimeoutError,
)

from smtp_switch.config import ProviderConfig, ProviderSMTP
from smtp_switch.logging_setup import get_logger
from smtp_switch.metrics import PROVIDER_RELAY_LATENCY

log = get_logger("dispatch.sender")

# Outcome classifications
SENT = "sent"
UNCERTAIN = "uncertain"
REJECTED = "rejected"
THROTTLED = "throttled"
AUTH_ERROR = "auth_error"
INCOMPATIBLE = "incompatible"
TRANSIENT = "transient"       # retry later / try another provider
PERMANENT = "permanent"      # the message itself was rejected (5xx)
CONNECT_ERROR = "connect_error"  # never reached the provider -> release reservation


@dataclass(slots=True)
class RelayResult:
    classification: str
    smtp_code: int | None
    detail: str
    reached_provider: bool
    refused_recipients: dict[str, str] | None = None
    http_status: int | None = None
    remote_id: str | None = None
    retry_after: int = 0

    @property
    def ok(self) -> bool:
        return self.classification == SENT


def _classify_code(code: int | None) -> str:
    if code is None:
        return TRANSIENT
    if 200 <= code < 300:
        return SENT
    if 400 <= code < 500:
        return TRANSIENT
    return PERMANENT


async def public_socket(smtp: ProviderSMTP) -> socket.socket:
    """Pin the checked address, retaining the hostname for TLS validation."""
    loop = asyncio.get_running_loop()
    async with asyncio.timeout(smtp.timeout_seconds):
        addresses = await loop.getaddrinfo(smtp.host, smtp.port, type=socket.SOCK_STREAM)
        for family, kind, proto, _, addr in addresses:
            ip = ipaddress.ip_address(addr[0])
            if not ip.is_global or ip.is_multicast:
                continue
            sock = socket.socket(family, kind, proto)
            sock.setblocking(False)
            try:
                await loop.sock_connect(sock, addr)
                return sock
            except OSError:
                sock.close()
            except BaseException:
                sock.close()
                raise
    raise OSError("No reachable public SMTP endpoint")


async def relay(
    provider: ProviderConfig,
    *,
    mail_from: str,
    rcpt_tos: list[str],
    raw_message: bytes,
    public_only: bool = False,
) -> RelayResult:
    smtp = provider.smtp
    assert smtp is not None
    kwargs: dict = {
        "hostname": smtp.host,
        "port": smtp.port,
        "timeout": smtp.timeout_seconds,
        "validate_certs": smtp.verify_cert,
    }
    if smtp.tls:
        kwargs["use_tls"] = True
    else:
        kwargs["start_tls"] = bool(smtp.starttls)
    if smtp.username:
        kwargs["username"] = smtp.username
        kwargs["password"] = smtp.password or ""

    started = time.monotonic()
    submitting = False
    client = None
    try:
        if public_only:
            kwargs.pop("port")
            kwargs["sock"] = await public_socket(smtp)
        client = aiosmtplib.SMTP(**kwargs)
        await client.connect()
        submitting = True
        errors, response = await client.sendmail(mail_from, rcpt_tos, raw_message)
    except (SMTPConnectError, SMTPConnectTimeoutError) as exc:
        log.warning("relay_connect_error", provider=provider.name, error=str(exc))
        return RelayResult(CONNECT_ERROR, None, str(exc), reached_provider=False)
    except (SMTPTimeoutError, SMTPServerDisconnected) as exc:
        if not submitting:
            return RelayResult(CONNECT_ERROR, None, "SMTP connection failed", False)
        # Timed out mid-conversation: the provider may have accepted the message,
        # so keep the reservation (favour never exceeding a provider's quota).
        log.warning("relay_timeout", provider=provider.name, error=str(exc))
        return RelayResult(UNCERTAIN, None, "SMTP handoff not confirmed", reached_provider=True)
    except SMTPAuthenticationError as exc:
        # Our credentials are wrong: retrying this provider won't help, but the
        # message is fine — let the worker fail over.
        log.error("relay_auth_error", provider=provider.name, code=exc.code)
        return RelayResult(AUTH_ERROR, exc.code, "Authentication failed", reached_provider=False)
    except SMTPRecipientsRefused as exc:
        refused_map = {
            r.recipient: f"{r.code} {r.message}".strip() for r in exc.recipients
        }
        codes = [r.code for r in exc.recipients]
        worst = max(codes) if codes else 550
        cls = _classify_code(worst)
        log.warning("relay_recipients_refused", provider=provider.name, code=worst,
                    refused=refused_map)
        if cls == PERMANENT:
            cls = REJECTED
        return RelayResult(cls, worst, "all recipients refused", reached_provider=True,
                           refused_recipients=refused_map)
    except SMTPResponseException as exc:
        cls = _classify_code(exc.code)
        if any(s in str(exc).lower() for s in (
            "suppress", "unsubscrib", "invalid recipient", "5.1.1", "no such user"
        )):
            cls = REJECTED
        log.warning("relay_response_error", provider=provider.name, code=exc.code,
                    classification=cls, error=str(exc))
        detail = f"[rejected] {exc}" if cls == REJECTED else str(exc)
        return RelayResult(cls, exc.code, detail, reached_provider=True)
    except SMTPException as exc:
        if not submitting:
            return RelayResult(CONNECT_ERROR, None, "SMTP negotiation failed", False)
        log.warning("relay_smtp_error", provider=provider.name, error=str(exc))
        return RelayResult(UNCERTAIN, None, "SMTP handoff not confirmed", reached_provider=True)
    except OSError:
        if not submitting:
            return RelayResult(CONNECT_ERROR, None, "SMTP connection failed", False)
        return RelayResult(UNCERTAIN, None, "SMTP handoff not confirmed", reached_provider=True)
    finally:
        if client:
            client.close()
        PROVIDER_RELAY_LATENCY.labels(provider=provider.name).observe(
            time.monotonic() - started
        )

    refused: dict[str, str] | None = _format_refused(errors) if errors else None
    if refused:
        log.info("relay_partial", provider=provider.name, refused=refused)
    log.info("relay_ok", provider=provider.name, response=str(response)[:200],
             partial=bool(refused))
    # Only use an explicit queue/message identifier, never the entire SMTP reply.
    match = re.search(r"\b(?:queued as|message[- ]id[:=])\s*(<[^<>\s]{1,253}>|[\w.@+-]{1,255})"
                      r"(?=\s|$)", str(response), re.IGNORECASE)
    return RelayResult(SENT, 250, str(response)[:500], reached_provider=True,
                       refused_recipients=refused, remote_id=match[1] if match else None)


def _format_refused(mapping: dict) -> dict[str, str]:
    out: dict[str, str] = {}
    for addr, resp in (mapping or {}).items():
        code = getattr(resp, "code", None)
        text = getattr(resp, "message", None) or str(resp)
        out[addr] = f"{code} {text}".strip()
    return out
