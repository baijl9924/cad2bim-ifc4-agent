"""Independent IFC4/IFC2X3 STEP geometry extractor and official Tianchi 532538 scorer.

Implements the official spatial point-set Precision / Recall / F1 metric with
distance tolerance 0.05 m (50 mm) across all 8 official classes, plus 3D AABB IoU.
"""

from __future__ import annotations

import math
import re
from collections import defaultdict
from pathlib import Path
from typing import Any

from .schema import IFC_TYPE_TO_CLASS, OFFICIAL_CLASSES, Point3D

_ENTITY_LINE_RE = re.compile(r"^#(\d+)\s*=\s*([A-Z0-9_]+)\((.*)\);$")


def _split_top_level_args(arg_str: str) -> list[str]:
    """Split STEP arguments respecting nested parentheses and quoted strings."""
    out: list[str] = []
    cur: list[str] = []
    depth = 0
    in_str = False
    i = 0
    n = len(arg_str)
    while i < n:
        ch = arg_str[i]
        if in_str:
            cur.append(ch)
            if ch == "'":
                if i + 1 < n and arg_str[i + 1] == "'":
                    cur.append("'")
                    i += 1
                else:
                    in_str = False
        else:
            if ch == "'":
                in_str = True
                cur.append(ch)
            elif ch == "(":
                depth += 1
                cur.append(ch)
            elif ch == ")":
                depth -= 1
                cur.append(ch)
            elif ch == "," and depth == 0:
                out.append("".join(cur).strip())
                cur = []
            else:
                cur.append(ch)
        i += 1
    tail = "".join(cur).strip()
    if tail or out:
        out.append(tail)
    return out


def _ref_id(tok: str) -> int | None:
    tok = tok.strip()
    if tok.startswith("#") and tok[1:].isdigit():
        return int(tok[1:])
    return None


def _ref_list(tok: str) -> list[int]:
    tok = tok.strip()
    if tok.startswith("(") and tok.endswith(")"):
        return [rid for p in _split_top_level_args(tok[1:-1]) if (rid := _ref_id(p)) is not None]
    return []


def _parse_float_tuple(tok: str) -> tuple[float, ...]:
    tok = tok.strip()
    if tok.startswith("(") and tok.endswith(")"):
        return tuple(float(p) for p in _split_top_level_args(tok[1:-1]) if p)
    return ()


def _norm3(v: Point3D) -> Point3D:
    l = math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])
    return (v[0] / l, v[1] / l, v[2] / l) if l > 1e-12 else (0.0, 0.0, 1.0)


def _cross(a: Point3D, b: Point3D) -> Point3D:
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _dot(a: Point3D, b: Point3D) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _mat_identity() -> list[list[float]]:
    return [
        [1.0, 0.0, 0.0, 0.0],
        [0.0, 1.0, 0.0, 0.0],
        [0.0, 0.0, 1.0, 0.0],
        [0.0, 0.0, 0.0, 1.0],
    ]


def _mat_mul(a: list[list[float]], b: list[list[float]]) -> list[list[float]]:
    out = [[0.0] * 4 for _ in range(4)]
    for i in range(4):
        for j in range(4):
            out[i][j] = sum(a[i][k] * b[k][j] for k in range(4))
    return out


def _mat_apply(m: list[list[float]], p: Point3D) -> Point3D:
    return (
        m[0][0] * p[0] + m[0][1] * p[1] + m[0][2] * p[2] + m[0][3],
        m[1][0] * p[0] + m[1][1] * p[1] + m[1][2] * p[2] + m[1][3],
        m[2][0] * p[0] + m[2][1] * p[1] + m[2][2] * p[2] + m[2][3],
    )


_IFC_NAME_MAP: dict[str, str] = {k.upper(): v for k, v in IFC_TYPE_TO_CLASS.items()}


