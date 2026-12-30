"""Exact decimal money arithmetic helpers.

All monetary math uses decimal.Decimal with ROUND_HALF_UP (standard Indian
commercial & GST rounding). Raw Python floats and booleans are strictly
rejected at the boundary to prevent silent IEEE-754 precision errors.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation, ROUND_DOWN, ROUND_HALF_UP
from typing import Iterable, Sequence, TypeAlias

from .exceptions import InvalidMoneyError

MoneyLike: TypeAlias = Decimal | int | str

PAISA = Decimal("0.01")
RUPEE = Decimal("1")
ZERO = Decimal("0.00")
HUNDRED = Decimal("100")


def to_decimal(value: MoneyLike, field_name: str = "value") -> Decimal:
    """Convert a Decimal, int, or numeric string into an exact Decimal.

    Rejects raw floats and booleans to guarantee no binary floating-point drift.
    """
    if isinstance(value, bool):
        raise InvalidMoneyError(f"{field_name}: boolean values are not valid decimals.")
    if isinstance(value, float):
        raise InvalidMoneyError(
            f"{field_name}: raw float ({value!r}) is forbidden; pass Decimal, int, or str."
        )
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise InvalidMoneyError(f"{field_name}: decimal must be finite, got {value!r}.")
        return value
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            raise InvalidMoneyError(f"{field_name}: empty string is not a valid decimal.")
        try:
            dec = Decimal(stripped)
        except InvalidOperation as exc:
            raise InvalidMoneyError(
                f"{field_name}: invalid numeric string {value!r}."
            ) from exc
        if not dec.is_finite():
            raise InvalidMoneyError(f"{field_name}: decimal must be finite, got {value!r}.")
        return dec
    raise InvalidMoneyError(
        f"{field_name}: unsupported type {type(value).__name__}; expected Decimal, int, or str."
    )


def to_money(value: MoneyLike, field_name: str = "amount") -> Decimal:
    """Convert a numeric value to an exact paisa-quantized Decimal (ROUND_HALF_UP)."""
    return quantize_money(to_decimal(value, field_name=field_name))


def quantize_money(value: Decimal) -> Decimal:
    """Round an exact Decimal to 2 decimal places (paisa) using ROUND_HALF_UP."""
    return value.quantize(PAISA, rounding=ROUND_HALF_UP)


def round_to_rupee(value: Decimal) -> tuple[Decimal, Decimal]:
    """Round an invoice total to the nearest whole rupee (ROUND_HALF_UP).

    Returns (rounded_total, round_off_adjustment) where:
        rounded_total == value + round_off_adjustment
    """
    exact = quantize_money(value)
    rounded = exact.quantize(RUPEE, rounding=ROUND_HALF_UP).quantize(PAISA)
    adjustment = quantize_money(rounded - exact)
    return rounded, adjustment


def split_gst_half(tax_amount: Decimal) -> tuple[Decimal, Decimal]:
    """Split GST into CGST and SGST ensuring CGST + SGST == tax_amount exactly.

    On odd paisa (e.g., Rs 0.05), CGST receives the half-up paisa (Rs 0.03)
    and SGST receives the remainder (Rs 0.02).
    """
    exact_tax = quantize_money(tax_amount)
    cgst = (exact_tax / Decimal(2)).quantize(PAISA, rounding=ROUND_HALF_UP)
    sgst = quantize_money(exact_tax - cgst)
    return cgst, sgst


def allocate_pro_rata(
    total_amount: Decimal,
    weights: Sequence[tuple[str, Decimal]],
) -> dict[str, Decimal]:
    """Allocate total_amount across keyed weights using the Largest Remainder Method.

    Guarantees:
    - Each allocation is non-negative and never exceeds its weight when total <= sum(weights)
    - Sum of allocated values equals quantize_money(total_amount) to the exact Rs 0.01
    - Ties in fractional remainder are broken deterministically by key ascending.
    """
    target = quantize_money(total_amount)
    if target < ZERO:
        raise InvalidMoneyError("Cannot allocate a negative amount.")

    if not weights:
        return {}

    positive_weights = [(key, quantize_money(w)) for key, w in weights if w > ZERO]
    weight_sum = sum((w for _, w in positive_weights), ZERO)
    result = {key: ZERO for key, _ in weights}

    if target == ZERO or weight_sum == ZERO:
        return result

    effective_target = min(target, weight_sum)
    target_paisa = int((effective_target * HUNDRED).to_integral_exact())

    exact_shares: list[tuple[str, Decimal, int, Decimal]] = []
    allocated_paisa = 0
    for key, w in positive_weights:
        exact_paisa = (Decimal(target_paisa) * w) / weight_sum
        floored_paisa = int(exact_paisa.to_integral_value(rounding=ROUND_DOWN))
        remainder = exact_paisa - Decimal(floored_paisa)
        exact_shares.append((key, w, floored_paisa, remainder))
        allocated_paisa += floored_paisa

    leftover = target_paisa - allocated_paisa
    # Sort by largest fractional remainder first; break ties by key ascending.
    exact_shares_by_rem = sorted(exact_shares, key=lambda item: (-item[3], item[0]))

    paisa_map = {key: floored for key, _, floored, _ in exact_shares}
    idx = 0
    while leftover > 0:
        key, w, _, _ = exact_shares_by_rem[idx % len(exact_shares_by_rem)]
        cap_paisa = int((w * HUNDRED).to_integral_exact())
        if paisa_map[key] < cap_paisa:
            paisa_map[key] += 1
            leftover -= 1
        idx += 1

    for key, paisa in paisa_map.items():
        result[key] = quantize_money(Decimal(paisa) / HUNDRED)

    return result


def sum_money(values: Iterable[Decimal]) -> Decimal:
    """Sum an iterable of Decimal values returning an exact paisa-quantized total."""
    return quantize_money(sum(values, ZERO))


def format_inr(amount: Decimal) -> str:
    """Format a Decimal amount as INR currency string (e.g., 'Rs 12,345.67')."""
    exact = quantize_money(amount)
    sign = "-" if exact < ZERO else ""
    abs_val = abs(exact)
    whole, frac = f"{abs_val:.2f}".split(".")
    # Indian digit grouping: last 3 digits, then pairs of 2.
    if len(whole) > 3:
        last3 = whole[-3:]
        rest = whole[:-3]
        groups = []
        while len(rest) > 2:
            groups.append(rest[-2:])
            rest = rest[:-2]
        if rest:
            groups.append(rest)
        grouped = ",".join(reversed(groups)) + "," + last3
    else:
        grouped = whole
    return f"{sign}Rs {grouped}.{frac}"
