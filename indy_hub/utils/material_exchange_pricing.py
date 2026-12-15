"""Helpers for consistent Material Exchange pricing.

The goal is to keep pricing logic identical across:
- MaterialExchangeStock computed properties
- Material Exchange buy/sell views (when using live Fuzzwork prices)

Prices are based on Jita buy/sell plus a configurable markup, with an optional
"bounds" mode that clamps prices inside the Jita buy/sell spread.
"""

from __future__ import annotations

# Standard Library
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

MATERIAL_EXCHANGE_PRICE_MAX = Decimal("999999999999999999.99")
MATERIAL_EXCHANGE_ORDER_TOTAL_MAX = Decimal("99999999999999999999")
MATERIAL_EXCHANGE_PRICE_QUANTUM = Decimal("0.01")
# Two market decimals and two percentage decimals divided by 100.
MATERIAL_EXCHANGE_LINE_QUANTUM = Decimal("0.000001")


def exchange_price_text(price: Decimal) -> str:
    """Canonical machine-readable price, preserving at least two decimals."""
    whole, _, fraction = format(price, "f").partition(".")
    return f"{whole}.{fraction.rstrip('0').ljust(2, '0')}"


def _to_decimal(value) -> Decimal:
    if isinstance(value, Decimal):
        return value
    try:
        return Decimal(str(value or 0))
    except Exception:
        return Decimal("0")


def get_sell_price_override(*, config, type_id: int | None) -> Decimal | None:
    """Return the administrator-defined member sell price for one exact type."""

    if not config or not type_id:
        return None
    raw_overrides = getattr(config, "sell_price_overrides", {}) or {}
    if not isinstance(raw_overrides, dict):
        return None
    raw_value = raw_overrides.get(str(int(type_id)))
    if raw_value is None:
        raw_value = raw_overrides.get(int(type_id))
    value = _to_decimal(raw_value)
    if not value.is_finite():
        return None
    try:
        value = value.quantize(MATERIAL_EXCHANGE_PRICE_QUANTUM)
    except InvalidOperation:
        return None
    return value if 0 < value <= MATERIAL_EXCHANGE_PRICE_MAX else None


def apply_markup_with_jita_bounds(
    *,
    jita_buy: Decimal,
    jita_sell: Decimal,
    base_choice: str,
    percent: Decimal,
    enforce_bounds: bool,
) -> Decimal:
    """Return price after applying markup and optional Jita buy/sell bounds.

    Rules (when enforce_bounds=True):
    - If base is Jita Sell and percent is negative: don't go below Jita Buy.
    - If base is Jita Buy and percent is positive: don't go above Jita Sell.

    This keeps computed prices inside the buy/sell spread.
    """

    jita_buy_d = _to_decimal(jita_buy)
    jita_sell_d = _to_decimal(jita_sell)
    percent_d = _to_decimal(percent)

    base = jita_sell_d if base_choice == "sell" else jita_buy_d
    price = base * (Decimal("1") + (percent_d / Decimal("100")))

    if enforce_bounds:
        if base_choice == "sell" and percent_d < 0 and jita_buy_d:
            price = max(price, jita_buy_d)
        if base_choice == "buy" and percent_d > 0 and jita_sell_d:
            price = min(price, jita_sell_d)

    if price.is_finite() and abs(price) <= MATERIAL_EXCHANGE_PRICE_MAX:
        # External quotes can have more digits than the stored market prices.
        return price.quantize(MATERIAL_EXCHANGE_LINE_QUANTUM, rounding=ROUND_HALF_UP)
    return price


def compute_sell_price_to_member(
    *, config, jita_buy: Decimal, jita_sell: Decimal
) -> Decimal:
    """Price when member buys FROM hub (uses config.buy_markup_*)."""

    return apply_markup_with_jita_bounds(
        jita_buy=jita_buy,
        jita_sell=jita_sell,
        base_choice=getattr(config, "buy_markup_base", "buy"),
        percent=getattr(config, "buy_markup_percent", Decimal("0")),
        enforce_bounds=bool(getattr(config, "enforce_jita_price_bounds", False)),
    )


def compute_buy_price_from_member(
    *,
    config,
    jita_buy: Decimal,
    jita_sell: Decimal,
    type_id: int | None = None,
) -> Decimal:
    """Price when member sells TO hub (uses config.sell_markup_*)."""

    configured_price = get_sell_price_override(config=config, type_id=type_id)
    if configured_price is not None:
        return configured_price

    return apply_markup_with_jita_bounds(
        jita_buy=jita_buy,
        jita_sell=jita_sell,
        base_choice=getattr(config, "sell_markup_base", "buy"),
        percent=getattr(config, "sell_markup_percent", Decimal("0")),
        enforce_bounds=bool(getattr(config, "enforce_jita_price_bounds", False)),
    )
