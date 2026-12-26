"""Tests for pure-Python ISO-10303-21 IFC4 writer, validator, and STEP roundtrip."""

from __future__ import annotations

from pathlib import Path

from cad2bim.eval_metrics import extract_ifc_geometry, score_ifc_pair
from cad2bim.ifc4_writer import make_ifc_guid, validate_ifc4_file, write_ifc4
from cad2bim.schema import BuildingModel, Element3D, OFFICIAL_CLASSES, StorySpec


def test_guid_format_and_determinism() -> None:
    g1 = make_ifc_guid("el:WALL_0001")
    g2 = make_ifc_guid("el:WALL_0001")
    g3 = make_ifc_guid("el:WALL_0002")
    assert len(g1) == 22
    assert g1 == g2
    assert g1 != g3


def test_ifc4_export_validate_and_self_score(tmp_path: Path) -> None:
    model = BuildingModel(
        project_name="中文测试楼",
        stories=[StorySpec("F1", 0, 0.0, 3600.0)],
        elements=[
            Element3D("W1", "IfcWall", "wall", "F1", "外墙", "box", (3000.0, 0.0, 0.0), 6000.0, 200.0, 3600.0),
            Element3D("D1", "IfcDoor", "door", "F1", "M1021", "box", (3000.0, 0.0, 0.0), 1000.0, 200.0, 2100.0, host_id="W1"),
            Element3D("WIN1", "IfcWindow", "window_curtainwall", "F1", "C1815", "box", (1200.0, 0.0, 900.0), 1800.0, 200.0, 1500.0, host_id="W1", opening_sill_mm=900.0),
            Element3D("C1", "IfcColumn", "column", "F1", "KZ1", "cylinder", (0.0, 0.0, 0.0), 500.0, 500.0, 3600.0),
            Element3D("B1", "IfcBeam", "beam", "F1", "KL1", "box", (3000.0, 0.0, 3000.0), 6000.0, 300.0, 600.0),
            Element3D("S1", "IfcSlab", "slab_footing_roof", "F1", "楼板", "polygon", (3000.0, 2000.0, -120.0), 6000.0, 4000.0, 120.0, profile_points=[(0.0, 0.0), (6000.0, 0.0), (6000.0, 4000.0), (0.0, 4000.0)]),
            Element3D("ST1", "IfcStairFlight", "stair", "F1", "楼梯1", "stair", (1000.0, 2000.0, 0.0), 2700.0, 1200.0, 1800.0, 0.0, num_steps=9),
            Element3D("R1", "IfcRailing", "railing", "F1", "栏杆", "box", (3000.0, 4000.0, 0.0), 4000.0, 60.0, 1100.0),
        ],
    )
    out = tmp_path / "out.ifc"
    write_ifc4(model, out)
    res = validate_ifc4_file(out)
    assert res["valid"] is True, res["errors"]
    assert res["schema"] == "IFC4"
    assert res["type_counts"]["IFCOPENINGELEMENT"] == 2
    assert res["type_counts"]["IFCRELVOIDSELEMENT"] == 2
    assert res["type_counts"]["IFCRELFILLSELEMENT"] == 2
    assert res["type_counts"]["IFCSTAIR"] == 1
    assert res["type_counts"]["IFCPROPERTYSET"] == 8

    # Independent STEP extraction decodes all 8 classes cleanly
    geom = extract_ifc_geometry(out)
    for cls in OFFICIAL_CLASSES:
        assert geom["counts_by_class"][cls] == 1, geom["counts_by_class"]

    # Self-score must be exact 100.00
    sc = score_ifc_pair(out, out, tolerance_mm=50.0)
    assert sc["official_score_100"] == 100.0
    assert sc["mean_3d_aabb_iou"] == 1.0
