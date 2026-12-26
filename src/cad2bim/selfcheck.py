"""Automated geometric self-check and iterative repair agent for BuildingModel."""

from __future__ import annotations

import math

from .schema import AxisLine, BuildingModel, Element3D, Point2D, RepairRecord


def _dist(a: Point2D, b: Point2D) -> float:
    return math.hypot(b[0] - a[0], b[1] - a[1])


def _angle_diff_180(a_deg: float, b_deg: float) -> float:
    d = abs((a_deg - b_deg) % 180.0)
    return min(d, 180.0 - d)


def _point_to_seg(p: Point2D, a: Point2D, b: Point2D) -> tuple[float, float, Point2D]:
    dx, dy = b[0] - a[0], b[1] - a[1]
    l2 = dx * dx + dy * dy
    if l2 < 1e-9:
        return (_dist(p, a), 0.0, a)
    t = max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / l2))
    proj = (a[0] + t * dx, a[1] + t * dy)
    return (_dist(p, proj), t, proj)


def _set_linear_endpoints(el: Element3D, p1: Point2D, p2: Point2D) -> None:
    el.origin = ((p1[0] + p2[0]) * 0.5, (p1[1] + p2[1]) * 0.5, el.origin[2])
    el.length = _dist(p1, p2)
    el.yaw_deg = math.degrees(math.atan2(p2[1] - p1[1], p2[0] - p1[0]))


def _axis_intersections(axes: list[AxisLine]) -> list[Point2D]:
    xs = [a.coord for a in axes if a.orientation == "X"]
    ys = [a.coord for a in axes if a.orientation == "Y"]
    return [(x, y) for x in xs for y in ys]


def _collinear_overlap_ratio(a: Element3D, b: Element3D) -> tuple[bool, float, float]:
    """Return (is_collinear, perp_dist_mm, overlap_ratio_over_shorter)."""
    if _angle_diff_180(a.yaw_deg, b.yaw_deg) > 6.0:
        return (False, 1e9, 0.0)
    ap1, ap2 = a.p1_p2()
    bp1, bp2 = b.p1_p2()
    ux, uy = math.cos(math.radians(a.yaw_deg)), math.sin(math.radians(a.yaw_deg))
    nx, ny = -uy, ux
    an = a.origin[0] * nx + a.origin[1] * ny
    bn = b.origin[0] * nx + b.origin[1] * ny
    perp = abs(an - bn)
    if perp > max(a.width, b.width, 100.0) * 0.85:
        return (False, perp, 0.0)
    a1, a2 = sorted([ap1[0] * ux + ap1[1] * uy, ap2[0] * ux + ap2[1] * uy])
    b1, b2 = sorted([bp1[0] * ux + bp1[1] * uy, bp2[0] * ux + bp2[1] * uy])
    ov = min(a2, b2) - max(a1, b1)
    shorter = max(1.0, min(a2 - a1, b2 - b1))
    return (True, perp, max(0.0, ov / shorter))


