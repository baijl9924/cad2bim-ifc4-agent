"""Tests for cross-sheet axis-grid registration, instruction parsing, and storey inference."""

from __future__ import annotations

from pathlib import Path

from cad2bim.align import build_aligned_sheets
from cad2bim.instruction_parser import parse_instruction
from cad2bim.schema import Entity2D


def test_parse_instruction_zh_and_json(tmp_path: Path) -> None:
    md = tmp_path / "instruction.md"
    md.write_text(
        "基准原点：以首层建筑平面 2轴与B轴交点 为原点。\n"
        "首层 ±0.000 m，二层 3.800 m，屋面 7.600 m。\n"
        "板厚：150 mm。\n"
        "容差：0.05 m。\n",
        encoding="utf-8",
    )
    inst = parse_instruction(md)
    assert inst.origin_axis_x == "2"
    assert inst.origin_axis_y == "B"
    assert inst.slab_thickness_mm == 150.0
    assert inst.tolerance_mm == 50.0
    assert inst.storey_elevations_mm["F1"] == 0.0
    assert inst.storey_elevations_mm["F2"] == 3800.0
    assert inst.storey_elevations_mm["ROOF"] == 7600.0

    js = tmp_path / "spec.json"
    js.write_text('{"origin_axis_x":"1","origin_axis_y":"A","slab_thickness_mm":140}', encoding="utf-8")
    inst_j = parse_instruction(js)
    assert inst_j.origin_axis_x == "1"
    assert inst_j.slab_thickness_mm == 140.0


def _make_grid_entities(ox: float, oy: float, title: str, elev: str) -> list[Entity2D]:
    ents = [
        Entity2D("LINE", "AXIS", "AXIS", points=[(ox, oy - 1000), (ox, oy + 7000)]),
        Entity2D("TEXT", "AXIS", "AXIS", center=(ox, oy - 1300), text="1"),
        Entity2D("LINE", "AXIS", "AXIS", points=[(ox + 6000, oy - 1000), (ox + 6000, oy + 7000)]),
        Entity2D("TEXT", "AXIS", "AXIS", center=(ox + 6000, oy - 1300), text="2"),
        Entity2D("LINE", "AXIS", "AXIS", points=[(ox - 1000, oy), (ox + 7000, oy)]),
        Entity2D("TEXT", "AXIS", "AXIS", center=(ox - 1300, oy), text="A"),
        Entity2D("LINE", "AXIS", "AXIS", points=[(ox - 1000, oy + 6000), (ox + 7000, oy + 6000)]),
        Entity2D("TEXT", "AXIS", "AXIS", center=(ox - 1300, oy + 6000), text="B"),
        Entity2D("TEXT", "TITLE", "TITLE", center=(ox + 3000, oy - 2200), text=title),
        Entity2D("TEXT", "ELEV", "ELEVATION", center=(ox + 5000, oy - 2200), text=elev),
    ]
    return ents


def test_cross_sheet_offset_registration() -> None:
    arch = _make_grid_entities(500.0, -300.0, "一层平面图", "±0.000")
    arch += _make_grid_entities(28500.0, 900.0, "二层平面图", "3.600")
    struct = _make_grid_entities(-12000.0, 19000.0, "二层柱及梁配筋图", "3.600")
    struct.append(Entity2D("POLYLINE", "S-COL", "column", points=[(-12250, 18750), (-11750, 18750), (-11750, 19250), (-12250, 19250)], closed=True))

    inst = parse_instruction(None)
    sheets, axes, stories = build_aligned_sheets(arch, struct, inst)

    assert len(sheets) == 3
    assert [s.name for s in stories] == ["F1", "F2"]
    assert stories[0].elevation_mm == 0.0 and stories[0].height_mm == 3600.0
    assert stories[1].elevation_mm == 3600.0

    # Structural column at (-12000, 19000) must register exactly to global (0, 0)
    struct_sheet = [s for s in sheets if s.discipline == "structure"][0]
    assert struct_sheet.alignment_error_mm < 1e-3
    col = [e for e in struct_sheet.entities if e.category == "column"][0]
    bx0, by0, bx1, by1 = col.bbox()
    assert abs((bx0 + bx1) * 0.5) < 1.0
    assert abs((by0 + by1) * 0.5) < 1.0
    assert len(axes) >= 4
