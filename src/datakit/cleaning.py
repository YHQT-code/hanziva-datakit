"""Apply a serializable cleaning step to a Polars data frame."""

import math
import re
from collections.abc import Mapping
from datetime import date, datetime, time
from typing import Any

import polars as pl
import polars.selectors as cs

from .decimal_values import decimal_value_and_bounds
from .duplicate_review import reviewed_removals
from .limits import MAX_PROCESSING_BYTES, ProcessingLimit
from .temporal_values import duration_nanoseconds, present_temporals, temporal_nanoseconds

_TYPES = {
    "text": pl.String, "string": pl.String,
    "int": pl.Int64, "int64": pl.Int64, "integer": pl.Int64,
    "number": pl.Float64, "float": pl.Float64, "float64": pl.Float64,
    "bool": pl.Boolean, "boolean": pl.Boolean,
    "date": pl.Date, "datetime": pl.Datetime,
}
_DATE_FORMATS = ("%Y-%m-%d", "%Y/%m/%d", "%Y%m%d")
_DATETIME_FORMATS = ("%Y-%m-%dT%H:%M:%S%.f", "%Y-%m-%d %H:%M:%S%.f", "%Y/%m/%d %H:%M:%S%.f")
_TRUE = ("true", "1", "yes", "y", "on")
_FALSE = ("false", "0", "no", "n", "off")
_MAX_JSON_INTEGER = 2**53 - 1


def _text(value: Any, name: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str) or (not allow_empty and not value.strip()):
        raise ValueError(f"Provide a text value for {name}.")
    return value


def _names(value: Any, field: str) -> list[str]:
    if not isinstance(value, (list, tuple)) or not value:
        raise ValueError(f"Choose at least one field for {field}.")
    names = [_text(name, field) for name in value]
    if len(set(names)) != len(names):
        raise ValueError(f"Fields for {field} must be distinct.")
    return names


def _check_columns(frame: pl.DataFrame, names: list[str]) -> list[str]:
    available = set(frame.columns)
    missing = [name for name in names if name not in available]
    if missing:
        raise ValueError(f"Unknown field(s): {', '.join(missing)}.")
    return names


def _selected(frame: pl.DataFrame, step: Mapping[str, Any], *, all_fields: bool = False) -> list[str]:
    if step.get("columns"):
        names = _names(step["columns"], "columns")
    elif step.get("column") is not None:
        names = [_text(step["column"], "column")]
    elif all_fields:
        names = frame.columns
    else:
        raise ValueError("Choose a field for this cleaning step.")
    return _check_columns(frame, names)


def _single(frame: pl.DataFrame, step: Mapping[str, Any]) -> str:
    return _check_columns(frame, [_text(step.get("column"), "column")])[0]


def _method(step: Mapping[str, Any], default: str, choices: tuple[str, ...]) -> str:
    method = step.get("method", default)
    if method not in choices:
        raise ValueError(f"Choose a method from {', '.join(choices)}.")
    return method


def _missing(column: str, dtype: pl.DataType) -> pl.Expr:
    expr = pl.col(column)
    if dtype in (pl.String, pl.Categorical, pl.Enum):
        return expr.is_null() | (expr.cast(pl.String).str.strip_chars() == "").fill_null(False)
    if dtype.is_float():
        return expr.is_null() | expr.is_nan().fill_null(False)
    return expr.is_null()


def _update(
    frame: pl.DataFrame, expressions: dict[str, pl.Expr], *, count_type_changes: bool = True,
    changed_examples: list[dict] | None = None,
) -> tuple[pl.DataFrame, int]:
    if not expressions:
        return frame, 0
    result = frame.with_columns(expr.alias(name) for name, expr in expressions.items())
    changed = pl.repeat(False, frame.height, eager=True)
    for name in expressions:
        old, new = frame.get_column(name), result.get_column(name)
        if old.dtype == new.dtype:
            changed = changed | old.ne_missing(new)
        elif count_type_changes:
            changed = changed | old.is_not_null() | new.is_not_null()
        else:
            changed = changed | old.cast(new.dtype).ne_missing(new)
    if changed_examples is not None and changed.any():
        positions = changed.arg_true().head(5).to_list()
        before_values = present_temporals(frame[positions], nested=True, duration=True, all_durations=True)
        after_values = present_temporals(result[positions], nested=True, duration=True, all_durations=True)
        for sample_index, position in enumerate(positions):
            changed_examples.append({
                "source_row": int(position) + 1,
                "before": before_values.row(sample_index, named=True),
                "after": after_values.row(sample_index, named=True),
            })
    return result, changed.sum()


