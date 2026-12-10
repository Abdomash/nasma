"""scripts/dev, run against a stand-in docker that prints the command it was given."""

import shutil
import subprocess

from ..conftest import ROOT

FAKE_DOCKER = """#!/bin/sh
[ "$1" = run ] && printf '%s\\n' "$@"
exit 0
"""


def _docker_run_args(tmp_path, runs_is_a_link: bool) -> list[str]:
    repo = tmp_path / 'checkout'
    (repo / 'scripts').mkdir(parents=True)
    shutil.copy(ROOT / 'scripts' / 'dev', repo / 'scripts' / 'dev')
    for name in ('pyproject.toml', 'uv.lock'):
        (repo / name).write_text('')
    (repo / 'docker').mkdir()
    (repo / 'docker' / 'Dockerfile').write_text('')
    if runs_is_a_link:  # as scripts/setup-worktree links a worktree's runs/ to the main checkout's
        (tmp_path / 'main-runs').mkdir()
        (repo / 'runs').symlink_to(tmp_path / 'main-runs')
    else:
        (repo / 'runs').mkdir()
    bin_dir = tmp_path / 'bin'
    bin_dir.mkdir()
    (bin_dir / 'docker').write_text(FAKE_DOCKER)
    (bin_dir / 'docker').chmod(0o755)
    env = {'PATH': f'{bin_dir}:/usr/bin:/bin', 'HOME': str(tmp_path)}
    result = subprocess.run(
        [str(repo / 'scripts' / 'dev'), 'true'],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        stdin=subprocess.DEVNULL,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout.splitlines()


def test_a_worktree_s_linked_runs_folder_is_mounted_so_the_link_resolves_in_the_container(tmp_path):
    args = _docker_run_args(tmp_path, runs_is_a_link=True)
    assert f'{(tmp_path / "main-runs").resolve()}:/work/runs' in args


def test_a_checkout_s_own_runs_folder_comes_with_the_repository_mount(tmp_path):
    args = _docker_run_args(tmp_path, runs_is_a_link=False)
    assert not any(a.endswith(':/work/runs') for a in args)
    assert f'{(tmp_path / "checkout").resolve()}:/work' in args
