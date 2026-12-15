"""Offline guarantee for the whole suite.

Every test runs with network access blocked. Opening a connection, or looking up a host name,
raises NetworkAccessBlocked. That exception derives from BaseException on purpose: the connector
and the script catch OSError/Exception and turn them into friendly messages, and a blocked attempt
must never be swallowed that way. As a second safety net, the fixture also fails the test at teardown
if any attempt was recorded. Mocked XML-RPC tests never open sockets, so they are not affected.
"""
import socket

import pytest

from tests.network_guard import NetworkAccessBlocked


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    attempts: list[str] = []

    def blocked(name):
        def _fn(*args, **kwargs):
            attempts.append(name)
            raise NetworkAccessBlocked(f"Network access is blocked in tests ({name}).")
        return _fn

    monkeypatch.setattr(socket.socket, "connect", blocked("socket.connect"))
    monkeypatch.setattr(socket.socket, "connect_ex", blocked("socket.connect_ex"))
    monkeypatch.setattr(socket, "create_connection", blocked("socket.create_connection"))
    monkeypatch.setattr(socket, "getaddrinfo", blocked("socket.getaddrinfo"))
    monkeypatch.setattr(socket, "gethostbyname", blocked("socket.gethostbyname"))
    monkeypatch.setattr(socket, "gethostbyname_ex", blocked("socket.gethostbyname_ex"))
    yield attempts
    assert not attempts, f"A test attempted network access: {attempts}"