def _literal(value: Any, dtype: pl.DataType) -> pl.Expr:
    if dtype.base_type() == pl.Duration and isinstance(value, str):
        factors = {'ns': 1, 'us': 1000, 'ms': 1_000_000}
        nanoseconds = duration_nanoseconds(value)
        factor = factors[dtype.time_unit]
        if nanoseconds % factor:
            raise ValueError('The duration exceeds the precision of this field.')
        count = nanoseconds // factor
        if not -(2 ** 63) <= count < 2 ** 63:
            raise ValueError('The duration is outside the supported range.')
        return pl.lit(count, dtype=pl.Int64).cast(dtype)
    if dtype.is_decimal() and value is not None:
        decimal_value, bounds = decimal_value_and_bounds(value)
        scale = dtype.scale or 0
        precision = dtype.precision or 38
        if bounds is None or bounds[0] > scale or bounds[1] < 38 - precision + scale:
            raise ValueError('The value cannot be represented exactly in this decimal field.')
        value = decimal_value
    if dtype == pl.Boolean and isinstance(value, str):
        value_text = value.strip().lower()
        if value_text not in (*_TRUE, *_FALSE):
            raise ValueError(f"{value!r} is not a recognized boolean value.")
        value = value_text in _TRUE
    if isinstance(value, str) and (dtype == pl.Time or dtype.base_type() == pl.Datetime):
        match = re.search(r'[.,]([0-9]+)', value)
        fraction = match.group(1) if match else ''
        digits = 9 if dtype == pl.Time or dtype.time_unit == 'ns' else (6 if dtype.time_unit == 'us' else 3)
        if any(char != '0' for char in fraction[digits:]):
            raise ValueError('The time value exceeds the precision of this field.')
        if dtype == pl.Time or dtype.time_unit == 'ns':
            ns = temporal_nanoseconds(value, dtype)
            if not -(2 ** 63) <= ns < 2 ** 63:
                raise ValueError('The time value is outside the supported range.')
            return pl.lit(ns, dtype=pl.Int64).cast(dtype)
    if isinstance(value, str) and dtype.base_type() in {pl.Date, pl.Datetime, pl.Time}:
        parsers = {pl.Date: date.fromisoformat, pl.Datetime: datetime.fromisoformat, pl.Time: time.fromisoformat}
        value = parsers[dtype.base_type()](value)
    if dtype.is_integer() and isinstance(value, float) and not value.is_integer():
        raise ValueError(f"{value!r} cannot be stored in an integer field.")
    expr = pl.lit(value)
    return expr if dtype == pl.Null else expr.cast(dtype)


def _safe_json_integer(value: Any) -> bool:
    return type(value) is int and abs(value) <= _MAX_JSON_INTEGER


def _edit_guard(name: str, value: Any, dtype: pl.DataType) -> pl.Expr:
    column = cs.by_name(name).as_expr()
    if value is None:
        return column.is_null()
    if dtype.is_integer():
        compatible = _safe_json_integer(value) or (
            isinstance(value, str) and re.fullmatch(r"0|-?[1-9][0-9]*", value)
        )
    elif dtype.is_decimal():
        compatible = isinstance(value, str) or _safe_json_integer(value)
    elif dtype.is_float():
        # Compare at Float64 precision so a threshold cannot round down to a
        # different stored Float32 value or a large integer to a different key.
        if type(value) in (int, float) and -math.inf < value < math.inf and float(value) == value:
            return column.cast(pl.Float64).eq(float(value))
        compatible = False
    elif dtype == pl.Boolean:
        compatible = type(value) is bool
    else:
        compatible = isinstance(value, str) and dtype.base_type() in {
            pl.String, pl.Categorical, pl.Enum, pl.Date, pl.Datetime, pl.Time, pl.Duration,
        }
    if not compatible:
        raise ValueError(f"Edit by key requires a value matching the type of {name!r} ({dtype}).")
    return column.eq(_literal(value, dtype))


