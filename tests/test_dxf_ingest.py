"""Tests for DXF ingestion, Chinese text decoding, block recursion, and fallback parity."""

from __future__ import annotations

from pathlib import Path

from cad2bim.dxf_ingest import classify_layer, classify_text, decode_dxf_text, ingest_dxf


def test_decode_dxf_text_unicode_and_mtext() -> None:
    raw = r"{\fSimSun|b0|i0;\U+4E00\U+5C42\P%%p0.000 %%c20 45%%d}"
    decoded = decode_dxf_text(raw)
    assert "一层" in decoded
    assert "±0.000" in decoded
    assert "Ø20" in decoded
    assert "45°" in decoded


def test_classify_layer_and_ignore_rules() -> None:
    assert classify_layer("AE-WALL") == "wall"
    assert classify_layer("S-COL") == "column"
    assert classify_layer("S-BEAM") == "beam"
    assert classify_layer("S-FNDN") == "slab_footing_roof"
    assert classify_layer("A-DOOR") == "door"
    assert classify_layer("A-GLAZ") == "window_curtainwall"
    assert classify_layer("A-STAIR") == "stair"
    assert classify_layer("A-RAIL") == "railing"
    assert classify_layer("AXIS") == "AXIS"
    assert classify_layer("FURN") == "IGNORE"
    assert classify_text("一层平面图", "UNKNOWN") == "TITLE"
    assert classify_text("±0.000", "UNKNOWN") == "ELEVATION"
    assert classify_text("KL1 300x600", "UNKNOWN") == "SECTION"


def test_nested_block_insert_and_fallback_parity(tmp_path: Path) -> None:
    dxf_text = """0
SECTION
2
BLOCKS
0
BLOCK
2
COLBLK
8
S-COL
10
0.0
20
0.0
30
0.0
0
LWPOLYLINE
8
0
90
4
70
1
10
-250.0
20
-250.0
10
250.0
20
-250.0
10
250.0
20
250.0
10
-250.0
20
250.0
0
ENDBLK
0
ENDSEC
0
SECTION
2
ENTITIES
0
INSERT
2
COLBLK
8
S-COL
10
6000.0
20
3000.0
30
0.0
41
1.0
42
1.0
50
90.0
0
ARC
8
0
10
1000.0
20
0.0
30
0.0
40
900.0
50
0.0
51
90.0
0
TEXT
8
TITLE
10
0.0
20
-1000.0
30
0.0
40
300.0
1
\\U+4E00\\U+5C42\\U+5E73\\U+9762\\U+56FE
0
ENDSEC
0
EOF
"""
    p = tmp_path / "blocks.dxf"
    p.write_text(dxf_text, encoding="utf-8")

    ents_fb = ingest_dxf(p, force_fallback=True)
    ents_primary = ingest_dxf(p, force_fallback=False)

    for ents in (ents_fb, ents_primary):
        cols = [e for e in ents if e.category == "column" and e.kind == "POLYLINE"]
        assert len(cols) == 1
        bx0, by0, bx1, by1 = cols[0].bbox()
        assert abs((bx0 + bx1) * 0.5 - 6000.0) < 1.0
        assert abs((by0 + by1) * 0.5 - 3000.0) < 1.0
        assert abs((bx1 - bx0) - 500.0) < 1.0

        # Heuristic untagged 90-deg R=900 arc classified as door
        doors = [e for e in ents if e.category == "door" and e.kind == "ARC"]
        assert len(doors) == 1

        titles = [e for e in ents if e.category == "TITLE"]
        assert len(titles) == 1 and "一层平面图" in titles[0].text
