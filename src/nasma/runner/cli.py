"""The command line: plan, run, admit, report, doctor, clean, list."""

import asyncio
import json
import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated, Literal

import pydantic
import typer
import yaml

from ..agents.teams import resolve as resolve_treatment
from ..environment import backends
from ..environment.faults import KINDS, TAXONOMY
from ..environment.operations import OPERATIONS
from ..environment.workloads import KINDS as WORKLOADS
from ..telemetry import report as reporting
from . import admission, experiment, roster
from .config import Experiment, load_experiment, missing_env, missing_key, plan, problems, skipped
from .episode import unmet


def _experiments_dir() -> Path | None:
    """configs/experiments/ in the current directory or a parent, else in the checkout this code runs from."""
    here = Path.cwd()
    for root in (here, *here.parents, Path(__file__).resolve().parents[3]):
        if (root / 'configs' / 'experiments').is_dir():
            return root / 'configs' / 'experiments'
    return None


def _shown(path: Path) -> str:
    """A directory as the user would type it: relative to the current directory when it is below it."""
    try:
        return f'{path.relative_to(Path.cwd())}/'
    except ValueError:
        return f'{path}/'


EXPERIMENTS = _experiments_dir()
_NAMES = sorted(p.stem for p in EXPERIMENTS.glob('*.y*ml')) if EXPERIMENTS else []

app = typer.Typer(
    no_args_is_help=True,
    add_completion=False,
    rich_markup_mode='rich',
    help='Network assurance experiments with agents.',
    epilog=(
        '[bold]Examples[/bold]\n\b\n'
        '  nasma run oracle-sim            run every scenario on the simulator\n'
        '  nasma plan oracle-mininet       show the episodes of an experiment\n'
        '  nasma doctor --backend sim      check what this machine can run\n'
        '  nasma report runs/oracle-sim    tabulate recovery, timing and cost\n\n'
        'An experiment is a file in configs/experiments/, named without .yaml. '
        'Mininet needs Linux and root: run it through scripts/dev.'
    ),
)

ExperimentFile = Annotated[
    str,
    typer.Argument(
        metavar='EXPERIMENT',
        help='a name in configs/experiments/, such as oracle-sim, or a path to a YAML file',
        show_default=False,
    ),
]
Only = Annotated[list[str] | None, typer.Option('--scenario', '-s', help='only these scenarios (repeatable)')]
OnlyTreatment = Annotated[list[str] | None, typer.Option('--treatment', '-t', help='only these treatments')]


def _version(show: bool) -> None:
    if show:
        from .. import __version__

        typer.echo(f'nasma {__version__}')
        raise typer.Exit()


@app.callback()
def main(
    version: Annotated[
        bool, typer.Option('--version', callback=_version, is_eager=True, help='Show the version and exit.')
    ] = False,
) -> None:
    """Network assurance experiments with agents."""


