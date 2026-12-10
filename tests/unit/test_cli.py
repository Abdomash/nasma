"""The command line: experiments by name, choices in errors, doctor's report."""

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from nasma.runner import experiment
from nasma.runner.cli import app

ROOT = Path(__file__).resolve().parents[2]
cli = CliRunner()


@pytest.fixture(autouse=True)
def at_root(monkeypatch):
    monkeypatch.chdir(ROOT)
    monkeypatch.setenv('NO_COLOR', '1')


def test_an_experiment_by_name_or_path():
    by_name = cli.invoke(app, ['plan', 'oracle-sim', '-s', 'client-prefix-acl'])
    by_path = cli.invoke(app, ['plan', 'configs/experiments/oracle-sim.yaml', '-s', 'client-prefix-acl'])
    assert by_name.exit_code == 0, by_name.output
    assert by_name.output == by_path.output


@pytest.mark.parametrize('argv', [['plan'], ['run', 'nope']])
def test_no_or_an_unknown_experiment_lists_the_choices(argv):
    result = cli.invoke(app, argv)
    assert result.exit_code == 2
    assert '{EXPERIMENT}' in result.output and 'oracle-sim' in result.output and 'smoke-model' in result.output


def test_list_names_its_sections():
    result = cli.invoke(app, ['list'])
    assert result.exit_code == 2
    assert all(word in result.output for word in ('operations', 'faults', 'workloads', 'backends'))


def test_doctor_aligns_its_checks_and_ends_with_a_verdict():
    result = cli.invoke(app, ['doctor', '--backend', 'sim'])
    assert result.exit_code == 0, result.output
    lines = result.output.splitlines()
    assert lines[0].split() == ['simulator', 'ok', 'in-memory,', 'nothing', 'to', 'install']
    assert lines[-1] == 'Ready: every required check is ok.'


def test_version():
    result = cli.invoke(app, ['--version'])
    assert result.exit_code == 0 and result.output.startswith('nasma ')


@pytest.mark.parametrize(
    ('given', 'problem'),
    [('configs/experiments/oracle-sim.yml', 'does not exist'), ('configs', 'is a directory'), ('nope', "named 'nope'")],
)
def test_a_bad_path_is_named_as_a_path(given, problem):
    result = cli.invoke(app, ['run', given])
    assert result.exit_code == 2 and problem in ' '.join(result.output.split())


def test_an_experiment_by_name_from_another_directory(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    result = cli.invoke(app, ['plan', 'oracle-sim', '-s', 'client-prefix-acl'])
    assert result.exit_code == 0, result.output


def test_doctor_points_at_the_key_not_at_mininet_when_only_a_key_is_missing(tmp_path, monkeypatch):
    for name in ('OPENAI_API_KEY', 'ANTHROPIC_API_KEY'):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr('nasma.runner.config.dotenv', lambda start=None: {})
    experiment = tmp_path / 'keyed.yaml'
    experiment.write_text(
        'topology: small-tree\nscenarios: [client-prefix-acl]\ntreatments: [native]\n'
        'models: [{name: m, model: anthropic/claude-haiku-5.5}]\nbackend: {kind: sim}\n'
    )
    result = cli.invoke(app, ['doctor', '-e', str(experiment)])
    assert result.exit_code == 1
    assert 'key missing (env:OPENAI_API_KEY)' in result.output
    assert 'Not ready: 1 required check failed.' in result.output and 'Mininet' not in result.output


def test_doctor_names_why_a_scenario_cannot_run():
    result = cli.invoke(app, ['doctor', '-e', 'oracle-sim'])
    assert 'client-prefix-acl-k6 (' in result.output and 'k6:' in result.output


def test_doctor_refuses_a_backend_beside_an_experiment():
    result = cli.invoke(app, ['doctor', '--backend', 'sim', '-e', 'oracle-sim'])
    assert result.exit_code == 2 and 'not both' in result.output


def test_admit_writes_its_logs_under_output(tmp_path):
    report = tmp_path / 'report.json'
    argv = ['admit', 'oracle-sim', '-s', 'client-prefix-acl', '--repeats', '1', '--output', str(tmp_path)]
    result = cli.invoke(app, [*argv, '--json', str(report)])
    assert result.exit_code == 0, result.output
    assert list((tmp_path / 'oracle-sim' / 'admission').glob('client-prefix-acl-r0.jsonl'))
    assert 'client-prefix-acl' in json.loads(report.read_text())


@pytest.mark.parametrize(
    ('config', 'problem'),
    [
        ('treatments: [nativ]', "unknown treatment preset 'nativ'"),
        ('treatment: [native]', 'Experiment: treatment: Extra inputs'),
        ('topology: nowhere', "no topology 'nowhere'"),
        ('scenarios: [nonexistent]', "no scenario 'nonexistent'"),
    ],
)
@pytest.mark.parametrize('command', ['plan', 'run', 'admit'])
def test_config_mistakes_are_one_line_errors_not_tracebacks(tmp_path, config, problem, command):
    path = tmp_path / 'bad.yaml'
    path.write_text(f'backend: {{kind: sim}}\n{config}\n')
    result = cli.invoke(app, [command, str(path)])
    assert result.exit_code == 2 and problem in ' '.join(result.output.split()), result.output
    assert 'Traceback' not in result.output


def test_the_real_model_smoke_experiment_runs_on_the_simulator():
    result = cli.invoke(app, ['plan', 'smoke-model-sim'])
    assert result.exit_code == 0, result.output
    assert 'UNSUPPORTED' not in result.output and 'skipped' not in result.output
    assert result.output.rstrip().endswith('4 episodes')


def test_run_checks_the_env_only_of_the_treatments_it_runs(tmp_path, monkeypatch):
    monkeypatch.delenv('NASMA_TEST_UNSET', raising=False)
    path = tmp_path / 'env-check.yaml'
    external = {'name': 'outside', 'agent': 'external', 'command': ['true'], 'env': {'K': 'env:NASMA_TEST_UNSET'}}
    path.write_text(json.dumps({'scenarios': ['false-alarm'], 'treatments': ['native', external]}))
    monkeypatch.setattr(experiment, 'run', lambda *a, **k: [])
    assert cli.invoke(app, ['run', str(path), '-t', 'native']).exit_code == 0
    refused = cli.invoke(app, ['run', str(path), '-t', 'outside'])
    assert refused.exit_code == 2 and 'env without a value' in refused.output


def test_plan_warns_about_a_pace_below_one_off_the_simulator(tmp_path):
    path = tmp_path / 'paced.yaml'
    path.write_text(json.dumps({'scenarios': ['false-alarm'], 'backend': {'kind': 'mininet'}, 'pace': 0.5}))
    result = cli.invoke(app, ['plan', str(path)])
    assert result.exit_code == 0 and 'pace 0.5 is meant for the simulator, not mininet' in result.output