def _matched_edit_row(frame: pl.DataFrame, step: Mapping[str, Any], column: str) -> int:
    match = step.get("match")
    if not isinstance(match, dict) or not match or "row" in step or any(value is None for value in match.values()):
        raise ValueError("Edit by key requires a nonempty match of fields to non-null values and no row index.")
    if "expected" not in step:
        raise ValueError("Edit by key requires the expected old value, including null when the cell is null.")
    names = _check_columns(frame, [_text(name, "match") for name in match])
    label = ", ".join(f"{name}={match[name]!r}" for name in names)
    guards = [_edit_guard(name, match[name], frame.schema[name]) for name in names]
    hits = frame.select(pl.all_horizontal(guards).fill_null(False)).to_series()
    count = hits.sum()
    if count != 1:
        raise ValueError(f"Edit by key needs exactly one record for {label}. Found {count}.")
    row = hits.arg_true().item()
    expected = _edit_guard(column, step["expected"], frame.schema[column])
    if frame.slice(row, 1).select(expected).item() is not True:
        raise ValueError(f"Edit by key found an unexpected old value in {column!r} for {label}.")
    return row


def _keyed_replacement(value: Any, dtype: pl.DataType) -> pl.Expr:
    if type(value) not in (str, int, float, bool, type(None)) or type(value) is float and not math.isfinite(value):
        raise ValueError("Edit by key requires a scalar new value.")
    if value is not None and dtype.is_decimal() and not (isinstance(value, str) or _safe_json_integer(value)):
        raise ValueError("Quote exact decimals in edits by key to preserve all digits.")
    if dtype.is_integer() and type(value) in (int, float) and abs(value) > _MAX_JSON_INTEGER:
        raise ValueError("Quote large integers in edits by key to preserve all digits.")
    return _literal(value, dtype)


def _date_value(expr: pl.Expr, dtype: pl.DataType, target: Any, pattern: str | None) -> pl.Expr:
    if dtype in (pl.Date, pl.Datetime):
        return expr.cast(target)
    values = expr.cast(pl.String, strict=False).str.strip_chars()
    if pattern is not None:
        return values.str.strptime(target, format=pattern, strict=False)
    dates = [values.str.to_date(format=fmt, strict=False) for fmt in _DATE_FORMATS]
    times = [values.str.to_datetime(format=fmt, strict=False) for fmt in _DATETIME_FORMATS]
    if target == pl.Date:
        return pl.coalesce(dates + [parsed.cast(pl.Date) for parsed in times])
    return pl.coalesce(times + [parsed.cast(pl.Datetime) for parsed in dates])


def _deduplicate(
    frame: pl.DataFrame, step: Mapping[str, Any], removed_examples: list[dict] | None = None, *, check_cancel=None,
) -> tuple[pl.DataFrame, int, dict]:
    names = (
        _check_columns(frame, _names(step["keys"], "keys"))
        if step.get("keys")
        else _selected(frame, step, all_fields=True)
    )
    method = _method(step, "first", ("first", "last", "none", "detect", "reviewed", "reviewed_occurrence"))
    if method in {"reviewed", "reviewed_occurrence"}:
        if not (step.get("keys") or step.get("columns")):
            raise ValueError("Choose duplicate review key fields explicitly.")
        removed, stats = reviewed_removals(frame, names, step.get("decisions"), check_cancel,
                                           require_occurrence=method == 'reviewed_occurrence')
        if removed_examples is not None and removed:
            positions = sorted(removed)[:5]
            values = present_temporals(frame[positions], nested=True, duration=True, all_durations=True)
            removed_examples.extend({"source_row": position + 1, "values": row}
                                    for position, row in zip(positions, values.iter_rows(named=True), strict=True))
        index_type = pl.get_index_type()
        excluded = pl.Series(removed, dtype=index_type)
        result = frame.filter(~pl.int_range(pl.len(), dtype=index_type).is_in(excluded.implode())) if removed else frame
        return result, len(removed), stats | {"removed": len(removed)}
    if not names:
        return frame, 0, {"duplicates": 0, "duplicate_rows": 0}
    if method == "detect":
        groups = frame.group_by(pl.struct(names).alias("key")).len().get_column("len")
        duplicates = frame.height - groups.len()
        duplicate_rows = groups.filter(groups > 1).sum()
        return frame, duplicates, {"duplicates": duplicates, "duplicate_rows": duplicate_rows}
    row_name = "__datakit_source_row__"
    while row_name in frame.columns:
        row_name += "_"
    indexed = frame.with_row_index(row_name)
    indexed_result = indexed.unique(subset=names, keep=method, maintain_order=True)
    result = indexed_result.drop(row_name)
    removed = frame.height - result.height
    if removed_examples is not None and removed:
        deleted = indexed.join(indexed_result.select(row_name), on=row_name, how="anti").head(5)
        removed_examples.extend({
            "source_row": int(row[row_name]) + 1,
            "values": {name: value for name, value in row.items() if name != row_name},
        } for row in deleted.iter_rows(named=True))
    return result, removed, {"removed": removed}


