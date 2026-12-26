"""Pure-Python ISO-10303-21 IFC4 STEP generator and structural integrity validator."""

from __future__ import annotations

import datetime as dt
import math
import re
import uuid
from collections import defaultdict
from pathlib import Path
from typing import Any

from .schema import BuildingModel, Element3D, StorySpec

_IFC_B64 = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz_$"
_NS_UUID = uuid.UUID("a4b8f19c-5325-438e-9b2a-cad2b1000001")

try:
    import ifcopenshell  # type: ignore

    HAS_IFCOPENSHELL = True
except ImportError:  # pragma: no cover
    ifcopenshell = None
    HAS_IFCOPENSHELL = False


def make_ifc_guid(seed: str) -> str:
    """Return a deterministic 22-character IFC4 base64 GlobalId."""
    u = uuid.uuid5(_NS_UUID, seed)
    n = int.from_bytes(u.bytes, "big")
    out = [_IFC_B64[(n >> 126) & 0x3]]
    for i in range(20, -1, -1):
        out.append(_IFC_B64[(n >> (i * 6)) & 0x3F])
    return "".join(out)


def _step_str(text: str) -> str:
    """Encode Python str to ISO-10303-21 STEP string literal (handles non-ASCII via \\X2\\)."""
    if not text:
        return "''"
    parts: list[str] = []
    non_ascii_buf: list[str] = []

    def _flush_buf() -> None:
        if non_ascii_buf:
            hex_u16 = "".join(non_ascii_buf).encode("utf-16-be").hex().upper()
            parts.append(f"\\X2\\{hex_u16}\\X0\\")
            non_ascii_buf.clear()

    for ch in text:
        code = ord(ch)
        if 32 <= code <= 126:
            _flush_buf()
            parts.append("''" if ch == "'" else ch)
        elif ch in ("\n", "\r", "\t"):
            _flush_buf()
            parts.append(" ")
        else:
            non_ascii_buf.append(ch)
    _flush_buf()
    return "'" + "".join(parts) + "'"


def _fmt_num(val: float) -> str:
    if abs(val) < 1e-9:
        return "0."
    s = f"{val:.4f}".rstrip("0")
    if s.endswith("."):
        return s
    return s


class _StepBuilder:
    def __init__(self) -> None:
        self._next_id = 1
        self.lines: list[str] = []

    def add(self, entity_type: str, *args: str) -> int:
        eid = self._next_id
        self._next_id += 1
        arg_str = ",".join(args)
        self.lines.append(f"#{eid}={entity_type.upper()}({arg_str});")
        return eid

    def ref(self, eid: int | None) -> str:
        return "$" if eid is None else f"#{eid}"


def _build_stair_profile(el: Element3D) -> list[tuple[float, float]]:
    """Build a closed 2D side-profile polygon in (run, rise) for a stepped stair flight."""
    steps = max(2, el.num_steps or int(round(el.height / 175.0)))
    dx = el.length / steps
    dz = el.height / steps
    slab_waist = min(180.0, max(100.0, dz * 0.9))
    pts: list[tuple[float, float]] = [(0.0, 0.0)]
    for i in range(steps):
        pts.append((i * dx, (i + 1) * dz))
        pts.append(((i + 1) * dx, (i + 1) * dz))
    # Underside waist sloping back from top landing to start
    pts.append((el.length, max(0.0, el.height - slab_waist)))
    pts.append((dx, max(0.0, dz - slab_waist)))
    pts.append((0.0, 0.0))
    return pts


