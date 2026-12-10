"""scripts/check, scripts/setup-worktree and scripts/viewer_demo.py refuse to carry on after a mistake."""

import importlib.util
import shutil
import subprocess

import pytest

from ..conftest import ROOT


def test_check_refuses_a_flag_it_does_not_know(tmp_path):
    # a copy whose first step fails at once, so a flag let through never starts the real checks
    (tmp_path / 'scripts').mkdir()
    shutil.copy(ROOT / 'scripts' / 'check', tmp_path / 'scripts' / 'check')
    (tmp_path / 'scripts' / 'setup-worktree').write_text('#!/bin/sh\nexit 7\n')
    (tmp_path / 'scripts' / 'setup-worktree').chmod(0o755)
    result = subprocess.run([tmp_path / 'scripts' / 'check', '--minnet'], capture_output=True, text=True, timeout=30)
    assert result.returncode == 2 and 'usage' in result.stderr


def test_setup_worktree_stops_when_an_install_fails(tmp_path):
    repo = tmp_path / 'checkout'
    (repo / 'scripts').mkdir(parents=True)
    shutil.copy(ROOT / 'scripts' / 'setup-worktree', repo / 'scripts' / 'setup-worktree')
    (repo / 'uv.lock').write_text('')
    bin_dir = tmp_path / 'bin'
    bin_dir.mkdir()
    (bin_dir / 'uv').write_text('#!/bin/sh\nexit 1\n')
    (bin_dir / 'uv').chmod(0o755)
    result = subprocess.run(
        [repo / 'scripts' / 'setup-worktree'],
        env={'PATH': f'{bin_dir}:/usr/bin:/bin', 'HOME': str(tmp_path)},
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode != 0 and 'ready' not in result.stdout


def test_setup_worktree_carries_on_without_pnpm_for_the_python_checks(tmp_path):
    repo = tmp_path / 'checkout'
    (repo / 'scripts').mkdir(parents=True)
    (repo / 'viewer').mkdir()
    shutil.copy(ROOT / 'scripts' / 'setup-worktree', repo / 'scripts' / 'setup-worktree')
    (repo / 'uv.lock').write_text('')
    (repo / 'viewer' / 'pnpm-lock.yaml').write_text('')
    (repo / '.venv').mkdir()
    (repo / '.venv' / '.synced').touch()  # python is set up; only pnpm is missing
    subprocess.run(['git', 'init', '-q', repo], check=True)
    bin_dir = tmp_path / 'bin'
    bin_dir.mkdir()
    for tool in ('sh', 'dirname', 'git', 'sed', 'touch'):
        if found := shutil.which(tool):
            (bin_dir / tool).symlink_to(found)
    result = subprocess.run(
        [repo / 'scripts' / 'setup-worktree'],
        env={'PATH': str(bin_dir), 'HOME': str(tmp_path)},
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0 and 'ready' in result.stdout and 'no pnpm' in result.stderr


def test_viewer_demo_leaves_the_shipped_demo_when_its_runs_are_missing(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location('viewer_demo', ROOT / 'scripts' / 'viewer_demo.py')
    demo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(demo)
    out = tmp_path / 'demo'
    out.mkdir()
    (out / 'index.json').write_text('{}')
    monkeypatch.setattr(demo, 'RUNS', tmp_path / 'runs')
    monkeypatch.setattr(demo, 'OUT', out)
    with pytest.raises(SystemExit, match='missing runs'):
        demo.main()
    assert (out / 'index.json').read_text() == '{}'
