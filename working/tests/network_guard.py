"""Shared by conftest.py and the tests so both see the same exception class."""


class NetworkAccessBlocked(BaseException):
    """A test tried to use the network. BaseException so that `except Exception/OSError` cannot hide it."""
