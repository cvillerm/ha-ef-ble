"""Concurrent senders must not interleave their GATT writes."""

import asyncio
from unittest.mock import AsyncMock, Mock

import pytest
from bleak.backends.device import BLEDevice

from custom_components.ef_ble.eflib.connection import Connection, ConnectionState
from custom_components.ef_ble.eflib.packet import Packet


@pytest.fixture
def connection() -> Connection:
    # encrypt_type 0 sends the packet bytes unencrypted, so the test can assert
    # on whole payloads reaching the wire
    return Connection(
        BLEDevice("AA:BB:CC:DD:EE:FF", "Test device", {}),
        "TEST_SERIAL",
        "TEST_USER",
        AsyncMock(),
        AsyncMock(),
        encrypt_type=0,
    )


@pytest.fixture
def client() -> Mock:
    mock = Mock(is_connected=True)
    mock.disconnect = AsyncMock()
    return mock


async def test_concurrent_sends_do_not_interleave(
    connection: Connection, client: Mock
):
    """Overlapping writers are serialized into whole, complete frames."""
    in_flight = False
    overlaps: list[bool] = []
    writes: list[bytes] = []

    async def write_gatt_char(_characteristic, data, **_kwargs):
        nonlocal in_flight
        overlaps.append(in_flight)
        in_flight = True
        await asyncio.sleep(0.01)
        writes.append(bytes(data))
        in_flight = False

    client.write_gatt_char = write_gatt_char
    connection._client = client
    connection._set_state(ConnectionState.AUTHENTICATED)

    senders = [
        connection.send_packet(Packet(0x21, 0x35, 0x14, 0x81, bytes([0x01, index])))
        for index in range(5)
    ]
    await asyncio.gather(*senders)

    assert not any(overlaps)
    assert len(writes) == 5
    for index in range(5):
        assert any(bytes([0x01, index]) in frame for frame in writes)
