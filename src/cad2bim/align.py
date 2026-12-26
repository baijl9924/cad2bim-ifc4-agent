"""Cross-sheet axis-grid extraction, rigid 2D registration, and storey elevation inference."""

from __future__ import annotations

import math
import re
from collections import defaultdict

from .schema import AxisLine, CaseInstruction, Entity2D, Point2D, SheetCluster, StorySpec

_AXIS_LABEL_RE = re.compile(r"^(?:\d{1,2}|[A-Z]{1,2}|[0-9]+/[A-Z]+|[A-Z]+/[0-9]+|\d+/\d+)$")
_ELEV_NUM_RE = re.compile(r"([±+-]?\d+(?:\.\d+)?)")


def _cluster_entities_by_view(entities: list[Entity2D], gap_mm: float = 4000.0) -> list[list[Entity2D]]:
    """Split a multi-sheet DXF model space into disconnected floorplan/framing clusters."""
    if not entities:
        return []
    # Only consider reasonable finite primitives for clustering
    valid: list[tuple[Entity2D, tuple[float, float, float, float]]] = []
    for e in entities:
        bx0, by0, bx1, by1 = e.bbox()
        if max(bx1 - bx0, by1 - by0) > 500_000.0:
            continue
        valid.append((e, (bx0 - gap_mm, by0 - gap_mm, bx1 + gap_mm, by1 + gap_mm)))

    n = len(valid)
    if n == 0:
        return []

    parent = list(range(n))

    def find(a: int) -> int:
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    # Sweep-line along X for fast overlap detection
    order = sorted(range(n), key=lambda idx: valid[idx][1][0])
    active: list[int] = []
    for idx in order:
        ax0, ay0, ax1, ay1 = valid[idx][1]
        next_active: list[int] = []
        for j in active:
            bx0, by0, bx1, by1 = valid[j][1]
            if bx1 < ax0:
                continue
            next_active.append(j)
            if not (ay1 < by0 or by1 < ay0):
                union(idx, j)
        next_active.append(idx)
        active = next_active

    groups: dict[int, list[Entity2D]] = defaultdict(list)
    for idx, (e, _) in enumerate(valid):
        groups[find(idx)].append(e)

    # Filter out tiny stray annotations (< 2 geometry primitives and no title)
    clusters = [g for g in groups.values() if len(g) >= 2]
    if not clusters:
        return [entities]

    # Sort clusters left-to-right, bottom-to-top for deterministic naming
    def _sort_key(g: list[Entity2D]) -> tuple[float, float]:
        xs = [e.bbox()[0] for e in g]
        ys = [e.bbox()[1] for e in g]
        return (round(min(ys) / 10000.0), min(xs))

    clusters.sort(key=_sort_key)
    return clusters


def _infer_storey_from_title(title: str, discipline: str, fallback_idx: int) -> str:
    t = title.strip()
    tu = t.upper()
    if any(k in t for k in ("基础", "承台", "地梁", "桩")) or "FOUND" in tu or "F0" in tu:
        return "F0"
    if any(k in t for k in ("屋面", "屋顶", "女儿墙", "顶层")) or "ROOF" in tu or "RF" in tu:
        return "ROOF"
    zh_map = {
        "首": 1, "一": 1, "二": 2, "三": 3, "四": 4, "五": 5,
        "六": 6, "七": 7, "八": 8, "九": 9, "十": 10,
    }
    m_zh = re.search(r"([首一二三四五六七八九十\d]+)层", t)
    if m_zh:
        tok = m_zh.group(1)
        idx = int(tok) if tok.isdigit() else zh_map.get(tok, 1)
        return f"F{idx}"
    m_en = re.search(r"\b(?:F(\d+)|(\d+)F)\b", tu)
    if m_en:
        idx = int(m_en.group(1) or m_en.group(2))
        return f"F{idx}"
    if discipline == "structure" and any(k in t for k in ("梁", "板")):
        return f"F{max(1, fallback_idx)}"
    return f"F{fallback_idx + 1}"


