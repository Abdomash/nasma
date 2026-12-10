import shutil
import subprocess
import sys
import tarfile

from ..conftest import ROOT, needs_git

# Parts of a path that never belong in the source package: the viewer, installed dependencies, local
# agent worktrees, run data and caches.
FORBIDDEN = {'viewer', 'node_modules', 'runs', '.claude', '.venv', '__pycache__', '.import_linter_cache', 'dist'}
MAX_BYTES = 2_000_000  # the package is about 0.6 MB; a jump past this means something large got in


def checkout_copy(to):
    """The checkout's files (tracked, or new and not ignored) copied to `to`, so the test writes nothing here."""
    listed = subprocess.run(
        ['git', 'ls-files', '-z', '--cached', '--others', '--exclude-standard'],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    for name in filter(None, listed.stdout.split('\0')):
        source = ROOT / name
        if source.is_file():  # not a file deleted but not yet committed
            (to / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, to / name)


@needs_git
def test_the_sdist_holds_only_the_source(tmp_path):
    copy = tmp_path / 'checkout'
    checkout_copy(copy)
    # Stand in for what a working checkout also holds: results, installed modules and a local worktree.
    for path in ('runs/exp/events.jsonl', 'viewer/node_modules/pkg/index.js', '.claude/worktrees/x/runs/e.jsonl'):
        (copy / path).parent.mkdir(parents=True, exist_ok=True)
        (copy / path).write_text('{}\n')
    out = tmp_path / 'dist'
    result = subprocess.run(
        [sys.executable, '-m', 'hatchling', 'build', '-t', 'sdist', '-d', str(out)],
        cwd=copy,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr
    (archive,) = out.glob('*.tar.gz')
    with tarfile.open(archive) as tar:
        names = tar.getnames()
        tar.extractall(tmp_path / 'unpacked', filter='data')
    bad = [n for n in names if FORBIDDEN & set(n.split('/')[1:])]
    assert not bad, f'the sdist holds {len(bad)} files it should not, such as {bad[:5]}'
    assert any(n.endswith('/src/nasma/__init__.py') for n in names)
    assert archive.stat().st_size < MAX_BYTES, f'the sdist is {archive.stat().st_size} bytes'
    # Its tests collect without the git repository or the viewer (the ones that need them skip).
    (unpacked,) = (tmp_path / 'unpacked').iterdir()
    collected = subprocess.run(
        [sys.executable, '-m', 'pytest', '--collect-only', '-q', '-p', 'no:cacheprovider'],
        cwd=unpacked,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert collected.returncode == 0, collected.stdout[-2000:]
