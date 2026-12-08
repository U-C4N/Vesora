"""Declarative Python facade. Rendering is performed exclusively by the JS engine."""
from __future__ import annotations

import copy
import math
import re
import struct
import threading
import uuid
from collections import defaultdict
from pathlib import Path
from typing import Any, Callable

from .numeric import NumericData, ChunkedNumericData, as_numeric, numeric_range
from . import statistics as _statistics
from . import presentation as _presentation
from . import observation as _observation
from . import advanced as _advanced

PROTOCOL_VERSION = 1
EXTENDED_PROTOCOL_VERSION = 2
STATISTICS_PROTOCOL_VERSION = 3
LINKED_PROTOCOL_VERSION = 4
PRESENTATION_PROTOCOL_VERSION = _presentation.PRESENTATION_PROTOCOL_VERSION
QUALITY_PROTOCOL_VERSION = _presentation.QUALITY_PROTOCOL_VERSION
SCENE3D_PROTOCOL_VERSION = 7
OBSERVATION_PROTOCOL_VERSION = _observation.OBSERVATION_PROTOCOL_VERSION
ADVANCED_PROTOCOL_VERSION = _advanced.ADVANCED_PROTOCOL_VERSION
_MAX_SAFE_SELECTION_SEQUENCE = 2**53 - 1
_STYLES = {"color", "size", "width", "opacity", "label", "colormap", "representation", "colorDomain", "colorbarLabel", "shading", "wireframe"}
_BAND_STYLES = {"color", "opacity", "label"}


def _default_host() -> str:
    try:
        from IPython import get_ipython
        shell = get_ipython()
        if shell is not None and (shell.__class__.__name__ == "ZMQInteractiveShell" or getattr(shell, "kernel", None) is not None):
            return "notebook"
    except ImportError:
        pass
    return "desktop"


def _id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex}"


def _array(value: Any, name: str) -> NumericData:
    return as_numeric(value, name)


def _domain(value: Any, name: str, scale: str = "linear") -> list[float]:
    if len(value) != 2:
        raise ValueError(f"{name} must have two bounds")
    result = [float(value[0]), float(value[1])]
    if not all(math.isfinite(v) for v in result) or result[0] >= result[1]:
        raise ValueError(f"{name} must contain increasing finite bounds")
    if scale == "log" and result[0] <= 0:
        raise ValueError(f"{name} must be positive for a logarithmic axis")
    if scale == "time" and any(abs(bound) > 8.64e15 for bound in result):
        raise ValueError(f"{name} must be within the JavaScript Date range")
    return result


def _view(value: Any, kind: str) -> dict[str, Any]:
    """Validate and copy a complete view, including optional auto domains."""
    if not isinstance(value, dict) or value.get("kind") != kind:
        raise ValueError("View cannot change figure dimensionality")
    view = copy.deepcopy(value)
    if view.get("projection", "cartesian") not in ("cartesian", "parallel", "ternary") or kind != "2d" and "projection" in view:
        raise ValueError("Projection must be cartesian, parallel or ternary in a 2D view")
    for axis in "xyz":
        scale = view.get(f"{axis}Scale")
        if scale not in ("linear", "log", "time"):
            raise ValueError("Invalid viewer scale")
        if scale == "time" and (kind != "2d" or axis == "z"):
            raise ValueError("Time scales support x and y axes of 2D figures only")
        key = f"{axis}Domain"
        if view.get(key) is None:
            view.pop(key, None)
        else:
            view[key] = _domain(view[key], key, scale)
        if not isinstance(view.get(f"{axis}Label"), str):
            raise ValueError("Viewer labels must be strings")
        format_key = f"{axis}Format"
        if format_key in view:
            if axis == "z":
                raise ValueError("Axis formats support x and y axes only")
            if view[format_key] is None:
                view.pop(format_key)
            else:
                view[format_key] = _presentation.axis_format(view[format_key])
                if view[format_key]["kind"] == "date" and key in view:
                    _domain(view[key], key, "time")
    camera = view.get("camera")
    if not isinstance(camera, dict) or set(camera) != {"azimuth", "elevation", "distance"}:
        raise ValueError("Invalid viewer camera")
    if not all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in camera.values()) or camera["distance"] <= 0:
        raise ValueError("Camera values must be finite and distance positive")
    pan = view.get("pan3d", [0, 0])
    if not isinstance(pan, (list, tuple)) or len(pan) != 2 or not all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in pan):
        raise ValueError("3D pan must contain two finite numbers")
    view["pan3d"] = list(pan)
    if "boxAspect" in view:
        aspect = view["boxAspect"]
        if kind != "3d" or not isinstance(aspect, (list, tuple)) or len(aspect) != 3 or any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v <= 0 for v in aspect):
            raise ValueError("box_aspect requires three positive finite numbers in a 3D view")
        view["boxAspect"] = list(aspect)
    if "equalAspect" in view and (kind != "3d" or not isinstance(view["equalAspect"], bool)):
        raise ValueError("equal_aspect requires a boolean in a 3D view")
    return view


def _bookmark_name(name: Any) -> str:
    if not isinstance(name, str):
        raise TypeError("Bookmark name must be a string")
    name = name.strip()
    if not name:
        raise ValueError("Bookmark name must not be empty")
    return name


def _style(values: dict[str, Any]) -> dict[str, Any]:
    result = dict(values)
    if "color_domain" in result:
        result["colorDomain"] = result.pop("color_domain")
    if "colorbar_label" in result:
        if "colorbarLabel" in result:
            raise TypeError("Supply only one of colorbar_label and colorbarLabel")
        result["colorbarLabel"] = result.pop("colorbar_label")
    unknown = result.keys() - _STYLES
    if unknown:
        raise TypeError(f"Unknown style option(s): {', '.join(sorted(unknown))}")
    for key in ("color", "label", "colorbarLabel"):
        if key in result and not isinstance(result[key], str):
            raise TypeError(f"{key} must be a string")
    if "color" in result and result["color"].lower() not in {"blue", "red", "green", "orange", "purple", "black", "white", "cyan", "yellow"} and not re.fullmatch(r"#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})", result["color"]):
        raise ValueError("Colors must be #RGB, #RRGGBB or a supported named color")
    for key in ("size", "width", "opacity"):
        if key in result:
            result[key] = float(result[key])
            if not math.isfinite(result[key]) or result[key] < 0 or (key != "opacity" and result[key] == 0):
                raise ValueError(f"{key} must be finite and {'nonnegative' if key == 'opacity' else 'positive'}")
    if result.get("opacity", 1) > 1:
        raise ValueError("opacity must be between zero and one")
    if "colormap" in result and result["colormap"] not in ("viridis", "magma"):
        raise ValueError("colormap must be 'viridis' or 'magma'")
    if "representation" in result and result["representation"] not in ("auto", "points", "density"):
        raise ValueError("representation must be 'auto', 'points', or 'density'")
    if "colorDomain" in result:
        result["colorDomain"] = _domain(result["colorDomain"], "color_domain")
    if "shading" in result and result["shading"] not in ("unlit", "smooth"):
        raise ValueError("shading must be 'unlit' or 'smooth'")
    if "wireframe" in result and not isinstance(result["wireframe"], bool):
        raise TypeError("wireframe must be a boolean")
    return result


def _annotation(kind: str, values: dict[str, Any]) -> dict[str, Any]:
    """Validate a complete annotation before committing any scene changes."""
    coordinates = {"text": {"x", "y", "text"}, "hline": {"y"}, "vline": {"x"}}[kind]
    style_names = {"color", "width", "opacity", "fontSize"}
    values = dict(values)
    if "font_size" in values:
        values["fontSize"] = values.pop("font_size")
    unknown = values.keys() - coordinates - style_names
    if unknown:
        raise TypeError(f"Unknown annotation option(s): {', '.join(sorted(unknown))}")
    result: dict[str, Any] = {}
    for name in coordinates:
        value = values.get(name)
        if name == "text":
            if not isinstance(value, str):
                raise TypeError("Annotation text must be a string")
        else:
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
                raise ValueError(f"Annotation {name} must be finite")
            value = float(value)
        result[name] = value
    for name in ("width", "opacity", "fontSize"):
        if name in values and (isinstance(values[name], bool) or not isinstance(values[name], (int, float))):
            raise TypeError(f"Annotation {name} must be a number")
    style = _style({name: value for name, value in values.items() if name in {"color", "width", "opacity"}})
    if "fontSize" in values:
        size = values["fontSize"]
        if isinstance(size, bool) or not isinstance(size, (int, float)) or not math.isfinite(size) or size <= 0:
            raise ValueError("Annotation font_size must be positive and finite")
        style["fontSize"] = float(size)
    result["style"] = style
    return result


def _prepare(kind: str, *args: Any, **kwargs: Any) -> dict[str, NumericData]:
    colors = kwargs.pop("color", kwargs.pop("values", None))
    if kind == "band":
        if len(args) != 3:
            raise TypeError("fill_between expects x, lower, upper")
        if colors is not None:
            raise TypeError("Bands do not support scalar colors")
        values = {name: _array(value, name) for name, value in zip(("x", "lower", "upper"), args)}
    elif kind in ("line", "scatter"):
        if len(args) == 1:
            y = _array(args[0], "y")
            args = (numeric_range(y.size), y)
        if len(args) != 2:
            raise TypeError(f"{kind} expects y or x, y")
        values = {"x": _array(args[0], "x"), "y": _array(args[1], "y")}
    elif kind in ("scatter3d", "line3d"):
        if len(args) != 3:
            raise TypeError(f"{kind} expects x, y, z")
        values = {k: _array(v, k) for k, v in zip(("x", "y", "z"), args)}
    else:
        if len(args) == 1:
            z = _array(args[0], "z")
            if z.ndim != 2:
                raise ValueError(f"{kind} z must be a 2D array")
            x = kwargs.pop("x", None)
            y = kwargs.pop("y", None)
            values = {"x": numeric_range(z.shape[1]) if x is None else _array(x, "x"),
                      "y": numeric_range(z.shape[0]) if y is None else _array(y, "y"), "z": z}
        elif len(args) == 3:
            values = {k: _array(v, k) for k, v in zip(("x", "y", "z"), args)}
        else:
            raise TypeError(f"{kind} expects z or x, y, z")
    if kwargs:
        raise TypeError(f"Unknown data arguments: {', '.join(kwargs)}")
    if kind in ("line", "scatter", "scatter3d", "line3d", "band"):
        if any(a.ndim != 1 for a in values.values()):
            raise ValueError(f"{kind} coordinates must be 1D arrays")
        if len({a.size for a in values.values()}) != 1:
            raise ValueError("Coordinate arrays must have matching lengths")
        if kind == "band":
            previous = -math.inf
            for value in values["x"]:
                if not math.isfinite(value) or value <= previous:
                    raise ValueError("Band x coordinates must be finite and strictly increasing")
                previous = value
            if any(math.isfinite(lo) and math.isfinite(hi) and lo > hi for lo, hi in zip(values["lower"], values["upper"])):
                raise ValueError("Band lower bounds must not exceed upper bounds")
    else:
        x, y, z = values["x"], values["y"], values["z"]
        if x.ndim != 1 or y.ndim != 1 or z.ndim != 2 or z.shape != (y.size, x.size):
            raise ValueError("Grid requires 1D x/y and z.shape == (len(y), len(x))")
        minimum = 2 if kind == "surface" else 1
        if x.size < minimum or y.size < minimum:
            raise ValueError(f"{kind} needs at least {minimum} coordinate(s) on each axis")
        for name, a in (("x", x), ("y", y)):
            previous = -math.inf
            for value in a:
                if not math.isfinite(value) or value <= previous:
                    raise ValueError(f"Grid {name} coordinates must be finite and strictly increasing")
                previous = value
    if colors is not None:
        if kind == "heatmap":
            raise ValueError("Grid colors are determined by z; separate scalar colors are not supported")
        color = _array(colors, "color")
        expected = values["z"].shape if kind in ("heatmap", "surface") else values["x"].shape
        if color.shape != expected:
            raise ValueError("Scalar colors must match the coordinate data shape")
        values["color"] = color
    return values


