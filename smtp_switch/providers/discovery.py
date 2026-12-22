"""Opt-in SMTP submission discovery. Never send account credentials to lookup services."""

import ipaddress
import json
import socket
from urllib.parse import urljoin, urlsplit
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
MAX_OPENAPI = 512 * 1024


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


async def fetch_json(url: str) -> dict | None:
    connector = aiohttp.TCPConnector(socket_factory=public_socket)
    async with aiohttp.ClientSession(
        connector=connector, timeout=aiohttp.ClientTimeout(total=5), auto_decompress=False,
        headers={"Accept-Encoding": "identity"}, cookie_jar=aiohttp.DummyCookieJar(),
    ) as client, client.get(url, allow_redirects=False) as response:
        if response.status != 200:
            return None
        buf = bytearray()
        async for chunk in response.content.iter_chunked(8192):
            buf.extend(chunk)
            if len(buf) > MAX_OPENAPI:
                raise ValueError("OpenAPI document too large")
        parsed = json.loads(buf)
        return parsed if isinstance(parsed, dict) else None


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


def _api_url(value: str) -> str:
    parsed = urlsplit(value if "://" in value else "https://" + value)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
            or parsed.password is not None or parsed.query or parsed.fragment):
        raise ValueError("Enter an HTTPS provider or OpenAPI URL")
    host = hostname(parsed.hostname)
    return parsed._replace(netloc=host, path=parsed.path.rstrip("/")).geturl()


def _resolve(document: dict, schema: object, seen: set[str] | None = None) -> dict:
    if not isinstance(schema, dict):
        return {}
    ref = schema.get("$ref")
    if not isinstance(ref, str):
        return schema
    prefix = "#/components/schemas/"
    name = ref.removeprefix(prefix)
    if not ref.startswith(prefix) or not name or "/" in name:
        return {}
    if seen and ref in seen:
        return {}
    resolved = document.get("components", {}).get("schemas", {}).get(name, {})
    if not isinstance(resolved, dict):
        return {}
    return _resolve(document, resolved, (seen or set()) | {ref})


def _properties(document: dict, schema: object) -> dict:
    resolved = _resolve(document, schema)
    found: dict = {}
    parts = resolved.get("allOf")
    if isinstance(parts, list):
        for part in parts[:8]:
            found.update(_properties(document, part))
    nested = resolved.get("properties")
    if isinstance(nested, dict):
        found.update(nested)
    return found


def _norm(value: str) -> str:
    return "".join(ch for ch in value.lower() if ch.isalnum())


def _field_map(properties: dict) -> dict[str, str]:
    names = {_norm(name): name for name in properties if isinstance(name, str)}
    options = {
        "from": ("from", "sender", "fromemail"),
        "to": ("to", "recipients", "recipient"),
        "subject": ("subject",),
        "text": ("text", "textcontent", "textbody", "plaintext"),
        "html": ("html", "htmlcontent", "htmlbody"),
        "reply_to": ("replyto",),
    }
    found = {}
    for canonical, candidates in options.items():
        for candidate in candidates:
            if candidate in names:
                found[canonical] = names[candidate]
                break
    return found


def _response_id(document: dict, operation: dict) -> str | None:
    responses = operation.get("responses", {})
    if not isinstance(responses, dict):
        return None
    for code, response in responses.items():
        if not str(code).startswith("2") or not isinstance(response, dict):
            continue
        properties = _properties(document, response.get("content", {}).get(
            "application/json", {}).get("schema"))
        found = _id_field(properties)
        if found:
            return found
        nested = _properties(document, properties.get("data"))
        found = _id_field(nested)
        if found:
            return "data." + found
    return None


def _id_field(properties: dict) -> str | None:
    names = {_norm(name): name for name in properties if isinstance(name, str)}
    for field in ("id", "messageid"):
        if field in names:
            return names[field]
    return None