def _add_element_solid(
    sb: _StepBuilder,
    el: Element3D,
    body_ctx: int,
    z_rel: float,
    storey_placement: int,
) -> tuple[int, int]:
    """Emit IfcLocalPlacement + IfcProductDefinitionShape; return (placement_id, shape_id)."""
    ox, oy, _ = el.origin
    rad = math.radians(el.yaw_deg)
    c, s = math.cos(rad), math.sin(rad)

    pt_origin = sb.add("IFCCARTESIANPOINT", f"({_fmt_num(ox)},{_fmt_num(oy)},{_fmt_num(z_rel)})")
    dir_z = sb.add("IFCDIRECTION", "(0.,0.,1.)")
    dir_x = sb.add("IFCDIRECTION", f"({_fmt_num(c)},{_fmt_num(s)},0.)")
    ax3d = sb.add("IFCAXIS2PLACEMENT3D", sb.ref(pt_origin), sb.ref(dir_z), sb.ref(dir_x))
    placement = sb.add("IFCLOCALPLACEMENT", sb.ref(storey_placement), sb.ref(ax3d))

    pt_zero_2d = sb.add("IFCCARTESIANPOINT", "(0.,0.)")
    dir_x_2d = sb.add("IFCDIRECTION", "(1.,0.)")
    ax2d = sb.add("IFCAXIS2PLACEMENT2D", sb.ref(pt_zero_2d), sb.ref(dir_x_2d))
    pt_zero_3d = sb.add("IFCCARTESIANPOINT", "(0.,0.,0.)")
    extrude_dir = sb.add("IFCDIRECTION", "(0.,0.,1.)")

    if el.geom_kind == "cylinder":
        r = max(el.width, el.length) * 0.5
        profile = sb.add("IFCCIRCLEPROFILEDEF", ".AREA.", _step_str(el.element_id), sb.ref(ax2d), _fmt_num(r))
        solid_pos = sb.add("IFCAXIS2PLACEMENT3D", sb.ref(pt_zero_3d), sb.ref(dir_z), sb.ref(sb.add("IFCDIRECTION", "(1.,0.,0.)")))
        depth = el.height
    elif el.geom_kind == "polygon" and len(el.profile_points) >= 3:
        # Express polygon vertices relative to element origin (ox, oy) rotated by -yaw
        local_pt_ids: list[int] = []
        for px, py in el.profile_points:
            dx, dy = px - ox, py - oy
            lx = dx * c + dy * s
            ly = -dx * s + dy * c
            local_pt_ids.append(sb.add("IFCCARTESIANPOINT", f"({_fmt_num(lx)},{_fmt_num(ly)})"))
        if el.profile_points[0] != el.profile_points[-1]:
            local_pt_ids.append(local_pt_ids[0])
        poly = sb.add("IFCPOLYLINE", "(" + ",".join(sb.ref(pid) for pid in local_pt_ids) + ")")
        profile = sb.add("IFCARBITRARYCLOSEDPROFILEDEF", ".AREA.", _step_str(el.element_id), sb.ref(poly))
        solid_pos = sb.add("IFCAXIS2PLACEMENT3D", sb.ref(pt_zero_3d), sb.ref(dir_z), sb.ref(sb.add("IFCDIRECTION", "(1.,0.,0.)")))
        depth = el.height
    elif el.geom_kind == "stair":
        # Stepped profile in (run, rise), extruded across width [-w/2, +w/2]
        prof_pts = _build_stair_profile(el)
        pid_list = [sb.add("IFCCARTESIANPOINT", f"({_fmt_num(u)},{_fmt_num(v)})") for u, v in prof_pts]
        poly = sb.add("IFCPOLYLINE", "(" + ",".join(sb.ref(pid) for pid in pid_list) + ")")
        profile = sb.add("IFCARBITRARYCLOSEDPROFILEDEF", ".AREA.", _step_str(el.element_id), sb.ref(poly))
        # Axis Z' = (0, -1, 0), RefDirection X' = (1, 0, 0) => Y' = (0, 0, 1) global +Z
        pos_pt = sb.add("IFCCARTESIANPOINT", f"(0.,{_fmt_num(el.width * 0.5)},0.)")
        dir_zp = sb.add("IFCDIRECTION", "(0.,-1.,0.)")
        dir_xp = sb.add("IFCDIRECTION", "(1.,0.,0.)")
        solid_pos = sb.add("IFCAXIS2PLACEMENT3D", sb.ref(pos_pt), sb.ref(dir_zp), sb.ref(dir_xp))
        depth = el.width
    else:
        profile = sb.add(
            "IFCRECTANGLEPROFILEDEF",
            ".AREA.",
            _step_str(el.element_id),
            sb.ref(ax2d),
            _fmt_num(el.length),
            _fmt_num(el.width),
        )
        solid_pos = sb.add("IFCAXIS2PLACEMENT3D", sb.ref(pt_zero_3d), sb.ref(dir_z), sb.ref(sb.add("IFCDIRECTION", "(1.,0.,0.)")))
        depth = el.height

    solid = sb.add("IFCEXTRUDEDAREASOLID", sb.ref(profile), sb.ref(solid_pos), sb.ref(extrude_dir), _fmt_num(depth))
    shape_rep = sb.add("IFCSHAPEREPRESENTATION", sb.ref(body_ctx), "'Body'", "'SweptSolid'", f"({sb.ref(solid)})")
    prod_shape = sb.add("IFCPRODUCTDEFINITIONSHAPE", "$", "$", f"({sb.ref(shape_rep)})")
    return placement, prod_shape


