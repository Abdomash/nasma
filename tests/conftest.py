import subprocess
from collections import deque
from pathlib import Path

import pytest

from nasma.environment import topology as topo
from nasma.environment.access import Gateway
from nasma.environment.backends import Control
from nasma.environment.backends.sim import SimBackend
from nasma.runner.cli import _load_integrations
from nasma.telemetry import EventBus

# The plugins, loaded as the CLI loads them: a test that plans `scenarios: all` then sees their workloads
# on every worker, whatever ran there first.
_load_integrations()

ROOT = Path(__file__).resolve().parents[1]
CONFIGS = ROOT / 'configs'
# The source package (sdist) ships tests/ without the git repository or the viewer.
IN_GIT = (ROOT / '.git').exists()
needs_git = pytest.mark.skipif(not IN_GIT, reason='not a git checkout')
needs_viewer = pytest.mark.skipif(not (ROOT / 'viewer').is_dir(), reason='the source package leaves out the viewer')


def shipped_experiments() -> list[Path]:
    """configs/experiments/*.yaml, not the *.local.yaml copies git ignores (and the sdist leaves out)."""
    if not IN_GIT:
        return sorted(p for p in (CONFIGS / 'experiments').glob('*.yaml') if not p.name.endswith('.local.yaml'))
    listed = subprocess.run(
        ['git', 'ls-files', 'configs/experiments/*.yaml'], cwd=ROOT, capture_output=True, text=True, check=True
    )
    return [ROOT / line for line in listed.stdout.split()]


def connected(t: topo.Topology) -> bool:
    """Whether every node of *t* reaches every other over its links."""
    if not t.nodes:
        return True
    seen, queue = {t.nodes[0]}, deque([t.nodes[0]])
    while queue:
        for _, far in t.neighbors(queue.popleft()):
            if far.node not in seen:
                seen.add(far.node)
                queue.append(far.node)
    return len(seen) == len(t.nodes)


def is_tree(t: topo.Topology) -> bool:
    return len(t.links) == len(t.nodes) - 1 and connected(t)


@pytest.fixture
def small() -> topo.Topology:
    return topo.load(CONFIGS / 'topologies' / 'small-tree.yaml')


@pytest.fixture
async def sim(small):
    """A running simulator on the small topology, with a gateway and the order service."""
    backend = SimBackend(time_scale=0)
    await backend.up(small, Control())
    bus = EventBus('test')
    gateway = Gateway(backend, small, bus)
    await backend.start_service('web', 'orders')
    yield gateway
    await backend.down()