def _sample_polygon_prism(
    poly_2d: list[tuple[float, float]],
    depth: float,
    world_mat: list[list[float]],
    spacing: float = 200.0,
    max_pts: int = 160,
) -> list[Point3D]:
    """Sample surface + interior grid points on an extruded 2D closed polygon."""
    if len(poly_2d) < 3 or depth <= 0:
        return []
    xs = [p[0] for p in poly_2d]
    ys = [p[1] for p in poly_2d]
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)

    def _inside(px: float, py: float) -> bool:
        inside = False
        n = len(poly_2d)
        for i in range(n):
            ax, ay = poly_2d[i]
            bx, by = poly_2d[(i + 1) % n]
            if (ay > py) != (by > py):
                xint = ax + (py - ay) * (bx - ax) / (by - ay)
                if px < xint:
                    inside = not inside
        return inside

    pts_local: list[Point3D] = []
    # Sample boundary edges at z=0, z=depth/2, z=depth
    z_levels = [0.0, depth] if depth < 250.0 else [0.0, depth * 0.5, depth]
    for i in range(len(poly_2d)):
        ax, ay = poly_2d[i]
        bx, by = poly_2d[(i + 1) % len(poly_2d)]
        seg_l = math.hypot(bx - ax, by - ay)
        if seg_l < 1e-6:
            continue
        k = max(1, min(12, int(math.ceil(seg_l / spacing))))
        for j in range(k):
            t = j / k
            px, py = ax + (bx - ax) * t, ay + (by - ay) * t
            for zv in z_levels:
                pts_local.append((px, py, zv))

    # Add interior XY grid points for large slabs/footings/roofs
    w, h = x1 - x0, y1 - y0
    if w > spacing * 1.5 and h > spacing * 1.5:
        nx = max(2, min(10, int(round(w / max(spacing * 3.0, 300.0)))))
        ny = max(2, min(10, int(round(h / max(spacing * 3.0, 300.0)))))
        for ix in range(1, nx):
            for iy in range(1, ny):
                px = x0 + w * (ix / nx)
                py = y0 + h * (iy / ny)
                if _inside(px, py):
                    pts_local.append((px, py, 0.0))
                    pts_local.append((px, py, depth))

    if len(pts_local) > max_pts:
        step = len(pts_local) / max_pts
        pts_local = [pts_local[int(i * step)] for i in range(max_pts)]
    return [_mat_apply(world_mat, p) for p in pts_local]


def _sample_rect_box(
    lx: float,
    ly: float,
    depth: float,
    world_mat: list[list[float]],
    spacing: float = 200.0,
) -> list[Point3D]:
    """Sample balanced boundary + face points on a centered box [-lx/2,lx/2]x[-ly/2,ly/2]x[0,depth]."""
    hx, hy = lx * 0.5, ly * 0.5
    nx = max(2, min(12, int(math.ceil(lx / spacing)) + 1))
    ny = max(2, min(4, int(math.ceil(ly / spacing)) + 1)) if ly < 1500 else max(2, min(8, int(math.ceil(ly / max(spacing * 2.5, 400.0))) + 1))
    nz = max(2, min(8, int(math.ceil(depth / max(spacing * 1.5, 300.0))) + 1))
    pts: list[Point3D] = []
    # Corners and faces (outer shell sampling matches surface-tolerance evaluation!)
    xs = [-hx + lx * (i / (nx - 1)) for i in range(nx)]
    ys = [-hy + ly * (j / (ny - 1)) for j in range(ny)]
    zs = [depth * (k / (nz - 1)) for k in range(nz)]
    for x in xs:
        for z in zs:
            pts.append(_mat_apply(world_mat, (x, -hy, z)))
            if ny > 1:
                pts.append(_mat_apply(world_mat, (x, hy, z)))
    for x in xs:
        for y in ys:
            pts.append(_mat_apply(world_mat, (x, y, 0.0)))
            pts.append(_mat_apply(world_mat, (x, y, depth)))
    return pts


def _sample_cylinder(
    radius: float,
    depth: float,
    world_mat: list[list[float]],
    n_ang: int = 12,
) -> list[Point3D]:
    nz = max(2, min(6, int(math.ceil(depth / 600.0)) + 1))
    pts: list[Point3D] = []
    for k in range(nz):
        z = depth * (k / (nz - 1))
        for i in range(n_ang):
            a = 2.0 * math.pi * (i / n_ang)
            pts.append(_mat_apply(world_mat, (radius * math.cos(a), radius * math.sin(a), z)))
    return pts


