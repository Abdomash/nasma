"""Configuration: experiments, scenarios, and how they resolve into episodes.

An experiment names a topology, scenarios, treatments, models, a backend and a
budget. Scenarios and topologies are files found by name under the configs
directory (``configs/scenarios/<name>.yaml``, ``configs/topologies/<name>.yaml``).
Every model is strict: unknown keys are errors.

Secrets appear only as references (``env:OPENAI_API_KEY``), resolved from the
environment or a ``.env`` file at run time and never written anywhere.

``plan`` expands an experiment into episodes with deterministic ids: the same
configuration always gives the same ids, which is what makes resuming safe.
"""

import hashlib
import itertools
import json
import os
import re
from pathlib import Path
from typing import Any, Literal

import yaml
from dotenv import dotenv_values
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_serializer,
    field_validator,
    model_validator,
)

from ..agents import monitors as detectors
from ..agents.models import ModelSpec
from ..agents.teams import Team, Treatment, recorded_env
from ..agents.teams import resolve as resolve_treatment
from ..environment import backends, sensors, workloads
from ..environment import topology as topo
from ..environment.access import Limits
from ..environment.backends import Control
from ..environment.faults import (
    BaselineRule,
    FaultSpec,
    baseline_conflicts,
    parse_params,
    substitute,
    variables,
)
from ..environment.workloads import WorkloadSpec
from . import roster
from . import triggers as trigger_kinds
from .prices import FetchedPrices


class Strict(BaseModel):
    model_config = ConfigDict(extra='forbid')


# ---- scenarios -----------------------------------------------------------------------------
class TriggerSpec(BaseModel):
    model_config = ConfigDict(extra='allow')
    kind: str = Field(default='rule', description='rule (the default), ticket, alert, escalate, or a registered kind')

    @model_validator(mode='before')
    @classmethod
    def _unquoted_on(cls, data: Any) -> Any:
        """YAML reads an unquoted ``on:`` key as true, so ``{on: fault}`` is written as it is documented."""
        if isinstance(data, dict) and any(k is True for k in data):
            data = {'on' if k is True else k: v for k, v in data.items()}
        return data

    @property
    def params(self) -> dict[str, Any]:
        return dict(self.model_extra or {})


def _one_trigger(data: Any) -> Any:
    """Configs from before ``triggers:`` name a single ``trigger:``."""
    if isinstance(data, dict) and 'trigger' in data:
        data = dict(data)
        old = data.pop('trigger')
        if old is not None:
            if 'triggers' in data:
                raise ValueError('give triggers: or the older trigger:, not both')
            if 'kind' not in old:
                raise ValueError('trigger: needs a kind')
            data['triggers'] = [old]
    return data


class SensorSpec(BaseModel):
    model_config = ConfigDict(extra='allow')
    kind: str


class MonitorSpec(Strict):
    org: str = Field(description='the organization whose authority the sensors read under')
    detector: dict[str, Any] = Field(
        default_factory=lambda: {'kind': 'threshold'}, description="kind plus the detector's parameters"
    )
    sensors: list[SensorSpec] = Field(default_factory=list, description="each: kind plus the sensor's parameters")
    notify: str | None = Field(
        default=None, description='only org itself: alerts go to the organization that raised them'
    )
    warmup_s: float = Field(
        default=0, ge=0, description='readings before the faults are injected (detectors learn normal)'
    )
    cooldown_s: float = Field(default=30, ge=0, description='at most one alert per this many seconds')


class Scenario(Strict):
    name: str = Field(description='defaults to the file name')
    description: str = ''
    topology: str | list[str] | None = Field(
        default=None, description='the topology it names nodes of (or several alike); experiments on others skip it'
    )
    control: Literal['standalone', 'onos'] | None = Field(default=None, description='required control mode, if any')
    triggers: list[TriggerSpec] = Field(
        min_length=1, description='how work reaches the agents; each: kind plus its parameters'
    )
    faults: list[FaultSpec] = Field(
        default_factory=list, description='injected once the agents are on call, or at at_s'
    )
    workloads: list[WorkloadSpec] = Field(
        default_factory=lambda: [WorkloadSpec(kind='orders')],
        min_length=1,
        description='customer traffic (default: orders)',
    )
    monitors: list[MonitorSpec] = Field(default_factory=list, description='sensors and detectors raising alerts')
    baseline_rules: list[BaselineRule] = Field(
        default_factory=list,
        description='flow and firewall rules the nodes hold before any fault, which a fault must be told apart from',
    )
    expect_break: bool = Field(
        default=True, description='with faults: the workloads must fail (unless the agents repair the faults first)'
    )

    @model_validator(mode='before')
    @classmethod
    def older_trigger(cls, data: Any) -> Any:
        return _one_trigger(data)

    @property
    def reports_break(self) -> bool:
        """Whether ``workload.broken`` goes out: after a break the runner waits for, or at once in a control."""
        return not self.faults or (self.expect_break and any(f.at_s is None for f in self.faults))

    @model_validator(mode='after')
    def _durations_need_a_time(self) -> 'Scenario':
        for f in self.faults:
            if f.duration_s is not None and f.at_s is None:
                raise ValueError(f'fault {f.kind}: duration_s needs at_s (faults without at_s stay until repaired)')
        return self


