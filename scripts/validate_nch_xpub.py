#!/usr/bin/env python3
"""Non-persisting validation of the PrivateNess BIP44 Account xPub.

Production needs only the depth-3 Account xPub: it derives /0/index and must
match all three independently supplied wallet receive-address vectors. Optional
branch-xPub mode adds a stricter Account -> /0,/1 hierarchy cross-check, but
branch xPubs are not required or stored by the production application.
"""
from getpass import getpass
from pathlib import Path
import sys

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from nch_xpub import validate_wallet_hierarchy, validate_wallet_vectors, XPubError
from nch_xpub_vectors import WALLET_RECEIVING_ADDRESSES


def _read_stdin(count: int) -> list[str]:
    values = [sys.stdin.readline().rstrip("\r\n") for _ in range(count)]
    if any(not value for value in values) or sys.stdin.readline() != "":
        raise ValueError(f"Expected exactly {count} non-empty xPub line(s)")
    return values


def main() -> int:
    print("NESS / PrivateNess BIP44 watch-only xPub validation")
    print("Production requires only the Account xPub. Input is never written to disk.")
    print("Do NOT enter a seed, mnemonic, xprv or private key.")

    args = set(sys.argv[1:])
    if len(args) > 1 or (args and args != {"--stdin"} and args != {"--stdin-with-branches"}):
        print("Usage: validate_nch_xpub.py [--stdin | --stdin-with-branches]", file=sys.stderr)
        return 2

    with_branches = "--stdin-with-branches" in args
    try:
        if args:
            values = _read_stdin(3 if with_branches else 1)
        elif sys.stdin.isatty():
            account = getpass("Account xPub (depth 3, hidden): ").strip()
            if not account:
                raise ValueError("Account xPub is required")
            values = [account]
            # Optional supplemental hierarchy check; not part of production needs.
            check_branches = input("Also verify optional /0 and /1 branch xPubs? [y/N]: ").strip().lower()
            if check_branches in {"y", "yes"}:
                receiving = getpass("Receiving branch xPub /0 (depth 4, hidden): ").strip()
                change = getpass("Change branch xPub /1 (depth 4, hidden): ").strip()
                if not receiving or not change:
                    raise ValueError("Both optional branch xPubs are required for the hierarchy check")
                values.extend([receiving, change])
                with_branches = True
        else:
            print("Non-interactive input requires --stdin or --stdin-with-branches.", file=sys.stderr)
            return 2
    except (EOFError, OSError, ValueError):
        print("FAIL CLOSED: key input was interrupted or incomplete.", file=sys.stderr)
        return 2

    account = values[0]
    if not account:
        print("FAIL CLOSED: Account xPub is required.", file=sys.stderr)
        return 2
    try:
        if with_branches:
            derived = validate_wallet_hierarchy(
                account, values[1], values[2], WALLET_RECEIVING_ADDRESSES
            )
            print("PASS: Account xPub derives both supplied branch xPubs exactly.")
        else:
            derived = validate_wallet_vectors(account, WALLET_RECEIVING_ADDRESSES)
        if len(derived) != 3:
            raise XPubError("Unexpected wallet-vector result count")
    except (XPubError, RuntimeError) as exc:
        print(f"FAIL CLOSED: {exc}", file=sys.stderr)
        return 2

    print("PASS: Account xPub derives /0/0, /0/1 and /0/2 matching all three wallet receive addresses.")
    print("The Account xPub is sufficient for production receiving allocation.")
    print("This does not certify chain endpoints, confirmations, reorg handling or payment settlement.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
