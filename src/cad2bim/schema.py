"""Canonical intermediate representation (IR) for CAD2BIM reconstruction.

All coordinates and dimensions inside the IR are in millimeters (mm) with Z = 0
at the benchmark datum (typically F1 architectural finish ±0.000).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

# Official 8 component categories for Tianchi 532538 (CAD2BIM).
OFFICIAL_CLASSES: tuple[str, ...] = (
    "beam",
    "slab_footing_roof",
    "column",
    "wall",
    "door",
    "window_curtainwall",
    "stair",
    "railing",
)

IFC_TYPE_TO_CLASS: dict[str, str] = {
    "IfcBeam": "beam",
    "IfcSlab": "slab_footing_roof",
    "IfcFooting": "slab_footing_roof",
    "IfcRoof": "slab_footing_roof",
    "IfcColumn": "column",
    "IfcWall": "wall",
    "IfcWallStandardCase": "wall",
    "IfcDoor": "door",
    "IfcWindow": "window_curtainwall",
    "IfcCurtainWall": "window_curtainwall",
    "IfcStair": "stair",
    "IfcStairFlight": "stair",
    "IfcRailing": "railing",
}

CLASS_LABELS_ZH: dict[str, str] = {
    "beam": "梁",
    "slab_footing_roof": "板/基础/屋面",
    "column": "柱",
    "wall": "墙",
    "door": "门",
    "window_curtainwall": "窗/幕墙",
    "stair": "楼梯",
    "railing": "栏杆",
}

Point2D = tuple[float, float]
Point3D = tuple[float, float, float]


@dataclass
class Entity2D:
    """Normalized 2D vector or text primitive extracted from a DXF sheet."""

    kind: str  # LINE, POLYLINE, ARC, CIRCLE, TEXT
    layer: str
    category: str  # One of OFFICIAL_CLASSES + AXIS, ELEVATION, SECTION, TITLE, OTHER
    points: list[Point2D] = field(default_factory=list)
    closed: bool = False
    center: Point2D | None = None
    radius: float = 0.0
    start_angle: float = 0.0  # degrees
    end_angle: float = 0.0  # degrees
    text: str = ""
    text_height: float = 0.0
    rotation: float = 0.0  # degrees
    source_file: str = ""
    sheet_id: str = ""
    color: int = 0
    extra: dict[str, Any] = field(default_factory=dict)

    def bbox(self) -> tuple[float, float, float, float]:
        """Return (minx, miny, maxx, maxy) of the primitive."""
        xs: list[float] = []
        ys: list[float] = []
        for x, y in self.points:
            xs.append(x)
            ys.append(y)
        if self.center is not None:
            cx, cy = self.center
            if self.kind in ("ARC", "CIRCLE") and self.radius > 0:
                xs.extend([cx - self.radius, cx + self.radius])
                ys.extend([cy - self.radius, cy + self.radius])
            else:
                xs.append(cx)
                ys.append(cy)
        if not xs:
            return (0.0, 0.0, 0.0, 0.0)
        return (min(xs), min(ys), max(xs), max(ys))


@dataclass
class AxisLine:
    """Named structural/architectural grid line."""

    label: str
    orientation: str  # "X" (vertical line at x=coord) or "Y" (horizontal line at y=coord)
    p1: Point2D
    p2: Point2D
    coord: float  # x for orientation=="X", y for orientation=="Y"
    angle_deg: float = 0.0  # angle from +X axis


@dataclass
class SheetCluster:
    """A single floor plan or framing view inside a DXF drawing."""

    sheet_id: str
    source_file: str
    discipline: str  # "architecture" or "structure"
    storey_name: str  # e.g. "F0", "F1", "F2", "ROOF"
    title: str
    entities: list[Entity2D] = field(default_factory=list)
    axes: list[AxisLine] = field(default_factory=list)
    offset_xy: Point2D = (0.0, 0.0)  # translation applied to move sheet into global frame
    rotation_deg: float = 0.0
    alignment_error_mm: float = 0.0
    elevation_mm: float | None = None
    view_bbox: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)


@dataclass
class StorySpec:
    """Storey elevation definition in millimeters."""

    name: str
    index: int  # 0=F1, 1=F2, -1=Foundation/B1
    elevation_mm: float
    height_mm: float


@dataclass
class CaseInstruction:
    """Parsed task metadata from Tianchi instruction.md or user config."""

    origin_axis_x: str = "1"
    origin_axis_y: str = "A"
    positive_x_dir: str = "+X"
    positive_y_dir: str = "+Y"
    datum_elevation_mm: float = 0.0
    units: str = "mm"
    storey_heights_mm: dict[str, float] = field(default_factory=dict)
    storey_elevations_mm: dict[str, float] = field(default_factory=dict)
    slab_thickness_mm: float = 120.0
    default_wall_height_mm: float = 3600.0
    tolerance_mm: float = 50.0
    raw_text: str = ""


@dataclass
class Element3D:
    """Parametric 3D BIM element mapped to an IFC4 entity.

    Geometry representations supported:
    - "box": centered rectangle of (length, width) rotated by yaw_deg at origin (x, y, z0),
      extruded vertically by height (z1 = z0 + height).
    - "cylinder": circle of radius=(width/2) at origin (x, y, z0), extruded by height.
    - "polygon": arbitrary closed 2D polygon `profile_points` in global XY, extruded from z0 to z0+height.
    - "stair": stepped flight starting at (x, y, z0), running along yaw_deg for `length` with
      `width`, total rise `height`, and `num_steps` risers.
    """

    element_id: str
    ifc_type: str
    category: str  # One of OFFICIAL_CLASSES
    storey: str
    name: str
    geom_kind: str  # "box", "cylinder", "polygon", "stair"
    origin: Point3D  # (x, y, z_bottom) in mm
    length: float  # along local +X (mm)
    width: float  # along local +Y (mm), i.e., thickness for walls/beams/railings
    height: float  # extrusion along +Z (mm)
    yaw_deg: float = 0.0
    profile_points: list[Point2D] = field(default_factory=list)
    num_steps: int = 0
    host_id: str | None = None
    opening_offset: float = 0.0  # distance along host wall centerline from wall p1
    opening_sill_mm: float = 0.0
    tag: str = ""
    properties: dict[str, Any] = field(default_factory=dict)

    def aabb(self) -> tuple[float, float, float, float, float, float]:
        """Return axis-aligned 3D bounding box (minx, miny, minz, maxx, maxy, maxz)."""
        import math

        x0, y0, z0 = self.origin
        z1 = z0 + self.height
        if self.geom_kind == "polygon" and self.profile_points:
            xs = [p[0] for p in self.profile_points]
            ys = [p[1] for p in self.profile_points]
            return (min(xs), min(ys), z0, max(xs), max(ys), z1)
        if self.geom_kind == "cylinder":
            r = max(self.width, self.length) * 0.5
            return (x0 - r, y0 - r, z0, x0 + r, y0 + r, z1)
        rad = math.radians(self.yaw_deg)
        c, s = math.cos(rad), math.sin(rad)
        if self.geom_kind == "stair":
            corners_local = [
                (0.0, -self.width * 0.5),
                (self.length, -self.width * 0.5),
                (self.length, self.width * 0.5),
                (0.0, self.width * 0.5),
            ]
        else:
            hl = self.length * 0.5
            hw = self.width * 0.5
            corners_local = [(-hl, -hw), (hl, -hw), (hl, hw), (-hl, hw)]
        xs = [x0 + lx * c - ly * s for lx, ly in corners_local]
        ys = [y0 + lx * s + ly * c for lx, ly in corners_local]
        return (min(xs), min(ys), z0, max(xs), max(ys), z1)

    def p1_p2(self) -> tuple[Point2D, Point2D]:
        """Return endpoints along local X axis for linear elements (walls/beams/railings)."""
        import math

        rad = math.radians(self.yaw_deg)
        c, s = math.cos(rad), math.sin(rad)
        x0, y0, _ = self.origin
        if self.geom_kind == "stair":
            return ((x0, y0), (x0 + self.length * c, y0 + self.length * s))
        hl = self.length * 0.5
        return ((x0 - hl * c, y0 - hl * s), (x0 + hl * c, y0 + hl * s))

    def volume_mm3(self) -> float:
        """Compute approximate solid volume in cubic millimeters."""
        if self.height <= 0:
            return 0.0
        if self.geom_kind == "polygon" and len(self.profile_points) >= 3:
            pts = self.profile_points
            area2 = 0.0
            for i in range(len(pts)):
                x1, y1 = pts[i]
                x2, y2 = pts[(i + 1) % len(pts)]
                area2 += x1 * y2 - x2 * y1
            return abs(area2) * 0.5 * self.height
        if self.geom_kind == "cylinder":
            import math

            r = max(self.width, self.length) * 0.5
            return math.pi * r * r * self.height
        if self.geom_kind == "stair":
            return max(0.0, self.length * self.width * self.height * 0.5)
        return max(0.0, self.length * self.width * self.height)


@dataclass
class RepairRecord:
    """Structured audit entry for a detected issue and automated repair."""

    rule: str
    severity: str  # "info", "warning", "error"
    element_ids: list[str]
    message: str
    action: str
    fixed: bool
    delta: dict[str, Any] = field(default_factory=dict)


@dataclass
class BuildingModel:
    """Complete reconstructed building model ready for IFC4 export and scoring."""

    project_name: str
    stories: list[StorySpec] = field(default_factory=list)
    axes: list[AxisLine] = field(default_factory=list)
    elements: list[Element3D] = field(default_factory=list)
    repairs: list[RepairRecord] = field(default_factory=list)
    sheet_stats: list[dict[str, Any]] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)

    def class_counts(self) -> dict[str, int]:
        counts = {c: 0 for c in OFFICIAL_CLASSES}
        for el in self.elements:
            if el.category in counts:
                counts[el.category] += 1
        return counts