class Layer:
    """Mutable handle; setters atomically publish a new shared-engine snapshot."""
    def __init__(self, figure: Figure, layer_id: str):
        self.figure, self.id = figure, layer_id

    def _spec(self) -> dict[str, Any]:
        self.figure._ensure_open()
        for layer in self.figure._spec["layers"]:
            if layer["id"] == self.id:
                return layer
        raise RuntimeError("Layer has been removed")

    def set_semantics(self, channels: dict[str, Any]) -> Layer:
        """Patch channel declarations; units and external transforms are inert metadata.

        A value replaces the entire channel declaration; None removes it. Data updates
        preserve declarations, so callers must replace them when data meaning changes.
        """
        if type(channels) is not dict or any(type(name) is not str for name in channels):
            raise ValueError("Semantics patches must be plain channel-keyed dictionaries")
        with self.figure._lock:
            layer = self._spec()
            if channels.keys() - layer["data"].keys():
                raise ValueError("Semantics patch references an unknown layer channel")
            updates = {}
            for channel, declaration in channels.items():
                data_id = layer["data"][channel]
                validated = None if declaration is None else _observation.validate_source_semantics(declaration)
                if data_id in updates and not _observation.same_declaration(updates[data_id], validated):
                    raise ValueError("Aliased channels cannot receive conflicting source declarations")
                updates[data_id] = validated
            if not updates:
                return self
            sources = copy.deepcopy(self.figure._spec.get("semantics", {}).get("sources", {}))
            for data_id, declaration in updates.items():
                if declaration is None:
                    sources.pop(data_id, None)
                else:
                    sources[data_id] = declaration
            candidate = {"schemaVersion": 1, "sources": sources}
            _observation.validate_semantics(candidate, [item[0] for item in self.figure._sources.values()])
            if sources:
                self.figure._spec["semantics"] = candidate
                self.figure._spec["protocolVersion"] = max(self.figure._spec["protocolVersion"], OBSERVATION_PROTOCOL_VERSION)
            else:
                self.figure._spec.pop("semantics", None)
            self.figure._publish()
        return self

    def get_semantics(self) -> dict[str, Any]:
        """Return detached declarations keyed by this layer's existing channels."""
        with self.figure._lock:
            layer = self._spec()
            sources = self.figure._spec.get("semantics", {}).get("sources", {})
            return {channel: copy.deepcopy(sources[data_id]) for channel, data_id in layer["data"].items() if data_id in sources}

    def set_data(self, *args: Any, **kwargs: Any) -> Layer:
        """Replace supplied channels. An explicit color=None or values=None removes scalar colors."""
        if self._spec()["kind"] in _advanced.KINDS:
            self.figure._update_advanced_data(self._spec(), args, kwargs)
            return self
        if any(item["targetLayerId"] == self.id for item in self.figure._spec.get("slices", [])):
            raise ValueError("A bound surface slice is read-only; update the source or slice index")
        if self._spec()["kind"] in ("hist", "bar", "boxplot", "line", "scatter", "band"):
            self.figure._update_layer_data(self._spec(), args, kwargs)
            return self
        with self.figure._lock:
            layer = self._spec()
            self.figure._ensure_unlinked_data(self.id)
            current = self.figure._layer_arrays(layer)
            if "values" in kwargs:
                if "color" in kwargs:
                    raise TypeError("Supply only one of values and color")
                kwargs["color"] = kwargs.pop("values")
            if not args:
                unknown = kwargs.keys() - {"x", "y", "z", "color"}
                if unknown:
                    raise TypeError(f"Unknown data channels: {', '.join(unknown)}")
                changed = set(kwargs)
                current.update(kwargs)
                names = ("x", "y", "z") if layer["kind"] in ("surface", "heatmap", "scatter3d", "line3d") else ("x", "y")
                arrays = _prepare(layer["kind"], *(current[name] for name in names), color=current.get("color"))
            else:
                arrays = _prepare(layer["kind"], *args, **kwargs)
                changed = set(arrays)
                if "color" not in kwargs and "color" in current:
                    if current["color"].shape != arrays["z" if layer["kind"] == "surface" else "x"].shape:
                        raise ValueError("Update scalar colors when changing the point count")
                    arrays["color"] = current["color"]
            self.figure._validate_layer_candidate(layer, arrays, self.figure._spec.get("categories", {}))
            slices = self.figure._prepare_surface_slices(layer, arrays, changed)
            self.figure._commit_layer_arrays(layer, arrays, changed, self.figure._spec.get("categories", {}))
            for target, slice_arrays in slices:
                self.figure._commit_layer_arrays(target, slice_arrays, set(slice_arrays), self.figure._spec.get("categories", {}))
            self.figure._publish()
        return self

    def enable_streaming(self, *, max_points: int) -> Layer:
        """Keep a bounded numeric 2D line/scatter window for append_data()."""
        if isinstance(max_points, bool) or not isinstance(max_points, int) or not 0 < max_points <= 2**32 - 1:
            raise ValueError("max_points must be a positive integer at most 2**32 - 1")
        with self.figure._lock:
            if any(item["targetLayerId"] == self.id for item in self.figure._spec.get("slices", [])):
                raise ValueError("A bound surface slice cannot enable streaming")
            layer = self._spec()
            previous = self.figure._streams.get(self.id)
            if previous is not None:
                if previous["maxPoints"] != max_points:
                    raise ValueError("Disable streaming before changing max_points")
                return self
            self.figure._ensure_unlinked_data(self.id)
            if layer["kind"] not in ("line", "scatter") or layer.get("categorical") or self.figure._panel_view(layer.get("panelId", "main"))["kind"] != "2d":
                raise ValueError("Streaming supports numeric 2D line and scatter layers only")
            arrays = self.figure._layer_arrays(layer)
            self.figure._reset_stream(layer, arrays, max_points)
            self.figure._publish()
        return self

    def disable_streaming(self) -> Layer:
        """Keep the current window as ordinary static source data."""
        with self.figure._lock:
            layer = self._spec()
            if self.id not in self.figure._streams:
                return self
            self.figure._streams.pop(self.id)
            for source_id in layer["data"].values():
                descriptor, values = self.figure._sources[source_id]
                self.figure._sources[source_id] = (descriptor, NumericData(values.dtype, values.shape, values.tobytes()))
            self.figure._publish()
        return self

    def append_data(self, **channels: Any) -> Layer:
        """Atomically append all existing channels, retaining at most max_points."""
        self.figure.append_data_batch([(self, channels)])
        return self

    def _prepare_append(self, channels: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any], float] | None:
        """Prepare one append under the figure lock without changing canonical data."""
        with self.figure._lock:
            layer = self._spec()
            self.figure._ensure_unlinked_data(self.id)
            state = self.figure._streams.get(self.id)
            if state is None:
                raise RuntimeError("Call enable_streaming(max_points=...) before append_data()")
            current = self.figure._layer_arrays(layer)
            if channels.keys() != current.keys():
                raise ValueError("Append must provide exactly all existing data channels")
            arrays = _prepare(layer["kind"], channels["x"], channels["y"], color=channels.get("color"))
            if any(arrays[name].dtype != current[name].dtype for name in arrays):
                raise TypeError("Streaming append must preserve each channel's dtype")
            count = arrays["x"].size
            if not count:
                return None
            if state["nextSequence"] + count > 2**53 - 1 or state["revision"] >= 2**53 - 1 or any(self.figure._sources[source][0]["version"] >= 2**53 - 1 for source in layer["data"].values()):
                raise ValueError("Streaming sequence exceeds the JavaScript safe integer range")
            view = self.figure._panel_view(layer.get("panelId", "main"))
            for axis in "xy":
                if view[axis + "Scale"] == "time" or view.get(axis + "Format", {}).get("kind") == "date":
                    if any(math.isfinite(value) and abs(value) > 8.64e15 for value in arrays[axis]):
                        raise ValueError("Time coordinates must be within the JavaScript Date range")
            if layer["kind"] == "line" and layer["visible"] and self.figure._spec.get("hoverMode") == "x":
                # History was checked at opt-in/format changes; only inspect the
                # incoming batch and its boundary, never rescan the live window.
                previous = self.figure._stream_last_x.get(self.id, -math.inf)
                for value in arrays["x"]:
                    if not math.isfinite(value) or value <= previous:
                        raise ValueError("Shared x hover requires finite strictly increasing line x coordinates")
                    previous = value
            updated = {name: value.append(arrays[name], state["maxPoints"]) for name, value in current.items()}
            patches = []
            writes = {}
            for name, value in updated.items():
                source_id = layer["data"][name]
                previous = self.figure._sources[source_id][0]
                descriptor = self.figure._descriptor(source_id, value, previous["version"] + 1)
                writes[source_id] = (descriptor, value)
                patches.append({"channel": name, "sourceId": source_id, "baseVersion": previous["version"],
                                "descriptor": self.figure._descriptor(source_id, arrays[name], descriptor["version"]),
                                "buffer": arrays[name].tobytes()})
            retained = updated["x"].size
            next_state = {**state, "nextSequence": state["nextSequence"] + count, "revision": state["revision"] + 1,
                          "retained": retained, "evicted": state["nextSequence"] + count - retained}
            change = {"kind": "append", "layerId": self.id, "channels": patches, "state": next_state}
            return writes, change, next(reversed(tuple(arrays["x"])))

    def set_options(self, **options: Any) -> Layer:
        if self._spec()["kind"] in _advanced.KINDS:
            with self.figure._lock:
                layer = self._spec()
                self.figure._ensure_unlinked_data(self.id)
                if layer["kind"] == "spectrogram" and ("sequenceStart" in options or "sequenceEnd" in options):
                    raise ValueError("Spectrogram sequence metadata is owned by append_rows")
                arrays = self.figure._layer_arrays(layer)
                candidate = _advanced.options_for(layer["kind"], {**layer["options"], **_advanced.normalize_options(options)}, arrays)
                if layer["kind"] == "parallelCoordinates" and [axis["key"] for axis in candidate["axes"]] != [axis["key"] for axis in layer["options"]["axes"]]:
                    raise ValueError("Parallel axis keys/order cannot change; replace the layer to reorder columns")
                resized = layer["kind"] == "spectrogram" and candidate["maxRows"] != layer["options"]["maxRows"]
                if resized:
                    rows, width = min(arrays["y"].size, candidate["maxRows"]), arrays["x"].size
                    arrays = dict(arrays)
                    for channel, shape in (("y", (rows,)), ("z", (rows,width))):
                        count = math.prod(shape)*arrays[channel].dtype.itemsize
                        arrays[channel] = NumericData(arrays[channel].dtype, shape, arrays[channel].tobytes()[-count:] if count else b"")
                    candidate.update(sequenceStart=0, sequenceEnd=rows)
                _advanced.validate(layer["kind"], arrays, candidate)
                self.figure._validate_layer_candidate({**layer, "options": candidate}, arrays, self.figure._spec.get("categories", {}))
                if resized:
                    self.figure._commit_layer_arrays(layer,arrays,{"y","z"},self.figure._spec.get("categories", {}))
                    self.figure._streams[self.id] = {"streamId": _id("stream"), "maxPoints": candidate["maxRows"],
                        "nextSequence": candidate["sequenceEnd"], "revision": 0, "retained": candidate["sequenceEnd"], "evicted": 0}
                layer["options"] = candidate
            self.figure._publish()
            return self
        with self.figure._lock:
            previous = self._spec()
            self.figure._ensure_unlinked_data(self.id)
            if previous["kind"] not in ("hist", "bar", "boxplot"):
                raise TypeError("set_options is only supported by statistical layers")
            for source, target in (("bar_width", "barWidth"), ("box_width", "boxWidth")):
                if source in options:
                    if target in options:
                        raise TypeError(f"Supply only one of {source} and {target}")
                    options[target] = options.pop(source)
            next_options = _statistics.options(previous["kind"], {**previous["options"], **options})
            if next_options.get("orientation") != previous["options"].get("orientation"):
                raise ValueError("Layer orientation cannot change after creation")
            candidate = {**previous, "options": next_options}
            self.figure._validate_layer_candidate(candidate, self.figure._layer_arrays(previous), self.figure._spec.get("categories", {}))
            previous["options"] = next_options
        self.figure._publish()
        return self

    def append_rows(self, time: Any, values: Any) -> Layer:
        """Append precomputed spectrogram rows without modifying an earlier capture."""
        with self.figure._lock:
            layer = self._spec()
            if layer["kind"] != "spectrogram":
                raise TypeError("append_rows is supported by spectrogram layers")
            self.figure._ensure_unlinked_data(self.id)
            current = self.figure._layer_arrays(layer)
            incoming = {"x": current["x"], "y": _advanced.vector(time, "time"), "z": _array(values, "values")}
            if incoming["z"].ndim == 1 and incoming["z"].size == incoming["y"].size*current["x"].size:
                incoming["z"] = NumericData(incoming["z"].dtype, (incoming["y"].size,current["x"].size), incoming["z"].tobytes())
            incoming_options = {**layer["options"], "sequenceStart": 0, "sequenceEnd": incoming["y"].size,
                                "maxRows": max(layer["options"]["maxRows"], incoming["y"].size)}
            _advanced.validate("spectrogram", incoming, incoming_options)
            if incoming["y"].dtype != current["y"].dtype or incoming["z"].dtype != current["z"].dtype:
                raise TypeError("Spectrogram appends must preserve time/value dtypes")
            count = incoming["y"].size
            if not count:
                return self
            times = current["y"]
            last_time = struct.unpack_from("<"+times.dtype.code, times.tobytes(), -times.dtype.itemsize)[0] if times.size else None
            step = _advanced.regular_cadence(incoming["y"], layer.get("spectrogramTimeStep"), last_time)
            end = layer["options"]["sequenceEnd"] + count
            prior_state = self.figure._streams.get(self.id)
            if end > 2**53 - 1 or (prior_state is not None and prior_state["revision"] >= 2**53 - 1):
                raise ValueError("Spectrogram sequence exceeds the safe integer range")
            capacity, width = layer["options"]["maxRows"], current["x"].size
            rows = min(capacity, current["y"].size + count)
            arrays = dict(current)
            patches = []
            for channel, shape in (("y", (rows,)), ("z", (rows, width))):
                source_id = layer["data"][channel]
                version = self.figure._sources[source_id][0]["version"]
                if version >= 2**53 - 1:
                    raise ValueError("Spectrogram source version exceeds the safe integer range")
                byte_limit = math.prod(shape) * current[channel].dtype.itemsize
                addition = incoming[channel].tobytes()
                raw = (current[channel].tobytes() + addition)[-byte_limit:] if byte_limit else b""
                arrays[channel] = NumericData(current[channel].dtype, shape, raw)
                patches.append({"channel": channel, "sourceId": source_id, "baseVersion": version,
                                "descriptor": self.figure._descriptor(source_id, incoming[channel], version + 1),
                                "buffer": addition})
            options = {**layer["options"], "sequenceStart": end - rows, "sequenceEnd": end}
            _advanced.validate("spectrogram", arrays, options)
            self.figure._validate_layer_candidate({**layer, "options": options}, arrays, self.figure._spec.get("categories", {}))
            self.figure._commit_layer_arrays(layer, arrays, {"y", "z"}, self.figure._spec.get("categories", {}))
            layer["options"] = options
            if step is not None:
                layer["spectrogramTimeStep"] = step
            state = self.figure._streams.setdefault(self.id, {"streamId": _id("stream"), "maxPoints": capacity, "revision": 0})
            state.update(nextSequence=end, retained=rows, evicted=end-rows, revision=state["revision"]+1)
            change = {"kind": "spectrogram-rows", "layerId": self.id, "channels": patches, "state": state.copy()}
            self.figure._publish(change if prior_state is not None else None)
        return self

    def set_style(self, **style: Any) -> Layer:
        validated = _style(style)
        with self.figure._lock:
            layer = self._spec()
            if layer["kind"] == "band" and validated.keys() - _BAND_STYLES:
                raise TypeError("Band styles only accept color, opacity and label")
            if layer["kind"] != "surface" and validated.keys() & {"shading", "wireframe"}:
                raise ValueError("shading and wireframe are surface-only styles")
            layer["style"].update(validated)
            if "colorbarLabel" in validated:
                self.figure._spec["protocolVersion"] = max(self.figure._spec["protocolVersion"], QUALITY_PROTOCOL_VERSION)
            if validated.keys() & {"shading", "wireframe"}:
                self.figure._spec["protocolVersion"] = max(self.figure._spec["protocolVersion"], SCENE3D_PROTOCOL_VERSION)
        self.figure._publish()
        return self

    def set_visible(self, visible: bool) -> Layer:
        with self.figure._lock:
            layer = self._spec()
            candidate = {**layer, "visible": bool(visible)}
            self.figure._validate_axis_contract([candidate if item is layer else item for item in self.figure._spec["layers"]], self.figure._spec.get("categories", {}))
            layer["visible"] = candidate["visible"]
        self.figure._publish()
        return self

    def remove(self) -> None:
        with self.figure._lock:
            spec = self._spec()
            if any(item["sourceLayerId"] == self.id for item in self.figure._spec.get("slices", [])):
                raise ValueError("Remove bound slices before removing their source surface")
            if "slices" in self.figure._spec:
                remaining = [item for item in self.figure._spec["slices"] if item["targetLayerId"] != self.id]
                if remaining:
                    self.figure._spec["slices"] = remaining
                else:
                    self.figure._spec.pop("slices")
            self.figure._unlink_member(self.id)
            self.figure._spec["layers"].remove(spec)
            self.figure._streams.pop(self.id, None)
            self.figure._stream_last_x.pop(self.id, None)
            for data_id in spec["data"].values():
                self.figure._release_source(data_id)
        self.figure._publish()