def extract_axes(entities: list[Entity2D]) -> list[AxisLine]:
    """Extract orthogonal (or dominant-angle) named axis grid lines from a sheet cluster."""
    axis_lines = [e for e in entities if e.kind == "LINE" and e.category == "AXIS" and len(e.points) >= 2]
    axis_texts = [
        e for e in entities
        if e.kind == "TEXT" and e.center is not None and _AXIS_LABEL_RE.match(e.text.strip().upper())
    ]
    if not axis_lines:
        return []

    # Group axis segments by orientation (vertical ~90 deg vs horizontal ~0 deg)
    raw_axes: list[tuple[Point2D, Point2D, str, float, float]] = []
    for e in axis_lines:
        p1, p2 = e.points[0], e.points[1]
        dx, dy = p2[0] - p1[0], p2[1] - p1[1]
        length = math.hypot(dx, dy)
        if length < 1000.0:
            continue
        ang = math.degrees(math.atan2(dy, dx)) % 180.0
        if 45.0 <= ang <= 135.0:
            orient = "X"
            coord = (p1[0] + p2[0]) * 0.5
        else:
            orient = "Y"
            coord = (p1[1] + p2[1]) * 0.5
        raw_axes.append((p1, p2, orient, coord, ang))

    # Deduplicate collinear axis lines within 50 mm
    merged: list[tuple[Point2D, Point2D, str, float, float]] = []
    for item in sorted(raw_axes, key=lambda r: (r[2], r[3])):
        p1, p2, orient, coord, ang = item
        if merged and merged[-1][2] == orient and abs(merged[-1][3] - coord) < 50.0:
            mp1, mp2, mor, mco, mang = merged[-1]
            if orient == "X":
                ys = sorted([mp1[1], mp2[1], p1[1], p2[1]])
                merged[-1] = ((mco, ys[0]), (mco, ys[-1]), mor, (mco + coord) * 0.5, mang)
            else:
                xs = sorted([mp1[0], mp2[0], p1[0], p2[0]])
                merged[-1] = ((xs[0], mco), (xs[-1], mco), mor, (mco + coord) * 0.5, mang)
        else:
            merged.append(item)

    axes: list[AxisLine] = []
    used_text_idx: set[int] = set()
    for p1, p2, orient, coord, ang in merged:
        best_lbl = ""
        best_d = 2500.0
        best_idx = -1
        for ti, te in enumerate(axis_texts):
            if ti in used_text_idx or te.center is None:
                continue
            tx, ty = te.center
            d = min(math.hypot(tx - p1[0], ty - p1[1]), math.hypot(tx - p2[0], ty - p2[1]))
            # Prefer texts aligned with axis line coordinate
            perp = abs(tx - coord) if orient == "X" else abs(ty - coord)
            if perp < 900.0 and d < best_d:
                best_d = d
                best_lbl = te.text.strip().upper()
                best_idx = ti
        if best_idx >= 0:
            used_text_idx.add(best_idx)
        axes.append(AxisLine(label=best_lbl, orientation=orient, p1=p1, p2=p2, coord=coord, angle_deg=ang))

    # Synthesize fallback sequential labels only when unlabeled
    x_idx = 1
    for ax in sorted([a for a in axes if a.orientation == "X"], key=lambda a: a.coord):
        if not ax.label:
            ax.label = str(x_idx)
        x_idx += 1
    y_idx = 0
    for ax in sorted([a for a in axes if a.orientation == "Y"], key=lambda a: a.coord):
        if not ax.label:
            ax.label = chr(ord("A") + min(y_idx, 25))
        y_idx += 1

    return axes


def _extract_sheet_elevation(entities: list[Entity2D], storey_name: str) -> float | None:
    """Extract predominant elevation marker inside a sheet cluster."""
    candidates: list[float] = []
    for e in entities:
        if e.category != "ELEVATION" or not e.text:
            continue
        txt = e.text.strip()
        if "层高" in txt or "H=" in txt.upper():
            continue
        m = _ELEV_NUM_RE.search(txt.replace("±", ""))
        if not m:
            continue
        try:
            v = float(m.group(1))
        except ValueError:
            continue
        if abs(v) < 120.0:
            v *= 1000.0
        if -30000.0 <= v <= 200000.0:
            candidates.append(v)
    if not candidates:
        return None
    # Prefer exact 0.0 for F1, negative for F0, positive otherwise
    if storey_name == "F0":
        negs = [v for v in candidates if v <= 0.0]
        return min(negs) if negs else min(candidates)
    if storey_name == "F1":
        zeros = [v for v in candidates if abs(v) < 50.0]
        return 0.0 if zeros else candidates[0]
    pos = [v for v in candidates if v > 0.0]
    if pos:
        return max(set(pos), key=pos.count)
    return candidates[0]


