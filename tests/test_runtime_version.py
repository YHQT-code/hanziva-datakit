import json
import os
from pathlib import Path
import subprocess
import sys

import pytest
import polars as pl
from fastapi.testclient import TestClient

from datakit import __version__, version_info
from datakit.api import create_app
from datakit.engine_identity import ENGINE_IDENTITY
from datakit.store import Workspace


def _import_copy(tmp_path, *, checkout, distribution):
    root = Path(__file__).resolve().parents[1]
    package_root = tmp_path / ('src' if checkout else 'installed')
    package = package_root / 'datakit'
    package.mkdir(parents=True)
    (package / '__init__.py').write_bytes((root / 'src/datakit/__init__.py').read_bytes())
    if checkout:
        (tmp_path / 'pyproject.toml').write_text('[project]\nname = "hanziva-datakit"\nversion = "1.2.3"\n', encoding='utf-8')
    script = f'''
import importlib.metadata as metadata
metadata.version = lambda name: {distribution!r}
import datakit, json
print(json.dumps(datakit.version_info()))
'''
    env = os.environ.copy()
    env['PYTHONPATH'] = str(package_root)
    env['PYTHONNOUSERSITE'] = '1'
    result = subprocess.run([sys.executable, '-c', script], cwd=tmp_path, env=env,
                            capture_output=True, text=True, check=True)
    return json.loads(result.stdout)


def test_checkout_version_does_not_inherit_stale_distribution_metadata(tmp_path):
    info = _import_copy(tmp_path, checkout=True, distribution='0.1.0')
    assert info == {'version': '1.2.3', 'origin': 'checkout', 'checkout_version': '1.2.3',
                    'distribution_version': '0.1.0', 'metadata_mismatch': True}


def test_installed_package_uses_its_distribution_metadata(tmp_path):
    info = _import_copy(tmp_path, checkout=False, distribution='2.3.4')
    assert info == {'version': '2.3.4', 'origin': 'distribution', 'checkout_version': None,
                    'distribution_version': '2.3.4', 'metadata_mismatch': False}


def test_version_details_preserve_existing_version_endpoint(tmp_path):
    root = tmp_path / 'workspace'
    dataset = Workspace(root).add('sample.csv', pl.DataFrame({'id': [1]}))
    with TestClient(create_app(root)) as client:
        assert client.get('/api/version').json() == {'version': __version__}
        assert client.get('/api/version-details').json() == version_info()
        report = client.post(f"/api/datasets/{dataset['id']}/quality", json={'revision': 0}).json()
        assert report['engine_version'] == __version__ and report['engine_origin'] == version_info()['origin']
    assert ENGINE_IDENTITY['version_info'] == version_info()


def test_benchmark_labels_the_engine_actually_running():
    from benchmarks.datakit_benchmark import environment

    details = environment()
    assert details['datakit'] == __version__ and details['datakit_origin'] == version_info()['origin']
    assert details['installed_metadata_version'] == version_info()['distribution_version']
    assert details['engine_source_sha256'] == ENGINE_IDENTITY['source_sha256']


def test_labs_build_still_rejects_mismatched_installed_metadata(tmp_path, monkeypatch):
    import apps.labs.build as build

    monkeypatch.setattr(build, 'version_info', lambda: {'distribution_version': '0.0.0'})
    monkeypatch.setattr(sys, 'argv', ['build', str(tmp_path / 'site')])
    with pytest.raises(SystemExit) as error:
        build.main()
    assert error.value.code == 2 and not (tmp_path / 'site').exists()


def test_labs_build_rejects_different_engine_with_same_version(tmp_path, monkeypatch):
    import apps.labs.build as build

    monkeypatch.setattr(build, 'version_info', lambda: {'distribution_version': build.__version__})
    monkeypatch.setattr(build, 'ENGINE_IDENTITY', {'source_sha256': '0' * 64})
    monkeypatch.setattr(sys, 'argv', ['build', str(tmp_path / 'site')])
    with pytest.raises(SystemExit) as error:
        build.main()
    assert error.value.code == 2 and not (tmp_path / 'site').exists()
