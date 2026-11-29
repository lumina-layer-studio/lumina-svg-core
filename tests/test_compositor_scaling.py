"""Compositor correctness at both sample sizes, independent of host speed."""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys

import lumina_svg_core
import pytest


SPEC = importlib.util.spec_from_file_location(
    "benchmark_compositor",
    Path(__file__).resolve().parents[1] / "tools" / "benchmark_compositor.py",
)
assert SPEC is not None and SPEC.loader is not None
COMPOSITOR = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(COMPOSITOR)
FIXTURES = Path(__file__).resolve().parent / "fixtures"


@pytest.mark.parametrize("count", [600, 2400])
def test_disconnected_paints_preserve_all_components(count: int) -> None:
    COMPOSITOR.check_disconnected(count)


@pytest.mark.parametrize("count", [200, 800])
def test_fully_overlapping_paints_preserve_final_half_planes(count: int) -> None:
    COMPOSITOR.check_overlapping(count)


@pytest.mark.parametrize("count", [150, 600])
def test_distributed_paints_preserve_each_visible_component(count: int) -> None:
    COMPOSITOR.check_distributed(count)


@pytest.mark.parametrize("count", [600, 2400])
def test_exact_duplicate_paints_keep_last_owner_and_color(count: int) -> None:
    COMPOSITOR.check_duplicates(count)


@pytest.mark.parametrize("nested", [False, True])
def test_nested_viewport_preserves_the_curve(nested: bool) -> None:
    COMPOSITOR.check_nested_viewport(nested)


def _clipped_curve_fixture(mode: str) -> str:
    path = "M-4 2" + "c1 .02 3 .02 4 0" * 27 + "v.25H-4Z"
    if mode == "clip-path":
        return (
            "<svg><defs><clipPath id='c'><rect width='100' height='20'/>"
            "</clipPath></defs>"
            f"<path clip-path='url(#c)' d='{path}'/></svg>"
        )

    mirrored = mode == "mirror"
    group = "<g transform='translate(115 0) scale(-1 1)'>" if mirrored else "<g>"
    x = 3 if mirrored else 12
    return (
        "<svg viewBox='0 0 100 24' overflow='visible'>"
        f"{group}<svg x='{x}' y='3' width='100' height='20' "
        f"viewBox='0 0 100 20'><path d='{path}'/></svg></g></svg>"
    )


def _measure_clipped_svg(svg: str) -> dict:
    # Use a fresh process for peak RSS. Stop a regressed worker before it can
    # allocate the rest of a very fine, discarded subdivision.
    program = """
import json
import os
import sys
import threading
import time
import lumina_svg_core as core

if sys.platform in {"darwin", "linux"}:
    import resource

    def peak_rss():
        rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return rss if sys.platform == "darwin" else rss * 1024

    def watch_rss():
        while True:
            time.sleep(0.01)
            rss = peak_rss()
            if rss > 192 * 1024**2:
                print(f"clip sizing crossed the RSS limit ({rss} bytes)", file=sys.stderr, flush=True)
                os._exit(1)

    threading.Thread(target=watch_rss, daemon=True).start()

svg = sys.stdin.read()
start = time.perf_counter()
result = core.analyze_svg_svg(svg, 100.0, 0.02, allow_strokes=False)
report = {
    "seconds": time.perf_counter() - start,
    "status": result.status,
    "reason": result.reason_code,
    "bbox": result.bbox,
    "components": result.raw.component_count,
    "fragments": result.unprintable_fragments.reason_codes,
}
if sys.platform in {"darwin", "linux"}:
    report["peak_rss_bytes"] = peak_rss()
print(json.dumps(report))
"""
    measured = subprocess.run(
        [sys.executable, "-B", "-c", program],
        input=svg, text=True, capture_output=True, timeout=10,
        env={**os.environ, "LUMINA_SVG_REPLAY_THREADS": "1"},
    )
    assert measured.returncode == 0, measured.stderr
    result = json.loads(measured.stdout)
    if sys.platform in {"darwin", "linux"}:
        assert result["peak_rss_bytes"] < 192 * 1024**2, result
    return result


@pytest.mark.parametrize(
    ("mode", "bbox"),
    [
        ("nested", (0.0, 0.0, 112.0, 24.0)),
        ("mirror", (0.0, 0.0, 112.0, 24.0)),
        ("clip-path", (0.0, 2.0, 100.0, 0.25)),
    ],
)
def test_curve_sizing_preserves_clipped_extent_with_bounded_memory(
    mode: str, bbox: tuple[float, ...],
) -> None:
    result = _measure_clipped_svg(_clipped_curve_fixture(mode))
    assert result["status"] == "supported", result["reason"]
    assert result["bbox"] == pytest.approx(bbox, abs=1e-5)
    assert result["components"] == 1


@pytest.mark.parametrize("viewbox", [True, False], ids=["viewport", "no-viewport"])
@pytest.mark.parametrize("direction", ["identical", "reversed"])
def test_evenodd_cancelled_curves_stop_clip_sizing(
    viewbox: bool, direction: str,
) -> None:
    svg = (FIXTURES / "clip_evenodd_cancelled.svg").read_text(encoding="utf-8")
    if direction == "reversed":
        svg = svg.replace(
            "Z M0 0C0 100 100 100 100 0Z", "Z M100 0C100 100 0 100 0 0Z",
        )
    if not viewbox:
        svg = svg.replace(' viewBox="0 0 10 10"', "", 1)
    result = _measure_clipped_svg(svg)

    assert result["seconds"] < 0.5, result
    assert result["components"] == 0
    if viewbox:
        assert result["status"] == "supported", result["reason"]
        assert result["bbox"] == [0.0, 0.0, 10.0, 10.0]
        assert result["fragments"] == ["fill_rule_cancelled"]
    else:
        assert result["status"] == "unsupported", result
        assert result["reason"] == "unsupported_clipped_geometry"


def test_uncertain_empty_clip_sizing_has_a_bounded_work_limit() -> None:
    # The clip overlaps the curve's bounding box, above the curve itself.
    # An empty coarse replay is insufficient to rule out a narrow overlap.
    result = _measure_clipped_svg(
        "<svg><defs><clipPath id='c'>"
        "<rect x='40' y='74.9' width='0.1' height='0.05'/>"
        "</clipPath></defs><path d='M0 0C0 100 100 100 100 0Z' "
        "clip-path='url(#c)'/></svg>"
    )

    assert result["status"] == "unsupported", result
    assert result["reason"] == "unsupported_clip_dynamic_range"
    assert result["components"] == 0