def _fill_missing(
    frame: pl.DataFrame, names: list[str], step: Mapping[str, Any], warnings: list[str],
    changed_examples: list[dict] | None = None,
) -> tuple[pl.DataFrame, int]:
    method = _method(step, "value", ("value", "mean", "median", "min", "max", "mode"))
    if method == "value" and "value" not in step:
        raise ValueError("Provide a value to fill missing cells.")
    schema = frame.schema
    missing_by_field = frame.select(_missing(name, schema[name]).alias(name) for name in names)
    expressions = {}
    for name in names:
        source = pl.col(name)
        dtype = schema[name]
        missing = missing_by_field.get_column(name)
        if not missing.any():
            continue
        if method == "value":
            fill_value = _literal(step["value"], dtype)
        else:
            if method in ("mean", "median") and not dtype.is_numeric() and dtype != pl.Null:
                raise ValueError(f"{method.title()} requires a numeric field: {name!r}.")
            valid = source.filter(~missing)
            if method in ("mean", "median"):
                valid = valid.cast(pl.Float64)
            stat = valid.mode().sort().first() if method == "mode" else getattr(valid, method)()
            value = frame.select(stat).item()
            if value is None:
                warnings.append(f"{name!r} has no non-missing values for {method}.")
                continue
            fill_value = pl.lit(value)
            if method not in ("mean", "median"):
                fill_value = _literal(value, dtype)
        expressions[name] = pl.when(missing).then(fill_value).otherwise(source)
    return _update(frame, expressions, count_type_changes=False, changed_examples=changed_examples)


def _cast(
    frame: pl.DataFrame, names: list[str], step: Mapping[str, Any], warnings: list[str],
    changed_examples: list[dict] | None = None,
    conversion_failures: list[dict] | None = None,
) -> tuple[pl.DataFrame, int]:
    target_name = _text(step.get("target", "date" if step["op"] == "date" else None), "target").lower()
    if target_name not in _TYPES:
        raise ValueError("Choose a target type: string, integer, float, date, datetime, or boolean.")
    target = _TYPES[target_name]
    pattern = step.get("pattern") or step.get("input_format") or step.get("format")
    output_format = step.get("output_format")
    if pattern is not None:
        pattern = _text(pattern, "input date format")
    if output_format is not None:
        output_format = _text(output_format, "output date format")
    if (step["op"] == "date" or output_format is not None) and target not in (pl.Date, pl.Datetime):
        raise ValueError("Choose date or datetime for date formatting.")

    expressions = {}
    schema = frame.schema
    for name in names:
        source = pl.col(name)
        dtype = schema[name]
        if target in (pl.Date, pl.Datetime):
            parsed = _date_value(source, dtype, target, pattern)
            if output_format:
                parsed = parsed.dt.strftime(output_format)
        elif target == pl.Boolean:
            if dtype.is_numeric() or dtype == pl.Boolean:
                parsed = pl.when(source == 1).then(True).when(source == 0).then(False).otherwise(None)
            else:
                normalized = source.cast(pl.String, strict=False).str.strip_chars().str.to_lowercase()
                parsed = pl.when(normalized.is_in(_TRUE)).then(True).when(normalized.is_in(_FALSE)).then(False)
        elif dtype in (pl.String, pl.Categorical, pl.Enum) and target.is_numeric():
            parsed = source.cast(pl.String).str.strip_chars().cast(target, strict=False)
        else:
            parsed = source.cast(target, strict=False)
        expressions[name] = parsed

    result, changed = _update(frame, expressions, changed_examples=changed_examples)
    missing = frame.select(_missing(name, schema[name]).alias(name) for name in names)
    for name in names:
        converted = result.get_column(name)
        invalid_mask = converted.is_null() & ~missing.get_column(name)
        invalid = invalid_mask.sum()
        if invalid > 0:
            warnings.append(f"{invalid} value(s) in {name!r} could not be converted and became null.")
            if conversion_failures is not None:
                row_name = "__datakit_source_row__"
                while row_name in frame.columns:
                    row_name += "_"
                failures = frame.with_row_index(row_name).filter(invalid_mask).head(5)
                conversion_failures.extend({
                    "field": name, "source_row": int(row[row_name]) + 1, "original_value": row[name],
                } for row in failures.iter_rows(named=True))
        if target.is_integer() and schema[name].is_float():
            source = frame.get_column(name)
            truncated = (converted.is_not_null() & (source != converted)).sum()
            if truncated > 0:
                warnings.append(f"{truncated} fractional value(s) in {name!r} were truncated to integers.")
    return result, changed


