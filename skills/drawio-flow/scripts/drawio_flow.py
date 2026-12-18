#!/usr/bin/env python3
"""Render a JSON flow specification into a draw.io diagram with automatic layout, or check a .drawio file."""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import math
import re
import shutil
import subprocess
import sys
import urllib.parse
import xml.etree.ElementTree as ET
import zlib
from dataclasses import dataclass, field
from html import escape
from pathlib import Path
from typing import Any

ID_PATTERN = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")
STYLE_KEY_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9_.]*$")
DIRECTIONS = ("TB", "LR")
EDGE_LINES = ("solid", "dashed", "dotted")
ARROWS = ("end", "both", "none")
EXPORT_FORMATS = ("png", "svg", "pdf")
TOP_LEVEL_KEYS = {"title", "direction", "lanes", "nodes", "edges", "spacing"}
LANE_KEYS = {"id", "label", "color"}
NODE_KEYS = {"id", "label", "shape", "lane", "color", "tooltip", "link", "width", "height", "style"}
EDGE_KEYS = {"id", "from", "to", "label", "line", "arrow", "color"}
SPACING_KEYS = {"node", "layer"}

PALETTE: dict[str, tuple[str, str]] = {
    "blue": ("#dae8fc", "#6c8ebf"),
    "green": ("#d5e8d4", "#82b366"),
    "yellow": ("#fff2cc", "#d6b656"),
    "orange": ("#ffe6cc", "#d79b00"),
    "red": ("#f8cecc", "#b85450"),
    "purple": ("#e1d5e7", "#9673a6"),
    "gray": ("#f5f5f5", "#666666"),
    "white": ("#ffffff", "#000000"),
}
EDGE_COLORS: dict[str, str] = {"black": "#000000"} | {
    name: stroke for name, (_, stroke) in PALETTE.items() if name != "white"
}

CHAR_WIDTH = 7.0
LINE_HEIGHT = 17.0
MARGIN = 40.0
LANE_HEADER = 30.0
LANE_PADDING = 30.0
DUMMY_SIZE = 16.0
GUTTER_OFFSET = 25.0
GUTTER_STEP = 14.0
LAYOUT_SWEEPS = 24
PLACEMENT_ROUNDS = 16


@dataclass(frozen=True)
class Shape:
    style: str
    width: float
    height: float
    color: str
    max_width: float = 220.0
    extra_width: float = 0.0
    diamond: bool = False
    aspect: bool = False
    label_outside: bool = False


SHAPES: dict[str, Shape] = {
    "start": Shape("rounded=1;arcSize=50;", 120, 40, "green"),
    "end": Shape("rounded=1;arcSize=50;", 120, 40, "red"),
    "process": Shape("rounded=1;arcSize=10;", 140, 60, "blue"),
    "decision": Shape("rhombus;", 140, 80, "yellow", max_width=200, diamond=True),
    "io": Shape(
        "shape=parallelogram;perimeter=parallelogramPerimeter;fixedSize=1;size=15;",
        150,
        60,
        "purple",
        extra_width=20,
    ),
    "data": Shape("shape=cylinder3;boundedLbl=1;backgroundOutline=1;size=10;", 120, 70, "gray"),
    "document": Shape("shape=document;boundedLbl=1;size=0.25;", 140, 70, "blue"),
    "subprocess": Shape("shape=process;backgroundOutline=1;size=0.1;", 160, 60, "blue", extra_width=30),
    "preparation": Shape(
        "shape=hexagon;perimeter=hexagonPerimeter2;fixedSize=1;size=15;",
        150,
        60,
        "orange",
        extra_width=20,
    ),
    "note": Shape("shape=note;size=15;align=left;spacingLeft=8;", 160, 60, "yellow"),
    "circle": Shape("ellipse;aspect=fixed;", 60, 60, "gray", aspect=True),
    "cloud": Shape("ellipse;shape=cloud;", 160, 90, "white", extra_width=40),
    "actor": Shape(
        "shape=umlActor;verticalLabelPosition=bottom;verticalAlign=top;outlineConnect=0;",
        30,
        60,
        "white",
        label_outside=True,
    ),
}


class ValidationError(ValueError):
    pass


def require_str(
    obj: dict[str, Any], key: str, path: str, errors: list[str], allow_empty: bool = False
) -> str:
    value = obj.get(key)
    if not isinstance(value, str) or (not allow_empty and not value.strip()):
        errors.append(f"{path}.{key}: must be a {'string' if allow_empty else 'non-empty string'}")
        return ""
    return value


def optional_str(obj: dict[str, Any], key: str, path: str, errors: list[str]) -> str | None:
    value = obj.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        errors.append(f"{path}.{key}: must be a string")
        return None
    return value


def optional_enum(
    obj: dict[str, Any],
    key: str,
    path: str,
    allowed: tuple[str, ...] | list[str],
    default: str | None,
    errors: list[str],
) -> str | None:
    value = obj.get(key, default)
    if value is None:
        return None
    if value not in allowed:
        errors.append(f"{path}.{key}: must be one of {', '.join(allowed)}")
        return default
    return str(value)


def optional_number(
    obj: dict[str, Any], key: str, path: str, low: float, high: float, errors: list[str]
) -> float | None:
    value = obj.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int | float) or not low <= value <= high:
        errors.append(f"{path}.{key}: must be a number between {low:g} and {high:g}")
        return None
    return float(value)


def validate_id(obj: dict[str, Any], path: str, errors: list[str]) -> str:
    value = obj.get("id")
    if not isinstance(value, str) or not ID_PATTERN.match(value):
        errors.append(f"{path}.id: must match {ID_PATTERN.pattern}")
        return ""
    return value


