"""Verify exported comparison files against their locally generated receipts."""

import hashlib
import json
import re
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory

from . import __version__
from .analytics import comparison_input_schemas, iter_diff_changes
from .delivery import json_digest
from .engine_identity import compare_engine_identity
from .limits import MAX_COMPARISON_RECEIPT_BYTES, MAX_PROCESSING_BYTES, MAX_REPORT_BYTES, MAX_REPORT_ROWS, ProcessingLimit
from .replay import original_plan, replay_frames, validated_plan
from .serialization import json_data, jsonl_record


def _schema_document(document):
    if not isinstance(document, dict) or type(document.get('schema_version')) is not int or document['schema_version'] != 1 or set(document) != {'schema_version', 'input_schemas'}:
        raise ValueError('Choose a valid comparison input schema JSON.')
    schemas = document['input_schemas']
    if not isinstance(schemas, dict) or set(schemas) != {'old', 'new'}:
        raise ValueError('Choose a valid comparison input schema JSON.')
    for fields in schemas.values():
        if not isinstance(fields, list) or any(not isinstance(field, dict) or set(field) != {'name', 'dtype'} or
                not isinstance(field['name'], str) or not isinstance(field['dtype'], str) for field in fields):
            raise ValueError('Choose a valid comparison input schema JSON.')
        if len({field['name'] for field in fields}) != len(fields):
            raise ValueError('Choose a valid comparison input schema JSON.')
    return document


