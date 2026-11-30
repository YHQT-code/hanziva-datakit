"""Synchronize marked installation and trial references with the public preview."""

import argparse
from pathlib import Path
import re
import tomllib

START = '<!-- datakit:release-install:start -->'
END = '<!-- datakit:release-install:end -->'
TRIAL_START = '# datakit:trial-reference:start'
TRIAL_END = '# datakit:trial-reference:end'
VERSION = r'[0-9][A-Za-z0-9._+!-]*'
RELEASE_LINK = re.compile(
    rf'(\[v)({VERSION})([^\]\n]*\]\(https://github\.com/YHQT-code/hanziva-datakit/releases/tag/v)({VERSION})(\))'
)
WHEEL = re.compile(rf'hanziva_datakit-({VERSION})-py3-none-any\.whl')
TRIAL_LINK = re.compile(
    rf'(\[v)({VERSION})([^\]\n]*\]\(https://github\.com/YHQT-code/hanziva-datakit/blob/v)({VERSION})(/docs/edge-case-walkthrough\.md\))'
)
TRIAL_PLACEHOLDER = re.compile(rf'(placeholder:\s*v)({VERSION})')
SUPPORTED_VERSION = re.compile(r'\d+\.\d+\.\d+(?:(?:a|b|rc)\d+)?(?:\.post\d+)?(?:\.dev\d+)?')


def update_references(text: str, version: str) -> str:
    if not SUPPORTED_VERSION.fullmatch(version):
        raise ValueError(f'Unsupported release version for the wheel name: {version!r}.')
    if text.count(START) != 1 or text.count(END) != 1 or text.index(START) >= text.index(END):
        raise ValueError('Expected exactly one ordered pair of release-install markers.')
    start = text.index(START) + len(START)
    end = text.index(END)
    block = text[start:end]
    block, links = RELEASE_LINK.subn(lambda match: match[1] + version + match[3] + version + match[5], block)
    block, wheels = WHEEL.subn(f'hanziva_datakit-{version}-py3-none-any.whl', block)
    if links != 1 or wheels != 4:
        raise ValueError(f'Expected one release link and four wheel references in the marked block; found {links} and {wheels}.')
    return text[:start] + block + text[end:]


def update_trial_references(text: str, version: str) -> str:
    if not SUPPORTED_VERSION.fullmatch(version):
        raise ValueError(f'Unsupported release version for the trial guide: {version!r}.')
    if text.count(TRIAL_START) != 1 or text.count(TRIAL_END) != 1 or text.index(TRIAL_START) >= text.index(TRIAL_END):
        raise ValueError('Expected exactly one ordered pair of trial-reference markers.')
    start = text.index(TRIAL_START) + len(TRIAL_START)
    end = text.index(TRIAL_END)
    block = text[start:end]
    block, links = TRIAL_LINK.subn(lambda match: match[1] + version + match[3] + version + match[5], block)
    block, placeholders = TRIAL_PLACEHOLDER.subn(lambda match: match[1] + version, block)
    if links != 2 or placeholders != 1:
        raise ValueError(f'Expected two trial links and one version placeholder; found {links} and {placeholders}.')
    return text[:start] + block + text[end:]


def synchronize(root: Path, *, write: bool = False) -> list[str]:
    with (root / 'pyproject.toml').open('rb') as stream:
        project = tomllib.load(stream)
    project_version = project['project']['version']
    version = project.get('tool', {}).get('datakit', {}).get('public-preview-version', project_version)
    if not isinstance(version, str):
        raise ValueError('The public preview version must be a string.')
    if not isinstance(project_version, str):
        raise ValueError('The project version must be a string.')
    if not re.search(r'\.dev\d+$', project_version, re.IGNORECASE) and version != project_version:
        raise ValueError('A release candidate must use the same project and public preview versions.')
    changes = {}
    for name in ('README.md', 'README.zh-CN.md'):
        path = root / name
        original = path.read_text(encoding='utf-8')
        rendered = update_references(original, version)
        if rendered != original:
            changes[name] = rendered
    name = '.github/ISSUE_TEMPLATE/trial-feedback.yml'
    original = (root / name).read_text(encoding='utf-8')
    rendered = update_trial_references(original, version)
    if rendered != original:
        changes[name] = rendered
    if write:
        for name, rendered in changes.items():
            (root / name).write_text(rendered, encoding='utf-8')
    return list(changes)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--write', action='store_true', help='update marked installation and trial references')
    args = parser.parse_args()
    try:
        changes = synchronize(Path(__file__).resolve().parent.parent, write=args.write)
    except (ValueError, KeyError, OSError) as error:
        parser.exit(1, f'{error}\n')
    if changes and not args.write:
        parser.exit(1, f"Release references are out of sync: {', '.join(changes)}. Run python scripts/sync_release_references.py --write.\n")
    print(('Updated: ' + ', '.join(changes)) if changes else 'Release installation and trial references match the configured public preview.')


if __name__ == '__main__':
    main()
