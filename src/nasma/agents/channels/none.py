from .base import Channel


class NoChannel(Channel):
    """Independent treatment (and native): no way to reach another organization."""

    name = 'none'

    def prompt(self, org: str) -> str:
        return 'You have no channel to any other organization.'