def _translate_entity(e: Entity2D, dx: float, dy: float, rot_deg: float = 0.0, pivot: Point2D = (0.0, 0.0)) -> None:
    rad = math.radians(rot_deg)
    c, s = math.cos(rad), math.sin(rad)
    px, py = pivot

    def _xf(pt: Point2D) -> Point2D:
        x, y = pt[0] - px, pt[1] - py
        if abs(rot_deg) > 1e-6:
            x, y = x * c - y * s, x * s + y * c
        return (x + px + dx, y + py + dy)

    if e.points:
        e.points = [_xf(p) for p in e.points]
    if e.center is not None:
        e.center = _xf(e.center)
    if abs(rot_deg) > 1e-6:
        e.rotation = (e.rotation + rot_deg) % 360.0
        if e.kind == "ARC":
            e.start_angle = (e.start_angle + rot_deg) % 360.0
            e.end_angle = (e.end_angle + rot_deg) % 360.0


def _translate_axis(ax: AxisLine, dx: float, dy: float, rot_deg: float = 0.0, pivot: Point2D = (0.0, 0.0)) -> None:
    rad = math.radians(rot_deg)
    c, s = math.cos(rad), math.sin(rad)
    px, py = pivot

    def _xf(pt: Point2D) -> Point2D:
        x, y = pt[0] - px, pt[1] - py
        if abs(rot_deg) > 1e-6:
            x, y = x * c - y * s, x * s + y * c
        return (x + px + dx, y + py + dy)

    ax.p1 = _xf(ax.p1)
    ax.p2 = _xf(ax.p2)
    if ax.orientation == "X":
        ax.coord = (ax.p1[0] + ax.p2[0]) * 0.5
    else:
        ax.coord = (ax.p1[1] + ax.p2[1]) * 0.5
    if abs(rot_deg) > 1e-6:
        ax.angle_deg = (ax.angle_deg + rot_deg) % 180.0


def _compute_origin_shift(
    axes: list[AxisLine],
    origin_x_label: str,
    origin_y_label: str,
    ref_axes: dict[str, AxisLine] | None = None,
) -> tuple[float, float, float, float]:
    """Return (dx, dy, rot_deg, residual_err_mm) mapping sheet axes to global frame."""
    rot_deg = 0.0
    xs_by_lbl = {a.label: a for a in axes if a.orientation == "X"}
    ys_by_lbl = {a.label: a for a in axes if a.orientation == "Y"}

    # Check if dominant angle differs from exact 0/90 alignment
    if ref_axes:
        # Compare angle of matching X axis if present
        for lbl, ax in xs_by_lbl.items():
            if lbl in ref_axes and ref_axes[lbl].orientation == "X":
                diff = ref_axes[lbl].angle_deg - ax.angle_deg
                while diff > 90.0:
                    diff -= 180.0
                while diff < -90.0:
                    diff += 180.0
                if 1.0 < abs(diff) <= 85.0:
                    rot_deg = diff
                break

    # Apply candidate rotation about centroid before solving translation
    matched_dx: list[float] = []
    matched_dy: list[float] = []
    if ref_axes:
        for lbl, ax in xs_by_lbl.items():
            if lbl in ref_axes and ref_axes[lbl].orientation == "X":
                matched_dx.append(ref_axes[lbl].coord - ax.coord)
        for lbl, ax in ys_by_lbl.items():
            if lbl in ref_axes and ref_axes[lbl].orientation == "Y":
                matched_dy.append(ref_axes[lbl].coord - ax.coord)

    if matched_dx and matched_dy:
        dx = sum(matched_dx) / len(matched_dx)
        dy = sum(matched_dy) / len(matched_dy)
        errs = [abs((ref_axes[lbl].coord - (xs_by_lbl[lbl].coord + dx))) for lbl in xs_by_lbl if lbl in ref_axes]  # type: ignore[index]
        errs += [abs((ref_axes[lbl].coord - (ys_by_lbl[lbl].coord + dy))) for lbl in ys_by_lbl if lbl in ref_axes]  # type: ignore[index]
        err = max(errs) if errs else 0.0
        return (dx, dy, rot_deg, err)

    # Fallback: anchor directly to instruction origin axis intersection (e.g. 1 & A)
    ox_ax = xs_by_lbl.get(origin_x_label) or (sorted(xs_by_lbl.values(), key=lambda a: a.coord)[0] if xs_by_lbl else None)
    oy_ax = ys_by_lbl.get(origin_y_label) or (sorted(ys_by_lbl.values(), key=lambda a: a.coord)[0] if ys_by_lbl else None)
    dx = -ox_ax.coord if ox_ax is not None else 0.0
    dy = -oy_ax.coord if oy_ax is not None else 0.0
    return (dx, dy, rot_deg, 0.0)


