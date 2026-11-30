"""Dataset profiling, quality scoring, grouped analysis, and key-based comparison."""

from __future__ import annotations

import math
import re
from collections.abc import Iterator
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, localcontext
from threading import Lock
from typing import Any

import polars as pl
import polars.selectors as cs

from .decimal_values import fits_decimal_38
from .limits import MAX_PROCESSING_BYTES, ProcessingLimit
from .row_filters import filter_expression
from .temporal_values import present_temporals

DIMENSIONS = ("completeness", "uniqueness", "type_validity", "format_consistency", "business_rules")
MAX_ANALYSIS_GROUPS = 1_000_000
MAX_PIVOT_CELLS = 2_000_000
_AGGREGATES = {
    "count", "sum", "mean", "median", "min", "max", "std",
    "first", "last", "n_unique",
}
_DECIMAL_TEXT = re.compile(r'[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?\Z')


def _finite(series: pl.Series) -> pl.Series:
    if series.dtype.is_float():
        return series.filter(series.is_finite())
    return series.drop_nulls()


def _numeric_metrics(series: pl.Series) -> dict[str, Any]:
    series = _finite(series)
    if series.is_empty():
        return {"finite_count": 0, **dict.fromkeys(("min", "max", "mean", "median", "std", "p25", "p75"))}
    return {
        "finite_count": len(series),
        "min": series.min(),
        "max": series.max(),
        "mean": series.mean(),
        "median": series.median(),
        "std": series.std(),
        "p25": series.quantile(0.25, interpolation="linear"),
        "p75": series.quantile(0.75, interpolation="linear"),
    }


def profile(frame: pl.DataFrame) -> dict[str, Any]:
    """Describe columns. Unique counts exclude nulls and retain distinct NaN."""
    fields: list[dict[str, Any]] = []
    for name, series in zip(frame.columns, frame.iter_columns(), strict=True):
        # Polars' Series adapters can interpret names such as '*' or '^x$' as selectors.
        series = series.rename("__datakit_profile_value")
        dtype = series.dtype
        field: dict[str, Any] = {
            "name": name,
            "dtype": str(dtype),
            "nulls": series.null_count(),
            "unique": series.drop_nulls().n_unique(),
        }
        if dtype == pl.String:
            field['empty_strings'] = int(series.eq('').sum() or 0)
            field['whitespace_only'] = int((series.ne('') & series.str.strip_chars().eq('')).sum() or 0)
        if dtype.is_numeric():
            field.update(_numeric_metrics(series))
        elif dtype == pl.Time or (dtype.base_type() in {pl.Datetime, pl.Duration} and dtype.time_unit == 'ns'):
            column = pl.col(series.name)
            bounds = series.to_frame().select(column.min().alias('min'), column.max().alias('max'))
            field.update(present_temporals(bounds, duration=True).row(0, named=True))
        elif dtype in {pl.String, pl.Boolean, pl.Date, pl.Time} or dtype.base_type() in {pl.Datetime, pl.Duration}:
            field.update(min=series.min(), max=series.max())
        fields.append(field)
    return {"rows": frame.height, "columns": frame.width, "fields": fields}


def _blank(series: pl.Series) -> pl.Series:
    missing = series.is_null()
    if series.dtype == pl.String:
        missing = missing | series.str.strip_chars().eq("").fill_null(False)
    return missing


def _number(value: Any, label: str) -> float:
    if type(value) not in {int, float}:
        raise ValueError(f"{label} must be a finite number")
    try:
        if math.isfinite(value):
            return value
    except OverflowError:
        pass
    raise ValueError(f"{label} must be a finite number")


def _range_bound(value: Any, label: str) -> Decimal:
    if isinstance(value, str):
        text = value.strip()
        if not _DECIMAL_TEXT.fullmatch(text):
            raise ValueError(f"{label} must be a finite number")
        try:
            result = Decimal(text)
        except InvalidOperation as exc:
            raise ValueError(f"{label} must be a finite number") from exc
        if not result.is_finite():
            raise ValueError(f"{label} must be a finite number")
        return result
    return Decimal(str(_number(value, label)))


def _invalid_dtype(series: pl.Series, expected: Any) -> pl.Series:
    if not isinstance(expected, str):
        raise ValueError("A dtype rule requires a data type")
    name = expected.lower().strip().replace("_", "")
    dtype_aliases = {
        "string": pl.String, "str": pl.String, "text": pl.String, "utf8": pl.String,
        "integer": pl.Int64, "int": pl.Int64, "int8": pl.Int8, "int16": pl.Int16,
        "int32": pl.Int32, "int64": pl.Int64, "int128": pl.Int128,
        "uint8": pl.UInt8, "uint16": pl.UInt16, "uint32": pl.UInt32, "uint64": pl.UInt64,
        "float": pl.Float64, "number": pl.Float64, "float64": pl.Float64,
        "float32": pl.Float32, "double": pl.Float64,
        "boolean": pl.Boolean, "bool": pl.Boolean,
        "date": pl.Date, "datetime": pl.Datetime, "timestamp": pl.Datetime,
        "time": pl.Time, "binary": pl.Binary, "list": pl.List, "struct": pl.Struct,
        "decimal": pl.Decimal,
    }
    if name not in dtype_aliases:
        raise ValueError(f"Unsupported validation data type: {expected}")
    expected_type = dtype_aliases[name]
    observed = series.is_not_null()
    if name in {"number", "float"} and series.dtype.is_numeric():
        if series.dtype.is_float():
            return observed & ~series.is_finite().fill_null(False)
        return observed & False
    if series.dtype.base_type() == expected_type:
        return observed & ~series.is_finite().fill_null(False) if series.dtype.is_float() else observed & False
    if expected_type in {pl.String, pl.Binary, pl.List, pl.Struct}:
        return observed
    if expected_type == pl.Boolean:
        if series.dtype == pl.String:
            allowed = series.str.strip_chars().str.to_lowercase().is_in(["true", "false", "0", "1"])
        elif series.dtype.is_numeric():
            allowed = series.is_in([0, 1])
        else:
            return observed
        return observed & ~allowed.fill_null(False)
    if expected_type in {pl.Date, pl.Datetime, pl.Time}:
        if series.dtype != pl.String:
            return observed
        parse = {pl.Date: "%Y-%m-%d", pl.Datetime: "%Y-%m-%d %H:%M:%S%.f", pl.Time: "%H:%M:%S%.f"}
        source = series.str.strip_chars()
        if expected_type == pl.Datetime:
            source = source.str.replace("T", " ")
            parsed = source.str.strptime(pl.Datetime, parse[pl.Datetime], strict=False)
            iso = source.str.strptime(pl.Datetime, "%Y-%m-%d %H:%M:%S%.f%#z", strict=False)
            return observed & parsed.is_null() & iso.is_null()
        return observed & source.str.strptime(expected_type, parse[expected_type], strict=False).is_null()
    if series.dtype == pl.String:
        series = series.str.strip_chars()
    elif not series.dtype.is_numeric():
        return observed
    if expected_type == pl.Decimal:
        invalid = series.map_elements(lambda value: not fits_decimal_38(value), return_dtype=pl.Boolean).fill_null(False)
        return observed & invalid
    converted = series.cast(expected_type, strict=False)
    invalid = observed & converted.is_null()
    if expected_type.is_integer() and (series.dtype.is_float() or series.dtype.is_decimal()):
        invalid = invalid | (series != converted.cast(series.dtype, strict=False)).fill_null(False)
    if expected_type.is_float():
        invalid = invalid | (observed & ~converted.is_finite().fill_null(False))
    return invalid


