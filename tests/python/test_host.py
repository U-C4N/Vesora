import asyncio
import base64
import json
import struct
from array import array

import pytest

import vesora as vs
from vesora import host as host_module

aiohttp = pytest.importorskip("aiohttp")


def unpack_transfer(message):
    assert message.type == aiohttp.WSMsgType.BINARY
    size, = struct.unpack("<I", message.data[:4])
    header = json.loads(message.data[4:4 + size])
    offset, buffers = 4 + size, []
    for length in header["bufferLengths"]:
        buffers.append(message.data[offset:offset + length])
        offset += length
    assert offset == len(message.data)
    return header, buffers


@pytest.fixture
def live_host(tmp_path, monkeypatch):
    # Transport tests use inert assets; the browser tests verify the real engine.
    for name in ("runtime.js", "html-template.js", "viewer.js", "host.js", "viewer.html"):
        (tmp_path / name).write_text("test asset", encoding="utf-8")
    monkeypatch.setattr(host_module, "ASSETS", tmp_path)
    fig = vs.Figure()
    layer = fig.scatter(array("d", [1., 2.]), array("f", [3., 4.]))
    host = host_module.LocalHost(fig).start()
    yield host, fig, layer
    host.close()
    fig.close()


def test_http_auth_binary_versions_and_shutdown(live_host):
    host, fig, layer = live_host
    async def scenario():
        async with aiohttp.ClientSession() as client:
            async with client.get(f"{host.origin}/snapshot") as response:
                assert response.status == 403
            async with client.get(f"{host.origin}/snapshot?token={host.token}", headers={"Origin": "https://example.com"}) as response:
                assert response.status == 403
            async with client.get(f"{host.origin}/snapshot?token={host.token}", headers={"Host": "attacker.example"}) as response:
                assert response.status == 403
            async with client.get(f"{host.origin}/snapshot?token={host.token}") as response:
                assert response.status == 200
                snapshot = await response.json()
            source = snapshot["sources"][0]
            url = f"{host.origin}/data/{source['id']}?token={host.token}&version=1"
            async with client.get(url) as response:
                assert response.status == 200
                assert struct.unpack("<2d", await response.read()) == (1, 2)
            layer.set_data([5., 6.], [7., 8.])
            async with client.get(url) as response:
                assert response.status == 409
    asyncio.run(scenario())


def test_histogram_brush_transport_preserves_complete_raw_membership_and_fences(live_host):
    host, fig, _ = live_host
    rows = [f"row-{i}" for i in range(10002)]
    hist = fig.hist([8] + [1]*10001, bins=[0, 5, 10], cumulative=True, density=True)
    group = fig.link_observations(dataset_id="spectrum", row_ids=rows, members=[hist])
    event = {"type": "event", "event": "selection", "revision": host._revision,
             "payload": {"kind": "bins", "layerId": hist.id, "indices": [0], "count": 1,
                         "truncated": False, "bounds": {"x": [1, 2], "y": [.1, .5]},
                         "observationGroupsCommitted": True, "mode": "live"}}
    host._receive({**event, "revision": -1})
    host._receive({**event, "payload": {**event["payload"], "mode": "frozen"}})
    assert not group.query()["active"]
    host._receive(event)
    assert group.query()["total"] == 10001
    assert group.query(offset=10000)["ids"] == [rows[-1]]
    group.dispose()


def test_binary_stream_snapshot_delta_resync_and_frozen_export(live_host):
    host, fig, layer = live_host
    layer.enable_streaming(max_points=3)
    async def scenario():
        async with aiohttp.ClientSession() as client:
            async with client.ws_connect(f"{host.origin}/ws?token={host.token}", origin=host.origin) as socket:
                await socket.receive_json(timeout=3)
                await socket.send_json({"type": "hello", "transportVersion": 2})
                initial, initial_buffers = unpack_transfer(await socket.receive(timeout=3))
                assert initial["type"] == "stream-snapshot"
                layer.append_data(x=array("d", [3.]), y=array("f", [5.]))
                assert struct.unpack("<2d", initial_buffers[0]) == (1., 2.)
                await socket.send_json({"type": "ack", "transferId": initial["transferId"], "revision": initial["revision"]})
                delta, buffers = unpack_transfer(await socket.receive(timeout=3))
                assert delta["type"] == "stream-delta"
                assert delta["baseRevision"] == initial["revision"]
                assert list(map(len, buffers)) == [8, 4]
                await socket.send_json({"type": "ack", "transferId": delta["transferId"], "revision": delta["revision"]})
                future = host.export()
                layer.append_data(x=array("d", [4.]), y=array("f", [6.]))
                exported = None
                for _ in range(2):
                    packet = unpack_transfer(await socket.receive(timeout=3))
                    if packet[0]["type"] == "stream-export":
                        exported = packet
                        break
                assert exported is not None
                header, buffers = exported
                assert struct.unpack("<3d", buffers[0]) == (1., 2., 3.)
                png = b"\x89PNG\r\n\x1a\nstream export"
                await socket.send_json({"type": "export", "requestId": header["requestId"],
                                        "dataUrl": "data:image/png;base64," + base64.b64encode(png).decode()})
                assert await asyncio.wait_for(asyncio.wrap_future(future), 3) == png
                await socket.send_json({"type": "resync"})
                while True:
                    header, buffers = unpack_transfer(await socket.receive(timeout=3))
                    if header["type"] == "stream-snapshot":
                        break
                assert struct.unpack("<3d", buffers[0]) == (2., 3., 4.)
    asyncio.run(scenario())


