"""Preserve nanosecond temporal values in presentation and comparisons."""

import re
from datetime import datetime, time, timezone

import polars as pl
import polars.selectors as cs


def duration_nanoseconds(value: str) -> int:
    match = re.fullmatch(r'([+-]?[0-9]{1,19})(ns|us|ms)', value.strip())
    if not match:
        raise ValueError('Enter an integer duration with an ns, us or ms suffix.')
    return int(match.group(1)) * {'ns': 1, 'us': 1000, 'ms': 1_000_000}[match.group(2)]


def temporal_nanoseconds(value: str, dtype: pl.DataType) -> int:
    """Parse an ISO time or datetime into an exact integer count of nanoseconds."""
    match = re.search(r'[.,]([0-9]+)', value)
    fraction = match.group(1) if match else ''
    if any(char != '0' for char in fraction[9:]):
        raise ValueError('The time value exceeds the precision of this field.')
    if dtype == pl.Time:
        parsed = time.fromisoformat(value)
        if parsed.utcoffset() is not None:
            raise ValueError('Use a time without a timezone for this field.')
        seconds = parsed.hour * 3600 + parsed.minute * 60 + parsed.second
        result = seconds * 1_000_000_000 + parsed.microsecond * 1000
    else:
        parsed = datetime.fromisoformat(value)
        offset = parsed.utcoffset()
        aware = offset is not None
        if aware != bool(dtype.time_zone):
            raise ValueError('Match the timezone of the datetime field.')
        if aware:
            if offset.total_seconds() % 60:
                raise ValueError('Use a timezone offset in whole minutes.')
            parsed = parsed.astimezone(timezone.utc)
        epoch = datetime(1970, 1, 1, tzinfo=timezone.utc if aware else None)
        delta = parsed - epoch
        result = (delta.days * 86400 + delta.seconds) * 1_000_000_000 + delta.microseconds * 1000
    return result + (int((fraction + '000000000')[:9]) % 1000 if fraction else 0)


def _present_expression(expression, dtype, *, nested, duration, all_durations):
    if dtype == pl.Time or (dtype.base_type() == pl.Datetime and dtype.time_unit == 'ns'):
        pattern = '%H:%M:%S%.9f' if dtype == pl.Time else (
            '%Y-%m-%dT%H:%M:%S%.9f%:z' if dtype.time_zone else '%Y-%m-%dT%H:%M:%S%.9f')
        return expression.dt.strftime(pattern)
    if duration and dtype.base_type() == pl.Duration and (all_durations or dtype.time_unit == 'ns'):
        return pl.concat_str(expression.cast(pl.Int64).cast(pl.String), pl.lit(dtype.time_unit))
    if nested and dtype.base_type() == pl.Struct:
        fields = []
        for field in dtype.fields:
            formatted = _present_expression(pl.field(field.name), field.dtype, nested=True, duration=duration, all_durations=all_durations)
            if formatted is not None:
                fields.append(formatted.alias(field.name))
        return expression.struct.with_fields(fields) if fields else None
    if nested and dtype.base_type() in {pl.List, pl.Array}:
        formatted = _present_expression(pl.element(), dtype.inner, nested=True, duration=duration, all_durations=all_durations)
        if formatted is not None:
            return expression.list.eval(formatted) if dtype.base_type() == pl.List else expression.arr.eval(formatted)
    return None


def present_temporals(frame: pl.DataFrame, *, nested: bool = False, duration: bool = False, all_durations: bool = False) -> pl.DataFrame:
    expressions = []
    for name, dtype in frame.schema.items():
        formatted = _present_expression(cs.by_name(name).as_expr(), dtype, nested=nested, duration=duration, all_durations=all_durations)
        if formatted is not None:
            expressions.append(formatted.alias(name))
    return frame.with_columns(expressions)
