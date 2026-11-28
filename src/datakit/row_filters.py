"""Shared typed row predicates for browsing, analysis, and comparison."""

import json
import operator as operators
import re
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation

import polars as pl
import polars.selectors as cs

from .temporal_values import duration_nanoseconds, temporal_nanoseconds


def _search_value(value):
    if isinstance(value, pl.Series):
        return json.dumps(value.to_list(), ensure_ascii=False, default=str)
    return value.hex() if isinstance(value, bytes) else str(value)


def text_column(name, dtype):
    column = cs.by_name(name).as_expr()
    if dtype.base_type() == pl.Struct:
        return column.struct.json_encode()
    if dtype.is_nested() or dtype == pl.Binary:
        return column.map_elements(_search_value, return_dtype=pl.String)
    return column.cast(pl.String, strict=False)


def filter_expression(schema, name, operator, value=None):
    if name not in schema:
        raise ValueError("Select a valid filter column.")
    col = cs.by_name(name).as_expr()
    dtype = schema[name]
    if operator == "null":
        return col.is_null()
    if operator == "not_null":
        return col.is_not_null()
    if operator in {'empty', 'not_empty', 'whitespace'}:
        if dtype != pl.String:
            raise ValueError('Empty-string filters require a text field.')
        if operator == 'empty':
            return col.eq('')
        if operator == 'whitespace':
            return col.ne('') & col.str.strip_chars().eq('')
        return col.is_not_null() & col.ne('')
    if operator == "contains":
        return text_column(name, dtype).str.contains(str(value), literal=True)
    comparisons = {
        "eq": col.eq, "ne": col.ne, "gt": col.gt, "gte": col.ge, "lt": col.lt, "lte": col.le,
    }
    if operator not in comparisons or value is None:
        raise ValueError("Select a valid filter operator and value.")
    if isinstance(value, str) and dtype.base_type() == pl.Duration:
        threshold = duration_nanoseconds(value)
        left = col.cast(pl.Int128) * {'ns': 1, 'us': 1000, 'ms': 1_000_000}[dtype.time_unit]
        compare = {'eq': left.eq, 'ne': left.ne, 'gt': left.gt, 'gte': left.ge, 'lt': left.lt, 'lte': left.le}[operator]
        return compare(pl.lit(threshold, dtype=pl.Int128))
    if isinstance(value, str) and (dtype == pl.Time or dtype.base_type() == pl.Datetime):
        threshold = temporal_nanoseconds(value, dtype)
        factor = 1 if dtype == pl.Time else {'ns': 1, 'us': 1000, 'ms': 1_000_000}[dtype.time_unit]
        left = col.cast(pl.Int128) * factor
        compare = {'eq': left.eq, 'ne': left.ne, 'gt': left.gt, 'gte': left.ge, 'lt': left.lt, 'lte': left.le}[operator]
        return compare(pl.lit(threshold, dtype=pl.Int128))
    if dtype.is_integer() or dtype.is_decimal():
        text = str(value).strip()
        if not re.fullmatch(r'[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?', text):
            raise ValueError('Enter a finite number for the numeric filter.')
        try:
            threshold = Decimal(text)
        except InvalidOperation as error:
            raise ValueError('Enter a finite number for the numeric filter.') from error
        if not threshold.is_finite():
            raise ValueError('Enter a finite number for the numeric filter.')
        bits = {pl.Int8: 8, pl.Int16: 16, pl.Int32: 32, pl.Int64: 64, pl.Int128: 128,
                pl.UInt8: 8, pl.UInt16: 16, pl.UInt32: 32, pl.UInt64: 64}.get(dtype)
        if bits:
            minimum = -(2 ** (bits - 1)) if dtype.is_signed_integer() else 0
            maximum = 2 ** (bits - 1) - 1 if dtype.is_signed_integer() else 2 ** bits - 1
            if threshold == threshold.to_integral_value() and minimum <= threshold <= maximum:
                value = int(threshold)
            else:
                bits = None
        if not bits:
            compare = {'eq': operators.eq, 'ne': operators.ne, 'gt': operators.gt,
                       'gte': operators.ge, 'lt': operators.lt, 'lte': operators.le}[operator]
            # Avoid rounding a threshold to the field scale or overflowing a
            # widened Decimal. Only this precision-sensitive path needs Python.
            return col.map_batches(
                lambda series: series.map_elements(lambda item: compare(Decimal(item), threshold), return_dtype=pl.Boolean),
                return_dtype=pl.Boolean, is_elementwise=True,
            )
    if isinstance(value, str):
        if dtype == pl.Boolean:
            booleans = {"true": True, "false": False, "1": True, "0": False}
            if value.lower() not in booleans:
                raise ValueError("Use true, false, 1 or 0 for Boolean fields.")
            value = booleans[value.lower()]
        elif dtype.base_type() in {pl.Date, pl.Datetime, pl.Time}:
            parser = {pl.Date: date.fromisoformat, pl.Datetime: datetime.fromisoformat, pl.Time: time.fromisoformat}
            value = parser[dtype.base_type()](value)
    if dtype.is_nested() or dtype == pl.Binary:
        raise ValueError("Use Contains or a null filter for nested and binary fields.")
    return comparisons[operator](pl.lit(value).cast(dtype, strict=True))
