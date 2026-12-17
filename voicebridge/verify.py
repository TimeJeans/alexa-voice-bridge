"""Check that a request really came from Alexa.

Follows Amazon's "Manually verify that the request was sent by Alexa" steps:
https://developer.amazon.com/docs/alexa/custom-skills/host-a-custom-skill-as-a-web-service.html
"""
import base64
import json
import posixpath
import warnings
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

import certifi
import httpx
from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.x509.verification import DNSName, PolicyBuilder, Store, VerificationError

CERT_SAN = "echo-api.amazon.com"
TOLERANCE_SECONDS = 150
MAX_CHAIN_BYTES = 64 * 1024


class NotAlexa(Exception):
    """The request failed verification. Reply 400 and do nothing else."""


def check_cert_url(url: str) -> str:
    """Validate SignatureCertChainUrl and return its normalised form."""
    try:
        u = urlsplit(url)
        port = u.port
    except ValueError:
        raise NotAlexa("unparseable certificate URL")
    # normpath removes dot segments and duplicate slashes; the fragment is dropped by not using it
    path = "/" + posixpath.normpath(u.path).lstrip("/")
    if (u.scheme.lower() != "https" or (u.hostname or "").lower() != "s3.amazonaws.com"
            or not path.startswith("/echo.api/") or port not in (None, 443)):
        raise NotAlexa("certificate URL is not Amazon's")
    return "https://s3.amazonaws.com" + path


async def _download(url: str) -> bytes:
    async with httpx.AsyncClient(timeout=3.0, follow_redirects=False) as client:
        r = await client.get(url)
    if r.status_code != 200 or len(r.content) > MAX_CHAIN_BYTES:
        raise NotAlexa(f"could not fetch certificate chain ({r.status_code})")
    return r.content


def _system_roots() -> list[x509.Certificate]:
    """The certifi root bundle, loaded one certificate at a time so one odd entry cannot break startup."""
    roots = []
    for block in Path(certifi.where()).read_bytes().split(b"-----END CERTIFICATE-----"):
        if b"-----BEGIN CERTIFICATE-----" in block:
            try:
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore")
                    roots.append(x509.load_pem_x509_certificate(block + b"-----END CERTIFICATE-----\n"))
            except ValueError:
                pass
    return roots


def _timestamp(value) -> datetime:
    if isinstance(value, (int, float)) or (isinstance(value, str) and value.isdigit()):
        return datetime.fromtimestamp(int(value) / 1000, timezone.utc)
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


class Verifier:
    def __init__(self, roots=None, fetch=_download):
        self._store = Store(roots if roots is not None else _system_roots())
        self._fetch = fetch
        self._leaves: dict[str, x509.Certificate] = {}   # validated signing certs by URL

    def _validated_leaf(self, pem: bytes, now: datetime) -> x509.Certificate:
        try:
            chain = x509.load_pem_x509_certificates(pem)
            leaf, rest = chain[0], chain[1:]
            # One call covers: validity dates, echo-api.amazon.com in the SANs, chain of trust to a root
            verifier = PolicyBuilder().store(self._store).time(now).build_server_verifier(DNSName(CERT_SAN))
            verifier.verify(leaf, rest)
        except (ValueError, IndexError, VerificationError) as e:
            raise NotAlexa(f"signing certificate rejected: {e}")
        if not isinstance(leaf.public_key(), rsa.RSAPublicKey):
            raise NotAlexa("signing certificate is not RSA")
        return leaf

    async def verify(self, headers, body: bytes, now: datetime | None = None) -> dict:
        """Return the parsed request envelope, or raise NotAlexa."""
        now = now or datetime.now(timezone.utc)
        url = check_cert_url(headers.get("signaturecertchainurl", ""))
        try:
            signature = base64.b64decode(headers.get("signature-256", ""), validate=True)
        except ValueError:
            raise NotAlexa("signature is not base64")
        if not signature:
            raise NotAlexa("missing signature")

        leaf = self._leaves.get(url)
        if leaf is None or not (leaf.not_valid_before_utc <= now <= leaf.not_valid_after_utc):
            leaf = self._validated_leaf(await self._fetch(url), now)
            if len(self._leaves) >= 8:
                self._leaves.clear()
            self._leaves[url] = leaf

        try:
            leaf.public_key().verify(signature, body, padding.PKCS1v15(), hashes.SHA256())
        except InvalidSignature:
            raise NotAlexa("signature does not match body")

        try:
            envelope = json.loads(body)
            sent = _timestamp(envelope["request"]["timestamp"])
        except (ValueError, KeyError, TypeError):
            raise NotAlexa("no usable timestamp")
        if abs((now - sent).total_seconds()) > TOLERANCE_SECONDS:
            raise NotAlexa("timestamp outside tolerance")
        return envelope