def _add_property_set(
    sb: _StepBuilder,
    owner_hist: int,
    el_gid_seed: str,
    el_ifc_id: int,
    pset_name: str,
    props: dict[str, Any],
) -> None:
    prop_ids: list[int] = []
    for k, v in props.items():
        if v is None:
            continue
        if isinstance(v, bool):
            val_expr = f"IFCBOOLEAN(.{'T' if v else 'F'}.)"
        elif isinstance(v, (int, float)) and not isinstance(v, bool):
            val_expr = f"IFCREAL({_fmt_num(float(v))})"
        else:
            val_expr = f"IFCLABEL({_step_str(str(v))})"
        prop_ids.append(sb.add("IFCPROPERTYSINGLEVALUE", _step_str(str(k)), "$", val_expr, "$"))
    if not prop_ids:
        return
    pset = sb.add(
        "IFCPROPERTYSET",
        _step_str(make_ifc_guid(f"{el_gid_seed}:{pset_name}")),
        sb.ref(owner_hist),
        _step_str(pset_name),
        "$",
        "(" + ",".join(sb.ref(pid) for pid in prop_ids) + ")",
    )
    sb.add(
        "IFCRELDEFINESBYPROPERTIES",
        _step_str(make_ifc_guid(f"{el_gid_seed}:rel:{pset_name}")),
        sb.ref(owner_hist),
        "$",
        "$",
        f"({sb.ref(el_ifc_id)})",
        sb.ref(pset),
    )


