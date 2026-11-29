from hashlib import sha256
from decimal import Decimal
from io import BytesIO
from pathlib import Path
import json
import sqlite3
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
from datakit.cli import app
from datakit.files import export_file, read_file
from datakit.store import Workspace, page

CSV = b"id;city;quantity\n1; Paris ;4\n2;Lyon;\n3;Paris;9\n"


def test_bundled_order_example_matches_documented_files(tmp_path):
    examples = Path(__file__).resolve().parents[1] / 'examples'
    with TestClient(create_app(tmp_path / 'workspace')) as client:
        for name in ('import_edge_cases.csv', 'import_edge_cases.pipeline.json'):
            response = client.get('/api/examples/seven-orders/' + name)
            assert response.status_code == 200
            assert response.content == (examples / name).read_bytes()
        assert client.get('/api/examples/seven-orders/unlisted.json').status_code == 404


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


def payload(response):
    assert response.is_success, response.text
    return response.json()


def test_workspace_records_catalog_schema_and_refuses_newer_versions(tmp_path):
    root = tmp_path / "workspace"
    Workspace(root)
    with sqlite3.connect(root / "catalog.sqlite3") as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 4
        db.execute("DROP TABLE import_receipts")
        db.execute("DROP TABLE retired_version_steps")
        db.execute("DROP TABLE pending_history_cleanup")
        db.execute("ALTER TABLE pipeline_tasks DROP COLUMN kind")
        db.execute("ALTER TABLE pipeline_tasks DROP COLUMN request_key")
        db.execute("PRAGMA user_version=1")
    Workspace(root)
    with sqlite3.connect(root / "catalog.sqlite3") as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 4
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
        assert preview["type_locks"][1]["examples"] == [{"row": 3, "value": "invalid", "line_start": 3, "line_end": 3}]
        imported = payload(client.post(f"/api/uploads/{upload['token']}/commit", json=options))
        assert imported["columns"][0]["dtype"] == "String"
        assert imported["columns"][1]["dtype"].startswith("Decimal")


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

        imported = payload(client.post(path + '/commit', json=options))
        actual = Workspace(root).frame(imported['id'], 0)
        assert actual.width == len(names)
        assert actual.row(0, named=True)['text'] == long_text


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
        retried = payload(client.post(f"/api/uploads/{upload['token']}/commit-sheets", json={"selections": ["Notes"]}))
        assert len(retried["datasets"]) == 1
        assert retried["failures"] == [] and retried["pending"] is False
        assert len(payload(client.get("/api/datasets"))) == 2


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
        upload = payload(client.post("/api/uploads", files={"file": ("batch.xlsx", source.getvalue())}))
        csv = payload(client.post("/api/uploads", files={"file": ("orders.csv", b"id\n1\n")}))
        workbook_path = f"/api/uploads/{upload['token']}"
        csv_path = f"/api/uploads/{csv['token']}/commit"
        sheet_path = workbook_path + "/commit-sheets?keep_staged=true"
        order_options = {"selections": ["Orders"], "column_types_by_selection": {"Orders": {"id": "text"}}}
        orders = payload(client.post(sheet_path, json=order_options))["datasets"][0]
        csv_result = payload(client.post(csv_path, json={}))

    with TestClient(create_app(workspace)) as client:
        status = payload(client.post("/api/uploads/status", json={"tokens": [upload["token"], csv["token"]]}))
        assert status[upload["token"]] == {
            "staged": True, "file_committed": False, "sheets_committed": ["Orders"], "datasets": [orders],
        }
        assert status[csv["token"]] == {
            "staged": False, "file_committed": True, "sheets_committed": [], "datasets": [csv_result],
        }
        assert payload(client.post(csv_path, json={})) == csv_result
        assert payload(client.post(sheet_path, json=order_options))["datasets"] == [orders]
        notes = payload(client.post(workbook_path + "/preview", json={"selection": "Notes"}))
        assert notes["columns"][0]["name"] == "note"
        payload(client.post(sheet_path, json={"selections": ["Notes"]}))
        assert len(payload(client.get("/api/datasets"))) == 3
        assert payload(client.delete(workbook_path))["ok"]
        assert not (workspace / ".pending-imports" / upload["token"]).exists()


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
        interrupted = payload(client.get('/api/jobs/' + interrupted_id))
        assert interrupted['state'] == 'failed' and interrupted['phase'] == 'interrupted'
        assert interrupted['result'] is None and 'Preview and export it again' in interrupted['error']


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
                assert written == planned | {'bytes': len(member), 'sha256': sha256(member).hexdigest()}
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
        imported = payload(client.post(f"/api/uploads/{staged['token']}/commit", json=template['input_options']))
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
        dataset = payload(client.post(f"/api/uploads/{staged['token']}/commit", json=template['input_options']))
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


def test_comparison_export_receipt_tracks_exact_prepared_file(tmp_path):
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
        assert receipt['sha256'] == prepared['sha256'] and receipt['bytes'] == len(exported.content)
        assert receipt['inputs']['old_revision'] == receipt['inputs']['new_revision'] == 0
        assert client.post('/api/compare/export', json=options).status_code == 409
    with TestClient(create_app(root)) as client:
        assert payload(client.get('/api/jobs/' + options['operation_id']))['result']['comparison_export_receipt'] == receipt
        assert client.get('/api/report-downloads/' + prepared['download_token']).status_code == 404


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
