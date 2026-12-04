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

# Import config first so python-dotenv loads the private project .env.
import config
from nch_xpub import validate_wallet_hierarchy, validate_wallet_vectors, xpub_backend_status, XPubError
from nch_xpub_vectors import get_wallet_receiving_addresses, XPubVectorConfigurationError


def _read_stdin(count: int) -> list[str]:
    values = [sys.stdin.readline().rstrip("\r\n") for _ in range(count)]
    if any(not value for value in values) or sys.stdin.readline() != "":
        raise ValueError(f"Expected exactly {count} non-empty xPub line(s)")
    return values


def main() -> int:
    print("NESS / PrivateNess BIP44 watch-only xPub validation")
    print("Production requires only the Account xPub. Input is never written to disk.")
    print("Do NOT enter a seed, mnemonic, xprv or private key.")
    backend = xpub_backend_status()
    if not backend.get("ready"):
        reason = str(backend.get("reason") or "xpub_backend_unavailable")
        if reason == "secp256k1_backend_missing":
            hint = 'On Termux, run: python -m pip install -r requirements-xpub-termux.txt'
        elif reason == "ecdsa_backend_not_configured":
            hint = "Run: python scripts/configure_xpub_backend.py"
        else:
            hint = "Install and configure the optional xPub dependencies for this Python environment"
        print(f"FAIL CLOSED: xPub cryptographic backend is not ready ({reason}). {hint}", file=sys.stderr)
        return 2
    try:
        wallet_vectors, vector_source = get_wallet_receiving_addresses()
    except XPubVectorConfigurationError as exc:
        print(f"FAIL CLOSED: {exc}", file=sys.stderr)
        return 2
    print(f"Reference-address source: {vector_source} ({len(wallet_vectors)} addresses; values hidden).")

    args = set(sys.argv[1:])
    allowed = ({"--stdin"}, {"--stdin-with-branches"}, {"--check-branches"}, set())
    if args not in allowed:
        print(
            "Usage: validate_nch_xpub.py [--stdin | --stdin-with-branches | --check-branches]",
            file=sys.stderr,
        )
        return 2

    with_branches = "--stdin-with-branches" in args or "--check-branches" in args
    try:
        if "--stdin" in args or "--stdin-with-branches" in args:
            values = _read_stdin(3 if with_branches else 1)
        elif sys.stdin.isatty():
            # Production needs only the Account xPub. Do not prompt for branch
            # xPubs by default: they are optional diagnostics, not .env inputs.
            account = str(config.NCH_ACCOUNT_XPUB or "").strip()
            if account:
                print("Account xPub loaded from private .env (value hidden).")
            else:
                account = getpass("Account xPub (depth 3, hidden): ").strip()
            if not account:
                raise ValueError("Account xPub is required")
            values = [account]
            if "--check-branches" in args:
                print("Optional check only. Production does not need either branch xPub.")
                receiving = getpass("Receiving branch xPub /0 (depth 4, hidden): ").strip()
                change = getpass("Change branch xPub /1 (depth 4, hidden): ").strip()
                if not receiving or not change:
                    raise ValueError("Both optional branch xPubs are required for this optional check")
                values.extend([receiving, change])
            with_branches = len(values) == 3
        else:
            print("Non-interactive input requires --stdin or --stdin-with-branches.", file=sys.stderr)
            return 2
    except KeyboardInterrupt:
        print("CANCELLED: no wallet data was changed. Re-run without --check-branches for the required Account xPub test.", file=sys.stderr)
        return 130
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
                account, values[1], values[2], wallet_vectors
            )
            print("PASS: Account xPub derives both supplied branch xPubs exactly.")
        else:
            derived = validate_wallet_vectors(account, wallet_vectors)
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
