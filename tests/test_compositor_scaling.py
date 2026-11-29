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
    # A fresh process isolates peak RSS from unrelated tests. The old sizing
    # grid generated hundreds of thousands of vertices for these 27 cubics.
    program = """
import json
import sys
import lumina_svg_core as core

result = core.analyze_svg_svg(sys.stdin.read(), 100.0, 0.02, allow_strokes=False)
report = {
    "status": result.status,
    "reason": result.reason_code,
    "bbox": result.bbox,
    "components": result.raw.component_count,
}
if sys.platform in {"darwin", "linux"}:
    import resource
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    report["peak_rss_bytes"] = rss if sys.platform == "darwin" else rss * 1024
print(json.dumps(report))
"""
    measured = subprocess.run(
        [sys.executable, "-B", "-c", program],
        input=_clipped_curve_fixture(mode), text=True, capture_output=True,
        check=True, timeout=30,
        env={**os.environ, "LUMINA_SVG_REPLAY_THREADS": "1"},
    )
    result = json.loads(measured.stdout)
    assert result["status"] == "supported", result["reason"]
    assert result["bbox"] == pytest.approx(bbox, abs=1e-5)
    assert result["components"] == 1
    if sys.platform in {"darwin", "linux"}:
        assert result["peak_rss_bytes"] < 192 * 1024**2, result