def check_keys(obj: dict[str, Any], allowed: set[str], path: str, errors: list[str]) -> None:
    unknown = sorted(set(obj) - allowed)
    if unknown:
        errors.append(f"{path}: unknown keys {', '.join(unknown)}")


def object_list(raw: dict[str, Any], key: str, errors: list[str], required: bool) -> list[dict[str, Any]]:
    value = raw.get(key)
    if value is None:
        if required:
            errors.append(f"{key}: must be a non-empty array")
        return []
    if not isinstance(value, list) or (required and not value):
        errors.append(f"{key}: must be {'a non-empty' if required else 'an'} array")
        return []
    items: list[dict[str, Any]] = []
    for index, item in enumerate(value):
        if isinstance(item, dict):
            items.append(item)
        else:
            errors.append(f"{key}[{index}]: must be an object")
    return items


def validate_style(value: Any, path: str, errors: list[str]) -> dict[str, str]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        errors.append(f"{path}: must be an object of draw.io style keys")
        return {}
    style: dict[str, str] = {}
    for key, item in value.items():
        if not STYLE_KEY_PATTERN.match(str(key)):
            errors.append(f"{path}.{key}: invalid draw.io style key")
            continue
        if isinstance(item, bool) or not isinstance(item, str | int | float):
            errors.append(f"{path}.{key}: must be a string or number")
            continue
        text = str(item)
        if ";" in text or "=" in text:
            errors.append(f"{path}.{key}: must not contain ';' or '='")
            continue
        style[str(key)] = text
    return style


