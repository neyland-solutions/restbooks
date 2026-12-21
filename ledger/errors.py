"""The one error a command raises when it refuses."""


class CommandError(ValueError):
    """A write was refused. The message is written for the person at the screen, and an agent can act on it."""
