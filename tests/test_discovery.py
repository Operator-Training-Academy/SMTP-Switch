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
