"""Tests for the data-less session cooldown on authenticated links."""

import asyncio
from unittest.mock import AsyncMock, Mock

import pytest
from bleak.backends.device import BLEDevice

from custom_components.ef_ble.eflib import connection as connection_module
from custom_components.ef_ble.eflib.connection import (
    Connection,
    ConnectionState,
)
from custom_components.ef_ble.eflib.exceptions import DatalessCooldownError
from custom_components.ef_ble.eflib.packet import Packet

SESSION_LIMIT = 3

# A keepalive pong (cmd_set 0x35) from the device: counts neither as data nor
# as an auth confirmation
KEEPALIVE = Packet(0x35, 0x21, 0x35, 0x89, bytes.fromhex("0100")).to_bytes()

# A plain V3 telemetry packet (cmd_set 0x14), as seen unencrypted from the device
DATA = Packet(
    0x35,
    0x21,
    0x14,
    0x86,
    bytes.fromhex("0800100018002000280030003800320e0800100018002000280030003800"),
    seq=b"(\x01\x00\x00",
).to_bytes()


@pytest.fixture
def connection() -> Connection:
    # encrypt_type 0 (plaintext) lets the V3 test frames reach the packet path
    # without a session key; the async wrapper parses them into real packets so
    # the auth-exchange detection sees genuine cmd_set values
    return Connection(
        BLEDevice("AA:BB:CC:DD:EE:FF", "Test device", {}),
        "TEST_SERIAL",
        "TEST_USER",
        AsyncMock(),
        AsyncMock(side_effect=Packet.from_bytes),
        encrypt_type=0,
    ).with_options(Connection.Options(dataless_session_limit=SESSION_LIMIT))


@pytest.fixture
def client() -> Mock:
    mock = Mock(is_connected=True)
    mock.disconnect = AsyncMock()
    return mock


async def feed_session(connection: Connection, frames: list[bytes]) -> None:
    """Run frames through the data pump of one authenticated session."""
    connection._inbox = asyncio.Queue()
    connection._start_data_pump()
    for frame in frames:
        assert connection._inbox is not None
        connection._inbox.put_nowait(frame)
    # Flush the frames through the pump with the sentinel it exits on; the
    # pump drops queued frames once _stop_data_pump has cleared _inbox
    pump = connection._data_pump
    assert pump is not None
    assert connection._inbox is not None
    connection._inbox.put_nowait(None)
    await asyncio.wait_for(pump, 1)
    await connection._stop_data_pump()


def mock_ble_boundary(
    monkeypatch: pytest.MonkeyPatch, connection: Connection, client: Mock
) -> None:
    """Replace the BLE boundary so connect() runs against a mock client."""
    monkeypatch.setattr(
        connection_module, "establish_connection", AsyncMock(return_value=client)
    )
    monkeypatch.setattr(
        connection_module, "close_stale_connections_by_address", AsyncMock()
    )
    monkeypatch.setattr(connection, "_validate_characteristics", Mock())
    monkeypatch.setattr(connection, "_start_notify", AsyncMock())
    monkeypatch.setattr(connection, "_reset_assemblers", Mock())
    monkeypatch.setattr(connection, "_run_auth", AsyncMock())


async def test_repeated_dataless_sessions_trigger_cooldown(
    connection: Connection, client: Mock
):
    """Sessions that only answer keepalives eventually refuse to reconnect."""
    connection._client = client
    for _ in range(SESSION_LIMIT):
        connection._set_state(ConnectionState.AUTHENTICATED)
        await feed_session(connection, [KEEPALIVE, KEEPALIVE])
        # A dropped BLE link ends the session without our disconnect() running
        connection._end_session()

    with pytest.raises(DatalessCooldownError):
        await connection.connect()


async def test_session_with_data_resets_the_streak(
    connection: Connection, client: Mock, monkeypatch: pytest.MonkeyPatch
):
    """A session that carried telemetry clears the data-less count entirely."""
    connection._client = client

    for _ in range(SESSION_LIMIT - 1):
        connection._set_state(ConnectionState.AUTHENTICATED)
        await feed_session(connection, [KEEPALIVE])
        connection._end_session()

    connection._set_state(ConnectionState.AUTHENTICATED)
    await feed_session(connection, [KEEPALIVE, DATA])
    connection._end_session()

    # Two more silent sessions: still short of the limit, so reconnecting
    # reaches the BLE layer instead of being refused
    for _ in range(SESSION_LIMIT - 1):
        connection._set_state(ConnectionState.AUTHENTICATED)
        await feed_session(connection, [KEEPALIVE])
        connection._end_session()

    mock_ble_boundary(monkeypatch, connection, client)
    try:
        await connection.connect()
    finally:
        await connection.disconnect()
