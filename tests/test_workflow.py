from hashlib import sha256
from contextlib import closing
from decimal import Decimal
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
import json
import sqlite3
import subprocess
import sys
from zipfile import ZipFile

import polars as pl
import pytest
from openpyxl import Workbook, load_workbook
from fastapi.testclient import TestClient
from typer.testing import CliRunner

import datakit.api as api_module
from datakit.analytics import analyze, diff as compare_frames, iter_diff_changes, quality_issue_rows, validate as validate_frame
from datakit.api import create_app
from datakit.cleaning import transform
from datakit.cli import app, read_input
from datakit.duplicate_review import review_duplicate_group
from datakit.files import export_file, read_file
from datakit.pipeline import run_pipeline
from datakit.store import Workspace, page

CSV = b"id;city;quantity\n1; Paris ;4\n2;Lyon;\n3;Paris;9\n"


def test_snapshot_identity_compares_windows_path_and_handle_ctime_separately(monkeypatch):
    path = SimpleNamespace(st_dev=1, st_ino=2, st_size=100, st_mtime_ns=3, st_ctime_ns=4)
    descriptor = SimpleNamespace(st_dev=1, st_ino=2, st_size=100, st_mtime_ns=3, st_ctime_ns=5)
    with monkeypatch.context() as context:
        context.setattr('datakit.store.os.name', 'nt')
        assert Workspace._snapshot_matches_open_file(path, descriptor)
        descriptor.st_size += 1
        assert not Workspace._snapshot_matches_open_file(path, descriptor)
    descriptor.st_size -= 1
    with monkeypatch.context() as context:
        context.setattr('datakit.store.os.name', 'posix')
        assert not Workspace._snapshot_matches_open_file(path, descriptor)


