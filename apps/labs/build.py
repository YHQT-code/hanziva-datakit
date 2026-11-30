"""Build the static HANZIVA Labs project page from the DataKit checkout."""

import argparse
import csv
import json
import re
import tomllib
from html import escape
from pathlib import Path
from shutil import copyfile
from string import Template
from subprocess import run
from tempfile import TemporaryDirectory
from threading import Event
from urllib.parse import urlsplit

from datakit import __version__, version_info
from datakit.analytics import analyze
from datakit.api import json_data, merge_frames, preview_conversion_files, write_conversion_files
from datakit.cli import read_input
from datakit.engine_identity import ENGINE_IDENTITY, _source_digest
from datakit.files import read_file
from datakit.pipeline import run_pipeline
from datakit.row_filters import filter_expression

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
EXAMPLES = ROOT / 'examples'
FIXTURE = 'import_edge_cases.csv'
PIPELINE = 'import_edge_cases.pipeline.json'
BENCHMARK = ROOT / 'output/benchmark/2026-11-28-macos-arm64-v4.json'
CONVERSION_INPUTS = ('reconciliation_previous.csv', 'reconciliation_current.csv')
RECONCILIATION_FILES = (
    *CONVERSION_INPUTS, 'reconciliation_duplicate.csv',
    'monthly_orders_previous.csv', 'monthly_orders_current.csv', 'monthly_customers.xlsx',
    'monthly_reconciliation.pipeline.json',
)
MONTHLY_PREVIOUS_PIPELINE = 'monthly_reconciliation_previous.pipeline.json'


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
        'keyedEdits': all(step['op'] == 'edit_by_key' for step in config['steps']),
    }


def build_scatter(source):
    with source.open('w', encoding='utf-8', newline='') as stream:
        writer = csv.writer(stream, lineterminator='\n')
        writer.writerow(('status', 'item_count', 'processing_hours'))
        for index in range(1, 1301):
            status = 'fulfilled' if index % 8 else 'open'
            count = index * 73 % 211 % 100 + 1
            hours = 5 + count * 0.32 + (index * 43 % 37) * 0.45 + (12 if status == 'open' else 0)
            writer.writerow((status, count if index % 41 else '', f'{hours:.2f}' if index % 19 else ''))

    frame = read_file(source)
    cases = {}
    for status in ('all', 'fulfilled', 'open'):
        matched = frame if status == 'all' else frame.filter(filter_expression(frame.schema, 'status', 'eq', status))
        result = analyze(matched, {'mode': 'scatter', 'x': 'item_count', 'y': 'processing_hours', 'limit': 1000})
        cases[status] = {
            'sourceRows': frame.height, 'matchedRows': matched.height,
            'eligibleRows': result['eligible_rows'], 'sampleRows': result['sample_rows'],
            'points': [[row['item_count'], row['processing_hours']] for row in result['rows']],
        }
    return cases


def build_conversion(destination):
    import_options = {'column_types': {'order_id': 'text', 'amount': 'decimal'}}
    fields = ['order_number', 'amount', 'status']
    inputs = [
        (name, read_input(EXAMPLES / name, import_options).rename({'order_id': 'order_number'}).select(fields))
        for name in CONVERSION_INPUTS
    ]
    merged, warnings = merge_frames(inputs)
    frames = [('merged', merged)]
    settings = {'format': 'csv', 'encoding': 'utf-8', 'split_rows': 1}
    files = []
    with TemporaryDirectory(prefix='datakit-labs-conversion-') as scratch:
        directory = Path(scratch)
        preview = preview_conversion_files(frames, settings, cancel_event=Event(), scratch_root=directory)
        write_conversion_files(frames, settings, directory, receipt_files=files)
    if warnings or preview['warnings'] or preview['oversized_samples']:
        raise ValueError('Unexpected warning in the Labs conversion example.')
    first_files = preview['output_previews']
    sample_rows = [
        (entry['name'], *(row[field] for field in fields))
        for entry in first_files for row in entry['preview']['rows']
    ]
    actual_rows = [(entry['name'], entry['rows'], entry['columns'], entry['bytes']) for entry in files]
    receipt = {
        'engine_version': __version__,
        'inputs': [{'name': name, 'import_options': import_options} for name in CONVERSION_INPUTS],
        'settings': settings | {'merge': True, 'fields': fields, 'rename': {'order_id': 'order_number'}},
        'files': files,
    }
    (destination / 'conversion-expected.json').write_text(json.dumps(receipt, indent=2) + '\n', encoding='utf-8')

    def table_rows(rows):
        return ''.join(
            f'<tr><th scope="row">{escape(name)}</th>'
            + ''.join(f'<td>{escape(str(value))}</td>' for value in values) + '</tr>\n'
            for name, *values in rows
        )

    return {
        'conversion_summary': f'计划写出 {len(preview["files"])} 个 CSV。预览回读其中 {len(first_files)} 个，共 {len(sample_rows)} 行。',
        'conversion_samples': table_rows(sample_rows),
        'conversion_files': table_rows(actual_rows),
    }


