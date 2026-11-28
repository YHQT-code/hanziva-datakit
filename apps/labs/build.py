"""Build the static HANZIVA Labs project page from the DataKit checkout."""

import argparse
import json
import re
from html import escape
from pathlib import Path
from shutil import copyfile
from string import Template
from urllib.parse import urlsplit

from datakit import __version__
from datakit.api import json_data
from datakit.cli import read_input
from datakit.files import read_file
from datakit.pipeline import run_pipeline

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
EXAMPLES = ROOT / 'examples'
FIXTURE = 'import_edge_cases.csv'
PIPELINE = 'import_edge_cases.pipeline.json'
RECONCILIATION_FILES = (
    'reconciliation_previous.csv', 'reconciliation_current.csv', 'reconciliation_duplicate.csv',
    'monthly_orders_previous.csv', 'monthly_orders_current.csv', 'monthly_customers.xlsx',
    'monthly_reconciliation.pipeline.json',
)


def build_demo():
    config = json.loads((EXAMPLES / PIPELINE).read_text(encoding='utf-8'))
    source = EXAMPLES / FIXTURE
    raw = read_file(source, infer_types=False)
    imported = read_input(source, config['input_options'])
    corrected, report = run_pipeline(imported, config)
    if not report['quality_gate']['passed']:
        raise ValueError('The project example did not pass its quality gate.')
    return {
        'columns': raw.columns,
        'rows': [
            {'line': index, 'stages': list(stages)}
            for index, stages in enumerate(zip(*(json_data(frame.to_dicts()) for frame in (raw, imported, corrected)), strict=True), 2)
        ],
        'score': report['quality']['score'],
        'minimumScore': report['quality_gate']['minimum_score'],
    }


def project_identity(args, parser):
    if not args.identity:
        return {
            'robots': '<meta name="robots" content="noindex">',
            'project_status': '本地预览',
            'release_links': '<p>公开发行链接将在发布后提供。可先运行下方合成订单示例。</p>',
            'maintainer_links': '<p>项目维护 · HANZIVA Labs</p>',
            'contact_link': '',
        }
    data = json.loads(args.identity.read_text(encoding='utf-8'))
    keys = ('repository', 'maintainer', 'maintainer_url')
    if not isinstance(data, dict) or any(not isinstance(data.get(key), str) or not data[key].strip() for key in keys):
        parser.error('Public identity requires repository, maintainer and maintainer_url.')
    repository, maintainer, profile = (data[key].strip() for key in keys)
    tag = data.get('release_tag')
    revision = data.get('source_revision')
    contact = data.get('contact_email')
    parsed_repo, parsed_profile = urlsplit(repository), urlsplit(profile)
    if (parsed_repo.scheme != 'https' or parsed_repo.netloc != 'github.com'
            or not re.fullmatch(r'/[\w.-]+/[\w.-]+/?', parsed_repo.path)
            or parsed_repo.query or parsed_repo.fragment):
        parser.error('Use a GitHub repository HTTPS URL.')
    if parsed_profile.scheme != 'https' or not parsed_profile.hostname or parsed_profile.username:
        parser.error('Use an HTTPS maintainer profile URL.')
    if tag is not None and tag != f'v{__version__}':
        parser.error(f'The release tag must match the installed engine ({__version__}).')
    if tag is None and (not isinstance(revision, str) or not re.fullmatch(r'[0-9a-f]{40}', revision)):
        parser.error('Supply the 40-character source_revision when a release tag is unavailable.')
    if contact is not None and (not isinstance(contact, str)
                                or not re.fullmatch(r'[a-zA-Z0-9._+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}', contact)):
        parser.error('Use a valid Labs technical contact address.')
    repository = escape(repository.rstrip('/'))
    ref = escape(tag or revision)
    release = (f'<a class="button primary" href="{repository}/releases/tag/{ref}">下载发行版与校验值</a>'
               if tag else '<p>安装包准备中，目前可从源码启动。</p>')
    contact_link = (f'<a class="button" href="mailto:{escape(contact)}?subject=HANZIVA%20Labs%20DataKit">联系技术服务</a>'
                    if contact else '<p>技术咨询地址准备中。可先在本机保存需求简报。</p>')
    return {
        'robots': '',
        'project_status': '公开预览' if tag else '源码公开',
        'release_links': (
            f'{release} <a href="{repository}/tree/{ref}">查看对应版本源码</a> '
            f'<a href="{repository}/blob/{ref}/docs/troubleshooting.md">安装与恢复</a>'
        ),
        'maintainer_links': (
            f'<p>维护者 <a href="{escape(profile)}">{escape(maintainer)}</a></p>'
            f'<a href="{repository}/issues">公开问题</a> '
            f'<a href="{repository}/security/advisories/new">私密安全报告</a>'
        ),
        'contact_link': contact_link,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('destination', type=Path)
    parser.add_argument('--identity', type=Path, help='JSON configuration for the public source or release.')
    args = parser.parse_args()
    identity = project_identity(args, parser)
    data = json.dumps(build_demo(), ensure_ascii=False, allow_nan=False).replace('<', '\\u003c')
    page = Template((HERE / 'index.html').read_text(encoding='utf-8')).substitute(
        identity, demo=data, version=escape(__version__),
    )
    args.destination.mkdir(parents=True, exist_ok=True)
    (args.destination / 'index.html').write_text(page, encoding='utf-8')
    for name in ('labs.css', 'labs.js'):
        copyfile(HERE / name, args.destination / name)
    for name in (FIXTURE, PIPELINE, *RECONCILIATION_FILES):
        copyfile(EXAMPLES / name, args.destination / name)
    copyfile(ROOT / 'LICENSE', args.destination / 'LICENSE.txt')
    copyfile(ROOT / 'output/benchmark/2026-11-28-macos-arm64-v4.json', args.destination / 'benchmark.json')


if __name__ == '__main__':
    main()
