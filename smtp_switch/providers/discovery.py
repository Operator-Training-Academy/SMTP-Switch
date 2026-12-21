"""Opt-in SMTP submission discovery. Never send account credentials to lookup services."""

import ipaddress
import socket
from xml.etree.ElementTree import ParseError

import aiohttp
import dns.asyncresolver
import dns.exception
import tldextract
from defusedxml.ElementTree import fromstring

from smtp_switch.providers.catalog import hostname

# Use the packaged Public Suffix List, including tenant boundaries like github.io.
_extract = tldextract.TLDExtract(
    suffix_list_urls=(), cache_dir=None, include_psl_private_domains=True
)
MAX_XML = 256 * 1024


def domains(domain: str) -> list[str]:
    root = _extract(domain).top_domain_under_public_suffix
    if not root:
        raise ValueError("Expected a public domain")
    return [domain] if root == domain else [domain, root]


async def srv(domain: str) -> dict | None:
    for service, mode in [("_submission", "starttls"), ("_submissions", "tls")]:
        try:
            records = await dns.asyncresolver.resolve(
                f"{service}._tcp.{domain}.", "SRV", lifetime=2
            )
            for record in sorted(records, key=lambda r: r.priority):
                if record.port and str(record.target) != ".":
                    return {"host": hostname(str(record.target)), "port": record.port,
                            "mode": mode, "service": service + "._tcp"}
        except (dns.exception.DNSException, ValueError):
            continue
    return None


def public_socket(address):
    # Check the resolved address used for the actual connection, not a preliminary lookup.
    family, kind, proto, _, addr = address
    ip = ipaddress.ip_address(addr[0])
    if not ip.is_global or ip.is_multicast:
        raise OSError("Autoconfiguration requires public HTTPS")
    return socket.socket(family, kind, proto)


async def fetch_xml(url: str) -> bytes:
    connector = aiohttp.TCPConnector(socket_factory=public_socket)
    async with aiohttp.ClientSession(
        connector=connector, timeout=aiohttp.ClientTimeout(total=3), auto_decompress=False,
        headers={"Accept-Encoding": "identity"}, cookie_jar=aiohttp.DummyCookieJar(),
    ) as client, client.get(url, allow_redirects=False) as response:
        if response.status != 200:
            return b""
        buf = bytearray()
        async for chunk in response.content.iter_chunked(8192):
            buf.extend(chunk)
            if len(buf) > MAX_XML:
                raise ValueError("Configuration too large")
        return bytes(buf)


def parse_xml(raw: bytes, domain: str) -> dict | None:
    root = fromstring(raw, forbid_dtd=True)
    for provider in root.findall("./emailProvider"):
        declared = {d.text.strip().lower() for d in provider.findall("domain") if d.text}
        if declared and domain not in declared:
            continue
        for smtp in provider.findall("outgoingServer[@type='smtp']"):
            mode = {"SSL": "tls", "STARTTLS": "starttls"}.get(
                smtp.findtext("socketType", "").strip().upper()
            )
            host = smtp.findtext("hostname", "").strip().lower().rstrip(".")
            try:
                port = int(smtp.findtext("port", ""))
                if not mode or not 1 <= port <= 65535 or hostname(host) != host:
                    continue
                domains(host)
            except ValueError:
                continue
            auth = [a.text.strip() for a in smtp.findall("authentication") if a.text]
            return {"host": host, "port": port, "mode": mode, "authentication": auth}
    return None


async def discover(domain: str) -> dict:
    candidates = domains(domain)
    checks: list[dict] = []
    for source in ("DNS SRV", "Thunderbird ISPDB", "Provider XML"):
        for candidate in candidates:
            check = {"source": source, "domain": candidate, "status": "No match"}
            checks.append(check)
            try:
                if source == "DNS SRV":
                    match = await srv(candidate)
                else:
                    url = (f"https://autoconfig.thunderbird.net/v1.1/{candidate}"
                           if source == "Thunderbird ISPDB" else
                           f"https://autoconfig.{candidate}/mail/config-v1.1.xml")
                    raw = await fetch_xml(url)
                    match = parse_xml(raw, candidate) if raw else None
            except (aiohttp.ClientError, OSError, ParseError, LookupError, ValueError):
                check["status"] = "Unavailable or invalid"
                continue
            if match:
                check["status"] = "Found"
                return {**match, "label": candidate, "source": source, "checks": checks}
    return {"checks": checks}
