"""Local certificate authority so the iPhone talks to the MacBook over HTTPS.

The CA is created once and installed once on the iPhone. The server
certificate is re-issued automatically when the MacBook's IP changes;
the iPhone keeps trusting it because the CA stays the same.
"""
import datetime as dt
import ipaddress
import json

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from . import config

CA_CERT = "santa-ca.crt"
CA_KEY = "santa-ca.key"
SRV_CERT = "server.crt"
SRV_KEY = "server.key"
META = "server.json"


def _key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _write_key(path, key):
    path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL,
                                       serialization.NoEncryption()))
    path.chmod(0o600)


def ensure_ca():
    d = config.CERTS_DIR
    if (d / CA_CERT).exists() and (d / CA_KEY).exists():
        key = serialization.load_pem_private_key((d / CA_KEY).read_bytes(), None)
        cert = x509.load_pem_x509_certificate((d / CA_CERT).read_bytes())
        return key, cert
    key = _key()
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Santa Photo Gifts Local CA"),
                      x509.NameAttribute(NameOID.ORGANIZATION_NAME, "Santa Photo Gifts")])
    now = dt.datetime.now(dt.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - dt.timedelta(days=1)).not_valid_after(now + dt.timedelta(days=3650))
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .add_extension(x509.KeyUsage(digital_signature=True, key_cert_sign=True, crl_sign=True,
                                         content_commitment=False, key_encipherment=False, data_encipherment=False,
                                         key_agreement=False, encipher_only=False, decipher_only=False), critical=True)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
            .sign(key, hashes.SHA256()))
    _write_key(d / CA_KEY, key)
    (d / CA_CERT).write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return key, cert


def ensure_server_cert(ips, dns_names):
    """Returns (cert_path, key_path). Re-issues when the address list changes or expiry is near."""
    d = config.CERTS_DIR
    d.mkdir(parents=True, exist_ok=True)
    ca_key, ca_cert = ensure_ca()
    want = {"ips": sorted(set(ips) | {"127.0.0.1"}), "dns": sorted(set(dns_names) | {"localhost"})}
    meta_p = d / META
    if (d / SRV_CERT).exists() and meta_p.exists():
        meta = json.loads(meta_p.read_text())
        cert = x509.load_pem_x509_certificate((d / SRV_CERT).read_bytes())
        left = cert.not_valid_after_utc - dt.datetime.now(dt.timezone.utc)
        if meta.get("ips") == want["ips"] and meta.get("dns") == want["dns"] and left.days > 30:
            return d / SRV_CERT, d / SRV_KEY
    key = _key()
    now = dt.datetime.now(dt.timezone.utc)
    san = [x509.DNSName(n) for n in want["dns"]] + [x509.IPAddress(ipaddress.ip_address(i)) for i in want["ips"]]
    cert = (x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, next((i for i in want["ips"] if not i.startswith("127.")), "127.0.0.1"))]))
            .issuer_name(ca_cert.subject).public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - dt.timedelta(days=1)).not_valid_after(now + dt.timedelta(days=800))  # iOS max 825
            .add_extension(x509.SubjectAlternativeName(san), critical=False)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.KeyUsage(digital_signature=True, key_encipherment=True, key_cert_sign=False,
                                         crl_sign=False, content_commitment=False, data_encipherment=False,
                                         key_agreement=False, encipher_only=False, decipher_only=False), critical=True)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
            .sign(ca_key, hashes.SHA256()))
    _write_key(d / SRV_KEY, key)
    (d / SRV_CERT).write_bytes(cert.public_bytes(serialization.Encoding.PEM)
                               + ca_cert.public_bytes(serialization.Encoding.PEM))
    meta_p.write_text(json.dumps(want))
    return d / SRV_CERT, d / SRV_KEY


def ca_der():
    _, cert = ensure_ca()
    return cert.public_bytes(serialization.Encoding.DER)
