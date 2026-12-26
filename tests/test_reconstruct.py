"""Tests for parametric 3D reconstruction across all 8 official IFC4 classes."""

from __future__ import annotations

from pathlib import Path

from cad2bim.align import build_aligned_sheets
from cad2bim.benchmark import generate_benchmark_case
from cad2bim.dxf_ingest import ingest_dxf
from cad2bim.instruction_parser import parse_instruction
from cad2bim.reconstruct import reconstruct_building
from cad2bim.schema import OFFICIAL_CLASSES


def test_reconstruct_all_eight_classes(tmp_path: Path) -> None:
    paths = generate_benchmark_case(tmp_path / "case", inject_defects=False)
    inst = parse_instruction(paths["instruction"])
    arch = ingest_dxf(paths["architecture"])
    struct = ingest_dxf(paths["structure"])
    sheets, axes, stories = build_aligned_sheets(arch, struct, inst)
    model = reconstruct_building(sheets, axes, stories, inst, project_name="Test")

    counts = model.class_counts()
    for cls in OFFICIAL_CLASSES:
        assert counts[cls] > 0, f"Missing reconstructed elements for class {cls}: {counts}"

    # Verify beam section parse from KL1 300x600
    beams = [e for e in model.elements if e.ifc_type == "IfcBeam"]
    assert all(abs(b.width - 300.0) < 1.0 and abs(b.height - 600.0) < 1.0 for b in beams)

    # Verify door/window dimensions parsed from M1021/M0921/C1815
    doors = [e for e in model.elements if e.ifc_type == "IfcDoor"]
    assert any(abs(d.length - 1000.0) < 1.0 and abs(d.height - 2100.0) < 1.0 for d in doors)
    assert any(abs(d.length - 900.0) < 1.0 and abs(d.height - 2100.0) < 1.0 for d in doors)
    wins = [e for e in model.elements if e.ifc_type == "IfcWindow"]
    assert all(abs(w.length - 1800.0) < 1.0 and abs(w.height - 1500.0) < 1.0 and abs(w.opening_sill_mm - 900.0) < 1.0 for w in wins)

    # Verify curtain wall & footing & roof & stairs & railings
    assert any(e.ifc_type == "IfcCurtainWall" for e in model.elements)
    assert any(e.ifc_type == "IfcFooting" for e in model.elements)
    assert any(e.ifc_type == "IfcRoof" for e in model.elements)
    assert len([e for e in model.elements if e.ifc_type == "IfcStairFlight"]) == 2
    assert any(e.ifc_type == "IfcSlab" and e.category == "stair" for e in model.elements)
    assert len([e for e in model.elements if e.ifc_type == "IfcRailing"]) >= 2
