"""Mobile social-media use as a workload: personas, sessions, and the app's servers.

- ``workload.py``: the ``social`` workload (setup, one session per sample, invariants, ticket text)
- ``users.py``: personas and the seeded session planner
- ``service.py``: the app server and edge cache (stdlib only, copied to the hosts)
- ``client.py``: plays one session on a phone (stdlib only, copied to the hosts)
"""

from .workload import Social

__all__ = ['Social']
