"""Signature verification against a private test PKI shaped like Amazon's chain."""
import base64
import json
from datetime import datetime, timedelta, timezone

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from voicebridge.verify import NotAlexa, Verifier, check_cert_url

NOW = datetime(2026, 12, 1, 23, 0, tzinfo=timezone.utc)
URL = "https://s3.amazonaws.com/echo.api/echo-api-cert.pem"


def _cert(subject, key, issuer_cert, issuer_key, ca, san=None, start=NOW - timedelta(days=30),
          end=NOW + timedelta(days=30)):
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, subject)])
    b = (x509.CertificateBuilder().subject_name(name)
         .issuer_name(issuer_cert.subject if issuer_cert else name)
         .public_key(key.public_key()).serial_number(x509.random_serial_number())
         .not_valid_before(start).not_valid_after(end)
         .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
         .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
         .add_extension(x509.KeyUsage(digital_signature=not ca, key_cert_sign=ca, crl_sign=ca,
                                      content_commitment=False, key_encipherment=False,
                                      data_encipherment=False, key_agreement=False, encipher_only=False,
                                      decipher_only=False), critical=True))
    if issuer_cert:
        b = b.add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(issuer_key.public_key()),
                            critical=False)
    if san:
        b = (b.add_extension(x509.SubjectAlternativeName([x509.DNSName(san)]), critical=False)
             .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False))
    return b.sign(issuer_key or key, hashes.SHA256())


@pytest.fixture(scope="module")
def pki():
    keys = {n: rsa.generate_private_key(public_exponent=65537, key_size=2048) for n in ("root", "mid", "leaf", "evil")}
    root = _cert("Test Root", keys["root"], None, None, ca=True)
    mid = _cert("Test Intermediate", keys["mid"], root, keys["root"], ca=True)
    return keys, root, mid


def chain(pki, san="echo-api.amazon.com", **kw):
    keys, root, mid = pki
    leaf = _cert("echo-api.amazon.com", keys["leaf"], mid, keys["mid"], ca=False, san=san, **kw)
    return b"".join(c.public_bytes(serialization.Encoding.PEM) for c in (leaf, mid, root))


def signed(pki, body: bytes, key="leaf"):
    sig = pki[0][key].sign(body, padding.PKCS1v15(), hashes.SHA256())
    return {"signaturecertchainurl": URL, "signature-256": base64.b64encode(sig).decode()}


def body_at(when=NOW) -> bytes:
    return json.dumps({"request": {"type": "LaunchRequest", "timestamp": when.strftime("%Y-%m-%dT%H:%M:%SZ")}}).encode()


def verifier(pki, pem, counter=None):
    async def fetch(url):
        if counter is not None:
            counter.append(url)
        return pem
    return Verifier(roots=[pki[1]], fetch=fetch)


async def test_genuine_request_passes_and_cert_is_cached(pki):
    fetched = []
    v = verifier(pki, chain(pki), fetched)
    body = body_at()
    assert (await v.verify(signed(pki, body), body, now=NOW))["request"]["type"] == "LaunchRequest"
    await v.verify(signed(pki, body), body, now=NOW)
    assert fetched == [URL]


async def test_tampered_body_fails(pki):
    v = verifier(pki, chain(pki))
    with pytest.raises(NotAlexa, match="does not match"):
        await v.verify(signed(pki, body_at()), body_at() + b" ", now=NOW)


async def test_signature_from_another_key_fails(pki):
    v = verifier(pki, chain(pki))
    body = body_at()
    with pytest.raises(NotAlexa, match="does not match"):
        await v.verify(signed(pki, body, key="evil"), body, now=NOW)


async def test_old_and_future_timestamps_fail(pki):
    v = verifier(pki, chain(pki))
    for skew in (-151, 151):
        body = body_at(NOW + timedelta(seconds=skew))
        with pytest.raises(NotAlexa, match="tolerance"):
            await v.verify(signed(pki, body), body, now=NOW)
    body = body_at(NOW - timedelta(seconds=140))
    await v.verify(signed(pki, body), body, now=NOW)


async def test_wrong_san_expired_and_untrusted_chain_fail(pki):
    body = body_at()
    for pem in (chain(pki, san="evil.example.com"),
                chain(pki, start=NOW - timedelta(days=60), end=NOW - timedelta(days=1))):
        with pytest.raises(NotAlexa, match="certificate rejected"):
            await verifier(pki, pem).verify(signed(pki, body), body, now=NOW)

    async def fetch(url):
        return chain(pki)
    default_roots = Verifier(fetch=fetch)       # real root store does not trust the test root
    with pytest.raises(NotAlexa, match="certificate rejected"):
        await default_roots.verify(signed(pki, body), body, now=NOW)


async def test_missing_or_bad_headers_fail(pki):
    v = verifier(pki, chain(pki))
    body = body_at()
    good = signed(pki, body)
    for headers in ({}, {"signaturecertchainurl": URL}, {**good, "signature-256": "not base64!"},
                    {**good, "signaturecertchainurl": "https://evil.example.com/echo.api/cert.pem"}):
        with pytest.raises(NotAlexa):
            await v.verify(headers, body, now=NOW)


@pytest.mark.parametrize("url, ok", [
    ("https://s3.amazonaws.com/echo.api/echo-api-cert.pem", True),
    ("https://s3.amazonaws.com:443/echo.api/echo-api-cert.pem", True),
    ("https://s3.amazonaws.com/echo.api/../echo.api/echo-api-cert.pem", True),
    ("HTTPS://S3.AMAZONAWS.COM//echo.api/echo-api-cert.pem#frag", True),
    ("http://s3.amazonaws.com/echo.api/echo-api-cert.pem", False),
    ("https://notamazon.com/echo.api/echo-api-cert.pem", False),
    ("https://s3.amazonaws.com/EcHo.aPi/echo-api-cert.pem", False),
    ("https://s3.amazonaws.com:563/echo.api/echo-api-cert.pem", False),
    ("https://s3.amazonaws.com/echo.api/../other/cert.pem", False),
    ("https://s3.amazonaws.com@evil.example.com/echo.api/cert.pem", False),
    ("", False),
])
def test_cert_url_rules(url, ok):
    if ok:
        assert check_cert_url(url) == "https://s3.amazonaws.com/echo.api/echo-api-cert.pem"
    else:
        with pytest.raises(NotAlexa):
            check_cert_url(url)