class SurfaceSlice(Layer):
    """A materialized, exact row or column of a surface grid."""

    def set_index(self, index: int) -> SurfaceSlice:
        with self.figure._lock:
            target = self._spec()
            relation = next((item for item in self.figure._spec.get("slices", []) if item["targetLayerId"] == self.id), None)
            if relation is None:
                raise RuntimeError("Surface slice has been removed")
            source = Layer(self.figure, relation["sourceLayerId"])._spec()
            arrays = self.figure._slice_arrays(self.figure._layer_arrays(source), relation["axis"], index)
            self.figure._validate_layer_candidate(target, arrays, self.figure._spec.get("categories", {}))
            self.figure._commit_layer_arrays(target, arrays, set(arrays), self.figure._spec.get("categories", {}))
            relation["index"] = index
        self.figure._publish()
        return self


class SelectionLink:
    """Linked cohort handle. Member arrays stay fixed until the link is removed."""

    def __init__(self, figure: Figure, link_id: str):
        self.figure, self.id = figure, link_id

    def _spec(self) -> dict[str, Any]:
        self.figure._ensure_open()
        link = self.figure._spec.get("selectionLink")
        if link is None or link["id"] != self.id:
            raise RuntimeError("Selection link has been removed")
        return link

    def clear(self) -> SelectionLink:
        """Clear the cohort while retaining aligned sources and linked panels."""
        with self.figure._lock:
            link = self._spec()
            next_sequence = link["sequence"] + 1
            if next_sequence > _MAX_SAFE_SELECTION_SEQUENCE:
                raise ValueError("Linked selection sequence must be a nonnegative JavaScript safe integer")
            link.pop("selection", None)
            link["sequence"] = next_sequence
        self.figure._publish()
        return self

    def remove(self) -> None:
        """Unlink the panels and allow member data/options updates again."""
        with self.figure._lock:
            self._spec()
            self.figure._spec.pop("selectionLink")
            self.figure._selection_event_sequence = -1
        self.figure._publish()


class Annotation:
    """Mutable data-coordinate annotation belonging to one figure panel."""

    def __init__(self, figure: Figure, annotation_id: str):
        self.figure, self.id = figure, annotation_id

    def _spec(self) -> dict[str, Any]:
        self.figure._ensure_open()
        for annotation in self.figure._spec.get("annotations", []):
            if annotation["id"] == self.id:
                return annotation
        raise RuntimeError("Annotation has been removed")

    def update(self, **options: Any) -> Annotation:
        with self.figure._lock:
            previous = self._spec()
            values = {key: value for key, value in previous.items() if key in {"x", "y", "text"}}
            values.update(previous["style"])
            values.update(options)
            validated = _annotation(previous["kind"], values)
            previous.update(validated)
        self.figure._publish()
        return self

    def remove(self) -> None:
        with self.figure._lock:
            annotation = self._spec()
            self.figure._spec["annotations"].remove(annotation)
            if not self.figure._spec["annotations"]:
                self.figure._spec.pop("annotations")
        self.figure._publish()


class Panel(_advanced.AdvancedMethods):
    """A lightweight handle; data, hosts and exports belong to its figure."""

    def __init__(self, figure: Figure, panel_id: str):
        self.figure, self.id = figure, panel_id

    def plot(self, *args: Any, **style: Any) -> Layer:
        return self.figure._add("line", args, style, panel_id=self.id)

    def fill_between(self, x: Any, lower: Any, upper: Any, **style: Any) -> Layer:
        return self.figure._add("band", (x, lower, upper), style, panel_id=self.id)

    def scatter(self, x: Any, y: Any, **style: Any) -> Layer:
        return self.figure._add("scatter", (x, y), style, panel_id=self.id)

    def plot3d(self, x: Any, y: Any, z: Any, **style: Any) -> Layer:
        return self.figure._add("line3d", (x, y, z), style, panel_id=self.id)

    def scatter3d(self, x: Any, y: Any, z: Any, **style: Any) -> Layer:
        return self.figure._add("scatter3d", (x, y, z), style, panel_id=self.id)

    def surface(self, *args: Any, **style: Any) -> Layer:
        return self.figure._add("surface", args, style, panel_id=self.id)

    def slice(self, surface: Layer, *, axis: str, index: int, **style: Any) -> SurfaceSlice:
        return self.figure._add_slice(surface, axis, index, style, self.id)

    def heatmap(self, *args: Any, **style: Any) -> Layer:
        return self.figure._add("heatmap", args, style, panel_id=self.id)

    def hist(self, samples: Any, **options: Any) -> Layer:
        return self.figure._add_statistics("hist", (samples,), options, self.id)

    def bar(self, x: Any, values: Any, **options: Any) -> Layer:
        return self.figure._add_statistics("bar", (x, values), {**options, "orientation": "vertical"}, self.id)

    def barh(self, y: Any, values: Any, **options: Any) -> Layer:
        return self.figure._add_statistics("bar", (y, values), {**options, "orientation": "horizontal"}, self.id)

    def boxplot(self, groups: Any, **options: Any) -> Layer:
        return self.figure._add_statistics("boxplot", (groups,), options, self.id)

    def set_categories(self, axis: str, labels: Any) -> Panel:
        self.figure._set_categories(self.id, axis, labels)
        return self

    def set_bar_mode(self, mode: str) -> Panel:
        self.figure._set_bar_mode(self.id, mode)
        return self

    def set_title(self, title: str) -> Panel:
        with self.figure._lock:
            self.figure._ensure_open()
            if "panels" in self.figure._spec:
                self.figure._panel_spec(self.id)["title"] = str(title)
            else:
                self.figure._spec["title"] = str(title)
        self.figure._publish()
        return self

    def set_axes(self, **options: Any) -> Panel:
        self.figure._set_panel_axes(self.id, options)
        return self

    def set_equal_aspect(self, enabled: bool = True) -> Panel:
        self.figure.set_equal_aspect(enabled, panel_id=self.id)
        return self

    def fit_to_data(self) -> Panel:
        self.figure.fit_to_data(panel_id=self.id)
        return self

    def focus_selection(self, bounds: dict[str, Any]) -> Panel:
        self.figure.focus_selection(bounds, panel_id=self.id)
        return self

    def set_axis_format(self, axis: str, format: dict[str, Any] | None) -> Panel:
        self.figure.set_axis_format(axis, format, panel_id=self.id)
        return self

    def text(self, x: float, y: float, text: str, **style: Any) -> Annotation:
        return self.figure._add_annotation("text", {**style, "x": x, "y": y, "text": text}, self.id)

    def axhline(self, y: float, **style: Any) -> Annotation:
        return self.figure._add_annotation("hline", {**style, "y": y}, self.id)

    def axvline(self, x: float, **style: Any) -> Annotation:
        return self.figure._add_annotation("vline", {**style, "x": x}, self.id)