def _rule_mask(series: pl.Series, rule: dict[str, Any], kind: str) -> tuple[pl.Series, int]:
    present = ~_blank(series)
    if kind == "required":
        return ~present, series.len()
    if kind == "unique":
        return present & series.is_duplicated(), int(present.sum() or 0)
    if kind == "range":
        lower, upper = rule.get("min"), rule.get("max")
        if lower is None and upper is None:
            raise ValueError("A range rule requires a minimum or maximum")
        exact_threshold = isinstance(lower, str) or isinstance(upper, str)
        minimum = _range_bound(lower, "Range minimum") if lower is not None else None
        maximum = _range_bound(upper, "Range maximum") if upper is not None else None
        if minimum is not None and maximum is not None and minimum > maximum:
            raise ValueError("The range minimum cannot exceed the maximum")
        if series.dtype == pl.String or series.dtype.is_decimal() or (exact_threshold and series.dtype.is_numeric()):
            # Float64 conversion would silently round long integers and decimals,
            # making out-of-range values appear to pass the rule.
            def outside(value):
                if value is None:
                    return False
                text = str(value).strip()
                if not _DECIMAL_TEXT.fullmatch(text):
                    return True
                try:
                    number = Decimal(text)
                    return not number.is_finite() or (minimum is not None and number < minimum) or (maximum is not None and number > maximum)
                except (InvalidOperation, ValueError):
                    return True

            invalid = series.map_elements(outside, return_dtype=pl.Boolean).fill_null(False)
            return present & invalid, int(present.sum() or 0)
        if series.dtype.is_numeric():
            numeric = series
        else:
            return present, int(present.sum() or 0)
        invalid = numeric.is_null()
        if numeric.dtype.is_float():
            invalid = invalid | ~numeric.is_finite().fill_null(False)
        if lower is not None:
            invalid = invalid | numeric.lt(lower).fill_null(False)
        if upper is not None:
            invalid = invalid | numeric.gt(upper).fill_null(False)
        return present & invalid, int(present.sum() or 0)
    if kind == "regex":
        pattern = rule.get("pattern")
        if not isinstance(pattern, str):
            raise ValueError("A regex rule requires a pattern")
        try:
            if series.dtype == pl.Null:
                pl.Series([""]).str.contains(pattern)
                return present, 0
            values = series.cast(pl.String, strict=False)
            return present & ~values.str.contains(pattern).fill_null(False), int(present.sum() or 0)
        except pl.exceptions.PolarsError as exc:
            raise ValueError(f"Invalid regex rule for {series.name}: {exc}") from exc
    if kind == "dtype":
        return present & _invalid_dtype(series, rule.get("dtype")), int(present.sum() or 0)
    raise ValueError(f"Unsupported validation rule: {kind}")


def validate(
    frame: pl.DataFrame,
    rules: list[dict[str, Any]] | None = None,
    weights: dict[str, float] | None = None,
    *, include_field_profiles: bool = True, include_rule_indices: bool = False,
) -> dict[str, Any]:
    """Score the weighted mean of applicable dimensions. Outliers are advisory.

    Each dimension pools its applicable observations. All explicitly configured
    rules also contribute to the business rules dimension.
    """
    selected = dict.fromkeys(DIMENSIONS, 1.0)
    if weights is not None:
        if not isinstance(weights, dict) or set(weights) - set(DIMENSIONS):
            raise ValueError(f"Weights must be keyed by {', '.join(DIMENSIONS)}")
        for name, weight in weights.items():
            selected[name] = _number(weight, f"Weight for {name}")
            if selected[name] < 0:
                raise ValueError(f"Weight for {name} cannot be negative")
    issues: list[dict[str, Any]] = []
    checks: dict[str, list[int]] = {name: [0, 0] for name in DIMENSIONS}
    if rules is not None and not isinstance(rules, list):
        raise ValueError("Validation rules must be a list")
    specified_types = {
        rule["column"] for rule in rules or []
        if isinstance(rule, dict) and rule.get("type") == "dtype" and isinstance(rule.get("column"), str)
    }

    def assess(dimension: str, failures: int, samples: int) -> None:
        checks[dimension][0] += failures
        checks[dimension][1] += samples

    def issue(column: str | None, kind: str, count: int, message: str, severity: str = "warning", rule_index=None) -> None:
        if count:
            issues.append({"id": len(issues), "column": column, "type": kind, "count": count,
                           "message": message, "severity": severity})
            if include_rule_indices and rule_index is not None:
                issues[-1]['rule_index'] = rule_index

    for series in frame.iter_columns():
        name = series.name
        missing = int(_builtin_issue_mask(series, 'missing').sum() or 0)
        assess("completeness", missing, frame.height)
        issue(name, "missing", missing, "Null or blank values")
        if series.dtype == pl.String:
            whitespace = int(_builtin_issue_mask(series, 'whitespace').sum() or 0)
            assess("format_consistency", whitespace, frame.height - missing)
            issue(name, "whitespace", whitespace, "Leading or trailing whitespace")
        nonfinite = 0
        if series.dtype.is_float():
            nonfinite = int(_builtin_issue_mask(series, 'nonfinite').sum() or 0)
            issue(name, "nonfinite", nonfinite, "NaN or infinite values")
        if name not in specified_types:
            assess("type_validity", nonfinite, frame.height - missing)
        if series.dtype.is_numeric():
            outlier_mask = _builtin_issue_mask(series, 'outlier')
            if outlier_mask is not None:
                outliers = int(outlier_mask.sum() or 0)
                issue(name, "outlier", outliers, "Outside 1.5 times the interquartile range", "info")

    if frame.height:
        duplicates = int(_later_duplicate_mask(frame).sum() or 0)
        assess("uniqueness", duplicates, frame.height)
        issue(None, "duplicate", duplicates, "Duplicate rows beyond the first occurrence")

    for rule_index, rule in enumerate(rules or []):
        if not isinstance(rule, dict):
            raise ValueError("Each validation rule must be an object")
        raw_column = rule.get("column")
        if not isinstance(raw_column, str) or raw_column not in frame.columns:
            raise ValueError(f"Unknown rule column: {raw_column}")
        raw_kind = rule.get("type")
        if not isinstance(raw_kind, str):
            raise ValueError(f"A validation rule for {raw_column} requires a type")
        mask, samples = _rule_mask(frame[raw_column], rule, raw_kind)
        count = int(mask.sum() or 0)
        dimension = {
            "required": "completeness", "unique": "uniqueness",
            "regex": "format_consistency", "dtype": "type_validity", "range": "business_rules",
        }[raw_kind]
        assess(dimension, count, samples)
        if dimension != "business_rules":
            assess("business_rules", count, samples)
        issue(raw_column, raw_kind, count, f"Values failing the {raw_kind} rule", "error", rule_index)

    dimensions = {
        name: round(100.0 * (samples - failures) / samples, 2) if samples else None
        for name, (failures, samples) in checks.items()
    }
    scale = max((selected[name] for name, value in dimensions.items() if value is not None), default=0.0)
    used = [(value, selected[name] / scale) for name, value in dimensions.items() if value is not None and scale]
    denominator = sum(weight for _, weight in used)
    score = round(sum(value * weight for value, weight in used) / denominator, 2) if denominator else None
    if frame.height == 0:
        status = "no_data"
    elif not any(samples for _, samples in checks.values()):
        status = "no_checks"
    elif score is None:
        status = "unscored"
    else:
        status = "scored"
    return {
        "status": status,
        "score": score,
        "dimensions": dimensions,
        "coverage": {
            "rows": frame.height,
            "fields": [{"name": name, "dtype": str(dtype)} for name, dtype in frame.schema.items()],
            "rules": list(rules or []),
            "weights": selected,
            "scored_dimensions": [name for name, value in dimensions.items() if value is not None and selected[name] > 0],
        },
        "checks": {
            name: {"failures": failures, "samples": samples, "passed": samples - failures}
            for name, (failures, samples) in checks.items()
        },
        "issues": issues,
        "fields": profile(frame)["fields"] if include_field_profiles else [],
    }


