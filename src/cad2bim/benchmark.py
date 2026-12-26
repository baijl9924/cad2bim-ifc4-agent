"""Realistic 2-storey Chinese CAD (DXF) benchmark generator and end-to-end runner.

Builds an authentic multi-sheet DXF case matching Tianchi 532538 layout:
  case_dir/
    input/architecture.dxf   (F1, F2, Roof views laid out horizontally with sheet offsets)
    input/structure.dxf      (Foundation, F1 framing, F2 framing views with arbitrary offsets)
    instruction.md           (Origin at axis 1 & A, Z=0 at ±0.000, mm units)
    reference.ifc            (Independent ground-truth IFC4 built from clean design spec)
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

from .eval_metrics import score_ifc_pair
from .ifc4_writer import validate_ifc4_file, write_ifc4
from .pipeline import run_case
from .schema import BuildingModel, Element3D, StorySpec


class _AsciiDxfWriter:
    """Minimal pure-Python ASCII DXF R2010 writer supporting LINE/LWPOLYLINE/ARC/CIRCLE/TEXT."""

    def __init__(self) -> None:
        self._entities: list[str] = []

    def add_line(self, p1: tuple[float, float], p2: tuple[float, float], layer: str) -> None:
        self._entities.append(
            f"0\nLINE\n8\n{layer}\n10\n{p1[0]:.3f}\n20\n{p1[1]:.3f}\n30\n0.0\n"
            f"11\n{p2[0]:.3f}\n21\n{p2[1]:.3f}\n31\n0.0"
        )

    def add_rect(self, x0: float, y0: float, x1: float, y1: float, layer: str) -> None:
        self.add_lwpolyline([(x0, y0), (x1, y0), (x1, y1), (x0, y1)], layer, closed=True)

    def add_lwpolyline(self, pts: list[tuple[float, float]], layer: str, *, closed: bool = False) -> None:
        buf = [f"0\nLWPOLYLINE\n8\n{layer}\n90\n{len(pts)}\n70\n{1 if closed else 0}"]
        for x, y in pts:
            buf.append(f"10\n{x:.3f}\n20\n{y:.3f}")
        self._entities.append("\n".join(buf))

    def add_arc(
        self,
        center: tuple[float, float],
        radius: float,
        start_deg: float,
        end_deg: float,
        layer: str,
    ) -> None:
        self._entities.append(
            f"0\nARC\n8\n{layer}\n10\n{center[0]:.3f}\n20\n{center[1]:.3f}\n30\n0.0\n"
            f"40\n{radius:.3f}\n50\n{start_deg:.3f}\n51\n{end_deg:.3f}"
        )

    def add_circle(self, center: tuple[float, float], radius: float, layer: str) -> None:
        self._entities.append(
            f"0\nCIRCLE\n8\n{layer}\n10\n{center[0]:.3f}\n20\n{center[1]:.3f}\n30\n0.0\n40\n{radius:.3f}"
        )

    def add_text(self, pos: tuple[float, float], text: str, layer: str, height: float = 280.0) -> None:
        self._entities.append(
            f"0\nTEXT\n8\n{layer}\n10\n{pos[0]:.3f}\n20\n{pos[1]:.3f}\n30\n0.0\n"
            f"40\n{height:.1f}\n1\n{text}"
        )

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        content = (
            "0\nSECTION\n2\nHEADER\n9\n$INSUNITS\n70\n4\n0\nENDSEC\n"
            "0\nSECTION\n2\nENTITIES\n"
            + "\n".join(self._entities)
            + "\n0\nENDSEC\n0\nEOF\n"
        )
        path.write_text(content, encoding="utf-8")


def _draw_axis_grid(
    dxf: _AsciiDxfWriter,
    ox: float,
    oy: float,
    xs: list[tuple[str, float]],
    ys: list[tuple[str, float]],
) -> None:
    x_min, x_max = xs[0][1] - 1800.0, xs[-1][1] + 1800.0
    y_min, y_max = ys[0][1] - 1800.0, ys[-1][1] + 1800.0
    for lbl, x in xs:
        dxf.add_line((ox + x, oy + y_min), (ox + x, oy + y_max), "AXIS")
        dxf.add_text((ox + x, oy + y_min - 550.0), lbl, "AXIS", 320.0)
    for lbl, y in ys:
        dxf.add_line((ox + x_min, oy + y), (ox + x_max, oy + y), "AXIS")
        dxf.add_text((ox + x_min - 550.0, oy + y), lbl, "AXIS", 320.0)


def _draw_double_wall(
    dxf: _AsciiDxfWriter,
    ox: float,
    oy: float,
    p1: tuple[float, float],
    p2: tuple[float, float],
    thickness: float,
    layer: str = "A-WALL",
) -> None:
    dx, dy = p2[0] - p1[0], p2[1] - p1[1]
    l = math.hypot(dx, dy)
    nx, ny = -dy / l * thickness * 0.5, dx / l * thickness * 0.5
    dxf.add_line((ox + p1[0] + nx, oy + p1[1] + ny), (ox + p2[0] + nx, oy + p2[1] + ny), layer)
    dxf.add_line((ox + p1[0] - nx, oy + p1[1] - ny), (ox + p2[0] - nx, oy + p2[1] - ny), layer)


def _draw_window(
    dxf: _AsciiDxfWriter,
    ox: float,
    oy: float,
    cx: float,
    cy: float,
    width: float,
    thk: float,
    horizontal: bool = True,
) -> None:
    if horizontal:
        for dy in (-thk * 0.35, 0.0, thk * 0.35):
            dxf.add_line((ox + cx - width * 0.5, oy + cy + dy), (ox + cx + width * 0.5, oy + cy + dy), "A-WIND")
    else:
        for dx in (-thk * 0.35, 0.0, thk * 0.35):
            dxf.add_line((ox + cx + dx, oy + cy - width * 0.5), (ox + cx + dx, oy + cy + width * 0.5), "A-WIND")


def _build_ground_truth_model() -> BuildingModel:
    """Clean ground-truth 2-storey Chinese building model spanning all 8 official IFC4 classes."""
    # Grid: 1=0, 2=6000, 3=12000; A=0, B=6000 (12m x 6m footprint)
    stories = [
        StorySpec("F0", -1, -1200.0, 1200.0),
        StorySpec("F1", 0, 0.0, 3600.0),
        StorySpec("F2", 1, 3600.0, 3600.0),
        StorySpec("ROOF", 2, 7200.0, 1000.0),
    ]
    els: list[Element3D] = []
    slab_thk = 120.0
    col_xy = [(0.0, 0.0), (6000.0, 0.0), (12000.0, 0.0), (0.0, 6000.0), (6000.0, 6000.0), (12000.0, 6000.0)]

    # Footings (F0)
    for i, (cx, cy) in enumerate(col_xy, 1):
        els.append(Element3D(f"GT_FOOT_{i}", "IfcFooting", "slab_footing_roof", "F0", f"DJ1", "box", (cx, cy, -1200.0), 1400.0, 1400.0, 500.0))

    # F1 & F2 floor slabs + ROOF slab
    els.append(Element3D("GT_SLAB_F1", "IfcSlab", "slab_footing_roof", "F1", "F1 Slab", "polygon", (6000.0, 3000.0, -slab_thk), 12000.0, 6000.0, slab_thk, profile_points=[(0.0, 0.0), (12000.0, 0.0), (12000.0, 6000.0), (0.0, 6000.0)]))
    els.append(Element3D("GT_SLAB_F2", "IfcSlab", "slab_footing_roof", "F2", "F2 Slab", "polygon", (6000.0, 3000.0, 3600.0 - slab_thk), 12000.0, 6000.0, slab_thk, profile_points=[(0.0, 0.0), (12000.0, 0.0), (12000.0, 6000.0), (0.0, 6000.0)]))
    els.append(Element3D("GT_ROOF", "IfcRoof", "slab_footing_roof", "ROOF", "Roof Slab", "polygon", (6000.0, 3000.0, 7200.0 - slab_thk), 12000.0, 6000.0, slab_thk, profile_points=[(0.0, 0.0), (12000.0, 0.0), (12000.0, 6000.0), (0.0, 6000.0)]))

    # Columns (F1 & F2)
    for st, z0 in (("F1", 0.0), ("F2", 3600.0)):
        for i, (cx, cy) in enumerate(col_xy, 1):
            els.append(Element3D(f"GT_COL_{st}_{i}", "IfcColumn", "column", st, "KZ1 500x500", "box", (cx, cy, z0), 500.0, 500.0, 3600.0))

    # Beams (top flush with 3600 on F1 and 7200 on F2)
    for st, ztop in (("F1", 3600.0), ("F2", 7200.0)):
        els.append(Element3D(f"GT_BM_{st}_1", "IfcBeam", "beam", st, "KL1 300x600", "box", (3000.0, 0.0, ztop - 600.0), 6000.0, 300.0, 600.0, 0.0))
        els.append(Element3D(f"GT_BM_{st}_2", "IfcBeam", "beam", st, "KL1 300x600", "box", (9000.0, 0.0, ztop - 600.0), 6000.0, 300.0, 600.0, 0.0))
        els.append(Element3D(f"GT_BM_{st}_3", "IfcBeam", "beam", st, "KL1 300x600", "box", (3000.0, 6000.0, ztop - 600.0), 6000.0, 300.0, 600.0, 0.0))
        els.append(Element3D(f"GT_BM_{st}_4", "IfcBeam", "beam", st, "KL1 300x600", "box", (9000.0, 6000.0, ztop - 600.0), 6000.0, 300.0, 600.0, 0.0))
        els.append(Element3D(f"GT_BM_{st}_5", "IfcBeam", "beam", st, "KL1 300x600", "box", (0.0, 3000.0, ztop - 600.0), 6000.0, 300.0, 600.0, 90.0))
        els.append(Element3D(f"GT_BM_{st}_6", "IfcBeam", "beam", st, "KL1 300x600", "box", (6000.0, 3000.0, ztop - 600.0), 6000.0, 300.0, 600.0, 90.0))
        els.append(Element3D(f"GT_BM_{st}_7", "IfcBeam", "beam", st, "KL1 300x600", "box", (12000.0, 3000.0, ztop - 600.0), 6000.0, 300.0, 600.0, 90.0))

    # Walls (F1, F2, ROOF parapets)
    for st, z0 in (("F1", 0.0), ("F2", 3600.0)):
        els.append(Element3D(f"GT_W_{st}_N", "IfcWall", "wall", st, "Wall 200", "box", (6000.0, 6000.0, z0), 12000.0, 200.0, 3600.0, 0.0))
        els.append(Element3D(f"GT_W_{st}_S", "IfcWall", "wall", st, "Wall 200", "box", (3000.0, 0.0, z0), 6000.0, 200.0, 3600.0, 0.0))
        els.append(Element3D(f"GT_W_{st}_W", "IfcWall", "wall", st, "Wall 200", "box", (0.0, 3000.0, z0), 6000.0, 200.0, 3600.0, 90.0))
        els.append(Element3D(f"GT_W_{st}_E", "IfcWall", "wall", st, "Wall 200", "box", (12000.0, 3000.0, z0), 6000.0, 200.0, 3600.0, 90.0))
        els.append(Element3D(f"GT_W_{st}_M", "IfcWall", "wall", st, "Wall 200", "box", (6000.0, 3000.0, z0), 6000.0, 200.0, 3600.0, 90.0))
        # Curtain wall on south-east bay (6000..12000, y=0)
        els.append(Element3D(f"GT_CW_{st}", "IfcCurtainWall", "window_curtainwall", st, "MQ1", "box", (9000.0, 0.0, z0), 6000.0, 100.0, 3600.0 - slab_thk, 0.0))
        # Doors
        els.append(Element3D(f"GT_D_{st}_1", "IfcDoor", "door", st, "M1021", "box", (3000.0, 0.0, z0), 1000.0, 200.0, 2100.0, 0.0, host_id=f"GT_W_{st}_S"))
        els.append(Element3D(f"GT_D_{st}_2", "IfcDoor", "door", st, "M0921", "box", (6000.0, 2400.0, z0), 900.0, 200.0, 2100.0, 90.0, host_id=f"GT_W_{st}_M"))
        # Windows
        els.append(Element3D(f"GT_WIN_{st}_1", "IfcWindow", "window_curtainwall", st, "C1815", "box", (3000.0, 6000.0, z0 + 900.0), 1800.0, 200.0, 1500.0, 0.0, host_id=f"GT_W_{st}_N", opening_sill_mm=900.0))
        els.append(Element3D(f"GT_WIN_{st}_2", "IfcWindow", "window_curtainwall", st, "C1815", "box", (9000.0, 6000.0, z0 + 900.0), 1800.0, 200.0, 1500.0, 0.0, host_id=f"GT_W_{st}_N", opening_sill_mm=900.0))

    # Roof parapets
    els.append(Element3D("GT_RP_N", "IfcWall", "wall", "ROOF", "Parapet", "box", (6000.0, 6000.0, 7200.0), 12000.0, 240.0, 1000.0, 0.0))
    els.append(Element3D("GT_RP_S", "IfcWall", "wall", "ROOF", "Parapet", "box", (6000.0, 0.0, 7200.0), 12000.0, 240.0, 1000.0, 0.0))
    els.append(Element3D("GT_RP_W", "IfcWall", "wall", "ROOF", "Parapet", "box", (0.0, 3000.0, 7200.0), 6000.0, 240.0, 1000.0, 90.0))
    els.append(Element3D("GT_RP_E", "IfcWall", "wall", "ROOF", "Parapet", "box", (12000.0, 3000.0, 7200.0), 6000.0, 240.0, 1000.0, 90.0))

    # Stair flights + landing on F1 (bay x=7400..10200, y=1400..4400)
    els.append(Element3D("GT_STAIR_1", "IfcStairFlight", "stair", "F1", "Flight 1", "stair", (7400.0, 2000.0, 0.0), 2700.0, 1200.0, 1800.0, 0.0, num_steps=9))
    els.append(Element3D("GT_STAIR_2", "IfcStairFlight", "stair", "F1", "Flight 2", "stair", (7400.0, 3400.0, 1800.0), 2700.0, 1200.0, 1800.0, 0.0, num_steps=9))
    els.append(Element3D("GT_STAIR_LND", "IfcSlab", "stair", "F1", "Landing", "polygon", (10700.0, 2700.0, 1800.0 - slab_thk), 1200.0, 2600.0, slab_thk, profile_points=[(10100.0, 1400.0), (11300.0, 1400.0), (11300.0, 4000.0), (10100.0, 4000.0)], properties={"role": "stair_landing"}))

    # Railings on F2 & ROOF
    els.append(Element3D("GT_RAIL_F2_1", "IfcRailing", "railing", "F2", "F2 Railing", "box", (8800.0, 2700.0, 3600.0), 2600.0, 60.0, 1100.0, 0.0))
    els.append(Element3D("GT_RAIL_RF_1", "IfcRailing", "railing", "ROOF", "Roof Railing", "box", (6000.0, 100.0, 7200.0), 11800.0, 60.0, 1100.0, 0.0))

    return BuildingModel(project_name="Tianchi532538_Demo_Building", stories=stories, elements=els)


def generate_benchmark_case(case_dir: str | Path, *, inject_defects: bool = True) -> dict[str, Path]:
    """Create a realistic 2-storey Chinese DXF benchmark case + independent reference.ifc."""
    root = Path(case_dir)
    inp = root / "input"
    inp.mkdir(parents=True, exist_ok=True)

    xs = [("1", 0.0), ("2", 6000.0), ("3", 12000.0)]
    ys = [("A", 0.0), ("B", 6000.0)]
    col_xy = [(0.0, 0.0), (6000.0, 0.0), (12000.0, 0.0), (0.0, 6000.0), (6000.0, 6000.0), (12000.0, 6000.0)]

    # --- architecture.dxf (3 views laid horizontally with sheet offsets) ---
    arch = _AsciiDxfWriter()
    arch_views = [
        ("一层平面图", "±0.000", 0.0, 0.0, "F1"),
        ("二层平面图", "3.600", 28000.0, 650.0, "F2"),
        ("屋面平面图", "7.200", 56000.0, -450.0, "ROOF"),
    ]
    for title, elev_txt, ox, oy, st in arch_views:
        _draw_axis_grid(arch, ox, oy, xs, ys)
        arch.add_text((ox + 5000.0, oy - 3200.0), title, "TITLE", 420.0)
        arch.add_text((ox + 9500.0, oy - 3200.0), elev_txt, "ELEV", 300.0)

        if st == "ROOF":
            arch.add_rect(ox + 0.0, oy + 0.0, ox + 12000.0, oy + 6000.0, "A-ROOF")
            _draw_double_wall(arch, ox, oy, (0.0, 6000.0), (12000.0, 6000.0), 240.0)
            _draw_double_wall(arch, ox, oy, (0.0, 0.0), (12000.0, 0.0), 240.0)
            _draw_double_wall(arch, ox, oy, (0.0, 0.0), (0.0, 6000.0), 240.0)
            _draw_double_wall(arch, ox, oy, (12000.0, 0.0), (12000.0, 6000.0), 240.0)
            arch.add_line((ox + 100.0, oy + 100.0), (ox + 11900.0, oy + 100.0), "A-RAIL")
            continue

        # Floor slab boundary + thickness tag
        arch.add_rect(ox + 0.0, oy + 0.0, ox + 12000.0, oy + 6000.0, "A-FLOR")
        arch.add_text((ox + 2000.0, oy + 3000.0), "板厚120", "TAG", 260.0)

        # Exterior & interior walls (with intentional corner gap & duplicate on defect mode)
        _draw_double_wall(arch, ox, oy, (0.0, 6000.0), (12000.0, 6000.0), 200.0)
        if inject_defects and st == "F2":
            # Duplicate overlapping wall segment
            _draw_double_wall(arch, ox, oy, (1000.0, 6000.0), (11000.0, 6000.0), 200.0)
        _draw_double_wall(arch, ox, oy, (0.0, 0.0), (6000.0, 0.0), 200.0)
        _draw_double_wall(arch, ox, oy, (0.0, 0.0), (0.0, 6000.0), 200.0)
        east_end_y = 5880.0 if (inject_defects and st == "F1") else 6000.0  # 120 mm corner gap!
        _draw_double_wall(arch, ox, oy, (12000.0, 0.0), (12000.0, east_end_y), 200.0)
        _draw_double_wall(arch, ox, oy, (6000.0, 0.0), (6000.0, 6000.0), 200.0)

        # Curtain wall along south-east bay
        _draw_double_wall(arch, ox, oy, (6000.0, 0.0), (12000.0, 0.0), 100.0, layer="A-GLAZ")
        arch.add_text((ox + 8800.0, oy - 350.0), "MQ1", "TAG", 250.0)

        # Doors (arc swings + tags)
        door_y_shift = 90.0 if (inject_defects and st == "F1") else 0.0  # 90 mm shift from host wall!
        arch.add_arc((ox + 2500.0, oy + door_y_shift), 1000.0, 0.0, 90.0, "A-DOOR")
        arch.add_text((ox + 2800.0, oy - 400.0), "M1021", "TAG", 250.0)

        arch.add_arc((ox + 6000.0, oy + 1950.0), 900.0, 90.0, 180.0, "A-DOOR")
        arch.add_text((ox + 6350.0, oy + 2350.0), "M0921", "TAG", 250.0)

        # Windows (triple mullion lines + tags)
        _draw_window(arch, ox, oy, 3000.0, 6000.0, 1800.0, 200.0, horizontal=True)
        arch.add_text((ox + 2800.0, oy + 6350.0), "C1815", "TAG", 250.0)
        _draw_window(arch, ox, oy, 9000.0, 6000.0, 1800.0, 200.0, horizontal=True)
        arch.add_text((ox + 8800.0, oy + 6350.0), "C1815", "TAG", 250.0)

        if st == "F1":
            # Double-run stair treads (9 treads per flight @ 300 mm = 2700 mm span) + landing
            for k in range(9):
                tx = 7400.0 + k * 300.0
                arch.add_line((ox + tx, oy + 1400.0), (ox + tx, oy + 2600.0), "A-STAIR")
                arch.add_line((ox + tx, oy + 2800.0), (ox + tx, oy + 4000.0), "A-STAIR")
            arch.add_rect(ox + 10100.0, oy + 1400.0, ox + 11300.0, oy + 4000.0, "A-STAIR")
            # Out-of-scope furniture & degenerate zero-length noise (must be ignored!)
            arch.add_rect(ox + 1200.0, oy + 1200.0, ox + 2800.0, oy + 2200.0, "FURN")
            arch.add_line((ox + 500.0, oy + 500.0), (ox + 500.0, oy + 500.0), "A-WALL")
        else:
            arch.add_line((ox + 7500.0, oy + 2700.0), (ox + 10100.0, oy + 2700.0), "A-RAIL")

    arch_path = inp / "architecture.dxf"
    arch.save(arch_path)

    # --- structure.dxf (Foundation + F1 framing + F2 framing with large offsets) ---
    struct = _AsciiDxfWriter()

    # Foundation view (shifted -14000, +18500)
    fox, foy = -14000.0, 18500.0
    _draw_axis_grid(struct, fox, foy, xs, ys)
    struct.add_text((fox + 4800.0, foy - 3200.0), "基础平面布置图", "TITLE", 420.0)
    struct.add_text((fox + 9600.0, foy - 3200.0), "-1.200", "ELEV", 300.0)
    for cx, cy in col_xy:
        struct.add_rect(fox + cx - 700.0, foy + cy - 700.0, fox + cx + 700.0, foy + cy + 700.0, "S-FNDN")
        struct.add_text((fox + cx + 750.0, foy + cy), "DJ1 1400x1400x500", "TAG", 220.0)

    # F1 & F2 structural column + beam framing views
    struct_views = [
        ("一层柱及梁配筋图", "±0.000", 12000.0, 19200.0, "F1"),
        ("二层柱及梁配筋图", "3.600", 38000.0, 17800.0, "F2"),
    ]
    for title, elev_txt, ox, oy, st in struct_views:
        _draw_axis_grid(struct, ox, oy, xs, ys)
        struct.add_text((ox + 4500.0, oy - 3200.0), title, "TITLE", 420.0)
        struct.add_text((ox + 9600.0, oy - 3200.0), elev_txt, "ELEV", 300.0)

        for idx_c, (cx, cy) in enumerate(col_xy):
            dx_err = 60.0 if (inject_defects and st == "F1" and idx_c == 1) else 0.0  # 60 mm off grid!
            struct.add_rect(ox + cx + dx_err - 250.0, oy + cy - 250.0, ox + cx + dx_err + 250.0, oy + cy + 250.0, "S-COL")
            struct.add_text((ox + cx + 300.0, oy + cy + 300.0), "KZ1 500x500", "TAG", 200.0)

        # Beams (intentional floating beam stopping 350 mm short of col center / 100 mm outside face on F1 bay 1-2!)
        b1_end = 5650.0 if (inject_defects and st == "F1") else 6000.0
        beams = [
            ((0.0, 0.0), (b1_end, 0.0)),
            ((6000.0, 0.0), (12000.0, 0.0)),
            ((0.0, 6000.0), (6000.0, 6000.0)),
            ((6000.0, 6000.0), (12000.0, 6000.0)),
            ((0.0, 0.0), (0.0, 6000.0)),
            ((6000.0, 0.0), (6000.0, 6000.0)),
            ((12000.0, 0.0), (12000.0, 6000.0)),
        ]
        for bp1, bp2 in beams:
            _draw_double_wall(struct, ox, oy, bp1, bp2, 300.0, layer="S-BEAM")
            mx, my = (bp1[0] + bp2[0]) * 0.5, (bp1[1] + bp2[1]) * 0.5
            struct.add_text((ox + mx + 150.0, oy + my + 200.0), "KL1 300x600", "TAG", 200.0)

    struct_path = inp / "structure.dxf"
    struct.save(struct_path)

    # --- instruction.md (matching Tianchi 532538 conventions) ---
    instr_path = root / "instruction.md"
    instr_path.write_text(
        "# 样题任务说明（Tianchi 532538 Benchmark）\n\n"
        "- 基准原点：以首层建筑平面 1轴与A轴交点 为平面原点 (0, 0)。\n"
        "- 坐标方向：正 X 方向沿 1→3 轴，正 Y 方向沿 A→B 轴。\n"
        "- 标高基准：首层建筑完成面 ±0.000 对应 Z = 0；基础底 -1.200 m；二层 3.600 m；屋面 7.200 m。\n"
        "- 图纸单位：1:1 毫米（mm）。\n"
        "- 空间匹配距离容差：0.05 米（50 mm）。\n"
        "- 板厚：120 mm。\n",
        encoding="utf-8",
    )

    # --- Independent ground-truth reference.ifc ---
    gt_model = _build_ground_truth_model()
    ref_path = root / "reference.ifc"
    write_ifc4(gt_model, ref_path)

    return {
        "case_dir": root,
        "architecture": arch_path,
        "structure": struct_path,
        "instruction": instr_path,
        "reference": ref_path,
    }


def run_benchmark(work_dir: str | Path) -> dict[str, Any]:
    """Generate benchmark DXFs, run full pipeline, score vs reference.ifc, and save report."""
    root = Path(work_dir)
    paths = generate_benchmark_case(root / "case_001", inject_defects=True)
    out_ifc = root / "output.ifc"
    report_path = root / "report.json"

    res = run_case(
        arch_dxf=paths["architecture"],
        struct_dxf=paths["structure"],
        instruction_path=paths["instruction"],
        out_ifc=out_ifc,
        report_path=report_path,
        project_name="Tianchi532538_Demo_Building",
    )
    ifc_check = validate_ifc4_file(out_ifc)
    metrics = score_ifc_pair(out_ifc, paths["reference"], tolerance_mm=50.0, spacing_mm=200.0)
    summary = {
        "output_ifc": str(out_ifc),
        "reference_ifc": str(paths["reference"]),
        "ifc_valid": ifc_check["valid"],
        "ifc_schema": ifc_check["schema"],
        "solid_element_count": ifc_check["solid_element_count"],
        "class_counts": res["class_counts"],
        "sheet_stats": res["sheet_stats"],
        "repair_count": len(res["repairs"]),
        "repairs_by_rule": res["repairs_by_rule"],
        "max_alignment_error_mm": max((s["alignment_error_mm"] for s in res["sheet_stats"] if s["alignment_error_mm"] >= 0), default=0.0),
        "metrics": metrics,
    }
    (root / "benchmark_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return summary
