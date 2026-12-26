"""Parser for Tianchi 532538 instruction.md and optional JSON/YAML task specs."""

from __future__ import annotations

import json
import re
from pathlib import Path

from .schema import CaseInstruction

_ORIGIN_PAIR_ZH = re.compile(
    r"([0-9]+|[A-Za-z]+)\s*轴\s*[与和及×xX,，]\s*([A-Za-z]+|[0-9]+)\s*轴\s*交点"
)
_ORIGIN_PAIR_EN = re.compile(
    r"intersection\s+of\s+(?:grid|axis)\s*([0-9A-Za-z]+)\s+and\s+(?:grid|axis)\s*([0-9A-Za-z]+)",
    re.IGNORECASE,
)
_ELEV_MM_OR_M = re.compile(
    r"(?:首层|一层|1F|F1|基础|二层|2F|F2|三层|3F|F3|四层|4F|F4|五层|5F|F5|屋面|屋顶|RF|ROOF)"
    r"[^\n\d±+-]{0,12}([±+-]?\d+(?:\.\d+)?)\s*(mm|m|毫米|米)?",
    re.IGNORECASE,
)
_HEIGHT_RE = re.compile(
    r"(?:层高|storey\s*height|story\s*height)[^\d]{0,8}(\d+(?:\.\d+)?)\s*(mm|m|毫米|米)?",
    re.IGNORECASE,
)
_SLAB_THK_RE = re.compile(
    r"(?:板厚|楼板厚度|slab\s*thickness)[^\d]{0,8}(\d+(?:\.\d+)?)\s*(mm|m|毫米|米)?",
    re.IGNORECASE,
)
_TOL_RE = re.compile(
    r"(?:容差|tolerance)[^\d]{0,10}(\d+(?:\.\d+)?)\s*(mm|m|毫米|米)?",
    re.IGNORECASE,
)


def _to_mm(value_str: str, unit: str | None, default_m_below: float = 50.0) -> float:
    v = float(value_str.replace("±", ""))
    u = (unit or "").lower()
    if u in ("m", "米"):
        return v * 1000.0
    if u in ("mm", "毫米"):
        return v
    if abs(v) < default_m_below:
        return v * 1000.0
    return v


def _normalize_storey_token(text: str) -> str | None:
    t = text.upper()
    if "基础" in text or "承台" in text or "FOUND" in t or t.startswith("F0"):
        return "F0"
    if "屋面" in text or "屋顶" in text or "ROOF" in t or "RF" in t:
        return "ROOF"
    m_zh = re.search(r"([一二三四五六七八九十首\d]+)层", text)
    if m_zh:
        zh_map = {
            "首": 1,
            "一": 1,
            "二": 2,
            "三": 3,
            "四": 4,
            "五": 5,
            "六": 6,
            "七": 7,
            "八": 8,
            "九": 9,
            "十": 10,
        }
        tok = m_zh.group(1)
        idx = int(tok) if tok.isdigit() else zh_map.get(tok, 1)
        return f"F{idx}"
    m_en = re.search(r"\b(?:F(\d+)|(\d+)F)\b", t)
    if m_en:
        idx = int(m_en.group(1) or m_en.group(2))
        return f"F{idx}"
    return None


def parse_instruction(path: str | Path | None) -> CaseInstruction:
    """Parse an instruction markdown/JSON file into CaseInstruction."""
    spec = CaseInstruction()
    if path is None:
        return spec
    p = Path(path)
    if not p.exists():
        return spec

    text = p.read_text(encoding="utf-8", errors="replace")
    spec.raw_text = text

    if p.suffix.lower() == ".json":
        try:
            data = json.loads(text)
            if isinstance(data, dict):
                spec.origin_axis_x = str(data.get("origin_axis_x", spec.origin_axis_x))
                spec.origin_axis_y = str(data.get("origin_axis_y", spec.origin_axis_y))
                spec.datum_elevation_mm = float(data.get("datum_elevation_mm", 0.0))
                spec.slab_thickness_mm = float(data.get("slab_thickness_mm", 120.0))
                spec.default_wall_height_mm = float(data.get("default_wall_height_mm", 3600.0))
                spec.tolerance_mm = float(data.get("tolerance_mm", 50.0))
                if isinstance(data.get("storey_elevations_mm"), dict):
                    spec.storey_elevations_mm = {
                        str(k): float(v) for k, v in data["storey_elevations_mm"].items()
                    }
                if isinstance(data.get("storey_heights_mm"), dict):
                    spec.storey_heights_mm = {
                        str(k): float(v) for k, v in data["storey_heights_mm"].items()
                    }
                return spec
        except json.JSONDecodeError:
            pass

    # Origin axis intersection (e.g., "1轴与A轴交点")
    m = _ORIGIN_PAIR_ZH.search(text) or _ORIGIN_PAIR_EN.search(text)
    if m:
        a, b = m.group(1).strip().upper(), m.group(2).strip().upper()
        if a.isdigit() and b.isalpha():
            spec.origin_axis_x, spec.origin_axis_y = a, b
        elif a.isalpha() and b.isdigit():
            spec.origin_axis_x, spec.origin_axis_y = b, a
        else:
            spec.origin_axis_x, spec.origin_axis_y = a, b

    # Story heights mentioned explicitly
    mh = _HEIGHT_RE.search(text)
    if mh:
        spec.default_wall_height_mm = _to_mm(mh.group(1), mh.group(2))

    ms = _SLAB_THK_RE.search(text)
    if ms:
        spec.slab_thickness_mm = _to_mm(ms.group(1), ms.group(2), default_m_below=1.0)

    mt = _TOL_RE.search(text)
    if mt:
        spec.tolerance_mm = _to_mm(mt.group(1), mt.group(2), default_m_below=2.0)

    # Parse storey elevation lines (e.g. "首层: ±0.000", "二层: 3.600 m", "屋面: 7.200")
    for line in text.splitlines():
        if "±" in line or "标高" in line or "elevation" in line.lower() or "层" in line:
            for em in _ELEV_MM_OR_M.finditer(line):
                span = em.group(0)
                st = _normalize_storey_token(span)
                if not st:
                    continue
                val_str, unit = em.group(1), em.group(2)
                # Skip plain counts like "共2层" or "1. 建筑..."
                if val_str in ("1", "2", "3", "4", "5") and unit is None and "±" not in span and "." not in val_str:
                    continue
                # Avoid confusing case IDs like "001" (do not match decimal ".000")
                if re.search(r"(?<![.\d])00\d(?!\d)", span):
                    continue
                spec.storey_elevations_mm[st] = _to_mm(val_str, unit)

    # Explicit positive axis direction hints
    if re.search(r"正\s*X\s*[:：为]?\s*向?\s*左|negative\s+x", text, re.IGNORECASE):
        spec.positive_x_dir = "-X"
    if re.search(r"正\s*Y\s*[:：为]?\s*向?\s*下|negative\s+y", text, re.IGNORECASE):
        spec.positive_y_dir = "-Y"

    return spec
