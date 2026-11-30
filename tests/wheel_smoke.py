"""Smoke-check an installed wheel's CLI and bundled local workbench."""

import json
import socket
import subprocess
import sys
import tempfile
import time
from datetime import date
from decimal import Decimal
from pathlib import Path
from urllib.error import URLError
from urllib.request import Request, urlopen

import polars as pl

from datakit import __version__
from workbench_smoke import request, stage_csv, verify_assets

EXAMPLES = Path(__file__).resolve().parents[1] / 'examples'


def post(base, path, payload):
    return request(base, path, json.dumps(payload).encode())


def verify_order_workflow(base, root):
    assert request(base, '/api/version') == {'version': __version__}
    details = request(base, '/api/version-details')
    assert details['version'] == details['distribution_version'] == __version__
    assert details['origin'] == 'distribution' and not details['metadata_mismatch']
    for name in ('import_edge_cases.csv', 'import_edge_cases.pipeline.json'):
        with urlopen(base + '/api/examples/seven-orders/' + name, timeout=15) as response:
            assert response.read() == (EXAMPLES / name).read_bytes(), name
    template = EXAMPLES / 'import_edge_cases.pipeline.json'
    config = json.loads(template.read_text(encoding='utf-8'))
    source = EXAMPLES / config['input']
    output = root / 'cli-orders.parquet'
    invocation = subprocess.run(
        ['datakit', 'run', str(template), '--output', str(output)],
        check=True, capture_output=True, encoding='utf-8',
    )
    cli = json.loads(invocation.stdout)
    expected_gate = {'minimum_score': 90, 'score': 98.37, 'passed': True}
    assert cli['schema_version'] == 1 and cli['quality_gate'] == expected_gate, cli
    failures = {(item['column'], failure['row'])
                for item in cli['import_diagnostics'] for failure in item['examples']}
    assert failures == {('amount', 4), ('event_date', 4), ('is_active', 5)}, failures

    rejected = root / 'rejected.parquet'
    invocation = subprocess.run(
        ['datakit', 'run', str(template), '--minimum-score', '100', '--output', str(rejected)],
        capture_output=True, encoding='utf-8',
    )
    assert invocation.returncode == 3 and not rejected.exists(), invocation
    assert json.loads(invocation.stdout)['quality_gate']['passed'] is False

    upload = stage_csv(base, source.name, source.read_bytes())
    settings = {key: value for key, value in config['input_options'].items() if key != 'allow_invalid'}
    imported = post(base, upload + '/commit', settings | {'accept_invalid': True})
    dataset = '/api/datasets/' + imported['id']
    body = {
        'revision': imported['revision'],
        'steps': config['steps'],
        'options': {key: config[key] for key in ('version', 'rules', 'profile', 'minimum_score')},
    }
    preview = post(base, dataset + '/pipeline', body)
    assert preview['quality_gate'] == expected_gate
    job = post(base, dataset + '/pipeline', body | {
        'preview': False, 'preview_token': preview['preview_token'], 'input_versions': preview['input_versions'],
    })
    deadline = time.monotonic() + 15
    while job['state'] in {'queued', 'running', 'committing'} and time.monotonic() < deadline:
        time.sleep(0.05)
        job = request(base, '/api/jobs/' + job['id'])
    assert job['state'] == 'succeeded', job
    revision = job['result']['dataset']['revision']
    payload = json.dumps({'format': 'parquet', 'revision': revision}).encode()
    with urlopen(Request(base + dataset + '/export', data=payload, headers={'Content-Type': 'application/json'}), timeout=15) as response:
        workbench = pl.read_parquet(response.read())

    actual = pl.read_parquet(output)
    assert workbench.schema == actual.schema and workbench.equals(actual)
    assert actual.schema['amount'] == pl.Decimal(38, 2)
    assert actual.schema['event_date'] == pl.Date
    assert actual['order_id'].to_list() == [f'{number:05}' for number in range(123, 130)]
    rows = {row['order_id']: row for row in actual.to_dicts()}
    assert rows['00124']['description'] is None and rows['00126']['description'] == ''
    assert rows['00126']['amount'] == Decimal('99999999999999999999.99')
    assert (rows['00125']['amount'], rows['00125']['event_date']) == (Decimal('0.25'), date(2026, 11, 3))
    receipt = post(base, f"/api/pipeline-jobs/{job['id']}/delivery", {})
    delivery = root / 'orders-delivery.zip'
    with urlopen(base + '/api/convert/downloads/' + receipt['download_token'], timeout=15) as response:
        delivery.write_bytes(response.read())
    checked = subprocess.run(['datakit', 'verify-delivery', str(delivery)], check=True, capture_output=True, encoding='utf-8')
    evidence = json.loads(checked.stdout)
    assert evidence['manifest']['result_revision'] == revision
    assert evidence['checks']['rows'] == 7 and evidence['checks']['field_types'] == 'matched'


def main():
    with tempfile.TemporaryDirectory(prefix="datakit-wheel-smoke-") as directory:
        root = Path(directory)
        workspace = root / "workspace"
        schema = subprocess.run(["datakit", "schema"], check=True, capture_output=True, text=True)
        assert json.loads(schema.stdout)["properties"]["version"]["const"] == 1

        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        server = subprocess.Popen(
            # On Windows the console launcher spawns a child interpreter. Start
            # Python directly so waiting on this handle also releases its locks.
            [sys.executable, "-c", "from datakit.cli import app; app()",
             "serve", "--port", str(port), "--workspace", str(workspace)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        try:
            base = f"http://127.0.0.1:{port}"
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                if server.poll() is not None:
                    raise RuntimeError(f"DataKit server exited with status {server.returncode}.")
                try:
                    with urlopen(base + "/api/health", timeout=1) as response:
                        assert json.load(response)["status"] == "ok"
                    break
                except (URLError, TimeoutError, ConnectionError):
                    time.sleep(0.2)
            else:
                raise TimeoutError("The installed DataKit workbench did not start within 30 seconds.")
            verify_assets(base)
            with urlopen(base + "/api/pipeline/schema", timeout=5) as response:
                assert json.load(response)["properties"]["version"]["const"] == 1
            verify_order_workflow(base, root)
        finally:
            server.terminate()
            try:
                server.wait(timeout=10)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait(timeout=10)
    print('Bundled assets, seven-order pipeline, quality-gate exit code, and matching CLI/workbench Parquet passed.')


if __name__ == "__main__":
    main()