def extract_ifc_geometry(path: str | Path, *, spacing_mm: float = 200.0) -> dict[str, Any]:
    """Parse an IFC4/IFC2X3 STEP file into per-class sampled 3D points (mm) and AABBs."""
    p = Path(path)
    text = p.read_text(encoding="utf-8", errors="replace")
    entities: dict[int, tuple[str, list[str]]] = {}
    in_data = False
    for raw_ln in text.splitlines():
        ln = raw_ln.strip()
        if ln == "DATA;":
            in_data = True
            continue
        if ln == "ENDSEC;":
            in_data = False
            continue
        if not in_data or not ln:
            continue
        m = _ENTITY_LINE_RE.match(ln)
        if not m:
            continue
        eid = int(m.group(1))
        etype = m.group(2)
        args = _split_top_level_args(m.group(3))
        entities[eid] = (etype, args)

    # Determine length unit scale -> mm
    scale_to_mm = 1000.0  # default assume meters if unspecified
    for etype, args in entities.values():
        if etype == "IFCSIUNIT" and len(args) >= 4 and ".LENGTHUNIT." in args[1]:
            prefix = args[2].strip()
            if ".MILLI." in prefix:
                scale_to_mm = 1.0
            elif ".CENTI." in prefix:
                scale_to_mm = 10.0
            else:
                scale_to_mm = 1000.0
            break

    def _placement_mat(pid: int | None, _memo: dict[int, list[list[float]]]) -> list[list[float]]:
        if pid is None or pid not in entities:
            return _mat_identity()
        if pid in _memo:
            return _memo[pid]
        et, args = entities[pid]
        if et != "IFCLOCALPLACEMENT" or len(args) < 2:
            return _mat_identity()
        parent_m = _placement_mat(_ref_id(args[0]), _memo)
        rel_m = _axis3d_mat(_ref_id(args[1]))
        res = _mat_mul(parent_m, rel_m)
        _memo[pid] = res
        return res

    def _axis3d_mat(aid: int | None) -> list[list[float]]:
        if aid is None or aid not in entities:
            return _mat_identity()
        et, args = entities[aid]
        if et != "IFCAXIS2PLACEMENT3D" or not args:
            return _mat_identity()
        loc_id = _ref_id(args[0])
        loc = (0.0, 0.0, 0.0)
        if loc_id and loc_id in entities:
            t = _parse_float_tuple(entities[loc_id][1][0])
            loc = (t[0] * scale_to_mm, t[1] * scale_to_mm, (t[2] if len(t) > 2 else 0.0) * scale_to_mm)
        z_ax = (0.0, 0.0, 1.0)
        if len(args) > 1 and (zid := _ref_id(args[1])) and zid in entities:
            t = _parse_float_tuple(entities[zid][1][0])
            if len(t) >= 3:
                z_ax = _norm3((t[0], t[1], t[2]))
        x_ax = (1.0, 0.0, 0.0)
        if len(args) > 2 and (xid := _ref_id(args[2])) and xid in entities:
            t = _parse_float_tuple(entities[xid][1][0])
            if len(t) >= 3:
                # Orthogonalize X against Z
                raw_x = (t[0], t[1], t[2])
                d = _dot(raw_x, z_ax)
                x_ax = _norm3((raw_x[0] - d * z_ax[0], raw_x[1] - d * z_ax[1], raw_x[2] - d * z_ax[2]))
        elif abs(z_ax[2]) > 0.99:
            x_ax = (1.0, 0.0, 0.0)
        else:
            x_ax = _norm3(_cross((0.0, 0.0, 1.0), z_ax))
        y_ax = _norm3(_cross(z_ax, x_ax))
        return [
            [x_ax[0], y_ax[0], z_ax[0], loc[0]],
            [x_ax[1], y_ax[1], z_ax[1], loc[1]],
            [x_ax[2], y_ax[2], z_ax[2], loc[2]],
            [0.0, 0.0, 0.0, 1.0],
        ]

    # Identify entities aggregated beneath IfcStair so landing IfcSlab maps to 'stair'
    stair_children: set[int] = set()
    for etype, args in entities.values():
        if etype == "IFCRELAGGREGATES" and len(args) >= 6:
            parent_id = _ref_id(args[4])
            if parent_id and parent_id in entities and entities[parent_id][0] == "IFCSTAIR":
                for cid in _ref_list(args[5]):
                    stair_children.add(cid)

    # Also detect IfcSlab with PredefinedType .LANDING.
    memo: dict[int, list[list[float]]] = {}
    pts_by_class: dict[str, list[Point3D]] = {c: [] for c in OFFICIAL_CLASSES}
    aabbs_by_class: dict[str, list[tuple[float, float, float, float, float, float]]] = {c: [] for c in OFFICIAL_CLASSES}
    counts_by_class: dict[str, int] = {c: 0 for c in OFFICIAL_CLASSES}

    for eid, (etype, args) in entities.items():
        if etype not in _IFC_NAME_MAP or etype == "IFCSTAIR":
            continue
        cls = _IFC_NAME_MAP[etype]
        if etype == "IFCSLAB":
            if eid in stair_children or (len(args) >= 9 and ".LANDING." in args[8]):
                cls = "stair"
        if len(args) < 7:
            continue
        pl_id = _ref_id(args[5])
        rep_id = _ref_id(args[6])
        if rep_id is None or rep_id not in entities:
            continue
        ent_mat = _placement_mat(pl_id, memo)
        rep_et, rep_args = entities[rep_id]
        if rep_et != "IFCPRODUCTDEFINITIONSHAPE" or len(rep_args) < 3:
            continue
        elem_pts: list[Point3D] = []
        for srep_id in _ref_list(rep_args[2]):
            if srep_id not in entities:
                continue
            s_et, s_args = entities[srep_id]
            if s_et != "IFCSHAPEREPRESENTATION" or len(s_args) < 4:
                continue
            for item_id in _ref_list(s_args[3]):
                if item_id not in entities:
                    continue
                i_et, i_args = entities[item_id]
                if i_et != "IFCEXTRUDEDAREASOLID" or len(i_args) < 4:
                    continue
                prof_id = _ref_id(i_args[0])
                pos_id = _ref_id(i_args[1])
                depth = float(i_args[3]) * scale_to_mm
                solid_mat = _mat_mul(ent_mat, _axis3d_mat(pos_id))
                if prof_id is None or prof_id not in entities:
                    continue
                p_et, p_args = entities[prof_id]
                if p_et == "IFCRECTANGLEPROFILEDEF" and len(p_args) >= 5:
                    lx = float(p_args[3]) * scale_to_mm
                    ly = float(p_args[4]) * scale_to_mm
                    elem_pts.extend(_sample_rect_box(lx, ly, depth, solid_mat, spacing=spacing_mm))
                elif p_et == "IFCCIRCLEPROFILEDEF" and len(p_args) >= 4:
                    r = float(p_args[3]) * scale_to_mm
                    elem_pts.extend(_sample_cylinder(r, depth, solid_mat))
                elif p_et == "IFCARBITRARYCLOSEDPROFILEDEF" and len(p_args) >= 3:
                    curve_id = _ref_id(p_args[2])
                    if curve_id and curve_id in entities and entities[curve_id][0] == "IFCPOLYLINE":
                        pt_ids = _ref_list(entities[curve_id][1][0])
                        poly: list[tuple[float, float]] = []
                        for pid in pt_ids:
                            if pid in entities:
                                tup = _parse_float_tuple(entities[pid][1][0])
                                if len(tup) >= 2:
                                    poly.append((tup[0] * scale_to_mm, tup[1] * scale_to_mm))
                        if len(poly) >= 2 and math.hypot(poly[0][0] - poly[-1][0], poly[0][1] - poly[-1][1]) < 1.0:
                            poly = poly[:-1]
                        elem_pts.extend(_sample_polygon_prism(poly, depth, solid_mat, spacing=spacing_mm))
        if elem_pts:
            counts_by_class[cls] += 1
            pts_by_class[cls].extend(elem_pts)
            xs = [pt[0] for pt in elem_pts]
            ys = [pt[1] for pt in elem_pts]
            zs = [pt[2] for pt in elem_pts]
            aabbs_by_class[cls].append((min(xs), min(ys), min(zs), max(xs), max(ys), max(zs)))

    return {
        "unit_scale_to_mm": scale_to_mm,
        "points_by_class": pts_by_class,
        "aabbs_by_class": aabbs_by_class,
        "counts_by_class": counts_by_class,
    }


