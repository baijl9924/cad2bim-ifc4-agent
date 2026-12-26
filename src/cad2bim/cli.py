"""Command-line interface for cad2bim-ifc4-agent."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Sequence

from .benchmark import run_benchmark
from .eval_metrics import score_ifc_pair
from .ifc4_writer import validate_ifc4_file
from .pipeline import run_batch_submission, run_case
from .preview import write_preview_html


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="cad2bim",
        description="Offline DXF -> IFC4 BIM reconstruction engine for Tianchi 532538.",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_run = sub.add_parser("run", help="Reconstruct a single DXF case into IFC4.")
    p_run.add_argument("--arch", required=True, help="Path to architecture.dxf")
    p_run.add_argument("--struct", default=None, help="Path to structure.dxf")
    p_run.add_argument("--instruction", default=None, help="Path to instruction.md or JSON override")
    p_run.add_argument("--out", default="output.ifc", help="Output IFC4 path")
    p_run.add_argument("--report", default=None, help="Optional JSON audit report path")
    p_run.add_argument("--preview", default=None, help="Optional HTML 3D viewer output path")
    p_run.add_argument("--project", default="CAD2BIM_Building", help="IFC project name")
    p_run.add_argument("--fallback-dxf", action="store_true", help="Force built-in pure-Python DXF parser")

    p_batch = sub.add_parser("batch", help="Process 001/..010/ and pack flat-root submission.zip.")
    p_batch.add_argument("--dataset-dir", required=True, help="Directory containing 001/..010/ folders")
    p_batch.add_argument("--out", default="submission.zip", help="Output submission zip path")
    p_batch.add_argument("--work-dir", default=None, help="Optional directory to keep individual .ifc files")

    p_score = sub.add_parser("score", help="Score pred.ifc vs reference.ifc (Tianchi 50mm point-set F1).")
    p_score.add_argument("--pred", required=True, help="Predicted IFC file")
    p_score.add_argument("--ref", required=True, help="Reference ground-truth IFC file")
    p_score.add_argument("--tol", type=float, default=50.0, help="Distance tolerance in mm (default 50.0)")

    p_val = sub.add_parser("validate", help="Validate ISO-10303-21 IFC4 syntax and referential integrity.")
    p_val.add_argument("ifc", help="IFC file to validate")

    p_bench = sub.add_parser("benchmark", help="Generate synthetic 2-storey DXF benchmark, run, score, and render preview.")
    p_bench.add_argument("--work-dir", default="bench_out", help="Output directory")
    p_bench.add_argument("--preview", default=None, help="Optional path to write standalone preview HTML")

    args = parser.parse_args(argv)

    if args.cmd == "run":
        res = run_case(
            arch_dxf=args.arch,
            struct_dxf=args.struct,
            instruction_path=args.instruction,
            out_ifc=args.out,
            report_path=args.report,
            project_name=args.project,
            force_fallback_dxf=args.fallback_dxf,
        )
        if args.preview:
            write_preview_html(res["_model"], args.preview, summary={"validation": res["validation"]})
        out = {k: v for k, v in res.items() if k != "_model"}
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0 if res["validation"]["valid"] else 1

    if args.cmd == "batch":
        res = run_batch_submission(args.dataset_dir, args.out, work_dir=args.work_dir)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "score":
        res = score_ifc_pair(args.pred, args.ref, tolerance_mm=args.tol)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "validate":
        res = validate_ifc4_file(args.ifc)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res["valid"] else 1

    if args.cmd == "benchmark":
        summary = run_benchmark(args.work_dir)
        if args.preview:
            # Rebuild model from benchmark case to populate preview with exact summary KPIs
            case_dir = Path(args.work_dir) / "case_001"
            res = run_case(
                arch_dxf=case_dir / "input" / "architecture.dxf",
                struct_dxf=case_dir / "input" / "structure.dxf",
                instruction_path=case_dir / "instruction.md",
                out_ifc=Path(args.work_dir) / "output.ifc",
                project_name="Tianchi532538_Demo_Building",
            )
            write_preview_html(res["_model"], args.preview, summary=summary)
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0 if summary["ifc_valid"] else 1

    return 2


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