def _text_update(
    frame: pl.DataFrame, step: Mapping[str, Any], changed_examples: list[dict] | None = None
) -> tuple[pl.DataFrame, int]:
    op = step["op"]
    expressions = {}
    for name in _selected(frame, step):
        value = pl.col(name).cast(pl.String)
        if op == "trim":
            expr = value.str.strip_chars()
        elif op == "upper":
            expr = value.str.to_uppercase()
        elif op == "lower":
            expr = value.str.to_lowercase()
        elif op == "strip_special":
            pattern = step.get("pattern", r"[^\p{L}\p{M}\p{N}\s]+")
            expr = value.str.replace_all(_text(pattern, "pattern"), "")
        elif op == "replace":
            method = _method(step, "literal", ("literal", "regex"))
            pattern = _text(step.get("pattern"), "pattern", allow_empty=True)
            replacement = _text(step.get("replacement", ""), "replacement", allow_empty=True)
            expr = value.str.replace_all(pattern, replacement, literal=method == "literal")
        else:
            method = _method(step, "full", ("full", "email", "phone"))
            conceal = _text(step.get("value", "***"), "mask text", allow_empty=True)
            if method == "email":
                pattern = r"^([^@\s])[^@\s]*(@[^@\s]+\.[^@\s]+)$"
                expr = pl.when(value.str.contains(pattern)).then(value.str.replace(pattern, "${1}***${2}")).otherwise(pl.lit(conceal))
            elif method == "phone":
                digits = value.str.replace_all(r"[^0-9]", "")
                expr = pl.when(digits.str.len_chars() >= 7).then(pl.concat_str(pl.lit("***"), digits.str.tail(4))).otherwise(pl.lit(conceal))
            else:
                expr = pl.lit(conceal)
            expr = pl.when(value.is_not_null()).then(expr).otherwise(None)
        expressions[name] = expr
    return _update(frame, expressions, changed_examples=changed_examples)


def _field_operation(frame: pl.DataFrame, step: Mapping[str, Any]) -> pl.DataFrame:
    op = step["op"]
    if op == "drop":
        names = _selected(frame, step)
        if len(names) == frame.width:
            raise ValueError("Keep at least one field in the dataset.")
        return frame.drop(names)

    if op == "rename":
        column = _single(frame, step)
        target = _text(step.get("target"), "target")
        if column == target:
            return frame
        _check_unused(frame, [target])
        return frame.rename({column: target})

    delimiter = _text(step.get("delimiter", " "), "delimiter", allow_empty=True)
    if op == "merge_fields":
        names = _selected(frame, step)
        target = _text(step.get("target"), "target")
        _check_unused(frame, [target])
        return frame.with_columns(pl.concat_str(names, separator=delimiter, ignore_nulls=True).alias(target))

    column = _single(frame, step)
    if delimiter == "":
        raise ValueError("Choose a nonempty delimiter for splitting.")
    names = _names(step.get("targets") or step.get("columns"), "split fields")
    if len(names) < 2:
        raise ValueError("Choose at least two names for the split fields.")
    _check_unused(frame, names)
    split = pl.col(column).cast(pl.String).str.splitn(delimiter, len(names))
    parts = frame.select(split.struct.rename_fields(names).alias(column)).unnest(column)
    return frame.hstack(parts)


def _check_unused(frame: pl.DataFrame, names: list[str]) -> None:
    available = set(frame.columns)
    existing = [name for name in names if name in available]
    if existing:
        raise ValueError(f"Output field(s) already exist: {', '.join(existing)}.")


def _finite_number(value: Any, field: str) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{field} must be a finite number.") from exc
    if isinstance(value, bool) or not math.isfinite(result):
        raise ValueError(f"{field} must be a finite number.")
    return result