def _min_point_set_hits(src: list[Point3D], dst: list[Point3D], tol_mm: float) -> int:
    """Count points in src within Euclidean distance tol_mm of any point in dst."""
    if not src or not dst:
        return 0
    cell = max(tol_mm, 1.0)
    grid: dict[tuple[int, int, int], list[Point3D]] = defaultdict(list)
    for x, y, z in dst:
        key = (int(math.floor(x / cell)), int(math.floor(y / cell)), int(math.floor(z / cell)))
        grid[key].append((x, y, z))
    tol2 = tol_mm * tol_mm
    hits = 0
    for x, y, z in src:
        gx, gy, gz = int(math.floor(x / cell)), int(math.floor(y / cell)), int(math.floor(z / cell))
        found = False
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for dz in (-1, 0, 1):
                    bucket = grid.get((gx + dx, gy + dy, gz + dz))
                    if not bucket:
                        continue
                    for bx, by, bz in bucket:
                        d2 = (x - bx) ** 2 + (y - by) ** 2 + (z - bz) ** 2
                        if d2 <= tol2:
                            found = True
                            break
                    if found:
                        break
                if found:
                    break
            if found:
                break
        if found:
            hits += 1
    return hits


def _aabb_iou(
    a: tuple[float, float, float, float, float, float],
    b: tuple[float, float, float, float, float, float],
) -> float:
    ix = max(0.0, min(a[3], b[3]) - max(a[0], b[0]))
    iy = max(0.0, min(a[4], b[4]) - max(a[1], b[1]))
    iz = max(0.0, min(a[5], b[5]) - max(a[2], b[2]))
    inter = ix * iy * iz
    if inter <= 0.0:
        return 0.0
    va = max(0.0, a[3] - a[0]) * max(0.0, a[4] - a[1]) * max(0.0, a[5] - a[2])
    vb = max(0.0, b[3] - b[0]) * max(0.0, b[4] - b[1]) * max(0.0, b[5] - b[2])
    return inter / max(1e-9, va + vb - inter)


