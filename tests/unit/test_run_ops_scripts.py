"""The scripts for long runs: scripts/parallel --onos-running, scripts/onos restart, the parity check,
the key check and the queue, against stand-in docker, curl and dev scripts (nothing real starts)."""

import importlib.machinery
import importlib.util
import json
import shutil
import subprocess

from dotenv import dotenv_values

from ..conftest import ROOT

FAKE_DOCKER = """#!/bin/sh
echo "docker $*" >> "$LOG"
case "$1" in
  info) echo x86_64 ;;
  inspect) for name in $MISSING; do [ "$name" = "$4" ] && { echo false; exit 0; }; done; echo true ;;
esac
exit 0
"""
FAKE_DEV = """#!/bin/sh
echo "dev NASMA_NETWORK=$NASMA_NETWORK $*" >> "$LOG"
"""


def _load(name: str, path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    assert spec
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def _run(tmp_path, *argv: str, missing: str = '', **env: str) -> tuple[subprocess.CompletedProcess, list[str]]:
    """Run scripts/<argv[0]> from a copy of the scripts, with docker, curl and scripts/dev stood in."""
    scripts, bin_dir, log = tmp_path / 'repo' / 'scripts', tmp_path / 'bin', tmp_path / 'log'
    if not scripts.exists():
        scripts.mkdir(parents=True)
        bin_dir.mkdir()
        for name in ('parallel', 'onos'):
            shutil.copy(ROOT / 'scripts' / name, scripts / name)
        for path, text in ((scripts / 'dev', FAKE_DEV), (bin_dir / 'docker', FAKE_DOCKER), (bin_dir / 'curl', '')):
            path.write_text(text or '#!/bin/sh\nexit 0\n')
            path.chmod(0o755)
    log.write_text('')
    result = subprocess.run(
        [str(scripts / argv[0]), *argv[1:]],
        env={'PATH': f'{bin_dir}:/usr/bin:/bin', 'LOG': str(log), 'MISSING': missing, **env},
        capture_output=True,
        text=True,
        timeout=30,
        stdin=subprocess.DEVNULL,
    )
    return result, log.read_text().splitlines()


def test_onos_running_keeps_the_controllers_and_still_gives_each_worker_its_network(tmp_path):
    result, calls = _run(tmp_path, 'parallel', '--onos-running', '2', 'x.yaml', '--output', 'runs/x')
    assert result.returncode == 0, result.stderr
    assert not [c for c in calls if c.startswith(('docker run', 'docker rm'))]  # no scripts/onos start
    assert 'dev NASMA_NETWORK=nasma python -m nasma run x.yaml --worker w1 --output runs/x' in calls
    assert 'dev NASMA_NETWORK=nasma-2 python -m nasma run x.yaml --worker w2 --output runs/x' in calls


def test_onos_running_stops_before_any_worker_when_a_controller_is_missing(tmp_path):
    result, calls = _run(tmp_path, 'parallel', '--onos-running', '2', 'x.yaml', missing='nasma-onos-2')
    assert result.returncode == 1
    assert 'scripts/onos restart 2' in result.stderr
    assert not [c for c in calls if c.startswith('dev')]


def test_onos_restart_recreates_only_that_controller_with_the_log_cap(tmp_path):
    result, calls = _run(tmp_path, 'onos', 'restart', '2', NASMA_ONOS_MEMORY='4g')
    assert result.returncode == 0, result.stderr
    assert 'docker rm -f nasma-onos-2' in calls
    assert not [c for c in calls if c.startswith('docker ps')]  # remove_all lists every controller first
    (run,) = [c for c in calls if c.startswith('docker run')]
    assert '--name nasma-onos-2 --network nasma-2' in run
    assert '-p 127.0.0.1:8182:8181 --log-opt max-size=50m --memory 4g' in run
    assert 'nasma-onos-2 is ready' in result.stdout


def test_onos_start_has_no_memory_cap_unless_asked(tmp_path):
    result, calls = _run(tmp_path, 'onos', 'start', '2')
    assert result.returncode == 0, result.stderr
    runs = [c for c in calls if c.startswith('docker run')]
    assert len(runs) == 2 and not any('--memory' in c for c in runs)


parity = _load('parity', ROOT / 'scripts' / 'parity.py')


def _summary(i, valid=True, recovered=True, ttr=20.0, alerts=2, orgs=('a',), **extra):
    return {
        'id': f'e{i}',
        'experiment': 'x',
        'valid': valid,
        'recovered': recovered,
        'control_passed': None,
        'detection': {'alerts': alerts, 'alerted_owner': bool(orgs), 'alerted_orgs': list(orgs)},
        'timing': {'time_to_restore': ttr if recovered else None},
        'load_end': 3.0,
        **extra,
    }


def _write(folder, summaries):
    for s in summaries:
        (folder / 'x' / s['id']).mkdir(parents=True)
        (folder / 'x' / s['id'] / 'summary.json').write_text(json.dumps(s))


def test_parity_passes_within_the_thresholds(tmp_path, capsys):
    a = [_summary(0), _summary(1, ttr=30.0), _summary(2, recovered=False)]
    b = [_summary(0, ttr=22.5), _summary(1, ttr=31.0, alerts=3), _summary(2, recovered=False), _summary(3)]
    _write(tmp_path / 'w1', a)
    _write(tmp_path / 'w8', b)
    assert parity.main([str(tmp_path / 'w1'), str(tmp_path / 'w8')]) == 0
    out = capsys.readouterr().out
    assert '3 pairs' in out and '1 only in' in out and 'parity: pass' in out


def test_parity_fails_on_a_different_outcome_or_a_slow_restore():
    a = [_summary(0), _summary(1), _summary(2, alerts=1)]
    b = [_summary(0, orgs=('a', 'b')), _summary(1, ttr=40.0), _summary(2, alerts=3)]
    r = parity.compare(a, b)
    assert r['checks']['alerted_orgs'] == ['e0'] and r['checks']['alerts'] == ['e2']
    assert r['ttr_delta_max_s'] == 20.0 and not r['ttr_ok'] and not r['passed']
    assert parity.compare(a[:1], [_summary(0, valid=False)])['checks']['valid'] == ['e0']
    assert not parity.compare(a, [])['passed']  # nothing pairs: no evidence of parity


def test_the_key_check_fails_under_the_minimum_and_without_a_limit(tmp_path):
    key = _load('openrouter_key', ROOT / 'scripts' / 'openrouter-key')
    assert key.verdict({'limit': 80.0, 'usage': 48.8, 'limit_remaining': 31.2}, 15)[0] == 0
    assert key.verdict({'limit': 80.0, 'usage': 70.0}, 15) == (
        1,
        'limit $80.00, usage $70.00, remaining $10.00: under the $15 minimum',
    )
    assert key.verdict({'limit': None, 'usage': 5.0}, 15)[0] == 1
    (tmp_path / '.env').write_text('export OPENAI_API_KEY="sk-x"\n# OPENAI_BASE_URL=no\n')
    assert key.dotenv(tmp_path / '.env') == {'OPENAI_API_KEY': 'sk-x'}
    # the same values as python-dotenv, which `nasma run` reads .env with
    text = 'OPENAI_API_KEY=sk-or-abc  # study key\nA=\'x # y\' # z\nB="p#q"\nC=r#s\n'
    (tmp_path / '.env').write_text(text)
    assert key.dotenv(tmp_path / '.env') == dotenv_values(tmp_path / '.env')


def test_the_queue_runs_each_file_on_the_running_controllers_with_its_own_log():
    result = subprocess.run(
        [str(ROOT / 'scripts' / 'study-queue'), '--dry-run', '8', 'runs/s/', 'configs/experiments/oracle-sim.yaml'],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        'scripts/openrouter-key && scripts/parallel --onos-running 8 configs/experiments/oracle-sim.yaml'
        ' --output runs/s 2>&1 | tee -ai runs/s/console-oracle-sim.log'
    ]
