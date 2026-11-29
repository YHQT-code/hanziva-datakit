"""Serialize typed records consistently across DataKit entry points."""

import json
import math


def json_data(value):
    if isinstance(value, dict):
        return {str(key): json_data(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [json_data(item) for item in value]
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, int) and not isinstance(value, bool) and abs(value) > 2**53 - 1:
        return str(value)
    if value is None or isinstance(value, (str, int, bool)):
        return value
    if hasattr(value, "isoformat"):
        return value.isoformat()
    if isinstance(value, bytes):
        return value.hex()
    return str(value)


def browser_json_data(value):
    """Distinguish non-finite cells from null in browser and review data."""
    if isinstance(value, float) and not math.isfinite(value):
        return 'NaN' if math.isnan(value) else ('Infinity' if value > 0 else '-Infinity')
    if isinstance(value, dict):
        return {str(key): browser_json_data(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [browser_json_data(item) for item in value]
    return json_data(value)


def jsonl_record(value, normalize=json_data):
    return (json.dumps(normalize(value), ensure_ascii=False, separators=(',', ':'), allow_nan=False) + '\n').encode('utf-8')
