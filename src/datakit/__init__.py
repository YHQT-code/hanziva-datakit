"""HANZIVA DataKit local processing workbench."""

from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
import tomllib


def _versions():
    try:
        distribution = version('hanziva-datakit')
    except PackageNotFoundError:
        distribution = None
    checkout = None
    package = Path(__file__).resolve().parent
    project_file = package.parent.parent / 'pyproject.toml'
    if package.parent.name == 'src' and project_file.is_file():
        try:
            with project_file.open('rb') as stream:
                project = tomllib.load(stream).get('project', {})
            if project.get('name') == 'hanziva-datakit' and isinstance(project.get('version'), str):
                checkout = project['version']
        except (OSError, ValueError, AttributeError):
            pass
    effective = checkout or distribution or '0+unknown'
    return {'version': effective, 'origin': 'checkout' if checkout else 'distribution' if distribution else 'unknown',
            'checkout_version': checkout, 'distribution_version': distribution,
            'metadata_mismatch': checkout is not None and checkout != distribution}


_VERSION_INFO = _versions()
__version__ = _VERSION_INFO['version']


def version_info():
    """Describe the executing checkout and installed package metadata separately."""
    return dict(_VERSION_INFO)


__all__ = ['__version__', 'version_info']
