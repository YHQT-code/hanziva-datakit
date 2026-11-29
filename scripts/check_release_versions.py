"""Keep the editable project's locked version aligned with package metadata."""

from pathlib import Path
import sys
import tomllib

root = Path(__file__).resolve().parent.parent
with (root / 'pyproject.toml').open('rb') as stream:
    project = tomllib.load(stream)['project']
with (root / 'uv.lock').open('rb') as stream:
    lock = tomllib.load(stream)

locked = [package['version'] for package in lock['package']
          if package['name'] == project['name'] and package.get('source') == {'editable': '.'}]
if locked != [project['version']]:
    sys.exit(f"Project version {project['version']} does not match editable uv.lock entry {locked}.")
print(f"Project and lockfile versions match: {project['version']}")