def build_aligned_sheets(
    arch_entities: list[Entity2D],
    struct_entities: list[Entity2D],
    instruction: CaseInstruction,
    *,
    arch_name: str = "architecture.dxf",
    struct_name: str = "structure.dxf",
) -> tuple[list[SheetCluster], list[AxisLine], list[StorySpec]]:
    """Cluster multi-sheet DXFs, align all sheets to benchmark (0, 0), and infer storeys."""
    sheets: list[SheetCluster] = []

    for discipline, src_name, ents in (
        ("architecture", arch_name, arch_entities),
        ("structure", struct_name, struct_entities),
    ):
        clusters = _cluster_entities_by_view(ents)
        for idx, group in enumerate(clusters):
            titles = [e.text for e in group if e.category == "TITLE" and e.text]
            title = titles[0] if titles else f"{discipline}_sheet_{idx + 1}"
            storey = _infer_storey_from_title(title, discipline, idx)
            axes = extract_axes(group)
            elev = _extract_sheet_elevation(group, storey)
            xs = [e.bbox()[0] for e in group] + [e.bbox()[2] for e in group]
            ys = [e.bbox()[1] for e in group] + [e.bbox()[3] for e in group]
            bbox = (min(xs), min(ys), max(xs), max(ys)) if xs else (0.0, 0.0, 0.0, 0.0)
            sheet_id = f"{discipline[0].upper()}_{storey}_{idx}"
            for e in group:
                e.sheet_id = sheet_id
            sheets.append(
                SheetCluster(
                    sheet_id=sheet_id,
                    source_file=src_name,
                    discipline=discipline,
                    storey_name=storey,
                    title=title,
                    entities=group,
                    axes=axes,
                    elevation_mm=elev,
                    view_bbox=bbox,
                )
            )

    if not sheets:
        return [], [], [StorySpec(name="F1", index=0, elevation_mm=0.0, height_mm=instruction.default_wall_height_mm)]

    # Pick anchor sheet: prefer architectural F1, else first sheet with most axes
    anchor = next(
        (s for s in sheets if s.discipline == "architecture" and s.storey_name == "F1" and s.axes),
        max(sheets, key=lambda s: len(s.axes)),
    )

    # Align anchor to instruction origin (origin_axis_x, origin_axis_y) -> (0, 0)
    adx, ady, arot, aerr = _compute_origin_shift(
        anchor.axes, instruction.origin_axis_x, instruction.origin_axis_y, ref_axes=None
    )
    anchor.offset_xy = (adx, ady)
    anchor.rotation_deg = arot
    anchor.alignment_error_mm = aerr
    for e in anchor.entities:
        _translate_entity(e, adx, ady)
    for ax in anchor.axes:
        _translate_axis(ax, adx, ady)

    ref_axes_map: dict[str, AxisLine] = {a.label: a for a in anchor.axes if a.label}

    # Align all other sheets onto anchor's global axis grid
    for s in sheets:
        if s is anchor:
            continue
        if s.axes:
            # Handle optional rotation about cluster center before solving translation
            pivot = (
                (s.view_bbox[0] + s.view_bbox[2]) * 0.5,
                (s.view_bbox[1] + s.view_bbox[3]) * 0.5,
            )
            dx, dy, rot_deg, err = _compute_origin_shift(
                s.axes, instruction.origin_axis_x, instruction.origin_axis_y, ref_axes=ref_axes_map
            )
            if abs(rot_deg) > 1.0:
                for e in s.entities:
                    _translate_entity(e, 0.0, 0.0, rot_deg=rot_deg, pivot=pivot)
                for ax in s.axes:
                    _translate_axis(ax, 0.0, 0.0, rot_deg=rot_deg, pivot=pivot)
                dx, dy, _, err = _compute_origin_shift(
                    s.axes, instruction.origin_axis_x, instruction.origin_axis_y, ref_axes=ref_axes_map
                )
            s.offset_xy = (dx, dy)
            s.rotation_deg = rot_deg
            s.alignment_error_mm = err
            for e in s.entities:
                _translate_entity(e, dx, dy)
            for ax in s.axes:
                _translate_axis(ax, dx, dy)
        else:
            # Fallback bbox-min alignment if sheet lacks named axes
            dx = anchor.view_bbox[0] + anchor.offset_xy[0] - s.view_bbox[0]
            dy = anchor.view_bbox[1] + anchor.offset_xy[1] - s.view_bbox[1]
            s.offset_xy = (dx, dy)
            s.alignment_error_mm = -1.0
            for e in s.entities:
                _translate_entity(e, dx, dy)

    # Infer storey elevations from instruction + extracted elevation markers
    raw_names = {s.storey_name for s in sheets}
    floor_nums = sorted(int(n[1:]) for n in raw_names if re.fullmatch(r"F\d+", n) and n != "F0")
    if not floor_nums:
        floor_nums = [1]

    elev_map: dict[str, float] = {}
    for s in sheets:
        if s.elevation_mm is not None and s.storey_name not in elev_map:
            elev_map[s.storey_name] = s.elevation_mm
    for k, v in instruction.storey_elevations_mm.items():
        elev_map[k] = v

    stories: list[StorySpec] = []
    default_h = instruction.default_wall_height_mm
    if "F0" in raw_names:
        f0_elev = elev_map.get("F0", -1200.0)
        stories.append(StorySpec(name="F0", index=-1, elevation_mm=f0_elev, height_mm=abs(f0_elev)))

    cur_elev = instruction.datum_elevation_mm
    for idx_pos, fnum in enumerate(floor_nums):
        fname = f"F{fnum}"
        e_mm = elev_map.get(fname, cur_elev)
        # Estimate story height from next floor or ROOF
        next_elev: float | None = None
        if idx_pos + 1 < len(floor_nums):
            next_name = f"F{floor_nums[idx_pos + 1]}"
            if next_name in elev_map and elev_map[next_name] > e_mm + 1500.0:
                next_elev = elev_map[next_name]
        elif "ROOF" in elev_map and elev_map["ROOF"] > e_mm + 1500.0:
            next_elev = elev_map["ROOF"]
        h_mm = instruction.storey_heights_mm.get(fname, (next_elev - e_mm) if next_elev is not None else default_h)
        stories.append(StorySpec(name=fname, index=idx_pos, elevation_mm=e_mm, height_mm=h_mm))
        cur_elev = e_mm + h_mm

    if "ROOF" in raw_names:
        r_elev = elev_map.get("ROOF", cur_elev)
        stories.append(StorySpec(name="ROOF", index=len(floor_nums), elevation_mm=r_elev, height_mm=1000.0))

    # Merge global canonical axis list (deduplicated from anchor + any new labels)
    global_axes: list[AxisLine] = list(anchor.axes)
    seen = {(a.orientation, a.label) for a in global_axes}
    for s in sheets:
        for a in s.axes:
            if (a.orientation, a.label) not in seen and a.label:
                seen.add((a.orientation, a.label))
                global_axes.append(a)

    return sheets, global_axes, stories