# ---- experiments --------------------------------------------------------------------------
class BackendSpec(Strict):
    kind: str = Field(default='mininet', description='mininet, sim, or a backend an integration registers')
    control: Control = Field(default_factory=Control, description='how switches are controlled')
    options: dict[str, Any] = Field(default_factory=dict, description="the backend's own options (below)")


class Budget(Strict):
    mode: Literal['per_agent', 'shared'] = Field(
        default='per_agent',
        description='per_agent: each agent gets model_calls and tokens of its own, and stops alone when it has '
        'spent them; shared: all agents of an episode draw on one budget, and it stops them all',
    )
    model_calls: int = Field(default=40, ge=1, description='model calls, per agent or shared (mode)')
    tokens: int | None = Field(
        default=600_000,
        gt=0,
        description='prompt plus completion tokens, per agent or shared (mode); checked before each call, '
        'so the call in flight can take the total past it',
    )
    deadline_s: float = Field(
        default=900,
        gt=0,
        description='seconds from when the agents go on call (just before the faults) until they stop',
    )
    tail_s: float = Field(
        default=14,
        ge=0,
        description='keep measuring this long after the agents stop; only samples completed by the deadline are scored',
    )
    grace_s: float = Field(default=120, ge=0, description='hard stop this long after the deadline')


class Experiment(Strict):
    name: str = Field(description='defaults to the file name; names the output directory')
    description: str = ''
    topology: str = Field(default='small-tree', description='a file in configs/topologies/')
    scenarios: list[str] | Literal['all'] = Field(
        default='all', description='names in configs/scenarios/, paths to scenario files, or all'
    )
    treatments: list[str | dict[str, Any]] = Field(
        default_factory=lambda: ['native', 'independent', 'a2a'], description='presets or treatment mappings'
    )
    teams: dict[str, Team] | str | None = Field(
        default=None,
        description="each organization's team, for treatments with agents: teams: a mapping from organization "
        'to its team, per_node (an agent on every node), or a file in configs/teams/ by name',
    )
    models: list[ModelSpec] = Field(
        default_factory=lambda: [ModelSpec(name='oracle', provider='oracle')], description='default: the oracle'
    )
    repeats: int = Field(default=1, ge=1, description='episodes per scenario, treatment and model')
    max_attempts: int = Field(
        default=3,
        ge=1,
        description='runs of an episode that ends invalid (an outage, a failed setup) before it is left so',
    )
    max_consecutive_invalid: int | None = Field(
        default=5,
        ge=1,
        description='a worker stops after this many episodes in a row end invalid by a failed setup, a runner '
        'error, a model error or no model response, so that other workers take its episodes; null: never',
    )
    seed: int = Field(default=0, description="root seed; every episode's seed derives from it")
    backend: BackendSpec = Field(default_factory=BackendSpec)
    integrations: dict[str, dict[str, Any]] = Field(
        default_factory=dict,
        description='one block per integration plugin, which reads only its own, e.g. {agennet: {settings: ...}}',
    )
    budget: Budget = Field(default_factory=Budget)
    limits: Limits = Field(default_factory=Limits)
    workloads: list[WorkloadSpec] | None = Field(
        default=None,
        min_length=1,
        description="replaces every scenario's workloads (the same traffic in every scenario)",
    )
    monitors: list[MonitorSpec] | str | None = Field(
        default=None,
        description="added to every scenario's own monitors: a list, or a file in configs/monitoring/ by name",
    )
    triggers: list[TriggerSpec] | None = Field(
        default=None, min_length=1, description="replaces every scenario's triggers, e.g. [{kind: alert, quiet_s: 45}]"
    )
    output: str = Field(default='runs', description='results go to <output>/<name>/')
    pace: float = Field(
        default=1.0,
        gt=0,
        le=1,
        description='below 1 compresses fault, workload, monitor, trigger and tail timing, not deadline_s or '
        'grace_s; simulator only',
    )

    @model_validator(mode='before')
    @classmethod
    def older_trigger(cls, data: Any) -> Any:
        return _one_trigger(data)

    @field_serializer('treatments', when_used='json')
    def _recorded_treatments(self, treatments: list[str | dict[str, Any]]) -> list[str | dict[str, Any]]:
        # experiment.json keeps the mappings as written, so it leaves out literal credentials as plan.json does
        return [
            {**t, 'env': recorded_env(t['env'])} if isinstance(t, dict) and isinstance(t.get('env'), dict) else t
            for t in treatments
        ]

    @field_validator('name')
    @classmethod
    def _name(cls, value: str) -> str:
        if not re.fullmatch(r'[A-Za-z0-9_.-]+', value):
            raise ValueError('name may contain letters, digits, _ . - only')
        return value


