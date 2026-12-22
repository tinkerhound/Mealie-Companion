"""An amount as people write it: 1/4 and 1 1/3, not 0.25 and 1.333.

Only for reading. Mealie stores decimals and shows fractions itself, unless "fraction" is off for the
unit. What Companion sends to Mealie and to the AI never comes from here.
"""

from __future__ import annotations

from typing import Any, Mapping

DENOMINATORS = (2, 3, 4, 5, 6, 8, 10, 12, 16)
ROUNDING = 0.00051  # Mealie keeps 3 decimals: 1/3 is 0.333


def amount(quantity: Any, unit: Mapping[str, Any] | None = None) -> str:
    """No amount is "". A decimal that is no kitchen fraction (2.35) stays a decimal, never a guess."""
    if quantity in (None, 0):
        return ""
    if not isinstance(quantity, (int, float)):
        return str(quantity)
    if quantity > 0 and not (unit and unit.get("fraction") is False):
        whole = int(quantity)
        for d in DENOMINATORS:
            n = round((quantity - whole) * d)
            if 0 < n < d and abs(quantity - whole - n / d) < ROUNDING:
                return f"{whole} {n}/{d}" if whole else f"{n}/{d}"
    return f"{quantity:g}"
