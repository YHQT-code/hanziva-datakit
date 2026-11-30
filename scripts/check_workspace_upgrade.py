"""Exercise a synthetic workspace upgrade and rollback using an existing wheel."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import tomllib

WORKER = r'''
import json, sqlite3, sys
from decimal import Decimal
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
import datakit
import polars as pl
from datakit.store import WORKSPACE_SCHEMA_VERSION, Workspace

action, workspace_path, backup_path, restored_path, identifier = sys.argv[1:]
workspace_path, backup_path, restored_path = map(Path, (workspace_path, backup_path, restored_path))
expected_amount = Decimal('99999999999999999999.99')

def verify(workspace, dataset_id, expected_status, expected_revision):
    frame = workspace.frame(dataset_id)
    assert frame['order_id'].to_list() == ['00125', '00126']
    assert frame['amount'][1] == expected_amount
    assert frame['status'].to_list() == expected_status
    dataset = workspace.get(dataset_id)
    assert dataset['revision'] == expected_revision and dataset['can_undo']
    assert workspace.history(dataset_id)['position'] == expected_revision
    return dataset

if action == 'create':
    workspace = Workspace(workspace_path)
    frame = pl.DataFrame({'order_id': ['00125', '00126'],
        'amount': pl.Series([Decimal('0.25'), expected_amount], dtype=pl.Decimal(precision=22, scale=2)),
        'status': ['pending', 'open']})
    dataset = workspace.add('synthetic-orders.csv', frame)
    frame = frame.with_columns(pl.Series('status', ['paid', 'open']))
    dataset = workspace.commit(dataset['id'], dataset['revision'], frame, {'op': 'synthetic-upgrade-check'})
    verify(workspace, dataset['id'], ['paid', 'open'], 1)
    backup = workspace.backup(backup_path)
    result = {'dataset': dataset['id'], 'revision': dataset['revision'], 'backup_sha256': backup['sha256']}
elif action == 'upgrade':
    workspace = Workspace(workspace_path)
    dataset = verify(workspace, identifier, ['paid', 'open'], 1)
    frame = workspace.frame(identifier).with_columns(pl.Series('status', ['paid', 'shipped']))
    dataset = workspace.commit(identifier, dataset['revision'], frame, {'op': 'synthetic-upgrade-check'})
    verify(workspace, identifier, ['paid', 'shipped'], 2)
    result = {'revision': dataset['revision']}
    if hasattr(Workspace, 'verify_backup'):
        upgraded_backup = workspace_path.parent / 'post-upgrade.zip'
        workspace.backup(upgraded_backup)
        verification = Workspace.verify_backup(upgraded_backup)
        if WORKSPACE_SCHEMA_VERSION >= 5:
            assert verification['recorded_snapshot_checksums'] == 1
            assert verification['unrecorded_snapshot_checksums'] == 2
        result['backup_verification'] = verification
elif action == 'restore':
    Workspace.restore(backup_path, restored_path)
    dataset = verify(Workspace(restored_path), identifier, ['paid', 'open'], 1)
    result = {'revision': dataset['revision']}
elif action == 'rollback':
    with sqlite3.connect(workspace_path / 'catalog.sqlite3') as catalog:
        live_schema = catalog.execute('PRAGMA user_version').fetchone()[0]
    refused_newer = None
    if live_schema > WORKSPACE_SCHEMA_VERSION:
        try:
            Workspace(workspace_path)
        except RuntimeError as error:
            if 'newer than' not in str(error):
                raise
            refused_newer = True
        else:
            raise RuntimeError('The old engine accepted a newer workspace schema.')
    rollback_path = restored_path.with_name('rollback-restored')
    Workspace.restore(backup_path, rollback_path)
    dataset = verify(Workspace(rollback_path), identifier, ['paid', 'open'], 1)
    result = {'revision': dataset['revision'], 'upgraded_schema': live_schema,
              'supported_schema': WORKSPACE_SCHEMA_VERSION, 'refused_newer_workspace': refused_newer}
else:
    raise ValueError('Unknown upgrade-check action.')
try:
    metadata_version = version('hanziva-datakit')
except PackageNotFoundError:
    metadata_version = None
print(json.dumps({'module': datakit.__file__, 'runtime_version': datakit.__version__, 'metadata_version': metadata_version, **result}))
'''


def wheel_digest(path: Path) -> str:
    checksum = path.with_name(path.name + '.sha256')
    fields = checksum.read_text(encoding='utf-8').strip().split()
    if len(fields) != 2 or fields[1].lstrip('*') != path.name or len(fields[0]) != 64:
        raise ValueError(f'Invalid wheel checksum file: {checksum.name}')
    digest = hashlib.sha256()
    with path.open('rb') as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b''):
            digest.update(chunk)
    if digest.hexdigest() != fields[0].lower():
        raise ValueError(f'Wheel checksum mismatch: {path.name}')
    return digest.hexdigest()


def run_worker(python: str, location: Path, action: str, root: Path, identifier: str = '') -> dict:
    env = os.environ.copy()
    env['PYTHONPATH'] = str(location)
    env['PYTHONNOUSERSITE'] = '1'
    env.pop('PYTHONOPTIMIZE', None)
    result = subprocess.run([python, '-c', WORKER, action, str(root / 'workspace'), str(root / 'pre-upgrade.zip'),
                             str(root / 'restored'), identifier], cwd=root, env=env, text=True,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=90)
    if result.returncode:
        raise RuntimeError(f'{action} failed: {result.stderr.strip()}')
    data = json.loads(result.stdout)
    expected = str(location / 'datakit' / '__init__.py')
    if data['module'] != expected:
        raise RuntimeError(f'{action} imported an unexpected DataKit module: {data["module"]}')
    return data


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--previous-wheel', type=Path, required=True, help='existing wheel with sibling .sha256')
    parser.add_argument('--candidate', type=Path, default=Path(__file__).resolve().parent.parent / 'src',
                        help='candidate source directory or wheel with sibling .sha256')
    parser.add_argument('--python', default=sys.executable, help='Python with existing DataKit dependencies')
    args = parser.parse_args()
    previous = args.previous_wheel.expanduser().resolve(strict=True)
    candidate = args.candidate.expanduser().resolve(strict=True)
    if previous.suffix != '.whl' or not previous.is_file():
        parser.error('The previous version must be an existing wheel.')
    if not ((candidate.is_file() and candidate.suffix == '.whl') or (candidate / 'datakit' / '__init__.py').is_file()):
        parser.error('The candidate must be a wheel or a source directory containing datakit.')
    try:
        previous_sha = wheel_digest(previous)
        candidate_sha = wheel_digest(candidate) if candidate.is_file() else None
        project_file = candidate.parent / 'pyproject.toml' if candidate.is_dir() else None
        candidate_project_version = None
        if project_file and project_file.is_file():
            with project_file.open('rb') as stream:
                candidate_project_version = tomllib.load(stream)['project']['version']
        with tempfile.TemporaryDirectory(prefix='datakit-upgrade-check-') as temporary:
            root = Path(temporary)
            created = run_worker(args.python, previous, 'create', root)
            identifier = created['dataset']
            with (root / 'pre-upgrade.zip').open('rb') as source:
                if hashlib.file_digest(source, 'sha256').hexdigest() != created['backup_sha256']:
                    raise RuntimeError('The pre-upgrade backup checksum changed before restoration.')
            upgraded = run_worker(args.python, candidate, 'upgrade', root, identifier)
            restored = run_worker(args.python, candidate, 'restore', root, identifier)
            rolled_back = run_worker(args.python, previous, 'rollback', root, identifier)
            entries = list(root.rglob('*'))
            cleanup = {'files': sum(item.is_file() for item in entries),
                       'directories': 1 + sum(item.is_dir() for item in entries),
                       'bytes': sum(item.stat().st_size for item in entries if item.is_file())}
        print(json.dumps({'status': 'passed', 'scope': 'synthetic workspace API; no installer, browser, screen reader or platform matrix',
                          'previous_wheel_sha256': previous_sha, 'candidate_wheel_sha256': candidate_sha,
                          'candidate_project_version': candidate_project_version,
                          'candidate_metadata_matches_project': (upgraded['metadata_version'] == candidate_project_version
                                                                if candidate_project_version is not None else None),
                          'previous': created, 'candidate': upgraded, 'restored': restored, 'rollback': rolled_back,
                          'cleanup': cleanup}, ensure_ascii=False, indent=2))
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        parser.exit(1, f'Workspace upgrade check failed: {error}\n')


if __name__ == '__main__':
    main()