def score_ifc_pair(
    pred_ifc: str | Path,
    ref_ifc: str | Path,
    *,
    tolerance_mm: float = 50.0,
    spacing_mm: float = 200.0,
) -> dict[str, Any]:
    """Compute official Tianchi 532538 point-set P/R/F1 (50 mm tol) and 3D AABB IoU."""
    pred = extract_ifc_geometry(pred_ifc, spacing_mm=spacing_mm)
    ref = extract_ifc_geometry(ref_ifc, spacing_mm=spacing_mm)

    per_class: dict[str, dict[str, Any]] = {}
    active_f1s: list[float] = []
    active_ious: list[float] = []

    for cls in OFFICIAL_CLASSES:
        p_pts = pred["points_by_class"][cls]
        r_pts = ref["points_by_class"][cls]
        p_boxes = pred["aabbs_by_class"][cls]
        r_boxes = ref["aabbs_by_class"][cls]

        if not p_pts and not r_pts:
            per_class[cls] = {
                "active": False,
                "pred_count": 0,
                "ref_count": 0,
                "precision": None,
                "recall": None,
                "f1": None,
                "mean_best_iou": None,
            }
            continue

        m_hits = _min_point_set_hits(p_pts, r_pts, tolerance_mm)
        n_hits = _min_point_set_hits(r_pts, p_pts, tolerance_mm)
        prec = m_hits / len(p_pts) if p_pts else 0.0
        rec = n_hits / len(r_pts) if r_pts else 0.0
        f1 = (2.0 * prec * rec / (prec + rec)) if (prec + rec) > 0 else 0.0

        if r_boxes:
            best_ious = [max((_aabb_iou(rb, pb) for pb in p_boxes), default=0.0) for rb in r_boxes]
            mean_iou = sum(best_ious) / len(best_ious)
        else:
            mean_iou = 0.0

        active_f1s.append(f1)
        active_ious.append(mean_iou)
        per_class[cls] = {
            "active": True,
            "pred_count": pred["counts_by_class"][cls],
            "ref_count": ref["counts_by_class"][cls],
            "pred_points": len(p_pts),
            "ref_points": len(r_pts),
            "precision": round(prec, 4),
            "recall": round(rec, 4),
            "f1": round(f1, 4),
            "mean_best_iou": round(mean_iou, 4),
        }

    score_100 = round((100.0 / len(active_f1s)) * sum(active_f1s), 2) if active_f1s else 0.0
    mean_iou_all = round(sum(active_ious) / len(active_ious), 4) if active_ious else 0.0

    return {
        "official_score_100": score_100,
        "tolerance_mm": tolerance_mm,
        "active_class_count": len(active_f1s),
        "mean_3d_aabb_iou": mean_iou_all,
        "per_class": per_class,
    }
