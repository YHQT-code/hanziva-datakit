"""Exact decimal parsing and precision requirements shared by import and validation."""

from decimal import Decimal, InvalidOperation


def decimal_value_and_bounds(value):
    """Return normalized value and compatible scale interval for Decimal(38, scale)."""
    if value is None or not str(value).strip():
        return None, None
    try:
        decimal_value = Decimal(str(value).strip())
        if not decimal_value.is_finite():
            return None, None
        sign, digits, exponent = decimal_value.as_tuple()
        digits = list(digits)
        while len(digits) > 1 and digits[-1] == 0:
            digits.pop()
            exponent += 1
        nonzero = any(digits)
        integer_digits = max(0, len(digits) + exponent) if nonzero else 0
        required_scale = max(0, -exponent) if nonzero else 0
        normalized = Decimal((sign, tuple(digits), exponent)) if nonzero else Decimal(0)
        return normalized, (required_scale, 38 - integer_digits)
    except (InvalidOperation, ValueError, OverflowError):
        return None, None


def fits_decimal_38(value):
    """Whether a value is exactly representable by any 38-digit decimal scale."""
    _, bounds = decimal_value_and_bounds(value)
    return bounds is not None and 0 <= bounds[0] <= min(38, bounds[1])
