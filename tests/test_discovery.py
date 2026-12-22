"""Discovery boundaries and fallback behavior without external network access."""

import pytest

from smtp_switch.providers import discovery


def test_domain_boundaries():
    assert discovery.domains("www.host.co.uk") == ["www.host.co.uk", "host.co.uk"]
    assert discovery.domains("team.github.io") == ["team.github.io"]
    for domain in ["co.uk", "localhost", "127.0.0.1"]:
        with pytest.raises(ValueError):
            discovery.domains(domain)


@pytest.mark.parametrize("ip", ["127.0.0.1", "::1", "169.254.169.254", "10.1.1.4"])
def test_no_internal_autoconfig(ip):
    with pytest.raises(OSError):
        discovery.public_socket((0, 0, 0, None, (ip, 443)))


async def test_xml_after_dns_and_directory_miss(monkeypatch):
    async def no_srv(domain):
        return None

    async def fetch(url):
        if url != "https://autoconfig.example.com/mail/config-v1.1.xml":
            return b'<!DOCTYPE xml><xml/>'
        return b'''<clientConfig><emailProvider><domain>example.com</domain>
            <outgoingServer type="smtp"><hostname>unsafe.example.com</hostname>
              <port>25</port><socketType>plain</socketType></outgoingServer>
            <outgoingServer type="smtp"><hostname>mail.example.com</hostname>
              <port>465</port><socketType>SSL</socketType>
              <authentication>password-cleartext</authentication></outgoingServer>
            </emailProvider></clientConfig>'''

    monkeypatch.setattr(discovery, "srv", no_srv)
    monkeypatch.setattr(discovery, "fetch_xml", fetch)
    result = await discovery.discover("www.example.com")
    assert result["host"] == "mail.example.com"
    assert result["mode"] == "tls" and result["port"] == 465
    assert result["source"] == "Provider XML"
    assert result["checks"][-1]["domain"] == "example.com"


def _operation(path="/send", schema=None, ref=None, security=None):
    body = {"$ref": ref} if ref else {"type": "object", "properties": schema or {
        "from": {"type": "string"}, "to": {"type": "array"}, "subject": {"type": "string"},
        "textContent": {"type": "string"},
    }}
    return {"paths": {path: {"post": {
        "summary": "Send email",
        "requestBody": {"content": {"application/json": {"schema": body}}},
        "responses": {"200": {"content": {"application/json": {"schema": {
            "properties": {"messageId": {"type": "string"}},
        }}}}},
        **({"security": security} if security is not None else {}),
    }}}}


def _document(**extra):
    document = {"openapi": "3.0.3", "servers": [{"url": "https://api.example.com/v1"}],
                "components": {"securitySchemes": {"key": {
                    "type": "http", "scheme": "bearer"}}}, "security": [{"key": []}]}
    document.update(extra)
    return document


def test_openapi_accepts_only_local_documented_operations():
    document = _document(**_operation(ref="#/components/schemas/Email"))
    document["components"]["schemas"] = {"Email": {"type": "object", "properties": {
        "from": {}, "to": {}, "subject": {}, "textContent": {},
    }}}
    found = discovery.parse_openapi(document, "https://docs.example.com/openapi.json")
    assert found[0]["endpoint"] == "https://api.example.com/v1/send"
    assert found[0]["mapping"]["text"] == "textContent"
    assert found[0]["auth"] == "bearer" and found[0]["response_id_path"] == "messageId"


@pytest.mark.parametrize("path", [
    "https://evil.example/send", "//evil.example/send", "/../admin", "/send?x=1",
])
def test_openapi_rejects_untrusted_paths(path):
    assert discovery.parse_openapi(_document(**_operation(path=path)),
                                   "https://api.example.com/openapi.json") == []


def test_openapi_ignores_external_refs_and_private_servers():
    external = _document(**_operation(ref="https://evil.example/schema.json"))
    assert discovery.parse_openapi(external, "https://api.example.com/openapi.json") == []
    private = _document(servers=[{"url": "https://user:pass@api.example.com"}])
    with pytest.raises(ValueError):
        discovery.parse_openapi(private, "https://api.example.com/openapi.json")
    with pytest.raises(ValueError):
        discovery._api_url("http://api.example.com/openapi.json")
    with pytest.raises(ValueError):
        discovery._api_url("https://user:pass@api.example.com/openapi.json")


async def test_openapi_fetch_sends_no_credentials_or_redirects(monkeypatch):
    captured = {}

    class Response:
        status = 200

        @property
        def content(self):
            return self

        async def iter_chunked(self, _size):
            yield b'{"openapi":"3.0.0"}'

    class Get:
        def __init__(self, url, **kwargs):
            captured["url"] = url
            captured["get"] = kwargs

        async def __aenter__(self):
            return Response()

        async def __aexit__(self, *_args):
            return False

    class Session:
        def __init__(self, **kwargs):
            captured["session"] = kwargs

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        def get(self, url, **kwargs):
            return Get(url, **kwargs)

    monkeypatch.setattr(discovery.aiohttp, "ClientSession", Session)
    document = await discovery.fetch_json("https://api.example.com/openapi.json")
    assert document == {"openapi": "3.0.0"}
    assert captured["get"]["allow_redirects"] is False
    assert "Authorization" not in captured["session"]["headers"]
    assert captured["session"]["headers"]["Accept-Encoding"] == "identity"
