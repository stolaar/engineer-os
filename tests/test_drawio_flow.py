from __future__ import annotations

import base64
import contextlib
import io
import json
import tempfile
import unittest
import urllib.parse
import xml.etree.ElementTree as ET
import zlib
from pathlib import Path
from typing import Any
from unittest import mock

from tests.support import SKILLS, load_module

helper = load_module(SKILLS / "drawio-flow" / "scripts" / "drawio_flow.py", "drawio_flow_under_test")
EXAMPLE_PATH = SKILLS / "drawio-flow" / "references" / "example-flow.json"


def spec(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "title": "Tiny",
        "nodes": [
            {"id": "a", "label": "Start", "shape": "start"},
            {"id": "b", "label": "Work"},
            {"id": "c", "label": "Done?", "shape": "decision"},
            {"id": "d", "label": "End", "shape": "end"},
        ],
        "edges": [
            {"from": "a", "to": "b"},
            {"from": "b", "to": "c"},
            {"from": "c", "to": "d", "label": "Yes"},
            {"from": "c", "to": "b", "label": "No"},
        ],
    }
    data.update(overrides)
    return data


def render(data: dict[str, Any]) -> tuple[ET.Element, Any]:
    text, layout = helper.render_flow(helper.validate_flow(data))
    return ET.fromstring(text), layout


def cells(document: ET.Element) -> dict[str, ET.Element]:
    found: dict[str, ET.Element] = {}
    for element in document.iter():
        if element.tag == "mxCell" and element.get("id"):
            found[element.get("id", "")] = element
        elif element.tag == "UserObject":
            inner = element.find("mxCell")
            assert inner is not None
            found[element.get("id", "")] = inner
    return found


def style(cell: ET.Element) -> dict[str, str]:
    parts = [part for part in (cell.get("style") or "").split(";") if part]
    return dict(part.split("=", 1) for part in parts if "=" in part)


def run_main(*argv: str) -> tuple[int, str, str]:
    stdout, stderr = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        code = helper.main(list(argv))
    return code, stdout.getvalue(), stderr.getvalue()


class ValidationTest(unittest.TestCase):
    def test_example_is_valid(self) -> None:
        flow = helper.validate_flow(json.loads(EXAMPLE_PATH.read_text(encoding="utf-8")))
        self.assertEqual(len(flow["lanes"]), 3)
        self.assertEqual(flow["nodes"][0]["color"], "green")

    def test_collects_every_error(self) -> None:
        bad = spec(
            direction="UP",
            extra=1,
            nodes=[
                {"id": "a", "label": "A", "shape": "star"},
                {"id": "a", "label": "B", "link": "javascript:alert(1)"},
                {"id": "bad id", "label": "C", "style": {"x": "1;y=2"}},
            ],
            edges=[{"from": "a", "to": "missing", "line": "wavy"}],
        )
        with self.assertRaises(helper.ValidationError) as raised:
            helper.validate_flow(bad)
        message = str(raised.exception)
        for expected in (
            "Unknown top-level keys: extra",
            "flow.direction",
            "nodes[0].shape",
            "duplicate node id a",
            "nodes[1].link",
            "nodes[2].id",
            "nodes[2].style.x",
            "edges[0].to: unknown node missing",
            "edges[0].line",
        ):
            self.assertIn(expected, message)

    def test_lanes_require_lane_on_every_node(self) -> None:
        with self.assertRaisesRegex(helper.ValidationError, r"nodes\[0\]\.lane: required"):
            helper.validate_flow(spec(lanes=[{"id": "x", "label": "X"}]))

    def test_rejects_non_object_and_empty_nodes(self) -> None:
        with self.assertRaises(helper.ValidationError):
            helper.validate_flow([])
        with self.assertRaisesRegex(helper.ValidationError, "nodes: must be a non-empty array"):
            helper.validate_flow(spec(nodes=[]))


