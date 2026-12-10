"""One JSON line per event, flushed as it is written so a crashed episode keeps its events."""

import json
from pathlib import Path
from typing import TextIO

from ..events import Event


class JsonlSink:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        self._file: TextIO | None = path.open('w')

    def write(self, event: Event) -> None:
        if self._file is None:
            return
        self._file.write(event.model_dump_json(exclude_none=True) + '\n')
        self._file.flush()

    def close(self) -> None:
        if self._file is not None:
            self._file.close()
            self._file = None


def read_events(path: Path) -> list[Event]:
    """The events in *path*. A last line cut short (a killed run) is dropped; a bad line before it is an error."""
    lines = [line for line in path.read_text().splitlines() if line.strip()]
    events = []
    for n, line in enumerate(lines, 1):
        try:
            events.append(Event.model_validate(json.loads(line)))
        except ValueError as exc:
            if n == len(lines):
                break
            raise ValueError(f'{path}:{n}: not an event: {exc}') from None
    return events
