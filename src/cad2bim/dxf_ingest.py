"""Multi-sheet DXF ingestion with semantic layer & Chinese text extraction.

Uses `ezdxf` as primary parser when available, and falls back to a built-in
pure-Python ASCII DXF parser covering LINE, LWPOLYLINE, POLYLINE/VERTEX, ARC,
CIRCLE, TEXT, MTEXT, and recursive BLOCK/INSERT expansion.
"""

from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Any

from .schema import Entity2D, Point2D

try:
    import ezdxf  # type: ignore

    HAS_EZDXF = True
except ImportError:  # pragma: no cover - tested via fallback path
    ezdxf = None
    HAS_EZDXF = False

# Layer keyword rules (checked in order; uppercase substring match).
_IGNORE_LAYER_KW = (
    "FURN", "EQPM", "MECH", "ELEC", "PLUMB", "HVAC", "PIPE", "WIRE",
    "DIM", "ANNO", "PUB_DIM", "TITLEBLOCK", "TB_", "BORDER", "FRAME", "STAMP",
    "HATCH_BG", "DECOR", "TREE", "LAND", "CAR", "FIXT",
    "家具", "洁具", "机电", "给排水", "暖通", "电气", "标注", "尺寸",
    "图框", "图签", "装饰", "绿化", "配景", "引线", "说明",
)

_LAYER_CATEGORY_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("AXIS", ("AXIS", "DOTE", "GRID", "AX-", "轴线", "轴网", "定位轴")),
    ("door", ("DOOR", "A-DOOR", "AE-DOOR", "DR-", "门窗_门", "建筑门", "门")),
    ("window_curtainwall", ("CURTAIN", "GLAZ", "MULLION", "CW-", "WIND", "WIN", "A-GLAZ", "AE-WIND", "幕墙", "玻璃", "窗")),
    ("stair", ("STAIR", "STEP", "STR-", "A-STAIR", "AE-STAIR", "楼梯", "梯段", "踏步")),
    ("railing", ("RAIL", "GUARD", "HANDRAIL", "BALUS", "A-RAIL", "栏杆", "栏板", "护栏", "扶手")),
    ("column", ("COLU", "COLUMN", "S-COL", "A-COL", "COL", "框架柱", "构造柱", "柱")),
    ("beam", ("BEAM", "S-BEAM", "BM-", "KL", "框架梁", "次梁", "连梁", "圈梁", "过梁", "梁")),
    ("slab_footing_roof", ("SLAB", "ROOF", "FOUND", "FOOT", "FNDN", "PAD", "RAFT", "FLOOR", "A-FLOR", "A-ROOF", "S-SLAB", "S-FNDN", "楼板", "基础", "承台", "屋面", "屋顶", "板")),
    ("wall", ("WALL", "A-WALL", "AE-WALL", "S-WALL", "SHRW", "PARA", "剪力墙", "女儿墙", "隔墙", "外墙", "内墙", "墙")),
    ("ELEVATION", ("ELEV", "LEVEL", "标高", "高程")),
    ("SECTION", ("SECT", "TAG", "LABEL", "标注文字", "构件标注")),
    ("TITLE", ("TITLE", "SHEET", "图名", "标题")),
)

_ELEV_TEXT_RE = re.compile(r"^[±+-]?\s*\d+(?:\.\d{2,3})$")
_SECTION_TEXT_RE = re.compile(
    r"(?:KZ|GZ|LZ|KL|WKL|L|LL|QL|GL|DL|JZL|DJ|CT|ZJ|M|FM|GM|C|LC|TC|MQ|CW)\s*\d+",
    re.IGNORECASE,
)
_TITLE_TEXT_RE = re.compile(
    r"(?:首层|一层|二层|三层|四层|五层|六层|标准层|地下室?|基础|承台|屋面|屋顶|1F|2F|3F|4F|F1|F2|F3|RF)"
    r".{0,12}(?:平面|布置|配筋|结构|建筑|梁|柱|板|基础|屋面|图)",
    re.IGNORECASE,
)


