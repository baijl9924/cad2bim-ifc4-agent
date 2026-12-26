"""High-level orchestration for single-case DXF->IFC4 and Tianchi flat-zip batch submission."""

from __future__ import annotations

import json
import zipfile
from collections import Counter
from pathlib import Path
from typing import Any

from .align import build_aligned_sheets
from .dxf_ingest import ingest_dxf
from .ifc4_writer import validate_ifc4_file, write_ifc4
from .instruction_parser import parse_instruction
from .reconstruct import reconstruct_building
from .schema import BuildingModel
from .selfcheck import run_self_check


def run_case(
    *,
    arch_dxf: str | Path,
    struct_dxf: str | Path | None = None,
    instruction_path: str | Path | None = None,
    out_ifc: str | Path = "output.ifc",
    report_path: str | Path | None = None,
    project_name: str = "CAD2BIM_Building",
    force_fallback_dxf: bool = False,
) -> dict[str, Any]:
    """Execute the full 5-stage CAD2BIM pipeline on a single engineering case."""
    instruction = parse_instruction(instruction_path)
    arch_entities = ingest_dxf(arch_dxf, force_fallback=force_fallback_dxf)
    struct_entities = ingest_dxf(struct_dxf, force_fallback=force_fallback_dxf) if struct_dxf and Path(struct_dxf).exists() else []

    sheets, axes, stories = build_aligned_sheets(
        arch_entities,
        struct_entities,
        instruction,
        arch_name=Path(arch_dxf).name,
        struct_name=Path(struct_dxf).name if struct_dxf else "",
    )
    model: BuildingModel = reconstruct_building(
        sheets,
        axes,
        stories,
        instruction,
        project_name=project_name,
    )
    repairs = run_self_check(model)
    ifc_path = write_ifc4(model, out_ifc)
    validation = validate_ifc4_file(ifc_path)

    repairs_by_rule = dict(Counter(r.rule for r in repairs))
    result: dict[str, Any] = {
        "project_name": project_name,
        "output_ifc": str(ifc_path),
        "validation": validation,
        "class_counts": model.class_counts(),
        "stories": [
            {"name": s.name, "index": s.index, "elevation_mm": s.elevation_mm, "height_mm": s.height_mm}
            for s in model.stories
        ],
        "sheet_stats": model.sheet_stats,
        "repairs_by_rule": repairs_by_rule,
        "repairs": [
            {
                "rule": r.rule,
                "severity": r.severity,
                "element_ids": r.element_ids,
                "message": r.message,
                "action": r.action,
                "fixed": r.fixed,
                "delta": r.delta,
            }
            for r in repairs
        ],
        "_model": model,
    }

    if report_path is not None:
        rp = Path(report_path)
        rp.parent.mkdir(parents=True, exist_ok=True)
        serializable = {k: v for k, v in result.items() if k != "_model"}
        rp.write_text(json.dumps(serializable, ensure_ascii=False, indent=2), encoding="utf-8")

    return result


def run_batch_submission(
    dataset_dir: str | Path,
    out_zip: str | Path = "submission.zip",
    *,
    work_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Process all case subdirs (`001/`..`010/`) and emit a flat-root Tianchi submission zip."""
    ds = Path(dataset_dir)
    if not ds.is_dir():
        raise FileNotFoundError(f"Dataset directory not found: {ds}")
    out_p = Path(out_zip)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    tmp_out = Path(work_dir) if work_dir else out_p.parent / "_ifc_work"
    tmp_out.mkdir(parents=True, exist_ok=True)

    case_dirs = sorted(p for p in ds.iterdir() if p.is_dir() and (p / "input" / "architecture.dxf").exists())
    if not case_dirs:
        raise ValueError(f"No valid case directories with input/architecture.dxf found in {ds}")

    results: list[dict[str, Any]] = []
    ifc_files: list[tuple[str, Path]] = []
    for cdir in case_dirs:
        cid = cdir.name
        arch = cdir / "input" / "architecture.dxf"
        struct = cdir / "input" / "structure.dxf"
        instr = cdir / "instruction.md"
        ifc_path = tmp_out / f"{cid}.ifc"
        res = run_case(
            arch_dxf=arch,
            struct_dxf=struct if struct.exists() else None,
            instruction_path=instr if instr.exists() else None,
            out_ifc=ifc_path,
            project_name=f"Case_{cid}",
        )
        ifc_files.append((f"{cid}.ifc", ifc_path))
        results.append(
            {
                "case_id": cid,
                "valid": res["validation"]["valid"],
                "solid_elements": res["validation"]["solid_element_count"],
                "class_counts": res["class_counts"],
                "repairs": len(res["repairs"]),
            }
        )

    # Tianchi 532538 rule: place 001.ifc..010.ifc directly at zip root (no nested folder!)
    with zipfile.ZipFile(out_p, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for arcname, path in ifc_files:
            zf.write(path, arcname=arcname)

    return {"submission_zip": str(out_p), "case_count": len(ifc_files), "cases": results}
