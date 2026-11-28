"""Exercise an existing DataKit container before and after a restart."""

import os
import sys
import time
from urllib.error import URLError

from workbench_smoke import import_sample, request, verify_assets, verify_sample

BASE = os.environ.get('DATAKIT_SMOKE_URL', 'http://127.0.0.1:18765').rstrip('/')
NAME = 'datakit-container-persistence-smoke.csv'


def wait_ready():
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        try:
            if request(BASE, '/api/health')['status'] == 'ok':
                verify_assets(BASE)
                return
        except (URLError, TimeoutError, ConnectionError):
            time.sleep(0.5)
    raise TimeoutError('Container did not become ready within 60 seconds')


def create():
    verify_sample(BASE, import_sample(BASE, NAME))


def verify():
    matches = [item for item in request(BASE, '/api/datasets') if item['name'] == NAME]
    assert len(matches) == 1, matches
    verify_sample(BASE, matches[0]['id'])


if __name__ == '__main__':
    if len(sys.argv) != 2 or sys.argv[1] not in {'create', 'verify'}:
        raise SystemExit('Usage: python tests/docker_smoke.py create|verify')
    wait_ready()
    create() if sys.argv[1] == 'create' else verify()
    print(f'Container {sys.argv[1]} check passed')
