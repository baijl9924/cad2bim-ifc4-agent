"""Parametric 3D BIM reconstruction for all 8 official Tianchi 532538 IFC4 classes."""

from __future__ import annotations

import math
import re
from collections import defaultdict

from .schema import (
    AxisLine,
    BuildingModel,
    CaseInstruction,
    Element3D,
    Entity2D,
    Point2D,
    SheetCluster,
    StorySpec,
)

# Chinese CAD tag parsers
_DOOR_TAG_RE = re.compile(r"\b(?:FM|GM|TLM|JLM|M)(\d{2})(\d{2})\b", re.IGNORECASE)
_WIN_TAG_RE = re.compile(r"\b(?:LC|TC|BYC|FC|C)(\d{2})(\d{2})\b", re.IGNORECASE)
_BEAM_SEC_RE = re.compile(r"(?:WKL|KL|LL|QL|GL|DL|JZL|L)\s*\d*(?:\([^)]*\))?\s*(\d{2,4})\s*[xX×*]\s*(\d{2,4})")
_COL_SEC_RE = re.compile(r"(?:KZ|GZ|LZ|AZ|DZ)\s*\d*\s*(\d{2,4})\s*[xX×*]\s*(\d{2,4})")
_FOOT_SEC_RE = re.compile(r"(?:DJ|CT|JC)\s*\d*\s*(\d{3,4})\s*[xX×*]\s*(\d{3,4})(?:\s*[xX×*]\s*(\d{2,4}))?")
_SLAB_THK_RE = re.compile(r"(?:板厚|h\s*=|t\s*=)\s*(\d{2,3})", re.IGNORECASE)


def _dist(a: Point2D, b: Point2D) -> float:
    return math.hypot(b[0] - a[0], b[1] - a[1])


def _angle_diff_180(a_deg: float, b_deg: float) -> float:
    d = abs((a_deg - b_deg) % 180.0)
    return min(d, 180.0 - d)


