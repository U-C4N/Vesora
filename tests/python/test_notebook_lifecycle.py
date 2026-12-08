"""Closing a notebook view releases its data and leaves live figures usable."""
import asyncio
import gc
import weakref

import pytest

import vesora as vs

pytest.importorskip("anywidget")


def test_figure_close_releases_startup_buffers_and_last_figure_while_widget_is_held():
    fig = vs.figure()
    fig.plot(range(100_000), range(100_000))
    widget = fig._ensure_widget()
    assert sum(map(len, widget.buffers)) == 1_600_000
    assert widget.snapshot["sources"]
    ref = weakref.ref(fig)
    fig.close()
    assert widget.buffers == []
    assert widget.snapshot == {}
    assert vs._last_figure is None
    del fig
    gc.collect()
    assert ref() is None
    widget.close()


def test_widget_close_allows_redisplay_but_ignores_late_hello_and_update():
    fig = vs.subplots(1, 1)
    try:
        points = fig.scatter([0, 1], [4, 5])
        widget = fig._ensure_widget()
        widget._receive(widget, {"type": "hello", "viewId": "old", "transportVersion": 3}, [])
        assert widget._views and widget._transfer_timer is not None
        widget.close()
        points.set_data(y=[6, 7])
        widget._receive(widget, {"type": "hello", "viewId": "old", "transportVersion": 3}, [])
        widget._update()
        assert not widget._views and widget._transfer_timer is None
        assert widget.snapshot == {} and widget.buffers == []
        assert fig._widget is None and not fig._listeners
        assert vs._last_figure is fig
        replacement = fig._ensure_widget()
        assert replacement is not widget
        assert replacement.snapshot == fig.snapshot()
        assert sum(map(len, replacement.buffers)) == 32
        widget.close()
        assert fig._widget is replacement
    finally:
        fig.close()


def test_close_cancels_pending_export_and_preserves_newer_current_figure():
    older = vs.figure()
    newer = vs.subplots(1, 1)
    widget = older._ensure_widget()
    try:
        async def run():
            pending = asyncio.create_task(widget.export_png(timeout=1))
            await asyncio.sleep(0)
            assert widget._export_requests
            older.close()
            with pytest.raises(RuntimeError, match="closed during export"):
                await pending
        asyncio.run(run())
        assert not widget._export_requests
        assert vs.plot([3]).figure is newer
    finally:
        older.close()
        newer.close()
    assert vs._last_figure is None


def test_failed_initial_state_can_be_redisplayed_without_leaving_a_subscription(monkeypatch):
    fig = vs.figure()
    try:
        fig.plot([1, 2])
        def fail(*_):
            raise RuntimeError("initial buffer unavailable")
        with monkeypatch.context() as patch:
            patch.setattr(fig, "_data_bytes", fail)
            with pytest.raises(RuntimeError, match="initial buffer unavailable"):
                fig._ensure_widget()
        assert fig._listeners == [] and fig._widget is None
        restored = fig._ensure_widget()
        assert restored.snapshot == fig.snapshot()
        assert fig._listeners == [restored._update]
    finally:
        fig.close()


def test_closing_from_a_trait_observer_leaves_the_model_empty():
    fig = vs.figure()
    try:
        layer = fig.plot([1, 2])
        widget = fig._ensure_widget()
        widget.observe(lambda change: widget.close(), names="buffers")
        layer.set_data(y=[3, 4])
        assert widget._vesora_closed
        assert widget.snapshot == {} and widget.buffers == []
        assert fig._ensure_widget().snapshot == fig.snapshot()
    finally:
        fig.close()
