"""Record a model's turns to a file, or replay them, for deterministic and free agent tests.

Turns are keyed by a hash of the transcript and tools, so a replay fails loudly
(``KeyError``) when the conversation diverges from the recording.
"""

import hashlib
import json
from pathlib import Path
from typing import Any

from .base import Model, Turn


def _key(messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> str:
    blob = json.dumps({'messages': messages, 'tools': tools}, sort_keys=True, default=str)
    return hashlib.sha256(blob.encode()).hexdigest()[:24]


class Recorder(Model):
    def __init__(self, inner: Model, path: Path):
        self.inner, self.path, self.name = inner, path, inner.name
        path.parent.mkdir(parents=True, exist_ok=True)

    async def complete(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> Turn:
        turn = await self.inner.complete(messages, tools)
        with self.path.open('a') as f:
            f.write(json.dumps({'key': _key(messages, tools), 'turn': turn.model_dump()}) + '\n')
        return turn

    async def close(self) -> None:
        await self.inner.close()


class Replayer(Model):
    def __init__(self, path: Path, name: str = 'replay'):
        self.name = name
        self.turns: dict[str, Turn] = {}
        for line in path.read_text().splitlines():
            if line.strip():
                entry = json.loads(line)
                self.turns[entry['key']] = Turn.model_validate(entry['turn'])

    async def complete(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]) -> Turn:
        key = _key(messages, tools)
        if key not in self.turns:
            raise KeyError(f'no recorded turn for this transcript ({key}); the conversation diverged')
        return self.turns[key]