def _choices(names: list[str]) -> str:
    """Names in aligned columns, as an error's list of choices."""
    width = max(map(len, names)) + 4
    per_row = max(1, 72 // width)
    rows = [names[i : i + per_row] for i in range(0, len(names), per_row)]
    return '\n'.join('  ' + ''.join(n.ljust(width) for n in row).rstrip() for row in rows)


def _experiments_epilog() -> str | None:
    """The experiments to choose from, for the help of a command that takes one."""
    if EXPERIMENTS is None or not _NAMES:
        return None
    return f'[bold]Experiments[/bold] in {_shown(EXPERIMENTS)}\n\b\n' + _choices(_NAMES)


def _experiment_file(given: str) -> Path:
    """Resolve an experiment by name or path; fail as an invalid EXPERIMENT otherwise."""
    path = Path(given)
    if path.suffix in ('.yaml', '.yml') or len(path.parts) > 1:  # a path: say what is wrong with it
        if path.is_file():
            return path
        problem = f'{given!r} is a directory, not a file.' if path.is_dir() else f'File {given!r} does not exist.'
        raise typer.BadParameter(problem, param_hint="'EXPERIMENT'")
    if EXPERIMENTS is not None:
        for candidate in (EXPERIMENTS / f'{given}.yaml', EXPERIMENTS / f'{given}.yml'):
            if candidate.is_file():
                return candidate
    if path.is_file():
        return path
    if path.is_dir():
        raise typer.BadParameter(f'{given!r} is a directory, not a file.', param_hint="'EXPERIMENT'")
    hint = (
        f'\n\nChoose from {_shown(EXPERIMENTS)}:\n{_choices(_NAMES)}'
        if EXPERIMENTS is not None and _NAMES
        else '\n\nNo configs/experiments/ found here: pass the path to an experiment YAML file.'
    )
    raise typer.BadParameter(f'no experiment named {given!r}.{hint}', param_hint="'EXPERIMENT'")


@contextmanager
def _config_errors(hint: str = "'EXPERIMENT'") -> Iterator[None]:
    """A mistake in the experiment or the files it names: one line saying what, not a traceback."""
    try:
        yield
    except pydantic.ValidationError as exc:
        raise typer.BadParameter(f'{exc.title}: {problems(exc)}', param_hint=hint) from None
    except (ValueError, FileNotFoundError, yaml.YAMLError) as exc:
        message = ' '.join(str(exc).split())
        if isinstance(exc, FileNotFoundError) and '.local' in message:
            message += '; import it first, see docs/guides/netfaultbed.md'
        raise typer.BadParameter(message, param_hint=hint) from None


def _warn_pace(exp: Experiment) -> None:
    if exp.pace < 1 and exp.backend.kind != 'sim':
        typer.echo(f'warning: pace {exp.pace} is meant for the simulator, not {exp.backend.kind}', err=True)


def _load_integrations() -> None:
    """Load plugins (integrations) declared under the ``nasma.plugins`` entry point; each registers itself."""
    from importlib.metadata import entry_points

    for entry in entry_points(group='nasma.plugins'):
        try:
            entry.load()()
        except ImportError as exc:  # an integration whose optional dependencies are not installed
            typer.echo(f'(plugin {entry.name} not loaded: {exc})', err=True)


@app.command('plan', no_args_is_help=True, epilog=_experiments_epilog())
def plan_command(file: ExperimentFile, scenario: Only = None, treatment: OnlyTreatment = None) -> None:
    """Show the episodes an experiment expands into, and what the backend cannot run here."""
    path = _experiment_file(file)
    _load_integrations()
    with _config_errors():
        exp, paths = load_experiment(path)
        episodes = plan(exp, paths, only_scenarios=scenario, only_treatments=treatment)
        _warn_pace(exp)
        backend = backends.create(exp.backend.kind, control=exp.backend.control, **exp.backend.options)
    for e in episodes:
        missing = unmet(e, backend)
        note = f'   UNSUPPORTED HERE: {"; ".join(f"{k}: {v}" for k, v in missing.items())}' if missing else ''
        typer.echo(f'{e.id}{note}')
    for name, why in skipped(exp, paths).items():
        typer.echo(f'skip {name}: {why}')
    if in_teams := [e for e in episodes if e.teams is not None]:
        members = roster.build('teams', in_teams[0].teams, in_teams[0].topology)
        using = ', '.join(dict.fromkeys(e.treatment.name for e in in_teams))
        typer.echo(f'teams ({using}): {len(members)} agents')
        width = max(len(m.id) for m in members)
        for m in members:
            typer.echo(f'  {m.id:<{width}}  {m.describe()}')
    typer.echo(f'{len(episodes)} episode{"" if len(episodes) == 1 else "s"}')


@app.command(no_args_is_help=True, epilog=_experiments_epilog())
def run(
    file: ExperimentFile,
    scenario: Only = None,
    treatment: OnlyTreatment = None,
    output: Annotated[
        Path | None, typer.Option(help="results go to OUTPUT/<experiment>/, not the experiment's own")
    ] = None,
    worker: Annotated[
        str | None, typer.Option(help='a label for this run: before each line it prints, and in each summary')
    ] = None,
) -> None:
    """Run an experiment's episodes, skipping those already done or running in another worker.

    To run an episode again, delete its directory, or use another --output.
    """
    path = _experiment_file(file)
    _load_integrations()
    with _config_errors():
        exp, paths = load_experiment(path)
        episodes = plan(exp, paths, only_scenarios=scenario, only_treatments=treatment)  # config mistakes first
        _warn_pace(exp)
        backends.create(exp.backend.kind, control=exp.backend.control, **exp.backend.options)
        for m in {e.model.name: e.model for e in episodes}.values():  # only what this run will use
            if reference := missing_key(m):
                raise typer.BadParameter(f'model {m.name}: no API key ({reference})')
        for t in {e.treatment.name: e.treatment for e in episodes}.values():
            if missing := missing_env(t):
                raise typer.BadParameter(f'treatment {t.name}: env without a value: {", ".join(missing)}')
    if output:
        exp = exp.model_copy(update={'output': str(output)})
    say = (lambda line: typer.echo(f'[{worker}] {line}')) if worker else typer.echo
    results = experiment.run(
        exp,
        paths,
        only_scenarios=scenario,
        only_treatments=treatment,
        worker=worker,
        report=say,
    )
    rows = reporting.table(results)
    if rows:
        for line in reporting.render(rows).splitlines():
            say(line)


@app.command(no_args_is_help=True, epilog=_experiments_epilog())
def admit(
    file: ExperimentFile,
    scenario: Only = None,
    repeats: Annotated[int, typer.Option(help='fresh environments per scenario')] = 2,
    output: Annotated[
        Path | None, typer.Option(help="event logs go to OUTPUT/<experiment>/admission/, not the experiment's own")
    ] = None,
    report_json: Annotated[Path | None, typer.Option('--json', help='also write the report to this JSON file')] = None,
) -> None:
    """Check that each scenario breaks the service and that the owners' own tools repair it."""
    path = _experiment_file(file)
    _load_integrations()
    with _config_errors():
        exp, paths = load_experiment(path)
        plans = admission.planned(exp, paths, repeats, only_scenarios=scenario)
    log_dir = Path(output or exp.output) / exp.name / 'admission'
    result = asyncio.run(admission.admit(plans, repeats, log_dir, report=typer.echo))
    if report_json:
        report_json.write_text(json.dumps(result, indent=2) + '\n')
    for name, r in result.items():
        typer.echo(
            f'{name}: {"admitted" if r["admitted"] else "NOT admitted"}'
            + (f' (skipped: {r["skipped"]})' if r.get('skipped') else '')
        )
        for reason in r.get('reasons', []):
            typer.echo(f'  - {reason}')
        for note in r.get('notes', []):
            typer.echo(f'  note: {note}')
    if not all(r['admitted'] or r.get('skipped') for r in result.values()):
        raise typer.Exit(1)


@app.command()
def report(
    directory: Annotated[
        Path,
        typer.Argument(
            exists=True,
            file_okay=False,
            help='reads every episode summary under it, such as runs/ or runs/<experiment>',
        ),
    ],
    by: Annotated[
        str, typer.Option(help=f'comma-separated grouping, from: {", ".join(reporting.GROUP_KEYS)}')
    ] = ','.join(reporting.DEFAULT_BY),
    rescore: Annotated[
        bool,
        typer.Option(
            help='recompute summaries and results.jsonl from events first; the first rescore keeps the files as '
            'they were scored as summary.original.json and results.original.jsonl'
        ),
    ] = False,
) -> None:
    """Recovery, timing and cost tables over a run directory, one row per experiment and cell by default.

    Episodes not in their experiment's current plan (`planned` in experiment.json) are left out and
    counted below the table. For intervals and paired comparisons, use scripts/analyze.py.
    """
    keys = tuple(by.split(','))
    try:
        reporting.check_keys(keys)
    except ValueError as e:
        raise typer.BadParameter(str(e), param_hint="'--by'") from None
    if rescore:
        if experiment.commit() is None:
            typer.echo(
                'warning: the code commit is unknown, so the summaries will not say what rescored them', err=True
            )
        experiment.rescore(directory, report=typer.echo)
    summaries, outside = reporting.load_planned(directory)
    typer.echo(reporting.render(reporting.table(summaries, keys)))
    if outside:
        typer.echo(
            f"left out {len(outside)} episode{'' if len(outside) == 1 else 's'} not in their experiment's current plan"
        )
    if note := reporting.stale_note(summaries):
        typer.echo(note)


@app.command()
def doctor(
    backend: Annotated[
        str | None, typer.Option(help='backend to check (mininet unless an experiment names its own)')
    ] = None,
    file: Annotated[
        str | None,
        typer.Option('--experiment', '-e', help='also check this experiment (a name or a path), on its backend'),
    ] = None,
) -> None:
    """Check readiness: the backend, what it can do here, and the experiment's needs."""
    _load_integrations()
    options: dict = {}
    exp = None
    episodes = []
    if file:
        if backend:
            raise typer.BadParameter(
                'an experiment is checked on its own backend; pass --backend or --experiment, not both',
                param_hint="'--backend'",
            )
        path = _experiment_file(file)
        with _config_errors("'--experiment'"):
            exp, paths = load_experiment(path)
            episodes = plan(exp, paths)
        backend, options = exp.backend.kind, {'control': exp.backend.control, **exp.backend.options}
    backend = backend or 'mininet'
    with _config_errors("'--backend'"):
        b = backends.create(backend, **options)
    rows: list[tuple[str, str, str]] = []
    for check in asyncio.run(b.doctor()):
        rows.append((check.name, 'ok' if check.ok else ('failed' if check.required else 'warning'), check.detail))
    backend_failed = any(status == 'failed' for _, status, _ in rows)
    if exp is not None:
        for m in exp.models:
            if m.provider not in ('oracle', 'noop'):
                reference = missing_key(m)
                detail = f'key missing ({reference})' if reference else 'key found or not needed'
                rows.append((f'model {m.name}', 'failed' if reference else 'ok', detail))
        for t in map(resolve_treatment, exp.treatments):
            if t.env:
                missing = missing_env(t)
                detail = f'env without a value: {", ".join(missing)}' if missing else 'env found'
                rows.append((f'treatment {t.name}', 'failed' if missing else 'ok', detail))
    width = max(len(name) for name, _, _ in [*rows, ('unavailable', '', '')]) + 2
    for name, status, detail in rows:
        typer.echo(f'  {name:<{width}}{_status(status)}{" " * (9 - len(status))}{detail}')

    caps = b.capabilities()
    typer.echo(f'\n  {"backend":<{width}}{backend}, {len(caps.operations)} operations')
    typer.echo(f'  {"features":<{width}}{", ".join(sorted(caps.features)) or "none"}')
    for i, (name, why) in enumerate(sorted(caps.missing.items())):
        typer.echo(f'  {"unavailable" if i == 0 else "":<{width}}{name}: {why}')
    if exp is not None:
        cannot: dict[str, dict[str, str]] = {}
        for e in episodes:
            if missing := unmet(e, b):
                cannot.setdefault(e.scenario.name, {}).update(missing)
        for i, (name, missing) in enumerate(sorted(cannot.items())):
            reasons = '; '.join(f'{k}: {v}' for k, v in sorted(missing.items()))
            typer.echo(f'  {"cannot run" if i == 0 else "":<{width}}{name} ({reasons})')

    failed = sum(status == 'failed' for _, status, _ in rows)
    if not failed:
        typer.echo(f'\nReady: every required check is {_status("ok")}.')
        return
    typer.echo(f'\nNot ready: {failed} required {"check" if failed == 1 else "checks"} {_status("failed")}.')
    if backend == 'mininet' and backend_failed:
        typer.echo('Mininet needs Linux and root. Check it in the dev container:')
        typer.echo(f'  scripts/dev python -m nasma doctor{f" -e {file}" if file else ""}')
        if not file:
            typer.echo('or check the simulator here:\n  nasma doctor --backend sim')
    raise typer.Exit(1)


_TONES = {'ok': 'green', 'failed': 'red', 'warning': 'yellow'}


def _status(word: str) -> str:
    """A status word in the terminal's own green, red or yellow; plain under NO_COLOR or when piped."""
    return word if os.environ.get('NO_COLOR') else typer.style(word, fg=_TONES[word])


@app.command()
def clean(backend: Annotated[str, typer.Option(help='backend to clean')] = 'mininet') -> None:
    """Remove what a killed run left behind."""
    _load_integrations()
    left = asyncio.run(backends.create(backend).clean())
    typer.echo(f'Nothing left behind by {backend}.' if not left else f'Could not remove: {left}')
    if left:
        raise typer.Exit(1)


@app.command('list')
def list_command(
    what: Annotated[
        Literal['operations', 'faults', 'workloads', 'backends'], typer.Argument(metavar='WHAT', show_default=False)
    ],
) -> None:
    """List the vocabulary: operations, fault kinds, workloads, backends."""
    _load_integrations()
    if what == 'operations':
        for s in OPERATIONS.values():
            tags = ', '.join(sorted(s.toolsets)) + (f'; needs {", ".join(sorted(s.requires))}' if s.requires else '')
            typer.echo(f'{s.name:<18} {"write" if s.writes else "read "}  {s.description}  [{tags}]')
    elif what == 'faults':
        for k in KINDS.values():
            typer.echo(f'{k.name:<20} {k.description}  (targets {k.targets}; classes: {", ".join(k.taxonomy)})')
        typer.echo('\ntaxonomy: ' + ', '.join(f'{c} -> {k}' for c, k in sorted(TAXONOMY.items())))
    elif what == 'workloads':
        for name, cls in WORKLOADS.items():
            typer.echo(f'{name:<10} needs {", ".join(sorted(cls.requires))}')
    else:
        typer.echo('\n'.join(sorted(backends.BACKENDS)))
