"""Vesora: Python data APIs backed by one shared TypeScript visualization engine."""
from __future__ import annotations
from typing import Any
from .figure import Figure, Layer, Panel, Annotation, SelectionLink, SurfaceSlice, PROTOCOL_VERSION, EXTENDED_PROTOCOL_VERSION, STATISTICS_PROTOCOL_VERSION, LINKED_PROTOCOL_VERSION, PRESENTATION_PROTOCOL_VERSION, QUALITY_PROTOCOL_VERSION, SCENE3D_PROTOCOL_VERSION, OBSERVATION_PROTOCOL_VERSION, ADVANCED_PROTOCOL_VERSION
from .analysis import create_run_comparison, link_observations, ObservationController, query_ecdf

__version__ = "1.1.1"
__all__ = ["Figure", "Layer", "Panel", "Annotation", "SelectionLink", "SurfaceSlice", "figure", "subplots", "plot", "plot3d", "fill_between", "scatter", "heatmap", "surface", "scatter3d", "hist", "bar", "barh", "boxplot", "show", "savefig", "process_events"]
__all__ += ["ecdf", "ccdf", "spectrogram", "event_timeline", "errorbar", "contour", "contourf", "quiver", "parallel_coordinates", "pareto_front", "phase_portrait", "hysteresis", "ternary", "create_run_comparison", "link_observations", "ObservationController"]
__all__ += ["query_ecdf"]
_last_figure: Figure | None = None


def _release_current_figure(closed: Figure) -> None:
    global _last_figure
    if _last_figure is closed:
        _last_figure = None


def figure(**options: Any) -> Figure:
    global _last_figure
    _last_figure = Figure(**options)
    return _last_figure


def subplots(rows: int, cols: int, *, sharex: bool = False, sharey: bool = False, kinds: Any = None, **options: Any) -> Figure:
    """Create a panel grid, optionally declaring a 2D/3D kind for each cell."""
    global _last_figure
    result = Figure(**options)
    result._set_layout(rows, cols, sharex=sharex, sharey=sharey, kinds=kinds)
    _last_figure = result
    return result


def _convenience(method: str, *args: Any, **options: Any) -> Layer:
    target = _last_figure
    if target is None or target._closed:
        target = figure()
    return getattr(target, method)(*args, **options)


def plot(*args: Any, **options: Any) -> Layer:
    return _convenience("plot", *args, **options)


def plot3d(*args: Any, **options: Any) -> Layer:
    return _convenience("plot3d", *args, **options)


def fill_between(x: Any, lower: Any, upper: Any, **options: Any) -> Layer:
    return _convenience("fill_between", x, lower, upper, **options)


def scatter(*args: Any, **options: Any) -> Layer:
    return _convenience("scatter", *args, **options)


def heatmap(*args: Any, **options: Any) -> Layer:
    return _convenience("heatmap", *args, **options)


def surface(*args: Any, **options: Any) -> Layer:
    return _convenience("surface", *args, **options)


def scatter3d(*args: Any, **options: Any) -> Layer:
    return _convenience("scatter3d", *args, **options)


def hist(*args: Any, **options: Any) -> Layer:
    return _convenience("hist", *args, **options)


def bar(*args: Any, **options: Any) -> Layer:
    return _convenience("bar", *args, **options)


def barh(*args: Any, **options: Any) -> Layer:
    return _convenience("barh", *args, **options)


def boxplot(*args: Any, **options: Any) -> Layer:
    return _convenience("boxplot", *args, **options)


def ecdf(*args: Any, **options: Any) -> Layer:
    return _convenience("ecdf", *args, **options)


def ccdf(*args: Any, **options: Any) -> Layer:
    return _convenience("ccdf", *args, **options)


def spectrogram(*args: Any, **options: Any) -> Layer:
    return _convenience("spectrogram", *args, **options)


def event_timeline(*args: Any, **options: Any) -> Layer:
    return _convenience("event_timeline", *args, **options)


def errorbar(*args: Any, **options: Any) -> Layer:
    return _convenience("errorbar", *args, **options)


def contour(*args: Any, **options: Any) -> Layer:
    return _convenience("contour", *args, **options)


def contourf(*args: Any, **options: Any) -> Layer:
    return _convenience("contourf", *args, **options)


def quiver(*args: Any, **options: Any) -> Layer:
    return _convenience("quiver", *args, **options)


def parallel_coordinates(*args: Any, **options: Any) -> Layer:
    return _convenience("parallel_coordinates", *args, **options)


def pareto_front(*args: Any, **options: Any) -> Layer:
    return _convenience("pareto_front", *args, **options)


def phase_portrait(*args: Any, **options: Any) -> Layer:
    return _convenience("phase_portrait", *args, **options)


def hysteresis(*args: Any, **options: Any) -> Layer:
    return _convenience("hysteresis", *args, **options)


def ternary(*args: Any, **options: Any) -> Layer:
    return _convenience("ternary", *args, **options)


def show(fig: Figure | None = None, **options: Any) -> Any:
    target = fig if fig is not None else _last_figure
    if target is None:
        raise RuntimeError("Create a figure before calling show()")
    return target.show(**options)


def savefig(path: Any, *, fig: Figure | None = None, **options: Any) -> Any:
    target = fig if fig is not None else _last_figure
    if target is None:
        raise RuntimeError("Create a figure before calling savefig()")
    return target.savefig(path, **options)


def process_events() -> None:
    """Process GUI events when a script uses show(block=False)."""
    from .qt import process_events as process
    process()