def validate_flow(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValidationError("Flow specification must be a JSON object")
    errors: list[str] = []
    unknown = sorted(set(raw) - TOP_LEVEL_KEYS)
    if unknown:
        errors.append(f"Unknown top-level keys: {', '.join(unknown)}")

    title = optional_str(raw, "title", "flow", errors) or "Flow"
    direction = optional_enum(raw, "direction", "flow", DIRECTIONS, "TB", errors) or "TB"

    spacing_raw = raw.get("spacing", {})
    spacing = {"node": 40.0, "layer": 70.0 if direction == "TB" else 100.0}
    if not isinstance(spacing_raw, dict):
        errors.append("spacing: must be an object")
    else:
        check_keys(spacing_raw, SPACING_KEYS, "spacing", errors)
        node_gap = optional_number(spacing_raw, "node", "spacing", 10, 400, errors)
        layer_gap = optional_number(spacing_raw, "layer", "spacing", 20, 600, errors)
        spacing["node"] = node_gap if node_gap is not None else spacing["node"]
        spacing["layer"] = layer_gap if layer_gap is not None else spacing["layer"]

    lanes: list[dict[str, Any]] = []
    lane_ids: set[str] = set()
    for index, item in enumerate(object_list(raw, "lanes", errors, required=False)):
        path = f"lanes[{index}]"
        check_keys(item, LANE_KEYS, path, errors)
        lane_id = validate_id(item, path, errors)
        if lane_id in lane_ids:
            errors.append(f"{path}.id: duplicate lane id {lane_id}")
        lane_ids.add(lane_id)
        lanes.append(
            {
                "id": lane_id,
                "label": require_str(item, "label", path, errors),
                "color": optional_enum(item, "color", path, list(PALETTE), "gray", errors) or "gray",
            }
        )

    nodes: list[dict[str, Any]] = []
    node_ids: set[str] = set()
    for index, item in enumerate(object_list(raw, "nodes", errors, required=True)):
        path = f"nodes[{index}]"
        check_keys(item, NODE_KEYS, path, errors)
        node_id = validate_id(item, path, errors)
        if node_id in node_ids:
            errors.append(f"{path}.id: duplicate node id {node_id}")
        node_ids.add(node_id)
        shape = optional_enum(item, "shape", path, list(SHAPES), "process", errors) or "process"
        lane = optional_str(item, "lane", path, errors)
        if lanes and lane is None:
            errors.append(f"{path}.lane: required when lanes are defined")
        elif lane is not None and lane not in lane_ids:
            errors.append(f"{path}.lane: unknown lane {lane}")
        link = optional_str(item, "link", path, errors)
        if link is not None and not link.startswith(("http://", "https://")):
            errors.append(f"{path}.link: must be an http:// or https:// URL")
        nodes.append(
            {
                "id": node_id,
                "label": require_str(item, "label", path, errors, allow_empty=True),
                "shape": shape,
                "lane": lane,
                "color": optional_enum(item, "color", path, list(PALETTE), SHAPES[shape].color, errors)
                or SHAPES[shape].color,
                "tooltip": optional_str(item, "tooltip", path, errors),
                "link": link,
                "width": optional_number(item, "width", path, 20, 2000, errors),
                "height": optional_number(item, "height", path, 20, 2000, errors),
                "style": validate_style(item.get("style"), f"{path}.style", errors),
            }
        )

    edges: list[dict[str, Any]] = []
    edge_ids: set[str] = set()
    for index, item in enumerate(object_list(raw, "edges", errors, required=False)):
        path = f"edges[{index}]"
        check_keys(item, EDGE_KEYS, path, errors)
        edge_id = str(index)
        if "id" in item:
            edge_id = validate_id(item, path, errors)
            if edge_id in edge_ids:
                errors.append(f"{path}.id: duplicate edge id {edge_id}")
        edge_ids.add(edge_id)
        source = require_str(item, "from", path, errors)
        target = require_str(item, "to", path, errors)
        for key, value in (("from", source), ("to", target)):
            if value and value not in node_ids:
                errors.append(f"{path}.{key}: unknown node {value}")
        edges.append(
            {
                "id": edge_id,
                "from": source,
                "to": target,
                "label": optional_str(item, "label", path, errors) or "",
                "line": optional_enum(item, "line", path, EDGE_LINES, "solid", errors) or "solid",
                "arrow": optional_enum(item, "arrow", path, ARROWS, "end", errors) or "end",
                "color": optional_enum(item, "color", path, list(EDGE_COLORS), "black", errors) or "black",
            }
        )

    if errors:
        raise ValidationError("Invalid flow specification:\n- " + "\n- ".join(errors))
    return {
        "title": title,
        "direction": direction,
        "spacing": spacing,
        "lanes": lanes,
        "nodes": nodes,
        "edges": edges,
    }


def text_extent(label: str, max_width: float) -> tuple[float, float]:
    lines = label.split("\n")
    longest = max(len(line) for line in lines)
    width = min(longest * CHAR_WIDTH, max_width)
    per_line = max(1, int(width // CHAR_WIDTH))
    count = sum(max(1, math.ceil(len(line) / per_line)) for line in lines)
    return width, count * LINE_HEIGHT


def round_up(value: float, step: float = 10.0) -> float:
    return math.ceil(value / step) * step


def node_geometry(node: dict[str, Any]) -> tuple[float, float, float, float]:
    shape = SHAPES[node["shape"]]
    text_width, text_height = text_extent(node["label"], shape.max_width)
    if shape.label_outside:
        width, height = shape.width, shape.height
        reserve_width = max(width, text_width + 10)
        reserve_height = height + (text_height + 6 if node["label"] else 0)
    elif shape.diamond:
        width = max(shape.width, round_up(text_width * 1.6 + 30))
        height = max(shape.height, round_up(text_height * 1.8 + 30))
        reserve_width, reserve_height = width, height
    elif shape.aspect:
        width = height = max(shape.width, round_up(max(text_width, text_height) + 24))
        reserve_width, reserve_height = width, height
    else:
        width = max(shape.width, round_up(text_width + 30 + shape.extra_width))
        height = max(shape.height, round_up(text_height + 24))
        reserve_width, reserve_height = width, height
    if node["width"] is not None:
        reserve_width = max(reserve_width - width, 0) + node["width"]
        width = node["width"]
    if node["height"] is not None:
        reserve_height = max(reserve_height - height, 0) + node["height"]
        height = node["height"]
    return width, height, reserve_width, reserve_height


@dataclass
class Box:
    key: str
    lane: int
    seq: float
    cross: float
    main: float
    dummy: bool = False
    layer: int = 0
    local: float = 0.0
    center_main: float = 0.0


@dataclass
class Route:
    points: list[tuple[float, float]] = field(default_factory=list)
    exit: tuple[float, float] | None = None
    entry: tuple[float, float] | None = None


@dataclass
class Layout:
    boxes: dict[str, Box]
    layers: list[list[str]]
    routes: dict[int, Route]
    reversed_edges: set[int]
    crossings: int
    lane_offsets: list[float]
    lane_bands: list[float]
    main_extent: float
    cross_extent: float
    geometry: dict[str, tuple[float, float, float, float]]


def break_cycles(node_ids: list[str], links: list[tuple[str, str]]) -> set[int]:
    outgoing: dict[str, list[tuple[int, str]]] = {node: [] for node in node_ids}
    indegree = dict.fromkeys(node_ids, 0)
    for index, (source, target) in enumerate(links):
        if source != target:
            outgoing[source].append((index, target))
            indegree[target] += 1
    roots = [node for node in node_ids if indegree[node] == 0] + [node for node in node_ids if indegree[node]]
    state: dict[str, int] = {}
    reversed_edges: set[int] = set()
    for root in roots:
        if root in state:
            continue
        state[root] = 1
        stack = [(root, iter(outgoing[root]))]
        while stack:
            node, iterator = stack[-1]
            step = next(iterator, None)
            if step is None:
                state[node] = 2
                stack.pop()
                continue
            index, target = step
            if state.get(target) == 1:
                reversed_edges.add(index)
            elif target not in state:
                state[target] = 1
                stack.append((target, iter(outgoing[target])))
    return reversed_edges


def assign_layers(node_ids: list[str], dag: list[tuple[str, str]]) -> dict[str, int]:
    successors: dict[str, list[str]] = {node: [] for node in node_ids}
    indegree = dict.fromkeys(node_ids, 0)
    for source, target in dag:
        successors[source].append(target)
        indegree[target] += 1
    remaining = dict(indegree)
    ready = [node for node in node_ids if remaining[node] == 0]
    topo: list[str] = []
    while ready:
        node = ready.pop(0)
        topo.append(node)
        for target in successors[node]:
            remaining[target] -= 1
            if remaining[target] == 0:
                ready.append(target)
    layer = dict.fromkeys(node_ids, 0)
    for node in topo:
        for target in successors[node]:
            layer[target] = max(layer[target], layer[node] + 1)
    for node in reversed(topo):
        if indegree[node] == 0 and successors[node]:
            layer[node] = min(layer[target] for target in successors[node]) - 1
    return layer


def count_crossings(layers: list[list[str]], below: dict[str, list[str]]) -> int:
    total = 0
    for upper, lower in zip(layers, layers[1:], strict=False):
        lower_pos = {key: index for index, key in enumerate(lower)}
        pairs = [(index, lower_pos[target]) for index, key in enumerate(upper) for target in below[key]]
        for i, (a1, b1) in enumerate(pairs):
            for a2, b2 in pairs[i + 1 :]:
                if (a1 - a2) * (b1 - b2) < 0:
                    total += 1
    return total


def order_layers(
    layers: list[list[str]],
    boxes: dict[str, Box],
    above: dict[str, list[str]],
    below: dict[str, list[str]],
    pulls: dict[str, list[int]],
) -> tuple[list[list[str]], int]:
    current = [sorted(layer, key=lambda key: (boxes[key].lane, boxes[key].seq)) for layer in layers]
    best = [list(layer) for layer in current]
    best_crossings = count_crossings(current, below)
    for sweep in range(LAYOUT_SWEEPS):
        downward = sweep % 2 == 0
        indices = range(1, len(current)) if downward else range(len(current) - 2, -1, -1)
        for layer_index in indices:
            reference = current[layer_index - 1] if downward else current[layer_index + 1]
            ref_pos = {key: index for index, key in enumerate(reference)}
            neighbours = above if downward else below

            def sort_key(
                item: tuple[int, str], ref: dict[str, int] = ref_pos, nbs: dict[str, list[str]] = neighbours
            ) -> tuple[int, float, int]:
                position, key = item
                linked = [ref[other] for other in nbs[key] if other in ref]
                linked += [len(ref) if pull > 0 else -1 for pull in pulls.get(key, [])]
                barycenter = sum(linked) / len(linked) if linked else float(position)
                return boxes[key].lane, barycenter, position

            current[layer_index] = [key for _, key in sorted(enumerate(current[layer_index]), key=sort_key)]
        crossings = count_crossings(current, below)
        if crossings <= best_crossings:
            best_crossings = crossings
            best = [list(layer) for layer in current]
    return best, best_crossings


def isotonic_place(desired: list[float], separations: list[float]) -> list[float]:
    offsets = [0.0]
    for gap in separations:
        offsets.append(offsets[-1] + gap)
    values = [d - o for d, o in zip(desired, offsets, strict=True)]
    blocks: list[list[float]] = []
    for value in values:
        blocks.append([value, 1.0])
        while len(blocks) > 1 and blocks[-2][0] / blocks[-2][1] > blocks[-1][0] / blocks[-1][1]:
            total, count = blocks.pop()
            blocks[-1][0] += total
            blocks[-1][1] += count
    fitted: list[float] = []
    for total, count in blocks:
        fitted.extend([total / count] * int(count))
    return [value + offset for value, offset in zip(fitted, offsets, strict=True)]


def lane_groups(layer: list[str], boxes: dict[str, Box]) -> list[list[str]]:
    groups: list[list[str]] = []
    for key in layer:
        if groups and boxes[groups[-1][0]].lane == boxes[key].lane:
            groups[-1].append(key)
        else:
            groups.append([key])
    return groups


class Placer:
    def __init__(
        self,
        boxes: dict[str, Box],
        layers: list[list[str]],
        lane_count: int,
        min_bands: list[float],
        padding: float,
        node_gap: float,
    ) -> None:
        self.boxes = boxes
        self.layers = layers
        self.lane_count = lane_count
        self.min_bands = min_bands
        self.padding = padding
        self.node_gap = node_gap
        self.required = [0.0] * lane_count
        self.offsets = [MARGIN] * lane_count
        self.bands = list(min_bands)

    def absolute(self, key: str) -> float:
        box = self.boxes[key]
        return self.offsets[box.lane] + box.local

    def separation(self, left: Box, right: Box) -> float:
        gap = self.node_gap / 2 if left.dummy or right.dummy else self.node_gap
        return (left.cross + right.cross) / 2 + gap

    def initialise(self) -> None:
        for layer in self.layers:
            for group in lane_groups(layer, self.boxes):
                position = 0.0
                previous: Box | None = None
                for key in group:
                    box = self.boxes[key]
                    position = 0.0 if previous is None else position + self.separation(previous, box)
                    box.local = position
                    previous = box
                for key in group:
                    self.boxes[key].local -= position / 2
        self.normalise()

    def normalise(self) -> None:
        start = MARGIN
        for lane in range(self.lane_count):
            members = [box for box in self.boxes.values() if box.lane == lane]
            content = 0.0
            if members:
                low = min(box.local - box.cross / 2 for box in members)
                high = max(box.local + box.cross / 2 for box in members)
                content = high - low + 2 * self.padding
                band = max(self.min_bands[lane], content)
                shift = self.padding - low + (band - content) / 2
                for box in members:
                    box.local += shift
            band = max(self.min_bands[lane], content, self.required[lane])
            self.offsets[lane] = start
            self.bands[lane] = band
            start += band

    def place(self, neighbours: dict[str, list[str]], layer: list[str]) -> None:
        for group in lane_groups(layer, self.boxes):
            desired: list[float] = []
            for key in group:
                box = self.boxes[key]
                linked = neighbours[key]
                if linked:
                    target = sum(self.absolute(other) for other in linked) / len(linked)
                    desired.append(target - self.offsets[box.lane])
                else:
                    desired.append(box.local)
            separations = [
                self.separation(self.boxes[left], self.boxes[right])
                for left, right in zip(group, group[1:], strict=False)
            ]
            for key, value in zip(group, isotonic_place(desired, separations), strict=True):
                self.boxes[key].local = value

    def same_lane(self, neighbours: dict[str, list[str]]) -> dict[str, list[str]]:
        return {
            key: [other for other in linked if self.boxes[other].lane == self.boxes[key].lane]
            for key, linked in neighbours.items()
        }

    def run(self, above: dict[str, list[str]], below: dict[str, list[str]]) -> None:
        self.initialise()
        if self.lane_count > 1:
            above = self.same_lane(above)
            below = self.same_lane(below)
        around = {key: above[key] + below[key] for key in self.boxes}
        for round_index in range(PLACEMENT_ROUNDS):
            if round_index >= PLACEMENT_ROUNDS - 4:
                for layer in self.layers:
                    self.place(around, layer)
            elif round_index % 2 == 0:
                for layer in self.layers[1:]:
                    self.place(above, layer)
            else:
                for layer in reversed(self.layers[:-1]):
                    self.place(below, layer)
            self.normalise()


def compute_layout(flow: dict[str, Any]) -> Layout:
    nodes = flow["nodes"]
    edges = flow["edges"]
    direction = flow["direction"]
    lane_index = {lane["id"]: index for index, lane in enumerate(flow["lanes"])}
    lane_count = max(1, len(flow["lanes"]))
    node_ids = [node["id"] for node in nodes]
    links = [(edge["from"], edge["to"]) for edge in edges]

    reversed_edges = break_cycles(node_ids, links)
    dag = [
        (target, source) if index in reversed_edges else (source, target)
        for index, (source, target) in enumerate(links)
        if source != target
    ]
    layer_of = assign_layers(node_ids, dag)
    lowest = min(layer_of.values())

    geometry: dict[str, tuple[float, float, float, float]] = {}
    boxes: dict[str, Box] = {}
    for index, node in enumerate(nodes):
        width, height, reserve_width, reserve_height = node_geometry(node)
        geometry[node["id"]] = (width, height, reserve_width, reserve_height)
        cross, main = (
            (reserve_width, reserve_height) if direction == "TB" else (reserve_height, reserve_width)
        )
        boxes[node["id"]] = Box(
            key=node["id"],
            lane=lane_index.get(node["lane"], 0),
            seq=float(index),
            cross=cross,
            main=main,
            layer=layer_of[node["id"]] - lowest,
        )

    above: dict[str, list[str]] = {key: [] for key in boxes}
    below: dict[str, list[str]] = {key: [] for key in boxes}
    chains: dict[int, list[str]] = {}
    for index, (source, target) in enumerate(links):
        if source == target or index in reversed_edges:
            continue
        previous = source
        chain: list[str] = []
        for layer in range(boxes[source].layer + 1, boxes[target].layer):
            key = f"~{index}.{layer}"
            boxes[key] = Box(
                key=key,
                lane=boxes[source].lane,
                seq=boxes[source].seq + 0.5,
                cross=DUMMY_SIZE,
                main=0.0,
                dummy=True,
                layer=layer,
            )
            above[key], below[key] = [], []
            chain.append(key)
        for key in [*chain, target]:
            below[previous].append(key)
            above[key].append(previous)
            previous = key
        chains[index] = chain

    layer_count = max(box.layer for box in boxes.values()) + 1
    layers: list[list[str]] = [[] for _ in range(layer_count)]
    for key, box in boxes.items():
        layers[box.layer].append(key)
    pulls: dict[str, list[int]] = {}
    for index in reversed_edges:
        source, target = links[index]
        if source == target:
            continue
        lane_delta = boxes[target].lane - boxes[source].lane
        pulls.setdefault(source, []).append(lane_delta or 1)
        pulls.setdefault(target, []).append(-lane_delta or 1)
    layers, crossings = order_layers(layers, boxes, above, below, pulls)

    has_lanes = bool(flow["lanes"])
    padding = LANE_PADDING if has_lanes else 0.0
    min_bands = (
        [max(120.0, len(lane["label"]) * CHAR_WIDTH + 40) for lane in flow["lanes"]] if has_lanes else [0.0]
    )
    placer = Placer(boxes, layers, lane_count, min_bands, padding, flow["spacing"]["node"])
    placer.run(above, below)

    main_start = MARGIN + (LANE_HEADER + LANE_PADDING if has_lanes else 0.0)
    position = main_start
    for members in layers:
        size = max(boxes[key].main for key in members)
        for key in members:
            boxes[key].center_main = position + size / 2
        position += size + flow["spacing"]["layer"]
    main_end = position - flow["spacing"]["layer"] + (LANE_PADDING if has_lanes else 0.0)

    back_edges = [index for index in sorted(reversed_edges) if links[index][0] != links[index][1]]
    gutters: dict[int, tuple[int, float]] = {}
    stacked = [0] * lane_count
    cross_lane: list[int] = []
    for index in back_edges:
        source, target = boxes[links[index][0]], boxes[links[index][1]]
        if source.lane != target.lane:
            cross_lane.append(index)
            continue
        span = range(target.layer, source.layer + 1)
        edge = max(
            box.local + box.cross / 2
            for box in boxes.values()
            if box.lane == source.lane and box.layer in span
        )
        local = edge + GUTTER_OFFSET + GUTTER_STEP * stacked[source.lane]
        stacked[source.lane] += 1
        gutters[index] = (source.lane, local)
        placer.required[source.lane] = max(placer.required[source.lane], local + padding / 2 + 10)
    placer.normalise()

    def to_xy(cross: float, main: float) -> tuple[float, float]:
        return (cross, main) if direction == "TB" else (main, cross)

    def side(axis_value: float) -> tuple[float, float]:
        return (axis_value, 0.5) if direction == "TB" else (0.5, axis_value)

    forward_out: dict[str, list[tuple[float, int]]] = {node: [] for node in node_ids}
    for index, (source, target) in enumerate(links):
        if source != target and index not in reversed_edges:
            first = chains[index][0] if chains[index] else target
            forward_out[source].append((placer.absolute(first) - placer.absolute(source), index))
    fanned_exit: dict[int, tuple[float, float]] = {}
    shape_of = {node["id"]: node["shape"] for node in nodes}
    for node_id, fan in forward_out.items():
        if len(fan) < 2 or shape_of[node_id] != "decision":
            continue
        fan.sort()
        low_delta, low_index = fan[0]
        high_delta, high_index = fan[-1]
        if low_delta < -10:
            fanned_exit[low_index] = side(0.0)
        if high_delta > 10:
            fanned_exit[high_index] = side(1.0)

    entry_spread = (0.5, 0.25, 0.75)
    incoming_back: dict[str, int] = {}

    routes: dict[int, Route] = {}
    for index, (source, target) in enumerate(links):
        route = Route()
        routes[index] = route
        if source == target:
            continue
        if index in cross_lane:
            delta = placer.absolute(target) - placer.absolute(source)
            slot = entry_spread[incoming_back.get(target, 0) % len(entry_spread)]
            incoming_back[target] = incoming_back.get(target, 0) + 1
            route.exit = side(1.0 if delta > 0 else 0.0)
            entry_side = 0.0 if delta > 0 else 1.0
            route.entry = (entry_side, slot) if direction == "TB" else (slot, entry_side)
            continue
        if index in reversed_edges:
            lane, local = gutters[index]
            gutter = placer.offsets[lane] + local
            route.points = [
                to_xy(gutter, boxes[source].center_main),
                to_xy(gutter, boxes[target].center_main),
            ]
            route.exit = (1.0, 0.5) if direction == "TB" else (0.5, 1.0)
            route.entry = route.exit
            continue
        route.points = [to_xy(placer.absolute(key), boxes[key].center_main) for key in chains[index]]
        forward_exit, forward_entry = (
            ((0.5, 1.0), (0.5, 0.0)) if direction == "TB" else ((1.0, 0.5), (0.0, 0.5))
        )
        route.exit = fanned_exit.get(index, forward_exit)
        route.entry = forward_entry

    cross_extent = placer.offsets[-1] + placer.bands[-1] + MARGIN
    return Layout(
        boxes=boxes,
        layers=layers,
        routes=routes,
        reversed_edges=set(back_edges),
        crossings=crossings,
        lane_offsets=list(placer.offsets),
        lane_bands=list(placer.bands),
        main_extent=main_end + MARGIN,
        cross_extent=cross_extent,
        geometry=geometry,
    )


def style_string(parts: dict[str, str]) -> str:
    return "".join(f"{key}={value};" for key, value in parts.items())


def html_label(text: str) -> str:
    return escape(text, quote=False).replace("\n", "<br>")


def fmt(value: float) -> str:
    rounded = round(value, 1)
    return str(int(rounded)) if rounded == int(rounded) else str(rounded)


def add_cell(
    root: ET.Element,
    cell_id: str,
    value: str,
    style: str,
    parent: str,
    tooltip: str | None = None,
    link: str | None = None,
    **attributes: str,
) -> ET.Element:
    if tooltip or link:
        wrapper = ET.SubElement(root, "UserObject", {"label": value, "id": cell_id})
        if tooltip:
            wrapper.set("tooltip", tooltip)
        if link:
            wrapper.set("link", link)
        return ET.SubElement(wrapper, "mxCell", {"style": style, "parent": parent, **attributes})
    return ET.SubElement(
        root, "mxCell", {"id": cell_id, "value": value, "style": style, "parent": parent, **attributes}
    )


def node_style(node: dict[str, Any]) -> str:
    shape = SHAPES[node["shape"]]
    fill, stroke = PALETTE[node["color"]]
    parts = {
        "whiteSpace": "nowrap" if shape.label_outside else "wrap",
        "html": "1",
        "fillColor": fill,
        "strokeColor": stroke,
    }
    if node["color"] == "gray":
        parts["fontColor"] = "#333333"
    parts.update(node["style"])
    return shape.style + style_string(parts)


def edge_style(edge: dict[str, Any], route: Route, self_loop: bool) -> str:
    parts = {
        "edgeStyle": "orthogonalEdgeStyle",
        "rounded": "1",
        "orthogonalLoop": "1",
        "jettySize": "auto",
        "html": "1",
        "endArrow": "none" if edge["arrow"] == "none" else "block",
        "endFill": "1",
        "labelBackgroundColor": "default",
    }
    if self_loop:
        parts.pop("edgeStyle")
    if edge["arrow"] == "both":
        parts["startArrow"] = "block"
        parts["startFill"] = "1"
    if edge["line"] == "dashed":
        parts["dashed"] = "1"
    elif edge["line"] == "dotted":
        parts["dashed"] = "1"
        parts["dashPattern"] = "1 4"
    if edge["color"] != "black":
        parts["strokeColor"] = EDGE_COLORS[edge["color"]]
        parts["fontColor"] = EDGE_COLORS[edge["color"]]
    if route.exit:
        parts.update({"exitX": fmt(route.exit[0]), "exitY": fmt(route.exit[1]), "exitDx": "0", "exitDy": "0"})
    if route.entry:
        parts.update(
            {"entryX": fmt(route.entry[0]), "entryY": fmt(route.entry[1]), "entryDx": "0", "entryDy": "0"}
        )
    return style_string(parts)


def build_document(flow: dict[str, Any], layout: Layout) -> ET.Element:
    direction = flow["direction"]
    width, height = (
        (layout.cross_extent, layout.main_extent)
        if direction == "TB"
        else (layout.main_extent, layout.cross_extent)
    )
    digest = hashlib.sha1(flow["title"].encode("utf-8")).hexdigest()[:20]
    mxfile = ET.Element("mxfile", {"host": "engineer-os", "agent": "drawio-flow", "type": "device"})
    diagram = ET.SubElement(mxfile, "diagram", {"id": digest, "name": flow["title"]})
    model = ET.SubElement(
        diagram,
        "mxGraphModel",
        {
            "dx": fmt(width),
            "dy": fmt(height),
            "grid": "1",
            "gridSize": "10",
            "guides": "1",
            "tooltips": "1",
            "connect": "1",
            "arrows": "1",
            "fold": "1",
            "page": "1",
            "pageScale": "1",
            "pageWidth": fmt(max(850.0, round_up(width, 50))),
            "pageHeight": fmt(max(1100.0, round_up(height, 50))),
            "math": "0",
            "shadow": "0",
        },
    )
    root = ET.SubElement(model, "root")
    ET.SubElement(root, "mxCell", {"id": "0"})
    ET.SubElement(root, "mxCell", {"id": "1", "parent": "0"})

    lane_origin: dict[str, tuple[float, float]] = {}
    for index, lane in enumerate(flow["lanes"]):
        fill, stroke = PALETTE[lane["color"]]
        parts = {
            "startSize": fmt(LANE_HEADER),
            "html": "1",
            "whiteSpace": "wrap",
            "fillColor": fill,
            "strokeColor": stroke,
            "fontStyle": "1",
            "collapsible": "0",
        }
        if direction == "LR":
            parts["horizontal"] = "0"
        offset, band = layout.lane_offsets[index], layout.lane_bands[index]
        span = layout.main_extent - 2 * MARGIN
        x, y, w, h = (offset, MARGIN, band, span) if direction == "TB" else (MARGIN, offset, span, band)
        cell = add_cell(
            root,
            f"lane-{lane['id']}",
            html_label(lane["label"]),
            "swimlane;" + style_string(parts),
            "1",
            vertex="1",
        )
        ET.SubElement(
            cell,
            "mxGeometry",
            {"x": fmt(x), "y": fmt(y), "width": fmt(w), "height": fmt(h), "as": "geometry"},
        )
        lane_origin[lane["id"]] = (x, y)

    for node in flow["nodes"]:
        box = layout.boxes[node["id"]]
        width_, height_, reserve_width, reserve_height = layout.geometry[node["id"]]
        cross = layout.lane_offsets[box.lane] + box.local
        cx, cy = (cross, box.center_main) if direction == "TB" else (box.center_main, cross)
        x = cx - width_ / 2
        y = cy - reserve_height / 2 if SHAPES[node["shape"]].label_outside else cy - height_ / 2
        parent = "1"
        if node["lane"]:
            parent = f"lane-{node['lane']}"
            origin_x, origin_y = lane_origin[node["lane"]]
            x -= origin_x
            y -= origin_y
        cell = add_cell(
            root,
            f"n-{node['id']}",
            html_label(node["label"]),
            node_style(node),
            parent,
            tooltip=node["tooltip"],
            link=node["link"],
            vertex="1",
        )
        ET.SubElement(
            cell,
            "mxGeometry",
            {"x": fmt(x), "y": fmt(y), "width": fmt(width_), "height": fmt(height_), "as": "geometry"},
        )

    for index, edge in enumerate(flow["edges"]):
        route = layout.routes[index]
        cell = add_cell(
            root,
            f"e-{edge['id']}",
            html_label(edge["label"]),
            edge_style(edge, route, edge["from"] == edge["to"]),
            "1",
            edge="1",
            source=f"n-{edge['from']}",
            target=f"n-{edge['to']}",
        )
        geometry = ET.SubElement(cell, "mxGeometry", {"relative": "1", "as": "geometry"})
        if route.points:
            points = ET.SubElement(geometry, "Array", {"as": "points"})
            for px, py in route.points:
                ET.SubElement(points, "mxPoint", {"x": fmt(px), "y": fmt(py)})
    return mxfile


def render_flow(flow: dict[str, Any]) -> tuple[str, Layout]:
    layout = compute_layout(flow)
    document = build_document(flow, layout)
    ET.indent(document, space="  ")
    return ET.tostring(document, encoding="unicode") + "\n", layout


def decode_diagram(diagram: ET.Element) -> ET.Element:
    model = diagram.find("mxGraphModel")
    if model is not None:
        return model
    text = (diagram.text or "").strip()
    if not text:
        raise ValidationError("diagram has neither an mxGraphModel nor compressed content")
    try:
        inflated = zlib.decompress(base64.b64decode(text), -15).decode("utf-8")
        return ET.fromstring(urllib.parse.unquote(inflated))
    except (ValueError, zlib.error, ET.ParseError) as error:
        raise ValidationError(f"compressed diagram cannot be decoded: {error}") from error


def check_model(model: ET.Element) -> tuple[dict[str, int], list[str]]:
    errors: list[str] = []
    if model.tag != "mxGraphModel":
        return {}, [f"expected mxGraphModel, found {model.tag}"]
    root = model.find("root")
    if root is None:
        return {}, ["mxGraphModel has no root element"]
    cells: dict[str, dict[str, str | None]] = {}
    geometries: dict[str, ET.Element | None] = {}
    for element in root:
        if element.tag == "mxCell":
            raw_cell, cell_id = element, element.get("id")
        elif element.tag in {"UserObject", "object"}:
            found = element.find("mxCell")
            if found is None:
                errors.append(f"{element.tag} {element.get('id')!r} has no mxCell child")
                continue
            raw_cell, cell_id = found, element.get("id")
        else:
            errors.append(f"unexpected element <{element.tag}> under root")
            continue
        if not cell_id:
            errors.append("cell without id")
            continue
        if cell_id in cells:
            errors.append(f"duplicate cell id {cell_id!r}")
        cells[cell_id] = {key: raw_cell.get(key) for key in ("parent", "vertex", "edge", "source", "target")}
        geometries[cell_id] = raw_cell.find("mxGeometry")
    if not any(cell["parent"] is None for cell in cells.values()):
        errors.append("no root cell (a cell without parent)")
    vertices = edges = 0
    for cell_id, cell in cells.items():
        parent = cell["parent"]
        if parent is not None and parent not in cells:
            errors.append(f"cell {cell_id!r} has unknown parent {parent!r}")
        geometry = geometries[cell_id]
        if cell["vertex"] == "1":
            vertices += 1
            if geometry is None:
                errors.append(f"vertex {cell_id!r} has no mxGeometry")
        if cell["edge"] == "1":
            edges += 1
            for end in ("source", "target"):
                ref = cell[end]
                if ref is not None and ref not in cells:
                    errors.append(f"edge {cell_id!r} has unknown {end} {ref!r}")
        if geometry is not None:
            for attribute in ("x", "y", "width", "height"):
                raw = geometry.get(attribute)
                if raw is None:
                    continue
                try:
                    float(raw)
                except ValueError:
                    errors.append(f"cell {cell_id!r} geometry {attribute}={raw!r} is not a number")
    return {"cells": len(cells), "vertices": vertices, "edges": edges}, errors


def check_document(text: str) -> dict[str, Any]:
    try:
        document = ET.fromstring(text)
    except ET.ParseError as error:
        return {"valid": False, "diagrams": [], "errors": [f"not well-formed XML: {error}"]}
    diagrams: list[dict[str, Any]] = []
    errors: list[str] = []
    if document.tag == "mxGraphModel":
        counts, found = check_model(document)
        diagrams.append({"name": None, **counts})
        errors.extend(found)
    elif document.tag == "mxfile":
        pages = document.findall("diagram")
        if not pages:
            errors.append("mxfile has no diagram elements")
        for index, diagram in enumerate(pages):
            name = diagram.get("name") or f"page {index + 1}"
            try:
                counts, found = check_model(decode_diagram(diagram))
            except ValidationError as error:
                counts, found = {}, [str(error)]
            diagrams.append({"name": name, **counts})
            errors.extend(f"{name}: {message}" for message in found)
    else:
        errors.append(f"root element must be mxfile or mxGraphModel, found {document.tag}")
    return {"valid": not errors, "diagrams": diagrams, "errors": errors}


def export_diagram(drawio_bin: str, source: Path, fmt_name: str) -> Path:
    destination = source.with_suffix(f".{fmt_name}")
    command = [drawio_bin, "--export", "--format", fmt_name, "--border", "20", "--output", str(destination)]
    if fmt_name in {"png", "svg"}:
        command.append("--embed-diagram")
    if fmt_name == "png":
        command.extend(["--scale", "2"])
    command.append(str(source))
    destination.unlink(missing_ok=True)
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=180, check=False)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise RuntimeError(f"draw.io export failed: {error}") from error
    if result.returncode != 0 or not destination.is_file():
        detail = (result.stderr or result.stdout).strip().splitlines()[-3:]
        raise RuntimeError(
            f"draw.io export to {destination} failed (exit {result.returncode}). "
            "A snap-installed drawio can only write under the home directory. " + " | ".join(detail)
        )
    return destination


def load_input(input_arg: str) -> Any:
    try:
        text = (
            sys.stdin.read() if input_arg == "-" else Path(input_arg).expanduser().read_text(encoding="utf-8")
        )
        return json.loads(text)
    except json.JSONDecodeError as error:
        raise ValidationError(f"Input is not valid JSON: {error}") from error


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    render = commands.add_parser("render", help="Render a JSON flow specification into a .drawio file.")
    render.add_argument("--input", required=True, help="Path to the flow JSON, or '-' for stdin.")
    render.add_argument("--output", type=Path, help="Destination .drawio file.")
    render.add_argument("--validate-only", action="store_true", help="Validate and lay out without writing.")
    render.add_argument(
        "--export",
        action="append",
        choices=EXPORT_FORMATS,
        default=[],
        help="Also export through the draw.io desktop CLI next to the output; repeatable.",
    )
    render.add_argument(
        "--drawio-bin", help="draw.io desktop executable (default: drawio or draw.io on PATH)."
    )
    check = commands.add_parser("check", help="Check that a .drawio file is structurally valid for draw.io.")
    check.add_argument("file", type=Path)
    args = parser.parse_args(argv)
    if args.command == "render" and not args.validate_only and args.output is None:
        parser.error("render: --output is required unless --validate-only is given")
    return args


def run_render(args: argparse.Namespace) -> dict[str, Any]:
    flow = validate_flow(load_input(args.input))
    xml_text, layout = render_flow(flow)
    report = check_document(xml_text)
    if not report["valid"]:
        raise RuntimeError("generated document failed the draw.io check: " + "; ".join(report["errors"]))
    output: str | None = None
    exports: list[str] = []
    if not args.validate_only:
        destination = args.output.expanduser().resolve()
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(xml_text, encoding="utf-8")
        output = str(destination)
        if args.export:
            drawio_bin = args.drawio_bin or shutil.which("drawio") or shutil.which("draw.io")
            if not drawio_bin:
                raise RuntimeError(f"{destination} written, but no draw.io desktop CLI was found for export")
            exports = [str(export_diagram(drawio_bin, destination, name)) for name in args.export]
    by_index = {index: edge for index, edge in enumerate(flow["edges"])}
    width, height = (
        (layout.cross_extent, layout.main_extent)
        if flow["direction"] == "TB"
        else (layout.main_extent, layout.cross_extent)
    )
    return {
        "output": output,
        "validate_only": args.validate_only,
        "title": flow["title"],
        "direction": flow["direction"],
        "nodes": len(flow["nodes"]),
        "edges": len(flow["edges"]),
        "lanes": len(flow["lanes"]),
        "layers": len(layout.layers),
        "back_edges": [f"{by_index[i]['from']}->{by_index[i]['to']}" for i in sorted(layout.reversed_edges)],
        "crossings": layout.crossings,
        "width": round(width),
        "height": round(height),
        "exports": exports,
    }


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        if args.command == "check":
            report = {
                "file": str(args.file),
                **check_document(args.file.expanduser().read_text(encoding="utf-8")),
            }
            print(json.dumps(report, indent=2))
            return 0 if report["valid"] else 1
        print(json.dumps(run_render(args), indent=2))
    except (OSError, ValidationError, RuntimeError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
