"""Trainer and Show certificates, local identity files and TLS connections."""

from __future__ import annotations

import datetime
import hashlib
import logging
import os
import secrets
import ssl
from dataclasses import dataclass
from pathlib import Path
from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from . import protocol as p

_LOGGER = logging.getLogger(__name__)
NOT_BEFORE = datetime.datetime(1970, 1, 1, 0, 0, 0, tzinfo=datetime.timezone.utc)
NOT_AFTER = datetime.datetime(2099, 12, 31, 23, 59, 59, tzinfo=datetime.timezone.utc)
UNIT_CN_PREFIX = "echo-unit-"
BRIDGE_CN_PREFIX = "echo-bridge-"
ID_BYTES = 16


class IdentityError(Exception):
    """The identity material on disk is not usable, and the message says how."""


def exactly_one_certificate(pem_text: str) -> bool:
    """True when this PEM holds one certificate and nothing else of substance.

    Without this, `ca_certs` trusts every certificate in a file while
    `ssl.PEM_cert_to_DER_cert` reads only the first, so a second certificate
    slipped into a unit's trust store would be trusted by the handshake and
    invisible to the fingerprint the unit computed. The equivalence the whole
    unit-side identity check rests on would be void, and nothing would say so.

    A `False` is a hard refusal with its own log line at every one of its three
    call sites, never a warning.
    """
    begins = pem_text.count("-----BEGIN CERTIFICATE-----")
    ends = pem_text.count("-----END CERTIFICATE-----")
    if begins != 1 or ends != 1:
        return False
    return pem_text.split("-----END CERTIFICATE-----", 1)[1].strip() == ""


def fingerprint(der: bytes) -> str:
    """The name a certificate is known by: `sha256:` and 64 lowercase hex.

    Seventy-one characters in total. The bridge computes a peer's from
    `ssl_object.getpeercert(binary_form=True)`; the unit, which cannot ask for
    that, computes its pinned bridge's from the DER of the one certificate in
    `bridge.pem`. The mDNS advertisement carries the 64 hex characters without
    the prefix.
    """
    return "sha256:" + hashlib.sha256(der).hexdigest()


def der_of(pem_text: str) -> bytes:
    """The DER bytes of the one certificate in a PEM, refusing anything else.

    Every caller here is about to hash this or verify a signature against it,
    and reading the first of several certificates would produce a fingerprint
    for a certificate that was not the one being trusted.
    """
    if not exactly_one_certificate(pem_text):
        raise IdentityError("this PEM does not hold exactly one certificate")
    return x509.load_pem_x509_certificate(pem_text.encode()).public_bytes(
        serialization.Encoding.DER)


def common_name(certificate: x509.Certificate) -> str:
    names = certificate.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
    return str(names[0].value) if names else ""


def check_unit_certificate(pem_text: str, device_id: str) -> x509.Certificate:
    """Parse a unit's certificate and refuse everything that is not one.

    Four things are checked, and each has a way of going wrong that would
    otherwise surface much later and somewhere else. The single-certificate
    rule is the invariant above. A key that is not P-256 would negotiate none
    of the four cipher suites the protocol floor allows, and would say so as a
    handshake failure with no explanation. A common name that disagrees with
    the `device_id` beside it means the pending list a person reads and the
    identity the bridge would adopt are two different things, which is exactly
    the confusion an attacker presenting a victim's public identifier wants.
    """
    if not exactly_one_certificate(pem_text):
        raise IdentityError("the certificate offered is not exactly one certificate")
    try:
        certificate = x509.load_pem_x509_certificate(pem_text.encode())
    except ValueError as error:
        raise IdentityError(f"the certificate offered will not parse: {error}") from error
    public = certificate.public_key()
    if not isinstance(public, ec.EllipticCurvePublicKey) or \
            not isinstance(public.curve, ec.SECP256R1):
        raise IdentityError("the certificate offered does not hold a P-256 key")
    if not is_device_id(device_id):
        raise IdentityError(f"{device_id!r} is not 32 lowercase hexadecimal characters")
    expected = UNIT_CN_PREFIX + device_id
    if common_name(certificate) != expected:
        raise IdentityError(
            f"the certificate says CN={common_name(certificate)!r} while the "
            f"message says device_id={device_id!r}, so they name two identities")
    return certificate


def is_device_id(value: str) -> bool:
    if len(value) != ID_BYTES * 2:
        return False
    return all(character in "0123456789abcdef" for character in value)


def sign(private_key: ec.EllipticCurvePrivateKey, message: bytes) -> bytes:
    """A DER-encoded ECDSA-SHA256 signature."""
    return private_key.sign(message, ec.ECDSA(hashes.SHA256()))


def verify(certificate: x509.Certificate, signature: bytes, message: bytes) -> bool:
    """Whether this certificate's key signed this message.

    Returns rather than raises, because every caller is deciding whether to
    refuse a peer and a refusal is an ordinary outcome on these two listeners.
    """
    public = certificate.public_key()
    if not isinstance(public, ec.EllipticCurvePublicKey):
        return False
    try:
        public.verify(signature, message, ec.ECDSA(hashes.SHA256()))
    except (InvalidSignature, ValueError):
        return False
    return True