def _outliers(frame: pl.DataFrame, step: Mapping[str, Any], warnings: list[str]) -> tuple[int, dict]:
    name = _single(frame, step)
    if not frame.schema[name].is_numeric():
        raise ValueError(f"Choose a numeric field for outlier detection: {name!r}.")
    method = _method(step, "iqr", ("iqr", "zscore", "manual"))
    values = frame.get_column(name).cast(pl.Float64)
    finite = values.filter(values.is_finite().fill_null(False))
    if method == "manual":
        lower = _finite_number(step["min"], "Minimum") if step.get("min") is not None else None
        upper = _finite_number(step["max"], "Maximum") if step.get("max") is not None else None
        if lower is None and upper is None:
            raise ValueError("Set at least one manual bound.")
        if lower is not None and upper is not None and lower > upper:
            raise ValueError("Minimum must be less than or equal to maximum.")
    else:
        threshold = _finite_number(step.get("threshold", 1.5 if method == "iqr" else 3), "Threshold")
        if threshold <= 0:
            raise ValueError("Threshold must be greater than zero.")
        if finite.is_empty() or (method == "zscore" and finite.len() < 2):
            warnings.append(f"{name!r} has too few finite values to calculate the outlier bounds.")
            return 0, {"outliers": 0, "rows": [], "min": None, "max": None}
        if method == "iqr":
            first = finite.quantile(0.25, interpolation="linear")
            third = finite.quantile(0.75, interpolation="linear")
            span = (third - first) * threshold
            lower, upper = first - span, third + span
        else:
            mean = finite.mean()
            span = finite.std(ddof=0) * threshold
            lower, upper = mean - span, mean + span
        if not (math.isfinite(lower) and math.isfinite(upper)):
            warnings.append(f"{name!r} is outside the supported range for calculating outlier bounds.")
            return 0, {"outliers": 0, "rows": [], "min": None, "max": None}

    flagged = (values < lower if lower is not None else False) | (values > upper if upper is not None else False)
    flagged = (flagged & values.is_finite()).fill_null(False)
    count = flagged.sum()
    stats = {"outliers": count, "rows": flagged.arg_true().head(100).to_list(), "min": lower, "max": upper}
    return count, stats


MAX_COMBINE_ROWS = 2_000_000
MAX_COMBINE_CELLS = 50_000_000


def check_processing_inputs(frames):
    # A self-join can share an input frame. Count it only once.
    unique = {id(frame): frame for frame in frames if frame is not None}
    if sum(frame.estimated_size() for frame in unique.values()) > MAX_PROCESSING_BYTES:
        raise ProcessingLimit("Cleaning inputs exceed the processing size limit. Use smaller datasets.")


def _check_combination(operation, rows, width, estimated_bytes):
    if rows > MAX_COMBINE_ROWS or rows * width > MAX_COMBINE_CELLS:
        raise ProcessingLimit(
            f"{operation} would produce {rows:,} rows across {width:,} fields and exceed the processing limit. "
            "Reduce the inputs or deduplicate the join keys."
        )
    if estimated_bytes > MAX_PROCESSING_BYTES:
        raise ProcessingLimit(
            f"{operation} would produce {rows:,} rows across {width:,} fields and exceed the processing size estimate. "
            "Reduce the inputs or deduplicate the join keys."
        )


def _join_key_counts(frame, keys, shared_keys, label):
    projected = frame.select(pl.col(name).alias(alias) for name, alias in zip(keys, shared_keys, strict=True))
    counts = projected.drop_nulls().group_by(shared_keys).agg(pl.len().cast(pl.UInt64).alias(label))
    duplicates = counts.get_column(label).filter(counts.get_column(label) > 1)
    return counts, {"duplicate_key_groups": duplicates.len(), "duplicate_rows": int(duplicates.sum() or 0)}