class RenderTest(unittest.TestCase):
    def test_document_is_valid_drawio(self) -> None:
        text, _ = helper.render_flow(helper.validate_flow(spec()))
        report = helper.check_document(text)
        self.assertTrue(report["valid"], report["errors"])
        self.assertEqual(report["diagrams"][0]["vertices"], 4)
        self.assertEqual(report["diagrams"][0]["edges"], 4)

    def test_loop_is_reversed_and_routed_around(self) -> None:
        document, layout = render(spec())
        self.assertEqual(layout.reversed_edges, {3})
        loop = cells(document)["e-3"]
        self.assertEqual(style(loop)["exitX"], "1")
        self.assertEqual(style(loop)["entryX"], "1")
        self.assertEqual(len(loop.findall("./mxGeometry/Array/mxPoint")), 2)

    def test_layers_follow_flow_order(self) -> None:
        _, layout = render(spec())
        self.assertEqual([layout.boxes[key].layer for key in "abcd"], [0, 1, 2, 3])
        tops = [layout.boxes[key].center_main for key in "abcd"]
        self.assertEqual(tops, sorted(tops))

    def test_nodes_do_not_overlap(self) -> None:
        data = json.loads(EXAMPLE_PATH.read_text(encoding="utf-8"))
        _, layout = render(data)
        for layer in layout.layers:
            real = [layout.boxes[key] for key in layer if not layout.boxes[key].dummy]
            spans = sorted(
                (
                    layout.lane_offsets[box.lane] + box.local - box.cross / 2,
                    layout.lane_offsets[box.lane] + box.local + box.cross / 2,
                )
                for box in real
            )
            for (_, right), (left, _) in zip(spans, spans[1:], strict=False):
                self.assertLessEqual(right, left)

    def test_long_edges_get_waypoints(self) -> None:
        data = spec(
            edges=[
                {"from": "a", "to": "b"},
                {"from": "b", "to": "c"},
                {"from": "c", "to": "d"},
                {"from": "a", "to": "d"},
            ]
        )
        document, _ = render(data)
        self.assertEqual(len(cells(document)["e-3"].findall("./mxGeometry/Array/mxPoint")), 2)

    def test_lanes_contain_their_nodes(self) -> None:
        data = json.loads(EXAMPLE_PATH.read_text(encoding="utf-8"))
        document, _ = render(data)
        found = cells(document)
        lane = found["lane-ci"].find("mxGeometry")
        node = found["n-build"].find("mxGeometry")
        assert lane is not None and node is not None
        self.assertEqual(found["n-build"].get("parent"), "lane-ci")
        self.assertGreaterEqual(float(node.get("x", "-1")), 0)
        self.assertLessEqual(
            float(node.get("x", "0")) + float(node.get("width", "0")), float(lane.get("width", "0"))
        )

    def test_decision_branches_leave_from_separate_sides(self) -> None:
        data = spec(
            nodes=[
                {"id": "q", "label": "Q?", "shape": "decision"},
                {"id": "l", "label": "L"},
                {"id": "r", "label": "R"},
            ],
            edges=[{"from": "q", "to": "l"}, {"from": "q", "to": "r"}],
        )
        document, _ = render(data)
        found = cells(document)
        self.assertEqual({style(found["e-0"])["exitX"], style(found["e-1"])["exitX"]}, {"0", "1"})

    def test_lr_direction_swaps_axes(self) -> None:
        document, _ = render(spec(direction="LR"))
        found = cells(document)
        first, last = found["n-a"].find("mxGeometry"), found["n-d"].find("mxGeometry")
        assert first is not None and last is not None
        self.assertLess(float(first.get("x", "0")), float(last.get("x", "0")))

    def test_labels_are_escaped_and_links_wrap_in_user_object(self) -> None:
        data = spec(
            nodes=[{"id": "a", "label": "<b>x</b> & y\nz", "link": "https://example.com", "tooltip": "t"}],
            edges=[{"from": "a", "to": "a"}],
        )
        document, _ = render(data)
        wrapper = document.find(".//UserObject")
        assert wrapper is not None
        self.assertEqual(wrapper.get("label"), "&lt;b&gt;x&lt;/b&gt; &amp; y<br>z")
        self.assertEqual(wrapper.get("link"), "https://example.com")
        self.assertNotIn("edgeStyle", style(cells(document)["e-0"]))

    def test_style_overrides_apply(self) -> None:
        document, _ = render(spec(nodes=[{"id": "a", "label": "A", "style": {"fontStyle": 1}}], edges=[]))
        self.assertEqual(style(cells(document)["n-a"])["fontStyle"], "1")