def test_binary_lost_ack_resyncs_without_new_activity(live_host, monkeypatch):
    import vesora.transport as transport
    monkeypatch.setattr(transport, "ACK_TIMEOUT", .03)
    host, fig, layer = live_host
    async def scenario():
        async with aiohttp.ClientSession() as client:
            async with client.ws_connect(f"{host.origin}/ws?token={host.token}", origin=host.origin) as socket:
                await socket.receive_json(timeout=3)
                await socket.send_json({"type": "hello", "transportVersion": 2})
                first, _ = unpack_transfer(await socket.receive(timeout=3))
                retry, _ = unpack_transfer(await socket.receive(timeout=3))
                assert first["type"] == retry["type"] == "stream-snapshot"
                assert first["revision"] == retry["revision"]
                assert first["transferId"] != retry["transferId"]
    asyncio.run(scenario())


def test_websocket_update_readiness_events_and_png(live_host):
    host, fig, layer = live_host
    events = []
    fig.on("selection", events.append)
    async def scenario():
        async with aiohttp.ClientSession() as client:
            async with client.ws_connect(f"{host.origin}/ws?token={host.token}", origin=host.origin) as socket:
                message = await socket.receive_json(timeout=3)
                assert message["type"] == "snapshot"
                assert not host.ready.is_set()
                with pytest.raises(RuntimeError, match="not ready"):
                    host.export()
                await socket.send_json({"type": "ready", "revision": message["revision"]})
                for _ in range(50):
                    if host.ready.is_set():
                        break
                    await asyncio.sleep(.01)
                assert host.ready.is_set()
                layer.set_style(size=9)
                message = await socket.receive_json(timeout=3)
                assert message["snapshot"]["figure"]["layers"][0]["style"]["size"] == 9
                assert not host.ready.is_set()
                await socket.send_json({"type": "ready", "revision": message["revision"]})
                for _ in range(50):
                    if host.ready.is_set():
                        break
                    await asyncio.sleep(.01)
                assert host.ready.is_set()
                await socket.send_json({"type": "event", "event": "selection", "revision": message["revision"], "payload": {"kind": "density", "count": 10}})
                future = host.export()
                export = await socket.receive_json(timeout=3)
                png = b"\x89PNG\r\n\x1a\n" + b"transport fixture"
                await socket.send_json({"type": "export", "requestId": export["requestId"], "dataUrl": "data:image/png;base64," + base64.b64encode(png).decode()})
                result = await asyncio.wait_for(asyncio.wrap_future(future), 3)
                assert result == png
                assert events == [{"kind": "density", "count": 10}]
                pending = host.export()
                await socket.receive_json(timeout=3)
            with pytest.raises(RuntimeError, match="disconnected"):
                await asyncio.wait_for(asyncio.wrap_future(pending), 3)
    asyncio.run(scenario())


def test_invalid_export_response_is_an_error(live_host):
    host, fig, layer = live_host
    host.ready.set()
    future = host.export()
    request_id = next(iter(host._exports))
    host._receive({"type": "export", "requestId": request_id, "dataUrl": "data:image/jpeg;base64,eA=="})
    with pytest.raises(ValueError, match="PNG"):
        future.result(timeout=1)


def test_publish_invalidates_ready_and_ignores_obsolete_responses(live_host):
    host, fig, layer = live_host
    host._receive({"type": "ready", "revision": 0})
    assert host.ready.is_set()
    layer.set_data(y=[5., 6.])
    assert not host.ready.is_set()
    host._receive({"type": "ready", "revision": 0})
    assert not host.ready.is_set()
    host._receive({"type": "event", "event": "error", "revision": 0, "payload": {"message": "obsolete"}})
    assert host.render_error is None
    host._receive({"type": "event", "event": "error", "revision": 1, "payload": {"message": "current render failed"}})
    with pytest.raises(RuntimeError, match="current render failed"):
        host.export()
    layer.set_data(y=[7., 8.])
    assert host.render_error is None
    host._receive({"type": "ready", "revision": 2})
    assert host.ready.is_set()


def test_stale_viewchange_cannot_overwrite_restored_bookmark(live_host):
    host, fig, layer = live_host
    fig.bookmark("Overview")
    fig.set_axes(xlim=(1.2, 1.8))
    old_revision = host._revision
    fig.restore_bookmark("Overview")
    restored = fig.snapshot()
    revision = host._revision
    events = []
    fig.on("viewchange", events.append)
    for stale in (old_revision, None):
        host._receive({"type": "event", "event": "viewchange", "revision": stale,
                       "payload": {"xDomain": [1.2, 1.8], "pan3d": [0.4, 0.2]}})
    assert fig.snapshot() == restored
    assert events == []
    host._receive({"type": "event", "event": "viewchange", "revision": revision,
                   "payload": {"xDomain": [1.1, 1.9], "pan3d": [0.1, 0.2]}})
    assert fig.snapshot()["figure"]["view"]["xDomain"] == [1.1, 1.9]
    assert len(events) == 1
    assert host._revision == revision  # A browser interaction must not echo a snapshot.
    host._receive({"type": "event", "event": "viewchange", "revision": revision,
                   "payload": {"xDomain": None, "pan3d": [0, 0]}})
    assert "xDomain" not in fig.snapshot()["figure"]["view"]