def _later_duplicate_mask(frame: pl.DataFrame) -> pl.Series:
    # Use Polars' native row equality, matching `frame.unique()` without
    # truncating nanoseconds while converting rows to Python objects.
    return frame.select((~pl.struct(pl.all()).is_first_distinct()).alias('duplicate')).to_series()


def _builtin_issue_mask(series, kind):
    if kind == 'missing':
        return _blank(series)
    if kind == 'whitespace' and series.dtype == pl.String:
        stripped = series.str.strip_chars()
        return (series.ne(stripped) & stripped.ne('')).fill_null(False)
    if kind == 'nonfinite' and series.dtype.is_float():
        return series.is_not_null() & ~series.is_finite().fill_null(False)
    if kind == 'outlier' and series.dtype.is_numeric():
        finite = _finite(series)
        if finite.len() < 4:
            return None
        numeric = series.cast(pl.Float64) if series.dtype.is_decimal() else series
        if series.dtype.is_decimal():
            finite = finite.cast(pl.Float64)
        p25 = finite.quantile(0.25, interpolation='linear')
        p75 = finite.quantile(0.75, interpolation='linear')
        fence = 1.5 * (p75 - p25)
        valid = numeric.is_finite() if numeric.dtype.is_float() else numeric.is_not_null()
        return (((numeric < p25 - fence) | (numeric > p75 + fence)) & valid).fill_null(False)
    return None


def _quality_issue_context(frame, rules, issue_id, resolved_issue=None):
    if type(issue_id) is not int or issue_id < 0:
        raise ValueError("Select a quality issue")
    if resolved_issue is None:
        report = validate(frame, rules, include_field_profiles=False, include_rule_indices=True)
        if issue_id >= len(report['issues']):
            raise ValueError('This quality issue is no longer available; scan the dataset again')
        resolved_issue = report['issues'][issue_id]
    issue = resolved_issue.copy()
    kind, column = issue['type'], issue['column']
    rule_index = issue.pop('rule_index', None)
    if rule_index is not None:
        mask, _ = _rule_mask(frame[column], rules[rule_index], kind)
    elif kind == 'duplicate':
        mask = _later_duplicate_mask(frame)
    else:
        mask = _builtin_issue_mask(frame[column], kind)
    if mask is None or int(mask.sum() or 0) != issue['count']:
        raise ValueError("The quality report changed; scan the dataset again")
    row_index = "__datakit_evidence_row"
    while row_index in frame.columns:
        row_index += "_"
    return issue, mask.fill_null(False), row_index


def iter_quality_issue_rows(frame: pl.DataFrame, rules: list[dict[str, Any]] | None, issue_id: int,
                            *, check_cancel=None, resolved_issue=None) -> Iterator[dict[str, Any]]:
    """Yield every offending source row, preserving its one-based source position."""
    issue, mask, row_index = _quality_issue_context(frame, rules, issue_id, resolved_issue)
    for offset in range(0, frame.height, 1024):
        if check_cancel is not None:
            check_cancel()
        batch = frame.slice(offset, 1024).with_row_index(row_index, offset=offset).filter(mask.slice(offset, 1024))
        for values in present_temporals(batch, nested=True, duration=True, all_durations=True).iter_rows(named=True):
            position = values.pop(row_index)
            yield {"issue": issue, "row_number": position + 1, "values": values}


def quality_issue_rows(
    frame: pl.DataFrame, rules: list[dict[str, Any]] | None, issue_id: int, offset: int = 0, limit: int = 100,
    *, resolved_issue=None,
) -> dict[str, Any]:
    """Return one page of source rows for a quality issue from a validation report."""
    if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 500:
        raise ValueError("Request up to 500 evidence rows and a nonnegative offset")
    issue, mask, _ = _quality_issue_context(frame, rules, issue_id, resolved_issue)
    positions = mask.arg_true().slice(offset, limit).to_list()
    page = frame[positions] if positions else frame.head(0)
    rows = present_temporals(page, nested=True, duration=True, all_durations=True)
    return {
        "issue": issue,
        "columns": [_available("row_number", frame.columns), *frame.columns],
        "rows": [[index + 1, *values] for index, values in zip(positions, rows.iter_rows(), strict=True)],
        "offset": offset,
        "limit": limit,
        "total": issue['count'],
    }


def _field(schema: pl.Schema, options: dict[str, Any], name: str) -> str:
    value = options.get(name)
    if not isinstance(value, str) or value not in schema:
        raise ValueError(f"Select an existing {name} field")
    return value


def _available(name: str, taken: list[str]) -> str:
    label = name
    suffix = 2
    while label in taken:
        label = f"{name}_{suffix}"
        suffix += 1
    return label