@dataclass
class Identity:
    """The bridge's key pair, its certificate, and the names both are known by."""

    bridge_id: str
    key: ec.EllipticCurvePrivateKey
    certificate: x509.Certificate
    cert_pem: str
    key_path: Path
    cert_path: Path

    @property
    def der(self) -> bytes:
        return self.certificate.public_bytes(serialization.Encoding.DER)

    @property
    def fingerprint(self) -> str:
        return fingerprint(self.der)

    @property
    def common_name(self) -> str:
        return common_name(self.certificate)

    def sign(self, message: bytes) -> bytes:
        return sign(self.key, message)

    def describe(self) -> str:
        return f"{self.common_name} ({self.fingerprint[:19]}...)"


def _write_private(path: Path, data: bytes) -> None:
    """Write a private key so that it is never briefly world-readable.

    The mode is set by `os.umask` before the file is created rather than by
    `chmod` afterwards: a private key that was world-readable for a few
    milliseconds is still a private key that was world-readable, and the
    hardening list in `docs/onboarding.md` forbids exactly that. The temporary
    file, the two `fsync`s and the rename are what stop a crash mid-write from
    leaving a file the next start cannot read.
    """
    temporary = path.with_name(path.name + ".tmp")
    previous = os.umask(0o077)
    try:
        with open(temporary, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
    finally:
        os.umask(previous)
    os.replace(temporary, path)
    fsync_directory(path.parent)


def _write_public(path: Path, data: bytes) -> None:
    temporary = path.with_name(path.name + ".tmp")
    previous = os.umask(0o022)
    try:
        with open(temporary, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
    finally:
        os.umask(previous)
    os.replace(temporary, path)
    fsync_directory(path.parent)


def fsync_directory(directory: Path) -> None:
    if os.name == "nt":
        # Windows will not open a directory, so there is nothing to fsync; the
        # rename is still atomic there. The trainer (tools/trainer_link) runs
        # this module on Windows; the voice server never does.
        return
    handle = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(handle)
    except OSError:
        # Some filesystems refuse to fsync a directory. The rename above is
        # still atomic; what is lost is only the guarantee about when it lands.
        pass
    finally:
        os.close(handle)


def generate(common_name_value: str) -> tuple[ec.EllipticCurvePrivateKey, x509.Certificate]:
    """One self-signed P-256 identity, in the shape gate 0 verified.

    The extension set is deliberately short. `keyEncipherment` was in an
    earlier draft and is absent: it describes RSA key transport, which a P-256
    key cannot do, and a modern stack would be right to object to it. There is
    no extended key usage, because one certificate serves as a unit's TLS
    client identity in one connection and a bridge's TLS server identity in
    another, and an absent extended key usage satisfies every purpose whereas
    naming one would have to name both. There is no subject alternative name,
    because nothing checks names and one would suggest otherwise to whoever
    read the certificate next.
    """
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name_value)])
    certificate = (
        x509.CertificateBuilder()
        .subject_name(subject)
        # Self-signed, so the issuer is the subject.
        .issuer_name(subject)
        .public_key(key.public_key())
        # There is one certificate per identity and no issuing authority to
        # keep serial numbers unique for.
        .serial_number(1)
        .not_valid_before(NOT_BEFORE)
        .not_valid_after(NOT_AFTER)
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(digital_signature=True, content_commitment=False,
                          key_encipherment=False, data_encipherment=False,
                          key_agreement=False, key_cert_sign=True, crl_sign=False,
                          encipher_only=False, decipher_only=False),
            critical=True)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()),
                       critical=False)
        .sign(key, hashes.SHA256())
    )
    return key, certificate


def load_or_create(key_path: str | Path, cert_path: str | Path,
                   *, create: bool = True) -> Identity:
    """This installation's identity, generated on first use and never again.

    Regenerating it would drop every unit in the house at once, which is why
    generation happens only when the private key file is absent: an upgrade
    that regenerated an identity would look exactly like a bridge host restored
    from a backup taken before every adoption, and every unit would have to be
    adopted again with its printed code.

    The directory holding the key is created with mode 0700 for the same reason
    the key itself is 0600. A backup of it contains a private key, so a backup
    is as sensitive as the bridge host -- which is the deliberate trade: keeping
    the key somewhere a backup would miss would mean that restoring a bridge
    from backup orphaned every unit in the house.
    """
    key_path = Path(key_path)
    cert_path = Path(cert_path)

    if key_path.exists():
        return _load(key_path, cert_path)

    if not create:
        raise IdentityError(
            f"there is no bridge identity at {key_path}. The bridge generates "
            f"one the first time it starts; this call asked it not to.")

    previous = os.umask(0o077)
    try:
        key_path.parent.mkdir(parents=True, exist_ok=True)
        if cert_path.parent != key_path.parent:
            cert_path.parent.mkdir(parents=True, exist_ok=True)
    finally:
        os.umask(previous)

    bridge_id = secrets.token_hex(ID_BYTES)
    key, certificate = generate(BRIDGE_CN_PREFIX + bridge_id)
    _write_private(key_path, key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption()))
    cert_pem = certificate.public_bytes(serialization.Encoding.PEM).decode()
    _write_public(cert_path, cert_pem.encode())
    _LOGGER.info("generated this bridge's identity: CN=%s, %s, key in %s",
                 BRIDGE_CN_PREFIX + bridge_id, fingerprint(
                     certificate.public_bytes(serialization.Encoding.DER)), key_path)
    return Identity(bridge_id, key, certificate, cert_pem, key_path, cert_path)