class CheckTest(unittest.TestCase):
    def test_reads_compressed_pages(self) -> None:
        model = '<mxGraphModel><root><mxCell id="0"/><mxCell id="1" parent="0"/></root></mxGraphModel>'
        compressor = zlib.compressobj(9, zlib.DEFLATED, -15)
        packed = compressor.compress(urllib.parse.quote(model).encode()) + compressor.flush()
        text = f'<mxfile><diagram name="P">{base64.b64encode(packed).decode()}</diagram></mxfile>'
        report = helper.check_document(text)
        self.assertTrue(report["valid"], report["errors"])
        self.assertEqual(report["diagrams"][0]["cells"], 2)

    def test_reports_structural_errors(self) -> None:
        text = (
            '<mxfile><diagram name="P"><mxGraphModel><root><mxCell id="0"/><mxCell id="1" parent="0"/>'
            '<mxCell id="orphan" vertex="1" parent="9"><mxGeometry as="geometry"/></mxCell>'
            '<mxCell id="v" vertex="1" parent="1"/>'
            '<mxCell id="v" vertex="1" parent="1"><mxGeometry x="a" as="geometry"/>'
            '</mxCell><mxCell id="e" edge="1" parent="1" source="v" target="nope"/></root></mxGraphModel>'
            "</diagram></mxfile>"
        )
        errors = " | ".join(helper.check_document(text)["errors"])
        for expected in (
            "duplicate cell id 'v'",
            "unknown parent '9'",
            "unknown target 'nope'",
            "not a number",
        ):
            self.assertIn(expected, errors)

    def test_rejects_malformed_xml_and_wrong_root(self) -> None:
        self.assertFalse(helper.check_document("<mxfile>")["valid"])
        self.assertFalse(helper.check_document("<svg/>")["valid"])


class CliTest(unittest.TestCase):
    def test_render_writes_file_and_summary(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "flow.json"
            source.write_text(json.dumps(spec()), encoding="utf-8")
            output = Path(directory) / "out" / "flow.drawio"
            code, stdout, _ = run_main("render", "--input", str(source), "--output", str(output))
            self.assertEqual(code, 0)
            summary = json.loads(stdout)
            self.assertEqual(summary["back_edges"], ["c->b"])
            self.assertTrue(output.is_file())
            code, stdout, _ = run_main("check", str(output))
            self.assertEqual(code, 0)
            self.assertTrue(json.loads(stdout)["valid"])

    def test_validation_errors_exit_one(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "flow.json"
            source.write_text(json.dumps({"nodes": []}), encoding="utf-8")
            code, _, stderr = run_main("render", "--input", str(source), "--validate-only")
            self.assertEqual(code, 1)
            self.assertIn("nodes: must be a non-empty array", stderr)

    def test_export_invokes_drawio_cli(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "flow.json"
            source.write_text(json.dumps(spec()), encoding="utf-8")
            output = Path(directory) / "flow.drawio"

            def fake_run(command: list[str], **_: Any) -> Any:
                Path(command[command.index("--output") + 1]).write_bytes(b"png")
                return mock.Mock(returncode=0, stdout="", stderr="")

            with mock.patch.object(helper.subprocess, "run", side_effect=fake_run) as runner:
                code, stdout, _ = run_main(
                    "render",
                    "--input",
                    str(source),
                    "--output",
                    str(output),
                    "--export",
                    "png",
                    "--drawio-bin",
                    "drawio",
                )
            self.assertEqual(code, 0)
            command = runner.call_args.args[0]
            self.assertIn("--embed-diagram", command)
            self.assertEqual(json.loads(stdout)["exports"], [str(output.with_suffix(".png").resolve())])


if __name__ == "__main__":
    unittest.main()
