"""Write a pipeline result and its provenance as one checksummed delivery."""

import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
import zipfile
from contextlib import closing
from pathlib import Path

from . import __version__
from .files import BoundedOutput, _format, _sqlite, export_file


def json_digest(value):
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(payload.encode()).hexdigest()


def capture_input(path: Path, folder: Path):
    """Copy the bytes used for the run, including committed SQLite changes."""
    folder.mkdir()
    copy = folder / path.name
    if _format(path) == 'sqlite':
        with closing(_sqlite(path)) as source, closing(sqlite3.connect(copy)) as target:
            source.backup(target)
        kind = 'sqlite-backup'
    else:
        shutil.copyfile(path, copy)
        kind = 'file'
    with copy.open('rb') as stream:
        digest = hashlib.file_digest(stream, 'sha256').hexdigest()
    return copy, {'name': path.name, 'kind': kind, 'bytes': copy.stat().st_size, 'sha256': digest}


def pipeline_identity(config, *, original_sha256=None):
    template = {'schema_version': config.get('version', 1), 'configuration_sha256': json_digest(config)}
    if original_sha256 is not None:
        template['file_sha256'] = original_sha256
    rules = {'rules': config.get('rules'), 'weights': config.get('weights')}
    return {'template': template, 'quality_rules': {'configuration_sha256': json_digest(rules)}}


def write_delivery(destination, frame, settings, *, inputs, identity, result=None, max_bytes=None, check_cancel=None):
    """Publish one archive atomically without replacing any existing file."""
    destination = Path(destination)
    if destination.suffix.lower() != '.zip':
        raise ValueError('Delivery archive must use the .zip extension.')
    if os.path.lexists(destination):
        raise FileExistsError(f'Delivery already exists: {destination}')
    if check_cancel is None:
        def check_cancel():
            pass
    export_format = settings['format']
    fields = settings.get('fields') or frame.columns
    with tempfile.TemporaryDirectory(dir=destination.parent, prefix='.datakit-delivery-') as directory:
        root = Path(directory)
        output = root / f'result.{export_format}'
        export_file(frame, output, **settings, max_bytes=max_bytes)
        check_cancel()
        manifest = {
            'schema_version': 1, 'engine_version': __version__, 'inputs': inputs, **identity,
            'quality_gate': (result or {}).get('quality_gate'),
            'output': {
                'path': f'data/{output.name}', 'bytes': output.stat().st_size, 'rows': frame.height,
                'fields': [{'name': name, 'type': str(frame.schema[name])} for name in fields],
                'settings': settings,
            },
        }
        archive = root / 'delivery.zip'
        digest = hashlib.sha256()
        with archive.open('w+b') as target:
            bounded = target if max_bytes is None else BoundedOutput(target, max_bytes, 'Delivery ZIP exceeds the export size limit.')
            with zipfile.ZipFile(bounded, 'w', compression=zipfile.ZIP_DEFLATED) as package:
                with output.open('rb') as source, package.open(manifest['output']['path'], 'w', force_zip64=True) as member:
                    while chunk := source.read(1024 * 1024):
                        check_cancel()
                        digest.update(chunk)
                        member.write(chunk)
                manifest['output']['sha256'] = digest.hexdigest()
                package.writestr('manifest.json', json.dumps(manifest, ensure_ascii=False, indent=2, allow_nan=False) + '\n')
        check_cancel()
        if os.name == 'nt':
            os.rename(archive, destination)
        else:
            os.link(archive, destination)
    return manifest
