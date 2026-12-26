"""End-to-end benchmark, official 50 mm F1 gate, batch flat-zip, preview HTML, and CLI tests."""

from __future__ import annotations

import zipfile
from pathlib import Path

from cad2bim.benchmark import generate_benchmark_case, run_benchmark
from cad2bim.cli import main
from cad2bim.pipeline import run_batch_submission
from cad2bim.schema import OFFICIAL_CLASSES


def test_full_2storey_benchmark_with_defects(tmp_path: Path) -> None:
    summary = run_benchmark(tmp_path / "bench")
    assert summary["ifc_valid"] is True
    assert summary["ifc_schema"] == "IFC4"
    assert summary["max_alignment_error_mm"] < 1.0
    assert summary["repair_count"] >= 4
    hit_rules = set(summary["repairs_by_rule"].keys())
    assert "column_grid_snap" in hit_rules
    assert "wall_dedup" in hit_rules
    assert "wall_corner_snap" in hit_rules
    assert "beam_support_snap" in hit_rules

    metrics = summary["metrics"]
    assert metrics["active_class_count"] == 8
    assert metrics["official_score_100"] >= 95.0, metrics
    assert metrics["mean_3d_aabb_iou"] >= 0.90, metrics
    for cls in OFFICIAL_CLASSES:
        assert metrics["per_class"][cls]["f1"] >= 0.90, (cls, metrics["per_class"][cls])


def test_batch_flat_root_zip_and_cli_preview(tmp_path: Path) -> None:
    ds = tmp_path / "dataset"
    for cid in ("001", "002"):
        generate_benchmark_case(ds / cid, inject_defects=True)
    sub_zip = tmp_path / "submission.zip"
    batch_res = run_batch_submission(ds, sub_zip)
    assert batch_res["case_count"] == 2
    with zipfile.ZipFile(sub_zip, "r") as zf:
        names = sorted(zf.namelist())
    # Tianchi 532538 strictly forbids nested outer folders
    assert names == ["001.ifc", "002.ifc"]

    preview = tmp_path / "preview.html"
    rc = main(["benchmark", "--work-dir", str(tmp_path / "cli_bench"), "--preview", str(preview)])
    assert rc == 0
    assert preview.exists() and "<canvas" in preview.read_text(encoding="utf-8")