def _combine(frame: pl.DataFrame, step: Mapping[str, Any], other: pl.DataFrame | None,
             check_cancel=None) -> tuple[pl.DataFrame, int, dict]:
    if other is None:
        raise ValueError("Choose a second dataset for this cleaning step.")
    left_size, right_size = frame.estimated_size(), other.estimated_size()
    if step["op"] == "append":
        plan = pl.concat([frame.lazy(), other.lazy()], how="diagonal_relaxed")
        width = len(plan.collect_schema())
        rows = frame.height + other.height
        # New columns are null-filled. Allow space even when they have no values.
        padded = (frame.height * (width - frame.width) + other.height * (width - other.width)) * 16
        _check_combination("Append", rows, width, left_size + right_size + padded)
        if check_cancel is not None:
            check_cancel()
        result = plan.collect()
        return result, other.height, {
            "operation": "append", "left_rows": frame.height, "appended_rows": other.height,
            "output_rows": result.height,
        }

    how = step.get("how", "left")
    if how == "outer":
        how = "full"
    if how not in ("inner", "left", "right", "full", "semi", "anti", "cross"):
        raise ValueError("Choose a join type: inner, left, right, full, semi, anti, or cross.")
    if how == "cross":
        keys, right_keys = [], []
        left_duplicates = right_duplicates = {"duplicate_key_groups": 0, "duplicate_rows": 0}
        plan = frame.lazy().join(other.lazy(), how=how, maintain_order="left")
        rows = frame.height * other.height
        estimated_bytes = left_size * other.height + right_size * frame.height
    else:
        keys = _check_columns(frame, _names(step.get("keys"), "join keys"))
        right_keys = _check_columns(other, _names(step.get("right_keys") or keys, "right join keys"))
        if len(keys) != len(right_keys):
            raise ValueError("Choose the same number of keys for both datasets.")
        mismatched = [
            f"{left!r} ({frame.schema[left]}) ↔ {right!r} ({other.schema[right]})"
            for left, right in zip(keys, right_keys, strict=True) if frame.schema[left] != other.schema[right]
        ]
        if mismatched:
            raise ValueError("Join key types differ: " + "; ".join(mismatched) + ". Cast both sides to the same type before joining.")
        plan = frame.lazy().join(other.lazy(), left_on=keys, right_on=right_keys,
                                 how=how, coalesce=True, maintain_order="left_right")

        shared_keys = [f"key_{index}" for index in range(len(keys))]
        left_counts, left_duplicates = _join_key_counts(frame, keys, shared_keys, "left_count")
        if check_cancel is not None:
            check_cancel()
        right_counts, right_duplicates = _join_key_counts(other, right_keys, shared_keys, "right_count")
        if check_cancel is not None:
            check_cancel()
        pair_counts = left_counts.join(right_counts, on=shared_keys, how="inner")
        pairs, left_matched, right_matched, left_max, right_max = pair_counts.select(
            (pl.col("left_count") * pl.col("right_count")).sum().alias("pairs"),
            pl.col("left_count").sum().alias("left_matched"),
            pl.col("right_count").sum().alias("right_matched"),
            pl.col("left_count").max().alias("left_max"),
            pl.col("right_count").max().alias("right_max"),
        ).row(0)
        left_unmatched = frame.height - left_matched
        right_unmatched = other.height - right_matched
        rows = {
            "inner": pairs, "left": pairs + left_unmatched, "right": pairs + right_unmatched,
            "full": pairs + left_unmatched + right_unmatched, "semi": left_matched, "anti": left_unmatched,
        }[how]
        # Maximum fan-out bounds repeated payloads, including nested and binary data.
        estimated_bytes = (left_size if how in ("semi", "anti")
                           else left_size * (right_max or 1) + right_size * (left_max or 1))
        if how in ("left", "full"):
            estimated_bytes += left_unmatched * (other.width - len(right_keys)) * 16
        if how in ("right", "full"):
            estimated_bytes += right_unmatched * (frame.width - len(keys)) * 16
        del left_counts, right_counts, pair_counts
    width = len(plan.collect_schema())
    _check_combination("Join", rows, width, estimated_bytes if rows else 0)
    if check_cancel is not None:
        check_cancel()
    result = plan.collect()
    _check_combination("Join", result.height, result.width, result.estimated_size())
    affected = max(frame.height, result.height) if result.columns != frame.columns else abs(result.height - frame.height)
    ratio = result.height / frame.height if frame.height else (1.0 if result.height == 0 else None)
    analysis = {
        "operation": "join", "type": how, "left_keys": keys, "right_keys": right_keys,
        "left_rows": frame.height, "right_rows": other.height, "output_rows": result.height,
        "left_duplicate_keys": left_duplicates, "right_duplicate_keys": right_duplicates,
        "amplifies_rows": result.height > frame.height, "amplification_factor": ratio,
    }
    return result, affected, analysis


