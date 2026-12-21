"""Validate mounted credentials before swapping the listener's STARTTLS context."""

import ipaddress
import ssl
from datetime import UTC, datetime

from cryptography import x509

from smtp_switch.config import IngressConfig


def matches(cert: x509.Certificate, host: str) -> bool:
    try:
        names = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    except x509.ExtensionNotFound:
        return False
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        host = host.rstrip(".").lower()
        for name in names.get_values_for_type(x509.DNSName):
            name = name.lower()
            if name == host or (name.startswith("*.") and name.count(".") >= 2
                                and host.partition(".")[2] == name[2:]):
                return True
        return False
    return address in names.get_values_for_type(x509.IPAddress)


class Certificate:
    def __init__(self, ingress: IngressConfig):
        tls = ingress.tls
        assert tls.cert_file and tls.key_file
        pem = tls.cert_file.read_bytes()
        cert = x509.load_pem_x509_certificate(pem)
        now = datetime.now(UTC)
        if not cert.not_valid_before_utc <= now < cert.not_valid_after_utc:
            raise ValueError("SMTP certificate is expired or not yet valid")
        host = ingress.docker_host or ingress.public_host or ingress.hostname
        if not matches(cert, host):
            raise ValueError(f"SMTP certificate does not cover {host}")
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(tls.cert_file, tls.key_file, password=b"")
        if tls.cert_file.read_bytes() != pem:
            raise ValueError("Certificate changed during reload")
        self.context = context
        self.pem = pem
        self.cert = cert
        self.loaded = now
        self.checked = now
        self.error = False

    def status(self, ingress: IngressConfig) -> dict:
        expires = self.cert.not_valid_after_utc
        days = (expires - datetime.now(UTC)).days
        hosts = {ingress.guide_docker_host or ingress.docker_host, ingress.public_host} - {""}
        mismatch = [host for host in hosts if not matches(self.cert, host)]
        return {
            "issuer": self.cert.issuer.rfc4514_string(), "expires": expires,
            "days": days, "loaded": self.loaded, "checked": self.checked,
            "error": self.error, "mismatch": mismatch,
            "warning": self.error or bool(mismatch) or days <= ingress.tls.expiry_warning,
        }
