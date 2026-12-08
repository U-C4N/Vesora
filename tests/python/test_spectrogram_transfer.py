import struct

import pytest

import vesora as vs
from vesora.host import LocalHost
from vesora.transport import TransferQueue


def test_spectrogram_transfers_send_only_the_appended_rows_and_reconnect_with_a_snapshot():
    fig = vs.Figure()
    fig.plot(range(100_000), range(100_000))
    spectrum = fig.spectrogram([0, 1, 2], [10, 20], [[0, 1], [2, 3], [4, 5]], max_rows=3)
    host = LocalHost(fig)
    socket = object()
    host._receive({"type": "hello", "transportVersion": 3, "spectrogramRows": True}, socket)
    queue = host._views[socket]
    initial, buffers = queue.next()
    assert initial["type"] == "stream-snapshot"
    assert sum(map(len, buffers)) == 1_600_088
    assert queue.acknowledge(initial["transferId"], initial["revision"])
    fig._listeners.append(lambda: queue.update(queue.revision + 1, fig._last_change))
    spectrum.append_rows([3], [[6, 7]])
    header, buffers = queue.next()
    assert sum(map(len, buffers)) == 24
    assert header["type"] == "stream-delta"
    patch = header["transactions"][0]["updates"][0]
    assert patch["kind"] == "spectrogram-rows"
    assert [item["descriptor"]["shape"] for item in patch["channels"]] == [[1], [1, 2]]
    assert buffers == [struct.pack("<d", 3), struct.pack("<dd", 6, 7)]
    # An unacknowledged row followed by a resync must yield the entire newest scene.
    spectrum.append_rows([4], [[8, 9]])
    queue.resync()
    header, buffers = queue.next()
    snapshot, complete, streams = fig._frozen_transfer()
    assert header["type"] == "stream-snapshot"
    assert (header["snapshot"], buffers, header["streams"]) == (snapshot, complete, streams)
    fig.close()


@pytest.mark.parametrize("version", [2, 3])
def test_existing_receivers_use_full_spectrogram_snapshots(version):
    fig = vs.Figure()
    spectrum = fig.spectrogram([0], [10], [[1]])
    queue = TransferQueue(fig._frozen_transfer, 0, version)
    header, _ = queue.next()
    queue.acknowledge(header["transferId"], 0)
    fig._listeners.append(lambda: queue.update(1, fig._last_change))
    spectrum.append_rows([1], [[2]])
    header, buffers = queue.next()
    assert header["type"] == "stream-snapshot"
    assert buffers == fig._frozen_transfer()[1]
    fig.close()
