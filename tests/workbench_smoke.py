"""Checks shared by the installed-wheel and container smoke runs."""

import json
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit
from urllib.request import Request, urlopen
from uuid import uuid4

SAMPLE_CSV = b'id,label\n1,first\n2,second\n'
SAMPLE_ROWS = [{'id': 1, 'label': 'first'}, {'id': 2, 'label': 'second'}]


class _Assets(HTMLParser):
    def __init__(self):
        super().__init__()
        self.paths = {}

    def handle_starttag(self, tag, attrs):
        fields = dict(attrs)
        if tag == 'script' and fields.get('src'):
            self.paths[fields['src']] = 'javascript'
        elif tag == 'link' and fields.get('rel') == 'stylesheet' and fields.get('href'):
            self.paths[fields['href']] = 'css'


def verify_assets(base):
    with urlopen(base + '/', timeout=5) as response:
        html = response.read().decode('utf-8')
    parser = _Assets()
    parser.feed(html)
    assert 'DataKit' in html and {'javascript', 'css'} <= set(parser.paths.values())
    for path, kind in parser.paths.items():
        asset = urljoin(base + '/', path)
        assert urlsplit(asset).netloc == urlsplit(base).netloc, f'Expected a bundled asset: {path}'
        with urlopen(asset, timeout=5) as response:
            assert kind in response.headers.get_content_type() and response.read(1), path
    with urlopen(base + '/third-party-notices.txt', timeout=5) as response:
        notices = response.read().decode('utf-8')
        assert response.headers.get_content_type() == 'text/plain'
        assert 'Third-party licenses and notices' in notices
        assert '@fontsource-variable/inter ' in notices and 'licenses/LICENSE-d3' in notices


def request(base, path, data=None, content_type='application/json'):
    headers = {'Content-Type': content_type} if data is not None else {}
    with urlopen(Request(base + path, data=data, headers=headers), timeout=15) as response:
        return json.load(response)


def stage_csv(base, name, contents):
    boundary = 'datakit-' + uuid4().hex
    headers = (
        f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{name}"\r\n'
        'Content-Type: text/csv\r\n\r\n'
    ).encode()
    body = headers + contents + f'\r\n--{boundary}--\r\n'.encode()
    staged = request(base, '/api/uploads', body, f'multipart/form-data; boundary={boundary}')
    return '/api/uploads/' + staged['token']


def import_sample(base, name):
    path = stage_csv(base, name, SAMPLE_CSV)
    preview = request(base, path + '/preview', b'{}')
    assert preview['rows'] == SAMPLE_ROWS, preview
    dataset = request(base, path + '/commit', b'{}')
    assert dataset['rows'] == len(SAMPLE_ROWS), dataset
    return dataset['id']


def verify_sample(base, identifier):
    page = request(base, '/api/datasets/' + identifier + '/rows', b'{}')
    assert page['total'] == len(SAMPLE_ROWS) and page['rows'] == SAMPLE_ROWS, page
