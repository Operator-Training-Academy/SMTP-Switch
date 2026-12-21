import asyncio
import smtplib
import ssl
from datetime import UTC, datetime, timedelta

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from smtp_switch.config import TLSConfig
from smtp_switch.ingress.server import IngressServer


def issue(tls, serial):
    key = ec.generate_private_key(ec.SECP256R1())
    now = datetime.now(UTC)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
            .serial_number(serial).public_key(key.public_key())
            .not_valid_before(now - timedelta(minutes=5)).not_valid_after(now + timedelta(days=5))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), False)
            .sign(key, hashes.SHA256()))
    tls.cert_file.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    tls.key_file.write_bytes(key.private_bytes(serialization.Encoding.PEM,
                            serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))


async def test_real_starttls_and_reload(settings, db, tmp_path_dir):
    tls = TLSConfig(cert_file=tmp_path_dir / "cert.pem", key_file=tmp_path_dir / "key.pem",
                    require_starttls=True, check_interval=0)
    settings.ingress.hostname = "localhost"
    settings.ingress.require_auth = True
    settings.ingress.tls = tls
    issue(tls, 1)
    server = IngressServer(settings)

    def handshake():
        with smtplib.SMTP("localhost", server.port, timeout=5) as smtp:
            smtp.ehlo()
            assert not smtp.has_extn("auth")
            assert smtp.docmd("AUTH LOGIN")[0] == 530
            smtp.starttls(context=ssl.create_default_context(cafile=str(tls.cert_file)))
            smtp.ehlo()
            assert smtp.has_extn("auth")
            return x509.load_der_x509_certificate(smtp.sock.getpeercert(True)).serial_number

    await server.start()
    try:
        assert await asyncio.to_thread(handshake) == 1
        issue(tls, 2)
        assert await server.reload_certificate()
        assert await asyncio.to_thread(handshake) == 2
        tls.key_file.write_bytes(b"not a key")
        assert not await server.reload_certificate()
        assert await asyncio.to_thread(handshake) == 2
        assert server.certificate.status(settings.ingress)["warning"]
    finally:
        await server.stop()
    settings.ingress.hostname = "wrong.example"
    with pytest.raises(ValueError, match="does not cover"):
        await server.start()
