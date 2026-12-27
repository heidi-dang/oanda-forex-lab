from __future__ import annotations

import errno
import ipaddress
import socket

import pytest


def _is_loopback_address(address: object) -> bool:
    if not isinstance(address, tuple) or not address:
        return isinstance(address, str)
    host = address[0]
    if not isinstance(host, str):
        return False
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def install_external_network_deny() -> None:
    """Block all non-loopback TCP connections in test processes."""
    original_connect = socket.socket.connect
    original_connect_ex = socket.socket.connect_ex

    def guarded_connect(sock: socket.socket, address: object) -> object:
        if sock.family == socket.AF_UNIX or _is_loopback_address(address):
            return original_connect(sock, address)  # type: ignore[arg-type]
        raise OSError(errno.EPERM, "External network access is disabled in tests")

    def guarded_connect_ex(sock: socket.socket, address: object) -> int:
        if sock.family == socket.AF_UNIX or _is_loopback_address(address):
            return original_connect_ex(sock, address)  # type: ignore[arg-type]
        return errno.EPERM

    socket.socket.connect = guarded_connect  # type: ignore[method-assign]
    socket.socket.connect_ex = guarded_connect_ex  # type: ignore[method-assign]


@pytest.fixture(autouse=True)
def deny_external_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep every test, including local PostgreSQL integration, off broker hosts."""
    original_connect = socket.socket.connect
    original_connect_ex = socket.socket.connect_ex

    def guarded_connect(sock: socket.socket, address: object) -> object:
        if sock.family == socket.AF_UNIX or _is_loopback_address(address):
            return original_connect(sock, address)  # type: ignore[arg-type]
        raise OSError(errno.EPERM, "External network access is disabled in tests")

    def guarded_connect_ex(sock: socket.socket, address: object) -> int:
        if sock.family == socket.AF_UNIX or _is_loopback_address(address):
            return original_connect_ex(sock, address)  # type: ignore[arg-type]
        return errno.EPERM

    monkeypatch.setattr(socket.socket, "connect", guarded_connect)
    monkeypatch.setattr(socket.socket, "connect_ex", guarded_connect_ex)


@pytest.fixture(autouse=True)
def isolate_application_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep offline tests from reading workspace secrets or connecting to its DB."""
    for name in (
        "APP_ENV",
        "EXECUTION_MODE",
        "TRADING_STARTUP_STATE",
        "BROKER_ORDER_SUBMISSION_ENABLED",
        "PRACTICE_ORDER_SUBMISSION_APPROVED",
        "PRACTICE_ACCOUNT_IS_DEDICATED",
        "PRACTICE_CLIENT_EXTENSIONS_SUPPORTED",
        "OANDA_PRACTICE_TOKEN",
        "OANDA_PRACTICE_ACCOUNT_ID",
        "DATABASE_URL",
        "RESEND_API_KEY",
        "ALERTS_FROM_EMAIL",
        "ALERTS_TO_EMAIL",
        "ALERTS_ENABLED",
        "SESSION_SECRET",
        "OWNER_PASSWORD_HASH",
        "OWNER_SETUP_TOKEN",
        "APP_PUBLIC_ORIGIN",
        "LOG_LEVEL",
    ):
        monkeypatch.delenv(name, raising=False)