def _aggregation(
    schema: pl.Schema, kind: str, value: str | None, group_fields: list[str]
) -> tuple[str, pl.Expr]:
    if not isinstance(kind, str):
        raise ValueError("The aggregation must be named")
    kind = {"average": "mean", "avg": "mean", "distinct": "n_unique"}.get(kind, kind)
    if kind not in _AGGREGATES:
        raise ValueError(f"Unsupported aggregate: {kind}")
    label = _available(kind, group_fields)
    if kind == "count":
        expression = pl.col(value).count() if value else pl.len()
        return label, expression.alias(label)
    if value not in schema:
        raise ValueError(f"Select a value field for {kind}")
    if kind in {"sum", "mean", "median", "std"} and not schema[value].is_numeric():
        raise ValueError(f"The {kind} aggregation requires a numeric value field")
    column = pl.col(value)
    if schema[value].is_float():
        column = column.filter(column.is_finite())
    expression = {
        "sum": column.sum, "mean": column.mean, "median": column.median,
        "min": column.min, "max": column.max, "std": column.std,
        "first": column.first, "last": column.last, "n_unique": column.drop_nulls().n_unique,
    }[kind]()
    return label, expression.alias(label)


def _record_page(columns: list[str], rows: list[dict[str, Any]], limit: int, offset: int, **metadata) -> dict[str, Any]:
    page_rows = rows[offset:offset + limit]
    return {
        "columns": columns, "rows": page_rows, "offset": offset, "limit": limit,
        "total": len(rows), "truncated": offset + len(page_rows) < len(rows), **metadata,
    }


def _check_group_budget(source, keys, value, matched_rows, check_cancel, *, max_groups, group_error):
    """Check the projected data and exact key cardinality before aggregating values."""
    fields = list(dict.fromkeys([*keys, value] if value is not None else keys))
    count_keys = matched_rows is None or matched_rows > max_groups
    groups = None
    pending = []
    pending_rows = input_bytes = 0
    failure = None
    lock = Lock()

    def consolidate():
        nonlocal groups, pending_rows
        if not pending:
            return
        # Use Polars key equality for nulls, NaNs, and nested or temporal keys.
        groups = pl.concat(pending if groups is None else [groups, *pending]).group_by(keys).agg()
        if groups.height > max_groups:
            raise ProcessingLimit(group_error)
        pending.clear()
        pending_rows = 0

    def check_batch(batch):
        nonlocal input_bytes, pending_rows, failure
        # A streaming scan can deliver batches from several workers.
        with lock:
            if failure is not None:
                raise failure
            try:
                if check_cancel is not None:
                    check_cancel()
                input_bytes += batch.estimated_size()
                if input_bytes > MAX_PROCESSING_BYTES:
                    raise ProcessingLimit("Grouped analysis exceeds the input size limit. Filter rows or select smaller fields.")
                if count_keys and batch.height:
                    pending.append(batch.select(keys))
                    pending_rows += batch.height
                    if pending_rows >= 100_000:
                        consolidate()
            except (ProcessingLimit, InterruptedError) as exc:
                failure = exc
                raise
        return batch

    # Consume the projected scan as a scalar so the input is never collected as a table.
    try:
        source.select(fields).map_batches(
            check_batch, predicate_pushdown=False, projection_pushdown=False, slice_pushdown=False, streamable=True,
        ).select(pl.len()).collect(engine="streaming")
    except pl.exceptions.PolarsError as exc:
        if failure is not None:
            raise failure from exc
        raise
    consolidate()


