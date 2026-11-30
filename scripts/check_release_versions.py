"""Keep the editable project's locked version aligned with package metadata."""

from pathlib import Path
import sys
import tomllib
from sync_release_references import synchronize

root = Path(__file__).resolve().parent.parent
with (root / 'pyproject.toml').open('rb') as stream:
    project = tomllib.load(stream)['project']
with (root / 'uv.lock').open('rb') as stream:
    lock = tomllib.load(stream)

locked = [package['version'] for package in lock['package']
          if package['name'] == project['name'] and package.get('source') == {'editable': '.'}]
if locked != [project['version']]:
    sys.exit(f"Project version {project['version']} does not match editable uv.lock entry {locked}.")
try:
    outdated = synchronize(root)
except (ValueError, KeyError, OSError) as error:
    sys.exit(f'Cannot verify release installation references: {error}')
if outdated:
    sys.exit(f"Release references are out of sync in {', '.join(outdated)}. Run python scripts/sync_release_references.py --write.")
print(f"Project and lockfile versions match: {project['version']}")
print('README installation and trial references match the configured public preview.')