def decode_dxf_text(raw: str) -> str:
    """Decode AutoCAD DXF escape sequences (\\U+XXXX, \\M+5XXXX, %%d/%%c/%%p) and strip MTEXT codes."""
    if not raw:
        return ""
    s = raw

    # Unicode escapes \U+XXXX
    s = re.sub(r"\\U\+([0-9A-Fa-f]{4})", lambda m: chr(int(m.group(1), 16)), s)

    # Multi-byte CAD codepage escapes \M+5XXXX (GBK) or \M+1XXXX (Shift-JIS)
    def _decode_mbcs(m: re.Match[str]) -> str:
        cp_id, hex_bytes = m.group(1), m.group(2)
        try:
            raw_b = bytes.fromhex(hex_bytes)
            enc = {"5": "gb18030", "3": "big5", "2": "cp949", "1": "cp932"}.get(cp_id, "gb18030")
            return raw_b.decode(enc, errors="replace")
        except Exception:
            return m.group(0)

    s = re.sub(r"\\M\+([1-5])([0-9A-Fa-f]{4})", _decode_mbcs, s)

    # Special DXF control symbols
    s = s.replace("%%d", "°").replace("%%D", "°")
    s = s.replace("%%c", "Ø").replace("%%C", "Ø")
    s = s.replace("%%p", "±").replace("%%P", "±")
    s = re.sub(r"%%[uUoOkK]", "", s)

    # MTEXT formatting codes
    s = s.replace("\\P", " ").replace("\\p", " ")
    s = s.replace("\\~", " ")
    s = re.sub(r"\\[fFhHwWcCqQtTaA][^;]*;", "", s)
    s = re.sub(r"\\S([^;]*);", lambda m: m.group(1).replace("^", "/"), s)
    s = re.sub(r"\\[LlOoKk]", "", s)
    s = s.replace("{", "").replace("}", "")
    s = re.sub(r"\s+", " ", s).strip()
    return s


def classify_layer(layer: str) -> str:
    """Classify a DXF layer name into an official category or helper tag."""
    up = (layer or "").upper().strip()
    if not up or up == "0" or up == "DEFPOINTS":
        return "UNKNOWN"
    for kw in _IGNORE_LAYER_KW:
        if kw.upper() in up:
            return "IGNORE"
    for cat, keywords in _LAYER_CATEGORY_RULES:
        for kw in keywords:
            if kw.upper() in up:
                return cat
    return "UNKNOWN"


def classify_text(text: str, layer_cat: str) -> str:
    """Refine classification for TEXT/MTEXT entities based on content."""
    t = text.strip()
    if not t:
        return "IGNORE"
    if layer_cat == "AXIS":
        return "AXIS"
    if _TITLE_TEXT_RE.search(t):
        return "TITLE"
    if layer_cat == "ELEVATION" or ("±" in t and re.search(r"\d", t)) or _ELEV_TEXT_RE.match(t):
        return "ELEVATION"
    if "标高" in t or re.search(r"\bH\s*=\s*\d", t, re.IGNORECASE):
        return "ELEVATION"
    if "板厚" in t or re.search(r"\b(?:h|t)\s*=\s*\d{2,3}\b", t):
        return "SECTION"
    if _SECTION_TEXT_RE.search(t):
        return "SECTION"
    if layer_cat in ("door", "window_curtainwall", "beam", "column", "slab_footing_roof", "wall", "stair", "railing"):
        return layer_cat
    # Single grid bubble labels like "1", "2", "10", "A", "B", "AA"
    if re.fullmatch(r"(?:\d{1,2}|[A-Z]{1,2}|1/\d|[A-Z]/\d|\d/[A-Z])", t):
        return "AXIS"
    return layer_cat if layer_cat != "UNKNOWN" else "OTHER"


def _heuristic_category(ent: Entity2D) -> str:
    """Infer component class for untagged layer-0 geometric primitives."""
    if ent.kind == "ARC":
        # Classic single-leaf door swing arc (~90 deg, radius 600-1300 mm)
        sweep = (ent.end_angle - ent.start_angle) % 360.0
        if 65.0 <= sweep <= 125.0 and 550.0 <= ent.radius <= 1350.0:
            return "door"
    if ent.kind == "POLYLINE" and ent.closed and len(ent.points) in (4, 5):
        x0, y0, x1, y1 = ent.bbox()
        w, h = x1 - x0, y1 - y0
        if 200.0 <= w <= 1200.0 and 200.0 <= h <= 1200.0:
            ratio = max(w, h) / max(1e-6, min(w, h))
            if ratio <= 2.5:
                return "column"
        elif 900.0 <= w <= 2600.0 and 900.0 <= h <= 2600.0 and abs(w - h) < 200.0:
            return "slab_footing_roof"
    if ent.kind == "CIRCLE" and 120.0 <= ent.radius <= 600.0:
        return "column"
    return "OTHER"