def run_self_check(
    model: BuildingModel,
    *,
    wall_gap_tol_mm: float = 280.0,
    beam_support_tol_mm: float = 450.0,
    column_snap_tol_mm: float = 120.0,
    opening_host_tol_mm: float = 350.0,
) -> list[RepairRecord]:
    """Run automated geometric checks and in-place repairs, appending audit records."""
    repairs: list[RepairRecord] = []

    # 1) Prune degenerate / zero-volume / NaN elements
    kept: list[Element3D] = []
    for el in model.elements:
        coords = list(el.origin) + [el.length, el.width, el.height]
        bad_num = any(math.isnan(v) or math.isinf(v) for v in coords)
        if bad_num or el.height < 20.0 or el.length < 20.0 or el.width < 10.0 or el.volume_mm3() < 1000.0:
            repairs.append(
                RepairRecord(
                    rule="degenerate_cleanup",
                    severity="warning",
                    element_ids=[el.element_id],
                    message=f"Removed degenerate {el.ifc_type} ({el.length:.1f}x{el.width:.1f}x{el.height:.1f} mm).",
                    action="removed",
                    fixed=True,
                )
            )
            continue
        kept.append(el)
    model.elements = kept

    # 2) Snap slightly misaligned columns onto nearest axis intersection
    intersections = _axis_intersections(model.axes)
    if intersections:
        for el in model.elements:
            if el.ifc_type != "IfcColumn":
                continue
            cx, cy, cz = el.origin
            best = min(intersections, key=lambda pt: _dist((cx, cy), pt))
            d = _dist((cx, cy), best)
            if 5.0 <= d <= column_snap_tol_mm:
                el.origin = (best[0], best[1], cz)
                repairs.append(
                    RepairRecord(
                        rule="column_grid_snap",
                        severity="info",
                        element_ids=[el.element_id],
                        message=f"Column offset {d:.1f} mm from grid intersection; snapped to ({best[0]:.0f}, {best[1]:.0f}).",
                        action="snapped_to_grid",
                        fixed=True,
                        delta={"dx_mm": round(best[0] - cx, 2), "dy_mm": round(best[1] - cy, 2)},
                    )
                )

    # 3) Deduplicate overlapping collinear walls on the same storey
    to_drop: set[str] = set()
    walls = [e for e in model.elements if e.ifc_type == "IfcWall"]
    walls_by_id = {w.element_id: w for w in walls}
    for i in range(len(walls)):
        wa = walls[i]
        if wa.element_id in to_drop:
            continue
        for j in range(i + 1, len(walls)):
            wb = walls[j]
            if wb.element_id in to_drop or wa.storey != wb.storey:
                continue
            ok, perp, ov_ratio = _collinear_overlap_ratio(wa, wb)
            if ok and ov_ratio >= 0.72:
                drop_el, keep_el = (wb, wa) if wa.length >= wb.length else (wa, wb)
                to_drop.add(drop_el.element_id)
                # Re-host any openings pointing to dropped wall
                for op in model.elements:
                    if op.host_id == drop_el.element_id:
                        op.host_id = keep_el.element_id
                repairs.append(
                    RepairRecord(
                        rule="wall_dedup",
                        severity="warning",
                        element_ids=[drop_el.element_id, keep_el.element_id],
                        message=f"Duplicate wall overlap ({ov_ratio:.2f}, perp={perp:.1f} mm); dropped {drop_el.element_id}.",
                        action="deduplicated",
                        fixed=True,
                        delta={"overlap_ratio": round(ov_ratio, 3), "kept": keep_el.element_id},
                    )
                )
                if drop_el is wa:
                    break
    if to_drop:
        model.elements = [e for e in model.elements if e.element_id not in to_drop]

    # 4) Close wall corner L/T-junction gaps
    walls = [e for e in model.elements if e.ifc_type == "IfcWall"]
    walls_by_storey: dict[str, list[Element3D]] = {}
    for w in walls:
        walls_by_storey.setdefault(w.storey, []).append(w)

    for st_name, st_walls in walls_by_storey.items():
        for w in st_walls:
            p1, p2 = w.p1_p2()
            changed = False
            new_p1, new_p2 = p1, p2
            for end_idx, pt in ((0, p1), (1, p2)):
                best_d = wall_gap_tol_mm
                best_proj: Point2D | None = None
                best_other: Element3D | None = None
                for other in st_walls:
                    if other is w:
                        continue
                    op1, op2 = other.p1_p2()
                    # Only snap across intersecting / perpendicular junctions
                    if _angle_diff_180(w.yaw_deg, other.yaw_deg) < 20.0:
                        continue
                    d, _, proj = _point_to_seg(pt, op1, op2)
                    # Check gap relative to wall centerline (skip if already embedded inside other.width/2)
                    if 10.0 < d <= best_d:
                        best_d = d
                        best_proj = proj
                        best_other = other
                if best_proj is not None and best_other is not None:
                    # Only extend along w's own axis toward best_proj so we don't skew angle
                    ux, uy = math.cos(math.radians(w.yaw_deg)), math.sin(math.radians(w.yaw_deg))
                    delta_along = (best_proj[0] - pt[0]) * ux + (best_proj[1] - pt[1]) * uy
                    # Ensure direction points outward from wall center
                    sign = -1.0 if end_idx == 0 else 1.0
                    ext = delta_along * sign
                    if 10.0 < ext <= wall_gap_tol_mm:
                        shifted = (pt[0] + sign * ux * ext, pt[1] + sign * uy * ext)
                        if end_idx == 0:
                            new_p1 = shifted
                        else:
                            new_p2 = shifted
                        changed = True
                        repairs.append(
                            RepairRecord(
                                rule="wall_corner_snap",
                                severity="info",
                                element_ids=[w.element_id, best_other.element_id],
                                message=f"Closed {ext:.1f} mm corner gap between {w.element_id} and {best_other.element_id} on {st_name}.",
                                action="extended_endpoint",
                                fixed=True,
                                delta={"extension_mm": round(ext, 2), "end": end_idx},
                            )
                        )
            if changed:
                _set_linear_endpoints(w, new_p1, new_p2)

    # 5) Extend floating beams to nearest supporting column or wall
    cols_by_storey: dict[str, list[Element3D]] = {}
    for el in model.elements:
        if el.ifc_type == "IfcColumn":
            cols_by_storey.setdefault(el.storey, []).append(el)

    for b in [e for e in model.elements if e.ifc_type == "IfcBeam"]:
        supports_cols = cols_by_storey.get(b.storey, [])
        supports_walls = walls_by_storey.get(b.storey, [])
        p1, p2 = b.p1_p2()
        new_p1, new_p2 = p1, p2
        ux, uy = math.cos(math.radians(b.yaw_deg)), math.sin(math.radians(b.yaw_deg))
        changed = False
        for end_idx, pt in ((0, p1), (1, p2)):
            sign = -1.0 if end_idx == 0 else 1.0
            # Check if beam end actually enters a column (with 20 mm bearing) or meets a transverse wall
            supported = any(_dist(pt, (c.origin[0], c.origin[1])) <= max(c.length, c.width) * 0.5 - 20.0 for c in supports_cols)
            if not supported:
                supported = any(
                    _angle_diff_180(b.yaw_deg, w.yaw_deg) >= 20.0
                    and _point_to_seg(pt, *w.p1_p2())[0] <= max(w.width, 160.0) * 0.5
                    for w in supports_walls
                )
            if supported:
                continue
            best_ext = beam_support_tol_mm
            best_target = ""
            for c in supports_cols:
                cx, cy = c.origin[0], c.origin[1]
                perp = abs(-(cx - pt[0]) * uy + (cy - pt[1]) * ux)
                ext = ((cx - pt[0]) * ux + (cy - pt[1]) * uy) * sign
                if perp <= max(c.length, c.width) * 0.6 and 10.0 <= ext <= best_ext:
                    best_ext = ext
                    best_target = c.element_id
            for w in supports_walls:
                if _angle_diff_180(b.yaw_deg, w.yaw_deg) < 20.0:
                    continue
                d, _, proj = _point_to_seg(pt, *w.p1_p2())
                ext = ((proj[0] - pt[0]) * ux + (proj[1] - pt[1]) * uy) * sign
                if d <= beam_support_tol_mm and 10.0 <= ext <= best_ext:
                    best_ext = ext
                    best_target = w.element_id
            if best_target:
                shifted = (pt[0] + sign * ux * best_ext, pt[1] + sign * uy * best_ext)
                if end_idx == 0:
                    new_p1 = shifted
                else:
                    new_p2 = shifted
                changed = True
                repairs.append(
                    RepairRecord(
                        rule="beam_support_snap",
                        severity="warning",
                        element_ids=[b.element_id, best_target],
                        message=f"Extended floating beam {b.element_id} by {best_ext:.1f} mm to reach {best_target}.",
                        action="extended_to_support",
                        fixed=True,
                        delta={"extension_mm": round(best_ext, 2), "target": best_target},
                    )
                )
        if changed:
            _set_linear_endpoints(b, new_p1, new_p2)

    # 6) Door / Window host-wall snapping and bounds clamping
    walls_by_id = {w.element_id: w for w in walls}
    for op in model.elements:
        if op.ifc_type not in ("IfcDoor", "IfcWindow"):
            continue
        st_walls = walls_by_storey.get(op.storey, [])
        if not st_walls:
            continue
        host = walls_by_id.get(op.host_id) if op.host_id else None
        if host is None or host.storey != op.storey:
            best_w: Element3D | None = None
            best_d = opening_host_tol_mm
            for w in st_walls:
                d, _, _ = _point_to_seg((op.origin[0], op.origin[1]), *w.p1_p2())
                if d < best_d:
                    best_d = d
                    best_w = w
            if best_w is not None:
                host = best_w
                op.host_id = host.element_id
        if host is None:
            continue
        wp1, wp2 = host.p1_p2()
        d, t, _ = _point_to_seg((op.origin[0], op.origin[1]), wp1, wp2)
        ux, uy = math.cos(math.radians(host.yaw_deg)), math.sin(math.radians(host.yaw_deg))
        off = t * host.length
        half = op.length * 0.5
        margin = min(20.0, max(0.0, (host.length - op.length) * 0.5))
        clamped_off = max(half + margin, min(host.length - half - margin, off)) if host.length > op.length else host.length * 0.5
        new_x = wp1[0] + ux * clamped_off
        new_y = wp1[1] + uy * clamped_off
        shift = _dist((op.origin[0], op.origin[1]), (new_x, new_y))
        if shift > 5.0 or abs(op.yaw_deg - host.yaw_deg) > 1.0:
            op.origin = (new_x, new_y, op.origin[2])
            op.opening_offset = clamped_off
            op.yaw_deg = host.yaw_deg
            op.width = host.width
            repairs.append(
                RepairRecord(
                    rule="opening_host_repair",
                    severity="info",
                    element_ids=[op.element_id, host.element_id],
                    message=f"Snapped/clamped {op.ifc_type} {op.element_id} onto host {host.element_id} (shift={shift:.1f} mm).",
                    action="snapped_to_host",
                    fixed=True,
                    delta={"shift_mm": round(shift, 2), "host": host.element_id},
                )
            )
        else:
            op.opening_offset = clamped_off
            op.width = host.width

    # 7) Storey Z sanity check (ensure openings stay inside host wall height)
    for op in model.elements:
        if op.ifc_type not in ("IfcDoor", "IfcWindow") or not op.host_id:
            continue
        host = walls_by_id.get(op.host_id)
        if host is None:
            continue
        max_h = max(100.0, host.height - op.opening_sill_mm - 50.0)
        if op.height > max_h:
            old_h = op.height
            op.height = max_h
            repairs.append(
                RepairRecord(
                    rule="storey_z_sanity",
                    severity="warning",
                    element_ids=[op.element_id, host.element_id],
                    message=f"Clamped opening height from {old_h:.0f} to {max_h:.0f} mm to fit {host.element_id}.",
                    action="clamped_height",
                    fixed=True,
                )
            )

    model.repairs.extend(repairs)
    return repairs