def _join_operation(base: str, path: str) -> str | None:
    if not path.startswith("/") or path.startswith("//") or "?" in path or "#" in path:
        return None
    if any(part == ".." for part in path.split("/")):
        return None
    endpoint = urljoin(base.rstrip("/") + "/", path.lstrip("/"))
    parsed = urlsplit(endpoint)
    base_parts = urlsplit(base)
    if (parsed.scheme != "https" or parsed.hostname != base_parts.hostname
            or parsed.username is not None or parsed.password is not None
            or parsed.query or parsed.fragment):
        return None
    host = parsed.hostname
    if host is None:
        return None
    try:
        hostname(host)
    except ValueError:
        return None
    return endpoint


def parse_openapi(document: dict, source_url: str) -> list[dict]:
    if not str(document.get("openapi", "")).startswith("3."):
        raise ValueError("Expected an OpenAPI 3.x JSON document")
    source = urlsplit(source_url)
    servers = document.get("servers", [])
    base = f"https://{source.hostname}"
    if isinstance(servers, list) and servers and isinstance(servers[0], dict):
        value = servers[0].get("url")
        if isinstance(value, str) and "{" not in value:
            base = urljoin(base, value)
    parsed_base = urlsplit(base)
    if (parsed_base.scheme != "https" or not parsed_base.hostname
            or parsed_base.username is not None or parsed_base.password is not None
            or parsed_base.query or parsed_base.fragment):
        raise ValueError("OpenAPI server must use HTTPS")
    hostname(parsed_base.hostname)
    schemes = document.get("components", {}).get("securitySchemes", {})
    root_security = document.get("security", [])
    found = []
    for path, item in document.get("paths", {}).items():
        if not isinstance(path, str) or not isinstance(item, dict):
            continue
        operation = item.get("post")
        if not isinstance(operation, dict):
            continue
        title = " ".join(str(operation.get(key, "")) for key in
                         ("summary", "description", "operationId", "tags"))
        haystack = f"{title} {path}".lower()
        if not any(word in haystack for word in ("email", "mail", "message", "send")):
            continue
        content = operation.get("requestBody", {}).get("content", {})
        properties = _properties(document, content.get("application/json", {}).get("schema"))
        mapping = _field_map(properties)
        if not {"from", "to", "subject"}.issubset(mapping) or not ({"text", "html"} & set(mapping)):
            continue
        security = operation.get("security", root_security)
        auth = None
        if isinstance(security, list):
            for requirement in security:
                if not isinstance(requirement, dict):
                    continue
                for name in requirement:
                    scheme = schemes.get(name, {}) if isinstance(schemes, dict) else {}
                    if scheme.get("type") == "http" and scheme.get("scheme") == "bearer":
                        auth = ("bearer", "Authorization")
                    header_name = scheme.get("name")
                    if (scheme.get("type") == "apiKey" and scheme.get("in") == "header"
                            and isinstance(header_name, str)):
                        auth = ("api_key_header", header_name)
                    if auth:
                        break
                if auth:
                    break
        response_id = _response_id(document, operation)
        if not auth or not response_id:
            continue
        endpoint = _join_operation(base, path)
        if not endpoint:
            continue
        found.append({"label": operation.get("summary") or path, "endpoint": endpoint,
                      "auth": auth[0], "auth_header": auth[1], "mapping": mapping,
                      "response_id_path": response_id, "evidence": "documented"})
    return found


async def discover_api(value: str) -> dict:
    source = _api_url(value)
    parsed = urlsplit(source)
    direct = parsed.path.endswith(".json")
    candidates = [source] if direct else [
        source + "/.well-known/openapi.json", source + "/openapi.json", source + "/swagger.json",
    ]
    checks = []
    for candidate in candidates:
        checks.append({"source": candidate, "status": "No OpenAPI document"})
        try:
            document = await fetch_json(candidate)
            if not document:
                continue
            operations = parse_openapi(document, candidate)
        except (aiohttp.ClientError, OSError, ValueError, json.JSONDecodeError):
            checks[-1]["status"] = "Unavailable or invalid"
            continue
        checks[-1]["status"] = "Found" if operations else "No supported email operation"
        if operations:
            return {"source": candidate, "operations": operations, "checks": checks}
    return {"checks": checks}