def _apply_2d_transform(
    pt: Point2D,
    tx: float,
    ty: float,
    sx: float,
    sy: float,
    rot_deg: float,
) -> Point2D:
    rad = math.radians(rot_deg)
    c, s = math.cos(rad), math.sin(rad)
    x, y = pt[0] * sx, pt[1] * sy
    return (tx + x * c - y * s, ty + x * s + y * c)


def _compose_transform(
    outer: tuple[float, float, float, float, float],
    inner: tuple[float, float, float, float, float],
) -> tuple[float, float, float, float, float]:
    """Compose outer o inner for (tx, ty, sx, sy, rot_deg) ignoring shear."""
    otx, oty, osx, osy, orot = outer
    itx, ity, isx, isy, irot = inner
    ntx, nty = _apply_2d_transform((itx, ity), otx, oty, osx, osy, orot)
    return (ntx, nty, osx * isx, osy * isy, (orot + irot) % 360.0)


def _approx_bulge_arc(p1: Point2D, p2: Point2D, bulge: float, segments: int = 8) -> list[Point2D]:
    if abs(bulge) < 1e-6:
        return [p2]
    theta = 4.0 * math.atan(bulge)
    dx, dy = p2[0] - p1[0], p2[1] - p1[1]
    chord = math.hypot(dx, dy)
    if chord < 1e-9:
        return [p2]
    radius = chord / (2.0 * abs(math.sin(theta * 0.5)))
    midx, midy = (p1[0] + p2[0]) * 0.5, (p1[1] + p2[1]) * 0.5
    nx, ny = -dy / chord, dx / chord
    dist = radius * math.cos(theta * 0.5)
    sign = 1.0 if bulge > 0 else -1.0
    cx = midx + nx * dist * sign
    cy = midy + ny * dist * sign
    a1 = math.atan2(p1[1] - cy, p1[0] - cx)
    out: list[Point2D] = []
    for k in range(1, segments + 1):
        a = a1 + theta * (k / segments)
        out.append((cx + radius * math.cos(a), cy + radius * math.sin(a)))
    return out