def project_identity(args, parser):
    if not args.identity:
        return {
            'robots': '<meta name="robots" content="noindex">',
            'project_status': '本地预览',
            'case_version': f'本地构建 v{__version__}',
            'release_links': '<p>公开发行链接将在发布后提供。可先运行下方合成订单示例。</p>',
            'tutorial_link': '',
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
    # The site can change independently. Product code and downloadable case
    # files must match the ref visitors will install or check out.
    git_ref = f'refs/tags/{tag}' if tag else revision
    checked = run(
        ['git', 'diff', '--quiet', git_ref, '--', 'pyproject.toml', 'src/datakit', 'examples'],
        cwd=ROOT, capture_output=True,
    )
    if checked.returncode == 1:
        parser.error(f'DataKit source or examples differ from {git_ref}. Build from the linked product revision.')
    if checked.returncode:
        parser.error(f'Could not verify {git_ref} in the local Git checkout. Fetch the referenced tag or commit.')
    repository = escape(repository.rstrip('/'))
    ref = escape(tag or revision)
    release = (f'<a class="button primary" href="{repository}/releases/tag/{ref}">下载发行版与校验值</a>'
               if tag else '<p>安装包准备中，目前可从源码启动。</p>')
    contact_link = (f'<a class="button" id="technical-contact" href="mailto:{escape(contact)}?subject=HANZIVA%20Labs%20DataKit">技术咨询 · {escape(contact)}</a>'
                    if contact else '<p>技术咨询地址准备中。可先在本机保存需求简报。</p>')
    return {
        'robots': '',
        'project_status': '公开预览' if tag else '源码公开',
        'case_version': ref if tag else f'源码 {ref[:7]}（v{__version__}）',
        'release_links': (
            f'{release} <a href="{repository}/tree/{ref}">查看对应版本源码</a> '
            f'<a href="{repository}/blob/{ref}/docs/troubleshooting.md">安装与恢复</a>'
        ),
        'maintainer_links': (
            f'<p>维护者 <a href="{escape(profile)}">{escape(maintainer)}</a></p>'
            f'<a href="{repository}/issues">公开问题</a> '
            f'<a href="{repository}/security/advisories/new">私密安全报告</a>'
        ),
        'tutorial_link': f'<a href="{repository}/blob/{ref}/docs/edge-case-walkthrough.md">查看对应版本的完整教程</a>',
        'contact_link': contact_link,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('destination', type=Path)
    parser.add_argument('--identity', type=Path, help='JSON configuration for the public source or release.')
    args = parser.parse_args()
    with (ROOT / 'pyproject.toml').open('rb') as project_file:
        source_version = tomllib.load(project_file)['project']['version']
    if __version__ != source_version or version_info()['distribution_version'] != source_version:
        parser.error(
            f'The installed DataKit metadata ({version_info()["distribution_version"]}) does not match this checkout '
            f'({source_version}). Install the matching checkout before building the project page.'
        )
    source_dir = ROOT / 'src/datakit'
    try:
        if not (source_dir / '__init__.py').is_file():
            raise OSError('DataKit checkout source is missing.')
        source_digest = _source_digest(source_dir)
    except OSError as error:
        parser.error(f'Cannot verify DataKit checkout source: {error}')
    if ENGINE_IDENTITY['source_sha256'] != source_digest:
        parser.error('The loaded DataKit code differs from this checkout. Use the matching engine before building the project page.')
    identity = project_identity(args, parser)
    demo = build_demo()
    data = json.dumps(demo, ensure_ascii=False, allow_nan=False).replace('<', '\\u003c')
    args.destination.mkdir(parents=True, exist_ok=True)
    scatter = build_scatter(args.destination / 'scatter_orders.csv')
    summary = scatter['fulfilled']
    benchmark = json.loads(BENCHMARK.read_text(encoding='utf-8'))['scenarios']['narrow']
    reviewed_monthly = (EXAMPLES / MONTHLY_PREVIOUS_PIPELINE).is_file()
    previous_pipeline = (MONTHLY_PREVIOUS_PIPELINE if reviewed_monthly
                         else 'monthly_reconciliation.pipeline.json --input monthly_orders_previous.csv')
    page = Template((HERE / 'index.html').read_text(encoding='utf-8')).substitute(
        identity | build_conversion(args.destination), demo=data,
        benchmark_version=escape(benchmark['environment']['datakit']),
        repair_instructions=(
            '模板按订单号定位 00125，核对解析后的金额和日期均为空值后再修正。'
            if demo['keyedEdits'] else '此版本的模板按行位置修正，只适用于本页未改动的 CSV。'
        ),
        monthly_process=(
            '本月流水线根据已确认的候选内容保留 00124 的付款记录。'
            if reviewed_monthly else '此版本依赖样例的原始行顺序。'
        ),
        monthly_previous_download=(
            f'<a class="touch" href="{MONTHLY_PREVIOUS_PIPELINE}" download>上月流水线 JSON</a>' if reviewed_monthly else ''
        ),
        monthly_previous_command=f'datakit run {previous_pipeline} --output previous.parquet',
        scatter=json.dumps(scatter, allow_nan=False, separators=(',', ':')),
        scatter_summary=(f'合成订单共 {summary["sourceRows"]:,} 行。已完成订单匹配 {summary["matchedRows"]:,} 行，'
                         f'其中 {summary["eligibleRows"]:,} 对值可绘制，图中显示 {summary["sampleRows"]:,} 个样点。'),
    )
    (args.destination / 'index.html').write_text(page, encoding='utf-8')
    for name in ('labs.css', 'labs.js'):
        copyfile(HERE / name, args.destination / name)
    for name in (FIXTURE, PIPELINE, *RECONCILIATION_FILES):
        copyfile(EXAMPLES / name, args.destination / name)
    if reviewed_monthly:
        copyfile(EXAMPLES / MONTHLY_PREVIOUS_PIPELINE, args.destination / MONTHLY_PREVIOUS_PIPELINE)
    copyfile(ROOT / 'LICENSE', args.destination / 'LICENSE.txt')
    copyfile(BENCHMARK, args.destination / 'benchmark.json')


if __name__ == '__main__':
    main()