def _load(key_path: Path, cert_path: Path) -> Identity:
    try:
        key = serialization.load_pem_private_key(key_path.read_bytes(), password=None)
    except (OSError, ValueError, TypeError) as error:
        raise IdentityError(
            f"the bridge's private key at {key_path} could not be read: {error}") from error
    if not isinstance(key, ec.EllipticCurvePrivateKey) or \
            not isinstance(key.curve, ec.SECP256R1):
        raise IdentityError(
            f"the bridge's private key at {key_path} is not a P-256 key, and the "
            f"four cipher suites this protocol allows all need one")
    try:
        cert_pem = cert_path.read_text()
    except OSError as error:
        raise IdentityError(
            f"the bridge's certificate at {cert_path} could not be read ({error}), "
            f"while its private key at {key_path} is there. Neither is useful "
            f"without the other; restore the certificate from the backup that "
            f"holds the key, or move both aside and let the bridge make a new "
            f"identity -- which means adopting every unit again.") from error
    if not exactly_one_certificate(cert_pem):
        raise IdentityError(
            f"{cert_path} does not hold exactly one certificate. This bridge's "
            f"identity is one self-signed certificate and a unit's trust store "
            f"is that file alone, so a second one in it would make the unit's "
            f"identity check mean something other than what it says.")
    certificate = x509.load_pem_x509_certificate(cert_pem.encode())
    name = common_name(certificate)
    if not name.startswith(BRIDGE_CN_PREFIX):
        raise IdentityError(
            f"{cert_path} says CN={name!r}, which is not a bridge identity "
            f"(they are {BRIDGE_CN_PREFIX}<32 hex characters>)")
    return Identity(name[len(BRIDGE_CN_PREFIX):], key, certificate, cert_pem,
                    key_path, cert_path)


def _base_context(identity: Identity) -> ssl.SSLContext:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    # The primary control on the protocol floor. The unit's cipher list is the
    # defence behind it, since the unit's Python has no way to set this.
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(str(identity.cert_path), str(identity.key_path))
    # Neither mechanism is needed by anything here, and both are untested code
    # in a decade-old library on the other end of the connection.
    context.options |= ssl.OP_NO_RENEGOTIATION | ssl.OP_NO_TICKET
    context.set_ciphers(p.AEAD_CIPHERS)
    return context


def session_context(identity: Identity, trust_bundle: str) -> ssl.SSLContext:
    """The context the session port listens behind.

    `CERT_REQUIRED` against a trust store holding only adopted units'
    certificates is the strongest single property in this design: an unknown
    client never reaches a line of bridge code that parses attacker-controlled
    frames. Loosening it to `CERT_OPTIONAL` to make a refusal code reachable
    was considered and rejected -- that would trade the boundary for a
    diagnostic, and the diagnostic already exists on the pairing port, where
    unauthenticated peers are expected and where the answer is signed.

    An empty trust bundle is legitimate and means a bridge that has adopted
    nothing: `verify_mode` stays `CERT_REQUIRED`, so every connection fails the
    handshake, which is the correct behaviour for a bridge with no units.
    """
    context = _base_context(identity)
    context.verify_mode = ssl.CERT_REQUIRED
    # No hostname is checked in either direction. The unit sends no server name
    # -- its `ssl` module has no SNI -- and identity here is the fingerprint of
    # the peer's certificate, looked up in the adoption store after the
    # handshake, not any name inside it.
    context.check_hostname = False
    if trust_bundle.strip():
        context.load_verify_locations(cadata=trust_bundle)
    return context


def pairing_context(identity: Identity) -> ssl.SSLContext:
    """The context the pairing port listens behind.

    The bridge presents its certificate and requests none, because a unit that
    has not been adopted has nothing this bridge would recognise. Neither side
    authenticates the other at the TLS layer here; the six messages inside do
    that. The encryption is still worth having: a passive listener sees no part
    of the exchange, so an attacker who wants any of it has to become an active
    man in the middle, and section 8 of `docs/secure-channel.md` prices what
    that buys them.
    """
    context = _base_context(identity)
    context.verify_mode = ssl.CERT_NONE
    context.check_hostname = False
    return context
