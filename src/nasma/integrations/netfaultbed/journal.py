"""What NASMA changed on the testbed, and how to put it back, on disk.

The testbed is shared and long-lived: NASMA cannot rebuild it after an episode,
so it undoes what it did. Before each change the backend records the steps that
reverse it, and saves them here before the change is made. Teardown replays them
in reverse; after a crash, ``nasma clean`` replays the same file. A step is
either a command on a machine or a port state through ONOS::

    {"machine": "m1", "argv": ["ovs-ofctl", ..., "mod-port", "s11", "2", "up"]}
    {"device": "of:00000000000000a1", "port": 8, "enabled": true}

Flows need no steps: everything NASMA installs is under its own ONOS application
and is removed as a whole.
"""

import json
import re
import tempfile
from pathlib import Path
from typing import Any

STATE = Path(tempfile.gettempdir()) / 'nasma-netfaultbed.json'

Step = dict[str, Any]


class Journal:
    def __init__(self, path: Path | None = None):
        self.path = path or STATE
        self.data: dict[str, Any] = json.loads(self.path.read_text()) if self.path.exists() else self.empty()

    @staticmethod
    def empty() -> dict[str, Any]:
        return {'held': False, 'workdir': None, 'machines': [], 'devices': [], 'undo': []}

    @property
    def undo(self) -> list[Step]:
        return self.data['undo']

    def start(self, held: bool, workdir: str, machines: list[str], devices: list[str]) -> None:
        self.data = {**self.empty(), 'held': held, 'workdir': workdir, 'machines': machines, 'devices': devices}
        self.save()

    def add(self, steps: list[Step]) -> None:
        if steps:
            self.undo.extend(steps)
            self.save()

    def drop(self, steps: list[Step]) -> None:
        """Forget *steps*, added for a change that did not happen."""
        self.data['undo'] = [s for s in self.undo if not any(s is t for t in steps)]
        self.save()

    def save(self) -> None:
        self.path.write_text(json.dumps(self.data, indent=1))

    def leftovers(self) -> dict[str, Any]:
        found: dict[str, Any] = {}
        if self.undo:
            found['changes'] = len(self.undo)
        if self.data['held']:
            found['hold'] = True
        if self.data['workdir']:
            found['workdir'] = self.data['workdir']
        return found

    def finish(self) -> None:
        self.data = self.empty()
        self.path.unlink(missing_ok=True)


def qdisc_restore(interface: str, shown: str) -> list[str]:
    """The ``tc`` command that puts back the root queueing discipline ``tc qdisc show`` printed.

    Some links carry their own shaping (a root ``netem`` or ``tbf``). Every other
    interface has none, and the restore is a delete. Child disciplines are not
    restored: the teardown snapshot reports any difference that remains.
    """
    root = next((line for line in shown.splitlines() if ' root ' in line), '')
    words = root.split()
    if len(words) > 2 and words[1] in ('netem', 'tbf'):
        kind, args = words[1], words[words.index('root') + 1 :]
        if args[:1] == ['refcnt']:
            args = args[2:]
        args = [w for i, w in enumerate(args) if w != 'seed' and (i == 0 or args[i - 1] != 'seed')]
        args = ['latency' if w == 'lat' else w for w in args]
        return ['tc', 'qdisc', 'replace', 'dev', interface, 'root', kind, *args]
    return ['tc', 'qdisc', 'del', 'dev', interface, 'root']


def link_state(shown: str) -> tuple[str, int | None]:
    """(``up`` or ``down``, MTU) of an interface from ``ip -o link show dev X``."""
    flags = re.search(r'<([^>]*)>', shown)
    mtu = re.search(r'\bmtu (\d+)', shown)
    admin = 'up' if flags and 'UP' in flags.group(1).split(',') else 'down'
    return admin, int(mtu.group(1)) if mtu else None


def link_names(shown: str) -> set[str]:
    """The interface names in ``ip -o link show`` (``5: s11-eth1@if6: <...>`` is ``s11-eth1``)."""
    return {m.group(1) for m in re.finditer(r'^\d+:\s*([^:@\s]+)', shown, re.MULTILINE)}


def layered(shown: str) -> bool:
    """Whether ``tc qdisc show`` printed more than one egress discipline, such as a tbf with a netem below it:
    ``qdisc_restore`` puts back only the root, so the rest would be lost. An ingress one is never touched."""
    return sum(line.startswith('qdisc ') and not line.startswith('qdisc ingress') for line in shown.splitlines()) > 1
