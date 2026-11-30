"""Verify delivered conversion files against a separately supplied receipt."""

import csv
import hashlib
import json
import re
import stat
import tempfile
import zipfile
import zlib
from pathlib import Path

import polars as pl
from openpyxl.utils.exceptions import InvalidFileException
from pyarrow import ArrowException

from .delivery import _delivery_structure
from .limits import MAX_COMPARISON_RECEIPT_BYTES, MAX_REPORT_BYTES, ProcessingLimit


def read_conversion_receipt(text):
    if not isinstance(text, str) or len(text.encode('utf-8')) > MAX_COMPARISON_RECEIPT_BYTES:
        raise ValueError('Choose a receipt up to 1 MiB.')

    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError('Duplicate JSON key.')
            result[key] = value
        return result

    try:
        return json.loads(text.removeprefix('\ufeff'), object_pairs_hook=pairs,
                          parse_constant=lambda value: (_ for _ in ()).throw(ValueError(value)))
    except (ValueError, RecursionError) as error:
        raise ValueError('Choose a valid conversion receipt JSON.') from error


def _receipt_files(receipt):
    if not isinstance(receipt, dict) or not isinstance(receipt.get('manifest'), dict):
        raise ValueError('Choose a valid conversion receipt JSON.')
    manifest = receipt['manifest']
    files = manifest.get('files')
    if (type(manifest.get('schema_version')) is not int or manifest['schema_version'] != 1
            or not isinstance(receipt.get('filename'), str) or not isinstance(files, list)
            or not 1 <= len(files) <= 500):
        raise ValueError('The conversion receipt is incomplete or invalid.')
    names = set()
    for item in files:
        if not isinstance(item, dict):
            raise ValueError('The conversion receipt is incomplete or invalid.')
        name, digest = item.get('name'), item.get('sha256')
        if (not isinstance(name, str) or name in {'', '.', '..'} or '/' in name or '\\' in name
                or any(ord(char) < 32 for char in name) or len(name.encode('utf-8')) > 255
                or name.casefold() in names or not isinstance(digest, str)
                or re.fullmatch(r'[a-fA-F0-9]{64}', digest) is None
                or any(type(item.get(key)) is not int or item[key] < 0 for key in ('rows', 'columns', 'bytes'))):
            raise ValueError('The conversion receipt is incomplete or invalid.')
        schema = item.get('field_schema')
        if 'field_schema' in item and (not isinstance(schema, list) or len(schema) != item['columns']
                or any(not isinstance(field, dict) or set(field) != {'name', 'type'}
                       or not isinstance(field['name'], str) or not isinstance(field['type'], str) or not field['type']
                       for field in schema)
                or len({field['name'] for field in schema}) != len(schema)):
            raise ValueError('The conversion receipt is incomplete or invalid.')
        names.add(name.casefold())
    return files


def verify_conversion_export(stream, receipt, *, max_bytes=MAX_REPORT_BYTES, check_cancel=lambda: None):
    """Compare exact file bytes; never extract ZIP members or infer business correctness."""
    files = _receipt_files(receipt)
    settings = receipt['manifest'].get('settings')
    if not isinstance(settings, dict):
        raise ValueError('The conversion receipt is incomplete or invalid.')
    kind = settings.get('format') or 'csv'
    if not isinstance(kind, str) or kind.lower() not in {'csv', 'tsv', 'xlsx', 'json', 'jsonl', 'parquet'}:
        raise ValueError('The conversion receipt is incomplete or invalid.')
    kind = kind.lower()
    if sum(item['bytes'] for item in files) > max_bytes:
        raise ProcessingLimit('Conversion files exceed the verification size limit.')
    is_archive = receipt['filename'].lower().endswith('.zip')
    if not is_archive and (len(files) != 1 or receipt['filename'] != files[0]['name']):
        raise ValueError('The conversion receipt is incomplete or invalid.')
    stream.seek(0, 2)
    if stream.tell() > max_bytes:
        raise ProcessingLimit('Choose a conversion file of 512 MiB or less.')
    stream.seek(0)

    def check_file(source, expected):
        digest = hashlib.sha256()
        size = 0
        with tempfile.TemporaryDirectory(prefix='datakit-verify-conversion-') as directory:
            path = Path(directory) / f'output.{kind}'
            with path.open('xb') as copied:
                while True:
                    check_cancel()
                    chunk = source.read(1024 * 1024)
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > max_bytes:
                        raise ProcessingLimit('Conversion files exceed the verification size limit.')
                    digest.update(chunk)
                    copied.write(chunk)
            actual = digest.hexdigest()
            bytes_match = size == expected['bytes'] and actual == expected['sha256'].lower()
            structure = {'status': 'skipped'}
            if bytes_match:
                try:
                    output = {'rows': expected['rows'], 'columns': expected['columns'], 'settings': settings}
                    if 'field_schema' in expected:
                        output['fields'] = expected['field_schema']
                    parsed = _delivery_structure(path, kind, output, check_cancel)
                    structure = {'status': 'matched', **parsed}
                except (ProcessingLimit, InterruptedError, TimeoutError):
                    raise
                except (ValueError, TypeError, LookupError, UnicodeError, OSError, EOFError, SyntaxError, csv.Error,
                        RecursionError, zlib.error, ArrowException, InvalidFileException, pl.exceptions.PolarsError) as error:
                    structure = {'status': 'different', 'detail': str(error)}
            return {'name': expected['name'], 'matched': bytes_match and structure['status'] == 'matched',
                    'actual': {'bytes': size, 'sha256': actual}, 'structure': structure,
                    'expected': {'bytes': expected['bytes'], 'sha256': expected['sha256'].lower(),
                                 'rows': expected['rows'], 'columns': expected['columns']}}

    if not is_archive:
        checks = [check_file(stream, files[0])]
        missing, unexpected = [], []
    else:
        try:
            with zipfile.ZipFile(stream) as package:
                entries = package.infolist()
                if len(entries) > 500 or len({entry.filename for entry in entries}) != len(entries) or any(
                    entry.is_dir() or entry.flag_bits & 1 or stat.S_IFMT(entry.external_attr >> 16) not in (0, stat.S_IFREG)
                    or entry.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED) for entry in entries
                ):
                    raise ValueError('The conversion ZIP must contain at most 500 unique regular, unencrypted files.')
                if sum(entry.file_size for entry in entries) > max_bytes:
                    raise ProcessingLimit('Conversion files exceed the verification size limit.')
                members = {entry.filename: entry for entry in entries}
                expected_names = {item['name'] for item in files}
                missing = [item['name'] for item in files if item['name'] not in members]
                unexpected = [entry.filename for entry in entries if entry.filename not in expected_names]
                checks = []
                for expected in files:
                    if expected['name'] in members:
                        with package.open(members[expected['name']]) as source:
                            checks.append(check_file(source, expected))
        except (zipfile.BadZipFile, EOFError, zlib.error) as error:
            raise ValueError('The conversion ZIP is damaged or invalid.') from error
    return {'matched': not missing and not unexpected and all(item['matched'] for item in checks),
            'filename': receipt['filename'], 'files': checks, 'missing': missing, 'unexpected': unexpected}
