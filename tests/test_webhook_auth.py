"""Provider callback authentication, including signed raw bodies and setup tests."""

import base64
import hmac
import json
import time

import pytest

from smtp_switch.tracking import verify_signature

SECRET = "test-webhook-secret"
BODY = b'{"event": "test"}'


@pytest.mark.parametrize("adapter,header,value", [
    ("sendpulse", "X-Webhook-Secret", SECRET),
    ("brevo", "x-webhook-secret", SECRET),
    ("onesignal", "X-Webhook-Secret", SECRET),
    ("smtp2go", "Authorization", f"Bearer {SECRET}"),
    ("mailjet", "Authorization", "Basic c210cC1zd2l0Y2g6dGVzdC13ZWJob29rLXNlY3JldA=="),
    ("postmark", "Authorization", "Basic c210cC1zd2l0Y2g6dGVzdC13ZWJob29rLXNlY3JldA=="),
])
def test_shared_auth(adapter, header, value):
    assert verify_signature(adapter, SECRET, BODY, {header: value})
    assert not verify_signature(adapter, SECRET, BODY, {header: value + "wrong"})
    assert not verify_signature(adapter, SECRET, BODY, {})


@pytest.mark.parametrize("adapter,header,prefix", [
    ("mailtrap", "Mailtrap-Signature", ""), ("mailersend", "Signature", ""),
    ("maileroo", "x-maileroo-signature", ""),
    ("sendpulse", "X-Signature", "sha256="),
])
def test_signed_body(adapter, header, prefix):
    digest = hmac.digest(SECRET.encode(), BODY, "sha256").hex()
    headers = {header: prefix + digest}
    assert verify_signature(adapter, SECRET, BODY, headers)
    assert not verify_signature(adapter, SECRET, BODY + b" ", headers)
    assert not verify_signature(adapter, SECRET, BODY, {"wrong-header": digest})


@pytest.mark.parametrize("adapter,prefix", [("ahasend", "webhook"), ("resend", "svix")])
def test_timestamped_signature(adapter, prefix):
    key = b"aha-whsec-raw-key"
    secret = "whsec_" + base64.b64encode(key).decode() if adapter == "resend" else key.decode()
    for age in (0, 600):
        stamp = str(int(time.time()) - age)
        digest = hmac.digest(key, f"evt.{stamp}.".encode() + BODY, "sha256")
        headers = {f"{prefix}-id": "evt", f"{prefix}-timestamp": stamp,
                   f"{prefix}-signature": "v1,old v1," + base64.b64encode(digest).decode()}
        assert verify_signature(adapter, secret, BODY, headers) == (age == 0)
        assert not verify_signature(adapter, secret, BODY + b" ", headers)
        assert not verify_signature(adapter, secret, BODY, {"X-Webhook-Secret": secret})


def test_mailgun_signed_token_in_json():
    stamp = str(int(time.time()))
    digest = hmac.digest(SECRET.encode(), (stamp + "nonce").encode(), "sha256").hex()
    data = {"signature": {"timestamp": stamp, "token": "nonce", "signature": digest}}
    assert verify_signature("mailgun", SECRET, json.dumps(data).encode(), {})
    data["signature"]["token"] = "wrong"
    assert not verify_signature("mailgun", SECRET, json.dumps(data).encode(), {})
