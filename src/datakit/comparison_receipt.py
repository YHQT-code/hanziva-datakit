"""Verify exported comparison files against their locally generated receipts."""

import hashlib
import json
import re


def comparison_receipt_expectations(receipt):
    if not isinstance(receipt, dict) or type(receipt.get('schema_version')) is not int or receipt['schema_version'] != 1:
        raise ValueError('Choose a version 1 comparison export receipt.')
    if receipt.get('receipt_type') not in (None, 'datakit.comparison_export'):
        raise ValueError('Choose a version 1 comparison export receipt.')
    expected_hash, expected_size, expected_rows = receipt.get('sha256'), receipt.get('bytes'), receipt.get('rows')
    if (not isinstance(expected_hash, str) or not re.fullmatch(r'[a-fA-F0-9]{64}', expected_hash)
            or type(expected_size) is not int or expected_size < 0
            or type(expected_rows) is not int or expected_rows < 0
            or not isinstance(receipt.get('filename'), str)
            or not isinstance(receipt.get('inputs'), dict)
            or not isinstance(receipt.get('input_versions'), list) or len(receipt['input_versions']) != 2):
        raise ValueError('The comparison export receipt is incomplete or invalid.')
    return {'sha256': expected_hash.lower(), 'bytes': expected_size, 'rows': expected_rows}


def verify_comparison_export(stream, receipt, *, max_bytes=512 * 1024 * 1024, check_cancel=None):
    expected = comparison_receipt_expectations(receipt)
    digest = hashlib.sha256()
    size = rows = 0
    last = b''
    while True:
        if check_cancel is not None:
            check_cancel()
        chunk = stream.read(1024 * 1024)
        if not chunk:
            break
        size += len(chunk)
        if size > max_bytes:
            raise ValueError('Choose a comparison export of 512 MiB or less.')
        digest.update(chunk)
        rows += chunk.count(b'\n')
        last = chunk[-1:]
    if check_cancel is not None:
        check_cancel()
    if size and last != b'\n':
        rows += 1
    actual = {'sha256': digest.hexdigest(), 'bytes': size, 'rows': rows}
    return {'matched': actual == expected, 'filename': receipt['filename'], 'expected': expected, 'actual': actual}


def summarize_comparison_changes(stream, *, max_bytes=512 * 1024 * 1024, check_cancel=None):
    """Count each change in a JSONL export without retaining the records."""
    counts = {'added': 0, 'removed': 0, 'modified': 0}
    size = 0
    for line_number in range(1, 1_000_002):
        if check_cancel is not None:
            check_cancel()
        line = stream.readline(max_bytes - size + 1)
        if not line:
            return {'rows': sum(counts.values()), 'counts': counts}
        size += len(line)
        if size > max_bytes:
            raise ValueError('Choose a comparison export of 512 MiB or less.')
        if line_number > 1_000_000:
            raise ValueError('Choose a comparison export of one million rows or less.')
        try:
            record = json.loads(line)
        except (ValueError, UnicodeDecodeError) as exc:
            raise ValueError(f'Invalid comparison JSON on line {line_number}.') from exc
        if not isinstance(record, dict) or not isinstance(record.get('type'), str) or record['type'] not in counts:
            raise ValueError(f'Invalid comparison change type on line {line_number}.')
        counts[record['type']] += 1
    raise ValueError('Choose a comparison export of one million rows or less.')
