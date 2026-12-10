"""Write the campus topologies' teams and monitoring profiles, one per size, from the topologies themselves.

uv run python scripts/campus_configs.py          # rewrite the campus teams and monitoring files
uv run python scripts/campus_configs.py --check  # fail if a written file differs from what the script would write

It writes configs/teams/campus-*.yaml and configs/monitoring/campus-*-noc.yaml.

A campus has one organization per building, so these files repeat one block per building: writing
them by hand for 20 buildings invites a typo. The tree variants have the same names, so they use the
same files. tests/unit/test_campus.py runs --check.
"""

import re
import sys
from collections import defaultdict
from pathlib import Path

from nasma.runner.config import Paths

ROOT = Path(__file__).resolve().parents[1]
CONFIGS = ROOT / 'configs'
SIZES = ('campus-10', 'campus-20')

TEAMS_HEAD = """\
# Teams for {name} (and {name}-tree), written by scripts/campus_configs.py: edit the script, not this file.
# Every building's IT group is a manager, which operates the building's distribution switches and its
# monitoring host, and one agent per floor, which operates that floor's access switches. The central
# network team is a manager with one agent per core switch. Managers have no access to their agents'
# nodes (the default, none): they ask the agent that operates one. The data-center team and the ISP
# keep one agent each.
"""

NOC_HEAD = """\
# What each organization of {name} (and {name}-tree) watches, written by scripts/campus_configs.py:
# edit the script, not this file. Each organization reads only what it owns, and its alerts go only to itself.
# - Every building probes the order service from its monitoring host and watches its own switches' ports.
#   Its port counters read {switches} switches, so they read every 10 s rather than every 2 s.
# - The central network team watches the core's ports: port_up, and a traffic-drop z-score. The core
#   carries every building, so its z-score divides by a spread of at least 20 packets per second
#   (floor): with threshold 4, a drop under 80 packets per second never alerts. Losing the order
#   service's few packets per second stays under that, and a blackhole toward the data center on the
#   core is invisible to it, while every building's probe sees it.
# - The data-center team watches its server: the order service up, and orders arriving (orders_ps from
#   /stats, which counts orders only: a requests_ps rule there would read 0 and alert all the time).
#   Orders come from two buildings, so losing one building's orders does not bring the rate under 0.1.
# - The ISP watches its hub's ports.
"""


def floor(label: str, node: str) -> int:
    """An access switch's floor, from the campus generator's label ('building NN floor F access switch')."""
    if match := re.search(r'\bfloor (\d+)\b', label):
        return int(match[1])
    raise ValueError(f'{node}: no floor in its label {label!r}; update floor() to the campus generator')


def teams(name: str) -> str:
    topology = Paths(CONFIGS).topology(name)
    out = [TEAMS_HEAD.format(name=name)]
    out.append('central:                       # the manager operates nothing itself')
    out.append('  agents:')
    out += [f'    - {{name: {c}, nodes: [{c}]}}' for c in topology.operated('central')]
    for org in topology.operating_orgs():
        if not org.startswith('bldg'):
            continue
        floors: dict[int, list[str]] = defaultdict(list)
        for node in topology.operated(org):
            s = topology.switches.get(node)
            if s is not None and s.role == 'access':
                floors[floor(s.label, node)].append(node)
        kept = [n for n in topology.operated(org) if n not in {a for f in floors.values() for a in f}]
        out.append(f'{org}:                        # the manager keeps {", ".join(kept)}')
        out.append('  agents:')
        out += [f'    - {{name: floor-{f}, nodes: [{", ".join(nodes)}]}}' for f, nodes in sorted(floors.items())]
    return '\n'.join(out) + '\n'


def noc(name: str) -> str:
    topology = Paths(CONFIGS).topology(name)
    bldgs = [o for o in topology.operating_orgs() if o.startswith('bldg')]
    (switches,) = {sum(n in topology.switches for n in topology.operated(o)) for o in bldgs}  # the same in each
    out = [NOC_HEAD.format(name=name, switches=switches), 'monitors:']
    out += [
        '  - org: isp',
        '    warmup_s: 40',
        '    sensors: [{kind: port_counters, every_s: 5}]                                  # isp1',
        '    detector: {kind: threshold, rules: [{metric: port_up, below: 1}]}',
        '  - org: central',
        '    warmup_s: 40',
        '    sensors: [{kind: port_counters, every_s: 2}]                                  # core1 core2',
        '    detector: {kind: threshold, rules: [{metric: port_up, below: 1}]}',
        '  - org: central',
        '    warmup_s: 40',
        '    sensors: [{kind: port_counters, every_s: 2}]',
        '    detector: {kind: zscore, metrics: [tx_pps], direction: drop, threshold: 4, for: 2, floor: 20}',
        '  - org: datacenter',
        '    warmup_s: 40',
        '    sensors:',
        "      - {kind: app_metrics, host: web, url: 'http://127.0.0.1:80/stats', every_s: 3}",
        '      - {kind: port_counters, every_s: 2}                                         # dc1',
        '    detector:',
        '      kind: threshold',
        '      rules: [{metric: app_up, below: 1, for: 2}, {metric: orders_ps, below: 0.1, for: 3},',
        '              {metric: port_up, below: 1}]',
    ]
    for org in topology.operating_orgs():
        if not org.startswith('bldg'):
            continue
        (mon,) = [h for h in topology.hosts_of(org) if topology.hosts[h].role == 'monitor']
        out += [
            f'  - org: {org}',
            '    warmup_s: 40',
            '    sensors:',
            '      - {kind: port_counters, every_s: 10}',
            f"      - {{kind: probe, host: {mon}, url: 'http://${{service_ip}}/', every_s: 5}}",
            '    detector: {kind: threshold, rules: [{metric: port_up, below: 1}, '
            '{metric: probe_ok, below: 1, for: 2}]}',
        ]
    return '\n'.join(out) + '\n'


def files() -> dict[Path, str]:
    out = {}
    for name in SIZES:
        out[CONFIGS / 'teams' / f'{name}.yaml'] = teams(name)
        out[CONFIGS / 'monitoring' / f'{name}-noc.yaml'] = noc(name)
    return out


def main() -> int:
    check = '--check' in sys.argv[1:]
    stale = []
    for path, text in files().items():
        if check:
            if not path.exists() or path.read_text() != text:
                stale.append(path.relative_to(ROOT))
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
    if stale:
        print(f'stale: {", ".join(map(str, stale))}; run uv run python scripts/campus_configs.py', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
