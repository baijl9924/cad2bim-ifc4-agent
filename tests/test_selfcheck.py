"""Tests verifying every automated self-check and repair rule catches injected defects."""

from __future__ import annotations

from cad2bim.schema import AxisLine, BuildingModel, Element3D, StorySpec
from cad2bim.selfcheck import run_self_check


def test_selfcheck_repairs_all_defect_types() -> None:
    axes = [
        AxisLine("1", "X", (0.0, -500.0), (0.0, 6500.0), 0.0),
        AxisLine("2", "X", (6000.0, -500.0), (6000.0, 6500.0), 6000.0),
        AxisLine("A", "Y", (-500.0, 0.0), (6500.0, 0.0), 0.0),
        AxisLine("B", "Y", (-500.0, 6000.0), (6500.0, 6000.0), 6000.0),
    ]
    stories = [StorySpec("F1", 0, 0.0, 3600.0)]
    elements = [
        # Degenerate zero-height element
        Element3D("BAD_1", "IfcWall", "wall", "F1", "Bad", "box", (0.0, 0.0, 0.0), 1000.0, 200.0, 0.0),
        # Misaligned column (70 mm off grid intersection 6000,0)
        Element3D("COL_1", "IfcColumn", "column", "F1", "KZ1", "box", (6070.0, 0.0, 0.0), 500.0, 500.0, 3600.0),
        Element3D("COL_0", "IfcColumn", "column", "F1", "KZ1", "box", (0.0, 0.0, 0.0), 500.0, 500.0, 3600.0),
        # Horizontal wall + duplicate overlapping wall
        Element3D("W_N", "IfcWall", "wall", "F1", "North", "box", (3000.0, 6000.0, 0.0), 6000.0, 200.0, 3600.0, 0.0),
        Element3D("W_N_DUP", "IfcWall", "wall", "F1", "NorthDup", "box", (3000.0, 6010.0, 0.0), 5200.0, 200.0, 3600.0, 0.0),
        # Vertical wall stopping 120 mm short of W_N at y=5880
        Element3D("W_E", "IfcWall", "wall", "F1", "East", "box", (6000.0, 2940.0, 0.0), 5880.0, 200.0, 3600.0, 90.0),
        # Floating beam stopping 350 mm short of COL_1 center (100 mm gap outside 500 mm column face)
        Element3D("BM_1", "IfcBeam", "beam", "F1", "KL1", "box", (2825.0, 0.0, 3000.0), 5650.0, 300.0, 600.0, 0.0),
        # Door shifted 100 mm off W_N
        Element3D("D_1", "IfcDoor", "door", "F1", "M1021", "box", (3000.0, 5900.0, 0.0), 1000.0, 200.0, 2100.0, 0.0, host_id="W_N_DUP"),
        # Window taller than wall height
        Element3D("WIN_1", "IfcWindow", "window_curtainwall", "F1", "C1835", "box", (1500.0, 6000.0, 900.0), 1800.0, 200.0, 3200.0, 0.0, host_id="W_N", opening_sill_mm=900.0),
    ]
    model = BuildingModel("DefectTest", stories=stories, axes=axes, elements=elements)
    repairs = run_self_check(model)
    rules_hit = {r.rule for r in repairs}

    assert "degenerate_cleanup" in rules_hit
    assert "column_grid_snap" in rules_hit
    assert "wall_dedup" in rules_hit
    assert "wall_corner_snap" in rules_hit
    assert "beam_support_snap" in rules_hit
    assert "opening_host_repair" in rules_hit
    assert "storey_z_sanity" in rules_hit

    by_id = {e.element_id: e for e in model.elements}
    assert "BAD_1" not in by_id
    assert "W_N_DUP" not in by_id
    assert abs(by_id["COL_1"].origin[0] - 6000.0) < 1e-3
    assert abs(by_id["W_E"].p1_p2()[1][1] - 6000.0) < 1.0
    assert abs(by_id["BM_1"].p1_p2()[1][0] - 6000.0) < 1.0
    assert by_id["D_1"].host_id == "W_N"
    assert abs(by_id["D_1"].origin[1] - 6000.0) < 1e-3
    assert by_id["WIN_1"].height <= 2650.0
