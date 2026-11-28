"""Write or verify the SHA-256 manifest for a single DataKit release wheel."""

import argparse
import hashlib
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('write', 'verify'))
    parser.add_argument('directory', type=Path)
    options = parser.parse_args()
    wheels = sorted(options.directory.glob('*.whl'))
    if len(wheels) != 1:
        parser.error(f'Expected one DataKit wheel in {options.directory}, found {len(wheels)}.')
    wheel, = wheels
    if not wheel.name.startswith('hanziva_datakit-'):
        parser.error(f'Expected a DataKit wheel, found {wheel.name}.')
    manifest = wheel.with_suffix('.whl.sha256')

    try:
        with wheel.open('rb') as source:
            digest = hashlib.file_digest(source, 'sha256').hexdigest()
        expected = f'{digest}  {wheel.name}\n'.encode('ascii')
        if options.action == 'write':
            manifest.write_bytes(expected)
        elif manifest.read_bytes() != expected:
            parser.error(f'SHA-256 manifest does not match {wheel.name}.')
    except OSError as error:
        parser.error(str(error))
    print(f'{options.action}: {wheel.name} SHA-256 {digest}')


if __name__ == '__main__':
    main()
