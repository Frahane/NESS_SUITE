#!/usr/bin/env python3
"""Generate NESS Voice VAPID keys and a storage-encryption key."""
import base64
import secrets
from pathlib import Path
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec


def b64u(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")

key = ec.generate_private_key(ec.SECP256R1())
private_pem = key.private_bytes(
    serialization.Encoding.PEM,
    serialization.PrivateFormat.PKCS8,
    serialization.NoEncryption(),
)
private_path = Path("ness_voice_vapid_private.pem")
if private_path.exists():
    raise SystemExit(f"Refusing to overwrite existing {private_path}; move it securely first.")
private_path.write_bytes(private_pem)
try:
    private_path.chmod(0o600)
except OSError:
    pass
numbers = key.public_key().public_numbers()
public_raw = b"\x04" + numbers.x.to_bytes(32, "big") + numbers.y.to_bytes(32, "big")
print(f"NESS_VOIP_VAPID_PRIVATE_KEY={private_path.resolve()}")
print(f"NESS_VOIP_VAPID_PUBLIC_KEY={b64u(public_raw)}")
print(f"NESS_VOIP_PUSH_STORAGE_KEY={b64u(secrets.token_bytes(32))}")
print("NESS_VOIP_VAPID_SUBJECT=mailto:YOUR-OPERATOR-CONTACT")
print("Keep the PEM and storage key secret; do not commit either to source control.")
