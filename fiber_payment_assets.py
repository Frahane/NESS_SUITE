"""Shared, exact Fiber output-asset parsing for future multi-asset payments.

Fiber transactions carry base coin amounts in ``outputs[].coins`` and coin-hours
in ``outputs[].hours``. These are distinct assets and must never be inferred from
chain names or ticker metadata. Amounts are represented as integer atomic units.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any


@dataclass(frozen=True)
class FiberAssetSpec:
    code: str
    output_field: str
    decimals: int
    legacy_aliases: tuple[str, ...] = ()

    @property
    def scale(self) -> int:
        return 10 ** self.decimals

    def parse_output(self, value: Any) -> int:
        if self.output_field == "hours":
            if isinstance(value, bool):
                raise ValueError("Invalid Fiber coin-hours output")
            if isinstance(value, int):
                amount = value
            elif isinstance(value, str) and re.fullmatch(r"[0-9]+", value.strip()):
                amount = int(value.strip())
            else:
                raise ValueError("Invalid Fiber coin-hours output")
        else:
            # Skycoin/Fiber API emits decimal coin amounts as strings. Reject
            # floats and exponent notation to avoid binary rounding ambiguity.
            if not isinstance(value, str):
                raise ValueError("Fiber base-coin output must be a decimal string")
            text = value.strip()
            match = re.fullmatch(r"(0|[1-9][0-9]*)(?:\.([0-9]{1,6}))?", text)
            if not match:
                raise ValueError("Invalid Fiber base-coin output precision or format")
            whole = int(match.group(1))
            fraction = (match.group(2) or "").ljust(self.decimals, "0")
            amount = whole * self.scale + (int(fraction) if fraction else 0)
        if amount < 0:
            raise ValueError("Negative Fiber output amount")
        return amount

    def parse_configured_amount(self, value: Any) -> int:
        """Parse an operator-configured decimal amount to atomic units."""
        return self.parse_output(value if isinstance(value, str) else str(value))

    def format_atomic(self, amount: int) -> str:
        if isinstance(amount, bool) or not isinstance(amount, int) or amount < 0:
            raise ValueError("Invalid atomic amount")
        if self.decimals == 0:
            return str(amount)
        whole, fractional = divmod(amount, self.scale)
        return f"{whole}.{fractional:0{self.decimals}d}"


FIBER_ASSETS: dict[str, FiberAssetSpec] = {
    "FIBER_COIN_HOURS": FiberAssetSpec("FIBER_COIN_HOURS", "hours", 0, ("NCH", "COIN_HOURS")),
    "FIBER_BASE_COIN": FiberAssetSpec("FIBER_BASE_COIN", "coins", 6, ("COIN",)),
}


def get_fiber_asset(asset_code: str) -> FiberAssetSpec:
    normalized = str(asset_code or "").strip().upper()
    if normalized in FIBER_ASSETS:
        return FIBER_ASSETS[normalized]
    for spec in FIBER_ASSETS.values():
        if normalized in spec.legacy_aliases:
            return spec
    raise ValueError("Unsupported Fiber payment asset")