def test_cli_comparison_does_not_depend_on_web_api(tmp_path):
    previous, current = tmp_path / 'previous.csv', tmp_path / 'current.csv'
    previous.write_text('id,quantity\n1,2\n')
    current.write_text('id,quantity\n1,3\n')
    script = '''
import json, sys
sys.modules['datakit.api'] = None
from typer.testing import CliRunner
from datakit.cli import app
result = CliRunner().invoke(app, ['diff', sys.argv[1], sys.argv[2], '--key', 'id'])
assert result.exit_code == 0, result.output
assert json.loads(result.output)['modified'] == 1
'''
    result = subprocess.run([sys.executable, '-c', script, str(previous), str(current)],
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr


def test_cli_serve_loads_the_workbench_when_requested(tmp_path, monkeypatch):
    import uvicorn
    sentinel = object()
    calls = []
    monkeypatch.setattr(api_module, 'create_app', lambda workspace, **options: calls.append((workspace, options)) or sentinel)
    monkeypatch.setattr(uvicorn, 'run', lambda target, **options: calls.append((target, options)))
    result = CliRunner().invoke(app, ['serve', '--workspace', str(tmp_path), '--port', '19265'])
    assert result.exit_code == 0, result.output
    assert calls == [(tmp_path, {'migration_backup_dir': None}), (sentinel, {'host': '127.0.0.1', 'port': 19265, 'proxy_headers': False})]
    calls.clear()
    result = CliRunner().invoke(app, ['serve', '--workspace', str(tmp_path), '--migration-backup-dir', str(tmp_path.parent)])
    assert result.exit_code == 0 and calls[0] == (tmp_path, {'migration_backup_dir': tmp_path.parent})


def test_engine_identity_distinguishes_source_environment_and_legacy_receipts():
    from datakit.engine_identity import ENGINE_IDENTITY, compare_engine_identity
    assert compare_engine_identity(None)['source_match'] is None
    assert compare_engine_identity(None)['environment_match'] is None
    identity = compare_engine_identity(ENGINE_IDENTITY)
    assert identity['source_match'] is True and identity['environment_match'] is True
    changed_source = ENGINE_IDENTITY | {'source_sha256': 'f' * 64}
    assert compare_engine_identity(changed_source)['source_match'] is False
    changed_environment = ENGINE_IDENTITY | {'python': '0.0.0'}
    assert compare_engine_identity(changed_environment)['environment_match'] is False


def test_bundled_order_example_matches_documented_files(tmp_path):
    examples = Path(__file__).resolve().parents[1] / 'examples'
    with TestClient(create_app(tmp_path / 'workspace')) as client:
        for name in ('import_edge_cases.csv', 'import_edge_cases.pipeline.json'):
            response = client.get('/api/examples/seven-orders/' + name)
            assert response.status_code == 200
            assert response.content == (examples / name).read_bytes()
        assert client.get('/api/examples/seven-orders/unlisted.json').status_code == 404


def test_order_exercise_preserves_record_identity_after_reordering(tmp_path):
    examples = Path(__file__).resolve().parents[1] / 'examples'
    template = examples / 'import_edge_cases.pipeline.json'
    config = json.loads(template.read_text(encoding='utf-8'))
    original = examples / 'import_edge_cases.csv'
    records = original.read_bytes().splitlines(keepends=True)
    records[3], records[4] = records[4], records[3]
    reordered = tmp_path / 'reordered.csv'
    reordered.write_bytes(b''.join(records))
    frame, summary = run_pipeline(read_input(reordered, config['input_options']), config)
    assert summary['quality_gate']['passed']
    edits = [step['stats']['edit_by_key'] for step in summary['report']['steps']]
    assert [(edit['match'], edit['record'], edit['before']) for edit in edits] == [
        ({'order_id': '00125'}, 4, None), ({'order_id': '00125'}, 4, None),
    ]
    assert frame.filter(pl.col('order_id') == '00125').get_column('amount').item() == Decimal('0.25')
    assert frame.filter(pl.col('order_id') == '00125').get_column('event_date').item().isoformat() == '2026-11-03'
    assert frame.filter(pl.col('order_id') == '00126').get_column('amount').item() == Decimal('99999999999999999999.99')

    output = tmp_path / 'cleaned.parquet'
    cli = CliRunner().invoke(app, ['run', str(template), '--input', str(reordered), '--output', str(output)])
    assert cli.exit_code == 0, cli.output
    assert pl.read_parquet(output).equals(frame)


def test_order_exercise_conflicts_stop_before_saving(tmp_path):
    examples = Path(__file__).resolve().parents[1] / 'examples'
    template = examples / 'import_edge_cases.pipeline.json'
    config = json.loads(template.read_text(encoding='utf-8'))
    original = examples / 'import_edge_cases.csv'
    frame = read_input(original, config['input_options'])
    target = frame.filter(pl.col('order_id') == '00125')
    with pytest.raises(ValueError, match=r"Step 1: .*00125.*Found 2"):
        run_pipeline(pl.concat([frame, target]), config)
    with pytest.raises(ValueError, match=r"Step 1: .*00125.*Found 0"):
        run_pipeline(frame.filter(pl.col('order_id') != '00125'), config)
    with pytest.raises(ValueError, match=r"Step 1: .*type of 'order_id'"):
        run_pipeline(frame.with_columns(pl.col('order_id').cast(pl.Int64)), config)

    conflicting = tmp_path / 'conflicting.csv'
    conflicting.write_bytes(original.read_bytes().replace(b'not-a-date', b'2026-11-30'))
    output = tmp_path / 'must-not-exist.parquet'
    cli = CliRunner().invoke(app, ['run', str(template), '--input', str(conflicting), '--output', str(output)])
    assert cli.exit_code != 0 and "Step 2: Edit by key found an unexpected old value" in cli.output, cli.output
    assert not output.exists()

    with TestClient(create_app(tmp_path / 'workspace')) as client:
        staged = client.post('/api/uploads', files={'file': (conflicting.name, conflicting.read_bytes())}).json()
        item = client.post(f"/api/uploads/{staged['token']}/commit", json={'column_types': config['input_options']['column_types'], 'accept_invalid': True}).json()
        preview = client.post(f"/api/datasets/{item['id']}/pipeline", json={'steps': config['steps'], 'revision': 0})
        assert preview.status_code == 400 and "Step 2" in preview.text, preview.text
        retained, = client.get('/api/datasets').json()
        assert retained['id'] == item['id'] and retained['revision'] == 0


def test_reviewed_monthly_order_decision_survives_shuffle_and_blocks_changed_candidates():
    base = Path(__file__).resolve().parents[1] / 'examples'
    config = json.loads((base / 'monthly_reconciliation.pipeline.json').read_text(encoding='utf-8'))
    frame = read_input(base / config['input'], config['input_options'])
    keep = config['steps'][0]['decisions'][0]
    reviewed = review_duplicate_group(frame, ['order_id'])['group']
    assert reviewed['group_sha256'] == keep['group_sha256']
    assert reviewed['candidates'][1]['row_sha256'] == keep['keep_sha256']

    def customers(step):
        return read_input(base / step['source'], step['input_options'], selection=step['selection'])

    shuffled = frame[[0, 1, 3, 2, 4]]
    result, details = run_pipeline(shuffled, config, customers)
    assert details['quality_gate']['passed'] and result.height == 4
    retained = result.filter(pl.col('order_id') == '00124').row(0, named=True)
    assert retained['status'] == 'paid' and retained['amount'] == Decimal('50.01')
    assert details['report']['steps'][0]['stats']['retained_examples'][0]['reason'] == keep['reason']
    changed = shuffled.with_columns(
        pl.when(pl.col('status') == 'pending').then(pl.lit('review')).otherwise(pl.col('status')).alias('status')
    )
    with pytest.raises(ValueError, match='duplicate|Duplicate'):
        run_pipeline(changed, config, customers)
    with pytest.raises(ValueError, match='approved duplicate groups are no longer present'):
        run_pipeline(shuffled[[0, 1, 2, 4]], config, customers)


def test_duplicate_review_keeps_selected_identical_occurrence_and_rejects_ambiguous_rules(tmp_path):
    frame = pl.DataFrame({'id': ['001', '001', '001'], 'status': ['paid', 'paid', 'pending']})
    group = review_duplicate_group(frame, ['id'], offset=1, limit=1)['group']
    candidate, = group['candidates']
    assert candidate['record'] == 2 and candidate['occurrence'] == 2 and candidate['identical_count'] == 2
    decision = {'group_sha256': group['group_sha256'], 'keep_sha256': candidate['row_sha256'],
                'keep_occurrence': 2, 'reason': 'checked against source'}
    step = {'op': 'deduplicate', 'keys': ['id'], 'method': 'reviewed_occurrence', 'decisions': [decision]}
    result, report = transform(frame, step)
    assert result.height == 1 and report['stats']['retained_examples'][0]['record'] == 2
    assert [item['source_row'] for item in report['removed_examples']] == [1, 3]
    pipeline_result, details = run_pipeline(frame, {'version': 1, 'steps': [step]})
    assert pipeline_result.equals(result) and details['report']['steps'][0]['stats']['retained_examples'][0]['record'] == 2
    with pytest.raises(ValueError, match='positive identical-record occurrence'):
        transform(frame, step | {'decisions': [decision | {'keep_occurrence': True}]})
    with pytest.raises(ValueError, match='occurrence.*no longer present'):
        transform(frame, step | {'decisions': [decision | {'keep_occurrence': 3}]})
    with pytest.raises(ValueError, match='Use reviewed_occurrence'):
        transform(frame, step | {'method': 'reviewed'})
    legacy = {key: value for key, value in decision.items() if key != 'keep_occurrence'}
    assert transform(frame, step | {'method': 'reviewed', 'decisions': [legacy]})[1]['stats']['retained_examples'][0]['record'] == 1
    root = tmp_path / 'workspace'
    dataset = Workspace(root).add('orders.csv', frame)
    with TestClient(create_app(root)) as client:
        preview = payload(client.post(f"/api/datasets/{dataset['id']}/duplicate-review", json={
            'revision': 0, 'keys': ['id'], 'offset': 1,
        }))
        assert preview['group']['candidates'][0]['occurrence'] == 2
        result = payload(client.post(f"/api/datasets/{dataset['id']}/clean", json={'revision': 0, 'step': step}))
        assert result['report']['stats']['retained_examples'][0]['record'] == 2


def test_duplicate_decision_export_covers_all_groups_and_rejects_incomplete_review(tmp_path):
    frame = pl.DataFrame({'id': [f'{index:03}' for index in range(7) for _ in range(2)],
                          'status': ['paid', 'pending'] * 7})
    decisions = []
    for index in range(7):
        group = review_duplicate_group(frame, ['id'], group=index)['group']
        chosen = group['candidates'][index % 2]
        decisions.append({'group_sha256': group['group_sha256'], 'keep_sha256': chosen['row_sha256'],
                          'keep_occurrence': chosen['occurrence'], 'reason': f'approval {index}'})
    root = tmp_path / 'workspace'
    dataset = Workspace(root).add('orders.csv', frame)
    options = {'revision': 0, 'keys': ['id'], 'method': 'reviewed_occurrence', 'decisions': decisions}
    with TestClient(create_app(root)) as client:
        endpoint = f"/api/datasets/{dataset['id']}/duplicate-review/export"
        response = client.post(endpoint, json=options)
        assert response.is_success
        records = [json.loads(line) for line in response.text.splitlines()]
        assert len(records) == 14 and {item['key']['id'] for item in records} == {f'{index:03}' for index in range(7)}
        assert all(item['dataset'] == {'id': dataset['id'], 'name': 'orders.csv', 'revision': 0} for item in records)
        assert all(item['key_types'] == {'id': 'String'} for item in records)
        assert [item['input_record'] for item in records if item['decision'] == 'keep'] == [1, 4, 5, 8, 9, 12, 13]
        assert records[-1]['reason'] == 'approval 6' and len(records[-1]['row_sha256']) == 64
        incomplete = client.post(endpoint, json=options | {'decisions': decisions[:-1], 'delivery': 'download'})
        assert incomplete.status_code == 400 and 'need review' in incomplete.json()['detail']
        assert 'download_token' not in incomplete.json()
        workspace = Workspace(root)
        workspace.commit(dataset['id'], 0, frame, {'op': 'edit'})
        assert client.post(endpoint, json=options).status_code == 409


def test_duplicate_decisions_can_be_recovered_from_retained_cleaning_input(tmp_path):
    frame = pl.DataFrame({'id': ['001', '001', '002'], 'status': ['paid', 'pending', 'paid']})
    group = review_duplicate_group(frame, ['id'])['group']
    choice = group['candidates'][1]
    decision = {'group_sha256': group['group_sha256'], 'keep_sha256': choice['row_sha256'],
                'keep_occurrence': choice['occurrence'], 'reason': 'confirmed with customer'}
    step = {'op': 'deduplicate', 'keys': ['id'], 'method': 'reviewed_occurrence', 'decisions': [decision]}
    root = tmp_path / 'workspace'
    dataset = Workspace(root).add('orders.csv', frame)
    base = f"/api/datasets/{dataset['id']}"
    with TestClient(create_app(root)) as client:
        preview = payload(client.post(base + '/clean', json={'revision': 0, 'step': step}))
        applied = payload(client.post(base + '/clean', json={'revision': 0, 'step': step, 'preview': False,
                          'input_versions': preview['input_versions'], 'preview_token': preview['preview_token']}))['dataset']
        undo = payload(client.post(base + '/history/undo', json={'revision': applied['revision']}))
        current = payload(client.post(base + '/history/redo', json={'revision': undo['revision']}))
        endpoint = base + '/history/1/duplicate-review/export'
        assert client.post(endpoint, json={'revision': applied['revision']}).status_code == 409
        response = client.post(endpoint, json={'revision': current['revision']})
        assert response.is_success
        records = [json.loads(line) for line in response.text.splitlines()]
        assert [(item['input_record'], item['decision'], item['reason']) for item in records] == [
            (1, 'remove', 'confirmed with customer'), (2, 'keep', 'confirmed with customer')]
        assert all(item['dataset']['input_snapshot_position'] == 0 and item['dataset']['decision_snapshot_position'] == 1
                   and item['dataset']['current_revision'] == current['revision'] for item in records)
        assert all(len(item['dataset']['input_snapshot_sha256']) == 64 for item in records)
        assert client.post(base + '/history/0/duplicate-review/export', json={'revision': current['revision']}).status_code == 400
        options = {'dataset_id': dataset['id'], 'keep_undo': 0}
        cleanup = payload(client.post('/api/workspace/history/cleanup/preview', json=options))
        assert cleanup['affected_review_count'] == 1
        assert cleanup['affected_reviews'] == [{'dataset_id': dataset['id'], 'dataset_name': 'orders.csv',
            'history_position': 1, 'pipeline_step': None, 'affected_inputs': ['orders.csv']}]
        payload(client.post('/api/workspace/history/cleanup', json=options | {'preview_token': cleanup['preview_token']}))
        unavailable = client.post(endpoint, json={'revision': current['revision']})
        assert unavailable.status_code == 400 and 'input snapshot' in unavailable.json()['detail']


def test_pipeline_duplicate_decisions_recover_from_recorded_secondary_snapshot(tmp_path):
    root = tmp_path / 'workspace'
    workspace = Workspace(root)
    orders = workspace.add('orders.csv', pl.DataFrame({'order_id': ['001', '001', '002'],
        'customer_id': ['c1', 'c1', 'c2'], 'status': ['paid', 'pending', 'paid']}))
    customers = workspace.add('customers.csv', pl.DataFrame({'customer_id': ['c1', 'c2'], 'name': ['Alice', 'Bob']}))
    join = {'op': 'join', 'keys': ['customer_id'], 'other_id': customers['id'], 'how': 'left'}
    joined, _ = transform(workspace.frame(orders['id']), join, workspace.frame(customers['id']))
    group = review_duplicate_group(joined, ['order_id'])['group']
    chosen = group['candidates'][1]
    decision = {'group_sha256': group['group_sha256'], 'keep_sha256': chosen['row_sha256'],
                'keep_occurrence': chosen['occurrence'], 'reason': 'confirmed'}
    review = {'op': 'deduplicate', 'keys': ['order_id'], 'method': 'reviewed_occurrence', 'decisions': [decision]}
    base = f"/api/datasets/{orders['id']}"
    options = {'revision': 0, 'steps': [join, review], 'options': {'version': 1, 'profile': False}}
    with TestClient(create_app(root)) as client:
        preview = payload(client.post(base + '/pipeline', json=options))
        task = payload(client.post(base + '/pipeline', json=options | {'preview': False,
            'input_versions': preview['input_versions'], 'preview_token': preview['preview_token']}))
        for _ in range(100):
            task = payload(client.get('/api/pipeline-jobs/' + task['id']))
            if task['state'] in {'succeeded', 'failed', 'cancelled'}:
                break
            import time as time_module
            time_module.sleep(.01)
        assert task['state'] == 'succeeded', task
        current = task['result']['dataset']
        workspace.commit(customers['id'], 0, pl.DataFrame({'customer_id': ['c1', 'c2'], 'name': ['Changed', 'Bob']}), {'op': 'edit'})

    endpoint = base + '/history/1/duplicate-review/export'
    with TestClient(create_app(root)) as client:
        response = client.post(endpoint, json={'revision': current['revision'], 'pipeline_step': 2})
        assert response.is_success, response.text
        records = [json.loads(line) for line in response.text.splitlines()]
        assert [(item['input_record'], item['decision'], item['reason']) for item in records] == [(1, 'remove', 'confirmed'), (2, 'keep', 'confirmed')]
        assert all(item['dataset']['pipeline_step'] == 2 for item in records)
        assert [(item['id'], item['revision']) for item in records[0]['dataset']['pipeline_inputs']] == [(orders['id'], 0), (customers['id'], 0)]
        with sqlite3.connect(root / 'catalog.sqlite3') as db:
            original = db.execute('SELECT step FROM versions WHERE dataset=? AND position=1', (orders['id'],)).fetchone()[0]
            altered = json.loads(original)
            altered['_replay']['review_reports']['2']['sha256'] = '0' * 64
            db.execute('UPDATE versions SET step=? WHERE dataset=? AND position=1', (json.dumps(altered), orders['id']))
        mismatch = client.post(endpoint, json={'revision': current['revision'], 'pipeline_step': 2, 'delivery': 'download'})
        assert mismatch.status_code == 400 and 'differ' in mismatch.json()['detail'] and 'download_token' not in mismatch.json()
        del altered['_replay']['review_reports']
        with sqlite3.connect(root / 'catalog.sqlite3') as db:
            db.execute('UPDATE versions SET step=? WHERE dataset=? AND position=1', (json.dumps(altered), orders['id']))
        old_run = client.post(endpoint, json={'revision': current['revision'], 'pipeline_step': 2})
        assert old_run.status_code == 400 and 'did not record' in old_run.json()['detail']
        cleanup_options = {'dataset_id': customers['id'], 'keep_undo': 0}
        preview = payload(client.post('/api/workspace/history/cleanup/preview', json=cleanup_options))
        assert preview['affected_review_count'] == 0
        with sqlite3.connect(root / 'catalog.sqlite3') as db:
            db.execute('UPDATE versions SET step=? WHERE dataset=? AND position=1', (original, orders['id']))
        assert client.post('/api/workspace/history/cleanup', json=cleanup_options | {'preview_token': preview['preview_token']}).status_code == 409
        preview = payload(client.post('/api/workspace/history/cleanup/preview', json=cleanup_options))
        assert preview['affected_review_count'] == 1
        assert preview['affected_reviews'] == [{'dataset_id': orders['id'], 'dataset_name': 'orders.csv',
            'history_position': 1, 'pipeline_step': 2, 'affected_inputs': ['customers.csv']}]
        payload(client.post('/api/workspace/history/cleanup', json=cleanup_options | {'preview_token': preview['preview_token']}))
        missing = client.post(endpoint, json={'revision': current['revision'], 'pipeline_step': 2})
        assert missing.status_code == 400 and 'snapshot' in missing.json()['detail']


def test_original_cell_review_preserves_line_identity_after_edits(tmp_path):
    base = Path(__file__).resolve().parents[1] / 'examples'
    source = base / 'import_edge_cases.csv'
    config = json.loads((base / 'import_edge_cases.pipeline.json').read_text(encoding='utf-8'))
    root = tmp_path / 'workspace'
    with TestClient(create_app(root)) as client:
        staged = payload(client.post('/api/uploads', files={'file': (source.name, source.read_bytes())}))
        dataset = payload(client.post(f"/api/uploads/{staged['token']}/commit", json=config['input_options'] | {'accept_invalid': True}))
        path = f"/api/datasets/{dataset['id']}"
        step = {'op': 'edit', 'row': 2, 'column': 'amount', 'value': '0.25'}
        preview = payload(client.post(path + '/clean', json={'step': step, 'revision': 0}))
        edited = payload(client.post(path + '/clean', json={'step': step, 'revision': 0, 'preview': False,
            'preview_token': preview['preview_token'], 'input_versions': preview['input_versions']}))['dataset']
        Workspace(root).prune_history(0, dataset['id'], lambda versions: None)

        def original(content, *, row=2, field='amount', revision=edited['revision']):
            return client.post(path + '/source-cell', data={'revision': revision, 'row': row, 'field': field},
                               files={'file': (source.name, content)})

        review = payload(original(source.read_bytes()))
        assert review['raw'] == 'not-a-number' and review['parsed'] is None
        assert review['location'] == {'line_start': 4, 'line_end': 4}
        assert original(source.read_bytes() + b'\n').status_code == 400
        assert original(source.read_bytes(), revision=0).status_code == 409
        step = {'op': 'deduplicate', 'keys': ['order_id'], 'method': 'first'}
        preview = payload(client.post(path + '/clean', json={'step': step, 'revision': edited['revision']}))
        # A row-changing operation requires key-based matching even if this particular
        # input happens to contain no duplicates.
        if preview['report']['affected'] == 0:
            step = {'op': 'drop_missing', 'columns': ['event_date'], 'method': 'any'}
            preview = payload(client.post(path + '/clean', json={'step': step, 'revision': edited['revision']}))
        changed = payload(client.post(path + '/clean', json={'step': step, 'revision': edited['revision'], 'preview': False,
            'preview_token': preview['preview_token'], 'input_versions': preview['input_versions']}))['dataset']
        assert original(source.read_bytes(), revision=changed['revision']).status_code == 400


def test_original_cell_review_multiline_csv_and_excel(tmp_path):
    root = tmp_path / 'workspace'
    csv_data = b'id,description\n001,"first\nsecond"\n002,""\n'
    workbook = Workbook()
    workbook.active.title = 'Orders'
    workbook.active.append(['id', 'amount'])
    workbook.active.append(['001', 'bad-number'])
    stream = BytesIO()
    workbook.save(stream)
    with TestClient(create_app(root)) as client:
        for name, contents, settings, field, expected, location in [
            ('orders.csv', csv_data, {'column_types': {'id': 'text'}}, 'description', 'first\nsecond',
             {'line_start': 2, 'line_end': 3}),
            ('orders.xlsx', stream.getvalue(), {'selection': 'Orders', 'column_types': {'amount': 'decimal'}, 'accept_invalid': True},
             'amount', 'bad-number', {'worksheet': 'Orders', 'worksheet_row': 2}),
        ]:
            staged = payload(client.post('/api/uploads', files={'file': (name, contents)}))
            if settings.get('accept_invalid'):
                denied = client.post(f"/api/uploads/{staged['token']}/commit", json={key: value for key, value in settings.items() if key != 'accept_invalid'})
                assert denied.status_code == 400 and 'will become null' in denied.json()['detail']
            dataset = payload(client.post(f"/api/uploads/{staged['token']}/commit", json=settings))
            response = client.post(f"/api/datasets/{dataset['id']}/source-cell",
                data={'revision': 0, 'row': 0, 'field': field}, files={'file': (name, contents)})
            review = payload(response)
            assert review['raw'] == expected and review['location'] == location
            if name.endswith('.xlsx'):
                assert review['parsed'] is None


def test_xlsx_formulas_require_explicit_cached_value_acceptance(tmp_path):
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = 'Orders'
    sheet.append([f'field_{i}' for i in range(30)])
    sheet.append([1] * 26 + ['=1+2', '=5+6', '=literal text', 1])
    sheet['AC2'].data_type = 's'  # A literal string that resembles a formula.
    source = BytesIO()
    workbook.save(source)
    rewritten = BytesIO()
    with ZipFile(BytesIO(source.getvalue())) as original, ZipFile(rewritten, 'w') as target:
        for info in original.infolist():
            data = original.read(info.filename)
            if info.filename == 'xl/worksheets/sheet1.xml':
                assert b'<f>1+2</f><v />' in data
                data = data.replace(b'<f>1+2</f><v />', b'<f>1+2</f><v>3</v>')
            target.writestr(info, data)
    contents = rewritten.getvalue()
    path = tmp_path / 'formulas.xlsx'
    path.write_bytes(contents)
    with pytest.raises(ValueError, match='Excel formulas use cached values'):
        read_file(path, selection='Orders')
    warnings = []
    frame = read_file(path, selection='Orders', warnings=warnings)
    formula_warnings = [warning for warning in warnings if warning['kind'] == 'xlsx_formula_cache']
    assert [(warning['column'], warning['count'], warning['missing_cache_count']) for warning in formula_warnings] == [
        ('field_26', 1, 0), ('field_27', 1, 1)]
    assert frame['field_26'][0] == 3 and frame['field_27'][0] is None and frame['field_28'][0] == '=literal text'
    runner = CliRunner()
    denied = runner.invoke(app, ['profile', str(path), '--selection', 'Orders'])
    assert denied.exit_code == 2 and 'xlsx_formula_cache' in denied.stderr
    accepted = runner.invoke(app, ['profile', str(path), '--selection', 'Orders', '--allow-invalid'])
    assert accepted.exit_code == 0 and any(item['kind'] == 'xlsx_formula_cache' for item in json.loads(accepted.stdout)['import_diagnostics'])
    root = tmp_path / 'workspace'
    with TestClient(create_app(root)) as client:
        staged = payload(client.post('/api/uploads', files={'file': (path.name, contents)}))
        endpoint = '/api/uploads/' + staged['token']
        preview = payload(client.post(endpoint + '/preview', json={'selection': 'Orders'}))
        assert preview['formula_count'] == 2 and preview['formula_missing_cache_count'] == 1
        assert preview['flagged_fields'] == 2  # Formula fields are outside the first preview page.
        assert client.post(endpoint + '/commit', json={'selection': 'Orders'}).status_code == 400
        options = {'selections': ['Orders'], 'selection': 'Orders', 'column_types_by_selection': {}}
        denied_sheet = payload(client.post(endpoint + '/commit-sheets?keep_staged=true', json=options))
        assert not denied_sheet['datasets'] and len(denied_sheet['failures']) == 1
        accepted_sheet = payload(client.post(endpoint + '/commit-sheets', json=options | {'accept_formula_cache': True}))
        dataset, = accepted_sheet['datasets']
        provenance = Workspace(root).import_source_for_snapshot(dataset['id'], 0, 0)
        assert provenance['formula_cache_accepted'] is True


def test_xlsx_error_cells_are_distinct_from_text_and_require_separate_acceptance(tmp_path):
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = 'Orders'
    sheet.append(['id', 'amount', 'error', 'literal'])
    sheet.append([1, '=1/0', '#N/A', '#N/A'])
    sheet['D2'].data_type = 's'
    source = BytesIO()
    workbook.save(source)
    rewritten = BytesIO()
    with ZipFile(BytesIO(source.getvalue())) as original, ZipFile(rewritten, 'w') as target:
        for info in original.infolist():
            data = original.read(info.filename)
            if info.filename == 'xl/worksheets/sheet1.xml':
                formula = b'<c r="B2"><f>1/0</f><v /></c>'
                assert formula in data
                data = data.replace(formula, b'<c r="B2" t="e"><f>1/0</f><v>#DIV/0!</v></c>')
            target.writestr(info, data)
    contents = rewritten.getvalue()
    path = tmp_path / 'errors.xlsx'
    path.write_bytes(contents)
    warnings, diagnostics = [], []
    frame = read_file(path, selection='Orders', column_types={'amount': 'decimal'}, warnings=warnings, diagnostics=diagnostics)
    assert frame['amount'][0] is None and frame['error'][0] == '#N/A' and frame['literal'][0] == '#N/A'
    findings = [note for note in warnings if note['kind'] == 'xlsx_error_cell']
    assert {note['column']: note['examples'][0]['error'] for note in findings} == {'amount': '#DIV/0!', 'error': '#N/A'}
    assert next(note for note in diagnostics if note['column'] == 'amount')['invalid_count'] == 1
    root = tmp_path / 'workspace'
    with TestClient(create_app(root)) as client:
        staged = payload(client.post('/api/uploads', files={'file': (path.name, contents)}))
        endpoint = '/api/uploads/' + staged['token']
        options = {'selection': 'Orders', 'column_types': {'amount': 'decimal'}}
        preview = payload(client.post(endpoint + '/preview', json=options))
        assert preview['formula_count'] == 1 and preview['xlsx_error_cell_count'] == 2
        assert client.post(endpoint + '/commit', json=options | {'accept_formula_cache': True}).status_code == 400
        assert client.post(endpoint + '/commit', json=options | {'accept_xlsx_errors': True}).status_code == 400
        denied = client.post(endpoint + '/commit', json=options | {'accept_formula_cache': True, 'accept_xlsx_errors': True})
        assert denied.status_code == 400 and 'will become null' in denied.json()['detail']
        dataset = payload(client.post(endpoint + '/commit', json=options | {'accept_formula_cache': True, 'accept_xlsx_errors': True, 'accept_invalid': True}))
        provenance = Workspace(root).import_source_for_snapshot(dataset['id'], 0, 0)
        assert provenance['formula_cache_accepted'] and provenance['xlsx_errors_accepted'] and provenance['invalid_values_accepted']
        kinds = {item['kind'] for item in provenance['accepted_import_findings']['items']}
        assert kinds == {'invalid_conversion', 'xlsx_formula_cache', 'xlsx_error_cell'}


def test_xlsx_sparse_rows_keep_physical_positions_and_dates(tmp_path):
    from datetime import date
    from datakit.files import original_source_cell

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = 'Orders'
    sheet.append(['id', 'event_date', 'value'])
    sheet.append([1, date(2026, 1, 2), 7])
    sheet.cell(row=4, column=1, value=2)
    sheet.cell(row=4, column=2, value=date(2026, 2, 3))
    sheet.cell(row=4, column=3, value=8)
    path = tmp_path / 'sparse.xlsx'
    workbook.save(path)
    frame = read_file(path, selection='Orders')
    assert frame['id'].to_list() == [1, None, 2]
    assert frame['event_date'][2].date() == date(2026, 2, 3)
    raw, location = original_source_cell(path, {'format': 'xlsx', 'selection': 'Orders'}, frame, 2, 'event_date')
    assert raw.date() == date(2026, 2, 3) and location == {'worksheet': 'Orders', 'worksheet_row': 4}


def test_quality_coverage_records_scanned_fields_rules_and_effective_weights():
    source = pl.DataFrame({'id': ['001', '002'], 'amount': [1.0, 2.0], 'note': ['x', 'y']})
    rules = [{'column': 'amount', 'type': 'range', 'min': 0}]
    config = {'version': 1, 'steps': [{'op': 'drop', 'columns': ['note']}],
              'rules': rules, 'weights': {'uniqueness': 0}}
    result, details = run_pipeline(source, config)
    coverage = details['quality']['coverage']
    assert result.columns == ['id', 'amount']
    assert coverage['rows'] == 2 and coverage['fields'] == [
        {'name': 'id', 'dtype': 'String'}, {'name': 'amount', 'dtype': 'Float64'},
    ]
    assert coverage['rules'] == rules and coverage['weights']['uniqueness'] == 0
    assert 'uniqueness' not in coverage['scored_dimensions']
    assert 'completeness' in coverage['scored_dimensions']
    assert 'business_rules' in coverage['scored_dimensions']
    assert 'format_consistency' in coverage['scored_dimensions']


def test_sqlite_wal_import_requires_standalone_snapshot(tmp_path):
    source = tmp_path / 'orders.db'
    with sqlite3.connect(source) as db:
        assert db.execute('PRAGMA journal_mode=WAL').fetchone()[0] == 'wal'
        db.execute('CREATE TABLE orders (id INTEGER)')
        db.commit()
        db.execute('PRAGMA wal_checkpoint(TRUNCATE)')
        db.execute('INSERT INTO orders VALUES (42)')
        db.commit()
        # The main file alone is a valid database but silently lacks the WAL row.
        copied = tmp_path / 'uploaded.db'
        copied.write_bytes(source.read_bytes())
        with pytest.raises(ValueError, match='snapshot-sqlite'):
            read_file(copied, selection='orders')
        with pytest.raises(ValueError, match='snapshot-sqlite'):
            read_file(source, selection='orders')
        output = tmp_path / 'snapshot.sqlite'
        result = CliRunner().invoke(app, ['snapshot-sqlite', str(source), '--output', str(output)])
        assert result.exit_code == 0, result.output
        assert read_file(output, selection='orders').to_dicts() == [{'id': 42}]
        with TestClient(create_app(tmp_path / 'workspace')) as client:
            rejected = client.post('/api/uploads', files={'file': ('orders.db', copied.read_bytes())})
            assert rejected.status_code == 400 and 'snapshot-sqlite' in rejected.text
            accepted = client.post('/api/uploads', files={'file': ('snapshot.sqlite', output.read_bytes())})
            assert accepted.status_code == 200 and 'orders' in accepted.text
        assert db.execute('SELECT id FROM orders').fetchall() == [(42,)]
        original = output.read_bytes()
        result = CliRunner().invoke(app, ['snapshot-sqlite', str(source), '--output', str(output)])
        assert result.exit_code != 0 and output.read_bytes() == original


def test_cancelled_sql_handler_retains_capacity_until_worker_stops():
    import asyncio
    from threading import BoundedSemaphore, Event

    started, interrupted, finish = Event(), Event(), Event()
    slots = BoundedSemaphore(1)

    def worker(*, cancel_event):
        started.set()
        cancel_event.wait(2)
        interrupted.set()
        finish.wait(2)

    class Connected:
        async def is_disconnected(self):
            return False

    async def run():
        handler = asyncio.create_task(api_module.run_cancelable(Connected(), worker, slots=slots))
        assert await asyncio.to_thread(started.wait, 2)
        handler.cancel()
        assert await asyncio.to_thread(interrupted.wait, 2)
        assert not slots.acquire(blocking=False)
        assert not handler.done()
        finish.set()
        with pytest.raises(asyncio.CancelledError):
            await handler
        for _ in range(100):
            if slots.acquire(blocking=False):
                slots.release()
                return
            await asyncio.sleep(0.01)
        pytest.fail('SQL capacity was not released after the worker stopped')

    asyncio.run(run())


def test_spreadsheet_safe_export_protects_headers_and_encoded_text(tmp_path):
    import csv
    from datakit.files import formula_safe_warnings
    frame = pl.DataFrame({'=header': ['safe'], 'binary': [bytes([248])], 'delay': pl.Series([-1], dtype=pl.Int64).cast(pl.Duration('ns'))})
    warnings = formula_safe_warnings(frame)
    assert any('field name' in warning for warning in warnings)
    assert any('binary:' in warning for warning in warnings)
    assert any('delay:' in warning for warning in warnings)
    target = tmp_path / 'safe.csv'
    export_file(frame, target, format='csv', formula_safe=True, allow_lossy=True)
    with target.open(newline='') as source:
        rows = list(csv.reader(source))
    assert rows[0] == ["'=header", 'binary', 'delay']
    assert rows[1] == ['safe', "'+A==", "'-1ns"]
    with pytest.raises(ValueError, match='collide'):
        export_file(pl.DataFrame({'=x': [1], "'=x": [2]}), tmp_path / 'collision.csv', formula_safe=True, allow_lossy=True)


def test_edit_nanosecond_duration_without_rounding():
    frame = pl.DataFrame({'delay': pl.Series([1, None], dtype=pl.Int64).cast(pl.Duration('ns'))})
    assert page(frame.lazy())['rows'][0]['delay'] == '1ns'
    result, report = transform(frame, {'op': 'edit', 'row': 0, 'column': 'delay', 'value': '-1001ns'})
    assert result['delay'].cast(pl.Int64)[0] == -1001
    assert report['changed_examples'][0]['after']['delay'] == '-1001ns'
    with pytest.raises(ValueError, match='integer duration'):
        transform(frame, {'op': 'edit', 'row': 0, 'column': 'delay', 'value': '0.1ns'})
    for unit in ['us', 'ms']:
        frame = pl.DataFrame({'delay': pl.Series([1], dtype=pl.Int64).cast(pl.Duration(unit))})
        assert page(frame.lazy())['rows'][0]['delay'] == '1' + unit
        result, _ = transform(frame, {'op': 'edit', 'row': 0, 'column': 'delay', 'value': '2' + unit})
        assert result['delay'].cast(pl.Int64)[0] == 2
        with pytest.raises(ValueError, match='precision'):
            transform(frame, {'op': 'edit', 'row': 0, 'column': 'delay', 'value': '1ns'})
        assert page(frame.lazy(), filters=[{'column': 'delay', 'op': 'gt', 'value': '1ns'}])['total'] == 1
        assert page(frame.lazy(), filters=[{'column': 'delay', 'op': 'eq', 'value': '1ns'}])['total'] == 0


def test_field_profile_and_null_summary_are_revision_bound(tmp_path):
    root = tmp_path / 'workspace'
    dataset = Workspace(root).add('data.parquet', pl.DataFrame({'a': [1, None], 'b': [None, None]}))
    with TestClient(create_app(root)) as client:
        profile = payload(client.get(f"/api/datasets/{dataset['id']}/profile", params={'revision': 0, 'field': 'a'}))
        assert [field['name'] for field in profile['fields']] == ['a']
        assert profile['fields'][0]['nulls'] == 1
        assert payload(client.get(f"/api/datasets/{dataset['id']}/null-summary", params={'revision': 0}))['nulls'] == 3
        assert client.get(f"/api/datasets/{dataset['id']}/profile", params={'revision': 99, 'field': 'a'}).status_code == 409
        assert client.get(f"/api/datasets/{dataset['id']}/profile", params={'revision': 0, 'field': 'absent'}).status_code == 400


def test_profile_page_and_full_report_read_bounded_field_projections(tmp_path, monkeypatch):
    frame = pl.DataFrame({
        **{f'field_{index}': [index, index + 2] for index in range(40)},
        '*': ['one', 'two'],
        '^field_0$': pl.Series([1, 2], dtype=pl.Int64).cast(pl.Time),
    })
    workspace = Workspace(tmp_path)
    dataset = workspace.add('wide.parquet', frame)
    projected = []
    collect = pl.LazyFrame.collect

    def collect_projection(source, *args, **kwargs):
        if kwargs.get('engine') == 'streaming':
            projected.append(source.collect_schema().names())
        return collect(source, *args, **kwargs)

    monkeypatch.setattr(pl.LazyFrame, 'collect', collect_projection)
    with TestClient(create_app(tmp_path)) as client:
        route = f"/api/datasets/{dataset['id']}/profile"
        selected = ['^field_0$', 'field_37', '*']
        page = payload(client.post(route, json={'revision': 0, 'fields': selected}))
        assert projected == [selected]
        assert (page['revision'], page['rows'], page['columns'], page['total_columns']) == (0, 2, 3, 42)
        assert page['fields'][0]['min'] == '00:00:00.000000001'
        projected.clear()
        complete = payload(client.get(route, params={'revision': 0}))
        assert [name for batch in projected for name in batch] == frame.columns
        assert max(map(len, projected)) <= 8
        fields = {field['name']: field for field in complete['fields']}
        assert page['fields'] == [fields[name] for name in selected]
        assert client.post(route, json={'revision': 0, 'fields': frame.columns}).status_code == 400
        assert client.post(route, json={'revision': 0, 'fields': ['*', '*']}).status_code == 400
        assert client.post(route, json={'revision': 99, 'fields': ['*']}).status_code == 409


def test_null_summary_scans_nested_fields_and_missing_statistics(tmp_path):
    import pyarrow.parquet as pq
    workspace = Workspace(tmp_path / 'workspace')
    frame = pl.DataFrame({'number': [1, None, 3], 'items': [[1, None], None, [2]]})
    dataset = workspace.add('nested.parquet', frame)
    assert workspace.null_summary(dataset['id'], 0) == 2
    with workspace.db() as db:
        path = workspace.root / workspace._record(db, dataset['id'])['path']
    pq.write_table(frame.to_arrow(), path, write_statistics=False)
    with workspace.db() as db:
        db.execute('UPDATE versions SET snapshot_sha256=? WHERE dataset=?', (sha256(path.read_bytes()).hexdigest(), dataset['id']))
    assert workspace.null_summary(dataset['id'], 0) == 2


def test_browser_filters_distinguish_null_and_empty_strings():
    frame = pl.DataFrame({'value': [None, '', '  ', 'text']})
    def indices(op):
        return page(frame.lazy(), filters=[{'column': 'value', 'op': op}])['indices']
    assert indices('null') == [0]
    assert indices('not_null') == [1, 2, 3]
    assert indices('empty') == [1]
    assert indices('not_empty') == [2, 3]
    assert indices('whitespace') == [2]


def test_profile_distinguishes_null_empty_and_whitespace():
    from datakit.analytics import profile
    field = profile(pl.DataFrame({'value': [None, '', '  ', '\t', 'text']}))['fields'][0]
    assert (field['nulls'], field['empty_strings'], field['whitespace_only']) == (1, 1, 2)


def test_profile_preserves_nanosecond_temporal_bounds():
    from datakit.analytics import profile
    frame = pl.DataFrame({
        'stamp': pl.Series([1700000000123456789, 1700000000123456790], dtype=pl.Int64).cast(pl.Datetime('ns', 'UTC')),
        'clock': pl.Series([45296123456789, 45296123456790], dtype=pl.Int64).cast(pl.Time),
        'delay': pl.Series([1, 2], dtype=pl.Int64).cast(pl.Duration('ns')),
    })
    fields = {item['name']: item for item in profile(frame)['fields']}
    assert fields['stamp']['min'].endswith('.123456789+00:00')
    assert fields['stamp']['max'].endswith('.123456790+00:00')
    assert fields['clock']['min'] == '12:34:56.123456789'
    assert fields['delay']['max'] == '2ns'


def test_nested_nanosecond_temporal_exports_preserve_structure(tmp_path):
    source = pl.DataFrame({
        'group': [1, 1],
        'stamp': pl.Series([1700000000123456789, 1700000000123456790], dtype=pl.Int64).cast(pl.Datetime('ns', 'UTC')),
        'delay': pl.Series([1, -1001], dtype=pl.Int64).cast(pl.Duration('ns')),
        'clock': pl.Series([45296123456789, 45296123456790], dtype=pl.Int64).cast(pl.Time),
    })
    frame = source.select('group', pl.struct('stamp', 'delay', 'clock').alias('event')).group_by('group').agg(pl.col('event').alias('events'))
    expected = [
        {'stamp': '2023-11-14T22:13:20.123456789+00:00', 'delay': '1ns', 'clock': '12:34:56.123456789'},
        {'stamp': '2023-11-14T22:13:20.123456790+00:00', 'delay': '-1001ns', 'clock': '12:34:56.123456790'},
    ]
    assert page(frame.lazy())['rows'][0]['events'] == expected
    with_missing = frame.with_columns(pl.lit(None).alias('missing'))
    issue = next(item for item in validate_frame(with_missing)['issues'] if item['column'] == 'missing')
    evidence = quality_issue_rows(with_missing, None, issue['id'])
    assert evidence['rows'][0][evidence['columns'].index('events')] == expected
    for kind in ['json', 'jsonl', 'xlsx', 'csv']:
        target = tmp_path / f'nested.{kind}'
        export_file(frame, target, format=kind, allow_lossy=True)
        if kind == 'xlsx':
            workbook = load_workbook(target, read_only=True, data_only=True)
            try:
                header, row = list(workbook['Data'].values)
                events = json.loads(row[header.index('events')])
            finally:
                workbook.close()
        elif kind == 'csv':
            import csv
            with target.open(newline='') as file:
                events = json.loads(next(csv.DictReader(file))['events'])
        else:
            content = json.loads(target.read_text())
            events = (content[0] if kind == 'json' else content)['events']
        assert events == expected


def test_nanosecond_temporal_exports_preserve_values_as_text(tmp_path):
    frame = pl.DataFrame({
        'stamp': pl.Series([1700000000123456789], dtype=pl.Int64).cast(pl.Datetime('ns', 'UTC')),
        'clock': pl.Series([45296123456789], dtype=pl.Int64).cast(pl.Time),
    })
    expected = {'stamp': '2023-11-14T22:13:20.123456789+00:00', 'clock': '12:34:56.123456789'}
    for kind in ['json', 'jsonl', 'xlsx']:
        target = tmp_path / f'export.{kind}'
        with pytest.raises(ValueError, match='ISO text'):
            export_file(frame, target, format=kind)
        export_file(frame, target, format=kind, allow_lossy=True)
        if kind == 'xlsx':
            workbook = load_workbook(target, read_only=True, data_only=True)
            try:
                values = list(workbook['Data'].values)
                assert dict(zip(values[0], values[1], strict=True)) == expected
            finally:
                workbook.close()
        else:
            content = json.loads(target.read_text()) if kind == 'json' else [json.loads(target.read_text())]
            assert content == [expected]
    root = tmp_path / 'workspace'
    dataset = Workspace(root).add('time.parquet', frame)
    with TestClient(create_app(root)) as client:
        options = {'ids': [dataset['id']], 'format': 'json'}
        preview = payload(client.post('/api/convert/preview', json=options))
        assert preview['preview']['rows'][0] == expected
        assert any('ISO text' in warning for warning in preview['warnings'])
        response = client.post('/api/convert', json=options | {
            'input_versions': preview['input_versions'], 'preview_token': preview['preview_token'], 'allow_lossy': True,
        })
        assert response.is_success and response.json() == [expected]


def test_analysis_export_context_records_filtered_pivot_scope_and_checksum(tmp_path):
    workspace = Workspace(tmp_path / 'workspace')
    dataset = workspace.add('orders.parquet', pl.DataFrame({
        'group': ['orders'] * 103 + ['other'],
        'category': [f'category-{index:03}' for index in range(102)] + ['category-000', 'outside'],
        'include': ['yes'] * 103 + ['no'],
    }))
    options = {'revision': 0, 'mode': 'pivot', 'x': 'group', 'y': 'category', 'aggregate': 'count',
               'filter': {'field': 'include', 'operator': 'equals', 'value': 'yes'}}
    path = f"/api/datasets/{dataset['id']}/analysis"
    with TestClient(create_app(tmp_path / 'workspace')) as client:
        preview = payload(client.post(path, json=options))
        assert preview['category_total'] == 102
        assert preview['category_selected_rows'] == 101 and preview['category_omitted_rows'] == 2
        result = payload(client.post(path + '/export', json=options | {
            'delivery': 'download', 'include_context': True, 'limit': 1, 'offset': 0,
        }))
        context = result['context']
        assert context['source_rows'] == 104 and context['matched_rows'] == 103 and context['result_rows'] == 1
        assert context['category_total'] == 102 and context['category_omitted_rows'] == 2
        assert context['settings']['filter'] == options['filter'] and 'limit' not in context['settings']
        assert context['dataset'] == {'id': dataset['id'], 'name': 'orders.parquet', 'revision': 0}
        download = client.get('/api/report-downloads/' + result['download_token'])
        assert download.is_success and context['file']['sha256'] == sha256(download.content).hexdigest()
        assert context['file']['bytes'] == len(download.content) and context['file']['rows'] == 1
        row = json.loads(download.content)
        assert row['group'] == 'orders' and len(row) == 101


def test_nanosecond_analysis_and_quality_evidence_preserve_values(tmp_path):
    root = tmp_path / 'workspace'
    workspace = Workspace(root)
    dataset = workspace.add('time.parquet', pl.DataFrame({
        'stamp': pl.Series([1700000000123456789, 1700000000123456790], dtype=pl.Int64).cast(pl.Datetime('ns', 'UTC')),
        'group': ['a', 'a'], 'missing': [None, None],
    }))
    expected = ['2023-11-14T22:13:20.123456789+00:00', '2023-11-14T22:13:20.123456790+00:00']
    with TestClient(create_app(root)) as client:
        analysis = {'revision': 0, 'mode': 'frequency', 'x': 'stamp', 'sort': 'key'}
        result = payload(client.post(f"/api/datasets/{dataset['id']}/analysis", json=analysis))
        assert [row['stamp'] for row in result['rows']] == expected
        exported = client.post(f"/api/datasets/{dataset['id']}/analysis/export", json=analysis)
        assert [json.loads(line)['stamp'] for line in exported.text.splitlines()] == expected
        pivot = payload(client.post(f"/api/datasets/{dataset['id']}/analysis", json={
            'revision': 0, 'mode': 'pivot', 'x': 'group', 'y': 'stamp', 'aggregate': 'count',
        }))
        assert all(value in pivot['columns'] for value in expected)
        report = payload(client.post(f"/api/datasets/{dataset['id']}/quality", json={'revision': 0}))
        issue = next(item for item in report['issues'] if item['column'] == 'missing' and item['type'] == 'missing')
        options = {'revision': 0, 'issue_id': issue['id']}
        evidence = payload(client.post(f"/api/datasets/{dataset['id']}/quality/issues", json=options))
        column = evidence['columns'].index('stamp')
        assert [row[column] for row in evidence['rows']] == expected
        exported = client.post(f"/api/datasets/{dataset['id']}/quality/issues/export", json=options)
        assert [json.loads(line)['values']['stamp'] for line in exported.text.splitlines()] == expected

    values = pl.Series([1700000000123456789, 1700000000123456790, 1700000000123456789], dtype=pl.Int64).cast(pl.Datetime('ns'))
    frame = pl.DataFrame({'stamp': values})
    report = validate_frame(frame)
    issue = next(item for item in report['issues'] if item['type'] == 'duplicate')
    assert issue['count'] == 1
    evidence = quality_issue_rows(frame, None, issue['id'])
    assert evidence['rows'] == [[3, '2023-11-14T22:13:20.123456789']]


def test_nanosecond_temporal_filters_preserve_exact_boundaries(tmp_path):
    root = tmp_path / 'workspace'
    workspace = Workspace(root)
    dataset = workspace.add('time.parquet', pl.DataFrame({
        'stamp': pl.Series([1700000000123456789, 1700000000123456790], dtype=pl.Int64).cast(pl.Datetime('ns', 'UTC')),
        'clock': pl.Series([45296123456789, 45296123456790], dtype=pl.Int64).cast(pl.Time),
        'group': ['a', 'b'],
    }))
    with TestClient(create_app(root)) as client:
        for column, value in [('stamp', '2023-11-14T22:13:20.123456789+00:00'), ('clock', '12:34:56.123456789')]:
            response = payload(client.post(f"/api/datasets/{dataset['id']}/rows", json={
                'filters': [{'column': column, 'op': 'eq', 'value': value}],
            }))
            assert response['total'] == 1 and response['rows'][0]['group'] == 'a'
        result = payload(client.post(f"/api/datasets/{dataset['id']}/analysis", json={
            'revision': 0, 'mode': 'frequency', 'x': 'group',
            'filter': {'field': 'stamp', 'operator': 'equals', 'value': '2023-11-14T22:13:20.123456790+00:00'},
        }))
        assert result['scope']['matched_rows'] == 1 and result['rows'][0]['group'] == 'b'
        ms = pl.DataFrame({'stamp': pl.Series([1000, 1001], dtype=pl.Int64).cast(pl.Datetime('ms'))})
        assert page(ms.lazy(), filters=[{'column': 'stamp', 'op': 'gt', 'value': '1970-01-01T00:00:01.000000001'}])['indices'] == [1]


def test_nanosecond_cells_display_and_edit_without_truncation(tmp_path):
    root = tmp_path / 'workspace'
    workspace = Workspace(root)
    dataset = workspace.add('time.parquet', pl.DataFrame({
        'stamp': pl.Series([1700000000123456789], dtype=pl.Int64).cast(pl.Datetime('ns', 'UTC')),
        'clock': pl.Series([45296123456789], dtype=pl.Int64).cast(pl.Time),
    }))
    with TestClient(create_app(root)) as client:
        row = payload(client.post(f"/api/datasets/{dataset['id']}/rows", json={}))['rows'][0]
        assert row == {'stamp': '2023-11-14T22:13:20.123456789+00:00', 'clock': '12:34:56.123456789'}
        step = {'op': 'edit', 'row': 0, 'column': 'stamp', 'value': '2023-11-14T22:13:20.123456788+00:00'}
        preview = payload(client.post(f"/api/datasets/{dataset['id']}/clean", json={'revision': 0, 'step': step}))
        assert preview['report']['changed_examples'][0]['after']['stamp'].endswith('.123456788+00:00')
        saved = payload(client.post(f"/api/datasets/{dataset['id']}/clean", json={
            'revision': 0, 'step': step, 'preview': False,
            'input_versions': preview['input_versions'], 'preview_token': preview['preview_token'],
        }))
        frame = workspace.frame(dataset['id'], saved['dataset']['revision'])
        assert frame['stamp'].cast(pl.Int64)[0] == 1700000000123456788
        assert frame['clock'].cast(pl.Int64)[0] == 45296123456789
        with pytest.raises(ValueError, match='precision'):
            transform(frame, {'op': 'edit', 'row': 0, 'column': 'clock', 'value': '12:34:56.1234567891'})
        with pytest.raises(ValueError, match='timezone'):
            transform(frame, {'op': 'edit', 'row': 0, 'column': 'stamp', 'value': '2023-11-14T22:13:20.123456789'})


def test_row_field_projection_preserves_query_scope_and_source_order(tmp_path):
    root = tmp_path / 'workspace'
    dataset = Workspace(root).add('wide.parquet', pl.DataFrame({
        '*': ['match', 'match', 'skip', 'match', 'match'],
        '^rank$': [3, 9, 8, 5, 7],
        'keep': [True, True, True, True, False],
        '__datakit_row': [10, 11, 12, 13, 14],
        '^time$': pl.Series([1700000000123456789 + i for i in range(5)]).cast(pl.Datetime('ns')),
        'text': ['first', None, 'other', '', 'filtered'],
    }))
    url = f"/api/datasets/{dataset['id']}/rows"
    options = {'search': 'match', 'sort': '^rank$', 'descending': True,
               'filters': [{'column': 'keep', 'op': 'eq', 'value': True}]}
    with TestClient(create_app(root)) as client:
        initial = payload(client.post(url, json={**options, 'revision': 0, 'fields': ['^time$']}))
        assert initial['indices'] == [1, 3, 0] and initial['total'] == 3
        assert initial['rows'][0] == {'^time$': '2023-11-14T22:13:20.123456790'}

        request = {'revision': initial['revision'], 'indices': initial['indices'], 'fields': ['text', '__datakit_row']}
        extra = payload(client.post(url, json=request))
        assert extra['indices'] == initial['indices']
        assert [column['name'] for column in extra['columns']] == request['fields']
        assert extra['rows'] == [{'text': None, '__datakit_row': 11}, {'text': '', '__datakit_row': 13},
                                 {'text': 'first', '__datakit_row': 10}]
        full = payload(client.post(url, json=options))
        assert full['indices'] == initial['indices'] and len(full['columns']) == 6
        assert client.post(url, json={**request, 'revision': 1}).status_code == 409
        assert client.post(url, json={**request, 'indices': [5]}).status_code == 400


def test_browser_distinguishes_nonfinite_values_and_rejects_decimal_rounding(tmp_path):
    root = tmp_path / 'workspace'
    workspace = Workspace(root)
    dataset = workspace.add('values.parquet', pl.DataFrame({
        'float': [float('nan'), float('inf'), float('-inf'), None],
        'amount': pl.Series([Decimal('1.20')] * 4, dtype=pl.Decimal(5, 2)),
    }))
    with TestClient(create_app(root)) as client:
        rows = payload(client.post(f"/api/datasets/{dataset['id']}/rows", json={}))['rows']
        assert [row['float'] for row in rows] == ['NaN', 'Infinity', '-Infinity', None]
        step = {'op': 'edit', 'row': 0, 'column': 'amount', 'value': '1.234'}
        response = client.post(f"/api/datasets/{dataset['id']}/clean", json={'revision': 0, 'step': step})
        assert response.status_code == 400 and 'represented exactly' in response.text
        assert workspace.get(dataset['id'])['revision'] == 0
        step['value'] = '1.23'
        preview = payload(client.post(f"/api/datasets/{dataset['id']}/clean", json={'revision': 0, 'step': step}))
        saved = payload(client.post(f"/api/datasets/{dataset['id']}/clean", json={
            'revision': 0, 'step': step, 'preview': False,
            'input_versions': preview['input_versions'], 'preview_token': preview['preview_token'],
        }))
        assert saved['dataset']['revision'] == 1
        assert workspace.frame(dataset['id'], 1)['amount'][0] == Decimal('1.23')


def test_decimal_type_rule_matches_single_value_import_precision(tmp_path):
    values = ['123456789012345678901234567890.12',
              '0.123456789012345678901234567890123456789', '1e38', '1.2']
    expected = [True, False, False, True]
    for index, (value, valid) in enumerate(zip(values, expected, strict=True)):
        source = tmp_path / f'value-{index}.csv'
        source.write_text(f'amount\n{value}\n')
        diagnostics = []
        read_file(source, column_types={'amount': 'decimal'}, diagnostics=diagnostics)
        assert (diagnostics[0]['invalid_count'] == 0) == valid
        report = validate_frame(pl.DataFrame({'amount': [value]}), [{'column': 'amount', 'type': 'dtype', 'dtype': 'decimal'}])
        assert (not any(item['type'] == 'dtype' for item in report['issues'])) == valid


def test_browser_filters_compare_decimal_thresholds_without_rounding():
    frame = pl.DataFrame({
        'amount': pl.Series([Decimal('999999999999999999999999999999999999.99'), Decimal('0.10'), Decimal('0.11'), None], dtype=pl.Decimal(38, 2)),
        'id': [9007199254740992, 9007199254740993, 1, 2],
    })
    def indices(column, operator, value):
        return page(frame.lazy(), filters=[{'column': column, 'op': operator, 'value': value}])['indices']
    assert indices('amount', 'gt', '0.101') == [0, 2]
    assert indices('amount', 'eq', '0.101') == []
    assert indices('amount', 'lte', '0.101') == [1]
    assert indices('id', 'gt', '9007199254740992.5') == [1]
    assert indices('id', 'eq', '9007199254740993') == [1]


def test_range_rule_preserves_high_precision_values_and_evidence():
    frame = pl.DataFrame({'amount': ['9007199254740993', '9007199254740992', '', None]})
    rules = [{'type': 'range', 'column': 'amount', 'max': 9007199254740992}]
    report = validate_frame(frame, rules)
    issue = next(item for item in report['issues'] if item['type'] == 'range')
    assert issue['count'] == 1
    evidence = quality_issue_rows(frame, rules, issue['id'])
    assert [row[1] for row in evidence['rows']] == ['9007199254740993']

    exact = pl.DataFrame({'amount': pl.Series([Decimal('0.100000000000000001'), Decimal('0.1')], dtype=pl.Decimal(38, 18))})
    report = validate_frame(exact, [{'type': 'range', 'column': 'amount', 'max': 0.1}])
    assert next(item for item in report['issues'] if item['type'] == 'range')['count'] == 1
    report = validate_frame(exact, [{'type': 'range', 'column': 'amount', 'max': '0.100000000000000001'}])
    assert not any(item['type'] == 'range' for item in report['issues'])
    integer = pl.DataFrame({'amount': [9007199254740992, 9007199254740993]})
    report = validate_frame(integer, [{'type': 'range', 'column': 'amount', 'max': '9007199254740992'}])
    assert next(item for item in report['issues'] if item['type'] == 'range')['count'] == 1


def test_join_preview_reports_duplicate_keys_and_row_amplification():
    left = pl.DataFrame({"key": [1, 2]})
    right = pl.DataFrame({"key": [1, 1, 3], "label": ["a", "b", "c"]})
    result, report = transform(left, {"op": "join", "keys": ["key"], "how": "left"}, right)
    join = report["stats"]["combine"]
    assert result.height == join["output_rows"] == 3
    assert join["right_duplicate_keys"] == {"duplicate_key_groups": 1, "duplicate_rows": 2}
    assert join["amplifies_rows"] is True
    assert any("duplicate values" in warning for warning in report["warnings"])
    crossed, cross_report = transform(left, {"op": "join", "how": "cross"}, right)
    assert crossed.height == cross_report["stats"]["combine"]["output_rows"] == left.height * right.height
    _, semi_report = transform(left, {"op": "join", "keys": ["key"], "how": "semi"}, right)
    assert not any("may multiply" in warning for warning in semi_report["warnings"])
    with pytest.raises(ValueError, match="Join key types differ"):
        transform(left, {"op": "join", "keys": ["key"], "how": "left"}, pl.DataFrame({"key": ["1"]}))


def test_keyed_join_preflights_cardinality_with_duplicate_and_null_keys(monkeypatch):
    import datakit.cleaning as cleaning
    from datakit.limits import ProcessingLimit

    left = pl.DataFrame({"key": [1, 1, 2, None], "tag": ["a", "a", "b", "a"], "left": [1, 2, 3, 4]})
    right = pl.DataFrame({"ref": [1, 1, 3, None], "group": ["a", "a", "c", "a"], "right": [1, 2, 3, 4]})
    for how, count in {"inner": 4, "left": 6, "right": 6, "full": 8, "semi": 2, "anti": 2, "cross": 16}.items():
        step = {"op": "join", "keys": ["key", "tag"], "right_keys": ["ref", "group"], "how": how}
        with monkeypatch.context() as patch:
            patch.setattr(cleaning, "MAX_COMBINE_ROWS", count)
            result, _ = transform(left, step, right)
            assert result.height == count
            patch.setattr(cleaning, "MAX_COMBINE_ROWS", count - 1)
            with pytest.raises(ProcessingLimit, match=f"would produce {count} rows"):
                transform(left, step, right)


def test_join_refuses_large_cartesian_result_before_collecting_and_pipeline_reports_step(monkeypatch):
    from datakit.limits import ProcessingLimit
    from datakit.pipeline import run_pipeline

    left = pl.DataFrame({"key": [1] * 2000, "left_payload": ["left"] * 2000})
    right = pl.DataFrame({"key": [1] * 2000, "right_payload": ["right"] * 2000})
    collect = pl.LazyFrame.collect

    def reject_large_join(plan, *args, **kwargs):
        names = plan.collect_schema().names()
        if {"left_payload", "right_payload"}.issubset(names):
            pytest.fail("The large join was executed before the size check.")
        return collect(plan, *args, **kwargs)

    monkeypatch.setattr(pl.LazyFrame, "collect", reject_large_join)
    for step in ({"op": "join", "how": "cross"}, {"op": "join", "keys": ["key"], "how": "inner"}):
        with pytest.raises(ProcessingLimit, match="4,000,000 rows"):
            transform(left, step, right)
        with pytest.raises(ProcessingLimit, match="Step 1: Join would produce 4,000,000 rows"):
            run_pipeline(left, {"steps": [step]}, lambda _: right)


def test_workspace_cleaning_checks_input_budget_before_decoding_parquet(tmp_path, monkeypatch):
    root = tmp_path / "workspace"
    dataset = Workspace(root).add("source.csv", pl.DataFrame({"id": [1, 2]}))
    monkeypatch.setattr(api_module, "MAX_PROCESSING_BYTES", 1)

    def forbid_decode(*args, **kwargs):
        pytest.fail("Cleaning decoded an input past its metadata budget.")

    with TestClient(create_app(root)) as client:
        monkeypatch.setattr(pl, "read_parquet", forbid_decode)
        response = client.post(f"/api/datasets/{dataset['id']}/clean", json={
            "revision": 0, "step": {"op": "deduplicate", "columns": ["id"]},
        })
        assert response.status_code == 400 and response.json()["error"]["code"] == "resource_limit"
        assert payload(client.get("/api/datasets"))[0]["revision"] == 0


def test_combination_checks_cell_and_payload_limits(monkeypatch):
    import datakit.cleaning as cleaning
    from datakit.limits import ProcessingLimit

    left = pl.DataFrame({"key": [1, 1], "left": ["L" * 200] * 2})
    right = pl.DataFrame({"key": [1, 1], "right": ["R" * 200] * 2})
    with monkeypatch.context() as patch:
        patch.setattr(cleaning, "MAX_PROCESSING_BYTES", 1000)
        with pytest.raises(ProcessingLimit, match="processing size estimate"):
            transform(left, {"op": "join", "keys": ["key"]}, right)
    monkeypatch.setattr(cleaning, "MAX_COMBINE_CELLS", 10)
    with pytest.raises(ProcessingLimit, match="Append would produce 4 rows across 3 fields"):
        transform(left, {"op": "append"}, right)


def test_comparison_preserves_nested_temporal_values():
    base = pl.DataFrame({'id': [1], 'stamp': pl.Series([1700000000123456789], dtype=pl.Int64).cast(pl.Datetime('ns', 'UTC'))})
    old = base.select('id', pl.struct('stamp').alias('event'))
    new = base.with_columns((pl.col('stamp').cast(pl.Int64) + 1).cast(pl.Datetime('ns', 'UTC'))).select('id', pl.struct('stamp').alias('event'))
    report = compare_frames(old, new, ['id'], tolerance=1000)
    assert report['modified'] == 1
    assert report['changes'][0]['fields'][0]['new']['stamp'].endswith('.123456790+00:00')
    assert list(iter_diff_changes(old, new, ['id'], tolerance=1000)) == report['changes']
    durations = pl.DataFrame({'id': [1], 'duration': pl.Series([1], dtype=pl.Int64).cast(pl.Duration('ns'))})
    changed = durations.with_columns(pl.lit(2).cast(pl.Duration('ns')).alias('duration'))
    assert compare_frames(durations, changed, ['id'], tolerance=1000)['modified'] == 1


def test_comparison_rejects_missing_components_inside_nested_keys(tmp_path):
    from datakit.analytics import ComparisonKeyError

    cases = [
        (pl.Series('key', [[1, None]], dtype=pl.List(pl.Int64)), [1]),
        (pl.Series('key', [[1.0, float('nan')]], dtype=pl.List(pl.Float64)), [1]),
        (pl.Series('key', [{'order': '001', 'region': '  '}]), ['region']),
        (pl.Series('key', [[{'code': ''}]]), [0, 'code']),
    ]
    for key, expected_path in cases:
        frame = pl.DataFrame({'key': key, 'value': [1]})
        with pytest.raises(ComparisonKeyError) as error:
            compare_frames(frame, frame, ['key'])
        assert error.value.diagnostic == {'kind': 'missing_key', 'column': 'key', 'side': 'old', 'row': 0,
                                          'key_path': expected_path}
        with pytest.raises(ComparisonKeyError):
            list(iter_diff_changes(frame, frame, ['key']))
    valid = pl.DataFrame({'key': [[1, 2], [3, 4]], 'value': [1, 2]})
    invalid = pl.DataFrame({'key': [[1, 2], [3, None]], 'value': [1, 2]})
    assert compare_frames(valid, valid, ['key'])['changes_total'] == 0
    workspace = Workspace(tmp_path / 'workspace')
    old, new = workspace.add('old.parquet', valid), workspace.add('new.parquet', invalid)
    options = {'old_id': old['id'], 'new_id': new['id'], 'old_revision': 0, 'new_revision': 0, 'keys': ['key']}
    with TestClient(create_app(workspace.root)) as client:
        for endpoint in ('/api/compare', '/api/compare/export'):
            response = client.post(endpoint, json=options)
            assert response.status_code == 400
            assert response.json()['comparison_key'] == {'kind': 'missing_key', 'column': 'key', 'side': 'new',
                                                          'row': 1, 'key_path': [1]}


def test_nonfinite_evidence_covers_added_removed_and_modified_rows():
    from datakit.serialization import json_data
    old = pl.DataFrame({'id': [1, 2], 'value': [float('-inf'), float('nan')]})
    new = pl.DataFrame({'id': [1, 3], 'value': [0.0, float('inf')]})
    changes = {row['type']: row for row in json_data(compare_frames(old, new, ['id']))['changes']}
    assert changes['modified']['non_finite']['before'] == [{'path': ['value'], 'value': '-Infinity'}]
    assert changes['removed']['non_finite']['before'] == [{'path': ['value'], 'value': 'NaN'}]
    assert changes['added']['non_finite']['after'] == [{'path': ['value'], 'value': 'Infinity'}]


def test_comparison_schemas_distinguish_exact_values_from_text():
    from datakit.serialization import json_data
    old = pl.DataFrame({'id': [1], 'amount': [Decimal('12.30')], 'text': ['12.30'],
                        'large': [9007199254740993], 'large_text': ['9007199254740993']})
    new = old.with_columns(pl.lit(Decimal('12.31')).alias('amount'))
    result = json_data(compare_frames(old, new, ['id']))
    row = result['changes'][0]['before']
    assert row['amount'] == row['text'] == '12.30'
    assert row['large'] == row['large_text'] == '9007199254740993'
    fields = {item['name']: item['dtype'] for item in result['input_schemas']['old']}
    assert fields['amount'].startswith('Decimal') and fields['text'] == 'String'
    assert fields['large'] == 'Int64' and fields['large_text'] == 'String'


def test_nonfinite_comparison_evidence_is_unambiguous_and_old_receipts_replay(tmp_path):
    from datakit.serialization import json_data, jsonl_record

    old = pl.DataFrame({'id': [1], 'amount': pl.Series([None], dtype=pl.Float64),
                        'nested': [[None, float('nan')]], 'label': ['NaN']})
    new = pl.DataFrame({'id': [1], 'amount': [float('nan')],
                        'nested': [[None, float('inf')]], 'label': ['NaN']})
    old_path, new_path = tmp_path / 'old.parquet', tmp_path / 'new.parquet'
    old.write_parquet(old_path)
    new.write_parquet(new_path)
    evidence = json_data(compare_frames(old, new, ['id']))['changes'][0]
    assert evidence['before']['amount'] is None and evidence['after']['amount'] is None
    assert evidence['non_finite'] == {
        'before': [{'path': ['nested', 1], 'value': 'NaN'}],
        'after': [{'path': ['amount'], 'value': 'NaN'}, {'path': ['nested', 1], 'value': 'Infinity'}],
    }
    assert evidence['after']['label'] == 'NaN'
    cli_output = tmp_path / 'changes.jsonl'
    cli = CliRunner().invoke(app, ['diff', str(old_path), str(new_path), '--key', 'id', '--changes-output', str(cli_output)])
    assert cli.exit_code == 0, cli.output
    assert json.loads(cli_output.read_text())['non_finite'] == evidence['non_finite']
    with TestClient(create_app(tmp_path / 'workspace')) as client:
        def import_source(path):
            staged = payload(client.post('/api/uploads', files={'file': (path.name, path.read_bytes())}))
            return payload(client.post('/api/uploads/' + staged['token'] + '/commit', json={}))
        left, right = import_source(old_path), import_source(new_path)
        options = {'old_id': left['id'], 'new_id': right['id'], 'old_revision': 0, 'new_revision': 0,
                   'keys': ['id'], 'operation_id': 'c' * 32, 'delivery': 'download'}
        comparison = payload(client.post('/api/compare', json={key: value for key, value in options.items() if key not in {'operation_id', 'delivery'}}))
        assert comparison['changes'][0]['non_finite'] == evidence['non_finite']
        prepared = payload(client.post('/api/compare/export', json=options))
        output = client.get('/api/report-downloads/' + prepared['download_token']).content
        assert json.loads(output)['non_finite'] == evidence['non_finite']
        receipt = payload(client.get('/api/jobs/' + options['operation_id'] + '/comparison-export-receipt'))
        assert receipt['change_encoding_version'] == 2
        schema = payload(client.get('/api/jobs/' + options['operation_id'] + '/comparison-input-schema'))
        assert schema['input_schemas'] == comparison['input_schemas'] == receipt['input_schemas']
        assert next(field['dtype'] for field in schema['input_schemas']['old'] if field['name'] == 'amount') == 'Float64'
        verification = payload(client.post('/api/comparison-exports/verify-schema',
            files={'file': ('schema.json', json.dumps(schema).encode())}, data={'receipt_json': json.dumps(receipt)}))
        assert verification['matched']
        changed_schema = json.loads(json.dumps(schema))
        changed_schema['input_schemas']['old'][1]['dtype'] = 'String'
        mismatch = payload(client.post('/api/comparison-exports/verify-schema',
            files={'file': ('schema.json', json.dumps(changed_schema).encode())}, data={'receipt_json': json.dumps(receipt)}))
        assert not mismatch['matched']
        duplicate = json.dumps(schema).replace('"schema_version": 1', '"schema_version": 1, "schema_version": 1', 1)
        assert client.post('/api/comparison-exports/verify-schema', files={'file': ('schema.json', duplicate.encode())},
                           data={'receipt_json': json.dumps(receipt)}).status_code == 400
        schema_path, receipt_path = tmp_path / 'schema.json', tmp_path / 'receipt.json'
        schema_path.write_text(json.dumps(schema))
        receipt_path.write_text(json.dumps(receipt))
        cli_schema = CliRunner().invoke(app, ['verify-comparison-schema', str(schema_path), '--receipt', str(receipt_path)])
        assert cli_schema.exit_code == 0 and json.loads(cli_schema.stdout)['matched']
        files = [('files', (path.name, path.read_bytes())) for path in (old_path, new_path)]
        replayed = payload(client.post('/api/comparison-exports/reproduce', files=files, data={'receipt_json': json.dumps(receipt)}))
        assert replayed['matched'] and replayed['schema_matched']
        wrong_schema_receipt = dict(receipt)
        wrong_schema_receipt.pop('input_schemas')
        wrong_schema_receipt['input_schema_sha256'] = 'f' * 64
        schema_mismatch = payload(client.post('/api/comparison-exports/reproduce', files=files,
                                               data={'receipt_json': json.dumps(wrong_schema_receipt)}))
        assert schema_mismatch['file_matched'] and schema_mismatch['schema_matched'] is False and not schema_mismatch['matched']
        legacy = dict(receipt)
        legacy.pop('change_encoding_version')
        legacy.pop('input_schemas')
        legacy.pop('input_schema_sha256')
        old_bytes = b''.join(jsonl_record(change) for change in iter_diff_changes(old, new, ['id'], include_nonfinite=False))
        legacy.update(sha256=sha256(old_bytes).hexdigest(), bytes=len(old_bytes))
        assert 'non_finite' not in json.loads(old_bytes)
        replayed_legacy = payload(client.post('/api/comparison-exports/reproduce', files=files, data={'receipt_json': json.dumps(legacy)}))
        assert replayed_legacy['matched'] and replayed_legacy['schema_matched'] is None


def test_wide_comparison_schema_can_be_downloaded_separately_after_restart(tmp_path, monkeypatch):
    fields = {f'field_{index:03}': [index] for index in range(100)}
    old = pl.DataFrame({'id': [1], **fields})
    new = old.with_columns(pl.lit(999).alias('field_001'))
    old_path, new_path = tmp_path / 'old.parquet', tmp_path / 'new.parquet'
    old.write_parquet(old_path)
    new.write_parquet(new_path)
    root = tmp_path / 'workspace'
    monkeypatch.setattr(api_module, 'MAX_COMPARISON_RECEIPT_BYTES', 1800)
    with TestClient(create_app(root)) as client:
        def import_source(path):
            staged = payload(client.post('/api/uploads', files={'file': (path.name, path.read_bytes())}))
            return payload(client.post('/api/uploads/' + staged['token'] + '/commit', json={}))
        left, right = import_source(old_path), import_source(new_path)
        options = {'old_id': left['id'], 'new_id': right['id'], 'old_revision': 0, 'new_revision': 0,
                   'keys': ['id'], 'operation_id': 'd' * 32, 'delivery': 'download'}
        payload(client.post('/api/compare/export', json=options))
        receipt = payload(client.get('/api/jobs/' + options['operation_id'] + '/comparison-export-receipt'))
        assert 'input_schemas' not in receipt and 'input_schema_sha256' in receipt
    with TestClient(create_app(root)) as restarted:
        tasks = payload(restarted.get('/api/jobs'))
        assert next(task for task in tasks if task['id'] == options['operation_id'])['has_comparison_input_schema']
        schema = payload(restarted.get('/api/jobs/' + options['operation_id'] + '/comparison-input-schema'))
        assert len(schema['input_schemas']['old']) == len(schema['input_schemas']['new']) == 101
        check = payload(restarted.post('/api/comparison-exports/verify-schema',
            files={'file': ('schema.json', json.dumps(schema).encode())}, data={'receipt_json': json.dumps(receipt)}))
        assert check['matched']


def test_comparison_preserves_nanosecond_keys_and_values():
    stamp = 1700000000123456789
    old = pl.DataFrame({
        'key': pl.Series([stamp, stamp + 1], dtype=pl.Int64).cast(pl.Datetime('ns', 'UTC')),
        'clock': pl.Series([45296123456789, 45296123456789], dtype=pl.Int64).cast(pl.Time),
    })
    new = old.with_columns(pl.Series([45296123456790, 45296123456789], dtype=pl.Int64).cast(pl.Time).alias('clock'))
    report = compare_frames(old, new, ['key'], tolerance=1000)
    assert report['modified'] == 1 and report['added'] == report['removed'] == 0
    change = report['changes'][0]
    assert change['key']['key'].endswith('.123456789+00:00')
    assert change['fields'][0]['old'] == '12:34:56.123456789'
    assert change['fields'][0]['new'] == '12:34:56.123456790'
    assert list(iter_diff_changes(old, new, ['key'], tolerance=1000)) == report['changes']
    old_units = pl.DataFrame({'id': [1], 'stamp': pl.Series([1000], dtype=pl.Int64).cast(pl.Datetime('ms'))})
    new_units = pl.DataFrame({'id': [1], 'stamp': pl.Series([1_000_000_000], dtype=pl.Int64).cast(pl.Datetime('ns'))})
    assert compare_frames(old_units, new_units, ['id'])['modified'] == 0


def test_comparison_uses_explicit_absolute_tolerance_for_decimal_fields():
    old = pl.DataFrame({"id": [1], "amount": pl.Series([Decimal("0.100")], dtype=pl.Decimal(precision=10, scale=3))})
    new = pl.DataFrame({"id": [1], "amount": pl.Series([Decimal("0.105")], dtype=pl.Decimal(precision=10, scale=3))})
    assert compare_frames(old, new, ["id"])["modified"] == 1
    near = compare_frames(old, new, ["id"], tolerance=0.01)
    assert near["modified"] == 0 and near["numeric_tolerance"] == 0.01
    assert list(iter_diff_changes(old, new, ["id"], tolerance=0.01)) == []
    with pytest.raises(ValueError, match="finite, non-negative"):
        compare_frames(old, new, ["id"], tolerance=-1)
    large = pl.DataFrame({'id': [1], 'amount': pl.Series([Decimal('1000000000000000000000000000.01')], dtype=pl.Decimal(38, 2))})
    zero = pl.DataFrame({'id': [1], 'amount': pl.Series([Decimal('0.00')], dtype=pl.Decimal(38, 2))})
    tolerance = '1000000000000000000000000000'
    result = compare_frames(zero, large, ['id'], tolerance=tolerance)
    assert result['modified'] == 1 and result['numeric_tolerance'] == tolerance
    assert len(list(iter_diff_changes(zero, large, ['id'], tolerance=tolerance))) == 1
    assert result['statistics'][0]['delta']['max'] == Decimal('1000000000000000000000000000.01')


def test_comparison_statistics_preserve_mixed_exact_extrema_and_report_mean_overflow():
    from decimal import localcontext
    from datakit.serialization import json_data

    def statistic(left, right):
        old = pl.DataFrame({'id': [1], 'value': left})
        new = pl.DataFrame({'id': [1], 'value': right})
        report = compare_frames(old, new, ['id'])
        assert report['modified'] == 1
        return report['statistics'][0]

    integer = pl.Series('value', [9007199254740993], dtype=pl.Int64)
    rounded = pl.Series('value', [9007199254740992.0], dtype=pl.Float64)
    stats = statistic(integer, rounded)
    assert stats['delta']['min'] == stats['delta']['max'] == Decimal('-1')
    assert stats['mean_method'] == 'floating_point'
    exact_amount = pl.Series('value', [Decimal('10000000000000000000.01')], dtype=pl.Decimal(24, 2))
    rounded_amount = pl.Series('value', [1e19], dtype=pl.Float64)
    assert statistic(exact_amount, rounded_amount)['delta']['min'] == Decimal('-0.01')
    extreme = statistic(pl.Series('value', [-1e308]), pl.Series('value', [1e308]))
    with localcontext() as context:
        context.prec = 400
        expected = Decimal.from_float(1e308) - Decimal.from_float(-1e308)
    assert extreme['delta']['min'] == expected and extreme['delta']['max'] == expected
    assert json_data(extreme)['delta']['min'] is not None
    overflow_old = pl.DataFrame({'id': [1, 2], 'value': [1e308, 1e308]})
    overflow_new = pl.DataFrame({'id': [1, 2], 'value': [1.0, 1.0]})
    overflow = json_data(compare_frames(overflow_old, overflow_new, ['id']))['statistics'][0]
    assert overflow['before']['mean'] is None and overflow['delta']['mean'] is None
    assert overflow['nonfinite_statistics']['old']['mean'] == 'Infinity'


def test_field_tolerances_preserve_other_units_and_validate_fields():
    old = pl.DataFrame({'id': [1], 'amount': [Decimal('10.000')], 'quantity': [Decimal('2.000')], 'currency': ['USD']})
    new = pl.DataFrame({'id': [1], 'amount': [Decimal('10.005')], 'quantity': [Decimal('2.005')], 'currency': ['USD']})
    options = {'column_tolerances': {'amount': '0.01'}, 'column_tolerance_units': {'amount': 'USD'}, 'numeric_tolerance_unit': 'items'}
    result = compare_frames(old, new, ['id'], **options)
    assert result['modified'] == 1 and result['column_tolerances'] == {'amount': '0.01'}
    assert result['column_tolerance_units'] == {'amount': 'USD'}
    assert result['numeric_tolerance_unit'] == 'items'
    assert [field['column'] for field in result['changes'][0]['fields']] == ['quantity']
    assert list(iter_diff_changes(old, new, ['id'], **options)) == result['changes']
    assert compare_frames(old, new, ['id'], tolerance='0.01')['modified'] == 0
    for invalid in ({'id': '0.01'}, {'currency': '0.01'}, {'missing': '0.01'}, {'amount': '-1'}):
        with pytest.raises(ValueError):
            compare_frames(old, new, ['id'], column_tolerances=invalid)
    for invalid in ({'quantity': 'kg'}, {'amount': ''}, {'amount': 'x\ny'}, {'amount': 'x' * 65}):
        with pytest.raises(ValueError, match='unit'):
            compare_frames(old, new, ['id'], column_tolerances={'amount': '0.01'}, column_tolerance_units=invalid)


def test_cli_field_tolerance_does_not_hide_quantity_change(tmp_path):
    old, new = tmp_path / 'old.csv', tmp_path / 'new.csv'
    old.write_text('id,amount,quantity\n1,10.000,2.000\n')
    new.write_text('id,amount,quantity\n1,10.005,2.005\n')
    output = tmp_path / 'changes.jsonl'
    result = CliRunner().invoke(app, ['diff', str(old), str(new), '--key', 'id', '--column-type', 'amount=decimal',
                                      '--column-type', 'quantity=decimal', '--field-tolerance', 'amount=0.01',
                                      '--field-tolerance-unit', 'amount=USD',
                                      '--tolerance-unit', 'items',
                                      '--changes-output', str(output)])
    assert result.exit_code == 0, result.output
    change = json.loads(output.read_text())
    assert [field['column'] for field in change['fields']] == ['quantity']
    assert json.loads(result.stdout)['column_tolerance_units'] == {'amount': 'USD'}
    assert json.loads(result.stdout)['numeric_tolerance_unit'] == 'items'


def payload(response):
    assert response.is_success, response.text
    return response.json()


def test_workspace_records_catalog_schema_and_refuses_newer_versions(tmp_path):
    root = tmp_path / "workspace"
    Workspace(root)
    with sqlite3.connect(root / "catalog.sqlite3") as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 5
        db.execute("DROP TABLE import_receipts")
        db.execute("DROP TABLE retired_version_steps")
        db.execute("DROP TABLE pending_history_cleanup")
        db.execute("ALTER TABLE pipeline_tasks DROP COLUMN kind")
        db.execute("ALTER TABLE pipeline_tasks DROP COLUMN request_key")
        db.execute("ALTER TABLE versions DROP COLUMN snapshot_sha256")
        db.execute("PRAGMA user_version=1")
    Workspace(root)
    with sqlite3.connect(root / "catalog.sqlite3") as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 5
        assert 'snapshot_sha256' in {row[1] for row in db.execute('PRAGMA table_info(versions)')}
        assert db.execute("SELECT count(*) FROM import_receipts").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM retired_version_steps").fetchone()[0] == 0
        assert db.execute("SELECT kind,request_key FROM pipeline_tasks").fetchall() == []

    future = tmp_path / "future"
    future.mkdir()
    with sqlite3.connect(future / "catalog.sqlite3") as db:
        db.execute("PRAGMA user_version=99")
    with pytest.raises(RuntimeError, match="newer than this DataKit version supports"):
        Workspace(future)
    with sqlite3.connect(future / "catalog.sqlite3") as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 99


def test_schema_upgrade_saves_a_verified_backup_before_migration(tmp_path):
    root = tmp_path / 'workspace'
    workspace = Workspace(root)
    dataset = workspace.add('orders.csv', pl.DataFrame({'id': [1, 2]}))
    with sqlite3.connect(root / 'catalog.sqlite3') as db:
        db.execute('ALTER TABLE versions DROP COLUMN snapshot_sha256')
        db.execute('PRAGMA user_version=4')
        assert db.execute('PRAGMA journal_mode=WAL').fetchone()[0].lower() == 'wal'
        db.execute('PRAGMA wal_autocheckpoint=0')
        db.execute("INSERT INTO quality_rule_sets(id,name,current_version) VALUES ('migration-rule','Before migration',1)")
        db.execute("INSERT INTO quality_rule_versions(set_id,version,rules,weights,created_at) VALUES ('migration-rule',1,'[]','{}',1)")
        db.commit()
        upgraded = Workspace(root)
        saved = upgraded.pre_migration_backup
        assert saved and saved['from_schema'] == 4 and saved['to_schema'] == 5
        backup = Path(saved['path'])
        assert backup.is_file() and sha256(backup.read_bytes()).hexdigest() == saved['sha256']
        assert backup.with_name(backup.name + '.sha256').read_text().startswith(saved['sha256'])
        assert Workspace.verify_backup(backup)['unrecorded_snapshot_checksums'] == 1
        restored = tmp_path / 'old-restored'
        Workspace.restore(backup, restored)
        with sqlite3.connect(restored / 'catalog.sqlite3') as old:
            assert old.execute('PRAGMA user_version').fetchone()[0] == 4
            assert old.execute("SELECT name FROM quality_rule_sets WHERE id='migration-rule'").fetchone()[0] == 'Before migration'
            assert old.execute('SELECT id FROM datasets').fetchone()[0] == dataset['id']
    assert upgraded.frame(dataset['id']).get_column('id').to_list() == [1, 2]


def test_schema_upgrade_does_not_modify_catalog_if_backup_fails(tmp_path, monkeypatch):
    root = tmp_path / 'workspace'
    workspace = Workspace(root)
    workspace.add('orders.csv', pl.DataFrame({'id': [1]}))
    with sqlite3.connect(root / 'catalog.sqlite3') as db:
        db.execute('ALTER TABLE versions DROP COLUMN snapshot_sha256')
        db.execute('PRAGMA user_version=4')

    def fail_backup(*args, **kwargs):
        raise OSError('backup unavailable')

    monkeypatch.setattr(Workspace, 'backup', fail_backup)
    with pytest.raises(RuntimeError, match='pre-upgrade backup failed.*backup unavailable'):
        Workspace(root)
    with sqlite3.connect(root / 'catalog.sqlite3') as db:
        assert db.execute('PRAGMA user_version').fetchone()[0] == 4
        assert 'snapshot_sha256' not in {row[1] for row in db.execute('PRAGMA table_info(versions)')}


def test_schema_upgrade_refuses_an_active_workspace_server(tmp_path):
    from datakit.locks import WorkspaceServerLock

    root = tmp_path / 'workspace'
    Workspace(root).add('orders.csv', pl.DataFrame({'id': [1]}))
    with sqlite3.connect(root / 'catalog.sqlite3') as db:
        db.execute('ALTER TABLE versions DROP COLUMN snapshot_sha256')
        db.execute('PRAGMA user_version=4')
    lock = WorkspaceServerLock(root)
    lock.acquire()
    try:
        with pytest.raises(RuntimeError, match='Another DataKit server'):
            Workspace(root)
        with sqlite3.connect(root / 'catalog.sqlite3') as db:
            assert db.execute('PRAGMA user_version').fetchone()[0] == 4
        assert not list(tmp_path.glob('workspace-before-schema-*.zip'))
    finally:
        lock.release()


def test_schema_upgrade_can_use_an_external_backup_directory(tmp_path):
    root = tmp_path / 'workspace'
    workspace = Workspace(root)
    workspace.add('orders.csv', pl.DataFrame({'id': [1]}))
    outside = tmp_path / 'other-disk'
    outside.mkdir()
    inside = root / 'inside'
    inside.mkdir()
    with sqlite3.connect(root / 'catalog.sqlite3') as db:
        db.execute('ALTER TABLE versions DROP COLUMN snapshot_sha256')
        db.execute('PRAGMA user_version=4')
    for invalid in (inside, tmp_path / 'missing'):
        with pytest.raises(ValueError, match='pre-upgrade backup'):
            Workspace(root, migration_backup_dir=invalid)
        with sqlite3.connect(root / 'catalog.sqlite3') as db:
            assert db.execute('PRAGMA user_version').fetchone()[0] == 4
    with TestClient(create_app(root, migration_backup_dir=outside)) as client:
        recovery = payload(client.get('/api/workspace/recovery'))
        saved = recovery['pre_migration_backup']
        assert Path(saved['path']).parent == outside
        assert saved['available'] and recovery['migration_occurred']
        assert Path(saved['path'] + '.sha256').is_file()
        assert Workspace.verify_backup(Path(saved['path']), expected_sha256=saved['sha256'])['verified']
    with TestClient(create_app(root)) as client:
        recovery = payload(client.get('/api/workspace/recovery'))
        assert not recovery['migration_occurred']
        assert recovery['pre_migration_backup']['path'] == saved['path']
        assert recovery['pre_migration_backup']['available']
        Path(saved['path']).rename(outside / 'temporarily-disconnected.zip')
        assert not payload(client.get('/api/workspace/recovery'))['pre_migration_backup']['available']


def test_schema_five_without_migration_history_remains_readable(tmp_path):
    root = tmp_path / 'workspace'
    Workspace(root).add('orders.csv', pl.DataFrame({'id': [1]}))
    with sqlite3.connect(root / 'catalog.sqlite3') as db:
        db.execute('DROP TABLE workspace_migration_backups')
    with TestClient(create_app(root)) as client:
        recovery = payload(client.get('/api/workspace/recovery'))
        assert recovery['pre_migration_backup'] is None and not recovery['migration_occurred']
        assert len(payload(client.get('/api/datasets'))) == 1


def test_restore_updates_migration_backup_information(tmp_path):
    root = tmp_path / 'workspace'
    Workspace(root).add('old.csv', pl.DataFrame({'id': [1]}))
    with closing(sqlite3.connect(root / 'catalog.sqlite3')) as db, db:
        db.execute('ALTER TABLE versions DROP COLUMN snapshot_sha256')
        db.execute('PRAGMA user_version=4')
    replacement = Workspace(tmp_path / 'replacement')
    replacement.add('new.csv', pl.DataFrame({'id': [2]}))
    archive = tmp_path / 'replacement.zip'
    replacement.backup(archive)
    with TestClient(create_app(root)) as client:
        before = payload(client.get('/api/workspace/recovery'))
        assert before['migration_occurred'] and before['pre_migration_backup']['available']
        restored = client.post('/api/workspace/restore', files={'file': ('backup.zip', archive.read_bytes())})
        assert restored.is_success, restored.text
        after = payload(client.get('/api/workspace/recovery'))
        assert not after['migration_occurred'] and after['pre_migration_backup'] is None
        assert Path(before['pre_migration_backup']['path']).exists()


def test_cli_backup_places_preupgrade_copy_on_output_disk(tmp_path):
    root = tmp_path / 'workspace'
    Workspace(root).add('orders.csv', pl.DataFrame({'id': [1]}))
    with sqlite3.connect(root / 'catalog.sqlite3') as db:
        db.execute('ALTER TABLE versions DROP COLUMN snapshot_sha256')
        db.execute('PRAGMA user_version=4')
    outside = tmp_path / 'other-disk'
    outside.mkdir()
    destination = outside / 'workspace.zip'
    destination.write_bytes(b'existing')
    runner = CliRunner()
    rejected = runner.invoke(app, ['backup', str(destination), '--workspace', str(root)])
    assert rejected.exit_code == 2 and destination.read_bytes() == b'existing'
    with sqlite3.connect(root / 'catalog.sqlite3') as db:
        assert db.execute('PRAGMA user_version').fetchone()[0] == 4
    destination.unlink()
    created = runner.invoke(app, ['backup', str(destination), '--workspace', str(root)])
    assert created.exit_code == 0, created.output
    receipt = json.loads(created.stdout)
    assert destination.is_file() and Path(receipt['pre_migration_backup']['path']).parent == outside
    assert Workspace.verify_backup(destination)['verified']
    assert Workspace.verify_backup(Path(receipt['pre_migration_backup']['path']))['verified']


def test_local_import_filter_edit_history_and_export(tmp_path):
    source = tmp_path / "orders.csv"
    source.write_bytes(CSV)
    fingerprint = sha256(source.read_bytes()).digest()
    catalog = tmp_path / "catalog"
    with TestClient(create_app(catalog)) as client:
        upload = payload(client.post("/api/uploads", files={"file": (source.name, source.read_bytes())}))
        assert upload["delimiter"] == ";"
        root = "/api/uploads/" + upload["token"]
        assert payload(client.post(root + "/preview", json={}))["total"] == 3
        dataset = payload(client.post(root + "/commit", json={}))
        url = "/api/datasets/" + dataset["id"]
        page = payload(client.post(url + "/rows", json={
            "search": "paris", "sort": "quantity", "descending": True,
            "filters": [{"column": "id", "op": "gte", "value": "1"}],
        }))
        assert page["indices"] == [2, 0]
        edit = {"op": "edit", "column": "quantity", "row": page["indices"][0], "value": "15"}
        clean_preview = payload(client.post(url + "/clean", json={"step": edit, "revision": 0}))
        assert clean_preview["preview"]["rows"][2]["quantity"] == 15
        assert payload(client.post(url + "/rows", json={}))["rows"][2]["quantity"] == 9
        changed = payload(client.post(url + "/clean", json={
            "step": edit, "revision": 0, "preview": False, "input_versions": clean_preview["input_versions"], "preview_token": clean_preview["preview_token"],
        }))
        assert changed["dataset"]["can_undo"]
        assert client.post(url + "/clean", json={"step": edit, "revision": 0, "preview": False}).status_code == 409
        assert payload(client.post(url + "/history/undo", json={"revision": 1}))["can_redo"]
    with TestClient(create_app(catalog)) as client:
        assert payload(client.post(url + "/rows", json={}))["rows"][2]["quantity"] == 9
        assert payload(client.post(url + "/history/redo", json={"revision": 2}))["revision"] == 3
        response = client.post(url + "/export", json={"format": "csv", "split_rows": 2, "fields": ["id", "quantity"]})
        assert response.is_success
        with ZipFile(BytesIO(response.content)) as archive:
            assert len(archive.namelist()) == 2
            assert b"3,15" in archive.read(archive.namelist()[1])
        assert sha256(source.read_bytes()).digest() == fingerprint


def test_pipeline_quality_compare_query_and_origin(tmp_path):
    with TestClient(create_app(tmp_path)) as client:
        data = payload(client.post("/api/demo"))
        alias = data["alias"]
        url = "/api/datasets/" + data["id"]
        rules = [{"column": "unit_price", "type": "required"}]
        pipeline = {
            "revision": data["revision"], "steps": [{"op": "fill_missing", "column": "unit_price", "method": "median"}],
            "options": {"rules": rules, "profile": True},
        }
        initial = payload(client.post(url + "/quality", json={"rules": rules}))
        assert initial["dimensions"]["business_rules"] < 100
        preview = payload(client.post(url + "/pipeline", json=pipeline))
        task = payload(client.post(url + "/pipeline", json=pipeline | {
            "preview": False, "input_versions": preview["input_versions"], "preview_token": preview["preview_token"],
        }))
        import time as time_module
        for _ in range(100):
            task = payload(client.get(f"/api/pipeline-jobs/{task['id']}"))
            if task["state"] in {"succeeded", "failed", "cancelled"}:
                break
            time_module.sleep(0.01)
        assert task["state"] == "succeeded"
        assert task["result"]["quality"]["dimensions"]["business_rules"] == 100
        statement = f"SELECT * FROM {alias} WHERE unit_price IS NOT NULL LIMIT 5"
        sql_preview = payload(client.post("/api/sql", json={"sql": statement}))
        result = payload(client.post("/api/sql", json={"sql": statement, "save": True, "save_token": sql_preview["save_token"]}))
        comparison = payload(client.post("/api/compare", json={
            "old_id": data["id"], "new_id": result["dataset"]["id"], "keys": ["order_id"],
        }))
        assert comparison["added"] == 0 and comparison["removed"] == data["rows"] - 5
        assert client.post("/api/sql", json={"sql": "CREATE TABLE item(id INT)"}).status_code == 400
        assert client.post("/api/demo", headers={"Origin": "https://example.org"}).status_code == 403


def test_pipeline_preview_explicit_cancel_stops_worker(tmp_path, monkeypatch):
    from threading import Event, Thread

    workspace = Workspace(tmp_path / 'workspace')
    dataset = workspace.add('orders', pl.DataFrame({'id': [1]}))
    started = Event()

    def blocked_preview(*args, cancel_event, **kwargs):
        started.set()
        assert cancel_event.wait(4)
        raise InterruptedError('Pipeline cancelled at a safe step boundary.')

    monkeypatch.setattr(api_module, 'run_pipeline', blocked_preview)
    with TestClient(create_app(workspace.root)) as client:
        operation = 'a' * 32
        response = []
        worker = Thread(target=lambda: response.append(client.post(f"/api/datasets/{dataset['id']}/pipeline", json={
            'revision': 0, 'steps': [], 'operation_id': operation,
        })))
        worker.start()
        try:
            assert started.wait(3)
            url = f'/api/pipeline-previews/{operation}'
            assert client.delete(url).json() == {'phase': 'cancelling'}
        finally:
            worker.join(5)
        assert response and response[0].json()['error']['code'] == 'cancelled'
        assert client.delete(url).status_code == 404
        assert workspace.get(dataset['id'])['revision'] == 0


def test_pipeline_rechecks_inputs_at_enqueue(tmp_path, monkeypatch):
    workspace = Workspace(tmp_path / 'workspace')
    primary = workspace.add('primary.parquet', pl.DataFrame({'id': [1]}))
    secondary = workspace.add('secondary.parquet', pl.DataFrame({'id': [2]}))
    request = {'revision': 0, 'steps': [{'op': 'append', 'other_id': secondary['id']}],
               'options': {'version': 1, 'profile': False}}
    with TestClient(create_app(tmp_path / 'workspace')) as client:
        preview = payload(client.post(f"/api/datasets/{primary['id']}/pipeline", json=request))
        original = Workspace.snapshot_inputs

        def change_after_snapshot(self, identifier, revision, additional=(), **options):
            captured = original(self, identifier, revision, additional, **options)
            self.commit(secondary['id'], 0, pl.DataFrame({'id': [3]}), {'op': 'edit'})
            return captured

        monkeypatch.setattr(Workspace, 'snapshot_inputs', change_after_snapshot)
        response = client.post(f"/api/datasets/{primary['id']}/pipeline", json=request | {
            'preview': False, 'input_versions': preview['input_versions'], 'preview_token': preview['preview_token'],
        })
        assert response.status_code == 409
        assert workspace.get(primary['id'])['revision'] == 0


def test_task_history_can_find_older_retained_task_by_exact_id(tmp_path):
    root = tmp_path / 'workspace'
    workspace = Workspace(root)
    dataset = workspace.add('source.csv', pl.DataFrame({'id': [1]}))
    for index in range(101):
        workspace.save_pipeline_task({
            'id': f'{index:032x}', 'dataset': dataset['id'], 'revision': 0,
            'kind': 'cleaning', 'state': 'failed', 'progress': 0, 'phase': 'failed',
            'created_at': float(index), 'finished_at': float(index), 'error': 'example',
            'result': None, 'input_versions': [dataset | {'revision': 0}],
        })
    with TestClient(create_app(root)) as client:
        recent = payload(client.get('/api/jobs'))
        old_id = f'{0:032x}'
        assert len(recent) == 100 and all(item['id'] != old_id for item in recent)
        found = payload(client.get('/api/jobs', params={'task_id': old_id}))
        assert len(found) == 1 and found[0]['id'] == old_id
        assert found[0]['dataset_id'] == dataset['id'] and found[0]['state'] == 'failed'
        assert payload(client.get('/api/jobs', params={'task_id': 'does-not-exist'})) == []
        assert client.get('/api/jobs', params={'task_id': 'x' * 129}).status_code == 400


def test_pipeline_job_uses_frozen_secondary_input_revision(tmp_path):
    from datakit import __version__

    workspace = Workspace(tmp_path / "workspace")
    primary = workspace.add("primary.parquet", pl.DataFrame({"id": [1]}))
    secondary = workspace.add("secondary.parquet", pl.DataFrame({"id": [2]}))
    with TestClient(create_app(tmp_path / "workspace")) as client:
        preview = payload(client.post(f"/api/datasets/{primary['id']}/pipeline", json={
            "revision": primary["revision"],
            "steps": [{"op": "append", "other_id": secondary["id"]}],
            "options": {"version": 1, "profile": False},
        }))
        preview_versions = preview["input_versions"]
        changed = workspace.frame(secondary["id"], secondary["revision"]).with_columns(pl.lit(3).alias("id"))
        workspace.commit(secondary["id"], secondary["revision"], changed, {"op": "edit"})
        stale = client.post(f"/api/datasets/{primary['id']}/pipeline", json={
            "revision": primary["revision"], "preview": False, "input_versions": preview_versions,
            "steps": [{"op": "append", "other_id": secondary["id"]}],
            "options": {"version": 1, "profile": False},
        })
        assert stale.status_code == 409
        fresh_preview = payload(client.post(f"/api/datasets/{primary['id']}/pipeline", json={
            "revision": primary["revision"],
            "steps": [{"op": "append", "other_id": secondary["id"]}],
            "options": {"version": 1, "profile": False},
        }))
        apply_path = f"/api/datasets/{primary['id']}/pipeline"
        submitted = {
            "task_id": "a" * 32,
            "revision": primary["revision"], "preview": False, "input_versions": fresh_preview["input_versions"], "preview_token": fresh_preview["preview_token"],
            "steps": [{"op": "append", "other_id": secondary["id"]}],
            "options": {"version": 1, "profile": False},
        }
        response = client.post(apply_path, json=submitted)
        assert response.status_code == 202, response.text
        task = response.json()
        assert task["state"] in {"queued", "running", "succeeded"}
        # A later edit to the secondary table must not alter this job's captured input.
        newer = workspace.get(secondary["id"])
        changed = workspace.frame(secondary["id"], newer["revision"]).with_columns(pl.lit(4).alias("id"))
        workspace.commit(secondary["id"], newer["revision"], changed, {"op": "edit"})
        for _ in range(100):
            task = payload(client.get(f"/api/pipeline-jobs/{task['id']}"))
            if task["state"] in {"succeeded", "failed", "cancelled"}:
                break
            import time as time_module
            time_module.sleep(0.01)
        assert task["state"] == "succeeded", task
        assert task["result"]["input_versions"][1]["revision"] == 1
        rows = payload(client.post(f"/api/datasets/{primary['id']}/rows", json={}))
        assert [row["id"] for row in rows["rows"]] == [1, 3]
        pinned_export = client.post(f"/api/datasets/{primary['id']}/export", json={
            "format": "csv", "revision": task["result"]["dataset"]["revision"],
        })
        assert pinned_export.is_success and b"3" in pinned_export.content
        later = workspace.frame(primary["id"], task["result"]["dataset"]["revision"]).with_columns(pl.lit(4).alias("id"))
        workspace.commit(primary["id"], task["result"]["dataset"]["revision"], later, {"op": "edit"})
        assert client.post(f"/api/datasets/{primary['id']}/export", json={
            "format": "csv", "revision": task["result"]["dataset"]["revision"],
        }).status_code == 409
    with TestClient(create_app(tmp_path / "workspace")) as restarted:
        recovered = payload(restarted.post(apply_path, json=submitted))
        assert recovered["id"] == submitted["task_id"]
        assert recovered["state"] == "succeeded"
        assert recovered["result"]["dataset"]["revision"] == 1
        assert restarted.post(apply_path, json=submitted | {"steps": []}).status_code == 409
        receipt, = payload(restarted.get("/api/jobs"))
        assert receipt["id"] == recovered["id"] and receipt["state"] == "succeeded"
        assert receipt["input_versions"] == fresh_preview["input_versions"]
        assert receipt["output_revision"] == 1 and receipt["can_download_delivery"]
        download = payload(restarted.post(f"/api/pipeline-jobs/{receipt['id']}/delivery"))
        archive = restarted.get(f"/api/convert/downloads/{download['download_token']}")
        assert archive.is_success
        with ZipFile(BytesIO(archive.content)) as package:
            manifest = json.loads(package.read("manifest.json"))
            output = package.read(manifest["output"]["path"])
            assert manifest["result_revision"] == 1 and manifest["run_engine_version"] == __version__
            assert sha256(output).hexdigest() == manifest["output"]["sha256"]
            assert pl.read_parquet(BytesIO(output))["id"].to_list() == [1, 3]
        current = workspace.get(primary["id"])
        previous = workspace.move(primary["id"], current["revision"], -1)
        before_pipeline = workspace.move(primary["id"], previous["revision"], -1)
        replacement = pl.DataFrame({"id": [5]})
        workspace.commit(primary["id"], before_pipeline["revision"], replacement, {"op": "edit"})
        assert restarted.post(f"/api/pipeline-jobs/{receipt['id']}/delivery").status_code == 404


def test_cleaning_job_cancels_before_commit_and_recovers_its_committed_receipt(tmp_path, monkeypatch):
    from threading import Event
    from time import monotonic, sleep

    root = tmp_path / "workspace"
    workspace = Workspace(root)
    dataset = workspace.add("source.csv", pl.DataFrame({"id": [1, 1, 2]}))
    path = f"/api/datasets/{dataset['id']}/clean"
    step = {"op": "deduplicate", "columns": ["id"]}

    def wait_for_terminal(client, task_id):
        deadline = monotonic() + 4
        while monotonic() < deadline:
            job = payload(client.get(f"/api/jobs/{task_id}"))
            if job["state"] in {"succeeded", "failed", "cancelled"}:
                return job
            sleep(0.01)
        pytest.fail("Cleaning task did not reach a terminal state.")

    with TestClient(create_app(root)) as client:
        preview = payload(client.post(path, json={"step": step, "revision": 0}))
        options = {
            "step": step, "revision": 0, "preview": False, "input_versions": preview["input_versions"],
            "preview_token": preview["preview_token"],
        }
        started, release = Event(), Event()

        def block_transform(*args, **kwargs):
            started.set()
            if not release.wait(3):
                raise RuntimeError("The test did not release the transform.")
            return transform(*args, **kwargs)

        cancelled = "1" * 32
        with monkeypatch.context() as patch:
            patch.setattr(api_module, "transform", block_transform)
            assert client.post(path, json=options | {"task_id": cancelled}).status_code == 202
            try:
                assert started.wait(2)
                assert payload(client.get(f"/api/jobs/{cancelled}"))["phase"] == "applying cleaning step"
                payload(client.delete(f"/api/jobs/{cancelled}"))
            finally:
                release.set()
            assert wait_for_terminal(client, cancelled)["state"] == "cancelled"
        assert workspace.get(dataset["id"])["revision"] == 0

        save_task = Workspace.save_pipeline_task

        def lose_terminal_write(self, task):
            if task["state"] == "succeeded":
                raise OSError("Simulated loss before saving final task status.")
            save_task(self, task)

        completed = "2" * 32
        submitted = options | {"task_id": completed}
        with monkeypatch.context() as patch:
            patch.setattr(Workspace, "save_pipeline_task", lose_terminal_write)
            assert client.post(path, json=submitted).status_code == 202
            assert wait_for_terminal(client, completed)["result"]["dataset"]["rows"] == 2
        assert workspace.pipeline_task(completed)["state"] == "committing"

    with TestClient(create_app(root)) as restarted:
        job = payload(restarted.post(path, json=submitted))
        assert job["id"] == completed and job["state"] == "succeeded"
        assert job["result"]["dataset"]["revision"] == 1
        assert restarted.post(path, json=submitted | {"step": {"op": "drop_missing"}}).status_code == 409
        assert workspace.get(dataset["id"])["revision"] == 1
        receipts = payload(restarted.get("/api/jobs"))
        assert [(receipt["id"], receipt["kind"], receipt["state"]) for receipt in receipts] == [
            (completed, "cleaning", "succeeded"), (cancelled, "cleaning", "cancelled"),
        ]


def test_pipeline_restart_marks_uncommitted_task_failed(tmp_path):
    root = tmp_path / "workspace"
    workspace = Workspace(root)
    dataset = workspace.add("source.csv", pl.DataFrame({"id": [1]}))
    workspace.save_pipeline_task({
        "id": "interrupted-task", "dataset": dataset["id"], "revision": dataset["revision"],
        "state": "running", "progress": 50, "phase": "step 1/2", "created_at": 1.0,
        "finished_at": None, "error": None, "result": None, "input_versions": [],
    })
    with TestClient(create_app(root)) as restarted:
        task = payload(restarted.get("/api/pipeline-jobs/interrupted-task"))
        assert task["state"] == "failed"
        assert "previous dataset revision is intact" in task["error"]
        assert workspace.get(dataset["id"])["revision"] == dataset["revision"]


def test_pipeline_restart_recovers_the_original_committed_version(tmp_path):
    root = tmp_path / "workspace"
    workspace = Workspace(root)
    dataset = workspace.add("source.csv", pl.DataFrame({"id": [1]}))
    workspace.save_pipeline_task({
        "id": "committed-task", "dataset": dataset["id"], "revision": 0,
        "state": "committing", "progress": 95, "phase": "saving result", "created_at": 1.0,
        "finished_at": None, "error": None, "result": {"input_versions": []}, "input_versions": [],
    })
    output = workspace.frame(dataset["id"], 0).with_columns(pl.lit(2).alias("id"))
    workspace.commit(dataset["id"], 0, output, {
        "op": "pipeline", "task_id": "committed-task", "result_revision": 1,
    })
    later = workspace.frame(dataset["id"], 1).with_columns(pl.lit(3).alias("id"))
    workspace.commit(dataset["id"], 1, later, {"op": "edit"})

    assert workspace.recover_pipeline_tasks() == 1
    task = workspace.pipeline_task("committed-task")
    assert task["state"] == "succeeded"
    assert task["result"]["dataset"]["revision"] == 1
    assert task["result"]["dataset"]["rows"] == 1


def test_workspace_allows_only_one_active_api_server(tmp_path):
    root = tmp_path / "workspace"
    with TestClient(create_app(root)):
        with pytest.raises(RuntimeError, match="Another DataKit server"):
            with TestClient(create_app(root)):
                pass


def test_import_preview_locks_field_types_and_reports_invalid_source_rows(tmp_path):
    with TestClient(create_app(tmp_path / "workspace")) as client:
        upload = payload(client.post("/api/uploads", files={
            "file": ("orders.csv", b"order_id,amount,quantity\n001,12345678901234567890.1200,2\n002,invalid,3\n"),
        }))
        options = {"column_types": {"order_id": "text", "amount": "decimal", "quantity": "integer"}}
        preview = payload(client.post(f"/api/uploads/{upload['token']}/preview", json=options))
        assert preview["rows"][0]["order_id"] == "001"
        assert preview["rows"][0]["amount"] == "12345678901234567890.12"
        assert preview["type_locks"][1]["invalid_count"] == 1
        assert preview["invalid_lock_values"] == 1 and preview["invalid_lock_fields"] == 1
        assert preview["type_locks"][1]["examples"] == [{"row": 3, "value": "invalid", "line_start": 3, "line_end": 3}]
        denied = client.post(f"/api/uploads/{upload['token']}/commit", json=options)
        assert denied.status_code == 400 and 'will become null' in denied.json()['detail']
        imported = payload(client.post(f"/api/uploads/{upload['token']}/commit", json=options | {'accept_invalid': True}))
        assert imported["columns"][0]["dtype"] == "String"
        assert imported["columns"][1]["dtype"].startswith("Decimal")


def test_csv_type_locks_apply_before_inference_for_oversized_numbers(tmp_path):
    identifier = '9' * 42
    source = f'order_id,amount,note\n{identifier},{identifier},\n00012,12.34,""\n00013,1.00,NULL\n'.encode()
    options = {'column_types': {'order_id': 'text', 'amount': 'decimal'}}
    path = tmp_path / 'orders.csv'
    path.write_bytes(source)
    diagnostics = []
    frame = read_file(path, column_types=options['column_types'], diagnostics=diagnostics, warnings=[])
    assert frame['order_id'].to_list() == [identifier, '00012', '00013']
    assert frame['amount'].to_list() == [None, Decimal('12.34'), Decimal('1.00')]
    assert frame['note'].to_list() == [None, '', 'NULL']
    assert next(item for item in diagnostics if item['column'] == 'amount')['invalid_count'] == 1
    with TestClient(create_app(tmp_path / 'workspace')) as client:
        upload = payload(client.post('/api/uploads', files={'file': ('orders.csv', source)}))
        endpoint = '/api/uploads/' + upload['token']
        preview = payload(client.post(endpoint + '/preview', json=options))
        assert preview['rows'][0]['order_id'] == identifier
        assert next(item for item in preview['type_locks'] if item['column'] == 'amount')['invalid_count'] == 1
        dataset = payload(client.post(endpoint + '/commit', json=options | {'accept_invalid': True}))
        page = payload(client.post('/api/datasets/' + dataset['id'] + '/rows', json={}))
        assert [row['note'] for row in page['rows']] == [None, '', 'NULL']
        assert page['rows'][0]['order_id'] == identifier


def test_json_inference_changes_require_acceptance_or_preservation(tmp_path):
    source = b'[{"value":9007199254740993},{"value":0.1}]'
    with TestClient(create_app(tmp_path / 'workspace')) as client:
        staged = payload(client.post('/api/uploads', files={'file': ('orders.json', source)}))
        path = f"/api/uploads/{staged['token']}"
        preview = payload(client.post(path + '/preview', json={}))
        assert preview['representation_changed_fields'] == 1
        assert preview['representation_changed_values'] == 1
        assert client.post(path + '/commit', json={}).status_code == 400
        safe = {'json_text_columns': ['value']}
        safe_preview = payload(client.post(path + '/preview', json=safe))
        assert safe_preview['representation_changed_values'] == 0
        saved = payload(client.post(path + '/commit', json=safe))
        rows = payload(client.post(f"/api/datasets/{saved['id']}/rows", json={}))
        assert rows['rows'][0]['value'] == '9007199254740993'
        second = payload(client.post('/api/uploads', files={'file': ('orders.json', source)}))
        changed = payload(client.post(f"/api/uploads/{second['token']}/commit", json={'accept_representation_change': True}))
        origin = Workspace(tmp_path / 'workspace').import_source_for_snapshot(changed['id'], 0, 0)
        assert origin['accepted_import_findings'] == {'items': [{'kind': 'json_representation', 'column': 'value', 'count': 1}], 'omitted': 0}


def test_delimited_import_projects_fidelity_fields_and_preserves_source_positions(tmp_path, monkeypatch):
    source = tmp_path / "projected.csv"
    source.write_bytes('notes,,column_2,locked\r\n"a\r\nb",001,keep,invalid\r\n'.encode("utf-16"))
    read_csv = pl.read_csv
    projections = []

    def observed(*args, **kwargs):
        if "columns" in kwargs:
            projections.append(kwargs["columns"])
        return read_csv(*args, **kwargs)

    monkeypatch.setattr(pl, "read_csv", observed)
    diagnostics, warnings = [], []
    frame = read_file(source, column_types={"locked": "integer"}, diagnostics=diagnostics, warnings=warnings)
    assert projections == [["", "locked"]]
    assert frame.columns == ["notes", "column_2_2", "column_2", "locked"]
    assert frame.row(0) == ("a\r\nb", 1, "keep", None)
    assert diagnostics[0]["examples"] == [{"row": 2, "value": "invalid", "line_start": 2, "line_end": 3}]
    numeric = next(item for item in warnings if item["kind"] == "numeric_representation")
    assert numeric["column"] == "column_2_2"
    assert numeric["examples"] == [
        {"row": 2, "original_value": "001", "converted_value": 1, "line_start": 2, "line_end": 3},
    ]


def test_import_rejects_oversized_parquet_before_decode_and_bounds_other_formats(tmp_path, monkeypatch):
    from datakit import files

    source = tmp_path / "oversized.parquet"
    pl.DataFrame({"id": range(500)}).write_parquet(source)
    monkeypatch.setattr(files, "MAX_PROCESSING_BYTES", 256)

    def forbid_decode(*args, **kwargs):
        pytest.fail("Import decoded a Parquet file past its metadata budget.")

    with TestClient(create_app(tmp_path / "workspace")) as client:
        monkeypatch.setattr(pl, "read_parquet", forbid_decode)
        response = client.post("/api/uploads", files={"file": (source.name, source.read_bytes())})
        assert response.status_code == 400 and response.json()["error"]["code"] == "resource_limit"
        staged = payload(client.post("/api/uploads", files={"file": ("text.csv", b"text\n" + b"a" * 500 + b"\n")}))
        for action in ("preview", "commit"):
            response = client.post(f"/api/uploads/{staged['token']}/{action}", json={})
            assert response.status_code == 400 and response.json()["error"]["code"] == "resource_limit"
        assert payload(client.get("/api/datasets")) == []


def test_transcoded_json_import_preserves_records_and_accepts_blank_jsonl(tmp_path):
    source = tmp_path / "records.json"
    source.write_text('[{"text":"订单"}]', encoding="utf-16")
    assert read_file(source).to_dicts() == [{"text": "订单"}]
    blank = tmp_path / "blank.jsonl"
    blank.write_text(' \r\n', encoding="utf-16")
    assert read_file(blank).is_empty()


def test_import_preview_pages_fields_and_diagnostics_without_reloading_the_table(tmp_path, monkeypatch):
    root = tmp_path / 'workspace'
    filler = [f'field_{index}' for index in range(26)]
    names = ['text', *filler, 'order_id', 'locked']
    long_text = '长值' * 3000
    invalid_value = 'invalid' * 400
    values = [long_text, *(['normal'] * len(filler)), '001', invalid_value]
    source = (','.join(names) + '\n' + ','.join(values) + '\n').encode()
    options = {'column_types': {'locked': 'integer'}}

    def forbid(*args, **kwargs):
        pytest.fail('A cached preview reread the source or materialized the entire snapshot.')

    with TestClient(create_app(root)) as client:
        staged = payload(client.post('/api/uploads', files={'file': ('wide.csv', source)}))
        path = f"/api/uploads/{staged['token']}"
        first = payload(client.post(path + '/preview', json=options))
        assert first['field_total'] == len(names) and first['next_field_offset'] == 24
        assert first['invalid_lock_fields'] == 1 and first['invalid_lock_values'] == 1 and first['type_locks'] == []
        assert first['representation_changed_fields'] == 1 and first['representation_changed_values'] == 1
        assert first['flagged_fields'] == 2 and first['import_warnings'] == []
        assert first['truncated_cells'] == [{'text': 'shortened'}]
        assert first['rows'][0]['text'] == long_text[:240] + '…'

        with monkeypatch.context() as patch:
            patch.setattr(pl, 'read_parquet', forbid)
            patch.setattr(api_module, 'read_file', forbid)
            second = payload(client.post(path + '/preview?field_offset=24', json=options))
            assert [column['name'] for column in second['columns']] == names[24:]
            assert second['next_field_offset'] is None
            flagged = payload(client.post(path + '/preview?flagged_only=true', json=options))
            assert [column['name'] for column in flagged['columns']] == ['order_id', 'locked']
            assert flagged['import_warnings'][0]['examples'][0]['original_value'] == '001'
            assert flagged['type_locks'][0]['examples'][0]['value'] == invalid_value[:256] + '…'
            assert flagged['diagnostics_shortened'] is True
            found = payload(client.post(path + '/preview?field_search=LOCK', json=options))
            assert [column['name'] for column in found['columns']] == ['locked']

        denied = client.post(path + '/commit', json=options | {'accept_invalid': True})
        assert denied.status_code == 400 and 'change during type inference' in denied.json()['detail']
        imported = payload(client.post(path + '/commit', json=options | {'accept_invalid': True, 'accept_representation_change': True}))
        actual = Workspace(root).frame(imported['id'], 0)
        assert actual.width == len(names)
        assert actual.row(0, named=True)['text'] == long_text
        history = payload(client.get(f"/api/datasets/{imported['id']}/history"))
        assert history['steps'][0]['source']['representation_changes_accepted'] is True
        summary = history['steps'][0]['source']['accepted_import_findings']
        assert summary == {'items': [{'kind': 'invalid_conversion', 'column': 'locked', 'count': 1},
                                     {'kind': 'numeric_representation', 'column': 'order_id', 'count': 1}], 'omitted': 0}
        assert invalid_value not in json.dumps(summary)


def test_import_finding_summary_has_bounded_size_and_no_sample_values():
    findings = [{'column': f'field_{index}', 'invalid_count': 1, 'examples': [{'value': 'private'}]} for index in range(130)]
    result = api_module.import_finding_summary(findings, [])
    assert len(result['items']) == 100 and result['omitted'] == 30
    assert 'private' not in json.dumps(result)


def test_import_preview_bounds_json_bytes_and_marks_oversized_nested_values(tmp_path, monkeypatch):
    root = tmp_path / 'workspace'
    source = tmp_path / 'values.parquet'
    full_text = '\u0000' * 370
    pl.DataFrame({'nested': [['长' * 3000], None] * 4, 'text': [full_text] * 8}).write_parquet(source)
    monkeypatch.setattr(api_module, 'MAX_IMPORT_PREVIEW_BYTES', 2500)

    with TestClient(create_app(root)) as client:
        staged = payload(client.post('/api/uploads', files={'file': (source.name, source.read_bytes())}))
        path = f"/api/uploads/{staged['token']}/preview"
        result = client.post(path, json={})
        assert len(result.content) <= 2500
        preview = payload(result)
        assert preview['row_preview_limited'] and preview['total'] == 8
        assert preview['rows'][0]['nested'] is None
        assert preview['truncated_cells'][0] == {'nested': 'omitted', 'text': 'shortened'}
        assert preview['rows'][0]['text'] == full_text[:240] + '…'
        nested_only = payload(client.post(path + '?field_search=nested', json={}))
        assert nested_only['rows'][1]['nested'] is None
        assert nested_only['truncated_cells'][1] == {}


def test_excel_numeric_cells_infer_numbers_only_when_exact(tmp_path):
    workbook = Workbook()
    workbook.active.title = 'Amounts'
    workbook.active.append(['amount', 'order_id'])
    workbook.active.append([1, '001'])
    workbook.active.append([0.25, '002'])
    wide = workbook.create_sheet('Large integer')
    wide.append(['amount'])
    wide.append([99])
    wide.append([0.25])
    source = BytesIO()
    workbook.save(source)
    path = tmp_path / 'amounts.xlsx'
    # Write the exact integer into the worksheet XML so the generator cannot round it first.
    with ZipFile(source) as original, ZipFile(path, 'w') as saved:
        for name in original.namelist():
            data = original.read(name)
            if name == 'xl/worksheets/sheet2.xml':
                data = data.replace(b'<v>99</v>', b'<v>9007199254740993</v>')
            saved.writestr(name, data)

    amounts = read_file(path, 'Amounts')
    assert amounts.schema['amount'] == pl.Float64 and amounts['amount'].to_list() == [1.0, 0.25]
    assert amounts['order_id'].to_list() == ['001', '002']
    with pytest.raises(ValueError, match='requires text conversion'):
        read_file(path, 'Large integer')
    warnings = []
    fallback = read_file(path, 'Large integer', warnings=warnings)
    assert fallback['amount'].to_list() == ['9007199254740993', '0.25']
    assert [warning['kind'] for warning in warnings] == ['unrepresentable']
    exact = read_file(path, 'Large integer', column_types={'amount': 'decimal'})
    assert exact['amount'].to_list() == [Decimal('9007199254740993'), Decimal('0.25')]
    locked = read_file(path, 'Amounts', column_types={'amount': 'text'})
    assert locked['amount'].to_list() == ['1', '0.25']


def test_workbook_sheet_import_keeps_successes_and_retries_only_failed_sheets(tmp_path):
    workbook = Workbook()
    orders = workbook.active
    orders.title = "Orders"
    orders.append(["order_id", "amount"])
    orders.append(["001", 12.50])
    notes = workbook.create_sheet("Notes")
    notes.append(["note"])
    notes.append(["ready"])
    source = BytesIO()
    workbook.save(source)
    with TestClient(create_app(tmp_path / "workspace")) as client:
        upload = payload(client.post("/api/uploads", files={
            "file": ("batch.xlsx", source.getvalue(), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
        }))
        partial = payload(client.post(f"/api/uploads/{upload['token']}/commit-sheets", json={
            "selections": ["Orders", "Notes"],
            "column_types_by_selection": {"Orders": {"order_id": "text"}, "Notes": {"missing": "integer"}},
        }))
        assert len(partial["datasets"]) == 1
        assert partial["datasets"][0]["name"].endswith("Orders.xlsx")
        assert partial["failures"][0]["selection"] == "Notes"
        replay = payload(client.post(f"/api/uploads/{upload['token']}/commit-sheets?keep_staged=true", json={
            "selections": ["Orders"], "column_types_by_selection": {"Orders": {"order_id": "text"}},
        }))
        assert replay["datasets"] == partial["datasets"] and not replay["failures"]
        retried = payload(client.post(f"/api/uploads/{upload['token']}/commit-sheets", json={"selections": ["Notes"]}))
        assert len(retried["datasets"]) == 1
        assert retried["failures"] == [] and retried["pending"] is False
        assert len(payload(client.get("/api/datasets"))) == 2


def test_workbook_sheet_requires_confirmation_before_importing_invalid_values(tmp_path):
    workbook = Workbook()
    workbook.active.title = 'Orders'
    workbook.active.append(['amount'])
    workbook.active.append(['not-a-number'])
    source = BytesIO()
    workbook.save(source)
    with TestClient(create_app(tmp_path / 'workspace')) as client:
        upload = payload(client.post('/api/uploads', files={'file': ('orders.xlsx', source.getvalue())}))
        path = f"/api/uploads/{upload['token']}"
        settings = {'selections': ['Orders'], 'column_types_by_selection': {'Orders': {'amount': 'decimal'}}}
        preview = payload(client.post(path + '/preview', json={'selection': 'Orders', 'column_types': {'amount': 'decimal'}}))
        assert preview['invalid_lock_values'] == 1
        denied = payload(client.post(path + '/commit-sheets?keep_staged=true', json=settings))
        assert denied['datasets'] == [] and 'will become null' in denied['failures'][0]['error']
        confirmed = payload(client.post(path + '/commit-sheets?keep_staged=true', json=settings | {'accept_invalid': True}))
        assert len(confirmed['datasets']) == 1 and confirmed['failures'] == []
        assert payload(client.post(path + '/commit-sheets?keep_staged=true', json=settings))['datasets'] == []


def test_kept_workbook_commits_one_sheet_and_replays_without_duplicates(tmp_path, monkeypatch):
    workbook = Workbook()
    workbook.active.title = "Orders"
    workbook.active.append(["id"])
    workbook.active.append(["001"])
    workbook.create_sheet("Notes").append(["note"])
    source = BytesIO()
    workbook.save(source)
    parsed_sheets = []

    def count_read(path, **options):
        parsed_sheets.append(options.get("selection"))
        return read_file(path, **options)

    monkeypatch.setattr(api_module, "read_file", count_read)
    with TestClient(create_app(tmp_path / "workspace")) as client:
        upload = payload(client.post("/api/uploads", files={"file": ("batch.xlsx", source.getvalue())}))
        path = f"/api/uploads/{upload['token']}"
        commit = path + "/commit-sheets?keep_staged=true"
        orders = {"selection": "Orders", "column_types": {"id": "text"}}
        assert payload(client.post(path + "/preview", json=orders))["rows"][0]["id"] == "001"
        assert payload(client.post(path + "/preview", json={"selection": "Notes"}))["columns"][0]["name"] == "note"
        options = {"selections": ["Orders"], "column_types_by_selection": {"Orders": {"id": "text"}}}
        first = payload(client.post(commit, json=options))
        assert first["pending"] and first["failures"] == []
        assert payload(client.post(commit, json=options)) == first
        assert len(payload(client.get("/api/datasets"))) == 1

        changed = payload(client.post(commit, json={"selections": ["Orders"]}))
        assert changed["datasets"] == [] and changed["failures"][0]["selection"] == "Orders"
        for altered in ({"infer_types": False}, {"accept_formula_cache": True}, {"accept_xlsx_errors": True}):
            changed = payload(client.post(commit, json=options | altered))
            assert changed["datasets"] == []
            assert "already committed with different settings" in changed["failures"][0]["error"]
        assert payload(client.post(path + "/preview", json={"selection": "Notes"}))["columns"][0]["name"] == "note"
        second = payload(client.post(commit, json={"selections": ["Notes"]}))
        assert second["pending"] and second["failures"] == []
        assert parsed_sheets == ["Orders", "Notes"]
        assert payload(client.delete(path))["ok"]
        assert not client.post(path + "/preview", json={"selection": "Notes"}).is_success
        assert len(payload(client.get("/api/datasets"))) == 2


def test_import_recovery_reopens_staged_workbook_and_replays_receipts(tmp_path):
    workbook = Workbook()
    workbook.active.title = "Orders"
    workbook.active.append(["id"])
    workbook.active.append(["001"])
    workbook.create_sheet("Notes").append(["note"])
    source = BytesIO()
    workbook.save(source)
    workspace = tmp_path / "workspace"

    with TestClient(create_app(workspace)) as client:
        workspace_id = payload(client.get('/api/workspace/recovery'))['workspace_id']
        upload = payload(client.post("/api/uploads", files={"file": ("batch.xlsx", source.getvalue())}))
        csv = payload(client.post("/api/uploads", files={"file": ("orders.csv", b"id\n1\n")}))
        workbook_path = f"/api/uploads/{upload['token']}"
        csv_path = f"/api/uploads/{csv['token']}/commit"
        sheet_path = workbook_path + "/commit-sheets?keep_staged=true"
        order_options = {"selections": ["Orders"], "column_types_by_selection": {"Orders": {"id": "text"}}}
        orders = payload(client.post(sheet_path, json=order_options))["datasets"][0]
        csv_result = payload(client.post(csv_path, json={}))

    with TestClient(create_app(workspace)) as client:
        assert payload(client.get('/api/workspace/recovery'))['workspace_id'] == workspace_id
        rejected = client.post('/api/uploads/status', json={'tokens': [upload['token']], 'workspace_id': 'different-workspace'})
        assert rejected.status_code == 409
        status = payload(client.post("/api/uploads/status", json={"tokens": [upload["token"], csv["token"]], 'workspace_id': workspace_id}))
        assert status[upload["token"]] == {
            "staged": True, "file_committed": False, "sheets_committed": ["Orders"],
            "file_removed": False, "sheets_removed": [], "datasets": [orders],
        }
        assert status[csv["token"]] == {
            "staged": False, "file_committed": True, "sheets_committed": [],
            "file_removed": False, "sheets_removed": [], "datasets": [csv_result],
        }
        assert payload(client.post(csv_path, json={})) == csv_result
        assert payload(client.post(sheet_path, json=order_options))["datasets"] == [orders]
        notes = payload(client.post(workbook_path + "/preview", json={"selection": "Notes"}))
        assert notes["columns"][0]["name"] == "note"
        payload(client.post(sheet_path, json={"selections": ["Notes"]}))
        assert len(payload(client.get("/api/datasets"))) == 3
        assert payload(client.delete(workbook_path))["ok"]
        assert not (workspace / ".pending-imports" / upload["token"]).exists()


def test_import_recovery_distinguishes_removed_datasets_from_committed_receipts(tmp_path):
    workbook = Workbook()
    workbook.active.title = "Orders"
    workbook.active.append(["id"])
    workbook.active.append(["1"])
    workbook.create_sheet("Notes").append(["note"])
    source = BytesIO()
    workbook.save(source)
    with TestClient(create_app(tmp_path / "workspace")) as client:
        book = payload(client.post('/api/uploads', files={'file': ('batch.xlsx', source.getvalue())}))
        csv = payload(client.post('/api/uploads', files={'file': ('orders.csv', b'id\n1\n')}))
        sheet_path = f"/api/uploads/{book['token']}/commit-sheets?keep_staged=true"
        orders = payload(client.post(sheet_path, json={'selections': ['Orders']}))['datasets'][0]
        notes = payload(client.post(sheet_path, json={'selections': ['Notes']}))['datasets'][0]
        csv_result = payload(client.post(f"/api/uploads/{csv['token']}/commit", json={}))
        payload(client.delete('/api/datasets/' + orders['id']))
        payload(client.delete('/api/datasets/' + csv_result['id']))

        status = payload(client.post('/api/uploads/status', json={'tokens': [book['token'], csv['token']]}))
        assert set(status[book['token']]['sheets_committed']) == {'Orders', 'Notes'}
        assert status[book['token']]['sheets_removed'] == ['Orders']
        assert status[book['token']]['datasets'] == [notes]
        assert status[csv['token']]['file_committed'] and status[csv['token']]['file_removed']
        assert status[csv['token']]['datasets'] == []
        assert not client.post(f"/api/uploads/{csv['token']}/commit", json={}).is_success
        replay = payload(client.post(sheet_path, json={'selections': ['Orders']}))
        assert replay['datasets'] == [] and replay['failures']
        assert payload(client.get('/api/datasets')) == [notes]


def test_legacy_worksheet_receipt_requires_review_after_upgrade(tmp_path):
    workbook = Workbook()
    workbook.active.title = "Orders"
    workbook.active.append(["id"])
    workbook.active.append(["001"])
    workbook.create_sheet("Notes").append(["note"])
    source = BytesIO()
    workbook.save(source)
    workspace = tmp_path / "workspace"
    options = {"selections": ["Orders"], "column_types_by_selection": {"Orders": {"id": "text"}}}
    with TestClient(create_app(workspace)) as client:
        upload = payload(client.post("/api/uploads", files={"file": ("batch.xlsx", source.getvalue())}))
        commit = f"/api/uploads/{upload['token']}/commit-sheets?keep_staged=true"
        dataset = payload(client.post(commit, json=options))["datasets"][0]

    legacy = sha256(json.dumps({"id": "text"}, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    with sqlite3.connect(workspace / "catalog.sqlite3") as db:
        db.execute("UPDATE import_receipts SET fingerprint=? WHERE token=?", (legacy, upload['token']))

    with TestClient(create_app(workspace)) as client:
        result = payload(client.post(commit, json=options | {"infer_types": False}))
        assert result["datasets"] == [] and "earlier version" in result["failures"][0]["error"]
        status = payload(client.post("/api/uploads/status", json={"tokens": [upload["token"]]}))[upload["token"]]
        assert status["sheets_committed"] == ["Orders"] and status["datasets"] == [dataset]
        assert len(payload(client.get("/api/datasets"))) == 1


def test_quality_rule_sets_keep_versioned_reusable_configurations(tmp_path):
    with TestClient(create_app(tmp_path / "workspace")) as client:
        upload = payload(client.post("/api/uploads", files={"file": ("rules.csv", b"id\n1\n2\n")}))
        dataset = payload(client.post(f"/api/uploads/{upload['token']}/commit", json={}))
        saved = payload(client.post("/api/quality-rule-sets", json={
            "name": "Order checks", "dataset_id": dataset["id"], "revision": dataset["revision"],
            "rules": [{"type": "required", "column": "id"}], "weights": {"business_rules": 2},
        }))
        assert saved["version"] == 1
        updated = payload(client.put(f"/api/quality-rule-sets/{saved['id']}", json={
            "name": "Order checks", "dataset_id": dataset["id"], "revision": dataset["revision"],
            "rules": [{"type": "range", "column": "id", "min": 1}], "weights": {"business_rules": 2},
        }))
        assert updated["version"] == 2
        prior = payload(client.get(f"/api/quality-rule-sets/{saved['id']}/versions/1"))
        assert prior["rules"] == [{"type": "required", "column": "id"}] and prior['current_version'] == 2
        request = {'name': 'Order checks', 'dataset_id': dataset['id'], 'revision': dataset['revision'],
                   'rules': prior['rules'], 'weights': prior['weights']}
        route = f"/api/quality-rule-sets/{saved['id']}"
        assert client.put(route, json=request | {'expected_version': 1}).status_code == 409
        restored = payload(client.put(route, json=request | {'expected_version': 2}))
        assert restored['version'] == 3 and restored['rules'] == prior['rules']
        assert payload(client.get(route + '/versions/2'))['rules'] == updated['rules']
        assert payload(client.get("/api/quality-rule-sets")) == [{"id": saved["id"], "name": "Order checks", "version": 3}]


def test_analysis_scope_pins_revision_and_reports_filtered_source_range(tmp_path):
    with TestClient(create_app(tmp_path / "workspace")) as client:
        upload = payload(client.post("/api/uploads", files={
            "file": ("analysis.csv", b"group,value\na,1\na,2\nb,3\nb,4\n"),
        }))
        dataset = payload(client.post(f"/api/uploads/{upload['token']}/commit", json={}))
        result = payload(client.post(f"/api/datasets/{dataset['id']}/analysis", json={
            "revision": dataset["revision"], "mode": "raw", "limit": 1,
            "filter": {"field": "group", "operator": "equals", "value": "a"},
        }))
        assert result["scope"] == {
            "revision": 0, "source_rows": 4, "matched_rows": 2, "returned_rows": 1,
            "result_limit": 1, "calculation": "first_matching_rows",
        }
        changed = pl.DataFrame({"group": ["a"], "value": [5]})
        Workspace(tmp_path / "workspace").commit(dataset["id"], 0, changed, {"op": "edit"})
        assert client.post(f"/api/datasets/{dataset['id']}/analysis", json={
            "revision": 0, "mode": "raw",
        }).status_code == 409


def test_analysis_scatter_samples_finite_pairs_and_correlation_reports_counts(tmp_path, monkeypatch):
    import datakit.analytics as analytics

    root = tmp_path / "workspace"
    data = Workspace(root).add("pairs.parquet", pl.DataFrame({
        "group": ["keep"] * 8 + ["omit"],
        "a": [None, 1.0, 2.0, float("nan"), 4.0, 5.0, 6.0, 7.0, 8.0],
        "b": [0.0, 2.0, float("inf"), 6.0, 8.0, None, 12.0, 14.0, 99.0],
        "constant": [3] * 9,
    }))
    with TestClient(create_app(root)) as client:
        route = f"/api/datasets/{data['id']}/analysis"
        options = {"revision": data["revision"], "filter": {"field": "group", "operator": "equals", "value": "keep"}}
        scatter = payload(client.post(route, json=options | {"mode": "scatter", "x": "a", "y": "b", "limit": 3}))
        assert scatter["rows"] == [{"a": 1.0, "b": 2.0}, {"a": 4.0, "b": 8.0}, {"a": 7.0, "b": 14.0}]
        assert scatter["scope"] == {
            "revision": 0, "source_rows": 9, "matched_rows": 8, "returned_rows": 3,
            "result_limit": 3, "calculation": "all_matching_rows", "sample_rows": 3,
            "eligible_rows": 4, "sample_policy": "evenly_spaced_finite_pairs",
        }
        pair = payload(client.post(route, json=options | {"mode": "correlation", "x": "a", "y": "b", "limit": 1, "offset": 1}))
        assert pair["rows"] == [{"field": "b", "a": 1.0, "b": 1.0}]
        assert pair["sample_counts"] == [{"field": "b", "a": 4, "b": 6}]
        matrix = payload(client.post(route, json=options | {"mode": "correlation"}))
        assert matrix["rows"][0]["constant"] is None
        assert matrix["sample_counts"][0]["constant"] == 6
        profile = payload(client.get(f"/api/datasets/{data['id']}/profile?revision=0&field=b"))
        assert profile["fields"][0]["finite_count"] == 7
        monkeypatch.setattr(analytics, "MAX_PROCESSING_BYTES", 8 * 2 * 9)
        assert client.post(route, json=options | {"mode": "correlation"}).status_code == 400
        assert client.post(route, json=options | {"mode": "correlation", "x": "a", "y": "b"}).status_code == 200


def test_analysis_uses_pinned_lazy_scan_and_preserves_null_groups_and_order(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    root = tmp_path / "workspace"
    workspace = Workspace(root)
    data = workspace.add("groups.parquet", pl.DataFrame({
        "group": ["B", "A", "B", None, "A", None],
        "value": [2, 2, 5, 2, 4, 3],
        "ignored": [False, False, False, False, False, True],
        "wide_payload": ["wide" * 1000] * 6,
    }))
    path = f"/api/datasets/{data['id']}"
    snapshot, = root.glob(f"{data['id']}-*.parquet")
    entering, release = Event(), Event()
    real_analyze = api_module.analyze

    def observed(frame, options, **kwargs):
        assert isinstance(frame, pl.LazyFrame)
        if options.get("aggregate") == "first":
            entering.set()
            assert release.wait(5)
        return real_analyze(frame, options, **kwargs)

    monkeypatch.setattr(api_module, "analyze", observed)
    def forbid_eager(*args, **kwargs):
        pytest.fail("Analysis loaded the whole source frame.")

    monkeypatch.setattr(Workspace, "frame", forbid_eager)
    monkeypatch.setattr(Workspace, "snapshot_inputs", forbid_eager)
    analysis = {"revision": 0, "mode": "group", "x": "group", "y": "value", "aggregate": "last"}
    with TestClient(create_app(root)) as client, ThreadPoolExecutor(max_workers=1) as executor:
        last = payload(client.post(path + "/analysis", json=analysis))
        assert last["rows"] == [{"group": "B", "last": 5}, {"group": "A", "last": 4}, {"group": None, "last": 3}]
        exported = client.post(path + "/analysis/export", json=analysis)
        assert exported.is_success
        assert [json.loads(line) for line in exported.text.splitlines()] == last["rows"]

        first = executor.submit(client.post, path + "/analysis", json=analysis | {"aggregate": "first"})
        try:
            assert entering.wait(5)
            restore = client.post("/api/workspace/restore", files={"file": ("unused.zip", b"not opened")})
            assert restore.status_code == 409 and "active analyses" in restore.json()["detail"]
            assert client.delete(path).is_success
            assert snapshot.is_file()
        finally:
            release.set()
        assert payload(first.result(timeout=5))["rows"] == [
            {"group": "B", "first": 2}, {"group": "A", "first": 2}, {"group": None, "first": 2},
        ]
        assert client.post(path + "/analysis", json=analysis).status_code == 404
    assert not snapshot.exists()


def test_analysis_group_budget_rejects_before_aggregation_and_respects_filters(tmp_path, monkeypatch):
    from datakit import analytics

    monkeypatch.setattr(analytics, "MAX_ANALYSIS_GROUPS", 3)
    monkeypatch.setattr(analytics, "MAX_PROCESSING_BYTES", 128)
    monkeypatch.setattr(analytics, "MAX_PIVOT_CELLS", 4)
    root = tmp_path / "workspace"
    dataset = Workspace(root).add("categories.parquet", pl.DataFrame({
        "x": [None, "a", "a", "b", "c"], "y": [1, 1, 2, 1, 1], "selected": [True, True, True, False, False],
        "wide": ["text" * 40] * 5,
    }))
    path = f"/api/datasets/{dataset['id']}/analysis"
    options = {"mode": "cross", "revision": 0, "x": "x", "y": "y"}
    sort = pl.LazyFrame.sort

    def reject_sort(*args, **kwargs):
        pytest.fail("Oversized analysis reached the result sort.")

    with TestClient(create_app(root)) as client:
        monkeypatch.setattr(pl.LazyFrame, "sort", reject_sort)
        for endpoint in (path, path + "/export"):
            rejected = client.post(endpoint, json=options)
            assert rejected.status_code == 400
            assert rejected.json()["error"]["code"] == "resource_limit"
            assert "3-group limit" in rejected.json()["detail"]
        wide = client.post(path, json=options | {"mode": "frequency", "x": "wide"})
        assert wide.status_code == 400
        assert "input size limit" in wide.json()["detail"]
        monkeypatch.setattr(pl.LazyFrame, "sort", sort)

        pivot = client.post(path, json=options | {"mode": "pivot"})
        assert pivot.status_code == 400
        assert pivot.json()["error"]["code"] == "resource_limit"
        assert "Pivot exceeds" in pivot.json()["detail"]

        filtered = options | {"filter": {"field": "selected", "operator": "equals", "value": True}, "limit": 1}
        preview = payload(client.post(path, json=filtered))
        assert preview["scope"]["matched_rows"] == preview["total"] == 3
        assert preview["rows"] == [{"x": None, "y": 1, "count": 1}]
        exported = client.post(path + "/export", json=filtered)
        assert exported.is_success
        assert [json.loads(line) for line in exported.text.splitlines()] == [
            {"x": None, "y": 1, "count": 1}, {"x": "a", "y": 1, "count": 1}, {"x": "a", "y": 2, "count": 1},
        ]


def test_spreadsheet_safe_text_export_warns_and_prefixes_formula_like_cells(tmp_path):
    with TestClient(create_app(tmp_path / "workspace")) as client:
        upload = payload(client.post("/api/uploads", files={
            "file": ("comments.csv", b"comment\n=1+1\nordinary\n"),
        }))
        dataset = payload(client.post(f"/api/uploads/{upload['token']}/commit", json={"infer_types": False}))
        options = {"ids": [dataset["id"]], "format": "csv", "formula_safe": True}
        preview = payload(client.post("/api/convert/preview", json=options))
        assert any("1 text cell" in warning and "comment" in warning for warning in preview["warnings"])
        assert preview["output_previews"][0]["preview"]["rows"][0]["comment"] == "'=1+1"
        stale = client.post("/api/convert", json=options | {
            "input_versions": [{"id": dataset["id"], "revision": dataset["revision"] - 1}],
            "allow_lossy": True,
        })
        assert stale.status_code == 409
        assert client.post(f"/api/datasets/{dataset['id']}/export", json={
            "format": "csv", "formula_safe": True,
        }).status_code == 400
        export = client.post(f"/api/datasets/{dataset['id']}/export", json={
            "format": "csv", "formula_safe": True, "allow_lossy": True,
        })
        assert export.is_success and b"'=1+1" in export.content and b"ordinary" in export.content


def test_pipeline_quality_gate_blocks_api_commit_and_cli_output(tmp_path):
    workspace = Workspace(tmp_path / "workspace")
    dataset = workspace.add("quality.csv", pl.DataFrame({"id": [" A "], "email": [None]}))
    config = {
        "version": 1, "steps": [{"op": "trim", "column": "id"}],
        "rules": [{"column": "email", "type": "required"}], "minimum_score": 100, "profile": False,
    }
    with TestClient(create_app(tmp_path / "workspace")) as client:
        preview = payload(client.post(f"/api/datasets/{dataset['id']}/pipeline", json={
            "revision": dataset["revision"], "steps": config["steps"],
            "options": {key: value for key, value in config.items() if key != "steps"},
        }))
        assert preview["quality_gate"]["minimum_score"] == 100
        assert preview["quality_gate"]["score"] < 100
        assert preview["quality_gate"]["passed"] is False
        task = payload(client.post(f"/api/datasets/{dataset['id']}/pipeline", json={
            "revision": dataset["revision"], "preview": False, "input_versions": preview["input_versions"], "preview_token": preview["preview_token"],
            "steps": config["steps"], "options": {key: value for key, value in config.items() if key != "steps"},
        }))
        import time as time_module
        for _ in range(100):
            task = payload(client.get(f"/api/pipeline-jobs/{task['id']}"))
            if task["state"] in {"succeeded", "failed", "cancelled"}:
                break
            time_module.sleep(0.01)
        assert task["state"] == "failed"
        assert "quality gate failed" in task["error"].lower()
        assert workspace.get(dataset["id"])["revision"] == dataset["revision"]

    source = tmp_path / "source.csv"
    source.write_text("id,email\n1,\n")
    pipeline = tmp_path / "quality.pipeline.json"
    pipeline.write_text(json.dumps({"input": source.name, "steps": [], "rules": config["rules"], "minimum_score": 100}))
    invocation = CliRunner().invoke(app, ["run", str(pipeline)])
    assert invocation.exit_code == 3, invocation.stdout
    assert json.loads(invocation.stdout)["quality_gate"]["passed"] is False


def test_cli_pipeline_and_chart_aggregates(tmp_path):
    source = tmp_path / "source.csv"
    source.write_bytes(CSV)
    pipeline = tmp_path / "pipeline.json"
    pipeline.write_text('{"version":1,"input":"source.csv","steps":[{"op":"trim","column":"city"}],"output":"result.parquet"}')
    result = CliRunner().invoke(app, ["run", str(pipeline)])
    assert result.exit_code == 0, result.stdout
    output = tmp_path / "result.parquet"
    frame = read_file(output)
    assert frame["city"].to_list() == ["Paris", "Lyon", "Paris"]
    try:
        export_file(frame, output)
    except FileExistsError:
        pass
    else:
        raise AssertionError("An existing output was overwritten")
    frame = pl.DataFrame({"amount": [*range(2000), None]})
    histogram = analyze(frame, {"mode": "histogram", "y": "amount", "bins": 10})
    assert sum(row["count"] for row in histogram["rows"]) == 2000
    assert analyze(frame, {"mode": "boxplot", "y": "amount"})["rows"][0]["median"] == 999.5


def test_deliveries_retain_accepted_import_findings_with_lineage_scope(tmp_path):
    source = b'order_id,label\n001, x \n'
    expected = {'items': [{'kind': 'numeric_representation', 'column': 'order_id', 'count': 1}], 'omitted': 0}
    root = tmp_path / 'workspace'
    with TestClient(create_app(root)) as client:
        staged = payload(client.post('/api/uploads', files={'file': ('orders.csv', source)}))
        dataset = payload(client.post(f"/api/uploads/{staged['token']}/commit", json={'accept_representation_change': True}))
        path = f"/api/datasets/{dataset['id']}"
        clean = {'revision': 0, 'step': {'op': 'trim', 'column': 'label'}}
        preview = payload(client.post(path + '/clean', json=clean))
        changed = payload(client.post(path + '/clean', json=clean | {'preview': False,
            'input_versions': preview['input_versions'], 'preview_token': preview['preview_token']}))['dataset']
        assert changed['revision'] == 1
        Workspace(root).prune_history(0, dataset['id'], lambda versions: None)
        request = {'revision': 1, 'steps': [], 'options': {'version': 1}}
        preview = payload(client.post(path + '/pipeline', json=request))
        task = payload(client.post(path + '/pipeline', json=request | {'preview': False,
            'input_versions': preview['input_versions'], 'preview_token': preview['preview_token']}))
        from time import monotonic, sleep
        deadline = monotonic() + 5
        while task['state'] not in {'succeeded', 'failed', 'cancelled'} and monotonic() < deadline:
            sleep(0.01)
            task = payload(client.get(f"/api/pipeline-jobs/{task['id']}"))
        assert task['state'] == 'succeeded', task
        downloaded = payload(client.post(f"/api/pipeline-jobs/{task['id']}/delivery"))
        archive = client.get('/api/convert/downloads/' + downloaded['download_token'])
        with ZipFile(BytesIO(archive.content)) as package:
            manifest = json.loads(package.read('manifest.json'))
        origin = manifest['inputs'][0]['original_import']
        assert origin['scope'] == 'root_import_only' and origin['sha256'] == sha256(source).hexdigest()
        assert origin['representation_changes_accepted'] is True and origin['accepted_import_findings'] == expected
        verification = payload(client.post('/api/deliveries/verify', files={'file': ('delivery.zip', archive.content, 'application/zip')}))
        assert verification['manifest']['inputs'][0]['original_import'] == origin

    (tmp_path / 'orders.csv').write_bytes(source)
    template = tmp_path / 'pipeline.json'
    template.write_text(json.dumps({'version': 1, 'input': 'orders.csv', 'input_options': {'allow_invalid': True}, 'steps': []}))
    delivery = tmp_path / 'delivery.zip'
    run = CliRunner().invoke(app, ['run', str(template), '--delivery', str(delivery)])
    assert run.exit_code == 0, run.output
    with ZipFile(delivery) as package:
        manifest = json.loads(package.read('manifest.json'))
    assert manifest['inputs'][0]['accepted_import_findings'] == expected


def test_delivery_verifies_a_real_cli_archive_and_rejects_mismatches(tmp_path):
    from pathlib import Path

    template = Path(__file__).resolve().parents[1] / 'examples' / 'import_edge_cases.pipeline.json'
    delivery = tmp_path / 'orders.zip'
    runner = CliRunner()
    generated = runner.invoke(app, ['run', str(template), '--delivery', str(delivery)])
    assert generated.exit_code == 0, generated.output
    with ZipFile(delivery) as package:
        manifest = json.loads(package.read('manifest.json'))
        data = package.read(manifest['output']['path'])
    checksum = manifest['output']['sha256']
    checked = runner.invoke(app, ['verify-delivery', str(delivery), '--expected-output-sha256', checksum.upper()])
    assert checked.exit_code == 0, checked.output
    result = json.loads(checked.stdout)
    assert result['checks'] == {
        'rows': 7, 'field_names': 'matched', 'field_types': 'matched',
        'sha256': sha256(data).hexdigest(), 'expected_sha256_matched': True,
    }
    assert result['manifest']['template']['file_sha256'] == sha256(template.read_bytes()).hexdigest()

    with TestClient(create_app(tmp_path / 'workspace')) as client:
        files = {'file': ('orders.zip', delivery.read_bytes(), 'application/zip')}
        received = payload(client.post('/api/deliveries/verify', files=files))
        assert received['manifest'] == manifest and received['checks']['rows'] == 7
        rejected = client.post('/api/deliveries/verify', files=files, data={'expected_sha256': '0' * 64})
        assert rejected.status_code == 400 and rejected.json()['error']['code'] == 'delivery_invalid'

    altered = tmp_path / 'altered.zip'
    output = manifest['output']
    for change, content, expected_error in (
        ({}, b'X' + data[1:], 'SHA-256'),
        ({'rows': 8}, data, 'row count'),
        ({'fields': [output['fields'][0] | {'type': 'Float64'}, *output['fields'][1:]]}, data, 'field types'),
    ):
        with ZipFile(altered, 'w') as package:
            package.writestr('manifest.json', json.dumps(manifest | {'output': output | change}))
            package.writestr(output['path'], content)
        rejected = runner.invoke(app, ['verify-delivery', str(altered)])
        assert rejected.exit_code == 2, rejected.output
        details = json.loads(rejected.stderr)
        assert details['code'] == 'delivery_invalid' and expected_error in details['error']


def test_cli_pipeline_output_override_retains_settings_and_prevents_overwrite(tmp_path, monkeypatch):
    examples = tmp_path / 'examples'
    examples.mkdir()
    (examples / 'input.csv').write_text('id,city\n1, Paris \n')
    pipeline = examples / 'sample.pipeline.json'
    pipeline.write_text(json.dumps({
        'version': 1, 'input': 'input.csv', 'steps': [{'op': 'trim', 'column': 'city'}],
        'output': {'path': 'default.csv', 'format': 'csv', 'delimiter': ';'},
    }))
    monkeypatch.chdir(tmp_path)
    command = ['run', str(pipeline), '--output', 'chosen.csv']
    output = tmp_path / 'chosen.csv'
    preview = CliRunner().invoke(app, command + ['--preview'])
    assert preview.exit_code == 0 and not output.exists()
    written = CliRunner().invoke(app, command)
    assert written.exit_code == 0 and output.read_text() == 'id;city\n1;Paris\n'
    assert not (examples / 'default.csv').exists()
    repeated = CliRunner().invoke(app, command)
    assert repeated.exit_code == 2 and output.read_text() == 'id;city\n1;Paris\n'


def test_quality_gate_fails_closed_without_a_score(tmp_path):
    source = tmp_path / "empty.csv"
    source.write_text("id,name\n")
    result = validate_frame(read_file(source))
    assert result["status"] == "no_data"
    assert result["score"] is None
    assert result["checks"]["completeness"] == {"failures": 0, "samples": 0, "passed": 0}
    invocation = CliRunner().invoke(app, ["validate", str(source), "--minimum-score", "80"])
    assert invocation.exit_code == 3
    assert json.loads(invocation.stdout)["schema_version"] == 1


def test_cli_version_flag_matches_python_package_version(tmp_path):
    from datakit import __version__

    version = CliRunner().invoke(app, ["--version"])
    assert version.exit_code == 0
    assert version.stdout.strip() == __version__
    source = tmp_path / "source.csv"
    source.write_text("id\n1\n")
    profile = CliRunner().invoke(app, ["profile", str(source)])
    assert profile.exit_code == 0
    assert json.loads(profile.stdout)["schema_version"] == 1


def test_cli_pipeline_resolves_portable_secondary_input_binding(tmp_path):
    primary = tmp_path / "orders.csv"
    secondary = tmp_path / "customers.csv"
    primary.write_text("id\n001\n")
    secondary.write_text("id\n002\n")
    template = tmp_path / "pipeline.json"
    template.write_text(json.dumps({
        "version": 1, "input": "orders.csv", "profile": False,
        "input_options": {"column_types": {"id": "text"}},
        "steps": [{"op": "append", "binding": "customers", "input_options": {"column_types": {"id": "text"}}}],
    }))
    result = CliRunner().invoke(app, ["run", str(template), "--bind", "customers=customers.csv", "--preview"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert [row["id"] for row in data["preview"]] == ["001", "002"]
    missing = CliRunner().invoke(app, ["run", str(template), "--preview"])
    assert missing.exit_code == 2 and "Step 1:" in missing.stderr and "--bind customers=PATH" in missing.stderr


def test_cli_pipeline_preview_preserves_nanoseconds(tmp_path):
    source = tmp_path / 'times.parquet'
    pl.DataFrame({'stamp': pl.Series([1700000000123456789], dtype=pl.Int64).cast(pl.Datetime('ns', 'UTC'))}).write_parquet(source)
    template = tmp_path / 'pipeline.json'
    template.write_text(json.dumps({'version': 1, 'input': source.name, 'steps': []}))
    invocation = CliRunner().invoke(app, ['run', str(template), '--preview'])
    assert invocation.exit_code == 0, invocation.output
    preview = json.loads(invocation.stdout)
    assert preview['preview'] == [{'stamp': '2023-11-14T22:13:20.123456789+00:00'}]
    assert 'profile' not in preview


def test_import_can_lock_selected_csv_fields_as_text(tmp_path, monkeypatch):
    source = tmp_path / "ids.csv"
    source.write_text("order_id,amount\n00123,4\n00456,5\n")
    warnings = []
    inferred = read_file(source, warnings=warnings)
    locked = read_file(source, text_columns=["order_id"])
    assert inferred["order_id"].to_list() == [123, 456]
    assert locked["order_id"].to_list() == ["00123", "00456"]
    assert locked["amount"].to_list() == [4, 5]
    reader = api_module.read_file
    reads = []
    def count_reads(*args, **kwargs):
        reads.append(args[0])
        return reader(*args, **kwargs)
    monkeypatch.setattr(api_module, "read_file", count_reads)
    with TestClient(create_app(tmp_path / "workspace")) as client:
        upload = payload(client.post("/api/uploads", files={"file": (source.name, source.read_bytes())}))
        root = f"/api/uploads/{upload['token']}"
        settings = {"text_columns": ["order_id"]}
        preview = payload(client.post(root + "/preview", json=settings))
        assert preview["rows"][0]["order_id"] == "00123"
        review = payload(client.post(root + "/preview?source_values=true", json=settings))
        assert review["source_line_spans"] == [[2, 2], [3, 3]]
        assert review["source_rows"][0] == {"order_id": "00123", "amount": "4"}
        assert review["rows"][0] == {"order_id": "00123", "amount": 4}
        dataset = payload(client.post(root + "/commit", json=settings))
        rows = payload(client.post(f"/api/datasets/{dataset['id']}/rows", json={}))
        assert rows["rows"][0]["order_id"] == "00123"
    assert len(reads) == 1


def test_conversion_cancel_waits_for_file_and_cleans_up(tmp_path, monkeypatch):
    from threading import Event, Thread

    started, finish = Event(), Event()
    paths = []
    original_export = api_module.export_file

    def blocked_export(frame, path, **kwargs):
        paths.append(path)
        started.set()
        assert finish.wait(5)
        return original_export(frame, path, **kwargs)

    with TestClient(create_app(tmp_path / 'workspace')) as client:
        upload = payload(client.post('/api/uploads', files={'file': ('data.csv', b'id\n1\n2\n')}))
        dataset = payload(client.post(f"/api/uploads/{upload['token']}/commit", json={}))
        settings = {'ids': [dataset['id']], 'format': 'csv', 'split_rows': 1}
        preview = payload(client.post('/api/convert/preview', json=settings))
        task_id = 'a' * 32
        settings.update(input_versions=preview['input_versions'], preview_token=preview['preview_token'],
                        operation_id=task_id, delivery='download')
        monkeypatch.setattr(api_module, 'export_file', blocked_export)
        responses = []
        worker = Thread(target=lambda: responses.append(client.post('/api/convert', json=settings)))
        worker.start()
        try:
            assert started.wait(5)
            running = payload(client.get('/api/jobs'))[0]
            assert (running['id'], running['kind'], running['state']) == (task_id, 'conversion', 'running')
            assert payload(client.delete('/api/jobs/' + task_id))['phase'] == 'cancelling at the next safe boundary'
            assert payload(client.get('/api/convert/' + task_id + '/progress'))['phase'] == 'cancelling'
            assert worker.is_alive()
        finally:
            finish.set()
            worker.join(5)
        assert responses and responses[0].status_code == 409
        assert len(paths) == 1 and not paths[0].parent.exists()
        assert client.get('/api/convert/' + task_id + '/progress').status_code == 404
        cancelled = payload(client.get('/api/jobs/' + task_id))
        assert cancelled['state'] == 'cancelled' and cancelled['result'] is None


@pytest.mark.parametrize(("format_name", "encoding"), [
    ("csv", "utf-16"), ("json", "utf-8"), ("parquet", "utf-8"), ("xlsx", "utf-8"),
])
def test_conversion_writer_enforces_byte_limit_without_partial_file(tmp_path, format_name, encoding):
    from datakit.files import ExportSizeLimit

    frame = pl.DataFrame({"id": [1, 2], "text": ["中文", "two"]})
    output = tmp_path / f"full.{format_name}"
    export_file(frame, output, encoding=encoding, max_bytes=16_000)
    assert read_file(output, encoding=encoding)["text"].to_list() == frame["text"].to_list()
    small = tmp_path / f"small.{format_name}"
    with pytest.raises(ExportSizeLimit, match="byte limit"):
        export_file(frame, small, encoding=encoding, max_bytes=1)
    assert sorted(tmp_path.iterdir()) == [output]


def test_conversion_budgets_members_and_zip_and_sends_native_download(tmp_path, monkeypatch):
    from pathlib import Path
    import tempfile

    root = tmp_path / "workspace"
    scratch = Path(tempfile.gettempdir()) / "hanziva-datakit" / sha256(str(root.resolve()).encode()).hexdigest()[:20]
    workspace = Workspace(root)
    first = workspace.add("Orders.csv", pl.DataFrame({"id": [1]}))
    second = workspace.add("orders.csv", pl.DataFrame({"id": [2]}))
    options = {"ids": [first["id"], second["id"]], "format": "csv", "split_rows": 1}
    monkeypatch.setattr(api_module, "MAX_CONVERSION_SAMPLE_BYTES", 1)
    with TestClient(create_app(root)) as client:
        preview = payload(client.post("/api/convert/preview", json=options))
        names = [item["name"] for item in preview["files"]]
        assert names == ["Orders-001.csv", "orders-001-2.csv"]
        assert preview["oversized_samples"] == names and not preview["output_previews"]
        options.update(input_versions=preview["input_versions"], preview_token=preview["preview_token"], delivery="download")

        monkeypatch.setattr(api_module, "MAX_CONVERSION_OUTPUT_BYTES", 9)
        failed_id = 'b' * 32
        limited = client.post("/api/convert", json=options | {'operation_id': failed_id})
        assert limited.status_code == 400 and "Conversion output exceeds" in limited.json()["detail"]
        failed = payload(client.get('/api/jobs/' + failed_id))
        assert failed['state'] == 'failed' and failed['error'] == limited.json()['detail']
        assert failed['result'] is None
        assert not list(scratch.glob("datakit-conversion-export-*"))

        monkeypatch.setattr(api_module, "MAX_CONVERSION_OUTPUT_BYTES", 30)
        limited = client.post("/api/convert", json=options)
        assert limited.status_code == 400 and "Conversion ZIP exceeds" in limited.json()["detail"]
        assert not list(scratch.glob("datakit-conversion-export-*"))

        monkeypatch.setattr(api_module, "MAX_CONVERSION_OUTPUT_BYTES", 10_000)
        success_id = 'c' * 32
        receipt = payload(client.post("/api/convert", json=options | {'operation_id': success_id}))
        assert receipt["filename"] == "datakit-export.zip"
        href = f"/api/convert/downloads/{receipt['download_token']}"
        download = client.get(href)
        assert download.is_success and len(download.content) == receipt["bytes"]
        with ZipFile(BytesIO(download.content)) as archive:
            assert archive.namelist() == names
            assert [archive.read(name) for name in names] == [b"id\n1\n", b"id\n2\n"]
        assert client.get(href).status_code == 404
        assert client.post('/api/convert', json=options | {'operation_id': success_id}).status_code == 409
        assert not list(scratch.glob("datakit-conversion-export-*"))

    # Simulate a process exit after a conversion was registered but before it could finish.
    workspace.commit(first['id'], first['revision'], pl.DataFrame({'id': [99]}), {'op': 'edit'})
    interrupted_id = 'd' * 32
    workspace.save_pipeline_task({
        'id': interrupted_id, 'kind': 'conversion', 'dataset': first['id'], 'revision': 0, 'state': 'running',
        'phase': 'writing conversion files', 'progress': 10, 'created_at': 1, 'input_versions': preview['input_versions'],
    })
    with TestClient(create_app(root)) as client:
        listed = {item['id']: item for item in payload(client.get('/api/jobs'))}
        assert listed[success_id]['conversion_filename'] == receipt['filename']
        recovered = payload(client.get('/api/jobs/' + success_id))
        assert recovered['result']['conversion_receipt'] == {key: value for key, value in receipt.items() if key != 'download_token'}
        restored = payload(client.post('/api/jobs/' + success_id + '/conversion-download'))
        restored_file = client.get('/api/convert/downloads/' + restored['download_token'])
        with ZipFile(BytesIO(restored_file.content)) as archive:
            assert archive.namelist() == names
            assert [archive.read(name) for name in names] == [b'id\n1\n', b'id\n2\n']
        legacy = workspace.pipeline_task(success_id)
        for item in legacy['result']['conversion_receipt']['manifest']['files']:
            item.pop('field_schema', None)
        workspace.save_pipeline_task(legacy)
        legacy_download = payload(client.post('/api/jobs/' + success_id + '/conversion-download'))
        assert client.get('/api/convert/downloads/' + legacy_download['download_token']).is_success
        original_export = api_module.export_file

        def changed_export(*args, **kwargs):
            original_export(*args, **kwargs)
            with args[1].open('ab') as output:
                output.write(b'changed')

        monkeypatch.setattr(api_module, 'export_file', changed_export)
        mismatch = client.post('/api/jobs/' + success_id + '/conversion-download')
        assert mismatch.status_code == 400 and 'differs from the original receipt' in mismatch.json()['detail']
        assert not list(scratch.glob('datakit-conversion-export-*'))
        interrupted = payload(client.get('/api/jobs/' + interrupted_id))
        assert interrupted['state'] == 'failed' and interrupted['phase'] == 'interrupted'
        assert interrupted['result'] is None and 'Preview and export it again' in interrupted['error']


def test_xlsx_conversion_recovers_original_members_after_restart(tmp_path, monkeypatch):
    from datetime import datetime, timezone
    from openpyxl import load_workbook

    class RecordedClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2001, 2, 3, 4, 5, 6, tzinfo=timezone.utc).astimezone(tz)

    monkeypatch.setattr(api_module, 'datetime', RecordedClock)
    root = tmp_path / 'workspace'
    workspace = Workspace(root)
    source = workspace.add('orders.csv', pl.DataFrame({'order': ['001', '002'], 'amount': [12, 35]}))
    options = {'ids': [source['id']], 'format': 'xlsx', 'split_rows': 1}
    with TestClient(create_app(root)) as client:
        preview = payload(client.post('/api/convert/preview', json=options))
        receipt = payload(client.post('/api/convert', json=options | {
            'input_versions': preview['input_versions'], 'preview_token': preview['preview_token'],
            'delivery': 'download', 'operation_id': 'e' * 32,
        }))
        assert receipt['manifest']['xlsx_timestamp'] == '2001-02-03T04:05:06+00:00'
        downloaded = client.get('/api/convert/downloads/' + receipt['download_token'])
        with ZipFile(BytesIO(downloaded.content)) as package:
            original = {name: package.read(name) for name in package.namelist()}
        for content in original.values():
            with ZipFile(BytesIO(content)) as workbook:
                assert all(item.date_time == (2001, 2, 3, 4, 5, 6) for item in workbook.infolist())
                assert b'2001-02-03T04:05:06Z' in workbook.read('docProps/core.xml')
        actual_rows = []
        for content in original.values():
            workbook = load_workbook(BytesIO(content), read_only=True)
            try:
                actual_rows.extend(list(workbook.active.values)[1:])
            finally:
                workbook.close()
        assert actual_rows == [('001', 12), ('002', 35)]

    workspace.commit(source['id'], source['revision'], pl.DataFrame({'order': ['changed'], 'amount': [0]}), {'op': 'edit'})
    with TestClient(create_app(root)) as client:
        recovered = payload(client.post('/api/jobs/' + 'e' * 32 + '/conversion-download'))
        download = client.get('/api/convert/downloads/' + recovered['download_token'])
        with ZipFile(BytesIO(download.content)) as package:
            assert {name: package.read(name) for name in package.namelist()} == original


def test_conversion_receipt_verifies_single_xlsx_and_split_zip(tmp_path):
    from datakit.conversion_receipt import read_conversion_receipt, verify_conversion_export

    root = tmp_path / 'workspace'
    source = Workspace(root).add('orders.csv', pl.DataFrame({'id': ['001', '002'], 'amount': [12, 35]}))
    with TestClient(create_app(root)) as client:
        for index, options in enumerate(({'format': 'xlsx'}, {'format': 'csv', 'split_rows': 1})):
            options = {'ids': [source['id']], **options}
            preview = payload(client.post('/api/convert/preview', json=options))
            receipt = payload(client.post('/api/convert', json=options | {
                'input_versions': preview['input_versions'], 'preview_token': preview['preview_token'],
                'delivery': 'download', 'operation_id': str(index + 1) * 32,
            }))
            raw = client.get('/api/convert/downloads/' + receipt['download_token']).content
            receipt_json = json.dumps(receipt)
            verified = payload(client.post('/api/conversion-exports/verify', data={'receipt_json': receipt_json},
                                           files={'file': (receipt['filename'], raw)}))
            assert verified['matched'] and len(verified['files']) == len(receipt['manifest']['files'])

            output = tmp_path / receipt['filename']
            output.write_bytes(raw)
            receipt_path = tmp_path / f'receipt-{index}.json'
            receipt_path.write_text(receipt_json)
            command = CliRunner().invoke(app, ['verify-conversion-export', str(output), '--receipt', str(receipt_path)])
            assert command.exit_code == 0 and json.loads(command.stdout)['matched']
            if index == 1:
                with ZipFile(BytesIO(raw)) as original:
                    names = original.namelist()
                    changed = BytesIO()
                    with ZipFile(changed, 'w') as altered:
                        altered.writestr(names[0], original.read(names[0]) + b'x')
                        altered.writestr('extra.csv', b'extra')
                mismatch = payload(client.post('/api/conversion-exports/verify', data={'receipt_json': receipt_json},
                                               files={'file': ('altered.zip', changed.getvalue())}))
                assert not mismatch['matched'] and not mismatch['files'][0]['matched']
                assert mismatch['missing'] == [names[1]] and mismatch['unexpected'] == ['extra.csv']
                output.write_bytes(changed.getvalue())
                command = CliRunner().invoke(app, ['verify-conversion-export', str(output), '--receipt', str(receipt_path)])
                assert command.exit_code == 3 and not json.loads(command.stdout)['matched']

                duplicate = BytesIO()
                with ZipFile(duplicate, 'w') as archive:
                    archive.writestr(names[0], b'a')
                    with pytest.warns(UserWarning):
                        archive.writestr(names[0], b'b')
                with pytest.raises(ValueError, match='unique regular'):
                    verify_conversion_export(BytesIO(duplicate.getvalue()), receipt)
                with pytest.raises(ValueError, match='valid conversion receipt'):
                    read_conversion_receipt('{"manifest":{},"manifest":{}}')


@pytest.mark.parametrize('kind', ['csv', 'tsv', 'xlsx', 'json', 'jsonl', 'parquet'])
def test_conversion_receipt_checks_serialized_counts(tmp_path, kind):
    from datakit.conversion_receipt import verify_conversion_export

    frame = pl.DataFrame({'id': ['001', '002'], 'amount': [12, 35]})
    output = tmp_path / f'orders.{kind}'
    settings = {'format': kind, 'encoding': 'utf-16' if kind in {'csv', 'tsv'} else 'utf-8',
                'delimiter': '|' if kind in {'csv', 'tsv'} else None}
    export_file(frame, output, **settings, allow_lossy=True)
    raw = output.read_bytes()
    member = {'name': output.name, 'rows': 2, 'columns': 2, 'bytes': len(raw), 'sha256': sha256(raw).hexdigest(),
              'field_schema': [{'name': name, 'type': str(dtype)} for name, dtype in frame.schema.items()]}
    receipt = {'filename': output.name, 'manifest': {'schema_version': 1, 'settings': settings, 'files': [member]}}
    checked = verify_conversion_export(BytesIO(raw), receipt)
    assert checked['matched'] and checked['files'][0]['structure']['field_names'] == 'matched'
    assert checked['files'][0]['structure']['field_types'] == ('matched' if kind == 'parquet' else 'declared_only')
    for key, changed in [('rows', 3), ('columns', 3)]:
        mismatched = member | {key: changed}
        if key == 'columns':
            mismatched = {name: value for name, value in mismatched.items() if name != 'field_schema'}
        altered = receipt | {'manifest': receipt['manifest'] | {'files': [mismatched]}}
        result = verify_conversion_export(BytesIO(raw), altered)
        assert not result['matched'] and result['files'][0]['structure']['status'] == 'different'
    changed_schema = [member['field_schema'][0] | {'name': 'different'}, member['field_schema'][1]]
    altered = receipt | {'manifest': receipt['manifest'] | {'files': [member | {'field_schema': changed_schema}]}}
    assert not verify_conversion_export(BytesIO(raw), altered)['matched']
    if kind == 'parquet':
        changed_schema = [member['field_schema'][0] | {'type': 'Int64'}, member['field_schema'][1]]
        altered = receipt | {'manifest': receipt['manifest'] | {'files': [member | {'field_schema': changed_schema}]}}
        assert not verify_conversion_export(BytesIO(raw), altered)['matched']
    legacy = {key: value for key, value in member.items() if key != 'field_schema'}
    old = receipt | {'manifest': receipt['manifest'] | {'files': [legacy]}}
    result = verify_conversion_export(BytesIO(raw), old)
    assert result['matched'] and result['files'][0]['structure']['field_names'] == 'count_matched'


def test_empty_json_conversion_marks_field_count_unavailable(tmp_path):
    from datakit.conversion_receipt import verify_conversion_export

    output = tmp_path / 'empty.json'
    export_file(pl.DataFrame(schema={'id': pl.String}), output, allow_lossy=True)
    raw = output.read_bytes()
    receipt = {'filename': output.name, 'manifest': {'schema_version': 1, 'settings': {'format': 'json'},
        'files': [{'name': output.name, 'rows': 0, 'columns': 1, 'bytes': len(raw), 'sha256': sha256(raw).hexdigest()}]}}
    result = verify_conversion_export(BytesIO(raw), receipt)
    assert result['matched'] and result['files'][0]['structure']['field_names'] == 'not_serialized'


def test_conversion_preview_matches_merged_split_download(tmp_path):
    with TestClient(create_app(tmp_path / "workspace")) as client:
        identifiers = []
        for name, content in (("one.csv", b"id,value\n1,a\n2,b\n"), ("two.csv", b"id,value\nx03,c\n")):
            upload = payload(client.post("/api/uploads", files={"file": (name, content)}))
            dataset = payload(client.post(f"/api/uploads/{upload['token']}/commit", json={}))
            identifiers.append(dataset["id"])
        options = {"ids": identifiers, "format": "csv", "merge": True, "fields": ["id"], "split_rows": 2}
        preview = payload(client.post("/api/convert/preview", json=options))
        assert preview["rows"] == 3
        assert preview["columns"] == 1
        assert preview["archive"] is True
        assert any("id: merge coerces input types" in warning for warning in preview["warnings"])
        assert [(item["rows"], item["columns"]) for item in preview["files"]] == [(2, 1), (1, 1)]
        assert [item["name"] for item in preview["output_previews"]] == [item["name"] for item in preview["files"]]
        assert [row["id"] for row in preview["output_previews"][0]["preview"]["rows"]] == ["1", "2"]
        pinned_options = options | {"input_versions": preview["input_versions"], "preview_token": preview["preview_token"]}
        response = client.post("/api/convert", json=pinned_options)
        assert response.status_code == 400
        receipt = payload(client.post("/api/convert", json=pinned_options | {"allow_lossy": True, "delivery": "download"}))
        response = client.get(f"/api/convert/downloads/{receipt['download_token']}")
        assert response.is_success
        assert receipt['bytes'] == len(response.content)
        manifest = receipt['manifest']
        assert manifest['settings']['field_mappings'] is None and manifest['settings']['allow_lossy'] is True
        assert [item['name'] for item in manifest['input_versions']] == ['one.csv', 'two.csv']
        assert [item['revision'] for item in manifest['input_versions']] == [0, 0]
        with ZipFile(BytesIO(response.content)) as archive:
            assert archive.namelist() == [item["name"] for item in preview["files"]]
            assert archive.read(archive.namelist()[0]).decode().splitlines() == ["id", "1", "2"]
            for planned, written in zip(preview['files'], manifest['files'], strict=True):
                member = archive.read(written['name'])
                assert {key: value for key, value in written.items() if key != 'field_schema'} == planned | {'bytes': len(member), 'sha256': sha256(member).hexdigest()}
                assert [field['name'] for field in written['field_schema']] == ['id']
        workspace = Workspace(tmp_path / "workspace")
        record = workspace.get(identifiers[0])
        changed = workspace.frame(record["id"], record["revision"]).with_columns(pl.lit("changed").alias("id"))
        workspace.commit(record["id"], record["revision"], changed, {"op": "edit"})
        stale = client.post("/api/convert", json=pinned_options | {"allow_lossy": True})
        assert stale.status_code == 409


def test_conversion_projects_mapped_merge_fields_and_keeps_rows_from_other_sources(tmp_path, monkeypatch):
    root = tmp_path / 'workspace'
    workspace = Workspace(root)
    left = workspace.add('Left', pl.DataFrame({'ignored': ['x' * 1000, 'y' * 1000], '__datakit_conversion_row': [1, 2]}))
    right = workspace.add('Right', pl.DataFrame({'ignored': [1, 2], 'raw amount': [30, 40]}))
    options = {
        'ids': [left['id'], right['id']], 'merge': True, 'format': 'jsonl',
        'fields': ['^amount$'], 'field_mappings': {right['id']: {'raw amount': '^amount$'}},
    }
    expected = [{'^amount$': value} for value in (None, None, 30, 40)]
    monkeypatch.setattr(api_module, 'MAX_PROCESSING_BYTES', 128)
    with TestClient(create_app(root)) as client:
        assert 'does not contain selected field' in client.post('/api/convert/preview', json=options | {'merge': False}).text
        full = client.post('/api/convert/preview', json={key: value for key, value in options.items() if key != 'fields'})
        assert full.status_code == 400 and 'inputs exceed the processing size limit' in full.text
        preview = payload(client.post('/api/convert/preview', json=options))
        assert preview['warnings'] == [] and preview['rows'] == 4 and preview['columns'] == 1
        assert preview['preview']['rows'] == expected
        result = client.post('/api/convert', json=options | {
            'input_versions': preview['input_versions'], 'preview_token': preview['preview_token'],
        })
        assert result.is_success
        assert [json.loads(line) for line in result.text.splitlines()] == expected


def test_comparison_key_diagnostics_and_input_budget(tmp_path, monkeypatch):
    root = tmp_path / 'workspace'
    workspace = Workspace(root)
    original = workspace.add('Original', pl.DataFrame({'^id$': ['A', 'B'], 'value': [1, 2]}))
    updated = workspace.add('Updated', pl.DataFrame({'^id$': ['A', 'A'], 'value': [1, 3]}))
    options = {'old_id': original['id'], 'new_id': updated['id'], 'old_revision': 0, 'new_revision': 0, 'keys': ['^id$']}
    with TestClient(create_app(root)) as client:
        duplicate = client.post('/api/compare', json=options)
        assert duplicate.status_code == 400
        assert duplicate.json()['comparison_key'] == {
            'kind': 'duplicate_key', 'column': '^id$', 'side': 'new', 'row': 1, 'first_row': 0,
        }
        changed = workspace.commit(updated['id'], 0, pl.DataFrame({'^id$': ['A', '   '], 'value': [1, 3]}), {'op': 'edit'})
        assert client.post('/api/compare', json=options).status_code == 409
        options['new_revision'] = changed['revision']
        blank = client.post('/api/compare', json=options)
        assert blank.status_code == 400
        assert blank.json()['comparison_key'] == {'kind': 'missing_key', 'column': '^id$', 'side': 'new', 'row': 1}
        monkeypatch.setattr(api_module, 'MAX_PROCESSING_BYTES', 1)
        for path in ('/api/compare', '/api/compare/export'):
            blocked = client.post(path, json=options)
            assert blocked.status_code == 400 and 'Comparison inputs exceed' in blocked.json()['detail']


def test_scoped_comparison_matches_summary_and_full_cli_export(tmp_path):
    old_path = tmp_path / 'previous.csv'
    new_path = tmp_path / 'current.csv'
    old_path.write_text(
        'order_id,currency,amount,status\n0000,EUR,10.00,paid\n'
        '00121,USD,18.00,paid\n00122,USD,20.00,paid\n00123,USD,31.99,paid\n00124,USD,50.00,pending\n',
        encoding='utf-8',
    )
    new_path.write_text(
        'order_id,currency,amount,status\n0000,EUR,10.00,paid\n'
        '00121,USD,18.00,paid\n00122,USD,20.01,paid\n0000,EUR,10.00,paid\n'
        '00124,USD,50.01,paid\n00125,USD,7.50,paid\n',
        encoding='utf-8',
    )
    types = {'order_id': 'text', 'amount': 'decimal'}
    old, new = [read_file(path, column_types=types) for path in (old_path, new_path)]
    workspace = Workspace(tmp_path / 'workspace')
    old_id = workspace.add(old_path.name, old)['id']
    new_id = workspace.add(new_path.name, new)['id']
    filters = [{'column': 'currency', 'op': 'eq', 'value': 'USD'}, {'column': 'amount', 'op': 'gte', 'value': '10.00'}]
    options = {'old_id': old_id, 'new_id': new_id, 'old_revision': 0, 'new_revision': 0,
               'keys': ['order_id'], 'numeric_tolerance': '0.01', 'filters': filters}
    with TestClient(create_app(workspace.root)) as client:
        summary = payload(client.post('/api/compare', json=options | {'limit': 1}))
        assert [summary[name] for name in ('added', 'removed', 'modified')] == [0, 1, 1]
        assert summary['scope'] == {'filters': filters, 'old': {'source_rows': 5, 'matched_rows': 4},
                                    'new': {'source_rows': 6, 'matched_rows': 3}}
        assert summary['input_versions']['new']['revision'] == 0 and summary['changes_total'] == 2
        assert summary['changes'][0]['key'] == {'order_id': '00124'}
        response = client.post('/api/compare/export', json=options)
        assert response.is_success
        selected = [json.loads(line) for line in response.text.splitlines()]
        assert [(row['type'], row['key']['order_id']) for row in selected] == [('modified', '00124'), ('removed', '00123')]
        cli_summary, cli_output = tmp_path / 'summary.json', tmp_path / 'changes.jsonl'
        cli_summary.write_text(json.dumps(summary), encoding='utf-8')
        command = CliRunner().invoke(app, ['diff', str(old_path), str(new_path), '--key', 'order_id',
            '--column-type', 'order_id=text', '--column-type', 'amount=decimal', '--tolerance', '0.01',
            '--filters', str(cli_summary), '--changes-output', str(cli_output)])
        assert command.exit_code == 0, command.output
        assert json.loads(command.stdout)['scope'] == summary['scope']
        assert [json.loads(line) for line in cli_output.read_text(encoding='utf-8').splitlines()] == selected
        duplicate = workspace.commit(new_id, 0, pl.concat([new, new.slice(4, 1)]), {'op': 'append'})
        invalid = client.post('/api/compare', json=options | {'new_revision': duplicate['revision']})
        assert invalid.status_code == 400
        assert invalid.json()['comparison_key'] == {
            'kind': 'duplicate_key', 'column': 'order_id', 'side': 'new', 'row': 6, 'first_row': 4,
        }


def test_comparison_pages_and_full_jsonl_export(tmp_path):
    old_csv = "id,value\n" + "".join(f"{index},{index}\n" for index in range(220))
    new_csv = "id,value\n" + "".join(f"{index},{index + 1}\n" for index in range(220))
    with TestClient(create_app(tmp_path / "workspace")) as client:
        ids = []
        for name, contents in (("old.csv", old_csv), ("new.csv", new_csv)):
            upload = payload(client.post("/api/uploads", files={"file": (name, contents.encode())}))
            ids.append(payload(client.post(f"/api/uploads/{upload['token']}/commit", json={})))
        options = {
            "old_id": ids[0]["id"], "new_id": ids[1]["id"],
            "old_revision": ids[0]["revision"], "new_revision": ids[1]["revision"], "keys": ["id"],
        }
        first = payload(client.post("/api/compare", json=options | {"offset": 0, "limit": 100}))
        second = payload(client.post("/api/compare", json=options | {"offset": 100, "limit": 100}))
        last = payload(client.post("/api/compare", json=options | {"offset": 200, "limit": 100}))
        assert first["changes_total"] == 220
        assert len(first["changes"]) == 100 and len(second["changes"]) == 100 and len(last["changes"]) == 20
        assert second["changes"][0]["key"]["id"] == 100
        within_tolerance = payload(client.post("/api/compare", json=options | {"numeric_tolerance": 1}))
        assert within_tolerance["changes_total"] == 0 and within_tolerance["numeric_tolerance"] == 1
        exact_tolerance = options | {'numeric_tolerance': '0.999999999999999999'}
        precise = payload(client.post('/api/compare', json=exact_tolerance))
        precise_export = client.post('/api/compare/export', json=exact_tolerance)
        assert precise['changes_total'] == 220 and precise_export.is_success
        assert len(precise_export.text.splitlines()) == 220
        export = client.post("/api/compare/export", json=options)
        lines = export.text.splitlines()
        assert export.is_success and len(lines) == 220
        assert json.loads(lines[0])["type"] == "modified"
        step = {"op": "edit", "column": "value", "row": 0, "value": 9999}
        preview = payload(client.post(f"/api/datasets/{ids[1]['id']}/clean", json={"revision": 0, "step": step}))
        payload(client.post(f"/api/datasets/{ids[1]['id']}/clean", json={
            "revision": 0, "preview": False, "step": step, "input_versions": preview["input_versions"], "preview_token": preview["preview_token"],
        }))
        assert client.post("/api/compare/export", json=options).status_code == 409


def test_report_exports_deliver_pinned_jsonl_and_cleanup_when_over_budget(tmp_path, monkeypatch):
    import tempfile
    from pathlib import Path

    root = tmp_path / "workspace"
    scratch = Path(tempfile.gettempdir()) / "hanziva-datakit" / sha256(str(root.resolve()).encode()).hexdigest()[:20]
    workspace = Workspace(root)
    old = workspace.add("before.csv", pl.DataFrame({"id": [1, 2, 3], "group": ["a", "b", "b"], "text": [" x ", "steady", "y"]}))
    new = workspace.add("after.csv", pl.DataFrame({"id": [1, 2, 4], "group": ["a", "b", "b"], "text": ["new", "steady", "z"]}))
    url = f"/api/datasets/{old['id']}"
    analysis = {
        "revision": 0, "mode": "frequency", "x": "group",
        "filter": {"field": "group", "operator": "equals", "value": "b"},
    }
    comparison = {
        "old_id": old["id"], "old_revision": 0, "new_id": new["id"], "new_revision": 0,
        "keys": ["id"], "change_type": "modified",
    }
    with TestClient(create_app(root)) as client:
        quality = payload(client.post(url + "/quality", json={"revision": 0, "rules": []}))
        issue = next(item for item in quality["issues"] if item["type"] == "whitespace")
        evidence = {"revision": 0, "rules": [], "issue_id": issue["id"]}
        cases = [
            (url + "/analysis/export", analysis, {"group": "b", "count": 2}),
            ("/api/compare/export", comparison, {"type": "modified", "key": {"id": 1}}),
            (url + "/quality/issues/export", evidence, {"row_number": 1}),
        ]
        for endpoint, options, expected in cases:
            receipt = payload(client.post(endpoint, json=options | {"delivery": "download"}))
            href = f"/api/report-downloads/{receipt['download_token']}"
            download = client.get(href)
            assert download.is_success and download.headers["content-type"] == "application/x-ndjson"
            assert len(download.content) == receipt["bytes"] and receipt["rows"] == 1
            row = json.loads(download.content)
            assert all(row[name] == value for name, value in expected.items())
            assert client.get(href).status_code == 404
        assert not list(scratch.glob("datakit-report-export-*"))

        monkeypatch.setattr(api_module, "MAX_REPORT_ROWS", 1)
        limited = client.post("/api/compare/export", json={**comparison, "change_type": None, "delivery": "download"})
        assert limited.status_code == 400 and "row limit" in limited.json()["detail"]
        assert not list(scratch.glob("datakit-report-export-*"))

        monkeypatch.setattr(api_module, "MAX_REPORT_BYTES", 24)
        limited = client.post(url + "/quality/issues/export", json=evidence | {"delivery": "download"})
        assert limited.status_code == 400 and "file size limit" in limited.json()["detail"]
        assert not list(scratch.glob("datakit-report-export-*"))


def test_report_cancellation_after_writing_removes_partial_file(tmp_path, monkeypatch):
    import tempfile
    from concurrent.futures import ThreadPoolExecutor
    from pathlib import Path
    from threading import Event

    root = tmp_path / "workspace"
    scratch = Path(tempfile.gettempdir()) / "hanziva-datakit" / sha256(str(root.resolve()).encode()).hexdigest()[:20]
    workspace = Workspace(root)
    old = workspace.add("before.csv", pl.DataFrame({"id": [1]}))
    new = workspace.add("after.csv", pl.DataFrame({"id": [2]}))
    progressed, release = Event(), Event()

    def paced_changes(*args, check_cancel, **kwargs):
        yield {"type": "added", "key": {"id": 2}}
        progressed.set()
        assert release.wait(5)
        check_cancel()
        yield {"type": "removed", "key": {"id": 1}}

    monkeypatch.setattr(api_module, "iter_diff_changes", paced_changes)
    operation = "f" * 32
    options = {
        "old_id": old["id"], "old_revision": 0, "new_id": new["id"], "new_revision": 0,
        "keys": ["id"], "operation_id": operation, "delivery": "download",
    }
    path = f"/api/report-downloads/{operation}"
    with TestClient(create_app(root)) as client, ThreadPoolExecutor(max_workers=1) as executor:
        response = executor.submit(client.post, "/api/compare/export", json=options)
        try:
            assert progressed.wait(5)
            progress = payload(client.get(path + "/progress"))
            assert progress["rows"] == 1 and progress["bytes"] > 0
            assert payload(client.post(path + "/cancel"))["cancelling"]
        finally:
            release.set()
        result = response.result(timeout=5)
        assert result.status_code == 400 and result.json()["error"]["code"] == "cancelled"
        assert client.get(path + "/progress").status_code == 404
        task = payload(client.get('/api/jobs/' + operation))
        assert task['state'] == 'cancelled' and task['result'] is None
        assert not list(scratch.glob("datakit-report-export-*"))


def test_cli_diff_pages_and_writes_all_changes_without_overwrite(tmp_path):
    old = tmp_path / "old.csv"
    new = tmp_path / "new.csv"
    output = tmp_path / "changes.jsonl"
    old.write_text("id,value\n1,a\n2,b\n")
    new.write_text("id,value\n1,x\n2,y\n")
    result = CliRunner().invoke(app, [
        "diff", str(old), str(new), "--key", "id", "--limit", "1", "--changes-output", str(output),
    ])
    assert result.exit_code == 0, result.stdout
    assert json.loads(result.stdout)["changes_total"] == 2
    assert len(output.read_text().splitlines()) == 2
    retry = CliRunner().invoke(app, [
        "diff", str(old), str(new), "--key", "id", "--changes-output", str(output),
    ])
    assert retry.exit_code == 2
    assert len(output.read_text().splitlines()) == 2


def test_quality_report_reproduces_saved_rules_and_original_file_line(tmp_path):
    from pathlib import Path

    fixtures = Path(__file__).resolve().parents[1] / 'examples'
    original = fixtures / 'import_edge_cases.csv'
    template = json.loads((fixtures / 'import_edge_cases.pipeline.json').read_text())
    rules = template['rules']
    with TestClient(create_app(tmp_path / 'workspace')) as client:
        staged = payload(client.post('/api/uploads', files={'file': (original.name, original.read_bytes())}))
        imported = payload(client.post(f"/api/uploads/{staged['token']}/commit", json=template['input_options'] | {'accept_invalid': True}))
        route = f"/api/datasets/{imported['id']}"
        saved = payload(client.post('/api/quality-rule-sets', json={
            'name': 'Order review', 'dataset_id': imported['id'], 'revision': 0, 'rules': rules, 'weights': {},
        }))
        scan = {'revision': 0, 'rules': rules, 'rule_set': {'id': saved['id'], 'version': 1}}
        result = payload(client.post(route + '/quality', json=scan))
        assert result['score'] == 96.19 and result['source']['is_import_snapshot'] is True
        assert result['rule_set'] == {'id': saved['id'], 'name': 'Order review', 'version': 1}
        assert client.post(route + '/quality', json=scan | {'rules': []}).status_code == 409
        issue = next(i for i in result['issues'] if i['type'] == 'required' and i['column'] == 'event_date')

    origin = result.pop('source')
    rule_set = result.pop('rule_set')
    engine = result.pop('engine_version')
    for item in result['issues']:
        item.pop('evidence_token')
    report = tmp_path / 'quality.json'
    report.write_text(json.dumps({'schema_version': 1, 'source': origin, 'rules': rules, 'weights': {},
                                  'rule_set': rule_set, 'engine_version': engine, 'report': result}))
    runner = CliRunner()
    arguments = ['--rules', str(report), '--reproduce-report', '--issue', str(issue['id'])]
    replayed = runner.invoke(app, ['validate', str(original), *arguments])
    assert replayed.exit_code == 0, replayed.output
    verified = json.loads(replayed.stdout)
    assert verified['reproduction']['matched'] and verified['score'] == 96.19
    assert verified['evidence']['source_locations'] == [{'row_number': 3, 'line_start': 4, 'line_end': 4}]
    assert verified['evidence']['rows'][0][:2] == [3, '00125']

    changed = tmp_path / original.name
    changed.write_bytes(original.read_bytes().replace(b'not-a-date', b'2026-11-03'))
    rejected = runner.invoke(app, ['validate', str(changed), *arguments])
    assert rejected.exit_code == 2 and 'input SHA-256' in rejected.stderr


def test_quality_issues_drill_down_and_export_complete_evidence(tmp_path):
    contents = "id,label\n" + "".join(f"{index},  value  \n" for index in range(120))
    with TestClient(create_app(tmp_path / "workspace")) as client:
        upload = payload(client.post("/api/uploads", files={"file": ("quality.csv", contents.encode())}))
        dataset = payload(client.post(f"/api/uploads/{upload['token']}/commit", json={}))
        url = f"/api/datasets/{dataset['id']}"
        report = payload(client.post(url + "/quality", json={"revision": 0, "rules": []}))
        issue = next(item for item in report["issues"] if item["type"] == "whitespace")
        options = {"revision": 0, "rules": [], "issue_id": issue["id"], "scan_issue": issue}
        first = payload(client.post(url + "/quality/issues", json=options | {"offset": 0, "limit": 100}))
        last = payload(client.post(url + "/quality/issues", json=options | {"offset": 100, "limit": 100}))
        assert first["total"] == issue["count"] == 120
        assert len(first["rows"]) == 100 and len(last["rows"]) == 20
        assert first["rows"][0][0] == 1 and last["rows"][0][0] == 101
        export = client.post(url + "/quality/issues/export", json=options)
        lines = export.text.splitlines()
        assert export.is_success and len(lines) == 120
        assert json.loads(lines[0])["row_number"] == 1
        assert client.post(url + '/quality/issues', json=options | {'weights': {'uniqueness': 0}}).status_code == 409
        assert client.post(url + '/quality/issues/export', json=options | {'scan_issue': issue | {'count': 1}}).status_code == 409
        changed = client.post(url + '/quality/issues', json=options | {'revision': 1})
        assert changed.status_code == 409

    frame = pl.DataFrame({"id": [1, 1, 3, 4, 5], "text": ["x", "x", " ", "ok", "ok"],
                          "amount": [1.0, 1.0, 3.0, 100.0, float("inf")]})
    rules = [{"column": "id", "type": "unique"}, {"column": "text", "type": "required"}]
    report = validate_frame(frame, rules)
    for issue in report["issues"]:
        assert quality_issue_rows(frame, rules, issue["id"])["total"] == issue["count"]


def test_sql_export_preserves_duplicate_column_values_and_safe_text(tmp_path):
    import csv
    from datakit.query import export_query_csv, query
    statement = "SELECT 1 AS x, 2 AS x, '=SUM(1,2)' AS \"=formula\", -7 AS negative"
    preview = query({}, statement)
    target = tmp_path / 'safe.csv'
    export_query_csv({}, statement, target, formula_safe=True)
    with target.open(newline='') as source:
        rows = list(csv.reader(source))
    assert rows[0] == ['x', 'x_1', "'=formula", 'negative']
    assert rows[1] == ['1', '2', "'=SUM(1,2)", '-7']
    assert preview.columns == ['x', 'x_1', '=formula', 'negative']

    timestamps = pl.DataFrame({'stamp': pl.Series([1700000000123456789], dtype=pl.Int64).cast(pl.Datetime('ns'))})
    precise = tmp_path / 'precise.csv'
    export_query_csv({'source': timestamps}, 'SELECT stamp FROM source', precise)
    assert '2023-11-14T22:13:20.123456789' in precise.read_text()

    limited = tmp_path / 'limited.csv'
    with pytest.raises(ValueError, match="file limit"):
        export_query_csv({}, "SELECT '多字节' AS value", limited, max_bytes=12)
    assert not limited.exists()


def test_sql_preview_csv_preserves_nested_large_integer_types(tmp_path):
    import csv
    from io import StringIO

    statement = "SELECT [9007199254740993::BIGINT, 4::BIGINT] AS numbers, {'id': 9007199254740993::BIGINT} AS record"
    with TestClient(create_app(tmp_path / 'workspace')) as client:
        preview = payload(client.post('/api/sql', json={'sql': statement}))
        assert preview['rows'][0]['numbers'][0] == '9007199254740993'
        overrides = preview['csv_overrides'][0]
        assert json.loads(overrides['numbers']) == [9007199254740993, 4]
        assert json.loads(overrides['record']) == {'id': 9007199254740993}
        exported = client.post('/api/sql/export', json={'sql': statement, 'sources': preview['sources']})
        assert exported.is_success
        rows = list(csv.DictReader(StringIO(exported.text)))
        assert json.loads(rows[0]['numbers']) == json.loads(overrides['numbers'])
        assert json.loads(rows[0]['record']) == json.loads(overrides['record'])


def test_sql_preview_csv_retains_float_spelling_and_matches_boolean_export(tmp_path):
    import csv
    from io import StringIO

    statement = 'SELECT 1.0::DOUBLE AS integral, -0.0::DOUBLE AS negative_zero, 1e20::DOUBLE AS large, true AS approved'
    with TestClient(create_app(tmp_path / 'workspace')) as client:
        preview = payload(client.post('/api/sql', json={'sql': statement}))
        overrides = preview['csv_overrides'][0]
        assert overrides['integral'] == '1.0'
        assert overrides['negative_zero'] == '-0.0'
        exported = client.post('/api/sql/export', json={'sql': statement, 'sources': preview['sources']})
        assert exported.is_success
        row, = csv.DictReader(StringIO(exported.text))
        assert all(row[name] == overrides[name] for name in ('integral', 'negative_zero', 'large'))
        assert row['approved'] == 'true' and preview['rows'][0]['approved'] is True


def test_sql_guards_nanosecond_duration_and_timezone_inputs_before_comparison(tmp_path):
    import pyarrow as pa
    from datakit.query import _submicrosecond_fields, query

    nested = pa.schema([pa.field('items', pa.list_(pa.struct([
        pa.field('duration', pa.duration('ns')), pa.field('timestamp', pa.timestamp('ns', tz='UTC')),
        pa.field('safe', pa.timestamp('ns')),
    ])))])
    assert _submicrosecond_fields(nested) == ['items[].duration', 'items[].timestamp']
    root = tmp_path / 'workspace'
    workspace = Workspace(root)
    frame = pl.DataFrame({'id': [1], 'span': pl.Series([1], dtype=pl.Int64).cast(pl.Duration('ns')),
                          'stamp': pl.Series([1], dtype=pl.Int64).cast(pl.Datetime('ns', 'UTC'))}).with_columns(
                              pl.struct('id', 'span').alias('nested'))
    risky = workspace.add('risky.parquet', frame)
    safe = workspace.add('safe.parquet', pl.DataFrame({'id': [2]}))
    statement = f"SELECT span = INTERVAL 0 SECOND AS zero_span, stamp = TIMESTAMPTZ '1970-01-01 00:00:00+00' AS epoch FROM {risky['alias']}"
    with TestClient(create_app(root)) as client:
        blocked = client.post('/api/sql', json={'sql': statement})
        assert blocked.status_code == 400 and f"{risky['alias']}.span" in blocked.json()['detail']
        assert f"{risky['alias']}.stamp" in blocked.json()['detail']
        assert client.post('/api/sql', json={'sql': f"SELECT id FROM {risky['alias']}"}).status_code == 400
        assert payload(client.post('/api/sql', json={'sql': f"SELECT id FROM {safe['alias']}"}))['rows'] == [{'id': 2}]
        approved = payload(client.post('/api/sql', json={'sql': statement, 'allow_submicrosecond_loss': True}))
        assert approved['rows'] == [{'zero_span': True, 'epoch': True}]  # DuckDB rounded both 1 ns inputs.
        export = {'sql': statement, 'sources': approved['sources']}
        assert client.post('/api/sql/export', json=export).status_code == 400
        assert client.post('/api/sql/export', json=export | {'allow_submicrosecond_loss': True}).is_success
        assert client.post('/api/sql', json={'sql': statement, 'allow_submicrosecond_loss': 'yes'}).status_code == 400
        raw_interval = client.post('/api/sql', json={'sql': f"SELECT span FROM {risky['alias']}", 'allow_submicrosecond_loss': True})
        assert raw_interval.status_code == 400 and 'Cast them to text' in raw_interval.json()['detail']
        as_text = client.post('/api/sql', json={'sql': f"SELECT CAST(span AS VARCHAR) AS span FROM {risky['alias']}", 'allow_submicrosecond_loss': True})
        assert as_text.is_success
        assert client.post('/api/sql', json={'sql': statement, 'save': True, 'save_token': approved['save_token']}).status_code == 409
        saved = payload(client.post('/api/sql', json={'sql': statement, 'save': True, 'save_token': approved['save_token'], 'allow_submicrosecond_loss': True}))
        assert saved['dataset']['rows'] == 1
        approved_history = payload(client.get(f"/api/datasets/{saved['dataset']['id']}/history"))['steps'][0]['sql_query']
        assert approved_history['allow_submicrosecond_loss'] is True
        assert approved_history['query_sha256'] == sha256(statement.encode()).hexdigest() and 'sql' not in approved_history
        safe_query = f"SELECT * FROM {risky['alias']}"
        excluded = payload(client.post('/api/sql', json={'sql': safe_query, 'exclude_submicrosecond_fields': True}))
        assert excluded['rows'] == [{'id': 1}]
        assert excluded['excluded_fields'] == [{'alias': risky['alias'], 'fields': ['span', 'stamp', 'nested'], 'omitted': 0, 'names_truncated': False}]
        blocked_field = client.post('/api/sql', json={'sql': statement, 'exclude_submicrosecond_fields': True})
        assert blocked_field.status_code == 400
        assert client.post('/api/sql', json={'sql': safe_query, 'save': True, 'save_token': excluded['save_token']}).status_code == 409
        saved_safe = payload(client.post('/api/sql', json={'sql': safe_query, 'save': True, 'save_token': excluded['save_token'], 'exclude_submicrosecond_fields': True}))['dataset']
        assert saved_safe['rows'] == 1
        safe_history = payload(client.get(f"/api/datasets/{saved_safe['id']}/history"))['steps'][0]['sql_query']
        assert safe_history['excluded_fields'] == excluded['excluded_fields'] and not safe_history['allow_submicrosecond_loss']
        assert safe_history['inputs'][0]['id'] == risky['id'] and safe_history['inputs'][0]['revision'] == 0
        export_safe = client.post('/api/sql/export', json={'sql': safe_query, 'sources': excluded['sources'], 'exclude_submicrosecond_fields': True})
        assert export_safe.is_success and export_safe.text.splitlines() == ['id', '1']
        assert client.post('/api/sql', json={'sql': safe_query, 'allow_submicrosecond_loss': True, 'exclude_submicrosecond_fields': True}).status_code == 400
    with pytest.raises(ValueError, match='sub-microsecond precision'):
        query({'risky': frame}, 'SELECT id FROM risky')
    assert query({'risky': frame}, 'SELECT id FROM risky', allow_submicrosecond_loss=True)['id'].to_list() == [1]
    assert query({'risky': frame}, 'SELECT * FROM risky', exclude_submicrosecond_fields=True).columns == ['id']


def test_sql_reads_a_pinned_parquet_snapshot_without_materializing_input(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    import pyarrow as pa

    root = tmp_path / "workspace"
    workspace = Workspace(root)
    stamp = 1700000000123456789
    frame = pl.DataFrame({
        "id": [1, 2], "value": [Decimal("12.52"), Decimal("99.99")],
        "stamp": pl.Series([stamp, stamp + 1]).cast(pl.Datetime("ns")),
        "unused": ["a", "b"],
    })
    source = workspace.add("source.parquet", frame)
    unrelated = workspace.add("unrelated.parquet", pl.DataFrame({"id": [9]}))
    snapshot = next(root.glob(f"{source['id']}-*.parquet"))
    started, release = Event(), Event()
    run_query = api_module.query_preview

    def observe_inputs(tables, *args, **kwargs):
        assert list(tables) == [source["alias"]]
        assert isinstance(tables[source["alias"]], pa.NativeFile)
        started.set()
        if not release.wait(5):
            raise RuntimeError("The test did not release the query.")
        return run_query(tables, *args, **kwargs)

    def forbid_materializing(*args, **kwargs):
        pytest.fail("SQL loaded an entire dataset into a DataFrame.")

    monkeypatch.setattr(api_module, "query_preview", observe_inputs)
    monkeypatch.setattr(Workspace, "frame", forbid_materializing)
    sql = f"SELECT value, CAST(epoch_ns(stamp) AS VARCHAR) AS ns FROM {source['alias']} WHERE id = 1"
    with TestClient(create_app(root)) as client, ThreadPoolExecutor(max_workers=1) as executor:
        response = executor.submit(client.post, "/api/sql", json={"sql": sql})
        try:
            assert started.wait(3)
            restore = client.post("/api/workspace/restore", files={"file": ("unused.zip", b"not opened")})
            assert restore.status_code == 409 and "active SQL" in restore.json()["detail"]
            assert client.delete(f"/api/datasets/{source['id']}").is_success
        finally:
            release.set()
        result = payload(response.result(timeout=5))
        assert result["rows"] == [{"value": "12.52", "ns": str(stamp)}]
        assert result["sources"] == [{"id": source["id"], "revision": 0}]
        assert [item["id"] for item in payload(client.get("/api/datasets"))] == [unrelated["id"]]
    assert not snapshot.exists()


def test_sql_preview_limits_arrow_data_and_encoded_json_without_limit_to_full_export(tmp_path, monkeypatch):
    byte_limit = 1200
    monkeypatch.setattr(api_module, "SQL_PREVIEW_RESPONSE_BYTES", byte_limit)
    with TestClient(create_app(tmp_path / "workspace")) as client:
        sql = "SELECT id, CASE id WHEN 0 THEN 'small' ELSE repeat(chr(34), 800) END AS text FROM range(2) t(id) ORDER BY id"
        response = client.post("/api/sql", json={"sql": sql})
        preview = payload(response)
        assert len(response.content) <= byte_limit
        assert preview["truncation_reason"] == "size_limit"
        assert preview["rows"] == [{"id": 0, "text": "small"}]
        assert "save_token" not in preview
        full = client.post("/api/sql/export", json={"sql": sql, "sources": preview["sources"]})
        assert full.is_success and b"small" in full.content and len(full.content) > byte_limit

        oversized = payload(client.post("/api/sql", json={"sql": "SELECT repeat('漢', 1000) AS text"}))
        assert oversized["truncation_reason"] == "size_limit"
        assert oversized["rows"] == [] and oversized["columns"][0]["name"] == "text"

        limited = payload(client.post("/api/sql", json={"sql": "SELECT * FROM range(3)", "limit": 2}))
        assert limited["truncation_reason"] == "row_limit" and len(limited["rows"]) == 2

        complete = payload(client.post("/api/sql", json={"sql": "SELECT 1 AS id"}))
        assert complete["rows"] == [{"id": 1}] and complete["save_token"] and not complete["truncated"]


def test_sql_native_download_is_bounded_one_use_and_cleans_abandoned_files(tmp_path, monkeypatch):
    import tempfile
    from pathlib import Path

    import datakit.downloads as download_module

    now = 1000.0
    monkeypatch.setattr(download_module, "monotonic", lambda: now)
    monkeypatch.setattr(api_module, "MAX_SQL_DOWNLOADS", 2)
    root = tmp_path / "workspace"
    scratch = Path(tempfile.gettempdir()) / "hanziva-datakit" / sha256(str(root.resolve()).encode()).hexdigest()[:20]
    options = {"sql": "SELECT range AS id FROM range(5)", "sources": [], "delivery": "download"}
    with TestClient(create_app(root)) as client:
        first = payload(client.post("/api/sql/export", json=options))
        second = payload(client.post("/api/sql/export", json=options))
        assert len(list(scratch.glob("datakit-sql-export-*/query-results.csv"))) == 2
        assert client.post("/api/sql/export", json=options).status_code == 429

        href = f"/api/sql/downloads/{first['download_token']}"
        download = client.get(href, headers={"Range": "bytes=0-1"})
        assert download.status_code == 200 and download.headers["accept-ranges"] == "none"
        assert download.headers["cache-control"] == "no-store"
        assert download.headers["content-disposition"] == 'attachment; filename="query-results.csv"'
        assert download.content.decode().splitlines() == ["id", "0", "1", "2", "3", "4"]
        assert first["bytes"] == len(download.content) and first["rows"] == 5
        assert client.get(href).status_code == 404
        assert len(list(scratch.glob("datakit-sql-export-*/query-results.csv"))) == 1

        second_href = f"/api/sql/downloads/{second['download_token']}"
        assert client.delete(second_href).status_code == 204
        assert client.get(second_href).status_code == 404
        expiring = payload(client.post("/api/sql/export", json=options))
        now += api_module.DOWNLOAD_TTL + 1
        assert client.get(f"/api/sql/downloads/{expiring['download_token']}").status_code == 404
        assert not list(scratch.glob("datakit-sql-export-*/query-results.csv"))


def test_sql_download_reclaims_file_if_transfer_is_interrupted(tmp_path):
    import asyncio

    from datakit.downloads import DownloadSpool

    spool = DownloadSpool(tmp_path, capacity=1, ttl_seconds=60)
    token, path = spool.reserve("query-results.csv")
    path.write_text("id\r\n1\r\n", encoding="utf-8")
    spool.publish(token)
    response = spool.response(token)

    async def disconnected_send(message):
        if message["type"] == "http.response.body":
            raise BrokenPipeError("Client disconnected during the transfer.")

    scope = {"type": "http", "method": "GET", "headers": [], "asgi": {"spec_version": "2.4"}}
    with pytest.raises(BrokenPipeError):
        asyncio.run(response(scope, None, disconnected_send))
    assert not path.parent.exists()
    assert spool.response(token) is None
    spool.reserve("next.csv")
    spool.close()


def test_sql_full_export_is_bounded_and_pinned_to_preview_sources(tmp_path):
    contents = "id,value\n" + "".join(f"{index},v{index}\n" for index in range(25))
    with TestClient(create_app(tmp_path / "workspace")) as client:
        upload = payload(client.post("/api/uploads", files={"file": ("sql.csv", contents.encode())}))
        dataset = payload(client.post(f"/api/uploads/{upload['token']}/commit", json={}))
        unrelated_upload = payload(client.post("/api/uploads", files={"file": ("unrelated.csv", b"other\n1\n")}))
        unrelated = payload(client.post(f"/api/uploads/{unrelated_upload['token']}/commit", json={}))
        statement = f"WITH filtered AS (SELECT id, value FROM {dataset['alias']}) SELECT * FROM filtered ORDER BY id"
        sql_preview = payload(client.post("/api/sql", json={"sql": statement, "limit": 5}))
        assert len(sql_preview["rows"]) == 5 and sql_preview["truncated"] is True
        assert sql_preview["sources"] == [{"id": dataset["id"], "revision": dataset["revision"]}]
        export = client.post("/api/sql/export", json={"sql": statement, "sources": sql_preview["sources"]})
        assert export.is_success
        lines = export.content.decode().splitlines()
        assert len(lines) == 26 and lines[0] == "id,value" and lines[-1] == "24,v24"
        step = {"op": "edit", "column": "other", "row": 0, "value": 2}
        unrelated_preview = payload(client.post(f"/api/datasets/{unrelated['id']}/clean", json={
            "revision": unrelated["revision"], "step": step,
        }))
        payload(client.post(f"/api/datasets/{unrelated['id']}/clean", json={
            "revision": unrelated["revision"], "preview": False, "step": step,
            "input_versions": unrelated_preview["input_versions"], "preview_token": unrelated_preview["preview_token"],
        }))
        assert client.post("/api/sql/export", json={"sql": statement, "sources": sql_preview["sources"]}).is_success
        step = {"op": "edit", "column": "value", "row": 0, "value": "changed"}
        preview = payload(client.post(f"/api/datasets/{dataset['id']}/clean", json={
            "revision": dataset["revision"], "step": step,
        }))
        payload(client.post(f"/api/datasets/{dataset['id']}/clean", json={
            "revision": dataset["revision"], "preview": False, "step": step,
            "input_versions": preview["input_versions"], "preview_token": preview["preview_token"],
        }))
        assert client.post("/api/sql/export", json={"sql": statement, "sources": sql_preview["sources"]}).status_code == 409


def test_workspace_backup_includes_committed_catalog_wal(tmp_path):
    root = tmp_path / 'workspace'
    workspace = Workspace(root)
    workspace.add('orders.csv', pl.DataFrame({'id': [1]}))
    with sqlite3.connect(root / 'catalog.sqlite3') as db:
        assert db.execute('PRAGMA journal_mode=WAL').fetchone()[0].lower() == 'wal'
        db.execute('PRAGMA wal_autocheckpoint=0')
        db.execute("INSERT INTO quality_rule_sets(id,name,current_version) VALUES ('wal-rule','WAL rule',1)")
        db.execute("INSERT INTO quality_rule_versions(set_id,version,rules,weights,created_at) VALUES ('wal-rule',1,'[]','{}',1)")
        db.commit()
        assert (root / 'catalog.sqlite3-wal').stat().st_size > 0
        archive = tmp_path / 'wal-backup.zip'
        workspace.backup(archive)
        restored_root = tmp_path / 'restored'
        Workspace.restore(archive, restored_root)
        assert Workspace(restored_root).quality_rule_set('wal-rule')['name'] == 'WAL rule'


def test_backup_rejects_snapshot_changed_between_hash_and_copy(tmp_path, monkeypatch):
    from datakit.store import SnapshotUnavailable

    root = tmp_path / 'workspace'
    workspace = Workspace(root)
    dataset = workspace.add('orders.csv', pl.DataFrame({'id': list(range(100))}))
    snapshot = next(root.glob(f"{dataset['id']}-*.parquet"))
    original = snapshot.read_bytes()
    original_sha = workspace._sha256
    changed = [False]

    def mutate_after_hash(path, check_cancel=None):
        checksum = original_sha(path, check_cancel)
        if path == snapshot and not changed[0]:
            content = bytearray(original)
            content[10] ^= 1
            snapshot.write_bytes(content)
            changed[0] = True
        return checksum

    monkeypatch.setattr(workspace, '_sha256', mutate_after_hash)
    destination = tmp_path / 'backup.zip'
    with pytest.raises(SnapshotUnavailable, match='changed while being written'):
        workspace.backup(destination)
    assert not destination.exists() and not list(tmp_path.glob('.backup.zip.*.partial'))


def test_prepared_workspace_backup_download_and_cancellation(tmp_path, monkeypatch):
    import datakit.downloads as downloads_module
    import datakit.store as store_module
    import os

    root = tmp_path / 'workspace'
    workspace = Workspace(root)
    source = workspace.add('orders.csv', pl.DataFrame({'id': [1, 2], 'value': ['a', 'b']}))
    current = [1000.0]
    monkeypatch.setattr(downloads_module, 'monotonic', lambda: current[0])
    with TestClient(create_app(root)) as client:
        prepared = payload(client.post('/api/workspace/backups'))
        assert prepared['datasets'] == 1 and prepared['versions'] == 1
        assert client.post('/api/workspace/backups').status_code == 429
        url = '/api/workspace/backups/' + prepared['download_token']
        response = client.get(url)
        assert response.is_success and len(response.content) == prepared['bytes']
        assert sha256(response.content).hexdigest() == prepared['sha256']
        assert client.get(url).status_code == 404
        archive = tmp_path / 'backup.zip'
        archive.write_bytes(response.content)
        restored_root = tmp_path / 'restored'
        Workspace.restore(archive, restored_root)
        assert Workspace(restored_root).frame(source['id']).to_dicts() == [{'id': 1, 'value': 'a'}, {'id': 2, 'value': 'b'}]

        expiring = payload(client.post('/api/workspace/backups'))
        current[0] += api_module.DOWNLOAD_TTL + 1
        assert client.get('/api/workspace/backups/' + expiring['download_token']).status_code == 404
        discarded = payload(client.post('/api/workspace/backups'))
        assert client.delete('/api/workspace/backups/' + discarded['download_token']).status_code == 204
        assert client.get('/api/workspace/backups/' + discarded['download_token']).status_code == 404

    cancelled = tmp_path / 'cancelled.zip'
    calls = [0]
    def stop_during_copy():
        calls[0] += 1
        if calls[0] >= 6:
            raise InterruptedError('cancelled')
    with pytest.raises(InterruptedError):
        workspace.backup(cancelled, check_cancel=stop_during_copy)
    assert not cancelled.exists() and not list(tmp_path.glob('.cancelled.zip.*.partial'))
    oversized = tmp_path / 'oversized.zip'
    with monkeypatch.context() as limited:
        limited.setattr(store_module, 'MAX_WORKSPACE_BACKUP_BYTES', len(response.content) - 1)
        with pytest.raises(ValueError, match='restore size or file-count limit'):
            workspace.backup(oversized)
    assert not oversized.exists() and not list(tmp_path.glob('.oversized.zip.*.partial'))
    workspace.add('larger.parquet', pl.DataFrame({'value': [os.urandom(100_000)]}))
    with monkeypatch.context() as limited:
        limited.setattr(store_module, 'MAX_WORKSPACE_BACKUP_BYTES', len(response.content) + 4096)
        restored = workspace.restore_in_place(archive)
    assert restored['safety_backup_kind'] == 'workspace_directory'
    assert len(Workspace(Path(restored['safety_backup'])).list()) == 2
    assert len(Workspace(root).list()) == 1


def test_verify_workspace_backup_without_replacing_workspace(tmp_path):
    root = tmp_path / 'workspace'
    workspace = Workspace(root)
    dataset = workspace.add('orders.csv', pl.DataFrame({'id': [1, 2]}))
    archive = tmp_path / 'backup.zip'
    receipt = workspace.backup(archive)
    current = workspace.commit(dataset['id'], dataset['revision'], pl.DataFrame({'id': [3]}), {'op': 'edit'})
    checksum = receipt['sha256']
    result = Workspace.verify_backup(archive, scratch_root=tmp_path, expected_sha256=checksum.upper())
    assert result['verified'] and result['expected_sha256_matched'] and result['datasets'] == 1 and result['versions'] == 1
    assert result['recorded_snapshot_checksums'] == 1 and result['unrecorded_snapshot_checksums'] == 0
    assert result['snapshot_data'] == 'not_checked'
    deep_result = Workspace.verify_backup(archive, scratch_root=tmp_path, deep=True)
    assert deep_result['snapshot_data'] == 'readable' and deep_result['snapshots_read'] == 1
    assert result['sha256'] == checksum and workspace.frame(dataset['id'], current['revision']).item() == 3
    assert not list(tmp_path.glob('datakit-verify-backup-*'))

    cli = CliRunner().invoke(app, ['verify-backup', str(archive), '--scratch', str(tmp_path), '--expected-sha256', checksum, '--deep'])
    assert cli.exit_code == 0 and json.loads(cli.stdout)['snapshot_data'] == 'readable'
    cli = CliRunner().invoke(app, ['verify-backup', str(archive), '--expected-sha256', '0' * 64])
    assert cli.exit_code == 2 and 'does not match' in cli.stderr
    with TestClient(create_app(root)) as client:
        verified = payload(client.post('/api/workspace/backups/verify', data={'expected_sha256': checksum, 'deep': 'true'},
                                       files={'file': ('backup.zip', archive.read_bytes())}))
        assert verified['sha256'] == checksum and verified['expected_sha256_matched'] and verified['snapshot_data'] == 'readable'
        rejected = client.post('/api/workspace/backups/verify', data={'expected_sha256': '0' * 64},
                               files={'file': ('backup.zip', archive.read_bytes())})
        assert rejected.status_code == 400 and 'does not match' in rejected.json()['detail']
        damaged = BytesIO()
        with ZipFile(archive) as original, ZipFile(damaged, 'w') as changed:
            for name in original.namelist():
                content = original.read(name)
                if name.endswith('.parquet'):
                    content = b'X' + content[1:]
                changed.writestr(name, content)
        rejected = client.post('/api/workspace/backups/verify', files={'file': ('damaged.zip', damaged.getvalue())})
        assert rejected.status_code == 400 and 'checksum' in rejected.json()['detail']
        invalid_catalog = BytesIO()
        with ZipFile(archive) as original, ZipFile(invalid_catalog, 'w') as changed:
            manifest = json.loads(original.read('manifest.json'))
            catalog = b'not a sqlite database'
            manifest['catalog'].update(size=len(catalog), sha256=sha256(catalog).hexdigest())
            for name in original.namelist():
                content = catalog if name == 'catalog.sqlite3' else json.dumps(manifest).encode() if name == 'manifest.json' else original.read(name)
                changed.writestr(name, content)
        rejected = client.post('/api/workspace/backups/verify', files={'file': ('invalid.zip', invalid_catalog.getvalue())})
        assert rejected.status_code == 400 and 'corrupt or incomplete' in rejected.json()['detail']
        assert payload(client.get('/api/datasets'))[0]['revision'] == current['revision']

    def cancel_after_staging():
        if list(tmp_path.glob('datakit-verify-backup-*')):
            raise InterruptedError('cancelled')
    with pytest.raises(InterruptedError):
        Workspace.verify_backup(archive, scratch_root=tmp_path, check_cancel=cancel_after_staging)
    assert not list(tmp_path.glob('datakit-verify-backup-*'))


def test_deep_backup_verification_detects_corruption_before_backup(tmp_path):
    import pyarrow as pa
    import pyarrow.parquet as pq
    from datakit.store import SnapshotUnavailable

    root = tmp_path / 'workspace'
    workspace = Workspace(root)
    dataset = workspace.add('orders.csv', pl.DataFrame({'id': list(range(1000))}))
    snapshot = next(root.glob(f"{dataset['id']}-*.parquet"))
    pq.write_table(pa.table({'id': pa.array(list(range(1000)), type=pa.int64())}), snapshot,
                   compression='NONE', use_dictionary=False, write_page_checksum=True)
    column = pq.ParquetFile(snapshot).metadata.row_group(0).column(0)
    content = bytearray(snapshot.read_bytes())
    content[column.data_page_offset + column.total_compressed_size - 4] ^= 1
    snapshot.write_bytes(content)
    with sqlite3.connect(root / 'catalog.sqlite3') as db:
        db.execute('UPDATE versions SET snapshot_sha256=NULL WHERE dataset=?', (dataset['id'],))
    archive = tmp_path / 'corrupt-before-backup.zip'
    workspace.backup(archive)
    shallow = Workspace.verify_backup(archive)
    assert shallow['snapshot_data'] == 'not_checked' and shallow['unrecorded_snapshot_checksums'] == 1
    with pytest.raises(SnapshotUnavailable, match='Snapshot data cannot be read'):
        Workspace.verify_backup(archive, scratch_root=tmp_path, deep=True)
    assert not list(tmp_path.glob('datakit-verify-backup-*'))
    with TestClient(create_app(root)) as client:
        rejected = client.post('/api/workspace/backups/verify', data={'deep': 'true'},
                               files={'file': ('backup.zip', archive.read_bytes())})
        assert rejected.status_code == 400 and 'Snapshot data cannot be read' in rejected.json()['detail']


def test_deep_backup_verification_reads_nested_and_dotted_fields(tmp_path):
    workspace = Workspace(tmp_path / 'workspace')
    workspace.add('nested.parquet', pl.DataFrame({'a': [{'b': 1}, {'b': 2}], 'a.b': [3, 4], 'items': [[1, 2], []]}))
    archive = tmp_path / 'nested.zip'
    workspace.backup(archive)
    result = Workspace.verify_backup(archive, scratch_root=tmp_path, deep=True)
    assert result['snapshot_data'] == 'readable' and result['snapshots_read'] == 1


def test_new_snapshot_checksum_rejects_preexisting_file_changes(tmp_path):
    from datakit.store import SnapshotUnavailable

    root = tmp_path / 'workspace'
    workspace = Workspace(root)
    dataset = workspace.add('orders.csv', pl.DataFrame({'id': list(range(100))}))
    snapshot = next(root.glob(f"{dataset['id']}-*.parquet"))
    original = snapshot.read_bytes()
    with sqlite3.connect(root / 'catalog.sqlite3') as db:
        recorded = db.execute('SELECT snapshot_sha256 FROM versions WHERE dataset=?', (dataset['id'],)).fetchone()[0]
    assert recorded == sha256(original).hexdigest()
    changed = bytearray(original)
    changed[10] ^= 1
    snapshot.write_bytes(changed)
    archive = tmp_path / 'corrupt.zip'
    with pytest.raises(SnapshotUnavailable, match='checksum differs'):
        workspace.backup(archive)
    assert not archive.exists() and snapshot.read_bytes() == changed
    snapshot.write_bytes(original)
    workspace.backup(archive)
    result = Workspace.verify_backup(archive)
    assert result['recorded_snapshot_checksums'] == 1 and result['unrecorded_snapshot_checksums'] == 0
    altered_archive = tmp_path / 'altered.zip'
    with ZipFile(archive) as source, ZipFile(altered_archive, 'w') as target:
        manifest = json.loads(source.read('manifest.json'))
        manifest['snapshots'][0]['sha256'] = sha256(changed).hexdigest()
        for name in source.namelist():
            content = bytes(changed) if name == snapshot.name else json.dumps(manifest).encode() if name == 'manifest.json' else source.read(name)
            target.writestr(name, content)
    with pytest.raises(ValueError, match='checksum differs from its recorded version'):
        Workspace.verify_backup(altered_archive)


def test_snapshot_reads_verify_and_invalidate_cached_checksums(tmp_path, monkeypatch):
    from datakit.store import SnapshotUnavailable

    root = tmp_path / 'workspace'
    created = Workspace(root).add('orders.csv', pl.DataFrame({'id': [1, 2], 'value': ['a', 'b']}))
    snapshot = next(root.glob(f"{created['id']}-*.parquet"))
    original = snapshot.read_bytes()
    workspace = Workspace(root)
    opens = []
    original_open = Path.open

    def observe_open(path, *args, **kwargs):
        if path == snapshot and args and args[0] == 'rb':
            opens.append(path)
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, 'open', observe_open)
    assert workspace.frame(created['id']).height == 2
    assert workspace.frame(created['id']).height == 2 and len(opens) == 1
    changed = bytearray(original)
    changed[10] ^= 1
    snapshot.write_bytes(changed)
    with pytest.raises(SnapshotUnavailable, match='checksum differs'):
        workspace.frame(created['id'])
    with pytest.raises(SnapshotUnavailable, match='checksum differs'):
        with workspace.open_analysis_input(created['id']):
            pass
    assert len(opens) == 3
    with TestClient(create_app(root)) as client:
        rows = client.post(f"/api/datasets/{created['id']}/rows", json={'revision': created['revision']})
        assert rows.status_code == 400 and 'checksum differs' in rows.json()['detail']
        query = client.post('/api/sql', json={'sql': f"SELECT * FROM {created['alias']}"})
        assert query.status_code == 400 and 'checksum differs' in query.json()['detail']
    snapshot.write_bytes(original)
    assert workspace.frame(created['id']).height == 2


def test_workspace_backup_restore_verifies_and_retains_pre_restore_copy(tmp_path):
    root = tmp_path / "workspace"
    with TestClient(create_app(root)) as client:
        upload = payload(client.post("/api/uploads", files={"file": ("orders.csv", b"id,value\n1,original\n2,steady\n")}))
        dataset = payload(client.post(f"/api/uploads/{upload['token']}/commit", json={}))
        backup = client.get("/api/workspace/backup")
        assert backup.is_success and backup.content[:2] == b"PK"
        step = {"op": "edit", "column": "value", "row": 0, "value": "later"}
        preview = payload(client.post(f"/api/datasets/{dataset['id']}/clean", json={
            "revision": dataset["revision"], "step": step,
        }))
        payload(client.post(f"/api/datasets/{dataset['id']}/clean", json={
            "revision": dataset["revision"], "preview": False,
            "step": step, "input_versions": preview["input_versions"], "preview_token": preview["preview_token"],
        }))
        restored = payload(client.post("/api/workspace/restore", files={
            "file": ("workspace.zip", backup.content, "application/zip"),
        }))
        assert len(restored["datasets"]) == 1
        assert restored["safety_backup"].endswith(".zip")
        assert (root.parent / restored["safety_backup"]).is_file()
        rows = payload(client.post(f"/api/datasets/{dataset['id']}/rows", json={}))
        assert rows["rows"][0]["value"] == "original"
        assert payload(client.get("/api/datasets"))[0]["revision"] > dataset["revision"]
        stale = client.post(f"/api/datasets/{dataset['id']}/clean", json={
            "revision": dataset["revision"], "step": step,
        })
        assert stale.status_code == 409


@pytest.mark.parametrize('stage', ['write', 'sync'])
def test_workspace_disk_full_rolls_back_save_and_recovers_partial_snapshot(tmp_path, monkeypatch, stage):
    import errno
    from pathlib import Path
    from datakit import store

    root = tmp_path / 'workspace'
    workspace = Workspace(root)
    dataset = workspace.add('sample.csv', pl.DataFrame({'value': [1]}))
    identifier = dataset['id']
    workspace.commit(identifier, 0, pl.DataFrame({'value': [2]}), {'op': 'edit'})
    current = workspace.move(identifier, 1, -1)
    present = {path.name: sha256(path.read_bytes()).digest() for path in root.glob('*.parquet')}
    path = f'/api/datasets/{identifier}'
    step = {'op': 'edit', 'column': 'value', 'row': 0, 'value': 7}

    def disk_full(*args):
        raise OSError(errno.ENOSPC, 'simulated full snapshot volume')

    unlink = Path.unlink
    open_file = Path.open

    def defer_cleanup(path, *args, **kwargs):
        if path.name.endswith('.parquet.partial'):
            raise PermissionError(errno.EACCES, 'simulated failure to clean up')
        return unlink(path, *args, **kwargs)

    class FailedWriter:
        def __init__(self, file):
            self.file = file

        def __enter__(self):
            self.file.__enter__()
            return self

        def __exit__(self, *args):
            return self.file.__exit__(*args)

        def write(self, data):
            self.file.write(data[:1])
            disk_full()

        def __getattr__(self, name):
            return getattr(self.file, name)

    def fail_partial_write(path, mode='r', *args, **kwargs):
        file = open_file(path, mode, *args, **kwargs)
        return FailedWriter(file) if mode == 'xb' and path.name.endswith('.parquet.partial') else file

    with TestClient(create_app(root)) as client:
        preview = payload(client.post(path + '/clean', json={'revision': current['revision'], 'step': step}))
        apply = {'revision': current['revision'], 'step': step, 'preview': False,
                 'preview_token': preview['preview_token'], 'input_versions': preview['input_versions']}
        with monkeypatch.context() as patch:
            if stage == 'sync':
                patch.setattr(store.os, 'fsync', disk_full)
            else:
                patch.setattr(Path, 'open', fail_partial_write)
            patch.setattr(Path, 'unlink', defer_cleanup)
            failed = client.post(path + '/clean', json=apply)
        assert failed.status_code == 400 and failed.json()['error']['code'] == 'disk_full'
        assert payload(client.post(path + '/rows', json={}))['rows'] == [{'value': 1}]
        assert payload(client.get('/api/datasets'))[0] == current
        assert {path.name: sha256(path.read_bytes()).digest() for path in root.glob('*.parquet')} == present
        partial, = root.glob('.*.parquet.partial')

    with TestClient(create_app(root)) as restarted:
        assert payload(restarted.get('/api/workspace/recovery'))['partials_removed'] == 1
        assert not partial.exists()
        after = payload(restarted.post(path + '/history/redo', json={'revision': current['revision']}))
        assert workspace.frame(identifier, after['revision']).item() == 2


def test_workspace_catalog_full_rolls_back_published_snapshot(tmp_path, monkeypatch):
    from datakit import store

    root = tmp_path / 'workspace'
    workspace = Workspace(root)
    dataset = workspace.add('sample.csv', pl.DataFrame({'value': [1]}))
    with workspace.db() as db:
        db.executescript('''
            CREATE TABLE test_fill_catalog (payload BLOB);
            CREATE TRIGGER test_full_catalog BEFORE UPDATE OF cursor ON datasets
            BEGIN INSERT INTO test_fill_catalog VALUES (zeroblob(1000000)); END;
        ''')
    connect = sqlite3.connect
    sync_directory = store._sync_directory
    published = set()

    def record_published(directory):
        published.update(set(directory.glob('*.parquet')) - before)
        sync_directory(directory)

    def bounded_catalog(database, *args, **kwargs):
        db = connect(database, *args, **kwargs)
        if database == root / 'catalog.sqlite3':
            pages = db.execute('PRAGMA page_count').fetchone()[0]
            db.execute(f'PRAGMA max_page_count={pages}')
        return db

    path = f"/api/datasets/{dataset['id']}"
    with TestClient(create_app(root)) as client:
        step = {'op': 'edit', 'column': 'value', 'row': 0, 'value': 9}
        preview = payload(client.post(path + '/clean', json={'revision': 0, 'step': step}))
        before = set(root.glob('*.parquet'))
        with monkeypatch.context() as patch:
            patch.setattr(sqlite3, 'connect', bounded_catalog)
            patch.setattr(store, '_sync_directory', record_published)
            failed = client.post(path + '/clean', json={
                'revision': 0, 'step': step, 'preview': False,
                'preview_token': preview['preview_token'], 'input_versions': preview['input_versions'],
            })
        assert failed.status_code == 400 and failed.json()['error']['code'] == 'disk_full'
        assert payload(client.get('/api/datasets'))[0] == dataset
        assert payload(client.post(path + '/rows', json={}))['rows'] == [{'value': 1}]
        assert len(published) == 1
        assert set(root.glob('*.parquet')) == before


def test_workspace_starts_and_reads_when_catalog_directory_is_unwritable(tmp_path):
    import os

    if os.name == 'nt':
        pytest.skip('POSIX directory and file permissions')
    root = tmp_path / 'workspace'
    workspace = Workspace(root)
    dataset = workspace.add('sample.csv', pl.DataFrame({'value': [1]}))
    catalog = root / 'catalog.sqlite3'
    catalog.chmod(0o444)
    root.chmod(0o555)
    try:
        if os.access(root, os.W_OK) or os.access(catalog, os.W_OK):
            pytest.skip('The process can bypass filesystem permissions')
        with TestClient(create_app(root)) as client:
            path = f"/api/datasets/{dataset['id']}"
            step = {'op': 'edit', 'column': 'value', 'row': 0, 'value': 9}
            preview = payload(client.post(path + '/clean', json={'revision': 0, 'step': step}))
            failed = client.post(path + '/clean', json={
                'revision': 0, 'step': step, 'preview': False,
                'preview_token': preview['preview_token'], 'input_versions': preview['input_versions'],
            })
            assert failed.status_code == 400 and failed.json()['error']['code'] == 'storage_permission_denied'
            assert payload(client.get('/api/workspace/recovery'))['error']
            assert payload(client.post(path + '/rows', json={}))['rows'] == [{'value': 1}]
    finally:
        root.chmod(0o755)
        catalog.chmod(0o644)


def test_workspace_failed_restore_keeps_staged_imports_and_existing_previews(tmp_path, monkeypatch):
    import errno
    import os

    root = tmp_path / 'workspace'
    workspace = Workspace(root)
    dataset = workspace.add('sample.csv', pl.DataFrame({'value': [1]}))
    archive = tmp_path / 'backup.zip'
    workspace.backup(archive)
    path = f"/api/datasets/{dataset['id']}"
    replace = os.replace

    def failed_install(source, destination):
        if destination == root and source.name.startswith(f'.{root.name}.incoming-'):
            raise OSError(errno.ENOSPC, 'simulated restore install failure')
        return replace(source, destination)

    with TestClient(create_app(root)) as client:
        staged = payload(client.post('/api/uploads', files={'file': ('pending.csv', b'value\n42\n')}))
        token = staged['token']
        step = {'op': 'edit', 'column': 'value', 'row': 0, 'value': 9}
        preview = payload(client.post(path + '/clean', json={'revision': 0, 'step': step}))
        with monkeypatch.context() as patch:
            patch.setattr(os, 'replace', failed_install)
            failed = client.post('/api/workspace/restore', files={'file': ('backup.zip', archive.read_bytes())})
        assert failed.status_code == 400 and failed.json()['error']['code'] == 'disk_full'
        assert payload(client.post('/api/uploads/status', json={'tokens': [token]}))[token]['staged']
        assert payload(client.post(f'/api/uploads/{token}/preview', json={}))['rows'] == [{'value': 42}]
        applied = payload(client.post(path + '/clean', json={
            'revision': 0, 'step': step, 'preview': False,
            'preview_token': preview['preview_token'], 'input_versions': preview['input_versions'],
        }))
        assert applied['dataset']['revision'] == 1
        assert list(tmp_path.glob('workspace-before-restore-*.zip'))


def test_field_review_reads_only_the_aligned_previous_snapshot(tmp_path):
    workspace = Workspace(tmp_path)
    initial = pl.DataFrame({
        'id': ['00125', '00126'],
        'amount': pl.Series([None, Decimal('99999999999999999999.99')], dtype=pl.Decimal(24, 2)),
        'description': ['', None],
    })
    dataset = workspace.add('orders.parquet', initial)
    identifier = dataset['id']
    with TestClient(create_app(tmp_path)) as client:
        url = f'/api/datasets/{identifier}/previous-cell'
        cell = {'revision': 0, 'row': 0, 'field': 'amount'}
        assert payload(client.get(url, params=cell)) == {'state': 'initial'}
        correction = {'op': 'edit', 'row': 0, 'column': 'amount', 'value': '0.25'}
        corrected, _ = transform(initial, correction)
        workspace.commit(identifier, 0, corrected, {'op': 'pipeline', 'steps': [correction]})
        assert client.get(url, params=cell).status_code == 409
        cell['revision'] = 1
        assert payload(client.get(url, params=cell)) == {'state': 'available', 'value': None, 'clipping': None}
        assert payload(client.get(url, params=cell | {'row': 1}))['value'] == '99999999999999999999.99'
        assert payload(client.get(url, params=cell | {'field': 'description'}))['value'] == ''
        assert client.get(url, params=cell | {'row': 2}).status_code == 400
        with workspace.db() as db:
            path = db.execute('SELECT path FROM versions WHERE dataset=? AND position=0', (identifier,)).fetchone()['path']
        (tmp_path / path).unlink()
        assert payload(client.get(url, params=cell)) == {'state': 'unavailable'}
        # Equal row counts cannot prove that a join preserved record identity.
        workspace.commit(identifier, 1, corrected.reverse(), {'op': 'join'})
        assert payload(client.get(url, params=cell | {'revision': 2})) == {'state': 'unaligned'}
        restored = workspace.move(identifier, 2, -1)
        assert payload(client.get(url, params=cell | {'revision': restored['revision']})) == {'state': 'unavailable'}


def test_workspace_history_opens_readable_snapshots_and_skips_damaged_versions(tmp_path):
    root = tmp_path / 'workspace'
    workspace = Workspace(root)
    dataset = workspace.add('sample.csv', pl.DataFrame({'value': [0]}))
    identifier = dataset['id']
    for value in range(1, 5):
        dataset = workspace.commit(identifier, dataset['revision'], pl.DataFrame({'value': [value]}), {'op': 'edit'})
    with workspace.db() as db:
        paths = {row['position']: root / row['path'] for row in db.execute(
            'SELECT position,path FROM versions WHERE dataset=?', (identifier,),
        )}
    paths[1].unlink()
    paths[2].write_bytes(b'PAR1 damaged footer and payload')
    paths[4].unlink()
    uri = f'/api/datasets/{identifier}'

    with TestClient(create_app(root)) as client:
        failed = client.post(uri + '/rows', json={})
        assert failed.status_code == 400 and failed.json()['error']['code'] == 'snapshot_unavailable'
        steps = payload(client.get(uri + '/history'))['steps']
        assert [step['snapshot_state'] for step in steps] == ['available', 'unavailable', 'unavailable', 'available', 'unavailable']

        prior = payload(client.post(uri + '/history/undo', json={'revision': dataset['revision']}))
        assert workspace.frame(identifier, prior['revision']).item() == 3
        restored = payload(client.post(uri + '/history/undo', json={'revision': prior['revision']}))
        assert restored['skipped_unavailable'] == 2
        assert workspace.frame(identifier, restored['revision']).item() == 0
        redone = payload(client.post(uri + '/history/redo', json={'revision': restored['revision']}))
        assert redone['skipped_unavailable'] == 2
        assert workspace.frame(identifier, redone['revision']).item() == 3

        failed = client.post(uri + '/history/redo', json={'revision': redone['revision']})
        assert failed.status_code == 400 and failed.json()['error']['code'] == 'snapshot_unavailable'
        assert payload(client.get(uri + '/history'))['position'] == 3
        assert workspace.get(identifier)['revision'] == redone['revision']


def test_workspace_restore_preserves_previous_directory_when_safety_archive_is_impossible(tmp_path):
    root = tmp_path / 'workspace'
    workspace = Workspace(root)
    dataset = workspace.add('sample.csv', pl.DataFrame({'label': ['backup']}))
    identifier = dataset['id']
    backup = tmp_path / 'known-good.zip'
    workspace.backup(backup)
    workspace.commit(identifier, 0, pl.DataFrame({'label': ['keep previous data']}), {'op': 'edit'})
    with workspace.db() as db:
        paths = {row['position']: root / row['path'] for row in db.execute(
            'SELECT position,path FROM versions WHERE dataset=?', (identifier,),
        )}
    paths[0].unlink()
    original = sha256(paths[1].read_bytes()).digest()

    with TestClient(create_app(root)) as client:
        staged = payload(client.post('/api/uploads', files={'file': ('pending.csv', b'label\nstaged\n')}))
        failed = client.get('/api/workspace/backup')
        assert failed.status_code == 400 and failed.json()['error']['code'] == 'snapshot_unavailable'
        result = payload(client.post('/api/workspace/restore', files={'file': ('known-good.zip', backup.read_bytes())}))
        assert result['safety_backup_kind'] == 'workspace_directory'
        restored = Workspace(root)
        assert restored.frame(identifier).item() == 'backup'
        assert restored.get(identifier)['revision'] > 1
        previous = tmp_path / result['safety_backup']
        assert Workspace(previous).frame(identifier).item() == 'keep previous data'
        assert sha256((previous / paths[1].name).read_bytes()).digest() == original
        assert (previous / '.pending-imports' / staged['token'] / 'source' / 'pending.csv').read_bytes() == b'label\nstaged\n'


def test_workspace_history_cleanup_preserves_redo_and_resumes_unfinished_file_removal(tmp_path, monkeypatch):
    from pathlib import Path

    root = tmp_path / "workspace"
    workspace = Workspace(root)
    provenance = {"name": "source.csv", "format": "csv", "sha256": "f" * 64}
    source = workspace.add("source.csv", pl.DataFrame({"value": [0]}), provenance=provenance)
    source_id = source["id"]
    other = workspace.add("other.csv", pl.DataFrame({"value": [0]}))
    workspace.commit(other["id"], 0, pl.DataFrame({"value": [1]}), {"op": "edit"})
    for value in range(1, 5):
        source = workspace.commit(source_id, source["revision"], pl.DataFrame({"value": [value]}), {"op": "edit", "value": value})
    current = workspace.move(source_id, source["revision"], -1)
    with workspace.db() as db:
        paths = {row["position"]: root / row["path"] for row in db.execute(
            "SELECT position,path FROM versions WHERE dataset=?", (source_id,),
        )}
    path = "/api/workspace/history/cleanup"
    dataset_path = f"/api/datasets/{source_id}"
    options = {"dataset_id": source_id, "keep_undo": 1}
    with TestClient(create_app(root)) as client:
        first = payload(client.post(path + "/preview", json=options))
        assert first["snapshot_count"] == 2 and first["bytes"] == paths[0].stat().st_size + paths[1].stat().st_size
        moved = payload(client.post(dataset_path + "/history/undo", json={"revision": current["revision"]}))
        stale = client.post(path, json=options | {"preview_token": first["preview_token"]})
        assert stale.status_code == 409 and all(snapshot.exists() for snapshot in paths.values())
        current = payload(client.post(dataset_path + "/history/redo", json={"revision": moved["revision"]}))
        fresh = payload(client.post(path + "/preview", json=options))

        unlink = Path.unlink

        def one_file_busy(name, *args, **kwargs):
            if name == paths[0]:
                raise PermissionError("Simulated file lock.")
            return unlink(name, *args, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(Path, "unlink", one_file_busy)
            result = payload(client.post(path, json=options | {"preview_token": fresh["preview_token"]}))
        assert result["snapshot_count"] == 2 and result["removed_files"] == result["pending_files"] == 1
        updated, = result["updated_datasets"]
        assert updated["revision"] == current["revision"] and updated["can_undo"] and updated["can_redo"]
        assert paths[0].exists() and not paths[1].exists()
        assert all(paths[index].exists() for index in (2, 3, 4))
        history = payload(client.get(dataset_path + "/history"))
        assert [item["snapshot_available"] for item in history["steps"]] == [False, False, True, True, True]
        assert history["steps"][0]["source"] == provenance
        assert payload(client.get("/api/workspace/storage"))["pending_history_files"] == 1
        assert workspace.get(other["id"])["can_undo"]

        cursor = payload(client.post(dataset_path + "/history/undo", json={"revision": updated["revision"]}))
        assert not cursor["can_undo"] and cursor["can_redo"] and workspace.frame(source_id).item() == 2
        redone = payload(client.post(dataset_path + "/history/redo", json={"revision": cursor["revision"]}))
        payload(client.post(dataset_path + "/history/redo", json={"revision": redone["revision"]}))
        assert workspace.frame(source_id).item() == 4
        backup = client.get("/api/workspace/backup")
        archive = tmp_path / "after-cleanup.zip"
        archive.write_bytes(backup.content)
        restored = tmp_path / "restored"
        Workspace.restore(archive, restored)
        assert Workspace(restored).history(source_id)["steps"][0]["source"] == provenance
        assert Workspace(restored).frame(source_id).item() == 4

    with TestClient(create_app(root)) as restarted:
        assert payload(restarted.get("/api/workspace/storage"))["pending_history_files"] == 0
        assert not paths[0].exists()
        assert workspace.frame(source_id).item() == 4


def test_history_cleanup_warns_about_recovery_dependencies_and_invalidates_stale_plan(tmp_path):
    root = tmp_path / 'workspace'
    workspace = Workspace(root)
    first = workspace.add('first.csv', pl.DataFrame({'id': [1], 'value': [1]}))
    second = workspace.add('second.csv', pl.DataFrame({'id': [1], 'value': [2]}))
    conversion_id, comparison_id, pipeline_id = ('a' * 32, 'b' * 32, 'c' * 32)
    with TestClient(create_app(root)) as client:
        options = {'ids': [first['id']], 'format': 'csv'}
        preview = payload(client.post('/api/convert/preview', json=options))
        payload(client.post('/api/convert', json=options | {'input_versions': preview['input_versions'],
            'preview_token': preview['preview_token'], 'delivery': 'download', 'operation_id': conversion_id}))
        payload(client.post('/api/compare/export', json={'old_id': first['id'], 'new_id': second['id'],
            'keys': ['id'], 'operation_id': comparison_id, 'delivery': 'download'}))
        updated = workspace.commit(first['id'], 0, pl.DataFrame({'id': [1], 'value': [3]}), {'op': 'edit'})
        output = workspace.commit(first['id'], updated['revision'], pl.DataFrame({'id': [1], 'value': [4]}),
                                  {'op': 'pipeline', 'task_id': pipeline_id, 'result_revision': 2})
        workspace.save_pipeline_task({'id': pipeline_id, 'kind': 'pipeline', 'dataset': first['id'], 'revision': 1,
            'state': 'succeeded', 'progress': 100, 'phase': 'complete', 'created_at': 1,
            'input_versions': [], 'result': {'delivery_context': {}, 'dataset': output}})
        workspace.commit(first['id'], output['revision'], pl.DataFrame({'id': [1], 'value': [5]}), {'op': 'edit'})
        path = '/api/workspace/history/cleanup'
        selection = {'dataset_id': first['id'], 'keep_undo': 0}
        plan = payload(client.post(path + '/preview', json=selection))
        assert plan['affected_task_count'] == 3
        assert {(item['id'], item['kind']) for item in plan['affected_tasks']} == {
            (conversion_id, 'conversion'), (comparison_id, 'comparison_export'), (pipeline_id, 'pipeline')}
        extra = workspace.pipeline_task(conversion_id)
        extra['id'] = 'd' * 32
        workspace.save_pipeline_task(extra)
        stale = client.post(path, json=selection | {'preview_token': plan['preview_token']})
        assert stale.status_code == 409
        updated_plan = payload(client.post(path + '/preview', json=selection))
        assert updated_plan['affected_task_count'] == 4


def test_workspace_restore_rejects_corrupt_archive_without_touching_target(tmp_path):
    root = tmp_path / "workspace"
    workspace = Workspace(root)
    workspace.add("sample.csv", pl.DataFrame({"id": [1, 2]}))
    archive = tmp_path / "backup.zip"
    workspace.backup(archive)
    damaged = tmp_path / "damaged.zip"
    data = bytearray(archive.read_bytes())
    data[-30] ^= 0x01
    damaged.write_bytes(data)
    target = tmp_path / "restored"
    try:
        Workspace.restore(damaged, target)
    except ValueError:
        pass
    else:
        raise AssertionError("A corrupt backup should fail verification")
    assert not target.exists()


def test_compare_saved_snapshot_with_current_dataset(tmp_path):
    root = tmp_path / 'workspace'
    workspace = Workspace(root)
    initial = workspace.add('orders', pl.DataFrame({'order_id': ['001', '002'], 'status': ['pending', 'paid']}))
    updated = workspace.commit(initial['id'], initial['revision'],
        pl.DataFrame({'order_id': ['001', '003'], 'status': ['paid', 'pending']}), {'op': 'edit'})
    options = {'old_id': initial['id'], 'new_id': initial['id'], 'old_revision': updated['revision'],
               'new_revision': updated['revision'], 'old_position': 0, 'keys': ['order_id']}
    with TestClient(create_app(root)) as client:
        history = payload(client.get(f"/api/datasets/{initial['id']}/history"))
        assert history['revision'] == updated['revision'] and history['position'] == 1
        assert 'columns' not in history['steps'][0]
        schema = payload(client.get(f"/api/datasets/{initial['id']}/history/0/schema", params={'revision': updated['revision']}))
        assert [field['name'] for field in schema['columns']] == ['order_id', 'status']
        result = payload(client.post('/api/compare', json=options))
        assert (result['added'], result['removed'], result['modified']) == (1, 1, 1)
        assert result['input_versions']['old']['snapshot_position'] == 0
        assert result['input_versions']['new']['snapshot_position'] == 1
        exported = client.post('/api/compare/export', json=options)
        assert exported.is_success and {json.loads(line)['type'] for line in exported.text.splitlines()} == {'added', 'removed', 'modified'}
        assert client.post('/api/compare', json=options | {'old_position': 999}).status_code == 400
        assert client.post('/api/compare', json=options | {'new_revision': 0}).status_code == 400
        payload(client.post(f"/api/datasets/{initial['id']}/history/undo", json={'revision': updated['revision']}))
        assert client.get(f"/api/datasets/{initial['id']}/history/0/schema", params={'revision': updated['revision']}).status_code == 409
        for path in ('/api/compare', '/api/compare/export'):
            assert client.post(path, json=options).status_code == 409


def test_compare_two_historical_snapshots_without_changing_current(tmp_path):
    root = tmp_path / 'workspace'
    workspace = Workspace(root)
    initial = workspace.add('orders', pl.DataFrame({'order_id': ['001'], 'status': ['pending']}))
    middle = workspace.commit(initial['id'], initial['revision'],
        pl.DataFrame({'order_id': ['001'], 'status': ['paid']}), {'op': 'edit'})
    current = workspace.commit(initial['id'], middle['revision'],
        pl.DataFrame({'order_id': ['001'], 'status': ['shipped']}), {'op': 'edit'})
    options = {'old_id': initial['id'], 'new_id': initial['id'], 'old_revision': current['revision'],
               'new_revision': current['revision'], 'old_position': 0, 'new_position': 1, 'keys': ['order_id']}
    with TestClient(create_app(root)) as client:
        result = payload(client.post('/api/compare', json=options))
        assert result['modified'] == 1
        assert result['changes'][0]['fields'][0]['old'] == 'pending'
        assert result['changes'][0]['fields'][0]['new'] == 'paid'
        assert result['input_versions']['old']['snapshot_position'] == 0
        assert result['input_versions']['new']['snapshot_position'] == 1
        exported = client.post('/api/compare/export', json=options)
        assert exported.is_success and json.loads(exported.text)['fields'][0]['new'] == 'paid'
        assert next(item for item in payload(client.get("/api/datasets")) if item["id"] == initial["id"])["revision"] == current["revision"]
        assert client.post('/api/compare', json=options | {'new_position': 999}).status_code == 400
        assert client.post('/api/compare', json=options | {'new_position': True}).status_code == 400
        assert client.post('/api/compare', json=options | {'new_position': None}).status_code == 400
        assert client.post('/api/compare', json={key: value for key, value in options.items() if key != 'old_position'}).status_code == 400
        payload(client.post(f"/api/datasets/{initial['id']}/history/undo", json={'revision': current['revision']}))
        assert client.post('/api/compare/export', json=options).status_code == 409


def test_comparison_recovery_never_substitutes_replaced_history_position(tmp_path):
    root = tmp_path / 'workspace'
    workspace = Workspace(root)
    initial = workspace.add('orders', pl.DataFrame({'id': ['001'], 'status': ['pending']}))
    updated = workspace.commit(initial['id'], 0, pl.DataFrame({'id': ['001'], 'status': ['paid']}), {'op': 'edit'})
    options = {'old_id': initial['id'], 'new_id': initial['id'], 'old_revision': updated['revision'],
               'new_revision': updated['revision'], 'old_position': 0, 'keys': ['id'],
               'operation_id': 'e' * 32, 'delivery': 'download'}
    with TestClient(create_app(root)) as client:
        prepared = payload(client.post('/api/compare/export', json=options))
        original = client.get('/api/report-downloads/' + prepared['download_token']).content
        undone = payload(client.post(f"/api/datasets/{initial['id']}/history/undo", json={'revision': updated['revision']}))
        workspace.commit(initial['id'], undone['revision'], pl.DataFrame({'id': ['001'], 'status': ['refunded']}), {'op': 'edit'})
        assert json.loads(original)['fields'][0]['new'] == 'paid'
        response = client.post('/api/jobs/' + options['operation_id'] + '/comparison-download')
        assert response.status_code == 400 and 'no longer retained' in response.json()['detail']


def test_inspect_comparison_key_issue_in_historical_snapshot(tmp_path):
    root = tmp_path / 'workspace'
    workspace = Workspace(root)
    fields = {'order_id': ['001', '001'], 'note': ['x' * 3000, 'second']}
    fields.update({f'extra_{index}': [index, index + 1] for index in range(30)})
    original = workspace.add('orders', pl.DataFrame(fields))
    updated_fields = dict(fields, order_id=['001', '002'])
    current = workspace.commit(original['id'], 0, pl.DataFrame(updated_fields), {'op': 'edit'})
    options = {'old_id': original['id'], 'new_id': original['id'], 'old_revision': current['revision'],
               'new_revision': current['revision'], 'old_position': 0, 'keys': ['order_id']}
    with TestClient(create_app(root)) as client:
        issue = client.post('/api/compare', json=options)
        assert issue.status_code == 400
        assert issue.json()['comparison_key'] == {'kind': 'duplicate_key', 'column': 'order_id', 'side': 'old', 'row': 1, 'first_row': 0}
        endpoint = f"/api/datasets/{original['id']}/history/0/row"
        first = payload(client.get(endpoint, params={'revision': current['revision'], 'row': 0}))
        assert first['fields'][0]['value'] == '001'
        assert first['fields'][1]['clipping'] == 'shortened'
        assert len(first['fields']) == 24 and first['next_field_offset'] == 24 and first['field_total'] == 32
        second = payload(client.get(endpoint, params={'revision': current['revision'], 'row': 1, 'field_offset': 24}))
        assert len(second['fields']) == 8 and second['next_field_offset'] is None
        assert client.get(endpoint, params={'revision': current['revision'], 'row': 2}).status_code == 400
        assert payload(client.get('/api/datasets'))[-1]['revision'] == current['revision']
        payload(client.post(f"/api/datasets/{original['id']}/history/undo", json={'revision': current['revision']}))
        assert client.get(endpoint, params={'revision': current['revision'], 'row': 0}).status_code == 409


def test_comparison_source_rows_refer_to_unfiltered_inputs():
    old = pl.DataFrame({'id': ['skip', 'B', 'C'], 'scope': ['no', 'yes', 'yes'], 'value': [0, 1, 2]})
    new = pl.DataFrame({'id': ['skip', 'B', 'D'], 'scope': ['no', 'yes', 'yes'], 'value': [0, 3, 4]})
    filters = [{'column': 'scope', 'op': 'eq', 'value': 'yes'}]
    result = compare_frames(old, new, ['id'], filters=filters)
    by_key = {item['key']['id']: (item['old_row'], item['new_row']) for item in result['changes']}
    assert by_key == {'B': (1, 1), 'C': (2, None), 'D': (None, 2)}
    assert list(iter_diff_changes(old, new, ['id'], filters=filters)) == result['changes']
    unfiltered = compare_frames(old, new, ['id'])
    assert {item['key']['id']: (item['old_row'], item['new_row']) for item in unfiltered['changes']} == by_key


def test_quality_original_file_hash_verification_is_read_only(tmp_path, monkeypatch):
    root = tmp_path / 'workspace'
    source = b'order_id,status\n001,paid\n'
    expected = sha256(source).hexdigest()
    with TestClient(create_app(root)) as client:
        before = payload(client.get('/api/datasets'))
        matched = payload(client.post('/api/quality/verify-source', params={'expected_sha256': expected.upper()},
                                      files={'file': ('orders.csv', source)}))
        assert matched == {'matched': True, 'sha256': expected, 'bytes': len(source)}
        different = payload(client.post('/api/quality/verify-source', params={'expected_sha256': 'f' * 64},
                                        files={'file': ('orders.csv', source)}))
        assert different['matched'] is False and different['sha256'] == expected
        assert client.post('/api/quality/verify-source', params={'expected_sha256': 'not-a-hash'},
                           files={'file': ('orders.csv', source)}).status_code == 400
        monkeypatch.setattr(api_module, 'MAX_UPLOAD', 4)
        assert client.post('/api/quality/verify-source', params={'expected_sha256': expected},
                           files={'file': ('orders.csv', source)}).status_code == 400
        assert payload(client.get('/api/datasets')) == before


def test_quality_issue_source_locations_require_matching_original_and_snapshot(tmp_path):
    from pathlib import Path
    fixtures = Path(__file__).resolve().parents[1] / 'examples'
    source = fixtures / 'import_edge_cases.csv'
    template = json.loads((fixtures / 'import_edge_cases.pipeline.json').read_text())
    with TestClient(create_app(tmp_path / 'workspace')) as client:
        staged = payload(client.post('/api/uploads', files={'file': (source.name, source.read_bytes())}))
        dataset = payload(client.post(f"/api/uploads/{staged['token']}/commit", json=template['input_options'] | {'accept_invalid': True}))
        route = f"/api/datasets/{dataset['id']}"
        settings = {'revision': dataset['revision'], 'rules': template['rules']}
        report = payload(client.post(route + '/quality', json=settings))
        issue = next(item for item in report['issues'] if item['type'] == 'required' and item['column'] == 'event_date')
        request = settings | {'issue_id': issue['id'], 'scan_issue': issue, 'offset': 0, 'limit': 100}
        endpoint = route + '/quality/issues/source'
        locations = payload(client.post(endpoint, data={'options_json': json.dumps(request)}, files={'file': (source.name, source.read_bytes())}))
        assert locations['locations'] == [{'row_number': 3, 'line_start': 4, 'line_end': 4}]
        assert locations['source_sha256'] == sha256(source.read_bytes()).hexdigest()
        changed = source.read_bytes().replace(b'not-a-date', b'2026-11-03')
        assert client.post(endpoint, data={'options_json': json.dumps(request)}, files={'file': (source.name, changed)}).status_code == 400
        assert client.post(endpoint, data={'options_json': json.dumps(request | {'scan_issue': issue | {'count': 99}})}, files={'file': (source.name, source.read_bytes())}).status_code == 409
        edit = {'op': 'edit', 'row': 0, 'column': 'description', 'value': 'changed'}
        preview = payload(client.post(route + '/clean', json={'revision': dataset['revision'], 'step': edit}))
        payload(client.post(route + '/clean', json={'revision': dataset['revision'], 'step': edit, 'preview': False,
                                                  'input_versions': preview['input_versions'], 'preview_token': preview['preview_token']}))
        assert client.post(endpoint, data={'options_json': json.dumps(request)}, files={'file': (source.name, source.read_bytes())}).status_code == 409


def test_quality_issue_source_locations_for_excel_sheet(tmp_path):
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = 'Orders'
    sheet.append(['order_id', 'status'])
    sheet.append(['001', ' pending '])
    sheet.append(['002', 'paid'])
    buffer = BytesIO()
    workbook.save(buffer)
    content = buffer.getvalue()
    with TestClient(create_app(tmp_path / 'workspace')) as client:
        staged = payload(client.post('/api/uploads', files={'file': ('orders.xlsx', content)}))
        dataset = payload(client.post(f"/api/uploads/{staged['token']}/commit", json={'selection': 'Orders'}))
        route = f"/api/datasets/{dataset['id']}"
        settings = {'revision': dataset['revision'], 'rules': []}
        report = payload(client.post(route + '/quality', json=settings))
        issue = next(item for item in report['issues'] if item['type'] == 'whitespace' and item['column'] == 'status')
        options = settings | {'issue_id': issue['id'], 'scan_issue': issue}
        result = payload(client.post(route + '/quality/issues/source', data={'options_json': json.dumps(options)},
                                     files={'file': ('orders.xlsx', content)}))
        assert result['locations'] == [{'row_number': 1, 'worksheet': 'Orders', 'worksheet_row': 2}]


def test_cli_verifies_a_workbench_quality_evidence_page(tmp_path):
    source = tmp_path / 'orders.csv'
    source.write_text('order_id,status\n' + ''.join(f'{index},  pending  \n' for index in range(120)))
    with TestClient(create_app(tmp_path / 'workspace')) as client:
        staged = payload(client.post('/api/uploads', files={'file': (source.name, source.read_bytes())}))
        dataset = payload(client.post(f"/api/uploads/{staged['token']}/commit", json={}))
        route = f"/api/datasets/{dataset['id']}"
        settings = {'revision': dataset['revision'], 'rules': []}
        scanned = payload(client.post(route + '/quality', json=settings))
        issue = next(item for item in scanned['issues'] if item['type'] == 'whitespace' and item['column'] == 'status')
        options = settings | {'issue_id': issue['id'], 'scan_issue': issue, 'offset': 100, 'limit': 100}
        page = payload(client.post(route + '/quality/issues', json=options))
        source_page = payload(client.post(route + '/quality/issues/source', data={'options_json': json.dumps(options)},
                                          files={'file': (source.name, source.read_bytes())}))
    portable_issue = {key: value for key, value in issue.items() if key != 'evidence_token'}
    portable_issues = [{key: value for key, value in item.items() if key != 'evidence_token'} for item in scanned['issues']]
    report = {key: scanned[key] for key in ('status', 'score', 'dimensions', 'checks')}
    report['issues'] = portable_issues
    evidence = {'scope': 'current_page', 'offset': page['offset'], 'total': page['total'], 'columns': page['columns'],
                'rows': page['rows'], 'source_sha256': source_page['source_sha256'],
                'source_locations': source_page['locations'], 'unlocated_row_numbers': []}
    document = {'schema_version': 1, 'source': scanned['source'], 'rules': [], 'weights': {},
                'report': report, 'issue': portable_issue, 'evidence': evidence}
    page_file = tmp_path / 'evidence.json'
    page_file.write_text(json.dumps(document))
    runner = CliRunner()
    run = lambda: runner.invoke(app, ['validate', str(source), '--rules', str(page_file), '--verify-evidence'])
    verified = run()
    assert verified.exit_code == 0, verified.output
    output = json.loads(verified.stdout)
    assert output['reproduction']['evidence_matched'] is True
    assert output['evidence']['offset'] == 100 and output['evidence']['rows'][0][0] == 101
    assert output['evidence']['source_locations'][0]['line_start'] == 102
    document['evidence']['rows'][0][1] = 999
    page_file.write_text(json.dumps(document))
    rejected = run()
    assert rejected.exit_code == 2 and 'evidence differs' in rejected.stderr


def test_comparison_receipt_survives_restart_and_guards_reuse(tmp_path):
    root = tmp_path / 'workspace'
    workspace = Workspace(root)
    old = workspace.add('old.csv', pl.DataFrame({'id': ['001'], 'status': ['pending']}))
    new = workspace.add('new.csv', pl.DataFrame({'id': ['001'], 'status': ['paid']}))
    options = {'old_id': old['id'], 'new_id': new['id'], 'old_revision': 0, 'new_revision': 0,
               'keys': ['id'], 'operation_id': 'a' * 32}
    with TestClient(create_app(root)) as client:
        result = payload(client.post('/api/compare', json=options))
        assert result['modified'] == 1
        tasks = payload(client.get('/api/jobs'))
        task = next(item for item in tasks if item['id'] == options['operation_id'])
        assert task['kind'] == 'comparison' and task['state'] == 'succeeded' and task['has_comparison_receipt']
        assert [item['side'] for item in task['input_versions']] == ['old', 'new']
        assert [item['snapshot_position'] for item in task['input_versions']] == [0, 0]
        details = payload(client.get('/api/jobs/' + options['operation_id']))['result']['comparison_receipt']
        assert details['modified'] == 1 and details['inputs']['keys'] == ['id'] and 'changes' not in details
        assert client.post('/api/compare', json=options).status_code == 409
        assert next(item for item in payload(client.get('/api/datasets')) if item['id'] == old['id'])['revision'] == 0
    with TestClient(create_app(root)) as client:
        assert payload(client.get('/api/jobs/' + options['operation_id']))['result']['comparison_receipt'] == details


def test_interrupted_comparison_receipt_reports_read_only_recovery(tmp_path):
    workspace = Workspace(tmp_path / 'workspace')
    dataset = workspace.add('orders.csv', pl.DataFrame({'id': [1]}))
    workspace.save_pipeline_task({'id': 'b' * 32, 'dataset': dataset['id'], 'revision': 0,
        'state': 'running', 'progress': 1, 'phase': 'comparing', 'created_at': 1,
        'finished_at': None, 'error': None, 'result': None, 'input_versions': [], 'kind': 'comparison'})
    with TestClient(create_app(workspace.root)) as client:
        task = payload(client.get('/api/jobs/' + 'b' * 32))
        assert task['state'] == 'failed' and task['phase'] == 'interrupted'
        assert 'input data was not changed' in task['error']


def test_comparison_receipt_tracks_cancellation(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from time import sleep
    root = tmp_path / 'workspace'
    workspace = Workspace(root)
    old = workspace.add('old.csv', pl.DataFrame({'id': [1]}))
    new = workspace.add('new.csv', pl.DataFrame({'id': [1]}))
    started = Event()
    def paused_diff(*args, check_cancel=None, **kwargs):
        started.set()
        while True:
            check_cancel()
            sleep(0.01)
    monkeypatch.setattr(api_module, 'diff', paused_diff)
    options = {'old_id': old['id'], 'new_id': new['id'], 'old_revision': 0, 'new_revision': 0,
               'keys': ['id'], 'operation_id': 'c' * 32}
    with TestClient(create_app(root)) as client, ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(client.post, '/api/compare', json=options)
        assert started.wait(5)
        assert client.delete('/api/jobs/' + options['operation_id']).is_success
        assert future.result(timeout=10).status_code == 499
        task = payload(client.get('/api/jobs/' + options['operation_id']))
        assert task['state'] == 'cancelled'
        assert next(item for item in payload(client.get('/api/datasets')) if item['id'] == old['id'])['revision'] == 0


def test_failed_comparison_is_recorded_without_row_data(tmp_path):
    root = tmp_path / 'workspace'
    workspace = Workspace(root)
    old = workspace.add('old.csv', pl.DataFrame({'id': ['001', '001'], 'secret': ['a', 'b']}))
    new = workspace.add('new.csv', pl.DataFrame({'id': ['001'], 'secret': ['c']}))
    options = {'old_id': old['id'], 'new_id': new['id'], 'old_revision': 0, 'new_revision': 0,
               'keys': ['id'], 'operation_id': 'd' * 32}
    with TestClient(create_app(root)) as client:
        response = client.post('/api/compare', json=options)
        assert response.status_code == 400 and response.json()['comparison_key']['kind'] == 'duplicate_key'
        task = payload(client.get('/api/jobs/' + options['operation_id']))
        assert task['state'] == 'failed' and task['result'] is None
        assert 'duplicate key' in task['error'] and 'secret' not in json.dumps(task)


def test_comparison_schema_tracks_both_snapshots_of_one_dataset(tmp_path):
    root = tmp_path / 'workspace'
    workspace = Workspace(root)
    first = workspace.add('orders.parquet', pl.DataFrame({'id': ['001'], 'value': [12]}))
    current = workspace.commit(first['id'], 0, pl.DataFrame({'id': ['001'], 'value': ['12']}), {'op': 'cast'})
    options = {'old_id': first['id'], 'new_id': first['id'], 'old_revision': current['revision'],
               'new_revision': current['revision'], 'old_position': 0, 'keys': ['id'],
               'operation_id': 'f' * 32, 'delivery': 'download'}
    with TestClient(create_app(root)) as client:
        payload(client.post('/api/compare/export', json=options))
        schema = payload(client.get('/api/jobs/' + options['operation_id'] + '/comparison-input-schema'))
        assert schema['input_schemas']['old'][1] == {'name': 'value', 'dtype': 'Int64'}
        assert schema['input_schemas']['new'][1] == {'name': 'value', 'dtype': 'String'}


def test_comparison_receipt_distinguishes_same_dataset_snapshots(tmp_path):
    root = tmp_path / 'workspace'
    workspace = Workspace(root)
    first = workspace.add('orders.csv', pl.DataFrame({'id': [1], 'value': ['old']}))
    current = workspace.commit(first['id'], 0, pl.DataFrame({'id': [1], 'value': ['new']}), {'op': 'edit'})
    options = {'old_id': first['id'], 'new_id': first['id'], 'old_revision': current['revision'],
               'new_revision': current['revision'], 'old_position': 0, 'keys': ['id'], 'operation_id': 'e' * 32}
    with TestClient(create_app(root)) as client:
        payload(client.post('/api/compare', json=options))
        task = next(item for item in payload(client.get('/api/jobs')) if item['id'] == options['operation_id'])
        assert [item['snapshot_position'] for item in task['input_versions']] == [0, 1]
        assert [item['side'] for item in task['input_versions']] == ['old', 'new']


def test_comparison_export_receipt_tracks_exact_prepared_file(tmp_path, monkeypatch):
    root = tmp_path / 'workspace'
    workspace = Workspace(root)
    old = workspace.add('old.csv', pl.DataFrame({'id': ['001', '002'], 'value': [1, 2]}))
    new = workspace.add('new.csv', pl.DataFrame({'id': ['001', '003'], 'value': [3, 4]}))
    options = {'old_id': old['id'], 'new_id': new['id'], 'keys': ['id'],
               'operation_id': '9' * 32, 'delivery': 'download'}
    with TestClient(create_app(root)) as client:
        prepared = payload(client.post('/api/compare/export', json=options))
        exported = client.get('/api/report-downloads/' + prepared['download_token'])
        assert exported.is_success and prepared['rows'] == 3
        assert prepared['sha256'] == sha256(exported.content).hexdigest()
        task = next(item for item in payload(client.get('/api/jobs')) if item['id'] == options['operation_id'])
        assert task['kind'] == 'comparison_export' and task['state'] == 'succeeded'
        assert task['comparison_export_file']['sha256'] == prepared['sha256']
        assert task['comparison_export_file']['can_reproduce'] is False
        assert [item['snapshot_position'] for item in task['input_versions']] == [0, 0]
        receipt = payload(client.get('/api/jobs/' + options['operation_id']))['result']['comparison_export_receipt']
        assert len(receipt['input_reviews']) == 2 and 'input_review_sha256' in receipt
        assert receipt['sha256'] == prepared['sha256'] and receipt['bytes'] == len(exported.content)
        assert receipt['inputs']['old_revision'] == receipt['inputs']['new_revision'] == 0
        assert client.post('/api/compare/export', json=options).status_code == 409
    legacy_task = workspace.pipeline_task(options['operation_id'])
    references = legacy_task['result'].pop('comparison_snapshot_keys')
    workspace.save_pipeline_task(legacy_task)
    with TestClient(create_app(root)) as client:
        legacy = payload(client.post('/api/jobs/' + options['operation_id'] + '/comparison-download'))
        assert client.get('/api/report-downloads/' + legacy['download_token']).content == exported.content
    legacy_task['result']['comparison_snapshot_keys'] = references
    workspace.save_pipeline_task(legacy_task)
    workspace.commit(old['id'], 0, pl.DataFrame({'id': ['001'], 'value': [999]}), {'op': 'edit'})
    workspace.commit(new['id'], 0, pl.DataFrame({'id': ['001'], 'value': [888]}), {'op': 'edit'})
    with TestClient(create_app(root)) as client:
        assert payload(client.get('/api/jobs/' + options['operation_id']))['result']['comparison_export_receipt'] == receipt
        assert client.get('/api/report-downloads/' + prepared['download_token']).status_code == 404
        recovery = '/api/jobs/' + options['operation_id'] + '/comparison-download'
        restored = payload(client.post(recovery))
        assert client.get('/api/report-downloads/' + restored['download_token']).content == exported.content
        original = api_module.iter_diff_changes

        def altered(*args, **kwargs):
            for row in original(*args, **kwargs):
                yield row | {'unexpected': True}

        with monkeypatch.context() as patch:
            patch.setattr(api_module, 'iter_diff_changes', altered)
            response = client.post(recovery)
            assert response.status_code == 400 and 'differs from the original receipt' in response.json()['detail']
        workspace.prune_history(0, old['id'], lambda versions: None)
        response = client.post(recovery)
        assert response.status_code == 400 and 'no longer retained' in response.json()['detail']


def test_interrupted_comparison_export_reports_retry(tmp_path):
    workspace = Workspace(tmp_path / 'workspace')
    dataset = workspace.add('orders.csv', pl.DataFrame({'id': [1]}))
    workspace.save_pipeline_task({'id': '8' * 32, 'dataset': dataset['id'], 'revision': 0,
        'state': 'running', 'progress': 1, 'phase': 'exporting comparison', 'created_at': 1,
        'finished_at': None, 'error': None, 'result': None, 'input_versions': [], 'kind': 'comparison_export'})
    with TestClient(create_app(workspace.root)) as client:
        task = payload(client.get('/api/jobs/' + '8' * 32))
        assert task['state'] == 'failed' and task['phase'] == 'interrupted'
        assert 'Export it again' in task['error']


def test_summarize_comparison_export_counts_and_rejects_bad_rows(tmp_path):
    runner = CliRunner()
    source = tmp_path / 'changes.jsonl'
    source.write_text('{"type":"added"}\n{"type":"removed"}\n{"type":"modified"}', encoding='utf-8')
    result = runner.invoke(app, ['summarize-comparison-export', str(source)])
    assert result.exit_code == 0
    assert json.loads(result.stdout) == {'schema_version': 1, 'rows': 3, 'counts': {'added': 1, 'removed': 1, 'modified': 1}}
    source.write_text('{"type":"added"}\n{"type":[]}\n', encoding='utf-8')
    result = runner.invoke(app, ['summarize-comparison-export', str(source)])
    assert result.exit_code != 0 and 'line 2' in result.stderr
    source.write_bytes(b'{"type":"added"}\n\xff\n')
    result = runner.invoke(app, ['summarize-comparison-export', str(source)])
    assert result.exit_code != 0 and 'line 2' in result.stderr


def test_summarize_comparison_export_in_workbench(tmp_path):
    with TestClient(create_app(tmp_path / 'workspace')) as client:
        endpoint = '/api/comparison-exports/summarize'
        content = b'{"type":"added"}\n{"type":"removed"}\n{"type":"modified"}\n'
        result = payload(client.post(endpoint, files={'file': ('changes.jsonl', content)}))
        assert result['rows'] == 3
        assert result['counts'] == {'added': 1, 'removed': 1, 'modified': 1}
        invalid = client.post(endpoint, files={'file': ('changes.jsonl', content + b'{}\n')})
        assert invalid.status_code == 400 and 'line 4' in invalid.text


def test_verify_comparison_export_receipt_via_api_and_cli(tmp_path, monkeypatch):
    root = tmp_path / 'workspace'
    workspace = Workspace(root)
    old = workspace.add('old.csv', pl.DataFrame({'id': [1], 'value': ['old']}))
    new = workspace.add('new.csv', pl.DataFrame({'id': [1], 'value': ['new']}))
    options = {'old_id': old['id'], 'new_id': new['id'], 'old_revision': 0, 'new_revision': 0,
               'keys': ['id'], 'operation_id': '7' * 32, 'delivery': 'download'}
    with TestClient(create_app(root)) as client:
        before = payload(client.get('/api/datasets'))
        prepared = payload(client.post('/api/compare/export', json=options))
        content = client.get('/api/report-downloads/' + prepared['download_token']).content
        receipt = payload(client.get('/api/jobs/' + options['operation_id']))['result']['comparison_export_receipt']
        endpoint = '/api/comparison-exports/verify'
        def verify(data, receipt_data=receipt):
            return client.post(endpoint, data={'receipt_json': json.dumps(receipt_data)}, files={'file': ('diff.jsonl', data)})
        matched = payload(verify(content))
        assert matched['matched'] and matched['actual']['rows'] == 1 and matched['actual']['sha256'] == receipt['sha256']
        legacy = {key: value for key, value in receipt.items() if key != 'receipt_type'}
        assert payload(verify(content, legacy))['matched'] is True
        assert payload(verify(content + b'{}\n'))['matched'] is False
        assert payload(verify(content, receipt | {'rows': 2}))['matched'] is False
        assert verify(content, receipt | {'sha256': 'bad'}).status_code == 400
        assert payload(client.get('/api/datasets')) == before
        path = tmp_path / 'diff.jsonl'; path.write_bytes(content)
        receipt_path = tmp_path / 'receipt.json'; receipt_path.write_text(json.dumps(receipt))
        runner = CliRunner()
        result = runner.invoke(app, ['verify-comparison-export', str(path), '--receipt', str(receipt_path)])
        assert result.exit_code == 0 and json.loads(result.stdout)['matched']
        path.write_bytes(content + b'{}\n')
        result = runner.invoke(app, ['verify-comparison-export', str(path), '--receipt', str(receipt_path)])
        assert result.exit_code == 3 and not json.loads(result.stdout)['matched']
        monkeypatch.setattr(api_module, 'MAX_REPORT_BYTES', 1)
        assert verify(content).status_code == 400


def test_comparison_export_verification_honors_cancellation():
    from datakit.comparison_receipt import verify_comparison_export
    content = b'x' * (2 * 1024 * 1024)
    receipt = {'schema_version': 1, 'filename': 'diff.jsonl', 'sha256': sha256(content).hexdigest(),
               'bytes': len(content), 'rows': 1, 'inputs': {}, 'input_versions': [{}, {}]}
    stream = BytesIO(content)
    calls = 0
    def cancel_after_first_chunk():
        nonlocal calls
        calls += 1
        if calls > 1:
            raise InterruptedError('cancelled')
    with pytest.raises(InterruptedError):
        verify_comparison_export(stream, receipt, check_cancel=cancel_after_first_chunk)
    assert stream.tell() == 1024 * 1024


def test_comparison_review_size_fallback_does_not_remove_replay(tmp_path, monkeypatch):
    root = tmp_path / 'workspace'
    workspace = Workspace(root)
    origin = {'name': 'source.csv', 'format': 'csv', 'sha256': 'a' * 64,
              'representation_changes_accepted': True,
              'accepted_import_findings': {'items': [{'kind': 'numeric_representation', 'column': 'code', 'count': 1}], 'omitted': 0}}
    old = workspace.add('old.csv', pl.DataFrame({'id': [1], 'note': [' old ']}), provenance=origin)
    old = workspace.commit(old['id'], 0, pl.DataFrame({'id': [1], 'note': ['old']}), {'op': 'trim', 'column': 'note'})
    new = workspace.add('new.csv', pl.DataFrame({'id': [1], 'note': ['new']}), provenance=origin)
    options = {'old_id': old['id'], 'new_id': new['id'], 'old_revision': old['revision'], 'new_revision': 0,
               'keys': ['id'], 'operation_id': 'e' * 32, 'delivery': 'download'}
    with TestClient(create_app(root)) as client:
        preview_size = api_module.preview_json_size
        with monkeypatch.context() as patch:
            patch.setattr(api_module, 'preview_json_size', lambda value: api_module.MAX_COMPARISON_RECEIPT_BYTES + 1
                          if isinstance(value, dict) and 'input_review_sha256' in value else preview_size(value))
            prepared = payload(client.post('/api/compare/export', json=options))
        assert client.get('/api/report-downloads/' + prepared['download_token']).is_success
        receipt = payload(client.get('/api/jobs/' + options['operation_id'] + '/comparison-export-receipt'))
        reviews = payload(client.get('/api/jobs/' + options['operation_id'] + '/comparison-input-reviews'))
        assert 'replay' in receipt and 'input_review_sha256' not in receipt
        assert reviews['input_reviews'][0]['root_import']['accepted_import_findings'] == origin['accepted_import_findings']
        task = next(item for item in payload(client.get('/api/jobs')) if item['id'] == options['operation_id'])
        assert task['comparison_export_file']['can_reproduce'] and task['has_comparison_input_reviews']
        assert not task['comparison_input_reviews_bound']
        response = client.post('/api/comparison-exports/verify-input-review',
            files={'file': ('review.json', json.dumps(reviews).encode(), 'application/json')}, data={'receipt_json': json.dumps(receipt)})
        assert response.status_code == 400 and 'does not record an input review digest' in response.text


def test_reproduce_comparison_export_from_original_files(tmp_path):
    old_path = tmp_path / 'old.csv'; old_path.write_text('id,amount,status\n001,10.00,pending\n002,5.00,paid\n')
    new_path = tmp_path / 'new.csv'; new_path.write_text('id,amount,status\n001,10.01,paid\n003,7.50,paid\n')
    types = {'id': 'text', 'amount': 'decimal'}
    with TestClient(create_app(tmp_path / 'workspace')) as client:
        datasets = []
        for path in (old_path, new_path):
            staged = payload(client.post('/api/uploads', files={'file': (path.name, path.read_bytes())}))
            datasets.append(payload(client.post(f"/api/uploads/{staged['token']}/commit", json={'column_types': types})))
        options = {'old_id': datasets[0]['id'], 'new_id': datasets[1]['id'], 'old_revision': 0, 'new_revision': 0,
                   'keys': ['id'], 'numeric_tolerance': '0.01', 'filters': [{'column': 'amount', 'op': 'gte', 'value': '7.00'}],
                   'operation_id': '6' * 32, 'delivery': 'download'}
        prepared = payload(client.post('/api/compare/export', json=options))
        exported = client.get('/api/report-downloads/' + prepared['download_token']).content
        receipt = payload(client.get('/api/jobs/' + options['operation_id']))['result']['comparison_export_receipt']
        assert [item['import_source']['sha256'] for item in receipt['input_versions']] == [sha256(old_path.read_bytes()).hexdigest(), sha256(new_path.read_bytes()).hexdigest()]
        assert receipt['sha256'] == sha256(exported).hexdigest()
        task = next(item for item in payload(client.get('/api/jobs')) if item['id'] == options['operation_id'])
        assert task['comparison_export_file']['can_reproduce'] is True
    receipt_path = tmp_path / 'receipt.json'; receipt_path.write_text(json.dumps(receipt))
    runner = CliRunner()
    args = ['reproduce-comparison-export', str(old_path), str(new_path), '--receipt', str(receipt_path)]
    replayed = runner.invoke(app, args)
    assert replayed.exit_code == 0, replayed.output
    reproduced = json.loads(replayed.stdout)
    assert reproduced['matched'] is True and reproduced['receipt_engine_version'] == reproduced['current_engine_version']
    assert reproduced['engine_identity']['source_match'] is True
    assert reproduced['engine_identity']['environment_match'] is True
    old_bytes = old_path.read_bytes(); old_path.write_bytes(old_bytes + b'004,1.00,paid\n')
    altered = runner.invoke(app, args)
    assert altered.exit_code == 2 and 'source file SHA-256' in altered.stderr
    old_path.write_bytes(old_bytes)
    receipt['sha256'] = '0' * 64; receipt_path.write_text(json.dumps(receipt))
    changed = runner.invoke(app, args)
    assert changed.exit_code == 3 and json.loads(changed.stdout)['matched'] is False
    receipt['input_versions'][1]['snapshot_position'] = 1; receipt_path.write_text(json.dumps(receipt))
    derived = runner.invoke(app, args)
    assert derived.exit_code == 2 and 'two original import snapshots' in derived.stderr
    receipt['input_versions'][1]['snapshot_position'] = 0
    receipt['input_versions'][1].pop('import_source'); receipt_path.write_text(json.dumps(receipt))
    legacy = runner.invoke(app, args)
    assert legacy.exit_code == 2 and 'two original import snapshots' in legacy.stderr


def test_reproduce_reviewed_monthly_comparison_with_frozen_customer_recipe(tmp_path, monkeypatch):
    from time import sleep

    base = Path(__file__).resolve().parents[1] / 'examples'
    previous = base / 'monthly_orders_previous.csv'
    current = tmp_path / 'monthly_orders_current.csv'
    records = (base / current.name).read_bytes().splitlines(keepends=True)
    records[3], records[4] = records[4], records[3]
    current.write_bytes(b''.join(records))
    workbook = base / 'monthly_customers.xlsx'
    workspace_root = tmp_path / 'sender'

    with TestClient(create_app(workspace_root)) as sender:
        def import_source(path, settings):
            staged = payload(sender.post('/api/uploads', files={'file': (path.name, path.read_bytes())}))
            return payload(sender.post(f"/api/uploads/{staged['token']}/commit", json=settings))

        def review(dataset, key, field, value, reason):
            response = payload(sender.post(f"/api/datasets/{dataset['id']}/duplicate-review",
                                           json={'revision': 0, 'keys': [key]}))
            assert response['total_groups'] == 1
            group = response['group']
            index = response['fields'].index(field)
            candidate, = [item for item in group['candidates'] if item['cells'][index][0] == value]
            return {'op': 'deduplicate', 'keys': [key], 'method': 'reviewed',
                    'decisions': [{'group_sha256': group['group_sha256'], 'keep_sha256': candidate['row_sha256'], 'reason': reason}]}

        def apply(dataset, kind, options):
            path = f"/api/datasets/{dataset['id']}/{kind}"
            request = options | {'revision': dataset['revision']}
            preview = payload(sender.post(path, json=request))
            result = payload(sender.post(path, json=request | {
                'preview': False, 'preview_token': preview['preview_token'], 'input_versions': preview['input_versions'],
            }))
            if kind == 'pipeline':
                for _ in range(100):
                    job = payload(sender.get('/api/jobs/' + result['id']))
                    if job['state'] in {'succeeded', 'failed', 'cancelled'}:
                        assert job['state'] == 'succeeded', job
                        return job['result']['dataset']
                    sleep(0.02)
                pytest.fail('The comparison input pipeline did not finish.')
            return result['dataset']

        types = {'column_types': {'order_id': 'text', 'customer_id': 'text', 'amount': 'decimal'}}
        left = import_source(previous, types)
        right = import_source(current, types)
        customer = import_source(workbook, {'selection': 'Duplicate keys', 'column_types': {'customer_key': 'text'}})
        customer_choice = review(customer, 'customer_key', 'customer_name', 'Northwind Sample Store', 'Use the confirmed customer name.')
        customer = apply(customer, 'clean', {'step': customer_choice})
        order_choice = review(right, 'order_id', 'status', 'paid', 'Confirmed against the settlement record.')
        join = {'op': 'join', 'how': 'left', 'keys': ['customer_id'], 'right_keys': ['customer_key'], 'other_id': customer['id']}
        pipeline_options = {'minimum_score': 100, 'rules': [{'column': 'order_id', 'type': 'unique'}]}
        left = apply(left, 'pipeline', {'options': pipeline_options, 'steps': [join]})
        right = apply(right, 'pipeline', {'options': pipeline_options, 'steps': [order_choice, join]})
        # Even the first export must use the frozen lookup recipe, not a live customer dataset.
        assert sender.delete(f"/api/datasets/{customer['id']}").is_success
        Workspace(workspace_root).prune_history(0, None, lambda versions: None)
        options = {'old_id': left['id'], 'new_id': right['id'], 'old_revision': left['revision'], 'new_revision': right['revision'],
                   'keys': ['order_id'], 'numeric_tolerance': '0', 'column_tolerances': {'amount': '0.01'},
                   'column_tolerance_units': {'amount': 'USD'}, 'filters': [{'column': 'currency', 'op': 'eq', 'value': 'USD'}],
                   'numeric_tolerance_unit': 'items',
                   'operation_id': '4' * 32, 'delivery': 'download'}
        preview_size = api_module.preview_json_size
        with monkeypatch.context() as patch:
            patch.setattr(api_module, 'preview_json_size', lambda value: api_module.MAX_COMPARISON_RECEIPT_BYTES + 1
                          if isinstance(value, dict) and 'input_reviews' in value else preview_size(value))
            prepared = payload(sender.post('/api/compare/export', json=options))
        exported = sender.get('/api/report-downloads/' + prepared['download_token']).content
        receipt_response = sender.get('/api/jobs/' + options['operation_id'] + '/comparison-export-receipt')
        receipt = payload(receipt_response)
        review_response = sender.get('/api/jobs/' + options['operation_id'] + '/comparison-input-reviews')
        review_document = payload(review_response)
        assert 'input_reviews' not in receipt and 'input_review_sha256' in receipt
        assert {item['side']: item['root_import']['name'] for item in review_document['input_reviews']} == {'old': previous.name, 'new': current.name}
        assert all(item['root_import']['scope'] == 'root_import_only' for item in review_document['input_reviews'])
        assert receipt['inputs']['column_tolerances'] == {'amount': '0.01'}
        assert receipt['inputs']['column_tolerance_units'] == {'amount': 'USD'}
        assert receipt['inputs']['numeric_tolerance_unit'] == 'items'
        counts = {change['type']: change['key']['order_id'] for change in map(json.loads, exported.splitlines())}
        assert counts == {'added': '00125', 'removed': '00123', 'modified': '00124'}
        assert receipt['sha256'] == sha256(exported).hexdigest()
        task = next(item for item in payload(sender.get('/api/jobs')) if item['id'] == options['operation_id'])
        assert task['comparison_export_file']['can_reproduce']
        assert task['has_comparison_input_reviews'] and task['comparison_input_reviews_bound']
        specs = [node['source'] for node in receipt['replay']['nodes'] if node['kind'] == 'source']
        assert {source['name'] for source in specs} == {previous.name, current.name, workbook.name}
        recipes = [step for node in receipt['replay']['nodes'] if node['kind'] == 'transform' for step in node['steps']]
        assert customer_choice in recipes and order_choice in recipes

    with TestClient(create_app(workspace_root)) as reopened:
        assert payload(reopened.get('/api/jobs/' + options['operation_id'] + '/comparison-input-reviews')) == review_document

    files = [('files', (path.name, path.read_bytes())) for path in (workbook, current, previous)]
    with TestClient(create_app(tmp_path / 'recipient')) as recipient:
        verified_review = payload(recipient.post('/api/comparison-exports/verify-input-review',
            files={'file': ('review.json', review_response.content, 'application/json')}, data={'receipt_json': receipt_response.text}))
        assert verified_review['matched'] and verified_review['input_reviews'] == review_document['input_reviews']
        altered_review = json.loads(review_response.text)
        altered_review['input_reviews'][0]['root_import']['name'] = 'different.csv'
        mismatched = payload(recipient.post('/api/comparison-exports/verify-input-review',
            files={'file': ('review.json', json.dumps(altered_review).encode(), 'application/json')}, data={'receipt_json': receipt_response.text}))
        assert mismatched['matched'] is False
        altered_review['input_reviews'][0]['root_import']['unexpected'] = float('nan')
        invalid = recipient.post('/api/comparison-exports/verify-input-review',
            files={'file': ('review.json', json.dumps(altered_review).encode(), 'application/json')}, data={'receipt_json': receipt_response.text})
        assert invalid.status_code == 400
        result = payload(recipient.post('/api/comparison-exports/reproduce', files=files,
                                        data={'receipt_json': receipt_response.text}))
        assert result['matched'] and result['actual'] == {
            'rows': 3, 'bytes': len(exported), 'sha256': sha256(exported).hexdigest(),
        }
        assert result['counts'] == {'added': 1, 'removed': 1, 'modified': 1}
        assert payload(recipient.get('/api/datasets')) == []
        incomplete = recipient.post('/api/comparison-exports/reproduce', files=files[1:],
                                    data={'receipt_json': receipt_response.text})
        assert incomplete.status_code == 400 and workbook.name in incomplete.text

    receipt_file = tmp_path / 'comparison-export-receipt.json'
    receipt_file.write_bytes(receipt_response.content)
    review_file = tmp_path / 'comparison-input-reviews.json'
    review_file.write_bytes(review_response.content)
    verified = CliRunner().invoke(app, ['verify-comparison-input-review', str(review_file), '--receipt', str(receipt_file)])
    assert verified.exit_code == 0 and json.loads(verified.stdout)['matched'], verified.output
    args = ['reproduce-comparison-export', '--receipt', str(receipt_file)]
    for path in (workbook, current, previous):
        args.extend(['--source', str(path)])
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 0 and json.loads(result.stdout)['matched'], result.output


def test_comparison_filters_decimal_scales_without_losing_precision():
    old = pl.DataFrame({
        'id': ['A', 'B', 'C'],
        'amount': pl.Series([Decimal('9007199254740993'), Decimal('9007199254740994'), None], dtype=pl.Decimal(38, 0)),
    })
    new = pl.DataFrame({
        'id': ['A', 'B', 'C'],
        'amount': pl.Series([Decimal('9007199254740993.01'), Decimal('9007199254740994.00'), None], dtype=pl.Decimal(38, 2)),
    })
    filters = [{'column': 'amount', 'op': 'gte', 'value': '9007199254740993.005'}]
    result = compare_frames(old, new, ['id'], filters=filters)
    assert result['scope']['old']['matched_rows'] == 1 and result['scope']['new']['matched_rows'] == 2
    assert (result['added'], result['removed'], result['modified']) == (1, 0, 0)
    assert result['changes'][0]['key'] == {'id': 'A'} and result['changes'][0]['new_row'] == 0
    assert list(iter_diff_changes(old, new, ['id'], filters=filters)) == result['changes']
    nulls = compare_frames(old, new, ['id'], filters=[{'column': 'amount', 'op': 'null'}])
    assert nulls['scope']['old']['matched_rows'] == nulls['scope']['new']['matched_rows'] == 1
    incompatible = new.with_columns(pl.col('amount').cast(pl.Float64))
    with pytest.raises(ValueError, match='compatible types'):
        compare_frames(old, incompatible, ['id'], filters=filters)


def test_comparison_decimal_keys_match_exactly_across_scales():
    old = pl.DataFrame({
        'amount': pl.Series([Decimal('9007199254740993'), Decimal('9007199254740994')], dtype=pl.Decimal(38, 0)),
        'status': ['pending', 'old'],
    })
    new = pl.DataFrame({
        'amount': pl.Series([Decimal('9007199254740993.00'), Decimal('9007199254740994.01')], dtype=pl.Decimal(38, 2)),
        'status': ['paid', 'new'],
    })
    result = compare_frames(old, new, ['amount'], tolerance='1')
    assert (result['added'], result['removed'], result['modified']) == (1, 1, 1)
    modified = next(change for change in result['changes'] if change['type'] == 'modified')
    assert modified['old_row'] == modified['new_row'] == 0 and modified['fields'][0]['column'] == 'status'
    assert list(iter_diff_changes(old, new, ['amount'], tolerance='1')) == result['changes']
    assert result['schema']['changed'][0]['column'] == 'amount'
    incompatible = new.with_columns(pl.col('amount').cast(pl.Float64))
    with pytest.raises(ValueError, match='different types'):
        compare_frames(old, incompatible, ['amount'])
    duplicate = pl.DataFrame({'amount': pl.Series([Decimal('1.00'), Decimal('1.00')], dtype=pl.Decimal(38, 2)), 'status': ['a', 'b']})
    with pytest.raises(ValueError, match='duplicate key'):
        compare_frames(duplicate, duplicate, ['amount'])