# ---- locating files ---------------------------------------------------------------------------
class Paths:
    """Where configs live: the directory holding topologies/, scenarios/ and experiments/."""

    def __init__(self, root: Path):
        self.root = root

    @classmethod
    def for_file(cls, path: Path) -> 'Paths':
        path = path.resolve()
        for parent in path.parents:
            if (parent / 'scenarios').is_dir() and (parent / 'topologies').is_dir():
                return cls(parent)
        return cls(Path.cwd() / 'configs')

    def topology(self, name: str) -> topo.Topology:
        return topo.load(topo.find(name, [self.root / 'topologies']))

    def monitors(self, name: str) -> list[MonitorSpec]:
        path = Path(name) if name.endswith(('.yaml', '.yml')) else self.root / 'monitoring' / f'{name}.yaml'
        if not path.exists():
            raise FileNotFoundError(f'no monitoring profile {name!r} ({path})')
        raw = yaml.safe_load(path.read_text()) or {}
        return [MonitorSpec.model_validate(m) for m in raw.get('monitors') or []]

    def teams(self, name: str) -> dict[str, Team]:
        path = Path(name) if name.endswith(('.yaml', '.yml')) else self.root / 'teams' / f'{name}.yaml'
        if not path.exists():
            raise FileNotFoundError(f'no teams {name!r} ({path})')
        raw = yaml.safe_load(path.read_text())
        if not isinstance(raw, dict):
            raise ValueError(f'teams {name!r}: expected a mapping from organization to its team')
        return {str(org): Team.model_validate(team) for org, team in raw.items()}

    def scenario_names(self) -> list[str]:
        return sorted(p.stem for p in (self.root / 'scenarios').glob('*.yaml'))

    def scenario(self, name: str) -> Scenario:
        path = Path(name) if name.endswith(('.yaml', '.yml')) else self.root / 'scenarios' / f'{name}.yaml'
        if not path.exists() and not path.is_absolute():
            path = self.root.parent / name  # a path from the checkout root, as the study-misleading-* give
        if not path.exists():
            raise FileNotFoundError(f'no scenario {name!r} ({path})')
        raw = yaml.safe_load(path.read_text())
        raw.setdefault('name', path.stem)
        try:
            return Scenario.model_validate(raw)
        except ValidationError as exc:
            raise ValueError(f'scenario {name}: {problems(exc)}') from None


def problems(exc: ValidationError) -> str:
    """A validation error on one line: each field's path and what is wrong with it."""
    return '; '.join(f'{".".join(map(str, e["loc"])) or "(top level)"}: {e["msg"]}' for e in exc.errors())


def load_experiment(path: Path) -> tuple[Experiment, Paths]:
    raw = yaml.safe_load(path.read_text())
    raw.setdefault('name', path.stem)
    return Experiment.model_validate(raw), Paths.for_file(path)


# ---- secrets ------------------------------------------------------------------------------------
def dotenv(start: Path | None = None) -> dict[str, str]:
    """Variables from the nearest .env (without overriding the environment)."""
    here = (start or Path.cwd()).resolve()
    for directory in (here, *here.parents):
        path = directory / '.env'
        if path.is_file():
            return {k: v for k, v in dotenv_values(path).items() if v is not None}
    return {}


