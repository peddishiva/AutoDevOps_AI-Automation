"""Receive a bounded archive through stdin into the container's private tmpfs."""
import sys
import tarfile
from pathlib import Path, PurePosixPath

total = 0
with tarfile.open(fileobj=sys.stdin.buffer, mode='r|') as bundle:
    for member in bundle:
        path = PurePosixPath(member.name)
        if path.is_absolute() or any(p in ('', '.', '..') for p in member.name.split('/')) or '\\' in member.name:
            raise ValueError('Unsafe input path')
        target = Path('/work') / member.name
        if member.isdir():
            target.mkdir(parents=True, exist_ok=True)
        elif member.isfile():
            total += member.size
            if total > 22 * 1024 * 1024:
                raise ValueError('Input exceeds limit')
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open('wb') as output:
                output.write(bundle.extractfile(member).read())
        else:
            raise ValueError('Only regular files and directories accepted')
