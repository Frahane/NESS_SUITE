"""Public receive-address vectors for watch-only NCH xPub validation.

The built-in references are the three wallet addresses captured during the
original NESS xPub integration. Operators may override all three through the
private .env when migrating to a different treasury wallet. They are validation
inputs only; payment allocation never reads these fixed references.
"""
from __future__ import annotations

import os
from collections.abc import Mapping

DEFAULT_WALLET_RECEIVING_ADDRESSES = (
    "gtFKZHX4Wq8ekFfG85PsmqsDcMXkLmgEsT",
    "2KWmR88W2eFkVhuSAPuSUhsxuqoXqSpykBN",
    "hxqh6akKsXjw9hHWPYYpqMcm1EW6399ZWJ",
)

# Backward-compatible name for tests/tools that explicitly need the project
# defaults. Runtime validators should call get_wallet_receiving_addresses().
WALLET_RECEIVING_ADDRESSES = DEFAULT_WALLET_RECEIVING_ADDRESSES
_VECTOR_KEYS = ("NCH_XPUB_VECTOR_0", "NCH_XPUB_VECTOR_1", "NCH_XPUB_VECTOR_2")


class XPubVectorConfigurationError(ValueError):
    """Raised when operator-supplied xPub reference vectors are incomplete."""


def get_wallet_receiving_addresses(env: Mapping[str, str] | None = None) -> tuple[tuple[str, str, str], str]:
    """Return three references plus their source label without printing them.

    If every override is empty, keep compatibility with the three original
    project references. If any override is supplied, require all three; partial
    sets must never silently combine addresses from different wallets.
    """
    source = os.environ if env is None else env
    values = tuple(str(source.get(key, "") or "").strip() for key in _VECTOR_KEYS)
    configured = tuple(bool(value) for value in values)
    if not any(configured):
        return DEFAULT_WALLET_RECEIVING_ADDRESSES, "built-in-project-references"
    if not all(configured):
        missing = [str(i) for i, present in enumerate(configured) if not present]
        raise XPubVectorConfigurationError(
            "Set all three NCH_XPUB_VECTOR_0..2 values or leave all three empty; "
            "missing vector indexes: " + ", ".join(missing)
        )
    if len(set(values)) != 3:
        raise XPubVectorConfigurationError("The three NCH xPub reference addresses must be distinct")
    if any(len(value) < 20 or len(value) > 64 or any(ch.isspace() for ch in value) for value in values):
        raise XPubVectorConfigurationError("NCH xPub reference addresses have an invalid format")
    return values, "dotenv-overrides"
