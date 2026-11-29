"""Record the checkout and source paths used by an experiment."""
from pathlib import Path
import subprocess


def record_sources(directory, names):
    directory = Path(directory).resolve()
    repository = Path(subprocess.check_output(
        ['git', '-C', str(directory), 'rev-parse', '--show-toplevel'], text=True).strip())
    commit = subprocess.check_output(
        ['git', '-C', str(repository), 'rev-parse', 'HEAD'], text=True).strip()
    names = sorted(set(names))
    reference = {'version': 1, 'repository': str(repository), 'commit': commit,
                 'paths': {name: (directory / name).relative_to(repository).as_posix() for name in names}}
    return reference
