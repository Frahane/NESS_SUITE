# NESS SUITE M5.3.1.16 — Payment Intent Diagnostics & xPub Validator UX

## Root cause confirmed from the supplied operator configuration

The supplied configuration explicitly had `NCH_XPUB_ENABLED=0` and did not show `NCH_PAYMENT_ADDRESS`. In legacy mode, the payment engine requires `NCH_PAYMENT_ADDRESS`; it cannot create a payable intent without a receiving address. The previous implementation discovered the chain identity before checking this local treasury configuration, delaying and obscuring the actionable error.

The Burn API also logged only the exception class (`PaymentIntentError`) and returned a generic `payment_intent_unavailable` response. This prevented operators from distinguishing a missing treasury address from an Explorer failure, an invalid xPub, or a database problem.

## Changes

1. Added `validate_treasury_configuration()` and moved it before Explorer/genesis discovery and SQLite writes. Missing legacy address, missing Account xPub, and missing wallet ID now fail fast.
2. Added stable `PaymentIntentError.code` and safe operator-facing messages. The Burn API logs the stable code, exception type and bounded static detail, while returning a non-secret diagnostic code and human-readable message to clients. The Burn UI now prefers that message. It does not return the xPub, receiving address, seed, or private data.
3. Database lock errors from chain-pin persistence, schema migration and address reservation are classified as `payment_database_busy`; other storage errors are classified separately. This prevents a storage failure from being mislabeled as a generic service-busy event.
4. Updated `validate_nch_xpub.py`: the default interactive path reads the Account xPub from `.env` and validates the three receiving-address vectors immediately. It no longer asks for optional branch `/0` and `/1` xPubs. Full branch hierarchy validation is opt-in via `--check-branches` or `--stdin-with-branches`.
5. `Ctrl+C` is now handled as a clean cancellation rather than an uncaught traceback.
6. Updated `.env.example` and README to state clearly that `NCH_XPUB_ENABLED=0` requires `NCH_PAYMENT_ADDRESS`.

## Required operator action

The Account xPub is already loaded from the private `.env` according to the user's terminal output, but it has not yet passed the cryptographic vector comparison: the previous run was interrupted while requesting optional branch xPubs.

Run:

```bash
python scripts/validate_nch_xpub.py
```

Do not enter `y`; the normal command no longer asks that question. A `PASS` confirms that the Account xPub derives the three configured receive-address vectors. If it reports vector mismatch, provide the first three ordinary `/0/0`, `/0/1`, `/0/2` receive addresses from that same wallet as `NCH_XPUB_VECTOR_0..2` in `.env` (not the extended public keys labelled Account, Receiving Chain or Change Chain).

After and only after a `PASS`, set:

```dotenv
NCH_XPUB_ENABLED=1
NCH_XPUB_WALLET_ID=privateness-treasury
```

Keep `NCH_PAYMENT_ADDRESS` empty in xPub mode. If the operator chooses legacy mode instead, set `NCH_XPUB_ENABLED=0` and a valid `NCH_PAYMENT_ADDRESS`. Never leave both receiving modes unavailable.

## Verification

- Python: 504 passed, 9 skipped, 79 subtests passed. The environment's `tests/test_burn_download_quota.py` module was excluded from collection because it requires `werkzeug.test`, unavailable in this audit environment.
- Node: 34 passed, 0 failed.
- Python bytecode compilation: passed for modified modules.

The real Android/Termux `.env`, public Explorer access, xPub vector match and an actual NCH settlement have not been validated by this archive build. Production activation remains blocked pending those operator-side checks.
