"""The any-break rule: one broken workload is enough, and which ones broke is recorded."""

import asyncio
import time
from types import SimpleNamespace

from nasma.environment.workloads.base import Sample
from nasma.runner.episode import Episode, _broken


# ---- the any-break rule ----------------------------------------------------------------------------
def fake(name, outcomes, start=10.0):
    w = SimpleNamespace(name=name, samples=[])
    w.samples = [
        Sample(workload=name, started_at=start + i, completed_at=start + i, success=o) for i, o in enumerate(outcomes)
    ]
    return w


def test_a_workload_is_broken_after_two_failures_since_the_injection():
    assert _broken(fake('a', [True, False, False]), since=10)
    assert _broken(fake('a', [False, False, True]), since=10)  # the agents, on call, already repaired it
    assert not _broken(fake('a', [False, True, False, True]), since=10)  # never twice in a row
    assert not _broken(fake('a', [False, False], start=5), since=10)  # before the fault


async def test_one_broken_cell_is_enough_and_the_rest_are_recorded():
    episode = SimpleNamespace(plan=SimpleNamespace(pace=0.01), bus=SimpleNamespace(now=time.monotonic))
    since = time.monotonic() - 1
    a, b = fake('cell-a', [True, True], start=since), fake('cell-b', [False, False], start=since)
    broken = await asyncio.wait_for(Episode._await_break(episode, [a, b], since), 5)  # pyright: ignore[reportArgumentType]
    assert [w.name for w in broken] == ['cell-b']
