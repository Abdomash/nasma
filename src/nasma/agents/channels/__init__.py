"""Channels by name."""

from collections.abc import Callable

from .base import Channel, ChannelContext, OrgCard
from .direct import DirectMessages
from .none import NoChannel


def _a2a() -> Channel:
    from .a2a import A2AChannel

    return A2AChannel()


CHANNELS: dict[str, Callable[[], Channel]] = {'none': NoChannel, 'direct': DirectMessages, 'a2a': _a2a}


def register(name: str, factory: Callable[[], Channel]) -> None:
    CHANNELS[name] = factory


def create(name: str) -> Channel:
    if name not in CHANNELS:
        raise ValueError(f'unknown channel {name!r}; known: {", ".join(CHANNELS)}')
    return CHANNELS[name]()


__all__ = ['CHANNELS', 'Channel', 'ChannelContext', 'OrgCard', 'create', 'register']