def secret(reference: str | None, default_env: str | None = None) -> str | None:
    """Resolve ``env:NAME``; a bare value is refused so keys never sit in config files."""
    if reference is None:
        if default_env is None:
            return None
        reference = f'env:{default_env}'
    if not reference.startswith('env:'):
        raise ValueError('secrets must be references like env:OPENAI_API_KEY, not values')
    name = reference.removeprefix('env:')
    return os.environ.get(name) or dotenv().get(name)


def missing_key(model: ModelSpec) -> str | None:
    """The key reference a model needs but cannot find; a local endpoint (explicit base_url) needs none."""
    if model.provider in ('oracle', 'noop') or (model.provider == 'openai' and model.base_url and not model.api_key):
        return None
    reference = model.api_key or ('env:ANTHROPIC_API_KEY' if model.provider == 'anthropic' else 'env:OPENAI_API_KEY')
    return None if secret(reference) else reference


def missing_env(treatment: Treatment) -> list[str]:
    """The ``env:NAME`` references of an external treatment's env that find no value."""
    return [f'{k} ({v})' for k, v in treatment.env.items() if v.startswith('env:') and not secret(v)]


def setting(name: str, default: str | None = None) -> str | None:
    return os.environ.get(name) or dotenv().get(name) or default


# ---- planning ------------------------------------------------------------------------------------
class EpisodePlan(Strict):
    id: str
    experiment: str
    scenario: Scenario
    topology: topo.Topology
    treatment: Treatment
    teams: dict[str, Team] | None = Field(
        default=None, description="the experiment's teams, if the treatment uses them"
    )
    model: ModelSpec
    repeat: int
    seed: int
    workload_seed: int = Field(default=0, description='same for every treatment and model of a scenario and repeat')
    backend: BackendSpec
    integrations: dict[str, dict[str, Any]] = Field(default_factory=dict)
    budget: Budget
    limits: Limits
    pace: float = 1.0
    fetched_prices: FetchedPrices | None = Field(
        default=None, description='where and when the run fetched the prices written as openrouter'
    )


def _slug(text: str) -> str:
    return re.sub(r'[^A-Za-z0-9_.-]+', '-', text).strip('-')


def apply_overrides(scenario: Scenario, experiment: Experiment, paths: Paths) -> Scenario:
    """The scenario with the experiment's workloads and triggers in place of its own, and its monitors added."""
    update: dict[str, Any] = {}
    if experiment.workloads is not None:
        update['workloads'] = experiment.workloads
    if experiment.monitors is not None:
        monitors = experiment.monitors
        added = paths.monitors(monitors) if isinstance(monitors, str) else monitors
        update['monitors'] = [*scenario.monitors, *added]  # the scenario's own, e.g. a false alarm's, stay
    if experiment.triggers is not None:
        update['triggers'] = experiment.triggers
    return scenario.model_copy(update=update) if update else scenario


def teams_of(experiment: Experiment, paths: Paths, topology: topo.Topology) -> dict[str, Team] | None:
    """The experiment's teams written out (a preset expanded, a file read), or ValueError if they do not fit."""
    teams = experiment.teams
    if teams is None:
        return None
    if isinstance(teams, str):
        teams = roster.per_node(topology) if teams == 'per_node' else paths.teams(teams)
    if not teams:  # a treatment using them would be one agent per organization under another name
        raise ValueError(f'teams: no organization of {topology.name} gets a team')
    try:
        roster.build('teams', teams, topology)
    except ValueError as exc:
        raise ValueError(f'teams: {exc}') from None
    return teams


def check_commands(treatment: Treatment, teams: dict[str, Any] | None, topology: topo.Topology) -> None:
    """Refuse commands for an organization the topology does not have, and an agent left without a command."""
    if treatment.agent != 'external':
        return
    orgs = {m.org for m in roster.build(treatment.agents, teams if treatment.agents == 'teams' else None, topology)}
    if unknown := sorted(set(treatment.commands) - orgs):
        raise ValueError(
            f'treatment {treatment.name}: commands for {", ".join(unknown)}, not an organization with an agent '
            f'in {topology.name} ({", ".join(sorted(orgs))})'
        )
    if not treatment.command and (bare := sorted(orgs - set(treatment.commands))):
        raise ValueError(f'treatment {treatment.name}: no command for {", ".join(bare)}, and no command for the rest')


