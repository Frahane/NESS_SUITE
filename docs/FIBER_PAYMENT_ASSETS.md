# Fiber payment assets

NESS Suite uses one Fiber source/proof engine for all assets exposed by a Fiber
transaction. Asset amounts remain separate and are never inferred from a ticker.

| Internal asset code | Fiber output field | Precision | Atomic unit |
|---|---|---:|---|
| `FIBER_COIN_HOURS` (legacy alias `NCH`) | `outputs[].hours` | 0 | 1 coin-hour |
| `FIBER_BASE_COIN` (legacy alias `SKY`) | `outputs[].coins` | 6 | 0.000001 base coin |

The shared verifier first selects a transaction source, then pins every read
(TX record, block inclusion and stable chain head) to that same source. It checks
the requested destination, the exact asset field, amount, transaction age,
canonical inclusion and confirmation depth. It does not require a configured
coin name, ticker or genesis hash.

`verify_nch_payment_on_chain()` remains a compatibility wrapper over
`verify_fiber_asset_payment_on_chain(..., asset_code="FIBER_COIN_HOURS")`.

The base-coin verifier is available as a shared rail foundation, but the current
commercial payment-intent schema and product catalogue remain coin-hours-based.
Base-coin checkout must not be enabled until an asset code and fixed-point
atomic price are persisted on each intent and each product's price schedule is
explicitly configured. No implicit exchange rate or ticker-based conversion is
permitted. Coin-hours and base coins are distinct assets in the same Fiber
transaction format.

## Chain-source policy

Source-bound verification is mandatory. Legacy `NCH_PAYMENT_CHAIN_IDENTITY_MODE`
values such as `strict-genesis` are ignored at runtime. `NCH_NODE_URL` is an
optional preferred remote Fiber API; public JSON Explorer endpoints are the
fallback when selecting a source. Once a TX source is selected, settlement
never switches to a different endpoint while proving that transaction.