def write_ifc4(model: BuildingModel, out_path: str | Path) -> Path:
    """Serialize a BuildingModel into an ISO-10303-21 IFC4 STEP file."""
    p = Path(out_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    sb = _StepBuilder()

    # Ownership / header metadata
    person = sb.add("IFCPERSON", "$", "'CAD2BIM'", "'Agent'", "$", "$", "$", "$", "$")
    org = sb.add("IFCORGANIZATION", "$", "'cad2bim-ifc4-agent'", "$", "$", "$")
    po = sb.add("IFCPERSONANDORGANIZATION", sb.ref(person), sb.ref(org), "$")
    app = sb.add("IFCAPPLICATION", sb.ref(org), "'0.1.0'", "'cad2bim-ifc4-agent'", "'CAD2BIM'")
    owner_hist = sb.add("IFCOWNERHISTORY", sb.ref(po), sb.ref(app), "$", ".ADDED.", "$", sb.ref(po), sb.ref(app), "1735689600")

    # Units (millimeters!)
    len_unit = sb.add("IFCSIUNIT", "*", ".LENGTHUNIT.", ".MILLI.", ".METRE.")
    area_unit = sb.add("IFCSIUNIT", "*", ".AREAUNIT.", "$", ".SQUARE_METRE.")
    vol_unit = sb.add("IFCSIUNIT", "*", ".VOLUMEUNIT.", "$", ".CUBIC_METRE.")
    ang_unit = sb.add("IFCSIUNIT", "*", ".PLANEANGLEUNIT.", "$", ".RADIAN.")
    unit_assign = sb.add(
        "IFCUNITASSIGNMENT",
        f"({sb.ref(len_unit)},{sb.ref(area_unit)},{sb.ref(vol_unit)},{sb.ref(ang_unit)})",
    )

    # Geometric contexts
    world_pt = sb.add("IFCCARTESIANPOINT", "(0.,0.,0.)")
    world_z = sb.add("IFCDIRECTION", "(0.,0.,1.)")
    world_x = sb.add("IFCDIRECTION", "(1.,0.,0.)")
    world_ax = sb.add("IFCAXIS2PLACEMENT3D", sb.ref(world_pt), sb.ref(world_z), sb.ref(world_x))
    ctx = sb.add("IFCGEOMETRICREPRESENTATIONCONTEXT", "$", "'Model'", "3", "1.E-05", sb.ref(world_ax), "$")
    body_ctx = sb.add(
        "IFCGEOMETRICREPRESENTATIONSUBCONTEXT",
        "'Body'",
        "'Model'",
        "*",
        "*",
        "*",
        "*",
        sb.ref(ctx),
        "$",
        ".MODEL_VIEW.",
        "$",
    )

    # Spatial hierarchy: Project -> Site -> Building -> Storeys
    proj_id = sb.add(
        "IFCPROJECT",
        _step_str(make_ifc_guid(f"project:{model.project_name}")),
        sb.ref(owner_hist),
        _step_str(model.project_name),
        "$",
        "$",
        "$",
        "$",
        f"({sb.ref(ctx)})",
        sb.ref(unit_assign),
    )

    site_pl = sb.add("IFCLOCALPLACEMENT", "$", sb.ref(world_ax))
    site_id = sb.add(
        "IFCSITE",
        _step_str(make_ifc_guid(f"site:{model.project_name}")),
        sb.ref(owner_hist),
        "'Site'",
        "$",
        "$",
        sb.ref(site_pl),
        "$",
        "$",
        ".ELEMENT.",
        "$",
        "$",
        "$",
        "$",
        "$",
    )
    sb.add(
        "IFCRELAGGREGATES",
        _step_str(make_ifc_guid("rel:proj_site")),
        sb.ref(owner_hist),
        "$",
        "$",
        sb.ref(proj_id),
        f"({sb.ref(site_id)})",
    )

    bldg_pl = sb.add("IFCLOCALPLACEMENT", sb.ref(site_pl), sb.ref(world_ax))
    bldg_id = sb.add(
        "IFCBUILDING",
        _step_str(make_ifc_guid(f"bldg:{model.project_name}")),
        sb.ref(owner_hist),
        _step_str(model.project_name),
        "$",
        "$",
        sb.ref(bldg_pl),
        "$",
        "$",
        ".ELEMENT.",
        "$",
        "$",
        "$",
    )
    sb.add(
        "IFCRELAGGREGATES",
        _step_str(make_ifc_guid("rel:site_bldg")),
        sb.ref(owner_hist),
        "$",
        "$",
        sb.ref(site_id),
        f"({sb.ref(bldg_id)})",
    )

    stories = model.stories or [StorySpec("F1", 0, 0.0, 3600.0)]
    storey_ifc: dict[str, tuple[int, int, StorySpec]] = {}
    storey_ids: list[int] = []
    for st in stories:
        spt = sb.add("IFCCARTESIANPOINT", f"(0.,0.,{_fmt_num(st.elevation_mm)})")
        sax = sb.add("IFCAXIS2PLACEMENT3D", sb.ref(spt), sb.ref(world_z), sb.ref(world_x))
        spl = sb.add("IFCLOCALPLACEMENT", sb.ref(bldg_pl), sb.ref(sax))
        sid = sb.add(
            "IFCBUILDINGSTOREY",
            _step_str(make_ifc_guid(f"storey:{st.name}")),
            sb.ref(owner_hist),
            _step_str(st.name),
            "$",
            "$",
            sb.ref(spl),
            "$",
            "$",
            ".ELEMENT.",
            _fmt_num(st.elevation_mm),
        )
        storey_ifc[st.name] = (sid, spl, st)
        storey_ids.append(sid)

    sb.add(
        "IFCRELAGGREGATES",
        _step_str(make_ifc_guid("rel:bldg_storeys")),
        sb.ref(owner_hist),
        "$",
        "$",
        sb.ref(bldg_id),
        "(" + ",".join(sb.ref(sid) for sid in storey_ids) + ")",
    )

    # Emit elements grouped by storey; track host walls for void/fill relations
    el_ifc_ids: dict[str, int] = {}
    contained_by_storey: dict[str, list[int]] = defaultdict(list)
    stair_children_by_storey: dict[str, list[int]] = defaultdict(list)
    openings_to_link: list[tuple[Element3D, int]] = []

    for el in model.elements:
        if el.storey not in storey_ifc:
            st_key = stories[0].name
        else:
            st_key = el.storey
        _, spl, st = storey_ifc[st_key]
        z_rel = el.origin[2] - st.elevation_mm
        el_pl, el_shape = _add_element_solid(sb, el, body_ctx, z_rel, spl)
        gid = _step_str(make_ifc_guid(f"el:{el.element_id}"))
        name = _step_str(el.name)
        tag = _step_str(el.tag or el.element_id)

        if el.ifc_type == "IfcDoor":
            eid = sb.add(
                "IFCDOOR", gid, sb.ref(owner_hist), name, "$", "$",
                sb.ref(el_pl), sb.ref(el_shape), tag,
                _fmt_num(el.height), _fmt_num(el.length),
                ".DOOR.", ".SINGLE_SWING_LEFT.", "$",
            )
            openings_to_link.append((el, eid))
        elif el.ifc_type == "IfcWindow":
            eid = sb.add(
                "IFCWINDOW", gid, sb.ref(owner_hist), name, "$", "$",
                sb.ref(el_pl), sb.ref(el_shape), tag,
                _fmt_num(el.height), _fmt_num(el.length),
                ".WINDOW.", ".SINGLE_PANEL.", "$",
            )
            openings_to_link.append((el, eid))
        elif el.ifc_type == "IfcStairFlight":
            steps = max(2, el.num_steps or 10)
            eid = sb.add(
                "IFCSTAIRFLIGHT", gid, sb.ref(owner_hist), name, "$", "$",
                sb.ref(el_pl), sb.ref(el_shape), tag,
                str(steps), str(max(1, steps - 1)),
                _fmt_num(el.height / steps), _fmt_num(el.length / steps),
                ".STRAIGHT.",
            )
            stair_children_by_storey[st_key].append(eid)
        elif el.ifc_type == "IfcWall":
            eid = sb.add("IFCWALL", gid, sb.ref(owner_hist), name, "$", "$", sb.ref(el_pl), sb.ref(el_shape), tag, ".STANDARD.")
        elif el.ifc_type == "IfcColumn":
            eid = sb.add("IFCCOLUMN", gid, sb.ref(owner_hist), name, "$", "$", sb.ref(el_pl), sb.ref(el_shape), tag, ".COLUMN.")
        elif el.ifc_type == "IfcBeam":
            eid = sb.add("IFCBEAM", gid, sb.ref(owner_hist), name, "$", "$", sb.ref(el_pl), sb.ref(el_shape), tag, ".BEAM.")
        elif el.ifc_type == "IfcFooting":
            eid = sb.add("IFCFOOTING", gid, sb.ref(owner_hist), name, "$", "$", sb.ref(el_pl), sb.ref(el_shape), tag, ".PAD_FOOTING.")
        elif el.ifc_type == "IfcRoof":
            eid = sb.add("IFCROOF", gid, sb.ref(owner_hist), name, "$", "$", sb.ref(el_pl), sb.ref(el_shape), tag, ".FLAT_ROOF.")
        elif el.ifc_type == "IfcCurtainWall":
            eid = sb.add("IFCCURTAINWALL", gid, sb.ref(owner_hist), name, "$", "$", sb.ref(el_pl), sb.ref(el_shape), tag, ".NOTDEFINED.")
        elif el.ifc_type == "IfcRailing":
            eid = sb.add("IFCRAILING", gid, sb.ref(owner_hist), name, "$", "$", sb.ref(el_pl), sb.ref(el_shape), tag, ".GUARDRAIL.")
        elif el.ifc_type == "IfcSlab":
            pred = ".LANDING." if el.properties.get("role") == "stair_landing" else ".FLOOR."
            eid = sb.add("IFCSLAB", gid, sb.ref(owner_hist), name, "$", "$", sb.ref(el_pl), sb.ref(el_shape), tag, pred)
            if el.category == "stair":
                stair_children_by_storey[st_key].append(eid)
        else:
            eid = sb.add("IFCSLAB", gid, sb.ref(owner_hist), name, "$", "$", sb.ref(el_pl), sb.ref(el_shape), tag, ".FLOOR.")

        el_ifc_ids[el.element_id] = eid
        # Stair children are aggregated under IfcStair rather than directly in storey
        if el.category != "stair":
            contained_by_storey[st_key].append(eid)

        pset_data = {"Category": el.category, "Storey": st_key, **el.properties}
        _add_property_set(sb, owner_hist, el.element_id, eid, "Pset_CAD2BIM_Common", pset_data)

    # Create IfcStair assemblies aggregating flights & stair landings per storey
    for st_key, children in stair_children_by_storey.items():
        if not children:
            continue
        _, spl, _ = storey_ifc[st_key]
        stair_pl = sb.add("IFCLOCALPLACEMENT", sb.ref(spl), sb.ref(world_ax))
        stair_id = sb.add(
            "IFCSTAIR",
            _step_str(make_ifc_guid(f"stair_asm:{st_key}")),
            sb.ref(owner_hist),
            _step_str(f"{st_key} Stair"),
            "$",
            "$",
            sb.ref(stair_pl),
            "$",
            _step_str(f"STAIR_{st_key}"),
            ".STRAIGHT_RUN_STAIR.",
        )
        sb.add(
            "IFCRELAGGREGATES",
            _step_str(make_ifc_guid(f"rel:stair:{st_key}")),
            sb.ref(owner_hist),
            "$",
            "$",
            sb.ref(stair_id),
            "(" + ",".join(sb.ref(cid) for cid in children) + ")",
        )
        contained_by_storey[st_key].append(stair_id)

    # Create IfcOpeningElement + IfcRelVoidsElement + IfcRelFillsElement for doors/windows
    for op_el, op_ifc_id in openings_to_link:
        if not op_el.host_id or op_el.host_id not in el_ifc_ids:
            continue
        host_ifc_id = el_ifc_ids[op_el.host_id]
        st_key = op_el.storey if op_el.storey in storey_ifc else stories[0].name
        _, spl, st = storey_ifc[st_key]
        z_rel = op_el.origin[2] - st.elevation_mm
        # Opening solid slightly thicker (+20 mm) so CSG boolean subtraction cleanly cuts host faces
        void_proxy = Element3D(
            element_id=f"VOID_{op_el.element_id}",
            ifc_type="IfcOpeningElement",
            category=op_el.category,
            storey=st_key,
            name=f"Opening for {op_el.element_id}",
            geom_kind="box",
            origin=op_el.origin,
            length=op_el.length,
            width=op_el.width + 20.0,
            height=op_el.height,
            yaw_deg=op_el.yaw_deg,
        )
        v_pl, v_shape = _add_element_solid(sb, void_proxy, body_ctx, z_rel, spl)
        void_id = sb.add(
            "IFCOPENINGELEMENT",
            _step_str(make_ifc_guid(f"void:{op_el.element_id}")),
            sb.ref(owner_hist),
            _step_str(void_proxy.name),
            "$",
            "$",
            sb.ref(v_pl),
            sb.ref(v_shape),
            _step_str(void_proxy.element_id),
            ".OPENING.",
        )
        sb.add(
            "IFCRELVOIDSELEMENT",
            _step_str(make_ifc_guid(f"relvoid:{op_el.element_id}")),
            sb.ref(owner_hist),
            "$",
            "$",
            sb.ref(host_ifc_id),
            sb.ref(void_id),
        )
        sb.add(
            "IFCRELFILLSELEMENT",
            _step_str(make_ifc_guid(f"relfill:{op_el.element_id}")),
            sb.ref(owner_hist),
            "$",
            "$",
            sb.ref(void_id),
            sb.ref(op_ifc_id),
        )

    # Spatial containment links
    for st_key, item_ids in contained_by_storey.items():
        if not item_ids:
            continue
        sid, _, _ = storey_ifc[st_key]
        sb.add(
            "IFCRELCONTAINEDINSPATIALSTRUCTURE",
            _step_str(make_ifc_guid(f"relcontain:{st_key}")),
            sb.ref(owner_hist),
            "$",
            "$",
            "(" + ",".join(sb.ref(eid) for eid in item_ids) + ")",
            sb.ref(sid),
        )

    now_iso = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    header = [
        "ISO-10303-21;",
        "HEADER;",
        "FILE_DESCRIPTION(('ViewDefinition [CoordinationView]'),'2;1');",
        f"FILE_NAME({_step_str(p.name)},'{now_iso}',('cad2bim'),('cad2bim-ifc4-agent'),'cad2bim-0.1.0','cad2bim-0.1.0','');",
        "FILE_SCHEMA(('IFC4'));",
        "ENDSEC;",
        "DATA;",
    ]
    footer = ["ENDSEC;", "END-ISO-10303-21;"]
    p.write_text("\n".join(header + sb.lines + footer) + "\n", encoding="utf-8")
    return p


_ENTITY_LINE_RE = re.compile(r"^#(\d+)\s*=\s*([A-Z0-9_]+)\((.*)\);$")
_REF_RE = re.compile(r"#(\d+)")


def validate_ifc4_file(path: str | Path) -> dict[str, Any]:
    """Validate ISO-10303-21 syntax, IFC4 schema header, entity refs, hierarchy, and relations."""
    p = Path(path)
    errors: list[str] = []
    warnings: list[str] = []
    if not p.exists():
        return {"valid": False, "errors": [f"File not found: {p}"], "warnings": [], "entity_count": 0}

    text = p.read_text(encoding="utf-8", errors="replace")
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines or lines[0] != "ISO-10303-21;" or lines[-1] != "END-ISO-10303-21;":
        errors.append("Missing ISO-10303-21 envelope markers.")
    if not any("FILE_SCHEMA(('IFC4'))" in ln or "FILE_SCHEMA(('IFC2X3'))" in ln for ln in lines[:20]):
        errors.append("Missing valid FILE_SCHEMA(('IFC4')) or IFC2X3 declaration.")

    schema = "IFC4" if any("IFC4" in ln for ln in lines[:20]) else "IFC2X3" if any("IFC2X3" in ln for ln in lines[:20]) else "UNKNOWN"

    in_data = False
    entities: dict[int, tuple[str, str]] = {}
    type_counts: dict[str, int] = defaultdict(int)
    duplicates: list[int] = []
    for ln in lines:
        if ln == "DATA;":
            in_data = True
            continue
        if ln == "ENDSEC;":
            in_data = False
            continue
        if not in_data:
            continue
        m = _ENTITY_LINE_RE.match(ln)
        if not m:
            errors.append(f"Malformed STEP entity line: {ln[:80]}")
            continue
        eid = int(m.group(1))
        etype = m.group(2)
        args = m.group(3)
        if eid in entities:
            duplicates.append(eid)
        entities[eid] = (etype, args)
        type_counts[etype] += 1

    if duplicates:
        errors.append(f"Duplicate STEP entity IDs: {duplicates[:10]}")

    # Referential integrity check
    dangling: list[tuple[int, int]] = []
    for eid, (_, args) in entities.items():
        # Strip quoted strings so '#12' inside text literals does not trigger false positives
        unquoted = re.sub(r"'(?:''|[^'])*'", "", args)
        for rm in _REF_RE.finditer(unquoted):
            target = int(rm.group(1))
            if target not in entities:
                dangling.append((eid, target))
    if dangling:
        errors.append(f"Dangling STEP references (first 10): {dangling[:10]}")

    for required in ("IFCPROJECT", "IFCSITE", "IFCBUILDING", "IFCBUILDINGSTOREY", "IFCSIUNIT"):
        if type_counts.get(required, 0) == 0:
            errors.append(f"Missing required spatial/unit entity: {required}")

    product_types = (
        "IFCBEAM", "IFCSLAB", "IFCFOOTING", "IFCROOF", "IFCCOLUMN",
        "IFCWALL", "IFCWALLSTANDARDCASE", "IFCDOOR", "IFCWINDOW",
        "IFCCURTAINWALL", "IFCSTAIRFLIGHT", "IFCRAILING",
    )
    solid_elements = sum(type_counts.get(t, 0) for t in product_types)
    if solid_elements == 0:
        errors.append("IFC contains zero reconstructable 3D product elements.")

    if type_counts.get("IFCEXTRUDEDAREASOLID", 0) == 0 and type_counts.get("IFCFACETEDBREP", 0) == 0:
        errors.append("IFC contains zero 3D solid representations.")

    if (type_counts.get("IFCDOOR", 0) + type_counts.get("IFCWINDOW", 0)) > 0 and type_counts.get("IFCOPENINGELEMENT", 0) == 0:
        warnings.append("Doors/windows present without IfcOpeningElement voids.")

    ifcopenshell_ok: bool | None = None
    if HAS_IFCOPENSHELL:  # pragma: no cover
        try:
            ifc = ifcopenshell.open(str(p))
            ifcopenshell_ok = len(ifc.by_type("IfcProduct")) > 0
        except Exception as exc:
            errors.append(f"ifcopenshell failed to parse: {exc}")
            ifcopenshell_ok = False

    return {
        "valid": len(errors) == 0,
        "schema": schema,
        "entity_count": len(entities),
        "solid_element_count": solid_elements,
        "type_counts": dict(sorted(type_counts.items())),
        "errors": errors,
        "warnings": warnings,
        "ifcopenshell_checked": ifcopenshell_ok,
    }