def plan(
    experiment: Experiment,
    paths: Paths,
    *,
    only_scenarios: list[str] | None = None,
    only_treatments: list[str] | None = None,
) -> list[EpisodePlan]:
    given = scenario_files(experiment, paths)
    if only_scenarios:
        wanted = set(only_scenarios)
        if unknown := sorted(wanted - set(given) - set(given.values())):
            raise ValueError(f'not in this experiment: {", ".join(unknown)}; it has {", ".join(given)}')
        given = {n: f for n, f in given.items() if n in wanted or f in wanted}  # by short name or as written
    treatments = [resolve_treatment(t) for t in experiment.treatments]
    if only_treatments:
        if unknown := sorted(set(only_treatments) - {t.name for t in treatments}):
            raise ValueError(f'not in this experiment: {", ".join(unknown)}')
        treatments = [t for t in treatments if t.name in only_treatments]
    topology = paths.topology(experiment.topology)
    check_loops(topology, experiment.backend.control.kind)
    teams = teams_of(experiment, paths, topology)
    if teams is None and (needing := [t.name for t in treatments if t.agents == 'teams']):
        raise ValueError(f'treatment {needing[0]}: agents: teams needs teams in the experiment')
    for t in treatments:
        check_commands(t, teams, topology)
    out = []
    for (name, file), treatment, model, repeat in itertools.product(
        given.items(), treatments, experiment.models, range(experiment.repeats)
    ):
        scenario = apply_overrides(paths.scenario(file), experiment, paths)
        if why_skipped(scenario, experiment, topology):
            continue  # reported by skipped()
        workload_seed = int(hashlib.sha256(f'{experiment.seed}:{name}:r{repeat}'.encode()).hexdigest()[:8], 16)
        check_scenario(scenario, experiment.backend, topology, seed=workload_seed)
        team = teams if treatment.agents == 'teams' else None
        fingerprint = json.dumps(
            {
                # an empty field added later stays out, so scenarios without it keep their ids
                'scenario': scenario.model_dump(exclude={'baseline_rules'} if not scenario.baseline_rules else None),
                'topology': topology.identity(),
                # without the external fields while empty, so treatments written before them keep their ids,
                # and without prices, as for models
                'treatment': treatment.model_dump(
                    exclude={
                        'price_usd_per_million_tokens',
                        *(k for k in ('commands', 'env') if not getattr(treatment, k)),
                    },
                ),
                # without prices: they change only what a call costs, so adding them reruns nothing; and
                # without retries at their default, so experiments written before them keep their ids
                'model': model.model_dump(
                    exclude={'price_usd_per_million_tokens', *(['max_retries'] if model.max_retries == 2 else [])}
                ),
                'backend': experiment.backend.model_dump(),
                # without mode when shared, so experiments written before per-agent budgets keep their ids
                'budget': experiment.budget.model_dump(
                    exclude={'mode'} if experiment.budget.mode == 'shared' else None
                ),
                'limits': experiment.limits.model_dump(),
                'seed': experiment.seed,
                'pace': experiment.pace,
                'repeat': repeat,
                # only when set, so experiments without integrations keep their ids
                **({'integrations': experiment.integrations} if experiment.integrations else {}),
                # only for a treatment that uses them: adding teams to an experiment renames no other episode
                **({'teams': {org: t.model_dump() for org, t in team.items()}} if team is not None else {}),
            },
            sort_keys=True,
            default=str,
        )
        digest = hashlib.sha256(fingerprint.encode()).hexdigest()[:8]
        episode_id = _slug(f'{name}--{treatment.name}--{model.name}--r{repeat}--{digest}')
        seed = int(hashlib.sha256(f'{experiment.seed}:{episode_id}'.encode()).hexdigest()[:8], 16)
        out.append(
            EpisodePlan(
                id=episode_id,
                experiment=experiment.name,
                scenario=scenario,
                topology=topology,
                treatment=treatment,
                teams=team,
                model=model,
                repeat=repeat,
                seed=seed,
                workload_seed=workload_seed,
                backend=experiment.backend,
                integrations=experiment.integrations,
                budget=experiment.budget,
                limits=experiment.limits,
                pace=experiment.pace,
            )
        )
    return out


def check_loops(topology: topo.Topology, control: str) -> None:
    """Refuse a topology with a loop under standalone control, on every backend.

    Standalone switches are plain learning switches with no spanning tree: on a loop, broadcasts
    circle forever (a broadcast storm on Mininet). The simulator would not show it, so it refuses too.
    """
    if control == 'standalone' and (link := topology.loop()):
        raise ValueError(
            f'topology {topology.name} has a loop (the link {link.a} - {link.b} closes one) and control is '
            'standalone: learning switches without a controller flood around a loop forever. '
            'Use backend.control.kind: onos, or a topology without loops.'
        )


