"""Tests for the inbound-silence watchdog on authenticated links."""

import asyncio
from unittest.mock import AsyncMock, Mock

import pytest
from bleak.backends.device import BLEDevice

from custom_components.ef_ble.eflib.connection import Connection, ConnectionState

SILENCE_TIMEOUT = 0.2


@pytest.fixture
def connection() -> Connection:
    return Connection(
        BLEDevice("AA:BB:CC:DD:EE:FF", "Test device", {}),
        "TEST_SERIAL",
        "TEST_USER",
        AsyncMock(),
        AsyncMock(),
    ).with_options(Connection.Options(silence_timeout=SILENCE_TIMEOUT))


@pytest.fixture
def client() -> Mock:
    mock = Mock(is_connected=True)
    mock.disconnect = AsyncMock()
    return mock


def start_pump(connection: Connection) -> None:
    connection._inbox = asyncio.Queue()
    connection._start_data_pump()


async def wait_for_state(connection: Connection, state: ConnectionState) -> None:
    for _ in range(100):
        if connection._state is state:
            return
        await asyncio.sleep(0.02)
    pytest.fail(f"state never reached {state}, still {connection._state}")


async def wait_for_disconnect(client: Mock) -> None:
    # The watchdog sets the error state before awaiting the client disconnect
    for _ in range(50):
        if client.disconnect.await_count:
            return
        await asyncio.sleep(0.02)
    pytest.fail("client disconnect was never awaited")


async def test_silent_link_reconnects(connection: Connection, client: Mock):
    """A link that stops receiving any data is treated as wedged and reconnects."""
    connection._client = client
    connection._set_state(ConnectionState.AUTHENTICATED)
    start_pump(connection)

    try:
        await wait_for_state(connection, ConnectionState.ERROR_TOO_MANY_ERRORS)
        await wait_for_disconnect(client)
    finally:
        await connection.disconnect()


async def test_inbound_data_defers_reconnect(connection: Connection, client: Mock):
    """Notifications arriving more often than the timeout keep the link up."""
    connection._client = client
    connection._set_state(ConnectionState.AUTHENTICATED)
    start_pump(connection)

    try:
        # b"" is a valid inbox item and _parse_enc_packets drops it while the
        # session key is pending, so nothing else reacts to it
        for _ in range(10):
            assert connection._inbox is not None
            connection._inbox.put_nowait(b"")
            await asyncio.sleep(SILENCE_TIMEOUT / 4)

        assert connection._state is ConnectionState.AUTHENTICATED
        client.disconnect.assert_not_awaited()
    finally:
        await connection.disconnect()
