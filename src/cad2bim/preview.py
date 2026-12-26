"""Standalone zero-CDN interactive 3D HTML5 Canvas inspector for CAD2BIM models."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

from .schema import BuildingModel, CLASS_LABELS_ZH, OFFICIAL_CLASSES

_CLASS_COLORS: dict[str, str] = {
    "beam": "#f59e0b",
    "slab_footing_roof": "#94a3b8",
    "column": "#ef4444",
    "wall": "#e2e8f0",
    "door": "#a855f7",
    "window_curtainwall": "#38bdf8",
    "stair": "#22c55e",
    "railing": "#f472b6",
}


def _element_box_payload(model: BuildingModel) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for el in model.elements:
        if el.geom_kind == "stair":
            steps = max(2, el.num_steps or 8)
            rad = math.radians(el.yaw_deg)
            c, s = math.cos(rad), math.sin(rad)
            dx = el.length / steps
            dz = el.height / steps
            for i in range(steps):
                # Each step represented as a solid riser block
                lx = (i + 0.5) * dx
                wx = el.origin[0] + lx * c
                wy = el.origin[1] + lx * s
                sh = (i + 1) * dz
                items.append({
                    "id": f"{el.element_id}_{i}",
                    "type": el.ifc_type,
                    "cat": el.category,
                    "storey": el.storey,
                    "name": el.name,
                    "cx": round(wx, 1),
                    "cy": round(wy, 1),
                    "z0": round(el.origin[2], 1),
                    "l": round(dx, 1),
                    "w": round(el.width, 1),
                    "h": round(dz * 1.4, 1) if i > 0 else round(dz, 1),
                    "z0_eff": round(el.origin[2] + max(0.0, i * dz - dz * 0.4), 1),
                    "yaw": round(el.yaw_deg, 2),
                })
        else:
            items.append({
                "id": el.element_id,
                "type": el.ifc_type,
                "cat": el.category,
                "storey": el.storey,
                "name": el.name,
                "cx": round(el.origin[0], 1),
                "cy": round(el.origin[1], 1),
                "z0": round(el.origin[2], 1),
                "z0_eff": round(el.origin[2], 1),
                "l": round(el.length, 1),
                "w": round(el.width, 1),
                "h": round(el.height, 1),
                "yaw": round(el.yaw_deg, 2),
            })
    return items


def write_preview_html(
    model: BuildingModel,
    out_path: str | Path,
    *,
    summary: dict[str, Any] | None = None,
) -> Path:
    """Emit a self-contained zero-CDN interactive 3D HTML5 Canvas viewer."""
    p = Path(out_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "project": model.project_name,
        "stories": [s.name for s in model.stories],
        "elements": _element_box_payload(model),
        "class_counts": model.class_counts(),
        "colors": _CLASS_COLORS,
        "labels_zh": CLASS_LABELS_ZH,
        "classes": list(OFFICIAL_CLASSES),
        "repairs": [
            {"rule": r.rule, "severity": r.severity, "message": r.message, "action": r.action}
            for r in model.repairs
        ],
        "summary": summary or {},
    }
    data_json = json.dumps(payload, ensure_ascii=False)

    html = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>CAD2BIM IFC4 3D Inspector - Tianchi 532538</title>
<style>
  :root {{
    --bg: #0b1120;
    --panel: #111827;
    --border: #1f2937;
    --text: #e5e7eb;
    --muted: #9ca3af;
    --accent: #38bdf8;
  }}
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  body {{
    background: var(--bg);
    color: var(--text);
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    height: 100vh;
    display: grid;
    grid-template-columns: 1fr 310px;
    overflow: hidden;
  }}
  #stage {{ position: relative; overflow: hidden; }}
  canvas {{ width: 100%; height: 100%; display: block; cursor: grab; }}
  canvas:active {{ cursor: grabbing; }}
  .hud {{
    position: absolute;
    left: 16px;
    top: 14px;
    background: rgba(17, 24, 39, 0.85);
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 10px 14px;
    font-size: 12px;
    line-height: 1.5;
    pointer-events: none;
  }}
  .hud h1 {{ font-size: 14px; font-weight: 600; color: #f8fafc; }}
  .hud .sub {{ color: var(--muted); }}
  aside {{
    background: var(--panel);
    border-left: 1px solid var(--border);
    padding: 14px;
    overflow-y: auto;
    display: flex;
    flex-direction: column;
    gap: 14px;
    font-size: 12px;
  }}
  .card {{
    background: rgba(15, 23, 42, 0.7);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 10px;
  }}
  .card h2 {{
    font-size: 11px;
    text-transform: uppercase;
    letter-spacing: 0.06em;
    color: var(--muted);
    margin-bottom: 8px;
  }}
  .btn-row {{ display: flex; flex-wrap: wrap; gap: 6px; }}
  button {{
    background: #1e293b;
    color: var(--text);
    border: 1px solid #334155;
    border-radius: 6px;
    padding: 4px 8px;
    font-size: 11px;
    cursor: pointer;
  }}
  button.active {{ background: #0284c7; border-color: #38bdf8; color: #fff; }}
  label.cls-row {{
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 3px 0;
    cursor: pointer;
  }}
  .swatch {{
    width: 10px; height: 10px; border-radius: 2px; display: inline-block; margin-right: 6px;
  }}
  .kpi {{ display: grid; grid-template-columns: 1fr 1fr; gap: 8px; }}
  .kpi div {{ background: #0f172a; border: 1px solid var(--border); border-radius: 6px; padding: 6px 8px; }}
  .kpi strong {{ display: block; font-size: 16px; color: var(--accent); }}
  .repair-item {{
    border-left: 2px solid #f59e0b;
    padding-left: 7px;
    margin-bottom: 6px;
    color: #cbd5e1;
    line-height: 1.35;
  }}
</style>
</head>
<body>
<div id="stage">
  <canvas id="cv"></canvas>
  <div class="hud">
    <h1 id="title">CAD2BIM IFC4 3D Inspector</h1>
    <div class="sub">Drag: orbit | Wheel: zoom | Shift+Drag: pan</div>
  </div>
</div>
<aside>
  <div class="card">
    <h2>Benchmark KPIs</h2>
    <div class="kpi" id="kpis"></div>
  </div>
  <div class="card">
    <h2>Storey Filter</h2>
    <div class="btn-row" id="storeys"></div>
  </div>
  <div class="card">
    <h2>View Options</h2>
    <div class="btn-row">
      <button id="btnReset">Reset View</button>
      <button id="btnWire">Wireframe</button>
    </div>
  </div>
  <div class="card">
    <h2>8 Official IFC4 Classes</h2>
    <div id="classes"></div>
  </div>
  <div class="card">
    <h2>Self-Check Repair Log</h2>
    <div id="repairs" style="max-height:220px;overflow-y:auto;"></div>
  </div>
</aside>
<script>
const DATA = {data_json};
document.getElementById("title").textContent = DATA.project + " (IFC4)";

const cv = document.getElementById("cv");
const ctx = cv.getContext("2d");

let activeStorey = "ALL";
let wireframe = false;
const visibleCats = new Set(DATA.classes);

// Compute scene center
const els = DATA.elements || [];
let minX = 1e9, maxX = -1e9, minY = 1e9, maxY = -1e9, minZ = 1e9, maxZ = -1e9;
for (const e of els) {{
  minX = Math.min(minX, e.cx - e.l * 0.5); maxX = Math.max(maxX, e.cx + e.l * 0.5);
  minY = Math.min(minY, e.cy - e.w * 0.5); maxY = Math.max(maxY, e.cy + e.w * 0.5);
  minZ = Math.min(minZ, e.z0_eff); maxZ = Math.max(maxZ, e.z0_eff + e.h);
}}
const center = [(minX + maxX) * 0.5, (minY + maxY) * 0.5, (minZ + maxZ) * 0.5];
const span = Math.max(maxX - minX, maxY - minY, maxZ - minZ, 5000);

let yaw = -0.72, pitch = 0.52, zoom = 1.0, panX = 0, panY = 0;

function resetView() {{
  yaw = -0.72; pitch = 0.52; zoom = 1.0; panX = 0; panY = 0;
  render();
}}

function project(pt) {{
  const x = pt[0] - center[0];
  const y = pt[1] - center[1];
  const z = pt[2] - center[2];
  const cy = Math.cos(yaw), sy = Math.sin(yaw);
  const cp = Math.cos(pitch), sp = Math.sin(pitch);
  const rx = x * cy - y * sy;
  const ry = x * sy + y * cy;
  const rz = z;
  const py = ry * cp - rz * sp;
  const pz = ry * sp + rz * cp;
  const dist = span * 2.2 / zoom;
  const s = (Math.min(cv.width, cv.height) * 0.85) / (dist + py);
  return [cv.width * 0.5 + panX + rx * s * 1.15, cv.height * 0.52 + panY - pz * s * 1.15, py];
}}

function boxCorners(e) {{
  const hl = e.l * 0.5, hw = e.w * 0.5;
  const rad = (e.yaw || 0) * Math.PI / 180;
  const c = Math.cos(rad), s = Math.sin(rad);
  const z0 = e.z0_eff, z1 = e.z0_eff + e.h;
  const local = [[-hl,-hw],[hl,-hw],[hl,hw],[-hl,hw]];
  const bot = local.map(([lx,ly]) => [e.cx + lx*c - ly*s, e.cy + lx*s + ly*c, z0]);
  const top = local.map(([lx,ly]) => [e.cx + lx*c - ly*s, e.cy + lx*s + ly*c, z1]);
  return bot.concat(top);
}}

const FACES = [
  [0,1,2,3], [4,5,6,7], [0,1,5,4], [1,2,6,5], [2,3,7,6], [3,0,4,7]
];
const SHADE = [0.62, 1.0, 0.85, 0.74, 0.78, 0.9];

function shadeHex(hex, f) {{
  const n = parseInt(hex.slice(1), 16);
  const r = Math.min(255, Math.round(((n >> 16) & 255) * f));
  const g = Math.min(255, Math.round(((n >> 8) & 255) * f));
  const b = Math.min(255, Math.round((n & 255) * f));
  return `rgb(${{r}},${{g}},${{b}})`;
}}

function render() {{
  const dpr = window.devicePixelRatio || 1;
  const w = cv.clientWidth, h = cv.clientHeight;
  if (cv.width !== Math.round(w * dpr) || cv.height !== Math.round(h * dpr)) {{
    cv.width = Math.round(w * dpr);
    cv.height = Math.round(h * dpr);
  }}
  ctx.setTransform(1, 0, 0, 1, 0, 0);
  ctx.fillStyle = "#0b1120";
  ctx.fillRect(0, 0, cv.width, cv.height);

  // Subtle Z=0 reference grid
  ctx.strokeStyle = "rgba(148,163,184,0.14)";
  ctx.lineWidth = 1;
  for (let gx = -2000; gx <= 14000; gx += 2000) {{
    const a = project([gx, -2000, 0]), b = project([gx, 8000, 0]);
    ctx.beginPath(); ctx.moveTo(a[0], a[1]); ctx.lineTo(b[0], b[1]); ctx.stroke();
  }}
  for (let gy = -2000; gy <= 8000; gy += 2000) {{
    const a = project([-2000, gy, 0]), b = project([14000, gy, 0]);
    ctx.beginPath(); ctx.moveTo(a[0], a[1]); ctx.lineTo(b[0], b[1]); ctx.stroke();
  }}

  const polys = [];
  for (const e of els) {{
    if (activeStorey !== "ALL" && e.storey !== activeStorey) continue;
    if (!visibleCats.has(e.cat)) continue;
    const pts = boxCorners(e).map(project);
    const col = DATA.colors[e.cat] || "#cbd5e1";
    const alpha = e.cat === "window_curtainwall" ? 0.55 : e.cat === "wall" ? 0.86 : 0.96;
    for (let fi = 0; fi < FACES.length; fi++) {{
      const idx = FACES[fi];
      const depth = (pts[idx[0]][2] + pts[idx[1]][2] + pts[idx[2]][2] + pts[idx[3]][2]) * 0.25;
      polys.push({{ pts: idx.map(k => pts[k]), depth, col: shadeHex(col, SHADE[fi]), alpha }});
    }}
  }}
  polys.sort((a, b) => b.depth - a.depth);
  for (const poly of polys) {{
    ctx.beginPath();
    ctx.moveTo(poly.pts[0][0], poly.pts[0][1]);
    for (let i = 1; i < 4; i++) ctx.lineTo(poly.pts[i][0], poly.pts[i][1]);
    ctx.closePath();
    if (!wireframe) {{
      ctx.globalAlpha = poly.alpha;
      ctx.fillStyle = poly.col;
      ctx.fill();
    }}
    ctx.globalAlpha = wireframe ? 0.85 : 0.28;
    ctx.strokeStyle = wireframe ? poly.col : "#0f172a";
    ctx.lineWidth = wireframe ? 1.2 : 0.8;
    ctx.stroke();
  }}
  ctx.globalAlpha = 1.0;
}}

// Build UI panels
const kpiBox = document.getElementById("kpis");
const m = (DATA.summary && DATA.summary.metrics) || {{}};
const kpiRows = [
  ["Score (50mm)", m.official_score_100 != null ? m.official_score_100.toFixed(2) : "N/A"],
  ["Mean 3D IoU", m.mean_3d_aabb_iou != null ? (m.mean_3d_aabb_iou * 100).toFixed(1) + "%" : "N/A"],
  ["IFC Elements", (DATA.summary && DATA.summary.solid_element_count) || els.length],
  ["Repairs", DATA.repairs.length],
];
for (const [k, v] of kpiRows) {{
  const d = document.createElement("div");
  d.innerHTML = `<span style="color:#9ca3af;font-size:10px">${{k}}</span><strong>${{v}}</strong>`;
  kpiBox.appendChild(d);
}}

const stBox = document.getElementById("storeys");
for (const st of ["ALL"].concat(DATA.stories)) {{
  const b = document.createElement("button");
  b.textContent = st;
  if (st === "ALL") b.classList.add("active");
  b.onclick = () => {{
    activeStorey = st;
    Array.from(stBox.children).forEach(x => x.classList.remove("active"));
    b.classList.add("active");
    render();
  }};
  stBox.appendChild(b);
}}

const clsBox = document.getElementById("classes");
for (const c of DATA.classes) {{
  const lbl = document.createElement("label");
  lbl.className = "cls-row";
  const cnt = (DATA.class_counts && DATA.class_counts[c]) || 0;
  lbl.innerHTML = `<span><input type="checkbox" checked style="margin-right:6px" /><span class="swatch" style="background:${{DATA.colors[c]}}"></span>${{c}} (${{DATA.labels_zh[c]}})</span><span style="color:#9ca3af">${{cnt}}</span>`;
  const cb = lbl.querySelector("input");
  cb.onchange = () => {{
    if (cb.checked) visibleCats.add(c); else visibleCats.delete(c);
    render();
  }};
  clsBox.appendChild(lbl);
}}

const repBox = document.getElementById("repairs");
if (!DATA.repairs.length) {{
  repBox.innerHTML = `<div style="color:#9ca3af">No geometric issues detected.</div>`;
}} else {{
  for (const r of DATA.repairs) {{
    const div = document.createElement("div");
    div.className = "repair-item";
    div.innerHTML = `<strong>${{r.rule}}</strong>: ${{r.message}}`;
    repBox.appendChild(div);
  }}
}}

document.getElementById("btnReset").onclick = resetView;
document.getElementById("btnWire").onclick = (ev) => {{
  wireframe = !wireframe;
  ev.target.classList.toggle("active", wireframe);
  render();
}};

let dragging = false, lx = 0, ly = 0;
cv.addEventListener("pointerdown", e => {{ dragging = true; lx = e.clientX; ly = e.clientY; cv.setPointerCapture(e.pointerId); }});
cv.addEventListener("pointerup", e => {{ dragging = false; cv.releasePointerCapture(e.pointerId); }});
cv.addEventListener("pointermove", e => {{
  if (!dragging) return;
  const dx = e.clientX - lx, dy = e.clientY - ly;
  lx = e.clientX; ly = e.clientY;
  if (e.shiftKey) {{ panX += dx * (window.devicePixelRatio || 1); panY += dy * (window.devicePixelRatio || 1); }}
  else {{ yaw += dx * 0.008; pitch = Math.max(-1.2, Math.min(1.4, pitch + dy * 0.008)); }}
  render();
}});
cv.addEventListener("wheel", e => {{
  e.preventDefault();
  zoom = Math.max(0.35, Math.min(4.0, zoom * (e.deltaY > 0 ? 0.9 : 1.1)));
  render();
}}, {{ passive: false }});
window.addEventListener("resize", render);
render();
</script>
</body>
</html>
"""
    p.write_text(html, encoding="utf-8")
    return p
