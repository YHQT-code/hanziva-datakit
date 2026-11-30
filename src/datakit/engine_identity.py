"""Identify the installed source snapshot and key processing dependencies."""

import hashlib
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
import platform
import re

from . import version_info


def _source_digest(root):
    digest = hashlib.sha256()
    for path in sorted(root.glob('*.py'), key=lambda item: item.name):
        name, data = path.name.encode('utf-8'), path.read_bytes()
        digest.update(len(name).to_bytes(4, 'big'))
        digest.update(name)
        digest.update(len(data).to_bytes(8, 'big'))
        digest.update(data)
    return digest.hexdigest()


def _identity():
    dependencies = {}
    for name in ('polars', 'duckdb', 'openpyxl', 'pyarrow', 'charset-normalizer'):
        try:
            dependencies[name] = version(name)
        except PackageNotFoundError:
            dependencies[name] = None
    try:
        digest = _source_digest(Path(__file__).parent)
    except OSError:
        digest = None
    return {'source_sha256': digest, 'python': platform.python_version(), 'dependencies': dependencies,
            'version_info': version_info()}


# Capture once at module load. This identifies files on disk, not code altered in memory.
ENGINE_IDENTITY = _identity()


def compare_engine_identity(recorded):
    current = ENGINE_IDENTITY
    if not isinstance(recorded, dict):
        recorded = None
    source = recorded.get('source_sha256') if recorded else None
    source_match = None
    if isinstance(source, str) and re.fullmatch(r'[0-9a-f]{64}', source) and current['source_sha256'] is not None:
        source_match = source == current['source_sha256']
    environment_match = None
    dependencies = recorded.get('dependencies') if recorded else None
    if (recorded and isinstance(recorded.get('python'), str) and isinstance(dependencies, dict)
            and all(isinstance(value, str) and value for value in current['dependencies'].values())
            and set(dependencies) == set(current['dependencies'])
            and all(isinstance(value, str) and value for value in dependencies.values())):
        environment_match = (recorded['python'] == current['python'] and dependencies == current['dependencies'])
    return {'recorded': recorded, 'current': current, 'source_match': source_match, 'environment_match': environment_match}