def transform(
    frame: pl.DataFrame, step: Mapping[str, Any], other: pl.DataFrame | None = None, *, check_cancel=None,
) -> tuple[pl.DataFrame, dict]:
    """Return the transformed frame and a report without replacing the input frame."""
    if check_cancel is not None:
        check_cancel()
    check_processing_inputs([frame, other])
    op = _text(step.get("op"), "operation")
    warnings: list[str] = []
    stats: dict = {}
    changed_examples: list[dict] = []
    removed_examples: list[dict] = []
    conversion_failures: list[dict] = []
    result = frame
    try:
        if op == "deduplicate":
            result, affected, stats = _deduplicate(frame, step, removed_examples, check_cancel=check_cancel)
        elif op == "drop_missing":
            names = _selected(frame, step, all_fields=True)
            method = _method(step, "any", ("any", "all"))
            if names:
                masks = [_missing(name, frame.schema[name]) for name in names]
                missing = pl.any_horizontal(masks) if method == "any" else pl.all_horizontal(masks)
                result = frame.filter(~missing)
                if frame.height > result.height:
                    row_name = "__datakit_source_row__"
                    while row_name in frame.columns:
                        row_name += "_"
                    dropped = frame.with_row_index(row_name).filter(missing).head(5)
                    removed_examples.extend({
                        "source_row": int(row[row_name]) + 1,
                        "values": {name: value for name, value in row.items() if name != row_name},
                    } for row in dropped.iter_rows(named=True))
            affected = frame.height - result.height
        elif op == "fill_missing":
            result, affected = _fill_missing(frame, _selected(frame, step), step, warnings, changed_examples)
        elif op in ("cast", "date"):
            result, affected = _cast(frame, _selected(frame, step), step, warnings, changed_examples, conversion_failures)
        elif op in ("trim", "upper", "lower", "strip_special", "replace", "mask"):
            result, affected = _text_update(frame, step, changed_examples)
        elif op in ("rename", "drop", "merge_fields", "split"):
            result = _field_operation(frame, step)
            affected = frame.height if result.columns != frame.columns else 0
            if affected:
                changed_examples.extend({
                    "source_row": position + 1,
                    "before": frame.row(position, named=True),
                    "after": result.row(position, named=True),
                } for position in range(min(frame.height, 5)))
        elif op == "outliers":
            affected, stats = _outliers(frame, step, warnings)
        elif op in ("append", "join"):
            result, affected, combine_stats = _combine(frame, step, other, check_cancel)
            stats["combine"] = combine_stats
            if op == "join" and step.get("how", "left") not in {"semi", "anti"} and combine_stats["right_duplicate_keys"]["duplicate_key_groups"]:
                warnings.append("The right-side join key contains duplicate values; matching rows may multiply.")
            if op == "join" and combine_stats["amplifies_rows"]:
                warnings.append(f"The join produces {result.height} rows from {frame.height}; review the row increase before applying.")
        elif op in ("edit", "edit_by_key"):
            name = _single(frame, step)
            by_key = op == "edit_by_key"
            row = _matched_edit_row(frame, step, name) if by_key else step.get("row")
            if isinstance(row, bool) or not isinstance(row, int) or not 0 <= row < frame.height:
                raise ValueError("The row index is outside the dataset.")
            if "value" not in step:
                raise ValueError("Provide the new cell value.")
            value = step["value"]
            dtype = frame.schema[name]
            replacement = _keyed_replacement(value, dtype) if by_key else _literal(value, dtype)
            column = cs.by_name(name).as_expr()
            expr = pl.when(pl.int_range(pl.len()) == row).then(replacement).otherwise(column)
            result, affected = _update(frame, {name: expr}, changed_examples=changed_examples)
            if by_key:
                before = present_temporals(frame.slice(row, 1).select(column), nested=True, duration=True, all_durations=True)
                after = present_temporals(result.slice(row, 1).select(column), nested=True, duration=True, all_durations=True)
                stats["edit_by_key"] = {
                    "match": step["match"], "column": name, "record": row + 1,
                    "before": before.item(), "after": after.item(),
                }
        else:
            raise ValueError(f"Unsupported cleaning operation: {op!r}.")
    except (pl.exceptions.PolarsError, TypeError, OverflowError) as exc:
        raise ValueError(f"Cannot apply {op}: {exc}") from exc

    if check_cancel is not None:
        check_cancel()
    if result.estimated_size() > MAX_PROCESSING_BYTES:
        raise ProcessingLimit("Cleaning output exceeds the processing size limit. Use smaller inputs or fewer fields.")
    report = {"affected": affected, "before": frame.height, "after": result.height, "warnings": warnings}
    if stats:
        report["stats"] = stats
    if changed_examples:
        report["changed_examples"] = changed_examples
    if removed_examples:
        report["removed_examples"] = removed_examples
    if conversion_failures:
        report["conversion_failures"] = conversion_failures
    return result, report
