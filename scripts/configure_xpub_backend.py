#!/usr/bin/env python3
"""Check the built-in, dependency-free NESS watch-only BIP32 backend.

The NESS implementation derives public BIP32 children using Python's standard
library only. It does not edit site-packages and does not require bip_utils,
coincurve, ecdsa, or native extensions.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check-only", action="store_true", help="Compatibility flag; never changes installed packages")
    parser.parse_args()
    try:
        from nch_xpub import xpub_backend_status
        status = xpub_backend_status()
    except Exception:
        print("xPub backend unavailable: the built-in BIP32 runtime could not be loaded.", file=sys.stderr)
        return 2
    if not status.get("ready"):
        print("xPub backend unavailable.", file=sys.stderr)
        return 2
    print("xPub backend: Python standard-library BIP32/secp256k1.")
    print("No optional cryptographic package or native extension is required.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