def check_scenario(scenario: Scenario, backend: BackendSpec, topology: topo.Topology, seed: int = 0) -> None:
    """Raise ValueError for what would otherwise fail mid-episode.

    That is a trigger, fault, workload, sensor or the backend given a parameter it does not take, a
    monitor naming an organization the topology lacks or an unknown detector, a fault flow that
    shares a cookie or overlapping match with a baseline flow on its switch, with the cookies *seed* draws,
    and a trigger on a break in a scenario that waits for none.
    """
    for t in scenario.triggers:
        trigger_kinds.check(t.kind, t.params, topology)
        if not scenario.reports_break and trigger_kinds.event(t.kind, t.params) == 'break':
            raise ValueError(
                f'scenario {scenario.name}: trigger {t.kind} pages on a break, but the runner waits for none '
                '(expect_break: false, or every fault has at_s), so it would page no one'
            )
    backends.check(backend.kind, backend.options)
    names = variables(topology)
    try:
        for fault in scenario.faults:
            parse_params(fault.kind, substitute(fault.params, names))
        if clash := baseline_conflicts(scenario.faults, scenario.baseline_rules, topology, seed):
            raise ValueError('; '.join(clash))
        for workload in scenario.workloads:
            workloads.check(workload, topology)
        named = [w.name or w.kind for w in scenario.workloads]
        if twice := sorted({n for n in named if named.count(n) > 1}):
            raise ValueError(f'two workloads are named {twice[0]}; give each a name')
        for sensor in (s for m in scenario.monitors for s in m.sensors):
            sensors.check(sensor.kind, substitute(dict(sensor.model_extra or {}), names))
    except ValueError as exc:
        raise ValueError(f'scenario {scenario.name}: {exc}') from exc
    for m in scenario.monitors:
        try:
            if m.org not in topology.orgs:
                raise ValueError(f'no organization {m.org!r} in topology {topology.name}')
            if m.notify not in (None, m.org):  # each organization watches what it owns and alerts itself
                raise ValueError(f'notify: {m.notify} is another organization; alerts go only to {m.org}')
            detectors.create(m.detector)
        except (ValueError, KeyError, TypeError) as exc:
            raise ValueError(f'monitor {m.org}: {exc}') from None


def scenario_files(experiment: Experiment, paths: Paths) -> dict[str, str]:
    """The experiment's scenarios by short name (a path's file name without .yaml), each with how it was given."""
    given = paths.scenario_names() if experiment.scenarios == 'all' else list(experiment.scenarios)
    out: dict[str, str] = {}
    for entry in given:
        name = Path(entry).stem if entry.endswith(('.yaml', '.yml')) else entry
        if name in out:
            raise ValueError(f'two scenarios are named {name}: {out[name]} and {entry}')
        out[name] = entry
    return out


def skipped(experiment: Experiment, paths: Paths) -> dict[str, str]:
    """Scenarios the experiment names that cannot run under its control mode, and why."""
    topology = paths.topology(experiment.topology)
    out = {}
    for name, file in scenario_files(experiment, paths).items():
        if why := why_skipped(paths.scenario(file), experiment, topology):
            out[name] = why
    return out


def why_skipped(scenario: Scenario, experiment: Experiment, topology: topo.Topology | None = None) -> str | None:
    if scenario.control and scenario.control != experiment.backend.control.kind:
        return f'needs control {scenario.control}'
    written_for = [scenario.topology] if isinstance(scenario.topology, str) else scenario.topology or []
    if written_for and experiment.topology not in written_for:
        return f'written for topology {", ".join(written_for)}'
    if topology is not None:
        names = variables(topology)
        for spec in scenario.faults:
            try:
                topology.select(topo.Selector.model_validate(substitute(spec.target.model_dump(), names)))
            except ValueError as exc:
                return f'a fault target does not fit topology {topology.name}: {exc}'
    # the experiment's triggers replace the scenario's: one that pages on a break skips a scenario that waits
    # for none, as a scenario's own such trigger is refused (check_scenario)
    if experiment.triggers is not None and not scenario.reports_break:
        for t in experiment.triggers:
            try:
                on_break = trigger_kinds.event(t.kind, t.params) == 'break'
            except ValueError:
                continue  # check_scenario says what is wrong with it
            if on_break:
                return f"waits for no break, and the experiment's trigger {t.kind} pages on one"
    return None