def _point_to_segment_dist(p: Point2D, a: Point2D, b: Point2D) -> tuple[float, float, Point2D]:
    """Return (perp_dist, t_clamped_in_0_1, closest_pt)."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    l2 = dx * dx + dy * dy
    if l2 < 1e-9:
        return (_dist(p, a), 0.0, a)
    t = max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / l2))
    proj = (a[0] + t * dx, a[1] + t * dy)
    return (_dist(p, proj), t, proj)


def _pair_parallel_lines(
    segments: list[tuple[Point2D, Point2D]],
    min_gap: float = 80.0,
    max_gap: float = 480.0,
    min_overlap: float = 250.0,
    angle_tol_deg: float = 5.0,
) -> tuple[list[tuple[Point2D, Point2D, float]], list[tuple[Point2D, Point2D]]]:
    """Pair opposite parallel line segments into (p1, p2, thickness) centerlines."""
    n = len(segments)
    used = [False] * n
    info: list[tuple[Point2D, Point2D, float, float, Point2D, Point2D]] = []
    for p1, p2 in segments:
        dx, dy = p2[0] - p1[0], p2[1] - p1[1]
        length = math.hypot(dx, dy)
        if length < 100.0:
            info.append((p1, p2, 0.0, 0.0, (1.0, 0.0), (0.0, 1.0)))
            continue
        ang = math.degrees(math.atan2(dy, dx)) % 180.0
        ux, uy = dx / length, dy / length
        if uy < -1e-9 or (abs(uy) <= 1e-9 and ux < 0):
            ux, uy = -ux, -uy
        nx, ny = -uy, ux
        info.append((p1, p2, length, ang, (ux, uy), (nx, ny)))

    # Collect valid candidate pairs sorted by smallest gap then largest overlap
    candidates: list[tuple[float, float, int, int, Point2D, Point2D]] = []
    for i in range(n):
        p1, p2, l1, a1, (ux, uy), (nx, ny) = info[i]
        if l1 < min_overlap:
            continue
        base_n = p1[0] * nx + p1[1] * ny
        t1a = p1[0] * ux + p1[1] * uy
        t1b = p2[0] * ux + p2[1] * uy
        if t1a > t1b:
            t1a, t1b = t1b, t1a
        for j in range(i + 1, n):
            q1, q2, l2, a2, _, _ = info[j]
            if l2 < min_overlap:
                continue
            if _angle_diff_180(a1, a2) > angle_tol_deg:
                continue
            qn = (q1[0] + q2[0]) * 0.5 * nx + (q1[1] + q2[1]) * 0.5 * ny
            gap = abs(qn - base_n)
            if not (min_gap <= gap <= max_gap):
                continue
            t2a = q1[0] * ux + q1[1] * uy
            t2b = q2[0] * ux + q2[1] * uy
            if t2a > t2b:
                t2a, t2b = t2b, t2a
            ov_a, ov_b = max(t1a, t2a), min(t1b, t2b)
            overlap = ov_b - ov_a
            if overlap < min_overlap:
                continue
            mid_n = (base_n + qn) * 0.5
            cp1 = (ux * ov_a + nx * mid_n, uy * ov_a + ny * mid_n)
            cp2 = (ux * ov_b + nx * mid_n, uy * ov_b + ny * mid_n)
            candidates.append((gap, -overlap, i, j, cp1, cp2))

    # Prefer large overlaps with realistic wall thicknesses
    candidates.sort(key=lambda c: (c[1] * 0.5 + abs(c[0] - 200.0) * 0.1))
    paired: list[tuple[Point2D, Point2D, float]] = []
    for gap, _, i, j, cp1, cp2 in candidates:
        if used[i] or used[j]:
            continue
        used[i] = True
        used[j] = True
        paired.append((cp1, cp2, gap))

    unpaired = [segments[i] for i in range(n) if not used[i] and info[i][2] >= 250.0]
    return paired, unpaired


def _nearest_text(
    center: Point2D,
    texts: list[Entity2D],
    pattern: re.Pattern[str],
    max_dist: float = 2200.0,
) -> tuple[re.Match[str], Entity2D] | None:
    best: tuple[float, re.Match[str], Entity2D] | None = None
    for te in texts:
        if te.center is None or not te.text:
            continue
        m = pattern.search(te.text)
        if not m:
            continue
        d = _dist(center, te.center)
        if d <= max_dist and (best is None or d < best[0]):
            best = (d, m, te)
    return (best[1], best[2]) if best is not None else None


def _explode_to_segments(entities: list[Entity2D]) -> list[tuple[Point2D, Point2D]]:
    segs: list[tuple[Point2D, Point2D]] = []
    for e in entities:
        if e.kind == "LINE" and len(e.points) >= 2:
            segs.append((e.points[0], e.points[1]))
        elif e.kind == "POLYLINE" and len(e.points) >= 2:
            for k in range(len(e.points) - 1):
                segs.append((e.points[k], e.points[k + 1]))
            if e.closed and _dist(e.points[-1], e.points[0]) > 1.0:
                segs.append((e.points[-1], e.points[0]))
    return segs


def _polygon_area(pts: list[Point2D]) -> float:
    a = 0.0
    for i in range(len(pts)):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % len(pts)]
        a += x1 * y2 - x2 * y1
    return abs(a) * 0.5


def _polygon_centroid(pts: list[Point2D]) -> Point2D:
    return (sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts))


def _is_duplicate_center(pt: Point2D, existing: list[Point2D], tol: float = 180.0) -> bool:
    return any(_dist(pt, q) <= tol for q in existing)


def reconstruct_building(
    sheets: list[SheetCluster],
    axes: list[AxisLine],
    stories: list[StorySpec],
    instruction: CaseInstruction,
    *,
    project_name: str = "CAD2BIM_Building",
) -> BuildingModel:
    """Build a complete 3D BuildingModel across all 8 official IFC4 classes."""
    story_map = {s.name: s for s in stories}
    if not story_map:
        default_s = StorySpec("F1", 0, 0.0, instruction.default_wall_height_mm)
        stories = [default_s]
        story_map = {"F1": default_s}

    elements: list[Element3D] = []
    counters: dict[str, int] = defaultdict(int)

    def _next_id(prefix: str) -> str:
        counters[prefix] += 1
        return f"{prefix}_{counters[prefix]:04d}"

    # Group aligned entities by (storey, discipline) and gather all texts per storey
    by_storey: dict[str, list[Entity2D]] = defaultdict(list)
    by_storey_disc: dict[tuple[str, str], list[Entity2D]] = defaultdict(list)
    for s in sheets:
        sname = s.storey_name if s.storey_name in story_map else stories[0].name
        by_storey[sname].extend(s.entities)
        by_storey_disc[(sname, s.discipline)].extend(s.entities)

    # Track global footprint bbox from walls/axes/columns for slab generation fallback
    axis_xs = [a.coord for a in axes if a.orientation == "X"]
    axis_ys = [a.coord for a in axes if a.orientation == "Y"]
    grid_bbox: tuple[float, float, float, float] | None = None
    if len(axis_xs) >= 2 and len(axis_ys) >= 2:
        grid_bbox = (min(axis_xs), min(axis_ys), max(axis_xs), max(axis_ys))

    # 1) Columns (IfcColumn) — prefer structural sheets, supplement from architectural
    col_centers_by_storey: dict[str, list[Point2D]] = defaultdict(list)
    for st in stories:
        if st.name in ("F0", "ROOF"):
            continue
        texts = [e for e in by_storey[st.name] if e.kind == "TEXT"]
        ordered_ents = by_storey_disc[(st.name, "structure")] + by_storey_disc[(st.name, "architecture")]
        for e in ordered_ents:
            if e.category != "column":
                continue
            if e.kind == "POLYLINE" and e.closed and len(e.points) >= 3:
                x0, y0, x1, y1 = e.bbox()
                w, h = x1 - x0, y1 - y0
                if not (150.0 <= w <= 1500.0 and 150.0 <= h <= 1500.0):
                    continue
                cx, cy = (x0 + x1) * 0.5, (y0 + y1) * 0.5
                if _is_duplicate_center((cx, cy), col_centers_by_storey[st.name], tol=200.0):
                    continue
                tag = ""
                tm = _nearest_text((cx, cy), texts, _COL_SEC_RE, max_dist=1800.0)
                if tm:
                    tag = tm[1].text
                col_centers_by_storey[st.name].append((cx, cy))
                elements.append(
                    Element3D(
                        element_id=_next_id("COL"),
                        ifc_type="IfcColumn",
                        category="column",
                        storey=st.name,
                        name=f"Column {tag or f'{round(w)}x{round(h)}'}",
                        geom_kind="box",
                        origin=(cx, cy, st.elevation_mm),
                        length=w,
                        width=h,
                        height=st.height_mm,
                        tag=tag,
                        properties={"section_mm": f"{round(w)}x{round(h)}", "storey_elevation_mm": st.elevation_mm},
                    )
                )
            elif e.kind == "CIRCLE" and e.center is not None and 100.0 <= e.radius <= 750.0:
                cx, cy = e.center
                if _is_duplicate_center((cx, cy), col_centers_by_storey[st.name], tol=200.0):
                    continue
                diam = e.radius * 2.0
                col_centers_by_storey[st.name].append((cx, cy))
                elements.append(
                    Element3D(
                        element_id=_next_id("COL"),
                        ifc_type="IfcColumn",
                        category="column",
                        storey=st.name,
                        name=f"Round Column D{round(diam)}",
                        geom_kind="cylinder",
                        origin=(cx, cy, st.elevation_mm),
                        length=diam,
                        width=diam,
                        height=st.height_mm,
                        properties={"diameter_mm": round(diam)},
                    )
                )

    # 2) Walls (IfcWall) — double-line parallel pairing + closed rectangular wall polylines + single-line fallback
    walls_by_storey: dict[str, list[Element3D]] = defaultdict(list)
    for st in stories:
        ents = by_storey[st.name]
        wall_ents = [e for e in ents if e.category == "wall" and e.kind in ("LINE", "POLYLINE")]
        if not wall_ents:
            continue
        is_roof = st.name == "ROOF"
        wall_h = 1000.0 if is_roof else st.height_mm

        linear_segs: list[tuple[Point2D, Point2D]] = []
        for e in wall_ents:
            if e.kind == "POLYLINE" and e.closed and len(e.points) in (4, 5):
                x0, y0, x1, y1 = e.bbox()
                dx, dy = x1 - x0, y1 - y0
                short, long = min(dx, dy), max(dx, dy)
                if 80.0 <= short <= 480.0 and long >= 300.0 and long / max(1.0, short) >= 1.8:
                    cx, cy = (x0 + x1) * 0.5, (y0 + y1) * 0.5
                    yaw = 0.0 if dx >= dy else 90.0
                    el = Element3D(
                        element_id=_next_id("WALL"),
                        ifc_type="IfcWall",
                        category="wall",
                        storey=st.name,
                        name="Parapet Wall" if is_roof else f"Wall {round(short)}",
                        geom_kind="box",
                        origin=(cx, cy, st.elevation_mm),
                        length=long,
                        width=short,
                        height=wall_h,
                        yaw_deg=yaw,
                        properties={"thickness_mm": round(short), "is_parapet": is_roof},
                    )
                    elements.append(el)
                    walls_by_storey[st.name].append(el)
                    continue
            linear_segs.extend(_explode_to_segments([e]))

        paired, unpaired = _pair_parallel_lines(linear_segs, min_gap=80.0, max_gap=480.0, min_overlap=250.0)
        for p1, p2, thickness in paired:
            length = _dist(p1, p2)
            if length < 200.0:
                continue
            cx, cy = (p1[0] + p2[0]) * 0.5, (p1[1] + p2[1]) * 0.5
            yaw = math.degrees(math.atan2(p2[1] - p1[1], p2[0] - p1[0]))
            el = Element3D(
                element_id=_next_id("WALL"),
                ifc_type="IfcWall",
                category="wall",
                storey=st.name,
                name="Parapet Wall" if is_roof else f"Wall {round(thickness)}",
                geom_kind="box",
                origin=(cx, cy, st.elevation_mm),
                length=length,
                width=round(thickness, 1),
                height=wall_h,
                yaw_deg=yaw,
                properties={"thickness_mm": round(thickness), "paired": True, "is_parapet": is_roof},
            )
            elements.append(el)
            walls_by_storey[st.name].append(el)

        # Fallback: include long unpaired segments that don't sit on an already paired wall
        for p1, p2 in unpaired:
            length = _dist(p1, p2)
            if length < 500.0:
                continue
            mid = ((p1[0] + p2[0]) * 0.5, (p1[1] + p2[1]) * 0.5)
            ang = math.degrees(math.atan2(p2[1] - p1[1], p2[0] - p1[0]))
            covered = False
            for w in walls_by_storey[st.name]:
                wp1, wp2 = w.p1_p2()
                d_mid, _, _ = _point_to_segment_dist(mid, wp1, wp2)
                if d_mid <= max(w.width, 220.0) and _angle_diff_180(ang, w.yaw_deg) < 8.0:
                    covered = True
                    break
            if covered:
                continue
            thk = 240.0 if is_roof else 200.0
            el = Element3D(
                element_id=_next_id("WALL"),
                ifc_type="IfcWall",
                category="wall",
                storey=st.name,
                name="Parapet Wall" if is_roof else f"Wall {round(thk)}",
                geom_kind="box",
                origin=(mid[0], mid[1], st.elevation_mm),
                length=length,
                width=thk,
                height=wall_h,
                yaw_deg=ang,
                properties={"thickness_mm": round(thk), "paired": False, "is_parapet": is_roof},
            )
            elements.append(el)
            walls_by_storey[st.name].append(el)

    # 3) Beams (IfcBeam) — double-line paired or single centerline + KL/L section parse
    for st in stories:
        if st.name == "F0":
            continue
        ents = by_storey[st.name]
        texts = [e for e in ents if e.kind == "TEXT"]
        beam_ents = [e for e in ents if e.category == "beam" and e.kind in ("LINE", "POLYLINE")]
        if not beam_ents:
            continue
        # Top of beam aligns with the framing elevation:
        # On F1 framing sheet (beams supporting F2 slab), if story has a slab at st.elevation+height,
        # place beams flush under next level unless tagged on ROOF.
        beam_top_z = st.elevation_mm if st.name == "ROOF" else st.elevation_mm + st.height_mm
        # Check if structural sheet explicitly represents this level's ceiling/top beams
        segs = _explode_to_segments(beam_ents)
        paired, unpaired = _pair_parallel_lines(segs, min_gap=140.0, max_gap=550.0, min_overlap=500.0)
        beam_lines: list[tuple[Point2D, Point2D, float]] = list(paired)
        for p1, p2 in unpaired:
            if _dist(p1, p2) < 800.0:
                continue
            mid = ((p1[0] + p2[0]) * 0.5, (p1[1] + p2[1]) * 0.5)
            ang = math.degrees(math.atan2(p2[1] - p1[1], p2[0] - p1[0]))
            dup = False
            for bp1, bp2, bw in beam_lines:
                d_mid, _, _ = _point_to_segment_dist(mid, bp1, bp2)
                bang = math.degrees(math.atan2(bp2[1] - bp1[1], bp2[0] - bp1[0]))
                if d_mid <= max(bw, 260.0) and _angle_diff_180(ang, bang) < 8.0:
                    dup = True
                    break
            if not dup:
                beam_lines.append((p1, p2, 300.0))

        for p1, p2, bw_geom in beam_lines:
            length = _dist(p1, p2)
            if length < 500.0:
                continue
            mid = ((p1[0] + p2[0]) * 0.5, (p1[1] + p2[1]) * 0.5)
            yaw = math.degrees(math.atan2(p2[1] - p1[1], p2[0] - p1[0]))
            bw = bw_geom
            bh = 600.0 if bw >= 280.0 else 450.0
            tag = ""
            tm = _nearest_text(mid, texts, _BEAM_SEC_RE, max_dist=1800.0)
            if tm:
                m, te = tm
                bw = float(m.group(1))
                bh = float(m.group(2))
                tag = te.text
            elements.append(
                Element3D(
                    element_id=_next_id("BEAM"),
                    ifc_type="IfcBeam",
                    category="beam",
                    storey=st.name,
                    name=f"Beam {tag or f'{round(bw)}x{round(bh)}'}",
                    geom_kind="box",
                    origin=(mid[0], mid[1], beam_top_z - bh),
                    length=length,
                    width=bw,
                    height=bh,
                    yaw_deg=yaw,
                    tag=tag,
                    properties={"width_mm": round(bw), "depth_mm": round(bh), "top_z_mm": beam_top_z},
                )
            )

    # 4) Slabs / Footings / Roof (IfcSlab, IfcFooting, IfcRoof)
    for st in stories:
        ents = by_storey[st.name]
        texts = [e for e in ents if e.kind == "TEXT"]
        s_polys = [e for e in ents if e.category == "slab_footing_roof" and e.kind == "POLYLINE" and e.closed and len(e.points) >= 3]
        if st.name == "F0":
            used_ft: list[Point2D] = []
            for e in s_polys:
                x0, y0, x1, y1 = e.bbox()
                w, h = x1 - x0, y1 - y0
                if not (400.0 <= w <= 5000.0 and 400.0 <= h <= 5000.0):
                    continue
                cx, cy = (x0 + x1) * 0.5, (y0 + y1) * 0.5
                if _is_duplicate_center((cx, cy), used_ft, tol=300.0):
                    continue
                used_ft.append((cx, cy))
                depth = 500.0
                tag = ""
                tm = _nearest_text((cx, cy), texts, _FOOT_SEC_RE, max_dist=2500.0)
                if tm:
                    m, te = tm
                    if m.group(3):
                        depth = float(m.group(3))
                    tag = te.text
                elements.append(
                    Element3D(
                        element_id=_next_id("FOOT"),
                        ifc_type="IfcFooting",
                        category="slab_footing_roof",
                        storey=st.name,
                        name=f"Footing {tag or f'{round(w)}x{round(h)}x{round(depth)}'}",
                        geom_kind="box",
                        origin=(cx, cy, st.elevation_mm),
                        length=w,
                        width=h,
                        height=depth,
                        tag=tag,
                        properties={"depth_mm": round(depth)},
                    )
                )
            continue

        # Floor slab or roof slab
        thk = instruction.slab_thickness_mm
        for te in texts:
            m = _SLAB_THK_RE.search(te.text)
            if m:
                val = float(m.group(1))
                if 80.0 <= val <= 400.0:
                    thk = val
                    break
        is_roof = st.name == "ROOF"
        large_polys = [e for e in s_polys if _polygon_area(e.points) >= 4_000_000.0]
        if large_polys:
            for e in large_polys:
                pts = e.points
                cx, cy = _polygon_centroid(pts)
                elements.append(
                    Element3D(
                        element_id=_next_id("ROOF" if is_roof else "SLAB"),
                        ifc_type="IfcRoof" if is_roof else "IfcSlab",
                        category="slab_footing_roof",
                        storey=st.name,
                        name="Roof Slab" if is_roof else f"{st.name} Floor Slab",
                        geom_kind="polygon",
                        origin=(cx, cy, st.elevation_mm - thk),
                        length=e.bbox()[2] - e.bbox()[0],
                        width=e.bbox()[3] - e.bbox()[1],
                        height=thk,
                        profile_points=list(pts),
                        properties={"thickness_mm": round(thk)},
                    )
                )
        elif grid_bbox is not None:
            x0, y0, x1, y1 = grid_bbox
            cx, cy = (x0 + x1) * 0.5, (y0 + y1) * 0.5
            elements.append(
                Element3D(
                    element_id=_next_id("ROOF" if is_roof else "SLAB"),
                    ifc_type="IfcRoof" if is_roof else "IfcSlab",
                    category="slab_footing_roof",
                    storey=st.name,
                    name="Roof Slab" if is_roof else f"{st.name} Floor Slab",
                    geom_kind="box",
                    origin=(cx, cy, st.elevation_mm - thk),
                    length=x1 - x0 + 200.0,
                    width=y1 - y0 + 200.0,
                    height=thk,
                    properties={"thickness_mm": round(thk), "inferred_from_grid": True},
                )
            )

    # 5) Doors (IfcDoor) — arc swings + Mxxxx tags snapped onto host walls
    for st in stories:
        if st.name in ("F0", "ROOF"):
            continue
        ents = by_storey[st.name]
        texts = [e for e in ents if e.kind == "TEXT"]
        host_walls = walls_by_storey.get(st.name, [])
        door_arcs = [e for e in ents if e.category == "door" and e.kind == "ARC" and e.center is not None and 500.0 <= e.radius <= 1600.0]
        used_door_pts: list[Point2D] = []

        for arc in door_arcs:
            hinge = arc.center
            assert hinge is not None
            dw = round(arc.radius, 1)
            dh = 2100.0
            tag = ""
            # Door midpoint along wall lies half-radius from hinge along one of the arc's radial ends
            r1 = math.radians(arc.start_angle)
            r2 = math.radians(arc.end_angle)
            cand1 = (hinge[0] + math.cos(r1) * dw * 0.5, hinge[1] + math.sin(r1) * dw * 0.5)
            cand2 = (hinge[0] + math.cos(r2) * dw * 0.5, hinge[1] + math.sin(r2) * dw * 0.5)

            best_wall: Element3D | None = None
            best_pt = cand1
            best_dist = 450.0
            best_off = 0.0
            for cand in (cand1, cand2):
                for w in host_walls:
                    wp1, wp2 = w.p1_p2()
                    d, t, proj = _point_to_segment_dist(cand, wp1, wp2)
                    if d < best_dist:
                        best_dist = d
                        best_wall = w
                        best_pt = proj
                        best_off = t * w.length
            # Fallback using hinge alone if neither radial midpoint matched closely
            if best_wall is None:
                for w in host_walls:
                    wp1, wp2 = w.p1_p2()
                    d, t, proj = _point_to_segment_dist(hinge, wp1, wp2)
                    if d < 500.0 and d < best_dist + 200.0:
                        best_dist = d
                        best_wall = w
                        best_pt = proj
                        best_off = t * w.length

            if _is_duplicate_center(best_pt, used_door_pts, tol=250.0):
                continue
            tm = _nearest_text(best_pt, texts, _DOOR_TAG_RE, max_dist=1800.0)
            if tm:
                m, te = tm
                dw = float(m.group(1)) * 100.0
                dh = float(m.group(2)) * 100.0
                tag = te.text
            used_door_pts.append(best_pt)
            yaw = best_wall.yaw_deg if best_wall is not None else 0.0
            thk = best_wall.width if best_wall is not None else 200.0
            elements.append(
                Element3D(
                    element_id=_next_id("DOOR"),
                    ifc_type="IfcDoor",
                    category="door",
                    storey=st.name,
                    name=f"Door {tag or f'{round(dw)}x{round(dh)}'}",
                    geom_kind="box",
                    origin=(best_pt[0], best_pt[1], st.elevation_mm),
                    length=dw,
                    width=thk,
                    height=dh,
                    yaw_deg=yaw,
                    host_id=best_wall.element_id if best_wall is not None else None,
                    opening_offset=best_off,
                    opening_sill_mm=0.0,
                    tag=tag,
                    properties={"width_mm": round(dw), "height_mm": round(dh), "sill_mm": 0},
                )
            )

    # 6) Windows & Curtain Walls (IfcWindow, IfcCurtainWall)
    for st in stories:
        if st.name in ("F0", "ROOF"):
            continue
        ents = by_storey[st.name]
        texts = [e for e in ents if e.kind == "TEXT"]
        host_walls = walls_by_storey.get(st.name, [])
        win_ents = [e for e in ents if e.category == "window_curtainwall" and e.kind in ("LINE", "POLYLINE")]
        if not win_ents:
            continue

        # Split explicit curtain wall layers/entities from regular windows
        cw_ents = [e for e in win_ents if any(k in e.layer.upper() for k in ("CW", "CURTAIN", "GLAZ", "幕墙"))]
        reg_win_ents = [e for e in win_ents if e not in cw_ents]

        # Curtain walls: paired or single facade lines -> full-storey glazed panels
        if cw_ents:
            cw_segs = _explode_to_segments(cw_ents)
            cw_paired, cw_unpaired = _pair_parallel_lines(cw_segs, min_gap=40.0, max_gap=260.0, min_overlap=500.0)
            cw_lines = list(cw_paired) + [(p1, p2, 100.0) for p1, p2 in cw_unpaired if _dist(p1, p2) >= 600.0]
            for p1, p2, thk in cw_lines:
                length = _dist(p1, p2)
                mid = ((p1[0] + p2[0]) * 0.5, (p1[1] + p2[1]) * 0.5)
                yaw = math.degrees(math.atan2(p2[1] - p1[1], p2[0] - p1[0]))
                elements.append(
                    Element3D(
                        element_id=_next_id("CW"),
                        ifc_type="IfcCurtainWall",
                        category="window_curtainwall",
                        storey=st.name,
                        name=f"CurtainWall {round(length)}",
                        geom_kind="box",
                        origin=(mid[0], mid[1], st.elevation_mm),
                        length=length,
                        width=max(80.0, round(thk, 1)),
                        height=st.height_mm - instruction.slab_thickness_mm,
                        yaw_deg=yaw,
                        properties={"width_mm": round(length), "thickness_mm": round(thk)},
                    )
                )

        # Regular windows: cluster parallel short mullion lines within 350 mm
        if reg_win_ents:
            wsegs = [s for s in _explode_to_segments(reg_win_ents) if 400.0 <= _dist(s[0], s[1]) <= 4500.0]
            used = [False] * len(wsegs)
            for i in range(len(wsegs)):
                if used[i]:
                    continue
                used[i] = True
                p1, p2 = wsegs[i]
                ang = math.degrees(math.atan2(p2[1] - p1[1], p2[0] - p1[0]))
                group = [wsegs[i]]
                mid_i = ((p1[0] + p2[0]) * 0.5, (p1[1] + p2[1]) * 0.5)
                for j in range(i + 1, len(wsegs)):
                    if used[j]:
                        continue
                    q1, q2 = wsegs[j]
                    qang = math.degrees(math.atan2(q2[1] - q1[1], q2[0] - q1[0]))
                    qmid = ((q1[0] + q2[0]) * 0.5, (q1[1] + q2[1]) * 0.5)
                    if _angle_diff_180(ang, qang) < 6.0 and _dist(mid_i, qmid) <= 400.0:
                        used[j] = True
                        group.append(wsegs[j])
                # Compute average centerline and length
                ux, uy = math.cos(math.radians(ang)), math.sin(math.radians(ang))
                all_pts = [pt for seg in group for pt in seg]
                projs = [pt[0] * ux + pt[1] * uy for pt in all_pts]
                cx = sum(pt[0] for pt in all_pts) / len(all_pts)
                cy = sum(pt[1] for pt in all_pts) / len(all_pts)
                ww = max(projs) - min(projs)
                wh = 1500.0
                sill = 900.0
                tag = ""
                tm = _nearest_text((cx, cy), texts, _WIN_TAG_RE, max_dist=1800.0)
                if tm:
                    m, te = tm
                    ww = float(m.group(1)) * 100.0
                    wh = float(m.group(2)) * 100.0
                    tag = te.text
                    if "LC" in tag.upper() or wh >= 2100.0:
                        sill = 0.0
                # Snap to host wall if nearby
                best_wall: Element3D | None = None
                best_pt = (cx, cy)
                best_d = 400.0
                best_off = 0.0
                for w in host_walls:
                    wp1, wp2 = w.p1_p2()
                    d, t, proj = _point_to_segment_dist((cx, cy), wp1, wp2)
                    if d < best_d and _angle_diff_180(ang, w.yaw_deg) < 10.0:
                        best_d = d
                        best_wall = w
                        best_pt = proj
                        best_off = t * w.length
                yaw = best_wall.yaw_deg if best_wall is not None else ang
                thk = best_wall.width if best_wall is not None else 200.0
                elements.append(
                    Element3D(
                        element_id=_next_id("WIN"),
                        ifc_type="IfcWindow",
                        category="window_curtainwall",
                        storey=st.name,
                        name=f"Window {tag or f'{round(ww)}x{round(wh)}'}",
                        geom_kind="box",
                        origin=(best_pt[0], best_pt[1], st.elevation_mm + sill),
                        length=ww,
                        width=thk,
                        height=wh,
                        yaw_deg=yaw,
                        host_id=best_wall.element_id if best_wall is not None else None,
                        opening_offset=best_off,
                        opening_sill_mm=sill,
                        tag=tag,
                        properties={"width_mm": round(ww), "height_mm": round(wh), "sill_mm": round(sill)},
                    )
                )

    # 7) Stairs (IfcStairFlight + intermediate landing IfcSlab tagged category='stair')
    for st in stories:
        if st.name in ("F0", "ROOF"):
            continue
        ents = by_storey[st.name]
        stair_ents = [e for e in ents if e.category == "stair"]
        if not stair_ents:
            continue

        # Landings from closed polylines on stair layer
        for e in stair_ents:
            if e.kind == "POLYLINE" and e.closed and len(e.points) >= 3:
                area = _polygon_area(e.points)
                if 500_000.0 <= area <= 12_000_000.0:
                    cx, cy = _polygon_centroid(e.points)
                    thk = instruction.slab_thickness_mm
                    elements.append(
                        Element3D(
                            element_id=_next_id("STAIR_LND"),
                            ifc_type="IfcSlab",
                            category="stair",
                            storey=st.name,
                            name=f"{st.name} Stair Landing",
                            geom_kind="polygon",
                            origin=(cx, cy, st.elevation_mm + st.height_mm * 0.5 - thk),
                            length=e.bbox()[2] - e.bbox()[0],
                            width=e.bbox()[3] - e.bbox()[1],
                            height=thk,
                            profile_points=list(e.points),
                            properties={"role": "stair_landing", "thickness_mm": round(thk)},
                        )
                    )

        # Group parallel tread lines into stair flights
        tread_segs = [s for s in _explode_to_segments([e for e in stair_ents if e.kind == "LINE" or (e.kind == "POLYLINE" and not e.closed)]) if 700.0 <= _dist(s[0], s[1]) <= 2400.0]
        used = [False] * len(tread_segs)
        flights: list[list[tuple[Point2D, Point2D]]] = []
        for i in range(len(tread_segs)):
            if used[i]:
                continue
            p1, p2 = tread_segs[i]
            ang = math.degrees(math.atan2(p2[1] - p1[1], p2[0] - p1[0])) % 180.0
            nx, ny = -math.sin(math.radians(ang)), math.cos(math.radians(ang))
            ux, uy = math.cos(math.radians(ang)), math.sin(math.radians(ang))
            c1 = ((p1[0] + p2[0]) * 0.5, (p1[1] + p2[1]) * 0.5)
            u_mid = c1[0] * ux + c1[1] * uy
            len_i = _dist(p1, p2)
            grp = [tread_segs[i]]
            used[i] = True
            for j in range(i + 1, len(tread_segs)):
                if used[j]:
                    continue
                q1, q2 = tread_segs[j]
                qang = math.degrees(math.atan2(q2[1] - q1[1], q2[0] - q1[0])) % 180.0
                if _angle_diff_180(ang, qang) > 5.0:
                    continue
                if abs(_dist(q1, q2) - len_i) > 250.0:
                    continue
                qc = ((q1[0] + q2[0]) * 0.5, (q1[1] + q2[1]) * 0.5)
                if abs((qc[0] * ux + qc[1] * uy) - u_mid) > 300.0:
                    continue
                grp.append(tread_segs[j])
                used[j] = True
            if len(grp) >= 4:
                flights.append(grp)

        # Build flights (split total story rise evenly when multiple flights present)
        for fi, grp in enumerate(flights):
            p1, p2 = grp[0]
            ang = math.degrees(math.atan2(p2[1] - p1[1], p2[0] - p1[0])) % 180.0
            ux, uy = math.cos(math.radians(ang)), math.sin(math.radians(ang))
            nx, ny = -uy, ux
            # Keep run axis in canonical +X/+Y hemisphere (so 90-deg treads run along +X, not -X)
            if nx < -1e-6 or (abs(nx) <= 1e-6 and ny < 0.0):
                nx, ny = -nx, -ny
            centers = [((s[0][0] + s[1][0]) * 0.5, (s[0][1] + s[1][1]) * 0.5) for s in grp]
            n_coords = sorted(c[0] * nx + c[1] * ny for c in centers)
            u_avg = sum(c[0] * ux + c[1] * uy for c in centers) / len(centers)
            tread_width = sum(_dist(s[0], s[1]) for s in grp) / len(grp)
            step_count = len(grp)
            tread_spacing = (n_coords[-1] - n_coords[0]) / max(1, step_count - 1)
            run_len = (n_coords[-1] - n_coords[0]) + tread_spacing
            # Flight 0 rises from story base to half-story; Flight 1 from half-story to next level
            if len(flights) >= 2:
                rise = st.height_mm * 0.5
                z0 = st.elevation_mm + (fi % 2) * rise
            else:
                rise = st.height_mm
                z0 = st.elevation_mm
            start_pt = (ux * u_avg + nx * n_coords[0], uy * u_avg + ny * n_coords[0])
            run_yaw = math.degrees(math.atan2(ny, nx))
            elements.append(
                Element3D(
                    element_id=_next_id("STAIR"),
                    ifc_type="IfcStairFlight",
                    category="stair",
                    storey=st.name,
                    name=f"{st.name} Stair Flight {fi + 1}",
                    geom_kind="stair",
                    origin=(start_pt[0], start_pt[1], z0),
                    length=run_len,
                    width=tread_width,
                    height=rise,
                    yaw_deg=run_yaw,
                    num_steps=step_count,
                    properties={"num_risers": step_count, "tread_mm": round(tread_spacing)},
                )
            )

    # 8) Railings (IfcRailing) — balcony, corridor, and stairwell guardrails (1100 mm height)
    for st in stories:
        if st.name == "F0":
            continue
        rail_ents = [e for e in by_storey[st.name] if e.category == "railing" and e.kind in ("LINE", "POLYLINE")]
        for p1, p2 in _explode_to_segments(rail_ents):
            length = _dist(p1, p2)
            if length < 200.0:
                continue
            mid = ((p1[0] + p2[0]) * 0.5, (p1[1] + p2[1]) * 0.5)
            yaw = math.degrees(math.atan2(p2[1] - p1[1], p2[0] - p1[0]))
            elements.append(
                Element3D(
                    element_id=_next_id("RAIL"),
                    ifc_type="IfcRailing",
                    category="railing",
                    storey=st.name,
                    name=f"{st.name} Railing",
                    geom_kind="box",
                    origin=(mid[0], mid[1], st.elevation_mm),
                    length=length,
                    width=60.0,
                    height=1100.0,
                    yaw_deg=yaw,
                    properties={"guard_height_mm": 1100},
                )
            )

    sheet_stats = [
        {
            "sheet_id": s.sheet_id,
            "source_file": s.source_file,
            "discipline": s.discipline,
            "storey": s.storey_name,
            "title": s.title,
            "entity_count": len(s.entities),
            "axis_count": len(s.axes),
            "offset_xy_mm": [round(s.offset_xy[0], 2), round(s.offset_xy[1], 2)],
            "rotation_deg": round(s.rotation_deg, 3),
            "alignment_error_mm": round(s.alignment_error_mm, 3),
        }
        for s in sheets
    ]

    return BuildingModel(
        project_name=project_name,
        stories=stories,
        axes=axes,
        elements=elements,
        sheet_stats=sheet_stats,
        metadata={
            "origin_axis_x": instruction.origin_axis_x,
            "origin_axis_y": instruction.origin_axis_y,
            "datum_elevation_mm": instruction.datum_elevation_mm,
            "tolerance_mm": instruction.tolerance_mm,
        },
    )