def _ingest_with_ezdxf(path: Path) -> list[Entity2D]:
    doc = ezdxf.readfile(str(path))
    msp = doc.modelspace()
    out: list[Entity2D] = []
    src = path.name

    def _visit_entity(e: Any, inherited_layer: str | None = None, depth: int = 0) -> None:
        if depth > 8:
            return
        etype = e.dxftype()
        raw_layer = e.dxf.layer if e.dxf.hasattr("layer") else "0"
        layer = inherited_layer if (raw_layer == "0" and inherited_layer) else raw_layer
        if etype == "INSERT":
            try:
                for ve in e.virtual_entities():
                    _visit_entity(ve, inherited_layer=layer if layer != "0" else None, depth=depth + 1)
            except Exception:
                return
            return

        layer_cat = classify_layer(layer)
        if layer_cat == "IGNORE":
            return

        if etype == "LINE":
            p1 = (float(e.dxf.start.x), float(e.dxf.start.y))
            p2 = (float(e.dxf.end.x), float(e.dxf.end.y))
            if math.hypot(p2[0] - p1[0], p2[1] - p1[1]) < 1e-4:
                return
            ent = Entity2D(
                kind="LINE",
                layer=layer,
                category=layer_cat,
                points=[p1, p2],
                source_file=src,
            )
            if ent.category == "UNKNOWN":
                ent.category = _heuristic_category(ent)
            out.append(ent)

        elif etype == "LWPOLYLINE":
            raw_pts = list(e.get_points("xyb"))
            if len(raw_pts) < 2:
                return
            closed = bool(e.closed)
            pts: list[Point2D] = [(float(raw_pts[0][0]), float(raw_pts[0][1]))]
            n = len(raw_pts)
            for i in range(n - 1):
                p1 = (float(raw_pts[i][0]), float(raw_pts[i][1]))
                p2 = (float(raw_pts[i + 1][0]), float(raw_pts[i + 1][1]))
                bulge = float(raw_pts[i][2])
                pts.extend(_approx_bulge_arc(p1, p2, bulge))
            if closed and len(raw_pts) >= 2:
                bulge = float(raw_pts[-1][2])
                if abs(bulge) > 1e-6:
                    p1 = (float(raw_pts[-1][0]), float(raw_pts[-1][1]))
                    p2 = (float(raw_pts[0][0]), float(raw_pts[0][1]))
                    pts.extend(_approx_bulge_arc(p1, p2, bulge)[:-1])
            ent = Entity2D(
                kind="POLYLINE",
                layer=layer,
                category=layer_cat,
                points=pts,
                closed=closed,
                source_file=src,
            )
            if ent.category == "UNKNOWN":
                ent.category = _heuristic_category(ent)
            out.append(ent)

        elif etype == "POLYLINE":
            pts = [(float(v.dxf.location.x), float(v.dxf.location.y)) for v in e.vertices]
            if len(pts) < 2:
                return
            closed = bool(e.is_closed)
            ent = Entity2D(
                kind="POLYLINE",
                layer=layer,
                category=layer_cat,
                points=pts,
                closed=closed,
                source_file=src,
            )
            if ent.category == "UNKNOWN":
                ent.category = _heuristic_category(ent)
            out.append(ent)

        elif etype == "ARC":
            c = (float(e.dxf.center.x), float(e.dxf.center.y))
            r = float(e.dxf.radius)
            sa = float(e.dxf.start_angle)
            ea = float(e.dxf.end_angle)
            ent = Entity2D(
                kind="ARC",
                layer=layer,
                category=layer_cat,
                center=c,
                radius=r,
                start_angle=sa,
                end_angle=ea,
                source_file=src,
            )
            if ent.category == "UNKNOWN":
                ent.category = _heuristic_category(ent)
            out.append(ent)

        elif etype == "CIRCLE":
            c = (float(e.dxf.center.x), float(e.dxf.center.y))
            r = float(e.dxf.radius)
            ent = Entity2D(
                kind="CIRCLE",
                layer=layer,
                category=layer_cat,
                center=c,
                radius=r,
                closed=True,
                source_file=src,
            )
            if ent.category == "UNKNOWN":
                ent.category = _heuristic_category(ent)
            out.append(ent)

        elif etype == "TEXT":
            raw_txt = str(e.dxf.text or "")
            txt = decode_dxf_text(raw_txt)
            pos = e.dxf.insert
            if e.dxf.hasattr("align_point") and (e.dxf.halign or e.dxf.valign):
                pos = e.dxf.align_point
            cat = classify_text(txt, layer_cat)
            if cat == "IGNORE":
                return
            out.append(
                Entity2D(
                    kind="TEXT",
                    layer=layer,
                    category=cat,
                    center=(float(pos.x), float(pos.y)),
                    text=txt,
                    text_height=float(getattr(e.dxf, "height", 250.0) or 250.0),
                    rotation=float(getattr(e.dxf, "rotation", 0.0) or 0.0),
                    source_file=src,
                )
            )

        elif etype == "MTEXT":
            raw_txt = str(e.plain_text() if hasattr(e, "plain_text") else e.text)
            txt = decode_dxf_text(raw_txt)
            pos = e.dxf.insert
            cat = classify_text(txt, layer_cat)
            if cat == "IGNORE":
                return
            out.append(
                Entity2D(
                    kind="TEXT",
                    layer=layer,
                    category=cat,
                    center=(float(pos.x), float(pos.y)),
                    text=txt,
                    text_height=float(getattr(e.dxf, "char_height", 250.0) or 250.0),
                    rotation=float(getattr(e.dxf, "rotation", 0.0) or 0.0),
                    source_file=src,
                )
            )

    for entity in msp:
        _visit_entity(entity)
    return out


def _read_dxf_pairs(path: Path) -> list[tuple[int, str]]:
    raw_bytes = path.read_bytes()
    text: str
    for enc in ("utf-8-sig", "utf-8", "gb18030", "latin-1"):
        try:
            text = raw_bytes.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        text = raw_bytes.decode("latin-1", errors="replace")
    lines = text.splitlines()
    pairs: list[tuple[int, str]] = []
    i = 0
    n = len(lines)
    while i + 1 < n:
        code_s = lines[i].strip()
        val = lines[i + 1].strip()
        try:
            code = int(code_s)
        except ValueError:
            i += 1
            continue
        pairs.append((code, val))
        i += 2
    return pairs


def _parse_section_entities(pairs: list[tuple[int, str]]) -> list[dict[str, Any]]:
    raw_entities: list[dict[str, Any]] = []
    i = 0
    n = len(pairs)
    while i < n:
        code, val = pairs[i]
        if code == 0:
            etype = val.upper()
            if etype == "ENDSEC":
                break
            rec: dict[str, Any] = {"type": etype, "pairs": []}
            i += 1
            while i < n and pairs[i][0] != 0:
                rec["pairs"].append(pairs[i])
                i += 1
            raw_entities.append(rec)
        else:
            i += 1
    return raw_entities


