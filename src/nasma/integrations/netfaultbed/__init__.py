"""A real SDN testbed: as a backend, its path probes as a workload, and its topology files.

Loaded by the CLI through the ``nasma.plugins`` entry point. The core never
imports this package, and it never imports another integration.
"""

from typing import Any

_registered = False


def register() -> None:
    global _registered
    if _registered:
        return
    _registered = True
    from ...environment import backends, workloads
    from .workload import NetFaultBedPaths

    def backend(**options: Any) -> Any:
        from .backend import NetFaultBedBackend

        return NetFaultBedBackend(**options)

    backends.register('netfaultbed', backend)
    workloads.register(NetFaultBedPaths)