def analyze(
    frame: pl.DataFrame | pl.LazyFrame, options: dict[str, Any], *,
    _full_frame: bool = False, _matched_rows: int | None = None, _check_cancel=None, _metadata=None,
) -> dict[str, Any] | pl.DataFrame:
    """Analyze a frame or a lazy scan while keeping its original grouping order."""
    source = frame.lazy() if isinstance(frame, pl.DataFrame) else frame
    schema = source.collect_schema()

    def collect(plan):
        if _check_cancel is not None:
            _check_cancel()
        result = plan.collect(engine="streaming")
        if _check_cancel is not None:
            _check_cancel()
        return result
    mode = options.get("mode", "raw")
    limit = options.get("limit", 200)
    if type(limit) is not int or not 1 <= limit <= 10_000:
        raise ValueError("The result limit must be between 1 and 10,000")
    offset = options.get("offset", 0)
    if type(offset) is not int or offset < 0:
        raise ValueError("The result offset must be a non-negative integer")
    if mode == "raw":
        ordered = list(dict.fromkeys(
            _field(schema, options, field) for field in ("x", "y", "value") if options.get(field) is not None
        ))
        result = source.select(ordered) if ordered else source
        if _full_frame:
            return collect(result)
        total = _matched_rows if _matched_rows is not None else collect(source.select(pl.len())).item()
        rows = present_temporals(collect(result.slice(offset, limit))).to_dicts()
        return {"columns": ordered or schema.names(), "rows": rows, "offset": offset, "limit": limit,
                "total": total, "truncated": offset + len(rows) < total}
    if mode == "scatter":
        fields = list(dict.fromkeys(_field(schema, options, axis) for axis in ("x", "y")))
        if not all(schema[name].is_numeric() for name in fields):
            raise ValueError("Scatter plots require numeric fields.")
        values = source.select(fields).filter(pl.all_horizontal(pl.col(name).cast(pl.Float64).is_finite() for name in fields))
        eligible = collect(values.select(pl.len())).item()
        sample_size = min(eligible, limit)
        if not sample_size:
            return _record_page(fields, [], limit, offset, sample_rows=0, eligible_rows=0)
        if sample_size < eligible:
            # Pick evenly spaced ranks in stable source order, including both endpoints when possible.
            ranks = pl.Series([rank * (eligible - 1) // max(1, sample_size - 1) for rank in range(sample_size)],
                              dtype=pl.get_index_type())
            position = _available("__datakit_sample_position", fields)
            values = values.with_row_index(position).filter(pl.col(position).is_in(ranks.implode())).drop(position)
        rows = collect(values).to_dicts()
        return _record_page(fields, rows, limit, offset, sample_rows=sample_size, eligible_rows=eligible)
    if mode in {"histogram", "boxplot"}:
        field = _field(schema, options, "y")
        if not schema[field].is_numeric():
            raise ValueError("Select a numeric field.")
        column = pl.col(field)
        values = source.select(column.cast(pl.Float64)).filter(column.is_finite())
        if mode == "boxplot":
            summary = collect(values.select(
                column.min().alias("min"), column.quantile(0.25, interpolation="linear").alias("p25"),
                column.median().alias("median"), column.quantile(0.75, interpolation="linear").alias("p75"),
                column.max().alias("max"), pl.len().alias("sample_rows"),
            )).row(0, named=True)
            count = summary.pop("sample_rows")
            return _record_page(list(summary), [summary] if count else [], limit, offset, sample_rows=count)
        columns = ["lower", "upper", "count"]
        bins = options.get("bins", 12)
        if type(bins) is not int or not 2 <= bins <= 100:
            raise ValueError("Choose between 2 and 100 histogram bins.")
        lower, upper, count = collect(values.select(column.min().alias("lower"), column.max().alias("upper"), pl.len().alias("n"))).row(0)
        if not count:
            return _record_page(columns, [], limit, offset, sample_rows=0)
        if lower == upper:
            return _record_page(columns, [{"lower": lower, "upper": upper, "count": count}], limit, offset, sample_rows=count)
        # Scale before subtracting to avoid overflow for fields spanning the Float64 range.
        scale = max(abs(lower), abs(upper))
        start, end = lower / scale, upper / scale
        span = end - start
        if span == 0:
            return _record_page(columns, [{"lower": lower, "upper": upper, "count": count}], limit, offset, sample_rows=count)
        indices = (((column / scale - start) / span) * bins).floor().clip(0, bins - 1).cast(pl.Int32)
        counts = dict(collect(values.select(indices.alias("bin")).group_by("bin").len()).iter_rows())
        bounds = [lower] + [(start + span * (index / bins)) * scale for index in range(1, bins)] + [upper]
        rows = [{"lower": bounds[index], "upper": bounds[index + 1], "count": counts.get(index, 0)}
                for index in range(bins)]
        return _record_page(columns, rows, limit, offset, sample_rows=count)
    if mode == "correlation":
        numeric = [name for name, dtype in schema.items() if dtype.is_numeric()]
        field_limit = options.get("field_limit", 100)
        if type(field_limit) is not int or not 1 <= field_limit <= 100:
            raise ValueError("Correlation field limit must be between 1 and 100")
        requested = list(dict.fromkeys(
            _field(schema, options, field) for field in ("x", "y") if options.get(field) is not None
        ))
        if requested and not all(name in numeric for name in requested):
            raise ValueError("Correlation requires numeric fields")
        columns = requested if len(requested) == 2 else [*requested, *(name for name in numeric if name not in requested)]
        field_total = len(columns)
        columns = columns[:field_limit]
        if not columns:
            raise ValueError("Correlation requires at least one numeric field")
        label = _available("field", columns)
        matched = _matched_rows if _matched_rows is not None else collect(source.select(pl.len())).item()
        # Each normalized column holds eight bytes per value plus validity information.
        if matched * len(columns) * 9 > MAX_PROCESSING_BYTES:
            raise ProcessingLimit("Correlation exceeds the input size limit. Choose two numeric fields or filter rows.")
        clean = collect(source.select(
            pl.when(pl.col(name).cast(pl.Float64).is_finite())
            .then(pl.col(name).cast(pl.Float64)).otherwise(None).alias(name)
            for name in columns
        ))
        rows, sample_counts = [], []
        count_labels = [_available(f"__datakit_sample_count_{index}", columns) for index in range(len(columns))]
        for left in columns:
            if _check_cancel is not None:
                _check_cancel()
            measures = clean.select(
                *(pl.corr(left, right).alias(right) for right in columns),
                *((pl.col(left).is_not_null() & pl.col(right).is_not_null()).sum().alias(count_label)
                  for right, count_label in zip(columns, count_labels, strict=True)),
            ).row(0, named=True)
            rows.append({label: left, **{
                name: measures[name] if measures[name] is not None and math.isfinite(measures[name]) else None
                for name in columns
            }})
            sample_counts.append({label: left, **{
                name: measures[count_label] for name, count_label in zip(columns, count_labels, strict=True)
            }})
        return _record_page([label, *columns], rows, limit, offset,
                            field_total=field_total, field_limit=field_limit, fields_truncated=field_total > field_limit,
                            sample_counts=sample_counts[offset:offset + limit])
    if mode not in {"frequency", "group", "cross", "pivot"}:
        raise ValueError(f"Unsupported analysis: {mode}")

    matched_rows = frame.height if isinstance(frame, pl.DataFrame) else _matched_rows
    group_error = f"Analysis exceeds the {MAX_ANALYSIS_GROUPS:,}-group limit. Filter rows or choose grouping fields with fewer distinct values."

    def check_groups(plan, keys, value=None, *, max_groups=MAX_ANALYSIS_GROUPS, error=group_error):
        _check_group_budget(plan, keys, value, matched_rows, _check_cancel, max_groups=max_groups, group_error=error)

    # Unordered grouping can stream. Attach the first source position to each
    # group so ties, cross-tab rows and pivot labels retain their previous order.
    def ordered_groups(plan, keys, expression, label, *, sort=None, descending=False):
        position = _available("__datakit_group_order", [*plan.collect_schema().names(), label])
        return (
            plan.with_row_index(position)
            .group_by(keys).agg(expression, pl.col(position).min())
            .sort([sort, position] if sort is not None else [position],
                  descending=[descending, False] if sort is not None else False, nulls_last=True)
            .drop(position)
        )

    x = _field(schema, options, "x")
    category_metadata = {}
    if mode in {"frequency", "group"}:
        value = None
        if mode == "frequency":
            label = _available("count", [x])
            expression = pl.len().alias(label)
        else:
            value = _field(schema, options, "y") if options.get("y") is not None else None
            label, expression = _aggregation(schema, options.get("aggregate", "count"), value, [x])
        check_groups(source, [x], value)
        by_key = options.get("sort") == "key"
        result = collect(ordered_groups(source, [x], expression, label, sort=x if by_key else label, descending=not by_key))
    else:
        y = _field(schema, options, "y")
        if x == y:
            raise ValueError("Select different fields for x and y")
        value = _field(schema, options, "value") if options.get("value") is not None else None
        label, expression = _aggregation(schema, options.get("aggregate", "count"), value, [x, y])
        if mode == "pivot":
            check_groups(source, [y])
            categories = collect(ordered_groups(source, [y], pl.len().alias(label), label, sort=label, descending=True))
            top = categories.head(100)[y]
            category_metadata = {"category_total": categories.height, "category_limit": 100,
                                 "categories_truncated": categories.height > 100,
                                 "category_selected_rows": int(categories.head(100)[label].sum() or 0),
                                 "category_omitted_rows": int(categories.slice(100)[label].sum() or 0)}
            if _metadata is not None:
                _metadata.update(category_metadata)
            output = _available(y, [*schema.names(), label])
            taken = [x]
            levels = []
            for level in present_temporals(top.to_frame()).to_series():
                base = "(null)" if level is None else str(level)
                alias = _available(base, taken)
                taken.append(alias)
                levels.append(alias)
            if not levels:
                if _full_frame:
                    return pl.DataFrame(schema={x: schema[x]})
                return _record_page([x], [], limit, offset, **category_metadata)
            mapping = top.to_frame().with_columns(pl.Series(output, levels, dtype=pl.String))
            selected = source.join(mapping.lazy(), on=y, how="inner", nulls_equal=True, maintain_order="left")
            check_groups(selected, [x], value, max_groups=MAX_PIVOT_CELLS // len(levels),
                         error="Pivot exceeds the 2 million cell limit. Filter rows or use cross analysis instead.")
            groups = collect(ordered_groups(selected, [x, output], expression, label))
            result = groups.pivot(on=output, index=x, values=label, sort_columns=False)
        else:
            check_groups(source, [x, y], value)
            result = collect(ordered_groups(source, [x, y], expression, label))
    if _full_frame:
        return result
    page = present_temporals(result.slice(offset, limit))
    rows = page.to_dicts()
    return {"columns": result.columns, "rows": rows, "offset": offset, "limit": limit,
            "total": result.height, "truncated": offset + len(rows) < result.height, **category_metadata}


def _stable(value: Any) -> Any:
    if isinstance(value, bool):
        return (bool, value)
    if isinstance(value, float) and math.isnan(value):
        return (float, "nan")
    if isinstance(value, dict):
        return (dict, tuple(sorted((key, _stable(item)) for key, item in value.items())))
    if isinstance(value, (list, tuple)):
        return (list, tuple(_stable(item) for item in value))
    if isinstance(value, datetime):
        return (datetime, value)
    if isinstance(value, date):
        return (date, value)
    return value


def _temporal_kind(dtype):
    if dtype == pl.Time:
        return ('time',)
    if dtype.base_type() == pl.Datetime:
        return ('datetime', bool(dtype.time_zone))
    if dtype.base_type() == pl.Duration:
        return ('duration',)
    return None


def _comparison_frame(frame):
    """Normalize top-level temporal values to exact integer nanoseconds."""
    factors = {'ns': 1, 'us': 1000, 'ms': 1_000_000}
    normalized = frame.with_columns(
        (cs.by_name(name).cast(pl.Int128) * factors[dtype.time_unit]).alias(name)
        if dtype.base_type() in {pl.Datetime, pl.Duration} else cs.by_name(name).cast(pl.Int64).alias(name)
        for name, dtype in frame.schema.items() if _temporal_kind(dtype) is not None
    )
    return present_temporals(normalized, nested=True, duration=True)


class ComparisonKeyError(ValueError):
    def __init__(self, message, kind, column, **details):
        super().__init__(message)
        self.diagnostic = {"kind": kind, "column": column, **details}


def _invalid_key_path(value, path=()):
    if (value is None or isinstance(value, str) and not value.strip()
            or isinstance(value, float) and not math.isfinite(value)
            or isinstance(value, Decimal) and not value.is_finite()):
        return path
    if isinstance(value, dict):
        for name, child in value.items():
            invalid = _invalid_key_path(child, (*path, name))
            if invalid is not None:
                return invalid
    elif isinstance(value, (list, tuple)):
        for index, child in enumerate(value):
            invalid = _invalid_key_path(child, (*path, index))
            if invalid is not None:
                return invalid
    return None


def _keys(frame: pl.DataFrame, keys: list[str], side: str, check_cancel=None, source_rows=None) -> dict[tuple[Any, ...], int]:
    label = "Original" if side == 'old' else "Updated"
    index: dict[tuple[Any, ...], int] = {}
    for position, values in enumerate(_comparison_frame(frame.select(cs.by_name(*keys))).iter_rows()):
        if check_cancel is not None and position % 1024 == 0:
            check_cancel()
        for column, value in zip(keys, values, strict=True):
            invalid_path = _invalid_key_path(value)
            if invalid_path is not None:
                row = source_rows[position] if source_rows is not None else position
                raise ComparisonKeyError(f"{label} dataset contains a missing or non-finite key at row {row + 1}",
                                         'missing_key', column, side=side, row=row,
                                         **({'key_path': list(invalid_path)} if invalid_path else {}))
        key = tuple(_stable(value) for value in values)
        if key in index:
            first = index[key]
            row = source_rows[position] if source_rows is not None else position
            first_row = source_rows[first] if source_rows is not None else first
            raise ComparisonKeyError(f"{label} dataset contains a duplicate key at row {row + 1}",
                                     'duplicate_key', keys[0], side=side, row=row, first_row=first_row)
        index[key] = position
    return index


def _numeric_stat_delta(latest, prior):
    if prior is None or latest is None:
        return None
    if any(isinstance(value, float) and not math.isfinite(value) for value in (latest, prior)):
        return None
    mixed_float = isinstance(latest, float) != isinstance(prior, float)
    if not mixed_float and not isinstance(latest, Decimal) and not isinstance(prior, Decimal):
        delta = latest - prior
        if not isinstance(delta, float) or math.isfinite(delta):
            return delta
    def exact(value):
        return Decimal.from_float(value) if isinstance(value, float) else Decimal(value)
    left, right = exact(latest), exact(prior)
    precision = max(40, max(left.adjusted(), right.adjusted()) - min(left.as_tuple().exponent, right.as_tuple().exponent) + 2)
    with localcontext() as context:
        context.prec = precision
        return left - right


def _numeric_differences(old: pl.DataFrame, new: pl.DataFrame, common: list[str], check_cancel=None) -> Iterator[dict[str, Any]]:
    for column in common:
        if check_cancel is not None:
            check_cancel()
        if not (old[column].dtype.is_numeric() and new[column].dtype.is_numeric()):
            continue
        previous = _finite(old[column])
        current = _finite(new[column])
        before = {"count": previous.len(), "min": previous.min(), "max": previous.max(), "mean": previous.mean()}
        after = {"count": current.len(), "min": current.min(), "max": current.max(), "mean": current.mean()}
        if before != after:
            delta = {key: _numeric_stat_delta(after[key], prior) for key, prior in before.items()}
            nonfinite = {side: {name: 'NaN' if math.isnan(value) else ('Infinity' if value > 0 else '-Infinity')
                                for name, value in statistics.items() if isinstance(value, float) and not math.isfinite(value)}
                         for side, statistics in (('old', before), ('new', after))}
            yield {"column": column, "before": before, "after": after, "delta": delta,
                   "mean_method": "floating_point", **({'nonfinite_statistics': nonfinite} if any(nonfinite.values()) else {})}


def _comparison_types_compatible(left, right):
    """Decimal scale changes preserve exact numeric equality; other types stay strict."""
    return left == right or (left.is_decimal() and right.is_decimal())


def _filter_comparison_inputs(old, new, filters, check_cancel):
    if filters is None:
        filters = []
    if not isinstance(filters, list) or len(filters) > 20:
        raise ValueError("Provide up to 20 comparison filters.")
    if not filters:
        return old, new, (None, None), filters
    conditions = []
    old_schema, new_schema = old.schema, new.schema
    optional_value = {"null", "not_null", "empty", "not_empty", "whitespace"}
    operators = optional_value | {"eq", "ne", "gt", "gte", "lt", "lte", "contains"}
    for condition in filters:
        if not isinstance(condition, dict):
            raise ValueError("Each comparison filter needs a field and an operator.")
        name, op, value = condition.get("column"), condition.get("op"), condition.get("value")
        if not isinstance(name, str) or not isinstance(op, str) or op not in operators:
            raise ValueError("Each comparison filter needs a field and an operator.")
        if name not in old_schema or name not in new_schema:
            raise ValueError("Comparison filter fields must have the same name and compatible types in both datasets.")
        old_type, new_type = old_schema[name], new_schema[name]
        if not _comparison_types_compatible(old_type, new_type):
            raise ValueError("Comparison filter fields must have the same name and compatible types in both datasets.")
        if op not in optional_value and (type(value) not in {str, int, float, bool}
                                          or (isinstance(value, float) and not math.isfinite(value))):
            raise ValueError("Provide a scalar value for the comparison filter.")
        conditions.append({"column": name, "op": op, **({"value": value} if op not in optional_value else {})})
    def apply(frame):
        if check_cancel is not None:
            check_cancel()
        predicates = [filter_expression(frame.schema, condition["column"], condition["op"], condition.get("value"))
                      for condition in conditions]
        marker = "__datakit_comparison_row"
        while marker in frame:
            marker += "_"
        try:
            scoped = frame.with_row_index(marker).filter(*predicates)
        except pl.exceptions.PolarsError as error:
            raise ValueError("A comparison filter value is incompatible with its field type.") from error
        if check_cancel is not None:
            check_cancel()
        return scoped.drop(marker), scoped[marker]

    left, left_rows = apply(old)
    right, right_rows = apply(new)
    return left, right, (left_rows, right_rows), conditions


def _diff_context(old: pl.DataFrame, new: pl.DataFrame, keys: list[str], check_cancel=None, source_rows=(None, None)):
    if not isinstance(keys, list) or not keys or not all(isinstance(key, str) for key in keys):
        raise ValueError("Select one or more comparison keys")
    if len(keys) != len(set(keys)):
        raise ValueError("Comparison keys must be unique")
    old_schema, new_schema = old.schema, new.schema
    for name in keys:
        if name not in old_schema or name not in new_schema:
            raise ComparisonKeyError(f"Comparison key {name!r} must exist in both datasets", 'missing_field', name)
        if not _comparison_types_compatible(old_schema[name], new_schema[name]):
            raise ComparisonKeyError(
                f"Comparison key {name!r} has different types: {old_schema[name]} vs {new_schema[name]}. "
                "Convert both key fields to the same type before comparing.",
                'type_mismatch', name, old_type=str(old_schema[name]), new_type=str(new_schema[name]),
            )
    previous = _keys(old, keys, 'old', check_cancel, source_rows[0])
    current = _keys(new, keys, 'new', check_cancel, source_rows[1])
    common = [name for name in old_schema if name in new_schema]
    schema = {
        "added": [name for name in new_schema if name not in old_schema],
        "removed": [name for name in old_schema if name not in new_schema],
        "changed": [{"column": name, "before": str(old_schema[name]), "after": str(new_schema[name])}
                    for name in common if old_schema[name] != new_schema[name]],
    }
    compared = [name for name in common if name not in keys]
    return previous, current, common, schema, compared


def validate_numeric_tolerance(value):
    if isinstance(value, str):
        text = value.strip()
        if len(text) > 256 or not _DECIMAL_TEXT.fullmatch(text):
            raise ValueError("Numeric comparison tolerance must be a finite, non-negative number")
        try:
            result = Decimal(text)
        except InvalidOperation as error:
            raise ValueError("Numeric comparison tolerance must be a finite, non-negative number") from error
        if not result.is_finite() or result < 0 or abs(result.adjusted()) > 1000:
            raise ValueError("Numeric comparison tolerance must be a finite, non-negative number")
        return result
    if isinstance(value, Decimal):
        if not value.is_finite() or value < 0 or abs(value.adjusted()) > 1000:
            raise ValueError("Numeric comparison tolerance must be a finite, non-negative number")
        return value
    if type(value) not in {int, float}:
        raise ValueError("Numeric comparison tolerance must be a finite, non-negative number")
    try:
        valid = math.isfinite(value)
    except OverflowError:
        valid = False
    if not valid or value < 0:
        raise ValueError("Numeric comparison tolerance must be a finite, non-negative number")
    return Decimal(str(value))


def _values_equal(before, after, tolerance: Decimal) -> bool:
    if _stable(before) == _stable(after):
        return True
    if tolerance and type(before) in {int, float, Decimal} and type(after) in {int, float, Decimal}:
        try:
            left, right = Decimal(str(before)), Decimal(str(after))
            if left.is_finite() and right.is_finite():
                precision = max(40, max(left.adjusted(), right.adjusted()) - min(left.as_tuple().exponent, right.as_tuple().exponent) + 2)
                with localcontext() as context:
                    context.prec = precision
                    return abs(left - right) <= tolerance
        except (InvalidOperation, ValueError):
            pass
    return False


def _nonfinite_paths(value, path=()):
    if isinstance(value, float) and not math.isfinite(value):
        yield {'path': list(path), 'value': 'NaN' if math.isnan(value) else ('Infinity' if value > 0 else '-Infinity')}
    elif isinstance(value, dict):
        for key, item in value.items():
            yield from _nonfinite_paths(item, (*path, key))
    elif isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            yield from _nonfinite_paths(item, (*path, index))


def _change_with_nonfinite(change, enabled):
    if enabled:
        before = list(_nonfinite_paths(change['before']))
        after = list(_nonfinite_paths(change['after']))
        if before or after:
            change['non_finite'] = {'before': before, 'after': after}
    return change


def _iter_changes(old, new, keys, previous, current, compared, tolerance=Decimal(0), check_cancel=None, source_rows=(None, None), column_tolerances=None, include_nonfinite=True):
    old_values = _comparison_frame(old)
    new_values = _comparison_frame(new)
    old_types, new_types = old.schema, new.schema

    def presenter(frame):
        needs_formatting = any(dtype.is_nested() or dtype == pl.Time or dtype.base_type() == pl.Duration or (dtype.base_type() == pl.Datetime and dtype.time_unit == 'ns')
                               for dtype in frame.schema.values())
        if not needs_formatting:
            return lambda position: frame.row(position, named=True)
        start = -1
        batch = None

        def shown(position):
            nonlocal start, batch
            target = (position // 256) * 256
            if start != target:
                start = target
                batch = present_temporals(frame.slice(start, 256), nested=True, duration=True, all_durations=True)
            return batch.row(position - start, named=True)
        return shown

    show_old, show_new = presenter(old), presenter(new)

    def source_row(side, position):
        return int(source_rows[side][position]) if source_rows[side] is not None else position

    def same(name, before, after):
        left_kind, right_kind = _temporal_kind(old_types[name]), _temporal_kind(new_types[name])
        if left_kind or right_kind:
            return before is None and after is None or (left_kind == right_kind and before == after)
        if (old_types[name].is_nested() or new_types[name].is_nested()) and old_types[name] != new_types[name]:
            return before is None and after is None
        return _values_equal(before, after, (column_tolerances or {}).get(name, tolerance))

    for index, (key, position) in enumerate(current.items()):
        if check_cancel is not None and index % 1024 == 0:
            check_cancel()
        if key not in previous:
            after = show_new(position)
            yield _change_with_nonfinite({"type": "added", "key": {name: after[name] for name in keys},
                   "before": None, "after": after, "fields": [], "old_row": None, "new_row": source_row(1, position)}, include_nonfinite)
            continue
        old_position = previous[key]
        before_values = old_values.row(old_position, named=True)
        after_values = new_values.row(position, named=True)
        changed = [name for name in compared if not same(name, before_values[name], after_values[name])]
        if changed:
            before, after = show_old(old_position), show_new(position)
            fields = [{"column": name, "old": before[name], "new": after[name]} for name in changed]
            yield _change_with_nonfinite({"type": "modified", "key": {name: after[name] for name in keys},
                   "before": before, "after": after, "fields": fields, "old_row": source_row(0, old_position), "new_row": source_row(1, position)}, include_nonfinite)
    for index, (key, position) in enumerate(previous.items()):
        if check_cancel is not None and index % 1024 == 0:
            check_cancel()
        if key not in current:
            before = show_old(position)
            yield _change_with_nonfinite({"type": "removed", "key": {name: before[name] for name in keys},
                   "before": before, "after": None, "fields": [], "old_row": source_row(0, position), "new_row": None}, include_nonfinite)


def validate_change_type(value):
    if value not in (None, 'added', 'removed', 'modified'):
        raise ValueError('Change type must be added, removed or modified')
    return value


def validate_column_tolerances(old, new, keys, values):
    if values is None:
        return {}
    if not isinstance(values, dict) or len(values) > 100:
        raise ValueError('Provide up to 100 field-specific comparison tolerances.')
    parsed = {}
    for name, value in values.items():
        if (not isinstance(name, str) or name in keys or name not in old.schema or name not in new.schema
                or not old.schema[name].is_numeric() or not new.schema[name].is_numeric()):
            raise ValueError(f'Comparison tolerance field {name!r} must be a shared numeric non-key field.')
        parsed[name] = validate_numeric_tolerance(value)
    return parsed


def validate_tolerance_unit(unit):
    if not isinstance(unit, str) or not unit.strip() or len(unit) > 64 or any(ord(char) < 32 or ord(char) == 127 for char in unit):
        raise ValueError('Each tolerance unit must contain 1–64 printable characters.')
    return unit


def validate_tolerance_units(units, tolerances):
    if units is None:
        return {}
    if not isinstance(units, dict) or len(units) > 100:
        raise ValueError('Provide units only for field-specific tolerances, with 1–64 printable characters each.')
    if any(name not in tolerances for name in units):
        raise ValueError('Provide units only for field-specific tolerances, with 1–64 printable characters each.')
    return {name: validate_tolerance_unit(unit) for name, unit in units.items()}


def iter_diff_changes(old: pl.DataFrame, new: pl.DataFrame, keys: list[str],
                      tolerance: int | float | Decimal | str = 0, *,
                      change_type: str | None = None, filters: list[dict] | None = None,
                      column_tolerances: dict | None = None, column_tolerance_units: dict | None = None, numeric_tolerance_unit: str | None = None,
                      check_cancel=None, include_nonfinite: bool = True) -> Iterator[dict[str, Any]]:
    """Stream all row-level differences for a complete machine-readable export."""
    tolerance = validate_numeric_tolerance(tolerance)
    selected = validate_change_type(change_type)
    old, new, source_rows, _ = _filter_comparison_inputs(old, new, filters, check_cancel)
    previous, current, _, _, compared = _diff_context(old, new, keys, check_cancel, source_rows)
    specific = validate_column_tolerances(old, new, keys, column_tolerances)
    validate_tolerance_units(column_tolerance_units, specific)
    if numeric_tolerance_unit is not None:
        validate_tolerance_unit(numeric_tolerance_unit)
    if type(include_nonfinite) is not bool:
        raise ValueError('Non-finite evidence selection must be a boolean.')
    changes = _iter_changes(old, new, keys, previous, current, compared, tolerance, check_cancel, source_rows, specific, include_nonfinite)
    return (change for change in changes if selected is None or change['type'] == selected)


def comparison_input_schemas(old: pl.DataFrame, new: pl.DataFrame):
    return {side: [{'name': name, 'dtype': str(dtype)} for name, dtype in frame.schema.items()]
            for side, frame in (('old', old), ('new', new))}


def diff(
    old: pl.DataFrame, new: pl.DataFrame, keys: list[str], offset: int = 0, limit: int = 200,
    tolerance: int | float | Decimal | str = 0, *, change_type: str | None = None,
    filters: list[dict] | None = None, column_tolerances: dict | None = None,
    column_tolerance_units: dict | None = None, numeric_tolerance_unit: str | None = None, check_cancel=None,
) -> dict[str, Any]:
    """Compare unique-key rows and return a bounded page of row-level changes."""
    if type(offset) is not int or offset < 0:
        raise ValueError("The comparison offset must be a non-negative integer")
    if type(limit) is not int or not 1 <= limit <= 1000:
        raise ValueError("The comparison page size must be between 1 and 1,000")
    original_tolerance = tolerance
    tolerance = validate_numeric_tolerance(tolerance)
    selected = validate_change_type(change_type)
    old_count, new_count = old.height, new.height
    old, new, source_rows, filters = _filter_comparison_inputs(old, new, filters, check_cancel)
    previous, current, common, schema, compared = _diff_context(old, new, keys, check_cancel, source_rows)
    specific = validate_column_tolerances(old, new, keys, column_tolerances)
    units = validate_tolerance_units(column_tolerance_units, specific)
    if numeric_tolerance_unit is not None:
        validate_tolerance_unit(numeric_tolerance_unit)
    counts = dict.fromkeys(("added", "removed", "modified"), 0)
    changes = []
    total = 0
    for change in _iter_changes(old, new, keys, previous, current, compared, tolerance, check_cancel, source_rows, specific):
        counts[change["type"]] += 1
        if selected is not None and change['type'] != selected:
            continue
        if offset <= total < offset + limit:
            changes.append(change)
        total += 1
    return {
        **counts, "schema": schema, "input_schemas": comparison_input_schemas(old, new), "changes": changes, "change_encoding_version": 2,
        "changes_offset": offset, "changes_limit": limit, "changes_total": total,
        "changes_truncated": total > len(changes),
        "all_changes_total": sum(counts.values()), "change_type": selected,
        "scope": {"filters": filters,
                  "old": {"source_rows": old_count, "matched_rows": old.height},
                  "new": {"source_rows": new_count, "matched_rows": new.height}},
        "numeric_tolerance": original_tolerance if type(original_tolerance) in {int, float} else str(tolerance),
        "numeric_tolerance_unit": numeric_tolerance_unit,
        "column_tolerances": {name: str(value) for name, value in specific.items()},
        "column_tolerance_units": units,
        "statistics": list(_numeric_differences(old, new, common, check_cancel)),
    }