def _first(pairs: list[tuple[int, str]], code: int, default: Any = None) -> Any:
    for c, v in pairs:
        if c == code:
            return v
    return default


def _ingest_ascii_fallback(path: Path) -> list[Entity2D]:
    """Zero-dependency pure-Python ASCII DXF parser with BLOCK/INSERT recursion."""
    pairs = _read_dxf_pairs(path)
    src = path.name
    blocks: dict[str, list[dict[str, Any]]] = {}
    msp_raw: list[dict[str, Any]] = []

    i = 0
    n = len(pairs)
    while i < n:
        if pairs[i] == (0, "SECTION") and i + 1 < n and pairs[i + 1][0] == 2:
            sec_name = pairs[i + 1][1].upper()
            sec_start = i + 2
            j = sec_start
            while j < n and pairs[j] != (0, "ENDSEC"):
                j += 1
            sec_pairs = pairs[sec_start:j]
            if sec_name == "ENTITIES":
                msp_raw = _parse_section_entities(sec_pairs)
            elif sec_name == "BLOCKS":
                k = 0
                raw_b = _parse_section_entities(sec_pairs)
                while k < len(raw_b):
                    if raw_b[k]["type"] == "BLOCK":
                        bname = str(_first(raw_b[k]["pairs"], 2, "")).strip()
                        body: list[dict[str, Any]] = []
                        k += 1
                        while k < len(raw_b) and raw_b[k]["type"] != "ENDBLK":
                            body.append(raw_b[k])
                            k += 1
                        if bname:
                            blocks[bname] = body
                    k += 1
            i = j + 1
        else:
            i += 1

    out: list[Entity2D] = []

    def _emit_list(
        raw_list: list[dict[str, Any]],
        xf: tuple[float, float, float, float, float],
        inherited_layer: str | None,
        depth: int,
    ) -> None:
        if depth > 8:
            return
        idx = 0
        tx, ty, sx, sy, rot = xf
        while idx < len(raw_list):
            rec = raw_list[idx]
            etype = rec["type"]
            ps = rec["pairs"]
            raw_layer = str(_first(ps, 8, "0"))
            layer = inherited_layer if (raw_layer == "0" and inherited_layer) else raw_layer
            layer_cat = classify_layer(layer)

            if etype == "INSERT":
                bname = str(_first(ps, 2, "")).strip()
                bx = float(_first(ps, 10, 0.0))
                by = float(_first(ps, 20, 0.0))
                bsx = float(_first(ps, 41, 1.0))
                bsy = float(_first(ps, 42, 1.0))
                brot = float(_first(ps, 50, 0.0))
                if bname in blocks:
                    child_xf = _compose_transform(xf, (bx, by, bsx, bsy, brot))
                    _emit_list(blocks[bname], child_xf, layer if layer != "0" else inherited_layer, depth + 1)
                idx += 1
                continue

            if etype == "POLYLINE":
                flags = int(_first(ps, 70, 0))
                closed = bool(flags & 1)
                pts: list[Point2D] = []
                idx += 1
                while idx < len(raw_list) and raw_list[idx]["type"] != "SEQEND":
                    if raw_list[idx]["type"] == "VERTEX":
                        vp = raw_list[idx]["pairs"]
                        vx = float(_first(vp, 10, 0.0))
                        vy = float(_first(vp, 20, 0.0))
                        pts.append(_apply_2d_transform((vx, vy), tx, ty, sx, sy, rot))
                    idx += 1
                if layer_cat != "IGNORE" and len(pts) >= 2:
                    ent = Entity2D("POLYLINE", layer, layer_cat, points=pts, closed=closed, source_file=src)
                    if ent.category == "UNKNOWN":
                        ent.category = _heuristic_category(ent)
                    out.append(ent)
                idx += 1
                continue

            if layer_cat == "IGNORE":
                idx += 1
                continue

            if etype == "LINE":
                x1, y1 = float(_first(ps, 10, 0.0)), float(_first(ps, 20, 0.0))
                x2, y2 = float(_first(ps, 11, 0.0)), float(_first(ps, 21, 0.0))
                p1 = _apply_2d_transform((x1, y1), tx, ty, sx, sy, rot)
                p2 = _apply_2d_transform((x2, y2), tx, ty, sx, sy, rot)
                if math.hypot(p2[0] - p1[0], p2[1] - p1[1]) >= 1e-4:
                    ent = Entity2D("LINE", layer, layer_cat, points=[p1, p2], source_file=src)
                    if ent.category == "UNKNOWN":
                        ent.category = _heuristic_category(ent)
                    out.append(ent)

            elif etype == "LWPOLYLINE":
                flags = int(_first(ps, 70, 0))
                closed = bool(flags & 1)
                verts: list[tuple[float, float, float]] = []
                cur_x: float | None = None
                cur_y: float | None = None
                cur_b = 0.0
                for c, v in ps:
                    if c == 10:
                        if cur_x is not None and cur_y is not None:
                            verts.append((cur_x, cur_y, cur_b))
                        cur_x, cur_y, cur_b = float(v), 0.0, 0.0
                    elif c == 20:
                        cur_y = float(v)
                    elif c == 42:
                        cur_b = float(v)
                if cur_x is not None and cur_y is not None:
                    verts.append((cur_x, cur_y, cur_b))
                if len(verts) >= 2:
                    tverts = [(*_apply_2d_transform((vx, vy), tx, ty, sx, sy, rot), vb) for vx, vy, vb in verts]
                    pts = [(tverts[0][0], tverts[0][1])]
                    for k in range(len(tverts) - 1):
                        pts.extend(_approx_bulge_arc((tverts[k][0], tverts[k][1]), (tverts[k + 1][0], tverts[k + 1][1]), tverts[k][2]))
                    if closed and abs(tverts[-1][2]) > 1e-6:
                        pts.extend(_approx_bulge_arc((tverts[-1][0], tverts[-1][1]), (tverts[0][0], tverts[0][1]), tverts[-1][2])[:-1])
                    ent = Entity2D("POLYLINE", layer, layer_cat, points=pts, closed=closed, source_file=src)
                    if ent.category == "UNKNOWN":
                        ent.category = _heuristic_category(ent)
                    out.append(ent)

            elif etype == "ARC":
                cx, cy = float(_first(ps, 10, 0.0)), float(_first(ps, 20, 0.0))
                r = float(_first(ps, 40, 0.0)) * (abs(sx) + abs(sy)) * 0.5
                sa = (float(_first(ps, 50, 0.0)) + rot) % 360.0
                ea = (float(_first(ps, 51, 90.0)) + rot) % 360.0
                center = _apply_2d_transform((cx, cy), tx, ty, sx, sy, rot)
                ent = Entity2D("ARC", layer, layer_cat, center=center, radius=r, start_angle=sa, end_angle=ea, source_file=src)
                if ent.category == "UNKNOWN":
                    ent.category = _heuristic_category(ent)
                out.append(ent)

            elif etype == "CIRCLE":
                cx, cy = float(_first(ps, 10, 0.0)), float(_first(ps, 20, 0.0))
                r = float(_first(ps, 40, 0.0)) * (abs(sx) + abs(sy)) * 0.5
                center = _apply_2d_transform((cx, cy), tx, ty, sx, sy, rot)
                ent = Entity2D("CIRCLE", layer, layer_cat, center=center, radius=r, closed=True, source_file=src)
                if ent.category == "UNKNOWN":
                    ent.category = _heuristic_category(ent)
                out.append(ent)

            elif etype in ("TEXT", "MTEXT"):
                parts = [v for c, v in ps if c in (3, 1)]
                raw_txt = "".join(parts)
                txt = decode_dxf_text(raw_txt)
                cx, cy = float(_first(ps, 10, 0.0)), float(_first(ps, 20, 0.0))
                center = _apply_2d_transform((cx, cy), tx, ty, sx, sy, rot)
                h = float(_first(ps, 40, 250.0)) * abs(sy)
                erot = (float(_first(ps, 50, 0.0)) + rot) % 360.0
                cat = classify_text(txt, layer_cat)
                if cat != "IGNORE":
                    out.append(
                        Entity2D(
                            kind="TEXT",
                            layer=layer,
                            category=cat,
                            center=center,
                            text=txt,
                            text_height=h,
                            rotation=erot,
                            source_file=src,
                        )
                    )
            idx += 1

    _emit_list(msp_raw, (0.0, 0.0, 1.0, 1.0, 0.0), None, 0)
    return out


def ingest_dxf(path: str | Path, *, force_fallback: bool = False) -> list[Entity2D]:
    """Read a DXF file into normalized Entity2D primitives."""
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"DXF file not found: {p}")
    if HAS_EZDXF and not force_fallback:
        try:
            return _ingest_with_ezdxf(p)
        except Exception:
            return _ingest_ascii_fallback(p)
    return _ingest_ascii_fallback(p)