def _input_review_document(document):
    if not isinstance(document, dict) or type(document.get('schema_version')) is not int or document['schema_version'] != 1 or set(document) != {'schema_version', 'input_reviews'}:
        raise ValueError('Choose a valid comparison input review JSON.')
    reviews = document['input_reviews']
    if (not isinstance(reviews, list) or len(reviews) != 2
            or not all(isinstance(item, dict) and isinstance(item.get('side'), str) for item in reviews)
            or {item['side'] for item in reviews} != {'old', 'new'}):
        raise ValueError('Choose a valid comparison input review JSON.')
    for item in reviews:
        if (not isinstance(item, dict) or type(item.get('snapshot_position')) is not int or item['snapshot_position'] < 0
                or not isinstance(item.get('root_import'), dict)
                or not isinstance(item['root_import'].get('scope'), str)
                or item['root_import'].get('scope') not in {'original_import', 'root_import_only', 'unavailable'}):
            raise ValueError('Choose a valid comparison input review JSON.')
        root = item['root_import']
        if 'name' in root and not isinstance(root['name'], str):
            raise ValueError('Choose a valid comparison input review JSON.')
        if 'accepted_import_findings' in root:
            findings = root['accepted_import_findings']
            if (not isinstance(findings, dict) or not isinstance(findings.get('items'), list) or len(findings['items']) > 100
                    or type(findings.get('omitted')) is not int or findings['omitted'] < 0
                    or any(not isinstance(entry, dict) or not isinstance(entry.get('kind'), str)
                           or not isinstance(entry.get('column'), str) or type(entry.get('count')) is not int or entry['count'] < 0
                           for entry in findings['items'])):
                raise ValueError('Choose a valid comparison input review JSON.')
    try:
        encoded = json.dumps(document, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode('utf-8')
    except (TypeError, ValueError, RecursionError, UnicodeError) as error:
        raise ValueError('Choose a valid comparison input review JSON.') from error
    if len(encoded) > MAX_COMPARISON_RECEIPT_BYTES:
        raise ValueError('Choose a valid comparison input review JSON.')
    return document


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
    schema_hash = receipt.get('input_schema_sha256')
    if schema_hash is not None and (not isinstance(schema_hash, str) or not re.fullmatch(r'[a-fA-F0-9]{64}', schema_hash)):
        raise ValueError('The comparison input schema digest is invalid.')
    if 'input_schemas' in receipt:
        document = _schema_document({'schema_version': 1, 'input_schemas': receipt['input_schemas']})
        if schema_hash is None or json_digest(document) != schema_hash.lower():
            raise ValueError('The input schemas do not match the receipt digest.')
    review_hash = receipt.get('input_review_sha256')
    if review_hash is not None and (not isinstance(review_hash, str) or not re.fullmatch(r'[a-fA-F0-9]{64}', review_hash)):
        raise ValueError('The comparison input review digest is invalid.')
    if 'input_reviews' in receipt:
        document = _input_review_document({'schema_version': 1, 'input_reviews': receipt['input_reviews']})
        if review_hash is None or json_digest(document) != review_hash.lower():
            raise ValueError('The input reviews do not match the receipt digest.')
    return {'sha256': expected_hash.lower(), 'bytes': expected_size, 'rows': expected_rows}


def verify_comparison_schema(document, receipt):
    comparison_receipt_expectations(receipt)
    expected = receipt.get('input_schema_sha256')
    if expected is None:
        raise ValueError('This receipt does not record an input schema digest.')
    actual = json_digest(_schema_document(document))
    return {'matched': actual == expected.lower(), 'expected': expected.lower(), 'actual': actual}


def verify_comparison_input_reviews(document, receipt):
    comparison_receipt_expectations(receipt)
    expected = receipt.get('input_review_sha256')
    if expected is None:
        raise ValueError('This receipt does not record an input review digest.')
    actual = json_digest(_input_review_document(document))
    return {'matched': actual == expected.lower(), 'expected': expected.lower(), 'actual': actual}


def read_comparison_input_reviews(text):
    def unique_pairs(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError('Duplicate JSON object key.')
            result[key] = value
        return result
    try:
        return _input_review_document(json.loads(text.removeprefix('\ufeff'), object_pairs_hook=unique_pairs))
    except (ValueError, TypeError, AttributeError, RecursionError) as error:
        raise ValueError('Choose a valid comparison input review JSON.') from error


def read_comparison_schema(text):
    def unique_pairs(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError('Duplicate JSON object key.')
            result[key] = value
        return result
    try:
        return _schema_document(json.loads(text.removeprefix('\ufeff'), object_pairs_hook=unique_pairs))
    except (ValueError, TypeError, AttributeError) as error:
        raise ValueError('Choose a valid comparison input schema JSON.') from error


def can_reproduce_comparison(receipt):
    if receipt.get('replay') is not None:
        return True
    try:
        original_plan(receipt['input_versions'])
    except (ValueError, TypeError, KeyError):
        return False
    return True


def _copy_replay_sources(sources, manifest, directory, max_source_bytes, check_cancel):
    copies = {}
    total_bytes = 0
    for index, item in enumerate(sources):
        check_cancel()
        path = directory / f'{index}.source'
        digest = hashlib.sha256()
        with ExitStack() as stack:
            source = item if hasattr(item, 'read') else stack.enter_context(Path(item).open('rb'))
            with path.open('xb') as target:
                while chunk := source.read(1024 * 1024):
                    check_cancel()
                    total_bytes += len(chunk)
                    if total_bytes > max_source_bytes:
                        raise ProcessingLimit('Original files exceed the comparison replay size limit.')
                    digest.update(chunk)
                    target.write(chunk)
        key = digest.hexdigest()
        if key not in manifest:
            raise ValueError('A supplied source file SHA-256 does not match the receipt.')
        if key in copies:
            path.unlink()
        else:
            copies[key] = path
    missing = [name for digest, name in manifest.items() if digest not in copies]
    if missing:
        raise ValueError('Choose all original files recorded in the receipt: ' + ', '.join(missing))
    return copies


def reproduce_comparison_export(receipt, sources, *, scratch_root=None, max_source_bytes=2 * MAX_PROCESSING_BYTES,
                                max_bytes=MAX_REPORT_BYTES, max_rows=MAX_REPORT_ROWS, check_cancel=None):
    """Rebuild both inputs from original files and hash the complete comparison JSONL."""
    expected = comparison_receipt_expectations(receipt)
    encoding = receipt.get('change_encoding_version', 1)
    if type(encoding) is not int or encoding not in (1, 2):
        raise ValueError('This comparison change encoding version is not supported.')
    if check_cancel is None:
        def check_cancel():
            pass
    plan = receipt['replay'] if 'replay' in receipt else original_plan(receipt['input_versions'])
    checked = validated_plan(plan)
    with TemporaryDirectory(prefix='datakit-comparison-reproduce-', dir=scratch_root) as directory:
        copies = _copy_replay_sources(sources, checked[1], Path(directory), max_source_bytes, check_cancel)
        old, new, import_diagnostics = replay_frames(checked, copies, check_cancel)
    expected_schema = receipt.get('input_schema_sha256')
    actual_schema = json_digest({'schema_version': 1, 'input_schemas': comparison_input_schemas(old, new)})
    schema_matched = None if expected_schema is None else actual_schema == expected_schema.lower()
    inputs = receipt['inputs']
    digest = hashlib.sha256()
    size = 0
    counts = dict.fromkeys(('added', 'removed', 'modified'), 0)
    for row, change in enumerate(iter_diff_changes(
        old, new, inputs.get('keys'), inputs.get('numeric_tolerance', 0),
        change_type=inputs.get('change_type'), filters=inputs.get('filters'),
        column_tolerances=inputs.get('column_tolerances'), column_tolerance_units=inputs.get('column_tolerance_units'),
        numeric_tolerance_unit=inputs.get('numeric_tolerance_unit'),
        check_cancel=check_cancel, include_nonfinite=encoding == 2,
    ), 1):
        check_cancel()
        encoded = jsonl_record(change)
        size += len(encoded)
        if row > max_rows or size > max_bytes:
            raise ValueError('Reproduced comparison exceeds the export size or row limit.')
        digest.update(encoded)
        counts[change['type']] += 1
    check_cancel()
    actual = {'sha256': digest.hexdigest(), 'bytes': size, 'rows': sum(counts.values())}
    result = {'matched': actual == expected and schema_matched is not False, 'file_matched': actual == expected,
              'schema_matched': schema_matched, 'input_schema_sha256': actual_schema,
              'filename': receipt['filename'], 'actual': actual, 'expected': expected,
              'counts': counts, 'receipt_engine_version': receipt.get('engine_version'), 'current_engine_version': __version__,
              'engine_identity': compare_engine_identity(receipt.get('engine_identity'))}
    if import_diagnostics:
        result['import_diagnostics'] = json_data(import_diagnostics)
    return result


def read_comparison_receipt(text):
    if len(text.encode('utf-8')) > MAX_COMPARISON_RECEIPT_BYTES:
        raise ValueError('Choose a receipt up to 1 MiB.')
    try:
        return json.loads(text.removeprefix('\ufeff'))
    except (ValueError, TypeError) as error:
        raise ValueError('Choose a valid comparison export receipt JSON.') from error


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