class Figure(_advanced.AdvancedMethods):
    def __init__(self, *, title: str = "", width: int = 800, height: int = 520, kind: str = "2d", theme: Any = None):
        if kind not in ("2d", "3d"):
            raise ValueError("kind must be '2d' or '3d'")
        if isinstance(width, bool) or isinstance(height, bool) or not math.isfinite(width) or not math.isfinite(height) or int(width) != width or int(height) != height or width < 200 or height < 180:
            raise ValueError("width and height must be integers of at least 200 × 180")
        self.id = _id("figure")
        self._lock = threading.RLock()
        self._spec = {"protocolVersion": PROTOCOL_VERSION, "id": self.id, "title": str(title),
                      "width": int(width), "height": int(height), "view": {
                          "kind": kind, "xScale": "linear", "yScale": "linear", "zScale": "linear",
                          "xLabel": "", "yLabel": "", "zLabel": "",
                          "camera": {"azimuth": 35, "elevation": 25, "distance": 3}, "pan3d": [0, 0]}, "layers": []}
        self._sources: dict[str, tuple[dict[str, Any], NumericData]] = {}
        self._streams: dict[str, dict[str, Any]] = {}
        self._stream_last_x: dict[str, float] = {}
        self._last_change: dict[str, Any] | None = None
        self._listeners: list[Callable[[], None]] = []
        self._events: dict[str, list[Callable[[Any], None]]] = defaultdict(list)
        self._observation_controllers: dict[str, Any] = {}
        self._next_observation_controller = 0
        self._host = None
        self._window = None
        self._widget = None
        self._closed = False
        self._selection_event_sequence = -1
        if theme is not None:
            self._spec["theme"] = _presentation.resolve_theme(theme)
            self._spec["protocolVersion"] = QUALITY_PROTOCOL_VERSION if _presentation.FONT_SIZE_TOKENS & self._spec["theme"].keys() else PRESENTATION_PROTOCOL_VERSION

    def _ensure_open(self) -> None:
        if self._closed:
            raise RuntimeError("Figure is closed")

    def _set_layout(self, rows: int, cols: int, *, sharex: bool, sharey: bool, kinds: Any = None) -> None:
        if any(isinstance(value, bool) or not isinstance(value, int) or value <= 0 for value in (rows, cols)):
            raise ValueError("Subplot rows and cols must be positive integers")
        if not isinstance(sharex, bool) or not isinstance(sharey, bool):
            raise TypeError("sharex and sharey must be booleans")
        if kinds is not None and (not isinstance(kinds, (list, tuple)) or len(kinds) != rows or any(not isinstance(row, (list, tuple)) or len(row) != cols or any(kind not in ("2d", "3d") for kind in row) for row in kinds)):
            raise ValueError("kinds must match the subplot grid and contain only '2d' or '3d'")
        has_3d = kinds is not None and any(kind == "3d" for row in kinds for kind in row)
        if has_3d and (sharex or sharey):
            raise ValueError("Shared axes are not supported by grids containing 3D panels")
        with self._lock:
            self._ensure_open()
            if self._spec["view"]["kind"] != "2d" and kinds is None:
                raise ValueError("Subplots support 2D figures only")
            self._spec["protocolVersion"] = max(self._spec["protocolVersion"], SCENE3D_PROTOCOL_VERSION if has_3d else EXTENDED_PROTOCOL_VERSION)
            if kinds is not None:
                self._spec["view"]["kind"] = kinds[0][0]
            self._spec["layout"] = {"rows": rows, "cols": cols, "shareX": sharex, "shareY": sharey}
            panels = []
            for row in range(rows):
                for col in range(cols):
                    panel = {"id": "main" if row == col == 0 else f"panel-{row}-{col}", "row": row, "col": col, "title": ""}
                    if row or col:
                        panel["view"] = copy.deepcopy(self._spec["view"])
                        panel["view"]["kind"] = kinds[row][col] if kinds is not None else "2d"
                    panels.append(panel)
            self._spec["panels"] = panels

    def _panel_spec(self, panel_id: str) -> dict[str, Any]:
        for panel in self._spec.get("panels", []):
            if panel["id"] == panel_id:
                return panel
        raise ValueError(f"Unknown panel: {panel_id}")

    def _panel_view(self, panel_id: str) -> dict[str, Any]:
        return self._spec["view"] if panel_id == "main" else self._panel_spec(panel_id)["view"]

    def _views(self) -> dict[str, dict[str, Any]]:
        views = {"main": copy.deepcopy(self._spec["view"])}
        views.update({panel["id"]: copy.deepcopy(panel["view"]) for panel in self._spec.get("panels", []) if panel["id"] != "main"})
        return views

    def _commit_views(self, views: dict[str, dict[str, Any]]) -> None:
        """Validate every panel before replacing any view."""
        validated = {panel_id: _view(view, self._panel_view(panel_id)["kind"]) for panel_id, view in views.items()}
        self._validate_axis_contract(self._spec["layers"], self._spec.get("categories", {}), validated)
        for panel_id, view in validated.items():
            if panel_id == "main":
                self._spec["view"] = view
            else:
                self._panel_spec(panel_id)["view"] = view
        if any(view.get(axis + "Scale") == "time" or axis + "Format" in view for view in validated.values() for axis in "xy"):
            self._spec["protocolVersion"] = max(self._spec["protocolVersion"], PRESENTATION_PROTOCOL_VERSION)
        if any("boxAspect" in view or "equalAspect" in view for view in validated.values()):
            self._spec["protocolVersion"] = max(self._spec["protocolVersion"], SCENE3D_PROTOCOL_VERSION)

    def _share_view(self, views: dict[str, dict[str, Any]], source_id: str) -> None:
        layout = self._spec.get("layout", {})
        for axis in "xy":
            if layout.get(f"share{axis.upper()}"):
                source = views[source_id]
                for view in views.values():
                    view[f"{axis}Scale"] = source[f"{axis}Scale"]
                    if f"{axis}Domain" in source:
                        view[f"{axis}Domain"] = copy.deepcopy(source[f"{axis}Domain"])
                    else:
                        view.pop(f"{axis}Domain", None)
                    if f"{axis}Format" in source:
                        view[f"{axis}Format"] = copy.deepcopy(source[f"{axis}Format"])
                    else:
                        view.pop(f"{axis}Format", None)

    def panel(self, row: int, col: int) -> Panel:
        with self._lock:
            self._ensure_open()
            layout = self._spec.get("layout", {"rows": 1, "cols": 1})
            if any(isinstance(value, bool) or not isinstance(value, int) for value in (row, col)):
                raise TypeError("Panel row and col must be integers")
            if not (0 <= row < layout["rows"] and 0 <= col < layout["cols"]):
                raise IndexError("Panel position is outside the subplot grid")
            return Panel(self, "main" if row == col == 0 else f"panel-{row}-{col}")

    def _add_annotation(self, kind: str, values: dict[str, Any], panel_id: str = "main") -> Annotation:
        validated = _annotation(kind, values)
        with self._lock:
            self._ensure_open()
            view = self._panel_view(panel_id)
            if view["kind"] != "2d":
                raise ValueError("Annotations support 2D figures only")
            if view.get("projection", "cartesian") != "cartesian":
                raise ValueError("Cartesian annotations cannot be used on a special projection")
            annotation = {"id": _id("annotation"), "kind": kind, **validated}
            if panel_id != "main":
                annotation["panelId"] = panel_id
            self._spec["protocolVersion"] = max(self._spec["protocolVersion"], EXTENDED_PROTOCOL_VERSION)
            self._spec.setdefault("annotations", []).append(annotation)
        self._publish()
        return Annotation(self, annotation["id"])

    def text(self, x: float, y: float, text: str, **style: Any) -> Annotation:
        return self._add_annotation("text", {**style, "x": x, "y": y, "text": text})

    def axhline(self, y: float, **style: Any) -> Annotation:
        return self._add_annotation("hline", {**style, "y": y})

    def axvline(self, x: float, **style: Any) -> Annotation:
        return self._add_annotation("vline", {**style, "x": x})

    @staticmethod
    def _descriptor(data_id: str, array: NumericData, version: int) -> dict[str, Any]:
        return {"id": data_id, "dtype": array.dtype.name, "shape": list(array.shape), "version": version, "byteLength": array.nbytes}

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {"figure": copy.deepcopy(self._spec), "sources": [copy.deepcopy(v[0]) for v in self._sources.values()]}

    def get_observation(self) -> dict[str, Any] | None:
        """Return a detached attached record, if any; live exports do not attach one."""
        with self._lock:
            self._ensure_open()
            return copy.deepcopy(self._spec.get("observation"))

    def set_observation_groups(self, groups: Any) -> None:
        self._set_observation_groups(groups)

    def _detach_replaced_observation_controllers(self, groups: Any = ()) -> None:
        if not self._observation_controllers:
            return
        remaining = {group["id"]: group for group in groups}
        for group_id, owner in tuple(self._observation_controllers.items()):
            if group_id in remaining and owner._matches(remaining[group_id]):
                continue
            del self._observation_controllers[group_id]
            owner._detach()

    def _set_observation_groups(self, groups: Any, owner: Any = None) -> None:
        from .analysis import validate_groups
        with self._lock:
            self._ensure_open()
            canonical = validate_groups(self, groups)
            self._detach_replaced_observation_controllers(canonical)
            if canonical:
                self._spec["observationGroups"] = canonical
            else:
                self._spec.pop("observationGroups", None)
            self._spec["protocolVersion"] = max(self._spec["protocolVersion"], ADVANCED_PROTOCOL_VERSION)
            if owner is not None:
                owner._attach()
                self._observation_controllers[owner.id] = owner
        self._publish()

    def link_observations(self, *, dataset_id: str, row_ids: Any, members: Any, id: str | None = None) -> Any:
        from .analysis import link_observations
        return link_observations(self, dataset_id=dataset_id, row_ids=row_ids, members=members, id=id)

    def _release_source(self, data_id: str) -> None:
        if any(data_id in layer["data"].values() for layer in self._spec["layers"]):
            return
        self._sources.pop(data_id, None)
        semantics = self._spec.get("semantics")
        if semantics is not None:
            semantics["sources"].pop(data_id, None)
            if not semantics["sources"]:
                self._spec.pop("semantics")

    def _data_bytes(self, data_id: str, version: int) -> bytes:
        with self._lock:
            descriptor, array = self._sources[data_id]
            if version != descriptor["version"]:
                raise ValueError("Stale data version; fetch a fresh snapshot")
            return array.tobytes(order="C")

    def _publish(self, change: dict[str, Any] | None = None) -> None:
        import logging
        with self._lock:
            # Python has no snapshot importer; nevertheless never carry an attached
            # capture record through a successful canonical scene mutation.
            self._spec.pop("observation", None)
            self._last_change = change
            try:
                for listener in tuple(self._listeners):
                    try:
                        listener()
                    except Exception as error:
                        # Data is already committed. A failed observer must not
                        # turn successful acceptance into an ambiguous failure.
                        logging.getLogger(__name__).warning("Vesora change listener failed: %s", error, exc_info=True)
            finally:
                self._last_change = None

    def _reset_stream(self, layer: dict[str, Any], arrays: dict[str, Any], max_points: int) -> None:
        count = arrays["x"].size
        retained = min(count, max_points)
        state = {"streamId": _id("stream"), "maxPoints": max_points, "nextSequence": count,
                 "revision": 0, "retained": retained, "evicted": count - retained}
        for name, values in arrays.items():
            source_id = layer["data"][name]
            previous = self._sources[source_id][0]
            bounded = ChunkedNumericData.from_data(values, max_points)
            self._sources[source_id] = (self._descriptor(source_id, bounded, previous["version"] + 1), bounded)
        self._streams[layer["id"]] = state
        self._stream_last_x[layer["id"]] = next(reversed(tuple(arrays["x"])), -math.inf)

    def _frozen_transfer(self) -> tuple[dict[str, Any], list[bytes], dict[str, Any]]:
        """One revision's owned buffers, independent of subsequent appends."""
        with self._lock:
            snapshot = self.snapshot()
            return snapshot, [self._data_bytes(item["id"], item["version"]) for item in snapshot["sources"]], copy.deepcopy(self._streams)

    @staticmethod
    def _slice_arrays(arrays: dict[str, NumericData], axis: str, index: int) -> dict[str, NumericData]:
        if axis not in ("x", "y"):
            raise ValueError("Slice axis must be 'x' or 'y'")
        if isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < arrays[axis].size:
            raise ValueError("Slice index must identify an existing grid coordinate")
        z = arrays["z"]
        width, size, raw = arrays["x"].size, z.dtype.itemsize, z.tobytes()
        coordinate = arrays["y" if axis == "x" else "x"]
        payload = (b"".join(raw[(row * width + index) * size:(row * width + index + 1) * size] for row in range(arrays["y"].size))
                   if axis == "x" else raw[index * width * size:(index + 1) * width * size])
        return {"x": coordinate, "y": NumericData(z.dtype, (coordinate.size,), payload)}

    def _prepare_surface_slices(self, layer: dict[str, Any], arrays: dict[str, NumericData], changed: set[str]) -> list[tuple[dict[str, Any], dict[str, NumericData]]]:
        relations = [item for item in self._spec.get("slices", []) if item["sourceLayerId"] == layer["id"]]
        if not relations:
            return []
        if changed & {"x", "y"} or arrays["z"].shape != self._layer_arrays(layer)["z"].shape:
            raise ValueError("Remove bound slices before changing surface coordinates or grid shape")
        prepared = []
        for relation in relations:
            target = Layer(self, relation["targetLayerId"])._spec()
            values = self._slice_arrays(arrays, relation["axis"], relation["index"])
            self._validate_layer_candidate(target, values, self._spec.get("categories", {}))
            prepared.append((target, values))
        return prepared

    def _add_slice(self, surface: Layer, axis: str, index: int, style: dict[str, Any], panel_id: str) -> SurfaceSlice:
        validated = _style(style)
        if validated.keys() & {"shading", "wireframe"}:
            raise ValueError("Surface slice styles are line styles")
        with self._lock:
            self._ensure_open()
            if not isinstance(surface, Layer) or surface.figure is not self or surface._spec()["kind"] != "surface":
                raise ValueError("A slice must reference a surface in this figure")
            if self._panel_view(panel_id)["kind"] != "2d":
                raise ValueError("Surface slices require a 2D target panel")
            arrays = self._slice_arrays(self._layer_arrays(surface._spec()), axis, index)
            layer_id = _id("layer")
            layer: dict[str, Any] = {"id": layer_id, "kind": "line", "data": {}, "style": validated, "visible": True}
            if panel_id != "main":
                layer["panelId"] = panel_id
            self._validate_layer_candidate(layer, arrays, self._spec.get("categories", {}))
            self._commit_layer_arrays(layer, arrays, set(arrays), self._spec.get("categories", {}))
            self._spec["layers"].append(layer)
            self._spec.setdefault("slices", []).append({"sourceLayerId": surface.id, "targetLayerId": layer_id, "axis": axis, "index": index})
            self._spec["protocolVersion"] = max(self._spec["protocolVersion"], SCENE3D_PROTOCOL_VERSION)
        self._publish()
        return SurfaceSlice(self, layer_id)

    def append_data_batch(self, updates: Any) -> Figure:
        """Accept a complete multi-layer append atomically; browser rendering is asynchronous.

        Each item is ``(layer, {"x": ..., "y": ...})``. Every existing channel
        is required. A failed validation leaves every layer and stream unchanged.
        """
        if not isinstance(updates, (list, tuple)):
            raise TypeError("Append updates must be a list or tuple of (layer, channels) pairs")
        with self._lock:
            self._ensure_open()
            seen: set[str] = set()
            prepared = []
            for update in updates:
                if not isinstance(update, (list, tuple)) or len(update) != 2:
                    raise TypeError("Each append update must be a (layer, channels) pair")
                layer, channels = update
                if not isinstance(layer, Layer) or layer.figure is not self or layer.id in seen:
                    raise ValueError("Append each layer of this figure at most once")
                if not isinstance(channels, dict):
                    raise TypeError("Append channels must be a dictionary")
                seen.add(layer.id)
                draft = layer._prepare_append(channels)
                if draft is not None:
                    prepared.append(draft)
            if not prepared:
                return self
            for writes, change, last_x in prepared:
                self._sources.update(writes)
                self._streams[change["layerId"]] = copy.deepcopy(change["state"])
                self._stream_last_x[change["layerId"]] = last_x
            changes = [change for _, change, _ in prepared]
            self._publish(changes[0] if len(changes) == 1 else {"kind": "append-batch", "updates": changes})
        return self

    def link_selection(self, *, scatter: Any, histogram: Layer) -> SelectionLink:
        """Link two numeric scatter panels and one aligned count histogram.

        Row position identifies the same observation in all five scatter
        coordinate/sample arrays. Member data and histogram options cannot be
        changed until unlinking; visibility, styles and views remain mutable.
        """
        if not isinstance(scatter, (list, tuple)) or len(scatter) != 2:
            raise ValueError("link_selection requires exactly two scatter layers")
        members = [*scatter, histogram]
        if any(not isinstance(member, Layer) or member.figure is not self for member in members):
            raise ValueError("Selection link members must belong to this figure")
        with self._lock:
            self._ensure_open()
            if self._spec.get("selectionLink") is not None:
                raise ValueError("Only one selection link is supported per figure")
            layers = [member._spec() for member in members]
            if any(layer["id"] in self._streams for layer in layers):
                raise ValueError("Disable streaming before linking selection members")
            if len({layer["id"] for layer in layers}) != 3:
                raise ValueError("Selection link members must be distinct")
            if any(layer["kind"] != "scatter" or layer.get("categorical") for layer in layers[:2]):
                raise ValueError("Selection links require numeric 2D scatter layers")
            hist = layers[2]
            if hist["kind"] != "hist" or hist["options"]["density"] or hist["options"]["cumulative"]:
                raise ValueError("Selection links require a count-only histogram")
            panel_ids = [layer.get("panelId", "main") for layer in layers]
            if len(set(panel_ids)) != 3 or any(self._panel_view(panel)["kind"] != "2d" for panel in panel_ids):
                raise ValueError("Selection link members require separate 2D panels")
            arrays = [self._layer_arrays(layer) for layer in layers]
            lengths = [arrays[i][axis].size for i in range(2) for axis in "xy"] + [arrays[2]["samples"].size]
            if len(set(lengths)) != 1:
                raise ValueError("Selection link arrays must have the same aligned row count")
            link_id = _id("link")
            self._spec["selectionLink"] = {"id": link_id, "scatter": [layer["id"] for layer in layers[:2]],
                                            "histogram": hist["id"], "generation": 1, "sequence": 0}
            self._spec["protocolVersion"] = max(self._spec["protocolVersion"], LINKED_PROTOCOL_VERSION)
            self._selection_event_sequence = -1
        self._publish()
        return SelectionLink(self, link_id)

    def _ensure_unlinked_data(self, layer_id: str) -> None:
        link = self._spec.get("selectionLink")
        if link is not None and layer_id in [*link["scatter"], link["histogram"]]:
            raise ValueError("Selection link member data/options are immutable; remove the link first")
        if any(member["layerId"] == layer_id for group in self._spec.get("observationGroups", []) for member in group["members"]):
            raise ValueError("Observation member data/options are immutable; remove the observation group first")

    def _unlink_member(self, layer_id: str) -> None:
        groups = [group for group in self._spec.get("observationGroups", []) if all(member["layerId"] != layer_id for member in group["members"])]
        self._detach_replaced_observation_controllers(groups)
        if groups:
            self._spec["observationGroups"] = groups
        else:
            self._spec.pop("observationGroups", None)
        link = self._spec.get("selectionLink")
        if link is not None and layer_id in [*link["scatter"], link["histogram"]]:
            self._spec.pop("selectionLink")
            self._selection_event_sequence = -1

    def _category_key(self, panel_id: str, axis: str) -> str:
        shared = self._spec.get("layout", {}).get("share" + axis.upper(), False)
        return f"{axis}:{'shared' if shared else panel_id}"

    def _layer_arrays(self, layer: dict[str, Any]) -> dict[str, NumericData]:
        return {name: self._sources[source][1] for name, source in layer["data"].items()}

    def _coordinate(self, value: Any, axis: str, panel_id: str, categories: dict[str, list[str]], categorical: dict[str, bool]) -> NumericData:
        key = self._category_key(panel_id, axis)
        # Numeric buffer exporters bypass string adaptation and retain their dtype.
        if isinstance(value, NumericData):
            entries = None
        else:
            try:
                view = memoryview(value)
            except (ValueError, BufferError) as exc:
                raise TypeError(f"{axis} must contain real numeric values; unsupported buffer format") from exc
            except TypeError:
                if isinstance(value, (str, bytes, dict)):
                    raise TypeError("Coordinates must be 1D numeric or string arrays")
                try:
                    entries = list(value)
                except TypeError:
                    return _statistics.vector(value, axis)
            else:
                view.release()
                entries = None
        is_category = entries is not None and (any(isinstance(item, str) for item in entries) or (not entries and key in categories))
        if is_category:
            if not all(isinstance(item, str) for item in entries):
                raise TypeError("Categorical coordinates must contain only strings")
            labels = categories.setdefault(key, [])
            lookup = {label: index for index, label in enumerate(labels)}
            indices = []
            for item in entries:
                if item not in lookup:
                    lookup[item] = len(labels)
                    labels.append(item)
                indices.append(lookup[item])
            categorical[axis] = True
            return _array(indices, axis)
        categorical.pop(axis, None)
        return _statistics.vector(value if entries is None else entries, axis)

    def _validate_axis_contract(self, layers: list[dict[str, Any]], categories: dict[str, list[str]], views: dict[str, dict[str, Any]] | None = None,
                                overrides: dict[str, dict[str, NumericData]] | None = None) -> None:
        views = self._views() if views is None else views
        modes: dict[str, bool] = {}
        for layer in layers:
            panel_id = layer.get("panelId", "main")
            view = views[panel_id]
            projection = view.get("projection", "cartesian")
            expected_projection = {"parallelCoordinates": "parallel", "ternary": "ternary"}.get(layer["kind"], "cartesian")
            if projection != expected_projection:
                raise ValueError("A panel cannot mix cartesian, parallel and ternary projections")
            if layer["kind"] in _advanced.KINDS and view["kind"] != "2d":
                raise ValueError("Advanced charts require a 2D panel")
            if layer["kind"] == "eventTimeline" and (view["yScale"] != "linear" or view["xScale"] == "log"):
                raise ValueError("Event timeline uses numeric/time x and linear lane y")
            if layer["kind"] == "spectrogram" and view["yScale"] not in ("linear", "time"):
                raise ValueError("Spectrogram time rows require a linear or time y axis")
            if layer["kind"] == "quiver" and any(view[axis + "Scale"] != "linear" for axis in "xy"):
                raise ValueError("Quiver requires linear numeric axes")
            if layer["kind"] in ("contour", "spectrogram", "errorbar"):
                arrays = (overrides or {}).get(layer["id"])
                if arrays is None:
                    arrays = self._layer_arrays(layer)
                for axis in "xy":
                    if view[axis + "Scale"] == "log":
                        names = (axis, axis + "Lower", axis + "Upper") if layer["kind"] == "errorbar" else (axis,)
                        if any(math.isfinite(value) and value <= 0 for name in names if name in arrays for value in arrays[name]):
                            raise ValueError("Log coordinates and error bounds must be positive")
            if projection != "cartesian" and any(view[axis + "Scale"] != "linear" for axis in "xy"):
                raise ValueError("Projected charts require linear outer axes")
            calendar_axes = {axis for axis in "xy" if view[axis + "Scale"] == "time" or view.get(axis + "Format", {}).get("kind") == "date"}
            if layer["kind"] == "band" and (view["kind"] != "2d" or view["xScale"] not in ("linear", "log", "time") or view["yScale"] not in ("linear", "log") or "y" in calendar_axes):
                raise ValueError("Bands require numeric 2D axes, with time allowed on x only")
            if calendar_axes:
                arrays = (overrides or {}).get(layer["id"])
                if arrays is None:
                    arrays = self._layer_arrays(layer)
                for axis in calendar_axes:
                    if layer["kind"] == "ecdf" and axis == "x":
                        channels = ("samples",)
                    elif layer["kind"] == "eventTimeline" and axis == "x":
                        channels = ("x", "end")
                    elif layer["kind"] == "errorbar":
                        channels = (axis, axis + "Lower", axis + "Upper")
                    else:
                        channels = (axis,)
                    if any(math.isfinite(value) and abs(value) > 8.64e15
                           for channel in channels for value in arrays.get(channel, ())):
                        raise ValueError("Time coordinates must be epoch milliseconds within the JavaScript Date range")
            if layer["kind"] in ("hist", "boxplot"):
                if view["kind"] != "2d" or view["xScale"] != "linear" or view["yScale"] != "linear":
                    raise ValueError("Statistical layers require linear 2D axes")
            if layer["kind"] == "bar":
                position_axis = "x" if layer["options"]["orientation"] == "vertical" else "y"
                value_axis = "y" if position_axis == "x" else "x"
                if view["kind"] != "2d" or view[value_axis + "Scale"] != "linear" or view[position_axis + "Scale"] not in ("linear", "time"):
                    raise ValueError("Bar layers require a linear value axis and linear or time positions in a 2D view")
            for axis in "xy":
                key = self._category_key(panel_id, axis)
                categorical = layer.get("categorical", {}).get(axis, False)
                if key in modes and modes[key] != categorical:
                    raise ValueError("Cannot mix numeric and categorical data on an axis")
                modes[key] = categorical
                if key in categories and not categorical:
                    raise ValueError("Cannot mix numeric and categorical data on an axis")
                if categorical and (view["kind"] != "2d" or view[axis + "Scale"] != "linear"):
                    raise ValueError("Categorical axes require a linear 2D view")
        for panel_id, view in views.items():
            if view.get("projection", "cartesian") != "cartesian":
                layout = self._spec.get("layout", {})
                if layout.get("shareX") or layout.get("shareY"):
                    raise ValueError("Special projections cannot share Cartesian axes")
                if any(item.get("panelId", "main") == panel_id for item in self._spec.get("annotations", [])):
                    raise ValueError("Cartesian annotations cannot be used on a special projection")
            for axis in "xy":
                if self._category_key(panel_id, axis) in categories and (view["kind"] != "2d" or view[axis + "Scale"] != "linear"):
                    raise ValueError("Categorical axes require a linear 2D view")
        self._validate_hover(layers, views, overrides)

    def _validate_hover(self, layers: list[dict[str, Any]], views: dict[str, dict[str, Any]], overrides: dict[str, dict[str, NumericData]] | None = None, mode: str | None = None) -> None:
        if (self._spec.get("hoverMode", "nearest") if mode is None else mode) != "x":
            return
        for layer in layers:
            if layer["kind"] != "line" or not layer["visible"]:
                continue
            view = views[layer.get("panelId", "main")]
            if view["kind"] != "2d" or layer.get("categorical"):
                raise ValueError("Shared x hover requires numeric 2D line coordinates")
            arrays = (overrides or {}).get(layer["id"])
            if arrays is None:
                arrays = self._layer_arrays(layer)
            previous = -math.inf
            for value in arrays["x"]:
                if not math.isfinite(value) or value <= previous:
                    raise ValueError("Shared x hover requires finite strictly increasing line x coordinates")
                previous = value

    def _validate_bars(self, layers: list[dict[str, Any]], overrides: dict[str, dict[str, NumericData]] | None = None, modes: dict[str, str] | None = None) -> None:
        modes = self._spec.get("barModes", {}) if modes is None else modes
        panels: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for layer in layers:
            if layer["kind"] == "bar":
                panels[layer.get("panelId", "main")].append(layer)
        for panel_id, bars in panels.items():
            mode = modes.get(panel_id, "group")
            if len({bar["options"]["orientation"] for bar in bars}) > 1:
                raise ValueError("Bars in one panel must have the same orientation")
            if mode in ("group", "stack") and len({bar["options"]["barWidth"] for bar in bars}) > 1:
                raise ValueError("Grouped and stacked bars must have matching bar widths")
            if mode == "stack":
                for bar in bars:
                    arrays = (overrides or {}).get(bar["id"])
                    if arrays is None:
                        arrays = self._layer_arrays(bar)
                    if any(value != 0 for value in arrays["base"]):
                        raise ValueError("Stacked bars require zero baselines")

    def _validate_layer_candidate(self, layer: dict[str, Any], arrays: dict[str, NumericData], categories: dict[str, list[str]]) -> None:
        if layer["kind"] in _advanced.KINDS:
            _advanced.validate(layer["kind"], arrays, layer["options"])
        if layer["kind"] != "surface" and layer["style"].keys() & {"shading", "wireframe"}:
            raise ValueError("shading and wireframe are supported only on surfaces")
        if layer["kind"] == "bar":
            value_axis = "y" if layer["options"]["orientation"] == "vertical" else "x"
            positions = list(arrays["x" if value_axis == "y" else "y"])
            if any(not math.isfinite(value) for value in positions) or len(set(positions)) != len(positions):
                raise ValueError("Bar positions must be finite and unique")
            if any(math.isfinite(value) and not math.isfinite(base + value) for base, value in zip(arrays["base"], arrays[value_axis])):
                raise ValueError("Bar baseline plus value must remain finite")
        layers = [item for item in self._spec["layers"] if item["id"] != layer["id"]] + [layer]
        self._validate_axis_contract(layers, categories, overrides={layer["id"]: arrays})
        self._validate_bars(layers, {layer["id"]: arrays})

    def _commit_layer_arrays(self, layer: dict[str, Any], arrays: dict[str, NumericData], changed: set[str], categories: dict[str, list[str]]) -> None:
        for name in set(layer["data"]) - arrays.keys():
            self._release_source(layer["data"].pop(name))
        for name in arrays:
            if name not in changed:
                continue
            data_id = layer["data"].get(name, _id("data"))
            previous = self._sources.get(data_id)
            version = previous[0]["version"] + 1 if previous else 1
            layer["data"][name] = data_id
            self._sources[data_id] = (self._descriptor(data_id, arrays[name], version), arrays[name])
        if categories:
            self._spec["categories"] = categories
        if categories or layer["kind"] in ("hist", "bar", "boxplot"):
            self._spec["protocolVersion"] = max(self._spec["protocolVersion"], STATISTICS_PROTOCOL_VERSION)
        if layer["kind"] == "band" or "colorbarLabel" in layer["style"]:
            self._spec["protocolVersion"] = max(self._spec["protocolVersion"], QUALITY_PROTOCOL_VERSION)
        if layer["kind"] == "line3d" or layer["kind"] == "surface" and ("color" in arrays or layer["style"].keys() & {"shading", "wireframe"}):
            self._spec["protocolVersion"] = max(self._spec["protocolVersion"], SCENE3D_PROTOCOL_VERSION)
        if layer["kind"] in _advanced.KINDS:
            self._spec["protocolVersion"] = max(self._spec["protocolVersion"], ADVANCED_PROTOCOL_VERSION)

    def _set_categories(self, panel_id: str, axis: str, labels: Any) -> None:
        if axis not in ("x", "y"):
            raise ValueError("Categorical axis must be 'x' or 'y'")
        if isinstance(labels, (str, bytes, dict)):
            raise TypeError("categories must be a sequence of unique strings")
        labels = list(labels)
        if any(not isinstance(label, str) for label in labels) or len(set(labels)) != len(labels):
            raise ValueError("categories must be a sequence of unique strings")
        with self._lock:
            self._ensure_open()
            self._panel_view(panel_id)
            key = self._category_key(panel_id, axis)
            if any(self._category_key(layer.get("panelId", "main"), axis) == key for layer in self._spec["layers"]):
                raise ValueError("Set categories before adding data to the axis")
            categories = copy.deepcopy(self._spec.get("categories", {}))
            previous = categories.get(key, [])
            if labels[:len(previous)] != previous:
                raise ValueError("Category order is append-only")
            categories[key] = labels
            self._validate_axis_contract(self._spec["layers"], categories)
            self._spec["categories"] = categories
            self._spec["protocolVersion"] = max(self._spec["protocolVersion"], STATISTICS_PROTOCOL_VERSION)
        self._publish()

    def set_categories(self, axis: str, labels: Any) -> Figure:
        self._set_categories("main", axis, labels)
        return self

    def _set_bar_mode(self, panel_id: str, mode: str) -> None:
        if mode not in ("group", "stack", "overlay"):
            raise ValueError("Bar mode must be 'group', 'stack', or 'overlay'")
        with self._lock:
            self._ensure_open()
            if self._panel_view(panel_id)["kind"] != "2d":
                raise ValueError("Bar modes require a 2D panel")
            modes = {**self._spec.get("barModes", {}), panel_id: mode}
            self._validate_bars(self._spec["layers"], modes=modes)
            self._spec["barModes"] = modes
            self._spec["protocolVersion"] = max(self._spec["protocolVersion"], STATISTICS_PROTOCOL_VERSION)
        self._publish()

    def set_bar_mode(self, mode: str) -> Figure:
        self._set_bar_mode("main", mode)
        return self

    def _add_statistics(self, kind: str, args: tuple[Any, ...], options: dict[str, Any], panel_id: str = "main") -> Layer:
        options = dict(options)
        option_keys = {"hist": {"bins", "range", "density", "cumulative"},
                       "bar": {"orientation", "barWidth", "bar_width"},
                       "boxplot": {"orientation", "whis", "showfliers", "boxWidth", "box_width"}}[kind]
        settings = _statistics.options(kind, {name: options.pop(name) for name in option_keys if name in options})
        labels = options.pop("labels", None) if kind == "boxplot" else None
        base_name = "bottom" if settings.get("orientation") == "vertical" else "left"
        base = options.pop(base_name, 0) if kind == "bar" else None
        style = _style(options)
        with self._lock:
            self._ensure_open()
            self._panel_view(panel_id)
            categories = copy.deepcopy(self._spec.get("categories", {}))
            categorical: dict[str, bool] = {}
            if kind == "hist":
                arrays = {"samples": _statistics.vector(args[0], "samples")}
            elif kind == "bar":
                axis = "x" if settings["orientation"] == "vertical" else "y"
                position = self._coordinate(args[0], axis, panel_id, categories, categorical)
                values = _statistics.vector(args[1], "values")
                if position.size != values.size:
                    raise ValueError("Bar coordinates and values must have matching lengths")
                arrays = {axis: position, "y" if axis == "x" else "x": values, "base": _statistics.baseline(base, values.size)}
            else:
                groups = _statistics.groups(args[0])
                names = _statistics.labels(labels, len(groups))
                axis = "x" if settings["orientation"] == "vertical" else "y"
                categories.setdefault(self._category_key(panel_id, axis), [])
                position = self._coordinate(names, axis, panel_id, categories, categorical)
                arrays = {axis: position, **{f"g{i}": group for i, group in enumerate(groups)}}
            layer: dict[str, Any] = {"id": _id("layer"), "kind": kind, "data": {}, "style": style, "visible": True, "options": settings}
            if panel_id != "main":
                layer["panelId"] = panel_id
            if categorical:
                layer["categorical"] = categorical
            self._validate_layer_candidate(layer, arrays, categories)
            self._commit_layer_arrays(layer, arrays, set(arrays), categories)
            self._spec["layers"].append(layer)
        self._publish()
        return Layer(self, layer["id"])

    def hist(self, samples: Any, **options: Any) -> Layer:
        return self._add_statistics("hist", (samples,), options)

    def bar(self, x: Any, values: Any, **options: Any) -> Layer:
        return self._add_statistics("bar", (x, values), {**options, "orientation": "vertical"})

    def barh(self, y: Any, values: Any, **options: Any) -> Layer:
        return self._add_statistics("bar", (y, values), {**options, "orientation": "horizontal"})

    def boxplot(self, groups: Any, **options: Any) -> Layer:
        return self._add_statistics("boxplot", (groups,), options)

    def _add_advanced(self, kind: str, args: tuple[Any, ...], options: dict[str, Any], *, panel_id: str = "main") -> Layer:
        supplied = dict(options)
        if kind == "spectrogram" and ("sequenceStart" in supplied or "sequenceEnd" in supplied):
            raise TypeError("Spectrogram sequence metadata is owned by append_rows")
        style_names = _STYLES | {"color_domain", "colorbar_label"}
        style = _style({name: supplied.pop(name) for name in list(supplied) if name in style_names})
        if style.keys() & {"shading", "wireframe"}:
            raise ValueError("shading and wireframe are surface-only styles")
        arrays, canonical, time_step = _advanced.prepare(kind, args, supplied)
        with self._lock:
            self._ensure_open()
            view = self._panel_view(panel_id)
            if view["kind"] != "2d" and (self._spec.get("layout") or self._spec["layers"] or self._spec.get("bookmarks")):
                raise ValueError("Advanced charts require a declared 2D panel")
            projection = {"parallelCoordinates": "parallel", "ternary": "ternary"}.get(kind, "cartesian")
            existing = [item for item in self._spec["layers"] if item.get("panelId", "main") == panel_id]
            if existing and view.get("projection", "cartesian") != projection:
                raise ValueError("A panel cannot mix cartesian, parallel and ternary projections")
            views = copy.deepcopy(self._views())
            views[panel_id]["kind"] = "2d"
            if projection != "cartesian":
                views[panel_id]["projection"] = projection
            elif not existing:
                views[panel_id].pop("projection", None)
            layer_id = _id("layer")
            layer = {"id": layer_id, "kind": kind, "data": {}, "style": style, "visible": True, "options": canonical}
            if time_step is not None:
                layer["spectrogramTimeStep"] = time_step
            if panel_id != "main":
                layer["panelId"] = panel_id
            self._validate_axis_contract([*self._spec["layers"], layer], self._spec.get("categories", {}), views,
                                         {layer_id: arrays})
            self._commit_layer_arrays(layer, arrays, set(arrays), self._spec.get("categories", {}))
            view["kind"] = "2d"
            if projection != "cartesian":
                view["projection"] = projection
            elif not existing:
                view.pop("projection", None)
            self._spec["layers"].append(layer)
            if kind == "spectrogram":
                self._streams[layer_id] = {"streamId": _id("stream"), "maxPoints": canonical["maxRows"],
                    "nextSequence": canonical["sequenceEnd"], "revision": 0, "retained": arrays["y"].size,
                    "evicted": canonical["sequenceStart"]}
        self._publish()
        return Layer(self, layer_id)

    def _update_advanced_data(self, layer: dict[str, Any], args: tuple[Any, ...], values: dict[str, Any]) -> None:
        with self._lock:
            self._ensure_open()
            self._ensure_unlinked_data(layer["id"])
            kind = layer["kind"]
            current, options = self._layer_arrays(layer), copy.deepcopy(layer["options"])
            time_step = layer.get("spectrogramTimeStep")
            incoming = dict(values)
            if kind == "eventTimeline" and "events" in incoming:
                if args or len(incoming) != 1:
                    raise TypeError("Supply events once")
                args, incoming = (incoming["events"],), {}
            if kind == "parallelCoordinates" and "columns" in incoming:
                if args or len(incoming) != 1:
                    raise TypeError("Supply columns once")
                args, incoming = (incoming["columns"],), {}
            if args:
                if incoming:
                    raise TypeError("Supply positional data or named channels")
                for channel in ("xLower", "xUpper", "yLower", "yUpper", "time", "sequence"):
                    if channel in current:
                        options[channel] = current[channel]
                if kind == "spectrogram":
                    options.pop("sequenceStart", None); options.pop("sequenceEnd", None)
                arrays, options, time_step = _advanced.prepare(kind, args, options)
                changed = set(arrays)
            else:
                for alias, canonical in (("x_lower", "xLower"), ("x_upper", "xUpper"), ("y_lower", "yLower"), ("y_upper", "yUpper")):
                    if alias in incoming:
                        if canonical in incoming:
                            raise TypeError("Duplicate bounds channel")
                        incoming[canonical] = incoming.pop(alias)
                optional = {"xLower", "xUpper", "yLower", "yUpper"} if kind == "errorbar" else {"time", "sequence"} if kind == "phasePortrait" else set()
                if incoming.keys() - (current.keys() | optional):
                    raise TypeError("Unknown advanced data channel; use the complete positional form to add channels")
                arrays = {**current, **{key: _array(value, key) if key == "z" else _advanced.vector(value, key) for key, value in incoming.items()}}
                changed = set(incoming)
                if kind in ("spectrogram", "contour") and arrays["z"].ndim == 1 and arrays["z"].size == arrays["y"].size*arrays["x"].size:
                    arrays["z"] = NumericData(arrays["z"].dtype, (arrays["y"].size, arrays["x"].size), arrays["z"].tobytes())
                if kind == "spectrogram":
                    options.update(sequenceStart=0, sequenceEnd=arrays["y"].size)
                    arrays, options, time_step = _advanced.prepare(kind, (arrays["y"], arrays["x"], arrays["z"]), options,
                                                                  time_step=None if "y" in incoming else time_step)
                    changed.update(("y", "z"))
            self._validate_layer_candidate({**layer, "options": options}, arrays, self._spec.get("categories", {}))
            self._commit_layer_arrays(layer, arrays, changed, self._spec.get("categories", {}))
            layer["options"] = options
            if kind == "spectrogram":
                if time_step is None:
                    layer.pop("spectrogramTimeStep", None)
                else:
                    layer["spectrogramTimeStep"] = time_step
                self._streams[layer["id"]] = {"streamId": _id("stream"), "maxPoints": options["maxRows"],
                    "nextSequence": options["sequenceEnd"], "revision": 0, "retained": arrays["y"].size,
                    "evicted": options["sequenceStart"]}
        self._publish()

    def _add(self, kind: str, args: tuple[Any, ...], options: dict[str, Any], *, panel_id: str = "main") -> Layer:
        options = dict(options)
        data_options = {name: options.pop(name) for name in ("x", "y", "values") if name in options}
        if "color" in options and not isinstance(options["color"], str):
            data_options["color"] = options.pop("color")
        style = _style(options)
        dimension = "3d" if kind in ("surface", "scatter3d", "line3d") else "2d"
        if kind != "surface" and style.keys() & {"shading", "wireframe"}:
            raise ValueError("shading and wireframe are surface-only styles")
        if kind == "band":
            if style.keys() - _BAND_STYLES:
                raise TypeError("Band styles only accept color, opacity and label")
            style.setdefault("opacity", 0.18)
        with self._lock:
            self._ensure_open()
            panel_view = self._panel_view(panel_id)
            if self._spec.get("layout") and panel_view["kind"] != dimension:
                raise ValueError("Layer dimensionality must match its declared 2D or 3D panel")
            if dimension == "3d" and not self._spec.get("layout") and (self._spec.get("annotations") or self._spec.get("barModes")):
                raise ValueError("Annotations and bar modes support 2D figures only")
            if dimension == "3d" and any(panel_view.get(axis + "Scale") == "time" for axis in "xy"):
                raise ValueError("Time scales support 2D figures only")
            if not self._spec.get("layout") and (self._spec["layers"] or self._spec.get("bookmarks")) and panel_view["kind"] != dimension:
                raise ValueError("2D and 3D layers or bookmarks require separate figures")
            categories = copy.deepcopy(self._spec.get("categories", {}))
            categorical: dict[str, bool] = {}
            if kind in ("line", "scatter"):
                if len(args) == 1:
                    y = self._coordinate(args[0], "y", panel_id, categories, categorical)
                    args = (numeric_range(y.size), y)
                elif len(args) == 2:
                    args = tuple(self._coordinate(value, axis, panel_id, categories, categorical) for axis, value in zip("xy", args))
            arrays = _prepare(kind, *args, **data_options)
            layer_id = _id("layer")
            layer: dict[str, Any] = {"id": layer_id, "kind": kind, "data": {}, "style": style, "visible": True}
            if panel_id != "main":
                layer["panelId"] = panel_id
            if categorical:
                layer["categorical"] = categorical
            self._validate_layer_candidate(layer, arrays, categories)
            panel_view["kind"] = dimension
            self._commit_layer_arrays(layer, arrays, set(arrays), categories)
            self._spec["layers"].append(layer)
        self._publish()
        return Layer(self, layer_id)

    def _update_layer_data(self, layer: dict[str, Any], args: tuple[Any, ...], values: dict[str, Any]) -> None:
        with self._lock:
            self._ensure_open()
            self._ensure_unlinked_data(layer["id"])
            if not any(item is layer for item in self._spec["layers"]):
                raise RuntimeError("Layer has been removed")
            kind, panel_id = layer["kind"], layer.get("panelId", "main")
            current = self._layer_arrays(layer)
            incoming = dict(values)
            categories = copy.deepcopy(self._spec.get("categories", {}))
            categorical = dict(layer.get("categorical", {}))
            if kind == "band":
                if args:
                    if len(args) != 3 or incoming:
                        raise TypeError("Band set_data expects x, lower, upper or named channels")
                    incoming.update(zip(("x", "lower", "upper"), args))
                if incoming.keys() - {"x", "lower", "upper"}:
                    raise TypeError("Band data only accepts x, lower and upper")
                complete = {**current, **incoming}
                arrays = _prepare("band", complete["x"], complete["lower"], complete["upper"])
                changed = set(incoming)
            elif kind in ("line", "scatter"):
                if "values" in incoming:
                    if "color" in incoming:
                        raise TypeError("Supply only one of values and color")
                    incoming["color"] = incoming.pop("values")
                if args:
                    if len(args) not in (1, 2) or incoming.keys() - {"color"}:
                        raise TypeError(f"{kind} expects y or x, y with optional color values")
                    if len(args) == 1:
                        y = self._coordinate(args[0], "y", panel_id, categories, categorical)
                        incoming.update(x=numeric_range(y.size), y=y)
                        categorical.pop("x", None)
                    else:
                        incoming.update(zip("xy", args))
                if incoming.keys() - {"x", "y", "color"}:
                    raise TypeError("Unknown data channels")
                arrays = dict(current)
                for axis in "xy":
                    if axis in incoming:
                        # The y-only positional path was already encoded above.
                        arrays[axis] = incoming[axis] if args and len(args) == 1 else self._coordinate(incoming[axis], axis, panel_id, categories, categorical)
                if "color" in incoming and incoming["color"] is None:
                    arrays.pop("color", None)
                elif "color" in incoming:
                    arrays["color"] = _statistics.vector(incoming["color"], "color")
                elif args and "color" in arrays and arrays["color"].shape != arrays["x"].shape:
                    raise ValueError("Update scalar colors when changing the point count")
                arrays = _prepare(kind, arrays["x"], arrays["y"], color=arrays.get("color"))
                changed = set(incoming)
            elif kind == "hist":
                if args:
                    if len(args) != 1 or incoming:
                        raise TypeError("hist set_data expects samples")
                    incoming["samples"] = args[0]
                if incoming.keys() - {"samples"}:
                    raise TypeError("Histogram data only accepts samples")
                arrays = dict(current)
                if "samples" in incoming:
                    arrays["samples"] = _statistics.vector(incoming["samples"], "samples")
                changed = set(incoming)
            elif kind == "bar":
                axis = "x" if layer["options"]["orientation"] == "vertical" else "y"
                value_axis = "y" if axis == "x" else "x"
                if args:
                    if len(args) != 2 or incoming.keys() - {"base", "bottom", "left"}:
                        raise TypeError("bar set_data expects positions and values")
                    incoming.update({axis: args[0], value_axis: args[1]})
                for alias in ("bottom", "left"):
                    if alias in incoming:
                        if alias != ("bottom" if axis == "x" else "left"):
                            raise TypeError("Use bottom for vertical bars and left for horizontal bars")
                        if "base" in incoming:
                            raise TypeError("Supply only one baseline argument")
                        incoming["base"] = incoming.pop(alias)
                if incoming.keys() - {"x", "y", "base"}:
                    raise TypeError("Bar data accepts x, y, base, bottom or left")
                arrays = dict(current)
                if axis in incoming:
                    arrays[axis] = self._coordinate(incoming[axis], axis, panel_id, categories, categorical)
                if value_axis in incoming:
                    arrays[value_axis] = _statistics.vector(incoming[value_axis], value_axis)
                if arrays[axis].size != arrays[value_axis].size:
                    raise ValueError("Bar coordinates and values must have matching lengths")
                arrays["base"] = _statistics.baseline(incoming.get("base", arrays["base"]), arrays[axis].size)
                changed = set(incoming)
            else:
                if args:
                    if len(args) != 1 or "groups" in incoming:
                        raise TypeError("boxplot set_data expects groups")
                    incoming["groups"] = args[0]
                if incoming.keys() - {"groups", "labels"}:
                    raise TypeError("Boxplot data only accepts groups and labels")
                axis = "x" if layer["options"]["orientation"] == "vertical" else "y"
                old_count = current[axis].size
                groups = _statistics.groups(incoming["groups"]) if "groups" in incoming else [current[f"g{i}"] for i in range(old_count)]
                arrays = {axis: current[axis], **{f"g{i}": group for i, group in enumerate(groups)}}
                changed = {f"g{i}" for i in range(len(groups))} if "groups" in incoming else set()
                if "labels" in incoming or len(groups) != old_count:
                    names = _statistics.labels(incoming.get("labels"), len(groups))
                    arrays[axis] = self._coordinate(names, axis, panel_id, categories, categorical)
                    changed.add(axis)
            candidate = {**layer}
            if categorical:
                candidate["categorical"] = categorical
            else:
                candidate.pop("categorical", None)
            self._validate_layer_candidate(candidate, arrays, categories)
            streaming = self._streams.get(layer["id"])
            if streaming and categorical:
                raise ValueError("Streaming supports numeric coordinates only")
            if categorical:
                layer["categorical"] = categorical
            else:
                layer.pop("categorical", None)
            self._commit_layer_arrays(layer, arrays, changed, categories)
            if streaming:
                self._reset_stream(layer, arrays, streaming["maxPoints"])
            self._publish()

    def plot(self, *args: Any, **style: Any) -> Layer:
        return self._add("line", args, style)

    def fill_between(self, x: Any, lower: Any, upper: Any, **style: Any) -> Layer:
        """Fill the interval between bounds; nonfinite bounds create gaps."""
        return self._add("band", (x, lower, upper), style)

    def scatter(self, x: Any, y: Any, **style: Any) -> Layer:
        return self._add("scatter", (x, y), style)

    def scatter3d(self, x: Any, y: Any, z: Any, **style: Any) -> Layer:
        return self._add("scatter3d", (x, y, z), style)

    def plot3d(self, x: Any, y: Any, z: Any, **style: Any) -> Layer:
        return self._add("line3d", (x, y, z), style)

    def slice(self, surface: Layer, *, axis: str, index: int, **style: Any) -> SurfaceSlice:
        return self._add_slice(surface, axis, index, style, "main")

    def heatmap(self, *args: Any, **style: Any) -> Layer:
        return self._add("heatmap", args, style)

    def surface(self, *args: Any, **style: Any) -> Layer:
        return self._add("surface", args, style)

    def set_axes(self, **options: Any) -> Figure:
        self._set_panel_axes("main", options)
        return self

    def set_equal_aspect(self, enabled: bool = True, *, panel_id: str = "main") -> Figure:
        """Use equal data-unit scale on all three axes of a 3D panel."""
        self._set_panel_axes(panel_id, {"equal_aspect": enabled})
        return self

    def fit_to_data(self, *, panel_id: str = "main") -> Figure:
        """Restore automatic domains and centered camera distance, retaining its angles."""
        with self._lock:
            self._ensure_open()
            views = self._views()
            if panel_id not in views:
                raise ValueError(f"Unknown panel: {panel_id}")
            view = views[panel_id]
            for axis in "xyz":
                view.pop(axis + "Domain", None)
            view["camera"]["distance"] = 3
            view["pan3d"] = [0, 0]
            self._share_view(views, panel_id)
            self._commit_views(views)
        self._publish()
        return self

    def focus_selection(self, bounds: dict[str, Any], *, panel_id: str = "main") -> Figure:
        """Focus a 3D panel on explicit x/y/z bounds in one validated transaction."""
        if not isinstance(bounds, dict) or not {"x", "y", "z"} <= bounds.keys():
            raise ValueError("Focus bounds must contain x, y and z domains")
        with self._lock:
            self._ensure_open()
            views = self._views()
            if panel_id not in views:
                raise ValueError(f"Unknown panel: {panel_id}")
            view = views[panel_id]
            if view["kind"] != "3d":
                raise ValueError("Focus selection requires a 3D panel")
            for axis in "xyz":
                view[axis + "Domain"] = _domain(bounds[axis], axis + "Domain", view[axis + "Scale"])
            view["camera"]["distance"] = 3
            view["pan3d"] = [0, 0]
            self._commit_views(views)
        self._publish()
        return self

    def set_theme(self, theme: Any) -> Figure:
        """Set a light/dark preset or partial shared-engine theme tokens."""
        validated = _presentation.resolve_theme(theme)
        with self._lock:
            self._ensure_open()
            self._spec["theme"] = validated
            version = QUALITY_PROTOCOL_VERSION if _presentation.FONT_SIZE_TOKENS & validated.keys() else PRESENTATION_PROTOCOL_VERSION
            self._spec["protocolVersion"] = max(self._spec["protocolVersion"], version)
        self._publish()
        return self

    def set_hover_mode(self, mode: str) -> Figure:
        """Select renderer-local nearest-point or shared-x line inspection."""
        if mode not in ("nearest", "x"):
            raise ValueError("Hover mode must be 'nearest' or 'x'")
        with self._lock:
            self._ensure_open()
            self._validate_hover(self._spec["layers"], self._views(), mode=mode)
            self._spec["hoverMode"] = mode
            self._spec["protocolVersion"] = max(self._spec["protocolVersion"], QUALITY_PROTOCOL_VERSION)
        self._publish()
        return self

    def set_axis_format(self, axis: str, format: dict[str, Any] | None, *, panel_id: str = "main") -> Figure:
        """Set serializable x/y formatting; None restores automatic labels."""
        if axis not in ("x", "y"):
            raise ValueError("Formatted axis must be 'x' or 'y'")
        self._set_panel_axes(panel_id, {axis + "format": format})
        return self

    def _set_panel_axes(self, panel_id: str, options: dict[str, Any]) -> None:
        aliases = {f"{a}{s}": f"{a}{v}" for a in "xyz" for s, v in (("scale", "Scale"), ("lim", "Domain"), ("label", "Label"))}
        aliases.update({axis + "format": axis + "Format" for axis in "xy"})
        aliases["box_aspect"] = "boxAspect"
        aliases["equal_aspect"] = "equalAspect"
        unknown = options.keys() - aliases.keys()
        if unknown:
            raise TypeError(f"Unknown axis option(s): {', '.join(sorted(unknown))}")
        with self._lock:
            self._ensure_open()
            views = self._views()
            if panel_id not in views:
                raise ValueError(f"Unknown panel: {panel_id}")
            view = views[panel_id]
            for key, value in options.items():
                if key.endswith("scale") and value not in ("linear", "log", "time"):
                    raise ValueError("Scale must be 'linear', 'log' or 'time'")
                view[aliases[key]] = value
            for axis in "xyz":
                domain_key = f"{axis}Domain"
                if domain_key in view:
                    if view[domain_key] is None:
                        del view[domain_key]
                    else:
                        view[domain_key] = _domain(view[domain_key], domain_key, view[f"{axis}Scale"])
                view[f"{axis}Label"] = str(view[f"{axis}Label"])
            self._share_view(views, panel_id)
            self._commit_views(views)
        self._publish()

    def set_title(self, title: str) -> Figure:
        with self._lock:
            self._ensure_open()
            self._spec["title"] = str(title)
        self._publish()
        return self

    def bookmark(self, name: str, *, note: str = "") -> Figure:
        """Remember the current view; replacing a name preserves its position."""
        name = _bookmark_name(name)
        if not isinstance(note, str):
            raise TypeError("Bookmark note must be a string")
        with self._lock:
            self._ensure_open()
            entry = {"name": name, "view": _view(self._spec["view"], self._spec["view"]["kind"])}
            if "layout" in self._spec:
                entry["panelViews"] = {panel_id: _view(view, view["kind"]) for panel_id, view in self._views().items() if panel_id != "main"}
            if note:
                entry["note"] = note
            bookmarks = self._spec.setdefault("bookmarks", [])
            for index, item in enumerate(bookmarks):
                if item["name"] == name:
                    bookmarks[index] = entry
                    break
            else:
                bookmarks.append(entry)
        self._publish()
        return self

    def restore_bookmark(self, name: str) -> Figure:
        """Restore a complete view without changing layer data or visibility."""
        name = _bookmark_name(name)
        with self._lock:
            self._ensure_open()
            entry = next((item for item in self._spec.get("bookmarks", []) if item["name"] == name), None)
            if entry is None:
                raise ValueError(f"Unknown bookmark: {name}")
            views = self._views()
            views["main"] = copy.deepcopy(entry["view"])
            views.update(copy.deepcopy(entry.get("panelViews", {})))
            self._commit_views(views)
        self._publish()
        return self

    def remove_bookmark(self, name: str) -> Figure:
        name = _bookmark_name(name)
        with self._lock:
            self._ensure_open()
            bookmarks = self._spec.get("bookmarks", [])
            entry = next((item for item in bookmarks if item["name"] == name), None)
            if entry is None:
                raise ValueError(f"Unknown bookmark: {name}")
            bookmarks.remove(entry)
            if not bookmarks:
                self._spec.pop("bookmarks", None)
        self._publish()
        return self

    def to_html(self, *, observation: bool = False) -> str:
        """Export accepted data without starting a host.

        observation=True binds source versions, declared meaning and retained stream
        windows to this capture. Its representation is explicitly not evaluated.
        """
        if type(observation) is not bool:
            raise TypeError("observation must be a boolean")
        from .html import make_html
        from datetime import datetime, timezone
        with self._lock:
            self._ensure_open()
            captured_at = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
            snapshot = self.snapshot()
            buffers = [(source["id"], self._data_bytes(source["id"], source["version"])) for source in snapshot["sources"]]
            snapshot["figure"].pop("observation", None)
            if observation:
                snapshot["figure"]["protocolVersion"] = max(snapshot["figure"]["protocolVersion"], OBSERVATION_PROTOCOL_VERSION)
                snapshot["figure"]["observation"] = _observation.make_accepted_observation(
                    snapshot["figure"], snapshot["sources"], copy.deepcopy(self._streams), captured_at)
        return make_html(snapshot, buffers, captured_at=captured_at)

    def save_html(self, path: str | Path, *, observation: bool = False) -> Path:
        """Write a standalone interactive HTML document to disk."""
        path = Path(path)
        if path.suffix.lower() not in (".html", ".htm"):
            raise ValueError("HTML export requires a .html or .htm path")
        path.write_text(self.to_html(observation=observation), encoding="utf-8")
        return path

    def on(self, event: str, callback: Callable[[Any], None]) -> Callable[[], None]:
        self._events[event].append(callback)
        def unsubscribe() -> None:
            if callback in self._events[event]:
                self._events[event].remove(callback)
        return unsubscribe

    def _emit(self, event: str, payload: Any) -> None:
        import warnings
        if event == "viewchange":
            self._accept_view(payload)
        if event == "slicechange":
            if not isinstance(payload, dict) or payload.get("mode") != "live":
                return
            target = payload.get("targetLayerId")
            if not any(item["targetLayerId"] == target for item in self._spec.get("slices", [])):
                return
            SurfaceSlice(self, target).set_index(payload.get("index"))
        if event == "selection" and isinstance(payload, dict) and payload.get("kind") == "linked":
            if not self._accept_selection(payload):
                return
        for callback in tuple(self._events.get(event, ())):
            try:
                callback(payload)
            except Exception as exc:
                warnings.warn(f"Vesora {event} callback failed: {exc}", RuntimeWarning, stacklevel=2)

    def _accept_selection(self, payload: dict[str, Any]) -> bool:
        """Retain a current linked cohort before callbacks, without publishing."""
        with self._lock:
            link = self._spec.get("selectionLink")
            generation = payload.get("generation")
            if link is None or payload.get("linkId") != link["id"] or isinstance(generation, bool) or not isinstance(generation, int) or generation != link["generation"]:
                return False
            sequence = payload.get("sequence")
            if isinstance(sequence, bool) or not isinstance(sequence, int) or not 0 <= sequence <= _MAX_SAFE_SELECTION_SEQUENCE:
                raise ValueError("Linked selection sequence must be a nonnegative JavaScript safe integer")
            if sequence < link["sequence"] or sequence <= self._selection_event_sequence:
                return False
            origin_id = payload.get("layerId")
            if origin_id not in link["scatter"]:
                raise ValueError("Linked selection origin must be a member scatter layer")
            origin = next(layer for layer in self._spec["layers"] if layer["id"] == origin_id)
            if payload.get("panelId") != origin.get("panelId", "main"):
                raise ValueError("Linked selection origin panel does not match its layer")
            active = payload.get("active")
            if not isinstance(active, bool):
                raise ValueError("Linked selection active must be a boolean")
            total = self._layer_arrays(origin)["x"].size
            count = payload.get("count")
            event_total = payload.get("total")
            if isinstance(count, bool) or not isinstance(count, int) or not 0 <= count <= total or isinstance(event_total, bool) or not isinstance(event_total, int) or event_total != total:
                raise ValueError("Linked selection counts must match the aligned row count")
            fraction = payload.get("fraction")
            expected_fraction = count / total if total else 0
            if isinstance(fraction, bool) or not isinstance(fraction, (int, float)) or not math.isfinite(fraction) or not math.isclose(fraction, expected_fraction, rel_tol=1e-12, abs_tol=1e-12):
                raise ValueError("Linked selection fraction must match count/total")
            indices = payload.get("indices")
            truncated = payload.get("truncated")
            if not isinstance(indices, list) or len(indices) > 10_000 or any(isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < total for index in indices) or len(set(indices)) != len(indices):
                raise ValueError("Linked selection indices must identify at most 10000 unique source rows")
            if not isinstance(truncated, bool) or len(indices) != min(count, 10_000) or truncated != (count > 10_000):
                raise ValueError("Linked selection truncation must match its exact count")
            selection = None
            if active:
                bounds = payload.get("bounds")
                if not isinstance(bounds, dict) or set(bounds) != {"x", "y"}:
                    raise ValueError("Linked selection bounds must contain x and y")
                checked = {}
                for axis in "xy":
                    values = bounds[axis]
                    if not isinstance(values, (list, tuple)) or len(values) != 2 or any(isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) for value in values) or values[0] > values[1]:
                        raise ValueError("Linked selection bounds must be finite and increasing or equal")
                    checked[axis] = [float(value) for value in values]
                selection = {"originLayerId": origin_id, "bounds": checked}
            elif count or fraction or indices or truncated:
                raise ValueError("Cleared linked selections must have zero count and no indices")
            if selection is None:
                link.pop("selection", None)
            else:
                link["selection"] = selection
            link["sequence"] = sequence
            self._selection_event_sequence = sequence
            return True

    def _accept_view(self, payload: Any) -> None:
        """Retain browser interaction state without echoing another update to it."""
        if not isinstance(payload, dict):
            raise ValueError("viewchange payload must be an object")
        allowed = {"kind", "camera", "pan3d", "boxAspect", "equalAspect"} | {f"{axis}{field}" for axis in "xyz" for field in ("Scale", "Domain", "Label")} | {axis + "Format" for axis in "xy"}
        with self._lock:
            views = self._views()
            source_id = payload.get("panelId", "main")
            if source_id not in views:
                raise ValueError(f"Unknown panel: {source_id}")
            views["main"].update({key: value for key, value in payload.items() if key in allowed})
            panel_views = payload.get("panelViews", {})
            if not isinstance(panel_views, dict):
                raise ValueError("panelViews must be an object")
            for panel_id, value in panel_views.items():
                if panel_id == "main" or panel_id not in views or not isinstance(value, dict):
                    raise ValueError(f"Invalid panel view: {panel_id}")
                views[panel_id].update({key: item for key, item in value.items() if key in allowed})
            self._share_view(views, source_id)
            self._commit_views(views)

    def show(self, *, block: bool = True, host: str = "auto") -> Any:
        self._ensure_open()
        if host == "auto":
            host = _default_host()
        if host == "notebook":
            self._ensure_widget()
            from IPython.display import display
            display(self._widget)
            return self._widget
        if host != "desktop":
            raise ValueError("host must be 'auto', 'desktop', or 'notebook'")
        from .qt import show_figure
        return show_figure(self, block=block)

    def savefig(self, path: str | Path, *, timeout: float = 30, width: int | None = None,
                height: int | None = None, scale: float | None = None) -> Path:
        self._ensure_open()
        path = Path(path)
        if path.suffix.lower() != ".png":
            raise ValueError("This release exports PNG; SVG/PDF export is not supported")
        from .export import png_options
        options = png_options(width=width, height=height, scale=scale)
        from .qt import save_figure
        return save_figure(self, path, timeout=timeout, **options)

    async def savefig_async(self, path: str | Path, *, timeout: float = 30, width: int | None = None,
                            height: int | None = None, scale: float | None = None) -> Path:
        """Export from a displayed notebook widget without blocking its comm messages."""
        self._ensure_open()
        path = Path(path)
        if path.suffix.lower() != ".png":
            raise ValueError("This release exports PNG only")
        from .export import png_options
        options = png_options(width=width, height=height, scale=scale)
        if self._widget is None:
            raise RuntimeError("Display this figure in a notebook before savefig_async()")
        payload = await self._widget.export_png(timeout=timeout, **options)
        path.write_bytes(payload)
        return path

    def close(self) -> None:
        from . import _release_current_figure
        with self._lock:
            if self._closed:
                return
            self._closed = True
            _release_current_figure(self)
            self._detach_replaced_observation_controllers()
        if self._window is not None:
            self._window.close()
        if self._widget is not None:
            self._widget.close()
        if self._host is not None:
            self._host.close()
        self._listeners.clear()
        self._sources.clear()
        self._streams.clear()
        self._stream_last_x.clear()
        self._emit("close", None)
        self._events.clear()

    def _ensure_widget(self) -> Any:
        with self._lock:
            self._ensure_open()
            from .notebook import make_widget
            if self._widget is None or getattr(self._widget, "_vesora_closed", False):
                self._widget = make_widget(self)
            return self._widget

    def _repr_mimebundle_(self, **kwargs: Any) -> Any:
        return self._ensure_widget()._repr_mimebundle_(**kwargs)

    def __enter__(self) -> Figure:
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()
