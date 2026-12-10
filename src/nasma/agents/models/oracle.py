"""A scripted stand-in for a model: checks the whole pipeline without spending tokens.

The runner gives each agent's oracle a script built from the scenario: the
repairs its organization owns, the organizations that own the other faults, and
how to reach them. The oracle then behaves like a competent operator who
already knows the answer:

1. probe the service from one of its hosts, and keep probing until it has seen
   the service fail twice or ``confirm_s`` has passed, so it never repairs a fault
   before any customer could notice it (an alerted oracle would otherwise repair
   within a second of the page, before the service broke);
2. repair what it owns, and ask every other owner for help over the channel (if
   there is one) unless one already asked it;
3. answer every request it receives, on whichever turn it arrives;
4. finish.

In a team it also hands the problem to the agents under it whose nodes hold a
fault, once, and tells its manager when its own part is done: at once without
agents under it, otherwise when they have all answered.

Everything else is real: tools and their enforcement, channels, workloads and
scoring. Under ``independent`` it recovers only cases the ticket organization
can fix alone, so the treatments separate as the study design expects.
"""

import asyncio
import json
import re
import time
from typing import Any

from pydantic import BaseModel, Field

from .base import Model, ToolCall, Turn, Usage

REPLY = 'Checked and repaired on my side.'  # its answer to a direct request, which is not a request itself


class OracleScript(BaseModel):
    org: str
    probe: tuple[str, dict[str, Any]] | None = None  # (tool, arguments)
    repairs: list[tuple[str, dict[str, Any]]] = Field(default_factory=list)  # (tool, arguments)
    ask: list[str] = Field(default_factory=list)  # organizations to ask for help
    channel: str = 'none'  # none | a2a | direct
    service_url: str = ''
    team: list[str] = Field(default_factory=list)  # the agents under it to hand the problem to
    manager: bool = False  # it has a manager to tell
    confirm_s: float = 0.0  # how long it watches a service its probe still reaches before repairing anyway


class Oracle(Model):
    def __init__(self, script: OracleScript):
        self.script, self.name = script, 'oracle'
        self.turns = 0
        self.acted = self.asked_team = self.told_manager = False
        self.answered_tasks: set[str] = set()
        self.answered_messages = 0  # direct requests answered, in the order they arrived
        self.first_probe_at: float | None = None
        self.failed_probes = 0

    async def complete(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> Turn:
        self.turns += 1
        s = self.script
        available = {t['function']['name'] for t in tools}
        inbox = '\n'.join(str(m.get('content') or '') for m in messages if m.get('role') == 'user')
        calls: list[tuple[str, dict[str, Any]]] = []
        text = f'Customers cannot reach {s.service_url} from the customer site; please check your nodes.'
        can_probe = s.probe is not None and s.probe[0] in available
        if can_probe and self.first_probe_at is not None and not _healthy(messages):
            self.failed_probes += 1
        waited = 0.0 if self.first_probe_at is None else time.monotonic() - self.first_probe_at
        seen = self.failed_probes >= 2 or waited >= s.confirm_s
        probing = can_probe and not self.acted and (self.first_probe_at is None or not seen)
        if probing and s.probe:
            if self.first_probe_at is None:
                self.first_probe_at = time.monotonic()
            elif _healthy(messages):  # still working: look again a little later
                await asyncio.sleep(min(2.0, max(0.0, s.confirm_s - waited)))
            calls.append(s.probe)
        incoming_a2a = re.findall(r'\[A2A\] Incoming .+? ([0-9a-f-]{36}) from', inbox)
        incoming_direct = re.findall(rf'\[message from (\w+)\] (?!{re.escape(REPLY)})', inbox)
        if not probing and not self.acted:  # once: with no host to probe from, on turn 1
            self.acted = True
            calls += s.repairs
            if s.channel == 'a2a' and not incoming_a2a:
                calls += [('a2a_send_task', {'to': o, 'text': text}) for o in s.ask]
            if s.channel == 'direct' and not incoming_direct:
                calls += [('send_message', {'to': o, 'text': text}) for o in s.ask]
        if not probing:
            calls += [
                ('a2a_respond', {'task_id': t, 'state': 'completed', 'text': 'Repaired on my side.'})
                for t in dict.fromkeys(incoming_a2a)
                if t not in self.answered_tasks
            ]
            self.answered_tasks.update(incoming_a2a)
            calls += [('send_message', {'to': o, 'text': REPLY}) for o in incoming_direct[self.answered_messages :]]
            self.answered_messages = len(incoming_direct)
        calls = [c for c in calls if c[0] in available]
        if not probing and 'message_team' in available:
            calls += self._team(inbox, text)
        if not calls:
            calls.append(('finish', {'summary': 'Done.' if self.turns > 1 else 'Nothing to change on my nodes.'}))
        turn = [ToolCall(id=f'call_{s.org}_{self.turns}_{i}', name=n, arguments=a) for i, (n, a) in enumerate(calls)]
        message = {
            'role': 'assistant',
            'content': None,
            'tool_calls': [
                {'id': c.id, 'type': 'function', 'function': {'name': c.name, 'arguments': json.dumps(c.arguments)}}
                for c in turn
            ],
        }
        return Turn(message=message, tool_calls=turn, usage=Usage(cost_usd=0.0))

    def _team(self, inbox: str, text: str) -> list[tuple[str, dict[str, Any]]]:
        """Hand the problem to the agents under it, once; tell its manager, once, when its part is done."""
        s = self.script
        heard = set(re.findall(r'\[team message from ([\w.-]+)\]', inbox))
        calls: list[tuple[str, dict[str, Any]]] = []
        if not self.asked_team:
            self.asked_team = True
            calls += [('message_team', {'to': a, 'text': text}) for a in s.team if a not in heard]
        if s.manager and not self.told_manager and all(a in heard for a in s.team):
            self.told_manager = True
            calls.append(('message_team', {'to': 'manager', 'text': 'Checked and repaired on my side.'}))
        return calls


def _healthy(messages: list[dict[str, Any]]) -> bool:
    """Whether the last tool result is a probe that reached the service (HTTP 2xx or 3xx)."""
    last = next((m for m in reversed(messages) if m.get('role') == 'tool'), None)
    return last is not None and re.search(r': HTTP [23]\d\d in ', str(last.get('content') or '')) is not None
